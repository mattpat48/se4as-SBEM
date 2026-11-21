# Attuatori nella vista e pannello di regia (V22) — piano di implementazione

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rendere visibili e animati nella vista 3D tutti gli attuatori del commit 7011681 e aggiungere un pannello di regia (scenari, attuatori, orologio/autonomia, cronologia MAPE-K) con pausa del Planner e blocchi manuali per attuatore.

**Architecture:** Il backend aggiunge pochi contratti MQTT (pausa/blocchi nel Planner, esiti reali, campi extra di stato, catalogo scenari, risposte ai controlli). La vista li legge con parser puri in `domain/`, store zustand dedicati e componenti R3F che seguono lo schema di `scene/Devices.tsx`.

**Tech Stack:** Python 3.11 + paho-mqtt + pytest (servizi); React 18 + React Three Fiber + drei + zustand + mqtt.js + vitest (vista).

**Spec:** `docs/superpowers/specs/2026-11-20-attuatori-vista-regia-design.md`

## Global Constraints

- Nessun commit: l'utente committa da sé (memoria di progetto). I passi "commit" sono sostituiti dalla verifica dei test.
- Test Python: `scratchpad/pyt.sh` = `uv run --no-project --python 3.11 --with pytest --with paho-mqtt --with numpy --with influxdb-client --with python-dotenv python -m pytest`; `simulator/tests` e `tests` si lanciano **separati** (collisione del modulo `main`). Base: 147 + 43 verdi.
- Test vista: `cd view && npx vitest run` (base 198 verdi) e `npx tsc --noEmit -p .`.
- Testi dell'interfaccia in italiano, come il resto della vista.
- `clock.max_speed` = 600; preset velocità ×1 ×10 ×60 ×300 ×600; avviso sopra ×60: "Il Planner reagisce in tempo reale: per le emergenze usa ×1–×10".
- Tier 1 scavalca i blocchi; autonomia OFF ferma Tier 1 e Tier 2.
- La vista disegna lo stato dichiarato; "sta funzionando" da `power_w` o dai campi extra (`flow_l_min`, `shed_w`, `burner`, `powered`).

## Review Focus

1. Planner riavviato o vista ricaricata: lo stato di autonomia e blocchi mostrato deve venire dal topic retained `Complex/autonomy`, non da quello che la vista ricorda → test parser + store in Task 5.
2. Blocco su un dispositivo di un'unità senza piano Tier 2 (parco, edificio, vano scala): i comandi Tier 2 di parco/microrete devono saltarlo → test in Task 2 (`fountain_pump` bloccato).
3. Due emergenze in palazzi diversi: i blocchi scavalcati restano finché **tutte** le emergenze del complesso sono rientrate → test in Task 2.
4. Comando non valido inviato dalla regia (HVAC `off` + `boost`): errore prima dell'invio, nessun blocco messo → test in Task 9.
5. Messaggi di rischio identici ripetuti dall'Analyzer: la cronologia non si riempie di doppioni → test in Task 5.

---

### Task 1: Simulatore — velocità, campi extra, catalogo scenari, risposte ai controlli

**Files:**
- Modify: `config/complex.json` (`clock.max_speed` 600)
- Modify: `simulator/simulation.py` (`actuator_states`, `handle_scenario_control`, `handle_clock_control`)
- Modify: `simulator/scenarios.py` (`catalog()`; `to_message` include `catalog`)
- Modify: `simulator/mqtt_io.py` (`_dispatch`: `request_id`, `Complex/control/result`, ignora `control/autonomy|hold|result`)
- Test: `simulator/tests/test_simulation.py`, `simulator/tests/test_scenarios.py`, `simulator/tests/test_mqtt_io.py`

**Interfaces:**
- Produces: stato `sprinkler` con `flow_l_min: float`; `smart_plug` con `shed_w: float`; `boiler` con `burner: "on"|"off"`; `fountain_pump`/`park_display` con `powered: bool`. `Complex/scenarios` = `{"active": [...], "catalog": [{"scenario", "target_kind", "params": {k: default|null}, "required": [k]}]}`. `Complex/control/result` = `{"request_id", "topic", "status": "ok"|"rejected", "reason"?, "timestamp"}` (solo se il payload aveva `request_id`).

