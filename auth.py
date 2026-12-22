# Command authentication: HMAC-SHA256 truncated to 8 bytes + monotonic counter.
# The key lives in secrets.py (never committed). The bridge service holds the
# same key and the sending counter. The node persists the last accepted counter.
#
# mac = HMAC-SHA256(key, "<node>|<ctr>|<cmd>")[:8].hex()   (16 hex chars)

try:
    import hashlib
except ImportError:  # pragma: no cover
    import uhashlib as hashlib

try:
    import ubinascii as binascii
except ImportError:
    import binascii


def hmac_sha256(key, msg):
    block = 64
    if len(key) > block:
        key = hashlib.sha256(key).digest()
    key = key + b"\x00" * (block - len(key))
    ipad = bytes(b ^ 0x36 for b in key)
    opad = bytes(b ^ 0x5C for b in key)
    inner = hashlib.sha256(ipad + msg).digest()
    return hashlib.sha256(opad + inner).digest()


def make_mac(key, node, ctr, cmd):
    msg = ("%d|%d|%s" % (node, ctr, cmd)).encode()
    return binascii.hexlify(hmac_sha256(key, msg)[:8]).decode()


def _eq(a, b):
    # constant-time-ish compare
    if len(a) != len(b):
        return False
    r = 0
    for x, y in zip(a, b):
        r |= ord(x) ^ ord(y)
    return r == 0


class Auth:
    def __init__(self, key, node, counter_file):
        self.key = key
        self.node = node
        self._file = counter_file
        self.last_ctr = self._load()

    def _load(self):
        try:
            with open(self._file) as f:
                return int(f.read().strip())
        except Exception:
            return 0

    def _save(self):
        try:
            with open(self._file, "w") as f:
                f.write(str(self.last_ctr))
        except Exception as e:
            print("ctr save failed:", e)

    def check(self, ctr, cmd, mac):
        """Return 'ok', 'dup', 'stale' or 'bad_mac'. Does not change state."""
        if not isinstance(mac, str) or not _eq(mac, make_mac(self.key, self.node, ctr, cmd)):
            return "bad_mac"
        if ctr == self.last_ctr:
            return "dup"
        if ctr < self.last_ctr:
            return "stale"
        return "ok"

    def accept(self, ctr):
        """Persist BEFORE executing, so a crash can never replay the command."""
        self.last_ctr = ctr
        self._save()
