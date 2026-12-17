#!/usr/bin/env python3
"""
test_remote_access.py -- checks the "Use on iPhone & other devices" door:
the Mac's own page needs no password, the remote door needs one for
everything (pages, API, uploads, audio), logins persist via a cookie, a
phone can't change the setup, and Tailscale is driven correctly.

Uses a fake `tailscale` command, so no Tailscale install is needed:
    python3 test_remote_access.py
"""

import http.client
import json
import os
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TMP = Path(tempfile.mkdtemp(prefix="dub_remote_test_"))
FAKE_TS = TMP / "tailscale"
TS_LOG = TMP / "ts_calls.log"
FAKE_TS.write_text(f"""#!/bin/sh
echo "$@" >> "{TS_LOG}"
case "$1 $2" in
  "status --json") echo '{{"BackendState":"Running","Self":{{"DNSName":"my-mac.tail1234.ts.net."}}}}' ;;
  "serve status") cat "{TMP}/serve_state" 2>/dev/null || echo '{{}}' ;;
  "serve --bg") echo "{{\\"Web\\":{{\\"x:443\\":{{\\"Handlers\\":{{\\"/\\":{{\\"Proxy\\":\\"$4\\"}}}}}}}}}}" > "{TMP}/serve_state"; echo "Available within your tailnet" ;;
  "serve --https=443") rm -f "{TMP}/serve_state" ;;
esac
""")
FAKE_TS.chmod(FAKE_TS.stat().st_mode | stat.S_IEXEC)
os.environ["DUBSTITUTE_TAILSCALE"] = str(FAKE_TS)

import remote_access  # noqa: E402
remote_access.CONFIG_FILE = TMP / "remote_access.json"
import app  # noqa: E402
app.REMOTE_PORT = 0  # any free port

failures = []


