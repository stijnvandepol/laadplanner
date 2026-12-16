# Bridge Core (release 1.1.0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A bridge process that runs Laadplanner without Homey: it measures through drivers (Marstek local API, HomeWizard P1, generic HTTP), speaks protocol v1 with the container, applies the same safety rules as the Homey script, and is configured in the dashboard.

**Architecture:** `app/bridge/` is a separate process in the same image (`python -m bridge`, second compose service). Pure decision logic (`safety.py`) is separate from I/O (`runner.py`, drivers). A shared JSON case set proves the Python rules and `homey/Accu-Uitvoerder.js` decide the same. The container only stores device config (`kv` key `bridge_config`) and serves it at `GET /api/v1/bridge`; it never talks to devices.

**Tech Stack:** Python 3.12 stdlib only (`urllib`, `socket`, `json`, `threading`), existing `unittest`, existing Node harness.

**Spec:** `docs/superpowers/specs/2026-12-14-bridge-and-everyday-ui-design.md` (part 1). Parts 2 to 4 are separate plans.

## Global Constraints

- Container never talks to batteries or Homey; only the bridge talks to devices.
- Protocol v1 unchanged; only additive (`GET /api/v1/bridge`, `koppeling` name `bridge <version>`).
- Safety identical to the Homey script: `PHASE_MAX_A = 25 * 0.9`, `MIN_CHARGE_W = 300`, `HARDWARE_MIN_PCT = 12`, `COLD_STOP_C = 1`, `SILENT_ALARM_S = 900`, `COMMAND_SECONDS = 960`, `TIMEOUT_MS = 8000`, `CACHE_MAX_MIN = 120`, `FOLLOW_FACTOR = 0.9`, `FOLLOW_MIN_W = 100`, `FOLLOW_NEAR_RESERVE_PCT = 5`, `FOLLOW_NEAR_RESERVE_MAX_W = 500`, `FOLLOW_ALARM_W = 400`, `FULL_PCT = 100`.
- Stdlib only; no new dependency. Writes only under `/data`. Times UTC `YYYY-MM-DDTHH:MM`.
- New code and docs in English; dashboard strings Dutch with an English entry in `app/static/i18n/` (catalogues must stay in step, `tests/test_i18n.py`).
- Drivers ship "untested on hardware"; the bridge starts in trial mode (`BRIDGE_LIVE` unset or `0`) and the dashboard `sturen` flag can force trial.
- No real devices, no `.env`, no secrets or real IPs in the repo. Update `CHANGELOG.md` under Unreleased.
- Branch `feat/bridge`, PR to `main`. Run tests: `PYTHONPATH=app:tests python -m unittest discover -s tests`; lint: `ruff check app tests`, `ruff format app/planner app/bridge tests`.

## Review Focus

1. P1 meter unreachable or `null`: batteries on AUTO hold at 0 W and a report is made, never a stale follow value.
2. One driver times out or raises: the other batteries are still commanded; the failure is reported, not fatal.
3. Container down: last plan (at most 120 min old) for this quarter, then AUTO as follow-the-house; both survive a bridge restart (state file).
4. Clock more than 5 minutes off (container rejects `t`): the bridge reports a readable cause instead of looping silently.
5. UDP replies from the wrong device or with a wrong `id` are ignored; two bridges/batteries on one LAN never swap data.

## File Structure

- `app/bridge/__init__.py`: `__version__` import from `planner`.
- `app/bridge/safety.py`: pure `decide()`; constants; dataclasses.
- `app/bridge/protocol.py`: build step/status requests, validate answers, `Fallback` plan cache; HTTP via `urllib`.
- `app/bridge/state.py`: JSON state file (`previous` actions, cached answer, last config).
- `app/bridge/drivers/__init__.py`: `Driver` protocol, `REGISTRY`, `load_custom(path)` stub raising `NotImplementedError` (part 3).
- `app/bridge/drivers/generic_http.py`, `homewizard_p1.py`, `marstek_udp.py`.
- `app/bridge/runner.py`: orchestrates one status or step cycle; `app/bridge/__main__.py`: loop and env.
- `app/bridgeconf.py`: validation of bridge config stored in the container.
- Modify: `app/api.py`, `app/server.py` (routes), `app/static/start.js`, `app/static/index.html` (+ i18n), `docker-compose.yml`, `Dockerfile` (nothing if `app/` copy covers it), `.github/workflows/image.yml` (format path), docs, `CHANGELOG.md`, version files.
- Tests: `tests/test_bridge_safety.py`, `tests/test_bridge_protocol.py`, `tests/test_bridge_drivers.py`, `tests/test_bridge_runner.py`, `tests/test_bridgeconf.py`, `tests/cases/safety/*.json`, `tests/homey/run_cases.js`.

