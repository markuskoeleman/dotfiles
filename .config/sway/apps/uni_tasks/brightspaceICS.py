#!/usr/bin/env python3
"""Synchronize Brightspace assignment events with Taskwarrior."""

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

Task = dict[str, Any]
UDA_UID = "brightspace_uid"
UDA_DESCRIPTION = "brightspace_description"
UDA_URL = "brightspace_url"
UDA_MATERIALS = "brightspace_materials"
UDA_ALL_DAY = "brightspace_all_day"


def run_task(*args: str) -> str:
    settings = [
        "rc.color=off", "rc.verbose=nothing", "rc.confirmation=no",
        "rc.json.array=on",
        *(f"rc.uda.{name}.type=string" for name in
          (UDA_UID, UDA_DESCRIPTION, UDA_URL, UDA_MATERIALS, UDA_ALL_DAY)),
    ]
    try:
        result = subprocess.run(
            ["task", *settings, *args], text=True, capture_output=True,
            stdin=subprocess.DEVNULL, timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Taskwarrior timed out") from exc
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip()
                           or f"Taskwarrior failed (exit {result.returncode})")
    return result.stdout


def attribute(name: str, value: str) -> str:
    # Without literal quotes Taskwarrior can treat multiline UDAs as titles.
    if value and ("\n" in value or value[0] == value[-1] in "\"'"):
        for quote in ('"', "'"):
            if quote not in (value[0], value[-1]):
                return f"{name}:{quote}{value}{quote}"
        raise ValueError(f"Cannot safely quote multiline {name} for Taskwarrior")
    return f"{name}:{value}"


def parse_task_due(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)


def first_url(text: str) -> str:
    match = URL_RE.search(text)
    return match[0].rstrip(".,;:!?)]}>") if match else ""


