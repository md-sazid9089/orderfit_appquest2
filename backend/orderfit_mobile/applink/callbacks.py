"""Inbound Applink webhooks (/applink/callbacks/*): fast ACK, idempotent, secret-safe."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from orderfit_mobile.applink.callback_auth import authorize, peer_ip, redacted_callback_path
from orderfit_mobile.applink.client import ApplinkClient
from orderfit_mobile.applink.config import ApplinkService, ApplinkSettings
from orderfit_mobile.applink.models import (
    SmsDeliveryReportCallback,
    SmsMoCallback,
    SmsSendRequest,
    SubscriberNotificationCallback,
    UssdMoCallback,
    mask_address,
    to_tel_address,
)
from orderfit_mobile.applink.status import ACK_BODY
from orderfit_mobile.services.pro_cancellation import request_opt_out
from orderfit_mobile.services.pro_sms import STATUS_REPLY, is_reply_address

logger = logging.getLogger("orderfit_mobile.applink.callbacks")

router = APIRouter(prefix="/applink/callbacks", tags=["applink-callbacks"])

DELIVERY_STATUS = {
    "DELIVRD": "DELIVERED",
    "UNDELIV": "UNDELIVERABLE",
    "ACCEPTD": "ACCEPTED",
    "REJECTD": "REJECTED",
}

_STOP_PATTERN = re.compile(r"\s*(?:orderfit\s+)?(?:stop|unsub|off)\s*", re.IGNORECASE)
_STATUS_PATTERN = re.compile(r"\s*(?:orderfit\s+)?status\s*", re.IGNORECASE)
_REDACT_KEYS = frozenset(
    {
        "password",
        "otp",
        "referenceno",
        "requestcorrelator",
    }
)
# Soft per-peer callback budget. Exceeding it ACKs without processing (no 429 storm).
_CALLBACK_RATE_LIMIT = 120
_CALLBACK_RATE_WINDOW_SECONDS = 60.0


class _MemoryDedupe:
    """Fallback TTL deduplication used when running unit tests without PostgreSQL."""

    def __init__(self, ttl_seconds: int = 600) -> None:
        self._ttl = ttl_seconds
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def try_claim(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            for k, exp in list(self._seen.items()):
                if exp <= now:
                    del self._seen[k]
            if key in self._seen:
                return False
            self._seen[key] = now + self._ttl
            return True


class _MemoryRateLimit:
    """Process-local sliding window used when no shared rate store is configured."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        self._limit = limit
        self._window = window_seconds
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        floor = now - self._window
        with self._lock:
            bucket = [stamp for stamp in self._hits.get(key, []) if stamp > floor]
            if len(bucket) >= self._limit:
                self._hits[key] = bucket
                return False
            bucket.append(now)
            self._hits[key] = bucket
            return True


_memory_dedupe = _MemoryDedupe()
_memory_rate_limit = _MemoryRateLimit(_CALLBACK_RATE_LIMIT, _CALLBACK_RATE_WINDOW_SECONDS)
_memory_ussd_sessions: dict[str, str] = {}


def _ack() -> JSONResponse:
    return JSONResponse(ACK_BODY, status_code=200)


def _settings(request: Request) -> ApplinkSettings:
    s = getattr(request.app.state, "applink_settings", None)
    return s if isinstance(s, ApplinkSettings) else ApplinkSettings()


def _client(request: Request, settings: ApplinkSettings) -> ApplinkClient:
    c = getattr(request.app.state, "applink_client", None)
    return c if isinstance(c, ApplinkClient) else ApplinkClient(settings)


def _engine(request: Request) -> Engine | None:
    return getattr(request.app.state, "engine", None)


def _production_host() -> bool:
    return os.environ.get("RENDER", "").strip().lower() in {"1", "true", "yes"}


def _is_allowed_source(
    request: Request, settings: ApplinkSettings, *, require_allowlist: bool = False
) -> bool:
    """A non-empty static list still restricts the peer.

    Callback routes call this only after forward-confirmed reverse DNS and the
    matching secret succeed. An empty list then adds nothing: those two checks
    already failed closed. A populated list still rejects a peer that is absent.
    """
    peer = request.client.host if request.client else ""
    if settings.allowed_source_ips:
        allowed = peer in settings.allowed_source_ips
        reason = "source_not_allowed"
    elif require_allowlist:
        return True
    else:
        allowed = not _production_host()
        reason = "allowlist_empty"
    if not allowed:
        # Still ACKed by callers (S1000); log so a silently dropped delivery is diagnosable.
        logger.warning(
            "applink_callback_rejected path=%s peer=%s reason=%s",
            redacted_callback_path(request.url.path),
            peer or "unknown",
            reason,
        )
    return allowed


