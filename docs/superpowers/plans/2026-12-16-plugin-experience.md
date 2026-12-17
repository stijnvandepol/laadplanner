# Plugin experience (release 1.3.0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Someone without Homey can drop their own Python driver in a folder, pick it in the dashboard like a built-in one, press "test this device" to see what it reads (never writes), and find their Marstek battery with a scan; a guide and a template make writing a driver easy.

**Architecture:** The bridge (the only process that talks to devices) loads `*.py` drivers from a folder, wraps them in a time-boxed guard, and reports their catalogue (name, role, settings fields) to the container with the token. The container never runs that code: it validates settings against the reported field list and generates the form from it. "Test this device" and "scan" are jobs: the dashboard queues one in the container, the bridge polls for it every few seconds, runs `read()` / `discover()` only, and posts a filtered, scrubbed result back.

**Tech Stack:** Python 3.12 stdlib (importlib, threading, socket), existing vanilla JS dashboard and i18n, no new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-14-bridge-and-everyday-ui-design.md` (part 3: "Plugin experience"). Builds on release 1.2.0 (bridge core and glance UI are merged).

## Global Constraints

- Hard limit: the container never talks to batteries, meters or Homey, and never executes user driver code (no import of `/data/drivers` in the container process). Only the bridge runs drivers.
- No sandbox for user drivers: a driver is code the user chose to run; docs and the dashboard say so. But a bad driver must not take the bridge down (see Review Focus 1).
- A "test" never writes to a device: it calls `read()` (and `discover()` for a scan) only, never `set_power`.
- Protocol v1 unchanged; additions only (new bridge-token routes `POST /api/v1/bridge/drivers`, `GET`/`POST /api/v1/bridge/job`; new dashboard routes under `/api/bridge/`), documented in `docs/protocol-v1.md` and `docs/bridge.md`.
- Safety rules and trial default unchanged: a custom battery driver goes through the same `safety.decide` path; `TESTED` is always False for custom drivers; a custom battery driver that does not declare `HOLDS_LAST_POWER` is treated as `True` (the bridge sends 0 W holds, the safe side).
- Stdlib only; code and docs in English, dashboard Dutch with an English entry for every i18n key; write nothing outside `/data`; times UTC `YYYY-MM-DDTHH:MM`; no secrets or personal data in repo; settings passwords masked as `***` towards the dashboard, restored from the stored config, never logged or echoed in a result.
- Update `CHANGELOG.md` under Unreleased (no version bump; a release PR follows after merge). One branch `feat/plugins`, PR to `main`.
- Test: `PYTHONPATH=app:tests /Users/stijnvandepol/.local/bin/python3.13 -W error -m unittest discover -s tests`; `python3 -m ruff check app tests`; `python3 -m ruff format app/planner app/bridge tests`; `node tests/homey/test_uitvoerder.js`; `node tests/homey/run_cases.js`; JS syntax check over `app/static/*.js` (same as CI). Keep tests fast (no real sleeping beyond a few hundred ms).

## Review Focus

1. A broken custom driver never stops the bridge or other devices: syntax/import error, exception in `describe()`/constructor/`read()`, `read()` that hangs forever, a result that is not a dict or holds NaN/inf/huge numbers/huge strings, a thread that never returns. The loop keeps its one-minute rhythm; that device reads as failed (`None`), the rest continue; the problem shows in the load errors/reports.
2. The drivers folder: missing folder is the normal case and silent; non-`.py`, `_`-prefixed and hidden files skipped; symlinks resolving outside the folder refused; oversized file refused; a name that equals a built-in is refused (built-in wins); two files claiming one name: first by sorted filename wins, the other reported; invalid name (`^[a-z][a-z0-9_]{0,39}$`).
3. The reported catalogue is untrusted input (bridge token): bounded size and counts, field specs validated (`kind` in the allowed set, keys/labels bounded), stale or missing catalogue handled (a stored config naming a custom driver nobody reports is shown as "driver niet beschikbaar", never crashes, secrets of unknown drivers stay masked).
4. Jobs: never writes; secrets masked towards the dashboard and restored server-side; result filtered to the role's read keys, numbers only, error text scrubbed; one job slot, replaced by a new request; id mismatch or double result ignored; expired job shows "bridge reageert niet" rather than spinning; dashboard needs password + `X-Laadplanner: 1`, bridge routes need the token.
5. Safety unchanged: custom drivers can only produce the same readings and receive the same `set_power(int)` as built-ins; the shared safety cases and the trial default are untouched.

## File Structure

- Create: `app/bridge/drivers/custom.py` (loader, guard, catalogue), `app/bridge/jobs.py` (job execution), `app/bridge/check.py` (`python -m bridge.check FILE`), `docs/drivers.md`, `docs/examples/driver_template.py`, `docs/examples/demo_meter.py`, tests `tests/test_bridge_custom.py`, `tests/test_bridge_jobs.py`, `tests/test_bridgejobs_api.py`.
- Modify: `app/bridge/drivers/__init__.py` (`make` consults a merged registry, `discover` hook, catalogue helper), `app/bridge/drivers/marstek_udp.py` (discover), `app/bridge/__main__.py` (load, report, poll jobs between ticks), `app/bridge/runner.py` only if needed, `app/bridgeconf.py` (custom-aware validation and masking), `app/api.py`, `app/server.py`, `app/static/start.js`, `app/static/i18n/nl.json` + `en.json`, `app/static/style.css`, `docker-compose.yml` (comments), `docs/bridge.md`, `docs/protocol-v1.md`, `README.md`, `CHANGELOG.md`.

---

### Task 1: Load and guard custom drivers in the bridge

**Files:** Create `app/bridge/drivers/custom.py`, `app/bridge/check.py`, `tests/test_bridge_custom.py`; modify `app/bridge/drivers/__init__.py`, `app/bridge/__main__.py`.

**Interfaces:**
- Produces: `custom.load(directory: str | os.PathLike | None) -> LoadResult` with `LoadResult.registry: dict[str, type[Driver]]` (guarded subclasses) and `LoadResult.errors: list[{'bestand': str, 'fout': str}]` (`fout` scrubbed, at most 300 chars). A file defines one driver: module attribute `DRIVER` (a `Driver` subclass) and optional `NAME` (default: file stem). Rules from Review Focus 2. Loading runs each file in a worker thread with a 10 s timeout (module-level code that hangs is reported and skipped).
- `custom.guarded(cls) -> type[Driver]`: a subclass wrapper whose `read`, `set_power`, constructor and `validate` run in a daemon worker thread with `CALL_TIMEOUT_S = 10`; on timeout it raises `DriverError('driver timed out')` and refuses new calls with `DriverError('driver still busy')` until the stuck thread ends; exceptions other than `DriverError` become `DriverError('driver crashed: <type name>')` (no message text, to avoid leaking); `TESTED = False`; for `ROLE == 'battery'` and no explicit `HOLDS_LAST_POWER` on the class, `HOLDS_LAST_POWER = True`.
- `drivers.REGISTRY` stays the built-ins; add `drivers.registry() -> dict` (built-ins plus the currently loaded custom ones, built-ins win) and `drivers.set_custom(result_registry)`; `drivers.make(name, settings)` uses `registry()`. `drivers.catalogue(reg=None) -> dict[name, {'rol', 'verified', 'eigen': bool, 'velden': describe() output, 'zoeken': bool}]` (`zoeken` true when the class overrides `discover`, added in Task 3; define `Driver.discover` classmethod now returning `None` = unsupported).
- Bridge: `Bridge` loads the folder at start (`BRIDGE_DRIVERS`, default `/data/drivers`) and re-scans when the folder's file names/mtimes/sizes change (check each minute tick); on change it rebuilds drivers (existing `_ensure_drivers` key includes the loaded names). Load errors are logged once per change.
- CLI: `python -m bridge.check FILE [key=value ...]` loads one file with the same rules, prints name/role/fields from `describe()`, builds the driver with the given settings, runs `read()` once (never `set_power`) and prints the result; exit code 0/1.

- [ ] **Step 1: Write failing tests** (`tests/test_bridge_custom.py`, temp dirs, fast): good driver loads and works through `make`; syntax error, import error, no `DRIVER`, `DRIVER` not a Driver subclass, bad `describe()`, name equals built-in, duplicate name, invalid name, `__init__.py`/`.txt`/hidden/`_x.py` skipped, symlink outside refused, oversized file refused, missing dir silent; module-level infinite loop times out (patch `LOAD_TIMEOUT_S` small); `read()` that sleeps forever times out and the next call says busy while the thread lives and works again after it ends; raising `ValueError('secret=hunter2')` surfaces only `driver crashed: ValueError`; non-dict / NaN results reach the runner as `None` values (use `runner._read`); battery without `HOLDS_LAST_POWER` gets True, explicit False kept; `TESTED` forced False; the CLI runs the template-like good driver and reports a failing one with exit 1.
- [ ] **Step 2: Run, expect failure. Step 3: Implement. Step 4: Full suite + ruff; commit** `feat: load and guard custom drivers in the bridge`.

### Task 2: Report the catalogue and use it in the container

**Files:** Modify `app/bridgeconf.py`, `app/api.py`, `app/server.py`, `app/bridge/__main__.py`, `app/bridge/protocol.py` if a `post` helper is missing; create `tests/test_bridgejobs_api.py` (catalogue part; jobs added in Task 3) or extend `tests/test_bridgeconf.py`.

**Interfaces:**
- Consumes: `drivers.catalogue(...)` and `LoadResult.errors` from Task 1.
- Produces: `POST /api/v1/bridge/drivers` (bearer token) body `{'drivers': {name: {'rol','velden'}}, 'fouten': [{'bestand','fout'}], 'versie': str}`; the container validates and stores it under kv `bridge_drivers` as `{'t': <UTC iso>, 'drivers': {...}, 'fouten': [...]}` (only custom ones; `verified` forced False, `eigen` True); answers `{'ok': True}`. Limits: at most 20 custom drivers, 40 fields each, key/label/default bounded, `kind` in `{'text','number','password'}` plus whatever kinds built-ins use (read `generic_http`), name pattern as in Task 1, names equal to built-ins rejected; invalid body → 400 and nothing stored.
- `bridgeconf.catalogue(con_or_kv) -> dict`: built-ins plus reported custom entries; `bridgeconf._fields`, `_driver`, `_secret_keys`, `settings_for_dashboard`, `restore_masked`, `clean` use it (custom drivers validated by the reported field list: unknown keys refused, required present, values text/number; role from the reported `rol` must match the slot; `Driver.validate` cannot run for custom ones in the container, the bridge validates at build/test time). An unknown driver name keeps today's behaviour (refused on save; masked everything on display).
- `GET /api/bridge` (dashboard) returns `drivers` including custom entries with `eigen: true`, `verified: false`, plus `fouten` (load errors) and `bridge_gezien` (when the catalogue was last reported, or null). The bridge posts its catalogue when it changed and at least once an hour (so a container restart with a lost kv is healed).

- [ ] **Step 1: Failing tests:** valid report stored and shown; oversize/invalid kind/builtin name/extra types rejected with nothing stored; a custom driver can be saved in a slot only when reported, with its settings validated by the reported fields and role; passwords of a reported `password` field are masked towards the dashboard and `***` restored on save; a stored config naming a no-longer-reported driver still loads (everything masked) and can be removed; the report route needs the token; bridge side: reports on first tick, again only when changed, hourly refresh, failure to report never stops the cycle.
- [ ] **Step 2: Run, expect failure. Step 3: Implement. Step 4: Full suite + ruff; commit** `feat: report custom drivers to the container and validate against them`.

### Task 3: "Test this device" and device scan (jobs)

**Files:** Create `app/bridge/jobs.py`, `tests/test_bridge_jobs.py`; modify `app/api.py`, `app/server.py`, `app/bridge/__main__.py`, `app/bridge/drivers/__init__.py` (hook), `app/bridge/drivers/marstek_udp.py`, `tests/test_bridgejobs_api.py`.

**Interfaces:**
- Dashboard routes (password + `X-Laadplanner: 1` for POST): `POST /api/bridge/job` body `{'soort': 'test', 'slot': 'meter'|'zon'|'accus', 'driver': str, 'settings': {...}, 'naam': str|None}` or `{'soort': 'zoek', 'driver': str}` → `{'id': str}`; settings validated like `clean` (masked `***` restored from the stored config of that slot/name); `GET /api/bridge/job?id=...` → `{'staat': 'wacht'|'bezig'|'klaar'|'verlopen', 'soort', 'resultaat': {...}|None}`. One job slot (kv `bridge_job`): a new request replaces the old; a job older than 60 s is `verlopen`.
- Bridge routes (token): `GET /api/v1/bridge/job` → `{'job': {id, soort, driver, settings, slot}|None}` and marks it `bezig`; `POST /api/v1/bridge/job` `{'id', 'ok': bool, 'resultaat'?: {...}, 'fout'?: str}`; ignored when the id is not the current job or it is already `klaar`.
- `jobs.run(job, registry) -> dict` in the bridge: `test` builds the driver (constructor errors reported), calls `read()` once and returns `{'ok': True, 'lezing': {key: number|None for keys of the role (drivers.READ_KEYS; phases_a as list of numbers/None)}, 'ms': int}` or `{'ok': False, 'fout': scrubbed text <= 300 chars}`; never calls `set_power`. `zoek` calls `cls.discover()` (classmethod, returns `list[{'naam': str, 'host': str, 'info': str}]` or None = unsupported, at most 20 entries, bounded strings) with a 10 s guard.
- Bridge loop: between minute ticks wake every `JOB_POLL_S = 5` seconds, call `GET /api/v1/bridge/job`, run and post a result; a failing poll is logged at debug level only; a job never delays the next tick by more than its own guard time.
- `MarstekUdp.discover()`: UDP broadcast `{"id": n, "method": "Marstek.GetDevice", "params": {"ble_mac": "0"}}` to port 30000 for 3 s, collecting `result.ip`/`device`/`ver`/`wifi_name` per reply; unverified on hardware (docstring says so, `TESTED` stays False); a send/bind error returns an empty list with no exception.

- [ ] **Step 1: Failing tests:** job lifecycle through the API functions (create, bridge fetch marks `bezig`, result stored, dashboard polls `klaar`); replacement of an unfinished job; expiry; wrong id / double result ignored; a test job never calls `set_power` (fake driver whose `set_power` raises AssertionError); result filtering (extra keys, strings, NaN dropped) and scrubbing of a URL with a token in the error; masked secret restored and never present in the dashboard-visible job/result; `zoek` for a driver without `discover` → clear error; Marstek `discover` against a local UDP responder on 127.0.0.1 (patch the broadcast address) parses replies and ignores garbage; poll loop timing with a fake clock/wait; routes need the right credentials.
- [ ] **Step 2: Run, expect failure. Step 3: Implement. Step 4: Full suite + ruff; commit** `feat: test a device and scan for Marstek batteries from the dashboard`.

### Task 4: Dashboard: custom drivers, test button, scan

**Files:** Modify `app/static/start.js` (and a new `app/static/bridge-tools.js` if `start.js` would pass about 500 lines; add it to the CI JS syntax list), `app/static/index.html` if a script tag is needed, `app/static/style.css`, `app/static/i18n/nl.json`, `en.json`, `tests/test_glance_ui.py`-style static tests in a new `tests/test_start_plugins.py`.

**Interfaces:** consumes `GET /api/bridge` (`drivers[name].eigen`, `.zoeken`, `fouten`, `bridge_gezien`), `POST /api/bridge/job`, `GET /api/bridge/job?id=`, `POST /api/v1/bridge` (existing).

- [ ] **Step 1: UI.** In the "Zonder Homey" step: driver `<select>` marks custom drivers ("eigen driver") and untested ones; the form comes from `velden` as today; per device row a button "Test dit apparaat" (reads once, says it never writes) that posts a test job with the current unsaved form values and polls every 1 s up to 60 s, showing: a spinner-free status line ("wachten op de bridge…", "bridge reageert niet, draait hij?"), then a readable result: values with units (W, %, °C, kWh), and for a battery an interpretation line of the sign ("meetwaarde +350 W: de accu laadt volgens deze driver") and for a meter ("+ = afname van het net"), so a wrong sign is spotted before going live; errors in plain words. For drivers with `zoeken`: a button "Zoek apparaten" listing found devices; clicking one fills the host field. A panel "Eigen drivers" lists load errors per file (file name + message) and when the bridge last reported; a short text "Een eigen driver is code die jij zelf draait; er is geen afscherming" with a link to `docs/drivers.md`. Everything via `textContent`; targets >= 44 px; works at 360 px; no horizontal scroll; i18n nl+en parity.
- [ ] **Step 2: Verify in the built-in browser** with the dashboard on a free port and a Python stub that plays the bridge (posts a catalogue incl. one custom driver and one load error, serves a job result) kept under /tmp, not committed: custom driver in the select, form from reported fields, test result for a battery and a meter (sign line), "bridge reageert niet" state, scan list fills the host field, 360 px, dark mode. Reset viewport, stop servers, remove temp files.
- [ ] **Step 3: Tests/lint, JS syntax; commit** `feat: dashboard form for custom drivers with test and scan buttons`.

### Task 5: Writing a driver: guide, template, docs

**Files:** Create `docs/drivers.md`, `docs/examples/driver_template.py`, `docs/examples/demo_meter.py`; modify `docs/bridge.md`, `docs/protocol-v1.md`, `README.md`, `docker-compose.yml` (comments), `CHANGELOG.md`.

- [ ] **Step 1: `docs/drivers.md`:** what a driver is; the contract (roles, `read()` keys per role and units/sign conventions copied from `drivers/__init__.py`, `set_power`, `describe()` field kinds, `validate`, `HOLDS_LAST_POWER`, `TESTED`, `DRIVER`/`NAME`); where to put the file (`./data-bridge/drivers/` with the compose example, or `BRIDGE_DRIVERS`); how to try it (`python -m bridge.check`, the dashboard "Test dit apparaat"); the guard (10 s time limit, crashes are reported as the type only, no sandbox: you run your own code); safety (your battery driver is subject to the same rules, start in trial, check the sign with a small power); worked example `demo_meter.py` (a made-up HTTP meter returning JSON; clearly marked an illustration) and a fill-in `driver_template.py`; how to share a driver and mark it tested (issue template comes in part 4). Both example files must pass `python -m bridge.check` (add a test that loads them).
- [ ] **Step 2: Update `docs/bridge.md`** (custom drivers section, test button, scan, new troubleshooting lines), `docs/protocol-v1.md` (the new bridge routes, additive), README (driver status table: built-in drivers with TESTED yes/no and role; link to the guide), compose comments (drivers folder under the data volume), CHANGELOG Unreleased. Every claim matches the code.
- [ ] **Step 3: Full suite + ruff; commit** `docs: guide for writing a driver, examples and driver table`.

## Self-review

- Spec coverage (part 3): custom drivers from a folder (T1), form from `describe()` (T2, T4), test button reads only (T3, T4), discovery list for Marstek (T3, T4), guide + template + worked example + driver status table (T5).
- Risk named: executing user code in the bridge: bounded by the guard (T1) and the explicit "no sandbox" wording (T4, T5); the container never imports it (Global Constraints, T2).
