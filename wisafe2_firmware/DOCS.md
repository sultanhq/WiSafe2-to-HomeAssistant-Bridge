# WiSafe2 Nano Protocol 2

Only for a single working Protocol 1 C19HOP-compatible classic Nano ATmega328P 5 V 16 MHz with auto-reset. Uses NikNakk's wisafe2-firmware 0.1.1 image and bundled FireAngelNanoV2. The signature checks the MCU only. Confirm wiring and USB identity yourself. Prefer a stable /dev/serial/by-id path.

1. Install the matching fork integration 1.1.2 and restart Core. Confirm the bridge is online. Keep a copy of the original sketch and a computer with Arduino IDE for recovery.
2. Add https://github.com/sultanhq/WiSafe2-to-HomeAssistant-Bridge under Settings → Apps → App store → Repositories. Install WiSafe2 Nano Protocol 2.
3. Start with action compile and inspect logs. This action needs no serial connection.
4. Set action probe, save and start. This resets the Nano and briefly interrupts monitoring. Wait for Reconnected. Check the printed port against your Nano.
5. Set confirm_port to that exact path and action flash. Save and start once. Keep power and USB stable. Do not reload Core, change USB devices or interrupt the app.
6. Check logs for verification and Reconnected with protocol 2 and radio True. Return action to compile and clear confirm_port. Verify each alarm following manufacturer test instructions and check reception in HA.

HA monitoring is unavailable during maintenance. Keep independent life safety protection in operation. This upgrades only the USB bridge. It cannot correct radio coverage or guarantee detector availability.

If interrupted, wait three minutes for automatic port recovery. Reload WiSafe2 if needed. If the sketch cannot start, restore the original sketch over USB with Arduino IDE and the detected Nano bootloader (57600 old, 115200 new). The app requires live Protocol 1 and cannot rescue a blank board.
