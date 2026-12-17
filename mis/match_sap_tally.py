"""Pass-based matching of SAP invoices to Tally receipts and payments."""

from __future__ import annotations

import itertools
import re
import sqlite3
from collections import defaultdict
from datetime import date
from decimal import Decimal

from mis.config import (
    AMOUNT_TOLERANCE_PAISE,
    DEFAULT_CUSTOMER_TDS_RATE,
    DEFAULT_VENDOR_TDS_RATE,
    KNOWN_TDS_RATES,
    MULTI_RECORD_MAX_SIZE,
    SAP_TALLY_DATE_WINDOW_DAYS,
)
from mis.matching import add_allocation, add_link, duplicate_voucher_ids
from mis.tds import expected_cash_amount


def _normalized(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _reference_signals(narration: str) -> set[str]:
    signals = {
        _normalized(match)
        for match in re.findall(
            r"\b[A-Za-z]{2,}\s*/\s*\d+\s*/\s*\d{2}-\d{2}\b", narration
        )
    }
    for match in re.finditer(
        r"\binv(?:oice)?\s*[-/#]?\s*(\d{3,}(?:\s*[,/&]\s*\d{3,})*)",
        narration,
        re.I,
    ):
        signals.update("inv" + digits for digits in re.findall(r"\d{3,}", match.group(1)))
    return signals


def _one_reference_edit(left: str, right: str) -> bool:
    """Allow one substitution, insertion, deletion, or adjacent transposition."""
    if len(left) < 6 or len(right) < 6 or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        mismatches = [index for index, (a, b) in enumerate(zip(left, right)) if a != b]
        if len(mismatches) == 1:
            return True
        return (
            len(mismatches) == 2
            and mismatches[1] == mismatches[0] + 1
            and left[mismatches[0]] == right[mismatches[1]]
            and left[mismatches[1]] == right[mismatches[0]]
        )
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    index = 0
    while index < len(shorter) and shorter[index] == longer[index]:
        index += 1
    return shorter[index:] == longer[index + 1 :]


def _days_between(left: str, right: str) -> int:
    return abs((date.fromisoformat(left) - date.fromisoformat(right)).days)


def run_sap_tally_matching(
    connection: sqlite3.Connection,
    learned_rates: dict[str, Decimal] | None = None,
) -> int:
    """Create SAP-to-Tally links; return the number of unique pairs."""
    if learned_rates is None:
        learned_rates = {
            row["party_id"]: Decimal(row["rate_percent"])
            for row in connection.execute(
                "SELECT party_id, rate_percent FROM tds_rates"
            )
        }

    invoices = connection.execute(
        """
        SELECT document_no, posting_date, due_date, document_type, party_id,
               party_name, reference, net_amount_paise, gross_amount_paise
        FROM sap_invoices
        ORDER BY posting_date, document_no
        """
    ).fetchall()
    invoices_by_party_and_type: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    invoices_by_type: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for invoice in invoices:
        invoices_by_party_and_type[
            (invoice["document_type"], invoice["party_id"])
        ].append(invoice)
        invoices_by_type[invoice["document_type"]].append(invoice)
    vouchers = connection.execute(
        """
        SELECT voucher_no, txn_date, voucher_type, party_ledger, narration,
               debit_paise, credit_paise, party_id, party_status
        FROM tally_vouchers
        WHERE voucher_type IN ('Receipt', 'Payment')
        ORDER BY txn_date, voucher_no
        """
    ).fetchall()
    duplicate_ids = duplicate_voucher_ids(vouchers)
    allocated_by_invoice: dict[str, int] = defaultdict(int)
    linked_pairs: set[tuple[str, str]] = set()
    cash_options_by_invoice: dict[str, set[int]] = {}
    expected_cash_by_invoice: dict[str, int] = {}

    def invoice_type_for(voucher_type: str) -> str:
        return "Sales" if voucher_type == "Receipt" else "Purchase"

    def cash_options(invoice: sqlite3.Row) -> set[int]:
        document_no = invoice["document_no"]
        if document_no not in cash_options_by_invoice:
            cash_options_by_invoice[document_no] = {
                expected_cash_amount(
                    invoice["net_amount_paise"],
                    invoice["gross_amount_paise"],
                    rate,
                )
                for rate in KNOWN_TDS_RATES
            }
        return cash_options_by_invoice[document_no]

    def expected_cash(invoice: sqlite3.Row, observed: int | None = None) -> int:
        options = cash_options(invoice)
        if observed is not None and observed in options:
            return observed
        document_no = invoice["document_no"]
        if document_no in expected_cash_by_invoice:
            return expected_cash_by_invoice[document_no]
        rate = learned_rates.get(invoice["party_id"])
        if rate is None:
            rate = (
                DEFAULT_CUSTOMER_TDS_RATE
                if invoice["document_type"] == "Sales"
                else DEFAULT_VENDOR_TDS_RATE
            )
        result = expected_cash_amount(
            invoice["net_amount_paise"], invoice["gross_amount_paise"], rate
        )
        expected_cash_by_invoice[document_no] = result
        return result

    def eligible(invoice: sqlite3.Row, voucher: sqlite3.Row) -> bool:
        if invoice["document_type"] != invoice_type_for(voucher["voucher_type"]):
            return False
        if voucher["party_id"] and invoice["party_id"] != voucher["party_id"]:
            return False
        if voucher["party_status"] == "non_party":
            return False
        return _days_between(invoice["posting_date"], voucher["txn_date"]) <= (
            SAP_TALLY_DATE_WINDOW_DAYS
        )

    def persist(
        invoice: sqlite3.Row,
        voucher: sqlite3.Row,
        allocation: int,
        match_type: str,
        confidence: float,
        reason: str,
    ) -> None:
        pair = (invoice["document_no"], voucher["voucher_no"])
        if pair in linked_pairs:
            return
        match_id = add_link(
            connection,
            "sap",
            invoice["document_no"],
            "tally",
            voucher["voucher_no"],
            match_type,
            confidence,
            reason,
        )
        add_allocation(
            connection,
            match_id,
            invoice["document_no"],
            voucher["voucher_no"],
            max(0, allocation),
        )
        allocated_by_invoice[invoice["document_no"]] += max(0, allocation)
        linked_pairs.add(pair)

    for voucher in vouchers:
        voucher_no = voucher["voucher_no"]
        if voucher_no in duplicate_ids or voucher["party_status"] == "non_party":
            continue
        amount = voucher["debit_paise"] or voucher["credit_paise"]
        narration = _normalized(voucher["narration"])
        reference_signals = _reference_signals(voucher["narration"])
        partial_payment = "partpayment" in narration
        invoice_type = invoice_type_for(voucher["voucher_type"])
        invoice_pool = (
            invoices_by_party_and_type.get((invoice_type, voucher["party_id"]), [])
            if voucher["party_id"]
            else invoices_by_type[invoice_type]
        )
        compatible = [
            invoice for invoice in invoice_pool if eligible(invoice, voucher)
        ]

        # Strongest pass: an invoice reference embedded in the Tally narration.
        referenced = [
            invoice
            for invoice in compatible
            if _normalized(invoice["reference"])
            and (
                _normalized(invoice["reference"]) in narration
                or _normalized(invoice["reference"]) in reference_signals
            )
        ]
        fuzzy_references = [
            invoice
            for invoice in compatible
            if invoice not in referenced
            and any(
                _one_reference_edit(_normalized(invoice["reference"]), signal)
                for signal in reference_signals
            )
        ]
        if referenced:
            expected_total = sum(expected_cash(invoice) for invoice in referenced)
            exact_group_fits = abs(expected_total - amount) <= AMOUNT_TOLERANCE_PAISE
            if len(referenced) == 1:
                exact_group_fits = any(
                    abs(amount - value) <= AMOUNT_TOLERANCE_PAISE
                    for value in cash_options(referenced[0])
                )
            if not exact_group_fits and not partial_payment and len(referenced) == 1:
                amount_supported_typos = [
                    invoice
                    for invoice in fuzzy_references
                    if any(
                        abs(amount - value) <= AMOUNT_TOLERANCE_PAISE
                        for value in cash_options(invoice)
                    )
                ]
                if len(amount_supported_typos) == 1:
                    invoice = amount_supported_typos[0]
                    persist(
                        invoice,
                        voucher,
                        amount,
                        "fuzzy",
                        0.8,
                        "Near invoice reference, party, and TDS-adjusted amount",
                    )
                    continue
            remaining = amount
            for invoice in referenced:
                expected_amount = expected_cash(invoice, amount)
                allocation = min(
                    remaining,
                    max(0, expected_amount - allocated_by_invoice[invoice["document_no"]]),
                )
                if len(referenced) == 1:
                    allocation = min(
                        amount,
                        max(
                            0,
                            expected_amount
                            - allocated_by_invoice[invoice["document_no"]],
                        ),
                    )
                persist(
                    invoice,
                    voucher,
                    allocation,
                    "exact",
                    1.0,
                    f"Reference {invoice['reference']} in narration",
                )
                remaining -= allocation
            continue

        # A mistyped invoice reference can still be resolved against party and amount.
        amount_supported_typos = [
            invoice
            for invoice in fuzzy_references
            if any(
                abs(amount - value) <= AMOUNT_TOLERANCE_PAISE
                for value in cash_options(invoice)
            )
            or (
                allocated_by_invoice[invoice["document_no"]] > 0
                and amount
                <= max(
                    0,
                    expected_cash(invoice)
                    - allocated_by_invoice[invoice["document_no"]],
                )
            )
            or (
                partial_payment
                and amount < expected_cash(invoice)
            )
        ]
        if len(amount_supported_typos) == 1:
            invoice = amount_supported_typos[0]
            persist(
                invoice,
                voucher,
                min(
                    amount,
                    max(
                        0,
                        expected_cash(invoice)
                        - allocated_by_invoice[invoice["document_no"]],
                    ),
                ),
                "fuzzy",
                0.8,
                "Near invoice reference, party, and date window",
            )
            continue

        # A later unreferenced part-payment may continue settling a known open invoice.
        if partial_payment:
            previously_paid = [
                invoice
                for invoice in compatible
                if 0 < allocated_by_invoice[invoice["document_no"]]
                and amount
                <= max(
                    0,
                    expected_cash(invoice)
                    - allocated_by_invoice[invoice["document_no"]],
                )
            ]
            if len(previously_paid) == 1:
                invoice = previously_paid[0]
                persist(
                    invoice,
                    voucher,
                    amount,
                    "fuzzy",
                    0.8,
                    "Continued part-payment of the party's previously matched invoice",
                )
                continue

        # Exact cash pass, allowing any observed TDS rate but requiring a unique fit.
        exact_candidates = [
            invoice
            for invoice in compatible
            if any(
                abs(amount - expected) <= AMOUNT_TOLERANCE_PAISE
                for expected in cash_options(invoice)
            )
        ]
        if len(exact_candidates) == 1:
            invoice = exact_candidates[0]
            persist(
                invoice,
                voucher,
                amount,
                "fuzzy",
                0.85,
                "Party and amount match a recognized TDS-adjusted invoice cash amount",
            )
            continue
        if len(exact_candidates) > 1:
            ranked = sorted(
                [
                    (
                    _days_between(invoice["due_date"], voucher["txn_date"]),
                    invoice,
                    )
                    for invoice in exact_candidates
                ],
                key=lambda item: item[0],
            )
            if ranked[0][0] + 3 < ranked[1][0]:
                invoice = ranked[0][1]
                persist(
                    invoice,
                    voucher,
                    amount,
                    "fuzzy",
                    0.8,
                    "Party, amount, and closest due-date window",
                )
                continue

        # A combined payment may settle several invoices in one voucher.
        if voucher["party_id"]:
            pool = [
                invoice
                for invoice in compatible
                if (invoice["document_no"], voucher_no) not in linked_pairs
                and allocated_by_invoice[invoice["document_no"]] == 0
                and expected_cash(invoice) <= amount
            ]
            found: list[tuple[sqlite3.Row, ...]] = []
            for size in range(2, min(MULTI_RECORD_MAX_SIZE, len(pool)) + 1):
                for group in itertools.combinations(pool, size):
                    total = sum(expected_cash(invoice) for invoice in group)
                    if abs(total - amount) <= AMOUNT_TOLERANCE_PAISE:
                        found.append(group)
                if len(found) > 1:
                    break
            if len(found) == 1:
                for invoice in found[0]:
                    allocation = expected_cash(invoice)
                    persist(
                        invoice,
                        voucher,
                        allocation,
                        "fuzzy",
                        0.8,
                        "One Tally voucher settles multiple invoices for the party",
                    )

    return len(linked_pairs)
