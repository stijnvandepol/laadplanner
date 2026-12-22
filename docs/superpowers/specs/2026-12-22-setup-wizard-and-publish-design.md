# Setup wizard, Marstek preset and publish polish (1.4.0)

## Why

Laadplanner is going to be shared with two groups: people with Homey and people with a Marstek without Homey. Both
must get from an empty container to a battery that hangs on the plan without help. The owner has two Marstek Venus E
3.0 (firmware 148) and wants those preconfigured, plus an installation wizard.

## Goals

- A wizard on the Start tab, open by itself on a fresh installation, one question per screen, usable on a phone.
- Marstek Venus E is the preselected battery; nobody has to look up capacity, power or driver.
- Both links (Homey, bridge) are first-class: the wizard asks which one and shows only those steps.
- The bridge works with a real Venus E, as far as published field reports allow without the hardware here.
- A short README with two quick starts, issue templates, a forum post, no personal data.

Non-goals: going live from the wizard (it ends in trial, on purpose), changing `.env` or starting containers from the
dashboard (the container has no such rights), presets for brands we have no facts for.

## Approaches

- **Wizard:** (a) extend the numbered cards of the Start tab; (b) a stepper in front of those cards, reusing them for
  the devices; (c) a terminal script. Picked (b): the cards stay the place to change one thing later, the stepper
  carries a new user. A terminal script does not reach Synology users.
- **README:** a short shop window with details in `docs/` (picked with the owner), instead of one long page.
- **Bridge service:** a compose profile switched on by one line in `.env` (`COMPOSE_PROFILES=bridge`), instead of
  removing comment marks by hand.

## Marstek facts (looked up on 22 December 2026)

Several independent sources; nothing was run on hardware here, so `TESTED` stays False.

| Fact | Consequence in `marstek_udp` |
|---|---|
| The JSON-RPC `id` is stored in 16 bits (65536 answers as 0); a Venus E 2.0 was seen answering another id | ids 1..65535; another id is accepted only on a socket opened for that one request, after a short wait for the right one |
| Requests within ~2 s after a reply are ignored, device-wide | wait `QUIET_S` after a reply before the next request |
| ~7% of requests over Wi-Fi get no answer | one resend within the time limit |
| Some firmware answers only to source port 30000 | the resend goes out from port 30000 as well, when that is free |
| `ES.GetStatus` has no `bat_power` on Venus E 3.0 firmware 148 and on 154+ | `w = pv_power - ongrid_power` |
| Energy counters are 0 on some firmware | 0 = unknown |
| `bat_temp` is tenths on some firmware | above 80 it is divided by ten |
| Passive power: negative = charge, positive = discharge | confirms what the driver already did |
| A Venus E 2.0 needed the passive command renewed every 20 to 30 s | documented as a known limit |

Sources: github.com/taurgis/has-marstek-local-api (mock device README, issue 121), github.com/jaapp/ha-marstek-local-api
(issue 119), github.com/o-e-lytvynskyi/home-power, the Marstek Open API document. Power and capacity: marstek.eu
(5.12 kWh, 800 W by default, 2500 W once allowed).

## The wizard

Steps: *Welkom* (what it does, password check) → *Koppeling* (Homey or bridge) → *Accu's* → *Huis* → *Contract* →
*Verbinden* → *Controle*. Back and forward everywhere; the household profile is saved in one go at the end of
*Contract*, so an abandoned wizard changes nothing.

- **Accu's:** model (Venus E, or another battery with own capacity), number (1 to 8), per battery the reserve, and how
  it is connected: own circuit 2500 W or normal socket 800 W. Existing batteries of the profile are shown.
- **Verbinden, Homey:** the existing script and device cards, `marstek_venus` recognised by the app's driver name.
- **Verbinden, bridge:** the lines for `.env`, waits until the bridge reports, then the meter (HomeWizard P1) and each
  battery (`marstek_udp`) preselected; search and test buttons.
- **Controle:** a live checklist (link seen, meter, each battery, prices/plan) and how to go live later. Finishing puts
  steering on trial when nothing was steering yet.
- State (`route`, `stap`, `klaar`) is kept in the database (`GET`/`POST /api/wizard`, password), so it continues on
  another device. The preset lives in `app/presets/accus.json`, checked by a test.
- Existing installations never get the wizard by themselves; the Start tab has a button for it.
