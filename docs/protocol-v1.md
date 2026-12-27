# Protocol v1: the link between Homey and the container

The container never talks to batteries or Homey. A link (the script `homey/Accu-Uitvoerder.js`, the bridge in `app/bridge/`,
or a future Homey app) measures, asks the container what to do and executes the answer after its own safety checks. All calls
carry `Authorization: Bearer <token>`; they are `POST` with a JSON body, except `GET /api/v1/bridge` and `GET /api/v1/bridge/job`. Field names are
Dutch, as in the code.

## `POST /api/v1/stap` (every quarter hour)

Request: `v` (1), `t` (ISO time, at most 5 minutes off the container's clock), `kwartier` (`YYYY-MM-DDTHH:MM`),
`koppeling` (name and version of the link; the bridge sends `bridge <version>`, which the Status tab uses to name it), `meting` and `historie`.
`meting`: `meter` (`net_w`, `afname_kwh`, `teruglevering_kwh`, `fasen_a`), `zon` (list of `naam`, `w`) and `accus`
(list of `naam`, `soc`, `w`, `noodstroom_w`, `temp`, `stil_s`, `geladen_kwh`, `ontladen_kwh`, `laatste_opdracht`).
`historie` is `null`, or once an hour `{accu_log: [...]}` to fill gaps after an outage.
`proef` (optional, additive) is `true` when the link runs as trial and commands nothing; the dashboard then shows trial
instead of live. A link that leaves it out is taken to be live, unless steering is off in the dashboard. It may also be
sent with a status call.

Answer: `v`, `gemaakt`, `strategie`, `opdrachten` (per battery `naam`, `actie` in `LADEN`, `VASTHOUDEN`, `ONTLADEN`,
`AUTO`, `vermogen_w`, `geldig_tot`, `reden`), `plan` (rows: quarter, action, price, ...; the first row ends with the
action per battery), `adviezen`, `waarschuwingen`, `override` and, only when the dashboard decided, `sturen`.

`sturen: false` asks the link to run as a trial; `true` or a missing field leaves the link's own `LIVE` in charge. The
link's safety rules (fuse, reserve, cold) always win over the answer.

Both links apply `sturen: false` from a step answer and from a status answer. The bridge also remembers the last
`sturen: false` (in its state file, saved at once) and stays in trial, also for status changes and for its fallback,
until it sees `sturen: true` (in a step or status answer) or a step answer without the field; a status answer without
the field changes nothing. The Homey script does not remember it: it applies the flag of each answer it gets.

## `POST /api/v1/status` (every minute, optional)

Request: `v`, `t`, `koppeling`, optionally `override` (`actie`, `tot`). Answer: `{"opdrachten": null}` when nothing
changed, otherwise `opdrachten`, `override` and `strategie` as in a step answer (no `plan`). Both forms carry `sturen`
exactly when a step answer would: only when the dashboard decided. It makes a change in the dashboard (strategy,
override, steering) take effect within a minute.

## `POST /api/v1/ontdek` (on demand)

Request: `v`, `apparaten` (list of `id`, `naam`, `klasse`, `driver`, `capabilities`). Only these fields are kept. The
dashboard lets the user choose roles; the choice is written into the script that the container hands out
(`GET /api/v1/script`, behind the password), never sent back at run time.

## `GET /api/v1/bridge` (every minute, bridge only)

`Authorization: Bearer <token>` (never the dashboard password). The bridge fetches the devices it has to read and
command, set up in the dashboard (tab Start, step *Zonder Homey*). Answer:

- `config`: `null` when nothing is set up, otherwise `meter` (`null` or `{driver, settings}`), `zon` (list of `naam`,
  `driver`, `settings`) and `accus` (list of `naam`, `driver`, `settings`, `max_w` or `null`). The settings are
  complete, passwords included; the dashboard gets a masked copy at `GET /api/bridge` instead. An item may carry
  `geheim`: the list of its setting keys that are secret (password-kind, a custom driver's key that looks secret, or
  secret when it was saved before). The container keeps them masked towards the dashboard even if a later report
  describes the field differently; the bridge may ignore it. The dashboard copy never contains `geheim`.
- `min`: per controlled battery `naam` -> reserve in percent, from the household profile.
- `max_w`: per controlled battery `naam` -> power limit in W, from the profile; a battery's own `max_w` can only lower it.
- `fase` (since 1.4.0, additive): `naam` -> 1, 2 or 3 for a battery whose phase is known. Absent = unknown.
- `zekering_a` (since 1.4.0, additive): the main fuse per phase in A. The link never counts more than 25.

The container only stores and serves this; it never contacts a device. A bridge that cannot fetch it keeps using the
copy it stored. The dashboard saves the configuration with `POST /api/v1/bridge` (password and `X-Laadplanner: 1`): a
`***` keeps the stored value only when the device's driver, name and every other setting are unchanged; otherwise the
save is refused with 400 ("Vul het wachtwoord opnieuw in: ...") and nothing is stored. This call and the job poll below count as the bridge's last contact (`bridge_gezien` at
`GET /api/bridge`, written at most once a minute).

