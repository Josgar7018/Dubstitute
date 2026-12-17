#!/usr/bin/env python3
"""
test_tailscale_launch.py -- checks that Dubstitute opens Tailscale when it
starts, explains clearly when Tailscale isn't installed / signed in /
switched on, connects the iPhone door as soon as Tailscale comes up, and
that setup.sh skips the Tailscale install when it's already there.

Uses a fake `tailscale` command, a fake Tailscale.app and a fake `open`,
so nothing real is installed or opened:
    python3 test_tailscale_launch.py
"""

import http.client
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

TMP = Path(tempfile.mkdtemp(prefix="dub_ts_launch_"))
STATE = TMP / "backend_state"          # what the fake Tailscale reports
OPEN_LOG = TMP / "open_calls.log"
TS_LOG = TMP / "ts_calls.log"
FAKE_APP = TMP / "Tailscale.app"
FAKE_APP.mkdir()


def write_exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


FAKE_TS = TMP / "tailscale"
write_exe(FAKE_TS, f"""#!/bin/sh
echo "$@" >> "{TS_LOG}"
case "$1 $2" in
  "status --json")
    s=$(cat "{STATE}" 2>/dev/null)
    [ -z "$s" ] && {{ echo "failed to connect to local Tailscale service" >&2; exit 1; }}
    echo "{{\\"BackendState\\":\\"$s\\",\\"Self\\":{{\\"DNSName\\":\\"my-mac.tail1234.ts.net.\\"}}}}" ;;
  "serve status") echo '{{}}' ;;
  "serve --bg") echo "Available within your tailnet" ;;
esac
""")
# Fake `open`: logs its arguments; opening the app "starts" Tailscale in
# whatever state ON_OPEN says (like the real app coming up signed in).
FAKE_OPEN = TMP / "open"
write_exe(FAKE_OPEN, f"""#!/bin/sh
echo "$@" >> "{OPEN_LOG}"
[ -f "{TMP}/on_open" ] && cp "{TMP}/on_open" "{STATE}"
exit 0
""")
os.environ["DUBSTITUTE_TAILSCALE"] = str(FAKE_TS)
os.environ["DUBSTITUTE_TAILSCALE_APP"] = str(FAKE_APP)
os.environ["DUBSTITUTE_OPEN_CMD"] = str(FAKE_OPEN)

import remote_access  # noqa: E402
remote_access.CONFIG_FILE = TMP / "remote_access.json"
import app  # noqa: E402
import notify  # noqa: E402
SENT = []
notify.send_async = lambda *a, **k: SENT.append((a, k))   # never send a real phone alert

failures = []


def check(cond, label):
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        failures.append(label)


def reset(state=None, on_open=None):
    for p in (STATE, OPEN_LOG, TMP / "on_open", TS_LOG):
        p.unlink(missing_ok=True)
    if state:
        STATE.write_text(state)
    if on_open:
        (TMP / "on_open").write_text(on_open)
    remote_access.launch_state.update(done=False, state="", message="")


print("Tailscale not running yet; opening the app connects it")
reset(on_open="Running")
t0 = time.time()
r = remote_access.launch_tailscale(wait=10, poll=0.2)
check(OPEN_LOG.exists() and OPEN_LOG.read_text().split() == ["-g", str(FAKE_APP)],
      "opens Tailscale.app in the background (open -g)")
check(r["state"] == "Running" and "connected" in r["message"], "reports connected")
check("my-mac.tail1234.ts.net" in r["message"], "names this Mac's Tailscale address")
check(time.time() - t0 < 3, "doesn't wait around once connected")
check(remote_access.launch_state["done"] and remote_access.launch_state["state"] == "Running",
      "the app can show what happened")

print("Signed out")
reset(on_open="NeedsLogin")
t0 = time.time()
r = remote_access.launch_tailscale(wait=20, poll=0.2)
check(r["state"] == "NeedsLogin", "detects 'not signed in'")
check("Log in" in r["message"] and "menu bar" in r["message"], "tells you where to sign in")
check(time.time() - t0 < 8, "stops waiting after a few seconds (won't fix itself)")

print("Signed in but switched off")
reset(on_open="Stopped")
r = remote_access.launch_tailscale(wait=20, poll=0.2)
check(r["state"] == "Stopped" and "turn it on" in r["message"], "says to turn it on")

print("App never answers")
reset()
r = remote_access.launch_tailscale(wait=1.5, poll=0.2)
check(r["state"] == "NotRunning" and "isn't running" in r["message"], "says Tailscale isn't running")

print("Not installed at all")
os.environ["DUBSTITUTE_TAILSCALE"] = ""
os.environ["DUBSTITUTE_TAILSCALE_APP"] = str(TMP / "nope.app")
_saved = (remote_access._CLI_CANDIDATES, remote_access._APP_CANDIDATES, remote_access.shutil.which)
remote_access._CLI_CANDIDATES = ()
remote_access._APP_CANDIDATES = ()
orig_which = remote_access.shutil.which
remote_access.shutil.which = lambda name: None if name == "tailscale" else orig_which(name)
os.environ.pop("DUBSTITUTE_TAILSCALE")
os.environ.pop("DUBSTITUTE_TAILSCALE_APP")
reset()
r = remote_access.launch_tailscale(wait=5, poll=0.2)
check(r["state"] == "NotInstalled" and not r["opened"], "reports not installed, opens nothing")
check("Install and Run" in r["message"], "says how to install it")
remote_access._CLI_CANDIDATES, remote_access._APP_CANDIDATES, remote_access.shutil.which = _saved
os.environ["DUBSTITUTE_TAILSCALE"] = str(FAKE_TS)
os.environ["DUBSTITUTE_TAILSCALE_APP"] = str(FAKE_APP)

