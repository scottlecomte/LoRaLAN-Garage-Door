# Dry-contact wall-button fallback.
# GPIO4 (BUTTON net) drives U4 AQY212EH PhotoMOS LED through 560 Ω to GND.
# High = LED on = output shorts CN1 pin 4 (I/O_4) to board GND/white.
#
# pulse() closes the contact for DRY_CONTACT_PULSE_MS, then drives the pin
# low even if the wait is interrupted. It is a no-op unless
# DRY_CONTACT_ENABLED is True. Nothing in this firmware calls pulse().


def _defaults(pin, duration_ms, enabled):
    try:
        import config
        if pin is None:
            pin = config.DRY_CONTACT_PIN
        if duration_ms is None:
            duration_ms = config.DRY_CONTACT_PULSE_MS
        if enabled is None:
            enabled = config.DRY_CONTACT_ENABLED
    except Exception:
        if pin is None:
            pin = 4
        if duration_ms is None:
            duration_ms = 500
        if enabled is None:
            enabled = False
    return pin, duration_ms, bool(enabled)


def _drive_low(pin):
    from machine import Pin
    Pin(pin, Pin.OUT, value=0)


def pulse(pin=None, duration_ms=None, enabled=None):
    """Close the dry contact for duration_ms, then guarantee it is open.

    Returns 'ok' after a pulse, or 'disabled' without driving the pin high
    if DRY_CONTACT_ENABLED is False. The pin is held low in either case.
    """
    pin, duration_ms, enabled = _defaults(pin, duration_ms, enabled)
    if not enabled:
        try:
            _drive_low(pin)
        except Exception:
            pass
        return "disabled"

    from machine import Pin
    import time

    out = Pin(pin, Pin.OUT, value=0)
    try:
        out.value(1)
        time.sleep_ms(int(duration_ms))
        return "ok"
    finally:
        try:
            out.value(0)
        except Exception:
            try:
                _drive_low(pin)
            except Exception:
                pass
