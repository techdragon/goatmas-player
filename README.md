# goatmas-player

A desktop player for exactly one YouTube livestream, windowed or fullscreen, built for a Raspberry Pi 4 running Manjaro ARM with KDE Plasma 5 or 6. It embeds libmpv in a Qt window (PyQt6 or PyQt5, Wayland or X11) and lets mpv fetch the stream through yt-dlp.

Browsers on the Pi 4 tend to pick VP9/AV1, decode it in software, and fall steadily behind live. This player asks for H.264 at 30 fps or less (the only codec the Pi 4 decodes in hardware), caps the resolution, and runs a once-a-second watchdog that lowers quality or jumps forward whenever playback stops keeping up.

Status: developed on a different machine. The adaptive logic is unit-tested, but nothing here has been run on a Pi 4 yet; hardware-decode behaviour in particular is untested. See [Pi 4 tuning](#pi-4-tuning-and-troubleshooting).

## Install on Manjaro ARM

### As a package

```sh
git clone https://github.com/techdragon/goatmas-player.git
cd goatmas-player
makepkg -si
```

The PKGBUILD is a self-contained VCS package (`goatmas-player-git`): makepkg fetches the repository itself, so the file also works on its own or in a clean chroot build. It builds what is pushed to GitHub, not uncommitted edits in the clone. It runs the tests and installs the `goatmas-player` command plus a launcher entry ("Goatmas Player", with a Fullscreen action). It depends on `python-pyqt6`; `python-pyqt5` works too and is listed as optional. To update later, `git pull` and run `makepkg -si` again.

Build, install and import were tested in a `manjaroarm/manjaro-aarch64-base` container (arm-stable: Python 3.11, mpv 0.37, python-mpv 1.0.5, PyQt6 6.6).

### yt-dlp version

YouTube regularly breaks older yt-dlp releases, and the player can only load what yt-dlp can resolve. `makepkg` checks this for you: `prepare()` stops the build if the yt-dlp that would be used is older than 2026.10.26 (the oldest release this was tested with) and prints the fix:

```sh
python -m pip install --user --break-system-packages -U yt-dlp
```

That puts a current copy at `~/.local/bin/yt-dlp`. Both the build check and the player look there first and fall back to the system copy (the player logs which one at startup); `--ytdl-path PATH` points the player at any other copy. If the system package is new enough, nothing extra is needed.

The `mpv>=0.37` and `python-mpv>=1.0` floors in the PKGBUILD are likewise the oldest versions tested, not proven minimums.

### Without installing

```sh
sudo pacman -S --needed python mpv yt-dlp python-mpv python-pyqt6   # or python-pyqt5
cd goatmas-player
python -m goatmas_player 'https://www.youtube.com/watch?v=...'
```

## Usage

```
goatmas-player [URL] [-f] [--max-height N] [--quality N] [--hwdec MODE]
               [--any-codec] [--ytdl-path PATH] [--detached] [--mpv-opt KEY=VALUE] [--stats]
```

Give the URL once. It is saved to `~/.config/goatmas-player/config.ini` (honours `XDG_CONFIG_HOME`) and reused when no URL is given. With no URL on the command line and none saved, a dialog asks for one.

| Option | Meaning |
| --- | --- |
| `URL` | Stream URL; remembered for next time. |
| `-f`, `--fullscreen` | Start fullscreen. |
| `--max-height N` | Highest quality automatic mode may use. One of 1080, 720, 480, 360, 240, 144. Default 720. |
| `--quality N` | Pin this quality and never switch. Same choices. Default: automatic. |
| `--hwdec MODE` | mpv `hwdec` mode. Default `auto-copy`. |
| `--any-codec` | Do not prefer H.264. Allows VP9/AV1, which is heavy without hardware decode. |
| `--ytdl-path PATH` | yt-dlp to use. Default: `~/.local/bin/yt-dlp` if present, else whatever is on PATH. |
| `--detached` | Let mpv open its own window instead of embedding it in the Qt window. |
| `--mpv-opt KEY=VALUE` | Extra mpv option; repeatable. |
| `--stats` | Show the stats line from the start. |
| `--version` | Print the version. |

Set `GOATMAS_QT=5` or `GOATMAS_QT=6` in the environment to force a Qt binding. Otherwise PyQt6 is used if it is installed, else PyQt5.

## Controls

These apply to the normal (embedded) window.

| Input | Action |
| --- | --- |
| `F`, `F11`, double-click | Toggle fullscreen |
| `Esc` | Leave fullscreen |
| `Space` | Pause / resume |
| `M` | Mute / unmute |
| `Up` / `Down` | Volume +5 / -5 |
| `R`, `F5` | Reload at the live edge |
| `I` | Toggle the stats line |
| `U` | Change the stream URL (saved) |
| `Q`, `Ctrl+Q` | Quit |
| Right-click | Menu: the above, plus Quality (Automatic or a fixed height) |

The mouse cursor is hidden while fullscreen, and the screensaver is inhibited through `org.freedesktop.ScreenSaver` while the player is open.

With `--detached` there is no Qt window: mpv's own default key bindings and on-screen controller apply instead, and the right-click menu is not available. The watchdog still runs.

## How it stays live

Once a second the player samples mpv (position, buffered seconds, dropped frames, buffering state) and feeds it to `goatmas_player/controller.py`, which decides what to do. The quality ladder is 1080, 720, 480, 360, 240, 144; "quality" means a height cap in the yt-dlp format selector, so every change is a reload of the stream at the live edge. Defaults below are the fields of `controller.Tuning`.

Stepping down (automatic mode only), one rung at a time:

- Dropped frames: more than 10% of frames dropped over a 10 s window. The machine cannot decode or render this quality.
- Rebuffering: 3 rebuffers within 120 s. The network cannot carry this quality.
- Falling behind: 3 skip-aheads within 300 s (see below).

Drops and rebuffers are ignored for the first 15 s after playback starts.

Staying at the live edge (both modes):

- Drift is the wall-clock time playback has lost since it started. Above 8 s, the player skips forward inside the buffer, keeping 2 s buffered, then leaves drift alone for 4 s.
- More than 30 s behind with nothing buffered to skip into: reload.
- Position frozen for 20 s: reload.
- No picture 90 s after a load, or the stream ends or fails: retry after 5 s, doubling up to 60 s between attempts.
- Drift built up while you had it paused is caught up on resume without counting against the current quality.

Stepping back up:

- After 300 s with no trouble, try the next rung up, never above `--max-height`.
- A quality that failed is locked out for 600 s the first time. The lock-out doubles on each further failure, up to 7200 s.

`--quality N`, or picking a fixed height from the menu, turns off the quality changes. Skip-ahead and reloads still run.

## Pi 4 tuning and troubleshooting

Hardware decode on the Pi has not been tested from the development machine. Treat the defaults as a starting point and check what actually happens.

Press `I` (or start with `--stats`) for the stats line:

```
720p h264
cap 720p (auto)  hwdec v4l2m2m-copy
dropped 12  buffer 6.3s  behind +0.4s
```

Line 1 is what is actually being decoded. Line 2 is the current cap, the mode, and the hardware decoder in use; `hwdec no` means software decode. Line 3 is cumulative dropped frames, seconds buffered, and drift behind live.

Things to try, roughly in order:

- `hwdec no` shown with the default `--hwdec auto-copy`: try `--hwdec v4l2m2m-copy`, which names the Pi 4's V4L2 stateful H.264 decoder explicitly.
- Hardware decode misbehaves (green or corrupt frames, stalls): `--hwdec no`. Software H.264 at 720p30 or 480p30 may well be enough.
- Still dropping frames: `--max-height 480`.
- Embedded view is blank or slow: `--detached` takes Qt's OpenGL widget out of the rendering path.
- Line 1 shows `vp9` or `av1`: the stream offered no H.264 at that height, or `--any-codec` is set.
- Anything else mpv can do: `--mpv-opt KEY=VALUE`, repeatable, for example `--mpv-opt vd-lavc-threads=4`. Options this mpv build does not know are reported on stderr and skipped.

The player already sets cheap bilinear scaling and turns off debanding and dithering, because on a Pi 4 the default scalers can cost more than the decode.

If the stream will not load at all, update yt-dlp first (`sudo pacman -Syu yt-dlp`). YouTube changes break old versions regularly, and a stale yt-dlp is the usual cause of "Stream failed to start" on a URL that works in a browser. The on-screen message includes the error yt-dlp reported.

Logs go to stderr: mpv warnings and errors as `[mpv/...]`, and every watchdog decision as `[goatmas-player] reload: 720p → 480p: dropping 14% of frames` and similar. Launch from a terminal to see them:

```sh
goatmas-player 2>&1 | tee goatmas.log
```

## Tests

The controller is pure logic with no Qt or mpv dependency, so the tests run anywhere:

```sh
python3 -m unittest discover -s tests
```
