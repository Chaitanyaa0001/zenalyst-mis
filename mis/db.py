"""SQLite schema and connection helpers for the MIS pipeline."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_source_records (
    source TEXT NOT NULL CHECK (source IN ('sap', 'tally', 'bank')),
    source_id TEXT NOT NULL,
    fields_json TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
);

CREATE TABLE IF NOT EXISTS parties (
    party_id TEXT PRIMARY KEY,
    party_name TEXT NOT NULL,
    party_type TEXT NOT NULL CHECK (party_type IN ('Customer', 'Vendor'))
);

CREATE TABLE IF NOT EXISTS sap_invoices (
    document_no TEXT PRIMARY KEY,
    posting_date TEXT NOT NULL,
    document_type TEXT NOT NULL CHECK (document_type IN ('Sales', 'Purchase')),
    party_id TEXT NOT NULL REFERENCES parties(party_id),
    party_name TEXT NOT NULL,
    reference TEXT NOT NULL,
    net_amount_paise INTEGER NOT NULL,
    gst_amount_paise INTEGER NOT NULL,
    gross_amount_paise INTEGER NOT NULL,
    due_date TEXT NOT NULL,
    -- SAP invoice totals can differ by one paise due to rounding.
    CHECK (ABS(net_amount_paise + gst_amount_paise - gross_amount_paise) <= 1)
);
CREATE INDEX IF NOT EXISTS idx_sap_invoices_posting_date
    ON sap_invoices(posting_date);
CREATE INDEX IF NOT EXISTS idx_sap_invoices_party_date
    ON sap_invoices(party_id, posting_date);

CREATE TABLE IF NOT EXISTS tally_vouchers (
    voucher_no TEXT PRIMARY KEY,
    txn_date TEXT NOT NULL,
    voucher_type TEXT NOT NULL CHECK (
        voucher_type IN ('Receipt', 'Payment', 'Journal')
    ),
    party_ledger TEXT NOT NULL,
    narration TEXT NOT NULL,
    debit_paise INTEGER,
    credit_paise INTEGER,
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    party_id TEXT REFERENCES parties(party_id),
    party_status TEXT NOT NULL DEFAULT 'unresolved'
        CHECK (party_status IN ('mapped', 'non_party', 'unresolved')),
    CHECK (
        (debit_paise IS NOT NULL AND credit_paise IS NULL AND direction = 'in')
        OR
        (debit_paise IS NULL AND credit_paise IS NOT NULL AND direction = 'out')
    )
);
CREATE INDEX IF NOT EXISTS idx_tally_vouchers_date ON tally_vouchers(txn_date);
CREATE INDEX IF NOT EXISTS idx_tally_vouchers_party_date
    ON tally_vouchers(party_id, txn_date);
CREATE INDEX IF NOT EXISTS idx_tally_vouchers_amount_date
    ON tally_vouchers(COALESCE(debit_paise, credit_paise), txn_date);

-- Matching code can query one signed-side-independent cash amount.
CREATE VIEW IF NOT EXISTS tally_vouchers_with_amount AS
SELECT *, COALESCE(debit_paise, credit_paise) AS amount_paise
FROM tally_vouchers;

CREATE TABLE IF NOT EXISTS bank_lines (
    txn_id TEXT PRIMARY KEY,
    statement_order INTEGER NOT NULL,
    txn_date TEXT NOT NULL,
    value_date TEXT NOT NULL,
    description TEXT NOT NULL,
    ref_cheque_no TEXT,
    debit_paise INTEGER,
    credit_paise INTEGER,
    balance_paise INTEGER NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    party_id TEXT REFERENCES parties(party_id),
    party_status TEXT NOT NULL DEFAULT 'unresolved'
        CHECK (party_status IN ('mapped', 'non_party', 'unresolved')),
    CHECK (
        (debit_paise IS NOT NULL AND credit_paise IS NULL AND direction = 'out')
        OR
        (debit_paise IS NULL AND credit_paise IS NOT NULL AND direction = 'in')
    )
);
CREATE INDEX IF NOT EXISTS idx_bank_lines_date ON bank_lines(txn_date);
CREATE INDEX IF NOT EXISTS idx_bank_lines_reference ON bank_lines(ref_cheque_no);
CREATE INDEX IF NOT EXISTS idx_bank_lines_statement_order
    ON bank_lines(statement_order);
CREATE INDEX IF NOT EXISTS idx_bank_lines_amount_date
    ON bank_lines(COALESCE(debit_paise, credit_paise), txn_date);

-- Keep the same amount interface for bank-side matching.
CREATE VIEW IF NOT EXISTS bank_lines_with_amount AS
SELECT *, COALESCE(debit_paise, credit_paise) AS amount_paise
FROM bank_lines;

CREATE TABLE IF NOT EXISTS opening_balances (
    as_of_date TEXT PRIMARY KEY,
    tally_balance_paise INTEGER NOT NULL,
    bank_balance_paise INTEGER NOT NULL,
    note TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS match_links (
    link_id INTEGER PRIMARY KEY,
    match_id TEXT NOT NULL,
    left_source TEXT NOT NULL CHECK (left_source IN ('sap', 'tally')),
    left_id TEXT NOT NULL,
    right_source TEXT NOT NULL CHECK (right_source IN ('tally', 'bank')),
    right_id TEXT NOT NULL,
    match_type TEXT NOT NULL CHECK (
        match_type IN ('exact', 'fuzzy', 'review')
    ),
    confidence REAL NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    reason TEXT NOT NULL,
    CHECK (
        (left_source = 'sap' AND right_source = 'tally')
        OR
        (left_source = 'tally' AND right_source = 'bank')
    ),
    UNIQUE (left_source, left_id, right_source, right_id)
);
CREATE INDEX IF NOT EXISTS idx_match_links_group ON match_links(match_id);
CREATE INDEX IF NOT EXISTS idx_match_links_left ON match_links(left_source, left_id);
CREATE INDEX IF NOT EXISTS idx_match_links_right
    ON match_links(right_source, right_id);

-- The composite key enforces at most one exception for each source record.
CREATE TABLE IF NOT EXISTS exceptions (
    source TEXT NOT NULL CHECK (source IN ('sap', 'tally', 'bank')),
    record_id TEXT NOT NULL,
    exception_type TEXT NOT NULL CHECK (
        exception_type IN (
            'unmatched', 'duplicate', 'amount_mismatch', 'needs_review'
        )
    ),
    note TEXT NOT NULL,
    PRIMARY KEY (source, record_id)
);

CREATE TABLE IF NOT EXISTS party_aliases (
    source TEXT NOT NULL CHECK (source IN ('tally', 'bank')),
    alias_norm TEXT NOT NULL,
    alias_text TEXT NOT NULL,
    party_id TEXT REFERENCES parties(party_id),
    status TEXT NOT NULL CHECK (status IN ('mapped', 'non_party', 'unresolved')),
    confidence REAL NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    rationale TEXT NOT NULL,
    PRIMARY KEY (source, alias_norm)
);

CREATE TABLE IF NOT EXISTS tds_rates (
    party_id TEXT PRIMARY KEY REFERENCES parties(party_id),
    rate_percent TEXT NOT NULL,
    evidence_count INTEGER NOT NULL CHECK (evidence_count >= 0),
    learned_from TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS match_allocations (
    match_id TEXT NOT NULL,
    document_no TEXT NOT NULL REFERENCES sap_invoices(document_no),
    voucher_no TEXT NOT NULL REFERENCES tally_vouchers(voucher_no),
    amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
    PRIMARY KEY (match_id, document_no, voucher_no)
);
"""


def connect_database(path: str | Path) -> sqlite3.Connection:
    """Open a SQLite database with foreign-key checks enabled."""
    database_path = str(path)
    if database_path != ":memory:":
        Path(database_path).parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def initialize_database(connection: sqlite3.Connection) -> None:
    """Create the schema if it does not already exist."""
    connection.executescript(SCHEMA)
    # Upgrade databases created before party resolution columns were introduced.
    for table in ("tally_vouchers", "bank_lines"):
        columns = {
            row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
        }
        if "party_status" not in columns:
            connection.execute(
                f"""
                ALTER TABLE {table}
                ADD COLUMN party_status TEXT NOT NULL DEFAULT 'unresolved'
                CHECK (party_status IN ('mapped', 'non_party', 'unresolved'))
                """
            )


def clear_match_links(connection: sqlite3.Connection) -> None:
    """Clear prior links once before a full reconciliation run rebuilds them."""
    connection.execute("DELETE FROM match_links")
    connection.execute("DELETE FROM match_allocations")
