# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- **Homey script, trial from the dashboard:** with steering off in the dashboard and `LIVE = true` in the script, a
  container that could not be reached made the script command the batteries from the saved plan or on AUTO. The script
  now remembers that the dashboard said trial and commands nothing until the container says otherwise.

### Added
- `docs/safety.md` (what is guarded and what is not), `docs/privacy.md` (what is stored and what leaves your home),
  `NOTICE.md`, `SUPPORT.md` and `CODE_OF_CONDUCT.md`.

### Upgrade
- Copy the Homey script again from the Start tab (it is now `homeyscript 1.4`).

## [1.5.0] - 2026-12-30

### Added
- **HomeWizard Plug-In Battery** (bridge): steered in modes through the P1 meter, from HomeWizard's API v2. Not run on
  real hardware. `python -m bridge.homewizard <address>` makes the token.
- **All supported batteries in the wizard:** Sessy, Zendure SolarFlow, Indevolt SolidFlex and PowerFlex and Anker SOLIX
  join the Marsteks. Every battery that never ran on real hardware says so. Figures from the makers' own pages.
  A battery that does not guard 12% itself starts at a 15% reserve, and the wizard refuses less than 13% for it.
- Optional `proef` field in `/api/v1/stap` and `/api/v1/status`: a link on trial says so.

### Changed
- On a phone the title and language share one row and the tabs scroll sideways on one row.
- The first messages no longer assume Homey.

### Fixed
- The dashboard said *live* while the bridge or script was on trial, or while steering was off.
- **Homey script, fuse:** without a current on any phase (no meter, or a meter that gives none) it charged from the
  grid at full power. It now holds the battery and reports *zekering onbekend*, as the bridge already did and the
  README says.
- **Homey script, meter that stands still:** when Homey kept showing the meter's last value, following the house added
  the battery's own power again every quarter, up to full power. A meter that gives exactly the same figures while a
  battery changed by more than 200 W now counts as no meter: the batteries hold at 0 W until a figure changes.
- **Cold, both links:** a battery below 1 °C no longer takes solar surplus while following the house; before, the cold
  rule only stopped charging from the grid. A battery that reports no temperature is not covered by this rule.
- **Homey script, back to trial:** when the dashboard stops the steering, a battery that keeps its last power
  (`homey_target_power`) is handed back to its own control once, instead of going on with the last command.
- **Homey script:** a plan with rows that are not lists is refused, and one already in the cache no longer stops the
  script before it can fall back.
- **Bridge:** a power too large to be a number no longer stops the minute refresh, and when the safety check itself
  fails every battery is held at 0 W and it is reported.

### Upgrade
- Copy the Homey script again from the Start tab (it is now `homeyscript 1.3`): the old one misses the two safety
  fixes above, and with it a trial is still shown as live.

## [1.4.0] - 2026-12-23

### Added
- **Installation wizard** on the tab Start, by itself on an installation that was never connected: link, batteries, home,
  contract, connecting and a live check, ending on trial. The Marstek Venus E is preselected
  (`app/presets/accus.json`); 800 W or 2500 W per battery. `GET`/`POST /api/wizard`.
- `install.sh`: install or update with one command, or unattended with options and a prepared profile. `docs/deploy.md`:
  what it runs on (measured), rolling out to several sites.
- The bridge is a Compose profile: `COMPOSE_PROFILES=bridge` in `.env` starts it. `BRIDGE_NETWORK`, `LAADPLANNER_PORT` and
  `LAADPLANNER_VERSION` in `.env`; `BRIDGE_TOKEN` falls back to `DASHBOARD_TOKEN`.
- **Choose what the AI gets**: per item on the Week tab, with a view of exactly what is sent. What is not shared is not
  adjusted by Claude either. Everything stays shared until you change it. `GET`/`POST /api/ai`, `GET /api/ai/voorbeeld`.
- **Devices from Homey** (bridge): meter, solar and battery through the local Web API of a Homey Pro, with search.
- **Sessy, Zendure, Indevolt and Anker SOLIX** directly (bridge), from the makers' own API descriptions. A battery without a
  countdown is handed back to its own control (or told 0 W) on stop and on trial; AUTO can be left to the battery itself.
  None of them has run on real hardware yet.
