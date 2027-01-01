# Getting help

Laadplanner is free software, kept up in spare time. There is no helpdesk, no guaranteed answer and no warranty
(see the [licence](LICENSE)).

**Is a battery doing something you do not want right now?**

1. Stop the link, so no new commands go out: for the bridge run `docker compose stop bridge`, for Homey disable every
   flow that starts the script (the quarter flow, and the minute and override flows if you made them).
2. That does not always stop what is already running. Some batteries keep their last command until you change it: use
   the maker's app or the switch on the battery.

What each battery does when the link stops is in [When something stops](docs/safety.md#when-something-stops).

## Look here first

- [Safety: what is guarded and what is not](docs/safety.md)
- [Questions and answers](docs/faq.md)
- [Devices and the bridge](docs/bridge.md#troubleshooting): problems with reading or steering a device
- [With Homey](docs/homey.md)
- [Settings and dashboard](docs/settings.md), and [on your phone](docs/phone.md)
- The tab **Status** of your dashboard: every line that needs attention says what to check

## Ask

Open an [issue](https://github.com/stijnvandepol/laadplanner/issues/new/choose) and pick a form. Dutch is fine.

| You want to | Form |
|---|---|
| Report that something does not work, or ask why it behaves like this | Bug |
| Tell how it went on your battery or meter, good or bad | I tested it on my device |
| Add a device or share a driver | New device or driver |
| Suggest something | Idea or request |

A security problem goes [privately](SECURITY.md), never in an issue.

## What to include

- The version, from `http://<address>:8095/health`
- Homey script or bridge
- Battery and meter: make, model and firmware
- What you expected, what happened and when
- A screenshot, or for the bridge the lines of `docker compose logs --tail 100 bridge`

## What to leave out

Issues are public. Remove passwords, tokens and API keys, IP addresses, serial numbers, device ids and your location.
Never attach your `.env`, the Homey script you copied from the dashboard (it holds your token), the folder `data` or
`data-bridge` (they hold your settings and passwords), and check screenshots for the same things.
