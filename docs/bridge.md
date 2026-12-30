# The bridge: Laadplanner without Homey

The bridge is a small second program in the same image (`app/bridge/`, started with `python -m bridge`). It does what
the Homey script `homey/Accu-Uitvoerder.js` does, but over the network: it measures the meter, the solar inverters and
the batteries through their own local APIs, asks the container what to do every quarter, checks the answer against
the safety rules and commands each battery.

Use it when:

- you do not have Homey, or
- your devices have a local API but no (good) Homey app.

If you have a working Homey setup, keep using it: the Homey script is the main route and is tested daily. **Every
bridge driver is still untested on real hardware** (see the table below). Start in trial and read what it would do.

The container itself still never talks to a device; only a link does (Homey script or bridge). Use one link at a
time, never both on the same batteries.

## Install in five steps

The wizard on the tab **Start** takes you through these steps; choose *Rechtstreeks, zonder Homey*. By hand:

1. **Set a dashboard password.** Put `DASHBOARD_WACHTWOORD` in your `.env`. The Start tab and the device settings are
   only available behind a password.
2. **Configure the devices.** Open the dashboard, tab **Start**, step **Zonder Homey**. Choose a driver for the meter,
   the solar inverters and each battery (the batteries come from your household profile) and save. Use IP
   addresses or host names, not `localhost`. Use **Toon token** to show the lines for your `.env`.
