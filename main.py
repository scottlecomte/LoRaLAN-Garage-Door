# LoRaLAN garage door controller -- main loop (rev 6 board).
#
# Door side : Security+ 1.0 on the red wire (secplus1.py), state + commands.
# Radio side: this node -> LoRaLAN WiFi Gateway (state/heartbeat/results) and
#             gateway -> this node (authenticated commands), RadioHead ACKs.
#
# TX is DISARMED at boot
# (config.SNIFF_ONLY=True). A signed "arm" downlink allows TX for TX_ARM_S,
# then it disarms itself; "disarm" ends it early. light_toggle (0x32/0x33)
# and door open/close (0x30/0x31, Security+ red wire) may transmit. A close
# is refused while a beam obstruction is reported (obst or obst_hw = 1, or
# unknown). stop, toggle, lock and light_on/off answer "not_enabled".
# Optional Wi-Fi + WebREPL (WEBREPL_ENABLED) is for bench/remote testing.

import time
import machine
import config
import proto

_boot_ms = time.ticks_ms()
_seq = 0
_wdt = None   # the hardware watchdog, once started (fed from the main loop)

# --- Control / arming --------------------------------------------------------
CONTROL_ENABLED = True        # False = arm is always refused (pure listen-only)
TX_ARM_S = 120                # an "arm" allows TX for this long, then auto-disarm
CONTROL_WDT_MS = 10000        # watchdog. Worst blocking call is an un-ACKed uplink:
                              # 3 tries x (TX ~0.15 s + up to 2 s ACK wait) = ~6.5 s
ENABLED_CMDS = ("light_toggle", "open", "close")   # the only commands that may put bytes on the wire
CTL_REPORT_WAIT_MS = 4000     # after the release byte, wait this long for the light to change
CTL_TX_TIMEOUT_MS = 6000      # bytes not on the wire within this -> "tx_timeout"
LIGHT_BYTES = (0x32, 0x33)
DOOR_BYTES = (0x30, 0x31)      # door button press / release (red wire via Q1)
TX_BYTES = LIGHT_BYTES + DOOR_BYTES   # wire allow-list; lock 0x34/0x35 never allowed
RELEASE_BYTES = (0x33, 0x31)   # a queued release may still go out after a disarm
DOOR_REPORT_WAIT_MS = 8000    # after the release byte, wait this long for the door state to change
_dedupe = []  # (from, id) of recently handled frames, so gateway retries are not re-run


def log(*a):
    if config.DEBUG:
        print(*a)


def uptime_s():
    return time.ticks_diff(time.ticks_ms(), _boot_ms) // 1000


def reset_name():
    code = machine.reset_cause()
    for n in ("PWRON_RESET", "HARD_RESET", "WDT_RESET", "DEEPSLEEP_RESET", "SOFT_RESET"):
        if getattr(machine, n, None) == code:
            return n
    return str(code)


def hold_bus_safe():
    """Hold Security+ TX and dry-contact low; set RX and obstruction as inputs."""
    import bus_safe
    bus_safe.hold_bus_safe()


def start_wifi():
    """Begin a station join and return a Wifi object. Never blocks past WIFI_TIMEOUT_MS."""
    from wifi import Wifi
    ssid = password = wr = None
    try:
        import secrets
        ssid = getattr(secrets, "WIFI_SSID", None)
        password = getattr(secrets, "WIFI_PASS", None)
        wr = getattr(secrets, "WEBREPL_PASSWORD", None)
    except Exception as e:
        print("wifi: no secrets.py (%s)" % e)
    w = Wifi(
        ssid,
        password,
        wr,
        timeout_ms=getattr(config, "WIFI_TIMEOUT_MS", 15000),
        enabled=getattr(config, "WEBREPL_ENABLED", False),
        log=log,
    )
    w.begin()
    return w


# Clear threshold when edges are counted by interrupt: 40 edges per 500 ms = 80 Hz.
OBST_IRQ_CLEAR_MIN_EDGES = 40


