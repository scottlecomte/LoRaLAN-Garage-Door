import hmac, hashlib, os, tempfile, unittest
import mp_shim
from mp_shim import FakeUart, advance
import secplus1, auth, proto
from garage import Garage


def mk(sniff=False):
    u = FakeUart()
    sp = secplus1.Secplus1(u, sniff_only=sniff)
    return u, sp

def feed(sp, *bs):
    for b in bs:
        sp.feed(b)
        advance(8)

class Cfg:
    REMOTE_OPEN_ENABLED = True
    REMOTE_CLOSE_ENABLED = True
    MIN_DOOR_CMD_GAP_MS = 3000

class T(unittest.TestCase):
    def test_decode_door(self):
        self.assertEqual(secplus1.decode_door(0x52), "open")
        self.assertEqual(secplus1.decode_door(0x55), "closed")
        self.assertEqual(secplus1.decode_door(0x41), "opening")
        self.assertEqual(secplus1.decode_door(0x51), "closed")
        self.assertEqual(secplus1.decode_door(0xB1), "closed")  # bit 4 set at rest
        self.assertEqual(secplus1.decode_door(0x54), "closing")
        self.assertEqual(secplus1.decode_door(0x50), "stopped")
        self.assertIsNone(secplus1.decode_door(0x53))


    def test_state_needs_two_matching_reads(self):
        u, sp = mk()
        feed(sp, 0x38, 0x55)
        self.assertEqual(sp.door, "unknown")
        feed(sp, 0x38, 0x55)
        self.assertEqual(sp.door, "closed")
        self.assertEqual(sp.pop_events(), [("door", "closed")])

    def test_light_lock_obst(self):
        u, sp = mk()
        for _ in range(2):
            feed(sp, 0x3A, 0x04)   # bit2 set -> light on; bit3 clear -> locked (unverified polarity)
        self.assertEqual((sp.light, sp.lock), (1, None))   # lock always unknown
        for _ in range(2):
            feed(sp, 0x3A, 0x08)
        self.assertEqual((sp.light, sp.lock), (0, None))   # lock always unknown
        feed(sp, 0x39, 0x01)
        self.assertEqual(sp.obst, 1)
        feed(sp, 0x39, 0x00)
        self.assertEqual(sp.obst, 0)

    def test_noise_and_partial_packets(self):
        u, sp = mk()
        feed(sp, 0x00, 0xFF, 0x38)       # noise then a query...
        feed(sp, 0x38, 0x52)             # ...restarted by a new 0x38
        feed(sp, 0x38, 0x52)
        self.assertEqual(sp.door, "open")
        feed(sp, 0x38)
        advance(150)
        sp.service()
        self.assertFalse(sp._reading)    # timed out

    def test_sniff_only_never_transmits(self):
        u, sp = mk(sniff=True)
        feed(sp, 0x38, 0x55, 0x38, 0x55)
        self.assertEqual(sp.door_action("open"), "sniff_only")
        sp._queue(0x30)
        advance(1000); sp.service()
        self.assertEqual(u.written, [])

    def test_open_from_closed_press_release_and_query(self):
        u, sp = mk()
        feed(sp, 0x38, 0x55, 0x38, 0x55)
        advance(500)
        self.assertEqual(sp.door_action("open"), "ok")
        sp.service()
        self.assertEqual(u.written, [b"\x30"])
        self.assertEqual(sp.uart.any(), 0, "own echo must be dropped")
        advance(300); sp.service()
        self.assertEqual(u.written, [b"\x30"])      # release not due yet (500 ms)
        advance(300); sp.service()
        self.assertEqual(u.written[:2], [b"\x30", b"\x31"])
        advance(300); sp.service()
        self.assertEqual(u.written[2], b"\x38")      # status query follows

    def test_noop_and_unknown(self):
        u, sp = mk()
        self.assertEqual(sp.door_action("open"), "state_unknown")
        feed(sp, 0x38, 0x52, 0x38, 0x52)
        self.assertEqual(sp.door_action("open"), "noop")
        self.assertEqual(sp.door_action("toggle"), "ok")

    def test_bus_busy_defers_tx(self):
        u, sp = mk()
        feed(sp, 0x38, 0x55, 0x38, 0x55)
        advance(500)
        sp.door_action("open")
        sp.feed(0x38)               # bus activity right now
        sp.service()
        self.assertEqual(u.written, [])
        advance(150); sp.service()   # partial packet times out (100 ms), then the bus is free
        self.assertEqual(u.written[:1], [b"\x30"])

    def test_light_and_lock_actions(self):
        u, sp = mk()
        self.assertEqual(sp.light_action("on"), "state_unknown")
        for _ in range(2): feed(sp, 0x3A, 0x04)
        self.assertEqual(sp.light_action("on"), "noop")
        self.assertEqual(sp.light_action("off"), "ok")
        advance(500); sp.service()
        self.assertEqual(u.written, [b"\x32"])
        self.assertEqual(sp.lock_action("lock"), "state_unknown")  # lock never known

    def test_garage_policy(self):
        u, sp = mk()
        feed(sp, 0x38, 0x52, 0x38, 0x52)
        class C(Cfg): REMOTE_CLOSE_ENABLED = False
        g = Garage(sp, C)
        self.assertEqual(g.execute("close"), "disabled")
        self.assertEqual(g.execute("toggle"), "disabled")
        self.assertEqual(g.execute("nonsense"), "bad_cmd")
        g2 = Garage(sp, Cfg)
        self.assertEqual(g2.execute("close"), "ok")
        advance(100)
        self.assertEqual(g2.execute("close"), "busy")

    def test_auth_matches_stdlib_hmac(self):
        key = bytes(range(32))
        for msg in (b"", b"9|1|open", b"x" * 200):
            self.assertEqual(auth.hmac_sha256(key, msg), hmac.new(key, msg, hashlib.sha256).digest())
        self.assertEqual(auth.hmac_sha256(b"k" * 100, b"m"), hmac.new(b"k" * 100, b"m", hashlib.sha256).digest())
        mac = auth.make_mac(key, 9, 42, "open")
        self.assertEqual(mac, hmac.new(key, b"9|42|open", hashlib.sha256).digest()[:8].hex())

    def test_auth_counter(self):
        key = b"k" * 32
        d = tempfile.mkdtemp(); f = os.path.join(d, "ctr.txt")
        a = auth.Auth(key, 9, f)
        m5 = auth.make_mac(key, 9, 5, "open")
        self.assertEqual(a.check(5, "open", m5), "ok")
        self.assertEqual(a.check(5, "close", m5), "bad_mac")      # cmd is covered by the mac
        self.assertEqual(a.check(6, "open", m5), "bad_mac")        # so is the counter
        a.accept(5)
        self.assertEqual(auth.Auth(key, 9, f).last_ctr, 5)         # persisted
        self.assertEqual(a.check(5, "open", m5), "dup")
        m4 = auth.make_mac(key, 9, 4, "open")
        self.assertEqual(a.check(4, "open", m4), "stale")
        self.assertEqual(a.check(7, "open", None), "bad_mac")
        other = auth.make_mac(key, 10, 9, "open")                   # other node's mac
        self.assertEqual(a.check(9, "open", other), "bad_mac")

    def test_proto(self):
        self.assertEqual(proto.loads(b'{"t":"cmd","c":"open"}')["c"], "open")
        self.assertIsNone(proto.loads(b"\xff\xfe"))
        self.assertIsNone(proto.loads(b"[1]"))
        s = proto.dumps({"type": "Garage", "node": 9, "door": "closed"})
        self.assertNotIn(" ", s)
        self.assertLess(len(s), 251)

