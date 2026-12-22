# Security+ 1.0 wired-bus driver for LiftMaster/Chamberlain purple-button openers.
#
# Protocol facts (byte values, 2-byte request/response packets, status bit
# layout, press/release timing, panel 0x37 handling, "two matching status
# reads" rule) come from ratgdo/esphome-ratgdo secplus1.cpp (GPL-2.0).
# Licensed under GPL-2.0 (see LICENSE).
#
# Wire: 1200 baud 8E1 on the RED wire, half duplex, 12 V idle-high bus. The
# board level-shifts with Q2 (RX) and Q1 (TX) which both INVERT, so the ESP32
# UART runs with invert=INV_TX|INV_RX and idles low on the TX pin (Q1 off).
#
# Bus bytes (all 0x30..0x3A are commands/queries):
#   0x30/0x31 door button press/release     0x32/0x33 light press/release
#   0x34/0x35 lock press/release            0x37 panel asks "status?" (some panels)
#   0x38 door status query  -> opener answers 1 byte (low 3 bits = state)
#   0x39 obstruction query  -> 0 = clear
#   0x3A light/lock query   -> bit2 = light on. On this opener/panel the lock is
#                             not observable on the bus (the 0x3A reply stayed
#                             0x59, bit3 = 1, with the lock ON and OFF, and no 0x34/0x35),
#                             so lock is always reported as unknown (None).

import time

DOOR_PRESS = 0x30
DOOR_RELEASE = 0x31
LIGHT_PRESS = 0x32
LIGHT_RELEASE = 0x33
LOCK_PRESS = 0x34
LOCK_RELEASE = 0x35
QUERY_0x37 = 0x37
QUERY_DOOR = 0x38
QUERY_OBST = 0x39
QUERY_OTHER = 0x3A

_QUERIES = (0x38, 0x39, 0x3A)


def make_uart(tx, rx, uart_id=1):
    """UART for the wire. Only call this when TX is allowed to idle (Q1 off).

    Holds the TX pin low, then attaches UART1 (inverted, idle-low) to
    GPIO41/42. Does not unmap UART0.
    """
    try:
        import bus_safe
        bus_safe.hold_tx_off(tx)
    except Exception:
        pass
    from machine import UART

    return UART(
        uart_id,
        baudrate=1200,
        bits=8,
        parity=0,  # even
        stop=1,
        tx=tx,
        rx=rx,
        rxbuf=512,
        timeout=0,
        invert=UART.INV_TX | UART.INV_RX,
    )


def decode_door(resp):
    """Door state name from a 0x38 response byte, or None."""
    val = resp & 0x7
    if val == 0x2:
        return "open"
    if val == 0x5:
        return "closed"
    if val == 0x0 or val == 0x6:
        return "stopped"
    if val == 0x1:
        return "closed" if (resp & 0x10) else "opening"
    if val == 0x4:
        return "closing"
    return None


