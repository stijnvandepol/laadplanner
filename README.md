# Laadplanner

Self-hosted charge planner and dashboard for home batteries. Every quarter of an hour it decides whether your battery
charges from the grid, waits or feeds your home, based on dynamic electricity prices, the sun forecast and what it
learns about your home. Made for the Netherlands; the dashboard speaks Dutch and English.

- **One app, on your own machine.** It runs in Docker. No cloud, no account, your data stays home.
- **With Homey or without.** It talks to batteries and meters directly, through the API of a Homey Pro, or with a script
  that runs on Homey. You choose per device.
- **A wizard does the setup**, and **nothing is commanded until you say so**: every installation starts on trial.

## What you need

| | Required | Notes |
|---|---|---|
| A machine that is always on | Yes | 64-bit with Docker: Raspberry Pi 4 or 5, mini PC, NAS or server. About 100 MB of memory is plenty ([measured](docs/deploy.md#what-to-run-it-on)) |
| A home battery | Yes | One to eight, see the table below |
| A meter at your grid connection | Yes | It must give a current or power **per phase**, else Laadplanner never charges from the grid |
| A dynamic, fixed or day/night contract | Yes | Price differences are what there is to earn |
| Solar panels | No | The plan takes a sun forecast into account when you have them |
| Homey Pro | No | For the Homey route or devices from Homey. The API route needs an API key; steering a battery needs Homey 12.13 or newer and a battery app with `target_power` |
| Fixed addresses in your router | Yes | For the battery, the meter and (if used) Homey |
| Internet | Yes | For prices and the weather. Controlling stays inside your network |

## Batteries

**Read the last column before you go live.** A Marstek stops by itself when nobody renews its command. The others keep
doing the last thing they were told when the bridge or your machine stops, so a battery that was charging goes on charging.

| Battery | How | Choose | Tested on real devices | If the bridge stops |
|---|---|---|---|---|
| Marstek Venus E 3.0 | Homey script | `marstek_venus` | **Yes**, daily, by the maintainer (two, firmware 148) | stops by itself |
| Marstek Venus E, A, D, C | Local API | `marstek_udp` | No | stops within 5 minutes |
| Sessy | Local API | `sessy` | No | keeps its last power |
| Zendure SolarFlow 800 to 2400 | Local API (zenSDK) | `zendure` | No | keeps its last power |
| Indevolt SolidFlex / PowerFlex | Local API | `indevolt` | No | keeps its last command |
| HomeWizard Plug-In Battery | Local API v2, through its P1 meter | `homewizard_battery` | No | keeps its last mode |
| Anker SOLIX Solarbank Max (AC), XE | Modbus TCP | `anker_solix` | No | may keep its last power |
| Any brand whose Homey app has `target_power` | Homey API | `homey_battery` | No | keeps its last power |
| | Homey script | `homey_target_power` | No | keeps its last power |
| Anything with JSON over HTTP, or [your own driver](docs/drivers.md) | Network | `generic_http` | No | depends on the device |

All of these can be picked in the wizard, where the untested ones say so.

"No" means: built from the maker's own documents or code (Marstek also from owners' reports) and tested against an
imitation. **HomeWizard Plug-In Battery:** steered in modes, not in watts: from the grid only at full power, discharging follows
the house. See [`docs/bridge.md`](docs/bridge.md#homewizard-plug-in-battery).

## Meters and solar

| Meter | Choose | Switch on first |
|---|---|---|
| Any P1 meter in Homey | the Homey script, or `homey_meter` | nothing; `homey_meter` needs an API key |
| Marstek CT003 or CT002 | `marstek_ct` | nothing |
| HomeWizard P1, Smartstuff dongle | `homewizard_p1` | HomeWizard: local API in its app |
| YouLess LS120 | `youless` | no password |
| Shelly Pro 3EM or 3EM | `shelly_em` | three-phase profile, no login |
| SlimmeLezer | `esphome_p1` | its web page |
| Any other P1 reader | `p1_telegram` | a raw telegram over TCP or HTTP |

Tested on real devices: only a HomeWizard P1 **through the Homey script**. Solar inverters can be read with `homey_solar`
or `generic_http`; without them the plan uses the forecast.

**Contracts:** Frank Energie (tested), other dynamic suppliers (day-ahead price plus fee and tax), fixed, and day/night.

Did you try something that says No? [Tell us how it went](https://github.com/stijnvandepol/laadplanner/issues/new?template=tested.yml);
that is what turns a No into a Yes.

## Install

You need a 64-bit machine that is always on, with Docker ([what fits?](docs/deploy.md#what-to-run-it-on)).

**One command** (Linux, macOS, Raspberry Pi):

```sh
curl -fsSL https://raw.githubusercontent.com/stijnvandepol/laadplanner/main/install.sh -o install.sh
bash install.sh
```

It asks whether you use Homey, makes a password, starts everything and shows the address. Open it and the wizard takes
over. Run it again to update; your settings stay.

**Synology, or by hand:** put [`docker-compose.yml`](docker-compose.yml) in a folder, with a file `.env` that holds at
least `DASHBOARD_WACHTWOORD=<your password>`. Then *Container Manager* → *Project* → *Create*, or `docker compose up -d`.
Open `http://<address>:8095`.

### Let Laadplanner do it itself

1. In the wizard choose **Laadplanner doet het zelf**. It shows the lines that switch the bridge on (`install.sh` has done
   that already if you chose bridge).
2. Per device, choose what you have. Each shows what to switch on in its own app.
3. Press *Zoek apparaten* where offered, then *Test dit apparaat*, and save.

**With devices from Homey:** make a key at [my.homey.app](https://my.homey.app) under *Settings* → *API Keys* with the rights
to view and control devices. Choose *Meter uit Homey* or *Accu uit Homey*, fill in the address and key once, search, pick.

More, and the checks for the first live run: [`docs/bridge.md`](docs/bridge.md).

### Or run the script on Homey

The route that is used daily, for Marstek batteries.

1. In the wizard choose **Via het Homey-script**, your batteries, your home and your contract.
2. Copy the script into HomeyScript and run it once with the argument `ontdek`. Choose your devices in the wizard and paste
   the script again.
3. Make a flow that starts the script every quarter of an hour.

More: [`docs/homey.md`](docs/homey.md).

### Going live

Leave it on trial for a few days and look at the plan. Then switch it on in two places: on the tab **Start**, and in the
script (`LIVE = true`) or for the bridge (`BRIDGE_LIVE=1`). Never let two programs control the same battery.

## How it works

```
Homey script or bridge                               Container
  measures meter, batteries, sun        every         prices, sun forecast, history
  checks the safety rules             quarter ──►     plans 72 hours ahead
  commands the batteries              ◄── plan        dashboard
```

- The plan compares all useful combinations over 72 hours. It learns the efficiency of your battery, the output of your
  panels and your consumption per hour.
- The safety rules sit in the link and always win: the main fuse per phase, the reserve, no charging in the cold, no old
  data. The container never talks to a device itself.
- Without the container the link goes on with the last plan, at most two hours, and then follows the house.

## Good to know

- **Fuse.** The link looks how much room each phase has and charges no further than 90% of your main fuse, or 90% of 25 A
  with a bigger one. The bridge looks every minute, the Homey script every quarter. Batteries share the room,
  unless you fill in which phase each one is on. The rule is for charging, not for delivering to the grid.
- **One boss per battery.** Switch off other control of the same battery: its app's smart modes, Homey Energy, another
  Homey app or Home Assistant.
- **A Marstek on a normal socket** may do 800 W; choose that in the wizard. 2500 W needs a circuit of its own.
- **Your own risk.** This controls real batteries. There is no warranty, see the [licence](LICENSE).
- **Security.** Always set a password, keep the port inside your network and use a VPN from outside:
  [`docs/phone.md`](docs/phone.md), [`SECURITY.md`](SECURITY.md).

## Documentation

| | |
|---|---|
| [Safety](docs/safety.md) | What is guarded and what is not, what happens when something stops, before you go live |
| [Privacy](docs/privacy.md) | What is stored, what leaves your home, deleting your data |
| [Questions and answers](docs/faq.md) | Savings, risks, Marstek firmware, other batteries |
| [Homey script](docs/homey.md) | Script, live, weekly review, overrides |
| [Devices and the bridge](docs/bridge.md) | Every driver, Homey API, first live run, safety, problems |
| [Settings and dashboard](docs/settings.md) | Every setting and tab |
| [On your phone](docs/phone.md) | Home screen, VPN, what the numbers mean |
| [Hardware and several sites](docs/deploy.md) | What it runs on, rolling out, updating, backups |
| [Write a driver](docs/drivers.md) | Your own device in one Python file |
| [Protocol](docs/protocol-v1.md) | What the link and the container say to each other |

## Contributing

Reports from real devices are worth the most. For code see [`CONTRIBUTING.md`](CONTRIBUTING.md). No battery at hand?
`python tests/tools/fake_home.py` imitates two Marsteks, a CT003 and a HomeWizard P1 meter.

Questions or a problem: [`SUPPORT.md`](SUPPORT.md). How we talk to each other: [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).

[MIT](LICENSE). Material and services of others: [`NOTICE.md`](NOTICE.md).
