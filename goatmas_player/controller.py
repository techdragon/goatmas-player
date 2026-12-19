"""Decides when to skip ahead, reload, or change quality so playback stays live.

Pure logic: no Qt, no mpv. The app feeds it one Sample per second and carries
out the Actions it returns, which keeps all of the policy testable off-device.

Three signals are watched:

* dropped frames  -> the machine cannot decode/render this quality: step down
* rebuffering     -> the network cannot carry this quality: step down
* drift           -> wall-clock time that playback has lost since it started
                     (stalls, pauses). Recovered by skipping ahead inside the
                     buffer, or by reloading when the buffer has nothing newer.
"""

from collections import deque
from dataclasses import dataclass, field
from typing import List, Optional

LADDER = (1080, 720, 480, 360, 240, 144)


@dataclass
class Sample:
    now: float  # monotonic seconds
    time_pos: Optional[float]  # playback position, None while loading
    cache_duration: Optional[float]  # seconds buffered ahead of time_pos
    drops: int  # cumulative dropped frames (decoder + output)
    fps: float
    buffering: bool  # mpv paused itself waiting for data
    paused: bool  # the user paused
    idle: bool  # nothing loaded (load failed or stream ended)


@dataclass
class Action:
    kind: str  # "reload" | "seek" | "message"
    value: float = 0.0  # seconds to skip forward, for "seek"
    text: str = ""


@dataclass
class Tuning:
    grace: float = 15.0  # ignore drops/rebuffers this long after playback starts
    start_timeout: float = 90.0  # no picture this long after a load: retry
    stall_timeout: float = 20.0  # position frozen this long: reload
    drop_window: float = 10.0  # judge the drop ratio over this many seconds
    drop_ratio: float = 0.10  # more than this share of frames dropped: step down
    rebuffer_window: float = 120.0
    rebuffer_limit: int = 3  # this many rebuffers inside the window: step down
    max_drift: float = 8.0  # further behind than this: skip ahead
    keep_buffer: float = 2.0  # buffer to keep when skipping ahead
    reload_drift: float = 30.0  # this far behind with nothing buffered: reload
    settle: float = 4.0  # leave drift alone this long after a skip
    jump_window: float = 300.0
    jump_limit: int = 3  # this many skips inside the window: step down
    upgrade_after: float = 300.0  # trouble-free seconds before trying a step up
    penalty: float = 600.0  # first lock-out for a quality that failed (doubles)
    penalty_max: float = 7200.0
    retry_max: float = 60.0


