from __future__ import annotations

from typing import Dict, Tuple

# Outcome mappings per Rule Language §1.7 and §2
DECISION_PHRASES: Dict[str, str] = {
    "approve it": "APPROVE",
    "hold it for the analysts": "HOLD",
    "hold it": "HOLD",
    "decline it": "DECLINE",
}

REASON_PHRASES: Dict[str, str] = {
    "as an account takeover": "ACCOUNT_TAKEOVER",
    "account takeover": "ACCOUNT_TAKEOVER",
    "as mule activity": "MULE_ACTIVITY",
    "as a mule activity": "MULE_ACTIVITY",
    "mule activity": "MULE_ACTIVITY",
    "as a social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "as card testing": "CARD_TESTING",
    "card testing": "CARD_TESTING",
    "as a dormant reactivation": "DORMANT_REACTIVATION",
    "dormant reactivation": "DORMANT_REACTIVATION",
    "with no fraud reason": "NONE",
    "no fraud reason": "NONE",
}

# Published enum plain-English mappings per Rule Language §1.7 & §2
ENUM_PHRASES: Dict[str, Tuple[str, str]] = {
    # Rails
    "sent by rtgs": ("event.rail", "RTGS"),
    "over rtgs": ("event.rail", "RTGS"),
    "via rtgs": ("event.rail", "RTGS"),
    "rail is rtgs": ("event.rail", "RTGS"),
    "sent by npsb": ("event.rail", "NPSB"),
    "over npsb": ("event.rail", "NPSB"),
    "via npsb": ("event.rail", "NPSB"),
    "rail is npsb": ("event.rail", "NPSB"),
    "sent by beftn": ("event.rail", "BEFTN"),
    "over beftn": ("event.rail", "BEFTN"),
    "via beftn": ("event.rail", "BEFTN"),
    "rail is beftn": ("event.rail", "BEFTN"),
    "internal transfer": ("event.rail", "INTERNAL"),
    "sent internally": ("event.rail", "INTERNAL"),
    "over internal": ("event.rail", "INTERNAL"),
    "rail is internal": ("event.rail", "INTERNAL"),
    # Entry mode
    "online card payment": ("event.entry_mode", "ONLINE"),
    "used online": ("event.entry_mode", "ONLINE"),
    "online entry mode": ("event.entry_mode", "ONLINE"),
    "point of sale": ("event.entry_mode", "POS"),
    "at a pos": ("event.entry_mode", "POS"),
    "at pos": ("event.entry_mode", "POS"),
    "pos entry mode": ("event.entry_mode", "POS"),
    # Customer segments
    "elderly customer": ("event.customer.segment", "ELDERLY"),
    "elderly customers": ("event.customer.segment", "ELDERLY"),
    "student customer": ("event.customer.segment", "STUDENT"),
    "student customers": ("event.customer.segment", "STUDENT"),
    "salaried customer": ("event.customer.segment", "SALARIED"),
    "salaried customers": ("event.customer.segment", "SALARIED"),
    "business customer": ("event.customer.segment", "BUSINESS"),
    "business customers": ("event.customer.segment", "BUSINESS"),
    "expat family": ("event.customer.segment", "EXPAT_FAMILY"),
    "expat_family": ("event.customer.segment", "EXPAT_FAMILY"),
    "general customer": ("event.customer.segment", "GENERAL"),
    "general customers": ("event.customer.segment", "GENERAL"),
    # Age bands
    "aged 60 or more": ("event.customer.age_band", "60+"),
    "60 or older": ("event.customer.age_band", "60+"),
    "aged 46 to 59": ("event.customer.age_band", "46-59"),
    "aged 36 to 45": ("event.customer.age_band", "36-45"),
    "aged 26 to 35": ("event.customer.age_band", "26-35"),
    "aged 18 to 25": ("event.customer.age_band", "18-25"),
}

PLAIN_ENUM_VALUE_MAP: Dict[str, str] = {
    "npsb": "NPSB",
    "beftn": "BEFTN",
    "rtgs": "RTGS",
    "internal": "INTERNAL",
    "online": "ONLINE",
    "pos": "POS",
    "student": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "elderly": "ELDERLY",
    "expat_family": "EXPAT_FAMILY",
    "expat family": "EXPAT_FAMILY",
    "general": "GENERAL",
    "fraud": "FRAUD",
    "legit": "LEGIT",
    "18-25": "18-25",
    "26-35": "26-35",
    "36-45": "36-45",
    "46-59": "46-59",
    "60+": "60+",
}

PLAIN_EVENT_TYPE_MAP: Dict[str, str] = {
    "login": "LOGIN",
    "device change": "DEVICE_CHANGE",
    "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "mfs cashout": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}

ALLOWED_WINDOWS_FAILED_LOGINS = {20, 30, 45, 60}
ALLOWED_WINDOWS_OUT_COUNT = {10, 15, 20, 25, 30}
ALLOWED_WINDOWS_OUT_SUM = {15, 30, 60, 90}
