# All supported batteries in the wizard, and a clearer first run

Approved by the owner in conversation on 25 Dec 2026 (step 1 of three).

## Why
People set this up at home. The wizard only knows Marstek, so owners of another supported brand think it does not
work for them, and nothing in the wizard says what has not been tested.

## Goals
- Every battery driver of the bridge (except the generic ones) has at least one preset in the wizard, with figures from
  a named source. A figure that no source gives is not invented.
- Each preset says whether it was tested on real hardware; the wizard shows "niet getest" where it was not.
- A fresh installation does not talk about the Homey script to someone who has not chosen it.
- On a phone the header takes little room: title and language on one row, tabs on one scrolling row.

## Not in this step
New drivers (step 2); adding a battery from the dashboard with a device file (step 3).

## Approaches
One sensible way: extend `app/presets/accus.json` with a `getest` flag and let the existing wizard render it. A
separate "device library" would be step 3's job and is not needed to list what already works.
