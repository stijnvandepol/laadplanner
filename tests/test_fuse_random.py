"""The main fuse in thousands of made-up homes: whatever the batteries were doing and are asked to do, a phase with a
charging battery ends within the limit, with the phase of a battery filled in or not. And the Homey script gives the
same commands as the bridge. The homes come from a fixed seed, so a failure can be repeated."""

import json
import random
import shutil
import subprocess
import unittest
from pathlib import Path

from test_bridge_safety import QUARTER, run_input

BATCH = Path(__file__).resolve().parent / 'homey' / 'run_batch.js'
ACTIONS = ('AUTO', 'AUTO', 'LADEN', 'LADEN', 'VASTHOUDEN', 'ONTLADEN')


def home(rng: random.Random, max_batteries: int = 3):
    """A home with its real phases, and what the link sees of it."""
    house = [rng.choice((0, rng.uniform(0, 1500), rng.uniform(0, 6000), -rng.uniform(0, 4000))) for _ in range(3)]
    batteries, real = [], []
    for n in range(rng.randint(1, max_batteries)):
        phase, max_w = rng.randint(1, 3), rng.choice((800, 2500))
        w = rng.choice((0, rng.randint(-max_w, max_w)))
        real.append(phase)
        house_with = {
            'name': f'accu-{n + 1}',
            'min_pct': rng.choice((12, 12, 30)),
            'max_w': max_w,
            'method': 'follow',
            'phase': rng.choice((0, phase)),
            'soc': rng.choice((12, 29, 50, 80, 100)),
            'w': w,
            'temp': rng.choice((0, 15, 15)),
            'silent_s': 10,
            'previous': rng.choice((None, 'AUTO', 'LADEN')),
        }
        batteries.append(house_with)
    power = [house[i] + sum(b['w'] for b, p in zip(batteries, real, strict=True) if p == i + 1) for i in range(3)]
    orders = [
        {'naam': b['name'], 'actie': rng.choice(ACTIONS), 'vermogen_w': rng.choice((0, 1000, 2500))} for b in batteries
    ]
    for b in batteries:  # now and then a battery cannot be read, wholly or only its power
        lost = rng.random()
        if lost < 0.2:
            b['w'] = None
        if lost < 0.1:
            b['soc'] = b['temp'] = None
    return (
        house,
        real,
        {
            'now_minute': 31,
            'quarter': QUARTER,
            'net_w': round(sum(power)),
            'phases_a': [abs(p) / 230 for p in power],  # some meters give the current without its direction
            'main_fuse_a': rng.choice((16, 20, 25, 35)),
            'batteries': batteries,
            'answer': {'opdrachten': orders},
        },
    )


class RandomHomes(unittest.TestCase):
    def test_a_phase_with_a_charging_battery_stays_within_the_fuse(self):
        rng, charging = random.Random(20261222), 0
        for number in range(20000):
            house, real, data = home(rng)
            watts = {c.name: c.power_w for c in run_input(data).commands}
            limit = min(25, data['main_fuse_a']) * 0.9
            for phase in (1, 2, 3):
                mine = [watts[b['name']] for b, p in zip(data['batteries'], real, strict=True) if p == phase]
                if not any(w > 0 for w in mine):
                    continue
                charging += 1
                amps = (house[phase - 1] + sum(mine)) / 230
                self.assertLessEqual(amps, limit + 0.01, f'home {number}: {json.dumps(data)} -> {watts}')
        self.assertGreater(charging, 3000)  # the homes do charge

    @unittest.skipUnless(shutil.which('node'), 'node is not installed')
    def test_the_homey_script_and_the_bridge_agree(self):
        rng = random.Random(7)
        inputs = [home(rng, max_batteries=2)[2] for _ in range(1500)]
        out = subprocess.run(
            ['node', str(BATCH)], input=json.dumps(inputs), capture_output=True, text=True, timeout=120
        )
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        for data, script in zip(inputs, json.loads(out.stdout), strict=True):
            bridge = {c.name: (c.action, c.power_w) for c in run_input(data).commands}
            self.assertEqual({c['name']: (c['action'], c['power_w']) for c in script}, bridge, json.dumps(data))


if __name__ == '__main__':
    unittest.main()
