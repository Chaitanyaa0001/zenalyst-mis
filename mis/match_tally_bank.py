"""Pass-based matching of Tally vouchers to bank statement lines."""

from __future__ import annotations

import itertools
import sqlite3
from collections import defaultdict
from datetime import date

from mis.config import (
    AMOUNT_TOLERANCE_PAISE,
    BANK_FEE_TOLERANCE_PAISE,
    MULTI_RECORD_MAX_SIZE,
    TALLY_BANK_DATE_WINDOW_DAYS,
)
from mis.matching import add_link, duplicate_voucher_ids

EXCLUDED_MONTHLY_BANK_CHARGE_TERMS = ("chqbook", "chequebook", "ecsrtn")


def _norm(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _days_between(left: str, right: str) -> int:
    return abs((date.fromisoformat(left) - date.fromisoformat(right)).days)


def run_tally_bank_matching(connection: sqlite3.Connection) -> int:
    """Create Tally-to-bank links, including monthly journal groupings."""
    vouchers = connection.execute(
        """
        SELECT voucher_no, txn_date, voucher_type, party_ledger, narration,
               debit_paise, credit_paise, party_id, party_status
        FROM tally_vouchers
        ORDER BY txn_date, voucher_no
        """
    ).fetchall()
    bank_lines = connection.execute(
        """
        SELECT txn_id, txn_date, description, ref_cheque_no, debit_paise,
               credit_paise, party_id, party_status
        FROM bank_lines
        ORDER BY statement_order
        """
    ).fetchall()
    duplicate_ids = duplicate_voucher_ids(vouchers)
    used_vouchers: set[str] = set(duplicate_ids)
    used_bank: set[str] = set()
    bank_candidates_by_party: dict[tuple[str, str | None, str], list[sqlite3.Row]] = (
        defaultdict(list)
    )
    voucher_candidates_by_party: dict[
        tuple[str, str | None, str], list[sqlite3.Row]
    ] = defaultdict(list)

    def direction(row: sqlite3.Row, is_bank: bool) -> str:
        incoming = (
            row["credit_paise"] is not None
            if is_bank
            else row["debit_paise"] is not None
        )
        return "in" if incoming else "out"

    def party_key(row: sqlite3.Row, is_bank: bool) -> tuple[str, str | None, str]:
        return row["party_status"], row["party_id"], direction(row, is_bank)

    for bank in bank_lines:
        bank_candidates_by_party[party_key(bank, True)].append(bank)
    for voucher in vouchers:
        if voucher["voucher_type"] != "Journal":
            voucher_candidates_by_party[party_key(voucher, False)].append(voucher)
    links_before = connection.execute(
        "SELECT COUNT(*) FROM match_links WHERE left_source = 'tally'"
    ).fetchone()[0]

    def amount(row: sqlite3.Row) -> int:
        return row["debit_paise"] or row["credit_paise"] or 0

    def same_direction(voucher: sqlite3.Row, bank: sqlite3.Row) -> bool:
        voucher_in = voucher["debit_paise"] is not None
        bank_in = bank["credit_paise"] is not None
        return voucher_in == bank_in

    def same_party(voucher: sqlite3.Row, bank: sqlite3.Row) -> bool:
        if voucher["party_id"] and bank["party_id"]:
            return voucher["party_id"] == bank["party_id"]
        return (
            voucher["party_status"] == "non_party"
            and bank["party_status"] == "non_party"
        )

    def banks_for(voucher: sqlite3.Row) -> list[sqlite3.Row]:
        if voucher["party_status"] == "unresolved":
            return []
        return bank_candidates_by_party.get(party_key(voucher, False), [])

    def vouchers_for(bank: sqlite3.Row) -> list[sqlite3.Row]:
        if bank["party_status"] == "unresolved":
            return []
        return voucher_candidates_by_party.get(party_key(bank, True), [])

    def voucher_groups_for_bank(
        bank: sqlite3.Row, tolerance: int
    ) -> list[tuple[tuple[sqlite3.Row, ...], int]]:
        pool = [
            voucher
            for voucher in vouchers_for(bank)
            if voucher["voucher_no"] not in used_vouchers
            and _days_between(voucher["txn_date"], bank["txn_date"])
            <= TALLY_BANK_DATE_WINDOW_DAYS
            and amount(voucher) <= amount(bank)
        ]
        groups: list[tuple[tuple[sqlite3.Row, ...], int]] = []
        for size in range(2, min(MULTI_RECORD_MAX_SIZE, len(pool)) + 1):
            for group in itertools.combinations(pool, size):
                difference = abs(sum(amount(voucher) for voucher in group) - amount(bank))
                if difference <= tolerance:
                    groups.append((group, difference))
            if len(groups) > 1:
                break
        return groups

    def persist(
        voucher: sqlite3.Row,
        bank: sqlite3.Row,
        match_type: str,
        confidence: float,
        reason: str,
    ) -> None:
        add_link(
            connection,
            "tally",
            voucher["voucher_no"],
            "bank",
            bank["txn_id"],
            match_type,
            confidence,
            reason,
        )
        used_vouchers.add(voucher["voucher_no"])
        used_bank.add(bank["txn_id"])

    journals = [voucher for voucher in vouchers if voucher["voucher_type"] == "Journal"]
    for journal in journals:
        month = journal["txn_date"][:7]
        journal_amount = amount(journal)
        name = _norm(journal["party_ledger"])
        if "bankcharges" in name:
            candidates = [
                bank
                for bank in bank_lines
                if bank["txn_date"][:7] == month
                and bank["credit_paise"] is None
                and amount(bank) <= 12_000
                and any(term in _norm(bank["description"]) for term in ("chg", "charge"))
                and not any(
                    term in _norm(bank["description"])
                    for term in EXCLUDED_MONTHLY_BANK_CHARGE_TERMS
                )
            ]
            if sum(amount(bank) for bank in candidates) == journal_amount:
                for bank in candidates:
                    persist(
                        journal,
                        bank,
                        "fuzzy",
                        0.8,
                        "Monthly journal books this bank charge",
                    )
        elif "interest" in name:
            candidates = [
                bank
                for bank in bank_lines
                if bank["txn_date"][:7] == month
                and bank["credit_paise"] is not None
                and amount(bank) == journal_amount
                and any(term in _norm(bank["description"]) for term in ("interest", "sweep"))
            ]
            if len(candidates) == 1:
                persist(
                    journal,
                    candidates[0],
                    "exact",
                    1.0,
                    "Monthly FD interest journal matches bank credit",
                )

    payment_vouchers = [
        voucher
        for voucher in vouchers
        if voucher["voucher_type"] != "Journal"
        and voucher["voucher_no"] not in duplicate_ids
    ]

    # Pass one: exact amount, direction, party, and date-window candidates.
    candidates: list[tuple[int, int, str, sqlite3.Row, sqlite3.Row]] = []
    for voucher in payment_vouchers:
        for bank in banks_for(voucher):
            days = _days_between(voucher["txn_date"], bank["txn_date"])
            voucher_reference = _norm(voucher["narration"])
            bank_reference = _norm(bank["ref_cheque_no"] or "")
            reference_bonus = 0 if bank_reference and bank_reference in voucher_reference else 1
            if days > TALLY_BANK_DATE_WINDOW_DAYS and reference_bonus != 0:
                continue
            difference = abs(amount(voucher) - amount(bank))
            if difference > AMOUNT_TOLERANCE_PAISE:
                continue
            candidates.append((reference_bonus, days, voucher["voucher_no"], voucher, bank))

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[4]["txn_id"]))
    for reference_bonus, days, _, voucher, bank in candidates:
        if voucher["voucher_no"] in used_vouchers or bank["txn_id"] in used_bank:
            continue
        # If equally strong unmatched candidates compete for either record, do not guess.
        competitors = [
            item
            for item in candidates
            if item[0] == reference_bonus
            and item[1] == days
            and item[3]["voucher_no"] not in used_vouchers
            and item[4]["txn_id"] not in used_bank
            and (
                item[3]["voucher_no"] == voucher["voucher_no"]
                or item[4]["txn_id"] == bank["txn_id"]
            )
        ]
        if len(competitors) > 1:
            continue
        reason = "Same amount, party and date window"
        if reference_bonus == 0:
            reason = "Same cheque reference, amount and party"
        persist(voucher, bank, "exact", 1.0, reason)

    # Pass two: one bank credit/debit may settle multiple same-party vouchers.
    for bank in bank_lines:
        if bank["txn_id"] in used_bank:
            continue
        groups = voucher_groups_for_bank(bank, AMOUNT_TOLERANCE_PAISE)
        if len(groups) == 1:
            for voucher in groups[0][0]:
                persist(
                    voucher,
                    bank,
                    "fuzzy",
                    0.8,
                    "One bank line for several vouchers",
                )
            continue
        if groups:
            continue

        fee_groups = voucher_groups_for_bank(bank, BANK_FEE_TOLERANCE_PAISE)
        if len(fee_groups) == 1:
            group, difference = fee_groups[0]
            reason = (
                "One bank line for several vouchers; total differs by "
                f"Rs {difference / 100:.2f} within bank-fee tolerance"
            )
            for voucher in group:
                persist(voucher, bank, "fuzzy", 0.8, reason)

    # Pass three: one voucher may be represented by several bank statement lines.
    for voucher in payment_vouchers:
        if voucher["voucher_no"] in used_vouchers:
            continue
        pool = [
            bank
            for bank in banks_for(voucher)
            if bank["txn_id"] not in used_bank
            and _days_between(voucher["txn_date"], bank["txn_date"])
            <= TALLY_BANK_DATE_WINDOW_DAYS
            and amount(bank) <= amount(voucher)
        ]
        groups = []
        for size in range(2, min(MULTI_RECORD_MAX_SIZE, len(pool)) + 1):
            for group in itertools.combinations(pool, size):
                if abs(sum(amount(bank) for bank in group) - amount(voucher)) <= (
                    AMOUNT_TOLERANCE_PAISE
                ):
                    groups.append(group)
            if len(groups) > 1:
                break
        if len(groups) == 1:
            for bank in groups[0]:
                persist(
                    voucher,
                    bank,
                    "fuzzy",
                    0.8,
                    "One voucher is represented by several bank lines",
                )

    # Last pass: same-party small bank deductions are linked but explicitly flagged later.
    for voucher in payment_vouchers:
        if voucher["voucher_no"] in used_vouchers:
            continue
        near = [
            bank
            for bank in banks_for(voucher)
            if bank["txn_id"] not in used_bank
            and _days_between(voucher["txn_date"], bank["txn_date"])
            <= TALLY_BANK_DATE_WINDOW_DAYS
            and abs(amount(voucher) - amount(bank)) <= BANK_FEE_TOLERANCE_PAISE
        ]
        if len(near) == 1:
            bank = near[0]
            persist(
                voucher,
                bank,
                "fuzzy",
                0.8,
                "Same transaction and party; amounts differ by a bank fee",
            )

    total = connection.execute(
        "SELECT COUNT(*) FROM match_links WHERE left_source = 'tally'"
    ).fetchone()[0]
    return total - links_before
