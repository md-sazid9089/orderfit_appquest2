"""Pro signup through the published HTTP API, disposable PostgreSQL and validating mock."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_applink import SMS_MO_CALLBACK, SUBSCRIPTION_CALLBACK, _settings_for_prefix
from test_applink import mock_applink_server as mock_applink_server
from test_mobile_postgres import database as database
from test_mobile_postgres import provisioned as provisioned
from test_mobile_postgres import signin

from orderfit_mobile.api.main import create_app
from orderfit_mobile.applink.client import ApplinkClient
from orderfit_mobile.applink.status import ApplinkTransportError
from orderfit_mobile.config import Settings

pytestmark = pytest.mark.skipif(
    os.environ.get("ORDERFIT_MOBILE_TEST_DOCKER") != "1",
    reason="Set ORDERFIT_MOBILE_TEST_DOCKER=1 for disposable PostgreSQL",
)
SUB = "/api/v1/applink/subscription"
CALLBACK = SUBSCRIPTION_CALLBACK
PIN = "012349"


def _key(headers, key=None):
    return {**headers, "Idempotency-Key": str(key or uuid4())}


def _term(client, headers):
    response = client.get(SUB, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["signup_terms"]["version"]


def _otp(client, headers, version, number="01912345678"):
    return client.post(
        SUB + "/otp",
        headers=headers,
        json={
            "msisdn": number,
            "terms_version": version,
        },
    )


def _verify(client, headers, attempt, otp=PIN):
    return client.post(
        SUB + "/otp/verify",
        headers=headers,
        json={
            "attempt_id": attempt,
            "otp": otp,
        },
    )


def _verdicts(base, service):
    with urllib.request.urlopen(f"{base}/__report", timeout=2) as response:
        records = json.load(response)
    assert all(entry["verdict"] == "OK" for entry in records)
    return sum(entry["service"] == service for entry in records)


def _carrier(base, **overrides):
    # Starlette TestClient peers as "testclient" unless client=(host, port) is set.
    return _settings_for_prefix(base).model_copy(
        update={
            "subscription_amount_bdt": "30.00",
            "allowed_source_ips": ["testclient"],
            "cancellation_dispatch_enabled": True,
            **overrides,
        },
    )


def _view(client, headers):
    response = client.get(SUB, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _eventually(client, headers, state):
    until = time.monotonic() + 8
    while time.monotonic() < until:
        view = _view(client, headers)
        if view["state"] == state:
            return view
        time.sleep(0.1)
    pytest.fail(f"Plan stayed {view['state']} instead of {state}")


def test_owner_recovers_and_activates_once_with_subscriber_evidence(
    database,
    provisioned,
    mock_applink_server,
    monkeypatch,
    caplog,
):
    admin, runtime = database
    _, data = provisioned
    caplog.set_level(logging.INFO)
    carrier = _carrier(mock_applink_server)
    opaque = "tel:masked-AbC-23_"
    responses = {"subscriber": "tel:8801973579363", "state": "REGISTERED"}
    upstream = ApplinkClient._http_post

    def exchange(self, service, url, payload):
        result = upstream(self, service, url, payload)
        # The official mock uses unrelated fixed samples for verify and status lookup.
        # Exercise a masked provider identity and make the lookup authoritative for that identity.
        if service == "otp_verify":
            result["subscriberId"] = opaque
        if service == "subscription_charging_info":
            entry = result["destinationResponses"][0]
            entry["subscriberId"] = responses["subscriber"]
            entry["subscriptionStatus"] = responses["state"]
            assert json.loads(payload)["subscriberIds"] == [opaque]
        return result

    monkeypatch.setattr(ApplinkClient, "_http_post", exchange)
    config = Settings(database_url=runtime)
    first = create_app(config, carrier)
    with TestClient(first) as client:
        owner = {**signin(client, data), "X-Business-Id": str(data["business"])}
        viewer = signin(client, data, viewer=True)
        version = _term(client, owner)
        before = _verdicts(mock_applink_server, "otp-request")
        assert _otp(client, _key(viewer), version).status_code == 403
        forged = _otp(client, _key(owner), "f" * 64)
        assert forged.status_code == 409
        assert forged.json()["error"]["code"] == "APPLINK_TERMS_CHANGED"
        start = _key(owner)
        created = _otp(client, start, version)
        assert created.status_code == 201, created.text
        assert created.json()["status"] == "READY"
        assert _otp(client, start, version, "+8801912345678").json() == created.json()
        assert _otp(client, start, version, "01912345679").status_code == 409
        assert _view(client, viewer)["otp_attempt"] is None
        with admin.begin() as db:
            db.execute(
                text("""
                    UPDATE mobile.membership SET role = 'owner'
                     WHERE user_id = (SELECT id FROM mobile.app_user WHERE email = :email)
                """),
                {"email": data["viewer_email"]},
            )
        other_owner_view = _view(client, viewer)
        assert other_owner_view["otp_attempt"] is None
        assert other_owner_view["signup_available"] is False
        assert _view(client, owner)["otp_attempt"] == created.json()
        assert _verdicts(mock_applink_server, "otp-request") == before + 1

    attempt = created.json()["attempt_id"]
    with TestClient(create_app(config, carrier)) as restarted:
        assert _view(restarted, owner)["otp_attempt"]["attempt_id"] == attempt
        assert _verify(restarted, _key(viewer), attempt).status_code == 404
        command = _key(owner)
        before_verify = _verdicts(mock_applink_server, "otp-verify")
        verified = _verify(restarted, command, attempt)
        assert verified.status_code == 200, verified.text
        assert verified.json()["state"] == "REG_PENDING"
        assert _verify(restarted, command, attempt).json() == verified.json()
        restarted.app.state.applink_settings = carrier.model_copy(update={"password": None})
        assert _verify(restarted, command, attempt).json() == verified.json()
        restarted.app.state.applink_settings = carrier
        assert _verify(restarted, command, attempt, "111222").status_code == 409
        assert _verdicts(mock_applink_server, "otp-verify") == before_verify + 1

        # An unrelated positive entry or a callback without the password cannot grant Pro.
        callback = {
            "applicationId": carrier.app_id,
            "subscriberId": opaque,
            "status": "REGISTERED",
            "timeStamp": "20261127120000",
        }
        assert restarted.post(CALLBACK, json={**callback, "password": "foreign"}).status_code == 200
        assert _view(restarted, owner)["state"] == "REG_PENDING"
        responses["subscriber"] = opaque
        trusted = {**callback, "password": carrier.password.get_secret_value()}
        assert restarted.post(CALLBACK, json=trusted).status_code == 200
        assert restarted.post(CALLBACK, json=trusted).status_code == 200
        active = _eventually(restarted, owner, "REGISTERED")
        assert active["plan"]["amount_bdt"] == "30.00"
        assert active["confirmed_at"]
        assert _view(restarted, viewer)["state"] == "REGISTERED"

        responses["state"] = "UNREGISTERED"
        assert (
            restarted.post(CALLBACK, json={**trusted, "status": "UNREGISTERED"}).status_code == 200
        )
        _eventually(restarted, owner, "UNREGISTERED")
        delayed = {**trusted, "timeStamp": "20261127110000"}
        assert restarted.post(CALLBACK, json=delayed).status_code == 200
        assert _view(restarted, owner)["state"] == "UNREGISTERED"

    with admin.connect() as db:
        persisted = (
            db.execute(
                text("""
            SELECT payload FROM mobile.applink_webhook_event
             WHERE kind = 'subscription_notification' AND payload ->> 'subscriberId' = :sub
        """),
                {"sub": opaque},
            )
            .scalars()
            .all()
        )
    assert len(persisted) == 3
    assert all("password" not in record for record in persisted)
    for secret in (PIN, opaque, carrier.password.get_secret_value(), "213561321321613"):
        assert secret not in created.text + verified.text + json.dumps(active) + caplog.text


def test_concurrent_formatted_claims_have_one_winner(
    database,
    provisioned,
    mock_applink_server,
):
    admin, runtime = database
    _, data = provisioned
    with admin.begin() as db:
        db.execute(
            text("""
            INSERT INTO mobile.membership VALUES (:user, :business, 'owner')
        """),
            {"user": data["owner"], "business": data["other"]},
        )
    carrier = _carrier(mock_applink_server)
    with TestClient(create_app(Settings(database_url=runtime), carrier)) as client:
        first = {**signin(client, data), "X-Business-Id": str(data["business"])}
        second = {**signin(client, data), "X-Business-Id": str(data["other"])}
        viewer = signin(client, data, viewer=True)
        assert (
            client.get(SUB, headers={**viewer, "X-Business-Id": str(data["other"])}).status_code
            == 403
        )
        version = _term(client, first)
        barrier = Barrier(2)

        def request_for(headers, number):
            barrier.wait(timeout=5)
            return _otp(client, _key(headers), version, number)

        count = _verdicts(mock_applink_server, "otp-request")
        with ThreadPoolExecutor(max_workers=2) as executor:
            a = executor.submit(request_for, first, "01912345679")
            b = executor.submit(request_for, second, "+8801912345679")
            outcomes = [a.result(timeout=10), b.result(timeout=10)]
        assert sorted(response.status_code for response in outcomes) == [201, 409]
        winner = next(i for i, response in enumerate(outcomes) if response.status_code == 201)
        assert outcomes[1 - winner].json()["error"]["code"] == "APPLINK_NUMBER_RESERVED"
        attempt = outcomes[winner].json()["attempt_id"]
        assert _verify(client, _key((second, first)[winner]), attempt).status_code == 404
        assert _verdicts(mock_applink_server, "otp-request") == count + 1


def test_terms_expiry_attempt_cap_and_cooldown(database, provisioned, mock_applink_server):
    admin, runtime = database
    _, data = provisioned
    config = Settings(database_url=runtime)
    carrier = _carrier(
        mock_applink_server, otp_verify_url=f"{mock_applink_server}/fail-E1850/otp/verify"
    )
    app = create_app(config, carrier)
    with TestClient(app) as client:
        owner = signin(client, data)
        version = _term(client, owner)
        first = _otp(client, _key(owner), version, "01912345680")
        assert first.status_code == 201, first.text
        attempt = first.json()["attempt_id"]
        app.state.applink_settings = carrier.model_copy(update={"subscription_amount_bdt": "31.00"})
        assert (
            _verify(client, _key(owner), attempt).json()["error"]["code"] == "APPLINK_TERMS_CHANGED"
        )
        assert _otp(client, _key(owner), _term(client, owner), "01912345680").status_code == 429
        app.state.applink_settings = carrier
        count = _verdicts(mock_applink_server, "otp-verify")
        key = _key(owner)
        failed = _verify(client, key, attempt)
        assert failed.status_code == 422, failed.text
        assert _verify(client, key, attempt).json() == failed.json()
        for _ in range(4):
            assert _verify(client, _key(owner), attempt).json()["error"]["code"] == "INVALID_OTP"
        assert (
            _verify(client, _key(owner), attempt).json()["error"]["code"] == "OTP_ATTEMPTS_EXCEEDED"
        )
        assert _verdicts(mock_applink_server, "otp-verify") == count + 5
        assert _otp(client, _key(owner), version, "01912345680").status_code == 429
        with admin.begin() as db:
            db.execute(
                text("""
                UPDATE mobile.applink_otp_cooldown
                   SET available_after = now() - interval '2 minutes'
            """)
            )
        retry = _otp(client, _key(owner), version, "01912345680")
        assert retry.status_code == 201, retry.text
        expired = retry.json()["attempt_id"]
        with admin.begin() as db:
            db.execute(
                text(
                    """UPDATE mobile.applink_otp_attempt SET expires_at = now()
                        WHERE attempt_id = :id"""
                ),
                {"id": expired},
            )
        assert _verify(client, _key(owner), expired).status_code == 410
        assert _verdicts(mock_applink_server, "otp-verify") == count + 5


def test_unknown_verify_survives_restart_and_never_resubmits(
    database,
    provisioned,
    mock_applink_server,
):
    admin, runtime = database
    _, data = provisioned
    carrier = _carrier(
        mock_applink_server,
        otp_verify_url=f"{mock_applink_server}/timeout/otp/verify",
        timeout_seconds=0.3,
        allowed_source_ips=["127.0.0.1"],
    )
    config = Settings(database_url=runtime)
    with TestClient(create_app(config, carrier)) as client:
        owner = signin(client, data)
        version = _term(client, owner)
        otp = _otp(client, _key(owner), version, "01973579363")
        assert otp.status_code == 201, otp.text
        attempt = otp.json()["attempt_id"]
        before = _verdicts(mock_applink_server, "otp-verify")
        key = _key(owner)
        pending = _verify(client, key, attempt)
        assert pending.json()["state"] == "REG_PENDING"
    with TestClient(create_app(config, carrier), client=("127.0.0.1", 50000)) as restarted:
        assert _verify(restarted, key, attempt).json() == pending.json()
        assert _verify(restarted, _key(owner), attempt).status_code == 409
        assert _verdicts(mock_applink_server, "otp-verify") == before + 1
        assert _view(restarted, owner)["state"] == "REG_PENDING"
        assert _otp(restarted, _key(owner), version, "01973579363").status_code == 409
        # Record authoritative carrier support evidence for the original reference.
        with admin.begin() as db:
            resolve = text("""
                SELECT mobile.resolve_applink_activation(
                    :attempt, 'synthetic-case-02', :match, 'tel:8801973579363'
                )
            """)
            assert not db.execute(resolve, {"attempt": attempt, "match": "unrelated"}).scalar_one()
            assert db.execute(
                resolve,
                {
                    "attempt": attempt,
                    "match": "213561321321613",
                },
            ).scalar_one()
        assert _eventually(restarted, owner, "REGISTERED")["otp_attempt"] is None
        assert _verdicts(mock_applink_server, "otp-verify") == before + 1
        stop = restarted.post(
            SMS_MO_CALLBACK,
            json={
                "applicationId": carrier.app_id,
                "sourceAddress": "tel:8801973579363",
                "message": "STOP",
                "requestId": uuid4().hex,
            },
        )
        assert stop.status_code == 200
        _eventually(restarted, owner, "UNREGISTERED")


def test_signup_fails_closed_without_price_or_provider(database, provisioned, mock_applink_server):
    _, runtime = database
    _, data = provisioned
    config = Settings(database_url=runtime)
    before = _verdicts(mock_applink_server, "otp-request")
    for carrier, expected in (
        (_carrier(mock_applink_server, subscription_amount_bdt="TBD"), "APPLINK_PRICE_TBD"),
        (_carrier(mock_applink_server, otp_verify_url=None), "APPLINK_UNAVAILABLE"),
        (_carrier(mock_applink_server, otp_replay_key=None), "APPLINK_UNAVAILABLE"),
        (_carrier(mock_applink_server, subscription_charging_info_url=None), "APPLINK_UNAVAILABLE"),
    ):
        with TestClient(create_app(config, carrier)) as client:
            owner = signin(client, data)
            view = _view(client, owner)
            assert view["signup_available"] is False
            terms = view["signup_terms"]
            response = _otp(client, _key(owner), terms["version"] if terms else "f" * 64)
            assert response.json()["error"]["code"] == expected
            assert _view(client, owner)["state"] == "NOT_LINKED"
    assert _verdicts(mock_applink_server, "otp-request") == before


def test_number_throttle_across_definitively_closed_requests(
    database,
    provisioned,
    mock_applink_server,
):
    admin, runtime = database
    _, data = provisioned
    base = mock_applink_server
    carrier = _carrier(base, otp_request_url=f"{base}/fail-E1343/otp/request")
    with TestClient(create_app(Settings(database_url=runtime), carrier)) as client:
        owner = signin(client, data)
        version = _term(client, owner)
        before = _verdicts(base, "otp-request")
        for _ in range(5):
            rejected = _otp(client, _key(owner), version, "01912345683")
            assert rejected.json()["error"]["code"] == "NUMBER_NOT_ELIGIBLE"
            with admin.begin() as db:
                db.execute(text("UPDATE mobile.applink_otp_cooldown SET available_after = now()"))
        limited = _otp(client, _key(owner), version, "+8801912345683")
        assert limited.status_code == 429
        assert limited.headers["Retry-After"] == "300"
        assert _verdicts(base, "otp-request") == before + 5


def test_unknown_otp_send_reserves_number_and_replays_without_resend(
    database,
    provisioned,
    mock_applink_server,
):
    _, runtime = database
    _, data = provisioned
    base = mock_applink_server
    carrier = _carrier(base, otp_request_url=f"{base}/timeout/otp/request", timeout_seconds=0.3)
    config = Settings(database_url=runtime)
    before = _verdicts(base, "otp-request")
    with TestClient(create_app(config, carrier)) as client:
        owner = signin(client, data)
        version = _term(client, owner)
        command = _key(owner)
        pending = _otp(client, command, version, "01912345688")
        assert pending.status_code == 201
        assert pending.json()["status"] == "REQUESTING"

    with TestClient(create_app(config, carrier)) as restarted:
        assert _view(restarted, owner)["otp_attempt"] == pending.json()
        assert _otp(restarted, command, version, "01912345688").json() == pending.json()
        assert _otp(restarted, _key(owner), version, "01912345688").status_code == 409
    assert _verdicts(base, "otp-request") == before + 1


def test_carrier_support_can_close_a_previously_bound_pending_activation(
    database,
    provisioned,
    mock_applink_server,
):
    admin, runtime = database
    _, data = provisioned
    base = mock_applink_server
    carrier = _carrier(base, otp_verify_url=f"{base}/timeout/otp/verify", timeout_seconds=0.3)
    with TestClient(create_app(Settings(database_url=runtime), carrier)) as client:
        owner = signin(client, data)
        attempt = _otp(client, _key(owner), _term(client, owner), "01912345690")
        assert attempt.status_code == 201, attempt.text
        attempt_id = attempt.json()["attempt_id"]
        assert _verify(client, _key(owner), attempt_id).json()["state"] == "REG_PENDING"
        with admin.begin() as db:
            resolve = text("SELECT mobile.resolve_applink_activation(:id, :case, :match, :sub)")
            subscriber = "tel:synthetic-opaque-02"
            assert db.execute(
                resolve,
                {
                    "id": attempt_id,
                    "case": "test-verified",
                    "match": "213561321321613",
                    "sub": subscriber,
                },
            ).scalar_one()
            assert db.execute(
                resolve,
                {
                    "id": attempt_id,
                    "case": "test-closed",
                    "match": subscriber,
                    "sub": None,
                },
            ).scalar_one()
            evidence = db.execute(
                text("""
                SELECT resolution_evidence FROM mobile.applink_otp_attempt WHERE attempt_id = :id
            """),
                {"id": attempt_id},
            ).scalar_one()
            assert [item["case_id"] for item in evidence] == ["test-verified", "test-closed"]
        assert _view(client, owner)["state"] == "NOT_LINKED"


@pytest.mark.parametrize("entry", ["app", "app-refused", "app-rejected", "STOP", "UNSUB"])
def test_cancel_keeps_number_reserved_until_carrier_confirms(
    database, provisioned, mock_applink_server, monkeypatch, entry
):
    admin, runtime = database
    _, data = provisioned
    carrier = _carrier(mock_applink_server, allowed_source_ips=["127.0.0.1"])
    keyword = entry if entry in {"STOP", "UNSUB"} else None
    digit = {"app": 1, "STOP": 2, "UNSUB": 3, "app-refused": 4, "app-rejected": 5}[entry]
    number = f"0199333300{digit}"
    subscriber = f"tel:masked-ticket03-{digit}"
    replacement_subscriber = f"tel:masked-replacement-ticket03-{digit}"
    carrier_state = "REGISTERED"
    verified_subscriber = subscriber
    failed_dispatch = Event()
    recoverable_failure = entry in {"app-refused", "app-rejected"}
    unregister_calls = []
    confirmation_texts = []
    upstream = ApplinkClient._http_post

    def exchange(self, service, url, payload):
        if (
            service == "subscription_send"
            and entry == "app-refused"
            and not failed_dispatch.is_set()
        ):
            failed_dispatch.set()
            raise ApplinkTransportError(service, "synthetic refusal") from ConnectionRefusedError()
        result = upstream(self, service, url, payload)
        if (
            service == "subscription_send"
            and entry == "app-rejected"
            and not failed_dispatch.is_set()
        ):
            failed_dispatch.set()
            return {"statusCode": "E1309", "statusDetail": "Service not provisioned"}
        request = json.loads(payload)
        if service == "otp_verify":
            result["subscriberId"] = verified_subscriber
        elif service == "subscription_charging_info":
            template = result["destinationResponses"][0]
            result["destinationResponses"] = [
                {
                    **template,
                    "subscriberId": identity,
                    "subscriptionStatus": carrier_state if identity == subscriber else "REGISTERED",
                }
                for identity in request["subscriberIds"]
                if identity in {subscriber, replacement_subscriber}
            ]
        elif service == "subscription_send":
            unregister_calls.append(request["subscriberId"])
            assert request["action"] == "0"
            result.pop("subscriptionStatus", None)
        elif service == "sms_send":
            confirmation_texts.append(request["message"])
        return result

    monkeypatch.setattr(ApplinkClient, "_http_post", exchange)
    config = Settings(database_url=runtime)
    callback = {
        "applicationId": carrier.app_id,
        "subscriberId": subscriber,
        "status": "REGISTERED",
        "timeStamp": "20261127120000",
        "password": carrier.password.get_secret_value(),
    }
    mo = SMS_MO_CALLBACK
    sms = {
        "applicationId": carrier.app_id,
        "sourceAddress": f"tel:+88{number}",
        "message": keyword or "STOP",
        "requestId": str(uuid4()),
    }
    with TestClient(create_app(config, carrier), client=("127.0.0.1", 50000)) as client:
        owner = {**signin(client, data), "X-Business-Id": str(data["business"])}
        with admin.begin() as db:
            db.execute(
                text("INSERT INTO mobile.membership VALUES (:user, :business, 'owner')"),
                {"user": data["owner"], "business": data["other"]},
            )
        other_owner = {**owner, "X-Business-Id": str(data["other"])}
        viewer = signin(client, data, viewer=True)
        cancel = _key(owner)
        version = _term(client, owner)
        signup = _otp(client, _key(owner), version, number)
        assert signup.status_code == 201, signup.text
        assert _verify(client, _key(owner), signup.json()["attempt_id"]).status_code == 200
        _eventually(client, owner, "REGISTERED")
        assert client.post(SUB + "/cancel", headers=_key(viewer)).status_code == 403
        assert client.post(mo, json={**sms, "sourceAddress": "tel:unmatched"}).status_code == 200
        assert (
            client.post(
                mo, json={**sms, "requestId": str(uuid4()), "message": "STOP now"}
            ).status_code
            == 200
        )
        assert _view(client, owner)["state"] == "REGISTERED"
        assert not unregister_calls

        if keyword:
            sms["requestId"] = str(uuid4())
            assert client.post(mo, json=sms).status_code == 200
            assert client.post(mo, json=sms).status_code == 200
        else:
            invalid = client.post(SUB + "/cancel", headers=cancel, json={"number": number})
            assert invalid.status_code == 422
            assert _view(client, owner)["state"] == "REGISTERED"
            admitted = client.post(SUB + "/cancel", headers=cancel, json={})
            assert admitted.status_code == 200
            assert client.post(SUB + "/cancel", headers=cancel).json() == admitted.json()
        pending = _view(client, owner)
        assert pending["state"] == "CANCEL_PENDING"
        assert pending["signup_available"] is False
        assert pending["cancel_available"] is False
        reserved = _otp(client, _key(other_owner), version, number)
        assert reserved.json()["error"]["code"] == "APPLINK_NUMBER_RESERVED"
        assert _otp(client, _key(owner), version, "01987654321").status_code == 409
        blocked = client.post(
            "/api/v1/applink/alerts/sms", headers=_key(owner), json={"message": "Test alert"}
        )
        assert blocked.status_code == 409
        assert not confirmation_texts
        if recoverable_failure:
            assert failed_dispatch.wait(timeout=8)

    with TestClient(create_app(config, carrier), client=("127.0.0.1", 50000)) as restarted:
        assert _view(restarted, owner)["state"] == "CANCEL_PENDING"
        if recoverable_failure:
            assert (
                restarted.post(
                    CALLBACK, json={**callback, "timeStamp": "20261127115000"}
                ).status_code
                == 200
            )
        until = time.monotonic() + 8
        while not unregister_calls and time.monotonic() < until:
            time.sleep(0.1)
        assert unregister_calls == [subscriber]
        assert restarted.post(CALLBACK, json=callback).status_code == 200
        assert _view(restarted, owner)["state"] == "CANCEL_PENDING"
        assert not confirmation_texts
        carrier_state = "UNREGISTERED"
        # Notifications may coalesce while dispatch holds its claim.
        for second in range(1, 5):
            notified = {
                **callback,
                "status": carrier_state,
                "timeStamp": f"202611271200{second:02}",
            }
            assert restarted.post(CALLBACK, json=notified).status_code == 200
            time.sleep(0.1)
        cancelled = _eventually(restarted, owner, "UNREGISTERED")
        assert cancelled["signup_available"]
        assert restarted.post(CALLBACK, json=callback).status_code == 200
        if keyword:
            assert restarted.post(mo, json=sms).status_code == 200
        else:
            assert restarted.post(SUB + "/cancel", headers=cancel).json() == admitted.json()
        assert unregister_calls == [subscriber]
        assert _otp(restarted, _key(viewer), version, "01987654321").status_code == 403
        # Travel past the pre-existing one-minute OTP cooldown without sleeping.
        with admin.begin() as db:
            db.execute(text("UPDATE mobile.applink_otp_cooldown SET available_after = now()"))
        released = _otp(restarted, _key(other_owner), version, number)
        assert released.status_code == 201, released.text
        replacement = _otp(restarted, _key(owner), version, f"0199333310{digit}")
        assert replacement.status_code == 201, replacement.text
        assert replacement.json()["attempt_id"] != signup.json()["attempt_id"]
        if not keyword:
            assert restarted.post(SUB + "/cancel", headers=cancel).json() == admitted.json()
        assert _view(restarted, owner)["state"] == "INITIAL"
        verified_subscriber = replacement_subscriber
        verified = _verify(restarted, _key(owner), replacement.json()["attempt_id"])
        assert verified.status_code == 200, verified.text
        assert verified.json()["state"] == "REG_PENDING"
        delayed = {**callback, "timeStamp": "20261127110000"}
        assert restarted.post(CALLBACK, json=delayed).status_code == 200
        active = _eventually(restarted, owner, "REGISTERED")
        assert active["msisdn_display"] != cancelled["msisdn_display"]
        assert unregister_calls == [subscriber]
    assert confirmation_texts == []
