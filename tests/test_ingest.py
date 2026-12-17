import json
import sqlite3
from pathlib import Path

from mis.cli import main
from mis.db import clear_match_links, connect_database, initialize_database
from mis.ingest import ingest_files
from mis.parsing import parse_amount, parse_date
import pytest


DATA = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "Zenalyst_MIS_Assignment_Data"
)


def _table_counts(connection: sqlite3.Connection) -> dict[str, int]:
    tables = (
        "parties",
        "sap_invoices",
        "tally_vouchers",
        "bank_lines",
        "match_links",
        "exceptions",
    )
    return {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in tables
    }


def test_ingestion_is_idempotent_and_bank_balance_chain_is_valid(tmp_path):
    connection = connect_database(tmp_path / "mis.sqlite")
    try:
        first_import = ingest_files(DATA, connection)
        first_counts = _table_counts(connection)

        second_import = ingest_files(DATA, connection)
        second_counts = _table_counts(connection)

        assert first_import == second_import == {
            "sap_invoices": 1179,
            "tally_vouchers": 785,
            "bank_lines": 981,
        }
        assert second_counts == first_counts
        assert second_counts["parties"] > 0
        assert second_counts["sap_invoices"] == 1179
        assert second_counts["tally_vouchers"] == 785
        assert second_counts["bank_lines"] == 981

        with (DATA / "opening_balances.json").open(encoding="utf-8") as file:
            source_opening = json.load(file)
        opening = connection.execute(
            """
            SELECT tally_balance_paise, bank_balance_paise
            FROM opening_balances
            WHERE as_of_date = ?
            """,
            (parse_date(source_opening["as_of"]),),
        ).fetchone()
        assert opening["tally_balance_paise"] == parse_amount(
            str(source_opening["tally_bank_ledger_opening_balance"])
        )
        assert opening["bank_balance_paise"] == parse_amount(
            str(source_opening["bank_statement_opening_balance"])
        )

        balance = opening["bank_balance_paise"]
        rows = connection.execute(
            """
            SELECT txn_id, txn_date, debit_paise, credit_paise, balance_paise
            FROM bank_lines
            ORDER BY statement_order
            """
        )
        july_closing_balance = None
        for row in rows:
            balance += (row["credit_paise"] or 0) - (row["debit_paise"] or 0)
            assert balance == row["balance_paise"], row["txn_id"]
            if row["txn_date"][:7] == "2026-07":
                july_closing_balance = row["balance_paise"]

        assert july_closing_balance == parse_amount("16845922.39")
    finally:
        connection.close()


def test_schema_checks_exceptions_amount_views_and_match_reset():
    connection = connect_database(":memory:")
    try:
        initialize_database(connection)
        connection.execute(
            "INSERT INTO parties VALUES ('C1', 'Test Customer', 'Customer')"
        )
        connection.execute(
            """
            INSERT INTO sap_invoices VALUES (
                'DOC-1', '2026-07-01', 'Sales', 'C1', 'Test Customer',
                'REF-1', 10000, 1800, 11801, '2026-07-02'
            )
            """
        )
        connection.commit()

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO sap_invoices VALUES (
                    'DOC-2', '2026-07-01', 'Sales', 'C1', 'Test Customer',
                    'REF-2', 10000, 1800, 11802, '2026-07-02'
                )
                """
            )
        connection.rollback()

        connection.execute(
            """
            INSERT INTO tally_vouchers (
                voucher_no, txn_date, voucher_type, party_ledger, narration,
                debit_paise, direction
            ) VALUES ('RCT-1', '2026-07-01', 'Receipt', 'Test', 'Test', 123, 'in')
            """
        )
        connection.execute(
            """
            INSERT INTO bank_lines (
                txn_id, statement_order, txn_date, value_date, description,
                debit_paise, balance_paise, direction
            ) VALUES ('BANK-1', 1, '2026-07-01', '2026-07-01', 'Test',
                      123, 877, 'out')
            """
        )
        assert connection.execute(
            "SELECT amount_paise FROM tally_vouchers_with_amount"
        ).fetchone()[0] == 123
        assert connection.execute(
            "SELECT amount_paise FROM bank_lines_with_amount"
        ).fetchone()[0] == 123

        connection.execute(
            """
            INSERT INTO exceptions (source, record_id, exception_type, note)
            VALUES ('bank', 'BANK-1', 'needs_review', 'Ambiguous transaction')
            """
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO exceptions (source, record_id, exception_type, note)
                VALUES ('bank', 'BANK-1', 'unmatched', 'Second exception')
                """
            )
        connection.rollback()

        connection.execute(
            """
            INSERT INTO match_links (
                match_id, left_source, left_id, right_source, right_id,
                match_type, confidence, reason
            ) VALUES ('M1', 'sap', 'DOC-1', 'tally', 'RCT-1',
                      'exact', 1, 'Test link')
            """
        )
        clear_match_links(connection)
        assert connection.execute(
            "SELECT COUNT(*) FROM match_links"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_cli_creates_database_in_output_directory(tmp_path):
    output_dir = tmp_path / "output"
    assert main(
        [
            "--input",
            str(DATA),
            "--output",
            str(output_dir),
        ]
    ) == 0

    connection = connect_database(output_dir / "mis.sqlite")
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM sap_invoices"
        ).fetchone()[0] == 1179
        assert connection.execute(
            "SELECT COUNT(*) FROM tally_vouchers"
        ).fetchone()[0] == 785
        assert connection.execute(
            "SELECT COUNT(*) FROM bank_lines"
        ).fetchone()[0] == 981
    finally:
        connection.close()
