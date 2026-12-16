# Design: a bridge for homes without Homey, and an everyday phone UI

Date: 2026-12-14. Status: proposed (waiting for the owner's approval).

## Intent

The owner wants to share Laadplanner with people he knows (forum, friends). Not all of them have Homey, and some want
to talk to their battery directly (for example a Marstek over its local API). Homey stays the main route. Anyone must
be able to add their own device link without touching the planner. And the end user needs to see at a glance, on a
phone, how it is doing: now, today, savings, and whether everything works.

## Goals

1. A second link, the **bridge**, that does what `homey/Accu-Uitvoerder.js` does (measure, ask the container, check the
   safety rules, execute) without Homey, over the same protocol v1.
2. **Drivers as plugins**: built-in drivers for the Marstek local API, a HomeWizard P1 meter and a generic HTTP device,
   plus a folder where a user drops their own Python driver.
3. Everything configurable in the dashboard (devices, addresses, drivers), as for Homey today.
4. A phone-first **glance screen**, installable as an app (PWA), with statistics and a plain-words **health** page.
5. Ready to publish: README with two install paths, driver-writing guide, honest "tested / untested" per driver.

## Non-goals and anti-goals

- No cloud, no accounts, no multi-household. The container stays one household.
- No big frameworks, no new runtime dependencies (stdlib; `tzdata` as today). So no MQTT client and no YAML.
- Not Modbus, not Home Assistant, not MQTT in this round (the driver interface makes them possible later).
- Anti-goal: weakening the safety rules, or the container starting to talk to devices. A bridge that is easier to
  install but less safe than the Homey script is a failure.
- No sandbox for user drivers: a driver is code the user chose to run. The docs say so.

## Constraints

- Hard limit stays: **the container never talks to batteries or Homey.** The bridge is a separate process (second
  compose service, same image) and only it talks to devices. The container only stores the device configuration.
- Protocol v1 is unchanged. Additions only, and documented (the bridge config call below is new and additive).
- Safety rules (fuse per phase, reserve, cold, fresh data, valid answer, fallback to last plan then AUTO) behave
  exactly as in the Homey script, including AUTO as "follow the house" for batteries that cannot do it themselves.
- Write nothing outside `/data`; stdlib only; times in UTC `YYYY-MM-DDTHH:MM`; test 92 and 100 quarter days.
- Dashboard stays Dutch (English second via the existing i18n); new code and docs in English.
- No real devices or Homey are touched while building. Drivers are tested against recorded or simulated replies and
  ship as **untested on hardware** until someone reports otherwise (Marstek local API: UDP JSON-RPC, documented in
  Rev 3.1.2; HomeWizard P1 local API v1: HTTP `/api/v1/data`).

## Approaches considered

| | What | Trade-off |
|---|---|---|
| A. Bridge, separate process (**chosen by the owner**) | `bridge/` package in the repo, own service in compose | Keeps the hard limit and the safety layer apart from the planner. Cost: the safety logic exists twice (JS and Python). |
| B. Drivers inside the container | One service | Simplest install, but breaks the hard limit and puts device I/O in the planning brain. Rejected. |
| C. Wait for a Homey app | One link for everyone on Homey | Does not help people without Homey. Stays a later item (`docs/homey-app.md`). |

Within A, my calls (the owner may overrule):
- **Config lives in the container, the bridge pulls it.** The bridge only needs the URL and the token (environment
  variables). It fetches its device list and driver settings from a new `GET /api/v1/bridge` (token) every minute, so
  all setup is in the dashboard, like for Homey. No config file to edit.
- **Drivers are Python files** with a tiny interface: `read()` and `set_power(w)` for a battery, `read()` for a meter
  or solar source, plus a `describe()` with the settings the dashboard form should show. Built-ins live in
  `bridge/drivers/`; user drivers in `/data/drivers/` (mounted read-only into the bridge).
- **No-code option:** a `generic_http` driver (read: URL plus JSON path per value; write: URL, method and body
  template with `{watt}`), so many devices need no code at all.
- **One safety implementation per language, one shared test set.** The scenarios of `tests/homey/test_uitvoerder.js`
  become JSON cases (measurement, container answer, expected commands) that both the Homey harness and the bridge's
  Python tests run. A rule changed in one place fails the other until it is changed there too.
- **Network:** the bridge needs the LAN (UDP discovery for Marstek). On Linux compose uses `network_mode: host` for
  the bridge; on Docker Desktop the user types the battery's IP address instead. The docs say both.

## Parts and order (one branch and pull request each, tests and changelog in each)

1. **Bridge core (1.1.0).** Loop (every minute status, every quarter step), safety rules and follow-the-house in
   Python, fallback, trial mode (`sturen` and a bridge-side `LIVE`), `GET /api/v1/bridge`, shared case set, compose
   service, driver interface, built-in `marstek_udp`, `homewizard_p1`, `generic_http`. Start-tab step "Without Homey".
2. **Glance UI and health (1.2.0).** New home screen: big state (charging, discharging, idle, why, until when), SoC
   per battery, today's result, a green/orange/red health dot that opens a plain-words health page (each component:
   what is wrong, what to do). Statistics: savings per day/week/month against doing nothing, solar self-use, battery
   cycles, forecast accuracy. PWA: manifest, icons, offline shell, add-to-home-screen. Dark mode and large touch
   targets. Remote access: documented only (VPN such as Tailscale, never port-forwarding), plus password required.
3. **Plugin experience (1.3.0).** Custom drivers from `/data/drivers/`, dashboard form generated from `describe()`,
   a "test this device" button (reads once, never writes), discovery list for the bridge (Marstek broadcast), a
   "Writing a driver" guide with a worked example and a driver template, driver status table in the README.
4. **Publish polish (1.4.0).** README with two install paths and screenshots, FAQ, supported devices table
   (tested/untested, by whom), disclaimer, issue templates for "new driver", first-run checks, a short forum-post
   draft in `docs/`. Final read-through for personal data (device ids in fixtures, `homey/referentie/`).

Each part is releasable alone; Homey users see no change except the glance UI and health page.

## Left to the builder

File layout inside `bridge/`, the exact JSON shape of `/api/v1/bridge`, chart rendering (reuse `grafiek.js`),
icons, wording of health messages, how savings "against doing nothing" is computed (reuse the daily score log in
`planner/score.py` if it already has the baseline).

## Risks to watch

- Safety duplicated across two languages (mitigated by the shared case set).
- Drivers that no one has run on hardware: trial mode forced until the user switches live, and an "untested" badge.
- Marstek firmware differences (see follow-the-house): the Marstek driver defaults to passive-mode follow, as in the
  Homey script.
- A PWA over plain HTTP on the LAN cannot use service workers outside `localhost`: install-as-app and offline shell
  need HTTPS or a tunnel. The design degrades to a normal responsive page plus a home-screen shortcut over HTTP.
