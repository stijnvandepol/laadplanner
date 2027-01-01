# Safety: what Laadplanner guards, and what it does not

Laadplanner tells a mains-connected battery what to do. It is software on a home computer, made by volunteers. It is
**not** a safety device. The protection in the battery itself, the fuses in your meter cupboard and a correct
installation must be enough on their own, also when Laadplanner gives a wrong command or stops.

You use it at your own risk and without warranty (see the [licence](../LICENSE)). Unsure about a circuit, a socket or a
fuse? Ask an electrician before you go live.

This page describes the code as read and tried with simulated devices on 1 January 2027. Nothing on it was measured
on a real installation. The Homey column is about `homeyscript 1.4`: copy the script again from the tab *Start* if
yours is older. There are two links that can command a battery, and only one may do so: the **Homey script**
and the **bridge**. They differ in places, so check the column of the one you use.

## What is guarded

| Hazard | Homey script (every quarter of an hour) | Bridge (every minute) |
|---|---|---|
| Charging overloads a phase | Limited to 90% of the main fuse, and never above 22.5 A per phase | The same |
| No current per phase known | Does not charge from the grid: holds at 0 W and notifies | The same |
| The meter keeps giving old figures | Seen at a next quarter, when a battery changed by more than 200 W; then no charging from the grid, and following the house stops | Seen when a battery changes by more than 200 W; then the same |
| No meter reading at all | Batteries that follow the house hold at 0 W, and a planned charge is not started | The same, from the second minute without a reading |
| Battery below your reserve | Not discharged at or below it, when the reserve is 13% or more | The same |
| Battery level unknown | **Not guarded** | Held at 0 W |
| Charging a battery below 1 °C | Not from the grid and not from solar surplus, if the temperature is known and the link does the following | The same |
| Battery sends nothing for 15 minutes | A notification only; commands go on | A battery that cannot be read is left to its countdown, or told to hold |
| One battery fails | The other goes on | The same |
| The safety check itself fails | Not caught: the script stops with an error, see *When something stops* | Every battery is held at 0 W, with a report |

Three limits on the rows above, in both links:

- Without a current per phase, solar surplus is still stored while following the house. If the meter gives a current on
  only some phases, the others count as 0 A.
- Without a meter, or with a meter that stands still, a planned discharge to the grid still goes on. That only exists
  when you switched on selling.
- A battery on its own automatic mode is not held by any of these rows.

## What is not guarded

- **Delivering.** The fuse rule limits charging. It does not limit what batteries and solar panels together send
  towards the grid over one phase. Planned discharging to the grid is off unless you switch it on in the settings. With the Homey script a battery
  that follows the house keeps one power for the quarter, so it can send a little to the grid when the house needs less.
- **The circuit behind the fuse.** Only the main fuse is looked at. Laadplanner does not know which socket or circuit a
  battery is on, or that two batteries share one. The power limit you fill in per battery is the only protection there.
- **Temperature that nobody reports.** The drivers for Sessy, Anker SOLIX and the HomeWizard Plug-In Battery give no
  temperature, so the cold rule never applies to them. With other batteries it does not apply when the reading is missing.
- **A reserve of 12% or less.** Following the house still stops at 12%. A planned discharge to the grid and the battery's
  own automatic mode count on the battery to stop by itself.
- **The battery's own automatic mode.** Bridge: HomeWizard always; Sessy, Anker and batteries through Homey with *eigen
  regeling* on. Homey script: every `homey_target_power` battery, and a Marstek set to `native`. The battery then follows
  the meter by itself. The link does not limit what it stores from the sun, also not when the battery is cold.
- **Between two looks.** What you switch on is seen at the next look: up to a minute with the bridge, up to a quarter
  of an hour with the Homey script. A planned discharge can also pass your reserve in that time: 2500 W for a quarter
  of an hour is about 12% of a 5 kWh battery.
- **Two programs on one battery.** Nothing detects or prevents that the bridge, the Homey script, the maker's app, Homey
  Energy or Home Assistant steer the same battery.
- **A wrong answer in the settings.** A main fuse, power limit or phase that is not right makes the rule wrong too.
- **Fire, faults in the battery, water, ventilation.** Follow the maker's manual.

## When something stops

