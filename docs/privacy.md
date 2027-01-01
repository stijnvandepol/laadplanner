# Privacy: what is stored and what leaves your home

Energy figures per quarter of an hour show when people are at home, asleep or away. Treat them as personal data.
Laadplanner runs on your own machine. The project has no server that receives your data, and the dashboard loads no
fonts, scripts or pictures from other websites. Some things do go out; they are listed below.

If you install Laadplanner for someone else, their data is on that machine: tell them what is on this page.

## What is stored, and for how long

### The dashboard (`data/accu.db`, a SQLite database)

| What | Contents | Kept |
|---|---|---|
| Measurements per quarter | price, power from and to the grid, meter totals, solar power, action, lowest battery temperature | **for ever** |
| Battery readings per quarter | name, charge level, power, charged and discharged kWh | **for ever** |
| Forecast of a day | the first plan of each day: action, price, expected consumption and solar, battery power and charge level | 400 days |
| Score log | per day: consumption, solar, costs, actions | 60 days |
| Comparison with the Homey plan (shadow mode) | actions, prices, commands | 30 days |
| Weekly review log | forecast, look-back, changed settings, the text Claude wrote | 26 reviews |
| Settings log | who changed which setting, old and new value | 200 changes |
| Latest state | last plan and measurement, hour-by-hour consumption profile, household profile, strategy | replaced by the next one |
| Homey device list | id, name, type, app and capabilities of **every** device in your Homey, after you run `ontdek` | until the next `ontdek` |
| Your choices | which Homey devices are meter, solar and batteries, strategy, manual override, what you share with Claude | until you change them |
| Bridge settings | device addresses, **device passwords and the Homey API key, not encrypted** | until you change them |
| Token | the token of the link, **not encrypted** (when you did not set it in `.env`) | until the database is deleted |

Old data is only trimmed while new data comes in. Before an update changes the database, a full copy is made next to
it (`data/accu.db.bak-v…`). Laadplanner never removes that copy.

### The bridge (`data-bridge/bridge-state.json`)

Only when you use the bridge: the device settings **with passwords**, the last plan, the last action per battery,
recent warnings, and what is still to be released: that includes the settings (with password) of a device you just
removed, for about a day. Your own driver files are in `data-bridge/drivers/`.

### Other places

- **`.env`**: dashboard password, token, Claude API key, location.
- **Docker logs**: changes you make and errors (these can contain addresses); with the bridge also what the batteries
  do, every quarter or minute; after a weekly review a line with expected consumption, solar, costs and saving. With `DASHBOARD_LOG` set (add it under `environment:` in
  `docker-compose.yml`; `.env` alone is not enough), every
  request with the address of the device that made it. The compose file sets no size limit for logs.
- **Homey** (Homey route): the scripts use variables there (`laadplan…`, `uitvoerder_…`, `lp_…`, `accu_log`,
  `klimaat_overschot`, and `claude_api_key` if you set one), posts notifications, and holds the token in the script
  itself.
- **Your browser**: the chosen language, a copy of the dashboard files (no figures) and, if you let it, the password.

## Who can read it

Set `DASHBOARD_WACHTWOORD`. Without it, **everyone on your network can read the dashboard**, including the whole history
and the addresses of your devices. With it, only `/health` (version, when data and the last plan came in, errors of the
price and weather sources), the app icons and two app files without figures stay open. The Homey script and the bridge
use the token instead of the password: **whoever has the token can also read the device passwords** you entered for the
bridge. The dashboard uses plain HTTP: keep it inside your network and use
a VPN from outside ([`phone.md`](phone.md)).

## What leaves your home

Every service below also sees your public IP address.

| To | When | What is sent | How to turn it off |
|---|---|---|---|
| Frank Energie (`graphql.frankenergie.nl`) | prices, when Frank is the price source | the date | choose another price source |
| EnergyZero (`api.energyzero.nl`) | prices, when "day-ahead" is the price source | the date range | choose another price source |
| EpexPredictor (`epexpredictor.batzill.com`) | price forecast, about once an hour (sooner after a failed request), unless the tariff is fixed | a fixed request for Dutch prices | choose the fixed tariff |
| Open-Meteo (`api.open-meteo.com`) | solar forecast every few hours; weather at each weekly review and when you open *Bekijk wat er verstuurd wordt* | **your location** (`DASHBOARD_LAT`, `DASHBOARD_LON`, exactly as written), roof tilt and direction (solar), time zone (weather) | there is no setting: keep the location rough |
| Anthropic (`api.anthropic.com`) | weekly review and *Nu draaien*, **only with `CLAUDE_API_KEY`** | see below | remove the key, or choose *Niets delen* |

