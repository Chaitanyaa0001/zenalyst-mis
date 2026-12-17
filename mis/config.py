"""Reconciliation tolerances and deterministic fallback rules."""

from decimal import Decimal

# These are learned from full-reference invoice/voucher pairs when possible.
KNOWN_TDS_RATES = (
    Decimal("0"),
    Decimal("0.1"),
    Decimal("1"),
    Decimal("2"),
    Decimal("10"),
)
DEFAULT_CUSTOMER_TDS_RATE = Decimal("2")
DEFAULT_VENDOR_TDS_RATE = Decimal("0.1")
TDS_LEARNING_MONTH = "2026-07"

PARTY_MATCH_MIN_CONFIDENCE = 0.62
PARTY_MATCH_MIN_MARGIN = 0.12
SAP_TALLY_DATE_WINDOW_DAYS = 180
TALLY_BANK_DATE_WINDOW_DAYS = 5
AMOUNT_TOLERANCE_PAISE = 1
BANK_FEE_TOLERANCE_PAISE = 5_000
MULTI_RECORD_MAX_SIZE = 4
REVIEW_CONFIDENCE = 0.5

NON_PARTY_TERMS = (
    "bank charge",
    "interest on fd",
    "rent",
    "salary",
    "wages",
    "pf",
    "esi",
    "tds payable",
    "gst",
    "loan",
    "electricity",
    "telephone",
    "statutory",
)

IGNORED_PARTY_TOKENS = {
    "and",
    "co",
    "company",
    "contractor",
    "corporation",
    "developers",
    "dev",
    "enterprise",
    "enterprises",
    "industries",
    "infra",
    "infrastructure",
    "limited",
    "llp",
    "ltd",
    "p",
    "parks",
    "private",
    "pvt",
    "services",
    "society",
    "solutions",
    "supplies",
    "the",
    "traders",
    "works",
}
