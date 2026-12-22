# LoRaLAN Garage Door Controller

MicroPython firmware for the **LoRaLAN Garage Door Controller**, a custom board built around an **ESP32-S3** and a **Seeed Wio-SX1262** LoRa module. It opens, closes, and monitors a LiftMaster Security+ opener from Home Assistant over the local-only [LoRaLAN](https://github.com/scottlecomte/LoRaLAN) LoRa network, with no cloud account and no vendor app.

**Write-ups**
- Blog: [The LoRaLAN Garage Door Controller](https://chasingsquirrels.blog/2026/12/21/the-loralan-garage-door-controller/)
- Hackaday.io build log: [LoRaLAN Garage Door Controller](https://hackaday.io/project/206829-loralan-local-only-lora-sensor-network/log/254558-loralan-garage-door-controller)

## Status

Deployed and in daily use. The controller is mounted on the garage ceiling above the opener and is controlled from Home Assistant. It opens and closes the door, toggles the opener light, and reports the door, light, and safety beam state.

## Features

- **Two-way LoRaLAN comms.** The node sends door, light, and safety beam state to the LoRaLAN gateway (on change and on a periodic heartbeat). The gateway sends commands back down to the node.
- **Authenticated commands.** Every command is signed with HMAC-SHA256 and carries a rolling counter. The node accepts only a counter higher than the last one it accepted, so a captured command can't be replayed.
- **Safe transmit.** Transmit is disarmed at boot. A signed `arm` command allows transmit for a short window, then the node disarms itself. `disarm` ends the window early.
- **Opener control.** Talks to the LiftMaster opener over its single-wire control line (the red wire the wall button uses), so the original wall panel stays in place. Supported commands are `open`, `close`, and `light_toggle`.
- **Safety beam check.** The node reads the safety beam line and decodes clear or blocked from its pulse rate. A `close` command is refused while the beam is blocked or its state is unknown.
- **Home Assistant over MQTT.** The door appears as a normal cover, along with the opener light, safety beam status, a 20-minute auto-close when the door is left open, and a hold-open override that pauses auto-close and resets itself at sunset.

## Hardware

- Custom LoRaLAN garage door controller board: ESP32-S3 + Seeed Wio-SX1262 (TCXO)
- 4-pin press-in terminal block for the opener's control, safety beam, and common wires
- Powered over USB-C
- 3D-printed snap-in enclosure, ceiling-mounted above the opener

## How it fits together

```
Home Assistant  <--MQTT-->  Bridge Service  <-->  LoRaLAN WiFi Gateway  <--LoRa-->  Garage Door Controller  <-->  LiftMaster opener
```

The gateway passes LoRa frames to the local network. A small bridge service translates them to MQTT for Home Assistant and signs outgoing commands before they go back down over LoRa.

## Layout

- `main.py`, `boot.py`, `config.py`: main loop, arming, and board config
- `secplus1.py`: Security+ 1.0 wired-bus driver (see License)
- `obst.py`: safety beam decoder
- `bus_safe.py`: keeps the opener bus idle during boot and resets
- `radio.py`, `sx1262_ulora.py`, `lib/lora/`: LoRa radio
- `auth.py`, `proto.py`, `garage.py`: command authentication, packets, and policy
- `dry_contact.py`: optional dry-contact pulse output (disabled)
- `wifi.py`: optional station Wi-Fi + WebREPL for testing
- `secrets.example.py`: copy to `secrets.py` on the board and fill in a random 32-byte hex command key. Never commit `secrets.py`.
- `tests/`, `tools/`: PC unit tests and command-signing helpers

## Setup

1. Install MicroPython on the ESP32-S3.
2. Copy `secrets.example.py` to `secrets.py`, set `CMD_KEY_HEX` to 32 random bytes as hex (`openssl rand -hex 32`), and optionally fill in the Wi-Fi and WebREPL settings for testing.
3. Set the node address and radio settings for your LoRaLAN network in `config.py`.
4. Flash with Thonny: download the firmware files, connect to the board, and save `boot.py`, `main.py`, `config.py`, `secrets.py`, the other `.py` files, and the `lib/` folder to the board.

## Tests

```
cd tests && python3 -m unittest test_all test_node test_dry_contact test_obst
```

## License

This repository is licensed under the **GNU General Public License v2.0** — see [LICENSE](LICENSE).

The Security+ 1.0 driver in `secplus1.py` uses protocol details from [ratgdo/esphome-ratgdo](https://github.com/ratgdo/esphome-ratgdo) (GPL-2.0). The LoRa driver files in `lib/lora/` are from Angus Gratton's MicroPython LoRa driver and are MIT licensed (original license notices kept in the file headers).
