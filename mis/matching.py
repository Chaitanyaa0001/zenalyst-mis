"""Shared persistence helpers for reconciliation links."""

from __future__ import annotations

import sqlite3
import re
from collections import defaultdict


def _next_match_id(connection: sqlite3.Connection) -> str:
    row = connection.execute(
        "SELECT MAX(match_id) FROM match_links WHERE match_id GLOB 'M[0-9]*'"
    ).fetchone()
    current = row[0]
    return f"M{int(current[1:]) + 1:05d}" if current else "M00001"


def match_group_for_tally(
    connection: sqlite3.Connection, voucher_no: str
) -> str | None:
    row = connection.execute(
        """
        SELECT match_id FROM match_links
        WHERE (left_source = 'tally' AND left_id = ?)
           OR (right_source = 'tally' AND right_id = ?)
        ORDER BY link_id LIMIT 1
        """,
        (voucher_no, voucher_no),
    ).fetchone()
    return row["match_id"] if row else None


def add_link(
    connection: sqlite3.Connection,
    left_source: str,
    left_id: str,
    right_source: str,
    right_id: str,
    match_type: str,
    confidence: float,
    reason: str,
) -> str:
    """Insert a unique pair and share its group with links for the same voucher."""
    existing = connection.execute(
        """
        SELECT match_id FROM match_links
        WHERE left_source = ? AND left_id = ?
          AND right_source = ? AND right_id = ?
        """,
        (left_source, left_id, right_source, right_id),
    ).fetchone()
    if existing:
        return existing["match_id"]

    tally_id = left_id if left_source == "tally" else (
        right_id if right_source == "tally" else None
    )
    match_id = (
        match_group_for_tally(connection, tally_id)
        if tally_id
        else None
    ) or _next_match_id(connection)
    connection.execute(
        """
        INSERT INTO match_links (
            match_id, left_source, left_id, right_source, right_id,
            match_type, confidence, reason
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            match_id,
            left_source,
            left_id,
            right_source,
            right_id,
            match_type,
            confidence,
            reason,
        ),
    )
    return match_id


def add_allocation(
    connection: sqlite3.Connection,
    match_id: str,
    document_no: str,
    voucher_no: str,
    amount_paise: int,
) -> None:
    """Persist how much of a voucher is allocated to an invoice."""
    connection.execute(
        """
        INSERT INTO match_allocations (
            match_id, document_no, voucher_no, amount_paise
        ) VALUES (?, ?, ?, ?)
        ON CONFLICT(match_id, document_no, voucher_no) DO UPDATE SET
            amount_paise = excluded.amount_paise
        """,
        (match_id, document_no, voucher_no, amount_paise),
    )


def duplicate_voucher_ids(vouchers: list[sqlite3.Row]) -> set[str]:
    """Return later copies of identical same-day vouchers."""
    groups: dict[tuple[object, ...], list[str]] = defaultdict(list)
    for voucher in vouchers:
        groups[
            (
                voucher["txn_date"],
                voucher["voucher_type"],
                voucher["party_ledger"],
                voucher["narration"],
                voucher["debit_paise"],
                voucher["credit_paise"],
            )
        ].append(voucher["voucher_no"])
    duplicates: set[str] = set()
    def voucher_order(value: str) -> tuple[str, int, str]:
        suffix = re.search(r"\d+$", value)
        return (value[:suffix.start()], int(suffix.group()), value) if suffix else (
            value, 0, value
        )

    for ids in groups.values():
        if len(ids) > 1:
            ordered = sorted(
                ids,
                key=voucher_order,
            )
            duplicates.update(ordered[1:])
    return duplicates
