"""Quiet mode: the controller's power cap and the web page that sets it."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ilo_fan as F  # noqa: E402
import quiet_web as W  # noqa: E402


class FakeIlo:
    dry = False
    failures = 0

    def set_floor(self, pct, fans=None):
        return True


class Files(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.until = os.path.join(d.name, "until")
        self.status = os.path.join(d.name, "status.json")

    def write(self, text):
        with open(self.until, "w") as f:
            f.write(str(text))


class QuietController(Files):
    def setUp(self):
        super().setUp()
        cfg = F.merge(F.load_config(None), {
            "anticipate": {"gpu_busy_power_w": 180}, "failsafe": {"normal_limit_w": 250},
            "quiet": {"until_file": self.until, "status_file": self.status}})
        self.ilo = FakeIlo()
        self.ctl = F.Controller(cfg, self.ilo)
        self.gpus = [{"index": i, "temp_c": 60.0, "mem_c": 60.0, "power_w": 90.0,
                      "limit_w": 250.0, "util_pct": 95.0} for i in (0, 1)]
        self.t = 1000.0

        def set_power(gpus, watts):
            for g in gpus:
                g["limit_w"] = float(watts)
        for obj, name, fake in ((F, "read_gpus", lambda: self.gpus), (F, "log", lambda m: None),
                                (self.ctl, "set_power", set_power)):
            p = mock.patch.object(obj, name, fake)
            p.start()
            self.addCleanup(p.stop)

    def run_for(self, seconds):
        end = self.t + seconds
        while self.t < end:
            self.ctl.tick(self.t)
            self.t += 2

    def limits(self):
        return [g["limit_w"] for g in self.gpus]

    def test_cap_and_return(self):
        self.run_for(10)
        self.assertEqual(self.limits(), [250, 250])
        self.assertEqual(self.ctl.step, 50)
        self.write(int(time.time()) + 3600)
        self.run_for(6)
        self.assertEqual(self.limits(), [100, 100])
        self.assertEqual(self.ctl.step, 30)      # a capped GPU cannot draw 180 W
        self.write(0)
        self.run_for(4)
        self.assertEqual(self.limits(), [250, 250])
        self.run_for(4)
        self.assertEqual(self.ctl.step, 50)

    def test_no_fast_drop_until_the_cap_is_real(self):
        self.run_for(10)
        self.ctl.set_power = lambda gpus, watts: None    # nvidia-smi refuses
        self.write(int(time.time()) + 3600)
        self.run_for(60)
        self.assertEqual(self.ctl.step, 50)

    def test_no_fast_drop_after_a_hot_moment(self):
        self.run_for(10)
        self.write(int(time.time()) + 3600)
        self.gpus[0]["temp_c"] = 81.0
        self.run_for(6)
        self.assertEqual(self.ctl.step, 100)
        self.gpus[0]["temp_c"] = 60.0
        self.run_for(60)
        self.assertEqual(self.ctl.step, 100)

    def test_normal_load_still_steps_down_slowly(self):
        self.run_for(10)
        for g in self.gpus:
            g.update(util_pct=0.0, power_w=40.0)
        self.run_for(100)
        self.assertEqual(self.ctl.step, 50)

    def test_expiry(self):
        end = int(time.time()) + 3600
        self.write(end)
        self.run_for(4)
        self.assertEqual(self.limits(), [100, 100])
        with mock.patch.object(F.time, "time", lambda: end + 1):
            self.run_for(4)
        self.assertEqual(self.limits(), [250, 250])

    def test_cap_left_behind_is_cleared_at_start(self):
        for g in self.gpus:
            g["limit_w"] = 100.0
        self.run_for(4)
        self.assertEqual(self.limits(), [250, 250])

    def test_bad_files_mean_normal(self):
        for text in ("", "soon", "-5", "9" * 40, int(time.time()) + 9 * 3600):
            self.write(text)
            self.run_for(4)
            self.assertEqual(self.limits(), [250, 250], text)

    def test_failsafe_wins_when_quiet_ends(self):
        self.write(int(time.time()) + 3600)
        self.run_for(4)
        self.ilo.failures = 5
        self.gpus[0]["temp_c"] = 84.0
        self.run_for(4)
        self.write(0)
        self.run_for(60)
        self.assertEqual(self.limits(), [100, 100])

    def test_hot_gpu_is_still_an_emergency(self):
        self.write(int(time.time()) + 3600)
        self.gpus[1]["temp_c"] = 81.0
        self.run_for(2)
        self.assertEqual(self.ctl.step, 100)

    def test_off_by_default(self):
        self.ctl.cfg["quiet"]["until_file"] = ""
        self.gpus[0]["limit_w"] = 150.0
        self.run_for(4)
        self.assertEqual(self.limits(), [150, 250])

    def test_status_file(self):
        self.run_for(2)
        with open(self.status) as f:
            s = json.load(f)
        self.assertIsNone(s["quiet_until"])
        self.assertEqual(len(s["gpus"]), 2)


class Web(Files):
    def setUp(self):
        super().setUp()
        self.server = W.ThreadingHTTPServer(("127.0.0.1", 0), W.Handler)
        self.server.opts = types.SimpleNamespace(
            until_file=self.until, status_file=self.status, tz="America/Chicago")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        for obj, name, fake in ((W.time, "sleep", lambda s: None), (W, "print", lambda *a, **k: None)):
            p = mock.patch.object(obj, name, fake, create=True)
            p.start()
            self.addCleanup(p.stop)

    def ask(self, method="GET", body=None, path="/", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(c.close)
        c.request(method, path, body, headers)
        r = c.getresponse()
        return r.status, r.read().decode()

    def saved(self):
        with open(self.until) as f:
            return int(f.read())

    def test_choices(self):
        for h in (1, 2, 4, 8):
            self.assertEqual(self.ask("POST", f"hours={h}")[0], 303)
            self.assertAlmostEqual(self.saved(), time.time() + h * 3600, delta=5)
        self.assertEqual(self.ask("POST", "hours=0")[0], 303)
        self.assertEqual(self.saved(), 0)

    def test_refuses_anything_else(self):
        for body in ("hours=3", "hours=-1", "hours=99", "hours=x", "", "hours=1" + "&a=b" * 90):
            self.assertEqual(self.ask("POST", body)[0], 400, body)
        self.assertEqual(self.ask("POST", "hours=1", Origin="http://evil.example")[0], 403)
        self.assertEqual(self.ask("POST", "hours=1", Host="evil.example")[0], 403)
        self.assertEqual(self.ask(path="/../etc/passwd")[0], 404)
        self.assertFalse(os.path.exists(self.until))

    def test_page_states(self):
        self.assertIn("Not available", self.ask()[1])
        for until, text in ((None, "Normal operation"), (int(time.time()) + 3600, "Quiet until")):
            with open(self.status, "w") as f:
                json.dump({"time": time.time(), "quiet_until": until}, f)
            self.write(until or 0)
            page = self.ask()[1]
            self.assertIn(text, page)
            self.assertNotIn("Saved.", page)
        self.write(0)       # chosen, but not applied yet
        page = self.ask()[1]
        self.assertIn("Normal operation", page)
        self.assertIn("Saved.", page)

    def test_clock(self):
        now = 1798497000  # 2026-12-28 16:30 in Chicago
        self.assertEqual(W.clock(now, now, "America/Chicago"), "4:30 PM")
        self.assertEqual(W.clock(now + 8 * 3600, now, "America/Chicago"), "12:30 AM Tuesday")


if __name__ == "__main__":
    unittest.main()
