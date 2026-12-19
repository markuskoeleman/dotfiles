#!/usr/bin/env python3
"""Leiden MyTimetable -> an editable, chronological preparation Markdown file.

Usage:
    python3 prep.py

Set MYTIMETABLE_URL in your private environment before running.
The generated file is $XDG_DATA_HOME/prep/preparation.md (or
~/.local/share/prep/preparation.md). Open it directly in your editor.
The feed URL is never stored in the script or the Markdown.
Edit the checkboxes and notes below each event heading, not its inline
identifier. Sync after saving and closing the editor.
Requires Python 3.10+ and system timezone data; no third-party packages.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import urlopen
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Europe/Amsterdam")
KINDS = {"Hoorcollege": "Lecture", "Werkcollege": "Workgroup"}
TASK = {"Lecture": "- [ ] Read:\n", "Workgroup": "- [ ] Problems:\n"}
LIMIT = 16 * 1024 * 1024
TITLE = "# Preparation"
BACKLOG = "# Backlog"
REVIEW = "# Needs review (removed or changed in timetable)"
COMPLETED = "# Completed past work"
UID_DOMAIN = "@rooster.universiteitleiden.nl"
SHORT_UID = r"UL\d+!\d+-\d+"
UID_COLUMN = 200


@dataclass(frozen=True)
class Event:
    uid: str
    start: datetime
    course: str
    kind: str
    aliases: tuple[str, ...] = ()

    @property
    def uids(self):
        return (self.uid, *self.aliases)

    def heading(self, dated=False):
        stamp = ("%Y-%m-%d %H:%M" if dated else "%H:%M")
        return f"## {self.start.strftime(stamp)} — {self.course} · {self.kind}"

    def marker(self):
        if self.aliases:
            # One preparation entry can represent several room bookings.
            return f"<!-- prep:uids {json.dumps(self.uids, separators=(',', ':'))} -->"
        # The domain is identical for Leiden's event IDs; omit it in the
        # document, but use the full, losslessly reconstructed UID internally.
        if self.uid.endswith(UID_DOMAIN):
            short = self.uid[:-len(UID_DOMAIN)]
            if re.fullmatch(SHORT_UID, short):
                return f"<!-- prep:{short} -->"
        return f"<!-- prep:event {self.uid} -->"

    @classmethod
    def from_heading(cls, heading, marker, section):
        short = re.fullmatch(rf"<!-- prep:({SHORT_UID}) -->", marker)
        full = re.fullmatch(r"<!-- prep:event (.+) -->", marker)
        multi = re.fullmatch(r"<!-- prep:uids (.+) -->", marker)
        if short:
            uids = [short[1] + UID_DOMAIN]
        elif full:
            uids = [full[1]]
        elif multi:
            uids = json.loads(multi[1])
            if not isinstance(uids, list) or len(uids) < 2:
                raise ValueError("Invalid combined event marker")
        else:
            raise ValueError("Invalid event marker")
        if not all(isinstance(uid, str) and uid and "-->" not in uid
                   and "\n" not in uid and "\r" not in uid for uid in uids):
            raise ValueError("Invalid event UID")
        if len(set(uids)) != len(uids):
            raise ValueError("Duplicate UID in combined event marker")
        dated = section in (BACKLOG, REVIEW, COMPLETED)
        stamp_pattern = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}" if dated else r"\d{2}:\d{2}"
        match = re.fullmatch(rf"## ({stamp_pattern}) — (.+) · (Lecture|Workgroup)", heading)
        if not match:
            raise ValueError("Invalid event heading")
        stamp = match[1] if dated else f"{section.rsplit(' ', 1)[1]} {match[1]}"
        start = datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=LOCAL)
        return cls(uids[0], start, match[2], match[3], tuple(uids[1:]))



@dataclass(frozen=True)
class Entry:
    event: Event
    body: str

    @property
    def has_work(self):
        return bool(self.body.strip()) and self.body.strip() != TASK[self.event.kind].strip()

    @property
    def completed(self):
        boxes = re.findall(r"^\s*[-*+]\s+\[([ xX])\](?:\s|$)", self.body, re.M)
        return bool(boxes) and all(box.lower() == "x" for box in boxes)


def unescape_ical(value):
    return re.sub(r"\\([nN,;\\])",
                  lambda m: "\n" if m[1].lower() == "n" else m[1], value)


def read_feed(raw):
    """Read the specific, expanded UTC VEVENT format exported by MyTimetable.

    Refuse recurrence rules or unsupported date representations instead of
    silently creating a partial or incorrect agenda.
    """
    lines = re.sub(rb"\r?\n[ \t]", b"", raw).decode("utf-8-sig").splitlines()
    stack, records = [], []
    current = None
    opened = closed = False
    wanted = {"UID", "DTSTART", "SUMMARY", "DESCRIPTION", "STATUS",
              "RRULE", "RDATE", "EXDATE", "RECURRENCE-ID"}
    for line in lines:
        if not line:
            continue
        key, sep, value = line.partition(":")
        if not sep or closed:
            raise ValueError("Malformed iCalendar feed")
        if key == "BEGIN":
            if not stack:
                if opened or value != "VCALENDAR":
                    raise ValueError("Not an iCalendar feed")
                opened = True
            if value == "VEVENT":
                if stack != ["VCALENDAR"]:
                    raise ValueError("Unexpected VEVENT nesting")
                current = {}
            stack.append(value)
        elif key == "END":
            if not stack or value != stack[-1]:
                raise ValueError("Unbalanced iCalendar components")
            if value == "VEVENT":
                records.append(current)
                current = None
            stack.pop()
            if not stack:
                closed = True
        elif stack == ["VCALENDAR", "VEVENT"]:
            prop = key.split(";", 1)[0].upper()
            if prop in wanted:
                if prop in current:
                    raise ValueError(f"Duplicate {prop} property")
                if prop == "DTSTART" and key != "DTSTART":
                    raise ValueError("Expected UTC DTSTART values from MyTimetable")
                current[prop] = value
        elif not stack:
            raise ValueError("Unexpected content outside VCALENDAR")

    if not opened or not closed or stack or not records:
        raise ValueError("Empty or incomplete calendar; no changes made")

    groups, seen = {}, set()
    for record in records:
        if {"RRULE", "RDATE", "EXDATE", "RECURRENCE-ID"} & record.keys():
            raise ValueError("Recurring events are not supported by this importer")
        uid = unescape_ical(record.get("UID", ""))
        if not uid or uid in seen or "-->" in uid or "\n" in uid:
            raise ValueError("Missing or duplicate event UID")
        seen.add(uid)
        if record.get("STATUS") == "CANCELLED":
            continue
        description = unescape_ical(record.get("DESCRIPTION", ""))
        match = re.search(r"^Type:\s*(.+)$", description, re.M)
        if not match:
            raise ValueError("Calendar event has no MyTimetable activity type")
        kind = KINDS.get(match[1].strip())
        if kind is None:
            continue
        stamp = datetime.strptime(record["DTSTART"], "%Y%m%dT%H%M%SZ")
        start = stamp.replace(tzinfo=timezone.utc).astimezone(LOCAL)
        parts = unescape_ical(record["SUMMARY"]).split(" - ")
        if len(parts) < 3:
            raise ValueError("Unexpected MyTimetable course summary")
        course_code = parts[0].strip()
        course = " - ".join(parts[1:-1]).strip()
        if not course_code or not course or "\n" in course or "-->" in course:
            raise ValueError("Invalid course summary")
        event = Event(uid, start, course, kind)
        # Preparation is per course, activity type, and scheduled start,
        # not per room, group number, or duration.
        key = (course_code, kind, record["DTSTART"])
        groups.setdefault(key, []).append(event)

    events = {}
    for members in groups.values():
        members.sort(key=lambda event: event.uid)
        primary, *others = members
        combined = replace(primary, aliases=tuple(event.uid for event in others))
        events[combined.uid] = combined
    return events


def normalized_section(line):
    # Previous versions used second-level headings for dates and backlogs.
    if line.startswith("## "):
        line = line[1:]
    if line in (BACKLOG, REVIEW, COMPLETED) or re.fullmatch(
            r"# (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{4}-\d{2}-\d{2}", line):
        return line
    return None


def is_section(line):
    return normalized_section(line) is not None


def is_event_heading(line):
    # Also recognise a generated heading whose UID has been accidentally
    # removed, so we fail instead of treating it as the preceding event's notes.
    return line.startswith(("## ", "### ")) and (
        " <!-- prep:" in line or bool(re.match(
            r"#{2,3} (?:\d{4}-\d{2}-\d{2} )?\d{2}:\d{2} — ", line)))


def read_markdown(source):
    """Read inline IDs and transparently migrate the old paired-comment layout."""
    if not source:
        return {}
    lines = source.splitlines(keepends=True)
    entries, seen = {}, set()
    # Accept the heading from previous versions, but no longer require it.
    i = int(bool(lines and lines[0].rstrip("\n") == TITLE))
    section = None
    while i < len(lines):
        line = lines[i].rstrip("\n")
        if not line.strip():
            i += 1
            continue
        if is_section(line):
            section = normalized_section(line)
            i += 1
            continue
        if section is None or not is_event_heading(line):
            raise ValueError(f"Unexpected Markdown outside an event at line {i + 1}")
        heading, separator, suffix = line.rpartition(" <!-- prep:")
        legacy = not separator
        if legacy:
            heading = line
            if i + 1 == len(lines):
                raise ValueError(f"Missing event ID at line {i + 1}")
            marker = lines[i + 1].rstrip("\n")
        else:
            marker = "<!-- prep:" + suffix
            heading = heading.rstrip(" ")
        if heading.startswith("### "):
            heading = heading[1:]
        event = Event.from_heading(heading, marker, section)
        dated = section in (BACKLOG, REVIEW, COMPLETED)
        if heading != event.heading(dated):
            raise ValueError(f"Edited event heading at line {i + 1}")
        if not dated and section != day_heading(event.start):
            raise ValueError(f"Event under the wrong date at line {i + 1}")
        i += 2 if legacy else 1
        begin = i
        if legacy:
            while i < len(lines) and lines[i].rstrip("\n") != "<!-- prep:end -->":
                if lines[i].startswith("<!-- prep:event "):
                    raise ValueError("Missing prep:end marker")
                i += 1
            if i == len(lines):
                raise ValueError("Missing prep:end marker")
            body = "".join(lines[begin:i])
            i += 1
        else:
            while i < len(lines):
                content = lines[i].rstrip("\n")
                if is_section(content) or is_event_heading(content):
                    break
                if content.startswith("<!-- prep:"):
                    raise ValueError(f"Unexpected prep marker at line {i + 1}")
                i += 1
            end = i
            # One blank line is the renderer's separator, not user content.
            if i < len(lines) and end > begin and lines[end - 1] == "\n":
                end -= 1
            body = "".join(lines[begin:end])
        if seen.intersection(event.uids):
            raise ValueError("Duplicate event UID in Markdown")
        seen.update(event.uids)
        entries[event.uid] = Entry(event, body)
    return entries


def day_heading(stamp):
    day = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[stamp.weekday()]
    return f"# {day} {stamp.date().isoformat()}"


def merge(events, old, now):
    active, backlog, review, completed = [], [], [], []
    old_by_uid = {uid: entry for entry in old.values() for uid in entry.event.uids}
    matched = set()
    for event in events.values():
        matches = {old_by_uid[uid].event.uid: old_by_uid[uid]
                   for uid in event.uids if uid in old_by_uid}
        matched.update(matches)
        previous = [matches[uid] for uid in sorted(matches)]
        if not previous and event.start < now:
            continue  # never import a new past event

        # On migration, two former room entries may each contain notes.
        # Keep distinct edited bodies, but not unfilled duplicate templates.
        edited = list(dict.fromkeys(entry.body.rstrip("\n")
                                   for entry in previous if entry.has_work))
        if edited:
            body = "\n\n".join(edited) + "\n"
        elif previous and previous[0].event.kind == event.kind:
            body = previous[0].body
        else:
            body = TASK[event.kind]
        entry = Entry(event, body)
        if event.start.date() >= now.date():
            active.append(entry)
        elif entry.has_work:
            (completed if entry.completed else backlog).append(entry)
    for uid, entry in old.items():
        if uid not in matched and entry.has_work:
            if entry.event.start.date() >= now.date():
                review.append(entry)
            else:
                (completed if entry.completed else backlog).append(entry)
    return active, backlog, review, completed


def render(groups):
    active, backlog, review, completed = groups
    output = []
    def ordered(entries):
        return sorted(entries, key=lambda x: (x.event.start, x.event.course, x.event.uid))

    def append(entry, dated=False):
        # No blank lines between events; preserve spacing inside their notes.
        body = entry.body.rstrip("\n")
        if body:
            body += "\n"
        heading = entry.event.heading(dated)
        # Keep the identifier off-screen in a non-wrapping terminal editor.
        padding = " " * max(1, UID_COLUMN - len(heading) - 1)
        output.extend([heading + padding + entry.event.marker() + "\n", body])

    current = None
    for entry in ordered(active):
        day = entry.event.start.date()
        if day != current:
            output.append(("\n" if output else "") + day_heading(entry.event.start) + "\n\n")
            current = day
        append(entry)
    for title, entries in [(BACKLOG, backlog), (REVIEW, review), (COMPLETED, completed)]:
        if entries:
            output.append(("\n" if output else "") + title + "\n\n")
            for entry in ordered(entries):
                append(entry, dated=True)
    return "".join(output)


def atomic_write(path, previous, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".prep-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        current = path.read_bytes() if path.exists() else None
        if current != previous:
            raise ValueError("Markdown changed during sync; save your edits and retry")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def xdg(variable, fallback):
    return Path(os.environ.get(variable) or Path.home() / fallback).expanduser()


def fetch():
    url = os.environ.get("MYTIMETABLE_URL", "").strip()
    if not url:
        raise ValueError("Set the MYTIMETABLE_URL environment variable")
    try:
        valid = urlsplit(url).scheme == "https" and urlsplit(url).hostname
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("MYTIMETABLE_URL must be an HTTPS subscription URL")
    try:
        with urlopen(url, timeout=30) as response:
            if urlsplit(response.geturl()).scheme != "https":
                raise ValueError("Insecure calendar redirect")
            return response.read(LIMIT + 1)
    except HTTPError as exc:
        raise ValueError(f"Calendar download failed (HTTP {exc.code})") from None
    except (OSError, URLError, HTTPException, ValueError):
        # Do not echo exceptions that might contain the private feed URL.
        raise ValueError("Calendar download failed; check the URL and connection") from None


def sync(path, raw, now):
    if len(raw) > LIMIT:
        raise ValueError("Calendar exceeds size limit")
    previous = path.read_bytes() if path.exists() else None
    # Normalize line endings for parsing; body content is preserved in UTF-8.
    old = read_markdown(previous.decode("utf-8").replace("\r\n", "\n") if previous else "")
    groups = merge(read_feed(raw), old, now)
    document = render(groups)
    # Verify the generated layout can still identify every entry and its
    # notes before replacing the existing file (including during migration).
    expected = {entry.event.uid: (entry.event.uids, entry.body.rstrip("\n"))
                for group in groups for entry in group}
    roundtrip = read_markdown(document)
    if {uid: (entry.event.uids, entry.body.rstrip("\n")) for uid, entry in roundtrip.items()} != expected:
        raise ValueError("Notes conflict with the generated heading format; no changes made")
    content = document.encode("utf-8")
    if previous != content:
        atomic_write(path, previous, content)
    return groups, previous != content


def main():
    path = xdg("XDG_DATA_HOME", ".local/share") / "prep/preparation.md"
    try:
        groups, changed = sync(path, fetch(), datetime.now(LOCAL))
        active, backlog, review, completed = map(len, groups)
        print(f"{'Synced' if changed else 'Up to date'}: {active} scheduled, "
              f"{backlog} backlog, {review} to review, {completed} completed past.")
        print(path)
    except (OSError, ValueError, KeyError) as exc:
        print(f"prep: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
