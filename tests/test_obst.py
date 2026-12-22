import sys, os, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import obst


class FakePin:
    def __init__(self, level=0):
        self.level = level

    def value(self):
        return self.level


def make(pin, **kw):
    defaults = dict(window_ms=500, clear_min_edges=80, clear_windows=2, block_windows=2)
    defaults.update(kw)
    return obst.ObstBeam(pin, **defaults)


def pump(beam, pin, t0, duration_ms, period_ms=None, step_ms=1):
    """Advance time, optionally toggling pin every period_ms/2 (full period = period_ms)."""
    events = []
    t = t0
    end = t0 + duration_ms
    while t <= end:
        if period_ms:
            half = period_ms // 2
            pin.level = 1 if ((t - t0) // half) % 2 == 0 else 0
        ev = beam.poll(t)
        if ev:
            events.append((t, ev))
        t += step_ms
    return events


class ObstBeamTests(unittest.TestCase):
    def test_steady_high_is_blocked_after_hysteresis(self):
        pin = FakePin(1)
        b = make(pin)
        events = pump(b, pin, 0, 1000)
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
        self.assertEqual(events, [(1000, ("obst_hw", 1))])
        self.assertEqual(b.raw, 1)
        self.assertEqual(b.edge_count, 0)

    def test_steady_low_is_blocked_after_hysteresis(self):
        pin = FakePin(0)
        b = make(pin)
        events = pump(b, pin, 0, 1000)
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
        self.assertEqual(events, [(1000, ("obst_hw", 1))])

    def test_first_low_window_is_not_yet_blocked(self):
        pin = FakePin(0)
        b = make(pin)
        events = pump(b, pin, 0, 500)
        self.assertIsNone(b.state)
        self.assertEqual(events, [])

    def test_pulse_train_is_clear_after_two_windows(self):
        # 100 Hz square wave: 100 edges / 500 ms, above the 80-edge cutoff
        pin = FakePin(0)
        b = make(pin)
        events = pump(b, pin, 0, 1000, period_ms=10)
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][1], ("obst_hw", 0))
        self.assertGreaterEqual(events[0][0], 1000)
        self.assertGreaterEqual(b.edge_count, 16)

    def test_single_glitch_does_not_count_as_clear(self):
        pin = FakePin(0)
        b = make(pin)
        b.poll(0)
        pin.level = 1
        self.assertIsNone(b.poll(10))
        events = pump(b, pin, 11, 1500)
        self.assertEqual([e[1] for e in events], [("obst_hw", 1)])
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)

    def test_blocked_burst_below_rate_stays_blocked(self):
        # 15 edges spread over 2 s, like the ragged blocked log: not 80 in 500 ms
        pin = FakePin(0)
        b = make(pin)
        pump(b, pin, 0, 1000)
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
        ev = []
        t = 1001
        for i in range(15):
            pin.level ^= 1
            ev.extend((t, e) for e in [b.poll(t)] if e)
            t += 1
            ev.extend((t, e) for e in [b.poll(t)] if e)
            t += 130  # ~15 edges / 2 s
        # continue quiet to close windows
        ev.extend(pump(b, pin, t, 1000))
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
        self.assertEqual(ev, [])

    def test_short_clear_burst_needs_two_windows(self):
        # 15 tight edges in 200 ms, then quiet: one high window, then low windows
        pin = FakePin(0)
        b = make(pin)
        pump(b, pin, 0, 1000)
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
        ev = pump(b, pin, 1001, 200, period_ms=10)
        ev += pump(b, pin, 1202, 1000)
        self.assertEqual(ev, [])
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)

    def test_clear_then_quiet_becomes_blocked_one_event_each(self):
        pin = FakePin(0)
        b = make(pin)
        ev_clear = pump(b, pin, 0, 1000, period_ms=10)
        self.assertEqual([e[1] for e in ev_clear], [("obst_hw", 0)])
        ev_block = pump(b, pin, 1001, 1000)
        self.assertEqual(len(ev_block), 1)
        self.assertEqual(ev_block[0][1], ("obst_hw", 1))
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
        self.assertIsNone(b.poll(ev_block[0][0] + 50))

    def test_blocked_then_sustained_pulses_become_clear(self):
        pin = FakePin(0)
        b = make(pin)
        pump(b, pin, 0, 1000)
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
        ev = pump(b, pin, 1001, 1000, period_ms=10)
        self.assertEqual([e[1] for e in ev], [("obst_hw", 0)])
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)

    def test_no_event_while_state_holds(self):
        pin = FakePin(0)
        b = make(pin)
        pump(b, pin, 0, 1000, period_ms=10)
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)
        ev = pump(b, pin, 1001, 2000, period_ms=10)
        self.assertEqual(ev, [])

    def test_sampling_gap_is_not_counted_as_blocked(self):
        # Continuous pulses, then a 2 s poll gap (radio TX), then pulses again.
        pin = FakePin(0)
        b = make(pin)
        pump(b, pin, 0, 1000, period_ms=10)
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)
        pin.level = 1
        ev = b.poll(1000 + 2000)  # gap > window_ms
        self.assertIsNone(ev)
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)
        ev = pump(b, pin, 3001, 1000, period_ms=10)
        self.assertEqual(ev, [])
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)

    def test_pop_rate_counts_edges_and_resets(self):
        pin = FakePin(0)
        b = make(pin)
        pump(b, pin, 0, 1000, period_ms=10)
        edges, hz = b.pop_rate(1000)
        # 10 ms period => 2 edges / 10 ms => ~200 edges / s, ~200 in 1 s
        self.assertGreaterEqual(edges, 180)
        self.assertGreater(hz, 150)
        edges2, hz2 = b.pop_rate(1000)
        self.assertEqual(edges2, 0)
        self.assertEqual(hz2, 0.0)

    def test_settle_ms(self):
        pin = FakePin(0)
        b = make(pin, window_ms=500, clear_windows=2, block_windows=3)
        self.assertEqual(b.settle_ms(), 1500)


