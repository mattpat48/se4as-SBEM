"""V22: Planner pause (autonomy ON/OFF), per-device manual holds, real execution outcomes."""
from __future__ import annotations

import time

from test_planner_mapek import DummyAdapter, DummyMqttClient, TwoTierPlanner

FIRE = {"smoke": 25.0, "temperature": 60.0}


def make(fail_devices=None):
    adapter, mqtt = DummyAdapter(fail_devices), DummyMqttClient()
    return TwoTierPlanner(adapter=adapter, mqtt_client=mqtt, policies={"min_replan_interval_s": 0.0}), adapter, mqtt


def risk(p, area, unit, name, sev, details=None):
    p.on_mqtt_message(f"Complex/analysis/{area}/{unit}/risk/{name}",
                      {"area": area, "unit_id": unit, "risk": name, "severity": sev, "details": details or {},
                       "timestamp": time.time()})


def seed_apartment(p, area, unit, temp=17.0, outdoor=5.0):
    for k, v in {"temperature": temp, "humidity": 50.0, "co2": 600.0, "power": 300.0}.items():
        p.on_mqtt_message(f"Complex/monitored/{area}/{unit}/{k}", {"value": v, "quality": "ok"})
    p.on_mqtt_message("Complex/monitored/park/park/temperature", {"value": outdoor, "quality": "ok"})


def sent(adapter):
    return [(u, d, c) for _, u, d, c in adapter.commands]


def published(mqtt, topic):
    return [(data, retain) for t, data, retain in mqtt.published if t == topic]


# ------------------------------------------------------------------ autonomy

def test_autonomy_off_sends_nothing():
    p, adapter, _ = make()
    seed_apartment(p, "A", "A-2-1")
    p.set_autonomy(False)
    risk(p, "A", "A-2-1", "fire", 100, FIRE)
    assert p.is_tier1_active("A", "A-2-1")        # knowledge still updated
    assert p.plan_for_apartment("A", "B-1-1", force=True) is None
    assert p.run_periodic_cycle() == []
    assert adapter.commands == []


def test_resume_replays_restores_then_active_hazards():
    p, adapter, _ = make()
    risk(p, "A", "A-2-1", "fire", 100, FIRE)
    assert ("A-2-1", "sprinkler", {"state": "on"}) in sent(adapter)
    p.set_autonomy(False)
    risk(p, "A", "A-2-1", "fire", 0)
    risk(p, "B", "B-1-1", "gas_co_leak", 80, {"gas": 20.0})
    adapter.commands.clear()
    p.set_autonomy(True)
    cmds = sent(adapter)
    i_restore = cmds.index(("A-2-1", "sprinkler", {"state": "off"}))
    assert ("A", "entrance_lock", {"mode": "locked"}) in cmds
    i_gas = cmds.index(("B-1-1", "gas_valve", {"position": "closed"}))
    assert i_restore < i_gas


def test_autonomy_state_published_retained():
    p, _, mqtt = make()
    p.set_hold("A-1-2.window", True)
    p.set_autonomy(False)
    data, retain = published(mqtt, "Complex/autonomy")[-1]
    assert retain and data["enabled"] is False
    assert data["holds"] == [{"device_id": "A-1-2.window", "since_ts": data["holds"][0]["since_ts"], "overridden": False}]


# ------------------------------------------------------------------ holds

def test_hold_fixes_device_in_tier2():
    p, adapter, _ = make()
    seed_apartment(p, "A", "A-1-2", temp=16.0)
    p.on_mqtt_message("Complex/monitored/A/A-1-2/window", {"kind": "actuator", "state": {"position": "open"}, "power_w": 0})
    p.set_hold("A-1-2.window", True)
    seen = {}
    original = p.utility_planner.select_best_plan

    def spy(**kw):
        seen.update(kw.get("faulty_actuators") or {})
        return original(**kw)

    p.utility_planner.select_best_plan = spy
    plan = p.plan_for_apartment("A", "A-1-2", force=True)
    assert plan is not None and plan["held_actuators"] == ["window"]
    assert seen["window"] == {"position": "open"}
    assert not any(d == "window" for _, d, _ in sent(adapter))


def test_hold_skipped_in_park_tier2():
    p, adapter, _ = make()
    for k, v in {"soil_moisture": 50.0, "rain_level": 0.0, "temperature": 18.0, "light": 20000.0, "wind_speed": 5.0}.items():
        p.on_mqtt_message(f"Complex/monitored/park/park/{k}", {"value": v, "quality": "ok"})
    p.set_hold("park.fountain_pump", True)
    p.plan_park_and_microgrid()
    assert not any(d == "fountain_pump" for _, d, _ in sent(adapter))


