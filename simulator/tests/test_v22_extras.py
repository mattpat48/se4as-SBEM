"""V22: extra state fields for the view, scenario catalogue, control results, max speed."""
import json
import logging
from datetime import datetime

import pytest

from mqtt_io import SimulatorService
from simulation import Simulation
from test_mqtt_io import FakeClient, FakeMsg

START = datetime(2026, 1, 15, 7, 0)   # cold morning: heating demand, showers


def run(sim, n):
    for _ in range(n):
        sim.step(1.0)


def states(sim):
    return {m["device_id"]: m for m in sim.actuator_states(0, only_changed=False)}


@pytest.fixture
def sim(model):
    return Simulation(model, START)


def test_sprinkler_flow_extra(sim):
    assert states(sim)["A-2-1.sprinkler"]["state"]["flow_l_min"] == 0
    sim.handle_command("A-2-1.sprinkler", {"cmd_id": "c", "command": {"state": "on"}}, 0)
    run(sim, 2)
    assert states(sim)["A-2-1.sprinkler"]["state"]["flow_l_min"] > 0


def test_sprinkler_no_effect_has_no_flow(sim):
    sim.handle_scenario_control({"action": "start", "scenario": "actuator_fault", "target": "A-2-1.sprinkler",
                                 "params": {"mode": "no_effect"}}, 0)
    sim.handle_command("A-2-1.sprinkler", {"cmd_id": "c", "command": {"state": "on"}}, 0)
    run(sim, 2)
    st = states(sim)["A-2-1.sprinkler"]["state"]
    assert st["state"] == "on" and st["flow_l_min"] == 0


def test_boiler_burner_extra(sim):
    sim.handle_command("A-2-1.hvac", {"cmd_id": "c", "command": {"mode": "heat", "setpoint": 28}}, 0)
    run(sim, 2)
    assert states(sim)["A-2-1.boiler"]["state"]["burner"] == "on"
    sim.handle_command("A-2-1.gas_valve", {"cmd_id": "d", "command": {"position": "closed"}}, 1)
    run(sim, 2)
    assert states(sim)["A-2-1.boiler"]["state"]["burner"] == "off"


def test_smart_plug_shed_watts(sim):
    sim.handle_scenario_control({"action": "start", "scenario": "power_peak", "target": "complex"}, 0)
    run(sim, 2)
    assert states(sim)["A-2-1.smart_plug"]["state"]["shed_w"] == 0
    sim.handle_command("A-2-1.smart_plug", {"cmd_id": "c", "command": {"shed": True}}, 1)
    run(sim, 2)
    assert states(sim)["A-2-1.smart_plug"]["state"]["shed_w"] > 0


def test_park_devices_powered_extra(sim):
    sim.handle_command("park.fountain_pump", {"cmd_id": "c", "command": {"state": "on"}}, 0)
    run(sim, 2)
    assert states(sim)["park.fountain_pump"]["state"]["powered"] is True
    sim.handle_scenario_control({"action": "start", "scenario": "blackout", "target": "complex"}, 1)
    run(sim, 2)
    st = states(sim)
    assert st["park.fountain_pump"]["state"]["powered"] is False
    assert isinstance(st["park.park_display"]["state"]["powered"], bool)


def test_extra_change_is_republished(sim):
    sim.actuator_states(0, only_changed=False)
    sim.handle_command("A-2-1.sprinkler", {"cmd_id": "c", "command": {"state": "on"}}, 0)
    sim.actuator_states(0, only_changed=True)
    run(sim, 2)
    sim.actuator_states(0, only_changed=True)
    sim.handle_scenario_control({"action": "start", "scenario": "actuator_fault", "target": "A-2-1.sprinkler",
                                 "params": {"mode": "no_effect"}}, 1)
    sim.actuators["A-2-1.sprinkler"].effective["state"] = "off"   # stuck: flow stops, declared stays on
    run(sim, 2)
    changed = {m["device_id"] for m in sim.actuator_states(0, only_changed=True)}
    assert "A-2-1.sprinkler" in changed


def test_catalog_lists_all_scenarios(sim):
    cat = {c["scenario"]: c for c in sim.scenarios.to_message()["catalog"]}
    assert len(cat) == 15
    assert cat["fire"]["target_kind"] == "apartment"
    assert cat["sensor_fault"]["required"] == ["mode"]
    assert cat["gas_leak"]["params"] == {"rate": 2}
    assert cat["water_leak"]["params"]["rate_l_min"] is None


def test_clock_accepts_600(sim):
    sim.handle_clock_control({"speed": 600})
    assert sim.clock.speed == 600


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def service(model, client):
    return SimulatorService(Simulation(model, START), client, model.settings)


def results(client):
    return [json.loads(p.payload) for p in client.published if p.topic == "Complex/control/result"]


def test_control_result_ok_and_rejected(service, client):
    service.on_message(client, None, FakeMsg("Complex/control/scenario", json.dumps(
        {"request_id": "r1", "action": "start", "scenario": "storm", "target": "complex"})))
    service.on_message(client, None, FakeMsg("Complex/control/scenario", json.dumps(
        {"request_id": "r2", "action": "start", "scenario": "nope", "target": "complex"})))
    service.on_message(client, None, FakeMsg("Complex/control/clock", json.dumps({"request_id": "r3", "speed": 9999})))
    r = {x["request_id"]: x for x in results(client)}
    assert r["r1"]["status"] == "ok" and r["r1"]["topic"] == "Complex/control/scenario"
    assert r["r2"]["status"] == "rejected" and r["r2"]["reason"]
    assert r["r3"]["status"] == "rejected"


def test_no_result_without_request_id(service, client):
    service.on_message(client, None, FakeMsg("Complex/control/scenario", json.dumps(
        {"action": "start", "scenario": "storm", "target": "complex"})))
    assert results(client) == []


@pytest.mark.parametrize("topic", ["Complex/control/autonomy", "Complex/control/hold", "Complex/control/result"])
def test_ignores_planner_control_topics(service, client, topic, caplog):
    with caplog.at_level(logging.WARNING):
        service.on_message(client, None, FakeMsg(topic, json.dumps({"request_id": "x", "enabled": False})))
    assert "non gestito" not in caplog.text
    assert results(client) == []
