"""Write assessment CSV/JSON outputs and dashboard data."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path


MATCH_FIELDS = (
    "match_id",
    "left_source",
    "left_id",
    "right_source",
    "right_id",
    "match_type",
    "confidence",
    "reason",
)
EXCEPTION_FIELDS = ("source", "record_id", "exception_type", "note")


def _write_csv(path: Path, fields: tuple[str, ...], rows: list[dict[str, object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_outputs(
    connection: sqlite3.Connection,
    output_dir: str | Path,
    monthly_summary: dict[str, dict[str, object]],
) -> None:
    """Write all required output files and a dashboard data companion."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)

    match_rows = [
        dict(row)
        for row in connection.execute(
            """
            SELECT match_id, left_source, left_id, right_source, right_id,
                   match_type, confidence, reason
            FROM match_links
            ORDER BY link_id
            """
        )
    ]
    exception_rows = [
        dict(row)
        for row in connection.execute(
            """
            SELECT source, record_id, exception_type, note
            FROM exceptions
            ORDER BY source, record_id
            """
        )
    ]
    dashboard_exceptions = []
    date_queries = {
        "sap": "SELECT posting_date FROM sap_invoices WHERE document_no = ?",
        "tally": "SELECT txn_date FROM tally_vouchers WHERE voucher_no = ?",
        "bank": "SELECT txn_date FROM bank_lines WHERE txn_id = ?",
    }
    for row in exception_rows:
        date_row = connection.execute(
            date_queries[row["source"]], (row["record_id"],)
        ).fetchone()
        dashboard_exceptions.append(
            {
                **row,
                "txn_date": date_row[0] if date_row else "",
            }
        )
    _write_csv(directory / "matches.csv", MATCH_FIELDS, match_rows)
    _write_csv(directory / "exceptions.csv", EXCEPTION_FIELDS, exception_rows)
    with (directory / "mis_summary.json").open("w", encoding="utf-8") as file:
        json.dump(monthly_summary, file, indent=2, ensure_ascii=False)
        file.write("\n")

    dashboard_data = {
        "summary": monthly_summary,
        "exceptions": dashboard_exceptions,
        "match_count": len(match_rows),
    }
    with (directory / "dashboard_data.json").open("w", encoding="utf-8") as file:
        json.dump(dashboard_data, file, indent=2, ensure_ascii=False)
        file.write("\n")
    template_path = Path(__file__).resolve().parents[1] / "dashboard" / "index.html"
    template = template_path.read_text(encoding="utf-8")
    embedded_json = json.dumps(dashboard_data, ensure_ascii=False).replace("<", "\\u003c")
    (directory / "dashboard.html").write_text(
        template.replace("<!-- REPORT_DATA -->", embedded_json, 1), encoding="utf-8"
    )
