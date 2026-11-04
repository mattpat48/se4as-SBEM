# Attuatori — specifica di implementazione

Progetto: Autonomus / `se4iot_se4as`. Documento per l'implementazione nel simulatore e nel ciclo MAPE-K. Stato: specifica proposta, codice non modificato.

## 1. Ambito e regole comuni

Sono approvati: sprinkler, serratura del portone, valvola acqua, caldaia, distacco carichi, estensione HVAC con deumidificazione/filtrazione/boost, pompa fontana e display del parco. Deumidificatore e purificatore **non sono dispositivi separati**.

Le condizioni sotto sono regole da implementare. Soglie e durate nuove vanno in `config/policies.json`: sono parametri di simulazione da tarare, non prescrizioni per un impianto reale. Riutilizzare le soglie di rischio già presenti dove possibile.

- Il simulatore produce misure; l'Analyzer riconosce condizioni e rischi; il Planner decide; l'Executor invia comandi MQTT; il simulatore ne applica gli effetti. Non attivare gli attuatori leggendo direttamente il nome dello scenario nel Planner.
- Priorità: emergenza → disponibilità dei servizi essenziali → qualità dell'aria/comfort → risparmio. Una regola meno prioritaria non deve annullare un comando di emergenza.
- Riutilizzare `Complex/cmd/{area}/{unit_id}/{device}`, payload con `cmd_id` e `command`, ACK e pubblicazione dello stato esistenti. Registrare motivazione, destinatario, esito e stato effettivo.
- Per evitare oscillazioni usare persistenza, soglie distinte di entrata/uscita e tempi minimi. Usare tempo simulato per dinamiche, persistenze e boost; tempo reale per timeout di comunicazione.
- Distinguere comando richiesto, stato dichiarato ed effetto verificato. Un ACK non dimostra che l'azione abbia funzionato; conservare i guasti `no_ack` e `no_effect`.
- Dopo un'emergenza rivalutare tutti i rischi ancora attivi. Gas, caldaia e acqua isolati per sicurezza richiedono un reset esplicito nel simulatore prima della riapertura/riaccensione.

## 2. Nuovi attuatori

### 2.1 Sprinkler — `sprinkler`, appartamento

**Comandi:** `state: on|off`; default `off`.

**Attivazione:** rischio incendio confermato nell'appartamento dall'Analyzer, riutilizzando la classificazione esistente. La sola temperatura elevata da ondata di caldo non deve bastare: distinguere preallarme e conferma tramite fumo/andamento termico. Il Planner attiva sprinkler, chiude gas, spegne HVAC e coordina allarmi ed evacuazione. Finestre e ventilazione seguono la strategia incendio esistente, senza boost di comfort.

**Effetto:** in `step_apartment_hazards()` applicare il decadimento dell'intensità dell'incendio con `extinguish_tau_min` quando lo sprinkler è effettivamente attivo. Conservare lo spegnimento manuale dello scenario come comando di debug indipendente: il successo automatico deve essere possibile lasciando lo scenario attivo, senza riaccensioni forzate a ogni tick. Fumo, CO e temperatura residui continuano a evolvere; spegnere la fiamma non cancella immediatamente il rischio.

**Acqua e arresto:** assumere una linea antincendio separata dalla valvola domestica. Conteggiare la portata antincendio separatamente dal `water_flow` domestico, così non genera falsi allarmi di perdita. Arrestare dopo incendio sotto soglia e tempo di mantenimento configurato; proseguire la gestione dei rischi residui. Dichiarare l'acqua antincendio disponibile anche in blackout nel modello semplificato.

**Vista/verifica:** testina ed effetto acqua da stato effettivo. Dimostrare che il fuoco si spegne autonomamente e che `no_effect` non produce lo stesso decadimento.

### 2.2 Serratura del portone — `entrance_lock`, edificio

**Comandi:** `mode: locked|unlocked|hold_open`; default `locked`.