def check(cond, label):
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        failures.append(label)


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = dict(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    return r.status, dict(r.getheaders()), data


local = app.find_server(0)
threading.Thread(target=local.serve_forever, daemon=True).start()
LP = local.server_address[1]

print("Mac's own page")
s, _, d = req(LP, "GET", "/")
check(s == 200 and b"const IS_REMOTE = false" in d, "opens without a password, knows it's local")
check(b'name="viewport"' in d, "has a mobile viewport")
s, _, d = req(LP, "GET", "/api/remote/status")
st = json.loads(d)
check(st["enabled"] is False and st["has_password"] is False, "status: off, no password yet")
check(st["tailscale"]["running"] and st["tailscale"]["url"] == "https://my-mac.tail1234.ts.net/", "finds Tailscale + this Mac's address")
s, _, d = req(LP, "POST", "/api/remote/enable", {})
check(s == 400, "can't turn on before choosing a password")
s, _, d = req(LP, "POST", "/api/remote/password", {"password": "abc"})
check(s == 400, "too-short password refused")
s, _, d = req(LP, "POST", "/api/remote/password", {"password": "1234567"})
check(s == 400, "7 characters refused (8 minimum)")
s, _, d = req(LP, "POST", "/api/remote/password", {"password": "study-time-42"})
check(s == 200, "password saved")
cfg = json.loads(remote_access.CONFIG_FILE.read_text())
check("study-time-42" not in remote_access.CONFIG_FILE.read_text() and cfg.get("password_hash"), "only a hash is stored")
s, _, d = req(LP, "POST", "/api/remote/enable", {})
check(s == 200 and app.REMOTE["port"], "turned on: remote door open")
RP = app.REMOTE["port"]
for _ in range(50):
    if not remote_access._serve_state["busy"]:
        break
    time.sleep(0.1)
calls = TS_LOG.read_text()
check(f"serve --bg --https=443 http://127.0.0.1:{RP}" in calls, "tailscale serve points at the remote door")
st = json.loads(req(LP, "GET", "/api/remote/status")[2])
check(st["enabled"] and st["tailscale"]["serving"], "status: on and served")

print("Another device, not logged in")
s, h, d = req(RP, "GET", "/")
check(s == 200 and b"Enter the password" in d and b"IS_REMOTE" not in d, "gets the login page, not the app")
s, _, d = req(RP, "GET", "/api/remote/status")
check(s == 401, "API refused")
s, _, d = req(RP, "POST", "/api/jobs")
check(s == 401, "can't start a job")
s, _, d = req(RP, "PUT", "/api/jobs/abc/pdf", body=b"x" * 200000, headers={"X-Filename": "a.pdf"})
check(s == 401, "upload refused (body drained)")
s, _, d = req(RP, "GET", "/apple-touch-icon.png")
check(s == 200 and d[:4] == b"\x89PNG", "home-screen icon is public")
s, _, d = req(RP, "POST", "/api/login", {"password": "wrong"})
check(s == 403, "wrong password refused")
s, h, d = req(RP, "POST", "/api/login", {"password": "study-time-42"})
cookie = h.get("Set-Cookie", "")
check(s == 200 and "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Lax" in cookie
      and cookie.startswith("__Host-"), "right password -> HttpOnly/Secure/__Host- cookie")
check(cookie.split(";")[0].split("=", 1)[1] not in remote_access.CONFIG_FILE.read_text(),
      "the login token itself isn't stored, only its hash")
check(oct(remote_access.CONFIG_FILE.stat().st_mode & 0o777) == "0o600", "settings file readable only by you")
check(json.loads(remote_access.CONFIG_FILE.read_text())["kdf"]["n"] == 2**17, "scrypt cost recorded")
s_, h_, _ = req(RP, "GET", "/")
check(h_.get("X-Frame-Options") == "DENY" and h_.get("X-Content-Type-Options") == "nosniff", "security headers sent")
C = {"Cookie": cookie.split(";")[0]}

print("Another device, logged in")
s, _, d = req(RP, "GET", "/", headers=C)
check(s == 200 and b"const IS_REMOTE = true" in d, "gets the app, knows it's remote")
s, _, d = req(RP, "POST", "/api/remote/password", {"password": "hacked-it"}, headers=C)
check(s == 403, "can't change the password from a phone")
s, _, d = req(RP, "POST", "/api/remote/disable", {}, headers=C)
check(s == 403, "can't turn access off from a phone")
s, _, d = req(RP, "POST", "/api/jobs", headers=C)
job = json.loads(d)["job_id"]
s, _, d = req(RP, "PUT", f"/api/jobs/{job}/pdf", body=b"%PDF-1.4 test",
              headers={**C, "X-Filename": "M%C3%B3dulo%2037.pdf"})
check(s == 200 and app.JOBS[job]["pdf_name"] == "Módulo 37.pdf", "uploads work, accented file names kept")
s, _, d = req(RP, "PUT", f"/api/jobs/{job}/video", body=b"fake",
              headers={**C, "X-Filename": "IMG_0042%20(1).MOV"})
check(s == 200 and app.JOBS[job]["video_path"].endswith("video.MOV"), "iPhone .MOV keeps its extension")

s, _, d = req(RP, "POST", "/api/jobs", headers={**C, "Origin": "https://evil.example"})
check(s == 403, "request from another website refused")
s, _, d = req(RP, "POST", "/api/jobs", headers={**C, "Origin": "https://my-mac.tail1234.ts.net"})
check(s == 200, "request from the app's own Tailscale address allowed")

print("Guessing protection")
remote_access._failed.clear()
t0 = time.time()
codes = [req(RP, "POST", "/api/login", {"password": f"guess{i}"})[0] for i in range(11)]
check(codes[:10] == [403] * 10 and codes[10] == 429, "locked after 10 wrong passwords")
check(req(RP, "POST", "/api/login", {"password": "study-time-42"})[0] == 429, "even the right password waits out the lock")
check(time.time() - t0 > 10, f"wrong guesses get slower ({time.time() - t0:.0f}s for 10)")
remote_access._failed.clear()

print("Logging out")
s, _, d = req(LP, "POST", "/api/remote/logout-all", {})
s, _, d = req(RP, "GET", "/api/remote/status", headers=C)
check(s == 401, "'log out all devices' ends the session")
s, h, d = req(RP, "POST", "/api/login", {"password": "study-time-42"})
C = {"Cookie": h["Set-Cookie"].split(";")[0]}
s, h, d = req(RP, "POST", "/api/logout", headers=C)
s2, _, _ = req(RP, "GET", "/api/remote/status", headers=C)
check(s == 200 and s2 == 401, "phone's own Log out works")

print("Turning off")
s, _, d = req(LP, "POST", "/api/remote/disable", {})
time.sleep(0.5)
check(s == 200 and app.REMOTE["port"] is None, "remote door closed")
check("serve --https=443 off" in TS_LOG.read_text(), "tailscale serve switched off")
try:
    req(RP, "GET", "/")
    closed = False
except OSError:
    closed = True
check(closed, "nothing answers on the remote port any more")
s, _, d = req(LP, "GET", "/")
check(s == 200, "Mac's own page still fine")

print()
print("All passed." if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
