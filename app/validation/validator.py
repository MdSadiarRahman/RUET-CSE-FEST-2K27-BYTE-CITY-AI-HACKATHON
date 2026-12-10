from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any, Dict, Optional, Set, Tuple

from app.schemas.events import (
    MONEY_TYPES,
    VALID_AGE_BANDS,
    VALID_ENTRY_MODES,
    VALID_EVENT_TYPES,
    VALID_RAILS,
    VALID_SEGMENTS,
    VALID_VERDICTS,
)

# Strictly YYYY-MM-DDTHH:MM:SS+06:00 (whole seconds, Bangladesh time)
TS_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    """Raised when an incoming request fails spec validation."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def is_strict_int(val: Any) -> bool:
    """Return True only for exact integer (not bool, not float)."""
    return type(val) is int


def is_strict_bool(val: Any) -> bool:
    return type(val) is bool


def is_strict_str(val: Any) -> bool:
    return type(val) is str


def parse_ts_strict(val: Any) -> datetime:
    """Validate and parse YYYY-MM-DDTHH:MM:SS+06:00 timestamp."""
    if not is_strict_str(val) or not TS_PATTERN.match(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        return datetime.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD") from exc


def parse_date_strict(val: Any) -> date:
    """Validate and parse YYYY-MM-DD date."""
    if not is_strict_str(val) or not DATE_PATTERN.match(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD") from exc


def _reject_json_constant(val: str) -> Any:
    raise ValueError(f"Non-standard JSON constant: {val}")


def parse_raw_json_object(raw_bytes: bytes) -> Dict[str, Any]:
    """Parse raw request bytes strictly as a JSON object."""
    try:
        text = raw_bytes.decode("utf-8")
        data = json.loads(text, parse_constant=_reject_json_constant)
    except Exception as exc:
        raise ValidationError(400, "MALFORMED_JSON") from exc
    if not isinstance(data, dict):
        raise ValidationError(400, "MALFORMED_JSON")
    return data


def _require_present(obj: Dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ValidationError(400, "MISSING_FIELD")
    return obj[key]


def _require_str(obj: Dict[str, Any], key: str, *, allow_empty: bool = False) -> str:
    val = _require_present(obj, key)
    if not is_strict_str(val):
        raise ValidationError(400, "INVALID_FIELD")
    if not allow_empty and len(val) == 0:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _require_int(obj: Dict[str, Any], key: str, *, min_value: int = 0) -> int:
    val = _require_present(obj, key)
    if not is_strict_int(val) or val < min_value:
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _require_dict(obj: Dict[str, Any], key: str) -> Dict[str, Any]:
    val = _require_present(obj, key)
    if not isinstance(val, dict):
        raise ValidationError(400, "INVALID_FIELD")
    return val


def _validate_customer(event: Dict[str, Any]) -> None:
    c = _require_dict(event, "customer")
    _require_str(c, "id")
    seg = _require_str(c, "segment")
    if seg not in VALID_SEGMENTS:
        raise ValidationError(400, "INVALID_FIELD")
    age_band = _require_str(c, "age_band")
    if age_band not in VALID_AGE_BANDS:
        raise ValidationError(400, "INVALID_FIELD")
    _require_int(c, "account_age_days", min_value=0)
    _require_int(c, "last_active_days", min_value=0)
    _require_int(c, "avg_monthly_out", min_value=0)
    _require_str(c, "home_geo", allow_empty=True)


def _validate_counterparty(event: Dict[str, Any]) -> None:
    cp = _require_dict(event, "counterparty")
    _require_str(cp, "account_id")
    _require_str(cp, "bank", allow_empty=True)
    _require_str(cp, "name", allow_empty=True)
    # Spec §7.6: first_seen may be date or null, but the key itself is required
    if "first_seen" not in cp:
        raise ValidationError(400, "MISSING_FIELD")
    if cp["first_seen"] is not None:
        parse_date_strict(cp["first_seen"])


def _validate_beneficiary(event: Dict[str, Any]) -> None:
    b = _require_dict(event, "beneficiary")
    _require_str(b, "account_id")
    _require_str(b, "bank", allow_empty=True)
    _require_str(b, "name", allow_empty=True)


def _validate_merchant(event: Dict[str, Any]) -> None:
    m = _require_dict(event, "merchant")
    _require_str(m, "id")
    _require_str(m, "category", allow_empty=True)
    _require_str(m, "country", allow_empty=True)


def _validate_optional_memo(event: Dict[str, Any]) -> None:
    if "memo" in event and event["memo"] is not None:
        if not is_strict_str(event["memo"]):
            raise ValidationError(400, "INVALID_FIELD")


def _validate_config(event: Dict[str, Any]) -> None:
    cfg = _require_dict(event, "config")
    ns = parse_ts_strict(_require_present(cfg, "night_start"))
    ne = parse_ts_strict(_require_present(cfg, "night_end"))
    if ne < ns:
        raise ValidationError(400, "INVALID_FIELD")
    _require_int(cfg, "hold_capacity_per_hour", min_value=0)
    _require_int(cfg, "gap_timeout_ms", min_value=0)

    accounts = _require_present(cfg, "accounts")
    if not isinstance(accounts, list):
        raise ValidationError(400, "INVALID_FIELD")
    for acc in accounts:
        if not isinstance(acc, dict):
            raise ValidationError(400, "INVALID_FIELD")
        _require_str(acc, "account_id")
        _require_str(acc, "customer_id")
        _require_int(acc, "balance", min_value=0)

    _validate_ruleset_envelope(_require_dict(cfg, "rules"))


def _validate_ruleset_envelope(rules_obj: Dict[str, Any]) -> None:
    _require_str(rules_obj, "version")
    default_obj = _require_dict(rules_obj, "default")
    _require_str(default_obj, "decision")
    _require_str(default_obj, "reason")
    rules_list = _require_present(rules_obj, "rules")
    if not isinstance(rules_list, list):
        raise ValidationError(400, "INVALID_FIELD")


def validate_event_schema(event: Dict[str, Any]) -> None:
    """
    Validate envelope and event-type fields per Problem Statement §7 & §8.4.
    Does not validate session/account membership (done separately once session is checked).
    """
    _require_str(event, "session_id")
    _require_int(event, "seq", min_value=1)

    etype_raw = _require_present(event, "type")
    if not is_strict_str(etype_raw):
        raise ValidationError(400, "INVALID_FIELD")
    if etype_raw not in VALID_EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE")

    ts_dt = parse_ts_strict(_require_present(event, "ts"))
    recv_dt = parse_ts_strict(_require_present(event, "received_at"))
    if recv_dt < ts_dt:
        raise ValidationError(400, "INVALID_FIELD")

    etype = etype_raw

    if etype == "SESSION_START":
        _validate_config(event)
        return
    if etype == "SESSION_END":
        return
    if etype == "RULES_UPDATE":
        _validate_ruleset_envelope(_require_dict(event, "rules"))
        return
    if etype == "ANALYST_VERDICT":
        _require_int(event, "ref_seq", min_value=1)
        verdict = _require_str(event, "verdict")
        if verdict not in VALID_VERDICTS:
            raise ValidationError(400, "INVALID_FIELD")
        return

    # All remaining event types require customer
    _validate_customer(event)

    if etype == "SIM_SWAP":
        return
    if etype == "BENEFICIARY_ADD":
        _validate_beneficiary(event)
        return
    if etype == "DEVICE_CHANGE":
        _require_str(event, "old_device_id")
        _require_str(event, "new_device_id")
        return
    if etype == "PASSWORD_RESET":
        _require_str(event, "device_id")
        _require_str(event, "method")
        return
    if etype == "LOGIN":
        _require_str(event, "device_id")
        _require_str(event, "geo")
        success = _require_present(event, "success")
        if not is_strict_bool(success):
            raise ValidationError(400, "INVALID_FIELD")
        return

    # Money events
    _require_str(event, "account_id")
    _require_int(event, "amount", min_value=1)

    if etype == "SALARY_CREDIT":
        _require_str(event, "source")
    elif etype == "REMITTANCE_IN":
        _require_str(event, "source_country")
    elif etype == "BILL_PAY":
        _require_str(event, "biller_category")
    elif etype == "CARD_TXN":
        _require_str(event, "card_id")
        _validate_merchant(event)
        entry_mode = _require_str(event, "entry_mode")
        if entry_mode not in VALID_ENTRY_MODES:
            raise ValidationError(400, "INVALID_FIELD")
    elif etype == "MFS_CASHOUT":
        _require_str(event, "agent_id")
        _require_str(event, "geo")
        _validate_optional_memo(event)
    elif etype == "TRANSFER":
        rail = _require_str(event, "rail")
        if rail not in VALID_RAILS:
            raise ValidationError(400, "INVALID_FIELD")
        _require_str(event, "device_id")
        _require_str(event, "geo")
        _validate_counterparty(event)
        _validate_optional_memo(event)


def validate_session_accounts(event: Dict[str, Any], known_account_ids: Set[str]) -> None:
    """Verify money event account references exist in config.accounts."""
    etype = event["type"]
    if etype not in MONEY_TYPES:
        return
    if event["account_id"] not in known_account_ids:
        raise ValidationError(400, "UNKNOWN_ACCOUNT")
    if etype == "TRANSFER" and event["rail"] == "INTERNAL":
        cp_acc = event["counterparty"]["account_id"]
        if cp_acc not in known_account_ids:
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
