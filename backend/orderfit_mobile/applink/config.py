"""Applink settings: server-side credentials, endpoint URLs, and commercial pricing."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import StrEnum
from urllib.parse import urlsplit

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

OFFICIAL_SMS_SEND = "https://api.applink.com.bd/sms/send"


def allows_direct_sms(url: str | None) -> bool:
    """Permit the official SMS endpoint, or loopback HTTP for the official mock.

    HTTPS is one exact host and path. Userinfo, a query, a fragment, a backslash,
    or a percent-encoded character cannot retarget it. Loopback paths may end in
    ``/sms/send`` so mock prefixes such as ``/fail-E1317/sms/send`` still work.
    """
    if url is None or any(char.isspace() or ord(char) < 32 or char in "%\\" for char in url):
        return False
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname
    if (
        not host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or ".." in parts.path
        or port == 0
    ):
        return False
    path = parts.path.rstrip("/") or "/"
    if (
        parts.scheme == "https"
        and host == "api.applink.com.bd"
        and port in {None, 443}
        and path == "/sms/send"
    ):
        return True
    return (
        parts.scheme == "http"
        and host in {"127.0.0.1", "::1"}
        and (path == "/sms/send" or path.endswith("/sms/send"))
    )


class ApplinkService(StrEnum):
    SMS_SEND = "sms_send"
    USSD_SEND = "ussd_send"
    SUBSCRIPTION_SEND = "subscription_send"
    SUBSCRIPTION_QUERY_BASE = "subscription_query_base"
    SUBSCRIPTION_CHARGING_INFO = "subscription_charging_info"
    OTP_REQUEST = "otp_request"
    OTP_VERIFY = "otp_verify"
    CAAS_DEBIT = "caas_debit"
    CAAS_OTP_VERIFY = "caas_otp_verify"
    CAAS_BALANCE = "caas_balance"


class ApplinkSettings(BaseSettings):
    """Read from APPLINK_* environment variables. Server-side only."""

    model_config = SettingsConfigDict(
        env_prefix="APPLINK_",
        env_file=None,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_id: str | None = None
    password: SecretStr | None = None

    sms_send_url: str | None = None
    ussd_send_url: str | None = None
    subscription_send_url: str | None = None
    subscription_query_base_url: str | None = None
    subscription_charging_info_url: str | None = None
    otp_request_url: str | None = None
    otp_verify_url: str | None = None
    otp_replay_key: SecretStr | None = None
    # Separate 256-bit hex secrets embedded in callback URLs. Empty fails closed.
    callback_sms_mo_token: SecretStr | None = None
    callback_subscription_token: SecretStr | None = None
    callback_delivery_report_token: SecretStr | None = None
    caas_debit_url: str | None = None
    caas_otp_verify_url: str | None = None
    caas_balance_url: str | None = None

    # Optional static peer list. Empty does not reject a callback that already passed
    # forward-confirmed reverse DNS and its secret. A non-empty list still rejects
    # a peer that is absent. Host, Origin, and untrusted forwarding headers do not.
    allowed_source_ips: list[str] = []

    # Commercial disclosure settings (SD-01); "TBD" disables initiation in mobile routes.
    subscription_plan_name: str = "OrderFit Pro"
    subscription_amount_bdt: str = "TBD"
    subscription_frequency: str = "monthly"
    caas_report_amount_bdt: str = "TBD"

    # Optional certificate chain file for Applink TLS if host CA lacks an intermediate.
    ca_bundle_path: str | None = None

    # Outbound HTTP timeout. A timeout on charging is UNKNOWN, never retried blindly.
    timeout_seconds: float = 15.0

    # Financial alert SMS stays off unless an operator sets this for a test.
    # Process start does not send while this is false.
    sms_dispatch_enabled: bool = False
    # A per-part SMS price. The subscription amount is a different charge.
    sms_part_amount_bdt: str | None = None
    # Background unregister stays off unless an operator turns it on.
    cancellation_dispatch_enabled: bool = False

    def approved_sms_part_charge(self) -> bool:
        raw = (self.sms_part_amount_bdt or "").strip()
        if not raw or raw.upper() == "TBD":
            return False
        try:
            amount = Decimal(raw)
        except InvalidOperation:
            return False
        return amount > 0

    def url_for(self, service: ApplinkService) -> str | None:
        raw = getattr(self, f"{service.value}_url")
        if raw is None:
            return None
        cleaned = raw.strip().rstrip("/")
        return cleaned or None

    def is_enabled(self, service: ApplinkService) -> bool:
        pwd = self.password.get_secret_value().strip() if self.password is not None else ""
        return bool((self.app_id or "").strip() and pwd and self.url_for(service))

    def allows_direct_sms(self) -> bool:
        """True only for the official SMS host or the loopback mock."""
        return allows_direct_sms(self.sms_send_url)

    def has_secure_endpoint(self, service: ApplinkService) -> bool:
        raw = self.url_for(service)
        if not raw or not self.is_enabled(service) or not 0 < self.timeout_seconds <= 60:
            return False
        if any(char.isspace() or ord(char) < 32 for char in raw):
            return False
        try:
            url = urlsplit(raw)
            port = url.port
            if not url.hostname or url.username is not None or not url.path or port == 0:
                return False
            return url.scheme == "https" or (
                url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}
            )
        except ValueError:
            return False

    def validate_charging_pair(self) -> None:
        """Charging is two-step: require both debit and verify URLs or neither."""
        has_debit = bool(self.url_for(ApplinkService.CAAS_DEBIT))
        has_verify = bool(self.url_for(ApplinkService.CAAS_OTP_VERIFY))
        if has_debit != has_verify:
            raise RuntimeError(
                "[applink] Two-step CaaS requires BOTH APPLINK_CAAS_DEBIT_URL and "
                "APPLINK_CAAS_OTP_VERIFY_URL, or neither."
            )

    def enabled_services(self) -> list[str]:
        return sorted(s.value for s in ApplinkService if self.url_for(s))

    def describe_redacted(self) -> dict[str, object]:
        return {
            "applicationId": self.app_id or None,
            "password": "***redacted***" if self.password is not None else None,
            "callbackTokens": "configured"
            if any(
                secret is not None and secret.get_secret_value()
                for secret in (
                    self.callback_sms_mo_token,
                    self.callback_subscription_token,
                    self.callback_delivery_report_token,
                )
            )
            else "absent",
            "enabledServices": self.enabled_services(),
            "subscriptionAmountBdt": self.subscription_amount_bdt,
            "caasReportAmountBdt": self.caas_report_amount_bdt,
        }
