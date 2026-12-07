import pandas as pd
from scripts.refresh_data import PORTS, ALIASES, month_from_text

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