@dataclass
class Controller:
    height: int = 720
    ceiling: int = 720
    auto: bool = True
    tuning: Tuning = field(default_factory=Tuning)

    def __post_init__(self):
        self._penalty_until = {}
        self._penalty_len = {}
        self._retry_delay = 5.0
        self._retry_at = None
        self.on_load(0.0)

    # -- called by the app -------------------------------------------------

    def on_load(self, now: float) -> None:
        """The app has just (re)started loading the stream."""
        self._load_time = now
        self._started = False
        self._last_pos = None
        self._last_progress = now
        self._anchor = None  # (wall, pos) pair that drift is measured from
        self._settle_until = 0.0
        self._started_at = now
        self._last_trouble = now
        self._was_buffering = False
        self._was_paused = False
        self._forgive_jump = False
        self._drop_samples = deque()
        self._rebuffers = deque()
        self._jumps = deque()

    def set_manual(self, height: int) -> None:
        self.auto = False
        self.height = height

    def set_auto(self) -> None:
        self.auto = True
        self.height = min(self.height, self.ceiling)

    def drift(self, s: Sample) -> float:
        if self._anchor is None or s.time_pos is None:
            return 0.0
        wall, pos = self._anchor
        return (s.now - wall) - (s.time_pos - pos)

    def tick(self, s: Sample) -> List[Action]:
        t = self.tuning

        if self._retry_at is not None:
            if s.now < self._retry_at:
                return []
            self._retry_at = None
            return [Action("reload", text="Retrying…")]

        if not self._started:
            return self._tick_loading(s)

        if s.idle:
            return self._retry(s.now, "Stream ended or failed")

        if s.paused:
            self._was_paused = True
            self._drop_samples.clear()
            self._last_progress = s.now
            return []
        if self._was_paused:
            # Whatever drift built up while paused is the user's doing, not a
            # sign that this quality is too much for the machine.
            self._was_paused = False
            self._forgive_jump = True
            self._last_progress = s.now

        if s.time_pos is not None and s.time_pos != self._last_pos:
            self._last_pos = s.time_pos
            self._last_progress = s.now
        elif s.now - self._last_progress > t.stall_timeout:
            self._trouble(s.now)
            return [Action("reload", text="Playback stalled, reloading")]

        in_grace = s.now - self._started_at < t.grace

        if s.buffering:
            self._drop_samples.clear()
            if not self._was_buffering:
                self._was_buffering = True
                if not in_grace:
                    self._rebuffers.append(s.now)
                    self._trouble(s.now)
            self._prune(self._rebuffers, s.now, t.rebuffer_window)
            if len(self._rebuffers) >= t.rebuffer_limit:
                return self._step_down(s.now, "network can't keep up")
            return []
        self._was_buffering = False

        if not in_grace:
            actions = self._check_drops(s)
            if actions:
                return actions

        actions = self._check_drift(s)
        if actions:
            return actions

        return self._check_upgrade(s.now)

    # -- internals ---------------------------------------------------------

    def _tick_loading(self, s: Sample) -> List[Action]:
        t = self.tuning
        waited = s.now - self._load_time
        if s.paused and not s.idle:
            return []
        if (s.idle and waited > 3.0) or waited > t.start_timeout:
            return self._retry(s.now, "Stream failed to start")
        if s.time_pos is None or s.buffering or s.paused:
            return []
        if self._last_pos is None or s.time_pos == self._last_pos:
            self._last_pos = s.time_pos
            return []
        self._started = True
        self._started_at = s.now
        self._last_trouble = s.now
        self._last_pos = s.time_pos
        self._last_progress = s.now
        self._anchor = (s.now, s.time_pos)
        self._retry_delay = 5.0
        return []

    def _retry(self, now: float, why: str) -> List[Action]:
        delay = self._retry_delay
        self._retry_at = now + delay
        self._retry_delay = min(self.tuning.retry_max, delay * 2)
        self._started = False
        return [Action("message", text=f"{why}. Retrying in {delay:.0f}s")]

    def _trouble(self, now: float) -> None:
        self._last_trouble = now

    @staticmethod
    def _prune(q: deque, now: float, window: float) -> None:
        while q and now - q[0] > window:
            q.popleft()

    def _check_drops(self, s: Sample) -> List[Action]:
        t = self.tuning
        q = self._drop_samples
        if q and s.drops < q[-1][1]:
            q.clear()  # counter reset
        q.append((s.now, s.drops))
        while len(q) > 1 and s.now - q[1][0] >= t.drop_window:
            q.popleft()
        span = s.now - q[0][0]
        if span < t.drop_window:
            return []
        expected = max(1.0, (s.fps or 30.0) * span)
        ratio = (s.drops - q[0][1]) / expected
        if ratio > t.drop_ratio:
            return self._step_down(s.now, f"dropping {ratio:.0%} of frames")
        return []

    def _check_drift(self, s: Sample) -> List[Action]:
        t = self.tuning
        if s.time_pos is None or s.now < self._settle_until:
            return []
        if self._anchor is None:
            self._anchor = (s.now, s.time_pos)
            return []
        drift = self.drift(s)
        if drift < -5.0:
            # Timestamps jumped forward on their own (stream discontinuity).
            self._anchor = (s.now, s.time_pos)
            return []
        if drift <= t.max_drift:
            return []

        forgiven, self._forgive_jump = self._forgive_jump, False
        available = (s.cache_duration or 0.0) - t.keep_buffer
        if available >= 1.0:
            jump = min(drift, available)
            # The anchor stays put: skipping moves time_pos forward, which is
            # what shrinks the drift. A skip that lands short stays counted.
            self._settle_until = s.now + t.settle
            self._last_progress = s.now + t.settle
            if not forgiven:
                self._trouble(s.now)
                self._jumps.append(s.now)
                self._prune(self._jumps, s.now, t.jump_window)
                if len(self._jumps) >= t.jump_limit:
                    return self._step_down(s.now, "keeps falling behind")
            return [Action("seek", value=jump, text=f"Skipping {jump:.0f}s to live")]
        if drift > t.reload_drift:
            if not forgiven:
                self._trouble(s.now)
            return [Action("reload", text="Too far behind live, reloading")]
        return []

    def _step_down(self, now: float, why: str) -> List[Action]:
        self._trouble(now)
        self._drop_samples.clear()
        self._rebuffers.clear()
        self._jumps.clear()
        if not self.auto:
            return []
        lower = [h for h in LADDER if h < self.height]
        if not lower:
            return [Action("message", text=f"Already at {self.height}p and {why}")]
        failed = self.height
        length = self._penalty_len.get(failed, self.tuning.penalty)
        self._penalty_until[failed] = now + length
        self._penalty_len[failed] = min(self.tuning.penalty_max, length * 2)
        self.height = lower[0]
        return [Action("reload", text=f"{failed}p → {self.height}p: {why}")]

    def _check_upgrade(self, now: float) -> List[Action]:
        if not self.auto or now - self._last_trouble < self.tuning.upgrade_after:
            return []
        higher = [h for h in LADDER if self.height < h <= self.ceiling]
        if not higher:
            return []
        target = higher[-1]
        if now < self._penalty_until.get(target, 0.0):
            return []
        old, self.height = self.height, target
        return [Action("reload", text=f"{old}p → {target}p: stable, trying higher")]
