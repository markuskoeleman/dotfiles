#!/usr/bin/env python3
"""A small, modal Wi-Fi picker for NetworkManager.

Requirements: Python 3.10+, nmcli, recent fzf; notify-send is optional.
Run in a terminal. No services, config files, or stored credentials.

Normal mode: j/k navigate, g/G first/last, Enter connect, / search,
             r refresh, d disconnect, f forget, t toggle Wi-Fi, q/Esc close.
Search mode: type to filter, Ctrl+j/k navigate, Enter connect, Esc back.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache

NM_ENV = {**os.environ, "LC_ALL": "C.UTF-8"}
MAC = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
WIFI_TYPES = {"wifi", "802-11-wireless"}
MISSING = {"", "--"}


class NetworkError(Exception):
    pass


def display(value):
    """SSID/profile names are data, never control sequences or commands."""
    return "".join(char if char.isprintable() else "?" for char in value)


def terse_fields(line):
    """Undo nmcli --terse --escape yes's colon/backslash escaping."""
    fields = [""]
    i = 0
    while i < len(line):
        char = line[i]
        if char == "\\" and i + 1 < len(line) and line[i + 1] in (":", "\\"):
            i += 1
            fields[-1] += line[i]
        elif char == ":":
            fields.append("")
        else:
            fields[-1] += char
        i += 1
    return fields


