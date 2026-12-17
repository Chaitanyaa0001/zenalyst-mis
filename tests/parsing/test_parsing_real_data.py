"""Run the parsers over every row of the real files and compare with the
data-pack analysis. If a number differs, the parser (or our understanding) is wrong."""
import csv
import re
from collections import Counter
from pathlib import Path

from mis.parsing import parse_date, parse_amount, tally_direction, bank_direction

DATA = Path(__file__).resolve().parents[2] / "data" / "Zenalyst_MIS_Assignment_Data"

def read(name):
    with open(DATA / name, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def test_sap():
    rows = read("sap_invoices.csv")
    assert len(rows) == 1179
    assert len({r["Document No"] for r in rows}) == 1179          # unique IDs

    for r in rows:
        parse_date(r["Posting Date"])
        parse_date(r["Due Date"])
        net = parse_amount(r["Net Amount"])
        gst = parse_amount(r["GST Amount"])
        gross = parse_amount(r["Gross Amount"])
        assert abs(net + gst - gross) <= 1, r["Document No"]       # within one paisa

    before_july = sum(1 for r in rows if parse_date(r["Posting Date"]) < "2026-07-01")
    assert before_july == 301
    assert len(rows) - before_july == 878


def test_tally():
    rows = read("tally_vouchers.csv")
    assert len(rows) == 785
    assert len({r["Voucher No"] for r in rows}) == 785

    assert Counter(r["Voucher Type"] for r in rows) == {
        "Payment": 611, "Receipt": 168, "Journal": 6,
    }

    iso = sum(1 for r in rows if re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["Date"]))
    assert (len(rows) - iso, iso) == (732, 53)                     # d-Mon-yy vs ISO

    for r in rows:
        parse_date(r["Date"])
        direction = tally_direction(parse_amount(r["Debit"]), parse_amount(r["Credit"]))
        # Receipts must be money in, Payments money out
        if r["Voucher Type"] == "Receipt":
            assert direction == "in", r["Voucher No"]
        if r["Voucher Type"] == "Payment":
            assert direction == "out", r["Voucher No"]


def test_bank():
    rows = read("bank_statement.csv")
    assert len(rows) == 981
    assert len({r["Txn ID"] for r in rows}) == 981

    months = Counter(parse_date(r["Txn Date"])[:7] for r in rows)
    assert months == {"2026-07": 329, "2026-08": 327, "2026-09": 325}

    # balance chain: every line must equal previous balance + credit - debit
    first = rows[0]
    opening = (parse_amount(first["Balance"])
               - (parse_amount(first["Credit"]) or 0)
               + (parse_amount(first["Debit"]) or 0))
    assert opening == 3_645_000_000                                # Rs 36,450,000.00

    balance = opening
    for r in rows:
        debit, credit = parse_amount(r["Debit"]), parse_amount(r["Credit"])
        bank_direction(debit, credit)                              # exactly one is set
        balance += (credit or 0) - (debit or 0)
        assert balance == parse_amount(r["Balance"]), r["Txn ID"]