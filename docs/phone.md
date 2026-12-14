# Laadplanner on your phone

The dashboard is a responsive web page. The **Overzicht** tab is the glance screen: open it, read it in a few seconds,
close it. This page explains what the screen says, how to put it on your home screen, and how to reach it away from
home without exposing it to the internet.

Example addresses below (`192.0.2.10`, `nas.local`) are placeholders; use the address of your own container.

## What the Overzicht screen shows

- **State card**: what the batteries do now (*Charging*, *Discharging*, *Exporting*, *Zero on the meter*, *Holding*)
  and until when, taken from the plan. *Manual: ...* means an override you or Homey set is active; the reason of the
  plan is then left out because it would explain something else. Without a plan row for the current quarter it says
  *No plan for now*; with data older than the freshness limit it says *No recent data* and how old the last
  measurement is; before the first measurement ever it says *No data yet* and links to **Start**.
- **Batteries**: the level per battery, and when there are several, the total weighted by capacity. A battery that
  reports nothing shows *no reading*. With old data the power line is replaced by *last measured*, so a stale number
  never looks live.
- **Today**: what the batteries saved today (or cost, in red) and the energy from and to the grid. Nothing is shown
  until the first quarter of the day has been measured.
- **Is everything working?** One line, see [Health states](#health-states).
- **Figures**: the last 7 and 30 days, a chart of the last 14 days and the forecast accuracy.

The tab refreshes every minute while it is open and visible, and at once when you come back to it after a minute or
more. If a refresh fails, what was on screen stays, with a line saying it is out of date and from when.

## What the numbers mean

Only **complete days** count in the 7 and 30 day totals: a day before today with at least 80 measured quarters (a day
has 96, or 92 and 100 around the clock change). Each column says how many complete days it covers. Today and gaps are
left out of the totals; they still appear in the chart, marked *(incomplete)* in the tooltip.

| Number | Definition | Limits |
| --- | --- | --- |
| **Saved** | Costs without batteries minus actual costs (`kZ - k` in the score log), in euro. Negative means the batteries cost money. | The cost without batteries is a calculation on your own measurements, not a meter reading. |
| **Solar used yourself** | `100 * (solar - to the grid) / solar`: the share of the solar energy that did not go to the grid. Days without solar are skipped. | An estimate. Energy the batteries export counts as exported, and it is not clamped, so a day can come out below 0%. The solar figure is a sample taken at plan time, so the percentage can be a bit too high. |
| **Charge cycles** | `(charged + discharged) / 2 / battery capacity`, with the gross kWh charged into and discharged from the batteries and the capacity of all batteries together. | A lower bound: flows that cancel each other, and swings within one quarter, are not counted. Days logged before the gross figures existed (`lad`, `ont`) have no cycle figure and show `-`. |
| **Forecast error** | `(forecast - measured) / measured * 100`, for solar and for consumption, as in the Week tab. The screen shows the mean absolute error over the complete days of the last 30 days ("off by N% on average"). | Positive means the forecast was too high; the screen shows the size of the miss, not the direction. |

The week column covers the last 7 days including today, and today never counts, so it holds at most 6 complete days.
A `-` means there is not enough data yet; the screen never shows a made-up zero.

## Add it to the home screen

Open the dashboard address in the browser on your phone first (for example `http://192.0.2.10:8095`).

- **iPhone (Safari)**: Share button, *Add to Home Screen*, *Add*.
- **Android (Chrome)**: the three-dot menu, *Add to Home screen* (or *Install app* when Chrome offers it).

The icon opens the dashboard on the Overzicht tab (or on **Start** while the setup is not finished).

### The honest caveat about HTTPS

Installing it as a real app (the service worker that keeps the page files for a flaky connection) needs a secure
context: HTTPS, or `localhost`. The service worker is only registered in that case. Over plain
`http://192.0.2.10:8095` the dashboard still works as a normal responsive page, and you can still add a home-screen
shortcut to it, but it behaves like a normal web page: no service worker, so nothing is kept for offline use.
Live data (`/api/...`) is never cached either way: without a connection you see an error, not an old plan.

HTTPS for a private service takes extra setup: a reverse proxy with a certificate, or a VPN that provides HTTPS
names (Tailscale offers this). That is outside this project; the dashboard is useful without it.

## Away from home

Do not forward the dashboard port on your router. The dashboard has a single shared password, and it can steer
your batteries.

- Use a VPN into your home network, such as [Tailscale](https://tailscale.com) or
  [WireGuard](https://www.wireguard.com).
  Connect, then open the same address as at home (`http://192.0.2.10:8095`, or `http://nas.local:8095`).
- Set `DASHBOARD_WACHTWOORD` anyway. Without it everyone who can reach the address can read the dashboard.

## Health states

The health line on Overzicht and the verdict at the top of the **Status** tab use the same four states and the same
wording. The Status tab keeps the detailed list of checks below it.

| State | Meaning | What to do |
| --- | --- | --- |
| **All working** | Every check passes. | Nothing. |
| **Attention** | Something needs a look, for example no password is set, the household profile is not confirmed, the meter or a battery is not reporting, or the script reported an error. | Open **Status**; the first open item is named, with how many more there are. |
| **Fault** | Something important is wrong: the token is missing, no measurement has come in for more than 30 minutes, or prices or weather cannot be fetched. | Open **Status** and fix the first item. The safety rules in the Homey script or the bridge keep working on their own. |
| **Waiting for data** | Nothing has been received yet, or there is nothing to judge. On a fresh installation this also covers the missing-script check, so it is not shown as a fault. | Finish the setup in **Start**. |

The verdict is the worst state among the checks. On a fresh installation the missing script is shown as waiting, so a
broken price or weather source can hide behind *Waiting for data* until the first measurement arrives.

## What is public without a password

With `DASHBOARD_WACHTWOORD` set, the browser asks for the password before it shows anything, except:

- `/health` (version and status only),
- `/manifest.webmanifest`, `/sw.js` and the icons (`/icons/icon.svg`, `icon-192.png`, `icon-512.png`,
  `apple-touch-icon.png`).

Browsers fetch the manifest, the service worker and the icons without credentials, so they cannot be behind the
password. They contain no personal data. Every other page, script and `/api/` answer stays behind the password.
