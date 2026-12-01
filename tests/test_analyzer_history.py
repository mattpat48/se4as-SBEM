"""The Analyzer keeps a history of comfort and fire risk for the Knowledge base (Grafana)."""
import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "analyzer"))

from engine import AnalyzerEngine  # noqa: E402


def _run(unit_id: str, area: str, sensors: dict) -> dict:
    engine = AnalyzerEngine()
    for typ, value in sensors.items():
        engine.process_monitored(None, f"Complex/monitored/{area}/{unit_id}/{typ}", {"value": value})
    rows = engine.run_periodic_analysis(MagicMock())
    return {(r["unit_id"], r["type"]): r["value"] for r in rows}


def test_records_comfort_and_zero_fire_risk_when_all_is_calm():
    rows = _run("A-2-1", "A", {"temperature": 22.5, "humidity": 50.0, "smoke": 0.0})
    assert rows[("A-2-1", "comfort_index")] == 100.0
    assert rows[("A-2-1", "fire_risk")] == 0.0


def test_records_fire_severity():
    rows = _run("A-2-1", "A", {"temperature": 22.0, "smoke": 4.0})
    assert rows[("A-2-1", "fire_risk")] == 60.0


def test_records_nothing_for_units_without_fire_sensors():
    rows = _run("park", "park", {"seismic": 0.2})
    assert rows == {}
