"""Direct SMS on a disposable database upgraded through 0041.

The named upgrade applies 0036, 0040, and 0041_mobile_carrier_stop.
It does not apply 0037, 0038, or 0039.
"""

from __future__ import annotations

import json
import os
import urllib.request
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_applink import (
    DELIVERY_CALLBACK,
    SMS_MO_CALLBACK,
    SUBSCRIPTION_CALLBACK,
    _settings_for_prefix,
)
from test_applink import mock_applink_server as mock_applink_server
from test_mobile_postgres import mobile_database_at_revision, signin

from orderfit_mobile.api.main import create_app
from orderfit_mobile.config import Settings
from orderfit_mobile.services.identity import PASSWORDS

pytestmark = pytest.mark.skipif(
    os.environ.get("ORDERFIT_MOBILE_TEST_DOCKER") != "1",
    reason="Set ORDERFIT_MOBILE_TEST_DOCKER=1 for disposable PostgreSQL",
)

ALERT = "/api/v1/applink/alerts/sms"
VERIFY = "/api/v1/applink/subscription/verify"
ONLY_0041 = "0041_mobile_carrier_stop"
SUBSCRIBER = "tel:8801959979376"
MESSAGE = "OrderFit: A reserve breach needs attention."


def _services(base: str) -> list[str]:
    with urllib.request.urlopen(f"{base}/__report", timeout=2) as response:
        records = json.load(response)
    return [entry.get("service", "") for entry in records]


def _sms_bodies(base: str) -> list[dict]:
    with urllib.request.urlopen(f"{base}/__report", timeout=2) as response:
        rows = json.load(response)
    return [json.loads(row["body"]) for row in rows if row["service"] == "sms-send"]