- [ ] **Step 1: Test che falliscono**: `test_state_extras_sprinkler_boiler_plug_park` (avvia `fire` su un appartamento, comanda sprinkler on → `flow_l_min > 0`; boiler con richiesta di calore → `burner == "on"`, gas chiuso → `"off"`; `shed: true` con `appliances_max` → `shed_w > 0`; blackout completo → fontana `powered False`); `test_catalog_lists_all_scenarios` (15 voci, `sensor_fault` ha `required == ["mode"]`, `fire.target_kind == "apartment"`); `test_control_result_published` (payload con `request_id` valido → `status ok`; scenario sconosciuto → `rejected` con reason); `test_ignores_planner_control_topics` (nessun warning per `Complex/control/hold`); `test_clock_accepts_600`.
- [ ] **Step 2:** eseguire `pyt.sh -q simulator/tests` → FAIL sui nuovi test.
- [ ] **Step 3:** implementare. I campi extra vanno anche nella chiave di cambiamento di `actuator_states` (come `car_connected`). Portata sprinkler e watt staccati: leggerli dove `energy.py`/`simulation.py` già li calcolano per il tick corrente (salvarli in dizionari per unità come `_boiler_burning`).
- [ ] **Step 4:** `pyt.sh -q simulator/tests` → tutti verdi; `pyt.sh -q tests` → ancora 43 verdi.

### Task 2: Planner — autonomia e blocchi

**Files:**
- Modify: `planner/plan.py`
- Test: `tests/test_autonomy_holds.py` (nuovo, stesso stile e mock di `tests/test_planner_mapek.py`)

**Interfaces:**
- Produces: `TwoTierPlanner.autonomy_enabled: bool`; `TwoTierPlanner.holds: dict[str, dict]` (`device_id` → `{"since_ts": float, "overridden": bool}`); `set_autonomy(enabled: bool) -> None`; `set_hold(device_id: str, hold: bool) -> None`; `release_all_holds() -> None`; `publish_autonomy() -> None` (retained `Complex/autonomy`); `on_mqtt_message` gestisce `Complex/control/autonomy` e `Complex/control/hold` e risponde su `Complex/control/result` (`topic` = topic ricevuto). `_send_cmd(..., safety: bool = False)` restituisce `{"status": "skipped", "reason": ...}` senza toccare l'adapter quando l'autonomia è OFF, o quando il dispositivo è bloccato e `safety` è False.

- [ ] **Step 1: Test che falliscono:**
  - `test_autonomy_off_sends_nothing`: OFF, rischio `fire` → `adapter.commands == []`; `plan_for_apartment(force=True)` → nessun comando.
  - `test_resume_replays_restores_then_active_hazards`: fire ON (comandi inviati), OFF, fire severità 0, nuovo `gas_co_leak` su altra unità; ON → l'adapter riceve prima i ripristini di fire (`sprinkler off`, `entrance_lock locked`) poi la mitigazione `gas_co_leak` (`gas_valve closed`).
  - `test_hold_fixes_device_in_tier2`: `A-1-2.window` bloccata aperta (stato `open`), sensori freddi → nessun comando `window`; il dict passato a `select_best_plan` come `faulty_actuators` contiene `window`; `plan_record["held_actuators"] == ["window"]`.
  - `test_hold_skipped_in_park_tier2`: `park.fountain_pump` bloccata → `plan_park_and_microgrid` non le manda comandi.
  - `test_tier1_overrides_hold_and_releases_when_complex_clear`: blocco su `A-1-2.sprinkler`; fire su A-1-2 e su B-2-1 → sprinkler on inviato, `holds[...]["overridden"] is True`; rientra solo A-1-2 → blocco ancora presente; rientra B-2-1 → blocco rimosso.
  - `test_fault_detection_still_runs_on_held_device`: blocco su `hvac`, stato dichiarato `cool` con `power_w` 0 → `_check_actuator_power_fault` lo segnala.
  - `test_autonomy_state_published_retained`: dopo `set_hold` il mock ha `("Complex/autonomy", {...enabled, holds...}, True)`.