def test_tier1_overrides_hold_and_releases_when_complex_clear():
    p, adapter, _ = make()
    p.set_hold("A-1-2.sprinkler", True)
    risk(p, "A", "A-1-2", "fire", 100, FIRE)
    risk(p, "B", "B-2-1", "fire", 100, FIRE)
    assert ("A-1-2", "sprinkler", {"state": "on"}) in sent(adapter)
    assert p.holds["A-1-2.sprinkler"]["overridden"] is True
    risk(p, "A", "A-1-2", "fire", 0)
    assert "A-1-2.sprinkler" in p.holds
    risk(p, "B", "B-2-1", "fire", 0)
    assert "A-1-2.sprinkler" not in p.holds


def test_fault_detection_still_runs_on_held_device():
    p, _, _ = make()
    seed_apartment(p, "A", "A-1-2", temp=30.0)
    p.set_hold("A-1-2.hvac", True)
    p.on_mqtt_message("Complex/monitored/A/A-1-2/hvac",
                      {"kind": "actuator", "state": {"mode": "cool", "setpoint": 22}, "power_w": 0})
    assert "hvac" in p.faulty_actuators["A-1-2"]


def test_control_topics_and_results():
    p, _, mqtt = make()
    p.on_mqtt_message("Complex/control/hold", {"request_id": "r1", "device_id": "A-1-2.window", "hold": True})
    p.on_mqtt_message("Complex/control/hold", {"request_id": "r2", "device_id": "bad", "hold": True})
    p.on_mqtt_message("Complex/control/autonomy", {"request_id": "r3", "enabled": "no"})
    p.on_mqtt_message("Complex/control/hold", {"request_id": "r4", "release_all": True})
    res = {d["request_id"]: d for d, _ in published(mqtt, "Complex/control/result")}
    assert res["r1"]["status"] == "ok" and res["r1"]["topic"] == "Complex/control/hold"
    assert res["r2"]["status"] == "rejected" and res["r3"]["status"] == "rejected"
    assert res["r4"]["status"] == "ok" and p.holds == {}
    p.on_mqtt_message("Complex/control/result", {"request_id": "zz", "status": "ok"})   # someone else's: ignored


# ------------------------------------------------------------------ real execution outcomes

def test_execution_report_has_real_results():
    p, _, mqtt = make(fail_devices={"A-2-1.sprinkler"})
    risk(p, "A", "A-2-1", "fire", 100, FIRE)
    rep, retain = published(mqtt, "Complex/execution/A/A-2-1")[-1]
    assert retain and rep["status"] == "partial"
    by_dev = {(c["unit_id"], c["device"]): c for c in rep["commands_sent"]}
    assert by_dev[("A-2-1", "sprinkler")]["result"] == "no_ack"
    assert by_dev[("A-2-1", "gas_valve")]["result"] == "ok"
    assert rep["commands_ok"] == rep["commands_total"] - 1


def test_tier2_report_same_format():
    p, _, mqtt = make()
    seed_apartment(p, "A", "A-1-2", temp=29.0, outdoor=30.0)       # hot: Tier 2 chooses active cooling
    plan = p.plan_for_apartment("A", "A-1-2", force=True)
    assert plan["commands_sent"]                       # Complex/plan keeps its dict
    rep, _ = published(mqtt, "Complex/execution/A/A-1-2")[-1]
    assert isinstance(rep["commands_sent"], list) and rep["status"] == "ok"
    assert set(rep["commands_sent"][0]) == {"unit_id", "device", "command", "result"}


def test_held_command_not_counted_as_failure():
    p, _, mqtt = make()
    p.set_hold("A-1-2.sprinkler", True)
    p.set_autonomy(False)
    p.set_autonomy(True)
    risk(p, "A", "A-1-2", "fire", 100, FIRE)          # tier 1 overrides: sprinkler is sent and ok
    rep, _ = published(mqtt, "Complex/execution/A/A-1-2")[-1]
    assert rep["status"] == "ok"


def test_faults_topic_on_change():
    p, _, mqtt = make(fail_devices={"A-1-2.hvac"})
    seed_apartment(p, "A", "A-1-2", temp=29.0, outdoor=30.0)
    p.plan_for_apartment("A", "A-1-2", force=True)
    p.run_periodic_cycle()
    msgs = published(mqtt, "Complex/execution/A/A-1-2/faults")
    assert msgs and msgs[-1][1] is True and msgs[-1][0]["faults"]["hvac"]["mode"] == "no_ack"
    n = len(msgs)
    p.run_periodic_cycle()
    assert len(published(mqtt, "Complex/execution/A/A-1-2/faults")) == n
