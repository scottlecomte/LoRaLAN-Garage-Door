# Safety-beam decoder for GPIO17 (black wire, after the 10k/10k divider).
#
# These LiftMaster/Chamberlain photo-eyes send a pulse train when the beam
# is clear. When the beam is blocked the line does not necessarily go fully
# quiet: bench logs still showed sparse bursts (about 1-15 edges
# between uplinks a few seconds apart) instead of a dead pin. A raw high/low
# read therefore must not be treated as the obstruction state, and a single
# pair of edges must not count as "clear."
#
# Each window is scored by edge count:
#   edges >= clear_min_edges  -> a clear window
#   fewer edges               -> a low window
# State changes only after clear_windows / block_windows in a row
# (hysteresis). Sampling gaps (for example a blocking LoRa TX) are not
# counted as quiet time. This module has no machine/UART imports so it can
# be unit-tested on CPython.

def _ticks_diff(a, b):
    try:
        import time
        if hasattr(time, "ticks_diff"):
            return time.ticks_diff(a, b)
    except Exception:
        pass
    return a - b


class ObstBeam:
    CLEAR = 0
    BLOCKED = 1

    def __init__(self, pin, window_ms=500, clear_min_edges=80,
                 clear_windows=2, block_windows=2, counter=None):
        self.pin = pin
        # counter: optional object with .count, incremented by a pin interrupt on
        # both edges (IrqEdgeCounter). When set, edges come from it instead of
        # polling pin.value(), which misses the beam's ~0.3 ms low pulses.
        self.counter = counter
        self._last_count = None
        self.window_ms = int(window_ms)
        self.clear_min_edges = int(clear_min_edges)
        self.clear_windows = int(clear_windows)
        self.block_windows = int(block_windows)
        self.raw = None
        self.state = None
        self.edge_count = 0
        self.last_window_edges = 0
        self.last_window_hz = 0.0
        self._last_level = None
        self._window_edges = 0
        self._window_start = None
        self._last_poll = None
        self._clear_streak = 0
        self._block_streak = 0
        self._rate_edges = 0
        self._rate_t0 = None

    def settle_ms(self):
        """How long to poll at boot before the first state is trustworthy."""
        n = self.clear_windows
        if self.block_windows > n:
            n = self.block_windows
        return self.window_ms * n

    def pop_rate(self, now_ms):
        """Edges and Hz since the last call (or since the first poll). Resets the counter."""
        if self._rate_t0 is None:
            self._rate_t0 = now_ms
            return 0, 0.0
        dt = _ticks_diff(now_ms, self._rate_t0)
        edges = self._rate_edges
        self._rate_edges = 0
        self._rate_t0 = now_ms
        if dt <= 0:
            return edges, 0.0
        return edges, 1000.0 * edges / dt

    def poll(self, now_ms):
        """Sample the pin. Return ('obst_hw', 0|1) on first decision or change."""
        if self._window_start is None:
            self._window_start = now_ms
            self._rate_t0 = now_ms
        # A long gap means we were not sampling (radio TX, etc.). Do not
        # treat the missed time as a quiet, blocked window.
        # With an interrupt counter no edges are lost during a gap, so keep them.
        if (self.counter is None and self._last_poll is not None
                and _ticks_diff(now_ms, self._last_poll) > self.window_ms):
            self._window_start = now_ms
            self._window_edges = 0
        self._last_poll = now_ms

        if self.counter is not None:
            c = self.counter.count
            if self._last_count is None:
                self._last_count = c
            n = c - self._last_count
            self._last_count = c
            if n > 0:
                self.edge_count += n
                self._window_edges += n
                self._rate_edges += n
            if self.pin is not None:
                self.raw = self.pin.value()
        else:
            raw = self.pin.value()
            self.raw = raw
            if self._last_level is None:
                self._last_level = raw
            elif raw != self._last_level:
                self._last_level = raw
                self.edge_count += 1
                self._window_edges += 1
                self._rate_edges += 1

        ev = None
        if _ticks_diff(now_ms, self._window_start) >= self.window_ms:
            ev = self._close_window(now_ms)
        return ev

    def _close_window(self, now_ms):
        edges = self._window_edges
        dt = _ticks_diff(now_ms, self._window_start)
        self.last_window_edges = edges
        self.last_window_hz = (1000.0 * edges / dt) if dt > 0 else 0.0
        self._window_start = now_ms
        self._window_edges = 0
        if edges >= self.clear_min_edges:
            self._clear_streak += 1
            self._block_streak = 0
            if self._clear_streak >= self.clear_windows:
                return self._set(self.CLEAR)
        else:
            self._block_streak += 1
            self._clear_streak = 0
            if self._block_streak >= self.block_windows:
                return self._set(self.BLOCKED)
        return None

    def _set(self, new):
        if new != self.state:
            self.state = new
            return ("obst_hw", new)
        return None


class IrqEdgeCounter:
    """Counts edges on the obstruction pin with a pin interrupt (both edges).
    Input only; never drives the pin."""

    def __init__(self, pin_no):
        from machine import Pin
        self.count = 0
        self.pin = Pin(pin_no, Pin.IN)
        self.pin.irq(trigger=Pin.IRQ_RISING | Pin.IRQ_FALLING, handler=self._isr)

    def _isr(self, _pin):
        self.count += 1
