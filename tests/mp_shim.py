# Lets the MicroPython modules import under CPython: a fake, controllable clock.
import sys, time, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

class Clock:
    now = 1000
clock = Clock()
time.ticks_ms = lambda: clock.now
time.ticks_diff = lambda a, b: a - b
time.ticks_add = lambda a, b: a + b
def _sleep_ms(ms):
    clock.now += ms
time.sleep_ms = _sleep_ms

def advance(ms):
    clock.now += ms

class FakeUart:
    def __init__(self):
        self.rx = bytearray()
        self.written = []
        self.echo = True
    def any(self):
        return len(self.rx)
    def read(self, n=None):
        n = len(self.rx) if n is None else n
        out = bytes(self.rx[:n]); del self.rx[:n]; return out
    def write(self, b):
        self.written.append(bytes(b))
        if self.echo:
            self.rx.extend(b)   # half-duplex bus: we hear ourselves
        return len(b)