print("Switch off with DUBSTITUTE_OPEN_TAILSCALE=0")
reset()
os.environ["DUBSTITUTE_OPEN_TAILSCALE"] = "0"
check(remote_access.open_tailscale_app() is False and not OPEN_LOG.exists(), "doesn't open it")
os.environ.pop("DUBSTITUTE_OPEN_TAILSCALE")

print("App startup with iPhone access on, Tailscale signed out, then signed in")
reset(on_open="NeedsLogin")
remote_access.set_password("study-time-42")
remote_access.set_enabled(True)
app.REMOTE_PORT = 0
port = app.open_remote_door()
app.start_tailscale(port)
for _ in range(100):
    if remote_access.launch_state["done"]:
        break
    time.sleep(0.2)
check(remote_access.launch_state["state"] == "NeedsLogin", "startup notices Tailscale is signed out")
time.sleep(0.5)
check(SENT and "Tailscale" in SENT[0][0][0], "sends a phone alert about it")
check(not TS_LOG.read_text().count("serve --bg"), "doesn't try to connect the door yet")

local = app.find_server(0)
threading.Thread(target=local.serve_forever, daemon=True).start()
LP = local.server_address[1]


def req(method, path):
    c = http.client.HTTPConnection("127.0.0.1", LP, timeout=10)
    c.request(method, path, body=b"{}" if method == "POST" else None,
              headers={"Content-Type": "application/json"} if method == "POST" else {})
    r = c.getresponse()
    return r.status, json.loads(r.read() or b"{}")


s, st = req("GET", "/api/remote/status")
check(st["tailscale"]["backend_state"] == "NeedsLogin" and "Log in" in st["tailscale"]["hint"],
      "app's status shows the reason + what to do")
check(st["tailscale_launch"]["done"], "app knows startup check finished (banner can show)")
OPEN_LOG.unlink(missing_ok=True)
s, r = req("POST", "/api/remote/open-tailscale")
check(s == 200 and OPEN_LOG.exists(), "'Open Tailscale' button opens it")

STATE.write_text("Running")          # you sign in from the menu bar
for _ in range(80):
    if "serve --bg" in TS_LOG.read_text():
        break
    time.sleep(0.2)
check(f"serve --bg --https=443 http://127.0.0.1:{port}" in TS_LOG.read_text(),
      "connects the iPhone door by itself once you sign in")

print("setup.sh skips the install when Tailscale is already there")
sh = (HERE / "setup.sh").read_text()
block = sh[sh.index('TS_PKG_URL='):sh.index('echo -e "${GREEN}Everything')]
script = TMP / "ts_block.sh"
script.write_text("set -euo pipefail\nok(){ echo \"OK $1\"; }\ninfo(){ echo \"INFO $1\"; }\n"
                  "warn(){ echo \"WARN $1\"; }\n" + block)
fakebin = TMP / "bin"
fakebin.mkdir()
write_exe(fakebin / "brew", f"#!/bin/sh\necho \"$@\" >> \"{TMP}/brew.log\"\nexit 0\n")
write_exe(fakebin / "tailscale", "#!/bin/sh\nexit 0\n")
env = dict(os.environ, PATH=f"{fakebin}:/usr/bin:/bin", HOME=str(TMP))
out = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
check("already installed -- skipping" in out.stdout and not (TMP / "brew.log").exists(),
      "already installed -> skipped, nothing downloaded")
(fakebin / "tailscale").unlink()
out = subprocess.run(["bash", str(script)], env=dict(env, DUBSTITUTE_SKIP_TAILSCALE="1"),
                     capture_output=True, text=True)
check("skipped" in out.stdout and not (TMP / "brew.log").exists(), "DUBSTITUTE_SKIP_TAILSCALE=1 skips it")
out = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
check(out.returncode == 0 and "WARN Tailscale didn't get installed" in out.stdout,
      "install that doesn't work -> clear warning, setup carries on")

write_exe(fakebin / "uname", "#!/bin/sh\necho Darwin\n")      # pretend to be a Mac
write_exe(fakebin / "brew", f"#!/bin/sh\necho \"$@\" >> \"{TMP}/brew.log\"\n"
          f"mkdir -p \"{TMP}/Applications/Tailscale.app\"\nexit 0\n")
out = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
check((TMP / "brew.log").read_text().split() == ["install", "--cask", "tailscale-app"],
      "missing -> installs the Tailscale app with Homebrew (cask tailscale-app)")
check("OK Tailscale installed" in out.stdout and "sign in" in out.stdout, "then says it's installed + to sign in")
out = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
check("already installed -- skipping" in out.stdout
      and (TMP / "brew.log").read_text().count("install") == 1, "next run: skipped, no re-download")

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  - " + f)
    sys.exit(1)
print("All passed.")
