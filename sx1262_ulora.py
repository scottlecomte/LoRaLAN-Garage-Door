# ulora-style LoRa API on the official MicroPython lora-sx126x driver (lib/lora).
# Adds a garage door controller board profile.
# Speaks the same RadioHead header as the Pico ulora nodes and the gateways:
#   [to, from, id, flags] + payload, ACK = flags 0x80 with the same id, body b"!".
# Radio settings match the LoRaLAN network (Bw125 Cr4/5 SF7, preamble 8, CRC on,
# explicit header, sync word 0x12).
#
# Includes flood-repeat (FLAGS_HOP_SET 0x08, remaining hops in 0x07; flags 0
# means the full hop budget). Used only when REPEATER is True.

from ucollections import namedtuple
from urandom import getrandbits
import time
from machine import Pin, SPI
from lora import SX1262

FLAGS_ACK = 0x80
BROADCAST_ADDRESS = 255
FLAGS_HOP_SET = 0x08
FLAGS_HOP_MASK = 0x07
FLAGS_PING = 0x10
FLAGS_RELAYED = 0x20

Payload = namedtuple(
    "Payload",
    ["message", "header_to", "header_from", "header_id", "header_flags", "rssi", "snr"],
)

# ESP32-S3 GPIO numbers.
PINS = {
    # Garage door controller board (rev 6)
    # NSS IO10, MOSI IO11, SCK IO12, MISO IO13, BUSY IO14, NRESET IO15,
    # DIO1 IO16, RXEN IO7. No TXEN pin. TCXO is driven by DIO3.
    "garage_rev6": dict(sck=12, mosi=11, miso=13, cs=10, reset=15, busy=14, dio1=16, rf_sw=7),
}

# RF switch RXEN pin (GPIO7). high_during_tx=True follows the common
# reading of the datasheet (high in TX, low otherwise). False inverts:
# low during TX, high during RX/idle.
class RfSwitch:
    def __init__(self, pin, high_during_tx=True):
        self._tx = 1 if high_during_tx else 0
        self._idle = 0 if high_during_tx else 1
        self.rf_sw = Pin(pin, Pin.OUT, value=self._idle)

    def tx(self, _hp):
        self.rf_sw(self._tx)

    def rx(self):
        self.rf_sw(self._idle)

    def idle(self):
        self.rf_sw(self._idle)


