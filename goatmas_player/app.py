"""Qt window + libmpv playback, driven by controller.Controller."""

import argparse
import configparser
import locale
import os
import signal
import sys
import time
from pathlib import Path

from . import __version__
from .controller import LADDER, Action, Controller, Sample

APP_NAME = "goatmas-player"


def _import_qt():
    """PyQt6 if present, else PyQt5. GOATMAS_QT=5 or 6 forces one."""
    want = os.environ.get("GOATMAS_QT", "")
    if want != "5":
        try:
            from PyQt6 import QtCore, QtGui, QtWidgets
            from PyQt6.QtOpenGLWidgets import QOpenGLWidget

            return 6, QtCore, QtGui, QtWidgets, QOpenGLWidget
        except ImportError:
            if want == "6":
                raise
    from PyQt5 import QtCore, QtGui, QtWidgets

    return 5, QtCore, QtGui, QtWidgets, QtWidgets.QOpenGLWidget


QT, QtCore, QtGui, QtWidgets, QOpenGLWidget = _import_qt()
QAction = QtGui.QAction if QT == 6 else QtWidgets.QAction
QShortcut = QtGui.QShortcut if QT == 6 else QtWidgets.QShortcut
BLANK_CURSOR = QtCore.Qt.CursorShape.BlankCursor if QT == 6 else QtCore.Qt.BlankCursor

import mpv  # noqa: E402  (python-mpv; needs libmpv)


# -- configuration ----------------------------------------------------------


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / APP_NAME / "config.ini"


def load_saved_url() -> str:
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(config_path())
    return cp.get("stream", "url", fallback="")


def save_url(url: str) -> None:
    cp = configparser.ConfigParser(interpolation=None)
    cp["stream"] = {"url": url}
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        cp.write(f)


def ytdl_format(height: int, prefer_h264: bool = True) -> str:
    """yt-dlp format selector capped at `height`.

    H.264 at <=30fps comes first because it is the only codec the Pi 4 decodes
    in hardware, and the cheapest to decode in software when that fails. That
    preference outranks height: a stream whose only 720p is 60fps plays 480p30.
    YouTube live currently serves separate video and audio HLS streams; the
    muxed terms cover other clients and other sites.
    """
    cap = f"[height<={height}]"
    picks = []
    if prefer_h264:
        avc = "[vcodec^=avc1]"
        picks += [
            f"bestvideo{avc}{cap}[fps<=30]+bestaudio",
            f"best{avc}{cap}[fps<=30]",
            f"bestvideo{avc}{cap}+bestaudio",
            f"best{avc}{cap}",
        ]
    picks += [f"bestvideo{cap}+bestaudio", f"best{cap}", "worst"]
    return "/".join(picks)


def parse_args(argv):
    p = argparse.ArgumentParser(
        prog=APP_NAME, description="Play one YouTube livestream and keep it live."
    )
    p.add_argument("url", nargs="?", help="stream URL (remembered for next time)")
    p.add_argument("-f", "--fullscreen", action="store_true", help="start fullscreen")
    p.add_argument(
        "--max-height",
        type=int,
        default=720,
        choices=LADDER,
        help="highest quality auto mode may use (default: 720)",
    )
    p.add_argument(
        "--quality",
        type=int,
        choices=LADDER,
        help="pin this quality and never switch (default: automatic)",
    )
    p.add_argument(
        "--hwdec",
        default="auto-copy",
        help="mpv hwdec mode (default: auto-copy; try v4l2m2m-copy or no)",
    )
    p.add_argument(
        "--any-codec",
        action="store_true",
        help="do not prefer H.264 (allows VP9/AV1, heavy without hardware decode)",
    )
    p.add_argument(
        "--ytdl-path",
        metavar="PATH",
        help="yt-dlp to use (default: ~/.local/bin/yt-dlp if present, else PATH)",
    )
    p.add_argument(
        "--detached",
        action="store_true",
        help="let mpv open its own window instead of embedding (fallback if the "
        "embedded view is slow or blank)",
    )
    p.add_argument(
        "--mpv-opt",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="extra mpv option, repeatable",
    )
    p.add_argument("--stats", action="store_true", help="show the stats line at start")
    p.add_argument("--version", action="version", version=__version__)
    return p.parse_args(argv)


# -- mpv --------------------------------------------------------------------

