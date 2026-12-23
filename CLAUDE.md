# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Laadplanner is a self-hosted charge planner and dashboard for home batteries, with Homey as the link to the devices.
The project is open source. The assignment and roadmap are in `docs/OPDRACHT.md`; read it first (mind the
"Stand na 0.7.0" notes and the points marked as dropped on 9 December 2026), and put its open decisions (paragraph 9)
to the owner before starting.

## Commands

Python 3.12+ and Node 20+ are needed (the system `python3` on macOS is too old). Run everything from the repo root.

```bash
python -m unittest discover -s tests                 # all Python tests (standard library only)
python -m unittest discover -s tests -p test_control.py   # one test file
python -m unittest discover -s tests -k timeutil     # tests matching a name
node tests/homey/test_uitvoerder.js                  # the Homey link, run outside Homey with fake devices
node tests/homey/run_cases.js                        # the safety cases shared with the bridge (tests/cases/safety)
python tests/tools/compare_fixtures.py               # Python planner vs the JavaScript reference, per fixture
```

`python -m unittest tests.test_x` does not work: the tests import `fixture_adapter` and `planner` through paths set up
by `discover -s tests`. From inside `tests/`, `python -m unittest test_control` works.

Lint (CI pins `ruff==0.15.7`): `ruff check app tests` and `ruff format app/planner app/bridge tests`. Formatting
applies to `app/planner`, `app/bridge` and `tests` only, not to `app/server.py`. CI also syntax-checks `app/static/*.js` and builds the Docker image.

Run the dashboard locally (needs internet for prices and weather unless `DASHBOARD_SCHADUW=0`):

```bash
cd app && DASHBOARD_TOKEN=dev DASHBOARD_DB=./dev.db python server.py   # http://localhost:8080
```

Regenerate the JavaScript-planner fixtures after changing the reference script:

```bash
INGEST_UIT=tests/fixtures/js_ingest node tests/tools/gen_fixtures.js homey/referentie/Laadplanner.js tests/fixtures/js_planner
```

## Architecture

Two parts that only meet over HTTP, with two possible links to the devices:

- **Container** (`app/`): the brain. `server.py` is a single `http.server` handler plus SQLite (no framework, standard
  library only) and serves the Dutch dashboard in `app/static/`. The logic lives in `app/planner/`.
- **Homey link** (`homey/Accu-Uitvoerder.js`): a HomeyScript that measures, asks the container, checks the answer
  against the safety rules and executes. It runs outside this process and is tested with a harness
  (`tests/homey/harness.js`) that fakes devices, variables, flow cards and the clock.
- **Bridge** (`app/bridge/`, `python -m bridge`, the optional `bridge` service in the compose file): the same job as the
  Homey link, run by us instead of by Homey (devices directly, or from a Homey Pro over its Web API: `drivers/homey.py`).
  It reads the meter, solar and batteries through drivers (`app/bridge/drivers/`), asks
  `/api/v1/stap` and `/api/v1/status`, checks the answer in `app/bridge/safety.py` and commands the batteries. It is
  trial unless `BRIDGE_LIVE=1`, and live it applies the last commands to fresh figures every minute; its config comes from `GET /api/v1/bridge` (`app/bridgeconf.py`, set in the Start tab).
  In the compose file it is a profile (`COMPOSE_PROFILES=bridge`). Guide: `docs/bridge.md`. The safety rules exist in JavaScript and Python and are pinned by `tests/cases/safety/`.

**Two modes**, selected by which Homey script is in the flow, never both at once:
- *Watching*: the old script `homey/referentie/Laadplanner.js` plans inside Homey and pushes to `/api/ingest`; the
  container stores history and runs **shadow mode** (`planner/shadow.py`): it makes its own plan and compares it.
- *Controlling*: `Accu-Uitvoerder.js` posts a measurement to `/api/v1/stap` every quarter and a small
  `/api/v1/status` every minute; `planner/control.py` answers with commands per battery and the plan. This is a pull
  protocol (HomeyScript cannot receive requests). Protocol v1 is specified in `docs/OPDRACHT.md` paragraph 7.

**Planner core** (`planner/core.py`): `make_plan(PlanInput) -> PlanResult` is a pure function (no network, database or
clock). It is a step-by-step port of the reference script and must keep deciding the same until a change is meant to
improve on it; `tests/test_planner_js.py` enforces this against `tests/fixtures/js_planner/` (recorded input and output
of the JavaScript planner). The surrounding modules: `sources.py` (prices, price forecast, weather, cached with back-off),
`config.py` / `settings.py` (household profile and planner settings in the database, validated, with a change log and
JSON export/import; example profiles in `app/profiles/`), `score.py` (daily score log), `week.py` (Monday review, own
calculation or Claude via `CLAUDE_API_KEY`; `sharing.py` filters what Claude gets, per item the user ticks), `advice.py` (preheating advice in `adviezen`).

**Setup**: `app/static/wizard.js` (installation wizard, state in kv `wizard`, borrows cards from `start.js`), battery presets
in `app/presets/accus.json`, `install.sh` for one-command installs and roll-outs. `tests/tools/fake_home.py` imitates two
Marsteks (firmware 148), a CT003 and a HomeWizard P1 meter for trying it out.

**Extension points**
- A device driver for the bridge: a class in `app/bridge/drivers/` registered in `REGISTRY`, with `describe()` for its
  settings and `TESTED = False` until it ran on real hardware.
- A battery brand for Homey: an entry in `DRIVERS` in `homey/Accu-Uitvoerder.js` (`read`, `auto`, `power`).
- A price source: a function in `_DAY_SOURCES` plus a name in `PRICE_SOURCES` in `app/planner/sources.py`; save a real
  answer under `tests/fixtures/sources/`.
- At most two batteries per profile: the history rows have two battery columns.

## Hard limits

- The container never talks to batteries, devices or Homey; only a link (the Homey script or the bridge) controls devices.
  Never run both on the same batteries. Safety in Homey (fuse per
  phase, reserve, cold, fresh data) has the last word; the container applies the same rules so its plan is realistic.
- Standard library only for the application; a dependency needs a strong reason and a pinned version.
- Times: stored and exchanged in UTC as `YYYY-MM-DDTHH:MM` (start of the quarter); calendar days and display use the
  configured time zone (Europe/Amsterdam). Test days with 92 and 100 quarters when touching time code.
- Write nothing outside `/data` (the compose file runs the container read-only); database changes must not break
  existing tables; a restart must lose no data.
- Do not change protocol v1 silently. In the plan row, index 0 and 4 are fixed (the Klimaat-Regelaar reads them).
- No secrets or personal data in the repo; everything via configuration or environment variables.
- Do not read `.env` and do not touch real devices or Homey; test with fixtures and simulated input.
- No big frameworks (Django, FastAPI, React) without asking first.

## Conventions

- New code and documentation in English; the dashboard stays Dutch. Existing Dutch names in `app/server.py` and the
  dashboard are converted later. Time-handling and API field names in the protocol stay as specified.
- Update `CHANGELOG.md` under *Unreleased*.
- One branch per phase or topic, with a pull request to `main` (`main` builds the image the owner runs).