- **More meters for the bridge:** Marstek CT003 and CT002 directly (`marstek_ct`), YouLess LS120, Shelly Pro 3EM and 3EM,
  SlimmeLezer, and any reader that passes on the raw P1 telegram. The Start tab names devices instead of drivers and says
  what to switch on. None of them has run on real hardware yet.
- **More Marstek batteries in the wizard:** Venus E 2.0, A and D, with their extra modules.
- `install.sh --devices FILE`: the meter and batteries of a site, filled in while rolling out.
- Phase per battery (optional, 1 to 3), for the fuse check.
- Issue templates for a new device and for a test report; `tests/tools/fake_home.py` imitates two Marsteks and a P1 meter.

### Changed
- **Charts on one scale**: on the tab Nu price, battery level and consumption share one time axis (last 12 hours
  measured, then the plan); on the tab Dag consumption and solar share one kW axis.
- README as a short page with two quick starts; the rest moved to `docs/homey.md`, `docs/settings.md` and `docs/faq.md`.
- **The bridge looks every minute instead of every quarter** when it runs live: AUTO follows the house, the fuse is
  watched while charging, and a Marstek command is renewed (countdown 5 minutes instead of 16). Meant for Marstek firmware
  150 or newer (158 on a Venus C or E 2.0).
- The bridge measures as soon as the first batteries are saved instead of at the next quarter.

### Fixed
- A release that failed is also finished when the battery was removed or replaced in the meantime, and after a restart
  in trial. A battery that keeps its power and cannot be read is told to stop. A power from Homey that is too old no
  longer counts as 0 W.
- **Fuse with several batteries (Homey script and bridge).** Each battery got all the room left on the busiest phase, so two
  on the same phase could together go past the main fuse. They now share it; with the phase filled in each uses its own.
  A battery that stops delivering, or goes over to charging, counts the demand it was hiding, also for the others. **Homey users: copy the script
  again from the tab Start.** With two batteries and no phase filled in, charging can be slower than before.
- A planner setting you change while the weekly review runs is kept; the review used to put the old value back.
- A main fuse smaller than 25 A now counts in the Homey script and the bridge too, not only in the plan.
- The generated Homey script now carries the power limit of the profile (`maxW`), so a battery on a normal socket stays
  at 800 W when it follows the house too.
- `marstek_udp` with real firmware: request ids fit in 16 bits (most answers would have been refused), 2 s of rest after a
  reply, one resend, power from `ongrid_power` when `bat_power` is missing (Venus E 3.0 firmware 148), counters at 0 are
  unknown, temperature in tenths. The search repeats its question. Still not run on hardware by this project.

### Upgrade
- Without Homey and with a `docker-compose.yml` from before this version: take the new file and put
  `COMPOSE_PROFILES=bridge` in `.env`.
- Make a copy of `data` first if you may want to go back: 1.3.0 cannot read a profile saved by this version.

## [1.3.0] - 2026-12-17

### Added
- Custom bridge drivers: `*.py` files in the bridge's drivers folder (`BRIDGE_DRIVERS`, default `/data/drivers`, so
  `./data-bridge/drivers/` in the compose example). The bridge rescans the folder, reloads a file only when its content
  changed and runs every call into a driver under a 10-second guard. There is no sandbox: a custom driver is code you run
  yourself. A custom driver is never marked tested; a custom battery defaults to `HOLDS_LAST_POWER = True`.
- `python -m bridge.check FILE [key=value ...]`: load and read one driver file, never sets a power.
- Start tab: the settings form of a custom driver comes from its `describe()`; **Test dit apparaat** (reads once, never
  writes), **Zoek apparaten** (Marstek, UDP broadcast, needs host networking on Linux) and the panel *Eigen drivers* with
  load errors.
- `POST /api/v1/bridge/drivers`, `GET` and `POST /api/v1/bridge/job` (bridge, bearer token) and `POST /api/bridge/job`,
  `GET /api/bridge/job?id=` (dashboard): additive, see `docs/protocol-v1.md`. A test job restores a saved `***` password
  only when no other setting of that device changed.
- `docs/drivers.md`: how to write a driver, with `docs/examples/driver_template.py` and `docs/examples/demo_meter.py`
  (both tested), and a driver status table in the README.

