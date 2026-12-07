import pandas as pd
from scripts.refresh_data import PORTS, ALIASES, month_from_text, find_month_column, has_monthly_cargo_table

def test_month_from_report_title():
    assert month_from_text("Monthly Cargo Traffic handled at Major Ports during September 2026") == pd.Timestamp("2026-09-01")

def test_twelve_port_authorities():
    assert len(PORTS) == 12
    assert len(set(PORTS)) == 12

def test_kolkata_child_units_are_excluded():
    assert "smp kolkata" in ALIASES
    assert "kds" not in ALIASES
    assert "hdc" not in ALIASES

def test_port_aliases():
    assert ALIASES["jawaharlal nehru"] == "JNPA"
    assert ALIASES["voc"] == "V.O. Chidambaranar"

def test_multirow_month_header_is_combined():
    table = [
        ["S. No.", "Name of Ports", "Cargo type", "November 2024 (P)", "November 2025 (A)", "November 2025 (A)"],
        ["(1)", "(2)", "(3)", "Cargo handled", "Cargo handled", "Percent share"],
    ]
    assert find_month_column(table, pd.Timestamp("2025-11-01")) == (4, "Advance estimate")

def test_legacy_header_month_value_column():
    table = [
        ["S. No.", "Name of Ports", "Cargo category", "November 2022 (P)", "% share", "November 2023 (P)", "% share"],
        ["", "", "", "Cargo handled", "", "Cargo handled", ""],
    ]
    assert find_month_column(table, pd.Timestamp("2023-11-01")) == (5, "Provisional estimate")

def test_official_heading_allows_port_wise_spacing():
    assert has_monthly_cargo_table("TABLE-1 : Major Port -wise Monthly Cargo handled")
    assert has_monthly_cargo_table("TABLE 1 : Major Port-wise Monthly Cargo handled")

def test_legacy_archive_september_typo():
    assert month_from_text("Septmber 2024 Major Ports report") == pd.Timestamp("2024-09-01")