| What happens | What the batteries do |
|---|---|
| The container (dashboard and planner) stops | The link uses the last plan for at most two hours, then follows the house. The safety rules stay on |
| Marstek, Homey script stops | The last command ends after 16 minutes |
| Marstek, bridge stops | The last command ends after 5 minutes |
| Any other battery, bridge stopped normally | Handed back to its own control, or told 0 W. When that fails it is tried again once the bridge runs |
| Any other battery, bridge crashes, or power or network is lost | **It keeps its last command.** Docker starts a crashed bridge again; nothing helps while the machine is off |
| `homey_target_power` battery, steering switched off in the dashboard | Handed back to its own control once (0 W if it has none), at the next run of the script |
| `homey_target_power` battery, Homey script stops, or you set `LIVE = false` in the script | **It keeps its last command** until you change it in its own app |

A battery that keeps its last command goes on charging or delivering until it is full or empty, and nobody watches your
fuse meanwhile. Know how to stop it by hand: in the maker's app, or with its own switch.

After 30 minutes without a measurement the dashboard shows a fault. It sends no message, so you only see it when you
look. The Homey script posts notifications in Homey; the bridge writes its reports to its log.

## Before you go live

Going live is your decision. Every new installation made with the wizard starts on trial: it measures and plans, and
commands nothing. Tick all of these first.

- [ ] The battery is installed as its manual says. More than 800 W has a circuit of its own, and I know which
      batteries share a circuit.
- [ ] I read the main fuse in the meter cupboard and filled in that value.
- [ ] The power limit per battery fits the socket or circuit it is on.
- [ ] I filled in a phase only where I am sure of it.
- [ ] The meter gives a current **per phase**, and the figures change when I switch on a kettle.
- [ ] The level, power and direction on the dashboard are the same as in the maker's app (+ is charging).
- [ ] Nothing else steers this battery: no smart mode, Homey Energy, Home Assistant or old script.
- [ ] I know what my battery does when Laadplanner stops, and how to stop it by hand.
- [ ] It ran on trial for a few days and the plan made sense.

Then, with a battery that is not full, choose *Laden* by hand on the tab *Nu* and stay with it. The import on your meter
must rise by about the power of the battery. Does it fall, or does nothing happen? End the override, go back to trial and
switch the link off. Watch a period in which the battery should deliver in the same way.

## What "untested" means

**Untested** (*niet getest*) means: written from the maker's documents, from published code or from reports of owners,
and tried against an imitation. Nobody in this project has seen it work on the real device. The sign of the power, a unit or a mode
can be wrong, and then the safety rules look at wrong figures.

Tested on real devices is only this: two Marstek Venus E 3.0 batteries (firmware 148) and a HomeWizard P1 meter, both
through the Homey script. **Every driver of the bridge is untested**, also the one for that same Marstek. Your own driver is
always marked untested. "Tested" says that it worked in one home, not that it is safe in yours.

## Rules, contract and warranty

Laadplanner does not check any of this. Look it up for your own situation; the notes are for the Netherlands and were
looked up on 1 January 2027.

- **Registration.** A battery system of 0.8 kW or more has to be registered
  ([RVO](https://www.rvo.nl/onderwerpen/netcongestie/registreer-uw-batterijsysteem)).
- **Plug-in batteries.** Vereniging Eigen Huis advises a separate circuit, always above 800 W, and to add up the power of
  batteries on one circuit
  ([Eigen Huis](https://www.eigenhuis.nl/nieuws/vereniging-eigen-huis-waarschuwt-voor-onveilig-gebruik-stekkerbatterij)).
- **Net metering** ended on 1 January 2027
  ([Rijksoverheid](https://www.rijksoverheid.nl/themas/klimaat-milieu-en-natuur/energie-thuis/salderingsregeling)).
  What you get or pay for feeding in is in your contract.
- **Warranty and insurance.** Steering by other software, or more charge cycles, may matter for the warranty. Ask the
  maker, and your insurer if in doubt.

## Savings and AI

**Savings are not promised.** *Bespaard* compares your measured costs with an estimate of the same days without a
battery. It leaves out the price of the battery and its wear, and what is still in the battery. It does not show
what Laadplanner adds to the battery's own automatic mode. A battery without energy counters (Zendure) shows a saving of
about zero. On trial the figure is about how the battery is controlled now, not about Laadplanner.

**The weekly review changes settings by itself.** It does so every Monday, and when you start it by hand, without asking,
within fixed limits and at most a quarter of their range per run. Without a `CLAUDE_API_KEY` it corrects the scale of the
solar forecast, and it scales the expected consumption per day (0.6 to 1.6 times) from the weather. With a
key an AI (Claude) may adjust eight planner settings and writes the texts, and its forecast of your consumption counts
in the plan. The AI can be wrong. It cannot change the safety rules in the link, your reserve, fuse or power limit, and
it never commands a battery directly. The tab *Week* shows the latest changes and who made them; the consumption factors per day are not in that list.
