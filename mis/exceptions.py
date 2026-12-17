"""Build one actionable exception per record from reconciliation results."""

from __future__ import annotations

import sqlite3
from collections import defaultdict

from mis.matching import duplicate_voucher_ids


def build_exceptions(connection: sqlite3.Connection) -> int:
    """Replace exception rows, applying duplicate/mismatch/unmatched priority."""
    connection.execute("DELETE FROM exceptions")
    vouchers = connection.execute(
        """
        SELECT voucher_no, txn_date, voucher_type, party_ledger, narration,
               debit_paise, credit_paise
        FROM tally_vouchers
        ORDER BY txn_date, voucher_no
        """
    ).fetchall()
    bank_lines = {
        row["txn_id"]: row
        for row in connection.execute(
            "SELECT txn_id, debit_paise, credit_paise, description FROM bank_lines"
        )
    }
    linked_tally: set[str] = set()
    linked_bank: set[str] = set()
    for row in connection.execute(
        """
        SELECT left_id AS tally_id, right_id AS bank_id
        FROM match_links
        WHERE left_source = 'tally' AND right_source = 'bank'
        """
    ):
        linked_tally.add(row["tally_id"])
        linked_bank.add(row["bank_id"])

    priority = {"duplicate": 0, "amount_mismatch": 1, "needs_review": 2, "unmatched": 3}
    exceptions: dict[tuple[str, str], tuple[str, str]] = {}

    def add(source: str, record_id: str, kind: str, note: str) -> None:
        key = (source, record_id)
        current = exceptions.get(key)
        if current is None or priority[kind] < priority[current[0]]:
            exceptions[key] = (kind, note)

    duplicate_ids = duplicate_voucher_ids(vouchers)
    voucher_by_id = {row["voucher_no"]: row for row in vouchers}
    for voucher_id in duplicate_ids:
        add(
            "tally",
            voucher_id,
            "duplicate",
            "Duplicate voucher with the same date, party, narration, and amount",
        )

    tally_bank: dict[str, list[str]] = defaultdict(list)
    bank_tally: dict[str, list[str]] = defaultdict(list)
    for row in connection.execute(
        """
        SELECT left_id AS tally_id, right_id AS bank_id
        FROM match_links
        WHERE left_source = 'tally' AND right_source = 'bank'
        """
    ):
        tally_bank[row["tally_id"]].append(row["bank_id"])
        bank_tally[row["bank_id"]].append(row["tally_id"])

    for bank_id, voucher_ids in bank_tally.items():
        if len(voucher_ids) < 2 or any(len(tally_bank[v]) != 1 for v in voucher_ids):
            continue
        book_total = sum(
            voucher_by_id[v]["debit_paise"] or voucher_by_id[v]["credit_paise"] or 0
            for v in voucher_ids
        )
        bank = bank_lines[bank_id]
        bank_total = bank["debit_paise"] or bank["credit_paise"] or 0
        if abs(book_total - bank_total) > 1:
            note = (
                f"Combined vouchers total Rs {book_total / 100:,.2f}; "
                f"bank line {bank_id} is Rs {bank_total / 100:,.2f}. "
                "Verify the difference before allocating it."
            )
            for voucher_id in voucher_ids:
                add("tally", voucher_id, "amount_mismatch", note)

    for voucher_id, bank_ids in tally_bank.items():
        if voucher_id not in voucher_by_id:
            continue
        voucher = voucher_by_id[voucher_id]
        # A combined bank line linked to several vouchers is not compared per voucher.
        if any(len(bank_tally[bank_id]) > 1 for bank_id in bank_ids):
            continue
        bank_amount = sum(
            (bank_lines[bank_id]["debit_paise"] or bank_lines[bank_id]["credit_paise"] or 0)
            for bank_id in bank_ids
            if bank_id in bank_lines
        )
        tally_amount = voucher["debit_paise"] or voucher["credit_paise"] or 0
        difference = abs(tally_amount - bank_amount)
        if difference <= 1:
            continue
        amount_rupees = f"{difference / 100:,.2f}"
        if voucher["debit_paise"] is not None and bank_amount < tally_amount:
            note = (
                f"Bank credit is Rs {amount_rupees} less than the voucher: "
                "customer's bank deducted charges"
            )
        else:
            note = (
                f"Voucher says {tally_amount / 100:.2f}, "
                f"bank paid {bank_amount / 100:.2f}"
            )
        add("tally", voucher_id, "amount_mismatch", note)

    for voucher in vouchers:
        if voucher["voucher_no"] not in linked_tally:
            add(
                "tally",
                voucher["voucher_no"],
                "unmatched",
                "No corresponding bank statement line was found",
            )
    for bank_id, bank in bank_lines.items():
        if bank_id not in linked_bank:
            amount = bank["debit_paise"] or bank["credit_paise"] or 0
            if "chg" in bank["description"].casefold() or "charge" in bank["description"].casefold():
                note = "Bank charge not booked in Tally"
            else:
                note = f"No corresponding Tally voucher found for Rs {amount / 100:.2f}"
            add("bank", bank_id, "unmatched", note)

    for source, table, id_column, status_column in (
        ("tally", "tally_vouchers", "voucher_no", "party_status"),
        ("bank", "bank_lines", "txn_id", "party_status"),
    ):
        rows = connection.execute(
            f"""
            SELECT {id_column} AS record_id
            FROM {table}
            WHERE {status_column} = 'unresolved'
            """
        )
        for row in rows:
            if source == "tally" and row["record_id"] in linked_tally:
                continue
            if source == "bank" and row["record_id"] in linked_bank:
                continue
            add(source, row["record_id"], "needs_review", "Party could not be resolved")

    connection.executemany(
        """
        INSERT INTO exceptions (source, record_id, exception_type, note)
        VALUES (?, ?, ?, ?)
        """,
        [
            (source, record_id, kind, note)
            for (source, record_id), (kind, note) in sorted(exceptions.items())
        ],
    )
    return len(exceptions)