if __name__ == "__main__":
    unittest.main()


class FakeCounter:
    def __init__(self):
        self.count = 0


def pump_irq(beam, counter, t0, duration_ms, edges_per_s, step_ms=5, poll=True):
    """Advance time, adding interrupt edges at edges_per_s. poll=False simulates a stalled loop."""
    events = []
    t = t0
    end = t0 + duration_ms
    acc = 0.0
    while t <= end:
        acc += edges_per_s * step_ms / 1000.0
        whole = int(acc)
        counter.count += whole
        acc -= whole
        if poll:
            ev = beam.poll(t)
            if ev:
                events.append((t, ev))
        t += step_ms
    if not poll:
        ev = beam.poll(end)
        if ev:
            events.append((end, ev))
    return events


class IrqObstBeamTests(unittest.TestCase):
    def make(self):
        c = FakeCounter()
        return obst.ObstBeam(FakePin(1), clear_min_edges=40, counter=c), c

    def test_clear_rate_156_per_s_is_clear(self):
        b, c = self.make()
        ev = pump_irq(b, c, 0, 2000, 156)
        self.assertEqual([e[1] for e in ev], [("obst_hw", 0)])
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)
        self.assertGreater(b.last_window_hz, 140)

    def test_measured_low_clear_rate_not_clear_with_old_threshold(self):
        # 156/s = 78 edges per 500 ms: below the old 80 threshold
        c = FakeCounter()
        b = obst.ObstBeam(FakePin(1), clear_min_edges=80, counter=c)
        pump_irq(b, c, 0, 3000, 156)
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)

    def test_blocked_sparse_bursts_stay_blocked(self):
        b, c = self.make()
        pump_irq(b, c, 0, 2000, 170)
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)
        ev = pump_irq(b, c, 2005, 3000, 6)   # ragged blocked bursts, a few edges/s
        self.assertEqual([e[1] for e in ev], [("obst_hw", 1)])

    def test_narrow_pulses_missed_by_polling_are_counted(self):
        # 0.34 ms pulses at ~80 Hz: a 5 ms poll mostly sees the pin high
        b, c = self.make()
        pump_irq(b, c, 0, 2000, 160)
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)

    def test_loop_stall_keeps_interrupt_edges(self):
        b, c = self.make()
        pump_irq(b, c, 0, 2000, 170)
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)
        pump_irq(b, c, 2005, 1500, 170, poll=False)   # loop blocked > window
        self.assertEqual(b.state, obst.ObstBeam.CLEAR)

    def test_blocked_during_stall_becomes_blocked(self):
        b, c = self.make()
        pump_irq(b, c, 0, 2000, 170)
        pump_irq(b, c, 2005, 1500, 0, poll=False)
        pump_irq(b, c, 3510, 1100, 0)   # keep polling: two low windows in a row
        self.assertEqual(b.state, obst.ObstBeam.BLOCKED)
