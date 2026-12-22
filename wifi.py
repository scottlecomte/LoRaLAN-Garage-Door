# Station-mode Wi-Fi + WebREPL for bench/remote testing.
# begin() starts the association and returns immediately. service() is called
# from the main loop (and the boot-grace wait). If the join times out, LoRa
# and the Security+ sniff keep running. Never logs the Wi-Fi or WebREPL password.

import time


class Wifi:
    def __init__(self, ssid, password, webrepl_password=None, timeout_ms=15000, enabled=True, log=print):
        self.ssid = ssid
        self.password = password
        self.webrepl_password = webrepl_password
        self.timeout_ms = timeout_ms
        self.enabled = enabled
        self.log = log
        self.wlan = None
        self.ip = None
        self.webrepl_on = False
        self._started_ms = None
        self._gave_up = False

    def begin(self):
        if not self.enabled:
            self.log("wifi: WEBREPL_ENABLED is False, skipping")
            return
        if not self.ssid or not self.password:
            self.log("wifi: missing WIFI_SSID/WIFI_PASS in secrets.py, skipping")
            self._gave_up = True
            return
        try:
            import network
            self.wlan = network.WLAN(network.STA_IF)
            self.wlan.active(True)
            if self.wlan.isconnected():
                self._on_connected()
                return
            self.wlan.connect(self.ssid, self.password)
            self._started_ms = time.ticks_ms()
            self.log("wifi: connecting to %s ..." % self.ssid)
        except Exception as e:
            self.log("wifi: start failed:", e)
            self._gave_up = True

    def service(self):
        if not self.enabled or self._gave_up:
            return
        if self.webrepl_on:
            return
        if self.wlan is None:
            return
        try:
            up = self.wlan.isconnected()
        except Exception as e:
            self.log("wifi: status failed:", e)
            self._gave_up = True
            return
        if up:
            self._on_connected()
            return
        if self._started_ms is not None and time.ticks_diff(time.ticks_ms(), self._started_ms) > self.timeout_ms:
            self.log("wifi: timeout, continuing without Wi-Fi (LoRa/sniff still run)")
            self._gave_up = True

    def _on_connected(self):
        try:
            self.ip = self.wlan.ifconfig()[0]
        except Exception:
            self.ip = "?"
        if not self.webrepl_on:
            self.log("wifi: connected ip=%s" % self.ip)
        if self.webrepl_on:
            return
        try:
            import webrepl
            if self.webrepl_password:
                webrepl.start(password=self.webrepl_password)
            else:
                webrepl.start()
            self.webrepl_on = True
            self.log("webrepl: started on %s:8266" % self.ip)
        except Exception as e:
            self.log("webrepl: start failed (LoRa/sniff still run):", e)
            self._gave_up = True
