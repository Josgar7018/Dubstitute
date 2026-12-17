# Dubstitute

TLDR / BLUF:

1. Takes YouTube videos, scrapes the audio and replaces it with a cloned voice of your choice.
(DeepFake a video's voices)

2. Takes PDF's and reads them outloud at any speed you want. You can also download the audio. 
(Good for long reading assignments). 

*Current version: see the `VERSION` file (currently 2.6.1).*

Takes a YouTube video's captions and its audio, and generates a new audio
track spoken by a TTS voice you choose (e.g. a clear American voice),
time-fit to the original captions, then merges it back onto the video.
Built for personal accessibility use: understanding IT tutorials whose
narration is hard to follow, not for redistribution.

### What's new in 2.7.0

- **Dub a whole YouTube playlist.** Paste a playlist link (or a channel
  link) into "Dub a video" and press Start. Dubstitute lists every video in
  it with a checkbox, so you tick just the ones you want (Select all /
  Select none, plus each video's length and the total). Press **Dub N
  videos** and the Mac dubs them one after another with the voice and
  settings you picked. Review is skipped, since nobody is there to look.
- **Watch the list fill in.** Each video shows its own progress bar and
  step, and the whole playlist has an overall bar ("3 of 12 dubbed").
  **Watch** opens any finished video, or the one being dubbed right now.
  **Remove** takes a video off the list, **Stop** halts the one in
  progress, **Try again** re-runs a failed one, and **Clear finished**
  tidies up the list.
- **Private, deleted or not-yet-released videos are skipped** with the
  reason shown, and a video that fails to download doesn't stop the rest.
- **Keeps going on its own.** The playlist is dubbed by the Mac, so you can
  close the page or lock your phone. If the app or the Mac restarts, it
  picks up where it left off (a half-done video starts again, reusing what
  it already downloaded). Finished videos stay in the list. If phone alerts
  are on, you get one notification when the whole batch is done.
- **Takes turns.** If a video you started yourself, or a PDF reading, is
  already running, the playlist waits for it to finish instead of slowing
  both down.
- A watch link that's only *part* of a playlist (`...watch?v=...&list=...`)
  still dubs just that video when you press Start. The "Pick videos from
  this playlist" button under the link box lets you dub more of them.
- **Download video button.** Every finished dub has a big **Download
  video** button under the player, and each finished playlist video has its
  own **Download** button, so you can watch offline. The file is named
  after the video, for example "Lecture 1 - Memory (dubbed).mp4". On iPhone it
  goes to Files > Downloads (Share > Save Video puts it in Photos).

### What's new in 2.6.1

- **Clearer YouTube download errors.** When a video can't be downloaded,
  the error now says why in plain English (deleted or private video, wrong
  link, age-restricted, blocked in your country, members-only, YouTube's
  "not a bot" check, or an out-of-date downloader) instead of just "yt-dlp
  returned non-zero exit status 1". yt-dlp's own error line is shown in the
  log too.
- **The YouTube downloader stays current.** YouTube changes its site every
  few weeks and old copies of yt-dlp quietly stop working, so
  "1. Install and Run.command" now checks for a newer yt-dlp every time it
  starts (a quick, small download when there is one).
- **deno is installed alongside it.** yt-dlp now needs a JavaScript runtime
  to unlock all of YouTube's video formats; setup installs deno with
  Homebrew (optional: if that fails, downloads still mostly work).

### What's new in 2.6.0

- **Tailscale is installed for you.** "1. Install and Run" now checks for
  Tailscale (the free app that lets your iPhone & other devices use
  Dubstitute). Already installed (App Store, download or Homebrew)? It's
  skipped, nothing is downloaded again. Missing? It's installed with
  Homebrew, or with Tailscale's own official installer if Homebrew can't.
  macOS asks for your Mac password once while it installs (that's normal).
  If it can't be installed, setup still finishes and the app works on the
  Mac; run "1. Install and Run" again later to retry.
- **Tailscale opens with Dubstitute.** Every time the app starts (double-
  click, or by itself when you log in), it opens Tailscale quietly in the
  menu bar, waits for it to connect, then reconnects your iPhone link.
- **Clear messages when Tailscale isn't ready.** If Tailscale isn't signed
  in, is switched off, or isn't installed, the Terminal window says exactly
  what to click, a red banner at the top of the app says the same with an
  **Open Tailscale** button, and (if Phone alerts are on) your phone gets
  an alert. As soon as you sign in or switch it on, the app connects your
  devices by itself, no restart needed.
- Options: `DUBSTITUTE_SKIP_TAILSCALE=1` skips the install,
  `DUBSTITUTE_OPEN_TAILSCALE=0` stops the app opening Tailscale.

### What's new in 2.5.0

- **Change the listening speed any time, on the Mac or the iPhone.** PDF
  readings are now made at normal speed and sped up (or slowed down) while
  you listen, with the voice's pitch kept natural. Use the **−** / **+**
  buttons or the speed menu (0.5x to 3x). The speed is saved on your Mac,
  so the iPhone and the Mac share it. A too-fast choice can't ruin a
  reading any more.
- **Download at any speed.** Try speeds while you listen, then download at
  the one you like (**Download at** follows your listening speed, or pick
  another). The app makes a copy at that speed, with the chapters moved to
  match. The reading itself stays at normal speed, so you can download
  another speed later. Readings made before 2.5 (with the speed saved into
  the file) still work: their speed is taken into account.
- **Presets.** Set the voice, listening speed and clutter setting you like,
  tap **☆ Save these settings**, and name it (e.g. "Homework"). Next time,
  one tap on the preset sets everything, then choose your PDFs. Presets
  are saved on your Mac, so they show up on your iPhone too.
- **The PDF queue now runs on the Mac by itself.** Add PDFs from your
  iPhone (say, when you get homework at school), close Safari or lock your
  phone, and your Mac keeps reading them one after another. Open the app
  again on any device to see where it is.
- **The queue survives restarts.** If the app is closed or the Mac restarts,
  the queue carries on the next time the app starts. A reading that was cut
  off continues from the passage where it stopped, not from the beginning.
- **Phone alerts** (🔔 **Phone alerts** button at the top): a notification
  on your iPhone when everything you queued is ready, and Mac status
  alerts: the app was closed or the Mac is shutting down or restarting, the
  Mac "went quiet" (asleep with the lid closed, power cut, no Wi-Fi), and
  when it's back. Uses the free **ntfy** app; see "Phone alerts" below.
- **Start Dubstitute by itself when you log in** (in the same window, on the
  Mac): it runs in the background, keeps the Mac awake while it's plugged
  in, restarts itself if it crashes, and picks the queue back up. If you
  also double-click "1. Install and Run.command", the new copy takes over
  from the background one (so updates apply), and nothing is lost.
- Security: the Mac's own page now also refuses changes sent by other
  websites open in your browser (the iPhone door already did). Remote
  access works exactly as before (Tailscale + password).

### What's new in 2.4.0

- **Use Dubstitute from your iPhone, iPad or any other computer, from
  anywhere.** Your Mac still does all the work; other devices open the app
  in their browser through Tailscale (free), with a password. Set it up
  with the **Use on iPhone & other devices** button at the top of the app;
  step-by-step instructions are in "Using it on your iPhone & other
  devices" below.
- **Works properly on phones.** The page now fits iPhone and iPad screens
  (no zooming or sideways scrolling), text fields don't zoom in when tapped,
  and the boxes say "Tap to choose" on touch screens. Tapping opens the
  normal iPhone picker: videos from **Photos** or **Files/iCloud Drive** (or
  record one), PDFs from **Files**, **iCloud Drive**, **Downloads** or other
  apps, captions (.vtt/.srt) from **Files** (they used to show up greyed
  out on iPhone).
- **Sound on iPhone.** The live preview plays even when the ring switch is
  on silent, listen-while-reading keeps going to the next passage when the
  screen locks, and the finished PDF audio shows its name with 15-second
  skip buttons on the lock screen.
- **Add to Home Screen.** It gets its own icon and opens full screen like an
  app.
- **The launcher keeps your Mac awake while the app is running** (so your
  phone can reach it), and lets it sleep normally once you close the app.
- File names with accents or other special characters (for example
  "Módulo 37.pdf") now upload correctly from any device.

### What's new in 2.3.2

- **The cloned voice runs on whichever processor is fastest on your Mac.**
  The first time the voice model loads, the app reads one test sentence on
  the Apple GPU and one on the CPU, then remembers the faster one (saved in
  `cloned_voice/fastest_device.json`; delete that file to measure again, or
  set `DUBSTITUTE_XTTS_DEVICE=cpu` or `mps` to force one). Before, it always
  used the Apple GPU, which for this voice model can be several times slower.
- **Realistic time-left for PDFs.** The estimate now uses the pace between
  recent passages and ignores the first one, which includes loading the
  voice model and made early estimates hours too long.

### What's new in 2.3.1

- **Fixed setup after moving or renaming the Dubstitute folder.** Setup
  failed with "pip: command not found" because the virtual environment still
  pointed at the folder's old location. Setup now notices this and updates
  the environment for the new location (no re-downloading), and always uses
  the folder's own pip and Python.

### What's new in 2.3.0

- **Saved, named voices.** Once your cloned voice sounds right, type a name
  (yours, or a friend's) and press **Save voice**. Saved voices live in the
  `piper_voices` folder next to the other voices
  (`<name>_cloned.wav` plus a ready-made `<name>_cloned.pth`), show up in the
  Voice menu whenever "Your cloned voice" is picked, and are never rebuilt:
  each one is prepared once and then reused. **Start a new voice** clears the
  recordings and songs to make the next person's voice; saved ones stay.
- **Faster start with the cloned voice.** The voice model now starts loading
  in the background as soon as you pick "Your cloned voice", and a saved
  voice's fingerprint is reused instead of being recomputed for every
  sentence.
- **Songs process much faster.** For long videos only four 45-second
  stretches spread through the video go through the music remover (only
  about a minute of clean singing is kept anyway), instead of the whole
  video. Songs still being processed when you close the app pick up again
  the next time you open it.
- **Time left everywhere.** Each song shows its progress bar, percentage and
  time left. Each PDF shows time left while reading, and PDFs waiting in line
  show when they'll start and how long they'll take, plus when the whole batch
  will be done. Estimates learn from your own computer's speed.
- **"Still working" animations.** Progress bars shimmer, active items pulse,
  and steps without a percentage show a moving bar, so it's clear the app
  isn't stuck.
- **"1. Install and Run.command"** is the new name of the launcher so it's the
  first file in the Dubstitute folder, and the app no longer leaves a
  `__pycache__` folder behind.

### What's new in 2.2.0

- **Build your cloned voice from videos where you sing.** In Voice &
  transcription settings, choose "Your cloned voice" and use **Build your
  voice from videos where you sing**: add video or audio files (several at
  once) or paste a YouTube link. For each one the app removes the music with
  Demucs, keeps only your vocals, cuts out the silent gaps and evens out the
  level. You can listen to the isolated vocals from each video, remove any
  you don't like, and hear the final clip your cloned voice is built from.
  Songs work on their own or together with the spoken passages you record;
  with both, speech gets about two thirds of the 30 seconds the voice model
  listens to, since it's what a speaking voice learns most from. Then pick
  "Your cloned voice" to dub videos or read PDFs in your voice. Needs the
  optional demucs package (installed by "1. Install and Run.command").

### What's new in 2.1.0

- **Change speed while listening during reading.** The listen-while-reading
  player now has its own Speed menu (0.75x to 3x). The voice keeps its natural
  pitch, and the speed you pick carries over to the finished audio player.
- **The PDF player always stays on screen.** When you scroll so the player
  (title, play bar, 15s skips, Speed, Jump to section) would go out of view, it
  docks to the bottom of the window. Scroll back and it returns to its place.
  The live player during reading does the same.

### What's new in 2.0.0

- **New: your PDF readings are saved.** Finished readings now stay in the
  PDF list after you refresh the page or restart the app, and each one
  remembers where you stopped listening ("Ready ✓ · 24% heard"). Click it
  and it picks up from that spot. The ✕ button removes a reading and its
  audio. Readings are kept in `web_jobs/` (one folder each) and listed in
  `web_jobs/pdf_library.json`; the listening position is remembered by
  your browser.
- **New: skip textbook clutter** (on by default, in the box at the top of
  the PDF tab, and per PDF in "Edit text / pages"). Leaves out labels
  like "Study Alert", "Learning Outcomes", "To Questions", "LO 37-1",
  "Recap/Evaluate/Rethink", photo credits, "Source:" lines, figure/table
  captions, copyright footers, and the scattered fragments of tables and
  figure labels. Section headings are kept, read with a short pause, and
  ALL-CAPS headings are read normally instead of shouted/spelled.
- **New: chapters.** Every section heading becomes a chapter marker in the
  downloaded audio file, so Apple Podcasts/Books, VLC and most audiobook
  players let you skip between sections. There's also a **"For Apple
  Books (.m4b)"** download (same audio, opens as an audiobook), and a
  **Jump to section** menu in the player.

### What's new in 1.9.0

- **New: listen to a PDF while it's still being read.** As soon as the
  first passage is ready, a **Start listening** player appears at the top
  of the PDF's reading screen (progress underneath). Passages (a few
  sentences each, never word by word) play back to back with the same
  short pause as the finished file, the current passage's text is shown,
  and you can skip to the previous/next passage. If you catch up with the
  reading, it waits for a couple more passages and then continues by
  itself. When the reading finishes, the full player takes over at the
  same spot and keeps playing.

### What's new in 1.8.0

- **New: queue up several PDFs.** Drop (or pick) as many PDFs as you like
  on the "Read a PDF aloud" tab. Each one starts reading right away with
  the voice and speed shown at the top of the tab. They're read one after
  another in the background, with a list showing each one's progress
  ("Reading 30/112 · ~1m left", "Waiting (1 ahead)", "Ready ✓"). Click any
  of them to listen while the rest keep going, and when one finishes
  playing, the next finished one starts automatically.

### What's new in 1.7.0

- **New: watch while it dubs.** You no longer have to wait for the whole
  video to finish. As soon as the first lines are dubbed, a player shows
  up at the top of the progress screen (progress bar and log underneath)
  with a **Start watching** button. Each line plays as one complete
  sentence/line clip, timed exactly where it belongs, so it sounds the
  same as the finished dub, not word by word. The lighter part of the
  player's bar shows how far is dubbed so far. If playback catches up with
  the dubbing (likely with the slower cloned voice), it pauses cleanly
  between lines and waits until about 20 more seconds are ready before
  carrying on, so you get one short wait instead of constant stutters.
  When the dub finishes, it switches to the final video at the same spot
  and keeps playing. If background audio was isolated, the preview plays
  that underneath too.
- **Reading speed for PDFs** (1x to 2x, saved into the audio file), and
  browser "print to PDF" headers/footers are skipped when reading.

### What's new in 1.6.0

- **New: read a PDF aloud.** A **"Read a PDF aloud"** tab at the top of
  the page: drop in a PDF and it's narrated in whichever voice you've
  picked in Voice & transcription settings — Piper, OpenAI, ElevenLabs, or
  **your own cloned voice**. See "Reading a PDF aloud" below.

### What's new in 1.5.0

- **Fixed: long videos with hundreds of caption segments could crash
  during audio assembly** (`ffmpeg ... returned non-zero exit status 232`,
  with no further explanation). The audio-assembly step opens one input
  file per caption segment in a single ffmpeg command; a ~15-minute video
  with, say, 380+ segments needs 380+ of those open at once, which can
  exceed the operating system's default per-process file-descriptor limit
  (on macOS this is commonly just 256) — a real crash a user hit on a real
  long video. This now automatically raises that limit before assembly
  runs, comfortably covering however many segments the video has. As a
  second layer of safety, if assembling the audio over the isolated
  background track fails for any reason, it now falls back to plain
  audio replacement for that video instead of failing the whole job (the
  isolation step already did this; the assembly step didn't).
- **Improved: clearer errors from ffmpeg failures.** Previously, an ffmpeg
  failure during audio assembly or time-stretching surfaced only a bare
  "returned non-zero exit status N" with no explanation of what actually
  went wrong — which is why the crash above took extra back-and-forth to
  even see the real error. These now include ffmpeg's own error detail
  (e.g. "Too many open files"), matching how vocal-isolation failures were
  already reported.

### What's new in 1.4.0

- **Changed: background audio is preserved automatically now, no
  checkbox.** Every dub isolates the original video's instrumental/
  background track and overlays the new narration on top of it instead of
  replacing the audio outright — previously this needed checking a
  separate "Music video" box first, which was easy to forget (and looked
  identical to background audio just silently not coming through). It now
  just always happens when the optional `demucs` package is installed,
  and cleanly falls back to the old silence-behind-narration behavior —
  automatically, without failing the job — if demucs isn't installed or
  separation fails for a particular video. See "Background audio" below
  for what this actually sounds like and its caveats (still real —
  separation isn't perfect, and this is still a spoken narration dub, not
  a sung translation). The command-line tool keeps an opt-out,
  `--no-background-music`, for a video you already know has nothing worth
  preserving.

### What's new in 1.3.0

- **Fixed: "Music video" mode's background music could come out nearly
  silent.** Demucs' separated instrumental track can come back at wildly
  unpredictable loudness from one song to the next — in testing, one
  measured over 50dB quieter than the original mix. The background is now
  loudness-normalized to a consistent level before mixing, so it's
  reliably audible regardless of how quiet (or loud) Demucs happened to
  hand it back. The processing log now also prints the instrumental's
  measured raw volume, for visibility if this ever needs a second look.
- **New: paste full lyrics.** On the review screen, a **"Paste full
  lyrics"** panel lets you paste a whole song's (or video's) correct text
  in one go instead of fixing dozens of few-second segments one at a
  time — it splits the pasted text across the existing segment timestamps
  automatically, proportionally by each segment's duration. See "Fixing
  lyrics without editing every segment" below.
- **New: detect mixed languages.** A **"Detect mixed languages"** checkbox
  for videos that switch languages partway through (a mixed-language song,
  a clip with a foreign-language quote). Whisper only detects language
  once for the whole file, so a later stretch in a different language
  otherwise just decodes wrong instead of being recognized as different —
  this adds a pass that independently re-checks each segment and
  re-transcribes+flags any that turn out to be in a different language
  than the rest. See "Videos with more than one language" below.

### What's new in 1.2.0

- **New: translate to English.** A **"Translate to English"** checkbox in
  Voice & transcription settings — Whisper auto-detects whatever language
  is spoken in the video and writes the captions directly as English text,
  instead of a transcript in the original language. No need to say which
  language the source is in. See "Translating a foreign-language video"
  below.
- **New: skip review.** A general **"Skip review"** checkbox that sends
  every video straight to dubbing, even if some lines come back
  low-confidence — for when you'd rather just get the output and fix
  anything wrong afterward (see "Edit segments" right below) than stop and
  check each flagged line up front.
- **New: edit segments after the fact.** Every finished video's player now
  has an **"Edit segments & redub"** button, right next to "Redub another
  video" — it takes you back to the review screen with that job's captions
  pre-filled so you can fix a line and redub, even long after the job
  finished. This is the safety net for "Skip review" (or for anything you
  only notice once you're watching the final result).
- **New: "Music video" mode.** *(Note: as of 1.4.0 this runs automatically
  for every video — see "Background audio" below — there's no longer a
  separate checkbox for it.)* A **"Music video"** checkbox that, for
  videos with singing or music, removes the original vocals (via
  [Demucs](https://github.com/facebookresearch/demucs), a music
  source-separation model) and overlays the new dub on top of the
  isolated instrumental instead of replacing the audio outright. Read
  "Background audio" below before using this — it's a narrated
  spoken dub over the instrumental, not a sung translation, and it comes
  with real caveats around both separation quality and copyright.
- **Changed:** setup now also tries to install `demucs` (needed only for
  "Music video" mode) — same optional, best-effort install as the
  cloned-voice packages; skip it or let it fail and everything else still
  works.

### What's new in 1.1.0

- **Fixed:** overlapping/stuttering audio on videos whose captions had
  genuinely overlapping timestamps (common in auto-generated YouTube
  captions) — those segments are now trimmed so clips no longer play on
  top of each other.
- **Fixed:** dubbing with your cloned voice could hang forever the first
  time, with no visible message (a license prompt from the underlying
  model was waiting for terminal input that could never arrive). See
  "Using your own voice" below.
- **Fixed:** switching to redub a different video while one was still
  playing left the old one running silently in the background. Playback
  now pauses automatically whenever you navigate away or switch browser
  tabs.
- **Fixed:** recording your own voice could end on a dead-end blank screen
  after the last passage — it now finishes and builds the voice
  automatically.
- **New:** the progress screen shows an estimated time remaining and a
  segment counter (e.g. "40/144 segments · ~1m 45s remaining") during the
  slow speech-synthesis step.
- **New:** you can enter and save your OpenAI API key directly in the
  browser instead of using an environment variable — see "Using a more
  natural (paid) voice" below.
- **New:** queue up multiple videos and let them process one after
  another automatically — see "Queuing multiple videos" below.
- **New:** if nothing comes back low-confidence, transcription review is
  skipped automatically and dubbing starts right away.
- **New:** practical recording tips shown on the voice-recording screen.
- **Changed:** visual refresh (true black theme).

**Personal use only, for the YouTube-URL flow.** Downloading someone else's
video and producing a modified copy of it is fine for your own viewing but
shouldn't be re-uploaded, shared, or redistributed — that crosses into
copyright/YouTube ToS territory regardless of how the tool is used. (The
"own video, no captions yet" flow below doesn't have this concern at all —
it's your file, nothing is downloaded from YouTube.)

**This applies even more strongly to a video whose audio includes music.**
Isolating the instrumental from someone else's song and dubbing a new
vocal track over it (see "Background audio" below — this happens
automatically now, not just in a special mode) produces something much
more clearly a derivative work than dubbing spoken narration over a plain
tutorial — this is for your own listening/understanding of a
foreign-language song, not for creating something you'd share, post, or
pass off as a cover/remix. The underlying music's copyright still belongs
to its original owner regardless of what's been added or removed from the
track.

## Why this can't just run in a hosted sandbox

This was built and unit-tested in an isolated cloud sandbox with no route
to YouTube and no ability to install new packages — that's why the caption
parser and the audio-timing/assembly logic were verified with synthetic
test data instead of a live video. Everything below runs on your own
machine, where normal internet access and `pip`/`brew` work as usual.

## 1. First time: unzip, then double-click "1. Install and Run.command"

That's it — no Terminal typing required. Double-clicking it:

1. Installs `ffmpeg` via Homebrew if it's not already there (retries a
   couple of times on its own if a step hiccups from a flaky connection).
2. Installs `python@3.11` via Homebrew if you don't already have a Python
   3.11+ available (needed for the optional cloned-voice feature below —
   see "Using your own voice"). If you already ran an earlier version of
   Dubstitute and have an older virtual environment lying around, this step
   detects that and rebuilds it on 3.11 automatically — you'll see a note
   about it, and it re-installs everything into the new environment once.
   Nothing you've done before (jobs, settings) is lost by this.
3. Creates a Python virtual environment in `./venv` (so the tools land
   somewhere your terminal can actually find them, and nothing touches
   your system Python), then installs `yt-dlp`, `piper-tts`, and
   `faster-whisper` into it.
4. Also tries to install `torch`, `torchaudio`, `coqui-tts` (the
   cloned-voice engine), and `demucs` (which powers automatic
   background-audio preservation during dubbing — see "Background audio"
   below).
   These are a large download (roughly 2-3GB combined) and are
   **optional**: if any of these steps fail or time out — slow connection,
   low disk space, whatever — setup prints a warning and moves on.
   Everything else in the app works fine without them; you'd just see a
   note that the cloned-voice option and/or background-audio preservation
   aren't available yet, with a way to retry later by re-running setup.
   Demucs also downloads its own model weights (~80MB) the first time it
   actually runs, cached afterward.
5. Runs each core tool to confirm it actually works — not just that the
   install command exited successfully.
6. Once everything checks out, **launches the app automatically** and
   opens it in your browser, so you can go straight to dropping in a
   video.

It needs [Homebrew](https://brew.sh) itself already installed; if you
don't have it, the window will tell you and point you to the install page.

**"Cannot be opened because it is from an unidentified developer"?**
That's macOS Gatekeeper on a first-run double-click. Right-click
(Control-click) "1. Install and Run.command" instead, choose **Open**, then
confirm **Open** again in the dialog. You only need to do that once.

The first run takes a few minutes (mostly downloading faster-whisper).
After that, double-clicking it again is fast — it skips whatever's
already installed and just launches the app.

The setup script also pre-downloads Piper's default voice
(`en_US-bryce-medium`) so the very first video you dub doesn't stall on a
hidden download. The app's voice dropdown offers a handful of other
American English Piper voices too (Amy, Joe, Kristin, and Lessac at both
medium and higher quality) — picking one of those downloads it
automatically the first time you use it (a one-time, cached download per
voice, same as
the default).

**Prefer Terminal, or not on macOS?** "1. Install and Run.command" is just a
thin wrapper around `setup.sh` (does steps 1–5 above) followed by
`python3 app.py`. Run those yourself instead:

```bash
cd dubstitute
chmod +x setup.sh
./setup.sh
source venv/bin/activate
python3 app.py
```

On Linux/Windows, `setup.sh` isn't going to work (it's Homebrew-specific),
but the same idea does: install `ffmpeg` via your package manager, then
`python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt && python3 app.py`.

## 2. Using it after the first time

Double-click "1. Install and Run.command" again — it checks everything's
still in place (fast, since it's already installed) and launches straight
into the app. Or, from Terminal:

```bash
source venv/bin/activate   # once per new Terminal window
python3 app.py
```

Either way, this opens a page in your browser (a plain local web app —
nothing leaves your machine). It's just:

- A big drop zone for your video — **or**, instead of dropping a file,
  paste a YouTube link directly into the box below it and the app downloads
  that video for you (needs `yt-dlp`, already set up by the installer).
  Typing a link clears any file you'd dropped, and vice versa — it's one or
  the other.
- A smaller, optional drop zone for captions — if you already downloaded
  captions for the video from YouTube (`.vtt` or `.srt`), drop that in and
  it skips straight to dubbing. Leave it empty and the app checks for
  captions automatically: when you pasted a YouTube link, it first checks
  whether that video already has captions on YouTube itself and uses those
  if so; otherwise (or for a dropped file) it transcribes the video's audio
  automatically instead.
- A collapsible **Voice & transcription settings** section if you want to
  pick a different TTS voice, or switch transcription to the OpenAI API —
  otherwise it just uses the free local Piper voice and local
  faster-whisper by default. The voice dropdown only ever lists voices that
  actually work with whichever backend (Piper/OpenAI) you've picked, so
  there's no way to type in something incompatible and have it fail
  partway through. (ElevenLabs is the one exception — voice IDs are
  specific to your own account, so that one's a text field pointing at
  your Voice Library.) There's also a **"Your cloned voice"** option — see
  "Using your own voice (cloned voice)" below for what that is and how to
  set it up. This panel stays available on the review and error screens
  too, not just the start screen — see "If something goes wrong" below.
  It also has three checkboxes: **"Translate to English"** (see
  "Translating a foreign-language video" below), **"Detect mixed
  languages"** (see "Videos with more than one language" below), and
  **"Skip review"** (send straight to dubbing even if some lines are
  low-confidence — you can still fix things afterward with "Edit segments
  & redub", see below). Below those, a note explains that background audio
  is preserved automatically for every video — see "Background audio"
  below.

If you didn't drop in captions, once transcription finishes you land on a
**review screen** — unless every single line came back confident (and, if
"Detect mixed languages" was on, nothing came back in an unexpected
language either), in which case there's nothing to check and it skips
straight to dubbing. Otherwise: every line next to a confidence bar (fills
bottom to top, red-to-green like a chess evaluation bar) so low-confidence
lines jump out at a glance, a ▶ button to hear that exact slice of audio,
and an editable text box to fix anything wrong (jargon and accents are the
usual culprits) before dubbing. A line flagged for a language mismatch
instead of low confidence shows a small note saying so, with the language
it was actually detected as. Click **Continue to dub** when you're happy
with it.

If any lines came back flagged, there's also a **"Review flagged
segments"** button that steps you through just those lines one at a time:
the matching bit of video loops automatically so you can listen to it as
many times as you need, with the text editable right there, a **Skip**
button to leave a line as-is and move to the next flagged one, and a
**Skip all** button to bail out of review entirely and dub everything as
transcribed. There's also a **"Paste full lyrics"** panel above the segment
list — see "Fixing lyrics without editing every segment" below for when
that's faster than fixing lines one at a time.

While it's working, a progress bar shows which step it's on out of the
whole process ("Step 3 of 5 — synthesizing speech...", etc.) along with a
scrolling log underneath if you want the detail. During the
speech-synthesis step specifically, it also shows a segment counter and
an estimated time remaining (e.g. "40/144 segments · ~1m 45s remaining"),
based on how long the segments done so far actually took.

When it's done you get a player with:

- **Not the right voice?** Right above the player, pick a different one in
  the settings panel and click "Redub with this voice" — it reuses the
  same timing/captions and only redoes the speech synthesis, so it's much
  faster than starting over. (Default voice is Bryce; default transcription
  model is `medium.en` — both changeable any time in that same panel.)
- **A line wrong, or want to double check something?** Click **"Edit
  segments & redub"** — it takes you back to the review screen with this
  job's captions pre-filled, editable the same way as during the normal
  review step, and redubs once you continue. Useful any time: after using
  "Skip review", or just because you noticed something off while watching
  the result.
- Skip-back/skip-forward buttons where you set the number of seconds
  yourself (defaults to 10s each way), plus a speed control.
- Keyboard shortcuts while the player has focus: space to play/pause,
  left/right arrows to skip by whatever you set the buttons to.
- Fullscreen via the video's own built-in controls (bottom-right, or
  double-click the video).
- A **Download** link for the final file.
- Playback pauses automatically the moment you navigate to a different
  screen in the app or switch away from the browser tab — nothing keeps
  playing silently in the background.

### If something goes wrong

If a step fails (a bad video/link, a TTS hiccup, whatever), you land on an
error screen with two options:

- **Retry** — reruns only the step that actually failed. Anything already
  done (the video downloaded/uploaded, captions found or transcribed and
  reviewed) is kept as-is, not redone. If the problem was something in the
  settings panel (e.g. an API key issue with a paid voice), change it there
  first, then hit Retry.
- **Start over instead** — a full reset, for when you need to swap in a
  different video/link entirely.

If a YouTube link fails with "YouTube says that video is unavailable",
open the link in your browser first. If it doesn't play there either, the
video was deleted or made private and no app can download it. If it does
play, close Dubstitute and reopen it with "1. Install and Run.command",
which updates the downloader, then hit Retry.

### Queuing multiple videos

You don't have to wait for one video to finish before starting the next.
Fill in the form again (a file or a YouTube link) and click **Start** (it
reads **Add to queue** once something's already running) any time — it
starts automatically as soon as whatever's currently processing finishes.
Videos process **one at a time, in order** — not in parallel — so your
Mac isn't running two transcriptions or two renders at once.

While something's processing, reviewing, or playing back, use the **"+
Add another video"** link that appears at the top of the page to get back
to the upload form without losing your place — whatever you were watching
keeps going in the background, and a **Watch** button reappears next to it
whenever you want to check back in.

A couple of things worth knowing about how the queue behaves:

- **A flagged review or a failure always needs you.** If a queued video
  needs review (some captions came back low-confidence) or hits an error,
  the app interrupts whatever you're looking at and shows you that screen
  — there's no way for it to resolve itself, so it doesn't get silently
  skipped or buried behind other videos.
- **A failed video blocks the rest of the queue** until you deal with it
  — either fix the problem and hit **Retry** on its error screen, or click
  **Skip** next to it in the queue list (visible on the upload screen) to
  give up on it and let the rest continue.
- The queue lives only in the browser tab you're using — it's not saved
  anywhere, so refreshing the page or closing the tab clears it (anything
  already fully dubbed stays saved to disk as usual, but you'd need to
  restart anything that was mid-queue).

### Using a more natural (paid) voice

Pick **OpenAI** or **ElevenLabs** in the voice dropdown. For OpenAI, the
easiest way is to enter your key right on the page: open **Voice &
transcription settings**, paste it into the **OpenAI API key** field, and
click **Save** — it's remembered between runs (stored in plain text in
this folder's `local_config.json`, sent only to OpenAI's API, same trust
level as everything else this single-user local app keeps on disk).
Typical cost is a fraction of a cent per minute of video for either the
voice or the transcription — see
[openai.com/api/pricing](https://openai.com/api/pricing/) for current
rates (roughly $0.015/min for the voice, $0.006/min for transcription, as
of writing). You can get a key at
[platform.openai.com/api-keys](https://platform.openai.com/api-keys).

Alternatively, set it as an environment variable before launching — if
you do, the app uses that instead and the on-page field is disabled (so
there's no confusion about which key is actually in effect):

```bash
export OPENAI_API_KEY=sk-...        # for the OpenAI voice option
export ELEVENLABS_API_KEY=...       # for the ElevenLabs voice option
python3 app.py
```

ElevenLabs doesn't have an on-page field yet (its voice IDs are specific
to your own account rather than a fixed catalog) — it still needs the
environment variable above.

### Using your own voice (cloned voice)

Instead of a stock TTS voice, Dubstitute can clone your own voice from a
short recording and use that for narration, entirely on your own machine —
no audio is uploaded anywhere. This is powered by
[Coqui XTTS v2](https://github.com/coqui-ai/TTS), and needs the optional
`torch`/`torchaudio`/`coqui-tts` packages mentioned in the setup steps
above. The model's license (Coqui's non-commercial
[CPML](https://coqui.ai/cpml)) is accepted automatically on your behalf
the first time it loads — worth knowing since it'd otherwise be an
interactive yes/no prompt with nowhere to type into from inside the app;
this personal, non-commercial use is exactly what that license allows.

To set it up: pick **"Your cloned voice"** in the voice dropdown and click
**Record your voice**. You'll be walked through about 15 short passages —
tips for getting a clean recording (quiet room, consistent mic distance,
steady pace) are shown right on that screen — recorded right in the
browser (it'll ask for microphone permission the first time). For each
one you can listen back and re-record before moving on, or skip it.
Finishing the last passage automatically builds the voice for you — no
separate step needed. You need a handful of clear recordings before it
can build one; more/clearer passages generally make for a better clone,
up to around 20 seconds of stitched-together audio total. If your clone
sounds muffled or noisy, re-recording a few passages in a quieter spot
usually helps more than adding extra ones. It's saved for reuse — you
only need to do this once, not per video. Use **Re-record voice** later if
you want to redo it from scratch.

A few things worth knowing:

- **It's slow.** Unlike the other voices, cloned-voice narration is
  generated locally by an actual neural network for every single line, so
  rendering a video this way can take anywhere from several minutes to
  well over an hour depending on the video's length and your Mac's
  hardware. Every action that would trigger cloned-voice rendering shows a
  warning with a rough time estimate first and asks you to confirm before
  proceeding.
- **Apple Silicon Macs** use the GPU (via Metal/MPS) automatically, which
  is meaningfully faster than CPU-only rendering; Intel Macs fall back to
  CPU. If GPU rendering hits a snag partway through, it automatically
  retries on CPU rather than failing the whole job.
- If you skip the optional `torch`/`torchaudio`/`coqui-tts` install during
  setup (or it
  failed), the cloned-voice option will say so instead of erroring out —
  re-run "1. Install and Run.command" (or `./setup.sh`) any time to try
  installing it again.

### Translating a foreign-language video

Check **"Translate to English"** in Voice & transcription settings before
starting a video. Under the hood this switches Whisper's own transcription
task from "transcribe" (writes down what it hears, in whatever language
that is) to "translate" (auto-detects the spoken language and writes the
result directly as English text) — so there's no need to say what language
the source is in, and it works with either transcription engine (local or
OpenAI).

A few things worth knowing:

- If you also dropped in a captions file, translation is ignored for that
  video — existing captions are assumed to already be in the language you
  want, and re-translating them isn't supported. Leave the captions drop
  zone empty to let the app transcribe (and translate) the audio itself.
- The output is *spoken* English text. If the source is sung rather than
  spoken, you still get a spoken-word English translation, not a singable
  one — see "Background audio" below for what the narration ends up
  sitting on top of.
- Translation quality follows Whisper's own translation quality, same as
  transcription — accents, background noise, and jargon can all still
  trip it up. Use "Edit segments & redub" (or the normal review screen) to
  fix anything wrong.

### Background audio

Every dub isolates the video's instrumental/background track (via
[Demucs](https://github.com/facebookresearch/demucs), a music
source-separation model — needs the optional `demucs` package from setup)
and overlays the new narration on top of that, instead of on top of
silence. This is fully automatic — there's no checkbox or setting for it,
it just runs for every video. For a plain talking-head tutorial with no
real music, the isolated "background" is usually just near-silent room
tone, harmless to overlay under; it's for videos with singing or
prominent background music that this actually matters.

If Demucs isn't installed, or separation fails for a particular video,
this falls back automatically to the old behavior (audio replaced
outright, silence behind the narration) rather than failing the job — you
won't see an error, just a note in the processing log.

**Read this before dubbing a video with singing — the realistic result is
spoken narration over the instrumental, not a sung translation.** None of
the TTS voices this app uses (Piper, OpenAI, ElevenLabs, or your own
cloned voice) can sing — for a music video you get a narrated,
roughly-timed dub sitting on top of the isolated music, similar to how a
documentary narrates over a song rather than re-singing it. Combine with
**"Translate to English"** above if the original vocals are in another
language.

A few real caveats:

- **Separation isn't perfect.** Demucs is good but not flawless — some
  music can bleed into what gets removed as "vocals," and heavily-mixed or
  unusually arranged tracks can leave faint singing behind in the
  instrumental. This doesn't try to clean that up further; it narrates
  over whatever instrumental comes out.
- **Timing is approximate.** The dub is still fit to caption/segment
  timestamps like any other dub here — it lands roughly where each
  original line was, not synced to the beat or phrasing of the music.
- **It's an extra, slow step, for every video.** Separating background
  audio takes real processing time on top of everything else in the
  pipeline (see the 6-step progress bar instead of the usual 5 whenever
  Demucs is available), even for a video with no music worth preserving.
  The command-line tool (`redub.py --no-background-music`) can skip the
  attempt entirely for a video you already know doesn't need it; there's
  no equivalent toggle in the web app yet.
- **Copyright applies more, not less** for a video with real music. See
  the strengthened note under "Personal use only" near the top of this
  README before using this on someone else's song.

### Fixing lyrics without editing every segment

A music video's segments are often just a few seconds each, so hand-fixing
a whole song's worth of shaky Whisper transcriptions one short line at a
time is tedious. If you already know (or looked up) the correct
lyrics/dialogue, the review screen's **"Paste full lyrics"** panel does
that for you: paste the complete text in once, in order, and click **Split
lyrics across segments** — it distributes the words across the *existing*
segment timestamps, proportionally by each segment's duration, and marks
every segment it touched as fully confident (nothing left to flag).

This trusts Whisper's *timing* (where each line starts and ends) while
replacing its *words* — usually a reasonable trade, since timing tends to
hold up even when the transcription itself doesn't. A segment whose time
slot is too short to land even one full word at the pasted text's overall
pace keeps its original (Whisper-guessed) text instead of being left
blank, and the panel tells you how many segments that happened to so you
can give those a manual look.

### Videos with more than one language

Check **"Detect mixed languages"** in Voice & transcription settings for a
video that switches languages partway through — a mixed-language song, a
tutorial with a quick foreign-language quote, and so on. Whisper only
detects language *once* per file (from roughly the first 30 seconds), then
decodes the rest of the audio under that same assumption — so a later
stretch in a different language doesn't come back as "wrong language,"
it just comes back garbled, like any other low-confidence guess, which
makes it easy to miss.

With this on, after the main pass finishes, each segment's own audio gets
independently re-checked on its own. Where a segment's audio clearly
decodes as a different language than the rest of the video, that segment
is re-transcribed using its own (correct) language and flagged — on the
review screen it shows a small note ("different language detected...")
instead of (or alongside) the usual confidence bar, so you know why it's
there and can double check the fix. This works with either transcription
engine, though with OpenAI it means one extra API call per segment
actually checked, so a small added cost on top of the main transcription.
Segments shorter than half a second aren't re-checked at all — too little
audio for a reliable read on its own.

## Using it on your iPhone & other devices

Your Mac stays the "engine": the voices, the cloned voice and YouTube
downloads all keep running on it. Your iPhone, iPad, a Windows PC or a
Chromebook just open the app in their web browser, from anywhere (home
Wi-Fi, school, cellular data). The connection goes through
[Tailscale](https://tailscale.com), a free app that privately links only
the devices signed in to *your* account. Nothing is opened up on your
Wi-Fi or the public internet, and the app also asks for a password.

### One-time setup on the Mac (about 5 minutes)

1. **Install Tailscale on the Mac.** "1. Install and Run" does this for
   you (since 2.6), and the app opens Tailscale every time it starts. To do
   it by hand instead, download it from
   [tailscale.com/download/mac](https://tailscale.com/download/mac) (or the
   Mac App Store), open it, and sign in. A Google, Microsoft or Apple
   account works; the free personal plan is plenty.
2. **Start Dubstitute** as usual (double-click "1. Install and Run.command").
3. Click **Use on iPhone & other devices** at the top right of the app.
4. Type a **password** (8+ characters) and click **Save password**.
5. Click **Turn on access from my devices**.
   - The very first time, Tailscale asks you to approve HTTPS for your
     devices: the app shows an **Approve HTTPS in Tailscale** link. Click
     it, click approve on the Tailscale page, and come back; the app
     finishes by itself.
6. When it says **✓ on**, it shows your Mac's address, something like
   `https://your-mac.tail1234.ts.net/`. Click **Copy link**.

You only do this once. After that, every time you start Dubstitute it turns
access back on automatically.

### On your iPhone (or iPad)

1. Install **Tailscale** from the App Store, open it, and sign in with the
   **same account** you used on the Mac. Allow it to add a VPN configuration
   when asked, and make sure the switch is on (connected).
2. Open **Safari** and go to the link from the Mac. If your iPhone uses the
   same Apple ID as the Mac, the link you copied is already on the iPhone's
   clipboard: tap the address bar and choose **Paste and Go**. Otherwise,
   type it in, or AirDrop / text it to yourself.
3. Type your Dubstitute **password** once. The iPhone stays logged in.
4. Optional, recommended: tap the **Share** button (square with an arrow)
   and choose **Add to Home Screen**. Dubstitute then gets its own icon and
   opens full screen like an app. (It asks for the password one more time
   the first time you open it from the Home Screen.)

### Adding files on the iPhone

- **Videos:** tap the video box. Choose **Photo Library** for videos in
  Photos, **Choose File** for Files / iCloud Drive / Downloads, or **Take
  Video** to record one. Pasting a YouTube link works too (the Mac does the
  download).
- **PDFs:** tap the PDF box and pick one or more PDFs in **Files**
  (iCloud Drive, On My iPhone, Downloads, Google Drive or Dropbox if they
  are set up in Files). Tap **Select** at the top right to choose several.
  If a PDF is in another app (Mail, Messages, a browser), use that app's
  Share button → **Save to Files** first.
- **Captions (.vtt/.srt):** tap the captions box and pick the file in
  **Files**.
- **Recording your voice** for the cloned voice works from the iPhone's
  microphone too.
- Downloads (the dubbed video, the PDF audio, the .m4b) go to the
  **Downloads** folder in the Files app.

### Other computers (Windows, Chromebook, another Mac) and Android

Install Tailscale on that device, sign in with the same account, then open
the same link in any browser and type the password.

### Things to know

- **The Mac has to be on and running Dubstitute** (the Terminal window
  open). While the app runs, it keeps the Mac awake. For the best results
  keep the Mac **plugged in**: then it stays reachable even with the screen
  off. Closing the lid on battery still puts it to sleep.
- **If the page doesn't load on the phone:** check that Tailscale is
  connected on both devices, and that Dubstitute is running on the Mac.
- **Listening with the screen locked:** a finished PDF's audio plays
  normally with the screen locked. "Listen while it's reading" also tries to
  keep going, but iPhone can pause web pages in the background, so for
  long sessions with the screen off, wait for the PDF to finish (or listen
  to the parts that are done).
- **Phones can't change the setup.** Changing the password, turning access
  off, and **Log out all devices** only work on the Mac. Changing the
  password also logs every other device out. Each device has a **Log out**
  button at the top.
- **Turning it off:** on the Mac, open **Use on iPhone & other devices** →
  **Turn off**. Your other devices then can't reach it at all.
- How it works: the app adds a second, password-protected door that only
  listens on the Mac itself (`127.0.0.1:8421`), and `tailscale serve`
  forwards your devices to it over HTTPS (and Tailscale encrypts
  everything between your devices on top of that).
- **Security:** the password itself is never saved. Only a salted
  **scrypt** hash is kept (a deliberately slow, memory-hard password hash),
  in `remote_access.json`, which only your Mac user account can read. Wrong
  passwords get slower each time, and after 10 wrong tries logins pause
  for 15 minutes (the Terminal window shows wrong attempts). A logged-in
  device gets a random login cookie that page scripts can't read, that only
  travels over HTTPS and that other websites can't use; only a hash of it
  is stored. Requests sent from other websites are refused. Opening the app on
  the Mac itself (`http://127.0.0.1:8420`) still needs no password.
- If Tailscale's command-line tool is somewhere unusual, set
  `DUBSTITUTE_TAILSCALE=/path/to/tailscale`.

## Reading a PDF aloud

Click the **"Read a PDF aloud"** tab at the top of the page. The quick way:
tap a preset (or pick the voice and listening speed at the top of the
tab), then drop in one or more PDFs. Each one is read in full, one after another in the
background, and a list shows where each one is. Click any finished PDF to
listen (the next finished one plays automatically after it), or click one
and choose **Edit text / pages** to read only some pages or trim the text,
then **Read aloud** again. In more detail:

1. **Drop a PDF** (or click to choose one). The text is pulled out of it
   right away, page by page.
2. **Check the text.** Pick a page range (e.g. pages 3 to 7 for one
   chapter) and edit the text if you like: delete running headers, page
   numbers, a references section, or anything else you don't want read
   out. The word count and a rough listening time are shown underneath.
3. **Pick a voice** in **Voice & transcription settings** (the "change
   voice" link jumps there). Every voice the dubber can use works here,
   including your cloned voice (see "Using your own voice" above; it's
   slow, so you'll get the same time warning as for videos).
4. Pick a **listening speed** (0.5x to 3x). It's applied while you listen,
   with the pitch kept natural, and you can change it any time, on any
   device. Readings are always made at normal speed; to keep a file at a
   certain speed, use **Download at** (see step 6).
5. Click **Read aloud.** A progress bar shows how many passages are done
   and roughly how long is left.
6. **Listen.** You get an audio player with 15-second skip buttons, an
   the same speed control (−/+), and keyboard shortcuts (space to
   play/pause, left/right arrows to skip). Underneath, the text is shown
   passage by passage: the passage being read is highlighted, and
   clicking any passage jumps straight to it. **Download audio** saves
   it as an `.m4a` file you can play on your phone or anywhere else, at
   the speed shown next to **Download at** (your listening speed unless you
   pick another; making a sped-up copy takes a few seconds).
   **Read again with the selected voice** re-reads the same text with a
   different voice, without uploading again.

The video tab keeps working in the background while you're on the PDF
tab. If a video finishes or needs review in the meantime, the
"Dub a video" tab shows a small dot instead of pulling you away.

### Homework flow: queue PDFs from your iPhone

1. Once, on the Mac: set up "Use on iPhone & other devices", turn on
   **🔔 Phone alerts**, and tick **Start Dubstitute by itself when I log in**.
   Save your usual settings as a preset (e.g. "Homework").
2. At school: open Dubstitute on your iPhone, tap **Homework**, tap the box
   and pick the PDFs. You can lock your phone right away.
3. Your Mac reads them one after another. When they're all done, your phone
   gets "Your PDFs are ready". If the Mac stops on the way (shut down, lid
   closed, power cut), you get an alert, and the queue carries on when the
   Mac and the app are running again.

### Phone alerts (ntfy)

1. On the iPhone, install **ntfy** from the App Store (free) and allow
   notifications.
2. On the Mac or the iPhone, open Dubstitute and tap **🔔 Phone alerts**. Copy
   the topic name shown there (it starts with `dubstitute-`).
3. In ntfy, tap **+**, paste the topic, and tap **Subscribe**.
4. Back in Dubstitute, tick **Send alerts to my phone** and tap **Send a test
   alert**.

What you can get (each can be switched off):

- **"Your PDFs are ready"** when everything you queued has finished (one
  alert for the batch, and it says if any had a problem).
- **"Dubstitute stopped"** when the app is closed, or the Mac shuts down,
  restarts or logs out.
- **"Your Mac went quiet"** about 25 minutes after the Mac suddenly stops
  checking in (asleep with the lid closed, power cut, crash, Wi-Fi gone).
  A Mac that's off can't send anything, so this works the other way round:
  every 10 minutes the app pushes the alert back; if it stops doing that,
  ntfy delivers it.
- **"Dubstitute is running"** when it starts again, and **"Your Mac is awake
  again"** after a sleep long enough that you got the "went quiet" alert.

Privacy and security:

- Alerts go from your Mac to ntfy's server (ntfy.sh) and on to Apple's
  push service. They aren't end-to-end encrypted, so by default they
  never include PDF names (you can turn names on).
- The topic is 26 random characters and works like a password: anyone who
  knows it could read these alerts. Don't share it; **New topic** makes a
  fresh one. It's stored only in `notify.json` in the Dubstitute folder,
  readable only by your Mac account.
- Nothing here lets anything into your Mac; the app only sends outgoing
  messages. Remote access still needs Tailscale and your password.
- Advanced: you can use your own ntfy server or an ntfy access token
  (saved on the Mac, never shown in the app).

### Keeping it going after a restart

Tick **Start Dubstitute by itself when I log in** in the Phone alerts
window (on the Mac). It adds a small login item
(`~/Library/LaunchAgents/com.dubstitute.app.plist`) that starts the app in
the background with no Terminal window. Open the app with the usual
bookmark (`http://127.0.0.1:8420` on the Mac, or your Tailscale link). Its
messages go to `web_jobs/app.log`. Untick the box to remove it. The Mac
still needs you to log in after a restart (macOS doesn't run your apps
before that). Optional: to have the Mac turn itself back on after a power
cut, run `sudo pmset autorestart 1` in Terminal.

From Terminal, the same thing is available as a script:

```bash
python3 pdf_reader.py my_doc.pdf                       # -> my_doc.m4a, default Piper voice
python3 pdf_reader.py my_doc.pdf --pages 3-7 --tts clone
python3 pdf_reader.py my_doc.pdf --tts openai --voice nova -o chapter.mp3
```

Things worth knowing:

- **Scanned PDFs** (photos of pages, no real text in them) have nothing to
  extract, so the app says so instead of reading silence. Run them
  through OCR first (for example, open the PDF in Preview and use
  Live Text to copy the text out, then paste it into the text box).
- **Browser "print to PDF" clutter is removed automatically**: the date/time
  and page-title header, "Page 2 of 30" footers, page counters, and lone
  URLs that a browser stamps on every page aren't read out.
- **Layout is not understood.** Text comes out in the order the PDF stores
  it, which for most documents is reading order. Multi-column papers,
  tables, and footnotes can come out jumbled; fix it in the text box
  before reading.
- Needs the small `pypdf` package, which setup installs automatically.
  If you set up an earlier version, just double-click "Install and
  Run.command" again and it adds it.

## 3. Command-line alternative

Everything above is also available as separate scripts, useful if you want
to script/automate this instead of using the browser:

```bash
# From a YouTube URL (video already has captions)
python3 redub.py "https://www.youtube.com/watch?v=XXXXXXXX" -o out.mp4

# Your own video, no captions yet
python3 transcribe.py my_video.mp4          # -> my_video.vtt + my_video.review.json
# open review.html, load the video + review.json, fix anything wrong, export corrected .vtt
python3 redub.py --video my_video.mp4 --captions my_video.corrected.vtt -o out.mp4

# Play the result with rewind controls
open player.html   # or just double-click it -- no server needed
```

`python3 redub.py --help` shows the rest (`--tts`, `--voice`,
`--keep-workdir`, `--no-background-music`). `python3 transcribe.py --help`
shows its own extra flags (`--translate`, `--detect-mixed-languages`).

## How it works, briefly

1. `yt-dlp` fetches the video's captions (preferring human-written ones
   over YouTube's auto-captions, which are noisier) and the video/audio —
   or, if you checked "Translate to English" (or no usable captions
   exist), `transcribe.py`/Whisper generates them from the audio instead,
   optionally translating to English in the same step.
2. `captions.py` parses the caption file into timestamped segments, and
   collapses the "rolling" duplicate cues auto-captions tend to produce.
3. `vocal_removal.py`/Demucs isolates the instrumental/background track
   from the original audio, automatically, whenever it's available (see
   "Background audio" above).
4. Each segment's text is sent to the TTS voice you chose.
5. `audio_assembly.py` time-stretches or slows each synthesized clip
   (via ffmpeg's `atempo`) to fit inside that segment's original time
   window, then places all the clips on one full-length track at their
   correct offsets — the isolated background (loudness-normalized,
   attenuated) everywhere else if step 3 ran, plain silence everywhere
   else if it didn't.
6. `ffmpeg` swaps that track in as the video's new audio.

## Known limitations

- Timing follows the *captions*, not lip movements — this is a dub, not a
  lip-synced translation, so mouth movements won't match.
- Very dense captions packed into a short time slot get sped up (capped at
  2.2x) rather than becoming unintelligible; the script prints a note when
  this happens so you know which parts might sound rushed.
- Quality depends entirely on the caption accuracy — auto-captions on a
  heavily accented video can themselves contain transcription errors that
  carry through to the new audio.
- Background music/sound effects are preserved automatically now (see
  "Background audio" above) when the optional `demucs` package is
  installed, but separation isn't perfect and the result is spoken
  narration over the music, not a sung translation — see that section for
  the full caveats. Without `demucs` installed, or if separation fails
  for a particular video, this falls back to the old behavior (replaced
  along with the speech, not preserved).
- `app.py` is a single-user tool: it binds to `127.0.0.1` only (not
  reachable from your network; other devices reach it only through
  Tailscale and the password, see "Using it on your iPhone & other
  devices") and processes one job at a time (queued
  videos wait their turn rather than running in parallel — see "Queuing
  multiple videos" above).
- The cloned-voice option is meaningfully slower than the other voices
  (see "Using your own voice" above) and, like any voice-cloning model,
  works best with clear, quiet recordings — background noise or a very
  short/quiet set of samples will carry through into the output.
- "Detect mixed languages" adds real processing time (one extra pass per
  segment re-checked, plus one extra OpenAI API call per segment if using
  that engine) and, like any language ID, can occasionally misfire on a
  short or noisy segment — that's what the 0.6-probability threshold and
  half-second minimum duration are there to reduce, not eliminate.
- If you save an OpenAI API key in the settings panel, it's stored in
  plain text in this folder's `local_config.json` — the same trust level
  as everything else this single-user local app keeps on disk. Don't
  share that file, and use **Clear** in the settings panel (or just
  delete the file) if you want it gone.
- Very long videos with hundreds of caption segments need a matching
  number of open files during audio assembly (one per segment); as of
  1.5.0 this is handled automatically by raising the process's
  file-descriptor limit before assembling, but on a system with an
  unusually low *hard* limit (not just the default soft limit) that
  raise could still fall short — if audio assembly ever fails on a very
  long video, the error message will now at least say why.
