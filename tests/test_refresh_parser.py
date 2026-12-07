import pandas as pd
from scripts.refresh_data import (
    PORTS, ALIASES, month_from_text,
    find_month_column, has_monthly_cargo_table, parse_monthly_table_text,
)

def synthetic_table(table_format, month, target_index, deendayal_coastal):
    lines = ["TABLE-A : PORT-WISE MONTHLY CARGO TRAFFIC HANDLED" if table_format == "legacy"
             else "TABLE-1 : Major Port-wise Monthly Cargo handled"]
    lines.append(month.strftime("%B %Y"))
    for serial, port in enumerate(PORTS, start=1):
        if table_format == "legacy":
            overseas_row = "Overseas 5000 10.0 6000 11.0 50000 12.0"
            coastal_target = deendayal_coastal if port == "Deendayal" else 9000
            coastal_row = f"Coastal 4000 8.0 {coastal_target} 9.0 30000 7.0"
        else:
            overseas_row = "Overseas 5000 6000 11.0 10.0 50000 12.0"
            coastal_target = deendayal_coastal if port == "Deendayal" else 9000
            coastal_row = f"Coastal 4000 {coastal_target} 9.0 10.0 30000 7.0"
        if table_format == "legacy" and port == "Visakhapatnam":
            lines.extend([str(serial), "Visakhapatna", "m", overseas_row, coastal_row, "Total"])
        elif table_format == "legacy" and port == "New Mangalore":
            lines.extend([str(serial), "New", "Mangalore", overseas_row, coastal_row, "Total"])
        else:
            lines.extend([str(serial), port, overseas_row, coastal_row, "Total"])
        if serial == 1:
            # KDS and HDC detail rows follow SMP Kolkata; do not treat them
            # as independent authorities in the 12-port panel.
            lines.extend(["KDS", "Overseas 100 1.0 200 2.0", "HDC", "Coastal 300 3.0"])
    # All-port totals must never be attached to the previous port.
    lines.extend([
        "Total",
        "Overseas 46724 77.2 55001 77.6",
        "Coastal 13803 22.8 15877 22.4",
        "Total",
        "3",  # PDF page number may look like a repeated port serial after the table.
    ])
    return "\n".join(lines)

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

def test_legacy_parser_does_not_assign_grand_total_to_deendayal():
    month = pd.Timestamp("2023-11-01")
    text = synthetic_table("legacy", month, 2, 907)
    parsed = parse_monthly_table_text(text, month, "legacy")
    assert parsed[("Deendayal", "coastal")] == 907
    assert parsed[("SMP Kolkata", "coastal")] == 9000

def test_modern_parser_selects_report_month_column():
    month = pd.Timestamp("2024-10-01")
    text = synthetic_table("modern", month, 1, 1122065)
    parsed = parse_monthly_table_text(text, month, "modern")
    assert parsed[("Deendayal", "coastal")] == 1122065
