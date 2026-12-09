"""Verify committed SMS events with the restricted login and validating carrier mock."""

import json
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from test_applink import DELIVERY_CALLBACK, SMS_MO_CALLBACK, _settings_for_prefix
from test_applink import mock_applink_server as mock_applink_server
from test_mobile_postgres import _setup_evaluated_order
from test_mobile_postgres import business_calendar as business_calendar
from test_mobile_postgres import database as database
from test_mobile_postgres import provisioned as provisioned

from orderfit_mobile.api.main import create_app
from orderfit_mobile.applink.client import ApplinkClient
from orderfit_mobile.services.pro_sms import dispatch_alert

pytestmark = pytest.mark.skipif(
    os.environ.get("ORDERFIT_MOBILE_TEST_DOCKER") != "1",
    reason="Set ORDERFIT_MOBILE_TEST_DOCKER=1 for disposable PostgreSQL",
)


def test_pro_sms_from_confirmed_events_and_carrier_callbacks(
    database, provisioned, mock_applink_server
):
    admin, runtime_url = database
    _, data = provisioned
    activation = uuid4()
    subscriber = "tel:8801959979376"
    with admin.begin() as db:
        db.execute(
            text("""
                INSERT INTO mobile.applink_otp_attempt (
                    attempt_id, business_id, user_id, command_key, request_digest, subscriber_id,
                    msisdn_display, consent_text, expires_at
                ) VALUES (:id, :business, :owner, :id, ''::bytea, :subscriber,
                          'masked', 'Synthetic consent', now())
            """),
            {**data, "id": activation, "subscriber": subscriber},
        )
        db.execute(
            text("""
                INSERT INTO mobile.applink_subscription (
                    business_id, state, subscriber_id, activation_id, consented_by,
                    consented_at, confirmed_at
                ) VALUES (:business, 'REGISTERED', :subscriber, :id, :owner, now(), now())
            """),
            {**data, "id": activation, "subscriber": subscriber},
        )

    setup = _setup_evaluated_order(admin, provisioned)
    client = setup["client"]
    headers = setup["owner_headers"]
    order_path = f"/api/v1/businesses/{data['business']}/orders/{setup['order']['id']}"
    review = setup["review"]
    expected = {
        "expected_version": review["version"],
        "expected_input_version": review["input_version"],
        "expected_financial_revision": review["financial_revision"],
    }
    eval_headers = headers | {"Idempotency-Key": str(uuid4())}
    evaluation_request = {**expected, "snapshot_id": setup["snapshot"]["snapshot_id"]}
    responses = [
        client.post(order_path + "/evaluations", headers=eval_headers, json=evaluation_request)
        for _ in range(2)
    ]
    assert [response.status_code for response in responses] == [202, 202]
    assert responses[0].json()["evaluation_id"] == responses[1].json()["evaluation_id"]
    option = next(
        o
        for o in setup["evaluation"]["counter_terms"]
        if o["kind"] == "accept" and o["hard_feasible"]
    )
    bundle_request = {
        **expected,
        "evaluation_id": responses[0].json()["evaluation_id"],
        "option_key": option["option_key"],
        "recipient": "private-customer@example.com",
    }
    bundle_headers = headers | {"Idempotency-Key": str(uuid4())}
    bundles = [
        client.post(order_path + "/bundles", headers=bundle_headers, json=bundle_request)
        for _ in range(2)
    ]
    assert [response.status_code for response in bundles] == [201, 201]
    assert bundles[0].json()["id"] == bundles[1].json()["id"]

    later_bundle = client.post(
        order_path + "/bundles",
        headers=headers | {"Idempotency-Key": str(uuid4())},
        json=bundle_request,
    )
    assert later_bundle.status_code == 201

    settings = _settings_for_prefix(mock_applink_server).model_copy(
        update={"allowed_source_ips": ["127.0.0.1"]}
    )
    carrier = ApplinkClient(settings)
    runtime = create_engine(runtime_url, hide_parameters=True)
    app = create_app(applink_settings=settings)
    app.state.engine = runtime
    callbacks = TestClient(app, client=("127.0.0.1", 50000))

    def report(request_id, status, stamp):
        response = callbacks.post(
            DELIVERY_CALLBACK,
            json={
                "requestId": request_id,
                "destinationAddress": subscriber,
                "deliveryStatus": status,
                "timeStamp": stamp,
            },
        )
        assert response.json()["statusCode"] == "S1000"

    try:
        dispatch_alert(runtime, carrier)
        with admin.connect() as db:
            request_id = db.execute(
                text("""
                    SELECT request_id FROM mobile.applink_alert
                    WHERE business_id = :business AND kind = 'breach' AND submission = 'submitted'
                """),
                data,
            ).scalar_one()
            assert (
                db.execute(text("SELECT count(*) FROM mobile.applink_delivery_report")).scalar()
                == 0
            )

        report(request_id, "DELIVRD", "20261127133000")
        report(request_id, "DELIVRD", "20261127133000")
        report(request_id, "ACCEPTD", "20261127133100")
        report(request_id, "UNDELIV", "20261127132900")

        # Keep the validating HTTP mock, which otherwise reuses one sample request ID.
        class ApprovalCarrier(ApplinkClient):
            def send_sms(self, request, *, preserve_addresses=False):
                response = super().send_sms(request, preserve_addresses=preserve_addresses)
                return response.model_copy(update={"requestId": "mock-approval"})

        class SlowCarrier(ApplinkClient):
            def send_sms(self, request, *, preserve_addresses=False):
                entered.set()
                assert release.wait(timeout=5)
                response = super().send_sms(request, preserve_addresses=preserve_addresses)
                rejected = response.destinationResponses[0].model_copy(
                    update={"statusCode": "E1317"}
                )
                return response.model_copy(
                    update={"requestId": "mock-rejected", "destinationResponses": [rejected]}
                )

        # The evaluation was queued before the bundles.
        dispatch_alert(runtime, ApplinkClient(_settings_for_prefix(mock_applink_server, "timeout")))
        report("mock-approval", "ACCEPTED", "20261127133000")
        dispatch_alert(runtime, ApprovalCarrier(settings))

        # A fourth event enters carrier I/O. A fifth is still queued when STOP arrives.
        fifth = client.post(
            order_path + "/bundles",
            headers=headers | {"Idempotency-Key": str(uuid4())},
            json=bundle_request,
        )
        assert fifth.status_code == 201
        entered, release = Event(), Event()
        stop = {
            "applicationId": settings.app_id,
            "sourceAddress": subscriber,
            "requestId": uuid4().hex,
            "message": "STOP",
        }
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(
                dispatch_alert,
                runtime,
                SlowCarrier(settings),
            )
            try:
                assert entered.wait(timeout=5)
                assert callbacks.post(SMS_MO_CALLBACK, json=stop).status_code == 200
            finally:
                release.set()
            pending.result(timeout=5)
        dispatch_alert(runtime, carrier)
        dispatch_alert(runtime, carrier)

        status_source = "tel:masked-SMS-42"
        status = {
            **stop,
            "requestId": uuid4().hex,
            "message": "orderfit STATUS",
            "sourceAddress": status_source,
        }
        for _ in range(2):
            assert callbacks.post(SMS_MO_CALLBACK, json=status).status_code == 200

        with admin.connect() as db:
            rows = db.execute(
                text(
                    "SELECT kind, submission FROM mobile.applink_alert "
                    "WHERE business_id = :business ORDER BY created_at"
                ),
                data,
            ).all()
            assert rows == [
                ("breach", "submitted"),
                ("evaluation", "uncertain"),
                ("approval", "submitted"),
                ("approval", "failed"),
                ("approval", "suppressed"),
            ]
            assert (
                db.execute(
                    text(
                        "SELECT status FROM mobile.applink_delivery_report "
                        "WHERE request_id = :request"
                    ),
                    {"request": request_id},
                ).scalar_one()
                == "DELIVERED"
            )

            assert (
                db.execute(
                    text("""
                SELECT r.status FROM mobile.applink_alert AS a
                JOIN mobile.applink_delivery_report AS r USING (request_id)
                WHERE a.request_id = 'mock-approval' AND a.submission = 'submitted'
            """)
                ).scalar_one()
                == "ACCEPTED"
            )

        with urllib.request.urlopen(mock_applink_server + "/__report", timeout=2) as result:
            records = json.load(result)
        assert all(entry["verdict"] == "OK" for entry in records)
        sent = [json.loads(entry["body"]) for entry in records if entry["service"] == "sms-send"]
        assert [message["message"] for message in sent] == [
            "OrderFit: A reserve breach needs attention. Sign in to OrderFit to review it.",
            "OrderFit: An evaluation is ready. Sign in to OrderFit to review it.",
            "OrderFit: An approval needs attention. Sign in to OrderFit to review it.",
            "OrderFit: An approval needs attention. Sign in to OrderFit to review it.",
        ]
        assert [message["destinationAddresses"] for message in sent] == [
            [subscriber],
            [subscriber],
            [subscriber],
            [subscriber],
        ]
        assert [message.get("deliveryStatusRequest") for message in sent] == ["1", "1", "1", "1"]
        assert status_source not in [item for row in sent for item in row["destinationAddresses"]]
    finally:
        runtime.dispose()
