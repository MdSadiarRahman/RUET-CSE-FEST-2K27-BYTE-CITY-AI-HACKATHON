from __future__ import annotations

from typing import Any, Dict
from fastapi.responses import JSONResponse


def make_ack() -> Dict[str, Any]:
    """Return standard ACK response body for non-money events."""
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def make_error_response(status_code: int, error_code: str) -> JSONResponse:
    """Build exact specification error JSONResponse."""
    return JSONResponse(status_code=status_code, content={"error": error_code})


def strict_json_equal(a: Any, b: Any) -> bool:
    """
    Type-strict structural JSON equality (key-order insensitive, whitespace insensitive).
    Distinguishes bool from int/float (True != 1, 1 != 1.0).
    """
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(strict_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(strict_json_equal(x, y) for x, y in zip(a, b))
    return a == b


def payload_matches_duplicate(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """
    Compare two event payloads for duplicate detection:
    Same session_id, seq, and all payload fields, except `received_at` may differ.
    """
    keys_a = {k for k in a.keys() if k != "received_at"}
    keys_b = {k for k in b.keys() if k != "received_at"}
    if keys_a != keys_b:
        return False
    return all(strict_json_equal(a[k], b[k]) for k in keys_a)
