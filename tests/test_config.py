"""Settings stay within their limits, and the profile survives a round trip through the database."""

import json
import unittest

import fixture_adapter  # noqa: F401  (puts app/ on the path)
from planner.config import PlannerConfig, from_dict, reference_household, to_dict


class Overrides(unittest.TestCase):
    def test_values_are_clamped(self):
        cfg = PlannerConfig().with_overrides({'MIN_MARGE': 5, 'SLIJTAGE': -1, 'LAAG_W': 300})
        self.assertEqual(cfg.min_margin, 0.10)
        self.assertEqual(cfg.wear_cost, 0)
        self.assertEqual(cfg.low_power_w, 300)

    def test_invalid_values_keep_the_default(self):
        cfg = PlannerConfig().with_overrides({'MIN_MARGE': 'veel', 'SLIJTAGE': None, 'KOUD_STOP': float('nan')})
        self.assertEqual(cfg.min_margin, 0)
        self.assertEqual(cfg.wear_cost, 0.02)
        self.assertEqual(cfg.cold_stop_c, 1)

    def test_missing_values_keep_the_profile(self):
        """Homey does not send the newer options: a value set in the profile must survive its packet."""
        profile = PlannerConfig().with_overrides({'VOORSPELLING_VERTROUWEN': 0.7, 'SLIJTAGE': 0.04})
        cfg = profile.with_overrides({'MIN_MARGE': 0.01})
        self.assertEqual((cfg.forecast_trust, cfg.wear_cost, cfg.min_margin), (0.7, 0.04, 0.01))

    def test_profile_with_unknown_field_still_loads(self):
        stored = to_dict(reference_household()) | {'removed_option': 1}
        self.assertEqual(from_dict(stored), reference_household())

    def test_day_factor(self):
        cfg = PlannerConfig().with_overrides({'dagFactor': {'2026-12-09': 1.2, '2026-12-10': 9, '2026-12-11': 0}})
        self.assertEqual(cfg.day_factor('2026-12-09'), 1.2)
        self.assertEqual(cfg.day_factor('2026-12-10'), 1.6)
        self.assertEqual(cfg.day_factor('2026-12-11'), 1)
        self.assertEqual(cfg.day_factor('2026-12-12'), 1)


class Storage(unittest.TestCase):
    def test_round_trip(self):
        cfg = reference_household()
        stored = json.loads(json.dumps(to_dict(cfg)))
        self.assertEqual(stored['version'], 1)
        self.assertEqual(from_dict(stored), cfg)

    def test_reference_household(self):
        cfg = reference_household()
        self.assertEqual([b.name for b in cfg.batteries], ['accu-2', 'accu-1'])
        self.assertEqual(cfg.phase_max_a, 22.5)


class NewerProfile(unittest.TestCase):
    def test_keys_of_a_newer_version_are_ignored(self):
        data = to_dict(PlannerConfig())
        data['later'] = 1
        data['batteries'][0]['later'] = 1
        self.assertEqual(from_dict(data), PlannerConfig())


if __name__ == '__main__':
    unittest.main()
