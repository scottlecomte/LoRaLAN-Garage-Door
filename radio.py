# Always-listening node radio on top of the sx1262_ulora.LoRa driver.
#
# Uses continuous RX (listen/poll) instead of short
# recv() windows, so commands from the gateway are not missed between polls.
# The pattern is the one the LoRaLAN WiFi Gateway uses (listen() + poll()).

import time
from sx1262_ulora import LoRa, Payload, FLAGS_ACK, BROADCAST_ADDRESS


class NodeRadio(LoRa):
    def __init__(self, *a, **kw):
        LoRa.__init__(self, *a, **kw)
        self._listening = False

    def listen(self):
        """Start continuous receive. Safe to call again after any TX."""
        self._listening = True
        self.modem.start_recv(continuous=True)

    def poll(self):
        """One Payload addressed to us (or broadcast), else None. Never blocks.
        Does NOT auto-ACK; the caller ACKs with ack() after reading it."""
        rx = self.modem.poll_recv()
        if rx is True or rx is False or rx is None:
            if rx is False and self._listening:
                self.listen()
            return None
        if len(rx) < 4:
            return None
        try:
            if not rx.valid_crc:
                return None
        except AttributeError:
            pass
        to = rx[0]
        if to != self._this_address and to != BROADCAST_ADDRESS:
            return None
        return Payload(bytes(rx[4:]), to, rx[1], rx[2], rx[3], rx.rssi, rx.snr / 4)

    def ack(self, p):
        """RF-ACK a frame that was addressed to us (not broadcasts, not ACKs)."""
        if p.header_to != self._this_address or (p.header_flags & FLAGS_ACK):
            return
        try:
            self.send_ack(p.header_from, p.header_id)
        finally:
            self.listen()

    def send_to_wait(self, data, header_to, header_flags=0, retries=2):
        try:
            return LoRa.send_to_wait(self, data, header_to, header_flags, retries)
        finally:
            if self._listening:
                self.listen()
