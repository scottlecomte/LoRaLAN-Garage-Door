# Keep the Security+ TX pin from turning Q1 on (high = red bus pulled low
# = a button press), and keep the dry-contact pin (GPIO4 / BUTTON) low so
# the AQY212EH stays open. On rev 6, TX is GPIO41 and RX is GPIO42;
# UART0 on GPIO43/44 is not on the bus.
#
# Call hold_tx_off() and hold_dry_contact_off() from boot.py as early as
# MicroPython allows. UART0 is not touched.


def _default_tx_pin():
    try:
        import config
        return config.SECPLUS_TX_PIN
    except Exception:
        return 41


def hold_tx_off(tx_pin=None):
    """Drive the Security+ TX pin low (Q1 off). Does not touch UART0."""
    if tx_pin is None:
        tx_pin = _default_tx_pin()
    try:
        from machine import Pin
        Pin(tx_pin, Pin.OUT, value=0)
    except Exception:
        pass


def _default_dry_pin():
    try:
        import config
        return config.DRY_CONTACT_PIN
    except Exception:
        return 4


def hold_dry_contact_off(dry_pin=None):
    """Drive the dry-contact pin low (AQY212EH open)."""
    if dry_pin is None:
        dry_pin = _default_dry_pin()
    try:
        from machine import Pin
        Pin(dry_pin, Pin.OUT, value=0)
    except Exception:
        pass


def hold_bus_safe(tx_pin=None, rx_pin=None, obst_pin=None, dry_pin=None):
    """Hold TX and dry-contact low; set RX and obstruction as inputs."""
    try:
        import config
        if tx_pin is None:
            tx_pin = config.SECPLUS_TX_PIN
        if rx_pin is None:
            rx_pin = config.SECPLUS_RX_PIN
        if obst_pin is None:
            obst_pin = config.SECPLUS_OBST_PIN
        if dry_pin is None:
            dry_pin = config.DRY_CONTACT_PIN
    except Exception:
        if tx_pin is None:
            tx_pin = 41
        if rx_pin is None:
            rx_pin = 42
        if obst_pin is None:
            obst_pin = 17
        if dry_pin is None:
            dry_pin = 4

    hold_tx_off(tx_pin)
    hold_dry_contact_off(dry_pin)
    from machine import Pin
    Pin(tx_pin, Pin.OUT, value=0)
    Pin(rx_pin, Pin.IN)
    Pin(obst_pin, Pin.IN)
    Pin(dry_pin, Pin.OUT, value=0)
