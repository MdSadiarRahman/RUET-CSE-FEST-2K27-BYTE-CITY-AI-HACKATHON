from __future__ import annotations

from typing import FrozenSet

VALID_EVENT_TYPES: FrozenSet[str] = frozenset({
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
})

MONEY_IN_TYPES: FrozenSet[str] = frozenset({
    "SALARY_CREDIT",
    "REMITTANCE_IN",
})

MONEY_OUT_TYPES: FrozenSet[str] = frozenset({
    "TRANSFER",
    "MFS_CASHOUT",
    "CARD_TXN",
    "BILL_PAY",
})

MONEY_TYPES: FrozenSet[str] = MONEY_IN_TYPES | MONEY_OUT_TYPES

VALID_DECISIONS: FrozenSet[str] = frozenset({
    "APPROVE",
    "HOLD",
    "DECLINE",
    "ACK",
})

FRAUD_REASON_CODES: FrozenSet[str] = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})

SYSTEM_REASON_CODES: FrozenSet[str] = frozenset({
    "ACCOUNT_FROZEN",
    "INSUFFICIENT_FUNDS",
    "HOLD_CAPACITY_EXCEEDED",
})

VALID_RAILS: FrozenSet[str] = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
VALID_ENTRY_MODES: FrozenSet[str] = frozenset({"ONLINE", "POS"})
VALID_VERDICTS: FrozenSet[str] = frozenset({"FRAUD", "LEGIT"})

VALID_SEGMENTS: FrozenSet[str] = frozenset({
    "STUDENT",
    "SALARIED",
    "BUSINESS",
    "ELDERLY",
    "EXPAT_FAMILY",
    "GENERAL",
})

VALID_AGE_BANDS: FrozenSet[str] = frozenset({
    "18-25",
    "26-35",
    "36-45",
    "46-59",
    "60+",
})
