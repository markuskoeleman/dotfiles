#!/usr/bin/env python3
"""Vim-oriented Taskwarrior frontend for university work."""

import argparse
import curses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

Task = dict[str, Any]
UDA_UID = "brightspace_uid"
UDA_DESCRIPTION = "brightspace_description"
UDA_URL = "brightspace_url"
UDA_MATERIALS = "brightspace_materials"
UDA_ALL_DAY = "brightspace_all_day"


HELP = """Navigation
j/k or arrows    Move selection or scroll details
gg / G           First / last
Ctrl-d / Ctrl-u  Half page down / up
Enter            Expand details to scroll, or return to list
z                Hide or show details
Esc              Return to list or dismiss status
/                Search title, project and description
n / N            Next / previous match

Actions
a                Add a personal task
e                Edit title, schedule, priority or add a note
d / u            Complete / reopen last completed task
s                Start or stop
o / b            Open materials or Brightspace event
y                Copy materials URL or event URL
r / R            Refresh / sync Brightspace
L                Review sync changes, errors and cancellations
? / q            Help / quit (active sync finishes in background)
"""
EDIT = """Edit task
1   Rename personal task
2   Set personal schedule (e.g. tomorrow or 2027-01-15)
3   Set priority (H, M or L)
4   Append an annotation
5   Set personal deadline

An empty date or priority clears that field.
Brightspace controls linked titles and deadlines.
Esc to cancel."""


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


def export_tasks() -> list[Task]:
    data = json.loads(run_task("status:pending", "export"))
    if not isinstance(data, list) or not all(isinstance(t, dict) for t in data):
        raise ValueError("Invalid Taskwarrior export")
    return data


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


def task_deadline(task: Task) -> tuple[datetime | None, bool]:
    # Keep a calendar date on its original day even if the local time zone changes.
    if task.get(UDA_ALL_DAY):
        try:
            day = date.fromisoformat(str(task[UDA_ALL_DAY]))
            return datetime.combine(day, time(23, 59, 59)).astimezone(), True
        except ValueError:
            pass
    return parse_task_due(task.get("due")), False


def matches(task: Task, text: str) -> bool:
    query = text.casefold()
    return any(query in str(task.get(key, "")).casefold()
               for key in ("description", "project", UDA_DESCRIPTION))


def task_order(task: Task):
    due, _ = task_deadline(task)
    deadline = due.timestamp() if due else float("inf")
    return -float(task.get("urgency", 0)), deadline, task["description"].casefold()


def deadline(due: datetime | None, now: datetime, horizon: int,
             all_day: bool = False) -> tuple[str, int, bool]:
    if not due:
        return "", 0, False
    days = (due.date() - now.date()).days
    late = days < 0 if all_day else due < now
    if days == -1:
        label = "Yesterday"
    elif 0 <= days < 7:
        day = {0: "Today", 1: "Tom."}.get(days, due.strftime("%a"))
        label = day + (" · All day" if all_day else due.strftime(" %H:%M"))
    else:
        label = due.strftime("%d %b")
    pair = 1 if days <= 0 else 2 if days == 1 else 3 if days <= horizon else 0
    return label, pair, late


