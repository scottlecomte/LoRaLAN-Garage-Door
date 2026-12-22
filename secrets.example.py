# Copy to secrets.py on the board. NEVER commit secrets.py or webrepl_cfg.py.
# 32 random bytes as hex, e.g. on a Mac:  openssl rand -hex 32
CMD_KEY_HEX = "00" * 32

# House Wi-Fi for WebREPL testing. Leave empty to skip Wi-Fi.
WIFI_SSID = ""
WIFI_PASS = ""

# WebREPL password, 4-9 characters (a MicroPython limit).
WEBREPL_PASSWORD = ""
