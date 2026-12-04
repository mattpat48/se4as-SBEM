"""Autonomic Planner Service implementing the Two-Tier Hybrid Decision Architecture.

Tier 1 — Safety Shielding (Deterministic Event-Condition-Action):
  Pre-emptively handles life-critical hazards (fire, gas/CO leak, earthquake)
  with hard-coded emergency sequences and locks the unit against Tier 2 overrides.

Tier 2 — Environmental Adaptation (Utility-Based Model-Predictive Planning):
  Uses SurrogateTransitionModel (learned from InfluxDB history and live MQTT streams)
  and UtilityPlanner (Multi-Attribute Utility Function balancing comfort, power, and
  actuator wear) to select and execute optimal adaptation plans.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
import time
from collections import defaultdict
from pathlib import Path

import paho.mqtt.client as mqtt

from datetime import datetime
from executor.executor import Executor
from executor.mqtt_adapter import MqttAdapter
from predictor import (
    DEFAULT_ACTUATORS,
    DEFAULT_WEATHER,
    SurrogateTransitionModel,
    UtilityPlanner,
    _parse_sim_time,
    normalize_actuators,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("planner")

DEFAULT_POLICIES_PATH = Path("/app/config/policies.json")
LOCAL_POLICIES_PATH = Path(__file__).resolve().parents[1] / "config" / "policies.json"


_DEVICE_ID = re.compile(r"^[A-Za-z0-9_-]+\.[a-z0-9_]+$")


def _area_of(unit_id: str) -> str:
    """Area of a unit id: A-2-1, A-S, A, EV-A -> A; park -> park."""
    if unit_id.startswith("EV-"):
        return unit_id[3:]
    return unit_id.split("-")[0]


def _results_from_commands(unit_id: str, commands) -> list[dict]:
    """Outcomes when only the sent commands are known (assumed ok): Tier 1 list or Tier 2 dict."""
    if isinstance(commands, dict):
        return [{"unit_id": unit_id, "device": d, "command": c, "result": "ok"} for d, c in commands.items()]
    if isinstance(commands, list):
        return [{"unit_id": c.get("unit_id", unit_id), "device": c.get("device"), "command": c.get("command"),
                 "result": c.get("result", "ok")} for c in commands if isinstance(c, dict)]
    return []

def _parse_hour(val: object, default: int) -> int:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return int(val)
    if isinstance(val, str):
        head = val.strip().split(":", 1)[0]
        if head.lstrip("-").isdigit():
            return int(head)
    return default


def load_planner_policies(path: Path | str | None = None) -> dict:
    candidates = [Path(path)] if path else [DEFAULT_POLICIES_PATH, LOCAL_POLICIES_PATH]
    for p in candidates:
        if p and p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                rules_part = raw.get("rules", {}) if isinstance(raw.get("rules"), dict) else {}
                planner_part = raw.get("planner", {}) if isinstance(raw.get("planner"), dict) else {}
                return {**rules_part, **planner_part}
            except Exception as exc:
                logger.warning(f"Failed to read policies from {p}: {exc}")
    return {}


def _actuator_command_diff(current_actuators: dict, target_actuators: dict) -> dict[str, dict]:
    """Return only the actuator commands where target_actuators differs from current_actuators."""
    curr = normalize_actuators(current_actuators)
    targ = normalize_actuators(target_actuators)
    diff: dict[str, dict] = {}

    # 1. HVAC (mode, setpoint, target_rh, filter_level, boost, boost_duration_s)
    c_hvac = curr["hvac"]
    t_hvac = targ["hvac"]
    t_mode = t_hvac["mode"]
    c_mode = c_hvac["mode"]

    if t_mode == "off":
        if c_mode != "off" or int(c_hvac.get("filter_level", 0)) != 0 or bool(c_hvac.get("boost", False)):
            diff["hvac"] = {"mode": "off"}
    else:
        mode_changed = t_mode != c_mode
        setpoint_changed = t_mode in ("heat", "cool") and int(t_hvac["setpoint"]) != int(c_hvac["setpoint"])
        rh_changed = t_mode == "dry" and int(t_hvac.get("target_rh", 55)) != int(c_hvac.get("target_rh", 55))
        filt_changed = int(t_hvac.get("filter_level", 0)) != int(c_hvac.get("filter_level", 0))
        boost_changed = bool(t_hvac.get("boost", False)) != bool(c_hvac.get("boost", False))

        if mode_changed or setpoint_changed or rh_changed or filt_changed or boost_changed:
            hvac_cmd: dict = {"mode": t_mode}
            if t_mode in ("heat", "cool"):
                hvac_cmd["setpoint"] = int(t_hvac["setpoint"])
            elif t_mode == "dry":
                hvac_cmd["target_rh"] = int(t_hvac.get("target_rh", 55))

            if filt_changed or int(t_hvac.get("filter_level", 0)) > 0:
                hvac_cmd["filter_level"] = int(t_hvac.get("filter_level", 0))

            if boost_changed or bool(t_hvac.get("boost", False)):
                hvac_cmd["boost"] = bool(t_hvac.get("boost", False))
                if hvac_cmd["boost"]:
                    hvac_cmd["boost_duration_s"] = int(t_hvac.get("boost_duration_s", 300))

            diff["hvac"] = hvac_cmd

    # 2. Ventilation
    if int(targ["ventilation"]["level"]) != int(curr["ventilation"]["level"]):
        diff["ventilation"] = {"level": int(targ["ventilation"]["level"])}

    # 3. Window
    if targ["window"]["position"] != curr["window"]["position"]:
        diff["window"] = {"position": targ["window"]["position"]}

    # 4. Blinds (only send if difference > 5% to avoid micro-adjustments)
    if abs(int(targ["blinds"]["position"]) - int(curr["blinds"]["position"])) > 5:
        diff["blinds"] = {"position": int(targ["blinds"]["position"])}

    # 5. Boiler
    if targ["boiler"]["mode"] != curr["boiler"]["mode"]:
        diff["boiler"] = {"mode": targ["boiler"]["mode"]}

    # 6. Smart plug
    if bool(targ["smart_plug"]["shed"]) != bool(curr["smart_plug"]["shed"]):
        diff["smart_plug"] = {"shed": bool(targ["smart_plug"]["shed"])}

    return diff


class TwoTierPlanner:
    """Autonomic Planner combining Tier 1 Safety Shielding and Tier 2 Utility Optimization."""

    def __init__(self, adapter=None, mqtt_client=None, influx_client=None, policies: dict | None = None, executor=None):
        self.policies = policies if policies is not None else load_planner_policies()
        self.adapter = adapter
        self.mqtt_client = mqtt_client
        self.influx_client = influx_client
        self.executor = executor or Executor(adapter=self.adapter, mqtt_client=self.mqtt_client, policies=self.policies)

        learn_cfg = self.policies.get("learning", {})
        self.transition_model = SurrogateTransitionModel(
            ridge_lambda=learn_cfg.get("ridge_lambda", 5.0),
            forgetting_factor=learn_cfg.get("forgetting_factor", 0.995),
        )
        self.utility_planner = UtilityPlanner(
            transition_model=self.transition_model,
            config=self.policies,
        )

        self.min_replan_interval_s = float(self.policies.get("min_replan_interval_s", 10.0))
        self.retrain_interval_s = float(learn_cfg.get("retrain_interval_s", 60.0))
        self.influx_window = str(learn_cfg.get("influx_window", "-2h"))
        self.influx_bucket = os.getenv("INFLUXDB_BUCKET", "iot_bucket")
        self.influx_org = os.getenv("INFLUXDB_ORG", "iot_org")
        self._influx_write_api = None
        if self.influx_client is not None and hasattr(self.influx_client, "write_api"):
            try:
                from influxdb_client import WriteOptions
                self._influx_write_api = self.influx_client.write_api(
                    write_options=WriteOptions(batch_size=100, flush_interval=2000)
                )
            except Exception as exc:
                logger.debug(f"Planner InfluxDB telemetry writer disabled: {exc}")

        self._lock = threading.RLock()
        self.clock_speed = 1.0
        self.model_topology = {}
        self.latest_sim_time_str: str | None = None

        # State stores: area -> unit_id -> dict
        self.unit_sensors: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(dict))
        self.unit_actuators: dict[str, dict[str, dict]] = defaultdict(
            lambda: defaultdict(lambda: copy.deepcopy(DEFAULT_ACTUATORS))
        )
        self.unit_health: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(dict))

        # Tier 1 active hazards: area -> unit_id -> {risk_name: severity}
        self.active_hazards: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
        self.active_hazard_details: dict[str, dict[str, dict[str, dict]]] = defaultdict(lambda: defaultdict(dict))
        # Last Tier 1 dispatch timestamp to avoid flooding duplicate emergency commands every second
        self.last_tier1_dispatch: dict[tuple[str, str, str], float] = {}
        self.water_isolation_ts: dict[tuple[str, str], float] = {}

        # Tier 2 state tracking
        self.prev_snapshots: dict[str, dict] = {}
        self.fresh_sensors: dict[str, set[str]] = defaultdict(set)
        self.last_plan_time: dict[str, float] = {}
        self.faulty_actuators: dict[str, dict[str, float]] = defaultdict(dict)  # unit_id -> {dev: expiry_ts}
        self.faulty_effective_state: dict[str, dict[str, dict]] = defaultdict(dict)  # unit_id -> {dev: state_dict}
        self.park_last_plan_ts = 0.0
        self.building_last_plan_ts: dict[str, float] = {}
        self.fountain_cutoff_until_ts = 0.0

        # V22: human in the loop. Autonomy OFF pauses both tiers; holds keep a device manual
        # (Tier 2 plans around it, Tier 1 overrides it).
        self.autonomy_enabled = True
        self.holds: dict[str, dict] = {}            # "unit.device" -> {"since_ts", "overridden"}
        self.pending_restores: list[tuple[str, str, str]] = []
        self._results_buf: list[dict] | None = None     # outcomes of the commands of the plan being built
        self._published_faults: dict[str, dict] = {}    # unit_id -> {device: mode}

    def is_tier1_active(self, area: str, unit_id: str) -> bool:
        """Return True if Tier 1 Safety Shield is currently active for this unit or complex."""
        with self._lock:
            unit_risks = self.active_hazards.get(area, {}).get(unit_id, {})
            if any(sev > 0 for sev in unit_risks.values()):
                return True
            park_risks = self.active_hazards.get("park", {}).get("park", {})
            if any(sev > 0 for sev in park_risks.values()):
                return True
            return False

    @staticmethod
    def _ack_result(ack) -> str:
        if ack is None:
            return "no_ack"
        status = ack.get("status") if isinstance(ack, dict) else None
        return status if status in ("ok", "skipped") else "rejected"

    def _write_influx_point(self, point) -> None:
        if self._influx_write_api is None or point is None:
            return
        try:
            self._influx_write_api.write(bucket=self.influx_bucket, org=self.influx_org, record=point)
        except Exception as exc:
            logger.debug(f"Planner InfluxDB telemetry write failed: {exc}")

    def _record_execution_event(self, area: str, unit_id: str, device: str, command: dict,
                                ack, safety: bool) -> None:
        if self._influx_write_api is None:
            return
        result = self._ack_result(ack)
        if result == "skipped":
            return
        try:
            from influxdb_client import Point, WritePrecision
            latency_ms = float(ack.get("latency_ms", 0.0)) if isinstance(ack, dict) else 0.0
            p = (
                Point("execution_events")
                .tag("area", str(area))
                .tag("unit_id", str(unit_id))
                .tag("device", str(device))
                .tag("tier", "1" if safety else "2")
                .tag("result", str(result))
                .field("count", 1)
                .field("latency_ms", latency_ms)
                .field("command_json", json.dumps(command, sort_keys=True))
                .time(int(time.time() * 1e9), WritePrecision.NS)
            )
            self._write_influx_point(p)
        except Exception as exc:
            logger.debug(f"Failed to record execution_events: {exc}")

    def _record_plan_decision(self, area: str, unit_id: str, plan_payload: dict, counted: list[dict]) -> None:
        if self._influx_write_api is None:
            return
        try:
            from influxdb_client import Point, WritePrecision
            tier = str(plan_payload.get("tier", 2))
            mode = str(plan_payload.get("mode", "adaptation"))
            plan_name = str(
                plan_payload.get("selected_plan")
                or plan_payload.get("hazard")
                or plan_payload.get("cleared_hazard")
                or mode
            )
            n_total = len(counted)
            n_ok = sum(1 for r in counted if r.get("result") == "ok")
            n_failed = n_total - n_ok
            ts = float(plan_payload.get("timestamp", time.time()))
            p = (
                Point("planner_decisions")
                .tag("area", str(area))
                .tag("unit_id", str(unit_id))
                .tag("tier", tier)
                .tag("mode", mode)
                .tag("plan_name", plan_name)
                .field("commands_total", int(n_total))
                .field("commands_ok", int(n_ok))
                .field("commands_failed", int(n_failed))
                .field("model_updates", int(plan_payload.get("model_updates", self.transition_model.n_updates)))
                .field("faulty_count", int(len(plan_payload.get("faulty_actuators", []))))
                .field("held_count", int(len(plan_payload.get("held_actuators", []))))
                .field("severity", int(plan_payload.get("severity", 0)))
                .time(int(ts * 1e9), WritePrecision.NS)
            )
            if "utility" in plan_payload and plan_payload["utility"] is not None:
                p = p.field("utility", float(plan_payload["utility"]))
            if "comfort_score" in plan_payload and plan_payload["comfort_score"] is not None:
                c_val = float(plan_payload["comfort_score"])
                p = p.field("comfort_score", c_val * 100.0 if c_val <= 1.0 else c_val)
            if "power_w" in plan_payload and plan_payload["power_w"] is not None:
                p = p.field("power_w", float(plan_payload["power_w"]))
            if "wear" in plan_payload and plan_payload["wear"] is not None:
                p = p.field("wear", float(plan_payload["wear"]))
            self._write_influx_point(p)
        except Exception as exc:
            logger.debug(f"Failed to record planner_decisions: {exc}")

    def _record_planner_status(self) -> None:
        if self._influx_write_api is None:
            return
        try:
            from influxdb_client import Point, WritePrecision
            now = time.time()
            with self._lock:
                active_hazards = sum(
                    1
                    for u_map in self.active_hazards.values()
                    for r_map in u_map.values()
                    for sev in r_map.values()
                    if sev > 0
                )
                faults_map = self._current_faults(now)
                active_faults = sum(len(devs) for devs in faults_map.values())
                autonomy_flag = 1 if self.autonomy_enabled else 0
                holds_count = len(self.holds)
                n_updates = int(self.transition_model.n_updates)
                speed = float(self.clock_speed)
                th_t = self.transition_model.theta_T
                th_c = self.transition_model.theta_C
            p = (
                Point("planner_status")
                .tag("scope", "complex")
                .field("autonomy_enabled", autonomy_flag)
                .field("active_holds", int(holds_count))
                .field("active_hazards", int(active_hazards))
                .field("active_faults", int(active_faults))
                .field("model_updates", n_updates)
                .field("clock_speed", speed)
                .field("theta_t_conduction", float(th_t[0]))
                .field("theta_t_window", float(th_t[1]))
                .field("theta_t_heat", float(th_t[4]))
                .field("theta_t_cool", float(th_t[5]))
                .field("theta_c_occ", float(th_c[0]))
                .time(int(now * 1e9), WritePrecision.NS)
            )
            self._write_influx_point(p)
        except Exception as exc:
            logger.debug(f"Failed to record planner_status: {exc}")

    def _send_cmd(self, area: str, unit_id: str, device: str, command: dict, timeout: float = 0.3,
                  safety: bool = False):
        ack = self._send_cmd_inner(area, unit_id, device, command, timeout, safety)
        self._record_execution_event(area, unit_id, device, command, ack, safety)
        if self._results_buf is not None:
            self._results_buf.append({"unit_id": unit_id, "device": device, "command": copy.deepcopy(command),
                                      "result": self._ack_result(ack)})
        return ack

    def _send_cmd_inner(self, area: str, unit_id: str, device: str, command: dict, timeout: float,
                        safety: bool):
        now = time.time()
        if not self.autonomy_enabled:
            return {"status": "skipped", "reason": "autonomy_off"}
        hold = self.holds.get(f"{unit_id}.{device}")
        if hold is not None:
            if not safety:
                return {"status": "skipped", "reason": "held"}
            if not hold["overridden"]:
                hold["overridden"] = True
                self.publish_autonomy()
        if self.adapter is None:
            ack = {"status": "ok", "state": command}
        else:
            ack = self.adapter.send_command(area, unit_id, device, command, timeout=timeout)
        if ack is None:
            with self.executor._lock:
                self.executor.detected_faults.setdefault(unit_id, {})[device] = {
                    "mode": "no_ack",
                    "timestamp": now,
                    "details": f"No ACK received for {unit_id}.{device}",
                }
        elif isinstance(ack, dict) and ack.get("status") == "ok":
            self.executor.record_pending_effect(
                area, unit_id, device, command,
                declared_state=ack.get("state", command),
                cmd_id=ack.get("cmd_id"),
                timestamp=now,
            )
        return ack

    def _publish_plan(self, area: str, unit_id: str, plan_payload: dict) -> None:
        results = plan_payload.pop("command_results", None)
        if results is None:
            results = _results_from_commands(unit_id, plan_payload.get("commands_sent"))
        counted = [r for r in results if r["result"] != "skipped"]
        if counted:
            n_ok = sum(1 for r in counted if r["result"] == "ok")
            exec_report = {
                "plan_id": plan_payload.get("plan_id") or f"{area}-{unit_id}-{int(plan_payload.get('timestamp', time.time()) * 1000)}",
                "tier": plan_payload.get("tier", 2),
                "area": area,
                "unit_id": unit_id,
                "mode": plan_payload.get("mode", "adaptation"),
                "status": "ok" if n_ok == len(counted) else ("failed" if n_ok == 0 else "partial"),
                "commands_total": len(counted),
                "commands_ok": n_ok,
                "commands_sent": results,
                "timestamp": plan_payload.get("timestamp", time.time()),
            }
            with self.executor._lock:
                self.executor.execution_history.append(exec_report)
            self.executor._publish_execution_status(area, unit_id, exec_report)
        self._record_plan_decision(area, unit_id, plan_payload, counted)
        if self.mqtt_client is not None:
            try:
                self.mqtt_client.publish(
                    f"Complex/plan/{area}/{unit_id}",
                    json.dumps(plan_payload),
                    qos=1,
                    retain=True,
                )
            except Exception as exc:
                logger.debug(f"Failed to publish plan on Complex/plan/{area}/{unit_id}: {exc}")
        if plan_payload.get("tier") == 1:
            self._publish_faults_if_changed()

    def _compute_park_display_state(self) -> dict:
        """Aggregate active complex/building hazards and park warnings by priority into a park_display command."""
        # 1. Complex-wide earthquake (highest danger)
        if self.active_hazards.get("park", {}).get("park", {}).get("earthquake", 0) > 0:
            return {"message": "ALLERTA SISMA: Raggiungere il Parco (Area Sicura)", "level": "danger"}

        # 2. Fire and/or Gas/CO leak across buildings (danger, concatenated if concurrent)
        fire_blds = sorted({
            a for a, umap in self.active_hazards.items()
            if a not in ("park", "complex") and any(rmap.get("fire", 0) > 0 for rmap in umap.values())
        })
        gas_blds = sorted({
            a for a, umap in self.active_hazards.items()
            if a not in ("park", "complex") and any(rmap.get("gas_co_leak", 0) > 0 for rmap in umap.values())
        })
        if fire_blds and gas_blds:
            msg = f"ALLERTA INCENDIO Ed. {','.join(fire_blds)} + FUGA GAS Ed. {','.join(gas_blds)}: Evacuare al Parco"
            return {"message": msg[:120], "level": "danger"}
        if fire_blds:
            msg = f"ALLERTA INCENDIO Edificio {','.join(fire_blds)}: Evacuare verso il Parco"
            return {"message": msg[:120], "level": "danger"}
        if gas_blds:
            msg = f"ALLERTA FUGA GAS Edificio {','.join(gas_blds)}: Evacuare l'edificio"
            return {"message": msg[:120], "level": "danger"}

        # 3. Active water leaks (warning)
        leak_units = sorted({
            uid for a, umap in self.active_hazards.items()
            if a not in ("park", "complex")
            for uid, rmap in umap.items()
            if rmap.get("water_leak", 0) > 0
        })
        if leak_units:
            msg = f"ALLERTA PERDITA ACQUA isolata in {', '.join(leak_units)}"
            return {"message": msg[:120], "level": "warning"}

        # 4. Weather / pollution warnings in park
        park_sensors = self.unit_sensors.get("park", {}).get("park", {})
        wind = float(park_sensors.get("wind_speed", 0.0))
        rain = float(park_sensors.get("rain_level", 0.0))
        pm10 = float(park_sensors.get("pm10", 15.0))
        pm25 = float(park_sensors.get("pm2_5", 8.0))
        if wind >= 45.0 or rain > 20.0:
            return {"message": "ALLERTA METEO: Vento forte / Pioggia intensa nel parco", "level": "warning"}
        if pm10 > 50.0 or pm25 > 25.0:
            return {"message": "QUALITA ARIA: PM elevato, limitare attivita prolungate", "level": "warning"}

        # 5. Normal complex state
        return {"message": "Complesso Regolare", "level": "info"}

    # ------------------------------------------------------------------ Tier 1: Safety Shield

    def handle_risk_event(self, area: str, unit_id: str, risk_name: str, severity: int, details: dict | None = None) -> dict:
        """Tier 1 Deterministic Event-Condition-Action (ECA) safety shield."""
        now = time.time()
        with self._lock:
            if not self.autonomy_enabled:
                return self._record_risk_paused(area, unit_id, risk_name, severity, details)
            prev_sev = self.active_hazards[area][unit_id].get(risk_name, 0)
            if severity > 0:
                self.active_hazards[area][unit_id][risk_name] = severity
                self.active_hazard_details[area][unit_id][risk_name] = details or {}
                last_sent = self.last_tier1_dispatch.get((area, unit_id, risk_name), 0.0)
                # Execute immediately on new hazard or severity escalation, or refresh every 30s
                if prev_sev == 0 or severity > prev_sev or (now - last_sent) >= 30.0:
                    self.last_tier1_dispatch[(area, unit_id, risk_name)] = now
                    commands_executed, results = self._collecting(
                        self._execute_tier1_mitigation, area, unit_id, risk_name, severity, details)
                else:
                    commands_executed, results = [], []

                plan_info = {
                    "tier": 1,
                    "mode": "safety_shield",
                    "area": area,
                    "unit_id": unit_id,
                    "hazard": risk_name,
                    "severity": severity,
                    "details": details or {},
                    "commands_sent": commands_executed,
                    "command_results": results,
                    "timestamp": now,
                }
                self._publish_plan(area, unit_id, plan_info)
                return plan_info
            else:
                # Risk cleared (severity == 0)
                if risk_name in self.active_hazards[area][unit_id]:
                    del self.active_hazards[area][unit_id][risk_name]
                    self.active_hazard_details[area][unit_id].pop(risk_name, None)
                    self.last_tier1_dispatch.pop((area, unit_id, risk_name), None)
                    commands_executed, results = self._collecting(self._restore_after_tier1, area, unit_id, risk_name)
                    plan_info = {
                        "tier": 1,
                        "mode": "safety_restored",
                        "area": area,
                        "unit_id": unit_id,
                        "cleared_hazard": risk_name,
                        "commands_sent": commands_executed,
                        "command_results": results,
                        "timestamp": now,
                    }
                    self._publish_plan(area, unit_id, plan_info)
                    return plan_info
                return {"tier": 1, "mode": "idle", "area": area, "unit_id": unit_id}

    def _execute_tier1_mitigation(
        self,
        area: str,
        unit_id: str,
        risk_name: str,
        severity: int,
        details: dict | None = None,
    ) -> list[dict]:
        logger.warning(f"TIER 1 SAFETY SHIELD: {risk_name} (severity={severity}) at {area}/{unit_id}")
        raw_cmds: list[dict] = []

        def queue_cmd(t_area, t_unit, dev, cmd):
            raw_cmds.append({"area": t_area, "unit_id": t_unit, "device": dev, "command": cmd})

        if risk_name == "fire":
            # Apartment-level isolation, oxygen starvation & active sprinkler suppression
            if not unit_id.endswith("-S") and unit_id != area:
                det = details if isinstance(details, dict) else self.active_hazard_details[area][unit_id].get("fire", {})
                if "confirmed" in det:
                    is_confirmed = bool(det["confirmed"])
                elif "smoke" in det and "temperature" not in det:
                    t_val = self.unit_sensors.get(area, {}).get(unit_id, {}).get("temperature", 50.0)
                    is_confirmed = (t_val > 45.0) or (float(det.get("smoke", 0.0)) >= 20.0)
                else:
                    is_confirmed = True

                queue_cmd(area, unit_id, "gas_valve", {"position": "closed"})
                queue_cmd(area, unit_id, "boiler", {"mode": "off"})
                if is_confirmed:
                    queue_cmd(area, unit_id, "sprinkler", {"state": "on"})
                queue_cmd(area, unit_id, "alarm", {"siren": "on"})
                queue_cmd(area, unit_id, "ventilation", {"level": 0})
                queue_cmd(area, unit_id, "window", {"position": "closed"})
                queue_cmd(area, unit_id, "hvac", {"mode": "off"})
                queue_cmd(area, unit_id, "resident_display", {"message": "EVACUATE FIRE", "level": "danger"})

            # Building & stairwell evacuation support
            queue_cmd(area, area, "entrance_lock", {"mode": "unlocked"})
            queue_cmd(area, f"{area}-S", "smoke_vent", {"position": "open"})
            queue_cmd(area, f"{area}-S", "evacuation_siren", {"siren": "on"})
            queue_cmd(area, f"{area}-S", "stair_lights", {"mode": "evacuation"})
            queue_cmd(area, area, "elevator", {"mode": "recall"})
            queue_cmd("park", "park", "evacuation_signs", {"state": "on"})
            queue_cmd("park", "park", "park_display", self._compute_park_display_state())

        elif risk_name == "gas_co_leak":
            # Conflict resolution: if fire is active in the same unit, fire takes priority
            # (never open windows or run VMC during a fire as oxygen accelerates fire growth!)
            if self.active_hazards[area][unit_id].get("fire", 0) > 0:
                queue_cmd(area, unit_id, "gas_valve", {"position": "closed"})
                queue_cmd(area, unit_id, "boiler", {"mode": "off"})
                queue_cmd(area, unit_id, "window", {"position": "closed"})
                queue_cmd(area, unit_id, "ventilation", {"level": 0})
            else:
                # Gas/CO leak: shut off gas supply & boiler FIRST, then maximize passive & active ventilation
                queue_cmd(area, unit_id, "gas_valve", {"position": "closed"})
                queue_cmd(area, unit_id, "boiler", {"mode": "off"})
                queue_cmd(area, unit_id, "hvac", {"mode": "off"})
                queue_cmd(area, unit_id, "window", {"position": "open"})
                queue_cmd(area, unit_id, "ventilation", {"level": 3})
                queue_cmd(area, unit_id, "alarm", {"siren": "on"})
                queue_cmd(area, unit_id, "resident_display", {"message": "GAS/CO LEAK. WINDOWS OPEN.", "level": "danger"})
                queue_cmd("park", "park", "park_display", self._compute_park_display_state())

        elif risk_name == "water_leak":
            # Isolate apartment water supply and notify resident & park display
            queue_cmd(area, unit_id, "water_valve", {"position": "closed"})
            queue_cmd(area, unit_id, "resident_display", {"message": "WATER LEAK ISOLATED", "level": "warning"})
            queue_cmd("park", "park", "park_display", self._compute_park_display_state())
            self.water_isolation_ts[(area, unit_id)] = time.time()

        elif risk_name == "earthquake":
            # Complex-wide seismic response: unlock entrances, recall elevators, shut gas/water/boilers, stop fountain
            queue_cmd("park", "park", "evacuation_signs", {"state": "on"})
            queue_cmd("park", "park", "fountain_pump", {"state": "off"})
            queue_cmd("park", "park", "park_display", self._compute_park_display_state())
            buildings = list(set(self.unit_sensors.keys()) | set(self.unit_actuators.keys()) | {"A", "B", "C", "D"})
            for b_id in sorted(buildings):
                if b_id in ("park", "complex"):
                    continue
                queue_cmd(b_id, b_id, "entrance_lock", {"mode": "unlocked"})
                queue_cmd(b_id, b_id, "elevator", {"mode": "recall"})
                queue_cmd(b_id, f"{b_id}-S", "evacuation_siren", {"siren": "on"})
                queue_cmd(b_id, f"{b_id}-S", "stair_lights", {"mode": "evacuation"})
                known_units = set(self.unit_sensors.get(b_id, {}).keys()) | set(self.unit_actuators.get(b_id, {}).keys())
                for u_id in sorted(known_units):
                    if not u_id.endswith("-S") and u_id != b_id and not u_id.startswith("EV-"):
                        queue_cmd(b_id, u_id, "gas_valve", {"position": "closed"})
                        queue_cmd(b_id, u_id, "boiler", {"mode": "off"})
                        queue_cmd(b_id, u_id, "water_valve", {"position": "closed"})
                        queue_cmd(b_id, u_id, "resident_display", {"message": "EARTHQUAKE: EVACUATE TO PARK", "level": "danger"})

        sequenced_cmds = self.executor.sequence_commands(raw_cmds)
        cmds_executed: list[dict] = []
        for item in sequenced_cmds:
            t_area, t_unit, dev, cmd = item["area"], item["unit_id"], item["device"], item["command"]
            self._send_cmd(t_area, t_unit, dev, cmd, timeout=0.1, safety=True)
            self.unit_actuators[t_area][t_unit].setdefault(dev, {}).update(cmd)
            cmds_executed.append(item)

        return cmds_executed

    def _restore_after_tier1(self, area: str, unit_id: str, cleared_risk: str) -> list[dict]:
        logger.info(f"TIER 1 CLEARANCE: {cleared_risk} subsided at {area}/{unit_id}")
        cmds = []

        def dispatch(t_area, t_unit, dev, cmd):
            self._send_cmd(t_area, t_unit, dev, cmd, timeout=0.1, safety=True)
            if "clear" in cmd:
                self.unit_actuators[t_area][t_unit][dev] = {"message": "", "level": "info"}
            else:
                self.unit_actuators[t_area][t_unit].setdefault(dev, {}).update(cmd)
            cmds.append({"area": t_area, "unit_id": t_unit, "device": dev, "command": cmd})

        earthquake_active = self.active_hazards.get("park", {}).get("park", {}).get("earthquake", 0) > 0

        if cleared_risk == "earthquake" and area == "park":
            # Restore buildings and apartments that do not have local active hazards
            buildings = set(self.unit_sensors.keys()) | set(self.unit_actuators.keys()) | {"A", "B", "C", "D"}
            for b_id in sorted(buildings):
                if b_id in ("park", "complex"):
                    continue
                known_units = set(self.unit_sensors.get(b_id, {}).keys()) | set(self.unit_actuators.get(b_id, {}).keys())
                for u_id in sorted(known_units):
                    if u_id.endswith("-S") or u_id == b_id or u_id.startswith("EV-"):
                        continue
                    rem_map = self.active_hazards.get(b_id, {}).get(u_id, {})
                    if not rem_map:
                        dispatch(b_id, u_id, "gas_valve", {"position": "open"})
                        dispatch(b_id, u_id, "boiler", {"mode": "on"})
                        dispatch(b_id, u_id, "water_valve", {"position": "open"})
                        dispatch(b_id, u_id, "resident_display", {"clear": True})
                    else:
                        if rem_map.get("water_leak", 0) <= 0:
                            dispatch(b_id, u_id, "water_valve", {"position": "open"})
                        if rem_map.get("fire", 0) <= 0 and rem_map.get("gas_co_leak", 0) <= 0:
                            dispatch(b_id, u_id, "gas_valve", {"position": "open"})
                            dispatch(b_id, u_id, "boiler", {"mode": "on"})
                        for rem_risk, rem_sev in list(rem_map.items()):
                            if rem_sev > 0:
                                cmds.extend(self._execute_tier1_mitigation(b_id, u_id, rem_risk, rem_sev))

                b_has_evac_hazard = any(
                    r_map.get("fire", 0) > 0
                    for r_map in self.active_hazards.get(b_id, {}).values()
                )
                if not b_has_evac_hazard:
                    dispatch(b_id, f"{b_id}-S", "evacuation_siren", {"siren": "off"})
                    dispatch(b_id, f"{b_id}-S", "smoke_vent", {"position": "closed"})
                    dispatch(b_id, f"{b_id}-S", "stair_lights", {"mode": "normal"})
                    dispatch(b_id, b_id, "elevator", {"mode": "normal"})
                    dispatch(b_id, b_id, "entrance_lock", {"mode": "locked"})

        elif not unit_id.endswith("-S") and unit_id not in ("park", "complex", area):
            if cleared_risk == "fire":
                dispatch(area, unit_id, "sprinkler", {"state": "off"})
            if cleared_risk == "water_leak":
                self.water_isolation_ts.pop((area, unit_id), None)
                if not earthquake_active:
                    dispatch(area, unit_id, "water_valve", {"position": "open"})

            remaining_unit_risks = self.active_hazards[area][unit_id]
            if remaining_unit_risks:
                if (not earthquake_active
                        and remaining_unit_risks.get("fire", 0) <= 0
                        and remaining_unit_risks.get("gas_co_leak", 0) <= 0):
                    dispatch(area, unit_id, "alarm", {"siren": "off"})
                    dispatch(area, unit_id, "gas_valve", {"position": "open"})
                    dispatch(area, unit_id, "boiler", {"mode": "on"})
                # Re-apply any still-active hazard in this unit (e.g., gas_co_leak after fire clears)
                for rem_risk, rem_sev in list(remaining_unit_risks.items()):
                    if rem_sev > 0:
                        cmds.extend(self._execute_tier1_mitigation(area, unit_id, rem_risk, rem_sev))
            elif not earthquake_active:
                if cleared_risk in ("fire", "gas_co_leak"):
                    dispatch(area, unit_id, "alarm", {"siren": "off"})
                    dispatch(area, unit_id, "gas_valve", {"position": "open"})
                    dispatch(area, unit_id, "boiler", {"mode": "on"})
                dispatch(area, unit_id, "resident_display", {"clear": True})

        # Check if any unit in the building still has an active evacuation hazard (fire or earthquake)
        if area not in ("park", "complex") and not earthquake_active and cleared_risk in ("fire", "earthquake"):
            building_has_fire = any(
                r_map.get("fire", 0) > 0 for r_map in self.active_hazards.get(area, {}).values()
            )
            if not building_has_fire:
                dispatch(area, f"{area}-S", "evacuation_siren", {"siren": "off"})
                dispatch(area, f"{area}-S", "smoke_vent", {"position": "closed"})
                dispatch(area, f"{area}-S", "stair_lights", {"mode": "normal"})
                dispatch(area, area, "elevator", {"mode": "normal"})
                dispatch(area, area, "entrance_lock", {"mode": "locked"})

        # Turn off complex-wide park evacuation signs if no fire or earthquake remains in the complex
        any_complex_evac = any(
            r_name in ("fire", "earthquake") and sev > 0
            for a_map in self.active_hazards.values()
            for r_map in a_map.values()
            for r_name, sev in r_map.items()
        )
        if not any_complex_evac and cleared_risk in ("fire", "earthquake"):
            dispatch("park", "park", "evacuation_signs", {"state": "off"})

        # Update park display to reflect remaining hazards or normal state
        dispatch("park", "park", "park_display", self._compute_park_display_state())

        self._release_overridden_holds()
        return cmds

    # ------------------------------------------------------------------ Tier 2: Utility-Based Planning

    def _check_actuator_power_fault(self, area: str, unit_id: str, typ: str,
                                    state_dict: dict, power_w: float | None, now: float) -> bool:
        """Detect silent `no_effect` actuator fault when reported power_w contradicts declared state."""
        if power_w is None or area in ("park", "complex") or unit_id.endswith("-S") or unit_id == area:
            return False

        # Only check electric power discrepancies if the apartment is powered
        apt_power = self.unit_sensors.get(area, {}).get(unit_id, {}).get("power")
        if apt_power is not None and apt_power <= 1.0:
            return False

        pw = float(power_w)
        exp_ts = max(now, time.time()) + 180.0
        if typ == "ventilation" and "level" in state_dict:
            decl_lvl = int(state_dict["level"])
            expected_w = 30.0 * decl_lvl
            if abs(pw - expected_w) > 12.0:
                eff_lvl = max(0, min(3, int(round(pw / 30.0))))
                logger.warning(
                    f"Tier 2 Monitor: silent no_effect fault on {unit_id}.ventilation "
                    f"(declared level={decl_lvl}, power_w={pw}W -> effective level={eff_lvl})"
                )
                self.faulty_actuators[unit_id]["ventilation"] = exp_ts
                self.faulty_effective_state[unit_id]["ventilation"] = {"level": eff_lvl}
                self.unit_actuators[area][unit_id]["ventilation"] = {"level": eff_lvl}
                return True

        elif typ == "hvac" and "mode" in state_dict:
            decl_mode = state_dict.get("mode", "off")
            setpoint = float(state_dict.get("setpoint", 22))
            t_in = self.unit_sensors.get(area, {}).get(unit_id, {}).get("temperature")
            h_in = self.unit_sensors.get(area, {}).get(unit_id, {}).get("humidity")
            boiler_mode = self.unit_actuators.get(area, {}).get(unit_id, {}).get("boiler", {}).get("mode", "on")
            gas_pos = self.unit_actuators.get(area, {}).get(unit_id, {}).get("gas_valve", {}).get("position", "open")

            if decl_mode == "cool" and t_in is not None and t_in > setpoint + 1.0 and pw < 100.0:
                logger.warning(
                    f"Tier 2 Monitor: silent no_effect fault on {unit_id}.hvac "
                    f"(declared mode=cool at T={t_in:.1f}C > {setpoint}C, but power_w={pw}W)"
                )
                self.faulty_actuators[unit_id]["hvac"] = exp_ts
                eff_st = {"mode": "off", "setpoint": int(setpoint)}
                self.faulty_effective_state[unit_id]["hvac"] = eff_st
                self.unit_actuators[area][unit_id]["hvac"] = copy.deepcopy(eff_st)
                return True
            elif (decl_mode == "heat"
                  and boiler_mode != "off"
                  and gas_pos != "closed"
                  and t_in is not None
                  and t_in < setpoint - 1.0
                  and pw < 20.0):
                logger.warning(
                    f"Tier 2 Monitor: silent no_effect fault on {unit_id}.hvac "
                    f"(declared mode=heat at T={t_in:.1f}C < {setpoint}C, but power_w={pw}W)"
                )
                self.faulty_actuators[unit_id]["hvac"] = exp_ts
                eff_st = {"mode": "off", "setpoint": int(setpoint)}
                self.faulty_effective_state[unit_id]["hvac"] = eff_st
                self.unit_actuators[area][unit_id]["hvac"] = copy.deepcopy(eff_st)
                return True
            elif decl_mode == "dry" and h_in is not None and h_in > float(state_dict.get("target_rh", 55)) + 3.0 and pw < 50.0:
                logger.warning(
                    f"Tier 2 Monitor: silent no_effect fault on {unit_id}.hvac "
                    f"(declared mode=dry at RH={h_in:.1f}%, but power_w={pw}W)"
                )
                self.faulty_actuators[unit_id]["hvac"] = exp_ts
                eff_st = {"mode": "off", "setpoint": int(setpoint)}
                self.faulty_effective_state[unit_id]["hvac"] = eff_st
                self.unit_actuators[area][unit_id]["hvac"] = copy.deepcopy(eff_st)
                return True
            elif decl_mode == "fan" and pw < 20.0:
                logger.warning(
                    f"Tier 2 Monitor: silent no_effect fault on {unit_id}.hvac "
                    f"(declared mode=fan, but power_w={pw}W)"
                )
                self.faulty_actuators[unit_id]["hvac"] = exp_ts
                eff_st = {"mode": "off", "setpoint": int(setpoint)}
                self.faulty_effective_state[unit_id]["hvac"] = eff_st
                self.unit_actuators[area][unit_id]["hvac"] = copy.deepcopy(eff_st)
                return True

        return False

    def process_monitored_message(self, topic: str, payload: dict) -> None:
        """Ingest validated sensor readings and actuator states from Complex/monitored/#."""
        parts = topic.split("/")
        if len(parts) < 5:
            return

        area, unit_id, typ = parts[2], parts[3], parts[4]
        kind = payload.get("kind", "sensor")
        quality = payload.get("quality", "ok")
        now = float(payload.get("timestamp", time.time()))
        if payload.get("sim_time"):
            self.latest_sim_time_str = str(payload.get("sim_time"))
        sim_ts = _parse_sim_time(payload.get("sim_time"))

        with self._lock:
            if kind == "actuator" or "state" in payload:
                state_dict = payload.get("state")
                if isinstance(state_dict, dict):
                    power_w = payload.get("power_w")
                    if self._check_actuator_power_fault(area, unit_id, typ, state_dict, power_w, now):
                        return
                    active_faults = self._get_active_faulty_actuators(unit_id, time.time())
                    if typ in active_faults and typ in self.faulty_effective_state.get(unit_id, {}):
                        self.unit_actuators[area][unit_id][typ] = copy.deepcopy(
                            self.faulty_effective_state[unit_id][typ]
                        )
                    else:
                        self.unit_actuators[area][unit_id][typ] = copy.deepcopy(state_dict)
                return

            # Sensor or derived reading
            if "value" not in payload:
                return

            # Ignore suspect readings for Tier 2 comfort optimization if device is marked faulty,
            # but keep emergency sensors (smoke, gas, co, seismic) per safety principle D17
            health_status = self.unit_health[area][unit_id].get(typ, "ok")
            if (quality == "suspect" or health_status in ("stuck", "drift", "offline", "out_of_range")) and typ not in ("smoke", "gas", "co", "seismic"):
                return

            val = float(payload["value"])
            self.unit_sensors[area][unit_id][typ] = val

            # Post-command physical effect verification for water_valve closure
            if (typ == "water_flow"
                    and area != "park"
                    and self.unit_actuators[area][unit_id].get("water_valve", {}).get("position") == "closed"
                    and (area, unit_id) in self.water_isolation_ts):
                eff_res = self.executor.verify_physical_effect(
                    area, unit_id, "water_valve", {"position": "closed"}, self.unit_sensors[area][unit_id], now=now
                )
                if isinstance(eff_res, dict) and eff_res.get("mode") == "no_effect":
                    self.faulty_actuators[unit_id]["water_valve"] = max(now, time.time()) + 180.0
                    self.faulty_effective_state[unit_id]["water_valve"] = {"position": "open"}
                    ack_alarm = self._send_cmd(area, unit_id, "alarm", {"siren": "on"}, timeout=0.1, safety=True)
                    self._send_cmd(
                        area, unit_id, "resident_display",
                        {"message": "CRITICAL WATER VALVE FAULT - MANUAL SHUTOFF", "level": "danger"},
                        timeout=0.1, safety=True,
                    )
                    if ack_alarm is None or "alarm" in self.faulty_actuators.get(unit_id, {}):
                        self.faulty_actuators[unit_id]["alarm"] = max(now, time.time()) + 180.0
                        self._send_cmd(area, f"{area}-S", "evacuation_siren", {"siren": "on"}, timeout=0.1, safety=True)
                        self._send_cmd(
                            "park", "park", "park_display",
                            {"message": f"GUASTO VALVOLA ACQUA CRITICO in {unit_id}: Intervento Manuale", "level": "danger"},
                            timeout=0.1, safety=True,
                        )
                elif isinstance(eff_res, dict) and eff_res.get("status") == "effect_verified":
                    self.water_isolation_ts.pop((area, unit_id), None)

            # Direct fast-reflex safety check in case monitored emergency reading arrives before analyzer tick
            if area == "park" and typ == "seismic" and val >= 3.5:
                self.handle_risk_event("park", "park", "earthquake", min(100, max(50, int(val * 15))), {"seismic_mw": val})
            elif area != "park" and not unit_id.endswith("-S") and unit_id != area:
                if typ == "smoke" and val > 10.0:
                    self.handle_risk_event(area, unit_id, "fire", 100, {"smoke": val})
                elif (typ == "gas" and val > 10.0) or (typ == "co" and val > 100.0 and self.unit_sensors[area][unit_id].get("smoke", 0.0) <= 2.0):
                    self.handle_risk_event(area, unit_id, "gas_co_leak", 80, {typ: val})
                elif typ == "water_flow" and val > 16.0:
                    self.handle_risk_event(area, unit_id, "water_leak", 85, {"water_flow": val, "reason": "burst"})

            # Online transition model learning for apartment environmental states:
            # Wait until temperature, humidity, and co2 have all reported fresh values in the current cycle
            if (area not in ("park", "complex")
                    and not unit_id.endswith("-S")
                    and unit_id != area
                    and typ in ("temperature", "humidity", "co2")):
                self.fresh_sensors[unit_id].add(typ)
                if {"temperature", "humidity", "co2"} <= self.fresh_sensors[unit_id]:
                    self.fresh_sensors[unit_id].clear()
                    self._update_online_learning(area, unit_id, now, sim_ts)

    def _detect_silent_window_fault(self, area: str, unit_id: str, prev: dict,
                                    curr_state: dict, dt_s: float, now: float) -> bool:
        """Detect silent `no_effect` fault on window when declared open/closed disagrees with physics."""
        if dt_s < 180.0:
            return False
        prev_act = normalize_actuators(prev["actuators"])
        decl_pos = prev_act["window"]["position"]
        if decl_pos != "open":
            return False

        t_in = float(prev["state"]["temperature"])
        t_out = float(prev["weather"].get("temperature", 18.0))
        c_in = float(prev["state"]["co2"])
        c_out = float(prev["weather"].get("co2_outdoor", 420.0))

        # Only testable when there is a strong indoor-outdoor gradient
        if abs(t_out - t_in) < 4.5 and (c_in - c_out) < 400.0:
            return False

        act_open = copy.deepcopy(prev_act)
        act_open["window"] = {"position": "open"}
        act_closed = copy.deepcopy(prev_act)
        act_closed["window"] = {"position": "closed"}

        pred_open = self.transition_model.predict_next_state(prev["state"], act_open, prev["weather"], horizon_s=dt_s)
        pred_closed = self.transition_model.predict_next_state(prev["state"], act_closed, prev["weather"], horizon_s=dt_s)

        dt_sep = abs(pred_open["temperature"] - pred_closed["temperature"])
        if dt_sep >= 0.6:
            err_open = abs(curr_state["temperature"] - pred_open["temperature"])
            err_closed = abs(curr_state["temperature"] - pred_closed["temperature"])
            if err_closed < 0.35 * err_open:
                logger.warning(
                    f"Tier 2 Monitor: silent no_effect fault detected on {unit_id}.window "
                    f"(declared open, but dT matched closed window: obs={curr_state['temperature']:.2f}C, "
                    f"pred_open={pred_open['temperature']:.2f}C, pred_closed={pred_closed['temperature']:.2f}C)"
                )
                self.faulty_actuators[unit_id]["window"] = max(now, time.time()) + 180.0
                self.faulty_effective_state[unit_id]["window"] = {"position": "closed"}
                self.unit_actuators[area][unit_id]["window"] = {"position": "closed"}
                return True
        return False

    def _update_online_learning(self, area: str, unit_id: str, now: float, sim_ts: float | None) -> None:
        sensors = self.unit_sensors[area][unit_id]
        if not all(k in sensors for k in ("temperature", "humidity", "co2")):
            return

        curr_state = {
            "temperature": sensors["temperature"],
            "humidity": sensors["humidity"],
            "co2": sensors["co2"],
            "occupancy": sensors.get("occupancy", 1.0),
        }
        curr_act = copy.deepcopy(self.unit_actuators[area][unit_id])
        weather = {**DEFAULT_WEATHER, **self.unit_sensors.get("park", {}).get("park", {})}

        prev = self.prev_snapshots.get(unit_id)
        if prev is not None:
            if sim_ts is not None and prev.get("sim_ts") is not None:
                dt_s = sim_ts - prev["sim_ts"]
            else:
                dt_s = (now - prev["timestamp"]) * max(1.0, self.clock_speed)

            # Update once at least 8 seconds of simulated time have elapsed
            if dt_s >= 8.0:
                if not self.is_tier1_active(area, unit_id):
                    silent_fault = self._detect_silent_window_fault(area, unit_id, prev, curr_state, dt_s, now)
                    if not silent_fault:
                        self.transition_model.observe_transition(
                            prev["state"], prev["actuators"], prev["weather"], curr_state, dt_s
                        )
                    else:
                        curr_act = copy.deepcopy(self.unit_actuators[area][unit_id])
                self.prev_snapshots[unit_id] = {
                    "state": curr_state,
                    "actuators": curr_act,
                    "weather": weather,
                    "timestamp": now,
                    "sim_ts": sim_ts,
                }
        else:
            self.prev_snapshots[unit_id] = {
                "state": curr_state,
                "actuators": curr_act,
                "weather": weather,
                "timestamp": now,
                "sim_ts": sim_ts,
            }

    def _get_active_faulty_actuators(self, unit_id: str, now: float) -> dict[str, dict]:
        faults = self.faulty_actuators.get(unit_id, {})
        eff_map = self.faulty_effective_state.get(unit_id, {})
        expired = [dev for dev, exp in faults.items() if now >= exp]
        for dev in expired:
            del faults[dev]
            eff_map.pop(dev, None)
        return {
            dev: copy.deepcopy(eff_map.get(dev, DEFAULT_ACTUATORS.get(dev, {})))
            for dev in faults
        }

    def plan_for_apartment(self, area: str, unit_id: str, force: bool = False) -> dict | None:
        """Run Tier 2 Utility-Based Model-Predictive Planning for a single apartment."""
        if area in ("park", "complex") or unit_id.endswith("-S") or unit_id == area or unit_id.startswith("EV-"):
            return None

        now = time.time()
        with self._lock:
            if not self.autonomy_enabled:
                return None
            # Pre-emption check: Tier 1 Safety Shield always takes priority over Tier 2
            if self.is_tier1_active(area, unit_id):
                return None

            if not force and (now - self.last_plan_time.get(unit_id, 0.0)) < self.min_replan_interval_s:
                return None

            sensors = self.unit_sensors.get(area, {}).get(unit_id, {})
            if "temperature" not in sensors and "co2" not in sensors and "pm2_5" not in sensors:
                return None

            state = {
                "temperature": sensors.get("temperature", 22.0),
                "humidity": sensors.get("humidity", 50.0),
                "co2": sensors.get("co2", 500.0),
                "pm2_5": sensors.get("pm2_5", 8.0),
                "pm10": sensors.get("pm10", 15.0),
                "light": sensors.get("light", 300.0),
                "noise_level": sensors.get("noise_level", 35.0),
                "occupancy": sensors.get("occupancy", 1.0),
            }
            faulty_map = self._get_active_faulty_actuators(unit_id, now)
            for f_dev, f_st in faulty_map.items():
                self.unit_actuators[area][unit_id][f_dev] = copy.deepcopy(f_st)
            cur_act = copy.deepcopy(self.unit_actuators[area][unit_id])
            weather = {**DEFAULT_WEATHER, **self.unit_sensors.get("park", {}).get("park", {})}
            energy_balance = float(self.unit_sensors.get(area, {}).get(area, {}).get("energy_balance", 0.0))
            held_map = self._held_devices(unit_id, cur_act)

            decision = self.utility_planner.select_best_plan(
                state=state,
                current_actuators=cur_act,
                weather=weather,
                faulty_actuators={**faulty_map, **held_map},
                energy_balance_w=energy_balance,
            )
            selected = copy.deepcopy(decision["selected"])

            # Boiler mode management: eco when unoccupied and not heating; on when heating or occupied after eco
            occ_val = float(state.get("occupancy", 1.0))
            sel_hvac_mode = selected["actuators"]["hvac"]["mode"]
            cur_boiler_mode = cur_act.get("boiler", {}).get("mode", "on")
            if sel_hvac_mode == "heat":
                selected["actuators"]["boiler"] = {"mode": "on"}
            elif occ_val <= 0.0:
                selected["actuators"]["boiler"] = {"mode": "eco"}
            elif cur_boiler_mode == "eco" and occ_val > 0.0 and float(weather.get("temperature", 18.0)) < 20.0:
                selected["actuators"]["boiler"] = {"mode": "on"}

            cmds_to_send = _actuator_command_diff(cur_act, selected["actuators"])
            raw_seq = [
                {"area": area, "unit_id": unit_id, "device": dev, "command": cmd}
                for dev, cmd in cmds_to_send.items()
                if dev not in faulty_map and dev not in held_map
            ]
            sequenced = self.executor.sequence_commands(raw_seq)
            outer_buf, self._results_buf = self._results_buf, []

            commands_sent = {}
            new_fault_detected = False

            for item in sequenced:
                dev, cmd = item["device"], item["command"]
                ack = self._send_cmd(area, unit_id, dev, cmd, timeout=0.4)
                if ack is None:
                    # Actuator did not acknowledge (no_ack fault) -> mark faulty and replan
                    logger.warning(f"Tier 2 Executor: no_ack from {unit_id}.{dev}, marking faulty and selecting fallback")
                    self.faulty_actuators[unit_id][dev] = now + 120.0
                    self.faulty_effective_state[unit_id][dev] = copy.deepcopy(cur_act.get(dev, DEFAULT_ACTUATORS.get(dev, {})))
                    new_fault_detected = True
                elif isinstance(ack, dict) and ack.get("status") == "ok":
                    commands_sent[dev] = cmd
                    self.unit_actuators[area][unit_id].setdefault(dev, {}).update(cmd)
                else:
                    logger.warning(f"Tier 2 Executor: command rejected by {unit_id}.{dev}: {ack}")

            # If an actuator failed with no_ack during execution, immediately re-select an alternative plan
            if new_fault_detected:
                faulty_map = self._get_active_faulty_actuators(unit_id, now)
                decision = self.utility_planner.select_best_plan(
                    state=state,
                    current_actuators=self.unit_actuators[area][unit_id],
                    weather=weather,
                    faulty_actuators={**faulty_map, **held_map},
                    energy_balance_w=energy_balance,
                )
                selected = decision["selected"]
                fallback_cmds = _actuator_command_diff(self.unit_actuators[area][unit_id], selected["actuators"])
                for dev, cmd in fallback_cmds.items():
                    if dev in faulty_map or dev in held_map:
                        continue
                    ack = self._send_cmd(area, unit_id, dev, cmd, timeout=0.4)
                    if isinstance(ack, dict) and ack.get("status") == "ok":
                        commands_sent[dev] = cmd
                        self.unit_actuators[area][unit_id].setdefault(dev, {}).update(cmd)

            if unit_id in self.prev_snapshots and commands_sent:
                self.prev_snapshots[unit_id]["actuators"] = copy.deepcopy(self.unit_actuators[area][unit_id])

            self.last_plan_time[unit_id] = now
            results, self._results_buf = self._results_buf, outer_buf

            plan_record = {
                "tier": 2,
                "mode": "utility_optimization",
                "area": area,
                "unit_id": unit_id,
                "selected_plan": selected["name"],
                "utility": selected["utility"],
                "comfort_score": selected["comfort_score"],
                "comfort_details": selected["comfort_details"],
                "power_w": selected["power_w"],
                "wear": selected["wear"],
                "predicted_state": selected["predicted_state"],
                "commands_sent": commands_sent,
                "faulty_actuators": sorted(faulty_map.keys()),
                "held_actuators": sorted(held_map.keys()),
                "command_results": results,
                "model_updates": self.transition_model.n_updates,
                "timestamp": now,
            }
            self._publish_plan(area, unit_id, plan_record)
            return plan_record

    def plan_park_and_microgrid(self) -> None:
        """Adapt outdoor park effectors (irrigation, park_lights, fountain_pump, park_display)
        and building microgrid (battery, EV chargers, smart_plug load shedding).
        """
        now = time.time()
        with self._lock:
            # 1. Park adaptation
            if now - self.park_last_plan_ts >= self.min_replan_interval_s:
                park_sensors = self.unit_sensors.get("park", {}).get("park", {})
                if park_sensors:
                    self.park_last_plan_ts = now
                    soil = float(park_sensors.get("soil_moisture", 50.0))
                    rain = float(park_sensors.get("rain_level", 0.0))
                    temp = float(park_sensors.get("temperature", 18.0))
                    light = float(park_sensors.get("light", 10000.0))
                    wind = float(park_sensors.get("wind_speed", 5.0))

                    park_act = self.unit_actuators["park"]["park"]
                    curr_irrig = park_act.get("irrigation", {}).get("state", "off")
                    target_irrig = "on" if (soil < 35.0 and rain < 0.5 and temp > 2.0) else "off"
                    if target_irrig != curr_irrig:
                        ack = self._send_cmd("park", "park", "irrigation", {"state": target_irrig}, timeout=0.2)
                        if isinstance(ack, dict) and ack.get("status") == "ok":
                            park_act["irrigation"] = {"state": target_irrig}

                    curr_lights = park_act.get("park_lights", {}).get("state", "off")
                    target_lights = "on" if light < 150.0 else "off"
                    if target_lights != curr_lights:
                        ack = self._send_cmd("park", "park", "park_lights", {"state": target_lights}, timeout=0.2)
                        if isinstance(ack, dict) and ack.get("status") == "ok":
                            park_act["park_lights"] = {"state": target_lights}

                    # Fountain pump schedule (08:00 - 22:00) + weather/emergency/blackout cutoff
                    fountain_cfg = self.policies.get("fountain_schedule", {})
                    start_h = _parse_hour(fountain_cfg.get("start_hour", 8), 8)
                    end_h = _parse_hour(fountain_cfg.get("end_hour", 22), 22)
                    rain_cut = float(fountain_cfg.get("rain_cutoff_mm", 10.0))
                    wind_cut = float(fountain_cfg.get("wind_cutoff_kmh", 45.0))
                    frost_cut = float(fountain_cfg.get("frost_cutoff_c", fountain_cfg.get("min_temp_c", 2.0)))

                    in_schedule = True
                    if self.latest_sim_time_str:
                        try:
                            sim_dt = datetime.fromisoformat(self.latest_sim_time_str.replace("Z", "+00:00"))
                            in_schedule = start_h <= sim_dt.hour < end_h
                        except Exception:
                            in_schedule = light >= 500.0
                    else:
                        in_schedule = light >= 500.0

                    eb_a = float(self.unit_sensors.get("A", {}).get("A", {}).get("energy_balance", 0.0))
                    cutoff_cond = (
                        rain > rain_cut
                        or wind >= wind_cut
                        or temp <= frost_cut
                        or self.is_tier1_active("park", "park")
                        or eb_a < -4000.0
                    )
                    if cutoff_cond:
                        stab_s = float(fountain_cfg.get("restart_stabilization_s", 0.0))
                        self.fountain_cutoff_until_ts = now + stab_s
                        target_fountain = "off"
                    elif now < self.fountain_cutoff_until_ts:
                        target_fountain = "off"
                    else:
                        target_fountain = "on" if in_schedule else "off"

                    curr_fountain = park_act.get("fountain_pump", {}).get("state", "off")
                    if target_fountain != curr_fountain:
                        ack = self._send_cmd("park", "park", "fountain_pump", {"state": target_fountain}, timeout=0.2)
                        if isinstance(ack, dict) and ack.get("status") == "ok":
                            park_act["fountain_pump"] = {"state": target_fountain}

                    # Park display priority synchronization
                    target_disp = self._compute_park_display_state()
                    curr_disp = park_act.get("park_display", {})
                    if target_disp != curr_disp:
                        ack = self._send_cmd("park", "park", "park_display", target_disp, timeout=0.2)
                        if isinstance(ack, dict) and ack.get("status") == "ok":
                            park_act["park_display"] = target_disp

            # 2. Building microgrid adaptation (smart_plug load shedding, EV chargers, battery)
            shed_cfg = self.policies.get("load_shedding", {})
            trig_power_w = float(shed_cfg.get("trigger_building_power_w", shed_cfg.get("building_power_threshold_w", 18000.0)))
            rel_power_w = float(shed_cfg.get("release_building_power_w", shed_cfg.get("recovery_threshold_w", 14000.0)))

            for b_id in ("A", "B", "C", "D"):
                if now - self.building_last_plan_ts.get(b_id, 0.0) < self.min_replan_interval_s:
                    continue
                b_sensors = self.unit_sensors.get(b_id, {}).get(b_id, {})
                apt_units = [
                    u_id for u_id in (set(self.unit_sensors.get(b_id, {}).keys()) | set(self.unit_actuators.get(b_id, {}).keys()))
                    if not u_id.endswith("-S") and u_id != b_id and not u_id.startswith("EV-")
                ]
                total_apt_power = sum(
                    float(self.unit_sensors[b_id][u_id].get("power", 0.0))
                    for u_id in apt_units
                )
                if "energy_balance" not in b_sensors and "pv_power" not in b_sensors and total_apt_power <= 0.0:
                    continue
                self.building_last_plan_ts[b_id] = now

                eb = float(b_sensors.get("energy_balance", -total_apt_power))
                b_act = self.unit_actuators[b_id][b_id]

                # Sequence load shedding (smart_plug + EV charger) BEFORE battery mode changes
                # Smart plug load shedding with hysteresis
                need_shed = (total_apt_power >= trig_power_w) or (eb < -6000.0)
                can_release_shed = (total_apt_power < rel_power_w) and (eb > -3500.0)
                for u_id in sorted(apt_units):
                    curr_shed = bool(self.unit_actuators[b_id][u_id].get("smart_plug", {}).get("shed", False))
                    if need_shed and not curr_shed:
                        ack = self._send_cmd(b_id, u_id, "smart_plug", {"shed": True}, timeout=0.2)
                        if isinstance(ack, dict) and ack.get("status") == "ok":
                            self.unit_actuators[b_id][u_id]["smart_plug"] = {"shed": True}
                    elif can_release_shed and curr_shed:
                        ack = self._send_cmd(b_id, u_id, "smart_plug", {"shed": False}, timeout=0.2)
                        if isinstance(ack, dict) and ack.get("status") == "ok":
                            self.unit_actuators[b_id][u_id]["smart_plug"] = {"shed": False}

                # EV charger peak shaving & solar self-consumption (EV-A..EV-D)
                ev_id = f"EV-{b_id}"
                ev_act = self.unit_actuators[b_id][ev_id].get("ev_charger", {"mode": "charge", "max_power_w": 7400})
                curr_ev_mode = ev_act.get("mode", "charge")
                curr_ev_max = int(ev_act.get("max_power_w", 7400))
                if eb < -4000.0 or total_apt_power >= trig_power_w:
                    target_ev = {"mode": "pause", "max_power_w": 0}
                elif eb < -1500.0:
                    target_ev = {"mode": "charge", "max_power_w": 3700}
                else:
                    target_ev = {"mode": "charge", "max_power_w": 7400}

                if target_ev["mode"] != curr_ev_mode or abs(target_ev["max_power_w"] - curr_ev_max) > 500:
                    ack = self._send_cmd(b_id, ev_id, "ev_charger", target_ev, timeout=0.2)
                    if isinstance(ack, dict) and ack.get("status") == "ok":
                        self.unit_actuators[b_id][ev_id]["ev_charger"] = target_ev

                curr_bat = b_act.get("battery", {}).get("mode", "idle")
                if eb > 600.0:
                    target_bat = "charge"
                elif eb < -600.0 or total_apt_power >= trig_power_w:
                    target_bat = "discharge"
                else:
                    target_bat = "idle"

                if target_bat != curr_bat:
                    ack = self._send_cmd(b_id, b_id, "battery", {"mode": target_bat}, timeout=0.2)
                    if isinstance(ack, dict) and ack.get("status") == "ok":
                        b_act["battery"] = {"mode": target_bat}

    # ------------------------------------------------------------------ V22: autonomy and holds

    def _collecting(self, fn, *args):
        """Run fn and return (its result, outcomes of the commands it sent); nests into an outer collection."""
        if self._results_buf is not None:
            start = len(self._results_buf)
            ret = fn(*args)
            return ret, self._results_buf[start:]
        self._results_buf = []
        try:
            ret = fn(*args)
            return ret, self._results_buf
        finally:
            self._results_buf = None

    def _current_faults(self, now: float) -> dict[str, dict[str, dict]]:
        """unit_id -> device -> fault: active faulty actuators plus faults detected in the last 180 s."""
        out: dict[str, dict[str, dict]] = defaultdict(dict)
        for unit_id, devs in self.faulty_actuators.items():
            for dev, expiry in devs.items():
                if now < expiry:
                    info = self.executor.detected_faults.get(unit_id, {}).get(dev, {})
                    out[unit_id][dev] = {"mode": info.get("mode", "no_effect"), "details": info.get("details", ""),
                                         "timestamp": info.get("timestamp", now)}
        for unit_id, devs in self.executor.detected_faults.items():
            for dev, info in devs.items():
                if now - float(info.get("timestamp", 0.0)) <= 180.0 and dev not in out[unit_id]:
                    out[unit_id][dev] = {"mode": info.get("mode", "no_effect"), "details": info.get("details", ""),
                                         "timestamp": info.get("timestamp", now)}
        return out

    def _publish_faults_if_changed(self) -> None:
        """Retained Complex/execution/<area>/<unit>/faults, only when the set of faults (device, mode) changes."""
        if self.mqtt_client is None:
            return
        now = time.time()
        with self._lock:
            current = self._current_faults(now)
            for unit_id in set(current) | set(self._published_faults):
                faults = current.get(unit_id, {})
                signature = {d: f["mode"] for d, f in faults.items()}
                if signature == self._published_faults.get(unit_id, {}):
                    continue
                self._published_faults[unit_id] = signature
                try:
                    self.mqtt_client.publish(f"Complex/execution/{_area_of(unit_id)}/{unit_id}/faults",
                                             json.dumps({"faults": faults, "timestamp": now}), qos=1, retain=True)
                except Exception as exc:
                    logger.debug(f"Failed to publish faults of {unit_id}: {exc}")

    def _record_risk_paused(self, area: str, unit_id: str, risk_name: str, severity: int,
                            details: dict | None) -> dict:
        """Autonomy OFF: keep the knowledge of hazards, act on none; queue restores of cleared ones."""
        if severity > 0:
            self.active_hazards[area][unit_id][risk_name] = severity
            self.active_hazard_details[area][unit_id][risk_name] = details or {}
        elif risk_name in self.active_hazards[area][unit_id]:
            del self.active_hazards[area][unit_id][risk_name]
            self.active_hazard_details[area][unit_id].pop(risk_name, None)
            self.last_tier1_dispatch.pop((area, unit_id, risk_name), None)
            self.pending_restores.append((area, unit_id, risk_name))
        return {"tier": 1, "mode": "paused", "area": area, "unit_id": unit_id, "hazard": risk_name}

    def _held_devices(self, unit_id: str, cur_act: dict) -> dict[str, dict]:
        prefix = f"{unit_id}."
        return {
            did[len(prefix):]: copy.deepcopy(cur_act.get(did[len(prefix):], DEFAULT_ACTUATORS.get(did[len(prefix):], {})))
            for did in self.holds if did.startswith(prefix)
        }

    def _release_overridden_holds(self) -> None:
        """Once every emergency in the complex has cleared, overridden holds are dropped (spec §5.2)."""
        if any(sev > 0 for a in self.active_hazards.values() for r in a.values() for sev in r.values()):
            return
        overridden = [d for d, h in self.holds.items() if h["overridden"]]
        for d in overridden:
            del self.holds[d]
        if overridden:
            self.publish_autonomy()

    def publish_autonomy(self) -> None:
        if self.mqtt_client is None:
            return
        payload = {
            "enabled": self.autonomy_enabled,
            "holds": [{"device_id": d, "since_ts": h["since_ts"], "overridden": h["overridden"]}
                      for d, h in sorted(self.holds.items())],
            "timestamp": time.time(),
        }
        try:
            self.mqtt_client.publish("Complex/autonomy", json.dumps(payload), qos=1, retain=True)
        except Exception as exc:
            logger.debug(f"Failed to publish autonomy state: {exc}")
        self._record_planner_status()

    def _publish_control_result(self, payload: dict, topic: str, reason: str | None = None) -> None:
        if self.mqtt_client is None or not isinstance(payload.get("request_id"), str):
            return
        msg = {"request_id": payload["request_id"], "topic": topic,
               "status": "rejected" if reason else "ok", "timestamp": time.time()}
        if reason:
            msg["reason"] = reason
        try:
            self.mqtt_client.publish("Complex/control/result", json.dumps(msg), qos=1, retain=False)
        except Exception as exc:
            logger.debug(f"Failed to publish control result: {exc}")

    def set_hold(self, device_id: str, hold: bool) -> None:
        with self._lock:
            if hold:
                self.holds.setdefault(device_id, {"since_ts": time.time(), "overridden": False})
            else:
                self.holds.pop(device_id, None)
            self.publish_autonomy()

    def release_all_holds(self) -> None:
        with self._lock:
            self.holds.clear()
            self.publish_autonomy()

    def set_autonomy(self, enabled: bool) -> None:
        """Pause or resume the manager. On resume: queued restores, then still-active hazards, then Tier 2."""
        with self._lock:
            was = self.autonomy_enabled
            self.autonomy_enabled = enabled
            if enabled and not was:
                now = time.time()
                pending, self.pending_restores = self.pending_restores, []
                for area, unit_id, risk_name in pending:
                    cmds, results = self._collecting(self._restore_after_tier1, area, unit_id, risk_name)
                    self._publish_plan(area, unit_id, {
                        "tier": 1, "mode": "safety_restored", "area": area, "unit_id": unit_id,
                        "cleared_hazard": risk_name, "commands_sent": cmds, "command_results": results,
                        "timestamp": now,
                    })
                self.last_tier1_dispatch.clear()
                for area, units in list(self.active_hazards.items()):
                    for unit_id, risks in list(units.items()):
                        for risk_name, sev in list(risks.items()):
                            if sev <= 0:
                                continue
                            details = self.active_hazard_details[area][unit_id].get(risk_name, {})
                            self.last_tier1_dispatch[(area, unit_id, risk_name)] = now
                            cmds, results = self._collecting(
                                self._execute_tier1_mitigation, area, unit_id, risk_name, sev, details)
                            self._publish_plan(area, unit_id, {
                                "tier": 1, "mode": "safety_shield", "area": area, "unit_id": unit_id,
                                "hazard": risk_name, "severity": sev, "details": details,
                                "commands_sent": cmds, "command_results": results, "timestamp": now,
                            })
                self.last_plan_time.clear()
                self.park_last_plan_ts = 0.0
                self.building_last_plan_ts.clear()
            self.publish_autonomy()
        if enabled and not was:
            self.run_periodic_cycle()

    def run_periodic_cycle(self) -> list[dict]:
        """Run periodic InfluxDB model retraining and Tier 2 planning across all known units."""
        now = time.time()
        if (self.influx_client is not None
                and (now - self.transition_model.last_influx_train_ts) >= self.retrain_interval_s):
            self.transition_model.fit_from_influxdb(
                self.influx_client,
                bucket=self.influx_bucket,
                org=self.influx_org,
                window=self.influx_window,
                clock_speed=self.clock_speed,
            )

        if not self.autonomy_enabled:
            self._publish_faults_if_changed()
            self._record_planner_status()
            return []
        plans = []
        with self._lock:
            areas_units = [
                (area, list(units.keys()))
                for area, units in self.unit_sensors.items()
                if area not in ("park", "complex")
            ]

        for area, unit_ids in areas_units:
            for unit_id in unit_ids:
                if unit_id.endswith("-S") or unit_id == area:
                    continue
                res = self.plan_for_apartment(area, unit_id)
                if res is not None:
                    plans.append(res)

        self.plan_park_and_microgrid()
        self._publish_faults_if_changed()
        self._record_planner_status()
        return plans

    # ------------------------------------------------------------------ MQTT routing

    def on_mqtt_message(self, topic: str, payload: dict) -> None:
        if topic == "Complex/control/autonomy":
            enabled = payload.get("enabled")
            if isinstance(enabled, bool):
                self.set_autonomy(enabled)
                self._publish_control_result(payload, topic)
            else:
                self._publish_control_result(payload, topic, "enabled deve essere true/false")
            return
        if topic == "Complex/control/hold":
            if payload.get("release_all") is True:
                self.release_all_holds()
                self._publish_control_result(payload, topic)
                return
            did, hold = payload.get("device_id"), payload.get("hold")
            if not (isinstance(did, str) and _DEVICE_ID.match(did) and isinstance(hold, bool)):
                self._publish_control_result(payload, topic, "atteso device_id 'unità.dispositivo' e hold true/false")
                return
            self.set_hold(did, hold)
            self._publish_control_result(payload, topic)
            return
        if topic == "Complex/control/result":
            return

        if topic == "Complex/clock":
            speed = payload.get("speed")
            if isinstance(speed, (int, float)) and speed > 0:
                self.clock_speed = float(speed)
            return

        if topic == "Complex/model":
            self.model_topology = payload
            return

        if topic.startswith("Complex/monitored/"):
            self.process_monitored_message(topic, payload)
            return

        if topic.startswith("Complex/health/"):
            parts = topic.split("/")
            if len(parts) >= 5:
                area, unit_id, typ = parts[2], parts[3], parts[4]
                with self._lock:
                    self.unit_health[area][unit_id][typ] = payload.get("status", "ok")
            return

        if topic.startswith("Complex/analysis/"):
            parts = topic.split("/")
            # Complex/analysis/{area}/{unit_id}/risk/{risk_name}
            if len(parts) >= 6 and parts[4] == "risk":
                msg_ts = payload.get("timestamp")
                if isinstance(msg_ts, (int, float)) and (time.time() - float(msg_ts)) > 120.0:
                    logger.info(f"Ignoring stale retained risk message on {topic} from {int(time.time() - float(msg_ts))}s ago")
                    return
                area, unit_id, risk_name = parts[2], parts[3], parts[5]
                severity = int(payload.get("severity", 0))
                details = payload.get("details", {})
                self.handle_risk_event(area, unit_id, risk_name, severity, details)
            # Complex/analysis/{area}/{unit_id}/comfort
            elif len(parts) >= 5 and parts[4] == "comfort":
                area, unit_id = parts[2], parts[3]
                sensors_snap = payload.get("sensors")
                if isinstance(sensors_snap, dict):
                    with self._lock:
                        for k, v in sensors_snap.items():
                            if isinstance(v, (int, float)):
                                self.unit_sensors[area][unit_id][k] = float(v)
                self.plan_for_apartment(area, unit_id)