if __name__ == "__main__":
    unittest.main()


class FakeWlan:
    def __init__(self, connect_after=None, fail=False):
        self._active = False
        self._connected = False
        self.connected_after = connect_after
        self.connects = 0
        self.fail = fail
        self._ticks = 0

    def active(self, v=None):
        if v is not None:
            self._active = v
        return self._active

    def isconnected(self):
        if self.fail:
            raise RuntimeError("wlan down")
        if self.connected_after is not None and self.connects and mp_shim.clock.now >= self.connected_after:
            self._connected = True
        return self._connected

    def connect(self, ssid, password):
        assert ssid and password
        self.connects += 1

    def ifconfig(self):
        return (TEST_WIFI_IP, "255.255.255.0", TEST_WIFI_GATEWAY, "1.1.1.1")


TEST_WIFI_SSID = "TEST_WIFI_SSID"
TEST_WIFI_IP = "192.0.2.99"
TEST_WIFI_GATEWAY = "192.0.2.1"


class WifiTests(unittest.TestCase):
    def test_missing_secrets_does_not_block(self):
        import wifi
        logs = []
        w = wifi.Wifi("", "", enabled=True, timeout_ms=1000, log=lambda *a: logs.append(a))
        w.begin()
        self.assertTrue(w._gave_up)
        self.assertFalse(w.webrepl_on)

    def test_disabled_skips(self):
        import wifi
        logs = []
        w = wifi.Wifi(TEST_WIFI_SSID, "x", enabled=False, log=lambda *a: logs.append(a))
        w.begin()
        self.assertIsNone(w.wlan)

    def test_timeout_then_continue(self):
        import wifi, sys, types
        net = types.ModuleType("network")
        fw = FakeWlan(connect_after=None)
        net.STA_IF = 0
        net.WLAN = lambda *_: fw
        sys.modules["network"] = net
        logs = []
        w = wifi.Wifi(TEST_WIFI_SSID, "secret", enabled=True, timeout_ms=500, log=lambda *a: logs.append(" ".join(map(str, a))))
        w.begin()
        self.assertEqual(fw.connects, 1)
        self.assertFalse(w.webrepl_on)
        advance(600)
        w.service()
        self.assertTrue(w._gave_up)
        self.assertIsNone(w.ip)
        self.assertTrue(any("timeout" in x for x in logs))

    def test_connects_and_starts_webrepl(self):
        import wifi, sys, types
        net = types.ModuleType("network")
        fw = FakeWlan(connect_after=mp_shim.clock.now + 100)
        net.STA_IF = 0
        net.WLAN = lambda *_: fw
        wr_mod = types.ModuleType("webrepl")
        wr_mod.started = []
        wr_mod.start = lambda password=None: wr_mod.started.append(password)
        sys.modules["network"] = net
        sys.modules["webrepl"] = wr_mod
        logs = []
        w = wifi.Wifi(TEST_WIFI_SSID, "secret", "pw8chars", enabled=True, timeout_ms=2000, log=lambda *a: logs.append(" ".join(map(str, a))))
        w.begin()
        w.service()  # not yet
        self.assertFalse(w.webrepl_on)
        advance(150)
        w.service()
        self.assertEqual(w.ip, TEST_WIFI_IP)
        self.assertTrue(w.webrepl_on)
        self.assertEqual(wr_mod.started, ["pw8chars"])
        self.assertTrue(any(TEST_WIFI_IP in x for x in logs))


