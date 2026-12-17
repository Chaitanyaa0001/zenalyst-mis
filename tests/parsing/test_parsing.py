"""Tests for source-date, amount, and text parsing."""
import pytest
from mis.parsing import (
    parse_date, parse_amount, format_amount, tally_direction, bank_direction,
)


def test_dates_all_four_formats():
    assert parse_date("21.05.2026") == "2026-05-21"   # SAP
    assert parse_date("4-Jul-26") == "2026-07-04"     # Tally
    assert parse_date("2026-07-03") == "2026-07-03"   # Tally ISO
    assert parse_date("04/07/2026") == "2026-07-04"   # bank


def test_bad_dates_fail_loudly():
    for bad in ["", "31.02.2026", "4-Xyz-26", "2026/07/04"]:
        with pytest.raises(ValueError):
            parse_date(bad)


def test_amounts():
    assert parse_amount("16,11,944.26") == 161194426   # Indian grouping
    assert parse_amount("1611944.26") == 161194426     # bank, plain
    assert parse_amount("2,377.70") == 237770
    assert parse_amount("") is None
    assert parse_amount(None) is None


def test_amount_round_trip():
    assert format_amount(161194426) == "1611944.26"
    assert format_amount(590_00) == "590.00"


def test_directions():
    assert tally_direction(161194426, None) == "in"    # receipt
    assert tally_direction(None, 24405136) == "out"    # payment
    assert bank_direction(None, 161194426) == "in"
    assert bank_direction(24405136, None) == "out"
    with pytest.raises(ValueError):
        tally_direction(None, None)