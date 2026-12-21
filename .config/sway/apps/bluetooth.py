#!/usr/bin/env python3
"""A lightweight, modal Bluetooth picker for BlueZ.

Requires Python 3.10+, BlueZ (bluetoothctl), busctl and a recent fzf.
Run in a terminal; no additional daemon, dependencies or config files.
notify-send is optional.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

BLUEZ = "org.bluez"
ADAPTER = BLUEZ + ".Adapter1"
DEVICE = BLUEZ + ".Device1"
BATTERY = BLUEZ + ".Battery1"
ENV = {**os.environ, "LC_ALL": "C.UTF-8"}
SCAN_SECONDS = 8
RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
GREEN, CYAN, YELLOW, RED = "\033[32m", "\033[36m", "\033[33m", "\033[31m"


class BluetoothError(Exception):
    pass


def display(value):
    # Bluetooth names are supplied by other devices, not trusted terminal text.
    return "".join(c if c.isprintable() else "?" for c in str(value))


def fit(value, width):
    result, size = [], 0
    for char in display(value):
        cells = 0 if unicodedata.combining(char) else (
            2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        )
        if size + cells > width:
            break
        result.append(char)
        size += cells
    return "".join(result) + " " * (width - size)


def command(*args, timeout=15):
    try:
        return subprocess.run(
            args, capture_output=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=ENV,
        )
    except subprocess.TimeoutExpired as exc:
        raise BluetoothError(f"{args[0]} did not respond in time.") from exc
    except OSError as exc:
        raise BluetoothError(display(exc)) from exc


def bus(*args, timeout=15, json_output=False):
    options = ["busctl", "--system", f"--timeout={timeout}s"]
    if json_output:
        options.append("--json=short")
    proc = command(*options, *args, timeout=timeout + 2)
    if proc.returncode:
        # Keep errors visible in the picker rather than exiting after a failure.
        raise BluetoothError(display(proc.stderr.strip() or "BlueZ command failed"))
    return proc.stdout


def properties(interfaces, interface):
    return {
        name: value.get("data") if isinstance(value, dict) and "data" in value else value
        for name, value in interfaces.get(interface, {}).items()
    }


@dataclass(frozen=True)
class Adapter:
    path: str
    address: str
    powered: bool


@dataclass(frozen=True)
class Device:
    path: str
    address: str
    name: str
    kind: str
    paired: bool
    connected: bool
    battery: int | None
    trusted: bool = False

    @property
    def saved(self):
        return self.paired or self.trusted


@dataclass(frozen=True)
class Snapshot:
    adapter: Adapter
    devices: list[Device]


TYPES = {
    "audio-headphones": "Headphones",
    "audio-headset": "Headset",
    "audio-card": "Audio",
    "audio-speakers": "Speaker",
    "audio-speaker": "Speaker",
    "input-keyboard": "Keyboard",
    "input-mouse": "Mouse",
    "input-gaming": "Controller",
    "input-tablet": "Tablet",
    "phone": "Phone",
    "computer": "Computer",
    "camera-photo": "Camera",
    "video-display": "Display",
}


def parse_objects(output):
    """Parse busctl's structured ObjectManager reply, without parsing names."""
    try:
        objects = json.loads(output)["data"]
        # A method return is an array of arguments; GetManagedObjects has one.
        if isinstance(objects, list):
            if len(objects) != 1:
                raise ValueError("unexpected argument count")
            objects = objects[0]
        if not isinstance(objects, dict):
            raise ValueError("expected an object dictionary")
        adapters, devices = [], []
        for path, interfaces in objects.items():
            if ADAPTER in interfaces:
                p = properties(interfaces, ADAPTER)
                adapters.append(Adapter(path, str(p.get("Address", "")),
                                        p.get("Powered") is True))
            if DEVICE not in interfaces:
                continue
            p = properties(interfaces, DEVICE)
            address = str(p.get("Address", ""))
            name = p.get("Alias") or p.get("Name") or address
            if name.replace("-", ":").casefold() == address.casefold():
                name = "Unknown device " + address[-8:]
            battery = properties(interfaces, BATTERY).get("Percentage")
            if type(battery) is not int or not 0 <= battery <= 100:
                battery = None
            device = Device(
                path, address, name, TYPES.get(p.get("Icon"), "—"),
                p.get("Paired") is True or p.get("Bonded") is True,
                p.get("Connected") is True, battery,
                p.get("Trusted") is True,
            )
            devices.append((p.get("Adapter"), device))
        return sorted(adapters, key=lambda a: a.path), devices
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BluetoothError("Could not read BlueZ's device information.") from exc