def normalize_description(text: str) -> str:
    """Preserve paragraphs and remove extraneous whitespace."""
    stripped = "\n".join(line.strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", stripped.strip())


def extract_materials_url(description: str) -> str:
    lines = [line.strip() for line in description.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if not re.search(r"materials|assignments", line, re.IGNORECASE):
            continue
        for candidate in lines[index:index + 4]:
            if "view event" in candidate.lower():
                break
            if url := first_url(candidate):
                return url
    return ""


def extract_event_url(description: str) -> str:
    for line in description.splitlines():
        if "view event" in line.lower() and (url := first_url(line)):
            return url
    return ""


def parse_ics(text: str) -> list[dict[str, str]]:
    """Validate the entire component tree before permitting any writes."""
    lines = re.sub(r"\r?\n[ \t]", "", text.lstrip("\ufeff")).splitlines()
    stack = []
    events = []
    escapes = {"n": "\n", "N": "\n", ",": ",", ";": ";", "\\": "\\"}
    finished = False
    for line in lines:
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep or finished or "\0" in line:
            raise ValueError("Invalid calendar content")
        name, *params = key.split(";")
        name = name.upper()
        if name == "BEGIN":
            component = value.upper()
            if not stack and component != "VCALENDAR":
                raise ValueError("Expected a Brightspace calendar")
            if component == "VEVENT":
                if stack != ["VCALENDAR"]:
                    raise ValueError("Invalid event nesting")
                events.append({})
            stack.append(component)
        elif name == "END":
            if not stack or stack.pop() != value.upper():
                raise ValueError("Mismatched calendar components")
            finished = not stack
        elif not stack:
            raise ValueError("Expected a Brightspace calendar")
        elif stack[-1] == "VEVENT":
            event = events[-1]
            event[name] = re.sub(r"\\([nN,;\\])", lambda m: escapes[m[1]], value).strip()
            if name == "DTSTART":
                for param in params:
                    if param.upper().startswith("TZID="):
                        event["TZID"] = param[5:].strip('"')
    if not finished:
        raise ValueError("Empty or incomplete calendar")
    return events


def parse_start(value: str, tzid: str | None) -> date | datetime:
    if re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d").date()
    if not re.fullmatch(r"\d{8}T\d{6}Z?", value):
        raise ValueError(f"Invalid DTSTART {value!r}")
    dt = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return dt.replace(tzinfo=timezone.utc)
    if tzid:
        return dt.replace(tzinfo=ZoneInfo(tzid))
    return dt.astimezone()


def due_instant(start: date | datetime) -> datetime:
    if isinstance(start, datetime):
        return start.astimezone(timezone.utc)
    # Use the local offset on the assignment date, including across DST.
    return datetime.combine(start, time(23, 59, 59)).astimezone(timezone.utc)


def describe_due(task: Task) -> str:
    due = parse_task_due(task.get("due"))
    if not due:
        return "none"
    return due.strftime("%d %b %Y · all day" if task.get(UDA_ALL_DAY) else "%d %b %Y %H:%M")


def describe_update(existing: Task, changes: Task) -> str:
    lines = [existing.get("description", "(untitled)")]
    if "description" in changes:
        lines[0] += " → " + changes["description"]
    if "due" in changes or UDA_ALL_DAY in changes:
        lines.append(f"  Deadline  {describe_due(existing)} → {describe_due(existing | changes)}")
    for key, label in ((UDA_DESCRIPTION, "Instructions"), (UDA_URL, "Event link"),
                       (UDA_MATERIALS, "Materials link")):
        if key in changes:
            action = "removed" if not changes[key] else "changed" if existing.get(key) else "added"
            lines.append(f"  {label} {action}")
    return "\n".join(lines)


def assignment_fields(event: dict[str, str], uid: str) -> dict[str, str]:
    title = event["SUMMARY"].removesuffix("- Due").strip()
    if not title:
        raise ValueError("Missing assignment title")
    if event.get("LOCATION"):
        title = f"{event['LOCATION']} - {title}"
    text = event.get("DESCRIPTION", "")
    return {
        "description": " ".join(title.splitlines()),
        UDA_UID: uid,
        UDA_DESCRIPTION: normalize_description(text),
        UDA_URL: event.get("URL") or extract_event_url(text),
        UDA_MATERIALS: extract_materials_url(text),
    }


@dataclass
class SyncResult:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    additions: list[str] = field(default_factory=list)
    updates: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        counts = [f"{getattr(self, name)} {name}" for name in
                  ("added", "updated", "unchanged", "skipped") if getattr(self, name)]
        if self.cancelled:
            counts.append(f"{len(self.cancelled)} cancelled for review")
        if self.errors:
            counts.insert(0, f"{len(self.errors)} failed")
        return " · ".join(counts) or "No matching assignments"


def sync(events: list[dict[str, str]], tasks: list[Task], project: str) -> SyncResult:
    result = SyncResult()
    linked = {}
    conflicts = set()
    for task in tasks:
        uid = str(task.get(UDA_UID) or "").strip()
        if uid:
            if uid in linked:
                conflicts.add(uid)
            linked[uid] = task

    # Later revisions supersede earlier ones, including cancellations.
    unique = {}
    invalid = set()
    for event in events:
        uid = event.get("UID", "")
        if not uid:
            if "- Due" in event.get("SUMMARY", ""):
                result.errors.append(f"{event['SUMMARY']} has no UID")
            continue
        if event.get("RECURRENCE-ID"):
            uid += "|" + event["RECURRENCE-ID"]
        if uid in invalid:
            continue
        try:
            sequence = int(event.get("SEQUENCE", 0))
            if sequence < 0:
                raise ValueError
        except ValueError:
            # A malformed revision might supersede or cancel an earlier one.
            invalid.add(uid)
            unique.pop(uid, None)
            result.errors.append(f"{event.get('SUMMARY') or uid} — invalid SEQUENCE")
            continue
        if uid in unique:
            result.skipped += 1
            if sequence < unique[uid][0]:
                continue
        unique[uid] = sequence, event

    now = datetime.now().astimezone()
    for uid, (_, event) in unique.items():
        existing = linked.get(uid)
        summary = event.get("SUMMARY", "")
        if uid in conflicts:
            result.errors.append(f"Multiple Taskwarrior tasks linked to {summary or uid}")
            continue
        # History prevents re-imports, but is never rewritten.
        if existing and existing.get("status") in {"completed", "deleted", "recurring"}:
            result.skipped += 1
            continue
        if event.get("STATUS", "").upper() == "CANCELLED":
            if existing or "- Due" in summary:
                result.cancelled.append(summary or existing["description"])
            continue
        if "- Due" not in summary:
            continue

        try:
            start = parse_start(event.get("DTSTART", ""), event.get("TZID"))
            timed = isinstance(start, datetime)
            past = start < now if timed else start < now.date()
            if not existing and past:
                result.skipped += 1
                continue
            fields = assignment_fields(event, uid)
            fields[UDA_ALL_DAY] = "" if timed else start.isoformat()
            due = due_instant(start)
            fields["due"] = due.strftime("%Y%m%dT%H%M%SZ")
            if existing:
                changes = {k: v for k, v in fields.items() if existing.get(k, "") != v}
                if parse_task_due(existing.get("due")) == due:
                    changes.pop("due", None)
                if not changes:
                    result.unchanged += 1
                    continue
                if not existing.get("uuid"):
                    raise ValueError("Existing task has no UUID")
                detail = describe_update(existing, changes)
                run_task("rc.context=", existing["uuid"], "modify",
                         *(attribute(k, v) for k, v in changes.items()))
                result.updated += 1
                result.updates.append(detail)
            else:
                fields["project"] = project
                run_task("rc.context=", "add", *(attribute(k, v) for k, v in fields.items()))
                result.added += 1
                result.additions.append(f"{fields['description']} · {describe_due(fields)}")
        except (ValueError, ZoneInfoNotFoundError, RuntimeError, OSError) as exc:
            result.errors.append(f"{summary} — {exc}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calendar", type=Path)
    parser.add_argument("tasks", nargs="?", type=Path, help="Optional Taskwarrior JSON snapshot")
    parser.add_argument("project", nargs="?", default="brightspace")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        events = parse_ics(args.calendar.read_text(encoding="utf-8-sig"))
        if args.tasks:
            tasks = json.loads(args.tasks.read_text(encoding="utf-8"))
        else:
            tasks = json.loads(run_task("rc.context=", "export"))
        if not isinstance(tasks, list) or not all(isinstance(t, dict) for t in tasks):
            raise ValueError("Invalid Taskwarrior snapshot")
        result = sync(events, tasks, args.project)
    except (ValueError, RuntimeError, OSError) as exc:
        result = SyncResult(errors=[str(exc)])

    if args.json:
        print(json.dumps({**asdict(result), "summary": result.summary()}))
    else:
        print(result.summary())
        for label, entries in (("Added", result.additions), ("Updated", result.updates)):
            if entries:
                print(label, *entries, sep="\n")
        for title in result.cancelled:
            print(f"Cancelled, review manually — {title}")
        for error in result.errors:
            print(error, file=sys.stderr)
    return int(bool(result.errors))


if __name__ == "__main__":
    sys.exit(main())
