#!/usr/bin/env python3
"""Build a signed downlink command (what the bridge service must produce). Test helper only.
usage: sign_cmd.py <key_hex> <node> <ctr> <cmd>
"""
import hmac, hashlib, json, sys

key_hex, node, ctr, cmd = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
mac = hmac.new(bytes.fromhex(key_hex), ("%d|%d|%s" % (node, ctr, cmd)).encode(), hashlib.sha256).digest()[:8].hex()
print(json.dumps({"t": "cmd", "c": cmd, "n": ctr, "m": mac}, separators=(",", ":")))