def snapshot(adapter_path=None):
    adapters, devices = parse_objects(bus(
        "call", BLUEZ, "/", "org.freedesktop.DBus.ObjectManager",
        "GetManagedObjects", json_output=True,
    ))
    if not adapters:
        raise BluetoothError("No Bluetooth controller found. Check your adapter and bluetooth.service.")
    adapter = next((a for a in adapters if a.path == adapter_path), None)
    if adapter is None and len(adapters) > 1:
        # Use bluetoothctl's default controller on a multi-controller machine.
        proc = command("bluetoothctl", "show", timeout=5)
        match = re.search(r"^Controller ([0-9A-Fa-f:]+)", proc.stdout, re.M)
        if match:
            adapter = next((a for a in adapters
                            if a.address.casefold() == match[1].casefold()), None)
        if adapter is None:
            raise BluetoothError("Could not identify the default Bluetooth controller.")
    adapter = adapter or adapters[0]
    return Snapshot(adapter, [d for owner, d in devices if owner == adapter.path])


def visible_devices(state, discovered=False):
    devices = [d for d in state.devices
               if d.saved or d.connected or (state.adapter.powered and discovered)]
    return sorted(devices, key=lambda d: (
        not d.connected, not d.saved, d.name.casefold(), d.address,
    ))


def notify(message):
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-a", "Bluetooth", "-i", "bluetooth",
                 "Bluetooth", display(message)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


@lru_cache(maxsize=1)
def supports_footer():
    try:
        proc = command("fzf", "--version", timeout=2)
        match = re.match(r"(\d+)\.(\d+)", proc.stdout)
        return bool(match and tuple(map(int, match.groups())) >= (0, 63))
    except BluetoothError:
        return False


