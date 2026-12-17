from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from mis.db import connect_database
from mis.db import clear_match_links
from mis.exceptions import build_exceptions
from mis.export import write_outputs
from mis.ingest import ingest_files
from mis.match_sap_tally import run_sap_tally_matching
from mis.match_tally_bank import run_tally_bank_matching
from mis.mis import calculate_monthly_mis
from mis.parties import map_parties
from mis.tds import learn_tds_rates

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run",
        description="Load SAP, Tally, and bank data into the MIS database.",
    )
    parser.add_argument(
        "--input", type=Path, required=True, help="folder containing the source CSV files"
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="folder for the SQLite database"
    )
    args = parser.parse_args(argv)

    args.output.mkdir(parents=True, exist_ok=True)
    database_path = args.output / "mis.sqlite"
    connection = connect_database(database_path)
    try:
        counts = ingest_files(args.input, connection)
        with connection:
            party_counts = map_parties(connection)
            connection.execute("DELETE FROM tds_rates")
            learned_rates = learn_tds_rates(connection)
            clear_match_links(connection)
            sap_tally_links = run_sap_tally_matching(connection, learned_rates)
            tally_bank_links = run_tally_bank_matching(connection)
            exception_count = build_exceptions(connection)
            monthly_summary = calculate_monthly_mis(connection)
            write_outputs(connection, args.output, monthly_summary)
    finally:
        connection.close()

    print(f"Database: {database_path}")
    for table, count in counts.items():
        print(f"{table}: {count} source rows")
    print(f"Party resolution: {party_counts}")
    print(f"Learned TDS rates: {len(learned_rates)} parties")
    print(f"SAP-to-Tally links: {sap_tally_links}")
    print(f"Tally-to-bank links: {tally_bank_links}")
    print(f"Exceptions: {exception_count}")
    print(f"Monthly MIS periods: {len(monthly_summary)}")
    print(f"Outputs: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())