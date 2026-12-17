"""
notify.py -- phone notifications from Dubstitute, through the free ntfy app.

What you get on your iPhone (each can be switched off in the app):
  * "Your PDFs are ready"  -- when everything you queued has finished reading.
  * Mac status             -- the app was closed / the Mac is shutting down or
                              restarting, the Mac woke up / came back online,
                              and "your Mac went quiet" if it suddenly stops
                              (sleep with the lid closed, power cut, crash,
                              Wi-Fi gone).

How the "went quiet" alert works when the Mac can't send anything: every
10 minutes the app hands ntfy a message scheduled ~25 minutes in the future
and replaces the previous one (same id). While the Mac is fine, the alert
keeps getting pushed back and never arrives. If the Mac stops, the last one
is delivered on schedule. (This is ntfy's documented "heartbeat" pattern.)

Privacy & security:
  * Notifications go through ntfy's server (ntfy.sh by default) to Apple's
    push service. They are NOT end-to-end encrypted, so by default they say
    nothing personal: no PDF names ("2 readings are ready"), no addresses.
    You can turn PDF names on if you like.
  * Your topic name works like a password: anyone who knows it could read or
    send these notifications. It's 26 random characters, generated here,
    and stored only in notify.json (readable by your Mac account only).
    "New topic" makes a fresh one any time.
  * Optional: your own ntfy server, or an ntfy access token (saved here,
    never shown back in the app).
  * Nothing here opens a door into your Mac: it only sends outgoing
    messages. Remote access stays exactly as it was (Tailscale + password).

Standard library only.
"""

from __future__ import annotations

import json
import os
import secrets
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "notify.json"
DEFAULT_SERVER = "https://ntfy.sh"
HEARTBEAT_ID = "dubstitute-mac-heartbeat"
HEARTBEAT_EVERY = 10 * 60     # seconds between check-ins (~150 messages/day; ntfy.sh free allows 250)
HEARTBEAT_ALERT_AFTER = "25m" # alert arrives this long after the last check-in
ALERT_AFTER_SECONDS = 25 * 60
SLEEP_GAP = 120               # a pause this long in our own clock means the Mac slept

_LOCK = threading.Lock()
_STATE = {"thread": None, "stop": threading.Event(), "last_error": None, "last_sent": None}


# ---------------------------------------------------------------- config ---

def _new_topic() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "dubstitute-" + "".join(secrets.choice(alphabet) for _ in range(26))


def _defaults() -> dict:
    return {
        "enabled": False,
        "server": DEFAULT_SERVER,
        "topic": _new_topic(),
        "token": "",
        "on_finished": True,     # "your PDFs are ready"
        "on_mac_status": True,   # closed / woke up / went quiet
        "include_names": False,  # PDF names in the message text
    }


def load() -> dict:
    cfg = _defaults()
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return cfg


def _save(cfg: dict) -> None:
    tmp = CONFIG_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    os.replace(tmp, CONFIG_FILE)
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass


def _clean_server(url: str) -> str:
    url = (url or "").strip().rstrip("/") or DEFAULT_SERVER
    p = urllib.parse.urlparse(url)
    if p.scheme != "https" or not p.hostname or p.path not in ("", "/") or p.query or p.username:
        raise ValueError("The ntfy server must be a plain https:// address, like https://ntfy.sh")
    return f"https://{p.netloc}"


def public_config() -> dict:
    """What the app's settings screen may see (never the access token)."""
    cfg = load()
    if not CONFIG_FILE.exists():
        _save(cfg)   # fix the random topic now, so it doesn't change between visits
    return {
        "enabled": bool(cfg["enabled"]), "server": cfg["server"], "topic": cfg["topic"],
        "token_set": bool(cfg.get("token")), "on_finished": bool(cfg["on_finished"]),
        "on_mac_status": bool(cfg["on_mac_status"]), "include_names": bool(cfg["include_names"]),
        "subscribe_url": f"{cfg['server']}/{cfg['topic']}",
        "last_error": _STATE["last_error"], "last_sent": _STATE["last_sent"],
    }


