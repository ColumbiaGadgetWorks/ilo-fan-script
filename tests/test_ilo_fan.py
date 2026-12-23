"""Checks for the parts of ilo_fan that need no iLO, GPU or root."""
import os
import sys
import tomllib
import unittest
from unittest import mock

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


def gpu(index=0, temp=40.0, power=40.0, util=0.0, mem=40.0):
    return {"index": index, "temp_c": temp, "mem_c": mem, "power_w": power,
            "limit_w": 250.0, "util_pct": util}


class FakeIlo:
    dry = False
    failures = 0

    def __init__(self):
        self.sent = []

    def set_floor(self, pct, fans=None):
        self.sent.append(pct)
        return True


class ControllerTest(unittest.TestCase):
    def setUp(self):
        cfg = F.merge(F.load_config(None),
                      {"anticipate": {"gpu_busy_power_w": [130, 180]}})
        self.ilo = FakeIlo()
        self.ctl = F.Controller(cfg, self.ilo)
        self.gpus = [gpu(0), gpu(1)]
        for name, fake in (("read_gpus", self.read), ("log", lambda msg: None)):
            patcher = mock.patch.object(F, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def read(self):
        if isinstance(self.gpus, Exception):
            raise self.gpus
        return self.gpus

    def run_for(self, start, seconds):
        for t in range(start, start + seconds, 2):
            self.ctl.tick(float(t))
        return start + seconds

    def test_idle_stays_stock(self):
        self.run_for(1000, 60)
        self.assertEqual(self.ctl.step, 0)

    def test_short_job_is_ignored(self):
        t = self.run_for(1000, 10)
        self.gpus = [gpu(0, util=90), gpu(1)]
        t = self.run_for(t, 4)
        self.gpus = [gpu(0), gpu(1)]
        self.run_for(t, 10)
        self.assertEqual(self.ctl.step, 0)

    def test_busy_gpu_uses_its_own_power(self):
        self.gpus = [gpu(0, util=90), gpu(1)]
        t = self.run_for(1000, 8)
        self.assertEqual(self.ctl.step, 40)
        self.gpus = [gpu(0), gpu(1, util=90)]
        self.run_for(t, 8)
        self.assertEqual(self.ctl.step, 50)

    def test_hot_memory_is_an_emergency(self):
        self.gpus = [gpu(0), gpu(1, temp=60, mem=80)]
        self.run_for(1000, 2)
        self.assertEqual(self.ctl.step, 100)

    def test_card_without_memory_sensor(self):
        self.gpus = [gpu(0, mem=None)]
        self.run_for(1000, 4)
        self.assertEqual(self.ctl.step, 0)

    def test_lost_readings_raise_the_floor_then_recover(self):
        t = self.run_for(1000, 10)
        self.gpus = RuntimeError("GPU is lost")
        t = self.run_for(t, 4)
        self.assertEqual(self.ctl.step, 0)
        t = self.run_for(t, 2)
        self.assertEqual(self.ctl.step, 70)
        t = self.run_for(t, 60)
        self.assertEqual(self.ilo.sent.count(70), 1)
        self.gpus = [gpu(0), gpu(1)]
        self.run_for(t, 1000)
        self.assertEqual(self.ctl.step, 0)

    def test_lost_readings_never_lower_the_floor(self):
        self.gpus = [gpu(0, temp=81)]
        t = self.run_for(1000, 2)
        self.gpus = RuntimeError("GPU is lost")
        self.run_for(t, 60)
        self.assertEqual(self.ctl.step, 100)


if __name__ == "__main__":
    unittest.main()
