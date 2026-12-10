from __future__ import annotations

import copy
import pytest

from app.schemas.responses import strict_json_equal
from app.validation.validator import (
    ValidationError,
    parse_raw_json_object,
    validate_event_schema,
    validate_session_accounts,
)


def _base_customer() -> dict:
    return {
        "id": "C-113",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 1460,
        "last_active_days": 1,
        "avg_monthly_out": 30000,
        "home_geo": "Rajshahi",
    }


def _base_transfer() -> dict:
    return {
        "session_id": "S-014",
        "seq": 6,
        "type": "TRANSFER",
        "ts": "2026-12-10T23:20:00+06:00",
        "received_at": "2026-12-10T23:20:03+06:00",
        "customer": _base_customer(),
        "account_id": "A-113",
        "amount": 15000,
        "rail": "NPSB",
        "device_id": "D-ff02",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-771",
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": None,
        },
        "memo": "invest bonus",
        "extra_unknown_field": {"ignored": True},
    }


def test_malformed_json_cases() -> None:
    for bad in [b"{bad", b"[]", b'"hello"', b"123", b"null", b'{"a": NaN}']:
        with pytest.raises(ValidationError) as exc:
            parse_raw_json_object(bad)
        assert exc.value.status == 400
        assert exc.value.code == "MALFORMED_JSON"


def test_valid_transfer_and_extra_fields_ignored() -> None:
    ev = _base_transfer()
    validate_event_schema(ev)
    validate_session_accounts(ev, {"A-113"})


def test_missing_first_seen_key_vs_null_value() -> None:
    ev = _base_transfer()
    del ev["counterparty"]["first_seen"]
    with pytest.raises(ValidationError) as exc:
        validate_event_schema(ev)
    assert exc.value.code == "MISSING_FIELD"


def test_optional_memo_absent_or_null() -> None:
    ev1 = _base_transfer()
    del ev1["memo"]
    validate_event_schema(ev1)

    ev2 = _base_transfer()
    ev2["memo"] = None
    validate_event_schema(ev2)

    ev3 = _base_transfer()
    ev3["memo"] = 123
    with pytest.raises(ValidationError) as exc:
        validate_event_schema(ev3)
    assert exc.value.code == "INVALID_FIELD"


def test_bool_is_not_int_and_negative_or_zero_amount() -> None:
    ev = _base_transfer()
    ev["amount"] = True
    with pytest.raises(ValidationError) as exc:
        validate_event_schema(ev)
    assert exc.value.code == "INVALID_FIELD"

    ev2 = _base_transfer()
    ev2["amount"] = 0
    with pytest.raises(ValidationError) as exc2:
        validate_event_schema(ev2)
    assert exc2.value.code == "INVALID_FIELD"

    ev3 = _base_transfer()
    ev3["seq"] = False
    with pytest.raises(ValidationError) as exc3:
        validate_event_schema(ev3)
    assert exc3.value.code == "INVALID_FIELD"


def test_unknown_type_and_bad_timestamp() -> None:
    ev = _base_transfer()
    ev["type"] = "CRYPTO_SWAP"
    with pytest.raises(ValidationError) as exc:
        validate_event_schema(ev)
    assert exc.value.code == "UNKNOWN_TYPE"

    ev2 = _base_transfer()
    ev2["ts"] = "2026-12-10T23:20:00Z"  # must be +06:00
    with pytest.raises(ValidationError) as exc2:
        validate_event_schema(ev2)
    assert exc2.value.code == "INVALID_FIELD"


def test_unknown_account_and_internal_transfer() -> None:
    ev = _base_transfer()
    with pytest.raises(ValidationError) as exc:
        validate_session_accounts(ev, {"A-999"})
    assert exc.value.code == "UNKNOWN_ACCOUNT"

    ev_int = copy.deepcopy(_base_transfer())
    ev_int["rail"] = "INTERNAL"
    ev_int["counterparty"]["account_id"] = "A-999"
    with pytest.raises(ValidationError) as exc2:
        validate_session_accounts(ev_int, {"A-113"})
    assert exc2.value.code == "UNKNOWN_ACCOUNT"

    validate_session_accounts(ev_int, {"A-113", "A-999"})


def test_strict_json_equal() -> None:
    assert strict_json_equal({"a": 1, "b": 2}, {"b": 2, "a": 1})
    assert not strict_json_equal({"a": True}, {"a": 1})
    assert not strict_json_equal({"a": 1}, {"a": 1.0})
