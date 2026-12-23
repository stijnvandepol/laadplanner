# Settings and dashboard

## Environment variables

They go in `.env` next to `docker-compose.yml`; see [`.env.example`](../.env.example). `install.sh` writes that file for you.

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
| `LAADPLANNER_PORT` | `8095` | Port of the dashboard on the machine (Compose only). |
| `LAADPLANNER_VERSION` | `latest` | Version of the image (Compose only), for example `1.4.0` to pin it. |
| `BRIDGE_NETWORK` | *(empty)* | `host` on Linux: the bridge can then search for batteries (Compose only). |
| `COMPOSE_PROFILES` | *(empty)* | `bridge` also starts the bridge, see [`docs/bridge.md`](bridge.md). |

## Household profile

The household profile is stored in the database; on first start the reference household is filled in. Open the tab
**Instellingen** to make it yours (needs `DASHBOARD_WACHTWOORD`; without it the tab is read-only):

- **Huis en accu's**: one to eight batteries (name, reserve, capacity, power, phase), main fuse, panel tilt and direction,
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

For several suppliers the fee is filled in when you choose one; the energy tax you fill in yourself. Not there: the time
zone (the dashboard shows Dutch time) and solar per roof face with its own direction.

## Tabs of the dashboard

- **Overzicht**: the glance screen and the tab you land on (a fresh installation opens on **Start**). What the
  batteries do now and until when, the level per battery, today's result, a plain-words health line and a *Cijfers*
  section: what the batteries saved, how much solar you used yourself and the charge cycles over the last 7 and 30
  days, a chart of the last 14 days and how far the forecasts were off. Made for a phone; see
  [`docs/phone.md`](phone.md) for what every number means.
- **Nu**: battery levels, what they do, the price and the plan for 72 hours.
- **Dag**: actual against predicted per day: consumption, battery content, prices with actions, solar.
- **Week**: weekly forecast, a look back at the last 14 days and the learned consumption.
- **Instellingen**: household profile, planner settings, export/import and the change log.
- **Status**: a verdict in plain words (*All working*, *Attention*, *Fault* or *Waiting for data*), the checklist
  behind it, the model (efficiency, when charging pays off, solar factor) and the **Schaduwmodus** card: how often
  the container decides the same as Homey, and where not.

Every chart has a *Tabel* button with the same numbers. The dashboard can be added to the home screen of a phone; installing it as an app (with the
service worker) needs HTTPS, see [`docs/phone.md`](phone.md).
