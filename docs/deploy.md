# Hardware, and installing at several sites

## What to run it on

Laadplanner needs a machine that is always on, in the same network as the battery and the meter. It asks very little.
Measured with version 1.4.0 on 22 December 2026 (Docker, ARM64, Apple M1 Pro):

| | Dashboard | Bridge |
|---|---|---|
| Memory, highest | 35 MB | 28 MB |
| One plan (every quarter of an hour) | 0.08 s | - |
| Held to 10% of one core and 64 MB | 1.3 to 3.6 s per plan, works | - |
| Disk | 220 MB for the image (shared by both) | |
| Database | about 16 MB per year with two batteries | |

The link waits 8 seconds for a plan, so even a slow processor has time to spare. What that means:

| Machine | Fits? | Remarks |
|---|---|---|
| Raspberry Pi 4 or 5, 1 GB or more | Yes, a good choice | 64-bit Raspberry Pi OS. Use an SSD or a good SD card, and the network cable |
| Raspberry Pi 3B+ or Zero 2 W | Should fit | 64-bit OS needed; Docker itself takes most of the memory |
| Mini PC (N100 and the like) | Yes | Room for more programs |
| Synology or QNAP with Docker | Yes | 64-bit models with Container Manager or Container Station |
| Home server, Proxmox, Unraid | Yes | A container or VM with 512 MB is plenty |
| Windows or Mac with Docker Desktop | To try it | Must stay on; searching for batteries does not work there, typing the address does |
| Raspberry Pi 1, 2 or any 32-bit system | No | The image is made for `amd64` and `arm64` |
| Homey itself | No | Homey runs the script, not the container |

Only the figures in the first table were measured. The machines in the second one follow from them and were not tried one
by one. It needs internet for prices and the weather, not for controlling.

## One command

```sh
curl -fsSL https://raw.githubusercontent.com/stijnvandepol/laadplanner/main/install.sh -o install.sh
bash install.sh
```

`bash install.sh --help` lists the options. It writes `docker-compose.yml` and `.env` (readable by you only) in
`./laadplanner`, makes a password and a token, starts the containers and waits until they answer. Run it again to update,
or to finish a run that stopped halfway. It never overwrites `.env`, and never sets a battery to live. A
`docker-compose.yml` that you changed yourself (or from before 1.4.0) it leaves alone and says so; `--replace-compose`
puts the new file there, keeps yours as `.bak` and starts nothing, so you can put your own folders and ports back first; it
shows the command to start with then.

## Several sites

Every home gets an installation of its own, on its own machine: one container knows one home.

**Prepare once, at your desk**

1. Install a site, walk through the wizard and set everything that is the same everywhere: contract, batteries, reserve.
2. Tab *Instellingen* → export. The file holds no password, token, address or location, so it can be reused.
3. Choose a version and stay on it: every site the same, for example `1.4.0`.

**Per site**

```sh
LAADPLANNER_PASSWORD='<a password for this site>' bash install.sh --yes \
  --link bridge --version 1.4.0 --profile home.json --lat 51.5 --lon 5.1
```

Leave the password out and the script makes one and shows it. Every site gets its own token. `--link homey` for a home
with Homey. After this the wizard is waiting with the profile filled in; what is left is connecting the devices.

Do you know the addresses already? Give the devices along with `--devices devices.json`. The names are those in the
profile; drivers and settings are in [`bridge.md`](bridge.md#drivers).

```json
{
  "meter": {"driver": "marstek_ct", "settings": {"host": "192.168.1.30"}},
  "accus": [
    {"naam": "accu-1", "driver": "marstek_udp", "settings": {"host": "192.168.1.31"}},
    {"naam": "accu-2", "driver": "marstek_udp", "settings": {"host": "192.168.1.32"}}
  ]
}
```

| Meter at this site | `driver` |
|---|---|
| Marstek CT003 or CT002 | `marstek_ct` |
| HomeWizard P1, Smartstuff dongle | `homewizard_p1` |
| YouLess LS120, Shelly (Pro) 3EM, SlimmeLezer | `youless`, `shelly_em`, `esphome_p1` |
| Another P1 reader | `p1_telegram` with `"address": "192.168.1.30:23"` |

**Checklist on site**

- [ ] The machine and the batteries are in the same network (no guest network or separate VLAN) and have fixed addresses.
- [ ] Marstek app: firmware updated and noted, Local API on, port 30000, the right power (800 W on a normal socket).
- [ ] No other program controls the battery: Homey app, Home Assistant, a schedule in the Marstek app.
- [ ] Meter: local API on (not needed for a CT003), and it shows a current per phase. Without that there is no charging from the grid.
- [ ] Meter cupboard: main fuse filled in (also 16 or 20 A). The phase of each battery only if it is certain: a wrong phase
      takes away the protection of the busy one.
- [ ] *Test dit apparaat* gives the same level and power as the app, for every device.
- [ ] The last screen of the wizard is green. The site stays on trial.
- [ ] After a few days: the checks of the [first live run](bridge.md#the-first-live-run-marstek), then live.
- [ ] The owner has the address, the password and knows how to go back to trial (tab *Start*).

**Afterwards**

- **Update:** run `bash install.sh --version 1.4.1` in the folder above `laadplanner`, first at one site, and at the
  others when that one runs well. Back: the same with the old number, and put back the backup of `data` you made before.
  Going back to 1.3.0 or older only works with such a backup: those cannot read a profile saved by 1.4.0.
- **Backup:** `docker compose stop`, `sudo cp -a laadplanner laadplanner-backup` from the folder above, `docker compose
  start`. On Linux `data` belongs to root and must stay so: the container cannot write to a folder of another user, which
  is why the copy needs `sudo` and `-a`. The backup holds secrets: store it encrypted.
- **From a distance:** use a VPN such as Tailscale or WireGuard and never open the port on the router.
- **Watching:** `http://<address>:8095/health` needs no password and gives `status` `ok` or `waarschuwing`.

Do you install this for others? Then you are the one they call. Agree in writing that it is open-source software without
warranty, who does updates, and leave electrical work to an installer.
