"""Date, amount, party-name, and reference parsing helpers."""
"""Parsing helpers: dates, amounts and money direction.

Dates   -> ISO strings ("2026-07-04")
Amounts -> integer paise (so "16,11,944.26" -> 161194426), no float errors
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _iso(year, month, day):
    # date() raises ValueError for impossible dates like 31 Feb
    return date(int(year), int(month), int(day)).isoformat()


def parse_date(text):
    """Accept the four formats found in the data and return 'YYYY-MM-DD'."""
    s = (text or "").strip()
    if not s:
        raise ValueError("empty date")

    m = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", s)          # SAP 21.05.2026
    if m:
        d, mo, y = m.groups()
        return _iso(y, mo, d)

    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)            # ISO 2026-07-03
    if m:
        y, mo, d = m.groups()
        return _iso(y, mo, d)

    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", s)            # bank 04/07/2026
    if m:
        d, mo, y = m.groups()
        return _iso(y, mo, d)

    m = re.fullmatch(r"(\d{1,2})-([A-Za-z]{3})-(\d{2})", s)    # Tally 4-Jul-26
    if m:
        d, mon, yy = m.groups()
        month = _MONTHS.get(mon.lower())
        if month is None:
            raise ValueError(f"unknown month in date: {text!r}")
        return _iso(2000 + int(yy), month, d)

    raise ValueError(f"unrecognised date format: {text!r}")


def parse_amount(text):
    """'16,11,944.26' -> 161194426 (paise). Blank -> None."""
    s = (text or "").replace(",", "").replace("₹", "").strip()
    if s == "":
        return None
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"unrecognised amount: {text!r}")
    return int((value * 100).to_integral_value(rounding=ROUND_HALF_UP))


def format_amount(paise):
    """161194426 -> '1611944.26' (for writing output files)."""
    sign = "-" if paise < 0 else ""
    rupees, p = divmod(abs(paise), 100)
    return f"{sign}{rupees}.{p:02d}"


def tally_direction(debit, credit):
    """Tally: Debit = money in, Credit = money out. Exactly one must be set."""
    if debit is not None and credit is None:
        return "in"
    if credit is not None and debit is None:
        return "out"
    raise ValueError("Tally row must have exactly one of debit/credit")


def bank_direction(debit, credit):
    """Bank: Credit = money in, Debit = money out. Exactly one must be set."""
    if credit is not None and debit is None:
        return "in"
    if debit is not None and credit is None:
        return "out"
    raise ValueError("Bank row must have exactly one of debit/credit")