def update(changes: dict) -> dict:
    with _LOCK:
        cfg = load()
        for key in ("enabled", "on_finished", "on_mac_status", "include_names"):
            if key in changes:
                cfg[key] = bool(changes[key])
        if "server" in changes:
            cfg["server"] = _clean_server(str(changes["server"]))
        if "token" in changes:
            tok = str(changes["token"] or "").strip()
            if tok and not all(c.isalnum() or c in "_-." for c in tok):
                raise ValueError("That doesn't look like an ntfy access token (tk_...).")
            cfg["token"] = tok
        if changes.get("new_topic"):
            _cancel_heartbeat(cfg)   # the old topic shouldn't fire a stale alert
            cfg["topic"] = _new_topic()
        _save(cfg)
    if cfg["enabled"] and cfg["on_mac_status"]:
        start_monitor()
        threading.Thread(target=heartbeat_now, daemon=True).start()
    else:
        _cancel_heartbeat(cfg)
    return public_config()


# ------------------------------------------------------------------ send ---

def _request(cfg: dict, path: str, method: str = "POST", body: bytes = b"",
             headers: dict | None = None, timeout: float = 8) -> bool:
    url = f"{cfg['server']}/{cfg['topic']}{path}"
    req = urllib.request.Request(url, data=body if method != "GET" else None, method=method)
    for k, v in (headers or {}).items():
        # HTTP headers must be latin-1: keep them plain ASCII
        req.add_header(k, v.encode("ascii", "replace").decode("ascii"))
    if cfg.get("token"):
        req.add_header("Authorization", f"Bearer {cfg['token']}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ok = 200 <= r.status < 300
    except urllib.error.HTTPError as e:
        _STATE["last_error"] = f"ntfy answered {e.code} ({e.reason})"
        return False
    except Exception as e:  # noqa: BLE001 -- offline, DNS, timeout... never break the app
        _STATE["last_error"] = f"couldn't reach {cfg['server']} ({e.__class__.__name__})"
        return False
    if ok:
        _STATE["last_error"] = None
        _STATE["last_sent"] = time.time()
    return ok


def send(title: str, message: str, kind: str = "finished", priority: str = "default",
         tags: str = "", force: bool = False, timeout: float = 8) -> bool:
    """Send one notification now. kind: 'finished' or 'mac_status' (each has
    its own on/off switch); force=True ignores the switches (test button)."""
    cfg = load()
    if not force:
        if not cfg["enabled"]:
            return False
        if kind == "finished" and not cfg["on_finished"]:
            return False
        if kind == "mac_status" and not cfg["on_mac_status"]:
            return False
    headers = {"Title": title, "Priority": priority}
    if tags:
        headers["Tags"] = tags
    return _request(cfg, "", body=message.encode("utf-8"), headers=headers, timeout=timeout)


def send_async(*args, **kwargs) -> None:
    threading.Thread(target=send, args=args, kwargs=kwargs, daemon=True).start()


def names_or_count(names: list[str], noun: str = "reading") -> str:
    """'Module 37.pdf and Module 38.pdf' -- or '2 readings' when names are off."""
    if not names:
        return f"0 {noun}s"
    if load()["include_names"]:
        shown = [Path(n).stem for n in names[:4]]
        more = f" and {len(names) - 4} more" if len(names) > 4 else ""
        return ", ".join(shown) + more
    return f"{len(names)} {noun}{'' if len(names) == 1 else 's'}"


# ------------------------------------------------- Mac status (heartbeat) ---

def _mac_alerts_on(cfg: dict) -> bool:
    return bool(cfg["enabled"] and cfg["on_mac_status"])


def heartbeat_now() -> bool:
    """(Re)schedule the "your Mac went quiet" alert ~25 min from now,
    replacing the previous one."""
    cfg = load()
    if not _mac_alerts_on(cfg):
        return False
    return _request(cfg, f"/{HEARTBEAT_ID}", body=(
        "Dubstitute on your Mac hasn't checked in for about 25 minutes. The Mac may be "
        "asleep (lid closed?), shut down, out of power or off Wi-Fi. Anything still in the "
        "PDF queue continues when the app runs again.").encode("utf-8"),
        headers={"Title": "Your Mac went quiet", "In": HEARTBEAT_ALERT_AFTER,
                 "Priority": "high", "Tags": "warning"})


def _cancel_heartbeat(cfg: dict | None = None, timeout: float = 5) -> None:
    cfg = cfg or load()
    _request(cfg, f"/{HEARTBEAT_ID}", method="DELETE", timeout=timeout)


def _monitor_loop(stop: threading.Event) -> None:
    last_beat = 0.0   # last attempt
    last_ok = 0.0     # last check-in ntfy accepted
    last_wall = time.time()
    while not stop.wait(30):
        now = time.time()
        gap = now - last_wall
        last_wall = now
        cfg = load()
        if not _mac_alerts_on(cfg):
            continue
        # Woke from sleep: only worth a message if the "went quiet" alert
        # already reached the phone (otherwise nothing looked wrong).
        if gap > SLEEP_GAP and last_ok and now > last_ok + ALERT_AFTER_SECONDS:
            mins = round(gap / 60)
            send("Your Mac is awake again",
                 f"Dubstitute is back online after the Mac slept for about {mins} minute"
                 f"{'' if mins == 1 else 's'}.", kind="mac_status", tags="sunrise")
        if gap > SLEEP_GAP:
            last_beat = 0.0
        if now - last_beat >= HEARTBEAT_EVERY:
            if heartbeat_now():
                last_beat = last_ok = now
            else:
                last_beat = now - HEARTBEAT_EVERY + 60   # offline: try again in a minute


def start_monitor() -> None:
    with _LOCK:
        t = _STATE["thread"]
        if t is not None and t.is_alive():
            return
        stop = threading.Event()
        _STATE["stop"] = stop
        t = threading.Thread(target=_monitor_loop, args=(stop,), daemon=True)
        _STATE["thread"] = t
        t.start()


def app_started(queued: int, quiet: bool = False, videos: int = 0) -> None:
    """Call at startup: says the Mac/app is back and starts the check-ins.
    quiet=True (a newer copy just took over): check-ins only, no message."""
    cfg = load()
    if not cfg["enabled"]:
        return
    start_monitor()

    def work():
        heartbeat_now()
        if quiet:
            return
        extra = (f" Picking the PDF queue back up ({queued} still to read)." if queued else "")
        if videos:
            extra += f" Carrying on with the playlist ({videos} video{'' if videos == 1 else 's'} still to dub)."
        send("Dubstitute is running", "Your Mac is on and the app started." + extra,
             kind="mac_status", tags="white_check_mark")
    threading.Thread(target=work, daemon=True).start()


def app_stopping(reason: str, queued: int, videos: int = 0) -> None:
    """Call while quitting (quickly -- the Mac may be shutting down): cancels
    the pending "went quiet" alert and says why the app stopped instead."""
    cfg = load()
    if not cfg["enabled"]:
        return
    _STATE["stop"].set()
    if not cfg["on_mac_status"]:
        return
    _cancel_heartbeat(cfg, timeout=3)
    extra = (f" {queued} PDF{'' if queued == 1 else 's'} still in the queue -- reading continues "
             "when the app starts again." if queued else "")
    if videos:
        extra += (f" {videos} playlist video{'' if videos == 1 else 's'} still to dub -- dubbing "
                  "continues when the app starts again.")
    send("Dubstitute stopped", reason + extra, kind="mac_status", priority="high",
         tags="stop_sign", timeout=3)
