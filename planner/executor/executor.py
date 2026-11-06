"""MAPE-K Executor Middleware Component.

Completes the MAPE-K autonomic loop by decoupling Plan generation from physical
Effector execution:
1. Consumes structured Adaptation Plans from the Planner (in-process or via `Complex/plan/#`).
2. Translates high-level intervention plans into concrete device commands and validates
   them against actuator command schemas.
3. Resolves physical and safety dependencies to sequence commands deterministically
   (e.g., gas/boiler cut before ventilation change; load shedding before battery discharge;
   entrance lock unlocked before evacuation sirens).
4. Dispatches commands through `MqttAdapter` to `Complex/cmd/<area>/<unit_id>/<device>`,
   tracks ACKs (`Complex/ack/...`), measures command latency, and detects `no_ack` and
   `no_effect` actuator faults.
5. Publishes execution telemetry to `Complex/execution/status` and `Complex/execution/<area>/<unit_id>`.
"""
from __future__ import annotations

import copy
import inspect
import json
import logging
import threading
import time
import uuid
from collections import deque

logger = logging.getLogger("planner.executor")


# Dependency sequencing priority (lower number executes first)
DEPENDENCY_PRIORITY: dict[str, int] = {
    "sprinkler": 0,
    "gas_valve": 1,
    "water_valve": 2,
    "boiler": 3,
    "hvac_off": 4,
    "window": 5,
    "ventilation": 6,
    "smoke_vent": 7,
    "entrance_lock": 8,
    "elevator": 9,
    "stair_lights": 10,
    "alarm": 11,
    "evacuation_siren": 12,
    "evacuation_signs": 13,
    "resident_display": 14,
    "park_display": 15,
    "smart_plug": 16,
    "ev_charger": 17,
    "fountain_pump": 18,
    "battery": 19,
    "hvac": 20,
    "blinds": 21,
    "lights": 22,
    "irrigation": 23,
    "park_lights": 24,
}


ACTUATOR_SCHEMAS: dict[str, dict[str, dict]] = {
    "hvac": {
        "mode": {"enum": ["off", "heat", "cool", "dry", "fan"]},
        "setpoint": {"min": 16, "max": 30},
        "target_rh": {"min": 40, "max": 65},
        "filter_level": {"min": 0, "max": 3, "integer": True},
        "boost": {"bool": True},
        "boost_duration_s": {"min": 1, "max": 1800, "integer": True},
    },
    "ventilation": {"level": {"min": 0, "max": 3, "integer": True}},
    "window": {"position": {"enum": ["open", "closed"]}},
    "blinds": {"position": {"min": 0, "max": 100}},
    "lights": {"level": {"min": 0, "max": 100}},
    "gas_valve": {"position": {"enum": ["open", "closed"]}},
    "water_valve": {"position": {"enum": ["open", "closed"]}},
    "boiler": {"mode": {"enum": ["off", "eco", "on"]}},
    "smart_plug": {"shed": {"bool": True}},
    "sprinkler": {"state": {"enum": ["on", "off"]}},
    "entrance_lock": {"mode": {"enum": ["locked", "unlocked", "hold_open"]}},
    "alarm": {"siren": {"enum": ["on", "off"]}},
    "resident_display": {
        "message": {"string": True},
        "level": {"enum": ["info", "warning", "danger"]},
        "clear": {"bool": True},
    },
    "stair_lights": {"mode": {"enum": ["off", "normal", "evacuation"]}},
    "smoke_vent": {"position": {"enum": ["open", "closed"]}},
    "evacuation_siren": {"siren": {"enum": ["on", "off"]}},
    "elevator": {"mode": {"enum": ["normal", "recall"]}},
    "battery": {"mode": {"enum": ["charge", "discharge", "idle"]}},
    "irrigation": {"state": {"enum": ["on", "off"]}},
    "park_lights": {"state": {"enum": ["on", "off"]}},
    "evacuation_signs": {"state": {"enum": ["on", "off"]}},
    "fountain_pump": {"state": {"enum": ["on", "off"]}},
    "park_display": {
        "message": {"string": True},
        "level": {"enum": ["info", "warning", "danger"]},
        "clear": {"bool": True},
    },
    "ev_charger": {
        "mode": {"enum": ["charge", "pause"]},
        "max_power_w": {"min": 0, "max": 11000},
    },
}


