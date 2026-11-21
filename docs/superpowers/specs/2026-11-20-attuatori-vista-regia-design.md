# Attuatori nella vista 3D e pannello di regia — design (V22)

Data: 2026-11-20 · Stato: proposta da approvare · Decisione in `docs/miscellaneous/VISTA_3D.md`: V22.

Percorsi relativi a `se4iot_se4as/`.

## 1. Intento

All'esame vogliamo far vedere il ciclo MAPE-K **all'opera**, in pochi minuti:

1. **Perturbare l'ambiente** dalla vista (incendio, perdita, ondata di caldo, inquinamento…) e guardare il sistema che si accorge, decide, comanda gli attuatori e riporta la situazione sotto controllo, accelerando il tempo quando il fenomeno è lento.
2. **Mettere a mano un attuatore** (aprire una finestra, accendere il riscaldamento, uno sprinkler…) e guardare come reagisce l'ambiente, senza che il Planner annulli subito il comando.

Il commit `7011681` (mattpat48, 2026-11-06) ha implementato nel backend 7 attuatori nuovi (`sprinkler`, `entrance_lock`, `water_valve`, `boiler`, `smart_plug`, `fountain_pump`, `park_display`), l'estensione HVAC (`dry`, `fan`, `target_rh`, `filter_level`, `boost`, `boost_duration_s`), i sensori `pm2_5`/`pm10` negli appartamenti e l'Executor. La vista (`view/`, ferma al 2026-10-02) non li mostra: questo lavoro chiude il buco e aggiunge la regia.

## 2. Obiettivi, non obiettivi, anti-obiettivi

**Obiettivi**
- O1. Ogni attuatore del catalogo ha una resa 3D (e un segno in 2D) animata dallo stato pubblicato; i 7 nuovi e i campi HVAC nuovi compresi.
- O2. Un pannello di regia con quattro schede: **Scenari**, **Attuatori**, **Orologio e autonomia**, **Ciclo MAPE-K**.
- O3. Interruttore globale **Sistema autonomo ON/OFF** e **blocco manuale per singolo attuatore** (approccio C, §4).
- O4. Tempo accelerato fino a ×600 per i fenomeni lenti.
- O5. Una cronologia leggibile del ciclo: rischio → piano → comando → ack → effetto → rientro.

**Non obiettivi**
- Nessuna logica di simulazione nella vista (resta valido V0/V17).
- Nessun nuovo attuatore o scenario nel backend; nessuna modifica alle strategie del Planner oltre a pausa, blocchi e pubblicazione degli esiti reali (§5.2).
- Niente persone evacuate nel parco (resta fase 2, V9).
- Nessuna autenticazione per la regia oltre all'utente MQTT `view`.

**Anti-obiettivi** (sarebbe un fallimento anche se "funziona")
- Il Planner che rimette a posto un attuatore bloccato a mano mentre la vista lo mostra "manuale".
- Un attuatore disegnato in uno stato diverso da quello pubblicato, o animazioni che continuano dopo un blackout.
- Un pannello che richiede di sapere i nomi dei dispositivi a memoria o di scrivere JSON.
- Calo visibile di fluidità della scena (oggi la scena usa `FrameScheduler` e istanze: i nuovi oggetti devono seguirne le regole).

## 3. Vincoli

- Stack esistente: React + React Three Fiber + drei + zustand + mqtt.js + vitest (V14). Dispositivi disegnati in `view/src/scene/Devices.tsx`, posizioni in `domain/placement.ts` e `domain/deviceAppearance.ts`, resa degli stati come funzioni pure in `domain/actuatorVisual.ts` (testate).
- La vista parla solo MQTT con l'utente `view` e l'ACL di `mosquitto/config/aclfile`.
- Lo stato pubblicato (`Complex/state/...`) è quello **dichiarato** più `power_w` reale (`simulator/devices.py::state_message`, `simulation.py::actuator_states`). La vista disegna il dichiarato; dove serve "sta davvero funzionando" usa `power_w` o i campi extra del §5.3.
- La fisica del simulatore usa rilassamenti esponenziali stabili per qualsiasi `dt` (`physics.py`), quindi velocità alte non la rendono instabile. Il Planner invece ragiona in tempo reale (ciclo ogni 5 s, `min_replan_interval_s` 10 s): a ×600 un ciclo copre ~50 min simulati, troppo lento per le emergenze.
- Documenti e codice senza commit: l'utente committa da sé.
- Nella demo Node-RED inoltra gli allarmi a Telegram: gli avvii dello stack restano con `TELEGRAM_CHAT_ID=0` (già gestito da `dev.py`).

