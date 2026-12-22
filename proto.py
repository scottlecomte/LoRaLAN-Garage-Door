# LoRaLAN garage door messages. Compact JSON, like the other LoRaLAN nodes.
#
# UPLINK  node -> gateway (RF-ACKed by the gateway)
#   state : {"type":"Garage","node":9,"seq":17,"why":"change","door":"closed",
#            "light":0,"lock":0,"obst":0,"ctr":41,"up":1234}
#           why = boot | change | hb | status | cmd
#           door = unknown|open|closed|opening|closing|stopped ; light/lock/obst = 0/1/null (obst is Security+ bus; obst_hw is GPIO17)
#           ctr = last accepted command counter (lets the bridge service resync after a restart)
#   result: {"type":"GarageResult","node":9,"cmd":"open","n":42,"res":"ok","door":"closed"}
#           res = ok | noop | dup | stale | bad_mac | state_unknown | sniff_only |
#                 disabled | busy | bad_cmd
# DOWNLINK gateway -> node (RF-ACKed by the node)
#   cmd   : {"t":"cmd","c":"open","n":42,"m":"a1b2c3d4e5f60718"}
#           c = open|close|stop|toggle|light_on|light_off|light_toggle|lock|unlock|lock_toggle
#           n = counter (must be > last accepted), m = HMAC (see auth.py)
#   read-only (no mac, no counter): {"t":"cmd","c":"status"}  -> node answers with a state packet

try:
    import ujson as json
except ImportError:
    import json

CMD_ACTIONS = {
    "open": ("door", "open"),
    "close": ("door", "close"),
    "stop": ("door", "stop"),
    "toggle": ("door", "toggle"),
    "light_on": ("light", "on"),
    "light_off": ("light", "off"),
    "light_toggle": ("light", "toggle"),
    "lock": ("lock", "lock"),
    "unlock": ("lock", "unlock"),
    "lock_toggle": ("lock", "toggle"),
}
READ_ONLY = ("status",)


def dumps(d):
    try:
        return json.dumps(d, separators=(",", ":"))
    except TypeError:
        return json.dumps(d)


def loads(b):
    try:
        if isinstance(b, (bytes, bytearray)):
            b = bytes(b).decode()
        d = json.loads(b)
        return d if isinstance(d, dict) else None
    except Exception:
        return None