# High-level intervention templates that translate abstract plan goals into concrete effector commands
INTERVENTION_TEMPLATES: dict[str, list[dict]] = {
    "fire_suppression": [
        {"device": "sprinkler", "command": {"state": "on"}, "reason": "Confirmed fire suppression"},
        {"device": "gas_valve", "command": {"position": "closed"}, "reason": "Fire fuel isolation"},
        {"device": "boiler", "command": {"mode": "off"}, "reason": "Fire boiler shutdown"},
        {"device": "hvac", "command": {"mode": "off"}, "reason": "Stop HVAC air recirculation during fire"},
        {"device": "window", "command": {"position": "closed"}, "reason": "Oxygen starvation during fire"},
        {"device": "ventilation", "command": {"level": 0}, "reason": "Oxygen starvation during fire"},
        {"device": "alarm", "command": {"siren": "on"}, "reason": "Apartment fire evacuation alarm"},
        {"device": "resident_display", "command": {"message": "EVACUATE FIRE", "level": "danger"}, "reason": "Fire alert"},
    ],
    "gas_co_isolation_and_purge": [
        {"device": "gas_valve", "command": {"position": "closed"}, "reason": "Isolate gas supply"},
        {"device": "boiler", "command": {"mode": "off"}, "reason": "Stop boiler combustion"},
        {"device": "hvac", "command": {"mode": "off"}, "reason": "Disable HVAC ignition source"},
        {"device": "window", "command": {"position": "open"}, "reason": "Passive gas/CO purge"},
        {"device": "ventilation", "command": {"level": 3}, "reason": "Active mechanical gas/CO purge"},
        {"device": "alarm", "command": {"siren": "on"}, "reason": "Gas/CO danger alarm"},
        {"device": "resident_display", "command": {"message": "GAS/CO LEAK. WINDOWS OPEN.", "level": "danger"}, "reason": "Gas/CO warning"},
    ],
    "water_leak_isolation": [
        {"device": "water_valve", "command": {"position": "closed"}, "reason": "Isolate domestic water pipe leak"},
        {"device": "resident_display", "command": {"message": "WATER LEAK ISOLATED", "level": "warning"}, "reason": "Notify resident of water shutoff"},
    ],
}


def validate_effector_command(device: str, command: dict) -> str | None:
    """Validate a command dict against the actuator schema. Returns None if valid, or error string."""
    if not isinstance(command, dict) or not command:
        return "Empty or non-dict command"
    schema = ACTUATOR_SCHEMAS.get(device)
    if schema is None:
        return f"Unknown actuator type: {device}"
    for key, val in command.items():
        rule = schema.get(key)
        if rule is None:
            return f"Unknown command key '{key}' for {device}"
        if "enum" in rule:
            if not isinstance(val, str) or val not in rule["enum"]:
                return f"Invalid value '{val}' for {device}.{key} (expected {rule['enum']})"
        elif "min" in rule:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return f"Non-numeric value for {device}.{key}"
            if rule.get("integer") and not float(val).is_integer():
                return f"Expected integer for {device}.{key}"
            if not (rule["min"] <= float(val) <= rule["max"]):
                return f"Value {val} out of bounds [{rule['min']}, {rule['max']}] for {device}.{key}"
        elif rule.get("bool"):
            if not isinstance(val, bool):
                return f"Expected bool for {device}.{key}"
        elif rule.get("string"):
            if not isinstance(val, str):
                return f"Expected string for {device}.{key}"
    if device == "hvac" and command.get("mode") == "off":
        if command.get("boost") is True:
            return "Invalid HVAC combination: boost cannot be true when mode is off"
        if int(command.get("filter_level", 0)) > 0:
            return "Invalid HVAC combination: filter_level cannot be > 0 when mode is off"
    return None


