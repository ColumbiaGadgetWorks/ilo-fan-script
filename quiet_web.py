#!/usr/bin/env python3
"""Small web page that turns quiet mode on or off.

It only saves an end time (Unix seconds) to a file. ilo_fan.py reads that file, checks
it and sets the GPU power limits, so this page needs no rights over the GPUs or fans.
There is no login: keep it behind a firewall. Standard library only.
"""

import argparse
import html
import ipaddress
import json
import os
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

HOURS = (1, 2, 4, 8)

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GPU server quiet mode</title>
<style>
:root {{ color-scheme: light dark; --bg:#f3f5f4; --card:#fff; --ink:#17211d; --soft:#56635d;
  --line:#cdd6d1; --on:#0b6b4f; --onink:#fff; --pick:#e2f2eb; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#111715; --card:#1a2320; --ink:#edf3f0;
  --soft:#a3b1ab; --line:#36443e; --on:#5fd0a8; --onink:#08231a; --pick:#1d3a30; }} }}
* {{ box-sizing:border-box }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:18px/1.45 system-ui,sans-serif }}
main {{ max-width:27rem; margin:0 auto; padding:1.5rem 1rem 2.5rem }}
h1 {{ font-size:1.05rem; font-weight:600; color:var(--soft); margin:0 0 .25rem }}
.state {{ font-size:1.9rem; line-height:1.2; font-weight:700; margin:0 0 .4rem }}
.note {{ color:var(--soft); margin:0 0 1.25rem; font-size:1rem }}
fieldset {{ border:0; margin:0; padding:0 }}
legend {{ font-weight:600; padding:0; margin-bottom:.6rem }}
label {{ display:flex; align-items:center; gap:.8rem; min-height:3.4rem; padding:.5rem 1rem;
  background:var(--card); border:1px solid var(--line); border-radius:.6rem; margin-bottom:.5rem }}
label:has(:checked) {{ border-color:var(--on); background:var(--pick) }}
input {{ width:1.3rem; height:1.3rem; accent-color:var(--on); margin:0 }}
button {{ width:100%; min-height:3.5rem; margin-top:.7rem; border:0; border-radius:.6rem;
  background:var(--on); color:var(--onink); font:600 1.15rem system-ui,sans-serif }}
:focus-visible {{ outline:3px solid var(--on); outline-offset:2px }}
</style></head><body><main>
<h1>GPU server</h1>
<p class="state">{state}</p>
<p class="note">{note}</p>
<form method="post" action="/">
<fieldset><legend>Change to</legend>
{options}
</fieldset>
<button type="submit">Submit</button>
</form>
</main></body></html>
"""


def clock(ts, now, tz):
    """'4:15 PM', with the day when it is not today."""
    t, n = time_at(ts, tz), time_at(now, tz)
    text = f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
    return text if t.date() == n.date() else f"{text} {t.strftime('%A')}"


def time_at(ts, tz):
    return datetime.fromtimestamp(ts, ZoneInfo(tz))


def read_status(path, now):
    """ilo-fan's status, or None when it is missing or more than 30 s old."""
    try:
        with open(path) as f:
            s = json.load(f)
        return s if abs(now - s["time"]) <= 30 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def read_saved(path, now):
    """The end time last chosen here, or None when it is over or there is none."""
    try:
        with open(path) as f:
            until = int(f.read(20))
    except (OSError, ValueError):
        return None
    return until if until > now else None


def render(status, saved, now, tz):
    if status is None:
        state = "Not available"
        note = "The fan controller is not reporting, so a change may not take effect."
    elif status.get("quiet_until"):
        state = f"Quiet until {clock(status['quiet_until'], now, tz)}"
        note = ("The GPUs are power limited, so AI jobs run slower. "
                "The fans take about a minute to slow down.")
    else:
        state, note = "Normal operation", "The GPUs can use full power."
    if status is not None and saved != status.get("quiet_until"):
        # ilo-fan is slow to answer while it talks to the iLO.
        state = f"Quiet until {clock(saved, now, tz)}" if saved else "Normal operation"
        note = "Saved. The server can take up to 30 seconds to apply it."
    quiet = bool(saved)
    items = [(str(h), f"Quiet for {h} hour{'s' if h > 1 else ''}") for h in HOURS]
    items.append(("0", "Return to normal operation"))
    pick = "0" if quiet else "1"
    options = "\n".join(
        f'<label><input type="radio" name="hours" value="{v}"'
        f'{" checked" if v == pick else ""} required>{html.escape(t)}</label>' for v, t in items)
    return PAGE.format(state=html.escape(state), note=html.escape(note), options=options)


def host_ok(host):
    """Only plain IP addresses or localhost, so another site's name cannot be pointed here."""
    name = urlsplit("//" + (host or "")).hostname or ""
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def save_until(path, until):
    tmp = f"{path}.{os.getpid()}.{time.monotonic_ns()}"
    with open(tmp, "w") as f:
        f.write(f"{until}\n")
    os.replace(tmp, path)


class Handler(BaseHTTPRequestHandler):
    timeout = 10
    server_version, sys_version = "quiet", ""

    def reply(self, code, body="", extra=()):
        data = body.encode()
        self.send_response(code)
        for k, v in (("Content-Type", "text/html; charset=utf-8"),
                     ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                     ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff"),
                     ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                      "form-action 'self'; frame-ancestors 'none'"), *extra):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        if not host_ok(self.headers.get("Host")):
            return self.reply(403, "Open this page by its IP address.")
        if self.path != "/":
            return self.reply(404, "Not found")
        o, now = self.server.opts, time.time()
        self.reply(200, render(read_status(o.status_file, now),
                               read_saved(o.until_file, now), now, o.tz))

    do_HEAD = do_GET

    def do_POST(self):
        self.close_connection = True
        host, origin = self.headers.get("Host"), self.headers.get("Origin")
        # A page on another site must not be able to submit this form.
        if not host_ok(host) or (origin is not None and origin != f"http://{host}"):
            return self.reply(403, "Refused")
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 < size <= 200:
                raise ValueError
            hours = int(parse_qs(self.rfile.read(size).decode("ascii"))["hours"][0])
            if hours != 0 and hours not in HOURS:
                raise ValueError
        except (ValueError, KeyError):
            return self.reply(400, "Pick one of the options on the page.")
        o = self.server.opts
        until = int(time.time()) + hours * 3600 if hours else 0
        save_until(o.until_file, until)
        print(f"{self.client_address[0]} chose {hours} h", flush=True)
        # Wait for ilo-fan to pick it up, so the page shows the new state.
        for _ in range(16):
            s = read_status(o.status_file, time.time())
            if s and (s.get("quiet_until") or 0) == until:
                break
            time.sleep(0.5)
        self.reply(303, extra=(("Location", "/"),))

    def log_message(self, *args):
        pass  # only choices are logged


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8030)
    p.add_argument("--until-file", default="/var/lib/ilo-fan-quiet/until")
    p.add_argument("--status-file", default="/run/ilo-fan/status.json")
    p.add_argument("--tz", default="America/Chicago")
    opts = p.parse_args()
    ZoneInfo(opts.tz)
    server = ThreadingHTTPServer((opts.bind, opts.port), Handler)
    server.opts = opts
    server.serve_forever()


if __name__ == "__main__":
    main()
