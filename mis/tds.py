"""Learn TDS rates from referenced payments and calculate expected cash."""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP

from mis.config import (
    DEFAULT_CUSTOMER_TDS_RATE,
    DEFAULT_VENDOR_TDS_RATE,
    KNOWN_TDS_RATES,
    TDS_LEARNING_MONTH,
)


def expected_cash_amount(
    net_amount_paise: int,
    gross_amount_paise: int,
    rate_percent: Decimal | str | float,
) -> int:
    """Return gross less TDS, rounded to the nearest whole rupee."""
    rate = Decimal(str(rate_percent))
    net_rupees = Decimal(net_amount_paise) / 100
    tds_rupees = (net_rupees * rate / 100).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return gross_amount_paise - int(tds_rupees) * 100


def _normalized_reference(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def learn_tds_rates(
    connection: sqlite3.Connection,
    learning_month: str = TDS_LEARNING_MONTH,
) -> dict[str, Decimal]:
    """Infer rates from full, explicitly referenced payments in the baseline month."""
    votes: dict[str, Counter[Decimal]] = defaultdict(Counter)
    evidence: Counter[str] = Counter()
    invoices = connection.execute(
        """
        SELECT document_no, document_type, party_id, reference,
               net_amount_paise, gross_amount_paise
        FROM sap_invoices
        WHERE reference != ''
        """
    ).fetchall()
    vouchers = connection.execute(
        """
        SELECT voucher_no, txn_date, voucher_type, party_id, narration,
               debit_paise, credit_paise
        FROM tally_vouchers
        WHERE voucher_type IN ('Receipt', 'Payment')
          AND txn_date LIKE ?
        """,
        (f"{learning_month}%",),
    ).fetchall()

    for invoice in invoices:
        reference = _normalized_reference(invoice["reference"])
        if not reference:
            continue
        expected_voucher_type = (
            "Receipt" if invoice["document_type"] == "Sales" else "Payment"
        )
        for voucher in vouchers:
            if (
                voucher["voucher_type"] != expected_voucher_type
                or voucher["party_id"] != invoice["party_id"]
                or reference not in _normalized_reference(voucher["narration"])
            ):
                continue
            cash = voucher["debit_paise"] or voucher["credit_paise"]
            matching_rates = [
                rate
                for rate in KNOWN_TDS_RATES
                if expected_cash_amount(
                    invoice["net_amount_paise"],
                    invoice["gross_amount_paise"],
                    rate,
                )
                == cash
            ]
            if len(matching_rates) == 1:
                rate = matching_rates[0]
                votes[invoice["party_id"]][rate] += 1
                evidence[invoice["party_id"]] += 1

    learned: dict[str, Decimal] = {}
    party_types = {
        row["party_id"]: row["party_type"]
        for row in connection.execute("SELECT party_id, party_type FROM parties")
    }
    for party_id, party_type in party_types.items():
        if votes[party_id]:
            # Deterministic tie break favors the lower rate rather than overstate cash.
            rate = max(
                votes[party_id],
                key=lambda candidate: (votes[party_id][candidate], -candidate),
            )
            source = "referenced_full_payments"
            count = evidence[party_id]
        else:
            rate = (
                DEFAULT_CUSTOMER_TDS_RATE
                if party_type == "Customer"
                else DEFAULT_VENDOR_TDS_RATE
            )
            source = "document_type_fallback"
            count = 0
        learned[party_id] = rate
        connection.execute(
            """
            INSERT INTO tds_rates (party_id, rate_percent, evidence_count, learned_from)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(party_id) DO UPDATE SET
                rate_percent = excluded.rate_percent,
                evidence_count = excluded.evidence_count,
                learned_from = excluded.learned_from
            """,
            (party_id, str(rate), count, source),
        )
    return learned


def rate_for_party(
    party_id: str | None,
    party_type: str,
    learned_rates: dict[str, Decimal],
) -> Decimal:
    """Get a learned rate or the documented party-type fallback."""
    if party_id and party_id in learned_rates:
        return learned_rates[party_id]
    return (
        DEFAULT_CUSTOMER_TDS_RATE
        if party_type == "Customer"
        else DEFAULT_VENDOR_TDS_RATE
    )


def tds_rate_summary(learned_rates: dict[str, Decimal]) -> dict[str, int]:
    """Count party assignments by their rate for diagnostics and documentation."""
    result: Counter[str] = Counter(str(rate) for rate in learned_rates.values())
    return dict(sorted(result.items()))