def test_sms_only_revision_sends_and_keeps_delivery(mock_applink_server):
    with mobile_database_at_revision(ONLY_0041) as (admin, runtime_url):
        owner = uuid4()
        business = uuid4()
        password = "synthetic-test-password"
        email = f"{owner.hex}@example.com"
        with admin.begin() as db:
            versions = (
                db.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
            )
            assert versions == [ONLY_0041]
            assert db.execute(text("SELECT to_regclass('mobile.applink_sms_command')")).scalar_one()
            assert db.execute(
                text("SELECT to_regprocedure('mobile.applink_claim_sms_attempt(uuid,uuid)')")
            ).scalar_one()
            assert (
                db.execute(
                    text("SELECT to_regclass('mobile.applink_subscription_check')")
                ).scalar_one()
                is None
            )
            assert (
                db.execute(
                    text("SELECT to_regprocedure('mobile.applink_note_unregistered(text)')")
                ).scalar_one()
                is None
            )
            assert (
                db.execute(
                    text("SELECT to_regprocedure('mobile.applink_note_unregistered(text,text)')")
                ).scalar_one()
                is not None
            )
            db.execute(
                text("""
                INSERT INTO mobile.app_user (id, email, password_hash)
                VALUES (:owner, :email, :password)
                """),
                {"owner": owner, "email": email, "password": PASSWORDS.hash(password)},
            )
            db.execute(
                text("""
                INSERT INTO mobile.business (
                    id, name, records_complete_through,
                    records_coverage_recorded_by, records_coverage_recorded_at
                ) VALUES (:business, 'SMS only', DATE '2099-12-31', :owner, now())
                """),
                {"business": business, "owner": owner},
            )
            db.execute(
                text("INSERT INTO mobile.membership VALUES (:owner, :business, 'owner')"),
                {"owner": owner, "business": business},
            )
        data = {"email": email, "password": password, "owner": owner, "business": business}
        settings = _settings_for_prefix(mock_applink_server)
        before = len(_sms_bodies(mock_applink_server))
        with TestClient(create_app(Settings(database_url=runtime_url), settings)) as client:
            session = signin(client, data)
            headers = {**session, "X-Business-Id": str(business), "Idempotency-Key": str(uuid4())}
            refused = client.post(ALERT, headers=headers, json={"message": MESSAGE})
            assert refused.status_code == 409
            assert refused.json()["error"]["code"] == "SUBSCRIBER_NOT_CONSENTED"
            assert len(_sms_bodies(mock_applink_server)) == before

            with admin.begin() as db:
                db.execute(
                    text("""
                    INSERT INTO mobile.applink_subscription (
                        business_id, state, subscriber_id, consented_by, consented_at, confirmed_at
                    ) VALUES (
                        :business, 'REGISTERED', :subscriber, :owner,
                        clock_timestamp(), clock_timestamp()
                    )
                    """),
                    {**data, "subscriber": SUBSCRIBER},
                )
            sent = client.post(ALERT, headers=headers, json={"message": MESSAGE})
            assert sent.status_code == 200, sent.text
            body = sent.json()
            assert body["accepted"] is True
            assert body["delivery_confirmed"] is False
            replay = client.post(
                ALERT,
                headers={**headers, "Idempotency-Key": headers["Idempotency-Key"]},
                json={"message": MESSAGE},
            )
            assert replay.status_code == 200
            assert replay.json()["request_id"] == body["request_id"]
            conflict = client.post(
                ALERT,
                headers=headers,
                json={"message": "A different alert"},
            )
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

            with admin.begin() as db:
                db.execute(
                    text("""
                    INSERT INTO mobile.applink_sms_attempt (id, business_id, user_id)
                    SELECT gen_random_uuid(), :business, :owner
                      FROM generate_series(1, 4)
                    """),
                    data,
                )
            limited = client.post(
                ALERT,
                headers={
                    **session,
                    "X-Business-Id": str(business),
                    "Idempotency-Key": str(uuid4()),
                },
                json={"message": MESSAGE},
            )
            assert limited.status_code == 429
            assert limited.json()["error"]["code"] == "APPLINK_RATE_LIMIT"

            report = client.post(
                DELIVERY_CALLBACK,
                json={
                    "requestId": body["request_id"],
                    "destinationAddress": SUBSCRIBER,
                    "deliveryStatus": "DELIVRD",
                    "timeStamp": "20261208120000",
                },
            )
            assert report.status_code == 200
            assert report.json()["statusCode"] == "S1000"
            unknown = client.post(
                DELIVERY_CALLBACK,
                json={
                    "requestId": body["request_id"],
                    "destinationAddress": SUBSCRIBER,
                    "deliveryStatus": "E1951",
                    "timeStamp": "20261208120100",
                },
            )
            assert unknown.status_code == 200
            other = client.post(
                DELIVERY_CALLBACK,
                json={
                    "requestId": f"dlr-{uuid4().hex}",
                    "destinationAddress": SUBSCRIBER,
                    "deliveryStatus": "E1951",
                    "timeStamp": "20261208120200",
                },
            )
            assert other.status_code == 200

            charging = _services(mock_applink_server).count("subscription-charging-info")
            checked = client.post(
                VERIFY,
                headers={
                    **session,
                    "X-Business-Id": str(business),
                    "Idempotency-Key": str(uuid4()),
                },
                json={"msisdn": "01912345678"},
            )
            assert checked.status_code == 503
            assert checked.json()["error"]["code"] == "DATABASE_UNAVAILABLE"
            assert _services(mock_applink_server).count("subscription-charging-info") == charging

            status_count = len(_sms_bodies(mock_applink_server))
            status = client.post(
                SMS_MO_CALLBACK,
                json={
                    "applicationId": "APP_019222",
                    "sourceAddress": SUBSCRIBER,
                    "requestId": f"status-{uuid4().hex}",
                    "message": "STATUS",
                },
            )
            assert status.status_code == 200
            assert len(_sms_bodies(mock_applink_server)) == status_count

            notice = client.post(
                SUBSCRIPTION_CALLBACK,
                json={
                    "applicationId": "APP_019222",
                    "password": "test-secret-password",
                    "subscriberId": SUBSCRIBER,
                    "status": "UNREGISTERED",
                    "timeStamp": "20261208120000",
                },
            )
            assert notice.status_code == 200

        sent_bodies = _sms_bodies(mock_applink_server)[before:]
        assert len(sent_bodies) == 1
        assert sent_bodies[0]["destinationAddresses"] == [SUBSCRIBER]
        assert sent_bodies[0]["deliveryStatusRequest"] == "1"
        assert "+" not in sent_bodies[0]["destinationAddresses"][0]
        assert "sourceAddress" not in sent_bodies[0]
        with admin.begin() as db:
            status = db.execute(
                text("""
                SELECT status FROM mobile.applink_delivery_report
                 WHERE request_id = :request
                """),
                {"request": body["request_id"]},
            ).scalar_one()
            logged = db.execute(
                text("""
                SELECT delivery_status FROM mobile.applink_sms_log
                 WHERE business_id = :business AND request_id = :request AND direction = 'MT'
                """),
                {**data, "request": body["request_id"]},
            ).scalar_one()
            delivered = db.execute(
                text(
                    "SELECT count(*) FROM mobile.applink_delivery_report WHERE status = 'DELIVERED'"
                )
            ).scalar_one()
            state, cancel_attempted = db.execute(
                text("""
                    SELECT state, cancel_attempted
                      FROM mobile.applink_subscription
                     WHERE business_id = :business
                """),
                data,
            ).one()
            db.execute(
                text("""
                INSERT INTO mobile.applink_delivery_report (
                    request_id, status, reported_at, received_at
                ) VALUES (
                    'unmatched-old', 'DELIVERED', TIMESTAMP '2026-01-01 00:00:00',
                    clock_timestamp() - interval '2 days'
                )
                """),
            )
            db.execute(
                text("""
                UPDATE mobile.applink_delivery_report
                   SET received_at = clock_timestamp() - interval '2 days'
                 WHERE request_id = :request
                """),
                {"request": body["request_id"]},
            )
            db.execute(text("SELECT mobile.applink_prune_unmatched_delivery()"))
            kept = db.execute(
                text(
                    "SELECT status FROM mobile.applink_delivery_report WHERE request_id = :request"
                ),
                {"request": body["request_id"]},
            ).scalar_one()
            dropped = db.execute(
                text(
                    """
                    SELECT count(*) FROM mobile.applink_delivery_report
                     WHERE request_id = 'unmatched-old'
                    """
                )
            ).scalar_one()
        assert status == "DELIVERED"
        assert logged == "DELIVERED"
        assert delivered == 1
        assert state == "UNREGISTERED"
        assert cancel_attempted is False
        assert kept == "DELIVERED"
        assert dropped == 0
        added = _services(mock_applink_server)
        assert "subscription-send" not in added
        assert "otp-request" not in added
        assert "caas-debit" not in added