# Cheap rendering: on a Pi 4 the default scalers cost more than the decode.
FAST_RENDER = {
    "scale": "bilinear",
    "dscale": "bilinear",
    "cscale": "bilinear",
    "dither-depth": "no",
    "deband": "no",
    "sigmoid-upscaling": "no",
    "correct-downscaling": "no",
    "linear-downscaling": "no",
    "hdr-compute-peak": "no",
}


def find_ytdl(explicit=None):
    """Path of the yt-dlp to use, or "" to let mpv search PATH.

    A user-installed copy wins over the distro one: YouTube breaks old yt-dlp
    releases, and distro packages (Manjaro ARM's especially) lag far behind.
    Desktop launchers often lack ~/.local/bin in PATH, hence the explicit look.
    """
    if explicit:
        return explicit
    local = Path.home() / ".local" / "bin" / "yt-dlp"
    return str(local) if os.access(local, os.X_OK) else ""


def script_opts(ytdl_path=""):
    # Play only the selected rendition, whatever this mpv's default is.
    opts = ["ytdl_hook-all_formats=no"]
    if ytdl_path:
        opts.append(f"ytdl_hook-ytdl_path={ytdl_path}")
    return ",".join(opts)


def create_mpv(args, errors):
    """`errors` collects yt-dlp's error lines so a failed load can say why."""

    def log(level, component, message):
        print(f"[mpv/{component}] {level}: {message.rstrip()}", file=sys.stderr)
        if component == "ytdl_hook" and "ERROR:" in message:
            errors.append(message.split("ERROR:", 1)[1].strip())

    ytdl_path = find_ytdl(args.ytdl_path)
    print(f"[{APP_NAME}] yt-dlp: {ytdl_path or 'from PATH'}", file=sys.stderr)
    opts = dict(
        ytdl=True,
        hwdec=args.hwdec,
        cache=True,
        demuxer_max_bytes="64MiB",
        demuxer_max_back_bytes="8MiB",
        framedrop="decoder+vo",
        video_sync="audio",
        idle=True,
        script_opts=script_opts(ytdl_path),
        osd_font_size=28,
        log_handler=log,
        loglevel="warn",
    )
    if args.detached:
        opts.update(
            force_window="yes",
            input_default_bindings=True,
            input_vo_keyboard=True,
            osc=True,
            fullscreen=args.fullscreen,
            title="Goatmas Player",
        )
    else:
        opts.update(vo="libmpv")
    player = mpv.MPV(**opts)

    extra = dict(FAST_RENDER)
    for item in args.mpv_opt:
        key, _, value = item.partition("=")
        extra[key.lstrip("-")] = value
    for key, value in extra.items():
        try:
            player[key] = value
        except Exception as e:  # option missing in this mpv version
            print(f"mpv option {key}={value} not applied: {e}", file=sys.stderr)
    return player


