# Contributing

Thanks for wanting to help. Laadplanner controls real batteries in real homes, so changes are judged first on
safety, then on whether they save money, then on everything else.

## Ground rules

- **The container never talks to batteries or to Homey itself.** Only a link controls devices: the
  Homey script (`homey/`) or the bridge (`app/bridge/`).
- **Safety in Homey has the last word** (fuse per phase, battery reserve, cold, fresh data). The container applies the
  same rules so its plan is realistic.
- **Standard library only** for the application. A dependency needs a strong reason and a pinned version.
- **No secrets or personal data** in code, tests or history: tokens, API keys, locations and Homey device ids come
  from configuration or the environment.
- **Do not change the protocol silently** (`docs/OPDRACHT.md`, paragraph 7). A new version must not break links
  still running the old one.

## Development

Requirements: Python 3.12+, Node.js 20+ (only for the Homey tests).

```sh
python -m unittest discover -s tests      # all Python tests
node tests/homey/test_uitvoerder.js        # Homey link
python tests/tools/compare_fixtures.py    # Python planner vs the JavaScript reference, per test case
pip install ruff==0.15.7 && ruff check app tests && ruff format app/planner tests
```

Try the wizard or the bridge without a battery: `python tests/tools/fake_home.py` imitates two Marsteks and a P1 meter.

Run the dashboard locally:

```sh
cd app
DASHBOARD_TOKEN=dev DASHBOARD_DB=./dev.db python server.py   # http://localhost:8080
```

### A new battery or price source

- **Battery**: add an entry to `DRIVERS` in `homey/Accu-Uitvoerder.js` with `maxW`, `read(caps)` (state of charge,
  power with + = charging, and what else the app knows; `null` for the rest), `auto(id)` and `power(id, w)`
  (+ = charging, 0 = hold). Take card ids and the sign from the app's source or documentation, add a test in
  `tests/homey/test_uitvoerder.js`, and say in the comment whether it ran on a real device.
- **Price source**: add a function to `_DAY_SOURCES` in `app/planner/sources.py` that returns the quarters of one
  local day as `{'from', 'marketPrice'}` (excl. VAT), plus a name in `PRICE_SOURCES`. Save a real answer under
  `tests/fixtures/sources/` and test against it, including the days the clock changes.

### The planner

`app/planner/core.py` is a pure function: `make_plan(PlanInput) -> PlanResult`. No network, database or clock in
there, which makes it easy to test. It must keep deciding like the reference script
(`homey/referentie/Laadplanner.js`) until a change is meant to improve on it. Then show the effect on the fixtures
and, ideally, on real history (the daily score log is the yardstick).

Regenerate the fixtures from the reference script:

```sh
INGEST_UIT=tests/fixtures/js_ingest node tests/tools/gen_fixtures.js homey/referentie/Laadplanner.js tests/fixtures/js_planner
```

### Code style

- New code, comments and docs in English; the dashboard text is Dutch (English follows later).
- Small functions with type hints, constants instead of magic numbers, docstrings that say *why*.
- Times are stored and exchanged in UTC (`YYYY-MM-DDTHH:MM`, start of the quarter). Calendar days use the configured
  time zone; test days with 92 and 100 quarters when you touch time code.
- Database changes must not break existing tables.

## Pull requests

- One topic per pull request, with tests. CI runs lint, tests and a Docker build on every pull request.
- Describe what changes for a household and how you verified it.
- Update `CHANGELOG.md` under *Unreleased*.