class Executor:
    """Dedicated MAPE-K Executor middleware translating adaptation plans into sequenced MQTT commands."""

    def __init__(self, adapter=None, mqtt_client=None, policies: dict | None = None):
        self.adapter = adapter
        self.mqtt_client = mqtt_client
        self.policies = policies or {}
        self._lock = threading.RLock()

        # Track executed plan IDs to avoid duplicate execution when subscribed to Complex/plan/#
        self._executed_plan_ids: deque[str] = deque(maxlen=500)
        # Execution history for auditing and verification
        self.execution_history: deque[dict] = deque(maxlen=500)
        # Pending physical effect checks: (area, unit_id, device) -> dict
        self.pending_effects: dict[tuple[str, str, str], dict] = {}
        # Detected actuator faults: unit_id -> {device: {"mode": "no_ack"|"no_effect", "timestamp": ts, "details": str}}
        self.detected_faults: dict[str, dict[str, dict]] = {}

    def translate_plan(self, plan: dict) -> list[dict]:
        """Translate a structured Adaptation Plan into validated effector command steps."""
        if not isinstance(plan, dict):
            return []

        default_area = str(plan.get("area", "A"))
        default_unit = str(plan.get("unit_id", default_area))
        default_reason = str(plan.get("reason") or plan.get("hazard") or plan.get("selected_plan") or plan.get("mode") or "adaptation")
        tier = int(plan.get("tier", 2))
        issued_by = "tier1" if tier == 1 else str(plan.get("issued_by", "executor"))

        raw_steps: list[dict] = []

        # 1. Expand high-level named interventions if present
        for intervention in plan.get("interventions", []):
            if isinstance(intervention, str) and intervention in INTERVENTION_TEMPLATES:
                for tmpl in INTERVENTION_TEMPLATES[intervention]:
                    raw_steps.append({
                        "area": default_area,
                        "unit_id": default_unit,
                        "device": tmpl["device"],
                        "command": copy.deepcopy(tmpl["command"]),
                        "reason": tmpl.get("reason", default_reason),
                        "issued_by": issued_by,
                    })
            elif isinstance(intervention, dict):
                int_type = intervention.get("intervention") or intervention.get("type")
                t_area = str(intervention.get("area", default_area))
                t_unit = str(intervention.get("unit_id", default_unit))
                if int_type in INTERVENTION_TEMPLATES:
                    for tmpl in INTERVENTION_TEMPLATES[int_type]:
                        raw_steps.append({
                            "area": t_area,
                            "unit_id": t_unit,
                            "device": tmpl["device"],
                            "command": copy.deepcopy(tmpl["command"]),
                            "reason": intervention.get("reason", tmpl.get("reason", default_reason)),
                            "issued_by": issued_by,
                        })
                elif "device" in intervention and "command" in intervention:
                    raw_steps.append({
                        "area": t_area,
                        "unit_id": t_unit,
                        "device": str(intervention["device"]),
                        "command": copy.deepcopy(intervention["command"]),
                        "reason": str(intervention.get("reason", default_reason)),
                        "issued_by": str(intervention.get("issued_by", issued_by)),
                        "cmd_id": intervention.get("cmd_id"),
                    })

        # 2. Expand explicit action list (`actions`, `commands_sent`, or list-valued `commands`)
        action_items = list(plan.get("actions", []))
        if isinstance(plan.get("commands_sent"), list):
            action_items.extend(plan["commands_sent"])
        if isinstance(plan.get("commands"), list):
            action_items.extend(plan["commands"])
        for act in action_items:
            if isinstance(act, dict) and "device" in act and "command" in act:
                raw_steps.append({
                    "area": str(act.get("area", default_area)),
                    "unit_id": str(act.get("unit_id", default_unit)),
                    "device": str(act["device"]),
                    "command": copy.deepcopy(act["command"]),
                    "reason": str(act.get("reason", default_reason)),
                    "issued_by": str(act.get("issued_by", issued_by)),
                    "cmd_id": act.get("cmd_id"),
                })

        # 3. Expand dict-style `commands` or `target_commands` mapping device -> command
        cmds_map = plan.get("commands") if isinstance(plan.get("commands"), dict) else plan.get("target_commands")
        if isinstance(cmds_map, dict):
            for dev, cmd in cmds_map.items():
                if isinstance(cmd, dict):
                    raw_steps.append({
                        "area": default_area,
                        "unit_id": default_unit,
                        "device": str(dev),
                        "command": copy.deepcopy(cmd),
                        "reason": default_reason,
                        "issued_by": issued_by,
                    })

        # Validate and deduplicate (last command for the same (area, unit_id, device) wins)
        deduped: dict[tuple[str, str, str], dict] = {}
        for step in raw_steps:
            dev = step["device"]
            cmd = step["command"]
            err = validate_effector_command(dev, cmd)
            if err is not None:
                logger.warning(f"Executor rejected invalid plan step for {step['unit_id']}.{dev}: {err}")
                continue
            key = (step["area"], step["unit_id"], dev)
            if key in deduped:
                merged_cmd = {**deduped[key]["command"], **cmd}
                if validate_effector_command(dev, merged_cmd) is None:
                    deduped[key]["command"] = merged_cmd
                    deduped[key]["reason"] = step["reason"]
                else:
                    deduped[key] = step
            else:
                deduped[key] = step

        return self.sequence_commands(list(deduped.values()))

    @staticmethod
    def _step_priority(step: dict) -> tuple[int, str, str, str]:
        dev = step.get("device", "")
        cmd = step.get("command", {})
        if dev == "hvac" and isinstance(cmd, dict) and cmd.get("mode") == "off":
            prio = DEPENDENCY_PRIORITY["hvac_off"]
        else:
            prio = DEPENDENCY_PRIORITY.get(dev, 50)
        return (prio, str(step.get("area", "")), str(step.get("unit_id", "")), dev)

    def sequence_commands(self, steps: list[dict]) -> list[dict]:
        """Sort translated command steps according to safety and physical dependency order."""
        return sorted(steps, key=self._step_priority)

    def _dispatch_single(self, area: str, unit_id: str, device: str, command: dict,
                         timeout: float = 0.4, issued_by: str = "executor", cmd_id: str | None = None) -> tuple[dict | None, str]:
        cid = cmd_id or str(uuid.uuid4())
        if self.adapter is None:
            return {"cmd_id": cid, "status": "ok", "state": copy.deepcopy(command), "timestamp": time.time(), "latency_ms": 0.0}, cid

        try:
            sig = inspect.signature(self.adapter.send_command)
            params = sig.parameters
            kwargs: dict = {"timeout": timeout}
            if "issued_by" in params:
                kwargs["issued_by"] = issued_by
            if "cmd_id" in params:
                kwargs["cmd_id"] = cid
            ack = self.adapter.send_command(area, unit_id, device, command, **kwargs)
        except TypeError:
            ack = self.adapter.send_command(area, unit_id, device, command, timeout=timeout)

        return ack, cid

    def execute_plan(self, plan: dict, timeout: float = 0.4, skip_devices: set[str] | dict | None = None) -> dict:
        """Translate, sequence, and execute an Adaptation Plan, returning a detailed execution report."""
        now = time.time()
        plan_id = str(plan.get("plan_id") or uuid.uuid4())
        area = str(plan.get("area", "A"))
        unit_id = str(plan.get("unit_id", area))
        tier = int(plan.get("tier", 2))
        skip = set(skip_devices.keys() if isinstance(skip_devices, dict) else (skip_devices or set()))

        with self._lock:
            if plan_id in self._executed_plan_ids:
                return {"plan_id": plan_id, "status": "already_executed", "commands_sent": [], "commands_map": {}}
            self._executed_plan_ids.append(plan_id)

        steps = self.translate_plan(plan)
        executed_list: list[dict] = []
        commands_map: dict[str, dict] = {}
        failed_devices: list[str] = []
        rejected_devices: list[str] = []

        for step in steps:
            s_area = step["area"]
            s_unit = step["unit_id"]
            dev = step["device"]
            cmd = step["command"]
            reason = step.get("reason", "")
            issued_by = step.get("issued_by", "tier1" if tier == 1 else "executor")

            if dev in skip or f"{s_unit}.{dev}" in skip:
                continue

            t0 = time.time()
            ack, cid = self._dispatch_single(
                s_area, s_unit, dev, cmd,
                timeout=timeout,
                issued_by=issued_by,
                cmd_id=step.get("cmd_id"),
            )
            latency_ms = round((time.time() - t0) * 1000.0, 2)

            if ack is None:
                status = "no_ack"
                declared_state = None
                failed_devices.append(f"{s_unit}.{dev}")
                with self._lock:
                    self.detected_faults.setdefault(s_unit, {})[dev] = {
                        "mode": "no_ack",
                        "timestamp": now,
                        "details": f"No ACK received for {s_unit}.{dev} cmd_id={cid}",
                    }
            elif isinstance(ack, dict) and ack.get("status") == "ok":
                status = "ok"
                declared_state = ack.get("state", copy.deepcopy(cmd))
                latency_ms = float(ack.get("latency_ms", latency_ms))
                commands_map[dev] = copy.deepcopy(cmd)
                with self._lock:
                    self.pending_effects[(s_area, s_unit, dev)] = {
                        "cmd_id": cid,
                        "command": copy.deepcopy(cmd),
                        "declared_state": copy.deepcopy(declared_state),
                        "reason": reason,
                        "timestamp": now,
                        "verified": False,
                    }
            else:
                status = "rejected"
                declared_state = None
                rejected_devices.append(f"{s_unit}.{dev}")

            record = {
                "cmd_id": ack.get("cmd_id", cid) if isinstance(ack, dict) else cid,
                "area": s_area,
                "unit_id": s_unit,
                "device": dev,
                "command": copy.deepcopy(cmd),
                "reason": reason,
                "status": status,
                "declared_state": declared_state,
                "latency_ms": latency_ms,
                "timestamp": time.time(),
            }
            executed_list.append(record)

        overall_status = (
            "ok" if not failed_devices and not rejected_devices
            else ("partial_failure" if executed_list and len(failed_devices) + len(rejected_devices) < len(executed_list) else "failed")
        )
        if not executed_list:
            overall_status = "noop"

        commands_ok_list = [
            {"area": r["area"], "unit_id": r["unit_id"], "device": r["device"], "command": r["command"]}
            for r in executed_list if r["status"] == "ok"
        ]
        report = {
            "plan_id": plan_id,
            "tier": tier,
            "area": area,
            "unit_id": unit_id,
            "mode": plan.get("mode", "adaptation"),
            "status": overall_status,
            "commands_total": len(executed_list),
            "commands_ok": len(commands_ok_list),
            "commands_sent": commands_ok_list,
            "commands_map": commands_map,
            "execution_records": executed_list,
            "failed_devices": failed_devices,
            "rejected_devices": rejected_devices,
            "timestamp": now,
        }

        with self._lock:
            self.execution_history.append(report)

        self._publish_execution_status(area, unit_id, report)
        return report

    def record_pending_effect(self, area: str, unit_id: str, device: str, command: dict,
                              declared_state: dict | None = None, cmd_id: str | None = None,
                              reason: str = "", timestamp: float | None = None) -> None:
        ts = timestamp if timestamp is not None else time.time()
        with self._lock:
            self.pending_effects[(area, unit_id, device)] = {
                "cmd_id": cmd_id or str(uuid.uuid4()),
                "command": copy.deepcopy(command),
                "declared_state": copy.deepcopy(declared_state or command),
                "reason": reason,
                "timestamp": ts,
                "verified": False,
            }

    def verify_physical_effect(self, area: str, unit_id: str, device: str,
                               sensors: dict, actuator_payload: dict | None = None,
                               now: float | None = None) -> dict | None:
        """Verify whether a previously ACKed command produced its expected physical effect.

        Distinguishes requested command, declared state, and verified physical effect
        to detect `no_effect` actuator faults.
        """
        ts = now if now is not None else time.time()
        key = (area, unit_id, device)

        # Support callers that pass (area, unit_id, device, expected_cmd, sensors)
        explicit_cmd = None
        if isinstance(sensors, dict) and isinstance(actuator_payload, dict):
            schema_keys = set(ACTUATOR_SCHEMAS.get(device, {}).keys())
            if schema_keys and set(sensors.keys()) <= schema_keys and not ("power_w" in actuator_payload or "state" in actuator_payload):
                explicit_cmd = sensors
                sensors = actuator_payload
                actuator_payload = None

        with self._lock:
            pending = self.pending_effects.get(key)
            if pending is None and explicit_cmd is not None:
                pending = {
                    "cmd_id": "explicit",
                    "command": copy.deepcopy(explicit_cmd),
                    "declared_state": copy.deepcopy(explicit_cmd),
                    "reason": "explicit_verification",
                    "timestamp": ts - 2.0,
                    "verified": False,
                }
                self.pending_effects[key] = pending
            if not pending:
                return None

            cmd = explicit_cmd if explicit_cmd is not None else pending["command"]

            # 1. Water valve closure verification: water_flow must drop near 0
            if device == "water_valve" and cmd.get("position") == "closed":
                wf = sensors.get("water_flow")
                if wf is not None:
                    if float(wf) > 1.0:
                        fault_info = {
                            "unit_id": unit_id,
                            "device": "water_valve",
                            "status": "fault",
                            "ok": False,
                            "mode": "no_effect",
                            "details": f"water_valve declared closed, but water_flow={wf:.2f} L/min persists",
                            "timestamp": ts,
                        }
                        self.detected_faults.setdefault(unit_id, {})["water_valve"] = fault_info
                        pending["verified"] = False
                        return fault_info
                    else:
                        pending["verified"] = True
                        return {"unit_id": unit_id, "device": "water_valve", "status": "effect_verified", "ok": True, "water_flow": wf}

            # 2. Gas valve closure verification: gas_flow must drop to 0
            if device == "gas_valve" and cmd.get("position") == "closed":
                gf = sensors.get("gas_flow")
                if gf is not None:
                    if float(gf) > 0.05:
                        fault_info = {
                            "unit_id": unit_id,
                            "device": "gas_valve",
                            "status": "fault",
                            "ok": False,
                            "mode": "no_effect",
                            "details": f"gas_valve declared closed, but gas_flow={gf:.2f} m3/h persists",
                            "timestamp": ts,
                        }
                        self.detected_faults.setdefault(unit_id, {})["gas_valve"] = fault_info
                        pending["verified"] = False
                        return fault_info
                    else:
                        pending["verified"] = True
                        return {"unit_id": unit_id, "device": "gas_valve", "status": "effect_verified", "ok": True, "gas_flow": gf}

            # 3. Actuator power vs declared state verification (ventilation, hvac, fountain_pump)
            if isinstance(actuator_payload, dict) and "power_w" in actuator_payload:
                pw = float(actuator_payload.get("power_w", 0.0))
                st = actuator_payload.get("state", {})
                apt_power = sensors.get("power", 200.0)
                if float(apt_power) > 1.0:
                    if device == "ventilation" and "level" in st:
                        expected_w = 30.0 * int(st["level"])
                        if abs(pw - expected_w) > 12.0:
                            fault_info = {
                                "unit_id": unit_id,
                                "device": "ventilation",
                                "status": "fault",
                                "ok": False,
                                "mode": "no_effect",
                                "details": f"ventilation declared level={st['level']}, but power_w={pw}W",
                                "timestamp": ts,
                            }
                            self.detected_faults.setdefault(unit_id, {})["ventilation"] = fault_info
                            pending["verified"] = False
                            return fault_info
                        pending["verified"] = True
                        return {"unit_id": unit_id, "device": "ventilation", "status": "effect_verified", "ok": True, "power_w": pw}
                    elif device == "fountain_pump" and st.get("state") == "on" and pw < 100.0:
                        fault_info = {
                            "unit_id": unit_id,
                            "device": "fountain_pump",
                            "status": "fault",
                            "ok": False,
                            "mode": "no_effect",
                            "details": f"fountain_pump declared on, but power_w={pw}W",
                            "timestamp": ts,
                        }
                        self.detected_faults.setdefault(unit_id, {})["fountain_pump"] = fault_info
                        pending["verified"] = False
                        return fault_info

        return None

    def _publish_execution_status(self, area: str, unit_id: str, report: dict) -> None:
        if self.mqtt_client is None:
            return
        try:
            payload_str = json.dumps(report)
            self.mqtt_client.publish(f"Complex/execution/{area}/{unit_id}", payload_str, qos=1, retain=True)
            self.mqtt_client.publish("Complex/execution/status", payload_str, qos=1, retain=True)
        except Exception as exc:
            logger.debug(f"Failed to publish execution status: {exc}")

    def on_plan_message(self, topic: str, payload: dict) -> dict | None:
        """Handle incoming adaptation plans from `Complex/plan/<area>/<unit_id>`."""
        if not isinstance(payload, dict):
            return None
        plan_id = payload.get("plan_id")
        with self._lock:
            if plan_id and plan_id in self._executed_plan_ids:
                return None
        # Only execute if the plan has not already been executed in-process
        if payload.get("executed_by") == "executor":
            return None
        return self.execute_plan(payload)
