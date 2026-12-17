"""
remote_access.py -- lets you use Dubstitute from your iPhone, iPad or any
other computer, while the work still happens on this Mac.

How it fits together:

* The app always listens on 127.0.0.1 (this Mac only). Opening it on the
  Mac itself needs no password, same as before.
* When "access from other devices" is on, the app opens a second door, also
  on 127.0.0.1 only, where every request needs the password. Nothing is
  opened up on your Wi-Fi or the internet.
* Tailscale (free, https://tailscale.com) connects your own devices to each
  other privately, from anywhere. `tailscale serve` hands requests from your
  other devices to that second, password-protected door, over HTTPS (which
  iPhone Safari needs for things like recording your voice).

Security, in short:
* The password is never stored. Only a salted scrypt hash is (scrypt is a
  deliberately slow, memory-hard password hash: N=2^17, r=8, p=1, 16-byte
  random salt), in remote_access.json, readable only by your user (0600).
* Password checks use a constant-time compare, run one at a time, get
  slower after a few wrong tries, and lock logins for 15 minutes after 10
  wrong tries.
* A login gives the device a random 256-bit token in a cookie that is
  HttpOnly (page scripts can't read it), Secure (HTTPS only), SameSite=Lax
  and __Host- prefixed (can't be set by another site). Only a SHA-256 hash
  of each token is stored, so the file alone can't be used to log in.
  Tokens last a year; a new password or "Log out all devices" ends them all.
* The remote door only listens on 127.0.0.1, so only Tailscale (HTTPS, and
  WireGuard-encrypted between your devices) can reach it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "remote_access.json"
COOKIE_NAME = "__Host-dub_session"
SESSION_SECONDS = 365 * 24 * 3600
MIN_PASSWORD_LEN = 8
KDF = {"n": 2**17, "r": 8, "p": 1}          # scrypt cost (~128 MB, ~0.3 s per check)
LOCKOUT_AFTER = 10                          # wrong passwords within LOCKOUT_SECONDS...
LOCKOUT_SECONDS = 15 * 60                   # ...lock logins for this long

_lock = threading.Lock()
_failed: list[float] = []          # times of recent wrong passwords (slows down guessing)
_login_lock = threading.Lock()     # password checks run one at a time
_serve_state = {"busy": False, "message": "", "approve_url": None, "error": None}


# --------------------------------------------------------------------------
# config file
# --------------------------------------------------------------------------

def _load() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save(cfg: dict) -> None:
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_FILE)


def is_enabled() -> bool:
    return bool(_load().get("enabled")) and has_password()


def set_enabled(on: bool) -> None:
    with _lock:
        cfg = _load()
        cfg["enabled"] = bool(on)
        _save(cfg)


# --------------------------------------------------------------------------
# password + sessions
# --------------------------------------------------------------------------

def _hash_pw(password: str, salt: bytes, kdf: dict | None = None) -> str:
    k = kdf or KDF
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=k["n"], r=k["r"], p=k["p"],
                          maxmem=256 * 1024 * 1024, dklen=32).hex()


def has_password() -> bool:
    cfg = _load()
    return bool(cfg.get("password_hash") and cfg.get("salt"))


def set_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"Use at least {MIN_PASSWORD_LEN} characters.")
    salt = secrets.token_bytes(16)
    with _lock:
        cfg = _load()
        cfg["salt"] = salt.hex()
        cfg["password_hash"] = _hash_pw(password, salt)
        cfg["kdf"] = dict(KDF, name="scrypt")
        cfg["sessions"] = {}       # a new password logs every device out
        _save(cfg)


class LockedOut(Exception):
    pass


def check_password(password: str) -> bool:
    """Constant-time check, one at a time. After a few wrong tries each
    attempt waits longer; after LOCKOUT_AFTER it refuses for a while."""
    with _login_lock:
        now = time.time()
        _failed[:] = [t for t in _failed if now - t < LOCKOUT_SECONDS]
        if len(_failed) >= LOCKOUT_AFTER:
            raise LockedOut()
        delay = min(10.0, 0.5 * max(0, len(_failed) - 2))
        if delay:
            time.sleep(delay)
        cfg = _load()
        if not cfg.get("password_hash") or not cfg.get("salt"):
            return False
        kdf = cfg.get("kdf") or {"n": 2**14, "r": 8, "p": 1}
        ok = hmac.compare_digest(
            _hash_pw((password or "")[:1024], bytes.fromhex(cfg["salt"]), kdf), cfg["password_hash"])
        if not ok:
            _failed.append(time.time())
        else:
            _failed.clear()
        return ok


def _token_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_session() -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _lock:
        cfg = _load()
        sessions = {k: t for k, t in cfg.get("sessions", {}).items() if now - t < SESSION_SECONDS}
        sessions[_token_key(token)] = now
        cfg["sessions"] = sessions
        _save(cfg)
    return token


def valid_session(token: str | None) -> bool:
    if not token:
        return False
    created = _load().get("sessions", {}).get(_token_key(token))
    return created is not None and time.time() - created < SESSION_SECONDS


def end_session(token: str | None) -> None:
    if not token:
        return
    with _lock:
        cfg = _load()
        cfg.get("sessions", {}).pop(_token_key(token), None)
        _save(cfg)


def logout_everywhere() -> None:
    with _lock:
        cfg = _load()
        cfg["sessions"] = {}
        _save(cfg)


def session_cookie(token: str) -> str:
    return (f"{COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_SECONDS}; "
            "HttpOnly; Secure; SameSite=Lax")


def clear_cookie() -> str:
    return f"{COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax"


def token_from_cookie_header(header: str | None) -> str | None:
    for part in (header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE_NAME and value:
            return value
    return None


# --------------------------------------------------------------------------
# Tailscale
# --------------------------------------------------------------------------

_CLI_CANDIDATES = (
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",   # Mac App Store / standalone app
    "/opt/homebrew/bin/tailscale",
    "/usr/local/bin/tailscale",
)


def tailscale_cli() -> str | None:
    override = os.environ.get("DUBSTITUTE_TAILSCALE")
    if override:
        return override
    found = shutil.which("tailscale")
    if found:
        return found
    for c in _CLI_CANDIDATES:
        if os.path.exists(c):
            return c
    return None


def _run(args: list[str], timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def tailscale_status(remote_port: int | None) -> dict:
    """What the setup panel shows: is Tailscale there, signed in, serving us?"""
    cli = tailscale_cli()
    info = {"installed": bool(cli), "running": False, "dns_name": None, "url": None,
            "backend_state": "NotRunning" if cli else "NotInstalled",
            "hint": state_hint("NotRunning" if cli else "NotInstalled"),
            "serving": False, "busy": _serve_state["busy"], "message": _serve_state["message"],
            "approve_url": _serve_state["approve_url"], "error": _serve_state["error"]}
    if not cli:
        return info
    try:
        r = _run([cli, "status", "--json"], timeout=8)
        st = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return info
    info["backend_state"] = st.get("BackendState") or ""
    info["running"] = st.get("BackendState") == "Running"
    info["hint"] = state_hint(info["backend_state"])
    dns = ((st.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if dns:
        info["dns_name"] = dns
        info["url"] = f"https://{dns}/"
    if info["running"] and remote_port:
        try:
            r = _run([cli, "serve", "status", "--json"], timeout=8)
            info["serving"] = bool(re.search(rf"127\.0\.0\.1:{remote_port}\b|localhost:{remote_port}\b", r.stdout or ""))
        except (OSError, subprocess.SubprocessError):
            pass
    return info


# --------------------------------------------------------------------------
# Opening the Tailscale app when Dubstitute starts
# --------------------------------------------------------------------------

_APP_CANDIDATES = (
    "/Applications/Tailscale.app",
    str(Path.home() / "Applications" / "Tailscale.app"),
)

# What happened when Dubstitute opened Tailscale at startup (shown in the
# app's "Use on iPhone & other devices" panel and printed in Terminal).
launch_state = {"done": False, "state": "", "message": ""}


def tailscale_app() -> str | None:
    """The Tailscale Mac app (Mac App Store or standalone download), if any.
    DUBSTITUTE_TAILSCALE_APP overrides (also used by the tests)."""
    override = os.environ.get("DUBSTITUTE_TAILSCALE_APP")
    if override:
        return override
    for c in _APP_CANDIDATES:
        if os.path.isdir(c):
            return c
    return None


def state_hint(state: str) -> str:
    """Plain-English 'what to do' for each Tailscale state."""
    return {
        "Running": "",
        "NotInstalled": "Tailscale isn't installed on this Mac. Run \"1. Install and Run\" again "
                        "(it installs Tailscale), or get it from tailscale.com/download/mac.",
        "NotRunning": "Tailscale isn't running. Open the Tailscale app (Applications folder); "
                      "its icon appears in the menu bar at the top right of the screen.",
        "NeedsLogin": "Tailscale is open but not signed in. Click the Tailscale icon in the menu bar "
                      "(top right of the screen) and choose Log in, using the same account as your iPhone.",
        "NeedsMachineAuth": "Tailscale is waiting for this Mac to be approved. Open "
                            "login.tailscale.com/admin/machines and approve this Mac.",
        "Stopped": "Tailscale is signed in but switched off. Click the Tailscale icon in the menu bar "
                   "(top right of the screen) and turn it on (Connect).",
        "Starting": "Tailscale is still connecting. If it doesn't finish within a minute, click its "
                    "menu bar icon to check.",
        "NoState": "Tailscale is still starting up. If it doesn't connect within a minute, click its "
                   "menu bar icon (top right of the screen).",
    }.get(state, "Tailscale isn't connected. Click its menu bar icon (top right of the screen) to check.")


def open_tailscale_app() -> bool:
    """Open the Tailscale app in the background (no window pops to the
    front; if it's already running this does nothing). Returns False when
    there's no app to open (e.g. not installed, or not a Mac)."""
    if os.environ.get("DUBSTITUTE_OPEN_TAILSCALE", "1") == "0":
        return False
    app = tailscale_app()
    opener = os.environ.get("DUBSTITUTE_OPEN_CMD") or shutil.which("open")
    if not app or not opener:
        return False
    try:
        _run([opener, "-g", app], timeout=20)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def launch_tailscale(wait: float = 25.0, poll: float = 1.0) -> dict:
    """Open Tailscale and wait (up to `wait` seconds) for it to connect.
    Returns {"state", "message", "opened", "url"}; never raises."""
    opened = open_tailscale_app()
    installed = bool(tailscale_cli()) or bool(tailscale_app())
    state = "NotInstalled" if not installed else "NotRunning"
    url = None
    if installed:
        started = time.time()
        deadline = started + max(0.0, wait)
        while True:
            st = tailscale_status(None)
            state = st.get("backend_state") or "NotRunning"
            url = st.get("url")
            if state == "Running" or time.time() >= deadline:
                break
            # Signed out / switched off won't fix themselves: stop waiting
            # once the app has clearly finished starting up.
            if state in ("NeedsLogin", "NeedsMachineAuth", "Stopped") and time.time() >= started + 5:
                break
            time.sleep(poll)
    if state == "Running":
        message = "Tailscale is connected" + (f" ({url.split('//')[1].rstrip('/')})." if url else ".")
    else:
        message = state_hint(state)
    launch_state.update(done=True, state=state, message=message)
    return {"state": state, "message": message, "opened": opened, "url": url}


_names_cache = {"at": 0.0, "names": set()}


def own_hostnames() -> set[str]:
    """This Mac's Tailscale names (e.g. my-mac.tail1234.ts.net and
    my-mac), for checking where a request came from. Cached for a minute."""
    if time.time() - _names_cache["at"] > 60:
        names = set()
        cli = tailscale_cli()
        if cli:
            try:
                st = json.loads(_run([cli, "status", "--json"], timeout=8).stdout or "{}")
                dns = ((st.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
                if dns:
                    names.update({dns, dns.split(".")[0]})
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        _names_cache.update(at=time.time(), names=names)
    return _names_cache["names"]


_URL_RE = re.compile(r"https://login\.tailscale\.com/\S+")


def start_serving(remote_port: int) -> None:
    """Point `tailscale serve` (HTTPS, port 443) at the password-protected
    door. Runs in the background: the first time, Tailscale asks you to
    approve HTTPS for your devices on a web page and waits until you do --
    that link is shown in the app."""
    cli = tailscale_cli()
    if not cli:
        _serve_state.update(error="Tailscale isn't installed on this Mac.", busy=False)
        return
    if _serve_state["busy"]:
        return
    _serve_state.update(busy=True, message="Connecting Tailscale...", approve_url=None, error=None)

    def work():
        try:
            proc = subprocess.Popen(
                [cli, "serve", "--bg", "--https=443", f"http://127.0.0.1:{remote_port}"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            out = []
            for line in proc.stdout:  # type: ignore[union-attr]
                out.append(line)
                m = _URL_RE.search(line)
                if m:
                    _serve_state.update(
                        approve_url=m.group(0).rstrip(".,)"),
                        message="One-time step: approve HTTPS for your devices in Tailscale (link below). "
                                "This finishes by itself once you do.")
            proc.wait(timeout=1800)
            if proc.returncode == 0:
                _serve_state.update(message="", approve_url=None, error=None)
            else:
                text = "".join(out).strip()
                _serve_state.update(error=text[-400:] or "tailscale serve failed.", approve_url=None)
        except Exception as e:  # noqa: BLE001
            _serve_state.update(error=str(e) or e.__class__.__name__)
        finally:
            _serve_state["busy"] = False

    threading.Thread(target=work, daemon=True).start()


def stop_serving() -> None:
    cli = tailscale_cli()
    if not cli:
        return
    try:
        _run([cli, "serve", "--https=443", "off"], timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass
    _serve_state.update(message="", approve_url=None, error=None)


# --------------------------------------------------------------------------
# login page (what another device sees before the password is entered)
# --------------------------------------------------------------------------

_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Dubstitute">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<meta name="theme-color" content="#000000">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/manifest.webmanifest">
<title>Dubstitute</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; min-height: 100vh; background: #000; color: #f2f2f4; display: flex;
         align-items: center; justify-content: center;
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         padding: env(safe-area-inset-top) 20px env(safe-area-inset-bottom) 20px; box-sizing: border-box; }
  form { width: min(360px, 100%); background: #121214; border: 1px solid #2a2a2e;
         border-radius: 14px; padding: 24px; box-sizing: border-box; }
  h1 { font-size: 20px; margin: 0 0 6px 0; }
  p { color: #9a9aa2; font-size: 14px; line-height: 1.5; margin: 0 0 18px 0; }
  input { width: 100%; box-sizing: border-box; font-size: 17px; padding: 12px; border-radius: 10px;
          border: 1px solid #3a3a40; background: #050506; color: #f2f2f4; margin-bottom: 14px; }
  button { width: 100%; font-size: 17px; font-weight: 600; padding: 13px; border: 0;
           border-radius: 10px; background: #3b6dff; color: #fff; }
  .err { color: #ff9a9a; min-height: 1.4em; font-size: 14px; margin: -4px 0 10px 0; }
</style></head><body>
__BODY__
</body></html>"""

_LOGIN_BODY = """<form id="f">
  <h1>Dubstitute</h1>
  <p>Enter the password you set on your Mac.</p>
  <input type="password" id="pw" autocomplete="current-password" placeholder="Password" autofocus>
  <div class="err" id="err"></div>
  <button type="submit">Open Dubstitute</button>
</form>
<script>
document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const err = document.getElementById('err');
  err.textContent = '';
  try {
    const r = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: document.getElementById('pw').value }) });
    const d = await r.json();
    if (d.ok) location.replace('/' + location.search);
    else err.textContent = d.error || 'Wrong password.';
  } catch (_) { err.textContent = "Couldn't reach your Mac. Is the app still running?"; }
});
</script>"""

_NO_PASSWORD_BODY = """<form><h1>Dubstitute</h1>
<p>Set a password first: on your Mac, open Dubstitute, click
<b>Use on iPhone &amp; other devices</b> at the top, and choose a password.
Then reload this page.</p></form>"""


def login_page() -> str:
    return _PAGE.replace("__BODY__", _LOGIN_BODY if has_password() else _NO_PASSWORD_BODY)


MANIFEST = json.dumps({
    "name": "Dubstitute", "short_name": "Dubstitute", "start_url": "/", "display": "standalone",
    "background_color": "#000000", "theme_color": "#000000",
    "icons": [{"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"}],
})
