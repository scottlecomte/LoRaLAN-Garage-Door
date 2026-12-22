import sys, types, unittest
import mp_shim
from mp_shim import clock
import dry_contact


class DryContactTests(unittest.TestCase):
    def setUp(self):
        self.pin_log = []
        self._raise_on = None
        mach = types.ModuleType("machine")

        pin_log = self.pin_log
        tests = self

        class Pin:
            IN = 1
            OUT = 2

            def __init__(self, n, mode=None, value=None):
                self.n = n
                pin_log.append((n, mode, value))
                self._value = value

            def value(self, v=None):
                if v is None:
                    return self._value
                if tests._raise_on is not None and v == tests._raise_on:
                    raise RuntimeError("forced")
                self._value = v
                pin_log.append((self.n, "value", v))

        mach.Pin = Pin
        self._old_machine = sys.modules.get("machine")
        sys.modules["machine"] = mach
        self._start = clock.now

    def tearDown(self):
        if self._old_machine is None:
            sys.modules.pop("machine", None)
        else:
            sys.modules["machine"] = self._old_machine

    def test_disabled_holds_low_and_does_not_pulse(self):
        result = dry_contact.pulse(enabled=False, pin=4, duration_ms=500)
        self.assertEqual(result, "disabled")
        self.assertEqual(self.pin_log, [(4, 2, 0)])
        self.assertEqual(clock.now, self._start)

    def test_config_default_is_disabled(self):
        import config
        self.assertFalse(config.DRY_CONTACT_ENABLED)
        self.assertEqual(config.DRY_CONTACT_PIN, 4)
        self.assertEqual(config.DRY_CONTACT_PULSE_MS, 500)
        self.assertTrue(config.SNIFF_ONLY)
        result = dry_contact.pulse()
        self.assertEqual(result, "disabled")
        self.assertEqual(self.pin_log, [(4, 2, 0)])

    def test_pulse_goes_high_then_low(self):
        result = dry_contact.pulse(enabled=True, pin=4, duration_ms=500)
        self.assertEqual(result, "ok")
        self.assertEqual(self.pin_log, [(4, 2, 0), (4, "value", 1), (4, "value", 0)])
        self.assertEqual(clock.now - self._start, 500)

    def test_pulse_goes_low_on_exception(self):
        self._raise_on = 1
        with self.assertRaises(RuntimeError):
            dry_contact.pulse(enabled=True, pin=4, duration_ms=500)
        self.assertIn((4, 2, 0), self.pin_log)
        self.assertIn((4, "value", 0), self.pin_log)
        self.assertNotIn((4, "value", 1), self.pin_log)
        self.assertEqual(clock.now, self._start)


if __name__ == "__main__":
    unittest.main()
