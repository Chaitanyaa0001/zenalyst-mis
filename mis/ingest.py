"""Idempotent ingestion of SAP, Tally, and bank source files."""

from __future__ import annotations

import csv
import json
import sqlite3
from itertools import chain
from pathlib import Path
from typing import Any

from mis.db import initialize_database
from mis.parsing import (
    bank_direction,
    parse_amount,
    parse_date,
    tally_direction,
)


_REQUIRED_COLUMNS = {
    "sap_invoices.csv": {
        "Posting Date",
        "Document No",
        "Document Type",
        "Customer/Vendor ID",
        "Customer/Vendor Name",
        "Reference",
        "Net Amount",
        "GST Amount",
        "Gross Amount",
        "Due Date",
    },
    "tally_vouchers.csv": {
        "Date",
        "Voucher Type",
        "Voucher No",
        "Party Ledger",
        "Narration",
        "Debit",
        "Credit",
    },
    "bank_statement.csv": {
        "Txn Date",
        "Value Date",
        "Description",
        "Ref / Cheque No",
        "Debit",
        "Credit",
        "Balance",
        "Txn ID",
    },
}


def _read_csv(path: Path, connection: sqlite3.Connection, source: str, id_column: str):
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        missing = _REQUIRED_COLUMNS[path.name] - set(reader.fieldnames or ())
        if missing:
            raise ValueError(
                f"{path}: missing required columns: {', '.join(sorted(missing))}"
            )
        for line_number, row in enumerate(reader, start=2):
            source_id = (row.get(id_column) or "").strip()
            if source_id:
                connection.execute(
                    """
                    INSERT INTO raw_source_records (source, source_id, fields_json)
                    VALUES (?, ?, ?)
                    ON CONFLICT(source, source_id) DO UPDATE SET
                        fields_json = excluded.fields_json
                    """,
                    (source, source_id, json.dumps(row, ensure_ascii=False)),
                )
            yield line_number, {
                key: (value or "").strip() for key, value in row.items()
                if key is not None
            }


def _required(row: dict[str, str], column: str) -> str:
    value = row.get(column, "")
    if not value:
        raise ValueError(f"required value {column!r} is blank")
    return value


def _required_amount(row: dict[str, str], column: str) -> int:
    value = parse_amount(row.get(column))
    if value is None:
        raise ValueError(f"required amount {column!r} is blank")
    return value


def _load_opening_balances(
    input_dir: Path, connection: sqlite3.Connection
) -> int | None:
    path = input_dir / "opening_balances.json"
    if not path.exists():
        return None

    with path.open(encoding="utf-8") as file:
        data: dict[str, Any] = json.load(file)

    as_of_date = parse_date(_required(data, "as_of"))
    tally_balance = parse_amount(
        str(data.get("tally_bank_ledger_opening_balance", ""))
    )
    bank_balance = parse_amount(
        str(data.get("bank_statement_opening_balance", ""))
    )
    if tally_balance is None or bank_balance is None:
        raise ValueError(f"{path}: both opening balances are required")

    connection.execute(
        """
        INSERT INTO opening_balances (
            as_of_date, tally_balance_paise, bank_balance_paise, note
        ) VALUES (?, ?, ?, ?)
        ON CONFLICT(as_of_date) DO UPDATE SET
            tally_balance_paise = excluded.tally_balance_paise,
            bank_balance_paise = excluded.bank_balance_paise,
            note = excluded.note
        """,
        (as_of_date, tally_balance, bank_balance, data.get("note", "")),
    )
    if tally_balance != bank_balance:
        raise ValueError(f"{path}: Tally and bank opening balances do not agree")
    return bank_balance


def _load_sap_invoices(input_dir: Path, connection: sqlite3.Connection) -> int:
    count = 0
    for line_number, row in _read_csv(
        input_dir / "sap_invoices.csv", connection, "sap", "Document No"
    ):
        try:
            document_type = _required(row, "Document Type")
            if document_type not in {"Sales", "Purchase"}:
                raise ValueError(f"unsupported document type {document_type!r}")

            party_id = _required(row, "Customer/Vendor ID")
            party_name = _required(row, "Customer/Vendor Name")
            party_type = "Customer" if document_type == "Sales" else "Vendor"
            connection.execute(
                """
                INSERT INTO parties (party_id, party_name, party_type)
                VALUES (?, ?, ?)
                ON CONFLICT(party_id) DO UPDATE SET
                    party_name = excluded.party_name,
                    party_type = excluded.party_type
                """,
                (party_id, party_name, party_type),
            )

            connection.execute(
                """
                INSERT INTO sap_invoices (
                    document_no, posting_date, document_type, party_id,
                    party_name, reference, net_amount_paise, gst_amount_paise,
                    gross_amount_paise, due_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_no) DO UPDATE SET
                    posting_date = excluded.posting_date,
                    document_type = excluded.document_type,
                    party_id = excluded.party_id,
                    party_name = excluded.party_name,
                    reference = excluded.reference,
                    net_amount_paise = excluded.net_amount_paise,
                    gst_amount_paise = excluded.gst_amount_paise,
                    gross_amount_paise = excluded.gross_amount_paise,
                    due_date = excluded.due_date
                """,
                (
                    _required(row, "Document No"),
                    parse_date(_required(row, "Posting Date")),
                    document_type,
                    party_id,
                    party_name,
                    row.get("Reference", ""),
                    _required_amount(row, "Net Amount"),
                    _required_amount(row, "GST Amount"),
                    _required_amount(row, "Gross Amount"),
                    parse_date(_required(row, "Due Date")),
                ),
            )
        except (ValueError, sqlite3.IntegrityError) as error:
            raise ValueError(
                f"sap_invoices.csv line {line_number} "
                f"(document {row.get('Document No', '')!r}): {error}"
            ) from error
        count += 1
    return count


