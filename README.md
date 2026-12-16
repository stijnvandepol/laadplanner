# Laadplanner

Self-hosted charge planner and dashboard for home batteries, with [Homey](https://homey.app) as the link to the
devices. It plans when your batteries charge from the grid, hold their charge or feed the house, based on dynamic
(quarter-hour) electricity prices, a solar forecast and what it learns about your home.

> **Status: phase 2, first part.** There are two ways to run it. *Watching*: the planner runs inside Homey as a
> script (`homey/referentie/Laadplanner.js`) and the container shows its data, while making its own plan in
> **shadow mode** to prove it decides the same. *Controlling*: the container plans and the Homey link
> (`homey/Accu-Uitvoerder.js`) only measures, checks the safety rules and executes. Switching is a choice you make
> yourself, see [Let the container control](#let-the-container-control). Roadmap: [`docs/OPDRACHT.md`](docs/OPDRACHT.md).
>
> The dashboard is in Dutch for now. It is made for the Netherlands; see [What is supported](#what-is-supported).
> Contributions are welcome.

## How it works

```
Homey (script)                                       Container (this repo)
  measures meter, batteries, solar      every        stores history (SQLite)
  plans and controls the batteries  ── quarter ──►   dashboard
  safety rules have the last word                    shadow planner: own prices, weather, plan, comparison
```

Without Homey, the **bridge** (a second process from the same image) takes the place of the script: it reads the
meter, solar inverters and batteries over their local network APIs and asks the same container. See
[`docs/bridge.md`](docs/bridge.md). Its drivers are **not tested on real hardware yet**, see [Drivers](#drivers).

- **Plan**: dynamic programming over 72 hours; actions per quarter: `AUTO` (battery keeps the meter at zero),
  `VASTHOUDEN` (hold), `LADEN` (charge from the grid).
- **Learns** charge efficiency from the battery counters, solar output from measured production, and consumption per
  hour for workdays and weekends.
- **Safety**: charging is limited by the room left on the main fuse per phase, never below a battery's reserve,
  never when it is too cold, and everything falls back to `AUTO` when something is wrong.
- **The container never talks to batteries or Homey itself.** Only a link controls devices: the Homey script, or the
  bridge.

Reference setup: two Marstek Venus E 3.0 (5.12 kWh each) via the Homey app *Marstek Venus Connector*,
a HomeWizard P1 meter, solar panels, 3x25 A, Frank Energie.

## What is supported

| | Supported | Notes |
|---|---|---|
| Batteries | Marstek Venus E (driver `marstek_venus`) | The reference setup; runs daily. |
| | Any battery whose Homey app has Homey's standard `target_power` (driver `homey_target_power`) | Written from Homey's documentation, **not tested on a device or with a specific brand**. A target power has no end time: if the Homey script stops, the battery keeps its last power. Start with `LIVE = false`. |
| Number of batteries | One to eight | Each battery keeps its own history; they may be of different brands. |
| Prices | Frank Energie (quarter prices, all-in) | Default. |
| | Day-ahead prices through EnergyZero, with your own markup and energy tax | Hourly prices, for any dynamic contract. Fill in markup and tax yourself on the tab *Instellingen*. |
| | Fixed tariff | One price per kWh and one for feed-in after net metering ends. |
| Price forecast | EpexPredictor (NL) | Not used with a fixed tariff. |
| Meter and solar | Any Homey device with `measure_power` | Phase currents are needed for the fuse check. |
| Without Homey (bridge) | Marstek Venus over the local UDP API (`marstek_udp`) | **Not tested on a device**; the sign conventions are unverified. Trial first. See [`docs/bridge.md`](docs/bridge.md). |
| | HomeWizard P1 meter, local API v1 (`homewizard_p1`) | **Not tested on a device.** |
| | Any device with a JSON-over-HTTP API (`generic_http`) | **Not tested on a device.** Readings and commands by URL. Such a battery keeps its last power: the bridge sends a 0 W hold when it stops or is set to trial, but a crash or power loss cannot, so prefer a device with a timeout of its own. |
| Smart home | Homey Pro with HomeyScript | A real Homey app was researched: [`docs/homey-app.md`](docs/homey-app.md). Protocol: [`docs/protocol-v1.md`](docs/protocol-v1.md). |

A new battery is a driver of a few lines in [`homey/Accu-Uitvoerder.js`](homey/Accu-Uitvoerder.js) (`read`, `auto`,
`power`); a new price source is one function in [`app/planner/sources.py`](app/planner/sources.py) that returns the
quarters of a day. Both are described in [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Install

Runs anywhere Docker runs; images are built for `amd64` and `arm64`.

1. Create a folder, for example `/volume1/docker/laadplanner` on a Synology NAS.
2. Put [`docker-compose.yml`](docker-compose.yml) in it, and a `.env` based on [`.env.example`](.env.example) with
   at least a `DASHBOARD_WACHTWOORD`. The token for Homey is generated at the first start.
3. Start it:
   - **Synology Container Manager**: *Project* → *Create* → choose the folder → it uses the compose file.
   - **Command line**: `docker compose up -d`
4. Open `http://<server-ip>:8095` and follow the tab **Start**: password, profile, the script for Homey, devices, trial or live.

Health: `http://<server-ip>:8095/health` reports the version, how long ago Homey last sent data, and whether
the price and weather sources are reachable (`status`: `ok` or `waarschuwing`).

Update: `docker compose pull && docker compose up -d` (Container Manager: stop the project, then *Build*).
Your data lives in `./data`; include that folder in your backups.

> Coming from `accu-dashboard`? Only change the image line to `ghcr.io/stijnvandepol/laadplanner:latest`
> and pull again. Keep the folder and `./data`: that is your database.

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DASHBOARD_TOKEN` | *(generated)* | Shared secret that Homey sends with every packet. Empty: generated at the first start and kept in the database; set it to override. |
| `DASHBOARD_URL` | *(from the browser)* | The address Homey uses to reach the container, put in the generated script. |
| `DASHBOARD_WACHTWOORD` | *(empty)* | Password for the dashboard; the browser asks for it (any user name). Empty = no password. |
| `CLAUDE_API_KEY` | *(empty)* | Optional: lets Claude do the weekly review. Empty = the planner's own calculation. |
| `CLAUDE_MODEL` | `claude-sonnet-5-5` | Model for the weekly review. |
| `DASHBOARD_LAT`, `DASHBOARD_LON` | `52.1`, `5.2` | Location, roughly; used for the solar forecast and night filtering. |
| `DASHBOARD_SCHADUW` | `1` | `0` turns shadow mode off. Shadow mode needs internet access. |
| `DASHBOARD_PORT` | `8080` | Port inside the container. |
| `DASHBOARD_DB` | `/data/accu.db` | Database file. |
| `DASHBOARD_LOG` | *(empty)* | Any value logs every HTTP request. |
| `DASHBOARD_LOGNIVEAU` | `INFO` | Log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

### Settings

The household profile is stored in the database; on first start the reference household is filled in. Open the tab
**Instellingen** to make it yours (needs `DASHBOARD_WACHTWOORD`; without it the tab is read-only):

- **Huis en accu's**: one to eight batteries (name, reserve, capacity, power), main fuse, panel tilt and direction,
  the price source with its markup, tax or fixed price, VAT, the end of net metering. The battery names must equal the logical names in *Accu-Uitvoerder*; that script
  also guards reserve, fuse and cold with its own values, so change those there too.
- **Planner**: the twelve planner settings. The weekly review keeps tuning the first eight; a value you set by hand
  is its new starting point.
- **Back-up en voorbeelden**: export and import everything as one JSON file (no location, token, password or key),
  or load an example: *Referentiehuis* (two batteries, dynamic contract) or *Eenvoudig huis* (one battery that only
  stores solar surplus).
- Every change is checked, takes effect at the next plan and is logged with who made it.
- While the old Homey script still plans, the tab says so: the settings only count once *Accu-Uitvoerder* asks the
  container for the plan. Values you set by hand survive the old script's quarterly delivery.

Solar: fill in the installed power (`pv_kwp`) and the planner starts from it and keeps learning. A fixed tariff can
have a night price (`fixed_price_night`, 23:00 to 07:00 and the weekend by default).

Not there: the time zone (the dashboard shows Dutch time), solar per roof face with its own direction, and supplier
presets for markup and tax (you fill those in).

## Choose your link

| | Homey (main route) | Bridge (without Homey) |
|---|---|---|
| For | You have Homey Pro; tested daily on the reference setup | No Homey, or devices with a local API but no Homey app |
| Runs as | The HomeyScript *Accu-Uitvoerder* | The `bridge` service in the compose file (`python -m bridge`) |
| Set up in | Tab **Start**, steps for Homey (below) | Tab **Start**, step **Zonder Homey**, then [`docs/bridge.md`](docs/bridge.md) |
| Drivers | Whatever Homey knows | `marstek_udp`, `homewizard_p1`, `generic_http`: all untested on real hardware |

Use one link at a time. The bridge starts in trial (`BRIDGE_LIVE=0`) and commands nothing until you set `BRIDGE_LIVE=1`.

## Connect Homey

The easy way is the tab **Start** in the dashboard: it hands out the script *Accu-Uitvoerder* with the address and the
token filled in, lets you run it once with the argument `ontdek` so you can pick your meter, solar inverters and
batteries from a list, and ends with a trial or live switch. The steps below are the manual way and the old
dashboard-only phase.

1. In HomeyScript, open the script **Laadplanner** (copy from [`homey/referentie/Laadplanner.js`](homey/referentie/Laadplanner.js)
   and fill in your own device ids at the top).
2. Set `DASHBOARD_URL` to `'http://<server-ip>:8095/api/ingest'` and `DASHBOARD_TOKEN` to the token (in the tab
   **Start**, or at `/api/v1/koppeling` behind the password; `DASHBOARD_TOKEN` in `.env` if you set one).
3. Save. After the next quarter the dashboard fills; ten days of history arrive with the first run after the full hour.

If the dashboard is unreachable, Homey shows "dashboard niet bereikbaar" on its timeline. Battery control continues:
in phase 1 the dashboard only watches.

## Let the container control

First run in watching mode for a few days and check the **Schaduwmodus** card under *Status*: the container should
decide the same as Homey in (nearly) every quarter. Then switch:

1. In HomeyScript, create the script **Accu-Uitvoerder** from [`homey/Accu-Uitvoerder.js`](homey/Accu-Uitvoerder.js).
   Fill in the block *settings* at the top: `CONTAINER_URL` (`'http://<server-ip>:8095'`), `CONTAINER_TOKEN` (the
   token, see above), and the Homey device ids of your meter, solar inverters and batteries. Keep the logical
   names (`accu-1`, `accu-2`): the household profile in the container uses them.
2. **Trial.** Leave `LIVE = false` and run the script by hand; the old flow can stay on. It measures, asks the
   container and applies the safety rules, but commands nothing and changes no variables. The output line should say
   `PROEF, niets aangestuurd | container |` and list an action per battery. `http://<server-ip>:8095/health` shows
   `sturing.laatste_plan`. A trial run does store its measurement and plan in the dashboard.
3. **Switch.** Set `LIVE = true`. In the flow that starts *Laadplanner* every quarter, replace that script by
   *Accu-Uitvoerder*: the old one off first, then the new one on. Never let both control: two controllers will
   fight over the batteries.

What stays the same: the plan, the safety rules (fuse per phase, reserve, cold) which Homey checks itself, the
`laadplan` variable the Klimaat-Regelaar reads, and the dashboard. If the container is unreachable, the link uses the
plan it received last (at most two hours old), then puts the batteries on AUTO and posts a notification.

The daily score log and the weekly review move along: as soon as the old script stops delivering its own, the
container continues the same score log and takes over the review, so the **Week** tab keeps filling. While the old
script still runs, the container leaves both alone. Leave the script *Accu-Logboek* running: the link sends its log
once an hour, so the container can fill gaps after an outage.

**Roll back:** put *Laadplanner* back in the flow instead of *Accu-Uitvoerder*. Nothing else changes; the container
goes back to watching.

### Weekly review

Every Monday at 05:30 (and after an outage as soon as it can) the container looks back at the last two weeks,
forecasts the coming seven days and tunes eight planner settings within fixed limits, a quarter of their range per
week at most. The result is on the **Week** tab, with a log of every change and why.

- Without `CLAUDE_API_KEY` it uses its own calculation: consumption against the outside temperature, checked on
  your own history. That model is only used when it predicts better than the plain hour profile. It also corrects
  the solar scale (`PV_SCHAAL`) when the forecast of the last full days was more than 10% off.
- With a key, Claude judges the figures and proposes the forecast and the settings. Every value is checked against
  the same limits before it is used; if Claude cannot be reached, the own calculation is used. The key is read from
  the environment only and is never stored or shown. It is one call a week.
- It runs only while the container is in control. *Nu draaien* on the Week tab runs it by hand (needs the password).
- The summary is shown in the dashboard; it is not posted on the Homey timeline, because the container never talks
  to Homey.

### Advice for heating

With *Advies voor voorverwarmen meesturen* on (tab *Instellingen*), the answer to the link holds advice for a heat
pump or air conditioner: heat 1 or 1.5 degrees extra in a cheap quarter when power gets at least 25% more expensive
within three hours. It is the rule of [`homey/referentie/Klimaat-Regelaar.js`](homey/referentie/Klimaat-Regelaar.js).
The link keeps the advice that is valid now in the HomeyScript variable `laadplan_adviezen`
(`[{ soort: 'voorverwarmen', graden: 1, tot, reden }]`, empty when there is none) for a script or flow of your own.
Advice never changes what the batteries do. It is not given in a quarter in which the plan discharges; in `AUTO`
the batteries can feed the house too, so check the battery power yourself if that matters. Check `tot` as well: when
the link stops running, the last advice stays in the variable.

### Strategy and manual override

With the container in control you can steer it yourself:

- **Dashboard** (tab *Nu*, card *Sturing*): choose the strategy (*maximale besparing* follows the plan, *eigen
  verbruik zon* never charges from the grid and only decides when to use the stored solar, *alleen nul op de
  meter* lets the batteries only follow the meter), or override by hand for 1 to 8 hours: *Laden*,
  *Vasthouden* or *Nul op de meter*. This needs `DASHBOARD_WACHTWOORD`; without a password the card is read-only.
- **Homey**: start *Accu-Uitvoerder* from a flow with the argument `override LADEN 120` (action and minutes; also
  `VASTHOUDEN` or `AUTO`), and `override uit` to end it. Handy for a button or a voice command.
- An override ends by itself (a day at most), and the safety rules keep applying to it.
- The card warns when the container is not in control (no step in the last 20 minutes). What you set then is
  kept and applies as soon as the container takes over, so check the card before you switch.
- Ending or replacing a Homey override in the dashboard sticks; Homey only counts again when its flow sets a new one.
- A change takes effect at the next quarter. To make it take effect within a minute, add a flow that starts
  *Accu-Uitvoerder* every minute with the argument `status`. That run only acts when something changed.

## Dashboard

- **Overzicht**: the glance screen and the tab you land on (a fresh installation opens on **Start**). What the
  batteries do now and until when, the level per battery, today's result, a plain-words health line and a *Cijfers*
  section: what the batteries saved, how much solar you used yourself and the charge cycles over the last 7 and 30
  days, a chart of the last 14 days and how far the forecasts were off. Made for a phone; see
  [`docs/phone.md`](docs/phone.md) for what every number means.
- **Nu**: battery levels, what they do, the price and the plan for 72 hours.
- **Dag**: actual against predicted per day: consumption, battery content, prices with actions, solar.
- **Week**: weekly forecast, a look back at the last 14 days and the learned consumption.
- **Instellingen**: household profile, planner settings, export/import and the change log.
- **Status**: a verdict in plain words (*All working*, *Attention*, *Fault* or *Waiting for data*), the checklist
  behind it, the model (efficiency, when charging pays off, solar factor) and the **Schaduwmodus** card: how often
  the container decides the same as Homey, and where not.

Every chart has a *Tabel* button with the same numbers. The dashboard can be added to the home screen of a phone; installing it as an app (with the
service worker) needs HTTPS, see [`docs/phone.md`](docs/phone.md).

## FAQ

**How much will it save?** That depends on your contract, your consumption and your battery, and I do not promise a
number. The *Week* tab shows what the plan saved against doing nothing, calculated from your own measurements. Run it
as a trial for a few weeks and judge from that.

**Can it damage my battery or my fuse?** The container only advises. The Homey script keeps its own safety rules
(fuse per phase, reserve, cold) and they always win over the container. Start with `LIVE = false`, which commands
nothing, and read the output before you switch. You use this at your own risk; see the licence.

**What if the container is down?** The script uses the plan it received last (at most two hours old), then puts the
batteries on AUTO (they follow the house, see below) and posts a notification.

**AUTO on a Marstek: why does the script follow the house itself?** On some firmware the battery accepts its own
`marstek_auto_mode` over the local API but does not carry it out (seen on a Venus E 3.0 with firmware 148: the house
drew 1.5 to 3.9 kW from the grid while the battery stood at 99% and delivered 0 W, for hours). The passive mode does
work. So for `marstek_venus` the script does AUTO itself ("follow the house"): every step it takes the demand of the
house (P1 minus what the batteries are doing), shares it over the batteries on AUTO, delivers 90% of it (so nothing
flows back to the grid), stores a solar surplus, stays within the reserve and the fuse and sets that as a fixed
power. The factor and the 100 W threshold are at the top of the script (`FOLLOW_FACTOR`, `FOLLOW_MIN_W`). With
firmware where the battery's own AUTO does work, set `autoMethod: 'native'` on that battery in `BATTERIES`. Without
a P1 value nothing can be followed: the batteries hold at 0 W and you get a notification. The script also warns when
a battery on AUTO does not deliver while the house draws more than 400 W.

**A Marstek stops taking commands (firmware 148).** The values still come in but commands are ignored. Setting the
polling interval of the Marstek app in Homey to 240 seconds helps, and restarting that app in Homey fixes a stuck
UDP connection.

**Do I need Homey?** No, but Homey is the tested route. Without it you run the bridge next to the container
([`docs/bridge.md`](docs/bridge.md)); it talks to a Marstek Venus (local UDP API), a HomeWizard P1 meter or any device
with a simple JSON API. Those drivers have not been run on real devices yet, so start in trial and report what you
see in an issue. Another device? Write a driver: [`docs/drivers.md`](docs/drivers.md).

**Does it need the internet?** For prices, the price forecast and the weather: yes. The Homey link stays on your
network. Nothing of yours is sent to a cloud service of this project; there is none. The optional weekly review with
Claude sends consumption and settings to Anthropic, and only if you set `CLAUDE_API_KEY`.

**Which contracts work?** Frank Energie, any dynamic contract through day-ahead prices with your own markup and
tax, and a fixed tariff, optionally with a night price. There are no presets per supplier yet.

**My battery is not a Marstek.** Try the driver `homey_target_power` as a trial, or write a driver of a few lines
(see [`CONTRIBUTING.md`](CONTRIBUTING.md)). Report what you find, with the app and the battery, in an issue.

**Can I see it on my phone?** Yes. Open the dashboard address on your phone and use *Add to Home Screen*; the
*Overzicht* tab is made for a small screen. Away from home, reach it through a VPN such as Tailscale or WireGuard, and
never forward the dashboard port on your router. Details, and what the numbers mean: [`docs/phone.md`](docs/phone.md).

**Do I have to use the dashboard in Dutch?** No: the dashboard follows the language of your browser (Dutch or
English). Some texts that the server makes itself, such as the names of settings, are still Dutch.

## Drivers

The drivers of the bridge (without Homey). "Tested" means someone ran it on real hardware and reported it; none has yet.

| Driver | Role | Device | Tested |
|---|---|---|---|
| `marstek_udp` | battery | Marstek Venus, local UDP API | no |
| `homewizard_p1` | meter | HomeWizard P1 meter, local API v1 | no |
| `generic_http` | meter, solar or battery | any device with a simple JSON-over-HTTP API | no |
| your own file | meter, solar or battery | anything, in one Python file | never (custom drivers are not verified) |

Your device is not on the list? Write a driver in one file: [`docs/drivers.md`](docs/drivers.md) has the contract, a
template and a worked example. A custom driver is code you run yourself, without a sandbox.

## Security

- **Dashboard:** set `DASHBOARD_WACHTWOORD` and the browser asks for a password before it shows anything. Without
  it, everyone on your network can read the dashboard. `/health` always stays open (version and status only).
- **Homey and the bridge:** sending data, asking for commands and (bridge) fetching the device settings need `DASHBOARD_TOKEN`.
- **Bridge device settings:** URLs and bodies of the `generic_http` driver can hold secrets and are shown in the dashboard to
  anyone with the password; see [`docs/bridge.md`](docs/bridge.md).
- The password and token travel unencrypted over plain HTTP, which is fine inside your home network. Do not expose
  the port to the internet without HTTPS and an access layer in front (Cloudflare Access, a VPN).

See [`SECURITY.md`](SECURITY.md).

## Development

```sh
python -m unittest discover -s tests       # Python tests (standard library only)
node tests/homey/test_uitvoerder.js         # Homey link
python tests/tools/compare_fixtures.py     # Python planner vs the JavaScript reference, per test case
```

The planner core (`app/planner/core.py`) is a pure function and is checked against ten recorded cases of the
reference script. More in [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

[MIT](LICENSE)
