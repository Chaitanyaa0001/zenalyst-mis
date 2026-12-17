import csv
from pathlib import Path

from mis.parsing import parse_date


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "Zenalyst_MIS_Assignment_Data"
KEY = ROOT / "data" / "answer_key_july"


def _read_csv(path):
    with path.open(newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def _f1(expected, actual):
    overlap = len(expected & actual)
    if not expected and not actual:
        return 1.0
    return 2 * overlap / (len(expected) + len(actual))


def _july_pairs(rows, tally_dates, bank_dates):
    pairs = set()
    for row in rows:
        if row["left_source"] == "sap" and row["right_source"] == "tally":
            if tally_dates.get(row["right_id"], "").startswith("2026-07"):
                pairs.add(
                    ("sap", row["left_id"], "tally", row["right_id"])
                )
        elif row["left_source"] == "tally" and row["right_source"] == "bank":
            if (
                tally_dates.get(row["left_id"], "").startswith("2026-07")
                or bank_dates.get(row["right_id"], "").startswith("2026-07")
            ):
                pairs.add(
                    ("tally", row["left_id"], "bank", row["right_id"])
                )
    return pairs


def test_july_match_pairs_score_against_answer_key(completed_pipeline):
    _, output, _ = completed_pipeline
    tally_dates = {
        row["Voucher No"]: parse_date(row["Date"])
        for row in _read_csv(DATA / "tally_vouchers.csv")
    }
    bank_dates = {
        row["Txn ID"]: parse_date(row["Txn Date"])
        for row in _read_csv(DATA / "bank_statement.csv")
    }
    expected = _july_pairs(
        _read_csv(KEY / "matches.csv"), tally_dates, bank_dates
    )
    actual = _july_pairs(
        _read_csv(output / "matches.csv"), tally_dates, bank_dates
    )
    assert _f1(expected, actual) == 1.0


def test_july_exceptions_score_against_answer_key(completed_pipeline):
    _, output, _ = completed_pipeline
    sap_dates = {
        row["Document No"]: parse_date(row["Posting Date"])
        for row in _read_csv(DATA / "sap_invoices.csv")
    }
    tally_dates = {
        row["Voucher No"]: parse_date(row["Date"])
        for row in _read_csv(DATA / "tally_vouchers.csv")
    }
    bank_dates = {
        row["Txn ID"]: parse_date(row["Txn Date"])
        for row in _read_csv(DATA / "bank_statement.csv")
    }

    def july_exceptions(rows):
        result = set()
        for row in rows:
            source_dates = {
                "sap": sap_dates,
                "tally": tally_dates,
                "bank": bank_dates,
            }
            if source_dates[row["source"]].get(row["record_id"], "").startswith(
                "2026-07"
            ):
                result.add(
                    (row["source"], row["record_id"], row["exception_type"])
                )
        return result

    expected = july_exceptions(_read_csv(KEY / "exceptions.csv"))
    actual = july_exceptions(_read_csv(output / "exceptions.csv"))
    assert _f1(expected, actual) == 1.0


def test_august_bank_charge_journal_excludes_cheque_book_fee(completed_pipeline):
    connection, _, summary = completed_pipeline
    expected_bank_ids = {
        row["txn_id"]
        for row in connection.execute(
            """
            SELECT txn_id, description
            FROM bank_lines
            WHERE txn_date LIKE '2026-08%'
              AND credit_paise IS NULL
              AND debit_paise <= 12000
              AND (
                  lower(description) LIKE '%rtgs%chg%'
                  OR lower(description) LIKE '%sms%chg%'
              )
            """
        )
    }
    linked_bank_ids = {
        row["right_id"]
        for row in connection.execute(
            """
            SELECT right_id
            FROM match_links
            WHERE left_source = 'tally'
              AND left_id = 'JNL-0091'
              AND right_source = 'bank'
            """
        )
    }

    assert len(expected_bank_ids) == 76
    assert linked_bank_ids == expected_bank_ids
    assert summary["2026-07"]["unreconciled_count"] == 1
    assert summary["2026-07"]["unreconciled_amount"] == 590.0
    unmatched_bank_ids = {
        row["txn_id"]
        for row in connection.execute(
            """
            SELECT txn_id
            FROM bank_lines b
            WHERE txn_date LIKE '2026-08%'
              AND NOT EXISTS (
                  SELECT 1
                  FROM match_links m
                  WHERE m.left_source = 'tally'
                    AND m.right_source = 'bank'
                    AND m.right_id = b.txn_id
              )
            """
        )
    }
    assert unmatched_bank_ids == {"T26081200447", "T26082100562"}
    assert summary["2026-08"]["unreconciled_count"] == 2


def test_september_unique_multi_voucher_bank_fee_match(completed_pipeline):
    connection, _, summary = completed_pipeline
    links = {
        (row["left_id"], row["right_id"], row["match_type"], row["reason"])
        for row in connection.execute(
            """
            SELECT left_id, right_id, match_type, reason
            FROM match_links
            WHERE left_source = 'tally'
              AND right_source = 'bank'
              AND right_id = 'T26091400789'
            """
        )
    }

    assert {
        (left_id, right_id)
        for left_id, right_id, _, _ in links
    } == {
        ("RCT-0542", "T26091400789"),
        ("RCT-0543", "T26091400789"),
    }
    assert all(match_type == "fuzzy" for _, _, match_type, _ in links)
    assert all("Rs 29.50" in reason for _, _, _, reason in links)
    assert summary["2026-09"]["unreconciled_count"] == 0
