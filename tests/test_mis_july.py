import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
JULY_KEY = ROOT / "data" / "answer_key_july" / "mis_summary.json"


def test_all_july_mis_values_match_answer_key(completed_pipeline):
    _, _, summary = completed_pipeline
    expected = json.loads(JULY_KEY.read_text(encoding="utf-8"))["2026-07"]
    actual = summary["2026-07"]

    for field in (
        "revenue",
        "expenses",
        "net_cash_flow",
        "closing_bank_balance",
        "receivables_outstanding",
        "payables_outstanding",
        "unreconciled_count",
        "unreconciled_amount",
    ):
        assert abs(actual[field] - expected[field]) < 1, field

    assert actual["top_5_vendors"] == expected["top_5_vendors"]
