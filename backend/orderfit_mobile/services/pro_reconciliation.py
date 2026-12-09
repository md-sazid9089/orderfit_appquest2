"""Background reconciliation of subscriber-specific Applink state."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from orderfit_mobile.applink.client import ApplinkClient
from orderfit_mobile.applink.config import ApplinkService
from orderfit_mobile.services.decision_reports import process_report_settlements
from orderfit_mobile.services.pro_activation import PROVIDER_ERRORS
from orderfit_mobile.services.pro_cancellation import reconcile_cancellation
from orderfit_mobile.services.pro_sms import dispatch_alert

logger = logging.getLogger(__name__)
STATES = {"REGISTERED", "TRIAL", "REG_PENDING", "TEMPORARY_BLOCKED", "UNREGISTERED"}


def reconcile_subscriptions(engine: Engine, client: ApplinkClient) -> None:
    with engine.begin() as db:
        db.execute(text("SELECT mobile.applink_expire_signup()"))
        rows = (
            db.execute(text("SELECT * FROM mobile.applink_claim_reconciliation()")).mappings().all()
        )
    if not rows:
        return
    try:
        response = client.charging_info([row["subscriber_id"] for row in rows])
    except PROVIDER_ERRORS:
        logger.warning("Applink subscription lookup unavailable")
        return

    with engine.begin() as db:
        for row in rows:
            matches = [
                entry
                for entry in response.subscriberChargingInfo
                if entry.subscriberId == row["subscriber_id"]
            ]
            if len(matches) != 1 or matches[0].statusCode != "S1000":
                continue
            state = (matches[0].subscriptionStatus or "").strip().rstrip(".").upper()
            if state == "INITIAL":
                state = "REG_PENDING"
            if state in STATES:
                db.execute(
                    text("""
                    SELECT mobile.applink_apply_reconciliation(:business_id, :subscriber_id,
                                                               :lease, :state)
                """),
                    {**row, "state": state},
                )


@asynccontextmanager
async def subscription_reconciler(engine: Engine, client: ApplinkClient):
    stop = asyncio.Event()

    async def work() -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(process_report_settlements, engine)
                if client.settings.cancellation_dispatch_enabled:
                    await asyncio.to_thread(reconcile_cancellation, engine, client)
                if client.settings.has_secure_endpoint(ApplinkService.SUBSCRIPTION_CHARGING_INFO):
                    await asyncio.to_thread(reconcile_subscriptions, engine, client)
                if (
                    client.settings.sms_dispatch_enabled
                    and client.settings.has_secure_endpoint(ApplinkService.SMS_SEND)
                ):
                    try:
                        await asyncio.to_thread(dispatch_alert, engine, client)
                    except Exception as exc:
                        logger.warning(
                            "applink_sms_dispatch_failed error=%s", type(exc).__name__
                        )
            except SQLAlchemyError:
                logger.warning("Applink subscription reconciliation storage unavailable")
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except TimeoutError:
                pass

    job = asyncio.create_task(work())
    try:
        yield
    finally:
        stop.set()
        await job