**Attivazione:** incendio o terremoto riconosciuto nell'edificio → `unlocked`. `hold_open` è una funzione disponibile per accesso soccorsi/comando esplicito, non l'azione automatica predefinita per un incendio. Un rischio in un appartamento deve essere ricondotto all'edificio corretto.

**Effetto:** collegare il dispositivo al portone già rappresentato in `view/src/domain/doors.ts`. `unlocked` consente apertura e passaggio senza imporre porta aperta; `hold_open` forza l'apertura; `locked` impedisce l'accesso dall'esterno ma conserva l'uscita dall'interno nel modello. Aggiornare anche la logica di attraversamento: il solo LED non costituisce integrazione.

**Interazioni/ripristino:** coordinare con sirene, segnaletica e ascensore in richiamo. In blackout prevedere uscita libera mediante comportamento locale, indipendente dal recapito MQTT. Ripristinare la modalità ordinaria solo quando tutti i rischi dell'edificio sono rientrati, senza chiudere su un attraversamento in corso.

**Vista/verifica:** LED e movimento del portone coerenti con stato e apertura fisica; provare evacuazione, blackout e guasto del comando.

### 2.3 Valvola acqua — `water_valve`, appartamento

**Comandi:** `position: open|closed`; default `open`.

**Attivazione:** nuova condizione di perdita persistente rilevata dal flusso domestico, oppure isolamento precauzionale per terremoto. Non considerare automaticamente perdita ogni consumo elevato: usare portata e durata compatibili con i profili d'uso; l'assenza di occupanti è un indizio aggiuntivo.

**Effetto:** aggiungere lo scenario `water_leak`, con sorgente di perdita configurabile. In `energy.py`, la chiusura annulla sia il prelievo domestico sia la perdita a valle. Applicarla anche agli effetti della doccia: niente acqua disponibile significa niente contributo di umidità da doccia e niente richiesta di acqua calda. Non interrompere l'alimentazione dello sprinkler.

**Interazioni/ripristino:** aggiornare display residente e stato di disponibilità acqua. Dopo chiusura attendere il calo di `water_flow`; se non avviene, segnalare mancato effetto. Riapertura dopo riparazione/reset esplicito e assenza di rischi attivi.

**Vista/verifica:** valvola vicino all'impianto idrico; verificare perdita, normale doccia, terremoto e perdita ancora presente dopo riapertura senza riparazione.

### 2.4 Caldaia — `boiler`, appartamento

**Comandi:** `mode: off|eco|on`; default `on`, inteso come disponibilità a soddisfare una richiesta, non bruciatore sempre acceso. `eco` usa un fattore configurato di potenza/servizio ridotto. Il setpoint dell'ambiente rimane nell'HVAC; non introdurre un comando di temperatura sanitaria senza simularne l'effetto.

**Attivazione:** in condizioni normali il Planner sceglie disponibilità ordinaria o eco secondo occupazione e politiche energetiche. Il bruciatore si attiva solo su richiesta di riscaldamento o acqua calda. Con rischio CO, gas, incendio o terremoto → `off`, mantenendo anche la chiusura della valvola gas prevista dalle mitigazioni.

**Effetto:** sostituire il `boiler_on` implicito di `physics.py` con una funzione condivisa da fisica ed energia. Il funzionamento effettivo richiede modalità abilitata, gas aperto, alimentazione e richiesta; l'acqua calda richiede anche disponibilità idrica. Una caldaia spenta non riscalda l'ambiente nel modello attuale a gas, non consuma gas per doccia e non alimenta la sorgente CO dovuta al guasto della caldaia. Il CO già presente si disperde gradualmente; una perdita di gas indipendente resta fino all'isolamento del gas.

**Interazioni/ripristino:** HVAC esprime la richiesta termica, caldaia la soddisfa. Evitare consumi o calore duplicati tra i due. Ripartenza dopo reset esplicito di sicurezza e disponibilità delle utenze.