def format_date(value: str, now: datetime) -> str:
    due = parse_task_due(value)
    if not due:
        return value
    seconds = (due - now).total_seconds()
    minutes = int(abs(seconds) // 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        delta = f"{days}d {hours}h"
    elif hours:
        delta = f"{hours}h {minutes}m"
    else:
        delta = f"{minutes}m" if minutes else "<1m"
    relative = f"{delta} overdue" if seconds < 0 else f"in {delta}"
    return f"{due:%a %d %b %Y %H:%M} · {relative}"


def details(task: Task, width: int, now: datetime) -> list[str]:
    parts = [task["description"]]
    due, all_day = task_deadline(task)
    if due and all_day:
        day = due.date()
        relative = "today" if day == now.date() else day.strftime("%a %d %b %Y")
        parts.append(f"Due {relative} · All day" + (" · overdue" if day < now.date() else ""))
    elif task.get("due"):
        parts.append("Due  " + format_date(task["due"], now))
    if task.get("scheduled"):
        scheduled = parse_task_due(task["scheduled"])
        if scheduled:
            parts.append(f"Scheduled  {scheduled:%a %d %b %Y %H:%M}")
    if task.get("project"):
        parts.append("Project  " + task["project"])
    if task.get("priority"):
        parts.append("Priority  " + task["priority"])
    if task.get("tags"):
        parts.append(" ".join("+" + tag for tag in task["tags"]))
    for label, field in (("Materials", UDA_MATERIALS), ("Brightspace", UDA_URL),
                         ("Description", UDA_DESCRIPTION)):
        if task.get(field):
            parts.extend(["", label, task[field]])
    for note in task.get("annotations", []):
        parts.extend(["", "Note", note["description"]])
    return wrap(parts, width)


def wrap(parts: list[str], width: int) -> list[str]:
    lines = []
    for part in parts:
        for line in part.split("\n"):
            lines.extend(textwrap.wrap(line, max(1, width), break_on_hyphens=False) or [""])
    return lines


@dataclass
class Layout:
    rows: int
    columns: int
    detail_y: int
    detail_x: int
    detail_rows: int
    detail_width: int


def layout(height: int, width: int, mode: str, footer: bool = False) -> Layout:
    space = max(1, height - int(footer))
    if mode == "expanded":
        return Layout(0, 0, 0, 0, space, width)
    if mode == "hidden" or space < 5:
        return Layout(space, width, 0, 0, 0, 0)
    if width >= 112:
        left = width * 53 // 100
        return Layout(space, left, 0, left + 2, space, width - left - 2)
    bottom = max(2, space * 2 // 5)
    return Layout(space - bottom - 1, width, space - bottom, 0, bottom, width)


@dataclass
class SyncReport:
    """JSON returned by brightspace.sh --json, including the formatted summary."""
    summary: str
    errors: list[str] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    additions: list[str] = field(default_factory=list)
    updates: list[str] = field(default_factory=list)
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    recent: bool = False


class SyncJob:
    """Let an in-flight sync finish on quit, without keeping the terminal open."""

    def __init__(self, automatic: bool = False):
        self.automatic = automatic
        script = Path(__file__).resolve().with_name("brightspace.sh")
        args = ["bash", str(script)]
        if automatic:
            args.append("--auto-sync")
        # Anonymous files avoid blocking on a full pipe or losing the reader on exit.
        self.output = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
        self.errors = tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace")
        try:
            self.process = subprocess.Popen(
                [*args, "--json"], stdin=subprocess.DEVNULL, stdout=self.output,
                stderr=self.errors, start_new_session=True,
            )
        except OSError:
            self.close()
            raise

    def close(self):
        self.output.close()
        self.errors.close()

    def done(self) -> bool:
        return self.process.poll() is not None

    def result(self) -> SyncReport:
        try:
            code = self.process.wait()
            self.output.seek(0)
            self.errors.seek(0)
            try:
                result = SyncReport(**json.load(self.output))
            except (ValueError, TypeError):
                return SyncReport("Sync failed", errors=[self.errors.read().strip() or
                                                        "Invalid Brightspace sync response"])
            if code and not result.errors:
                result.errors.append(self.errors.read().strip() or "Sync failed")
                result.summary = "Sync failed"
            return result
        finally:
            self.close()


def handle_url(task: Task, action: str) -> str:
    url = (action != "b" and task.get(UDA_MATERIALS)) or task.get(UDA_URL)
    if not url or urlsplit(url).scheme not in {"https", "http"} or not urlsplit(url).hostname:
        raise ValueError("No valid web URL for this task")
    if action != "y":
        subprocess.Popen(["xdg-open", url], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "Sent URL to browser."
    commands = []
    if os.getenv("WAYLAND_DISPLAY"):
        commands.append(["wl-copy"])
    commands.extend([["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]])
    for command in commands:
        if shutil.which(command[0]):
            process = subprocess.run(command, input=url, text=True, timeout=5,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if process.returncode == 0:
                return "URL copied."
    raise RuntimeError("Clipboard unavailable. Use wl-copy, xclip or xsel.")


class UniTaskUI:
    def __init__(self, screen: curses.window):
        self.screen = screen
        self.tasks: list[Task] = []
        self.selected = self.top = self.scroll = self.overlay_scroll = 0
        self.mode = "split"
        self.query = ""
        self.overlay = self.message = ""
        self.error = self.pending_g = False
        self.undo_uuid = None
        self.sync: SyncJob | None = None
        self.last_sync = ["No sync yet."]
        self.colors = False
        self.now = datetime.now().astimezone()
        self.horizon = 7

    def status(self, message: str, error: bool = False):
        self.message = " ".join(message.splitlines())
        self.error = error

    def current(self) -> Task:
        return self.tasks[self.selected] if self.tasks else {}

    def set_tasks(self, tasks: list[Task]):
        uuid = self.current().get("uuid")
        self.tasks = sorted(tasks, key=task_order)
        # Measure once so columns stay aligned while scrolling.
        self.marker_width = 3 if any(t.get("start") for t in self.tasks) else 2
        self.id_width = max((len(str(t.get("id", ""))) for t in self.tasks), default=0)
        self.date_width = 0
        for task in self.tasks:
            due, all_day = task_deadline(task)
            label, _, _ = deadline(due, self.now, self.horizon, all_day)
            self.date_width = max(self.date_width, len(label))
        projects = {t.get("project", "") for t in self.tasks}
        self.project_width = max(map(len, projects)) if len(projects) > 1 else 0
        fallback = max(0, min(self.selected, len(self.tasks) - 1))
        self.selected = next((i for i, t in enumerate(self.tasks) if t["uuid"] == uuid), fallback)
        if self.current().get("uuid") != uuid:
            self.scroll = 0
        if not self.tasks and self.mode == "expanded":
            self.mode = "split"

    def load(self):
        try:
            tasks = export_tasks()
            if any(not t.get("uuid") or not t.get("description") for t in tasks):
                raise ValueError("Missing task UUID or title")
            self.now = datetime.now().astimezone()
            self.set_tasks(tasks)
        except (ValueError, OSError, RuntimeError) as exc:
            self.status(f"Refresh failed — {exc}", True)

    def color(self, pair: int) -> int:
        return curses.color_pair(pair) if self.colors and pair else 0

    def put(self, y: int, x: int, text: str, attr: int = 0, limit: int | None = None):
        height, width = self.screen.getmaxyx()
        size = min(width - x, limit if limit is not None else width)
        if 0 <= y < height and size > 0:
            try:
                self.screen.addnstr(y, x, " ".join(text.splitlines()), size, attr)
            except curses.error:
                pass

    def draw_list(self, area: Layout):
        if not area.rows:
            return
        self.top = max(0, min(self.top, self.selected, len(self.tasks) - area.rows))
        self.top = max(self.top, self.selected - area.rows + 1)
        if not self.tasks:
            self.put(0, 0, "No pending tasks.", curses.A_BOLD)
            return
        for row, task in enumerate(self.tasks[self.top:self.top + area.rows]):
            selected = self.top + row == self.selected
            attr = curses.A_UNDERLINE | curses.A_BOLD if selected else 0
            due, all_day = task_deadline(task)
            label, pair, late = deadline(due, self.now, self.horizon, all_day)
            self.put(row, 0, "›" if selected else " ", attr)
            self.put(row, 1, "▶" if task.get("start") else " ", self.color(4) | attr)
            x = self.marker_width
            if area.columns >= 48 and self.id_width:
                self.put(row, x, str(task.get("id", "")).rjust(self.id_width), attr)
                x += self.id_width + 2
            if area.columns >= 30 and self.date_width:
                date_attr = self.color(pair) | attr | (curses.A_BOLD if late else 0)
                if late:
                    self.put(row, x - 1, "!", date_attr)
                self.put(row, x, label, date_attr, self.date_width)
                x += self.date_width + 2
            if area.columns >= 68 and self.project_width:
                width = min(self.project_width, area.columns - x - 22)
                self.put(row, x, task.get("project", ""), attr, width)
                x += width + 2
            self.put(row, x, task["description"], attr, area.columns - x)

    def view_layout(self, prompt: bool = False) -> tuple[Layout, str]:
        height, width = self.screen.getmaxyx()
        status = "Syncing Brightspace…  " if self.sync and not self.sync.automatic else ""
        status += "g-" if self.pending_g else self.message
        footer = bool(status) or prompt
        if not footer and self.mode == "expanded" and self.tasks:
            footer = len(details(self.current(), width, self.now)) > height
        return layout(height, width, self.mode, footer), status

    def draw_details(self, area: Layout) -> str:
        if not area.detail_rows or not self.tasks:
            return ""
        if area.detail_x:
            for y in range(area.rows):
                self.put(y, area.detail_x - 2, "│", curses.A_DIM)
        elif area.rows:
            self.put(area.detail_y - 1, 0, "─" * area.columns, curses.A_DIM)
        lines = details(self.current(), area.detail_width, self.now)
        maximum = max(0, len(lines) - area.detail_rows)
        self.scroll = max(0, min(self.scroll, maximum))
        for i, line in enumerate(lines[self.scroll:self.scroll + area.detail_rows]):
            self.put(area.detail_y + i, area.detail_x, line,
                     curses.A_BOLD if self.scroll + i == 0 else 0, area.detail_width)
        if maximum and self.mode == "expanded":
            return f"{self.scroll + 1}/{maximum + 1}"
        return ""

    def draw(self, prompt: bool = False):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        if self.overlay:
            lines = wrap(self.overlay.splitlines(), width)
            count = max(1, height - 1)
            self.overlay_scroll = max(0, min(self.overlay_scroll, len(lines) - count))
            for y, line in enumerate(lines[self.overlay_scroll:self.overlay_scroll + count]):
                self.put(y, 0, line, curses.A_BOLD if y == 0 else 0)
            self.put(height - 1, 0, "Esc close   j/k scroll   Ctrl-d/u page", curses.A_REVERSE)
        else:
            area, status = self.view_layout(prompt)
            self.draw_list(area)
            position = self.draw_details(area)
            if status:
                attr = curses.A_BOLD | self.color(1) if self.error else curses.A_DIM
                self.put(height - 1, 0, status, attr)
            if position and (not status or len(status) + len(position) + 2 <= width):
                self.put(height - 1, max(0, width - len(position)), position, curses.A_DIM)
        self.screen.refresh()

    def prompt(self, label: str, initial: str = "", confirm: bool = False) -> str | None:
        self.screen.timeout(-1)
        value = initial
        try:
            while True:
                self.draw(prompt=True)
                height, width = self.screen.getmaxyx()
                self.screen.move(height - 1, 0)
                self.screen.clrtoeol()
                if confirm:
                    line = "[y/N] " + label
                else:
                    line = (label + value + "▏")[-max(1, width - 1):]
                self.put(height - 1, 0, line, curses.A_REVERSE)
                self.screen.refresh()
                key = self.screen.get_wch()
                if key == curses.KEY_RESIZE:
                    continue
                if key in ("\x1b", "\x07"):
                    return None
                if confirm:
                    return "y" if key in ("y", "Y") else None
                if key in ("\n", "\r", curses.KEY_ENTER):
                    return value.strip()
                if key in ("\b", "\x7f", curses.KEY_BACKSPACE):
                    value = value[:-1]
                elif key == "\x15":
                    value = ""
                elif isinstance(key, str) and key.isprintable():
                    value += key
        finally:
            self.screen.timeout(250 if self.sync else 1000)

    def move(self, key: str):
        if not self.overlay and not self.error:
            self.status("")
        area, _ = self.view_layout()
        if self.overlay:
            size = self.screen.getmaxyx()[0] - 1
        else:
            size = area.detail_rows if self.mode == "expanded" else area.rows
        half = max(1, size // 2)
        step = {"j": 1, "k": -1, "\x04": half, "\x15": -half,
                "G": sys.maxsize, "gg": -sys.maxsize}[key]
        if self.overlay:
            self.overlay_scroll += step
        elif self.mode == "expanded":
            self.scroll += step
        else:
            self.selected = max(0, min(len(self.tasks) - 1, self.selected + step))
            self.scroll = 0

    def search(self, direction: int):
        if not self.query:
            self.status("No active search.")
            return
        for offset in range(1, len(self.tasks) + 1):
            index = (self.selected + offset * direction) % len(self.tasks)
            if matches(self.tasks[index], self.query):
                self.selected, self.scroll = index, 0
                self.status("/" + self.query)
                return
        self.status(f"No match for {self.query}", True)

    def edit(self, key: str):
        task = self.current()
        field = {"1": "description", "2": "scheduled", "3": "priority",
                 "4": "annotation", "5": "due"}[key]
        if task.get(UDA_UID) and field in ("description", "due"):
            self.status("Brightspace controls this field. Use schedule or notes.", True)
            return
        initial = task.get(field, "") if field in ("description", "priority") else ""
        value = self.prompt(f"{field.capitalize()}: ", initial)
        if value is None or (not value and field in ("description", "annotation")):
            return
        if field == "priority":
            value = value.upper()
            if value not in ("H", "M", "L", ""):
                raise ValueError("Priority must be H, M, L or empty")
        if field == "annotation":
            run_task(task["uuid"], "annotate", "--", value)
        else:
            run_task(task["uuid"], "modify", attribute(field, value))
        self.status("Task updated.")
        self.load()

    def action(self, key: str):
        task = self.current()
        if key == "a":
            title = self.prompt("Personal task: ")
            if not title:
                return
            run_task("add", attribute("description", title))
            self.status("Task added.")
        elif key == "u":
            if not self.undo_uuid:
                self.status("Nothing to undo.")
                return
            run_task(self.undo_uuid, "modify", "status:pending", "end:")
            self.undo_uuid = None
            self.status("Task reopened.")
        elif not task:
            self.status("No task selected.")
            return
        elif key in ("o", "b", "y"):
            self.status(handle_url(task, key))
            return
        elif key == "e":
            self.overlay = EDIT
            return
        elif key == "d":
            if not self.prompt(f"Complete {task['description']}?", confirm=True):
                return
            run_task(task["uuid"], "done")
            self.undo_uuid = task["uuid"]
            self.status("Done. Press u to reopen.")
        elif key == "s":
            stop = bool(task.get("start"))
            run_task(task["uuid"], "stop" if stop else "start")
            self.status("Task stopped." if stop else "Task started.")
        self.load()

    def finish_sync(self):
        job, self.sync = self.sync, None
        try:
            result = job.result()
        except Exception as exc:
            result = SyncReport("Sync failed", errors=[str(exc)])
        if result.recent:
            self.last_sync = [result.summary, "Startup sync skipped. Press R to sync now."]
            return
        self.last_sync = [result.summary]
        for label, entries in (("Added", result.additions), ("Updated", result.updates)):
            if entries:
                self.last_sync.extend(["", label, *entries])
        if result.errors:
            self.last_sync.extend(["", "Errors", *result.errors])
        if result.cancelled:
            self.last_sync.extend(["", "Cancelled assignments for manual review", *result.cancelled])
        if not job.automatic or result.added or result.updated or result.cancelled or result.errors:
            self.status("L review · " + result.summary, bool(result.errors))
        self.load()  # A partial sync may have changed tasks too.

    def handle(self, key) -> bool:
        key = {curses.KEY_UP: "k", curses.KEY_DOWN: "j", curses.KEY_NPAGE: "\x04",
               curses.KEY_PPAGE: "\x15", curses.KEY_HOME: "gg", curses.KEY_END: "G",
               curses.KEY_ENTER: "\n"}.get(key, key)
        if key == "g" and not self.pending_g:
            self.pending_g = True
            return True
        if self.pending_g and key == "g":
            key = "gg"
        self.pending_g = False
        if key in ("j", "k", "G", "gg", "\x04", "\x15"):
            self.move(key)
            return True
        if self.overlay:
            if key in ("q", "\x1b", "?", "\n"):
                self.overlay = ""
            elif self.overlay == EDIT and key in ("1", "2", "3", "4", "5"):
                self.overlay = ""
                self.edit(key)
            return True
        if key == "q":
            return False
        if key in ("?", "L"):
            self.overlay_scroll = 0
            self.overlay = HELP if key == "?" else "\n".join(self.last_sync)
        elif key == "\x1b":
            self.status("")
            if self.mode == "expanded":
                self.scroll = 0
                self.mode = "split"
        elif key == "z":
            self.mode = "split" if self.mode == "hidden" else "hidden"
            self.scroll = 0
        elif key in ("\n", "\r") and self.tasks:
            self.mode = "split" if self.mode == "expanded" else "expanded"
            self.scroll = 0
        elif key == "/":
            value = self.prompt("/", self.query)
            if value is not None:
                self.query = value
                self.search(1)
        elif key in ("n", "N"):
            self.search(1 if key == "n" else -1)
        elif key == "r":
            self.status("")
            self.load()
        elif key == "R":
            if self.sync:
                self.status("Brightspace sync already running.")
            else:
                self.status("")
                self.sync = SyncJob()
        elif key in ("a", "e", "d", "u", "s", "o", "b", "y"):
            self.overlay_scroll = 0
            self.action(key)
        return True

    def run(self, automatic: bool = False):
        curses.set_escdelay(25)  # Allow arrow-key sequences without delaying standalone Esc.
        self.screen.keypad(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        if curses.has_colors():
            try:
                curses.use_default_colors()
                for pair, color in enumerate((curses.COLOR_RED, curses.COLOR_YELLOW,
                                              curses.COLOR_CYAN, curses.COLOR_GREEN), 1):
                    curses.init_pair(pair, color, -1)
                self.colors = True
            except curses.error:
                pass
        try:
            self.horizon = int(run_task("_get", "rc.due").strip())
        except (ValueError, RuntimeError, OSError):
            pass
        self.load()
        if automatic and not self.error:
            try:
                self.sync = SyncJob(automatic=True)
            except OSError as exc:
                self.status(f"Could not start sync — {exc}", True)
        try:
            while True:
                now = datetime.now().astimezone()
                rollover = now.date() != self.now.date()
                self.now = now
                if rollover:
                    self.set_tasks(self.tasks)
                if self.sync and self.sync.done() and self.overlay != EDIT:
                    self.finish_sync()
                self.draw()
                self.screen.timeout(250 if self.sync else 1000)
                try:
                    key = self.screen.get_wch()
                except curses.error:
                    continue
                try:
                    if not self.handle(key):
                        return
                except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    self.status(str(exc), True)
        finally:
            if self.sync:
                self.sync.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--auto-sync", action="store_true",
                        help="Sync on startup if the last successful sync was at least an hour ago")
    args = parser.parse_args()
    try:
        curses.wrapper(lambda screen: UniTaskUI(screen).run(args.auto_sync))
    except KeyboardInterrupt:
        return 130
    except (OSError, curses.error) as exc:
        print(f"uni-tasks: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