The location is one place: Open-Meteo gets what you put in `DASHBOARD_LAT` and `DASHBOARD_LON`. One decimal
(about 10 km) is enough. The default, `52.1` and `5.2`, is the middle of the Netherlands.

Prices and weather are fetched while Laadplanner plans: whenever a link asks for a plan (on trial too), or in shadow
mode.
`DASHBOARD_SCHADUW=0` stops only the shadow mode fetches (the shipped `docker-compose.yml` sets it to `1`; change it
there).

Installing and updating downloads `install.sh` and `docker-compose.yml` from GitHub and the image from `ghcr.io`.

Inside your network the Homey script or the bridge talks to the dashboard, your batteries and meters, and your Homey.
Searching for devices asks your network (for Marstek with a broadcast) or your Homey. A generic HTTP device or a driver
you write yourself connects to whatever address you give it, also outside your home.

### Claude

With a key set, **everything is shared until you untick it** on the *Week* tab under *Wat deel je met de AI?*:
consumption, solar, costs and saving, prices, weather, battery actions, installation (number, size and
efficiency of the batteries) and planner settings. Dates, weekdays, the number of measured quarters and a general description (a Dutch
household with batteries, solar panels and a dynamic contract) always go along. Location, addresses,
passwords and the token are not part of the request. *Bekijk wat er verstuurd wordt* shows the exact text and sends
nothing to Anthropic. What Anthropic keeps is governed by their terms for your API key.

**The old Homey scripts are different.** `Laadplanner-Week.js` asks Claude from Homey itself, with all its figures:
these choices do not apply to it. The old scripts also fetch prices and weather from Homey, with the location written
in the script.

## Deleting your data

The dashboard has no button to delete history. To remove everything:

1. In the folder with `docker-compose.yml`: `docker compose down`. With Docker's default logging this also removes the logs of the containers.
2. Delete the folders `data` and `data-bridge` (on Linux with `sudo`), and `.env`. That includes the `accu.db-wal`,
   `accu.db-shm` and `.bak-v…` files.
3. Delete your own backups and exports.
4. Homey: delete the flows and the scripts. The variables listed above are kept by HomeyScript itself and are not shown
   under Logic: empty each one from a script with `global.set('name', null)` (not tried on a real Homey). Revoke the API key at my.homey.app if you made
   one.
5. Revoke the Claude API key if you made one for this.
6. In your browser: clear the site data of the dashboard.

### Only the history, keeping your settings

There is no button for this either. You start with an empty database and import your settings again. Also lost: the
connected devices, the score, weekly review and settings logs, what the planner learned, a manual override, and your choices for Claude.

1. **Make sure nothing gets commanded:** disable the Homey flows, or set `BRIDGE_LIVE=0` and run `docker compose up -d`.
2. Export your settings (tab *Instellingen*).
3. If you use Claude, take `CLAUDE_API_KEY` out of `.env` for now: in an empty database everything is shared again.
4. `docker compose down`, delete the folder `data`, `docker compose up -d`.
5. Import the export, connect your devices again and check the tab *Start*. The token stays when `.env` holds
   `DASHBOARD_TOKEN` (`install.sh` puts it there on a new installation). Without it, the Homey script, or `BRIDGE_TOKEN`
   for the bridge, needs the new one.
6. Untick on the *Week* tab what you do not share, then put the Claude key back and run `docker compose up -d`.
7. After a look at the plan: enable the flows, or set `BRIDGE_LIVE=1` and run `docker compose up -d`. The wizard puts the
   dashboard on trial, so switch steering on there again as well.

## Before you share something

The **settings export** holds no password, token, address, location or history. It does hold your batteries (names,
aliases, size, power, reserve, phase), fuse, solar panels, price source and contract prices, planner settings, strategy
and time zone.

Check these before you put them in an issue or on a forum:

| What | Remove |
|---|---|
| Logs (`docker compose logs`, HomeyScript output) | addresses, device names, the weekly review line, request lines |
| Screenshots | they show when you use power and when your battery runs; show only the part you need |
| The script from the tab *Start* | **the token**, the address and your Homey device ids |
| The file for `--devices`, your own driver | addresses, passwords, API keys, serial numbers |
| Search results | addresses and the name of your Wi-Fi network |

Never share `.env`, the `data` or `data-bridge` folder, or a backup of them.
