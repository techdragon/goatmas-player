import unittest

from goatmas_player.controller import Controller, Sample


class Sim:
    """Feeds a Controller one sample per second of simulated playback."""

    def __init__(self, **kw):
        self.ctl = Controller(**kw)
        self.now = 0.0
        self.pos = 100.0
        self.drops = 0
        self.cache = 10.0
        self.log = []
        self.ctl.on_load(self.now)

    def step(self, secs=1, speed=1.0, drop_rate=0.0, buffering=False, paused=False,
             idle=False, loading=False):
        out = []
        for _ in range(secs):
            self.now += 1.0
            if not (buffering or paused or idle or loading):
                self.pos += speed
                self.drops += int(30 * drop_rate)
            sample = Sample(
                now=self.now,
                time_pos=None if (loading or idle) else self.pos,
                cache_duration=self.cache,
                drops=self.drops,
                fps=30.0,
                buffering=buffering,
                paused=paused,
                idle=idle,
            )
            for a in self.ctl.tick(sample):
                out.append(a)
                if a.kind == "reload":
                    self.ctl.on_load(self.now)
                    self.drops = 0
                elif a.kind == "seek":
                    self.pos += a.value
        self.log += out
        return out

    def kinds(self, actions):
        return [a.kind for a in actions]


class ControllerTest(unittest.TestCase):
    def test_healthy_playback_at_ceiling_does_nothing(self):
        sim = Sim()
        self.assertEqual(sim.step(900), [])
        self.assertEqual(sim.ctl.height, 720)

    def test_sustained_frame_drops_step_down(self):
        sim = Sim()
        sim.step(20)
        out = sim.step(15, drop_rate=0.3)
        self.assertEqual(sim.kinds(out), ["reload"])
        self.assertEqual(sim.ctl.height, 480)

    def test_startup_drops_are_ignored(self):
        sim = Sim()
        sim.step(10, drop_rate=0.5)
        self.assertEqual(sim.step(60), [])
        self.assertEqual(sim.ctl.height, 720)

    def test_light_drops_are_tolerated(self):
        sim = Sim()
        self.assertEqual(sim.step(300, drop_rate=0.04), [])

    def test_repeated_rebuffering_steps_down(self):
        sim = Sim()
        sim.step(20)
        for _ in range(3):
            sim.step(2, buffering=True)
            sim.step(10)
        self.assertEqual(sim.ctl.height, 480)

    def test_drift_is_recovered_by_skipping_ahead(self):
        sim = Sim()
        sim.step(20)
        sim.cache = 20.0
        sim.step(10, buffering=True)  # one long stall: 10s behind
        out = sim.step(2)
        self.assertEqual(sim.kinds(out), ["seek"])
        self.assertAlmostEqual(out[0].value, 10.0, delta=1.0)
        self.assertEqual(sim.ctl.height, 720)
        self.assertEqual(sim.step(60), [])

    def test_pause_then_resume_catches_up_without_penalty(self):
        sim = Sim()
        sim.step(20)
        sim.cache = 30.0
        for _ in range(4):  # would trip the "keeps falling behind" limit
            sim.step(15, paused=True)
            out = sim.step(6)
            self.assertEqual(sim.kinds(out), ["seek"])
        self.assertEqual(sim.ctl.height, 720)

    def test_long_pause_with_empty_buffer_reloads(self):
        sim = Sim()
        sim.step(20)
        sim.cache = 1.0
        sim.step(120, paused=True)
        out = sim.step(2)
        self.assertEqual(sim.kinds(out), ["reload"])
        self.assertEqual(sim.ctl.height, 720)

    def test_slow_playback_keeps_skipping_then_steps_down(self):
        sim = Sim()
        sim.step(20)
        sim.cache = 30.0
        out = sim.step(150, speed=0.8)
        self.assertEqual(sim.kinds(out).count("seek"), 2)
        self.assertEqual(sim.kinds(out)[-1], "reload")
        self.assertEqual(sim.ctl.height, 480)

    def test_stall_reloads(self):
        sim = Sim()
        sim.step(20)
        out = sim.step(25, buffering=True)
        self.assertIn("reload", sim.kinds(out))

    def test_failed_start_retries_with_backoff(self):
        sim = Sim()
        out = sim.step(60, idle=True)
        reloads = [a for a in out if a.kind == "reload"]
        self.assertGreaterEqual(len(reloads), 2)
        self.assertLessEqual(len(reloads), 4)
        while "reload" not in sim.kinds(sim.step(1, idle=True)):
            pass
        sim.step(5, loading=True)
        sim.step(5)
        self.assertEqual(sim.step(60), [])

    def test_steps_back_up_after_stable_period_and_backs_off(self):
        sim = Sim()
        sim.step(20)
        sim.step(15, drop_rate=0.3)
        self.assertEqual(sim.ctl.height, 480)
        # 720p is locked out for 10 minutes even though playback is clean.
        sim.step(400)
        self.assertEqual(sim.ctl.height, 480)
        sim.step(300)
        self.assertEqual(sim.ctl.height, 720)
        # It fails again: the lock-out doubles.
        sim.step(20)
        sim.step(15, drop_rate=0.3)
        self.assertEqual(sim.ctl.height, 480)
        sim.step(900)
        self.assertEqual(sim.ctl.height, 480)
        sim.step(400)
        self.assertEqual(sim.ctl.height, 720)

    def test_never_exceeds_ceiling(self):
        sim = Sim(height=480, ceiling=480)
        sim.step(3000)
        self.assertEqual(sim.ctl.height, 480)

    def test_manual_quality_is_never_changed(self):
        sim = Sim()
        sim.ctl.set_manual(1080)
        sim.step(20)
        sim.step(120, drop_rate=0.5)
        self.assertEqual(sim.ctl.height, 1080)

    def test_lowest_rung_reports_instead_of_looping(self):
        sim = Sim(height=144, ceiling=144)
        sim.step(20)
        out = sim.step(15, drop_rate=0.5)
        self.assertEqual(sim.kinds(out), ["message"])


if __name__ == "__main__":
    unittest.main()