def _init_influx_client():
    influx_url = os.getenv("INFLUXDB_URL", "http://influxdb:8086")
    influx_token = os.getenv("INFLUXDB_TOKEN", "admin_token")
    influx_org = os.getenv("INFLUXDB_ORG", "iot_org")
    try:
        from influxdb_client import InfluxDBClient
        client = InfluxDBClient(url=influx_url, token=influx_token, org=influx_org)
        logger.info(f"Planner initialized InfluxDB client for {influx_url}")
        return client
    except Exception as exc:
        logger.warning(f"Planner could not initialize InfluxDB client: {exc}")
        return None


def main():
    mqtt_broker = os.getenv("MQTT_BROKER", "mosquitto")
    mqtt_port = int(os.getenv("MQTT_PORT", 1883))
    mqtt_user = os.getenv("MQTT_USERNAME")
    mqtt_password = os.getenv("MQTT_PASSWORD")

    adapter = MqttAdapter(broker=mqtt_broker, port=mqtt_port, username=mqtt_user, password=mqtt_password)
    influx_client = _init_influx_client()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="iot_planner")

    planner = TwoTierPlanner(
        adapter=adapter,
        mqtt_client=client,
        influx_client=influx_client,
    )

    # Attempt initial historical training from InfluxDB on startup
    if influx_client is not None:
        planner.transition_model.fit_from_influxdb(
            influx_client,
            bucket=planner.influx_bucket,
            org=planner.influx_org,
            window=planner.influx_window,
        )

    def on_connect(c, userdata, flags, reason_code, properties):
        logger.info("Planner connected, subscribing to Complex/analysis/#, Complex/monitored/#, Complex/health/#, Complex/clock, Complex/model")
        c.subscribe("Complex/analysis/#", qos=1)
        c.subscribe("Complex/monitored/#", qos=0)
        c.subscribe("Complex/health/#", qos=1)
        c.subscribe("Complex/clock", qos=1)
        c.subscribe("Complex/model", qos=1)
        c.subscribe("Complex/control/autonomy", qos=1)
        c.subscribe("Complex/control/hold", qos=1)
        planner.publish_autonomy()

    def on_message(c, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode())
            if isinstance(payload, dict):
                planner.on_mqtt_message(msg.topic, payload)
        except Exception as exc:
            logger.error(f"Planner error processing message on {msg.topic}: {exc}")

    if mqtt_user and mqtt_password:
        client.username_pw_set(mqtt_user, mqtt_password)

    client.on_connect = on_connect
    client.on_message = on_message

    while True:
        try:
            client.connect(mqtt_broker, mqtt_port, 60)
            break
        except Exception as exc:
            logger.warning(f"Planner connection failed: {exc}. Retrying in 5s...")
            time.sleep(5)

    client.loop_start()
    try:
        while True:
            time.sleep(5)
            planner.run_periodic_cycle()
    except KeyboardInterrupt:
        logger.info("Shutting down planner...")
    finally:
        if planner._influx_write_api is not None:
            try:
                planner._influx_write_api.close()
            except Exception:
                pass
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
