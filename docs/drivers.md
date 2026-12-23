# Writing a driver

A driver is a small Python class that lets the [bridge](bridge.md) talk to one kind of device: read it, and for a
battery also command it. The bridge has built-in drivers for Marstek, the common P1 meters and generic HTTP ([list](bridge.md#drivers)). If
your device is none of those, and `generic_http` (a JSON answer on a URL, a command on a URL) does not fit, you can
write your own in one file and drop it in a folder. No rebuild of the image is needed.

> **A custom driver is code that you run yourself.** It runs inside the bridge, with the rights of the bridge, and
> there is no sandbox. The bridge only protects itself against a driver that hangs or crashes (see
> [The guard](#the-guard-and-its-limits)). Only run driver files you wrote or have read. Never put a driver from
> someone else in the folder without reading it.

The container (the dashboard and the planner) never loads or runs a driver. It only stores the name, the role and the
settings fields the bridge reports.

## The five-minute path

1. Copy [`examples/driver_template.py`](examples/driver_template.py) (or the worked example
   [`examples/demo_meter.py`](examples/demo_meter.py)) to `./data-bridge/drivers/` next to your `docker-compose.yml`
   and rename it, for example `my_meter.py`. The template has no `NAME`, so the file name is the driver's name. The
   demo sets `NAME = 'demo_meter'`: change or remove that line in your copy, or a second copy is refused because the
   name is taken.
2. Fill it in, see the contract below.
3. Try it without the bridge: `python -m bridge.check my_meter.py host=192.168.1.20` (from the `app/` folder of a
   checkout, or `docker compose exec bridge python -m bridge.check /data/drivers/my_meter.py host=192.168.1.20`).
4. The running bridge notices the new file by itself (within a minute) and reports the driver to the container. Open
   the dashboard, tab **Start**, step **Zonder Homey**: your driver is in the list, with its own settings form and the
   label *eigen driver*. Use **Test dit apparaat** to read the device once. (The English dashboard says **Without
   Homey**, *custom driver*, **Test this device**, **Search for devices** and *Custom drivers* for the panel.)
5. Start in trial (`BRIDGE_LIVE=0`) and compare the readings with what the device itself shows.

## The contract

A driver file defines:

| Name | Required | Meaning |
|---|---|---|
| `DRIVER` | yes | The class of the driver, `DRIVER = MyDevice`. It must extend `bridge.drivers.Driver`. |
| `NAME` | no | The name of the driver in the dashboard. Default: the file name without `.py`. Must match `[a-z][a-z0-9_]{0,39}`. A name of a built-in driver is refused (the built-in wins); of two files with the same name the first by sorted file name wins. |

and the class has:

| Member | Meaning |
|---|---|
| `ROLE` | `'meter'`, `'solar'` or `'battery'`. Decides which keys `read()` may return. |
| `describe()` | A class method that returns the settings the dashboard asks for (see below). |
| `__init__(self, settings)` | Call `super().__init__(settings)`, then check the settings and raise `DriverError` with a readable message when they are wrong. **Do not open a network connection here**; connect in `read()`. |
| `validate(cls, settings)` | Optional class method that checks the settings (no network); raise `DriverError` when they are wrong. The bridge calls it, under the guard, before it builds a device with your driver and before a **Test dit apparaat** job; a failure leaves that device broken with your message. The container cannot run your code, so it does not call it when the form is saved. The default builds the driver, so the checks in `__init__` are used. |
| `read(self)` | Read the device once and return a dict (see below). Raise `DriverError` when the device cannot be read. |
| `set_power(self, watt)` | Batteries only: command a power. `+` = charge, `-` = discharge, `0` = hold. `watt` arrives as an `int` within +-100000. Raise `DriverError` when it fails. |
| `discover(cls)` | Optional class method that finds devices of this kind on the network. Returns a list of `{'naam', 'host', 'info'}` (at most 20), or `None` when the driver cannot search. It must never write to a device. |
| `HOLDS_LAST_POWER` | Batteries only, see below. |
| `TESTED` | Ignored for a custom driver, see below. |

Everything a driver does must stay within the safe side: unknown values are `None`, a failure is a `DriverError`.
Raise `DriverError` with a message of your own for failures you expect; any other exception is reported by its type
name only, because an exception text may contain a password.

### What `read()` returns

A dict with the keys of the role. Unknown values are `None`; a key that is missing is the same as `None`. Keys that
are not listed for the role are dropped. A value must be a plain `int` or `float` (no `bool`, no numpy), finite and at
most 1e9 in absolute value; anything else becomes `None`.

| Role | Key | Meaning |
|---|---|---|
| meter | `net_w` | Net power at the grid connection in W: **+ = import from the grid, - = export**. |
| meter | `phases_a` | Current per phase in A, a list of at most 3 numbers (L1, L2, L3; `None` for an unknown phase). Without any phase current the bridge does not charge from the grid (fuse state unknown). |
| meter | `import_kwh`, `export_kwh` | Meter totals in kWh. |
| solar | `w` | Production in W (0 or more). |
| battery | `soc` | State of charge in percent, 0 to 100. When it is unknown the bridge holds the battery at 0 W. |
| battery | `w` | Power in W: **+ = charging, - = discharging** (the same as the Homey drivers). |
| battery | `temp` | Temperature in degrees Celsius. Unknown means the cold stop (no charging below 1 degree) cannot apply. |
| battery | `silent_s` | Seconds since the battery last sent anything, when the device tells. |
| battery | `noodstroom_w` | Emergency (off-grid) output in W. |
| battery | `geladen_kwh`, `ontladen_kwh` | Energy counters in kWh, charged and discharged. The planner learns the charge efficiency from them. |

Send only what the device really tells you. A value you guess is worse than `None`.

### `describe()`: the settings form

`describe()` returns a list of fields; the dashboard builds the form from it. Use the helper
`field(key, label, kind='text', default=None, required=True)`:

| `kind` | Shown as | Notes |
|---|---|---|
| `text` | a text box | The value arrives in `settings` as text. |
| `number` | a number box | The value arrives as an `int` or `float`. |
| `password` | a masked box | Shown as `***` in the dashboard after saving; always stored and passed as text. |

A field with `required=False` that the user leaves empty is **absent** from `settings`: read it with
`self.settings.get('key', default)`, never `self.settings['key']`.

Limits: at most 40 fields, the key matches `[A-Za-z_][A-Za-z0-9_]{0,39}` and is unique, the label is 1 to 200
characters, a text default at most 200 characters. A field that does not fit makes the whole driver refuse to load,
with the reason in the dashboard panel *Eigen drivers*.

Put a token or password in a `password` field. A field whose key looks like a secret (it contains `pass`, `token`,
`key`, `secret`, `auth`, `pwd`, `psk`, `cred`, `pin`, `login` or `bearer`) is masked in the dashboard as well, but
use the kind anyway. That also holds for a `number` field (a numeric `pin`, but also `ping_interval_s`): the form then
shows `***` in a masked box, and saving without retyping keeps the stored number. Avoid such names for settings that
are not secret.

### `HOLDS_LAST_POWER`

Set `HOLDS_LAST_POWER = True` on a battery that keeps its last power until told otherwise, so it has no timeout of
its own. The bridge then sends it one 0 W hold when the bridge stops, when the dashboard switches it to trial and
when the battery leaves the configuration. A crash or a power cut cannot do this, so prefer a device that has a
timeout of its own.

A custom battery driver that does not set it at all **counts as holding** its last power: that is the safe side. Set
`HOLDS_LAST_POWER = False` only when you know the device returns to a safe state by itself.

### `TESTED`

Built-in drivers carry `TESTED = True` once someone ran them on real hardware. For a custom driver the bridge forces
`TESTED = False` whatever the file says, and the dashboard labels it *eigen driver, niet getest*. The word of the driver's author
is not verification.

## Where the file goes

The bridge reads `*.py` files from its drivers folder:

- Default: `/data/drivers` inside the bridge container. In the compose example the bridge's `/data` is
  `./data-bridge`, so the folder is `./data-bridge/drivers/` on the host. The folder does not need to exist.
- Another folder: set `BRIDGE_DRIVERS` in the environment of the bridge. If you mount a folder read-only
  (`./my-drivers:/drivers:ro`), set `BRIDGE_DRIVERS=/drivers`. The bridge only reads it.

Rules for the files:

- A file ends in `.py` and does not start with `_` or `.`. Other files are ignored.
- At most 256 KB per file and 20 custom drivers in total. A file that is a symlink pointing outside the folder is
  refused.
- Each file stands alone. **Driver files cannot import each other.** Standard library modules and `bridge.drivers`
  are available; the image has no other packages.
- The bridge rescans the folder every minute. A file is loaded again only when its content changed (a save without
  a change is no change). A broken file is reported with its reason in the dashboard and in the bridge log, and the
  other drivers carry on.
- A changed driver file makes the bridge rebuild only the devices that use that driver.

## Trying a driver

### From the command line

```
python -m bridge.check FILE [key=value ...]
```

It loads the file with the same rules and guard as the bridge, prints the name, role and settings fields, builds the
driver with the `key=value` settings (a `number` field is converted to a number) and calls `read()` once. The exit
code is 0 when that worked. It calls `validate` before it builds the driver, as the bridge does. **It never calls
`set_power`**, so it cannot move a battery. Setting values are never printed: every value you gave on the command line
is replaced by `***` in your driver's error texts too.

### From the dashboard

In the Start tab, **Test dit apparaat** next to a device makes the bridge build the driver with the values in the
form (also unsaved ones) and call `read()` once. It shows the numbers it read, or the error. **Zoek apparaten** (only
for a driver that can search) calls `discover()`. Both only read; they never call `set_power`. A test runs your
`validate`, the constructor and `read()`. A request that the bridge does not pick up within 60 seconds expires, which
means the bridge is not running or cannot reach the container. A request it picked up has 45 seconds from then; if
that runs out, the page says the bridge got the job but the device did not answer in time. A test of a driver whose
previous test is still stuck in `read()` answers `driver still busy` at once (no new thread per click).

About saved passwords: when a test would need a password that is stored (the form shows `***`), the test only uses
the stored one when every other setting of that device is unchanged. If you changed the address or any other value,
type the password again; a saved password is never sent to a different address behind your back. Saving works the
same way: a `***` is kept only for an unchanged device, so a save with a changed address and `***` is refused until
you type the password again. If a changed driver file no longer has a password field, the form asks for the value
again.

## The guard and its limits

Every call into your code (loading the file, `describe()`, the constructor, `validate`, `read`, `set_power`, `discover`
and the text of your errors) runs in a separate thread with a time limit of 10 seconds. Loading a file has 10 seconds
too, and one scan of the folder at most 30 seconds in total. A call that takes too long reports `driver timed out`
and, until it ends, `driver still busy`. An exception that is not a `DriverError` is reported as `driver crashed:
<TypeName>` and nothing else. URLs in error texts are cut to scheme, host and path (no passwords or tokens).

What this does **not** do:

- **No sandbox.** A driver can read files, open sockets and change anything in the bridge process. Only run code you
  trust.
- A thread that hangs cannot be killed. Each stays until it ends by itself or until the bridge restarts, so a driver
  that hangs every time slowly collects threads. Fix it and restart the bridge.
- A `set_power` that runs over the time limit can still reach the device later, after the bridge has moved on.
- A constructor that hangs keeps every device on that driver broken until it ends, and a device whose constructor
  failed stays broken until its configuration or the driver file changes. This is why you connect in `read()`.
- A module that does heavy work or loops at import time is cut off after 10 seconds and reported, but its thread
  keeps running; the bridge refuses to load that file again until it ends or the bridge restarts.

## Safety

Your battery driver is subject to the same rules as a built-in one. The bridge checks every command against the main
fuse, the reserve, the cold stop and fresh data, before it calls `set_power`, and the plan of the container never
overrides that. A driver cannot change those rules. What it can do wrong is report the wrong sign or the wrong unit,
so that the rules look at wrong numbers. Therefore:

1. Start in trial (`BRIDGE_LIVE=0`) and compare `soc`, `w` and `temp` with the app of the device. Check the sign: `w`
   must be positive while the battery charges.
2. Only then go live, with a **low state of charge**, and set a manual override **LADEN for 5 minutes** in the
   dashboard. The import on your meter must rise by about the battery power. Do the same for discharging. If the
   direction is reversed, stop the bridge at once (`docker compose stop bridge`) and fix the sign in `read()` and
   `set_power()`.
3. Do not use `set_power` to hold a value in a loop of your own, and do not start threads from a driver. The bridge
   renews its commands every minute.
4. Never run the bridge and the Homey script on the same batteries.

## Known limits

- A driver has no memory between calls except in its own instance. The bridge builds a new instance when the
  settings or the driver file change.
- A device whose constructor (or `validate`) failed or hung stays broken until its configuration or the driver file
  changes; the bridge does not retry it by itself.
- The dashboard form comes from `describe()`; there are no field types other than text, number and password and no
  drop-down.
- Custom drivers are untested by definition. The built-in drivers are not yet verified on hardware either, see the
  driver table in the [bridge guide](bridge.md#drivers).
- Discovery of built-in drivers (the Marstek one uses a UDP broadcast) needs host networking on Linux; see
  [`bridge.md`](bridge.md).

## Sharing a driver

If your driver works, share it: open an issue on the [issue tracker](https://github.com/stijnvandepol/laadplanner/issues)
with the device, the firmware, the driver file and the output of `python -m bridge.check` (without secrets). A driver
that more than one person ran on real hardware can become a built-in one with `TESTED = True`; until then it stays a
custom driver. Do not post a driver that contains an address, token or password of your own.