## 4. Approcci considerati

| | Approccio | Pro | Contro |
|---|---|---|---|
| A | Solo interruttore globale "Sistema autonomo ON/OFF" | Semplice; demo "senza/con manager" d'effetto | Non si può tenere a mano un solo dispositivo con il resto automatico |
| B | Solo blocco manuale per singolo attuatore | "Umano nel ciclo", esperimenti mirati | Niente demo "senza manager"; tocca di più il Planner |
| **C** | **Entrambi** | Copre i due usi dell'esame | Più lavoro nel Planner (comunque circoscritto) |

**Scelto C** dall'utente (2026-11-20). Le parti 3D hanno una sola strada sensata: seguire lo schema di `Devices.tsx`.

## 5. Design

### 5.1 Contratto MQTT nuovo

| Topic | Chi scrive | Retained | Payload |
|---|---|---|---|
| `Complex/control/autonomy` | vista | no | `{"request_id": str, "enabled": bool}` |
| `Complex/control/hold` | vista | no | `{"request_id": str, "device_id": "A-1-2.window", "hold": bool}` oppure `{"request_id", "release_all": true}` |
| `Complex/autonomy` | Planner | sì | `{"enabled": bool, "holds": [{"device_id", "since_ts", "overridden": bool}], "timestamp"}` |
| `Complex/control/result` | simulatore e Planner | no | `{"request_id", "topic", "status": "ok"\|"rejected", "reason"?, "timestamp"}` |

- `Complex/control/scenario` (esistente) accetta in più `request_id`; il simulatore risponde su `Complex/control/result` invece di limitarsi al log. Stesso per `Complex/control/clock`.
- `Complex/scenarios` (esistente) aggiunge `"catalog": [{"scenario", "target_kind", "params": {nome: default|null}, "required": [nomi]}]` generato da `simulator/scenarios.py::SCENARIOS`, così la vista non duplica l'elenco. `target_kind` è uno di `apartment`, `complex`, `complex_or_building`, `sensor`, `actuator`.
- **ACL `view`**: in lettura si aggiungono `Complex/analysis/#`, `Complex/plan/#`, `Complex/execution/#`, `Complex/autonomy`, `Complex/control/result`; in scrittura `Complex/control/scenario`, `Complex/control/autonomy`, `Complex/control/hold`. Si aggiorna V15 di conseguenza.

### 5.2 Planner: pausa e blocchi

File: `planner/plan.py` (più il suo `main`), test in `tests/`.

