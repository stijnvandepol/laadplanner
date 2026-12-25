# Steering the HomeWizard Plug-In Battery

Chosen by the owner on 25 Dec 2026 (step 2): this brand first, in modes.

## Why
Popular in the Netherlands, and the README listed it as not supported.

## What the official API allows (v2, api-documentation.homewizard.com, read 25 Dec 2026)
All plug-ins of a home are steered as one group through the P1 meter (`/api/batteries`): a mode and two permissions,
no power in watts. Level and energy counters come from each battery itself (`/api/measurement`). HTTPS with a
certificate of HomeWizard's own CA; a token per device, made with its button.

## Mapping
| Bridge asks | Sent |
|---|---|
| charge at least the group's full power | `to_full` |
| charge less than that (fuse, plan) | zero on the meter, charging only: no grid power |
| hold | zero on the meter, nothing allowed |
| discharge (any power) | zero on the meter, discharging only: follows the house, never feeds the grid |
| AUTO, release | zero on the meter, both allowed |

## Safe side
- The level is the lowest of the batteries; when the meter reports another number of batteries than are filled in,
  the device counts as unreadable.
- It keeps its mode when the bridge stops, so it is released (both allowed) on stop and on trial.
- The sign of the battery power (+ = charging) is inferred from the API's naming, not stated: check in trial.

## Not done
Selling, a set power, pairing from the dashboard (a command prints the token), the Homey route.

## Approaches
Modes through the official API (chosen) against the Homey app of HomeWizard (would need `target_power`, which it
does not offer as far as known).