3. **Switch the service on.** It is in `docker-compose.yml` as a profile: put `COMPOSE_PROFILES=bridge` in `.env`, and
   `BRIDGE_TOKEN` (the same as the container's `DASHBOARD_TOKEN`; not needed when that one is in `.env` too). `install.sh
   --link bridge` does this for you. Pick the network:
   - **Linux**: put `BRIDGE_NETWORK=host` in `.env`. Devices on your LAN are then reachable as from the
     host itself. Then `BRIDGE_URL=http://127.0.0.1:8095` (the published port of the `laadplanner` service).
   - **Docker Desktop (macOS, Windows)**: leave the default network, `BRIDGE_URL=http://laadplanner:8080` (the service
     name), and type the IP addresses of your devices in step 2. Host networking does not reach your LAN from Docker
     Desktop's virtual machine.
4. **Start in trial.** `docker compose up -d`. `BRIDGE_LIVE` is `0` by default: the bridge measures, asks the
   container and decides, but commands nothing. Check, for a few quarters:
   - tab **Status** of the dashboard: the check about the link names the bridge and shows how long ago it reported;
   - the bridge log (`docker compose logs -f bridge`): one summary line per quarter, for example
     `Bridge 2026-12-14T10:15 UTC | PROEF, niets aangestuurd | container | accu-1 LADEN`, and a status line per
     minute. Reports (Dutch) show up as `report: ...` lines, each text at most once per 6 hours.
5. **Go live.** When the readings and the decisions look right, set `BRIDGE_LIVE=1` and run
   `docker compose up -d` again. The log then says `LIVE`. Do the checks of the first live run below before you
   trust the plan.

A bridge in trial still **sends its measurements**, and the container stores them as it does for a live link. Next to
a live Homey script that means two steps per quarter and doubled history and learning data. Turn one of them off, or
accept that for a short test.

## The first live run (Marstek)

**This project has not run `marstek_udp` on hardware.** What it does was checked against published reports of owners
(looked up on 22 December 2026): the signs, the 16-bit request ids, the 2 seconds of silence after a reply, and the
fields that firmware 148 leaves out. So the chance is good, but the checks below come first.

1. Run in trial first and compare the readings in the log and on the dashboard with the Marstek app: state of charge,
   power and its sign (+ = charging), temperature.
2. Set `BRIDGE_LIVE=1`. In the dashboard set a manual override **LADEN** (tab *Nu*), at a low state of charge,
   and end it after five minutes.
   Watch the meter: the import must rise by about the battery power, and the battery must report charging.
3. Do the same for discharging: an override **AUTO** while the house draws power (the battery then follows the house
   and must deliver), or a planned ONTLADEN quarter. The import must fall by about the battery power.
4. **If the direction is reversed, stop the bridge at once** (`docker compose stop bridge`) and report it in a
   [GitHub issue](https://github.com/stijnvandepol/laadplanner/issues) with the log lines. Only then trust the plan.

The environment of the bridge:

| Variable | Default | Meaning |
|---|---|---|
| `BRIDGE_URL` | *(required)* | Address of the container, see step 3. Only `http` and `https`. |
| `BRIDGE_NETWORK` | *(empty)* | `host` on Linux, so the bridge can search for batteries. Compose only. |
| `BRIDGE_TOKEN` | *(required)* | The container's `DASHBOARD_TOKEN`. Never logged. |
| `BRIDGE_LIVE` | `0` | `1` = command the batteries. Anything else = trial. |
| `BRIDGE_STATE` | `/data/bridge-state.json` | Where the bridge remembers the last actions, the last plan and the last configuration. |
| `BRIDGE_DRIVERS` | `/data/drivers` | Folder with your own driver files (`*.py`), see [`drivers.md`](drivers.md). A missing folder is fine. |

**Give the bridge time to stop.** On `docker compose stop` (SIGTERM) a live bridge fetches no new job, leaves a
running one behind and sends a 0 W hold to every battery that keeps its last power; each hold may take up to the
10-second guard. Docker kills a container 10 seconds after SIGTERM by default, so the compose example sets
`stop_grace_period: 60s` on the bridge service. Keep it when you copy the service.

The state file (mode 0600) holds the device settings including any passwords you typed, so keep `./data-bridge` out of
your backups-to-the-cloud and out of the repository. The bridge fetches its configuration from the container every
minute (`GET /api/v1/bridge`, see [`protocol-v1.md`](protocol-v1.md)); changes in the dashboard take effect within a
minute, and while the container is down the stored copy is used.

## Drivers

| Driver | Role | Talks to | Tested |
|---|---|---|---|
| `marstek_udp` | battery | Marstek Venus over the local UDP API (JSON-RPC) | **no** |
| `marstek_ct` | meter | Marstek CT003 or CT002, over the UDP protocol the batteries use | **no** |
| `homewizard_p1` | meter | HomeWizard P1 meter, local API v1 over HTTP; also a Smartstuff dongle | **no** |
| `youless` | meter | YouLess LS120 on the P1 port | **no** |
| `shelly_em` | meter | Shelly Pro 3EM or the first Shelly 3EM, with clamps on the main supply | **no** |
| `esphome_p1` | meter | SlimmeLezer(+) with its web page on | **no** |
| `p1_telegram` | meter | Any reader that passes on the raw P1 telegram, over TCP or HTTP | **no** |
| `homey_meter`, `homey_solar`, `homey_battery` | meter, solar, battery | Devices of a Homey Pro, over its local Web API | **no** |
| `sessy` | battery | Sessy, over the local API of its dongle | **no** |
| `zendure` | battery | Zendure SolarFlow, over zenSDK | **no** |
| `indevolt` | battery | Indevolt SolidFlex / PowerFlex, over its local HTTP API | **no** |
| `anker_solix` | battery | Anker SOLIX Solarbank Max (AC) and XE, over Modbus TCP | **no** |
| `generic_http` | meter, solar or battery | Any device with a simple JSON-over-HTTP API | **no** |
| your own file | meter, solar or battery | Whatever you write, see [`drivers.md`](drivers.md) | never (custom drivers are not verified) |

"Tested: no" means written from the vendor documentation and unit tests with a fake device, never run against the real
thing. The dashboard marks these drivers as untested. If you try one, please report what happened (device, firmware,
what worked, what did not, with the bridge log lines) in a [GitHub issue](https://github.com/stijnvandepol/laadplanner/issues).
Results are what moves a driver to tested.

Settings per driver (the same keys the Start tab asks for):

| Driver | Settings |
|---|---|
| `marstek_udp` | `host` (required), `port` (default 30000), `local_port` (default 0 = any) |
| `marstek_ct` | `host` (required), `port` (default 12345) |
| `homewizard_p1`, `youless`, `shelly_em`, `esphome_p1` | `host` (required; address or name, no path) |
| `p1_telegram` | `address` (required): `192.0.2.10:23` for a stream, or the URL of the telegram |
| `homey_meter`, `homey_solar` | `host`, `api_key`, `device` (the id; use *Zoek apparaten*) |
| `homey_battery` | as above, plus `eigen_regeling` (`ja`) and `eigen_stand` (default `device`) |
| `sessy` | `host`, `user`, `password` (printed on the dongle), `eigen_regeling` |
| `zendure` | `host` |
| `indevolt` | `host`, `port` (default 8080) |
| `anker_solix` | `host`, `port` (default 502), `unit` (default 1), `eigen_regeling` |
| `generic_http` | `role` (default `battery`), `read_url` (required), `json_paths` (required), `write_url` (may hold `{watt}`), `write_method` (default `POST`; `POST`, `PUT`, `PATCH` or `GET`), `write_body` |

### Your own driver (custom drivers)

If none of these fits your device, you can write a driver in one Python file and put it in the folder
`./data-bridge/drivers/` (inside the bridge container: `/data/drivers`, or the folder in `BRIDGE_DRIVERS`). The
bridge picks up a new or changed file within a minute, reports the driver to the container, and it shows up in the
dashboard (tab Start, step *Zonder Homey*) with its own settings form, marked *eigen driver, niet getest*. The panel
*Eigen drivers* lists the files that could not be loaded, with the reason. How to write one, with a template and a
worked example: [`drivers.md`](drivers.md).

**A custom driver is code you run yourself, with the rights of the bridge. There is no sandbox.** The bridge only
guards against a driver that hangs or crashes (10 seconds per call; crashes are reported by type only). A custom
driver is never marked tested, and a battery driver that does not say otherwise is treated as one that keeps its last
power (the bridge then sends it a 0 W hold when it stops). Try a file on the command line without the bridge:
`docker compose exec bridge python -m bridge.check /data/drivers/my_driver.py host=192.168.1.20`; it reads once and
never sets a power.

### Test a device and search for devices

Next to each device in the Start tab, **Test dit apparaat** (English dashboard: *Test this device*) has the bridge
build the driver with the values in the form (saved or not) and read the device once; the numbers or the error come
back to the page. For a driver that can search (the Marstek one), **Zoek apparaten** (*Search for devices*) lists
devices on the network. Both are **read only**: they never send a power to a device. They need a running bridge: the
bridge asks the container for a job between its ticks. A job the bridge does not pick up within 60 seconds expires
("the bridge does not respond"); a job it picked up has 45 seconds from then to finish, and when that runs out the page
says the device did not answer in time. The panel *Eigen drivers* (*Custom drivers*) in the step *Zonder Homey*
(*Without Homey*) also says when the bridge was last seen: it counts every configuration fetch and job poll.

- **A saved password, a test and a save.** The form shows a saved password as `***`. A test, and saving the form,
  keep the stored password only when every other setting of that device (and its driver and name) is unchanged.
  Changed the address or another value? Type the password again, for the test and for the save; otherwise the save
  is refused and nothing is stored. So nobody with the dashboard password can send a saved password to another
  address. If a changed driver file no longer has the password field, the form asks again.
- **Marstek search needs host networking on Linux.** The search sends a UDP broadcast to the local network. With the
  default Docker bridge network on Linux, and with Docker Desktop on macOS or Windows, the broadcast does not reach your
  LAN. Use `BRIDGE_NETWORK=host` on Linux (step 3), or type the address of the battery yourself. The
  Marstek search is not verified on hardware either.

### Marstek (`marstek_udp`)

- Enable the **local API (UDP)** in the Marstek app first. The default port is 30000.
- The bridge only accepts replies from the configured address, so several batteries on one network do not mix up. Give each battery its own address.
- **Signs**, as several owners measured them: passive power negative = charging, `bat_power` positive = charging. Firmware
  148 of the Venus E 3.0 leaves `bat_power` out; the driver then uses the power on the grid side (`ongrid_power`).
- **One program at a time.** The battery ignores every request for about 2 seconds after a reply, also when another
  program asked. The driver waits that long itself, so reading one battery takes a few seconds. Switch off the Homey app
  or Home Assistant for this battery. A lost request is sent once more, also from port 30000 for firmware that only
  answers there.
- **Counters at 0** on some firmware count as unknown; the efficiency is then not learned from them.
- **Models.** The Local API is there on the Venus E 3.0, A, D, C and E 2.0. Update the firmware first: to 150 or newer on
  the E 3.0, A and D, to 158 or newer on the C and E 2.0. Owners report that older firmware can switch the Local API off when it is
  asked often, and the bridge asks every minute. *Zoek apparaten* points an old one out.
- **Venus E 2.0 and C:** they lose more requests, and owners report that a command has to be renewed every 20 to 30
  seconds to get up to power, others that a minute is enough. The bridge renews it every minute. Test it well on trial first.
- **Venus A and D:** solar panels connected to the battery itself are not in the plan; the power is taken from the grid
  side. **Venus E mini:** firmware 301 is reported to refuse the passive mode, so it cannot be controlled this way.
- AUTO is done by the bridge itself ("follow the house") in passive mode, as the Homey script does for a Marstek: the
  battery's own AUTO is not reliable on all firmware. A native AUTO is not available in the bridge.
- A command is sent as a passive-mode power with a countdown of 300 s, after which the battery stops
  by itself; the bridge renews it every minute. So a stopped or crashed bridge leaves no Marstek on its last power.
- The temperature comes from a second call (`Bat.GetStatus`). When that call fails the temperature is unknown and
  **the cold stop (no charging below 1 degree) cannot apply**; nothing is reported for it. In frost, watch the
  temperature in the log.

## Devices from Homey

A Homey Pro serves its devices over a local Web API. Make a key at my.homey.app, *Settings* → *API Keys*, with the rights to
view devices, and to control them for a battery. Choose a Homey driver, fill in address and key, press *Zoek apparaten*
and pick the device. The key is stored like a password and only ever sent to the address it was typed for.

- **Steering** needs an app that gives the battery `target_power` (Homey 12.13 or newer). The search says for each battery
  whether it can be controlled or only read. The Marstek apps do not offer it: use `marstek_udp` or the Homey script.
- **Old values.** Homey goes on showing the last value of a device whose app has stopped. A device marked unavailable is
  not read, a meter without a new power value for three minutes is refused, and an old battery power that is not zero
  counts as unknown. Whether that is enough was not tested on a Homey: watch a new setup for a few days on trial.
- **One boss.** Homey Energy and other apps can set `target_power` too. Let only one of them.

## Batteries without a countdown

A Marstek stops by itself when its command is not renewed. Sessy, Zendure, Indevolt, Anker, a Homey battery and
`generic_http` do not: **when the bridge or the machine stops without notice they keep their last power** (until they are
full or empty). On a normal stop, on *trial* and when a battery is removed the bridge releases them: Sessy, Anker and a
Homey battery go back to their own regulation, the others are told 0 W. Sessy's own description says the setpoint drops
to 0 when the Sessy loses its network; that does not help when only the bridge stops. Only batteries that the bridge has
actually commanded are released, and a release that fails is tried again every minute, also in trial, after a restart
and when the battery has since been removed or set up differently. A removed battery that stays out of reach is given up
after 24 hours, with a report; check that one yourself. A battery without a countdown that cannot be
read is told to hold, at once while it charges and otherwise after the second minute.

With `eigen_regeling` on, *Auto* is left to the battery's own zero on the meter (that needs the maker's own meter). It
reacts faster than the bridge can, and the bridge then does not limit what it charges from your solar surplus.

## The meters

### Marstek CT003 and CT002 (`marstek_ct`)

Nothing has to be switched on. The bridge asks the meter the way a battery does and says it takes no part, so
batteries that follow the same meter notice nothing. The meter may stay paired with your batteries. *Zoek apparaten* may
find it; else take the address from the Marstek app or your router.

- Marstek does not publish this protocol. The driver follows the description made by the
  [AstraMeter](https://github.com/tomquist/AstraMeter/blob/main/docs/ct002-ct003-protocol.md) project.
- The meter gives power per phase, not current. The bridge works the current out from the power, a little on the high side.
- A CT003 with its counters still at zero has not read your smart meter: that is refused.
- A CT003 serves nine readers at a time, the bridge included.
- Not used on purpose: the reading of the meter that the battery passes on (`EM.GetStatus`). It was seen going on with the
  last value when the meter was gone, and the fuse check cannot be built on that.

### Other P1 meters

- **YouLess LS120** (`youless`): on the P1 port, without a password. The current per phase needs firmware 1.5 or newer.
- **Shelly** (`shelly_em`): a Pro 3EM on the three-phase profile, or a first 3EM; login switched off.
- **SlimmeLezer** (`esphome_p1`): works when its web page opens in your browser.
- **Raw telegram** (`p1_telegram`): a P1 cable shared with ser2net, a P1-to-network converter, or a dongle that shows the
  telegram on a page. The checksum is checked, and a telegram older than two minutes is refused. An encrypted telegram
  (Luxembourg) cannot be read.
- **A meter with only a total** works, but without a current per phase there is no charging from the grid.

### HomeWizard P1 (`homewizard_p1`)

Enable the **local API v1** for the meter in the HomeWizard app, then give its address. The bridge reads
`http://<host>/api/v1/data`: net power (+ = import), the current per phase and the import and export totals. A meter
without phase currents works, but then charging from the grid is stopped, see the safety section.

### Generic HTTP (`generic_http`)

For a device that answers JSON on a URL and accepts a command on a URL. Only `http` and `https`; redirects are
refused. `json_paths` maps a reading to a dotted path in the answer (numeric list indexes allowed). The names are
the readings of the role: meter `net_w` (+ = import), `import_kwh`, `export_kwh` and the phase currents
`phase_l1_a`, `phase_l2_a`, `phase_l3_a`; solar `w`; battery `soc`, `w` (+ = charging), `temp`, `silent_s`,
`noodstroom_w`, `geladen_kwh`, `ontladen_kwh`.

A meter:

```
role:       meter
read_url:   http://192.0.2.10/status
json_paths: {"net_w": "power.total", "phase_l1_a": "current.0", "phase_l2_a": "current.1", "phase_l3_a": "current.2"}
```

A battery that takes its power by URL (`{watt}` in `write_url` and `write_body` is replaced by a whole number,
+ = charging, - = discharging, 0 = hold; nothing else is replaced; the URL is checked with `{watt}` as 0):

```
role:         battery
read_url:     http://192.0.2.20/api/state
json_paths:   {"soc": "battery.soc", "w": "battery.power_w"}
write_url:    http://192.0.2.20/api/power
write_method: POST
write_body:   {"power_w": {watt}}
```

Or with the power in the URL: `write_url: http://192.0.2.20/api/power?w={watt}` and `write_method: GET`.

**A generic battery keeps its last power.** A plain HTTP device has no expiry of its own: if nothing changes it, it
keeps charging or discharging. The bridge therefore sends it one 0 W hold when the bridge stops (SIGTERM, `docker
compose stop`), when the dashboard sets it to trial (`sturen: false`) and when the battery is removed from the
configuration. A crash, a power loss or a lost network cannot do this. Choose a device with a timeout of its own if
you can (a Marstek in passive mode has one).

**Security:** the URLs and the body may contain a token or password. They are stored in the container's database and
shown in the dashboard to anyone who has the dashboard password (only passwords of drivers that have a password-type
setting are masked; `generic_http` has none). The bridge strips URL secrets (user info and query string) from its logs
and reports, but not from the dashboard. Do not put a secret in a URL that you would not show your household.

## Safety

The bridge applies the same rules as the Homey script, and they always win over what the container asks:

- the main fuse per phase of the profile with a 10% margin, and never more than 25 A: charging is cut back to what is
  left. Batteries share the room on the busiest phase, also when one stops delivering while another charges. A battery whose
  phase is filled in uses the room of its own phase, so only fill it in when you are sure. This is looked at
  every minute: what you switch on in between is seen within a minute. It limits charging, not delivering to the grid;
- the reserve of the battery (the minimum in the household profile; the power limit comes from the profile too, and
  a battery can only lower it);
- no charging, from the grid or from solar surplus, when the battery is too cold (below 1 degree);
- a step answer of the container with a command past its `geldig_tot` is not used (the fallback applies instead);
  a status answer is not checked for it;
- no meter value: a battery on AUTO holds at 0 W (`geen meterwaarde, accu vastgehouden op 0 W`);
- a battery that sends nothing for more than 15 minutes, or does not charge or deliver when asked, gives a report;
- one battery failing never stops the other.

**Every minute.** A live bridge measures again every minute and applies the last commands to the new figures: AUTO
follows the house, charging makes room for the oven, and a command with a countdown is renewed. When the meter misses one
minute, what runs goes on; from the second minute charging from the grid stops. A meter that keeps giving exactly the same
figures while a battery changes counts as a meter that cannot be read, until it gives something else: with old figures
the fuse check would be worthless. A battery with a countdown that misses a minute is left alone until it ends or the
battery answers again (one without: see above), and meanwhile the others may do less but not more. The plan itself still changes every quarter.

Stricter than the Homey script:

- **When the fuse state is unknown, the bridge does not charge from the grid.** That is the case when all phase
  currents are unknown: without a meter, when the meter cannot be read, or when it gives no phase currents (one known
  phase is enough). A LADEN command then becomes a hold at 0 W with the report "zekering onbekend, laden gestopt".
  Discharging continues, and so does following the house, including storing a solar surplus (that is not held).
- **When the state of charge of a battery is unknown** (its reading failed or has no value), that battery is held at
  0 W whatever the command, with the report "<naam>: soc onbekend, accu vastgehouden".

**Trial.** A trial (`BRIDGE_LIVE` not `1`) measures, asks, decides and logs, but commands nothing and stores no last
action or plan. The dashboard can also say "niet sturen" (the `sturen` flag, see [`protocol-v1.md`](protocol-v1.md)):
a bridge running live then behaves as a trial and remembers it, also across a restart and while the container is down,
until the dashboard says otherwise. The flag is saved as soon as a step or status answer carries it.

**Fallback.** When the container cannot be used (down, wrong answer, clock more than 5 minutes off), the bridge keeps
using the plan it received last for at most two hours, and after that puts the batteries on AUTO, which here means
following the house in passive mode.

**Two languages, one set of numbers.** The rules exist twice: in `homey/Accu-Uitvoerder.js` and in
`app/bridge/safety.py`. Both are held to the same cases in `tests/cases/safety/` (run `node tests/homey/run_cases.js`
and `python -m unittest discover -s tests`). A change to a rule means changing both and the cases.

## Troubleshooting

Reports are Dutch, the log lines mix Dutch (reports) and English (the bridge itself).

**The meter cannot be reached.** The log says `report: meter niet uitgelezen: ...`. The bridge continues without
the meter: no grid power and no phase currents, so the fuse state is unknown and charging from the grid is stopped
(`zekering onbekend, laden gestopt`). Check the address in the Start tab, that the P1 meter's local API is on, and,
with Docker Desktop, that you used an IP address and not a name your computer resolves differently.

**One battery cannot be reached.** `<name> niet uitgelezen: ...` or `<name> aansturen mislukt: ...`, and `MISLUKT`
for that battery in the summary line. The other batteries carry on. Check its address and, for a Marstek, that the
local UDP API is enabled and that no other program (a Homey app, Home Assistant) is holding the connection.

**The container is down.** `container niet gebruikt (...), verder met het bewaarde plan` (plan up to 2 hours old) or
`... accu's op AUTO (volgen het huis)`. The bridge keeps its last configuration from the state file and tries again
every minute. Check `BRIDGE_URL`: from inside the bridge container `localhost` is the bridge itself, so use the
service name (default network) or `127.0.0.1:8095` (host network).

**The clock is off by more than 5 minutes.** The container refuses a measurement whose time is more than 5 minutes
off its own clock; the log shows `the bridge clock differs more than 5 minutes from the container clock`, and the
fallback applies. Fix the time of the machine (NTP); both containers use the clock of their host.

**My own driver does not show up.** Look at the panel *Eigen drivers* in the Start tab and at the bridge log
(`custom driver <file> not loaded: ...`). Usual causes: the file is not in the drivers folder under the bridge's data
volume (`./data-bridge/drivers/`), it does not end in `.py` or starts with `_`, `DRIVER` is not defined, the name
equals a built-in driver, the file is over 256 KB or imports another driver file (not possible), or something at the
top of the file takes more than 10 seconds. Try `python -m bridge.check` first.

**"Test dit apparaat" or "Zoek apparaten" says the bridge does not respond.** The bridge did not pick the job up
within 60 seconds: it is not running, cannot reach the container (see `BRIDGE_URL`), or is busy with a slow device.
Check the bridge log.

**It says the bridge got the job but the device did not answer in time.** The bridge is fine; the driver's calls took
longer than the 45 seconds a picked-up job has (each call into a custom driver stops after 10 seconds). Check that the
device is on and the address is right.

**A custom driver says `driver timed out` or `driver still busy`.** A call took more than 10 seconds. The stuck
thread cannot be killed and stays until it ends or the bridge restarts. Do not connect in the constructor; connect in
`read()`, with a timeout of its own.

**UDP replies are ignored, or the wrong device answers.** The Marstek driver drops replies from another address or
with another request id on a fixed local port, so a reading that never arrives shows as `battery did not answer ... in time`. Usual
causes: the local API is off in the Marstek app, a different `port` than the one in the app, a firewall or VLAN
between the bridge and the battery, or the networking of Docker Desktop (not tested here; if replies never arrive, try
the bridge on a Linux host with `BRIDGE_NETWORK=host`). Two batteries need two different addresses.

## HomeWizard Plug-In Battery

Driver `homewizard_battery`. All plug-ins of a home are one battery here: fill in the P1 meter and every plug-in in that one entry. A second
HomeWizard entry is refused.

1. Switch on the local API of the P1 meter and of each battery in the HomeWizard app, and give them fixed addresses.
2. Make a token per device: `docker compose exec bridge python -m bridge.homewizard <address>`, then press the button
   of that device.
3. Start on trial and check that the battery power is positive while it charges: HomeWizard's documentation does not
   state the sign.

It takes modes, no watts: it charges from the grid only when the plan asks for the full power (else solar surplus only),
and discharging follows the house without feeding the grid. It keeps its mode when the bridge dies without warning.