class _FakeStream:
    def __init__(self, name):
        self.name = name
        self.deinit_calls = 0

    def __repr__(self):
        return self.name

    def deinit(self):
        self.deinit_calls += 1


class BusSafeTests(unittest.TestCase):
    def setUp(self):
        import sys
        self._saved = {k: sys.modules.get(k) for k in ("os", "machine")}

    def tearDown(self):
        import sys
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    def _install(self, slots, uart_deinit=None):
        import sys, types, bus_safe
        self.slots = list(slots)
        os_mod = types.ModuleType("os")

        def dupterm(stream=None, index=0):
            prev = self.slots[index] if index < len(self.slots) else None
            while len(self.slots) <= index:
                self.slots.append(None)
            self.slots[index] = stream
            return prev

        os_mod.dupterm = dupterm
        pin_log = []

        class Pin:
            IN = 1
            OUT = 2

            def __init__(self, n, mode=None, value=None):
                pin_log.append((n, mode, value))

        class UART:
            def __init__(self, uart_id, **kwargs):
                self.id = uart_id

            def deinit(self):
                if uart_deinit:
                    uart_deinit()

        mach = types.ModuleType("machine")
        mach.Pin = Pin
        mach.UART = UART
        sys.modules["os"] = os_mod
        sys.modules["machine"] = mach
        return bus_safe, pin_log

    def test_hold_bus_safe_sets_rx_and_obst_inputs(self):
        bus_safe, pin_log = self._install([None])
        bus_safe.hold_bus_safe(tx_pin=41, rx_pin=42, obst_pin=17, dry_pin=4)
        self.assertIn((41, 2, 0), pin_log)
        self.assertIn((42, 1, None), pin_log)
        self.assertIn((17, 1, None), pin_log)
        self.assertIn((4, 2, 0), pin_log)

    def test_hold_dry_contact_off_only_drives_dry_low(self):
        deinited = []
        bus_safe, pin_log = self._install([None], uart_deinit=lambda: deinited.append(0))
        bus_safe.hold_dry_contact_off(4)
        self.assertEqual(pin_log, [(4, 2, 0)])
        self.assertEqual(deinited, [])

    def test_hold_bus_safe_on_new_pins_leaves_uart0_alone(self):
        usb = _FakeStream("USB_VCP")
        uart = _FakeStream("UART(0)")
        deinited = []
        bus_safe, pin_log = self._install([usb, uart], uart_deinit=lambda: deinited.append(0))
        bus_safe.hold_bus_safe(tx_pin=41, rx_pin=42, obst_pin=17)
        self.assertEqual(deinited, [])
        self.assertEqual(uart.deinit_calls, 0)
        self.assertIs(self.slots[0], usb)
        self.assertIs(self.slots[1], uart)
        self.assertIn((41, 2, 0), pin_log)

    def test_hold_tx_off_only_drives_tx_low(self):
        deinited = []
        bus_safe, pin_log = self._install([None], uart_deinit=lambda: deinited.append(0))
        bus_safe.hold_tx_off(41)
        self.assertEqual(pin_log, [(41, 2, 0)])
        self.assertEqual(deinited, [])