**Vista/verifica:** usare la caldaia già nell'arredo, distinguendo disponibile e bruciatore acceso. Provare riscaldamento, doccia, CO e valvola gas chiusa.

### 2.5 Distacco carichi — `smart_plug`, appartamento

**Comandi:** `shed: true|false`; default `false`. Prima versione: un dispositivo logico rappresenta il gruppo dei carichi domestici interrompibili.

**Attivazione:** superamento persistente del limite di potenza dell'edificio, oppure blackout. Il Planner coordina riduzione delle colonnine, batteria e distacco domestico; se il picco persiste distacca i gruppi necessari senza inviare comandi ripetuti a ogni ciclo.

**Effetto:** separare in `energy.py` consumi essenziali, consumi interrompibili e consumi degli attuatori. `shed=true` riduce esclusivamente i carichi assegnati al gruppo. Collegare a questo gruppo il sovraconsumo prodotto da `appliances_max`: oggi confluisce nella logica della cucina e va reso interrompibile esplicitamente. Se la cottura elettrica viene interrotta, aggiornare anche le relative sorgenti di calore/umidità; non interrompere implicitamente la cottura a gas.

**Interazioni/ripristino:** escludere allarmi, display di emergenza, serrature e altri servizi essenziali. HVAC e colonnine mantengono comandi propri. Ripristinare i gruppi gradualmente dopo rientro sotto una soglia inferiore per un tempo configurato; se il picco ricompare sospendere il ripristino.

**Vista/verifica:** mostrare gruppo distaccato e riduzione reale dei watt. Provare picco persistente, blackout e rientro senza oscillazioni.

## 3. Estensione unica dell'HVAC

Integrare deumidificazione, filtrazione e boost nel dispositivo `hvac` esistente. Conservare `ventilation` come componente fisico già modellato, comandato dal Planner come parte della strategia HVAC: **non aggiungere un secondo contributo di ricambio d'aria**.

### Contratto dei comandi

| Campo | Valori proposti | Funzione |
|---|---|---|
| `mode` | `off`, `heat`, `cool`, `dry`, `fan` | Aggiunge deumidificazione e sola circolazione/filtrazione. |
| `setpoint` | 16–30 °C, esistente | Obiettivo di riscaldamento/raffrescamento. |
| `target_rh` | 40–65%, default 55% | Obiettivo della modalità `dry`. |
| `filter_level` | intero 0–3, default 0 | Filtrazione del particolato; combinabile con modalità attive. |
| `boost` | booleano, default `false` | Richiesta temporanea di ricambio intensivo. |
| `boost_duration_s` | intero 1–1800, default 300 | Durata in secondi simulati. |

`off` disattiva le funzioni interne e azzera filtrazione/boost; la ventilazione di emergenza rimane comandabile separatamente. Validare i comandi parziali sullo stato risultante, così non rimangono combinazioni incoerenti. Pubblicare anche stato effettivo e scadenza del boost. I comandi duplicati con lo stesso `cmd_id` non devono estendere il timer.

### 3.1 Deumidificazione — selezione 9

- **Quando:** umidità sopra soglia persistente; proposta iniziale di simulazione: oltre 65% per 5 minuti. Entrare in `dry` se non è attiva un'emergenza e la priorità termica lo consente. Uscire al raggiungimento del target, con isteresi e tempo minimo configurabili.
- **Come:** aggiungere in `step_apartment_air()` una rimozione di umidità con velocità finita, dipendente dall'attività effettiva. Non sottrarre due volte la deumidificazione già prodotta dal raffrescamento. Semplificazione iniziale esplicita: `dry` rimuove umidità senza modificare direttamente la temperatura, con consumo dedicato.
- **Interazioni:** `dry` è alternativo a `heat/cool`; se il comfort termico ha priorità, rinviare `dry` e rivalutare. Evitare finestre aperte/ricambio intensivo quando l'aria esterna aggiunge umidità; confrontare umidità assoluta, non solo percentuali di RH.
- **Verifica:** dopo una doccia l'umidità scende gradualmente, il consumo cresce e l'HVAC torna alla modalità rivalutata dal Planner.

