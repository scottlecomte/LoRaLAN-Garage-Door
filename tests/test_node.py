# Exercises main.Node.on_frame (downlink handling) with a fake radio; no hardware.
import sys, types, os, tempfile, unittest, collections
import mp_shim
from mp_shim import FakeUart, advance
mm = types.ModuleType("machine")
mm.reset_cause = lambda: 1; mm.Pin = object; mm.WDT = object
sys.modules["machine"] = mm
import config, secplus1, auth, proto, main
from garage import Garage

P = collections.namedtuple("P", "message header_to header_from header_id header_flags rssi snr")

class FakeRadio:
    def __init__(self): self.sent = []; self.acked = []; self.listens = 0
    def ack(self, p): self.acked.append(p.header_id)
    def listen(self): self.listens += 1
    def send_to_wait(self, text, to, retries=2): self.sent.append((to, proto.loads(text))); return True

KEY = bytes(range(32))

def node(sniff=False):
    n = main.Node.__new__(main.Node)
    n.key = KEY
    n.auth = auth.Auth(KEY, 9, os.path.join(tempfile.mkdtemp(), "ctr.txt"))
    n.radio = FakeRadio()
    n.uart = FakeUart()
    n.sp = secplus1.Secplus1(n.uart, sniff_only=sniff)
    n.garage = Garage(n.sp, config)
    n._obst_hw = 0
    n._obst_hw_raw = 1
    n.obst_edges = 0
    n.armed_until = None
    n._draining_until = None
    n._ctl = None
    n.wdt = None
    for _ in range(2):
        for b in (0x38, 0x55): n.sp.feed(b); advance(8)
    advance(5000)
    main._dedupe.clear()
    return n

def cmd_frame(n, cmd, ctr, fid, mac=None, frm=5):
    d = {"t": "cmd", "c": cmd, "n": ctr, "m": mac or auth.make_mac(KEY, 9, ctr, cmd)}
    return P(proto.dumps(d).encode(), 9, frm, fid, 0, -60, 9.0)

class T(unittest.TestCase):
    def test_disarmed_refuses_until_armed(self):
        n = node()
        n.on_frame(cmd_frame(n, "open", 1, 9))
        self.assertEqual(n.radio.sent[-1][1]["res"], "disarmed")
        self.assertEqual(n.uart.written, [])

    def test_open_ok_then_replay_rejected(self):
        n = node()
        n.on_frame(cmd_frame(n, "arm", 1, 9))
        self.assertEqual(n.radio.sent[-1][1]["res"], "armed")
        n.on_frame(cmd_frame(n, "open", 2, 10))
        self.assertEqual(n.radio.acked, [9, 10])
        self.assertEqual(n.radio.sent[-1][1]["res"], "accepted")
        # _send() lets the press/release/query finish before the radio blocks on an ACK
        self.assertEqual(n.uart.written, [b"\x30", b"\x31"])
        # same frame retried by the gateway (same id): ACKed, not re-run, no new result
        sent = len(n.radio.sent)
        n.on_frame(cmd_frame(n, "open", 2, 10))
        self.assertEqual(len(n.radio.sent), sent)
        # same counter in a new frame: result 'dup', door not touched again
        n.on_frame(cmd_frame(n, "open", 2, 11))
        self.assertEqual(n.radio.sent[-1][1]["res"], "dup")
        n.on_frame(cmd_frame(n, "open", 0, 12))
        self.assertEqual(n.radio.sent[-1][1]["res"], "stale")

    def test_close_refuses_when_obstructed(self):
        n = node()
        # Simulate open door with obstructed beam
        for _ in range(2):
            for b in (0x38, 0x52): n.sp.feed(b); advance(8)
        n._obst_hw = 1
        n.on_frame(cmd_frame(n, "arm", 1, 15))
        n.on_frame(cmd_frame(n, "close", 2, 16))
        self.assertEqual(n.radio.sent[-1][1]["res"], "obstructed")
        self.assertEqual(n.uart.written, [])

    def test_bad_mac_and_sender(self):
        n = node()
        n.on_frame(cmd_frame(n, "open", 2, 20, mac="0" * 16))
        self.assertEqual(n.radio.sent[-1][1]["res"], "bad_mac")
        self.assertEqual(n.uart.written, [])
        k = len(n.radio.sent)
        n.on_frame(cmd_frame(n, "open", 3, 21, frm=77))   # unknown sender: ACK only, ignore
        self.assertEqual(len(n.radio.sent), k)

    def test_status_needs_no_mac(self):
        n = node()
        n.on_frame(P(b'{"t":"cmd","c":"status"}', 9, 5, 30, 0, -50, 8.0))
        s = n.radio.sent[-1][1]
        self.assertEqual((s["type"], s["why"], s["door"]), ("Garage", "status", "closed"))

    def test_sniff_only_refuses_when_tx_not_armed(self):
        n = node(sniff=True)
        n.on_frame(cmd_frame(n, "open", 5, 40))
        self.assertEqual(n.radio.sent[-1][1]["res"], "disarmed")
        self.assertEqual(n.uart.written, [])

    def test_state_packet_size(self):
        n = node()
        d = n.state_packet("change")
        self.assertLess(len(proto.dumps(d)), 180)  # +obst_hz +arm fields; LoRa limit is 251

if __name__ == "__main__":
    unittest.main()