- Il Planner si iscrive a `Complex/control/autonomy` e `Complex/control/hold`, tiene `self.autonomy_enabled = True` e `self.holds: dict[device_id, {since_ts, overridden}]`, pubblica `Complex/autonomy` a ogni cambio e all'avvio, e risponde su `Complex/control/result`.
- **Autonomia OFF**: il Planner continua a ricevere misure, stati, rischi e ad aggiornare la conoscenza (anche l'apprendimento), ma **non invia comandi né di Tier 1 né di Tier 2** e non pubblica piani. Scelta: anche Tier 1 si ferma, altrimenti la demo "senza manager" non mostra l'incendio che si estende. Gli stati già applicati restano come sono (spegnere l'autonomia non annulla un'emergenza in corso). La vista lo segnala in modo evidente (§5.5).
- **Rischi che cambiano mentre è OFF**: un rischio che rientra (severità 0) viene tolto da `active_hazards` come oggi, ma il suo ripristino (`_restore_after_tier1`) viene **messo in coda** invece di essere eseguito; un rischio nuovo viene registrato senza mitigazione.
- **Ritorno a ON**, in quest'ordine: (1) si eseguono i ripristini in coda dei rischi rientrati durante la pausa; (2) si rivalutano tutti i rischi ancora attivi come se fossero appena arrivati, azzerando i limitatori di ripetizione (`last_tier1_dispatch`); (3) un ciclo Tier 2.
- **Blocchi, Tier 2**: un dispositivo bloccato viene trattato come **fisso al suo stato attuale** nella scelta del piano, con lo stesso meccanismo già usato per gli attuatori guasti (`faulty_actuators` / stato effettivo passato a `select_best_plan`). Così il piano scelto tiene conto della finestra aperta a mano invece di comandare un riscaldamento che la combatte. Vale per `plan_for_apartment`; in `plan_park_and_microgrid` e nel display del parco i comandi verso dispositivi bloccati si saltano.
- **Tier 1 scavalca i blocchi**: un comando di emergenza verso un dispositivo bloccato parte comunque e il blocco diventa `overridden: true`. Quando il rischio rientra, il ripristino normale di `_restore_after_tier1` si applica anche a quel dispositivo; quando **tutte** le emergenze del complesso sono rientrate, **i blocchi scavalcati vengono tolti** (in cronologia: "blocco rimosso dopo emergenza"). Scelta: dopo un'emergenza il sistema torna in uno stato sicuro e noto; l'utente rimette il blocco se vuole.
- Il rilevamento dei guasti resta **attivo anche sui dispositivi bloccati**: i controlli esistenti (`_check_actuator_power_fault`, `_detect_silent_window_fault`, `verify_physical_effect`) confrontano stato dichiarato e fisica, non l'intenzione del Planner, quindi un comando manuale non sembra un guasto e un `actuator_fault` iniettato va visto.
- I blocchi **non scadono da soli**: si tolgono uno per uno, con "Rilascia tutti" o per il rientro di un'emergenza (sopra). Al riavvio del Planner si riparte con autonomia ON e nessun blocco (documentato; il topic retained `Complex/autonomy` viene riscritto all'avvio).
- **Esiti reali per la cronologia**: oggi `Complex/execution/...` è pubblicato solo da `_publish_plan` con `status: "ok"` fisso, e `execute_plan`/`on_plan_message` dell'Executor non sono usati in produzione. Si cambia poco: (a) `_publish_plan` riporta per ogni comando l'esito vero dell'ack di `_send_cmd` (`ok`, `rejected`, `no_ack`) e calcola `commands_ok` e `status` (`ok`/`partial`/`failed`); (b) il report di esecuzione usa per entrambi i tier lo stesso formato lista `commands_sent: [{"unit_id", "device", "command", "result"}]` (il campo `commands_sent` di `Complex/plan` resta com'è per compatibilità); (c) i guasti rilevati (`executor.detected_faults`, `faulty_actuators`) vengono pubblicati quando compaiono o spariscono su `Complex/execution/<area>/<unità>/faults` (retained, `{"faults": {device: {"mode", "details", "timestamp"}}}`). Le altre letture di `Complex/execution` (se esistono, per esempio in Node-RED o Grafana) vanno controllate e adattate.

### 5.3 Simulatore

File: `simulator/` e `config/complex.json`.

- `clock.max_speed` da 60 a **600**. Nessuna modifica alla fisica.
- Campi extra nello stato pubblicato (come già `soc_pct` della batteria), inclusi nella chiave di cambiamento di `actuator_states` così vengono ripubblicati quando variano:
  - `sprinkler`: `flow_l_min` (portata effettiva della linea antincendio, 0 se spento o con `no_effect`).
  - `smart_plug`: `shed_w` (watt effettivamente staccati in quel momento).
  - `boiler`: `burner` = `"on"`/`"off"` (bruciatore acceso davvero, da `_boiler_burning`).
  - `fountain_pump` e `park_display`: `powered` (bool).
  - `water_valve`: `downstream_l_min` (flusso a valle, compresa la perdita) se già calcolato, altrimenti la vista usa il sensore `water_flow` dell'appartamento.