def nm_read(*args, timeout=15):
    try:
        proc = subprocess.run(
            ["nmcli", "--colors", "no", "--escape", "yes", *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", env=NM_ENV, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise NetworkError("NetworkManager did not respond in time") from exc
    if proc.returncode:
        raise NetworkError(display(proc.stderr.strip() or "NetworkManager command failed"))
    return proc.stdout


def nm_action(*args):
    """Keep the terminal attached for NetworkManager's own password prompt."""
    return subprocess.run(
        ["nmcli", "--colors", "no", "--ask", *args],
        env=NM_ENV,
    ).returncode == 0


def notify(message):
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-a", "Wi-Fi", "-i", "network-wireless",
                 "Wi-Fi", display(message)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


@dataclass(frozen=True)
class AccessPoint:
    ssid: str
    bssid: str
    signal: int
    security: str
    device: str
    active: bool
    frequency: int = 0  # MHz, reported by NetworkManager


@dataclass(frozen=True)
class Profile:
    uuid: str
    ssid: str
    key_mgmt: str
    device: str = ""
    bssid: str = ""
    priority: int = 0
    name: str = ""


@dataclass(frozen=True)
class Network:
    ap: AccessPoint
    profile: Profile | None = None

    @property
    def state(self):
        return "Connected" if self.ap.active else "Saved" if self.profile else ""


@dataclass(frozen=True)
class Snapshot:
    enabled: bool
    networks: list[Network]
    connected: dict[str, str]
    warning: str = ""


def radio_enabled():
    status = nm_read("radio", "wifi").strip()
    if status not in {"enabled", "disabled"}:
        raise NetworkError(f"Unexpected Wi-Fi radio state: {display(status)}")
    return status == "enabled"


def parse_aps(output):
    aps = []
    for line in output.splitlines():
        fields = terse_fields(line)
        if len(fields) not in (6, 7):
            continue
        active, ssid, bssid, signal, security, device = fields[:6]
        frequency = 0
        if len(fields) == 7:
            match = re.fullmatch(r"\s*(\d+)(?:\s+MHz)?\s*", fields[6])
            if match:
                frequency = int(match[1])
        if ssid in MISSING or not MAC.fullmatch(bssid) or device in MISSING:
            continue  # Hidden SSIDs and incomplete scan entries aren't selectable.
        try:
            signal = int(signal)
        except ValueError:
            continue
        if not 0 <= signal <= 100:
            continue
        security = " ".join(sorted(set(security.upper().split())))
        aps.append(AccessPoint(ssid, bssid.upper(), signal, security or "--",
                               device, active in {"*", "yes"}, frequency))
    return aps


def scan(force=False):
    return parse_aps(nm_read(
        "--terse", "--fields", "IN-USE,SSID,BSSID,SIGNAL,SECURITY,DEVICE,FREQ",
        "device", "wifi", "list", "--rescan", "yes" if force else "no",
        timeout=25 if force else 8,
    ))


def list_connected():
    connected = {}
    output = nm_read("--terse", "--fields", "DEVICE,TYPE,STATE,CONNECTION",
                     "device", "status")
    for line in output.splitlines():
        fields = terse_fields(line)
        if len(fields) == 4:
            device, kind, state, name = fields
            if kind in WIFI_TYPES and state.startswith("connected"):
                connected[device] = name
    return connected


def parse_profiles(output):
    """Parse named properties in nmcli's terse multiline detail format.

    Multiline values may contain colons (SSID/BSSID); split only the first.
    """
    profiles, data = [], {}

    def add_profile():
        uuid = data.get("connection.uuid", "")
        ssid = data.get("802-11-wireless.ssid", "")
        if not UUID.fullmatch(uuid) or ssid in MISSING:
            return
        try:
            priority = int(data.get("connection.autoconnect-priority", 0))
        except ValueError:
            priority = 0
        profiles.append(Profile(
            uuid, ssid, data.get("802-11-wireless-security.key-mgmt", ""),
            data.get("connection.interface-name", ""),
            data.get("802-11-wireless.bssid", ""), priority,
        ))

    for line in output.splitlines():
        field, sep, value = line.partition(":")
        if not sep:
            continue
        if field == "connection.uuid" and data:
            add_profile()
            data = {}
        data[field] = value
    add_profile()
    return profiles


def list_profiles():
    ids, names = [], {}
    output = nm_read("--terse", "--fields", "UUID,TYPE,NAME", "connection", "show")
    for line in output.splitlines():
        fields = terse_fields(line)
        if len(fields) == 3 and UUID.fullmatch(fields[0]) and fields[1] in WIFI_TYPES:
            ids.extend(("uuid", fields[0]))
            names[fields[0]] = fields[2]
    if not ids:
        return []
    # Fetch all Wi-Fi profile details in one call, not one process per profile.
    fields = ("connection.uuid,802-11-wireless.ssid,"
              "802-11-wireless-security.key-mgmt,connection.interface-name,"
              "802-11-wireless.bssid,connection.autoconnect-priority")
    output = nm_read("--terse", "--mode", "multiline", "--fields", fields,
                     "connection", "show", *ids)
    return [replace(profile, name=names.get(profile.uuid, ""))
            for profile in parse_profiles(output)]


def compatible(profile, ap):
    """Only mark plausible matches as saved; NM validates the final activation."""
    if profile.ssid != ap.ssid:
        return False
    if profile.device not in MISSING and profile.device != ap.device:
        return False
    if profile.bssid not in MISSING and profile.bssid.upper() != ap.bssid:
        return False
    key = profile.key_mgmt
    security = set(ap.security.split())
    enterprise = "802.1X" in security
    if key in MISSING:
        return security == {"--"}
    if key == "none":
        return security == {"--"} or "WEP" in security
    if key == "wpa-psk":
        return not enterprise and bool({"WPA1", "WPA2", "WPA"} & security)
    if key == "sae":
        return not enterprise and "WPA3" in security
    if key in {"wpa-eap", "wpa-eap-suite-b-192", "ieee8021x"}:
        return enterprise
    if key == "owe":
        return "OWE" in security
    return False


def group_networks(aps, profiles):
    """One row per SSID/security, keeping the actual AP used for activation."""
    groups = {}
    for ap in aps:
        groups.setdefault((ap.ssid, ap.security), []).append(ap)

    networks = []
    for members in groups.values():
        members.sort(key=lambda ap: (not ap.active, -ap.signal, ap.bssid, ap.device))
        active = next((ap for ap in members if ap.active), None)
        if active:
            networks.append(Network(active))
            continue
        matches = [(p, ap) for ap in members for p in profiles if compatible(p, ap)]
        if matches:
            # Prefer a compatible saved profile, then signal strength.
            profile, ap = min(matches, key=lambda x: (
                -x[0].priority, -x[1].signal, x[0].uuid, x[1].bssid))
            networks.append(Network(ap, profile))
        else:
            networks.append(Network(members[0]))

    return sorted(networks, key=lambda n: (
        not n.ap.active, n.profile is None, -n.ap.signal,
        n.ap.ssid.casefold(), n.ap.security, n.ap.bssid))


def snapshot(force=False):
    if not radio_enabled():
        return Snapshot(False, [], {})
    warnings = []
    if force:
        print("Refreshing Wi-Fi networks...", flush=True)
    try:
        aps = scan(force)
        if not aps and not force:
            print("Scanning for Wi-Fi networks...", flush=True)
            aps = scan(True)
    except NetworkError:
        warnings.append("Scan failed; press r to try again.")
        # Still show cached networks after a failed forced refresh.
        try:
            aps = scan(False)
        except NetworkError:
            aps = []
    try:
        connected = list_connected()
    except NetworkError:
        connected = {}
        warnings.append("Connection status unavailable.")
    # Scan output supplies SSID, which may differ from the saved profile name.
    connected.update({ap.device: ap.ssid for ap in aps if ap.active})
    profiles = []
    if aps:
        try:
            profiles = list_profiles()
        except NetworkError:
            # nmcli wifi connect can still select a compatible existing profile.
            warnings.append("Saved profiles unavailable; NetworkManager will select a profile.")
    return Snapshot(True, group_networks(aps, profiles), connected, " ".join(warnings))


# Use the terminal's own palette rather than hard-coding theme colours.
RESET = "\x1b[0m"
BOLD = "\x1b[1m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
RED = "\x1b[31m"
CYAN = "\x1b[36m"


def cell_width(char):
    if unicodedata.combining(char) or unicodedata.category(char) in {"Mn", "Me"}:
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


def fit(value, width):
    """Pad/truncate a column in terminal cells, including wide SSID characters."""
    size = sum(map(cell_width, value))
    if size <= width:
        return value + " " * (width - size)
    result = []
    used = 0
    for char in value:
        cells = cell_width(char)
        if used + cells > width - 1:
            break
        result.append(char)
        used += cells
    return "".join(result) + "…" + " " * (width - used - 1)


def signal_label(signal):
    filled = (signal + 24) // 25
    bars = "▂▄▆█"[:filled] + "·" * (4 - filled)
    colour = GREEN if signal >= 70 else YELLOW if signal >= 40 else RED
    return f"{colour}{bars}{RESET} {signal:>3}%"


def security_label(ap):
    if ap.security == "--":
        return "Open"
    # More readable order than nmcli's internal normalization.
    return " ".join(sorted(ap.security.split(), key=lambda token: (token == "802.1X", token)))


def band_label(frequency):
    if 2400 <= frequency < 2500:
        return "2.4 GHz"
    if 5000 <= frequency < 5925:
        return "5 GHz"
    if 5925 <= frequency <= 7125:
        return "6 GHz"
    if 57000 <= frequency <= 71000:
        return "60 GHz"
    return "—"


def menu_rows(state, columns=None):
    if not state.enabled:
        return "0\tWi-Fi disabled — t to enable\n", ""
    if not state.networks:
        return "0\tNo networks found — r to refresh\n", ""

    terminal_width = columns or shutil.get_terminal_size(fallback=(88, 30)).columns
    # Account for the frame, padding, selection pointer and scrollbar.
    available = max(40, min(90, terminal_width - 10))
    security_width = min(18, max(8, *(len(security_label(n.ap)) for n in state.networks)))
    signal_width = 9  # four bars, space, and a right-aligned percentage
    status_width = 9
    band_width = 7
    network_width = max(12, available - band_width - signal_width - security_width - status_width - 8)

    rows = []
    for i, n in enumerate(state.networks, 1):
        ap = n.ap
        security = fit(security_label(ap), security_width)
        if ap.security == "--":
            security = YELLOW + security + RESET
        status = fit(n.state, status_width)
        if ap.active:
            status = GREEN + BOLD + status + RESET
        elif n.profile:
            status = CYAN + status + RESET
        rows.append(f"{i}\t{fit(display(ap.ssid), network_width)}  "
                    f"{fit(band_label(ap.frequency), band_width)}  "
                    f"{signal_label(ap.signal)}  {security}  {status}")
    headings = (f"{fit('NETWORK', network_width)}  {fit('BAND', band_width)}  "
                f"{fit('SIGNAL', signal_width)}  "
                f"{fit('SECURITY', security_width)}  {fit('STATUS', status_width)}")
    return "\n".join(rows) + "\n", BOLD + headings + RESET


@lru_cache(maxsize=1)
def supports_footer():
    """Footer was added in fzf 0.63; older versions get header key hints."""
    try:
        version = subprocess.run(["fzf", "--version"], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True, timeout=2).stdout
        match = re.match(r"(\d+)\.(\d+)", version)
        return bool(match and tuple(map(int, match.groups())) >= (0, 63))
    except (OSError, subprocess.TimeoutExpired):
        return False


def choose(rows, title, header_parts, hint, search, actions):
    """Run the same modal fzf UI for the network and saved-profile lists."""
    footer = supports_footer()
    header_parts = list(header_parts)
    if not footer:
        header_parts.append(hint)
    options = [
        "fzf", "--layout=reverse", "--height=100%", "--border=sharp",
        "--border-label= " + title + " ", "--padding=1,2", "--highlight-line", "--ansi",
        "--info=inline-right" if search else "--info=hidden", "--no-sort",
        r"--delimiter=\t", "--with-nth=2..", "--no-multi", "--header=" + "\n".join(header_parts),
        "--bind=ctrl-j:down,ctrl-k:up,esc:abort",
    ]
    if footer:
        options += ["--footer=" + hint]
    if search:
        options += ["--prompt=Search > ", "--expect=enter"]
    else:
        options += ["--no-input", "--disabled", "--expect=" + actions + ",enter",
                    "--bind=j:down,k:up,g:first,G:last"]

    # Do not let unrelated global fzf bindings, previews, or output flags
    # interfere with this control panel. Fzf uses its usual terminal palette.
    env = os.environ.copy()
    env.pop("FZF_DEFAULT_OPTS", None)
    env.pop("FZF_DEFAULT_OPTS_FILE", None)
    proc = subprocess.run(options, input=rows, stdout=subprocess.PIPE,
                          encoding="utf-8", errors="replace", env=env)
    if proc.returncode in (1, 130):
        return "escape", None
    if proc.returncode:
        raise NetworkError("fzf failed (a recent version supporting --no-input is required)")
    lines = proc.stdout.split("\n")
    action = lines[0] or "enter"
    index = None
    if len(lines) > 1:
        number = lines[1].split("\t", 1)[0]
        if number.isdigit() and int(number) > 0:
            index = int(number) - 1
    return action, index


def pick(state, search=False, message=""):
    rows, columns = menu_rows(state)
    if not state.enabled:
        status = YELLOW + "● " + RESET + "Wi-Fi disabled"
    elif state.connected:
        names = ", ".join(display(name) for name in state.connected.values())
        status = GREEN + "● " + RESET + "Connected: " + BOLD + names + RESET
        active = [n.ap for n in state.networks if n.ap.active]
        if len(state.connected) == 1 and len(active) == 1:
            ap = active[0]
            status += f"  ·  {band_label(ap.frequency)}  ·  {ap.signal}%"
    else:
        status = YELLOW + "● " + RESET + "Wi-Fi enabled · Disconnected"

    hint = ("Ctrl+j/k navigate   Enter connect   Esc back"
            if search else
            "j/k navigate   g/G first/last   / search   Enter connect\n"
            "r refresh      d disconnect    f forget   t toggle   q/Esc close")
    header_parts = [status]
    header_parts.extend(part for part in (message, state.warning) if part)
    if columns:
        header_parts.extend(("", columns))
    action, index = choose(rows, "Wi-Fi", header_parts, hint, search, "/,r,d,f,t,q")
    selected = state.networks[index] if index is not None and index < len(state.networks) else None
    return action, selected


def saved_rows(profiles):
    terminal_width = shutil.get_terminal_size(fallback=(88, 30)).columns
    available = max(40, min(90, terminal_width - 10))
    security_width = 12
    profile_width = max(14, (available - security_width - 4) // 2)
    ssid_width = max(12, available - profile_width - security_width - 4)
    rows = []
    # Duplicate profile names are possible; show a UUID suffix to disambiguate.
    names = [(p.name or p.ssid) for p in profiles]
    for i, p in enumerate(profiles, 1):
        name = display(p.name or p.ssid)
        if names.count(p.name or p.ssid) > 1:
            suffix = " [" + p.uuid[-8:] + "]"
            name = fit(name, max(1, profile_width - len(suffix))).rstrip() + suffix
        key = p.key_mgmt
        security = {"wpa-psk": "WPA-PSK", "sae": "WPA3-SAE",
                    "wpa-eap": "WPA-EAP", "wpa-eap-suite-b-192": "WPA3-EAP",
                    "owe": "OWE", "none": "Open/WEP"}.get(key, key if key not in MISSING else "Open")
        rows.append(f"{i}\t{fit(display(p.ssid), ssid_width)}  "
                    f"{fit(name, profile_width)}  {fit(display(security), security_width)}")
    header = (f"{fit('NETWORK', ssid_width)}  {fit('PROFILE', profile_width)}  "
              f"{fit('SECURITY', security_width)}")
    return "\n".join(rows) + "\n", BOLD + header + RESET


def forget_saved(selected):
    """Include out-of-range profiles, and require confirmation before deletion."""
    try:
        profiles = list_profiles()
    except NetworkError:
        return "Could not load saved Wi-Fi profiles."
    if not profiles:
        return "No saved Wi-Fi profiles."
    preferred = selected.profile.uuid if selected and selected.profile else None
    ssid = selected.ap.ssid if selected else None
    profiles.sort(key=lambda p: (p.uuid != preferred, p.ssid != ssid,
                                 p.ssid.casefold(), p.name.casefold(), p.uuid))
    rows, columns = saved_rows(profiles)
    search = False
    while True:
        hint = ("Ctrl+j/k navigate   Enter select   Esc back" if search else
                "j/k navigate   g/G first/last   / search   Enter forget   q/Esc back")
        action, index = choose(rows, "Saved Wi-Fi profiles",
                               ["Select a saved profile to forget.", "", columns],
                               hint, search, "/,q")
        if action == "/":
            search = True
        elif action == "escape":
            if search:
                search = False
            else:
                return ""
        elif action == "q":
            return ""
        elif action == "enter" and index is not None and index < len(profiles):
            profile = profiles[index]
            name = display(profile.name or profile.ssid)
            print(f"Forget saved Wi-Fi profile {name!r}?")
            print("This removes its saved configuration/credentials and may disconnect Wi-Fi.")
            try:
                confirmed = input("Confirm [y/N]: ").strip().lower() in {"y", "yes"}
            except EOFError:
                confirmed = False
            if not confirmed:
                return "Forget cancelled."
            ok = nm_action("connection", "delete", "uuid", profile.uuid)
            result = ("Forgot " if ok else "Failed to forget ") + name
            notify(result)
            return result


def connect(network):
    ap = network.ap
    if ap.active:
        return True
    print(f"Connecting to {display(ap.ssid)}...", flush=True)
    if network.profile:
        ok = nm_action("connection", "up", "uuid", network.profile.uuid,
                       "ifname", ap.device, "ap", ap.bssid)
    else:
        # BSSID identifies the selected AP, without the bssid option that
        # would permanently pin the saved profile to a single access point.
        ok = nm_action("device", "wifi", "connect", ap.bssid, "ifname", ap.device)
    notify(("Connected to " if ok else "Failed to connect to ") + ap.ssid)
    return ok


def disconnect(state, selected):
    if selected and selected.ap.active:
        device = selected.ap.device
    elif len(state.connected) == 1:
        device = next(iter(state.connected))
    elif not state.connected:
        return "Not connected to Wi-Fi."
    else:
        return "Select a connected network to disconnect."
    ok = nm_action("device", "disconnect", device)
    message = "Disconnected from Wi-Fi." if ok else "Failed to disconnect."
    notify(message)
    return message


def toggle():
    enabled = radio_enabled()
    ok = nm_action("radio", "wifi", "off" if enabled else "on")
    if not ok:
        message = "Failed to toggle Wi-Fi."
    else:
        current = radio_enabled()
        if current == enabled:
            message = "Wi-Fi radio state unchanged (check hardware/rfkill)."
        else:
            message = "Wi-Fi enabled." if current else "Wi-Fi disabled."
    notify(message)
    return message


def main():
    for tool in ("nmcli", "fzf"):
        if not shutil.which(tool):
            raise NetworkError(f"Required command not found: {tool}")
    state = snapshot()
    search = False
    message = ""
    while True:
        action, selected = pick(state, search, message)
        message = ""
        if action == "escape":
            if search:
                search = False
                continue
            return
        if action == "q":
            return
        if action == "/":
            search = True
            continue
        if action == "enter":
            if selected is None:
                continue
            if connect(selected):
                return
            message = f"Connection failed: {display(selected.ap.ssid)}"
            if not selected.profile and "802.1X" in selected.ap.security.split():
                message += " · Configure new enterprise networks using nmtui or your institution's setup instructions."
            search = False
            state = snapshot()
        elif action == "r":
            state = snapshot(force=True)
        elif action == "d":
            message = disconnect(state, selected)
            state = snapshot()
        elif action == "f":
            message = forget_saved(selected)
            state = snapshot()
        elif action == "t":
            message = toggle()
            state = snapshot()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (NetworkError, OSError) as exc:
        print(f"Wi-Fi: {exc}", file=sys.stderr)
        notify(f"Error: {exc}")
        raise SystemExit(1)
