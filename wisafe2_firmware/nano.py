"""One-shot HAOS upgrade for a live legacy WiSafe2 Nano."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
from urllib.request import Request, urlopen

ROOT = Path("/opt/wisafe2")


def service(action, **data):
    request = Request("http://supervisor/core/api/services/wisafe2/nano?return_response",
                      json.dumps(dict(action=action, **data)).encode(),
                      {"Content-Type": "application/json",
                       "Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]})
    with urlopen(request, timeout=25) as response:
        return json.load(response)["service_response"]


def compile_hex(out):
    source = ROOT / "firmware/Arduino"
    subprocess.run(["arduino-cli", "--config-file", ROOT / "arduino-cli.yaml",
                    "compile", "--fqbn", "arduino:avr:nano:cpu=atmega328old",
                    "--libraries", source / "libraries", "--output-dir", out,
                    source / "FireAngelNanoV2"], timeout=300, check=True)
    image = out / "FireAngelNanoV2.ino.hex"
    if not image.is_file():
        raise RuntimeError("V2 image missing")
    return image


def program(port, image, write):
    tool, = (ROOT / "arduino-data/packages/arduino/tools/avrdude").glob("*/bin/avrdude")
    for speed in ("115200", "57600"):
        cmd = [tool, "-C", tool.parents[1] / "etc/avrdude.conf",
               "-p", "atmega328p", "-c", "arduino", "-P", port, "-b", speed]
        try:
            subprocess.run(cmd + ["-n"], timeout=18, check=True)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            continue
        print("ATmega328P responded at", speed)
        if write:
            subprocess.run(cmd + ["-D", "-U", f"flash:w:{image}:i"], timeout=45, check=True)
            print("Flash verified by avrdude")
        return
    raise RuntimeError("No compatible bootloader responded. No write attempted")


def upgrade(options, image):
    action = options["action"]
    if action not in ("probe", "flash"):
        raise ValueError("Expected probe or flash")
    status = service("status")
    port = status["port"]
    print("Integration port", port, "protocol", status["protocol"])
    if not port.startswith("/dev/") or not Path(port).is_char_device():
        raise RuntimeError("Bridge port unavailable")
    if action == "flash" and options.get("confirm_port") != port:
        raise RuntimeError("Set confirm_port to the exact port from probe")
    token = secrets.token_hex(16)
    service("pause", token=token, port=port)
    try:
        program(port, image, action == "flash")
    finally:
        service("resume", token=token)
    for _ in range(45):
        time.sleep(2)
        state = service("status")
        if (state["online"] and state["port"] == port
                and state["protocol"] == (2 if action == "flash" else 1)
                and (action == "probe" or state["radio"] is True)):
            print("Reconnected", state)
            return
    raise RuntimeError("Bridge recovery unconfirmed. Check WiSafe2 before retrying")


if __name__ == "__main__":
    options = json.loads(Path("/data/options.json").read_text())
    with tempfile.TemporaryDirectory() as directory:
        image = compile_hex(Path(directory))
        print("Protocol 2 build complete")
        if options["action"] != "compile":
            upgrade(options, image)