- [ ] **Step 2:** `pyt.sh -q tests/test_autonomy_holds.py` → FAIL.
- [ ] **Step 3:** implementare:
  - `handle_risk_event`: con OFF registra/cancella il rischio come oggi, ma non chiama `_execute_tier1_mitigation`; il rientro mette `(area, unit_id, risk_name)` in `self.pending_restores` invece di chiamare `_restore_after_tier1`; nessun `_publish_plan`.
  - `set_autonomy(True)` da OFF: esegue `pending_restores` in ordine, svuota `last_tier1_dispatch`, richiama `_execute_tier1_mitigation` per ogni rischio in `active_hazards` (severità > 0, con i dettagli salvati) pubblicando il piano come in `handle_risk_event`, poi `run_periodic_cycle()` con `force` sugli appartamenti (azzerare `last_plan_time`).
  - Comandi di `_execute_tier1_mitigation` e `_restore_after_tier1` passano `safety=True`; se il dispositivo è bloccato il comando parte e il blocco diventa `overridden`.
  - Alla fine di `_restore_after_tier1`: se nessun rischio è attivo in tutto `active_hazards`, togliere i blocchi `overridden`.
  - `plan_for_apartment`: `held_map = {dev: cur_act[dev] for dev bloccati dell'unità}`; passare `{**faulty_map, **held_map}` a `select_best_plan` e saltarli in invio (come i guasti); campo `held_actuators` nel piano.
  - `run_periodic_cycle` e `plan_for_apartment`: uscire subito con OFF.
  - `main`: iscrizione a `Complex/control/autonomy` e `Complex/control/hold`; `publish_autonomy()` in `on_connect`.
- [ ] **Step 4:** `pyt.sh -q tests` → tutti verdi (43 + nuovi).

### Task 3: Planner — esiti reali e guasti pubblicati

**Files:**
- Modify: `planner/plan.py` (`_send_cmd`, `_publish_plan`, cicli che inviano, nuovo `_publish_faults_if_changed`)
- Test: `tests/test_autonomy_holds.py` (stesso file, sezione esiti)

**Interfaces:**
- Produces: `TwoTierPlanner._ack_result(ack) -> str` (`"ok"|"rejected"|"no_ack"|"skipped"`); ogni piano può portare `command_results: list[{"unit_id", "device", "command", "result"}]`; `Complex/execution/<area>/<unità>` = report con `commands_sent` = quella lista, `commands_ok`, `status` `"ok"|"partial"|"failed"`; `Complex/execution/<area>/<unità>/faults` retained `{"faults": {device: {"mode", "details", "timestamp"}}, "timestamp"}` pubblicato solo quando cambia.

- [ ] **Step 1: Test che falliscono:** `test_execution_report_has_real_results` (adapter con `fail_devices={"A-2-1.sprinkler"}`, fire → report con un `no_ack`, `status == "partial"`, formato lista); `test_tier2_report_same_format`; `test_faults_topic_on_change` (no_ack → topic `.../faults` con `sprinkler`; seconda chiamata senza cambi → nessuna nuova pubblicazione).
- [ ] **Step 2:** FAIL.
- [ ] **Step 3:** implementare; `commands_sent` del piano (`Complex/plan`) resta com'è per compatibilità con i test esistenti; l'area di un'unità per il topic dei guasti si ricava come nel resto del Planner (prima lettera per `A-…`, `EV-A` → `A`, `park`). Chiamare `_publish_faults_if_changed()` alla fine di `run_periodic_cycle` e dopo i piani Tier 1.
- [ ] **Step 4:** `pyt.sh -q tests` verdi; `grep -rn "Complex/execution" nodered grafana` per eventuali letture da adattare.

### Task 4: ACL del broker

**Files:** Modify: `mosquitto/config/aclfile`; Test: `scripts/e2e_view.py` se legge l'ACL (altrimenti verifica in Task 10).

- [ ] Aggiungere per `view`: read `Complex/analysis/#`, `Complex/plan/#`, `Complex/execution/#`, `Complex/autonomy`, `Complex/control/result`; write `Complex/control/scenario`, `Complex/control/autonomy`, `Complex/control/hold`.

### Task 5: Vista — contratto, store e cronologia

**Files:**
- Modify: `view/src/domain/topics.ts` (nuovi layer e `SUBSCRIPTIONS`), `view/src/domain/messages.ts`, `view/src/mqtt/dispatch.ts`, `view/src/store/live.ts` (catalogo scenari)
- Create: `view/src/domain/control.ts`, `view/src/domain/timeline.ts`, `view/src/store/autonomy.ts`, `view/src/store/timeline.ts`
- Modify: `view/src/test/fixtures/model.json` (rigenerato da `Complex/model` del simulatore attuale)
- Test: `topics.test.ts`, `messages.test.ts`, `control.test.ts`, `timeline.test.ts`, `stores.test.ts`

