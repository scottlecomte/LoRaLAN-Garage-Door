# LoRaLAN garage door controller. Runs on every reset, as early as
# MicroPython will let us. Hold the Security+ TX pin (GPIO41) and the
# dry-contact pin (GPIO4 / BUTTON) low so Q1 and the AQY212EH stay off
# before main.py starts.
#
# UART0 on GPIO43/44 is not on the bus, so the console is left alone.
# The USB console grace (BOOT_GRACE_S, Ctrl-C) is in main.py.
try:
    import bus_safe
    bus_safe.hold_tx_off()
    bus_safe.hold_dry_contact_off()
except Exception:
    pass