class Secplus1:
    def __init__(self, uart, sniff_only=True, active_poll_ms=0, log=None):
        self.uart = uart
        self.sniff_only = sniff_only
        self.active_poll_ms = active_poll_ms
        self._log = log or (lambda *a: None)

        # confirmed state (None / "unknown" until seen)
        self.door = "unknown"
        self.light = None   # 0/1
        self.lock = None    # always unknown: lock not observable on this bus
        self.obst = None    # 1 = obstructed
        self.panel_0x37 = False
        self.door_moving = False

        self._maybe_door = None
        self._maybe_light = None
        self._reading = False
        self._req = 0
        now = time.ticks_ms()
        self._last_rx = now
        self._last_tx = now
        self._last_query = now
        self._last_poll = now
        self._txq = []       # [(due_ms, byte)], soonest first
        self._once = None    # (callback, expires_ms): next door-state sighting
        self._events = []    # (name, value) changes since last pop_events()
        self.rx_bytes = 0

        # TX safety options. All default to the original behaviour.
        self.tx_allow = None        # None = any byte; else a tuple of bytes allowed on the wire
        self.require_poll_gap = False  # True: send only in the gap after a panel query/response
        self.gap_min_ms = 50        # bus idle at least this long after the response
        self.gap_max_ms = 150       # ...and no later than this (the panel polls ~every 250 ms)
        self.release_force_ms = 1000  # a release byte overdue this long goes out on idle bus alone
        self.tx_stuck_ms = 600      # a byte not finished in this time = stuck line -> fault
        self.tx_dead = False        # set after a TX fault: no TX until reboot
        self.tx_log = []            # last few (byte, echo bytes) sent
        self._pair_end_ms = None    # when the last query/response pair completed
        self._fault_cb = None       # called with the exception on a TX fault

    # ----------------------------------------------------------------- service
    def service(self):
        """Call every loop pass (a few ms). Never blocks longer than ~15 ms."""
        n = self.uart.any()
        if n:
            data = self.uart.read(n)
            if data:
                for b in data:
                    self.feed(b)
        now = time.ticks_ms()
        if self._reading and time.ticks_diff(now, self._last_rx) > 100:
            self._reading = False  # rest of the packet is not coming
        if self._once and time.ticks_diff(now, self._once[1]) >= 0:
            self._once = None
        self._tx_service(now)
        if (
            self.active_poll_ms
            and not self.sniff_only
            and time.ticks_diff(now, self._last_poll) >= self.active_poll_ms
        ):
            self._last_poll = now
            self._queue(QUERY_DOOR, 0)
            self._queue(QUERY_OTHER, 300)
            self._queue(QUERY_OBST, 600)

    def pop_events(self):
        ev = self._events
        self._events = []
        return ev

    def tx_pending(self):
        return bool(self._txq)

    def snapshot(self):
        return {
            "door": self.door,
            "light": self.light,
            "lock": self.lock,
            "obst": self.obst,
        }

    # --------------------------------------------------------------------- RX
    def feed(self, b):
        self._last_rx = time.ticks_ms()
        self.rx_bytes += 1
        if self._reading:
            if 0x30 <= b <= 0x3A:
                self._start(b)  # incomplete packet: restart from this byte
            else:
                self._reading = False
                if self._req in _QUERIES:
                    self._pair_end_ms = self._last_rx
                self._handle(self._req, b)
        else:
            if b < 0x30 or b > 0x3A:
                return
            self._start(b)

    def _start(self, b):
        if b == 0x37 or 0x30 <= b <= 0x35:
            self._reading = False
            self._handle(b, 0)
        else:
            self._reading = True
            self._req = b

    def _set(self, name, value):
        if getattr(self, name) != value:
            setattr(self, name, value)
            self._events.append((name, value))

    def _fire_once(self, state):
        if self._once is None:
            return
        cb = self._once[0]
        self._once = None
        cb(state)  # may arm a new one

    def _handle(self, req, resp):
        if req == DOOR_RELEASE or resp == 0x31:
            return
        if req == QUERY_DOOR:
            state = decode_door(resp)
            if (0x30 <= resp <= 0x3A) or state is None:
                return
            if self._maybe_door != state:
                self._fire_once(state)
            if not self.panel_0x37 and state != self._maybe_door:
                self._maybe_door = state  # wait for a second matching read
            else:
                self._maybe_door = state
                self.door_moving = state in ("opening", "closing")
                self._set("door", state)
        elif req == QUERY_0x37:
            self.panel_0x37 = True
            if self._txq and self._txq[0][1] == LOCK_PRESS and not self.sniff_only:
                self._txq.pop(0)
                self._send_byte(LOCK_PRESS)
                self._queue(LOCK_RELEASE, 3500)
            elif not self.sniff_only:
                now = time.ticks_ms()
                if self.door_moving or time.ticks_diff(now, self._last_query) > 10000:
                    self._send_byte(QUERY_DOOR)
                    self._last_query = now
        elif req == QUERY_OTHER:
            light = (resp >> 2) & 1
            if not self.panel_0x37 and light != self._maybe_light:
                self._maybe_light = light
            else:
                self._maybe_light = light
                self._set("light", light)
            # Lock is not derived from bit 3: it never changes on this opener/panel.
        elif req == QUERY_OBST:
            self._set("obst", 0 if resp == 0 else 1)
        elif req == LIGHT_PRESS:
            # motion sensor or a light button press on the panel
            if self.light == 0:
                self._events.append(("motion", 1))
        elif req == DOOR_PRESS:
            self.door_moving = True

    # --------------------------------------------------------------------- TX
    def _queue(self, byte, delay_ms=0):
        due = time.ticks_add(time.ticks_ms(), delay_ms)
        i = 0
        while i < len(self._txq) and time.ticks_diff(self._txq[i][0], due) <= 0:
            i += 1
        self._txq.insert(i, (due, byte))

    def _gap_ok(self, now, b, due):
        """True when it is our turn: just after a panel query and its response."""
        idle = time.ticks_diff(now, self._last_rx)
        if idle < self.gap_min_ms:
            return False
        if b in (DOOR_RELEASE, LIGHT_RELEASE, LOCK_RELEASE) and \
                time.ticks_diff(now, due) >= self.release_force_ms:
            return True  # never leave a button "pressed": idle bus is enough
        if self._pair_end_ms is None or self._pair_end_ms != self._last_rx:
            return False  # last thing on the bus was not a completed query/response
        return idle <= self.gap_max_ms

    def _tx_service(self, now):
        if not self._txq:
            return
        if self.sniff_only or self.tx_dead:
            self._txq = []
            return
        due, b = self._txq[0]
        if time.ticks_diff(now, due) < 0:
            return
        if time.ticks_diff(now, self._last_tx) < 200:
            return  # never twice in 200 ms
        if time.ticks_diff(now, self._last_rx) < 50 or self._reading:
            return  # bus busy
        if self.require_poll_gap and not self._gap_ok(now, b, due):
            return
        if self.panel_0x37 and b == LOCK_PRESS:
            return  # sent from the 0x37 handler instead
        self._txq.pop(0)
        self._send_byte(b)
        if b == DOOR_PRESS:
            self._queue(DOOR_RELEASE, 500)
        elif b == LIGHT_PRESS:
            self._queue(LIGHT_RELEASE, 500)
        elif b == LOCK_PRESS:
            self._queue(LOCK_RELEASE, 3500)

    def _send_byte(self, b):
        if self.sniff_only or self.tx_dead:
            return
        if self.tx_allow is not None and b not in self.tx_allow:
            self._log("sp1 tx 0x%02X blocked (not allowed)" % b)
            return
        try:
            self.uart.write(bytes((b,)))
            self._last_tx = time.ticks_ms()
            # Stuck-line guard: one byte is 11 bits at 1200 baud = 9.2 ms. If the
            # UART has not finished in tx_stuck_ms, treat the line as stuck.
            txdone = getattr(self.uart, "txdone", None)
            if txdone is not None:
                t0 = time.ticks_ms()
                while not txdone():
                    if time.ticks_diff(time.ticks_ms(), t0) > self.tx_stuck_ms:
                        raise RuntimeError("tx stuck")
                    time.sleep_ms(1)
            echo = b""
            if b not in _QUERIES:
                # The bus is half duplex: we hear our own byte. Keep that echo (for the
                # result report) so it is not mistaken for the wall panel.
                time.sleep_ms(14)
                n = self.uart.any()
                if n:
                    echo = (self.uart.read(n) or b"")[:4]
            self.tx_log.append((b, bytes(echo)))
            if len(self.tx_log) > 6:
                self.tx_log.pop(0)
            self._log("sp1 tx 0x%02X echo %s" % (b, "".join("%02X" % x for x in echo)))
        except Exception as e:
            self.tx_fault(e)

    def tx_fault(self, e=None):
        """Stop all TX until reboot and let the owner drive the TX pin low."""
        self.tx_dead = True
        self.sniff_only = True
        self._txq = []
        self._log("sp1 TX FAULT:", e)
        if self._fault_cb is not None:
            try:
                self._fault_cb(e)
            except Exception:
                pass

    # ---------------------------------------------------------------- actions
    def _toggle_door(self):
        self._queue(DOOR_PRESS, 0)
        if not self.panel_0x37:
            self._queue(QUERY_DOOR, 600)
        if self.door in ("stopped", "open", "closed"):
            self.door_moving = True

    def _toggle_light(self):
        self._queue(LIGHT_PRESS, 0)

    def _toggle_lock(self):
        self._queue(LOCK_PRESS, 0)

    def _on_next_door_state(self, cb):
        self._once = (cb, time.ticks_add(time.ticks_ms(), 2000))

    def door_action(self, action):
        """action: open | close | stop | toggle. Returns 'ok', 'noop' or an error string."""
        if self.sniff_only:
            return "sniff_only"
        if action == "toggle":
            self._toggle_door()
            return "ok"
        s = self.door
        if s == "unknown":
            return "state_unknown"
        if action == "open":
            if s in ("open", "opening"):
                return "noop"
            self._toggle_door()
            if s == "stopped":
                # first toggle starts closing; reverse it, then stop that, as ratgdo does
                def after_closing(st):
                    if st == "closing":
                        self._toggle_door()
                        self._on_next_door_state(after_reverse)

                def after_reverse(st):
                    if st == "stopped":
                        self._toggle_door()

                self._on_next_door_state(after_closing)
            return "ok"
        if action == "close":
            if s in ("closed", "closing"):
                return "noop"
            self._toggle_door()
            if s == "opening":
                def after_stop(st):
                    if st == "stopped":
                        self._toggle_door()

                self._on_next_door_state(after_stop)
            return "ok"
        if action == "stop":
            if s == "opening":
                self._toggle_door()
                return "ok"
            if s == "closing":
                self._toggle_door()  # reverses to opening

                def after_reverse2(st):
                    if st == "opening":
                        self._toggle_door()

                self._on_next_door_state(after_reverse2)
                return "ok"
            return "noop"
        return "bad_action"

    def light_action(self, action):
        if self.sniff_only:
            return "sniff_only"
        if action == "toggle":
            self._toggle_light()
            return "ok"
        if self.light is None:
            return "state_unknown"
        want = 1 if action == "on" else 0
        if self.light == want:
            return "noop"
        self._toggle_light()
        return "ok"

    def lock_action(self, action):
        if self.sniff_only:
            return "sniff_only"
        if action == "toggle":
            self._toggle_lock()
            return "ok"
        if self.lock is None:
            return "state_unknown"
        want = 1 if action == "lock" else 0
        if self.lock == want:
            return "noop"
        self._toggle_lock()
        return "ok"