class Node:
    def __init__(self, wifi=None):
        hold_bus_safe()
        import secplus1
        import obst
        from radio import NodeRadio
        from garage import Garage
        from auth import Auth
        self.wifi = wifi

        try:
            import secrets
            key = bytes(bytearray(int(secrets.CMD_KEY_HEX[i:i + 2], 16) for i in range(0, len(secrets.CMD_KEY_HEX), 2)))
        except Exception as e:
            print("NO secrets.py / CMD_KEY_HEX (%s): remote commands disabled" % e)
            key = None
        self.key = key
        self.auth = Auth(key, config.CLIENT_ADDRESS, config.COUNTER_FILE) if key else None

        self.radio = NodeRadio(
            this_address=config.CLIENT_ADDRESS,
            freq=config.RF95_FREQ,
            tx_power=config.RF95_POW,
            acks=False,  # we ACK explicitly after reading the frame
            receive_all=False,
            board=config.BOARD,
            retry_timeout_ms=config.ACK_TIMEOUT_MS,
            debug=config.DEBUG,
            repeater=config.REPEATER,
            repeat_hops=config.REPEAT_HOPS,
            repeat_ack_from=config.SERVER_ADDRESS,
            tcxo_mv=config.TCXO_MV,
            regulator_mode=config.REGULATOR_MODE,
            rxen_high_during_tx=config.RXEN_HIGH_DURING_TX,
            dio2_rf_sw=config.DIO2_RF_SW,
        )
        self.radio.listen()

        uart = secplus1.make_uart(config.SECPLUS_TX_PIN, config.SECPLUS_RX_PIN, config.SECPLUS_UART_ID)
        self.sp = secplus1.Secplus1(
            uart,
            sniff_only=config.SNIFF_ONLY,
            active_poll_ms=config.SECPLUS_ACTIVE_POLL_S * 1000,
            log=log,
        )
        self.garage = Garage(self.sp, config)
        # TX safety: allow-list, panel-gap rule, fault -> IO41 low.
        self.sp.tx_allow = TX_BYTES
        self.sp.require_poll_gap = True
        self.sp._fault_cb = self._tx_fault
        self.sp.sniff_only = True       # disarmed at boot, whatever config says
        self.armed_until = None
        self._draining_until = None     # disarm requested while a release byte is pending
        self._ctl = None                # pending report for an accepted light_toggle
        global _wdt
        wdt_ms = config.WDT_MS or CONTROL_WDT_MS
        self.wdt = machine.WDT(timeout=wdt_ms) if wdt_ms else None
        _wdt = self.wdt
        self._obst_pin = machine.Pin(config.SECPLUS_OBST_PIN, machine.Pin.IN)
        # Count beam edges with a pin interrupt (input only). Main-loop polling
        # missed the ~0.3 ms low pulses (polling saw ~1 edge/s, the interrupt ~157-181/s).
        self._obst_irq = None
        try:
            self._obst_irq = obst.IrqEdgeCounter(config.SECPLUS_OBST_PIN)
        except Exception as e:
            print("obst irq setup failed, falling back to polling:", e)
        self._obst = obst.ObstBeam(
            self._obst_pin,
            window_ms=getattr(config, "OBST_PULSE_WINDOW_MS", 500),
            # 40 edges / 500 ms (80/s): about half the lowest clear IRQ rate seen
            # (156/s). The old 80 / 500 ms (160/s) sat inside the clear range.
            clear_min_edges=OBST_IRQ_CLEAR_MIN_EDGES if self._obst_irq is not None
            else getattr(config, "OBST_CLEAR_MIN_EDGES", 80),
            counter=self._obst_irq,
            clear_windows=getattr(config, "OBST_CLEAR_WINDOWS", 2),
            block_windows=getattr(config, "OBST_BLOCK_WINDOWS", 2),
        )
        self._obst_hw = None       # 0=clear, 1=blocked (pulse-decoded GPIO17)
        self._obst_hw_raw = None   # raw pin level (pulses when clear)
        self.obst_edges = 0
        self._state_due = None   # debounce deadline for a "change" packet
        self._obst_uplink_ms = None
        self._obst_pending = False
        self._hb_due = time.ticks_add(time.ticks_ms(), config.HEARTBEAT_S * 1000)
        self._sniff_log_due = 0

    # ------------------------------------------------------------------ uplink
    def _send(self, d):
        text = proto.dumps(d)
        if len(text) > config.LORA_MAX_PAYLOAD_LEN:
            log("packet too large", len(text))
            return False
        # Never hold a door button down while the radio is waiting for an ACK.
        t0 = time.ticks_ms()
        while self.sp.tx_pending() and time.ticks_diff(time.ticks_ms(), t0) < 4000:
            self.sp.service()
            self._feed()
            time.sleep_ms(5)
        self._feed()
        log("TX", text)
        ok = self.radio.send_to_wait(text, config.SERVER_ADDRESS, retries=config.ACK_RETRIES)
        if not ok:
            log("no ACK from gateway", config.SERVER_ADDRESS)
        return ok

    def state_packet(self, why):
        global _seq
        _seq = (_seq + 1) & 0xFFFF
        s = self.sp.snapshot()
        d = {
            "type": "Garage",
            "node": config.CLIENT_ADDRESS,
            "seq": _seq,
            "why": why,
            "door": s["door"],
            "light": s["light"],
            "lock": s["lock"],
            "obst": s["obst"],
            "obst_hw": getattr(self, "_obst_hw", None),
            "obst_hz": round(getattr(self._obst, "last_window_hz", 0.0), 1) if hasattr(self, "_obst") else None,
            "ctr": self.auth.last_ctr if self.auth else 0,
            "arm": 1 if self.armed_until is not None else 0,
            "up": uptime_s(),
        }
        if self.sp.tx_dead:
            d["txf"] = 1
        if why == "boot":
            d["reset"] = reset_name()
            d["sniff"] = bool(config.SNIFF_ONLY)
        return d

    def send_state(self, why):
        self._send(self.state_packet(why))

    def send_result(self, cmd, n, res, **extra):
        d = {
            "type": "GarageResult",
            "node": config.CLIENT_ADDRESS,
            "cmd": cmd,
            "n": n,
            "res": res,
            "door": self.sp.door,
            "light": self.sp.light,
            "arm": 1 if self.armed_until is not None else 0,
        }
        d.update(extra)
        self._send(d)

    # ---------------------------------------------------------- control / arming
    def _feed(self):
        if self.wdt is not None:
            self.wdt.feed()

    def arm(self):
        if not CONTROL_ENABLED:
            return "not_enabled"
        if self.sp.tx_dead:
            return "tx_fault"
        self.sp.tx_allow = TX_BYTES
        self.sp.sniff_only = False
        self._draining_until = None
        self.armed_until = time.ticks_add(time.ticks_ms(), TX_ARM_S * 1000)
        log("ARMED for", TX_ARM_S, "s")
        return "armed"

    def disarm(self, why="disarm"):
        """Stop new presses now. A queued release byte may still go out (up to 2 s)
        so the opener never sees a press without its release."""
        was = self.armed_until is not None
        self.armed_until = None
        self.sp._once = None      # cancel any queued follow-up door toggle
        q = [e for e in self.sp._txq if e[1] in RELEASE_BYTES]
        self.sp._txq = q
        if q and not self.sp.tx_dead:
            self.sp.tx_allow = RELEASE_BYTES
            self._draining_until = time.ticks_add(time.ticks_ms(), 2000)
        else:
            self.sp.sniff_only = True
            self._draining_until = None
        log("DISARMED (%s)" % why)
        return "disarmed" if was else "noop"

    def _tx_fault(self, e=None):
        """Called by secplus1 on a TX error. Force IO41 low (detaches the UART TX)."""
        self.armed_until = None
        self._draining_until = None
        try:
            import bus_safe
            bus_safe.hold_tx_off(config.SECPLUS_TX_PIN)
        except Exception:
            pass
        log("TX fault: IO41 held low, TX off until reboot:", e)

    def _control_service(self, now):
        if self.armed_until is not None and time.ticks_diff(now, self.armed_until) >= 0:
            self.disarm("expired")
            self.send_result("disarm", 0, "expired")
        if self._draining_until is not None and (
                not self.sp.tx_pending() or time.ticks_diff(now, self._draining_until) >= 0):
            self.sp._txq = []
            self.sp.sniff_only = True
            self.sp.tx_allow = TX_BYTES
            self._draining_until = None
        c = self._ctl
        if c is None:
            return
        sent = [e for e in self.sp.tx_log[c["log0"]:]] if c["log0"] <= len(self.sp.tx_log) else []
        door_cmd = c.get("kind") == "door"
        rel = 0x31 if door_cmd else 0x33
        if c["rel_ms"] is None:
            if any(b == rel for b, _ in sent):
                c["rel_ms"] = now
            elif time.ticks_diff(now, c["t0"]) >= CTL_TX_TIMEOUT_MS or self.sp.tx_dead:
                self.sp._txq = []
                self._ctl = None
                if door_cmd:
                    self.send_result(c["cmd"], c["n"], "tx_fault" if self.sp.tx_dead else "tx_timeout",
                                     echo=self._echo_hex(sent), door0=c["door0"])
                else:
                    self.send_result(c["cmd"], c["n"], "tx_fault" if self.sp.tx_dead else "tx_timeout",
                                     echo=self._echo_hex(sent), light0=c["light0"])
            return
        if door_cmd:
            changed = self.sp.door != c["door0"]
            if changed or time.ticks_diff(now, c["rel_ms"]) >= DOOR_REPORT_WAIT_MS:
                self._ctl = None
                self.send_result(c["cmd"], c["n"], "sent", echo=self._echo_hex(sent),
                                 door0=c["door0"], chg=1 if changed else 0,
                                 obst=self.sp.obst, obst_hw=getattr(self, "_obst_hw", None))
            return
        changed = self.sp.light is not None and self.sp.light != c["light0"]
        if changed or time.ticks_diff(now, c["rel_ms"]) >= CTL_REPORT_WAIT_MS:
            self._ctl = None
            self.send_result(c["cmd"], c["n"], "sent", echo=self._echo_hex(sent),
                             light0=c["light0"], chg=1 if changed else 0)

    @staticmethod
    def _echo_hex(sent):
        # "32=32,33=33": byte sent = echo heard (empty echo = nothing heard back)
        return ",".join("%02X=%s" % (b, "".join("%02X" % x for x in e)) for b, e in sent)

    def run_command(self, cmd, n):
        """Authenticated command (counter already accepted). Returns a result string."""
        if cmd == "arm":
            return self.arm()
        if cmd == "disarm":
            return self.disarm()
        if cmd not in ENABLED_CMDS:
            return "not_enabled"
        if self.armed_until is None:
            return "disarmed"
        if self._ctl is not None:
            return "busy"
        if cmd in ("open", "close"):
            if self.sp.tx_pending() or self.sp._once is not None:
                return "busy"
            if cmd == "close":
                # Beam safety: refuse to close unless both obstruction readings say clear.
                if self.sp.obst != 0 or getattr(self, "_obst_hw", None) != 0:
                    return "obstructed"
            door0 = self.sp.door
            self.sp.tx_log = []
            res = self.garage.execute(cmd)
            if res == "ok":
                self._ctl = {"cmd": cmd, "n": n, "kind": "door", "door0": door0,
                             "t0": time.ticks_ms(), "rel_ms": None, "log0": 0}
                return "accepted"
            return res
        light0 = self.sp.light
        # shrink the log so the report only sees this command's bytes
        self.sp.tx_log = []
        res = self.garage.execute(cmd)
        if res == "ok":
            self._ctl = {"cmd": cmd, "n": n, "kind": "light", "light0": light0, "t0": time.ticks_ms(),
                         "rel_ms": None, "log0": 0}
            return "accepted"
        return res

    # ---------------------------------------------------------------- downlink
    def _seen(self, p):
        key = (p.header_from, p.header_id)
        if key in _dedupe:
            return True
        _dedupe.append(key)
        if len(_dedupe) > 8:
            _dedupe.pop(0)
        return False

    def on_frame(self, p):
        if p.header_flags & 0x80:  # an ACK we were not waiting for
            return
        if p.header_to == config.CLIENT_ADDRESS:
            self.radio.ack(p)  # ACK first, think later
        else:
            return  # broadcast: nothing for us
        if p.header_from not in config.ALLOWED_SENDERS:
            log("RX from unexpected sender", p.header_from)
            return
        if self._seen(p):
            return  # gateway retry of a frame we already handled (the ACK above covers it)
        msg = proto.loads(p.message)
        if not msg or msg.get("t") != "cmd":
            return
        cmd = msg.get("c")
        log("RX cmd", cmd, "n=", msg.get("n"), "rssi", p.rssi)
        if cmd in proto.READ_ONLY:
            self.send_state("status")
            return
        n = msg.get("n")
        if self.auth is None or not isinstance(n, int):
            self.send_result(str(cmd), n or 0, "bad_mac")
            return
        verdict = self.auth.check(n, str(cmd), msg.get("m"))
        if verdict == "dup":
            # Same counter again (retry after a lost result): do not re-execute.
            self.send_result(str(cmd), n, "dup")
            return
        if verdict != "ok":
            self.send_result(str(cmd), n, verdict)
            return
        self.auth.accept(n)  # persist before acting
        res = self.run_command(cmd, n)
        log("cmd", cmd, "->", res)
        self.send_result(cmd, n, res)

    def _poll_obst_hw(self):
        """Decode GPIO17 pulse train. Returns an event only on clear/blocked change."""
        ev = self._obst.poll(time.ticks_ms())
        self._obst_hw = self._obst.state
        self._obst_hw_raw = self._obst.raw
        self.obst_edges = self._obst.edge_count
        return ev

    # -------------------------------------------------------------------- loop
    def run(self):
        # Sample long enough for hysteresis so the boot packet has a decoded obst_hw.
        t0 = time.ticks_ms()
        settle = self._obst.settle_ms()
        while time.ticks_diff(time.ticks_ms(), t0) < settle:
            self._poll_obst_hw()
            self._feed()
            time.sleep_ms(1)
        self._poll_obst_hw()
        self.send_state("boot")
        while True:
            try:
                self._loop_once()
            except Exception as e:
                self._on_error(e)
                time.sleep_ms(50)

    def _on_error(self, e):
        """Any loop exception: disarm, and if TX was live force IO41 low."""
        print("loop error:", e)
        live = self.armed_until is not None or self._draining_until is not None or self.sp.tx_pending()
        self.armed_until = None
        self._ctl = None
        if live:
            self.sp.tx_fault(e)   # -> _tx_fault: IO41 low, TX off until reboot
        else:
            self.sp._txq = []
            self.sp.sniff_only = True
        try:
            self.radio.listen()
        except Exception:
            pass
        self._feed()

    def _loop_once(self):
        p = self.radio.poll()
        if p is not None:
            try:
                self.on_frame(p)
            except Exception as e:
                print("frame error:", e)
                self._on_error(e)
        self.sp.service()
        self._control_service(time.ticks_ms())
        ev = self.sp.pop_events()
        ev_hw = self._poll_obst_hw()
        if ev_hw:
            ev.append(ev_hw)
        now = time.ticks_ms()
        if ev:
            for name, val in ev:
                if name == "motion":
                    continue  # (future: optional Motion packet)
                if name == "obst_hw":
                    # Decoded state only; never log raw edges.
                    log("event obst_hw", val)
                    self._obst_pending = True
                    wait = config.CHANGE_DEBOUNCE_MS
                    min_ms = getattr(config, "OBST_UPLINK_MIN_MS", 2000)
                    if self._obst_uplink_ms is not None:
                        since = time.ticks_diff(now, self._obst_uplink_ms)
                        if since < min_ms:
                            wait = max(wait, min_ms - since)
                    due = time.ticks_add(now, wait)
                    if self._state_due is None or time.ticks_diff(due, self._state_due) < 0:
                        self._state_due = due
                    continue
                log("event", name, val)
                self._state_due = time.ticks_add(now, config.CHANGE_DEBOUNCE_MS)
        if self._state_due is not None and time.ticks_diff(now, self._state_due) >= 0:
            self._state_due = None
            if self._obst_pending:
                self._obst_uplink_ms = now
                self._obst_pending = False
            self.send_state("change")
            self._hb_due = time.ticks_add(time.ticks_ms(), config.HEARTBEAT_S * 1000)
        elif time.ticks_diff(now, self._hb_due) >= 0:
            self.send_state("hb")
            self._hb_due = time.ticks_add(time.ticks_ms(), config.HEARTBEAT_S * 1000)
        if config.REPEATER:
            try:
                self.radio.service_repeater()
            except Exception as e:
                print("repeat error:", e)
        if config.SNIFF_ONLY and time.ticks_diff(now, self._sniff_log_due) >= 0:
            self._sniff_log_due = time.ticks_add(now, 10000)
            edges, hz = self._obst.pop_rate(now)
            log("sniff: rx_bytes=%d door=%s light=%s lock=%s obst=%s obst_hw=%s obst_pin=%s obst_edges=%d obst_hz=%.1f 0x37=%s"
                % (self.sp.rx_bytes, self.sp.door, self.sp.light, self.sp.lock,
                   self.sp.obst, self._obst_hw, self._obst_hw_raw, edges, hz, self.sp.panel_0x37))
        if self.wifi is not None:
            try:
                self.wifi.service()
            except Exception as e:
                print("wifi service:", e)
        if self.wdt:
            self.wdt.feed()
        time.sleep_ms(2)