def choose(devices, header, search=False, focus=0):
    width = max(25, shutil.get_terminal_size((86, 24)).columns - 10)
    # Use the available width rather than growing the terminal window.
    show_type = width >= 55
    show_battery = width >= 36
    name_width = max(10, width - 11 - (13 if show_type else 0)
                     - (10 if show_battery else 0))

    def columns(name, kind, battery, state, color=RESET, battery_color=RESET):
        fields = [fit(name, name_width)]
        if show_type:
            fields.append(fit(kind, 11))
        if show_battery:
            fields.append(battery_color + fit(battery, 8) + RESET)
        fields.append(color + state + RESET)
        return "  ".join(fields)

    rows = []
    counts = Counter(d.name for d in devices)
    for i, d in enumerate(devices, 1):
        name = d.name
        if counts[name] > 1:
            suffix = " [" + d.address[-5:] + "]"
            name = fit(name, max(1, name_width - len(suffix))).rstrip() + suffix
        status, color = (
            ("Connected", GREEN) if d.connected else
            ("Paired", CYAN) if d.paired else
            ("Trusted", CYAN) if d.trusted else ("Unpaired", DIM)
        )
        battery = "—" if d.battery is None else f"{d.battery}%"
        battery_color = DIM if d.battery is None else (
            RED if d.battery <= 15 else YELLOW if d.battery <= 30 else GREEN
        )
        rows.append(f"{i}\t" + columns(name, d.kind, battery, status,
                                        color, battery_color))

    hint = ("Ctrl+j/k navigate   Enter connect/disconnect   Esc back" if search else
            "j/k navigate   g/G first/last   / search   Enter connect/disconnect\n"
            "r discover     p pair           f forget   t toggle   q/Esc close")
    header = list(header)
    if not supports_footer():
        header.append(hint)
    if devices:
        header += ["", BOLD + columns("DEVICE", "TYPE", "BATTERY", "STATUS") + RESET]
    else:
        header += ["", "No devices to show."]
        rows.append("0\t" + DIM + "—" + RESET)
    options = [
        "fzf", "--layout=reverse", "--height=100%", "--border=sharp",
        "--border-label= Bluetooth ", "--padding=1,2", "--highlight-line",
        "--ansi", "--no-sort", "--no-multi", "--no-separator",
        "--info=inline-right" if search else "--info=hidden",
        r"--delimiter=\t", "--with-nth=2..", "--header=" + "\n".join(header),
        "--bind=ctrl-j:down,ctrl-k:up,esc:abort",
    ]
    if supports_footer():
        options.append("--footer=" + hint)
    if search:
        options += ["--prompt=Search > ", "--expect=enter"]
    else:
        options += ["--no-input", "--disabled", "--expect=/,r,p,f,t,q,enter",
                    "--bind=j:down,k:up,g:first,G:last"]
    # Preserve the selected row when returning from an action or search.
    if devices and focus > 0:
        options.append(f"--bind=start:pos({min(focus + 1, len(devices))})")
    env = os.environ.copy()
    env.pop("FZF_DEFAULT_OPTS", None)
    env.pop("FZF_DEFAULT_OPTS_FILE", None)
    proc = subprocess.run(options, input="\n".join(rows) + ("\n" if rows else ""),
                          stdout=subprocess.PIPE, encoding="utf-8",
                          errors="replace", env=env)
    if proc.returncode in (1, 130):
        return "escape", None, focus
    if proc.returncode:
        raise BluetoothError("fzf failed. A recent version with --no-input is required.")
    lines = proc.stdout.split("\n")
    action = lines[0] or "enter"
    index, selected = focus, None
    if len(lines) > 1:
        number = lines[1].split("\t", 1)[0]
        if number.isdigit() and 0 < int(number) <= len(devices):
            index = int(number) - 1
            selected = devices[index]
    return action, selected, index


def discover(adapter):
    if not adapter.powered:
        raise BluetoothError("Bluetooth is off. Press t to enable it first.")
    print(f"Discovering devices for {SCAN_SECONDS} seconds…", flush=True)
    # Discovery belongs to a D-Bus client; keep bluetoothctl alive for the scan.
    proc = command("bluetoothctl", "--timeout", str(SCAN_SECONDS),
                   "scan", "on", timeout=SCAN_SECONDS + 5)
    output = proc.stdout + proc.stderr
    if "Failed to start discovery" in output or (
        proc.returncode and "Discovery started" not in output
        and "Discovering: yes" not in output
    ):
        raise BluetoothError(display(output.strip().splitlines()[-1])
                             if output.strip() else "Discovery failed.")
    return "Discovery complete · p pairs an unpaired device."


def toggle_connection(device):
    if not device.connected and not device.paired:
        raise BluetoothError("Press p to pair this device first.")
    method = "Disconnect" if device.connected else "Connect"
    print(f"{'Disconnecting' if device.connected else 'Connecting'} {display(device.name)}…", flush=True)
    bus("call", BLUEZ, device.path, DEVICE, method, timeout=35)
    return f"{'Disconnected' if device.connected else 'Connected'}: {display(device.name)}"


def toggle_power(adapter):
    bus("set-property", BLUEZ, adapter.path, ADAPTER, "Powered",
        "b", "false" if adapter.powered else "true")
    return "Bluetooth disabled." if adapter.powered else "Bluetooth enabled."


def forget(adapter, device):
    if not device.saved:
        raise BluetoothError("This device is not saved.")
    print(f"Forget {display(device.name)!r}? This removes its saved pairing.")
    print("A connected device will also be disconnected.")
    try:
        confirmed = input("Confirm [y/N]: ").strip().lower() in {"y", "yes"}
    except EOFError:
        confirmed = False
    if not confirmed:
        return "Forget cancelled."
    bus("call", BLUEZ, adapter.path, ADAPTER, "RemoveDevice", "o", device.path)
    return f"Forgot {display(device.name)}."


