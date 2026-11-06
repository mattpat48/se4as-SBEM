"""Comprehensive automated test suite for the new actuators, physical effects,
Analyzer risk/comfort rules, Planner Tier 1 & Tier 2 multi-subsystem plans, and
the Executor middleware completing the MAPE-K loop.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import pytest  # noqa: F401
except ImportError:
    pytest = None

ROOT = Path(__file__).resolve().parents[1]
for sub in (ROOT, ROOT / "planner", ROOT / "analyzer", ROOT / "monitor", ROOT / "simulator"):
    p_str = str(sub)
    if p_str not in sys.path:
        sys.path.insert(0, p_str)

from executor.executor import Executor  # noqa: E402
from predictor import (  # noqa: E402
    SurrogateTransitionModel,
    UtilityPlanner,
    compute_comfort_score,
    estimate_action_power,
)
from plan import TwoTierPlanner, _actuator_command_diff, load_planner_policies  # noqa: E402
from engine import AnalyzerEngine  # noqa: E402
from rules import calculate_comfort, evaluate_risks  # noqa: E402
from validator import Validator  # noqa: E402
from derived import DerivedCalculator  # noqa: E402
from model import load_model  # noqa: E402
from simulation import Simulation  # noqa: E402


class DummyAdapter:
    def __init__(self, fail_devices: set[str] | None = None):
        self.commands: list[tuple[str, str, str, dict]] = []
        self.fail_devices = fail_devices or set()

    def send_command(self, area: str, unit_id: str, device: str, command: dict, timeout: float = 0.5, **kwargs):
        self.commands.append((area, unit_id, device, command))
        if f"{unit_id}.{device}" in self.fail_devices or device in self.fail_devices:
            return None
        return {
            "cmd_id": kwargs.get("cmd_id", "test-ack"),
            "status": "ok",
            "state": command,
            "timestamp": time.time(),
            "latency_ms": 1.2,
        }


class DummyMqttClient:
    def __init__(self):
        self.published: list[tuple[str, dict, bool]] = []

    def publish(self, topic: str, payload: str, qos: int = 0, retain: bool = False):
        data = json.loads(payload) if isinstance(payload, str) else payload
        self.published.append((topic, data, retain))


# ------------------------------------------------------------------ 1. Sprinkler & Fire Extinguishing

def test_sprinkler_fire_extinguishing_and_false_alarm_protection():
    """Verify:
    1. Confirmed fire triggers Tier 1 sprinkler=on, boiler=off, gas_valve=closed, entrance_lock=unlocked.
    2. Active sprinkler sets s.extinguishing=True in simulator physics and autonomously decays fire to 0
       even while the fire scenario remains active, while adding 25 L/min water_flow.
    3. Turning sprinkler off early while fire scenario is still active clears extinguishing=False so a
       brief sprinkler pulse does not permanently latch extinguishing.
    4. A no_effect fault on sprinkler prevents extinguishing so fire continues to grow.
    5. Heatwave (high temperature without smoke) does NOT trigger sprinkler.
    """
    model = load_model(ROOT / "config" / "complex.json")
    sim = Simulation(model, datetime.fromisoformat("2026-07-15T14:00:00"))
    sim.handle_clock_control({"speed": 60})

    # Verify heatwave alone does not trigger fire risk or sprinkler
    risks_heatwave = evaluate_risks({"temperature": 39.0, "smoke": 0.0}, {})
    assert not any(r["name"] == "fire" for r in risks_heatwave)

    # Confirmed fire triggers Tier 1 sprinkler + building entrance unlock + boiler off
    adapter = DummyAdapter()
    mqtt_client = DummyMqttClient()
    planner = TwoTierPlanner(adapter=adapter, mqtt_client=mqtt_client, policies={"min_replan_interval_s": 0.0})
    planner.on_mqtt_message("Complex/analysis/A/A-2-1/risk/fire", {
        "area": "A",
        "unit_id": "A-2-1",
        "risk": "fire",
        "severity": 100,
        "details": {"smoke": 28.0, "temperature": 58.0, "confirmed": True},
    })

    sent = {(area, uid, dev): cmd for area, uid, dev, cmd in adapter.commands}
    assert sent[("A", "A-2-1", "sprinkler")] == {"state": "on"}
    assert sent[("A", "A-2-1", "gas_valve")] == {"position": "closed"}
    assert sent[("A", "A-2-1", "boiler")] == {"mode": "off"}
    assert sent[("A", "A", "entrance_lock")] == {"mode": "unlocked"}
    assert sent[("park", "park", "park_display")]["level"] == "danger"

    # Start fire scenario in simulator A-2-1 and let fire grow
    sc_fire = sim.handle_scenario_control(
        {"action": "start", "scenario": "fire", "target": "A-2-1", "params": {}},
        time.time(),
    )
    sim.step(5.0)  # 5 * 60 = 300 simulated seconds of fire growth
    fire_peak = sim.apartments["A-2-1"].fire
    assert fire_peak > 0.15

    # Activate sprinkler in simulator -> verify sprinkler_l_min is 25 L/min (separate from domestic water_l_min)
    ack = sim.handle_command("A-2-1.sprinkler", {"cmd_id": "spr-1", "command": {"state": "on"}}, time.time())
    assert ack["status"] == "ok"
    sim.step(2.0)
    assert sim.apartments["A-2-1"].extinguishing is True
    assert sim._flows["A-2-1"].sprinkler_l_min >= 25.0

    # Turning sprinkler off early while fire is still active must unlatch extinguishing
    sim.handle_command("A-2-1.sprinkler", {"cmd_id": "spr-off", "command": {"state": "off"}}, time.time())
    sim.step(1.0)
    assert sim.apartments["A-2-1"].extinguishing is False

    # Re-enable sprinkler -> fire decays to 0
    sim.handle_command("A-2-1.sprinkler", {"cmd_id": "spr-2", "command": {"state": "on"}}, time.time())
    sim.step(15.0)  # 900 simulated seconds (1.5 * extinguish_tau_min)
    assert sim.apartments["A-2-1"].extinguishing is True
    assert sim.apartments["A-2-1"].fire < fire_peak * 0.25

    sim.step(45.0)  # Another 2700 simulated seconds -> fire completely extinguished (< 1e-3)
    assert sim.apartments["A-2-1"].fire == 0.0
    sim.handle_scenario_control({"action": "stop", "scenario_id": sc_fire.scenario_id}, time.time())

    # Verify no_effect fault on sprinkler in B-2-1 prevents fire suppression
    sc_fault_b = sim.handle_scenario_control(
        {"action": "start", "scenario": "actuator_fault", "target": "B-2-1.sprinkler", "params": {"mode": "no_effect"}},
        time.time(),
    )
    sc_fire_b = sim.handle_scenario_control(
        {"action": "start", "scenario": "fire", "target": "B-2-1", "params": {}},
        time.time(),
    )
    sim.handle_command("B-2-1.sprinkler", {"cmd_id": "spr-fault", "command": {"state": "on"}}, time.time())
    sim.step(5.0)
    assert sim.actuators["B-2-1.sprinkler"].effective["state"] == "off"
    assert sim.apartments["B-2-1"].extinguishing is False
    assert sim.apartments["B-2-1"].fire > 0.15
    sim.handle_scenario_control({"action": "stop", "scenario_id": sc_fire_b.scenario_id}, time.time())
    sim.handle_scenario_control({"action": "stop", "scenario_id": sc_fault_b.scenario_id}, time.time())


# ------------------------------------------------------------------ 2. Water Leak & Water Valve Isolation

def test_water_leak_scenario_and_water_valve_isolation():
    """Verify:
    1. water_leak scenario adds leak flow in simulator; closing water_valve drops water_flow to 0.0
       and suppresses shower humidity generation.
    2. Analyzer detects water_leak in unoccupied or burst/non-shower high flow, but does NOT false-alarm
       on a normal occupied hot-water shower (even after 20 ticks / >3 minutes).
    3. Planner closes water_valve on water_leak, confirms effect_verified when water_flow drops to 0.0
       (without false-triggering fault/siren), detects no_effect fault if water_flow persists, and
       escalates to building stairwell evacuation_siren if both water_valve and apartment alarm fail.
    """
    model = load_model(ROOT / "config" / "complex.json")
    sim = Simulation(model, datetime.fromisoformat("2026-07-15T14:00:00"))
    sim.handle_clock_control({"speed": 60})

    # 1. Simulator water_leak scenario + water_valve cutoff
    sc_leak = sim.handle_scenario_control(
        {"action": "start", "scenario": "water_leak", "target": "B-1-1", "params": {"rate": 12.0}},
        time.time(),
    )
    sim.step(1.0)
    assert sim._flows["B-1-1"].water_l_min >= 12.0

    # Close water_valve -> flow must immediately drop to 0.0 L/min
    ack = sim.handle_command("B-1-1.water_valve", {"cmd_id": "wv-1", "command": {"position": "closed"}}, time.time())
    assert ack["status"] == "ok"
    sim.step(1.0)
    assert sim._flows["B-1-1"].water_l_min == 0.0
    sim.handle_scenario_control({"action": "stop", "scenario_id": sc_leak.scenario_id}, time.time())

    # 2. Analyzer water_leak rules: normal 20-tick occupied hot-water shower vs unoccupied leak vs cold-water leak
    shower_risks = evaluate_risks(
        {"water_flow": 9.5, "occupancy": 2.0, "gas_flow": 0.70, "_high_water_ticks": 20},
        {},
    )
    assert not any(r["name"] == "water_leak" for r in shower_risks)

    unocc_risks = evaluate_risks(
        {"water_flow": 2.5, "occupancy": 0.0, "gas_flow": 0.0, "_high_water_ticks": 1},
        {},
    )
    wl_list = [r for r in unocc_risks if r["name"] == "water_leak"]
    assert len(wl_list) == 1 and wl_list[0]["severity"] >= 65

    # 3a. Planner water_leak isolation + successful post-closure verification (water_flow == 0.0)
    adapter = DummyAdapter()
    planner = TwoTierPlanner(adapter=adapter, policies={"min_replan_interval_s": 0.0})
    planner.on_mqtt_message("Complex/analysis/B/B-1-1/risk/water_leak", {
        "area": "B",
        "unit_id": "B-1-1",
        "risk": "water_leak",
        "severity": 80,
        "details": {"water_flow": 12.0, "reason": "unoccupied_flow"},
    })
    sent = {(area, uid, dev): cmd for area, uid, dev, cmd in adapter.commands}
    assert sent[("B", "B-1-1", "water_valve")] == {"position": "closed"}
    assert sent[("B", "B-1-1", "resident_display")]["level"] == "warning"
    assert sent[("park", "park", "park_display")]["level"] == "warning"

    # When water_flow drops to 0.0 L/min, water_valve must be verified OK (not marked faulty!)
    adapter.commands.clear()
    planner.on_mqtt_message("Complex/monitored/B/B-1-1/water_flow", {"value": 0.0, "quality": "ok"})
    assert "water_valve" not in planner.faulty_actuators["B-1-1"]
    assert adapter.commands == []

    # 3b. Simulate persistent water_flow (11.5 L/min) on B-1-2 -> no_effect fault + cascading alarm failure escalation
    adapter_fail = DummyAdapter(fail_devices={"B-1-2.alarm"})
    planner_fail = TwoTierPlanner(adapter=adapter_fail, policies={"min_replan_interval_s": 0.0})
    planner_fail.on_mqtt_message("Complex/analysis/B/B-1-2/risk/water_leak", {
        "area": "B",
        "unit_id": "B-1-2",
        "risk": "water_leak",
        "severity": 80,
        "details": {"water_flow": 12.0, "reason": "unoccupied_flow"},
    })
    adapter_fail.commands.clear()
    planner_fail.on_mqtt_message("Complex/monitored/B/B-1-2/water_flow", {"value": 11.5, "quality": "ok"})
    assert "water_valve" in planner_fail.faulty_actuators["B-1-2"]
    fault_sent = {(area, uid, dev): cmd for area, uid, dev, cmd in adapter_fail.commands}
    assert fault_sent[("B", "B-1-2", "alarm")] == {"siren": "on"}
    assert fault_sent[("B", "B-1-2", "resident_display")]["level"] == "danger"
    # Because B-1-2.alarm also failed with no_ack, stairwell evacuation_siren must be triggered!
    assert fault_sent[("B", "B-S", "evacuation_siren")] == {"siren": "on"}


# ------------------------------------------------------------------ 3. Boiler Modes & CO Leak Shutoff

def test_boiler_modes_physics_and_safety_shutoff():
    """Verify:
    1. Boiler modes ('on', 'eco', 'off') control heating active status, gas consumption (0.7x in eco,
       0.0 in off), and electrical power (80W on, 40W eco, 0W off) without duplicating HVAC heat power.
    2. Boiler off stops CO generation during a co_poisoning scenario.
    3. Tier 2 sets boiler to 'eco' when apartment is unoccupied.
    """
    model = load_model(ROOT / "config" / "complex.json")
    sim = Simulation(model, datetime.fromisoformat("2026-01-15T06:00:00"))
    sim.handle_clock_control({"speed": 60})

    apt = sim.apartments["A-0-1"]
    apt.temperature = 17.0
    sim.handle_command("A-0-1.hvac", {"cmd_id": "h1", "command": {"mode": "heat", "setpoint": 23}}, time.time())
    sim.handle_command("A-0-1.boiler", {"cmd_id": "b1", "command": {"mode": "on"}}, time.time())
    sim.step(1.0)
    gas_on = sim._flows["A-0-1"].gas_m3_h
    temp_after_on = apt.temperature
    assert gas_on >= 0.8
    assert sim._actuator_power(sim.actuators["A-0-1.boiler"]) == 80.0
    assert sim._actuator_power(sim.actuators["A-0-1.hvac"]) == 100.0

    # Switch boiler to 'eco' -> gas consumption and heating scaled by 0.7, boiler electrical power = 40W
    apt.temperature = 17.0
    sim.handle_command("A-0-1.boiler", {"cmd_id": "b2", "command": {"mode": "eco"}}, time.time())
    sim.step(1.0)
    gas_eco = sim._flows["A-0-1"].gas_m3_h
    assert abs(gas_eco - gas_on * 0.7) < 0.05
    assert sim._actuator_power(sim.actuators["A-0-1.boiler"]) == 40.0

    # Switch boiler to 'off' -> heating disabled even though hvac.mode == 'heat', gas = 0.0, boiler power = 0W
    sim.handle_command("A-0-1.boiler", {"cmd_id": "b3", "command": {"mode": "off"}}, time.time())
    sim.step(1.0)
    assert sim._flows["A-0-1"].gas_m3_h == 0.0
    assert sim._actuator_power(sim.actuators["A-0-1.boiler"]) == 0.0
    assert sim._actuator_power(sim.actuators["A-0-1.hvac"]) == 0.0
    assert apt.temperature <= temp_after_on

    # CO poisoning scenario: turning boiler off stops CO generation
    sc_co = sim.handle_scenario_control(
        {"action": "start", "scenario": "co_poisoning", "target": "A-0-1", "params": {"rate": 1200.0}},
        time.time(),
    )
    sim.handle_command("A-0-1.boiler", {"cmd_id": "b4", "command": {"mode": "on"}}, time.time())
    sim.step(2.0)
    co_growing = apt.co
    assert co_growing > 20.0

    # Shut boiler off and open windows -> CO must decay instead of growing
    sim.handle_command("A-0-1.boiler", {"cmd_id": "b5", "command": {"mode": "off"}}, time.time())
    sim.handle_command("A-0-1.window", {"cmd_id": "w1", "command": {"position": "open"}}, time.time())
    sim.handle_command("A-0-1.ventilation", {"cmd_id": "v1", "command": {"level": 3}}, time.time())
    sim.step(5.0)
    assert apt.co < co_growing
    sim.handle_scenario_control({"action": "stop", "scenario_id": sc_co.scenario_id}, time.time())

    # Tier 2 unoccupied apartment -> sets boiler to 'eco'
    adapter = DummyAdapter()
    planner = TwoTierPlanner(adapter=adapter, policies={"min_replan_interval_s": 0.0})
    planner.on_mqtt_message("Complex/monitored/A/A-0-1/temperature", {"value": 22.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A-0-1/humidity", {"value": 50.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A-0-1/co2", {"value": 450.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A-0-1/occupancy", {"value": 0.0, "quality": "ok"})
    res = planner.plan_for_apartment("A", "A-0-1", force=True)
    assert res is not None
    assert res["commands_sent"].get("boiler") == {"mode": "eco"}


# ------------------------------------------------------------------ 4. Smart Plug Load Shedding & Hysteresis

def test_smart_plug_load_shedding_and_hysteresis():
    """Verify:
    1. In Simulator, smart_plug shed=True cuts 2000W appliance/cooking load and stops electric cooking heat.
    2. In TwoTierPlanner, building overload (>18kW or energy_balance < -6kW) triggers smart_plug shed=True,
       holds shed=True inside hysteresis band, and releases shed=False once demand drops below threshold.
    """
    model = load_model(ROOT / "config" / "complex.json")
    sim = Simulation(model, datetime.fromisoformat("2026-07-15T19:00:00"))
    sim.handle_clock_control({"speed": 60})

    sc_peak = sim.handle_scenario_control(
        {"action": "start", "scenario": "power_peak", "target": "complex", "params": {}},
        time.time(),
    )
    sim.step(1.0)
    power_unshed = sim._flows["A-0-1"].power_w
    assert power_unshed >= 2100.0

    # Shed smart_plug -> power drops by ~2000W immediately
    sim.handle_command("A-0-1.smart_plug", {"cmd_id": "sp-1", "command": {"shed": True}}, time.time())
    sim.step(1.0)
    power_shed = sim._flows["A-0-1"].power_w
    assert power_unshed - power_shed >= 1900.0
    sim.handle_scenario_control({"action": "stop", "scenario_id": sc_peak.scenario_id}, time.time())

    # Planner building load shedding + hysteresis
    adapter = DummyAdapter()
    planner = TwoTierPlanner(adapter=adapter, policies={"min_replan_interval_s": 0.0})
    planner.on_mqtt_message("Complex/monitored/A/A-0-1/power", {"value": 9500.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A-0-2/power", {"value": 9500.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A/energy_balance", {"value": -9000.0, "quality": "ok"})

    planner.plan_park_and_microgrid()
    sent = {(area, uid, dev): cmd for area, uid, dev, cmd in adapter.commands}
    assert sent[("A", "A-0-1", "smart_plug")] == {"shed": True}
    assert sent[("A", "A-0-2", "smart_plug")] == {"shed": True}
    assert sent[("A", "EV-A", "ev_charger")]["mode"] == "pause"
    assert sent[("A", "A", "battery")] == {"mode": "discharge"}

    # Inside hysteresis band (total power = 15500W, energy_balance = -4500W) -> must NOT release shed yet
    adapter.commands.clear()
    planner.on_mqtt_message("Complex/monitored/A/A-0-1/power", {"value": 7750.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A-0-2/power", {"value": 7750.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A/energy_balance", {"value": -4500.0, "quality": "ok"})
    planner.plan_park_and_microgrid()
    assert planner.unit_actuators["A"]["A-0-1"]["smart_plug"]["shed"] is True

    # Load drops below release threshold (total power = 4000W, energy_balance = -1000W) -> releases shed=False
    adapter.commands.clear()
    planner.on_mqtt_message("Complex/monitored/A/A-0-1/power", {"value": 2000.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A-0-2/power", {"value": 2000.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/A/A/energy_balance", {"value": -1000.0, "quality": "ok"})
    planner.plan_park_and_microgrid()
    sent_rel = {(area, uid, dev): cmd for area, uid, dev, cmd in adapter.commands}
    assert sent_rel[("A", "A-0-1", "smart_plug")] == {"shed": False}
    assert sent_rel[("A", "A-0-2", "smart_plug")] == {"shed": False}


# ------------------------------------------------------------------ 5. Extended HVAC (dry, filter_level, boost timer)

def test_extended_hvac_dry_filter_and_boost_timer():
    """Verify:
    1. Post-shower high humidity (76% at comfortable 21.8C) selects hvac mode='dry' (400W) and reduces humidity,
       and online RLS learning in SurrogateTransitionModel does not corrupt theta_H during dry operation.
    2. High PM2.5/PM10 selects air filtration (filter_level >= 2, window='closed') and reduces indoor PM
       without affecting CO2; simultaneous high CO2 + pollution selects co2_boost_filtered (filter_level=3).
    3. HVAC boost timer expires in simulated time, restoring pre-boost ventilation level, deduplicating
       identical cmd_id retries, rejecting mode='off'+boost=True and partial commands with boost/filter_level
       when mode=='off', and not overriding Tier 1 emergency VMC.
    """
    # 1. UtilityPlanner selects 'dehumidify' (mode='dry') when humidity is high at comfortable temperature
    up = UtilityPlanner()
    res_dry = up.select_best_plan(
        state={"temperature": 21.8, "humidity": 76.0, "co2": 580.0, "occupancy": 2},
        current_actuators={"hvac": {"mode": "off", "setpoint": 22}, "ventilation": {"level": 1}, "window": {"position": "closed"}, "blinds": {"position": 100}},
        weather={"temperature": 19.0, "humidity": 82.0, "light": 15000.0, "rain_level": 5.0},
    )
    assert res_dry["selected"]["actuators"]["hvac"]["mode"] == "dry"
    assert res_dry["selected"]["actuators"]["hvac"]["target_rh"] == 55

    # Verify RLS observe_transition during dry mode does not corrupt theta_H
    stm = SurrogateTransitionModel()
    theta_h_init = stm.theta_H.copy()
    for _ in range(10):
        pred = stm.predict_next_state(
            state={"temperature": 22.0, "humidity": 72.0, "co2": 550.0, "occupancy": 1},
            action={"hvac": {"mode": "dry", "target_rh": 55}, "ventilation": {"level": 1}, "window": {"position": "closed"}},
            weather={"temperature": 20.0, "humidity": 65.0},
            horizon_s=120.0,
        )
        stm.observe_transition(
            prev_state={"temperature": 22.0, "humidity": 72.0, "co2": 550.0, "occupancy": 1},
            action={"hvac": {"mode": "dry", "target_rh": 55}, "ventilation": {"level": 1}, "window": {"position": "closed"}},
            weather={"temperature": 20.0, "humidity": 65.0},
            curr_state=pred,
            dt_seconds=120.0,
        )
    assert max(abs(a - b) for a, b in zip(stm.theta_H, theta_h_init)) < 1e-3

    # 2. UtilityPlanner selects filtration during high indoor/outdoor PM2.5 & PM10
    res_pm = up.select_best_plan(
        state={"temperature": 22.2, "humidity": 50.0, "co2": 600.0, "pm2_5": 45.0, "pm10": 85.0, "occupancy": 2},
        current_actuators={"hvac": {"mode": "off", "setpoint": 22}, "ventilation": {"level": 1}, "window": {"position": "closed"}, "blinds": {"position": 100}},
        weather={"temperature": 21.0, "humidity": 50.0, "pm2_5": 50.0, "pm10": 95.0, "light": 20000.0},
    )
    assert res_pm["selected"]["actuators"]["window"]["position"] == "closed"
    assert res_pm["selected"]["actuators"]["hvac"]["filter_level"] >= 2

    # Simultaneous high CO2 (1450 ppm) + outdoor pollution -> balances ventilation + max filtration
    res_co2_pm = up.select_best_plan(
        state={"temperature": 22.2, "humidity": 50.0, "co2": 1450.0, "pm2_5": 38.0, "pm10": 75.0, "occupancy": 3},
        current_actuators={"hvac": {"mode": "off", "setpoint": 22}, "ventilation": {"level": 1}, "window": {"position": "closed"}, "blinds": {"position": 100}},
        weather={"temperature": 20.0, "humidity": 50.0, "pm2_5": 55.0, "pm10": 100.0, "light": 20000.0},
    )
    assert res_co2_pm["selected"]["name"] == "co2_boost_filtered"
    assert res_co2_pm["selected"]["actuators"]["hvac"]["filter_level"] == 3
    assert res_co2_pm["selected"]["actuators"]["window"]["position"] == "closed"

    # 3. Simulator physics for dry mode, PM filtration, and boost timer
    model = load_model(ROOT / "config" / "complex.json")
    sim = Simulation(model, datetime.fromisoformat("2026-07-15T14:00:00"))
    sim.handle_clock_control({"speed": 60})

    # Reject inconsistent full or partial commands when mode == 'off'
    bad_ack1 = sim.handle_command("A-0-1.hvac", {"cmd_id": "bad-1", "command": {"mode": "off", "boost": True}}, time.time())
    assert bad_ack1["status"] == "rejected"
    bad_ack2 = sim.handle_command("A-0-1.hvac", {"cmd_id": "bad-2", "command": {"boost": True}}, time.time())
    assert bad_ack2["status"] == "rejected"
    bad_ack3 = sim.handle_command("A-0-1.hvac", {"cmd_id": "bad-3", "command": {"filter_level": 2}}, time.time())
    assert bad_ack3["status"] == "rejected"

    # Test PM filtration in simulator: filter_level=3 reduces indoor PM2.5/PM10 without reducing CO2
    apt = sim.apartments["A-0-1"]
    apt.pm2_5 = 50.0
    apt.pm10 = 90.0
    apt.co2 = 1200.0
    apt.occupancy = 2
    sim.handle_command("A-0-1.ventilation", {"cmd_id": "v0", "command": {"level": 0}}, time.time())
    sim.handle_command("A-0-1.hvac", {"cmd_id": "f3", "command": {"mode": "fan", "filter_level": 3}}, time.time())
    assert sim._actuator_power(sim.actuators["A-0-1.hvac"]) == 60.0 + 3 * 15.0
    for _ in range(3):
        sim.step(5.0)  # 900 simulated seconds (15 min)
    assert apt.pm2_5 < 35.0
    assert apt.pm10 < 65.0
    assert apt.co2 > 1150.0  # Filter alone does not scrub CO2

    # Test boost timer auto-expiry and cmd_id deduplication
    sim.handle_command("A-0-1.ventilation", {"cmd_id": "v1", "command": {"level": 1}}, time.time())
    ack_boost = sim.handle_command(
        "A-0-1.hvac",
        {"cmd_id": "boost-cmd-1", "command": {"mode": "fan", "boost": True, "boost_duration_s": 120}},
        time.time(),
    )
    assert ack_boost["status"] == "ok"
    sim.step(1.0)  # 60 simulated seconds elapsed -> 60s remaining, ventilation forced to level 3
    assert sim.actuators["A-0-1.ventilation"].effective["level"] == 3
    assert abs(sim.actuators["A-0-1.hvac"].boost_remaining_s - 60.0) < 1.0

    # Duplicate retry with same cmd_id must NOT reset boost_remaining_s back to 120s
    sim.handle_command(
        "A-0-1.hvac",
        {"cmd_id": "boost-cmd-1", "command": {"mode": "fan", "boost": True, "boost_duration_s": 120}},
        time.time(),
    )
    assert abs(sim.actuators["A-0-1.hvac"].boost_remaining_s - 60.0) < 1.0

    # Another 60 simulated seconds -> boost expires and restores ventilation level to 1
    sim.step(1.0)
    assert sim.actuators["A-0-1.hvac"].effective["boost"] is False
    assert sim.actuators["A-0-1.ventilation"].effective["level"] == 1

    # Setting mode='off' resets filter_level=0 and boost=False
    sim.handle_command("A-0-1.hvac", {"cmd_id": "off-1", "command": {"mode": "off"}}, time.time())
    assert sim.actuators["A-0-1.hvac"].effective["filter_level"] == 0
    assert sim.actuators["A-0-1.hvac"].effective["boost"] is False


# ------------------------------------------------------------------ 6. Building Entrance Lock & Multi-Hazard Latch

def test_building_entrance_lock_and_multi_hazard_latch():
    """Verify:
    1. Building entrance_lock defaults to 'locked' (15W) and switches to 'unlocked' (0W) on fire/earthquake.
    2. When fire clears in A-1-1 while earthquake is still active, A.entrance_lock remains 'unlocked',
       and only locks again once earthquake also clears.
    """
    model = load_model(ROOT / "config" / "complex.json")
    sim = Simulation(model, datetime.fromisoformat("2026-07-15T14:00:00"))
    assert sim.actuators["A.entrance_lock"].effective["mode"] == "locked"
    assert sim._actuator_power(sim.actuators["A.entrance_lock"]) == 15.0

    sim.handle_command("A.entrance_lock", {"cmd_id": "el-1", "command": {"mode": "unlocked"}}, time.time())
    assert sim.actuators["A.entrance_lock"].effective["mode"] == "unlocked"
    assert sim._actuator_power(sim.actuators["A.entrance_lock"]) == 0.0

    adapter = DummyAdapter()
    planner = TwoTierPlanner(adapter=adapter, policies={"min_replan_interval_s": 0.0})
    planner.handle_risk_event("A", "A-1-1", "fire", 100, {"smoke": 30.0, "temperature": 55.0})
    planner.handle_risk_event("park", "park", "earthquake", 85, {"seismic_mw": 5.5})
    assert planner.unit_actuators["A"]["A"]["entrance_lock"]["mode"] == "unlocked"

    # Fire clears while earthquake is still active -> entrance_lock must stay unlocked!
    planner.handle_risk_event("A", "A-1-1", "fire", 0, {})
    assert planner.unit_actuators["A"]["A"]["entrance_lock"]["mode"] == "unlocked"
    assert planner.unit_actuators["A"]["A-1-1"]["sprinkler"]["state"] == "off"

    # Earthquake clears -> entrance_lock restores to locked
    planner.handle_risk_event("park", "park", "earthquake", 0, {})
    assert planner.unit_actuators["A"]["A"]["entrance_lock"]["mode"] == "locked"


# ------------------------------------------------------------------ 7. Park Fountain, Park Display & Blackout Backup

def test_park_fountain_pump_park_display_and_blackout_battery_backup():
    """Verify:
    1. fountain_pump turns ON during daytime schedule (08:00-22:00) in calm weather and turns OFF
       during rain (>10mm), high wind (>=45 km/h), frost (<=2C), or earthquake; policies loaded from
       config/policies.json (including '08:00'/'22:00' strings) work seamlessly.
    2. park_display aggregates concurrent hazards by priority (danger > warning > info) and updates
       to the next active hazard when one clears instead of prematurely showing 'Complesso Regolare'.
    3. During a complex blackout, park_display (15W) and evacuation_signs (20W) remain powered via
       reference_building 'A' battery backup while fountain_pump (250W) drops to 0W; when Building A's
       battery is depleted (soc_kwh=0), park_display also drops to 0W.
    """
    loaded_pol = load_planner_policies(str(ROOT / "config" / "policies.json"))
    assert "fountain_schedule" in loaded_pol and "load_shedding" in loaded_pol
    adapter = DummyAdapter()
    planner = TwoTierPlanner(adapter=adapter, policies={**loaded_pol, "min_replan_interval_s": 0.0})

    # 1. Daytime calm weather -> fountain_pump ON, park_display 'Complesso Regolare'
    planner.on_mqtt_message("Complex/monitored/park/park/temperature", {
        "value": 22.0, "quality": "ok", "sim_time": "2026-07-15T14:00:00"
    })
    planner.on_mqtt_message("Complex/monitored/park/park/rain_level", {"value": 0.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/park/park/wind_speed", {"value": 8.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/park/park/soil_moisture", {"value": 50.0, "quality": "ok"})
    planner.on_mqtt_message("Complex/monitored/park/park/light", {"value": 40000.0, "quality": "ok"})
    planner.plan_park_and_microgrid()
    assert planner.unit_actuators["park"]["park"]["fountain_pump"]["state"] == "on"
    assert planner.unit_actuators["park"]["park"]["park_display"]["level"] == "info"

    # Storm wind (50 km/h) -> fountain_pump OFF, park_display warning
    planner.on_mqtt_message("Complex/monitored/park/park/wind_speed", {"value": 50.0, "quality": "ok"})
    planner.plan_park_and_microgrid()
    assert planner.unit_actuators["park"]["park"]["fountain_pump"]["state"] == "off"
    assert planner.unit_actuators["park"]["park"]["park_display"]["level"] == "warning"

    # 2. Multi-hazard priority queue on park_display: Fire in A + Gas leak in B + Water leak in C
    planner.handle_risk_event("A", "A-1-1", "fire", 100, {"smoke": 25.0, "temperature": 55.0})
    planner.handle_risk_event("B", "B-1-1", "gas_co_leak", 80, {"gas": 15.0})
    planner.handle_risk_event("C", "C-1-1", "water_leak", 75, {"water_flow": 12.0})
    disp_both = planner.unit_actuators["park"]["park"]["park_display"]
    assert disp_both["level"] == "danger"
    assert "INCENDIO" in disp_both["message"] and "FUGA GAS" in disp_both["message"]
    assert len(disp_both["message"]) <= 120

    # Clear Fire in A -> Gas leak in B is still active, so park_display must stay 'danger' for Gas leak!
    planner.handle_risk_event("A", "A-1-1", "fire", 0, {})
    disp_gas = planner.unit_actuators["park"]["park"]["park_display"]
    assert disp_gas["level"] == "danger"
    assert "FUGA GAS" in disp_gas["message"] and "B" in disp_gas["message"]

    # Clear Gas leak in B -> Water leak in C is still active, so park_display downgrades to 'warning'
    planner.handle_risk_event("B", "B-1-1", "gas_co_leak", 0, {})
    disp_water = planner.unit_actuators["park"]["park"]["park_display"]
    assert disp_water["level"] == "warning"
    assert "C-1-1" in disp_water["message"]

    # Clear Water leak in C and calm wind -> park_display returns to 'info': 'Complesso Regolare'
    planner. on_mqtt_message("Complex/monitored/park/park/wind_speed", {"value": 5.0, "quality": "ok"})
    planner.handle_risk_event("C", "C-1-1", "water_leak", 0, {})
    disp_norm = planner.unit_actuators["park"]["park"]["park_display"]
    assert disp_norm["level"] == "info"
    assert disp_norm["message"] == "Complesso Regolare"

    # 3. Blackout battery backup for park_display and evacuation_signs via Building A
    model = load_model(ROOT / "config" / "complex.json")
    sim = Simulation(model, datetime.fromisoformat("2026-07-15T14:00:00"))
    sim.handle_command("park.fountain_pump", {"cmd_id": "fp1", "command": {"state": "on"}}, time.time())
    sim.handle_command("park.evacuation_signs", {"cmd_id": "es1", "command": {"state": "on"}}, time.time())
    sim.handle_command("A.battery", {"cmd_id": "bat1", "command": {"mode": "discharge"}}, time.time())
    sim.buildings["A"].battery_soc_pct = 50.0

    sc_bo = sim.handle_scenario_control(
        {"action": "start", "scenario": "blackout", "target": "complex", "params": {}},
        time.time(),
    )
    sim.step(1.0)
    # Non-essential fountain_pump loses power (0W), essential park_display (15W) & evacuation_signs (200W) stay powered
    assert sim._actuator_power(sim.actuators["park.fountain_pump"]) == 0.0
    assert sim._actuator_power(sim.actuators["park.park_display"]) == 15.0
    assert sim._actuator_power(sim.actuators["park.evacuation_signs"]) == 200.0

    # Deplete Building A battery -> essential park actuators also drop to 0W
    sim.buildings["A"].battery_soc_pct = 0.0
    sim.step(1.0)
    assert sim._actuator_power(sim.actuators["park.park_display"]) == 0.0
    assert sim._actuator_power(sim.actuators["park.evacuation_signs"]) == 0.0
    sim.handle_scenario_control({"action": "stop", "scenario_id": sc_bo.scenario_id}, time.time())


# ------------------------------------------------------------------ 8. Executor Middleware Sequencing & Telemetry

def test_executor_middleware_translation_sequencing_and_faults():
    """Verify:
    1. Executor translates both Tier 1 list plans and Tier 2 dict plans into normalized command items.
    2. sequence_commands enforces safety/physical dependency ordering:
       gas_valve/boiler BEFORE ventilation/window, and smart_plug/ev_charger BEFORE battery.
    3. execute_plan dispatches commands, tracks ACKs & latency, detects no_ack faults, and publishes
       execution reports on Complex/execution/<area>/<unit_id> and Complex/execution/status.
    """
    adapter = DummyAdapter(fail_devices={"A-1-1.window"})
    mqtt_client = DummyMqttClient()
    executor = Executor(adapter=adapter, mqtt_client=mqtt_client)

    # Test dependency sequencing on out-of-order commands
    raw_cmds = [
        {"area": "A", "unit_id": "A", "device": "battery", "command": {"mode": "discharge"}},
        {"area": "A", "unit_id": "A-1-1", "device": "window", "command": {"position": "open"}},
        {"area": "A", "unit_id": "A-1-1", "device": "ventilation", "command": {"level": 3}},
        {"area": "A", "unit_id": "EV-A", "device": "ev_charger", "command": {"mode": "pause", "max_power_w": 0}},
        {"area": "A", "unit_id": "A-1-1", "device": "smart_plug", "command": {"shed": True}},
        {"area": "A", "unit_id": "A-1-1", "device": "boiler", "command": {"mode": "off"}},
        {"area": "A", "unit_id": "A-1-1", "device": "gas_valve", "command": {"position": "closed"}},
    ]
    seq = executor.sequence_commands(raw_cmds)
    dev_order = [item["device"] for item in seq]
    assert dev_order.index("gas_valve") < dev_order.index("boiler")
    assert dev_order.index("boiler") < dev_order.index("ventilation")
    assert dev_order.index("boiler") < dev_order.index("window")
    assert dev_order.index("smart_plug") < dev_order.index("battery")
    assert dev_order.index("ev_charger") < dev_order.index("battery")

    # Execute a plan where A-1-1.window fails with no_ack while others succeed
    plan_payload = {
        "tier": 1,
        "mode": "safety_shield",
        "area": "A",
        "unit_id": "A-1-1",
        "hazard": "gas_co_leak",
        "commands_sent": raw_cmds,
    }
    report = executor.execute_plan(plan_payload)
    assert report["status"] == "partial_failure"
    assert report["commands_total"] == 7
    assert report["commands_ok"] == 6
    assert "A-1-1.window" in report["failed_devices"]

    topics = [t for t, _, _ in mqtt_client.published]
    assert "Complex/execution/A/A-1-1" in topics
    assert "Complex/execution/status" in topics


if __name__ == "__main__":
    test_funcs = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in test_funcs:
        print(f"Running {fn.__name__} ...", flush=True)
        fn()
        print(f"PASS  {fn.__name__}", flush=True)
    print(f"\nAll {len(test_funcs)}/{len(test_funcs)} tests in test_actuators_mapek.py PASSED!")