def _reject(request: Request, reason: str) -> None:
    logger.warning(
        "applink_callback_rejected path=%s peer=%s reason=%s",
        redacted_callback_path(request.url.path),
        peer_ip(request) or "unknown",
        reason,
    )


def _accepted(request: Request, kind: str) -> None:
    logger.info(
        "applink_callback_accepted path=%s peer=%s kind=%s",
        redacted_callback_path(request.url.path),
        peer_ip(request) or "unknown",
        kind,
    )


def _callback_authorized(
    request: Request, settings: ApplinkSettings, kind: str, token: str
) -> bool:
    reason = authorize(request, settings, kind, token)
    if reason is not None:
        _reject(request, reason)
        return False
    return True


def _callback_rate_ok(request: Request) -> bool:
    peer = request.client.host if request.client else "unknown"
    path = request.url.path
    return _memory_rate_limit.allow(f"{peer}:{path}")


def _is_our_app(app_id: Any, settings: ApplinkSettings) -> bool:
    configured = (settings.app_id or "").strip()
    if not configured:
        return True
    return str(app_id or "").strip() == configured


def redact_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Strip secrets and carrier identifiers before anything logs or persists the body."""
    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        if str(key).replace("_", "").lower() in _REDACT_KEYS:
            continue
        cleaned[key] = value
    return cleaned


async def _read_json_dict(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _claim_webhook(
    engine: Engine | None, kind: str, key: str, payload: dict[str, Any], *, durable: bool = False
) -> bool:
    if engine is None:
        if durable:
            raise SQLAlchemyError("Webhook storage is unavailable")
        return _memory_dedupe.try_claim(f"{kind}:{key}")
    try:
        with engine.begin() as db:
            claimed = db.execute(
                text(
                    "SELECT mobile.record_applink_webhook(:id, :kind, :key,"
                    " CAST(:payload AS jsonb))"
                ),
                {
                    "id": uuid4(),
                    "kind": kind,
                    "key": key,
                    "payload": json.dumps(payload),
                },
            ).scalar_one()
        return bool(claimed)
    except SQLAlchemyError:
        if durable:
            raise
        logger.exception("applink_webhook_claim_error kind=%s", kind)
        return False


def _finish_webhook(
    engine: Engine | None, kind: str, key: str, status: str, error: str | None = None
) -> None:
    if engine is None:
        return
    try:
        with engine.begin() as db:
            db.execute(
                text("SELECT mobile.mark_applink_webhook(:kind, :key, :status, :err)"),
                {"kind": kind, "key": key, "status": status, "err": error},
            )
    except Exception:
        logger.exception("applink_webhook_mark_error kind=%s", kind)


def _dispatch_job(
    engine: Engine | None,
    client: ApplinkClient,
    kind: str,
    key: str,
    payload: dict[str, Any],
) -> None:
    try:
        if kind == "sms_mo":
            _handle_sms_mo(engine, client, SmsMoCallback.model_validate(payload))
        elif kind == "ussd":
            _handle_ussd(engine, client, UssdMoCallback.model_validate(payload))
        _finish_webhook(engine, kind, key, "PROCESSED")
    except Exception as exc:
        logger.warning("applink_webhook_job_failed kind=%s error=%s", kind, type(exc).__name__)
        _finish_webhook(engine, kind, key, "FAILED", type(exc).__name__)


def _handle_sms_mo(engine: Engine | None, client: ApplinkClient, cb: SmsMoCallback) -> None:
    msg = cb.message or ""
    source = cb.sourceAddress or ""
    masked = mask_address(source)
    if engine is not None:
        with engine.begin() as db:
            db.execute(
                text("SELECT mobile.record_applink_sms_event(:id, 'MO', :req_id, :masked, NULL)"),
                {"id": uuid4(), "req_id": cb.requestId, "masked": masked},
            )
    if is_reply_address(source) and _STATUS_PATTERN.fullmatch(msg):
        if _status_reply_allowed(engine, client, source):
            client.send_sms(
                SmsSendRequest(message=STATUS_REPLY, destinationAddresses=[source]),
                preserve_addresses=True,
            )
        else:
            logger.info("applink_sms_status_not_sent reason=not_eligible")


def _status_reply_allowed(engine: Engine | None, client: ApplinkClient, source: str) -> bool:
    if engine is None or not client.settings.approved_sms_part_charge():
        return False
    if not client.settings.has_secure_endpoint(ApplinkService.SMS_SEND):
        return False
    with engine.begin() as db:
        allowed = db.execute(
            text("""
                SELECT 1
                  FROM mobile.applink_subscription
                 WHERE state IN ('REGISTERED', 'TRIAL')
                   AND subscriber_id = :source
                   AND consented_at IS NOT NULL
            """),
            {"source": source},
        ).scalar_one_or_none()
    return allowed is not None


def _handle_sms_dlr(engine: Engine, cb: SmsDeliveryReportCallback) -> None:
    status = (cb.deliveryStatus or "").strip().upper()
    status = DELIVERY_STATUS.get(status, status)
    # Codes outside this set, including E1951, stay unresolved. They are not delivery.
    if status not in {
        "DELIVERED",
        "EXPIRED",
        "DELETED",
        "UNDELIVERABLE",
        "ACCEPTED",
        "UNKNOWN",
        "REJECTED",
    }:
        return
    stamp = cb.timeStamp or ""
    formats = {10: "%y%m%d%H%M", 12: "%y%m%d%H%M%S", 14: "%Y%m%d%H%M%S"}
    if not stamp.isascii() or not stamp.isdigit() or len(stamp) not in formats:
        return
    try:
        reported_at = datetime.strptime(stamp, formats[len(stamp)])
    except ValueError:
        return
    try:
        destination = to_tel_address(cb.destinationAddress or "")
    except ValueError:
        destination = None
    with engine.begin() as db:
        # 0037–0039 do not install this function. Those databases keep the older
        # report write. A direct-SMS command still requires the destination to
        # match the consented subscriber, whether the report names requestId or
        # messageId. A masked or other unconfirmed destination is not delivery.
        target_fn = db.execute(
            text("SELECT to_regprocedure('mobile.applink_sms_delivery_target(text,text)')")
        ).scalar_one()
        if target_fn:
            target = db.execute(
                text("SELECT mobile.applink_sms_delivery_target(:request, :destination)"),
                {"request": cb.requestId, "destination": destination},
            ).scalar_one()
        else:
            target = cb.requestId
        if not target:
            return
        db.execute(
            text("SELECT mobile.applink_record_delivery(:request, :status, :reported_at)"),
            {"request": target, "status": status, "reported_at": reported_at},
        )


def _set_ussd_node(engine: Engine | None, session_id: str, source: str, node: str) -> None:
    if engine is None:
        _memory_ussd_sessions[session_id] = node
        return
    with engine.begin() as db:
        db.execute(
            text("SELECT mobile.upsert_applink_ussd_session(:sid, :src, :node, 120)"),
            {"sid": session_id, "src": source, "node": node},
        )


def _get_ussd_node(engine: Engine | None, session_id: str) -> str | None:
    if engine is None:
        return _memory_ussd_sessions.get(session_id)
    with engine.begin() as db:
        return db.execute(
            text("SELECT mobile.read_applink_ussd_session(:sid)"),
            {"sid": session_id},
        ).scalar_one_or_none()


def _end_ussd_node(engine: Engine | None, session_id: str) -> None:
    if engine is None:
        _memory_ussd_sessions.pop(session_id, None)
        return
    with engine.begin() as db:
        db.execute(
            text("SELECT mobile.delete_applink_ussd_session(:sid)"),
            {"sid": session_id},
        )


def _handle_ussd(engine: Engine | None, client: ApplinkClient, cb: UssdMoCallback) -> None:
    """USSD stays disabled until Banglalink assigns a shortcode. Do not send a menu."""
    del engine, client, cb



# ---- HTTP Webhook Endpoints --------------------------------------------------------------


def _record_sms_opt_out(engine: Engine, key: str, source: str) -> None:
    with engine.begin() as db:
        values = {"id": uuid4(), "kind": "sms_mo", "key": key, "masked": mask_address(source)}
        claimed = db.execute(
            text("""
                SELECT mobile.record_applink_webhook(:id, :kind, :key, '{}'::jsonb)
            """),
            values,
        ).scalar_one()
        if claimed:
            request_opt_out(db, source)
            db.execute(
                text("SELECT mobile.record_applink_sms_event(:id, 'MO', :key, :masked, NULL)"),
                {**values, "id": uuid4()},
            )
            db.execute(
                text("SELECT mobile.mark_applink_webhook(:kind, :key, 'PROCESSED', NULL)"),
                values,
            )


@router.post("/sms/mo")
async def sms_mo_legacy(request: Request) -> JSONResponse:
    if not _callback_rate_ok(request):
        return _ack()
    _reject(request, "legacy_route")
    return _ack()


@router.post("/sms/mo/{token}")
async def sms_mo(token: str, request: Request, background: BackgroundTasks) -> JSONResponse:
    settings = _settings(request)
    if not _callback_rate_ok(request):
        _reject(request, "rate_limited")
        return _ack()
    if not _callback_authorized(request, settings, "sms_mo", token):
        return _ack()
    if not _is_allowed_source(request, settings, require_allowlist=True):
        return _ack()
    raw = await _read_json_dict(request)
    if not raw or not _is_our_app(raw.get("applicationId"), settings):
        _reject(request, "application_rejected")
        return _ack()
    body = redact_payload(raw)
    key, message = body.get("requestId"), body.get("message")
    if not isinstance(key, str) or not 0 < len(key) <= 200 or not isinstance(message, str):
        _reject(request, "payload_rejected")
        return _ack()
    engine = _engine(request)
    if _STOP_PATTERN.fullmatch(message):
        source = body.get("sourceAddress")
        if not settings.app_id or not isinstance(source, str):
            _reject(request, "source_rejected")
            return _ack()
        try:
            if engine is None:
                raise SQLAlchemyError("Opt-out storage is unavailable")
            await run_in_threadpool(_record_sms_opt_out, engine, key, source)
        except SQLAlchemyError:
            _reject(request, "storage_unavailable")
            return JSONResponse(
                {"statusCode": "E1603", "statusDetail": "Temporarily unavailable"}, 503
            )
        _accepted(request, "sms_mo_stop")
        return _ack()
    source = body.get("sourceAddress")
    if (
        not settings.app_id
        or not _STATUS_PATTERN.fullmatch(message)
        or not isinstance(source, str)
        or not is_reply_address(source)
    ):
        logger.info("applink_sms_mo_ignored request_id=%s reason=unsupported_command", key)
        _accepted(request, "sms_mo_ignored")
        return _ack()
    try:
        claimed = await run_in_threadpool(
            _claim_webhook, engine, "sms_mo", key, {"command": "STATUS"}, durable=True
        )
    except SQLAlchemyError:
        _reject(request, "storage_unavailable")
        return JSONResponse({"statusCode": "E1603", "statusDetail": "Temporarily unavailable"}, 503)
    if not claimed:
        _accepted(request, "sms_mo_duplicate")
        return _ack()
    logger.info(
        "applink_sms_mo request_id=%s from=%s", key, mask_address(body.get("sourceAddress"))
    )
    background.add_task(_dispatch_job, engine, _client(request, settings), "sms_mo", key, body)
    _accepted(request, "sms_mo_status")
    return _ack()


@router.post("/sms/delivery-report")
async def sms_delivery_report_legacy(request: Request) -> JSONResponse:
    if not _callback_rate_ok(request):
        return _ack()
    _reject(request, "legacy_route")
    return _ack()


@router.post("/sms/delivery-report/{token}")
async def sms_delivery_report(token: str, request: Request) -> JSONResponse:
    settings = _settings(request)
    if not _callback_rate_ok(request):
        _reject(request, "rate_limited")
        return _ack()
    if not _callback_authorized(request, settings, "sms_delivery_report", token):
        return _ack()
    if not settings.app_id or not _is_allowed_source(request, settings, require_allowlist=True):
        return _ack()
    raw = await _read_json_dict(request)
    if not raw or ("applicationId" in raw and not _is_our_app(raw["applicationId"], settings)):
        _reject(request, "application_rejected")
        return _ack()
    report = SmsDeliveryReportCallback.model_validate(
        {key: value for key, value in raw.items() if isinstance(value, str)}
    )
    if not report.requestId or not 0 < len(report.requestId.strip()) <= 200:
        _reject(request, "payload_rejected")
        return _ack()
    engine = _engine(request)
    try:
        if engine is None:
            raise SQLAlchemyError("Delivery report storage is unavailable")
        await run_in_threadpool(_handle_sms_dlr, engine, report)
    except SQLAlchemyError:
        _reject(request, "storage_unavailable")
        return JSONResponse({"statusCode": "E1603", "statusDetail": "Temporarily unavailable"}, 503)
    _accepted(request, "sms_dlr")
    return _ack()


@router.post("/ussd")
async def ussd_mo(request: Request, background: BackgroundTasks) -> JSONResponse:
    del background
    if not _callback_rate_ok(request):
        return _ack()
    _reject(request, "ussd_disabled")
    return _ack()


def _canonical_stamp(value: str) -> str:
    """Compare 10-, 12-, and 14-digit AppLink timestamps on one scale.

    A 10-digit value is yyMMddHHmm and a 12-digit value is yyMMddHHmmss. Prefixing
    ``20`` is valid for the years this integration records. A 14-digit value is
    already yyyyMMddHHmmss.
    """
    if len(value) == 10:
        return "20" + value + "00"
    if len(value) == 12:
        return "20" + value
    return value


def _record_subscription_notification(engine: Engine, body: SubscriberNotificationCallback) -> None:
    payload = body.model_dump(exclude_none=True)
    identity = json.dumps([body.subscriberId, body.status, body.timeStamp], separators=(",", ":"))
    values = {
        "id": uuid4(),
        "kind": "subscription_notification",
        "key": sha256(identity.encode()).hexdigest(),
        "payload": json.dumps(payload),
        "subscriber": body.subscriberId,
        "stamp": _canonical_stamp(body.timeStamp),
    }
    with engine.begin() as db:
        claimed = db.execute(
            text("""
            SELECT mobile.record_applink_webhook(:id, :kind, :key, CAST(:payload AS jsonb))
        """),
            values,
        ).scalar_one()
        if claimed and body.status == "UNREGISTERED":
            db.execute(
                text("SELECT mobile.applink_note_unregistered(:subscriber, :stamp)"),
                values,
            )
        elif claimed:
            db.execute(text("SELECT mobile.applink_schedule_reconciliation(:subscriber)"), values)
        if claimed:
            db.execute(
                text("""
                SELECT mobile.mark_applink_webhook(:kind, :key, 'PROCESSED', NULL)
            """),
                values,
            )


@router.post("/subscription/notification")
async def subscriber_notification_legacy(request: Request) -> JSONResponse:
    if not _callback_rate_ok(request):
        return _ack()
    _reject(request, "legacy_route")
    return _ack()


@router.post("/subscription/notification/{token}")
async def subscriber_notification(token: str, request: Request) -> JSONResponse:
    settings = _settings(request)
    if not _callback_rate_ok(request):
        return _ack()
    if not _callback_authorized(request, settings, "subscription_notification", token):
        return _ack()
    # The subscription password stays required. A non-empty IP list stays required.
    if not _is_allowed_source(request, settings, require_allowlist=True):
        return _ack()
    raw = await _read_json_dict(request)
    if not raw:
        return _ack()
    supplied = raw.pop("password", None)
    expected = settings.password.get_secret_value() if settings.password else ""
    if (
        not settings.app_id
        or raw.get("applicationId") != settings.app_id.strip()
        or not expected
        or not isinstance(supplied, str)
        or not compare_digest(
            sha256(supplied.encode()).digest(), sha256(expected.encode()).digest()
        )
    ):
        _reject(request, "subscription_auth")
        return _ack()
    subscriber, state, when = (raw.get(field) for field in ("subscriberId", "status", "timeStamp"))
    if not isinstance(subscriber, str) or not re.fullmatch(r"tel:[^\s]{1,200}", subscriber):
        return _ack()
    if not isinstance(state, str) or state.rstrip(".") not in {
        "INITIAL",
        "REG_PENDING",
        "REGISTERED",
        "TRIAL",
        "TEMPORARY_BLOCKED",
        "UNREGISTERED",
    }:
        return _ack()
    if not isinstance(when, str) or not re.fullmatch(r"(?:[0-9]{10}|[0-9]{12}|[0-9]{14})", when):
        return _ack()
    event = SubscriberNotificationCallback(
        applicationId=settings.app_id,
        subscriberId=subscriber,
        status=state.rstrip("."),
        timeStamp=when,
    )
    engine = _engine(request)
    if engine is None:
        return JSONResponse({"statusCode": "E1603", "statusDetail": "Temporarily unavailable"}, 503)
    try:
        await run_in_threadpool(_record_subscription_notification, engine, event)
    except SQLAlchemyError:
        logger.warning("Applink subscription notification storage unavailable")
        return JSONResponse({"statusCode": "E1603", "statusDetail": "Temporarily unavailable"}, 503)
    return _ack()


@router.post("/caas/notification")
async def charging_notification(request: Request, background: BackgroundTasks) -> JSONResponse:
    del background
    if not _callback_rate_ok(request):
        return _ack()
    _reject(request, "caas_disabled")
    return _ack()