- Risposta su `Complex/control/result` per scenario e orologio (§5.1) e `catalog` in `Complex/scenarios`.
- Il simulatore è iscritto a `Complex/control/#`: deve ignorare in silenzio `control/autonomy`, `control/hold` e `control/result` (oggi li registrerebbe come "topic non gestito"). Allo stesso modo il Planner ignora i `control/result` che non sono suoi.

### 5.4 Vista: resa degli attuatori

Regola generale: una funzione pura per tipo in `domain/actuatorVisual.ts` (stato + `power_w` → parametri visivi, testata), il disegno in `Devices.tsx` (o in un componente dedicato se è grande), posizioni in `placement.ts`/`deviceAppearance.ts`. Transizioni morbide di 0,5 s come per gli stati esistenti (V16). Ogni oggetto ha `userData.deviceId` per la selezione con il clic. In 2D ogni nuovo attuatore ha un'icona piatta nella posizione della pianta, con il colore di stato.

| Attuatore | Dove | Forma | Animazione / stato |
|---|---|---|---|
| `sprinkler` | soffitto di soggiorno, camere, ingresso (distribuito come `lights: rooms`) | testina metallica a disco | con `state: on` e `flow_l_min > 0`: cono di gocce animato (particelle, stesso approccio della pioggia di `Weather.tsx`) e leggero velo d'acqua sul pavimento; con `on` ma flusso 0: testina con LED rosso lampeggiante (comandato senza effetto) |
| `entrance_lock` | portone lato parco di ogni palazzo (`doors.ts`, id `<B>:park`) | lettore con LED accanto al portone | `locked` LED rosso, `unlocked` verde, `hold_open` verde fisso con anta aperta del tutto; vedi sotto per la prima persona |
| `water_valve` | bagno, sotto la caldaia (`furniture.ts`, caldaia in `bath` a u 5,95 v 6,35) | tubo con valvola a farfalla | maniglia parallela al tubo se `open`, ruotata di 90° se `closed`; goccia blu animata nel tubo se c'è flusso a valle |
| `boiler` | la caldaia già disegnata in `scene/Furniture.tsx` | aggiunta di oblò/fiamma e LED | `off` LED spento; `eco`/`on` LED verde (giallo per `eco`); fiamma blu-arancio visibile nell'oblò solo con `burner: on` |
| `smart_plug` | ingresso, sotto il quadro di `power` (u 10,3 v ~4,4 h 0,3) | presa/modulo con LED | `shed: false` LED verde; `shed: true` LED arancio e, nello spaccato, prese e piccoli elettrodomestici dell'appartamento con un velo grigio; etichetta "−N W" da `shed_w` |
| `fountain_pump` | fontana esistente (`Park.tsx::Fountain`) | getti d'acqua | getti animati e increspature solo con `state: on` e `powered`; altrimenti acqua ferma |
| `park_display` | totem lungo il viale principale del parco, vicino alla fontana, fuori dai percorsi e registrato come ostacolo in `walkWorld.ts` | totem con schermo | schermo spento senza `powered` o senza messaggio; colore di sfondo da `level` (stessi colori di `displayVisual`); testo leggibile da vicino (Html di drei con occlusione come le etichette) |
| `hvac` (esteso) | split esistente | — | `heat`/`cool` come oggi; `dry` flusso azzurro con goccioline; `fan` flusso grigio; `filter_level > 0` piccola barra di 1–3 tacche sullo split; `boost` freccia pulsante e tempo residuo `boost_remaining_s` nella scheda |

**Portone in prima persona**: oggi `doors.ts` crea il portone lato parco con `locked: false` fisso. Diventa dipendente dallo stato di `<B>.entrance_lock`: `locked` impedisce di aprirlo **dall'esterno** (avviso "Portone chiuso: serratura attiva") ma lo lascia aprire dall'interno (uscita libera, come richiesto in `attuatori.md` §2.2); `unlocked` si comporta come oggi; `hold_open` lo apre del tutto e lo tiene aperto. Il portone lato strada resta bloccato (V21, A5). Per sapere "esterno/interno" si usa il luogo corrente del camminatore (`whereabouts.ts`).

