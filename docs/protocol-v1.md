# Protocol v1: the link between Homey and the container

The container never talks to batteries or Homey. A link (the script `homey/Accu-Uitvoerder.js`, or a future Homey app)
measures, asks the container what to do and executes the answer after its own safety checks. All calls are `POST`
with `Authorization: Bearer <token>` and a JSON body. Field names are Dutch, as in the code.

## `POST /api/v1/stap` (every quarter hour)

Request: `v` (1), `t` (ISO time, at most 5 minutes off the container's clock), `kwartier` (`YYYY-MM-DDTHH:MM`),
`koppeling` (name and version of the link), `meting` and `historie`.
`meting`: `meter` (`net_w`, `afname_kwh`, `teruglevering_kwh`, `fasen_a`), `zon` (list of `naam`, `w`) and `accus`
(list of `naam`, `soc`, `w`, `noodstroom_w`, `temp`, `stil_s`, `geladen_kwh`, `ontladen_kwh`, `laatste_opdracht`).
`historie` is `null`, or once an hour `{accu_log: [...]}` to fill gaps after an outage.

Answer: `v`, `gemaakt`, `strategie`, `opdrachten` (per battery `naam`, `actie` in `LADEN`, `VASTHOUDEN`, `ONTLADEN`,
`AUTO`, `vermogen_w`, `geldig_tot`, `reden`), `plan` (rows: quarter, action, price, ...; the first row ends with the
action per battery), `adviezen`, `waarschuwingen`, `override` and, only when the dashboard decided, `sturen`.

`sturen: false` asks the link to run as a trial; `true` or a missing field leaves the link's own `LIVE` in charge. The
link's safety rules (fuse, reserve, cold) always win over the answer.

A link remembers the last `sturen: false` (the bridge keeps it in its state file) and stays in trial, also for status
changes and for its fallback, until it sees `sturen: true` (in a step or status answer) or a step answer without the
field. A status answer without the field changes nothing.

## `POST /api/v1/status` (every minute, optional)

Request: `v`, `t`, `koppeling`, optionally `override` (`actie`, `tot`). Answer: `{"opdrachten": null}` when nothing
changed, otherwise `opdrachten`, `override` and `strategie` as in a step answer (no `plan`). Both forms carry `sturen`
exactly when a step answer would: only when the dashboard decided. It makes a change in the dashboard (strategy,
override, steering) take effect within a minute.

## `POST /api/v1/ontdek` (on demand)

Request: `v`, `apparaten` (list of `id`, `naam`, `klasse`, `driver`, `capabilities`). Only these fields are kept. The
dashboard lets the user choose roles; the choice is written into the script that the container hands out
(`GET /api/v1/script`, behind the password), never sent back at run time.

## Errors and fallback

A failed call returns `{"fout": "..."}` with 400, 401, 503 or 500. The link then uses the plan received last (at most
two hours old) and after that `AUTO`. For a Marstek the link carries out `AUTO` itself by following the house in
passive mode (the battery's own AUTO is not reliable on all firmware); the planner only assumes that an AUTO battery
follows the house.

## Compatibility

Fields are only ever added. A link ignores fields it does not know; the container ignores fields it does not know.
A change that cannot be additive gets a new `v`.