def pair(adapter, device):
    if not adapter.powered:
        raise BluetoothError("Bluetooth is off. Press t to enable it first.")
    if device.paired:
        raise BluetoothError("Already paired. Use Enter to connect or disconnect.")
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", device.address):
        raise BluetoothError("Device has an invalid Bluetooth address.")
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", adapter.address):
        raise BluetoothError("Controller has an invalid Bluetooth address.")

    # Use the real interactive BlueZ agent so passkeys and confirmations work.
    # Do not automatically accept an authentication request.
    print(f"Pairing {display(device.name)} ({device.address}).", flush=True)
    print("Keep the device in pairing mode. Confirm any matching passkey.")
    print("When pairing finishes, type quit to return to the device list.")
    help_text = command("bluetoothctl", "--help", timeout=5).stdout
    args = ["bluetoothctl", "--agent", "KeyboardDisplay"]
    if "--init-script" in help_text:
        # Recent BlueZ supports startup commands while retaining interactive input.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as script:
            script.write(f"select {adapter.address}\npair {device.address}\n")
            script.flush()
            subprocess.run([*args, "--init-script", script.name], env=ENV)
    else:
        print(f"At the Bluetooth prompt: select {adapter.address}")
        print(f"Then: pair {device.address}")
        subprocess.run(args, env=ENV)
    current = snapshot(adapter.path)
    updated = next((d for d in current.devices if d.address == device.address), None)
    if updated and updated.paired:
        return f"Paired: {display(device.name)}"
    return "Pairing not completed. If needed, discover again and retry."


def main():
    missing = [name for name in ("bluetoothctl", "busctl", "fzf")
               if not shutil.which(name)]
    if missing:
        raise BluetoothError("Missing dependencies: " + ", ".join(missing))
    state = snapshot()
    show_discovered, search, focus, message = False, False, 0, ""
    while True:
        devices = visible_devices(state, show_discovered)
        connected = [display(d.name) for d in devices if d.connected]
        if not state.adapter.powered:
            status = YELLOW + "● " + RESET + "Bluetooth disabled"
        elif connected:
            status = GREEN + "● " + RESET + "Connected: " + BOLD + ", ".join(connected) + RESET
        else:
            status = CYAN + "● " + RESET + "Bluetooth enabled · No connected devices"
        mode = "Paired + discovered devices" if show_discovered else "Paired devices"
        header = [status, DIM + mode + RESET]
        if not devices and state.adapter.powered and not show_discovered:
            header.append("Press r to discover devices.")
        if message:
            header.append(message)

        action, device, focus = choose(devices, header, search, focus)
        if action == "/":
            search = True
            continue
        if action == "escape":
            if search:
                search = False
                continue
            return
        if action == "q":
            return
        search, message = False, ""
        try:
            # Re-read before mutating; a device can disconnect while fzf is open.
            state = snapshot(state.adapter.path)
            device = next((d for d in state.devices if device and d.path == device.path), None)
            if action == "r":
                message = discover(state.adapter)
                show_discovered = True
            elif action == "t":
                message = toggle_power(state.adapter)
                show_discovered = False
                notify(message)
            elif action in {"enter", "p", "f"}:
                if device is None:
                    raise BluetoothError("Select an available device first.")
                if action == "enter":
                    if not state.adapter.powered:
                        raise BluetoothError("Bluetooth is off. Press t to enable it.")
                    message = toggle_connection(device)
                    notify(message)
                elif action == "p":
                    message = pair(state.adapter, device)
                else:
                    message = forget(state.adapter, device)
        except BluetoothError as exc:
            message = RED + display(exc) + RESET
        try:
            state = snapshot(state.adapter.path)
        except BluetoothError as exc:
            message = RED + display(exc) + RESET


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except BluetoothError as exc:
        print(f"Bluetooth: {exc}", file=sys.stderr)
        if sys.stdin.isatty():
            try:
                input("Press Enter to close.")
            except (EOFError, KeyboardInterrupt):
                pass
        sys.exit(1)
