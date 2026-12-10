"""Checks for the parts of ilo_fan that need no iLO, GPU or root."""
import os
import sys
import tomllib
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ilo_fan as F  # noqa: E402

EXAMPLE = os.path.join(ROOT, "ilo-fan.toml.example")


def unknown_keys(over, base, prefix=""):
    for k, v in over.items():
        if k not in base:
            yield prefix + k
        elif isinstance(v, dict) and isinstance(base[k], dict):
            yield from unknown_keys(v, base[k], prefix + k + ".")


class ExampleConfig(unittest.TestCase):
    def test_loads(self):
        cfg = F.load_config(EXAMPLE)
        self.assertLess(cfg["control"]["target_c"], cfg["control"]["emergency_c"])

    def test_has_no_unknown_keys(self):
        # load_config merges silently, so a misspelt key would just be ignored.
        with open(EXAMPLE, "rb") as f:
            over = tomllib.load(f)
        self.assertEqual(list(unknown_keys(over, F.DEFAULTS)), [])


class Model(unittest.TestCase):
    cfg = F.load_config(None)

    def test_more_power_needs_more_fan(self):
        speeds = [F.fan_needed(self.cfg, p, 70.0, 25.0) for p in (50, 100, 150, 200, 250)]
        self.assertEqual(speeds, sorted(speeds))
        self.assertGreater(speeds[-1], speeds[0])

    def test_no_power_and_no_headroom(self):
        self.assertEqual(F.fan_needed(self.cfg, 0, 70.0, 25.0), 0.0)
        self.assertEqual(F.fan_needed(self.cfg, 100, 25.5, 25.0), 100.0)

    def test_model_round_trips(self):
        # At the fan speed the model asks for, the predicted rise is the headroom.
        fan = F.fan_needed(self.cfg, 150, 70.0, 25.0)
        self.assertAlmostEqual(150 * F.rth(self.cfg, fan), 45.0, places=6)

    def test_pwm_is_clamped(self):
        self.assertEqual(F.pct_to_pwm(-10), 0)
        self.assertEqual(F.pct_to_pwm(100), 255)
        self.assertEqual(F.pct_to_pwm(250), 255)


if __name__ == "__main__":
    unittest.main()