def main(wifi=None):
    print("LoRaLAN garage door controller: node %d -> gateway %d, %.3f MHz, sniff_only=%s, webrepl=%s, reset=%s"
          % (config.CLIENT_ADDRESS, config.SERVER_ADDRESS, config.RF95_FREQ, config.SNIFF_ONLY,
             getattr(config, "WEBREPL_ENABLED", False), reset_name()))
    Node(wifi).run()


if __name__ == "__main__":
    hold_bus_safe()
    wifi = start_wifi() if getattr(config, "WEBREPL_ENABLED", False) else None
    if config.BOOT_GRACE_S:
        print("starting in %ds (Ctrl-C for REPL)" % config.BOOT_GRACE_S)
        deadline = time.ticks_add(time.ticks_ms(), config.BOOT_GRACE_S * 1000)
        while time.ticks_diff(deadline, time.ticks_ms()) > 0:
            if wifi is not None:
                try:
                    wifi.service()
                except Exception as e:
                    print("wifi service:", e)
            time.sleep_ms(200)
    try:
        main(wifi)
    except KeyboardInterrupt:
        # Ctrl-C (USB or WebREPL): TX pin low, and keep the watchdog fed from a
        # timer so the board stays in the REPL for maintenance. A soft reset
        # stops the timer; use machine.reset() after file changes.
        hold_bus_safe()
        if _wdt is not None:
            try:
                _t = machine.Timer(0)
                _t.init(period=1000, mode=machine.Timer.PERIODIC, callback=lambda t: _wdt.feed())
            except Exception as e:
                print("wdt feed timer failed:", e)
        print("REPL - import main (watchdog fed by timer; use machine.reset() to restart)")
        raise
    except Exception as e:
        # Hold Q1 off first so the traceback cannot chatter the red wire.
        hold_bus_safe()
        import sys
        sys.print_exception(e)
        print("restarting in 10s (Ctrl-C for REPL)")
        time.sleep(10)
        machine.reset()
