from pathlib import Path

import pytest

from mis.db import clear_match_links, connect_database
from mis.exceptions import build_exceptions
from mis.export import write_outputs
from mis.ingest import ingest_files
from mis.match_sap_tally import run_sap_tally_matching
from mis.match_tally_bank import run_tally_bank_matching
from mis.mis import calculate_monthly_mis
from mis.parties import map_parties
from mis.tds import learn_tds_rates


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "Zenalyst_MIS_Assignment_Data"


@pytest.fixture(scope="session")
def completed_pipeline(tmp_path_factory):
    output = tmp_path_factory.mktemp("pipeline-output")
    connection = connect_database(output / "mis.sqlite")
    try:
        ingest_files(DATA, connection)
        with connection:
            map_parties(connection)
            connection.execute("DELETE FROM tds_rates")
            rates = learn_tds_rates(connection)
            clear_match_links(connection)
            run_sap_tally_matching(connection, rates)
            run_tally_bank_matching(connection)
            build_exceptions(connection)
            summary = calculate_monthly_mis(connection)
            write_outputs(connection, output, summary)
        yield connection, output, summary
    finally:
        connection.close()
