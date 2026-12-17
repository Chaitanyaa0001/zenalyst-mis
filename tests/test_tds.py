import json
from decimal import Decimal

from mis.config import KNOWN_TDS_RATES
from mis.tds import expected_cash_amount


def test_tds_calculation_rounds_deduction_to_nearest_rupee():
    assert expected_cash_amount(19_081_434, 24_424_236, Decimal("0.1")) == 24_405_136


def test_learned_rates_use_supported_clusters(completed_pipeline):
    connection, _, _ = completed_pipeline
    learned = {
        Decimal(row["rate_percent"])
        for row in connection.execute("SELECT rate_percent FROM tds_rates")
    }
    assert learned
    assert learned <= set(KNOWN_TDS_RATES)


def test_dashboard_summary_is_same_as_assessment_summary(completed_pipeline):
    _, output, summary = completed_pipeline
    dashboard = json.loads(
        (output / "dashboard_data.json").read_text(encoding="utf-8")
    )
    assert dashboard["summary"] == summary
    assert dashboard["match_count"] > 0