### Fixed
- The Start tab's automatic refresh of the bridge settings no longer runs after the bridge form was touched, so typing is
  not overwritten.
- A masked (`***`) number setting of a custom driver (a secret-looking name such as `pin`) is no longer lost on the
  next save: the Start tab shows a masked value in a password input, never in a number input, and the server restores
  the stored number; a retyped value is saved as a number. Masking stays fail-closed; a password is always stored as
  text.
- A test or search job the bridge picked up gets 45 s from the pickup (`JOB_BUSY_S`) instead of expiring 60 s after it
  was asked for; when it does expire the dashboard says the device did not answer in time, not that the bridge is
  silent. `GET /api/bridge/job` answers an extra `opgehaald` field (additive).
- "Bridge last seen" also counts the bridge's configuration fetches and job polls (written at most once a minute), so a
  healthy bridge no longer shows up to an hour old.
- Bridge stop: once SIGTERM or SIGINT arrives no new job is fetched or started, a running test or search is left
  behind at once and no tick follows, so the 0 W holds go out promptly. The compose example sets
  `stop_grace_period: 60s` on the bridge (Docker's 10 s default could kill it during the holds).
- The bridge calls a custom driver's `validate` (under the guard) before it builds a device and in a test job; a
  failure leaves the device broken with the driver's message. `bridge.check` does the same.
- A test whose previous read of the same driver still hangs answers `driver still busy` at once instead of starting
  another thread per click.
- A FIFO or other non-regular file named `*.py` in the drivers folder no longer blocks the folder scan.
- `bridge.check` replaces every command-line setting value by `***` in a driver's error text.
- The driver template has no `NAME` (the file name is the name), so two copies no longer clash; the demo meter also
  catches a garbled HTTP answer. Docs: `geheim` in `GET /api/v1/bridge`, `BRIDGE_DRIVERS` in the bridge's variable
  table, empty optional fields are absent from `settings`, `watt` is an int within +-100000, the English button names.
- Saving the bridge form no longer keeps a saved `***` password for a device whose address, other setting, driver or
  name changed: the save is refused (nothing stored) until the password is typed again, as for a test. Before, someone
  with the dashboard password could point a device at their own host and the bridge would send it the stored secret.
- A job poll right after an expired job was purged no longer fails when the clock stepped back; the driver report is
  written under the same lock as the other writers; the dashboard's auto-refresh survives a missing `start.js`.

## [1.2.0] - 2026-12-16

### Added
- The bridge (`app/bridge/`, `python -m bridge`): a second link next to the Homey script, for a setup without Homey. It
  reads the meter, solar inverters and batteries over the network, asks `/api/v1/stap` and `/api/v1/status`, checks the
  answer against the safety rules and commands each battery. Trial by default (`BRIDGE_LIVE=1` for live); state in
  `BRIDGE_STATE` (default `/data/bridge-state.json`). Guide: `docs/bridge.md`.
- Bridge drivers `marstek_udp`, `homewizard_p1` and `generic_http`. All are marked untested (`TESTED = False`); the
  Marstek sign conventions are not verified on hardware.
- Safety rules shared between `homey/Accu-Uitvoerder.js` and `app/bridge/safety.py`, pinned by the cases in
  `tests/cases/safety/` (`node tests/homey/run_cases.js`, and the Python tests).
- Start tab: step *Zonder Homey* to choose the drivers and settings of the bridge, with the lines for your `.env`.
- Commented `bridge` service in `docker-compose.yml`.
- `GET /api/v1/bridge` (bearer token): the device configuration for the bridge, with `min` and `max_w` per battery from
  the profile; `GET /api/bridge` and `POST /api/v1/bridge` for the dashboard (passwords masked, a `***` keeps the
  stored value).
- `sturen` in step and status answers, when the dashboard decided; the link remembers `sturen: false` until it sees
  `true` (see `docs/protocol-v1.md`).
- Overzicht tab, the landing tab for returning users: what the batteries do now and until when, the level per battery,
  today's result, a health line and a *Cijfers* section (saving, own use, cycles, forecast error). Phone guide:
  `docs/phone.md`.
- `GET /api/overzicht` and `GET /api/cijfers` (behind the dashboard password) feed the tab. The statistics
  (`app/stats.py`) are pure functions over the score log; only complete days (at least 80 measured quarters, before
  today) count in the week and month totals.
- `lad` and `ont` in the score log: gross kWh charged into and discharged from the batteries per day, the basis of
  the cycle count. Days logged before this have no cycle figure.
- Verdict banner at the top of the Status tab (*All working*, *Attention*, *Fault*, *Waiting for data*).
- Web app manifest, service worker and icons: the dashboard can be added to the home screen. The service worker
  (shell only, never `/api/`) registers over HTTPS or on localhost. The manifest, `/sw.js` and the icons are served
  without the password because browsers fetch them without credentials; they hold no personal data.

### Changed
- Static files are sent with `Cache-Control: no-cache`: the browser fetches static files again instead of using an
  old copy.
- The stored plan status now has a `reden` field (the reasons of the commands, or null), shown in the Overzicht tab.
- The Status check of the link says *bridge* when the last message came from the bridge (`koppeling: "bridge <version>"`).
- Without phase currents (no meter, meter failed, or a meter without phases) the bridge replaces a LADEN command by a
  hold at 0 W with the report `zekering onbekend, laden gestopt`; stricter than the Homey script.
- The bridge holds a battery with an unknown state of charge at 0 W (`soc onbekend, accu vastgehouden`), and sends a
  0 W hold to a battery whose driver keeps its last power (`generic_http`) when it stops, when the dashboard switches
  it to trial and when the battery is no longer configured.
- `generic_http` replaces `{watt}` in `write_url` too, so a device that takes its power by GET works.

### Fixed
- `homey/Accu-Uitvoerder.js` dropped `sturen` from a status answer, so a dashboard set to "niet sturen" did not stop
  a change delivered by the status call; it now runs that call as a trial too.

### Security
- The bridge never follows HTTP redirects and ignores proxy environment variables.
- URL secrets (user info, query string) and the token are scrubbed from bridge logs and reports; the state file is
  created with mode 0600. Settings of the kind `password` are masked in the dashboard, but no built-in driver has
  such a setting yet: URLs and bodies (for example of `generic_http`, which may hold a token) are visible to anyone
  with the dashboard password.

## [1.0.3] - 2026-12-13

### Changed
- `homey/Accu-Uitvoerder.js`: AUTO on a `marstek_venus` is now done by the script itself ("follow the house") in
  passive mode, because the battery's own `marstek_auto_mode` is accepted but not carried out on some firmware (Venus
  E 3.0, firmware 148). Per step: house demand = P1 minus what the batteries do, shared over the batteries on AUTO,
  90% of it when delivering (`FOLLOW_FACTOR`), solar surplus stored, nothing below 100 W (`FOLLOW_MIN_W`), within the
  reserve (500 W at most within 5% above it), the maximum power and the fuse. `autoMethod: 'native'` per battery keeps
  the battery's own AUTO. The fallback (no container, no valid plan) follows the house too; without a P1 value the
  batteries hold at 0 W and a notification is posted.
