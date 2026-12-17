"""
playlist.py -- turn a YouTube playlist (or channel) link into the list of
videos in it, quickly, without downloading anything.

Uses `yt-dlp --flat-playlist -J`, which only reads the playlist page: a
100-video playlist takes a few seconds. Each video is then dubbed one by
one by app.py's playlist queue, exactly like a single pasted link.
"""

from __future__ import annotations

import json
import re
import subprocess
from urllib.parse import parse_qs, urlparse

import redub

MAX_VIDEOS = 500          # a whole channel can be thousands of videos
EXPAND_TIMEOUT = 180      # seconds

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")
_CHANNEL_RE = re.compile(r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/?$")

# entries YouTube lists but won't play for us
_UNAVAILABLE_TITLES = {
    "[private video]": "Private video",
    "[deleted video]": "Deleted video",
    "[unavailable video]": "Unavailable",
}
_UNAVAILABLE_AVAILABILITY = {
    "private": "Private video",
    "needs_auth": "Needs a signed-in account",
    "subscriber_only": "Channel members only",
    "premium_only": "YouTube Premium only",
}


class PlaylistError(RuntimeError):
    pass


def classify(url: str) -> str:
    """'playlist' (a playlist or channel link), 'video_in_playlist' (a
    watch link that also carries &list=...), 'video', or 'other'."""
    try:
        u = urlparse(url.strip())
    except ValueError:
        return "other"
    host = (u.hostname or "").lower()
    if host not in _YT_HOSTS:
        return "other"
    q = parse_qs(u.query)
    has_list = bool(q.get("list"))
    if u.path.rstrip("/") == "/playlist" and has_list:
        return "playlist"
    if _CHANNEL_RE.match(u.path) or re.match(r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/(videos|streams|shorts)/?$", u.path):
        return "playlist"
    is_video = (host == "youtu.be" and len(u.path) > 1) or u.path in ("/watch",) or u.path.startswith(("/shorts/", "/live/"))
    if is_video and has_list:
        return "video_in_playlist"
    if is_video:
        return "video"
    return "other"


def playlist_url(url: str) -> str:
    """The link to hand to yt-dlp: for a watch link with &list=, the playlist
    itself; for a bare channel link, its Videos tab (otherwise yt-dlp lists
    the channel's tabs instead of its videos)."""
    u = urlparse(url.strip())
    q = parse_qs(u.query)
    if q.get("list") and u.path.rstrip("/") != "/playlist":
        return f"https://www.youtube.com/playlist?list={q['list'][0]}"
    if _CHANNEL_RE.match(u.path):
        return f"https://www.youtube.com{u.path.rstrip('/')}/videos"
    return url.strip()


def _note_for(entry: dict) -> str | None:
    title = (entry.get("title") or "").strip().lower()
    if title in _UNAVAILABLE_TITLES:
        return _UNAVAILABLE_TITLES[title]
    avail = entry.get("availability")
    if avail in _UNAVAILABLE_AVAILABILITY:
        return _UNAVAILABLE_AVAILABILITY[avail]
    live = entry.get("live_status")
    if live == "is_upcoming":
        return "Not out yet (upcoming premiere or stream)"
    if live == "is_live":
        return "Live right now -- try again once it has finished"
    return None


def parse(data: dict) -> dict:
    """yt-dlp's -J output -> {"title", "entries": [...], "truncated"}."""
    entries, seen = [], set()
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        if e.get("_type") == "playlist" or (e.get("ie_key") and e["ie_key"] != "Youtube"):
            continue  # a nested playlist or channel tab, not a video
        vid = str(e.get("id") or "")
        if not VIDEO_ID_RE.match(vid) or vid in seen:
            continue  # nested playlists/tabs, or the same video twice
        seen.add(vid)
        note = _note_for(e)
        dur = e.get("duration")
        entries.append({
            "id": vid,
            "title": (e.get("title") or vid).strip(),
            "duration": int(dur) if isinstance(dur, (int, float)) and dur > 0 else None,
            "channel": e.get("channel") or e.get("uploader") or None,
            "available": note is None,
            "note": note,
        })
    return {
        "title": (data.get("title") or "YouTube playlist").strip(),
        "entries": entries,
        "truncated": len(entries) >= MAX_VIDEOS,
    }


def expand(url: str, runner=subprocess.run) -> dict:
    """List the videos in a playlist/channel link (no downloads)."""
    if classify(url) not in ("playlist", "video_in_playlist"):
        raise PlaylistError("That isn't a YouTube playlist or channel link.")
    target = playlist_url(url)
    try:
        proc = runner(
            ["yt-dlp", "--flat-playlist", "-J", "--ignore-errors", "--no-warnings",
             "--playlist-end", str(MAX_VIDEOS), target],
            capture_output=True, text=True, timeout=EXPAND_TIMEOUT,
        )
    except FileNotFoundError as e:
        raise PlaylistError("yt-dlp isn't installed -- run \"1. Install and Run.command\" again.") from e
    except subprocess.TimeoutExpired as e:
        raise PlaylistError("YouTube took too long to list that playlist. Try again in a minute.") from e
    data = None
    if proc.stdout.strip():
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            data = None
    if not isinstance(data, dict):
        message, raw = redub.explain_ytdlp_error(proc.stderr or "")
        message = message.replace("that video", "that playlist").replace("That video", "That playlist")
        if "playlist does not exist" in (raw or "").lower():
            message = ("That playlist doesn't exist or is private. Playlists set to Private "
                       "can't be read here -- set it to Unlisted or Public in YouTube.")
        raise PlaylistError(message)
    result = parse(data)
    if not result["entries"]:
        raise PlaylistError("That playlist looks empty (or every video in it is private).")
    return result