**Dispositivi esistenti**: invariati, salvo il controllo che ogni tipo del catalogo abbia una posizione; un test fallisce se un tipo di `Complex/model` non ha posizione né regola di distribuzione.

**Dati di test**: `view/src/test/fixtures/model.json` rigenerato dal simulatore attuale (con i nuovi tipi, sensori e il campo `reference_building` del parco).

### 5.5 Vista: pannello di regia

Il pannello di debug (`ui/DebugPanel.tsx`, tasto D) diventa **"Regia"**, con quattro schede. Resta in sovraimpressione e utilizzabile anche in prima persona.

**Barra in alto** (`ui/TopBar.tsx`): badge sempre visibile "AUTONOMO" (verde) / "MANUALE — Planner in pausa" (rosso), più "N bloccati" se ci sono blocchi. Clic sul badge apre la scheda Orologio e autonomia.

**Scheda Scenari**
```
Scenario [fire ▾]   Bersaglio [A-1-2 ▾]   Parametri: (nessuno)      [Avvia]
Attivi:  fire · A-1-2 · da 12:03 sim       [Stop]
         pollution · complesso · ×4        [Stop]
```
- Elenco e parametri dal `catalog` di `Complex/scenarios`. Il bersaglio si sceglie in base a `target_kind`: appartamento (menu + "quello selezionato nella scena"), complesso, palazzo, sensore o attuatore (della unità selezionata).
- Parametri numerici con il default precompilato; i parametri obbligatori (`mode` di `sensor_fault`/`actuator_fault`) come menu con i valori ammessi dal simulatore.
- Esito da `Complex/control/result`; errore mostrato in linea.

**Scheda Attuatori**
```
Unità [A-1-2 ▾]  (oppure clic nella scena)          [Rilascia tutti]
hvac        [off|heat|cool|dry|fan]  setpoint 21 ─●─  filtro 0..3  [Boost]  🔒
window      [aperta|chiusa]                                         🔓
sprinkler   [on|off]   ● 25 l/min                                   🔒
boiler      [off|eco|on]  bruciatore: acceso                        🔓
...
☑ blocca in manuale quando invio un comando
```
- Tutti gli attuatori dell'unità in righe compatte, ciascuno con lo stato attuale, `power_w`, l'esito dell'ultimo comando e il lucchetto del blocco.
- Controlli dai campi del catalogo (`domain/commands.ts::commandFields`): `enum` → pulsanti segmentati che inviano al clic; `bool` → pulsante (es. `clear`, `boost`); numero → cursore che invia al rilascio; testo → campo + invio.
- **Blocco automatico** (scelta di design): la casella "blocca in manuale quando invio un comando", attiva per default, manda `Complex/control/hold` prima del comando. Il lucchetto si può anche togliere/mettere a mano. Un blocco scavalcato da un'emergenza appare come lucchetto barrato con "emergenza".
- Validazione lato vista allineata al simulatore, incluse le combinazioni HVAC rifiutate (`mode: off` con `boost: true` o `filter_level > 0`), così l'errore appare prima dell'invio.
- Il log "Ultimi comandi" esistente resta in fondo.

**Scheda Orologio e autonomia**
- Velocità: preset ×1, ×10, ×60, ×300, ×600 più cursore 1–`max_speed`; "Salta a" invariato.
- Sopra ×60 un avviso: "Il Planner reagisce in tempo reale: per le emergenze usa ×1–×10".
- Interruttore **Sistema autonomo** ON/OFF (scrive `Complex/control/autonomy`, mostra lo stato da `Complex/autonomy`).
- Elenco dei blocchi attivi con "Rilascia" e "Rilascia tutti".

