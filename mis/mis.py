"""Calculate monthly management information from imported and linked records."""

from __future__ import annotations

import sqlite3
import calendar
from collections import defaultdict
from decimal import Decimal

from mis.config import DEFAULT_CUSTOMER_TDS_RATE, DEFAULT_VENDOR_TDS_RATE
from mis.tds import expected_cash_amount


def _rupees(paise: int) -> float:
    return float(Decimal(paise) / 100)


def calculate_monthly_mis(
    connection: sqlite3.Connection,
) -> dict[str, dict[str, object]]:
    """Calculate all seven assessment figures for each bank-statement month."""
    months = [
        row["month"]
        for row in connection.execute(
            """
            SELECT DISTINCT substr(txn_date, 1, 7) AS month
            FROM bank_lines
            ORDER BY month
            """
        )
    ]
    rates = {
        row["party_id"]: Decimal(row["rate_percent"])
        for row in connection.execute("SELECT party_id, rate_percent FROM tds_rates")
    }
    invoices = connection.execute(
        """
        SELECT document_no, posting_date, document_type, party_id, party_name,
               net_amount_paise, gross_amount_paise
        FROM sap_invoices
        ORDER BY posting_date, document_no
        """
    ).fetchall()
    allocations = connection.execute(
        """
        SELECT a.document_no, a.voucher_no, a.amount_paise, v.txn_date
        FROM match_allocations AS a
        JOIN tally_vouchers AS v ON v.voucher_no = a.voucher_no
        """
    ).fetchall()
    allocations_by_invoice: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for allocation in allocations:
        allocations_by_invoice[allocation["document_no"]].append(allocation)

    results: dict[str, dict[str, object]] = {}
    for month in months:
        # ISO date comparison is lexicographically chronological; clamp to the
        # real final day for February and 30-day months.
        month_end = f"{month}-{calendar.monthrange(int(month[:4]), int(month[5:]))[1]:02d}"
        month_invoices = [
            invoice
            for invoice in invoices
            if invoice["posting_date"].startswith(month)
        ]
        revenue = sum(
            invoice["net_amount_paise"]
            for invoice in month_invoices
            if invoice["document_type"] == "Sales"
        )
        expenses = sum(
            invoice["net_amount_paise"]
            for invoice in month_invoices
            if invoice["document_type"] == "Purchase"
        )

        receivables = 0
        payables = 0
        for invoice in invoices:
            if invoice["posting_date"] > month_end:
                continue
            matching_rate = rates.get(invoice["party_id"])
            if matching_rate is None:
                matching_rate = (
                    DEFAULT_CUSTOMER_TDS_RATE
                    if invoice["document_type"] == "Sales"
                    else DEFAULT_VENDOR_TDS_RATE
                )
            expected = expected_cash_amount(
                invoice["net_amount_paise"],
                invoice["gross_amount_paise"],
                matching_rate,
            )
            paid = sum(
                allocation["amount_paise"]
                for allocation in allocations_by_invoice[invoice["document_no"]]
                if allocation["txn_date"] <= month_end
            )
            if paid >= expected:
                continue
            if invoice["document_type"] == "Sales":
                receivables += invoice["gross_amount_paise"]
            else:
                payables += invoice["gross_amount_paise"]

        bank_rows = connection.execute(
            """
            SELECT b.txn_id, b.debit_paise, b.credit_paise, b.balance_paise
            FROM bank_lines AS b
            WHERE b.txn_date LIKE ?
            ORDER BY b.statement_order
            """,
            (f"{month}%",),
        ).fetchall()
        credits = sum(row["credit_paise"] or 0 for row in bank_rows)
        debits = sum(row["debit_paise"] or 0 for row in bank_rows)
        closing_balance = bank_rows[-1]["balance_paise"] if bank_rows else 0
        unreconciled = connection.execute(
            """
            SELECT b.debit_paise, b.credit_paise
            FROM bank_lines AS b
            WHERE b.txn_date LIKE ?
              AND NOT EXISTS (
                  SELECT 1 FROM match_links AS m
                  WHERE m.left_source = 'tally'
                    AND m.right_source = 'bank'
                    AND m.right_id = b.txn_id
              )
            """,
            (f"{month}%",),
        ).fetchall()
        unreconciled_amount = sum(
            abs(row["debit_paise"] or row["credit_paise"] or 0)
            for row in unreconciled
        )
        vendor_totals: dict[str, int] = defaultdict(int)
        for invoice in month_invoices:
            if invoice["document_type"] == "Purchase":
                vendor_totals[invoice["party_name"]] += invoice["net_amount_paise"]
        top_vendors = [
            {"vendor": name, "net_amount": _rupees(amount)}
            for name, amount in sorted(
                vendor_totals.items(), key=lambda item: (-item[1], item[0])
            )[:5]
        ]

        results[month] = {
            "revenue": _rupees(revenue),
            "expenses": _rupees(expenses),
            "net_cash_flow": _rupees(credits - debits),
            "closing_bank_balance": _rupees(closing_balance),
            "receivables_outstanding": _rupees(receivables),
            "payables_outstanding": _rupees(payables),
            "top_5_vendors": top_vendors,
            "unreconciled_count": len(unreconciled),
            "unreconciled_amount": _rupees(unreconciled_amount),
        }
    return results
