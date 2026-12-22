# LoRaLAN garage door controller (rev 6 board) -- configuration.
# Board: ESP32-S3 + Seeed Wio-SX1262 (TCXO).

# --- Identity / network ------------------------------------------------------
CLIENT_ADDRESS = 9          # this node; each opener needs its own address
SERVER_ADDRESS = 5          # LoRaLAN WiFi Gateway this node reports to
ALLOWED_SENDERS = (5,)      # header_from values accepted for commands (HMAC is the real auth)

# --- Radio ------------------------------------------------------------------
BOARD = "garage_rev6"
RF95_FREQ = 915.000         # MHz. Rev 6 Wio-SX1262 has a TCXO; nominal 915.000 (RX/TX verified 2026-12-15).
RF95_POW = 20               # dBm. Network default is 20.
TCXO_MV = 1800              # Rev 6 Wio-SX1262: TCXO powered from DIO3, 1.8 V.
REGULATOR_MODE = 1          # Rev 6 Wio-SX1262 uses DC-DC.
RXEN_HIGH_DURING_TX = True  # RF switch RXEN (GPIO7): high during TX
DIO2_RF_SW = True
ACK_RETRIES = 2
ACK_TIMEOUT_MS = 1000
REPEATER = False            # plug-in nodes may repeat (LoRaLAN rule). Off on this node.
REPEAT_HOPS = 2

# --- Security+ 1.0 wired bus (red wire, 1200 baud 8E1, both directions inverted) ----
SECPLUS_UART_ID = 1
# Rev 6 routes GD_TX / GD_RX to IO41 / IO42, off the UART0 console pins
# GPIO43/44, so boot text cannot key the opener. boot.py holds GPIO41 low
# so Q1 stays off.
SECPLUS_TX_PIN = 41         # IO41 (U3 pad 34) -> R3 10k -> Q1 (AO3400A) pulls RED low
SECPLUS_RX_PIN = 42         # IO42 (U3 pad 35) <- Q2 (2N7002) from RED, R5 10k pull-up
SECPLUS_OBST_PIN = 17       # black wire (safety beam) via R7/R8 10k/10k divider
# Photo-eyes pulse when the beam is clear. When blocked, the line can still
# show sparse bursts (a few edges between uplinks), not a
# fully dead pin. obst_hw is the decoded state, not the raw pin level.
OBST_PULSE_WINDOW_MS = 500   # score edge count in this window
OBST_CLEAR_MIN_EDGES = 80    # polling fallback only (IRQ edge counting unavailable): >= 80 edges / 500 ms counts as clear
OBST_CLEAR_WINDOWS = 2       # two clear windows in a row (1 s) to report clear
OBST_BLOCK_WINDOWS = 2       # two low windows in a row (1 s) to report blocked
OBST_UPLINK_MIN_MS = 2000    # min gap between obst-driven change packets
SECPLUS_ACTIVE_POLL_S = 0   # 0 = rely on the wall panel's own polling; N = inject door/other queries every N s

# SAFE DEFAULT: listen only. The TX pin stays an idle UART line (Q1 off) and no
# command is ever put on the bus. main.py starts disarmed regardless and only a
# signed "arm" command allows TX for a short window.
SNIFF_ONLY = True

# --- Dry-contact fallback (AQY212EH on GPIO4 / BUTTON) ----------------------
# GPIO4 drives U4's LED through 560 Ω to GND. High closes the PhotoMOS and
# shorts CN1 pin 4 (I/O_4) to board GND/white, in parallel with a plain
# wall-button opener. Held low at boot. pulse() is not called from the
# main loop or any LoRa command; leave this False until that is wired.
DRY_CONTACT_PIN = 4
DRY_CONTACT_PULSE_MS = 500
DRY_CONTACT_ENABLED = False

# --- Policy ------------------------------------------------------------------
REMOTE_OPEN_ENABLED = True
REMOTE_CLOSE_ENABLED = True  # remote close is refused while the safety beam is blocked or unknown
MIN_DOOR_CMD_GAP_MS = 3000   # ignore a second door command inside this window

# --- Timing ------------------------------------------------------------------
HEARTBEAT_S = 300            # state packet every 5 min even when nothing changes
CHANGE_DEBOUNCE_MS = 400     # coalesce door+light+lock changes into one packet
BOOT_GRACE_S = 8             # Ctrl-C window for the REPL after reset
WDT_MS = 0                   # 0 = use the 10 s control watchdog in main.py (CONTROL_WDT_MS)
DEBUG = True

LORA_MAX_PAYLOAD_LEN = 251
COUNTER_FILE = "ctr.txt"     # last accepted command counter (survives reboot)

# --- Wi-Fi / WebREPL (testing) ----------------------------------------------
# Join the house LAN and start WebREPL so we can work on the board without USB.
# WebREPL is not encrypted: keep it on the LAN, never expose it to the internet.
# SSID and passwords live in secrets.py (never committed). Set False to disable.
WEBREPL_ENABLED = True
WIFI_TIMEOUT_MS = 15000      # give up joining Wi-Fi after this; LoRa/sniff continue