---

### Task 1: Safety rules and the shared case set

**Files:** Create `app/bridge/safety.py`, `tests/cases/safety/*.json`, `tests/test_bridge_safety.py`, `tests/homey/run_cases.js`.

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) BatteryCfg(name: str, min_pct: float, max_w: float, method: str = 'follow')`
  - `@dataclass BatteryNow(soc: float|None, w: float|None, temp: float|None, silent_s: float|None)`; `w` + = charging
  - `@dataclass(frozen=True) Command(name: str, action: str, kind: str, power_w: int, note: str)` where `kind` is `'power'` (`power_w` + = charge, 0 = hold) or `'native_auto'`
  - `@dataclass Decision(commands: list[Command], reports: list[str])`
  - `decide(*, now_minute: int, quarter: str, net_w: float|None, phases_a: list[float|None], batteries: list[tuple[BatteryCfg, BatteryNow, str|None]], answer: dict) -> Decision` (third tuple item = previous action). A pure port of section "3. check and 4. execute" of `homey/Accu-Uitvoerder.js` including follow-the-house, reserve, fuse room, cold, repeat-AUTO-hourly for `native`.

- [ ] **Step 1: Write the case files.** In `tests/cases/safety/` create JSON cases `{name, input: {now_minute, quarter, net_w, phases_a, batteries:[{name,min_pct,max_w,method,soc,w,temp,silent_s,previous}], answer}, expect: {commands:[{name,action,kind,power_w}]}}`. Cover at least: LADEN full power; LADEN limited by fuse (`phases_a: [20,20,20]` → hold, power < 300); cold hold (`temp: 0`); reserve block (`min_pct 30, soc 30`, ONTLADEN → VASTHOUDEN); AUTO follow with 3000 W demand over 1 and over 2 batteries (house = `net_w` minus sum of battery `w`); small demand (<100 W) → 0; near reserve cap 500 W; surplus storing capped by fuse room; full battery not charged; P1 `null` → VASTHOUDEN; `method: native` → `native_auto` only when previous != AUTO or `now_minute < 15`; invalid action → AUTO. Take expected values from the current JS tests (`tests/homey/test_uitvoerder.js`) so both languages are pinned to the same numbers.
- [ ] **Step 2: Write `tests/test_bridge_safety.py`** with a loop test `test_cases_match` that loads every `tests/cases/safety/*.json`, calls `decide`, and asserts command tuples equal `expect.commands` (subTest per case). Add separate tests for reports: `test_report_reserve`, `test_report_p1_missing` (text contains `meterwaarde`), `test_report_not_delivering` (house > 400 W, previous AUTO, soc well above reserve, battery `w` > -100), `test_report_silent`.
- [ ] **Step 3: Run it, expect failure** (`ModuleNotFoundError: bridge.safety`): `PYTHONPATH=app:tests python -m unittest discover -s tests -p test_bridge_safety.py`.
- [ ] **Step 4: Implement `safety.py`** by translating the JS line by line; keep names of constants identical; `Command.note` carries the same text suffixes as the JS (e.g. `' volgt het huis 1200 W'`) for the summary line.
- [ ] **Step 5: Write `tests/homey/run_cases.js`**: for each case file build harness devices (two Marstek ids as in `test_uitvoerder.js`, `accu-1`/`accu-2`), run `runLink` with the case answer, map flow cards back (`marstek_passive_mode` power `p` → `{kind:'power', power_w: -p}`, `marstek_auto_mode` → `native_auto`) and assert equality with `expect.commands`. Cases with `method: native` use the harness `nativeAuto` option. Cases needing more than two batteries or another driver are skipped by a `"homey": false` flag in the case.
- [ ] **Step 6: Run both**: the Python test and `node tests/homey/run_cases.js`; both pass. Add the node call to the CI `Tests` step.
- [ ] **Step 7: Commit** `feat(bridge): safety rules shared with the Homey script`.

### Task 2: Driver interface and the three built-in drivers

**Files:** Create `app/bridge/drivers/__init__.py`, `generic_http.py`, `homewizard_p1.py`, `marstek_udp.py`, `tests/test_bridge_drivers.py`.

**Interfaces:**
- Produces: `class Driver` (plain base class) with `__init__(self, settings: dict)`, `describe() -> list[dict]` (class method; `[{key,label,kind:'text'|'number'|'password',default,required}]`), `read(self) -> dict`, `set_power(self, watt: int) -> None` (batteries only; + = charging, 0 = hold), attribute `ROLE` in `{'meter','solar','battery'}` and `TESTED = False`.
  Read results: meter `{net_w, phases_a: [l1,l2,l3], import_kwh, export_kwh}`; solar `{w}`; battery `{soc, w, temp, silent_s, noodstroom_w, geladen_kwh, ontladen_kwh}` with `w` + = charging (same as the Homey drivers). Unknown values are `None`. Failures raise `DriverError(str)`.
  `REGISTRY: dict[str, type[Driver]]` keyed `generic_http`, `homewizard_p1`, `marstek_udp`; `make(name, settings) -> Driver`.
- Consumes: nothing.

- [ ] **Step 1: Tests with local fakes.** `homewizard_p1`: a `ThreadingHTTPServer` on `127.0.0.1` serving the `/api/v1/data` example of HomeWizard (fields `active_power_w`, `active_current_l1_a`..`l3`, `total_power_import_kwh`, `total_power_export_kwh`); assert `read()` maps them, a missing phase → `None`, connection refused → `DriverError`. `generic_http`: settings `read_url`, `json_paths` (`{"soc": "data.soc", "w": "data.power"}`), `write_url`, `write_method`, `write_body` with `{watt}`; assert the request body has the integer substituted and a non-`http(s)` URL is rejected at construction (`DriverError`). `marstek_udp`: a UDP socket thread on `127.0.0.1:<port>` answering JSON-RPC `ES.GetStatus` (fields `bat_soc`, `bat_power`, `ongrid_power`, `offgrid_power`, `total_grid_input_energy`, `total_grid_output_energy`) and `Bat.GetStatus` (`bat_temp`) and accepting `ES.SetMode` with `config.mode == 'Passive'`; assert a reply whose `id` differs or comes from another source address is ignored (timeout → `DriverError`), and that `set_power(-1200)` sends `passive_cfg.power` per the Local API Rev 3.1.2 (read section 3.6.2 at `https://static-eu.marstekenergy.com/ems/resource/agreement/MarstekDeviceOpenApi.pdf`; document the sign convention in the driver docstring and in the test, and keep `TESTED = False`).
- [ ] **Step 2: Run, expect failure.**
- [ ] **Step 3: Implement** the three drivers and the registry. Timeouts 5 s; `urllib.request` only; JSON path = dotted keys, numeric list indexes allowed. Marstek `settings`: `host`, `port` (default 30000), `max_w` is not a driver setting (battery config carries it).
- [ ] **Step 4: Run tests, expect pass. Commit** `feat(bridge): drivers for Marstek local API, HomeWizard P1 and generic HTTP`.

### Task 3: Protocol client, state and fallback

**Files:** Create `app/bridge/protocol.py`, `app/bridge/state.py`, `tests/test_bridge_protocol.py`.

**Interfaces:**
- Produces: `class Container(url: str, token: str, timeout: float = 8.0)` with `post(path: str, body: dict) -> dict` and `get(path: str) -> dict` (raises `ContainerError(str, status: int|None)`); `step_request(now: datetime, quarter: str, measurement: dict, version: str, history: dict|None) -> dict`; `status_request(now, version, override: dict|None) -> dict`; `valid_answer(answer: dict, now: datetime) -> bool` (same rules as `validAnswer` in the JS); `class State(path: str)` with `load()`, `save()`, attributes `previous: dict[str,str]`, `cache: {t_ms:int, answer:dict}|None`, `config: dict|None`; `fallback_answer(state, battery_names, quarter, now_ms) -> tuple[dict, str]` mirroring the JS fallback (cache row for this quarter ≤ 120 min old, else AUTO with `reden: 'geen plan'`).
- Consumes: protocol v1 field names as in `docs/protocol-v1.md`.

- [ ] **Step 1: Tests.** Request body equals the JS shape (`v: 1`, `t`, `kwartier`, `koppeling: 'bridge <version>'`, `meting.meter/zon/accus`, `historie` null); `valid_answer` rejects a missing `plan`, an expired `geldig_tot`, wrong `v`; `State` round-trips through a temp file and survives a corrupt file (starts empty, no exception); `fallback_answer` uses the cached row, ignores a 3 h old cache, returns AUTO otherwise; `Container.post` raises `ContainerError` with a readable message for connection refused, HTTP 401 (`token klopt niet`) and HTTP 400 whose text mentions the clock (Review Focus 4: message `de klok van de bridge wijkt meer dan 5 minuten af` when `t` is the cause, detected from the container's `fout`; check `app/control.py` for the exact message and use it).
- [ ] **Step 2: Run, expect failure. Step 3: implement. Step 4: run, pass.**
- [ ] **Step 5: Commit** `feat(bridge): protocol client, state file and fallback`.

### Task 4: Config stored in the container

**Files:** Create `app/bridgeconf.py`, `tests/test_bridgeconf.py`; modify `app/api.py`, `app/server.py`.

**Interfaces:**
- Produces: `bridgeconf.clean(payload: dict, battery_names: list[str]) -> dict` returning
  `{'meter': {'driver': str, 'settings': dict}|None, 'zon': [{'naam', 'driver', 'settings'}], 'accus': [{'naam', 'driver', 'settings', 'max_w': float|None}]}`; raises `bridgeconf.Invalid(str)` (Dutch message). Driver names must be in `bridge.drivers.REGISTRY`; battery names must be in the profile; settings values are `str|int|float` only, key and value length-limited, passwords never echoed back (`settings_for_dashboard` replaces `kind: 'password'` values by `'***'`).
  `api.api_bridge()` -> `{'config': {...}|None, 'min': {name: pct}, 'max_w': {name: W}}` for the bridge (reserve and `max_w` come from the profile `BatteryConfig`, overridable by the driver's own `max_w` only if lower); `api.api_bridge_zet(p)` stores `kv 'bridge_config'`; `GET /api/v1/bridge` needs the token (not the password); `POST /api/v1/bridge` is a dashboard action (password plus `X-Laadplanner: 1`) like `api_koppeling_zet`.
- Consumes: `settings.read_profile`, `kv_lees`, `kv_zet`, `DASHBOARD_ACTIES` pattern in `server.py`.

- [ ] **Step 1: Tests** (`test_bridgeconf.py`, pattern of `tests/test_discovery.py` with a live test server): valid config stored and returned by `GET` with bearer token; GET without token → 401; POST without password header → 403; unknown driver → 400; battery name not in profile → 400; password setting masked in the dashboard view but returned in full to the bridge; empty config → `{'config': None, ...}`.
- [ ] **Step 2: Run, expect failure. Step 3: implement. Step 4: pass.**
- [ ] **Step 5: Commit** `feat: bridge configuration in the container`.

### Task 5: Runner and entry point

**Files:** Create `app/bridge/runner.py`, `app/bridge/__main__.py`, `app/bridge/__init__.py`, `tests/test_bridge_runner.py`.

**Interfaces:**
- Produces: `runner.run_cycle(*, mode: str, container: Container, state: State, drivers: dict, config: dict, now: datetime, live: bool, version: str) -> str` with `mode in {'step','status'}`; returns the one-line summary (same shape as the JS summary: `Bridge <quarter> UTC | LIVE|PROEF | <source> | accu-1 LADEN, ...`). It measures (each driver in its own try/except), asks the container (step) or polls status, falls back (Task 3), calls `safety.decide`, executes commands through `driver.set_power` (`native_auto` is not available in the bridge: Marstek passive follow is the only AUTO, so a `native` method is rejected in config), isolates per-battery failures, saves state, honours `answer['sturen'] is False` as trial. `__main__`: env `BRIDGE_URL`, `BRIDGE_TOKEN`, `BRIDGE_LIVE` (`1` = live), `BRIDGE_STATE` (default `/data/bridge-state.json`); loop: every 60 s `status`, at each quarter boundary `step` (+ every hour `historie`), config refetched each minute from `GET /api/v1/bridge` (kept in state if the container is down); SIGTERM stops cleanly; logs to stdout with no token.
- Consumes: Tasks 1 to 4.

- [ ] **Step 1: Tests with fake drivers and a fake container object** (duck-typed `post`/`get`): normal step LIVE sets expected powers; trial mode sets nothing; `sturen: False` forces trial; Review Focus 1 (meter driver raises → batteries 0 W + report); 2 (one battery driver raises, other still commanded); 3 (container raises → cached plan used; restart with a new `State` from the same file still uses it); status mode without change does nothing; native method in config is rejected with a readable error.
- [ ] **Step 2: Run, expect failure. Step 3: implement. Step 4: pass.**
- [ ] **Step 5: Smoke test**: start `python -m bridge` against a locally running `app/server.py` with fake driver servers from Task 2 tests (in a test, not by hand); assert a step reaches `/api/v1/stap`. Commit `feat(bridge): runner and entry point`.

### Task 6: Dashboard setup "without Homey", compose service, status

**Files:** Modify `app/static/start.js`, `app/static/index.html`, `app/static/i18n/nl.json`, `app/static/i18n/en.json`, `app/api.py` (`controles`), `docker-compose.yml`, `.github/workflows/image.yml`; tests in `tests/test_dashboard_data.py`.

**Interfaces:** consumes `GET/POST /api/v1/bridge`, `bridgeconf` driver `describe()` via `GET /api/v1/bridge/drivers` (new, password; returns `[{naam, role, tested, settings: describe()}]`).

- [ ] **Step 1: Tests**: `controles` treats a link whose `koppeling` starts with `bridge` as a connected link (same `script` check as Homey, text says "bridge"); `/api/v1/bridge/drivers` lists the three drivers with `tested: false`; i18n parity test passes.
- [ ] **Step 2: Implement.** Start-tab step "Zonder Homey" (below the Homey step; both visible, Homey first): per role a driver select and the fields of `describe()`, battery rows follow the profile's battery names, Save posts to `POST /api/v1/bridge`; shows the three env lines to put in compose (`BRIDGE_URL`, `BRIDGE_TOKEN` with the real token shown only behind the password, `BRIDGE_LIVE=0`) and a note "untested drivers: start in trial". Compose: add service `bridge` (same image, `command: python -m bridge`, `read_only: true`, `cap_drop: [ALL]`, `./data-bridge:/data`, env from `.env`), commented out by default with the Linux `network_mode: host` note. CI format step gains `app/bridge`.
- [ ] **Step 3: Run the whole suite, ruff, JS syntax check; open the dashboard locally** (`DASHBOARD_TOKEN=dev DASHBOARD_DB=./dev.db python app/server.py`) and check the new step renders in the browser pane. Commit `feat: set up a bridge in the Start tab`.

### Task 7: Docs, changelog, release prep

**Files:** Create `docs/bridge.md`; modify `README.md`, `docs/protocol-v1.md`, `CLAUDE.md` (hard limits: the bridge is a second link, container still never talks to devices), `CHANGELOG.md`, `app/planner/__init__.py` and `pyproject.toml` (1.1.0 only at release).

- [ ] **Step 1: Write `docs/bridge.md`**: install in five steps (Linux host network, Docker Desktop IP), trial first, per driver a table row (what, tested no, how to report), troubleshooting for the five Review Focus cases, safety statement. README gets two install paths. `protocol-v1.md` documents `GET /api/v1/bridge` and `koppeling: bridge <version>`. `CLAUDE.md` Hard limits and Architecture mention the bridge.
- [ ] **Step 2: Run everything**: full unittest, `node tests/homey/test_uitvoerder.js`, `node tests/homey/run_cases.js`, ruff, format. All green.
- [ ] **Step 3: Open the PR** to `main`; release as 1.1.0 only when the owner says so.

## Self-review

- Spec coverage: bridge process and compose (Tasks 5, 6), safety shared with Homey (1), drivers Marstek/P1/generic (2), config pulled from the container (4, 5), dashboard setup (6), untested badge and trial default (2, 5, 6), docs (7). Custom `/data/drivers/` and the "test device" button are part 3 by the spec; `load_custom` is a stub only.
- Open risk named in the plan: Marstek sign conventions are not verified on hardware; the driver docstring, the test and `docs/bridge.md` must say so.