### 3.2 Filtrazione — selezione 10

- **Quando:** particolato interno elevato; con inquinamento esterno chiudere le finestre, limitare il ricambio ordinario e abilitare filtrazione. Usare soglie configurate separatamente per PM2.5 e PM10, con persistenza e isteresi.
- **Come:** aggiungere PM2.5/PM10 allo stato e ai sensori dell'appartamento. Modellare ingresso dall'esterno tramite infiltrazioni, finestre e ventilazione, ed eliminazione tramite filtro: `dC/dt = ACH·(C_esterno − C_interno) − k_filtro·C_interno`, con coefficienti nella stessa unità temporale. Il filtro agisce sul ricircolo e non aumenta l'ACH.
- **Interazioni:** usare `fan` se non serve trattamento termico; filtrazione combinabile con `heat/cool/dry`. Il filtro non rimuove CO₂, CO o gas combustibile: non sostituisce le mitigazioni di sicurezza. In incendio interrompere il ricircolo secondo la strategia di emergenza.
- **Verifica:** durante `pollution` il particolato interno diminuisce con filtro efficace, mentre CO₂ non migliora per effetto del solo filtro.

### 3.3 Boost di ventilazione — selezione 14

- **Quando:** CO₂ alta per un intervallo configurato; proposta iniziale: oltre 1000 ppm per 5 minuti, rivalutazione sotto 800 ppm. Durata iniziale del boost: 300 secondi simulati.
- **Come:** il Planner richiede boost all'HVAC e porta `ventilation.level` al livello intensivo. Il timer scade nel simulatore; per rendere il boost temporaneo anche se il Planner non risponde, la gestione della scadenza deve ripristinare localmente il livello precedente solo se non è subentrata un'altra richiesta prioritaria. Conservare origine/priorità del comando di ventilazione.
- **Interazioni:** `mode: off` annulla il boost, ma non la ventilazione comandata da una mitigazione di sicurezza. Con incendio niente boost di comfort. Con CO/gas utilizzare i comandi della mitigazione, indipendenti dal timer. Con contemporanea CO₂ alta e inquinamento esterno bilanciare ricambio e filtrazione, continuando a misurare entrambi: non bloccare indefinitamente il ricambio per proteggere dal particolato.
- **Verifica:** CO₂ scende, il boost scade anche senza nuovi messaggi e una ventilazione di emergenza non viene annullata dalla scadenza di un vecchio boost.

### Adeguamenti trasversali HVAC

Aggiornare `planner/predictor.py`, la generazione delle azioni e `_actuator_command_diff()` per includere i nuovi campi; altrimenti il Planner potrebbe non inviarli o annullarli al ciclo successivo. Estendere il rilevamento dei guasti: la vecchia equivalenza tra modalità e consumo non vale per `fan`, `dry` e filtro. Calcolare consumi dinamici sommando le componenti effettivamente attive senza duplicare la ventola. Mostrare modalità, filtro e tempo residuo nel pannello del dispositivo.

## 4. Attuatori del parco

### 4.1 Pompa fontana — `fountain_pump`

**Comandi:** `state: on|off`; default `off`.

**Attivazione:** accensione negli orari configurati; spegnimento con temporale/vento oltre soglia, terremoto, gelo, blackout o richiesta di riduzione dei consumi. Queste condizioni prevalgono sull'orario. Rientro automatico solo dopo cessazione delle condizioni e tempo di stabilizzazione.

**Implementazione:** aggiungere dispositivo al parco, consumo elettrico non essenziale nel bilancio del complesso e getti animati in `view/src/scene/Park.tsx` dipendenti dallo stato effettivo. Assumere circuito di ricircolo: nessun consumo continuo d'acqua domestica e nessun effetto termico sul parco nella prima versione. In assenza di alimentazione i getti si fermano anche se l'ultimo comando era `on`.

