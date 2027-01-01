# With Homey

Homey is the tested route: the container plans, a HomeyScript measures, checks the safety rules and commands the
batteries. You need a Homey Pro with HomeyScript, your battery and your meter in it.

**The easy way is the wizard** on the tab **Start**: it hands out the script *Accu-Uitvoerder* with the address, the
token, your devices, reserve, power limit and phase filled in, and ends with everything on trial.

## By hand, or coming from the old script

1. In HomeyScript, open the script **Laadplanner** (copy from [`homey/referentie/Laadplanner.js`](../homey/referentie/Laadplanner.js)
   and fill in your own device ids at the top).
2. Set `DASHBOARD_URL` to `'http://<server-ip>:8095/api/ingest'` and `DASHBOARD_TOKEN` to the token (in the tab
   **Start**, or at `/api/v1/koppeling` behind the password; `DASHBOARD_TOKEN` in `.env` if you set one).
3. Save. After the next quarter the dashboard fills; ten days of history arrive with the first run after the full hour.

If the dashboard is unreachable, Homey shows "dashboard niet bereikbaar" on its timeline. Battery control continues:
in phase 1 the dashboard only watches.

## Let the container control

First run in watching mode for a few days and check the **Schaduwmodus** card under *Status*: the container should
decide the same as Homey in (nearly) every quarter. Then switch:

1. In HomeyScript, create the script **Accu-Uitvoerder** from [`homey/Accu-Uitvoerder.js`](../homey/Accu-Uitvoerder.js).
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
plan it received last (at most two hours old), then puts the batteries on AUTO and posts a notification. Did the
dashboard say *niet sturen* last? Then the script stays on trial while the container is away, and commands nothing.

The daily score log and the weekly review move along: as soon as the old script stops delivering its own, the
container continues the same score log and takes over the review, so the **Week** tab keeps filling. While the old
script still runs, the container leaves both alone. Leave the script *Accu-Logboek* running: the link sends its log
once an hour, so the container can fill gaps after an outage.

**Roll back:** put *Laadplanner* back in the flow instead of *Accu-Uitvoerder*. Nothing else changes; the container
goes back to watching.

## Two batteries on one fuse

Every quarter the script looks how much room each phase has, and charges no further than 90% of the main fuse (90% of 25 A
with a bigger one). What you switch on in between it only sees at the next quarter. Batteries share the room on the busiest phase, because they may both
be on it. Are they on different phases, and are you sure? Fill in the phase per battery (wizard, or tab *Instellingen*)
and paste the script again; each then uses the room of its own phase. A wrong phase takes the protection away. After a
change of the main fuse, the power limit or a phase, copy the script again: it keeps its own values (`MAIN_FUSE_A`,
`BATTERIES`). It limits charging, not delivering to the grid.

## Weekly review

Every Monday at 05:30 (and after an outage as soon as it can) the container looks back at the last two weeks,
forecasts the coming seven days and tunes eight planner settings within fixed limits, a quarter of their range per
week at most. The result is on the **Week** tab, with a log of every change and why.

- Without `CLAUDE_API_KEY` it uses its own calculation: consumption against the outside temperature, checked on
  your own history. That model is only used when it predicts better than the plain hour profile. It also corrects
  the solar scale (`PV_SCHAAL`) when the forecast of the last full days was more than 10% off.
- With a key, Claude judges the figures and proposes the forecast and the settings. Every value is checked against
  the same limits before it is used; if Claude cannot be reached, the own calculation is used. The key is read from
  the environment only and is never stored or shown. It is one call a week.
- **You choose what Claude gets**, per item, under *Wat deel je met de AI?* on the Week tab: consumption, solar, costs,
  prices, weather, what the batteries did, the installation and the planner settings. Everything is on until you change
  it. *Bekijk wat er verstuurd wordt* shows the exact text. What you do not share Claude cannot adjust either; the own
  calculation is used for it. Costs only go along with consumption, solar and prices, because the missing one could be
  worked out; the consumption per degree only with both consumption and weather. Solar generation always says something
  about the sun, and consumption, solar and prices together give a good estimate of the costs without the battery.
  Without the settings Claude leaves them alone, but its consumption forecast still counts. With
  consumption and solar both off nothing is sent. The choice does not cover the old Homey script
  `Laadplanner-Week.js`, which asks Claude from Homey itself.
- It runs only while the container is in control. *Nu draaien* on the Week tab runs it by hand (needs the password).
- The summary is shown in the dashboard; it is not posted on the Homey timeline, because the container never talks
  to Homey.

## Advice for heating

With *Advies voor voorverwarmen meesturen* on (tab *Instellingen*), the answer to the link holds advice for a heat
pump or air conditioner: heat 1 or 1.5 degrees extra in a cheap quarter when power gets at least 25% more expensive
within three hours. It is the rule of [`homey/referentie/Klimaat-Regelaar.js`](../homey/referentie/Klimaat-Regelaar.js).
The link keeps the advice that is valid now in the HomeyScript variable `laadplan_adviezen`
(`[{ soort: 'voorverwarmen', graden: 1, tot, reden }]`, empty when there is none) for a script or flow of your own.
Advice never changes what the batteries do. It is not given in a quarter in which the plan discharges; in `AUTO`
the batteries can feed the house too, so check the battery power yourself if that matters. Check `tot` as well: when
the link stops running, the last advice stays in the variable.

## Strategy and manual override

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