class LoRa:
    def __init__(
        self,
        this_address,
        freq=915.0,
        tx_power=20,
        acks=False,
        receive_all=False,
        board="garage_rev6",
        retry_timeout_ms=1000,
        debug=False,
        repeater=False,
        tcxo_mv=None,
        tcxo_start_us=5000,
        regulator_mode=1,
        repeat_hops=2,
        repeat_ack_from=None,
        repeat_seen_max=16,
        repeat_seen_ms=30000,
        rxen_high_during_tx=True,
        dio2_rf_sw=True,
    ):
        self._this_address = this_address
        self._acks = acks
        self._receive_all = receive_all
        self._last_header_id = 0
        self._last_payload = None
        self.retry_timeout_ms = retry_timeout_ms
        self.debug = debug
        self._ack_wait_dest = None

        self._repeater = repeater
        if repeat_hops < 1:
            repeat_hops = 1
        if repeat_hops > FLAGS_HOP_MASK:
            repeat_hops = FLAGS_HOP_MASK
        self._repeat_hops = repeat_hops
        self._repeat_ack_from = repeat_ack_from
        self._repeat_seen_max = repeat_seen_max if repeat_seen_max > 0 else 1
        self._repeat_seen_ms = repeat_seen_ms if repeat_seen_ms > 0 else 1
        self._repeat_seen = []
        self._repeat_q = []
        self._repeat_q_max = 4

        p = PINS[board]
        spi = SPI(
            1,
            baudrate=2_000_000,
            polarity=0,
            phase=0,
            sck=Pin(p["sck"]),
            mosi=Pin(p["mosi"]),
            miso=Pin(p["miso"]),
        )
        lora_cfg = {
            "freq_khz": int(freq * 1000),
            "sf": 7,
            "bw": "125",
            "coding_rate": 5,
            "preamble_len": 8,
            "output_power": tx_power,
            "implicit_header": False,
            "crc_en": True,
            "syncword": 0x12,
            "invert_iq_tx": False,
            "invert_iq_rx": False,
        }
        ant_sw = RfSwitch(p["rf_sw"], high_during_tx=rxen_high_during_tx)
        if debug:
            print(
                "rf_sw: RXEN high_during_tx=%s dio2_rf_sw=%s"
                % (rxen_high_during_tx, dio2_rf_sw)
            )
        if tcxo_mv is None:
            tcxo_kw = {}
        else:
            tcxo_kw = {
                "dio3_tcxo_millivolts": int(tcxo_mv),
                "dio3_tcxo_start_time_us": int(tcxo_start_us),
            }
        self.modem = SX1262(
            spi,
            Pin(p["cs"], Pin.OUT),
            busy=Pin(p["busy"], Pin.IN),
            dio1=Pin(p["dio1"], Pin.IN),
            reset=Pin(p["reset"], Pin.OUT),
            dio2_rf_sw=bool(dio2_rf_sw),
            ant_sw=ant_sw,
            lora_cfg=lora_cfg,
            **tcxo_kw,
        )
        # SetRegulatorMode (0x96): 0=LDO (chip default), 1=DC-DC.
        # Must be programmed in STDBY_RC. DC-DC is recommended when the
        # module includes the inductor (typical on 16x16 SX1262 modules).
        if regulator_mode is not None:
            try:
                self.modem._cmd("BB", 0x80, 0)  # STDBY_RC
                self.modem._cmd("BB", 0x96, 1 if regulator_mode else 0)
            except Exception as e:
                print("regulator mode set failed:", e)

    def on_recv(self, message):
        pass

    def _to_bytes(self, data):
        if isinstance(data, int):
            return bytes((data,))
        if isinstance(data, str):
            return data.encode()
        return bytes(data)

    def send(self, data, header_to, header_id=0, header_flags=0, header_from=None):
        if header_from is None:
            header_from = self._this_address
        payload = bytes(
            (header_to & 0xFF, header_from & 0xFF, header_id & 0xFF, header_flags & 0xFF)
        ) + self._to_bytes(data)
        self.modem.send(payload)  # blocks until TX done
        return True

    def send_ack(self, header_to, header_id):
        self.send(b"!", header_to, header_id, FLAGS_ACK)

    def _parse(self, rx):
        if rx is None or len(rx) < 4:
            return None
        try:
            if not rx.valid_crc:
                return None
        except AttributeError:
            pass
        header_to = rx[0]
        for_us = header_to == self._this_address or (
            header_to == BROADCAST_ADDRESS and self._receive_all
        )
        if not for_us and not (self._repeater or self._receive_all):
            return None
        return Payload(
            bytes(rx[4:]), header_to, rx[1], rx[2], rx[3], rx.rssi, rx.snr / 4
        )

    def _handle(self, parsed, allow_repeat=True):
        if parsed is None:
            return None
        for_us = parsed.header_to == self._this_address
        if (
            self._acks
            and for_us
            and not (parsed.header_flags & FLAGS_ACK)
        ):
            self.send_ack(parsed.header_from, parsed.header_id)
        if allow_repeat and self._repeater:
            self._consider_repeat(
                parsed.header_to,
                parsed.header_from,
                parsed.header_id,
                parsed.header_flags,
                parsed.message,
            )
        if for_us or self._receive_all:
            self._last_payload = parsed
            if not (parsed.header_flags & FLAGS_ACK):
                self.on_recv(parsed)
            return parsed
        return None

    def recv(self, timeout_ms=None, allow_repeat=True):
        rx = self.modem.recv(timeout_ms=timeout_ms)
        return self._handle(self._parse(rx), allow_repeat=allow_repeat)

    def send_to_wait(self, data, header_to, header_flags=0, retries=2):
        """Send, wait for the matching ACK. retries = extra tries (2 -> 3 total)."""
        self._last_header_id = (self._last_header_id + 1) & 0xFF
        if self._last_header_id == 0:
            self._last_header_id = 1
        hid = self._last_header_id
        self._ack_wait_dest = header_to
        try:
            for attempt in range(retries + 1):
                self._last_payload = None
                self.send(data, header_to, header_id=hid, header_flags=header_flags)
                if header_to == BROADCAST_ADDRESS:
                    return True

                base = self.retry_timeout_ms
                timeout_ms = base + (base * getrandbits(16)) // 0xFFFF
                deadline = time.ticks_add(time.ticks_ms(), max(timeout_ms, 200))
                while True:
                    remaining = time.ticks_diff(deadline, time.ticks_ms())
                    if remaining <= 0:
                        break
                    # During ACK wait, keep only the matching ACK; do not queue repeats.
                    parsed = self.recv(timeout_ms=remaining, allow_repeat=False)
                    if (
                        parsed
                        and parsed.header_to == self._this_address
                        and (parsed.header_flags & FLAGS_ACK)
                        and parsed.header_id == hid
                        and parsed.header_from == header_to
                    ):
                        if self.debug:
                            print("ACK RX id=%d from=%d rssi=%s" % (hid, parsed.header_from, parsed.rssi))
                        return True
                if self.debug:
                    print("ACK timeout id=%d try=%d" % (hid, attempt))
            return False
        finally:
            self._ack_wait_dest = None

    def _hops_remaining(self, header_flags):
        if header_flags & FLAGS_HOP_SET:
            return header_flags & FLAGS_HOP_MASK
        return self._repeat_hops

    def _flags_after_hop(self, header_flags, remaining):
        hopped = remaining - 1
        if hopped < 0:
            hopped = 0
        cleared = header_flags & ~(FLAGS_HOP_SET | FLAGS_HOP_MASK)
        return cleared | FLAGS_HOP_SET | (hopped & FLAGS_HOP_MASK)

    def _repeat_is_seen(self, header_from, header_id):
        now = time.ticks_ms()
        fresh = []
        found = False
        for src, pid, seen_at in self._repeat_seen:
            if time.ticks_diff(now, seen_at) > self._repeat_seen_ms:
                continue
            fresh.append((src, pid, seen_at))
            if src == header_from and pid == header_id:
                found = True
        if len(fresh) > self._repeat_seen_max:
            fresh = fresh[-self._repeat_seen_max:]
        self._repeat_seen = fresh
        return found

    def _repeat_remember(self, header_from, header_id):
        self._repeat_seen.append((header_from, header_id, time.ticks_ms()))
        if len(self._repeat_seen) > self._repeat_seen_max:
            self._repeat_seen.pop(0)

    def _consider_repeat(self, header_to, header_from, header_id, header_flags, message):
        if not self._repeater:
            return
        if header_from == self._this_address:
            return
        if header_flags & FLAGS_RELAYED:
            return
        if header_flags & FLAGS_PING:
            return
        if header_flags & FLAGS_ACK:
            # Only forward the gateway ACK once, so a farther node can hear it.
            if self._repeat_ack_from is None or header_from != self._repeat_ack_from:
                return
        remaining = self._hops_remaining(header_flags)
        if remaining <= 0:
            return
        if self._repeat_is_seen(header_from, header_id):
            return
        self._repeat_remember(header_from, header_id)
        item = (
            message,
            header_to,
            header_from,
            header_id,
            self._flags_after_hop(header_flags, remaining),
        )
        if len(self._repeat_q) >= self._repeat_q_max:
            self._repeat_q.pop(0)
        self._repeat_q.append(item)

    def service_repeater(self):
        """One rebroadcast, then the payload is dropped. Call from the main loop."""
        if not self._repeater or not self._repeat_q:
            return False
        message, header_to, header_from, header_id, header_flags = self._repeat_q.pop(0)
        if self.debug:
            print(
                "REPEAT from=%d to=%d id=%d flags=0x%02x"
                % (header_from, header_to, header_id, header_flags)
            )
        self.send(
            message,
            header_to,
            header_id=header_id,
            header_flags=header_flags,
            header_from=header_from,
        )
        return True