class Session(QtCore.QObject):
    """Owns the mpv handle and runs the controller once a second."""

    title_changed = QtCore.pyqtSignal(str)
    finished = QtCore.pyqtSignal()

    def __init__(self, player, args, url, errors, parent=None):
        super().__init__(parent)
        self.mpv = player
        self.errors = errors
        self.url = url
        self.prefer_h264 = not args.any_codec
        self.show_stats = args.stats
        self.ctl = Controller(
            height=args.quality or args.max_height,
            ceiling=args.max_height,
            auto=args.quality is None,
        )
        self._title = ""
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self.load()
        self._timer.start()

    def stop(self):
        self._timer.stop()

    # -- commands

    def load(self, note=""):
        self.mpv["ytdl-format"] = ytdl_format(self.ctl.height, self.prefer_h264)
        self.mpv.pause = False
        self.errors.clear()
        self.mpv.loadfile(self.url)
        self.ctl.on_load(time.monotonic())
        self.message(note or f"Loading ({self.ctl.height}p max)…")

    def message(self, text, ms=4000):
        try:
            self.mpv.command("show-text", text, ms)
        except Exception:
            pass

    def set_url(self, url):
        self.url = url
        save_url(url)
        self.load()

    def set_quality(self, height):
        """height=None returns to automatic."""
        if height is None:
            self.ctl.set_auto()
        else:
            self.ctl.set_manual(height)
        self.load()

    def toggle_pause(self):
        self.mpv.pause = not self.mpv.pause

    def toggle_mute(self):
        self.mpv.mute = not self.mpv.mute
        self.message("Muted" if self.mpv.mute else "Unmuted", 1500)

    def change_volume(self, delta):
        vol = max(0, min(100, (self.mpv.volume or 0) + delta))
        self.mpv.volume = vol
        self.message(f"Volume {vol:.0f}%", 1500)

    def toggle_stats(self):
        self.show_stats = not self.show_stats
        if not self.show_stats:
            self.message("", 1)

    # -- the loop

    def _get(self, name, default=None):
        try:
            # Attribute access reads properties; mpv[name] would read options.
            value = getattr(self.mpv, name.replace("-", "_"))
        except mpv.ShutdownError:
            raise
        except Exception:
            return default
        return default if value is None else value

    def _tick(self):
        try:
            sample = Sample(
                now=time.monotonic(),
                time_pos=self._get("time-pos"),
                cache_duration=self._get("demuxer-cache-duration"),
                drops=int(self._get("frame-drop-count", 0))
                + int(self._get("decoder-frame-drop-count", 0)),
                fps=float(self._get("container-fps", 0) or 30.0),
                buffering=bool(self._get("paused-for-cache", False)),
                paused=bool(self._get("pause", False)),
                idle=bool(self._get("idle-active", False)),
            )
            for action in self.ctl.tick(sample):
                self._apply(action)
            title = self._get("media-title", "")
            if title != self._title and not sample.idle:
                self._title = title
                self.title_changed.emit(title)
            if self.show_stats:
                self._show_stats(sample)
        except mpv.ShutdownError:  # mpv quit itself (detached window closed)
            self.stop()
            self.finished.emit()

    def _apply(self, action: Action):
        print(f"[{APP_NAME}] {action.kind}: {action.text}", file=sys.stderr)
        if action.kind == "reload":
            self.load(action.text)
        elif action.kind == "seek":
            self.mpv.command("seek", action.value, "relative")
            self.message(action.text)
        elif self.errors:  # a failed load: show what yt-dlp said
            self.message(f"{action.text}\n{self.errors[-1]}", 8000)
        else:
            self.message(action.text)

    def _show_stats(self, s: Sample):
        mode = "auto" if self.ctl.auto else "fixed"
        line = (
            f"{self._get('height', '?')}p {self._get('video-codec', '?')}\n"
            f"cap {self.ctl.height}p ({mode})  hwdec {self._get('hwdec-current', 'no')}\n"
            f"dropped {s.drops}  buffer {s.cache_duration or 0:.1f}s  "
            f"behind {self.ctl.drift(s):+.1f}s"
        )
        self.message(line, 1500)


# -- embedded video widget ----------------------------------------------------


