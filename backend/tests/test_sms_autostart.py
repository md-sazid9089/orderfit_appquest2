"""Process start must not send SMS unless the dispatch flag is on."""

from __future__ import annotations

import asyncio
from threading import Event

from orderfit_mobile.applink.callbacks import _STATUS_PATTERN, _STOP_PATTERN
from orderfit_mobile.applink.config import ApplinkSettings
from orderfit_mobile.services import pro_reconciliation
from orderfit_mobile.services.applink_service import safe_message_id
from orderfit_mobile.services.pro_cancellation import reconcile_cancellation
from orderfit_mobile.services.pro_reconciliation import subscription_reconciler


class _Settings:
    def __init__(self, *, enabled: bool) -> None:
        self.sms_dispatch_enabled = enabled
        self.cancellation_dispatch_enabled = False

    def has_secure_endpoint(self, service: object) -> bool:
        del service
        return self.sms_dispatch_enabled


class _Carrier:
    def __init__(self, *, enabled: bool) -> None:
        self.settings = _Settings(enabled=enabled)


def _run_once(carrier: _Carrier, monkeypatch, sent: list[str]) -> None:
    started = Event()
    monkeypatch.setattr(
        pro_reconciliation,
        "process_report_settlements",
        lambda engine: started.set(),
    )
    monkeypatch.setattr(pro_reconciliation, "reconcile_cancellation", lambda engine, client: None)
    monkeypatch.setattr(pro_reconciliation, "reconcile_subscriptions", lambda engine, client: None)
    monkeypatch.setattr(
        pro_reconciliation, "dispatch_alert", lambda engine, client: sent.append("sms")
    )

    async def once() -> None:
        async with subscription_reconciler(object(), carrier):
            assert await asyncio.to_thread(started.wait, 2)

    asyncio.run(once())


def test_process_start_does_not_send_sms_unless_enabled(monkeypatch):
    assert ApplinkSettings().sms_dispatch_enabled is False
    quiet: list[str] = []
    _run_once(_Carrier(enabled=False), monkeypatch, quiet)
    assert quiet == []
    monkeypatch.undo()
    enabled: list[str] = []
    _run_once(_Carrier(enabled=True), monkeypatch, enabled)
    assert enabled == ["sms"]


def test_sms_dispatch_failure_does_not_stop_settlement(monkeypatch):
    started = Event()
    monkeypatch.setattr(
        pro_reconciliation,
        "process_report_settlements",
        lambda engine: started.set(),
    )
    monkeypatch.setattr(pro_reconciliation, "reconcile_cancellation", lambda engine, client: None)
    monkeypatch.setattr(pro_reconciliation, "reconcile_subscriptions", lambda engine, client: None)

    def fail(engine, client) -> None:
        del engine, client
        raise RuntimeError("carrier down")

    monkeypatch.setattr(pro_reconciliation, "dispatch_alert", fail)

    async def once() -> None:
        async with subscription_reconciler(object(), _Carrier(enabled=True)):
            assert await asyncio.to_thread(started.wait, 2)

    asyncio.run(once())
    assert started.is_set()


def test_cancellation_worker_and_sms_price_stay_closed():
    calls: list[str] = []

    class _Quiet:
        settings = ApplinkSettings(subscription_amount_bdt="1.39", subscription_frequency="daily")

        def unregister(self, subscriber: str) -> None:
            calls.append(subscriber)

    reconcile_cancellation(object(), _Quiet())
    assert calls == []
    assert ApplinkSettings().approved_sms_part_charge() is False
    priced = ApplinkSettings(sms_part_amount_bdt="0.50")
    assert priced.approved_sms_part_charge() is True
    assert ApplinkSettings(subscription_amount_bdt="1.39").approved_sms_part_charge() is False


def test_stop_words_and_message_ids():
    assert _STOP_PATTERN.fullmatch("OFF")
    assert _STOP_PATTERN.fullmatch(" orderfit UNSUB ")
    assert _STOP_PATTERN.fullmatch("STOP")
    assert _STATUS_PATTERN.fullmatch(" status ")
    assert _STOP_PATTERN.fullmatch("STATUS") is None
    assert safe_message_id("101901031657410007") == "101901031657410007"
    assert safe_message_id("tel:8801959979376") is None
    assert safe_message_id("not an id") is None
