# Walkthrough: Actuators, Concrete Planning & MAPE-K Executor

This document summarizes the implementation and verification of the full actuator suite specified in [`attuatori.md`](file:///home/vainn/Progetti/AS_SBEM/attuatori.md), the concrete multi-effector adaptation plans in the Two-Tier Planner, and the dedicated **Executor** middleware completing the MAPE-K loop.

---

## 1. Summary of Changes Made

### A. Configuration & Device Catalog
* **[`config/complex.json`](file:///home/vainn/Progetti/AS_SBEM/config/complex.json)**:
  * Added indoor particulate sensors (`pm2_5`, `pm10`) to `apartment_template` (total simulated sensors expanded from 414 to **478**).
  * Added 7 new actuator device types (`sprinkler`, `entrance_lock`, `water_valve`, `boiler`, `smart_plug`, `fountain_pump`, `park_display`) and extended `hvac` with `mode` (`dry`, `fan`), `target_rh` (`40–65%`), `filter_level` (`0–3`), `boost` (`true/false`), and `boost_duration_s` (`1–1800s`). Total simulated actuators expanded from 283 to **417**.
* **[`config/policies.json`](file:///home/vainn/Progetti/AS_SBEM/config/policies.json)**:
  * Added thresholds, persistence intervals, hysteresis, and schedules for `water_leak`, `hvac_dry`, `hvac_filter`, `hvac_boost`, `load_shedding`, and `fountain_schedule`.

---

### B. Physical Simulation of Actuators (`simulator/`)
* **[`simulator/devices.py`](file:///home/vainn/Progetti/AS_SBEM/simulator/devices.py)**:
  * Extended [`validate_command`](file:///home/vainn/Progetti/AS_SBEM/simulator/devices.py#L56-L108) and [`ActuatorDevice`](file:///home/vainn/Progetti/AS_SBEM/simulator/devices.py#L111-L216) to validate partial HVAC commands against current state, reject incoherent combinations (`mode: "off"` with `boost: true` or `filter_level > 0`), and manage simulated-time `boost` countdown timers (`boost_remaining_s`) that automatically restore pre-boost ventilation levels upon expiry unless overridden by a higher-priority safety command.
* **[`simulator/physics.py`](file:///home/vainn/Progetti/AS_SBEM/simulator/physics.py)**:
  * **`sprinkler`**: When effectively active (`state == "on"`), sets `extinguishing = True` in [`step_apartment_hazards`](file:///home/vainn/Progetti/AS_SBEM/simulator/physics.py#L225-L273), driving exponential fire decay ($\tau_{\text{extinguish}}$) so fires are extinguished autonomously even while the scenario remains active.
  * **`boiler`**: Shared [`boiler_active`](file:///home/vainn/Progetti/AS_SBEM/simulator/physics.py#L85-L104) logic requiring `mode in ("on", "eco")`, `gas_valve == "open"`, power availability, and active thermal/hot-water demand; shutting off the boiler halts room heating and boiler-originated CO generation.
  * **`water_valve`**: Closing the domestic valve cuts shower moisture and hot-water demand without interrupting the independent fire sprinkler line.
  * **HVAC `dry` & `filter_level`**: Added finite dehumidification in `dry` mode and indoor $\text{PM}_{2.5}/\text{PM}_{10}$ mass balance with active filtration ($-k_{\text{filter}} \cdot C_{\text{in}}$) in [`step_apartment_air`](file:///home/vainn/Progetti/AS_SBEM/simulator/physics.py#L129-L202).
* **[`simulator/energy.py`](file:///home/vainn/Progetti/AS_SBEM/simulator/energy.py)** & **[`simulator/scenarios.py`](file:///home/vainn/Progetti/AS_SBEM/simulator/scenarios.py)**:
  * Added the `water_leak` scenario (15 total scenarios) and separated domestic vs. fire-line water flows.
  * Implemented `smart_plug` load shedding (`shed: true` interrupts non-essential `cooking_w` / `appliances_max` electrical loads).
  * Connected `park_display` to building `A` battery backup during blackouts and stopped `fountain_pump` jets/draw when unpowered.

---

### C. Analyzer & Two-Tier Concrete Planner (`analyzer/`, `planner/`)
* **[`analyzer/rules.py`](file:///home/vainn/Progetti/AS_SBEM/analyzer/rules.py)** & **[`analyzer/engine.py`](file:///home/vainn/Progetti/AS_SBEM/analyzer/engine.py)**:
  * Added `water_leak` risk evaluation distinguishing normal occupied hot-water showers from unoccupied leaks, cold pipe leaks, and burst flows.
  * Integrated indoor $\text{PM}_{2.5}/\text{PM}_{10}$ into IAQ comfort calculation and ensured cleared building risks publish `active_risks: []`.
* **[`planner/predictor.py`](file:///home/vainn/Progetti/AS_SBEM/planner/predictor.py)** & **[`planner/plan.py`](file:///home/vainn/Progetti/AS_SBEM/planner/plan.py)**:
  * **Tier 1 Concrete Emergency Plans**:
    * `fire`: Activates `sprinkler: on`, `gas_valve: closed`, `boiler: off`, `hvac: off`, `window: closed`, `ventilation: 0`, unlocks building `entrance_lock: unlocked`, opens `smoke_vent`, recalls `elevator`, activates sirens/signs, and sets `park_display` alert. Automatically turns off `sprinkler` after fire decay + hold time.
    * `water_leak`: Closes `water_valve: closed`, alerts `resident_display`, and verifies post-closure `water_flow` drop.
    * `gas_co_leak`: Closes `gas_valve`, sets `boiler: off` and `hvac: off`, opens `window`, sets `ventilation: 3`, and activates alarm.
    * `earthquake`: Unlocks building `entrance_lock`, shuts apartment `gas_valve`, `boiler`, and `water_valve`, turns off `fountain_pump`, recalls elevators, and updates `park_display`.
  * **Tier 2 Environmental & Microgrid Plans**:
    * Added candidate plans for `dehumidify_dry`, `air_filtration`, `indoor_air_filtration_cool`, and `co2_boost_ventilation`.
    * Added coordinated `smart_plug` load shedding (`shed: true` on persistent building power peaks / blackouts with hysteresis restoration), `fountain_pump` weather/schedule control, and priority-ordered `park_display` messaging.

---

### D. Dedicated MAPE-K Executor Middleware (`planner/executor/`)
* **[`planner/executor/executor.py`](file:///home/vainn/Progetti/AS_SBEM/planner/executor/executor.py)** & **[`planner/executor/mqtt_adapter.py`](file:///home/vainn/Progetti/AS_SBEM/planner/executor/mqtt_adapter.py)**:
  * Translates high-level intervention plans (`interventions`, `actions`, `commands`) into validated device commands.
  * Sequences commands by safety and physical dependency priority (`DEPENDENCY_PRIORITY`: e.g. `sprinkler` $\to$ `gas_valve` $\to$ `water_valve` $\to$ `boiler` $\to$ `hvac_off` $\to$ `window`/`ventilation` $\to$ `entrance_lock`).
  * Dispatches via `MqttAdapter`, tracks round-trip latency and ACKs, verifies physical effects (`verify_physical_effect`), detects `no_ack` and `no_effect` faults, and publishes execution telemetry to `Complex/execution/<area>/<unit_id>` and `Complex/execution/status`.

---

## 2. Verification & Validation Results

| Test Suite | Command | Result |
| :--- | :--- | :--- |
| **Actuators & Executor MAPE-K Suite** | `python3 tests/test_actuators_mapek.py` | **8 / 8 PASSED** |
| **Planner & Learning MAPE-K Suite** | `python3 tests/test_planner_mapek.py` | **19 / 19 PASSED** |
| **Simulator & Dev Unit Suites (13 files)** | `simulator/tests/test_*.py` + `tests/test_dev.py` | **163 / 163 PASSED** |
| **Live Docker E2E Simulator Suite** | `python3 scripts/e2e_simulator.py` | **8 / 8 PASSED** |
| **Live Multi-Container MAPE-K Loop** | Live MQTT verification across `iot_simulator`, `iot_monitor`, `iot_analyzer`, `iot_planner` | **417 actuators online, Fire & Water Leak E2E verified** |
