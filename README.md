# Laadplanner

Self-hosted charge planner and dashboard for home batteries. Every quarter of an hour it decides whether your battery
charges from the grid, waits or feeds your home, based on dynamic electricity prices, the sun forecast and what it
learns about your home. Made for the Netherlands; the dashboard speaks Dutch and English.

- **Marstek Venus E is preconfigured.** An installation wizard asks the rest: how many, which fuse, which contract.
- **With Homey or without.** Homey is the tested route; the *bridge* talks to the battery and the P1 meter directly.
- **Nothing is commanded until you say so.** Every installation starts on trial.
- **Runs on what you have.** A NAS or Raspberry Pi is more than enough; no cloud, no account, your data stays home.

## Is it for you?

| | Works with | Tested on real devices |
|---|---|---|
| Battery, with Homey | Marstek Venus E 3.0 (`marstek_venus`) | **Yes**, daily, by the maintainer (two batteries, firmware 148) |
| | Any battery whose Homey app offers `target_power` (`homey_target_power`) | No |
| Battery, without Homey | Marstek Venus E, A and D over its Local API (`marstek_udp`) | No. Built on published field reports, tested against an imitation |
| | Anything with JSON over HTTP (`generic_http`) or [your own driver](docs/drivers.md) | No |
| Meter | Any P1 meter in Homey | **Yes** (HomeWizard P1) |
| | Without Homey: Marstek CT003/CT002, HomeWizard P1, YouLess LS120, Shelly (Pro) 3EM, SlimmeLezer, or any raw P1 telegram | No |
| Contract | Frank Energie | **Yes** |
| | Other dynamic suppliers (day-ahead price plus fee and tax), fixed, day and night | Calculation only |

Did you try something that says No? [Tell us how it went](https://github.com/stijnvandepol/laadplanner/issues/new?template=tested.yml);
that is what turns a No into a Yes. One to eight batteries, of different makes if you like.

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

### With Homey

1. In the wizard choose **Via Homey**, your batteries, your home and your contract.
2. Copy the script it shows into HomeyScript and run it once with the argument `ontdek`. Your devices appear in the
   wizard; choose them and paste the script again.
3. Make a flow that starts the script every quarter of an hour.

More, and moving from the old script: [`docs/homey.md`](docs/homey.md).

### Without Homey

1. Switch on the **Local API** of each battery in the Marstek app. A CT003 needs nothing; for another meter the wizard
   says what to switch on. Give them fixed addresses in your router.
2. In the wizard choose **Rechtstreeks, zonder Homey**. It shows the lines that switch the bridge on (`install.sh` has
   done that already if you chose bridge).
3. Search for the batteries, press *Test dit apparaat*, save.

More, and the checks for the first live run: [`docs/bridge.md`](docs/bridge.md).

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

- **Fuse.** Every quarter the link looks how much room each phase has and charges no further than 90% of your main fuse, or
  90% of 25 A with a bigger one. What you switch on in between it only sees at the next quarter. Batteries share the room,
  unless you fill in which phase each one is on. The rule is for charging, not for delivering to the grid.
- **A Marstek on a normal socket** may do 800 W; choose that in the wizard. 2500 W needs a circuit of its own.
- **Your own risk.** This controls real batteries. There is no warranty, see the [licence](LICENSE).
- **Security.** Always set a password, keep the port inside your network and use a VPN from outside:
  [`docs/phone.md`](docs/phone.md), [`SECURITY.md`](SECURITY.md).

## Documentation

| | |
|---|---|
| [Questions and answers](docs/faq.md) | Savings, risks, Marstek firmware, other batteries |
| [With Homey](docs/homey.md) | Script, live, weekly review, overrides |
| [Without Homey](docs/bridge.md) | The bridge, first live run, safety, problems |
| [Settings and dashboard](docs/settings.md) | Every setting and tab |
| [On your phone](docs/phone.md) | Home screen, VPN, what the numbers mean |
| [Hardware and several sites](docs/deploy.md) | What it runs on, rolling out, updating, backups |
| [Write a driver](docs/drivers.md) | Your own device in one Python file |
| [Protocol](docs/protocol-v1.md) | What the link and the container say to each other |

## Contributing

Reports from real devices are worth the most. For code see [`CONTRIBUTING.md`](CONTRIBUTING.md). No battery at hand?
`python tests/tools/fake_home.py` imitates two Marsteks and a P1 meter.

[MIT](LICENSE)
