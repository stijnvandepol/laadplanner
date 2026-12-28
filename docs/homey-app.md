# A real Homey app instead of the script: research

Question (phase 4, item 4 of `docs/OPDRACHT.md`): would a Homey app from the App Store be a better link than the
HomeyScript `homey/Accu-Uitvoerder.js`? This note is research only; nothing here is built. It was written in
December 2026 from the public Homey documentation (sources at the end), not from experience with publishing an app.

## Short answer

Yes, an app is the better way in for new users, and the protocol of section 7 can stay exactly as it is. The app
should **not** try to control other apps' devices itself. It should offer its own Flow cards and let the user wire
them to the battery, or write Homey's standard `target_power` capability where a battery has it. Build it only after
the script has run for a while at more than one home, because an app has a review process and is harder to change.

## What the link does today

Every quarter (and optionally every minute) the script measures the meter, the batteries and solar, posts that to the
container, checks the answer against the safety rules and runs a Flow card per battery. To use it somebody must
install HomeyScript, paste about 300 lines, fill in device ids by hand and make two or three flows. That is the
hurdle an app would remove.

## What the Apps SDK offers

- An app is a Node.js (or Python) bundle that runs on the Homey itself and starts with Homey. It can keep timers,
  make HTTP requests, keep settings, and has a settings page. So "every quarter, ask the container" needs no flow.
- An app adds its own devices (drivers) and its own Flow cards: triggers, conditions and actions.
- New apps must use SDK v3. Publishing goes draft, then a test version behind a link, then certification by Athom.
  `homey app validate --level publish` checks the formal requirements first.

## The hard part: reaching the batteries

The batteries belong to other apps (Marstek, Sessy, and so on). An app cannot touch another app's devices unless it
has the permission `homey:manager:api`, which opens the whole Homey Web API. The documentation is strict about it:

- it is meant for apps "that can be categorised in the Tools section" (HomeyScript and Device Groups are the
  examples given), and apps that ask for it are reviewed more carefully and rejected when it is not their main
  function;
- apps with this permission are not allowed on Homey Cloud, only on Homey Pro;
- an app may not be fully dependent on another app, and may not be a catch-all for several brands.

Three designs follow from that.

| | A. Own Flow cards | B. Web API permission | C. Stay with the script |
|---|---|---|---|
| How it controls | The app fires a trigger "command for battery X" with action and power as tags; the user makes one flow per battery that runs the battery's own card | The app reads devices and sets `target_power` or runs Flow cards itself, as the script does | As now |
| Permission | None | `homey:manager:api` | HomeyScript installed |
| Setup for the user | Install, enter URL and token, pick meter and batteries, make 2 to 4 flows | Install, enter URL and token, pick devices | Paste script, edit ids, make flows |
| Measuring meter and batteries | Not possible without the permission: the user would have to feed readings with flows as well | Direct | Direct |
| Review risk | Low | Real: must be argued as an energy management tool | None |
| Homey Cloud | Possible | No | No |

Design A alone is not enough, because the link must also *read* the meter, the phase currents and the state of
charge. Feeding those through flows is more work for the user than the script is now. So a useful app needs the Web
API permission (B), with A's Flow cards on top for batteries that have no standard capability.

That is defensible. Other energy managers in the App Store work this way and ask the battery app for `target_power`
and `target_power_mode`, and Laadplanner's link would be the same kind of app: its main function is to manage devices
of other apps. Whether Athom accepts it is their call and is the main unknown.

## How it would be built

- **Device**: one device "Laadplanner" with the plan as capabilities (action now, price now, next change), so it is
  visible in Homey and usable in flows.
- **Pairing or settings page**: container URL and token, then choose the meter, the solar devices and the batteries
  from the devices in Homey. This replaces the config block in the script. The logical names (`accu-1`) are made by
  the app and shown, so they can be matched in the dashboard; better still, the dashboard could accept them from the
  first measurement.
- **Battery control**: `target_power` and `target_power_mode` where the battery has them (the same as the script's
  driver `homey_target_power`), a brand driver for Marstek's timed passive mode, and Flow cards (design A) as the
  way out for everything else.
- **Flow cards of its own**: actions "override: charge / hold / auto for N minutes" and "end override", a trigger
  "advice changed" (preheating), and a condition "the plan charges now". These replace the script arguments.
- **Safety rules**: fuse, reserve, cold, fallback to the stored plan and then AUTO. They are the same code as in
  the script today and should be moved to a shared module with the existing tests in `tests/homey/`, so script and
  app cannot drift apart.
- **Protocol**: unchanged. The app sends `koppeling: "homey-app x.y"` where the script sends `homeyscript 1.3`.

## What is not known yet

- Whether Athom certifies an app that needs a self-hosted container and the Web API permission. Ask before
  building: describe the app on the developer forum or to Athom and get a reaction.
- Whether an app with the permission can run another app's Flow action cards (as the script does for Marstek) or
  only set capabilities. The script uses `Homey.flow.runFlowCardAction`; the same call from an app was not checked.
- How a target power without an end time behaves when the app or Homey stops. Marstek's passive mode ends by
  itself after 16 minutes; a battery left on a fixed target power does not. An app could reset the mode in its
  `onUninit`, but not after a crash or power cut. This must be solved per battery before it controls real hardware.
- Memory and CPU limits for an app that keeps a plan and history. The link only needs the last answer, so this is
  probably fine.
- Translations: the App Store requires English; Dutch can be added but then everything must be translated.

## Recommendation

1. Keep the script as the supported link for now, and let the `homey_target_power` driver prove itself at a home
   with another battery than Marstek.
2. Move the safety rules and the request/answer handling out of the script into one module with the existing tests
   (no behaviour change). That is useful on its own and is the first half of an app.
3. Ask Athom whether an energy-management app with the Web API permission and a self-hosted back end can be
   certified. Without a yes, an app can still be shared as a test version or installed with the CLI, which helps
   developers but not ordinary users.
4. Then build design B with A's Flow cards, test version first.

## Sources

- Homey Apps SDK, start page and app structure: <https://apps.developer.homey.app/> and
  <https://apps.developer.homey.app/the-basics/app>
- Permissions, including who may use `homey:manager:api`: <https://apps.developer.homey.app/the-basics/app/permissions>
- App Store guidelines (dependencies 1.12, SDK version 1.14, permissions 1.15, catch-all apps 2.1.3):
  <https://apps.developer.homey.app/app-store/guidelines>
- Publishing and validation levels: <https://apps.developer.homey.app/app-store/publishing>
- Flow cards: <https://apps.developer.homey.app/the-basics/flow>
- Energy, home batteries, `target_power` and `target_power_mode` (Homey 12.13 and newer, positive = charging):
  <https://apps.developer.homey.app/the-basics/devices/energy>
- Web API from apps and `setCapabilityValue`: <https://apps.developer.homey.app/advanced/web-api> and
  <https://athombv.github.io/node-homey-api/HomeyAPIV3Local.ManagerDevices.html>