**Scheda Ciclo MAPE-K**
```
12:03:10  ⚠ rischio fire (3) A-1-2                       Analyzer
12:03:11  ▶ piano Tier 1 safety_shield A-1-2 · 9 comandi  Planner
12:03:11    sprinkler on ✓   gas_valve closed ✓   entrance_lock A unlocked ✓
12:09:40  ✓ rischio fire rientrato A-1-2
12:09:41  ↺ piano Tier 1 safety_restored A-1-2
```
- Fonti: `Complex/analysis/<area>/<unità>/risk/<nome>` (cambi di severità, compreso il rientro a 0), `Complex/plan/<area>/<unità>` (tier, mode, comandi), `Complex/execution/<area>/<unità>` (esito per comando, §5.2), `Complex/execution/<area>/<unità>/faults` (guasti `no_ack`/`no_effect`/potenza che compaiono e spariscono), `Complex/autonomy` (pausa, ripresa, blocchi messi, scavalcati e rimossi).
- Si registrano solo i **cambi** (non i messaggi ripetuti identici); al massimo 200 voci in memoria; ora simulata se disponibile, altrimenti reale.
- Filtro "solo unità selezionata". Clic su una voce seleziona l'unità e la inquadra.
- Le voci con autonomia OFF mostrano "rischio rilevato · nessuna azione (Planner in pausa)" se arriva un rischio senza piano.

### 5.6 Copione della demo (circa 4 minuti)

1. Vista dall'alto, autonomia ON. Scheda Scenari: `fire` su A-1-2. In Ciclo MAPE-K compaiono rischio e piano; nello spaccato si vedono sprinkler in funzione, gas chiuso, caldaia spenta, portone di A sbloccato, sirene; il fuoco cala e il rischio rientra.
2. Autonomia OFF, `fire` su B-2-1: il fuoco cresce, nessun attuatore cambia. Autonomia ON: il Planner recupera.
3. Scheda Attuatori su C-0-1: finestra aperta (bloccata in manuale) → CO₂ e temperatura cambiano; il Planner non la richiude; rilascio → il Planner riprende.
4. `heatwave` a ×300: l'HVAC passa in `cool`, poi `pollution`: finestre chiuse e filtro attivo, PM interni in calo.

## 6. Verifica

- **vitest**: funzioni di `actuatorVisual.ts` per ogni nuovo tipo; posizioni senza sovrapposizioni con gli arredi (stile dei test di `furniture.test.ts`); copertura del catalogo (§5.4); logica del portone (esterno/interno × modalità); parsing dei nuovi topic in `topics.ts`/`dispatch.ts`; costruzione dei comandi di scenario, autonomia e blocco; validazione HVAC; riduzione della cronologia MAPE-K (dedup, limite, ordinamento).
- **pytest**: Planner con autonomia OFF non invia comandi; al ritorno ON esegue i ripristini in coda e rivaluta i rischi attivi; dispositivo bloccato fisso nella scelta del piano Tier 2 (finestra aperta a mano → niente piano che la presuppone chiusa); blocco scavalcato da Tier 1 e rimosso al rientro con ripristino; guasto iniettato rilevato anche su un dispositivo bloccato; esiti reali e formato unico in `Complex/execution`, topic `faults`; simulatore con `max_speed` 600, campi extra dello stato, `Complex/control/result`, `catalog`.
- **End-to-end**: estendere `scripts/e2e_view.py` (o aggiungere un e2e) con scenario fire → sprinkler on → rientro, e blocco manuale rispettato.
- **Browser**: verifica a vista con il pannello del browser **visibile** (con pannello nascosto il rAF scende a ~1 fps), screenshot del copione §5.6 in `docs/img/`.

## 7. Documenti da aggiornare

- `docs/miscellaneous/VISTA_3D.md`: V22, aggiornamento di V10 e V15, guida rapida (regia, nuovi topic), storico.
- `docs/actuators_implementation.md`: rimando alla parte vista.
- Specifica della vista (`2026-09-30-vista-3d-design.md`) §5 (ACL) e §7.4 (resa attuatori): nota che rimanda a questa specifica.

## 8. Lasciato a chi implementa

- Coordinate esatte di testine, valvola, presa e totem, purché i test di ingombro passino e il totem non blocchi i percorsi.
- Aspetto preciso di gocce, getti e fiamma (budget: niente ombre dinamiche nuove, particelle istanziate, animazione solo sugli oggetti visibili secondo `renderPolicy.ts`).
- Nomi interni di componenti e store (per esempio `store/autonomy.ts`, `store/timeline.ts`).
- Ordine delle tappe di implementazione, purché ogni tappa finisca con test verdi.