def _load_tally_vouchers(input_dir: Path, connection: sqlite3.Connection) -> int:
    count = 0
    for line_number, row in _read_csv(
        input_dir / "tally_vouchers.csv", connection, "tally", "Voucher No"
    ):
        try:
            voucher_type = _required(row, "Voucher Type")
            if voucher_type not in {"Receipt", "Payment", "Journal"}:
                raise ValueError(f"unsupported voucher type {voucher_type!r}")
            debit = parse_amount(row.get("Debit"))
            credit = parse_amount(row.get("Credit"))
            direction = tally_direction(debit, credit)
            if voucher_type == "Receipt" and direction != "in":
                raise ValueError("Receipt must be a debit (money in)")
            if voucher_type == "Payment" and direction != "out":
                raise ValueError("Payment must be a credit (money out)")

            connection.execute(
                """
                INSERT INTO tally_vouchers (
                    voucher_no, txn_date, voucher_type, party_ledger, narration,
                    debit_paise, credit_paise, direction
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(voucher_no) DO UPDATE SET
                    txn_date = excluded.txn_date,
                    voucher_type = excluded.voucher_type,
                    party_ledger = excluded.party_ledger,
                    narration = excluded.narration,
                    debit_paise = excluded.debit_paise,
                    credit_paise = excluded.credit_paise,
                    direction = excluded.direction
                """,
                (
                    _required(row, "Voucher No"),
                    parse_date(_required(row, "Date")),
                    voucher_type,
                    _required(row, "Party Ledger"),
                    row.get("Narration", ""),
                    debit,
                    credit,
                    direction,
                ),
            )
        except (ValueError, sqlite3.IntegrityError) as error:
            raise ValueError(
                f"tally_vouchers.csv line {line_number} "
                f"(voucher {row.get('Voucher No', '')!r}): {error}"
            ) from error
        count += 1
    return count


def _load_bank_lines(
    input_dir: Path, connection: sqlite3.Connection, opening_balance: int | None
) -> int:
    count = 0
    for statement_order, (line_number, row) in enumerate(
        _read_csv(input_dir / "bank_statement.csv", connection, "bank", "Txn ID"),
        start=1,
    ):
        try:
            debit = parse_amount(row.get("Debit"))
            credit = parse_amount(row.get("Credit"))
            direction = bank_direction(debit, credit)
            connection.execute(
                """
                INSERT INTO bank_lines (
                    txn_id, statement_order, txn_date, value_date, description,
                    ref_cheque_no, debit_paise, credit_paise, balance_paise,
                    direction
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(txn_id) DO UPDATE SET
                    statement_order = excluded.statement_order,
                    txn_date = excluded.txn_date,
                    value_date = excluded.value_date,
                    description = excluded.description,
                    ref_cheque_no = excluded.ref_cheque_no,
                    debit_paise = excluded.debit_paise,
                    credit_paise = excluded.credit_paise,
                    balance_paise = excluded.balance_paise,
                    direction = excluded.direction
                """,
                (
                    _required(row, "Txn ID"),
                    statement_order,
                    parse_date(_required(row, "Txn Date")),
                    parse_date(_required(row, "Value Date")),
                    _required(row, "Description"),
                    row.get("Ref / Cheque No") or None,
                    debit,
                    credit,
                    _required_amount(row, "Balance"),
                    direction,
                ),
            )
        except (ValueError, sqlite3.IntegrityError) as error:
            raise ValueError(
                f"bank_statement.csv line {line_number} "
                f"(transaction {row.get('Txn ID', '')!r}): {error}"
            ) from error
        count += 1

    _validate_bank_balance_chain(connection, opening_balance)
    return count


def _validate_bank_balance_chain(
    connection: sqlite3.Connection, opening_balance: int | None
) -> None:
    lines = connection.execute(
        """
        SELECT txn_id, debit_paise, credit_paise, balance_paise
        FROM bank_lines
        ORDER BY statement_order
        """
    )
    first = lines.fetchone()
    if first is None:
        return

    first_opening = (
        first["balance_paise"]
        - (first["credit_paise"] or 0)
        + (first["debit_paise"] or 0)
    )
    if opening_balance is not None and first_opening != opening_balance:
        raise ValueError(
            "bank_statement.csv: first balance implies opening "
            f"{first_opening} paise, expected {opening_balance} paise"
        )

    balance = opening_balance if opening_balance is not None else first_opening
    for line in chain((first,), lines):
        balance += (line["credit_paise"] or 0) - (line["debit_paise"] or 0)
        if balance != line["balance_paise"]:
            raise ValueError(
                "bank_statement.csv: balance chain breaks at "
                f"{line['txn_id']!r}; expected {balance} paise, "
                f"found {line['balance_paise']} paise"
            )


def ingest_files(
    input_dir: str | Path, connection: sqlite3.Connection
) -> dict[str, int]:
    """Upsert all source files atomically and return imported source-row counts."""
    directory = Path(input_dir)
    if not directory.is_dir():
        raise NotADirectoryError(f"input folder does not exist: {directory}")

    initialize_database(connection)
    with connection:
        opening_balance = _load_opening_balances(directory, connection)
        counts = {
            "sap_invoices": _load_sap_invoices(directory, connection),
            "tally_vouchers": _load_tally_vouchers(directory, connection),
            "bank_lines": _load_bank_lines(
                directory, connection, opening_balance
            ),
        }
    return counts