- New notification: a battery on AUTO that delivers less than 100 W while the house draws more than 400 W and the
  battery is more than 5% above its reserve.
- README FAQ: why AUTO is done by the script, and what helps when a Marstek on firmware 148 stops taking commands.

## [1.0.2] - 2026-12-10

### Changed
- Solar learning is more robust: per hour over the last 14 days, only hours with the sun more than 5 degrees above
  the horizon, readings above 1.2 x the installed kWp dropped, and a median of measured/forecast weighted by yield
  instead of an average. It only learns from what the scripts already send (solar per quarter), never from Homey
  Insights, and starts after 3 days of usable hours.
- *Week* tab: a table with measured and forecast solar per day and the error in percent.
- *Status* tab: while the old Laadplanner steers through `/api/ingest`, the check *sturing* is ok ("Laadplanner
  stuurt") and the battery checks also read the old script's history.
- Battery names from a link are matched case-insensitively ('Venus1' finds 'venus1'), aliases included, also on
  `/api/v1/stap`; the answer uses the names the link sent.

## [1.0.1] - 2026-12-10

### Changed
- A fresh installation (no profile saved, script never seen) opens on the tab *Start*. In step 2 you pick an example
  profile and the number of batteries right there; the rest stays in *Instellingen*.

### Changed
- `docker-compose.yml` passes `DASHBOARD_URL` on; `.env.example` explains the generated token and `DASHBOARD_URL`.

## [1.0.0] - 2026-12-10

### Added
- Supplier presets for a dynamic contract (`app/presets/leveranciers.json`): ANWB Energie, Zonneplan, easyEnergy,
  NextEnergy and Energiedirect. Choosing one in *Instellingen* sets the price source to day-ahead via EnergyZero and
  takes over the supplier's purchase fee per kWh. Each entry has its source and the file its check date; the figures
  were taken from a comparison site that cites the suppliers' own pages, and another site gave different numbers for
  some of them, so check with your supplier. Frank Energie remains its own price source; there is no preset for Tibber
  because no reliable figure was found.
- README: a FAQ with honest answers on savings, risks, fallback, privacy and contracts.
- `docs/protocol-v1.md`: the link protocol on one page. README: install and Homey chapters follow the Start tab.
- Day/night tariff next to the fixed tariff: `fixed_price_night` (0 = one price all day), `night_start_hour` and
  `night_end_hour` in the profile; the weekend counts as night. The plan and the dashboard use the right price per
  quarter.
- Profile field `pv_kwp` (installed solar power, 0 = unknown). When set it replaces the fixed start value of the
  solar factor (kWp x 0.8); the planner keeps learning the real yield as before. One value for the whole installation,
  with the one roof direction of the profile: separate roof groups with their own direction are not supported yet.
  With 0 the plans are unchanged (fixtures still match).
- Discovery of Homey devices: start the script with the argument `ontdek` and it reports the names, classes and
  capabilities of your devices to `POST /api/v1/ontdek`. In the tab *Start* you pick the meter, the solar inverters and
  the batteries (suggestions are guessed); the container then writes `METER`, `SOLAR` and `BATTERIES` into the script it
  hands out. The choice never travels at run time, so protocol v1 and the script's own safety rules are unchanged
  (this replaces the idea of a `koppeling` object in the answer).
- Tab *Start*: a guided setup in four steps (password, the script for Homey with a copy button, the profile, trial or
  live), each with a tick when done. A first part of the wizard of the roadmap; discovery and solar per roof group follow.
- The token for the Homey link is generated at the first start and kept in the database; `DASHBOARD_TOKEN` stays an
  override. `GET /api/v1/script` hands out `homey/Accu-Uitvoerder.js` with the address and the token filled in, and
  `GET /api/v1/koppeling` returns them for the dashboard; both need `DASHBOARD_WACHTWOORD`. `DASHBOARD_URL` sets the
  address when the browser's one is not the one Homey should use. The image now contains the script.
- Protocol v1, additive: the answer can carry `sturen: true|false`, set from the dashboard (`POST /api/instellingen`
  is untouched; use `POST /api/sturing` with `{"sturen": false}`). A script that sees `false` runs as a trial,
  a missing field leaves the script's own `LIVE` in charge, so old script and container pairs keep working.
- Tab *Status*: a checklist of what runs (container, password, token, script last seen, who is in control, profile,
  meter, each battery, each data source), each problem with a plain sentence on what to do. `GET /api/status`.
- The dashboard speaks Dutch and English. The language follows the browser and can be switched in the header; the
  texts live in `app/static/i18n/nl.json` and `en.json` (a test keeps them in step). Texts that the server itself
  produces, such as the names of settings or the reason of the weekly review, are not translated yet.

### Changed
- The container image is built and pushed only for a release tag (`v1.0.0`); a push to `main` or a pull request
  only builds it as a check. `:latest` now means the newest release. Whoever pulls `:latest` after every merge now
  gets updates when a tag is made.
- The tab *Model* is gone: its efficiency and solar cards and the shadow mode moved to *Status*, the learned
  consumption pattern and the settings tuned by the weekly review to *Week*. `#model` in a bookmark still opens *Status*.
- One to eight batteries (was one or two). The readings of each battery are kept in their own table
  (`battery_reading`, schema version 2) instead of two fixed column groups; on the first start the old columns are
  copied into it, after a back-up (`accu.db.bak-v1`). The old columns stay in the file, unused. The planner reads its
  history per battery, so a household with one battery now also learns its consumption from the counters.
- The dashboard's day charts show one line per battery of the profile.

### Added
- Database schema versioning (`PRAGMA user_version`) with migrations, each in one transaction. Before a migration runs
  on an existing database a copy is made next to it (`accu.db.bak-v<version>`). A database from a newer version is
  refused instead of damaged.

### Changed
- `app/server.py` (860 lines) is split by responsibility: `server.py` (HTTP), `api.py` (what the dashboard reads),
  `ingest.py` (receiving data, shadow mode, control state, weekly review), `storage.py` (database and time helpers)
  and `conf.py` (environment). No change in behaviour; the tests now patch settings on `conf`.

### Changed
- The solar scale `PV_SCHAAL` may now be set between 0.3 and 3 (was 0.5 to 1.5), so a forecast that is structurally
  off can be corrected. Without `CLAUDE_API_KEY` the weekly review now tunes it too: the current scale times measured
  over predicted solar of the last seven full days (at least three, only when more than 10% off, at most a quarter
  of the range per week). A value Claude proposes wins.

### Fixed
- Battery names are the same from every source. The server maps the names a source sends (`Venus1`, `Venus2`) to
  the batteries of the profile, ignores unknown ones and keeps one entry per battery, so the tab *Nu* no longer
  switches names or counts four batteries. The capacity shown comes from the profile, not from the packet. The
  mapping is the profile field `battery_aliases` (in an export, not on the settings screen). The reference script
  `Laadplanner.js` now sends the logical names (`accu-1`, `accu-2`).
- An old error is no longer shown after a later successful delivery; `Laadplanner.js` clears `laadplan_fout`
  after a successful push.
- The tab *Dag* compares consumption and solar with the forecast over the same quarters only, and shows the forecast
  for the whole day next to it.
- `/api/dag` takes `dag=` (and still `d=`). A day without data is an empty day (`leeg`), never another day; a value
  that is not a date is a 400.
- Solar readings in the dark (the inverter reports nonsense at night) count as 0 on delivery by the link too, not only
  in the hourly history.

## [0.7.0] - 2026-12-09

### Added
- Price sources behind one function: Frank Energie (unchanged, default), day-ahead prices through EnergyZero with
  your own markup and energy tax, and a fixed tariff. Chosen on the tab *Instellingen*.
- Advice for preheating in the answer to the link (`adviezen`), off by default; the link keeps valid advice in the
  HomeyScript variable `laadplan_adviezen`.
- Homey link 1.2: a second battery driver, `homey_target_power`, for batteries with Homey's standard `target_power`
  (not tested on a device), and `maxW` per battery.
- `docs/homey-app.md`: research into a real Homey app as the link.
- README: what is supported, and how to add a battery or a price source.

### Changed
- The example profile `eenvoudig-huis` uses the fixed tariff.

## [0.6.0] - 2026-12-09

### Added
- Tab *Instellingen*: edit the household profile (one or two batteries, fuse, panels, time zone, VAT, end of net
  metering) and the planner settings, with checks on every value and a log of changes.
- Export and import of all settings as one JSON file, without location or secrets.
- Two example profiles: `referentiehuis` and `eenvoudig-huis` (`app/profiles/`).

### Fixed
- A household with one battery no longer fails on history that still holds a second battery.
- Planner settings the old Homey script does not know are kept when it delivers its own.
- Battery names that match nothing in the measurement give a clear "no plan" message.

## [0.5.0] - 2026-12-09

### Added
- Score log in the container (forecast against reality, costs with and without batteries). It continues the log of
  the Homey script and matches it on the test cases.
- Weekly review in the container (port of `Laadplanner-Week.js`): Monday 05:30 local time with catch-up, optional
  Claude (`CLAUDE_API_KEY`, `CLAUDE_MODEL`), the same checks on the answer. Same outcome as the Homey script on the
  same input.
- The consumption model with outside temperature is evaluated out of sample on the score log and only used when it
  beats the hour profile.
- Strategy *eigen verbruik zon*: never charge from the grid, only decide when to use stored solar.
- Every change to the tuned settings is logged with who and why; shown on the Week tab, with a *Nu draaien* button.

### Changed
- While the old Homey script still delivers its own score log, the container leaves score log and review alone.

## [0.4.0] - 2026-12-09

### Added
- Manual override (*Laden*, *Vasthouden*, *Nul op de meter*, for a set time) and a choice of strategy, from the
  dashboard (card *Sturing*, needs `DASHBOARD_WACHTWOORD`) and from a Homey flow (`override LADEN 120`).
- `POST /api/v1/status`: the link's optional call every minute; it returns new commands only when the strategy or
  override changed, so a change takes effect within a minute instead of at the next quarter.
- The safety rules keep applying to an override; it ends by itself after at most a day.

### Fixed
- The notice bar at the top of the dashboard showed as an empty bar when there was nothing to report.

## [0.3.0] - 2026-12-09

### Added
- **The container can control the batteries** (phase 2, first part). `POST /api/v1/stap` (protocol v1): the Homey
  link sends its measurement every quarter and gets a command per battery and the plan. It answers from cached
  prices and weather (about 0.1 s; at most 2 s extra while a source is refreshed), and returns an error code when no
  plan is possible so the link falls back.
- `homey/Accu-Uitvoerder.js` is now the Homey link for protocol v1: settings block with logical names, a driver per
  kind of battery, safety rules, fallback to the stored plan and then AUTO, and a trial mode (`LIVE = false`) that
  commands nothing.
- A step stores measurement, plan, status and model like `/api/ingest` did, so the dashboard and the learning keep
  working after the switch. `/health` reports the age of the last plan (`sturing`).
- Strategy `nul_op_de_meter` (batteries only follow the meter); for now only settable in the database.
- README: how to switch to the container and how to roll back.
- Optional password on the dashboard (`DASHBOARD_WACHTWOORD`); `/health` stays open.
- `/health` reports how long ago Homey last sent data, the state of the price and weather sources and the latest
  shadow plan; `status` is `waarschuwing` when something needs attention (HTTP stays 200 while the database works).
- The shadow mode card shows when a price or weather source is unreachable.
- Logging with time and level (`DASHBOARD_LOGNIVEAU`).
- Option `VOORSPELLING_VERTROUWEN` (0.5–1, default 1 = off): pulls predicted prices towards their mean, so the plan
  bets less on predicted peaks. Comparison with other planners in `docs/planner-comparison.md`.
- Planner options, all off by default: `TERUGLEVERKOSTEN` (supplier's charge per exported kWh after net metering
  ends), `VOORZICHTIG` (weight of a pessimistic scenario with less sun and more consumption) and
  `LADEN_AFBOUWEN_VANAF` (charge power drops when nearly full). See `docs/planner-comparison.md`.
- Profile field `solar_per_quarter` (off by default): the solar forecast per quarter instead of one value per hour.

### Changed
- After a failure a source waits before trying again (5, 10, 20, 40, then 60 minutes) instead of every quarter.
- Error responses are short; details go to the container log instead of to the client.

### Fixed
- A household profile with a field that no longer exists still loads.
- Settings missing from Homey's packet keep the value from the household profile instead of the default.
- A `Content-Length` that is not a number gives 400 instead of a dropped connection.

## [0.2.0] - 2026-12-09

### Added
- Planner in Python (`app/planner/`), a port of the Homey script `Laadplanner.js`. It decides the same on all ten
  reference cases (100% equal actions, prices, battery levels and commands).
- Shadow mode: on every ingest the container makes its own plan with its own prices and weather, and the dashboard
  (Model tab) shows how often it agrees with Homey. It controls nothing. Turn off with `DASHBOARD_SCHADUW=0`.
- Household profile stored in the database; the reference household is the first profile.
- CI on pull requests: lint, tests and a Docker build. Actions pinned to commit hashes; Dependabot.
- MIT license, contributing guide, security policy, issue and pull request templates.

### Changed
- Project renamed to Laadplanner; the image is now `ghcr.io/stijnvandepol/laadplanner`.
- Homey device ids in examples and test cases replaced by neutral ids.
- Database connections are closed after use.

## [0.1.0] - 2026-12-09

### Added
- Dashboard for the Homey charge planner: plan for 72 hours, predicted against actual per day, week view and model.