**Verifica:** orario ordinario, temporale e blackout producono stato, animazione e consumi coerenti.

### 4.2 Display del parco — `park_display`

**Comandi:** `message` stringa, `level: info|warning|danger`, `clear` booleano; stesso schema di `resident_display`, default messaggio vuoto e livello `info`.

**Attivazione:** informazioni ordinarie; avviso per inquinamento/meteo; istruzioni durante incendio o terremoto. Il Planner aggrega gli eventi del complesso e mostra il messaggio più prioritario, aggiornandolo quando cambia la situazione. Non indicare automaticamente il parco come punto di raccolta se la zona è coinvolta nel rischio.

**Implementazione:** aggiungere dispositivo al parco, consumo e alimentazione di emergenza esplicita collegata a un edificio/batteria di riferimento. Dichiararlo essenziale senza collegarne il consumo all'accumulo non è sufficiente. In esaurimento dell'alimentazione il display risulta spento. In `Park.tsx` rappresentare totem e messaggio; nel pannello mostrare testo completo e rischio associato.

**Ripristino/verifica:** eliminare solo il messaggio del rischio terminato e mostrare gli altri eventi ancora attivi; provare emergenze simultanee, rientro, blackout e batteria scarica. Il display integra le sirene, non ne sostituisce l'effetto.

## 5. File da modificare e ordine di lavoro

Percorsi relativi a `se4iot_se4as/`.

| Area | Modifiche |
|---|---|
| `config/complex.json` | Nuovi `device_types`, collocazione nei template/appartamenti/edifici/parco, nuovi campi HVAC e sensori PM interni, coefficienti fisici e consumi. |
| `config/policies.json` | Soglie, persistenze, isteresi, durate, orari e limiti di potenza; mantenere compatibilità con il caricamento esistente. |
| `simulator/devices.py` e modello dispositivi | Validazione campi, combinazioni HVAC, stato effettivo, timer e gestione guasti. Estendere il modello dove non basta la configurazione. |
| `simulator/physics.py`, `energy.py`, `simulation.py` | Effetti fisici, dipendenze tra utenze, consumi, bilancio del parco e alimentazione di emergenza. |
| `simulator/scenarios.py` | `water_leak` e adattamenti degli scenari esistenti per consentire mitigazioni automatiche. |
| `analyzer/rules.py`, `engine.py` | Rilevamento perdita, PM interni e condizioni nuove; verificare aggregazione per appartamento/edificio/parco e rientro degli eventi. |
| `planner/plan.py`, `predictor.py` | Strategie, priorità, ripristini, nuove azioni HVAC, differenze di stato e riconoscimento degli effetti mancanti. |
| `planner/executor/mqtt_adapter.py` | Riutilizzare trasporto e ACK; estendere soltanto dove necessario per esiti e nuovi dispositivi. |
| Monitor e contratto MQTT | Verificare che nuovi tipi, sensori e campi attraversino validazione, archiviazione e pubblicazione senza essere scartati. |
| `view/src/domain/actuatorVisual.ts`, `doors.ts`, scene e pannelli | Aspetto e interazioni da stato effettivo; aggiornare parsing/tipi, comandi manuali e modello di test. |

**Ordine suggerito:** contratti/configurazione → fisica e consumi → Analyzer/Planner → vista 3D → prove integrate. Implementare un attuatore completo prima di passare al successivo; per HVAC completare insieme contratto, predittore e arbitraggio con ventilazione.

**Criterio di completamento:** per ogni funzione dimostrare condizione rilevata → decisione motivata → comando/ACK → effetto misurato → rientro. Coprire anche `no_ack`, `no_effect`, riavvio durante un boost e conflitti tra emergenza e comfort. Conservare nei test integrati almeno: incendio spento senza stop manuale, perdita isolata, CO con caldaia spenta, picco ridotto, doccia/deumidificazione, inquinamento/filtrazione, boost a scadenza, fontana e display in blackout.