## `POST /api/v1/bridge/drivers` (bridge only)

`Authorization: Bearer <token>`. The bridge reports its custom drivers (the files in its drivers folder) when they
change and at least hourly. Body: `drivers` (object: driver name -> `{rol, velden, zoeken}`; `rol` is `meter`, `solar`
or `battery`, `velden` a list of `{key, label, kind, default, required}` with `kind` one of `text`, `number`,
`password`, `zoeken` whether the driver can search), `fouten` (list of `{bestand, fout}`: files that could not be
loaded) and `versie` (text). Answer: `{"ok": true}`. The container checks everything it receives (names, sizes, kinds),
leaves out a driver that does not pass and lists it under `fouten`; only a malformed body gives 400. It stores data only
and never loads or runs a driver. A reported driver is never marked verified. A built-in driver name cannot be reported.

## Jobs: test a device, search for devices (additive)

The dashboard asks the bridge to read a device once (`test`) or to search the network (`zoek`). It never writes to a
device. One job at a time; a new one replaces the previous one. A job the bridge did not fetch within 60 seconds after
it was asked for is `verlopen`; a job it fetched (`bezig`) has 45 seconds from the fetch (`JOB_BUSY_S`, longer than the
longest job the bridge can run) before it is `verlopen`.

Dashboard (behind the password; the `POST` also needs the header `X-Laadplanner: 1`, and it answers 403 when no
`DASHBOARD_WACHTWOORD` is set, as every change from the dashboard):

- `POST /api/bridge/job` with `{soort: "test", slot: "meter" | "zon" | "accus", driver, naam?, settings}` or
  `{soort: "zoek", driver}`. Answer: `{id}`. A `***` in `settings` is restored from the stored configuration of the same
  slot, name and driver, and only when no other setting of that device changed (else 400 and the user types the
  password again). 400 for an unknown driver, a role that does not match the slot, invalid settings, or a search on a
  driver that cannot search.
- `GET /api/bridge/job?id=<id>`. Answer: `{staat, soort, resultaat, opgehaald}` with `staat` one of `wacht` (not
  fetched yet), `bezig` (the bridge is working), `klaar` or `verlopen` (also for an unknown or replaced id).
  `opgehaald` (additive) is true when the bridge fetched the job: a `verlopen` job with `opgehaald: true` reached the
  bridge, but the device did not answer in time. `resultaat` is only set
  when `klaar`: for a test `{ok: true, lezing: {key: number|null}, ms}` (only the read keys of the slot's role) or
  `{ok: false, fout}`; for a search `{ok: true, gevonden: [{naam, host, info}], ms}` or `{ok: false, fout}`. Texts are
  scrubbed and a value that may be a secret is replaced by `***`. The settings never come back.

Bridge (bearer token):

- `GET /api/v1/bridge/job`. Answer `{job: null}` or `{job: {id, soort, driver, slot, settings}}`. A job is handed out
  once (it becomes `bezig`) and its settings leave the database at that moment.
- `POST /api/v1/bridge/job` with `{id, ok, resultaat?, fout?}`: the result of the job it fetched, `resultaat` as
  `{lezing, ms}` or `{gevonden, ms}`. Answer `{ok: true, bewaard: true|false}`; `bewaard` is false for another id, a job
  that was not fetched, already finished or expired.

## Errors and fallback

A failed call returns `{"fout": "..."}` with 400, 401, 503 or 500. The link then uses the plan received last (at most
two hours old) and after that `AUTO`. For a Marstek the link carries out `AUTO` itself by following the house in
passive mode (the battery's own AUTO is not reliable on all firmware); the planner only assumes that an AUTO battery
follows the house.

## Compatibility

Fields are only ever added. A link ignores fields it does not know; the container ignores fields it does not know.
A change that cannot be additive gets a new `v`.

## The wizard (dashboard only, additive)

`GET /api/wizard` gives where the installation wizard is: `tonen`, `stap`, `route` (`homey`, `bridge` or `null`), `accu`
(id of the chosen battery preset or `null`), `accus` (the presets), `bevestigd` (the profile
is the user's own), `proef` (steering is off) and `kan_wijzigen`.
`POST /api/wizard` (password and `X-Laadplanner: 1`) changes `stap`, `route`, `accu` or `klaar`. The first call on an
installation that was never connected sets `sturen` to `false`: it starts on trial.

## Search jobs with settings (bridge)

A search job (`soort: "zoek"`) of a driver whose catalogue entry has `zoek_met` carries those settings, typed in the form
or restored from the saved device under the same rule as for a test. `vult` names the setting the chosen result fills
(default `host`). Both keys are new and optional.
