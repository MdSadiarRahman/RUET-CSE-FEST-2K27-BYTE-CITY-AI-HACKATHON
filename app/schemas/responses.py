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
