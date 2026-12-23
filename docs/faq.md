# Questions and answers

**How much will it save?** That depends on your contract, your consumption and your battery, and I do not promise a
number. The *Week* tab shows what the plan saved against doing nothing, calculated from your own measurements. Run it
as a trial for a few weeks and judge from that.

**Can it damage my battery or my fuse?** The container only advises. The Homey script keeps its own safety rules
(fuse per phase, reserve, cold) and they always win over the container. Start with `LIVE = false`, which commands
nothing, and read the output before you switch. You use this at your own risk; see the licence.

**What if the container is down?** The script uses the plan it received last (at most two hours old), then puts the
batteries on AUTO (they follow the house, see below) and posts a notification.

**AUTO on a Marstek: why does the script follow the house itself?** On some firmware the battery accepts its own
`marstek_auto_mode` over the local API but does not carry it out (seen on a Venus E 3.0 with firmware 148: the house
drew 1.5 to 3.9 kW from the grid while the battery stood at 99% and delivered 0 W, for hours). The passive mode does
work. So for `marstek_venus` the script does AUTO itself ("follow the house"): every step it takes the demand of the
house (P1 minus what the batteries are doing), shares it over the batteries on AUTO, delivers 90% of it (so nothing
flows back to the grid), stores a solar surplus, stays within the reserve and the fuse and sets that as a fixed
power. The factor and the 100 W threshold are at the top of the script (`FOLLOW_FACTOR`, `FOLLOW_MIN_W`). With
firmware where the battery's own AUTO does work, set `autoMethod: 'native'` on that battery in `BATTERIES`. Without
a P1 value nothing can be followed: the batteries hold at 0 W and you get a notification. The script also warns when
a battery on AUTO does not deliver while the house draws more than 400 W.

**A Marstek stops taking commands (firmware 148).** The values still come in but commands are ignored. Setting the
polling interval of the Marstek app in Homey to 240 seconds helps, and restarting that app in Homey fixes a stuck
UDP connection.

**What do I need to run it?** Any 64-bit machine with Docker that is always on; it uses about 35 MB of memory. See
[`deploy.md`](deploy.md).

**Does it work with a Venus E 2.0?** Not known. Its owners report that it only keeps a passive command that is renewed
every 20 to 30 seconds, the Homey script renews every quarter and the bridge every
minute. Expect that with Homey it may stop halfway a quarter; try it on trial
and report what you see. The 3.0 keeps a command for the full 16 minutes.

**Do I need Homey?** No, but Homey is the tested route. Without it you run the bridge next to the container
([`docs/bridge.md`](bridge.md)); it talks to a Marstek Venus (local UDP API), the common P1 meters (Marstek
CT003, HomeWizard, YouLess, Shelly, SlimmeLezer, a raw P1 telegram) or any device with a simple JSON API. Those drivers have not been run on real devices yet, so start in trial and report what you
see in an issue. Another device? Write a driver: [`docs/drivers.md`](drivers.md).

**Does it need the internet?** For prices, the price forecast and the weather: yes. The Homey link stays on your
network. Nothing of yours is sent to a cloud service of this project; there is none. The optional weekly review with
Claude sends figures to Anthropic, only if you set `CLAUDE_API_KEY`, and only the items you leave ticked under *Wat
deel je met de AI?* on the Week tab. You can read there exactly what is sent.

**Which contracts work?** Frank Energie, any dynamic contract through day-ahead prices with your own markup and
tax, and a fixed tariff, optionally with a night price. For several suppliers the fee is filled in when you choose them; check it against your contract.

**My battery is not a Marstek.** Try the driver `homey_target_power` as a trial, or write a driver of a few lines
(see [`CONTRIBUTING.md`](../CONTRIBUTING.md)). Report what you find, with the app and the battery, in an issue.

**Can I see it on my phone?** Yes. Open the dashboard address on your phone and use *Add to Home Screen*; the
*Overzicht* tab is made for a small screen. Away from home, reach it through a VPN such as Tailscale or WireGuard, and
never forward the dashboard port on your router. Details, and what the numbers mean: [`docs/phone.md`](phone.md).

**Do I have to use the dashboard in Dutch?** No: the dashboard follows the language of your browser (Dutch or
English). Some texts that the server makes itself, such as the names of settings, are still Dutch.