class VideoWidget(QOpenGLWidget):
    _frame_ready = QtCore.pyqtSignal()
    double_clicked = QtCore.pyqtSignal()

    def __init__(self, player, parent=None):
        super().__init__(parent)
        self.mpv = player
        self.ctx = None
        # Keep a reference: ctypes callbacks die with their Python object.
        self._proc_addr = mpv.MpvGlGetProcAddressFn(self._get_proc_address)
        self._frame_ready.connect(self.update)

    @staticmethod
    def _get_proc_address(_ctx, name):
        gl = QtGui.QOpenGLContext.currentContext()
        if gl is None:
            return 0
        addr = gl.getProcAddress(QtCore.QByteArray(name))
        return int(addr) if addr else 0

    def initializeGL(self):
        self.ctx = mpv.MpvRenderContext(
            self.mpv, "opengl", opengl_init_params={"get_proc_address": self._proc_addr}
        )
        # Called from an mpv thread; the signal hops to the GUI thread.
        self.ctx.update_cb = self._frame_ready.emit

    def paintGL(self):
        if self.ctx is None:
            return
        ratio = self.devicePixelRatioF()
        self.ctx.render(
            flip_y=True,
            opengl_fbo={
                "w": int(self.width() * ratio),
                "h": int(self.height() * ratio),
                "fbo": self.defaultFramebufferObject(),
            },
        )

    def release(self):
        if self.ctx is not None:
            self.makeCurrent()
            self.ctx.free()
            self.ctx = None
            self.doneCurrent()

    def mouseDoubleClickEvent(self, event):
        self.double_clicked.emit()


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, session: Session):
        super().__init__()
        self.session = session
        self.setWindowTitle("Goatmas Player")
        self.resize(1280, 720)
        self.video = VideoWidget(session.mpv, self)
        self.setCentralWidget(self.video)
        self.video.double_clicked.connect(self.toggle_fullscreen)
        session.title_changed.connect(
            lambda t: self.setWindowTitle(f"{t} — Goatmas Player" if t else "Goatmas Player")
        )

        s = session
        for keys, fn in [
            (("F", "F11"), self.toggle_fullscreen),
            (("Escape",), self.leave_fullscreen),
            (("Space",), s.toggle_pause),
            (("M",), s.toggle_mute),
            (("Up",), lambda: s.change_volume(5)),
            (("Down",), lambda: s.change_volume(-5)),
            (("R", "F5"), lambda: s.load()),
            (("I",), s.toggle_stats),
            (("U",), self.ask_url),
            (("Q", "Ctrl+Q"), self.close),
        ]:
            for key in keys:
                QShortcut(QtGui.QKeySequence(key), self).activated.connect(fn)

        self._inhibit = None
        self._inhibit_screensaver()

    # -- fullscreen

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.leave_fullscreen()
        else:
            self.showFullScreen()
            self.video.setCursor(BLANK_CURSOR)

    def leave_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.video.unsetCursor()

    # -- menu

    def contextMenuEvent(self, event):
        s = self.session
        menu = QtWidgets.QMenu(self)
        menu.addAction("Fullscreen\tF", self.toggle_fullscreen)
        menu.addAction("Pause / resume\tSpace", s.toggle_pause)
        menu.addAction("Reload at live edge\tR", lambda: s.load())
        quality = menu.addMenu("Quality")
        choices = [(None, f"Automatic (up to {s.ctl.ceiling}p)")]
        choices += [(h, f"{h}p") for h in LADDER]
        for height, label in choices:
            act = QAction(label, quality)
            act.setCheckable(True)
            act.setChecked(
                s.ctl.auto if height is None else (not s.ctl.auto and s.ctl.height == height)
            )
            act.triggered.connect(lambda _=False, h=height: s.set_quality(h))
            quality.addAction(act)
        menu.addAction("Mute\tM", s.toggle_mute)
        menu.addAction("Stats\tI", s.toggle_stats)
        menu.addSeparator()
        menu.addAction("Change stream URL…\tU", self.ask_url)
        menu.addAction("Quit\tQ", self.close)
        menu.exec(event.globalPos()) if QT == 6 else menu.exec_(event.globalPos())

    def ask_url(self):
        url = ask_url(self, self.session.url)
        if url:
            self.session.set_url(url)

    # -- housekeeping

    def _inhibit_screensaver(self):
        """Ask the desktop not to blank the screen (freedesktop, as KDE uses)."""
        try:
            QtDBus = __import__(f"PyQt{QT}.QtDBus", fromlist=["QtDBus"])
            bus = QtDBus.QDBusConnection.sessionBus()
            if not bus.isConnected():
                return
            iface = QtDBus.QDBusInterface(
                "org.freedesktop.ScreenSaver",
                "/ScreenSaver",
                "org.freedesktop.ScreenSaver",
                bus,
            )
            iface.call("Inhibit", APP_NAME, "Playing a livestream")
            self._inhibit = iface  # released when the connection goes away
        except Exception as e:
            print(f"screensaver inhibit unavailable: {e}", file=sys.stderr)

    def closeEvent(self, event):
        self.session.stop()
        self.video.release()
        self.session.mpv.terminate()
        event.accept()


def ask_url(parent, current=""):
    url, ok = QtWidgets.QInputDialog.getText(
        parent,
        "Goatmas Player",
        "Livestream URL:",
        QtWidgets.QLineEdit.EchoMode.Normal if QT == 6 else QtWidgets.QLineEdit.Normal,
        current,
    )
    return url.strip() if ok else ""


# -- entry point --------------------------------------------------------------


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    app = QtWidgets.QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName("Goatmas Player")
    app.setDesktopFileName(APP_NAME)
    # Qt resets the locale; libmpv refuses to start unless numbers use "C".
    locale.setlocale(locale.LC_NUMERIC, "C")

    url = args.url or load_saved_url()
    if not url:
        url = ask_url(None)
        if not url:
            return 1
    if url != load_saved_url():
        save_url(url)

    errors = []
    player = create_mpv(args, errors)
    session = Session(player, args, url, errors)

    if args.detached:
        app.setQuitOnLastWindowClosed(False)
        session.finished.connect(app.quit)
        session.start()
    else:
        window = MainWindow(session)
        if args.fullscreen:
            window.toggle_fullscreen()
        else:
            window.show()
        session.start()

    return app.exec() if QT == 6 else app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