**Interfaces:**
- `parseTopic` aggiunge `{layer: 'risk', area, unitId, risk}`, `{layer: 'plan', area, unitId}`, `{layer: 'execution', area, unitId}`, `{layer: 'faults', area, unitId}`, `{layer: 'autonomy'}`, `{layer: 'controlResult'}`.
- `messages.ts`: `ScenarioCatalogEntry {scenario: string; target_kind: 'apartment'|'complex'|'complex_or_building'|'sensor'|'actuator'; params: Record<string, number|string|null>; required: string[]}`, `ScenariosMsg.catalog: ScenarioCatalogEntry[]` (vuoto se assente); `AutonomyMsg {enabled: boolean; holds: {device_id: string; since_ts: number; overridden: boolean}[]; timestamp: number}`; `RiskMsg {area; unit_id; risk; severity; timestamp}`; `PlanMsg {tier: 1|2; mode: string; unit_id: string; timestamp: number; hazard?; cleared_hazard?; selected_plan?}`; `ExecutionMsg {plan_id; tier; unit_id; status; commands_sent: {unit_id; device; command; result}[]; timestamp}`; `FaultsMsg {faults: Record<string, {mode: string; details?: string; timestamp: number}>; timestamp}`; `ControlResultMsg {request_id; topic; status: 'ok'|'rejected'; reason?; timestamp}`; un `parseX(x: unknown): X | null` per ognuno.
- `control.ts`: `newRequestId(): string`; `scenarioStartMessage(entry, target, params) -> {request_id, action:'start', scenario, target, params}` (lancia `Error` con testo italiano se manca un parametro obbligatorio o il bersaglio); `scenarioStopMessage(id)`; `autonomyMessage(enabled)`; `holdMessage(deviceId, hold)`; `releaseAllMessage()`; costanti `SCENARIO_CONTROL_TOPIC`, `AUTONOMY_CONTROL_TOPIC`, `HOLD_CONTROL_TOPIC`; `SPEED_PRESETS = [1, 10, 60, 300, 600]`.
- `timeline.ts`: `TimelineEntry {id: string; at: number; simTime?: string; unitId: string; kind: 'risk'|'risk_cleared'|'plan'|'command'|'fault'|'fault_cleared'|'autonomy'|'hold'|'no_action'; text: string; ok?: boolean}`; `reduceTimeline(entries: TimelineEntry[], event: TimelineEvent, max = 200): TimelineEntry[]` (più recenti in testa; ignora un rischio con la stessa severità dell'ultimo visto per `unit+risk`; ignora un piano Tier 2 senza comandi; da un `ExecutionMsg` crea una voce `command` per comando con `ok = result === 'ok'`; aggiunge `no_action` se arriva un rischio > 0 con autonomia OFF).
- `store/autonomy.ts`: `useAutonomyStore {enabled: boolean | null; holds: Map<string, {overridden: boolean; sinceTs: number}>; pending: Map<string, {topic; label}>; onAutonomy(m); onResult(m); send(topic, msg, label): string | null}`.
- `store/timeline.ts`: `useTimelineStore {entries; push(event)}`.

- [ ] **Step 1:** test che falliscono per ogni parser (messaggi validi e invalidi, tra cui `catalog` assente), per `parseTopic` dei nuovi topic, per i builder di `control.ts` (`sensor_fault` senza `mode` → errore "parametro obbligatorio: mode"), per `reduceTimeline` (dedup severità, limite 200, voce `no_action`, voci `command` con `ok`) e per lo store autonomia ricostruito da un `Complex/autonomy` retained.
- [ ] **Step 2:** `npx vitest run` → FAIL sui nuovi test.
- [ ] **Step 3:** implementare; `dispatch.ts` instrada i nuovi layer verso gli store (rischi, piani, esecuzioni, guasti e autonomia → `useTimelineStore.push`, autonomia anche → `useAutonomyStore.onAutonomy`; `controlResult` → `onResult`).
- [ ] **Step 4:** `npx vitest run` e `npx tsc --noEmit -p .` verdi.

### Task 6: Vista — resa pura e posizioni dei nuovi attuatori

**Files:**
- Modify: `view/src/domain/actuatorVisual.ts`, `view/src/domain/placement.ts`, `view/src/domain/deviceAppearance.ts`, `view/src/domain/layout.ts` (totem del parco in `parkFixtures`)
- Test: `actuatorVisual.test.ts`, `layout.test.ts` (o `placement.test.ts`), `furniture.test.ts`

**Interfaces:**
- `sprinklerVisual(s, extra): {spraying: boolean; faultLed: boolean}` (spraying = `state==='on' && flow_l_min>0`; faultLed = `on` e flusso 0)
- `entranceLockVisual(s): {led: 'red'|'green'; holdOpen: boolean}`
- `waterValveVisual(s): {open: boolean; flowing: boolean}` (flowing da `downstream_l_min>0` se presente)
- `boilerVisual(s, powerW): {led: 'off'|'eco'|'on'; flame: boolean}` (flame da `burner==='on'`, altrimenti `powerW>0`)
- `smartPlugVisual(s): {shed: boolean; shedW: number}`
- `fountainVisual(s): boolean` (`state==='on' && powered!==false`)
- `parkDisplayVisual(s): {visible; color; message}` (come `displayVisual`, spento se `powered===false`)
- `hvacVisual(s): {flow: 'heat'|'cool'|'dry'|'fan'|null; filterBars: 0|1|2|3; boost: boolean; boostRemainingS: number}` (sostituisce l'uso di `hvacFlow` nei componenti; `hvacFlow` resta per compatibilità)
- `APARTMENT_PLACEMENTS`: `sprinkler: {distributed: 'rooms'}` con `SPRINKLER_HEADS` (soggiorno, camera, camera2, ingresso; a soffitto), `water_valve` in `bath` sotto la caldaia (h 0,4), `boiler` = posizione della caldaia di `furniture.ts`, `smart_plug` in `hall` sotto il quadro di `power` (h 0,3); `pm2_5`/`pm10` accanto a `co2`.
- `ParkFixtures.display: Vec3` (sul viale nord vicino alla fontana, fuori dai percorsi) e `parkPlacement('park_display')`, `parkPlacement('fountain_pump')` = centro.
- `buildingPlacement('entrance_lock')` = accanto al portone lato parco (lato `PLAN_D`, u ≈ 15,6, h 1,3).

- [ ] **Step 1:** test che falliscono: una tabella di casi per ogni funzione (es. `boilerVisual({mode:'eco', burner:'off'}, 0)` → `{led:'eco', flame:false}`); `test every catalogue type has a placement` (ogni tipo di `fixtures/model.json` ha posizione non nulla nelle unità con pianta); nessuna sovrapposizione delle nuove posizioni con gli ingombri di `furniture.ts`.
- [ ] **Step 2:** FAIL. **Step 3:** implementare. **Step 4:** vitest e tsc verdi.

### Task 7: Scena — attuatori dell'appartamento e HVAC

**Files:**
- Create: `view/src/scene/ApartmentExtras.tsx` (sprinkler, valvola acqua, LED e fiamma della caldaia, presa del distacco carichi)
- Modify: `view/src/scene/Devices.tsx` (`InteriorActuators` usa `hvacVisual`, monta `ApartmentExtras`), `view/src/scene/Furniture.tsx` solo se serve un aggancio per l'oblò della caldaia
- Test: `view/src/scene/ApartmentSensors.test.ts` come modello per un test di montaggio leggero, se fattibile; altrimenti la logica resta nei test del Task 6

- [ ] Gocce dello sprinkler con un `InstancedMesh` per appartamento (≤ 4 testine × 24 gocce), aggiornato solo se `spraying`; velo d'acqua = disco trasparente a terra.
- [ ] `userData.deviceId` su ogni gruppo; transizioni con `approach` (0,5 s).
- [ ] HVAC: colore del flusso per `dry` (azzurro chiaro) e `fan` (grigio), tacche del filtro, freccia del boost pulsante.
- [ ] Verifica: `npx vitest run`, `npx tsc --noEmit -p .`, `npm run build`.

### Task 8: Scena — parco e portone

**Files:**
- Modify: `view/src/scene/Park.tsx` (`Fountain` animata solo con `fountainVisual`), `view/src/scene/Devices.tsx` (`ParkActuators`: totem del display; `BuildingActuators`: lettore con LED)
- Create: `view/src/domain/entranceLock.ts`
- Modify: `view/src/store/walk.ts` (`toggleDoor`), `view/src/scene/Doors.tsx` (apertura forzata), `view/src/domain/walkWorld.ts` (ostacolo del totem)
- Test: `entranceLock.test.ts`, `walk.test.ts`, `walkWorld.test.ts`

**Interfaces:**
- `portoneRule(lock: Record<string, unknown> | undefined, outside: boolean): {canToggle: boolean; forcedOpen: boolean; notice: string | null}` — `locked` + fuori → `{false, false, 'Portone chiuso: serratura attiva'}`; `locked` + dentro → si apre; `hold_open` → `{false, true, 'Portone tenuto aperto dal sistema'}`; `unlocked`/assente → come oggi. Si applica solo alle porte `<B>:park`.

- [ ] **Step 1:** test che falliscono per `portoneRule` (6 casi), per `toggleDoor` con lock `locked` dall'esterno (avviso, porta chiusa) e `hold_open` (porta aperta senza clic), e per il totem come ostacolo.
- [ ] **Step 2:** FAIL. **Step 3:** implementare; `Doors.tsx` usa `forcedOpen` per il target di apertura delle porte `:park` anche fuori dalla prima persona. **Step 4:** vitest, tsc, build verdi.

### Task 9: Pannello di regia e badge

**Files:**
- Modify: `view/src/ui/DebugPanel.tsx` → schede `Scenari`, `Attuatori`, `Orologio e autonomia`, `Ciclo MAPE-K` (si possono separare in `view/src/ui/regia/*.tsx`)
- Modify: `view/src/store/ui.ts` (`debugTab: 'scenarios' | 'actuators' | 'clock' | 'timeline'`, `autoHold: boolean` default true), `view/src/domain/commands.ts` (`validateHvacCombination(state, cmd): string | null`), `view/src/store/commands.ts` (usa la nuova validazione), `view/src/ui/TopBar.tsx` (badge), `view/src/ui/DetailCard.tsx` (clic su attuatore → scheda `actuators`), `view/src/index.css`
- Test: `commands.test.ts`, `stores.test.ts`, `shortcuts.test.ts` se cambia il tasto

**Interfaces:**
- `validateHvacCombination({mode:'off'}, {boost:true})` → `"boost non ammesso con mode off"`; `({mode:'cool'}, {mode:'off', filter_level: 2})` → `"filter_level non ammesso con mode off"`; stato risultante = stato attuale + comando.
- `useCommandStore.send(deviceId, cmd)` invariata nella firma; se `useUiStore.autoHold` è attivo e il comando è valido, prima invia `holdMessage(deviceId, true)`.

- [ ] **Step 1:** test che falliscono: validazione HVAC (2 casi sopra più un caso valido `{mode:'dry', target_rh: 50}`); `send` con `autoHold` → due pubblicazioni nell'ordine hold, cmd; comando invalido → nessuna pubblicazione.
- [ ] **Step 2:** FAIL. **Step 3:** implementare l'interfaccia come nei bozzetti della spec §5.5 (controlli segmentati per `enum`, cursore che invia al rilascio, lucchetto per riga, "Rilascia tutti"; Scenari dal catalogo con bersaglio secondo `target_kind`; Orologio con `SPEED_PRESETS` limitati a `max_speed` e avviso sopra ×60; Ciclo con filtro "solo unità selezionata" e clic che seleziona l'unità). **Step 4:** vitest, tsc, build verdi.

### Task 10: Documenti e verifica integrata

**Files:**
- Modify: `docs/miscellaneous/VISTA_3D.md` (V22 ✅, V10/V15 aggiornate, guida rapida, storico), `docs/actuators_implementation.md` (rimando), `docs/superpowers/specs/2026-09-30-vista-3d-design.md` (nota in §5 e §7.4)
- Modify: `scripts/e2e_view.py` (se praticabile: avvio `fire` via `Complex/control/scenario` e attesa di `sprinkler` `on` su `Complex/state`)

- [ ] Stack: `TELEGRAM_CHAT_ID=0 docker compose up -d --build mosquitto simulator monitor analyzer planner view` (OrbStack).
- [ ] Browser (pannello visibile): copione della spec §5.6 passo per passo; screenshot in `docs/img/` (`vista-3d-regia-*.png`).
- [ ] Tutte le suite: `pyt.sh -q simulator/tests`, `pyt.sh -q tests`, `npx vitest run`, `npx tsc --noEmit -p .`, `npm run build`.
