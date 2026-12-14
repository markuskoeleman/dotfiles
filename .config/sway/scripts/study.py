#!/usr/bin/env python3
"""On-demand, local-first study tracker for Linux / Sway (standard library only)."""
from __future__ import annotations

import argparse
import calendar
import curses
import fcntl
import json
import math
import os
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

# Settings (seconds). Set a goal to 0 to hide its progress bar.
CATEGORIES = ["Reading",  "Problems", "Homework", "Coding",]
DAILY_GOAL = 4 * 3600
WEEKLY_GOAL = 30 * 3600
MONTHLY_GOAL = 120 * 3600
LONG_SESSION_THRESHOLD = 4 * 3600
UNDO_WINDOW = 120  # seconds; accidental stops only
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share").expanduser()
DATA_DIR = DATA_HOME / "study-time"
ACTIVE_FILE = DATA_DIR / "active.json"
LOG_FILE = DATA_DIR / "sessions.jsonl"
PENDING_FILE = DATA_DIR / "pending.json"
LOCK_FILE = DATA_DIR / ".lock"


def boot_id():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


BOOT_ID = boot_id()


def now_ts():
    return datetime.now().timestamp()


def sync_directory():
    fd = os.open(DATA_DIR, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def locked():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK_FILE.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def atomic_text(path, text):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        sync_directory()
    finally:
        Path(name).unlink(missing_ok=True)


def write_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def valid_ts(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def valid_record(item, completed=False):
    return (isinstance(item, dict) and isinstance(item.get("id"), str)
            and isinstance(item.get("category"), str) and valid_ts(item.get("start"))
            and (not completed or (valid_ts(item.get("end")) and item["end"] >= item["start"])))


def read_log():
    """Keep unreadable lines verbatim so a correction never destroys old data."""
    try:
        raw = LOG_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        raw = []
    records, invalid = [], []
    seen = set()
    for line in raw:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            invalid.append(line)
            continue
        if not valid_record(item, True):
            invalid.append(line)
        elif item["id"] not in seen:
            records.append(item)
            seen.add(item["id"])
    return records, invalid


def write_log(records, invalid):
    # Atomic replacement also makes edits and deletion safe. A personal log is small.
    lines = [json.dumps(r, ensure_ascii=False, allow_nan=False, separators=(",", ":")) for r in records]
    atomic_text(LOG_FILE, "".join(line + "\n" for line in lines + invalid))


def write_active(active):
    if active is None:
        ACTIVE_FILE.unlink(missing_ok=True)
        sync_directory()
    else:
        write_json(ACTIVE_FILE, active)


def write_pending(pending):
    if pending:
        write_json(PENDING_FILE, pending)
    else:
        PENDING_FILE.unlink(missing_ok=True)
        sync_directory()


def stale(active):
    return bool(active and BOOT_ID and active.get("boot_id") and active["boot_id"] != BOOT_ID)


def load_state():
    """Must be called under the lock. Reconcile interrupted multi-file writes."""
    records, invalid = read_log()
    active = read_json(ACTIVE_FILE, None)
    pending = read_json(PENDING_FILE, [])
    if active is not None and not valid_record(active):
        raise ValueError(f"Invalid active timer: {ACTIVE_FILE}")
    if not isinstance(pending, list) or not all(valid_record(r) for r in pending):
        raise ValueError(f"Invalid pending sessions: {PENDING_FILE}")
    logged = {r["id"] for r in records}
    clean = {r["id"]: r for r in pending if r["id"] not in logged}
    if list(clean.values()) != pending:
        pending = list(clean.values())
        write_pending(pending)
    if active and (active["id"] in logged or active["id"] in clean):
        write_active(None)
        active = None
    if stale(active):
        # Save before clearing, so a crash cannot lose the previous-boot session.
        pending.append(active)
        write_pending(pending)
        write_active(None)
        active = None
    return records, invalid, active, pending


def snapshot():
    with locked():
        return load_state()


def warning_due(item, end):
    if not item or LONG_SESSION_THRESHOLD <= 0:
        return False
    until = item.get("ack_until", item["start"] + LONG_SESSION_THRESHOLD)
    if not valid_ts(until):
        until = item["start"] + LONG_SESSION_THRESHOLD
    return end >= until


def new_active(category, start):
    return {"id": str(uuid.uuid4()), "category": category, "start": start, "boot_id": BOOT_ID}


def overlaps(start, end, items, exclude=None):
    return any(r["id"] != exclude and start < r["end"] and end > r["start"] for r in items)


def completed(item, end, reason, review=False):
    start = item["start"]
    if not valid_ts(end) or not start <= end:
        raise ValueError("End must not be before the start.")
    r = {"id": item["id"], "category": item["category"], "start": start, "end": end,
         "duration": end - start, "closed_by": reason}
    if item.get("boot_id"):
        r["boot_id"] = item["boot_id"]
    if valid_ts(item.get("ack_until")):
        r["ack_until"] = item["ack_until"]
    if review:
        r["review_required"] = True
    return r


def finish(records, invalid, active, end, reason, review):
    r = completed(active, end, reason, review)
    if overlaps(r["start"], r["end"], records):
        raise ValueError("Session overlaps existing study time; correct its end or the history.")
    if end > r["start"]:
        write_log(records + [r], invalid)
    write_active(None)
    return r


def switch_timer(category):
    with locked():
        records, invalid, active, pending = load_state()
        now = now_ts()
        if active and active["category"] == category:
            return f"Already tracking {category}."
        message = ""
        if active:
            r = finish(records, invalid, active, now, "switch", warning_due(active, now))
            message = f"+{fmt_duration(r['duration'])} {r['category']} | "
        write_active(new_active(category, now))
        return message + f"Tracking {category}."


def stop_timer(expected=None, end=None):
    with locked():
        records, invalid, active, pending = load_state()
        if not active:
            return None, "No timer running." + (" Previous session needs review." if pending else "")
        if expected is not None and active["id"] != expected:
            raise ValueError("Timer changed; try again.")
        now = now_ts()
        if end is not None and end > now:
            raise ValueError("End cannot be in the future.")
        # Explicit correction constitutes review. Ordinary stop retains a long-session flag.
        r = finish(records, invalid, active, now if end is None else end,
                   "stop" if end is None else "corrected-stop", end is None and warning_due(active, now))
        message = f"Saved {r['category']}  +{fmt_duration(r['duration'])}"
        if r.get("review_required"):
            message += " (review needed)"
        elif not any(x.get("review_required") for x in records):
            today, week, _ = period_starts(datetime.fromtimestamp(now).date())
            for label, goal, start in (("daily", DAILY_GOAL, today), ("weekly", WEEKLY_GOAL, week)):
                before = total(records, start, now)
                after = total(records + [r], start, now)
                if goal and before < goal <= after:
                    message += f" | {label} goal reached!"
            if int(total(records + [r]) // 360000) > int(total(records) // 360000):
                message += f" | {int(total(records + [r]) // 360000)*100}h studied!"
        return r, message


def act_on(kind, item_id, action, value=None, expected=None):
    """All mutations re-read state under lock, including edits made from another UI."""
    with locked():
        records, invalid, active, pending = load_state()
        collection = {"active": [active] if active else [], "pending": pending, "history": records}[kind]
        item = next((r for r in collection if r["id"] == item_id), None)
        if item is None or (expected is not None and item != expected):
            raise ValueError("Session changed; reopen the action and try again.")
        now = now_ts()
        if action == "accept":
            if kind == "active":
                item["ack_until"] = now + LONG_SESSION_THRESHOLD
                write_active(item)
            elif kind == "history":
                item.pop("review_required", None)
                write_log(records, invalid)
            else:
                raise ValueError("Previous-boot sessions require an actual end time.")
            return "Session accepted."
        if action == "discard":
            if kind == "active":
                write_active(None)
            elif kind == "pending":
                write_pending([r for r in pending if r["id"] != item_id])
            else:
                write_log([r for r in records if r["id"] != item_id], invalid)
            return "Session discarded."
        if action == "category":
            if value not in CATEGORIES:
                raise ValueError("Unknown category.")
            item["category"] = value
            write_log(records, invalid)
            return f"Category changed to {value}."
        if action == "end":
            end = value
            limit = item["end"] if kind == "history" else now
            if not item["start"] < end <= limit:
                raise ValueError("End must be after start and no later than the current end.")
            others = records + ([dict(active, end=now)] if active and kind != "active" else [])
            if overlaps(item["start"], end, others, item_id):
                raise ValueError("Overlaps another study session.")
            if kind == "active":
                r = finish(records, invalid, item, end, "corrected-stop", False)
            elif kind == "pending":
                r = completed(item, end, "recovered-corrected")
                write_log(records + [r], invalid)
                write_pending([p for p in pending if p["id"] != item_id])
            else:
                item.update(end=end, duration=end-item["start"], edited=True)
                item.pop("review_required", None)
                write_log(records, invalid)
                r = item
            return f"Saved {r['category']}  {fmt_duration(r['duration'])}"
        raise ValueError("Unknown action.")


def add_manual(category, start, end):
    with locked():
        records, invalid, active, pending = load_state()
        now = now_ts()
        if category not in CATEGORIES or not start < end <= now:
            raise ValueError("Invalid category or time interval.")
        others = records + ([dict(active, end=now)] if active else [])
        if overlaps(start, end, others):
            raise ValueError("Overlaps another study session.")
        r = completed(new_active(category, start), end, "manual")
        write_log(records + [r], invalid)
        return f"Added {category}  +{fmt_duration(r['duration'])} (manual)"



def undo_candidate(records, active, now):
    if active or not records:
        return None
    r = max(records, key=lambda x: x["end"])
    if (r.get("closed_by") == "stop" and not r.get("edited") and BOOT_ID
            and r.get("boot_id") == BOOT_ID and 0 <= now-r["end"] <= UNDO_WINDOW):
        return r
    return None


def undo_stop(expected):
    with locked():
        records, invalid, active, pending = load_state()
        r = undo_candidate(records, active, now_ts())
        if r != expected or r is None:
            raise ValueError("Only the latest accidental stop can be undone within two minutes.")
        a = {k: r[k] for k in ("id", "category", "start", "boot_id", "ack_until") if k in r}
        # If interrupted after writing active but before deleting the logged row,
        # reconciliation restores the completed session rather than losing it.
        write_active(a)
        write_log([x for x in records if x["id"] != r["id"]], invalid)
        return f"Resumed {a['category']} (gap included)."


def fmt_duration(seconds, compact=False):
    hours, rem = divmod(max(0, int(seconds)), 3600)
    minutes, secs = divmod(rem, 60)
    if compact:
        return f"{hours}h {minutes:02d}m" if hours else (f"{minutes}m" if minutes else f"{secs}s")
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def bounds_for_day(day):
    return (datetime.combine(day, time.min).timestamp(), datetime.combine(day + timedelta(days=1), time.min).timestamp())


def month_start(day):
    return day.replace(day=1)


def shift_month(day, step):
    i = day.year * 12 + day.month - 1 + step
    return date(i//12, i%12+1, 1)


def intervals(records, active, now):
    return records + ([dict(active, end=max(active["start"], now))] if active else [])


def totals_between(items, start, end):
    totals = dict.fromkeys(CATEGORIES, 0.0)
    for r in items:
        overlap = max(0, min(r["end"], end) - max(r["start"], start))
        if overlap:
            totals[r["category"]] = totals.get(r["category"], 0) + overlap
    return totals


def total(items, start=-math.inf, end=math.inf):
    return sum(totals_between(items, start, end).values())


def period_starts(today):
    return (bounds_for_day(today)[0], bounds_for_day(today - timedelta(days=today.weekday()))[0], bounds_for_day(month_start(today))[0])


def warnings(records, active, pending, now):
    result = []
    if active and warning_due(active, now):
        result.append(("active", active))
    result.extend(("pending", r) for r in pending)
    result.extend(("history", r) for r in reversed(records) if r.get("review_required"))
    return result


def notify(title, body):
    try:
        subprocess.run(["notify-send", "-a", "Study Time", title, body], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


def quick_stop():
    try:
        r, message = stop_timer()
        records, invalid, active, pending = snapshot()
        now = now_ts()
        day, week, _ = period_starts(date.today())
        if r:
            items = intervals(records, active, now)
            today, this_week = total(items, day, now), total(items, week, now)
            body = f"+{fmt_duration(r['duration'], True)}\nToday: {fmt_duration(today, True)}  |  Week: {fmt_duration(this_week, True)}"
            if r.get("review_required"):
                body += "\nLong session saved provisionally — Super+m to review."
            elif not any(x.get("review_required") for x in records):
                for label, amount, goal, start in (("Daily", today, DAILY_GOAL, day), ("Weekly", this_week, WEEKLY_GOAL, week)):
                    contribution = max(0, min(r['end'], now)-max(r['start'], start))
                    if goal and amount-contribution < goal <= amount:
                        body += f"\n{label} goal reached!"
                # Significant milestone, not an interruption while studying.
                lifetime = total(items)
                if int(lifetime//360000) > int((lifetime-r['duration'])//360000):
                    body += f"\n{int(lifetime//360000)*100} hours studied!"
            notify(f"{r['category']} — session saved", body)
        else:
            notify("Study Time", message)
        print(message)
    except (OSError, ValueError) as exc:
        notify("Study Time — error", str(exc))
        raise


class UI:
    def __init__(self, screen):
        self.s = screen
        self.view = "timer"
        self.selected = 0
        self.day = date.today()
        self.history_index = 0
        self.history_day = None
        self.message = ""
        self.warning_index = 0
        self.body_scroll = 0
        self.drawing_body = False
        self.heatmap = False
        self.colors = {"title": curses.A_BOLD, "good": curses.A_BOLD, "warn": curses.A_BOLD,
                       "dim": curses.A_DIM, "normal": 0, "selected": curses.A_REVERSE,
                       "heat1": 0, "heat2": curses.A_BOLD, "heat3": curses.A_BOLD, "heat4": curses.A_BOLD}
        if curses.has_colors():
            try:
                curses.start_color()
                curses.use_default_colors()
                for i, (name, fg, bg) in enumerate([
                    ("title", curses.COLOR_CYAN, -1), ("good", curses.COLOR_GREEN, -1),
                    ("warn", curses.COLOR_YELLOW, -1), ("heat1", curses.COLOR_GREEN, -1),
                    ("heat2", curses.COLOR_GREEN, -1), ("heat3", curses.COLOR_BLACK, curses.COLOR_GREEN),
                    ("heat4", curses.COLOR_BLACK, curses.COLOR_CYAN)], 1):
                    curses.init_pair(i, fg, bg)
                    self.colors[name] |= curses.color_pair(i)
            except curses.error:
                pass
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.s.keypad(True)
        # README: consider increasing this value if you experience input issues
        curses.set_escdelay(10)
        self.s.timeout(1000)

    def put(self, y, x, text, style="normal", extra=0):
        h, w = self.s.getmaxyx()
        if self.drawing_body:
            y -= self.body_scroll
            if not 3 <= y < h-9:
                return
        if 0 <= y < h and 0 <= x < w-1:
            try:
                self.s.addnstr(y, x, str(text), w-x-1, self.colors.get(style, 0) | extra)
            except curses.error:
                pass

    def header(self, now):
        h, w = self.s.getmaxyx()
        self.put(0, 2, f"STUDY TIME / {self.view.upper()}", "title")
        clock = datetime.fromtimestamp(now).strftime("%a %d %b  %H:%M:%S")
        if w >= 48:
            self.put(0, max(2, w-len(clock)-3), clock, "dim")
        else:
            self.put(1, 2, clock, "dim")
        self.rule(2)

    def rule(self, y):
        self.put(y, 2, "─" * max(0, self.s.getmaxyx()[1]-5), "dim")

    def progress(self, y, label, value, goal):
        h, w = self.s.getmaxyx()
        if not goal:
            self.put(y, 2, f"{label:<10} {fmt_duration(value, True)}", "good")
            return
        self.put(y, 2, f"{label:<10} {fmt_duration(value, True)} / {fmt_duration(goal, True)}  ({value/goal:.0%})", "good" if value >= goal else "normal")
        n = max(1, min(30, w-6))
        filled = min(n, int(value/goal*n))
        self.put(y+1, 2, "█" * filled, "good")
        self.put(y+1, 2+filled, "░" * (n-filled), "dim")
        if value >= goal:
            self.put(y+1, n+4, "GOAL REACHED", "good")

    def footer(self, state, now):
        records, invalid, active, pending = state
        h, w = self.s.getmaxyx()
        warns = warnings(records, active, pending, now)
        # Reserve the bottom of every view for the same non-modal warning and keys.
        if self.message:
            self.put(h-9, 2, self.message, "warn" if self.message.startswith("! ") else "good")
        if invalid:
            self.put(h-8, 2, f"! {len(invalid)} unreadable log line(s) preserved; inspect sessions.jsonl.", "warn")
        if warns:
            self.warning_index %= len(warns)
            kind, r = warns[self.warning_index]
            title = "Previous boot — not counted" if kind == "pending" else "Long session — verify study time"
            self.rule(h-7)
            self.put(h-6, 2, f"! {title} ({self.warning_index+1}/{len(warns)})", "warn")
            detail = f"{r['category']} | {datetime.fromtimestamp(r['start']):%d %b %H:%M}"
            if kind != "pending":
                detail += f" | {fmt_duration(r.get('end', now)-r['start'])} (provisional)"
            self.put(h-5, 2, detail, "warn")
            self.put(h-4, 2, ("a save end" if kind == "pending" else "a accept") + "  e edit  d discard  w next", "dim")
        self.rule(h-3)
        keys = {"timer": "1–4 start/switch  s stop  S correct  j/k select" + ("  u undo" if undo_candidate(records, active, now) else ""),
                "reports": "r refresh   h/l views",
                "calendar": "arrows select  [ ] month  v heatmap  Enter history  g today",
                "history": "j/k select  e shorten  x category  d delete  A add  g all days"}
        self.put(h-2, 2, keys[self.view], "dim")
        self.put(h-1, 2, "t timer  r reports  c calendar  H history  q close" + ("  PgUp/PgDn scroll" if self.view != "history" and self.body_limit() else ""), "dim")
        # History reserves e/d for the selected row; warning actions live in other views.
        if warns and self.view == "history":
            self.put(h-4, 2, "t timer to resolve warning   w next warning", "dim")

    def draw_timer(self, state, now, items):
        _, _, active, _ = state
        today, week, _ = period_starts(date.today())
        daily = totals_between(items, today, now)
        day_total = sum(daily.values())
        w = self.s.getmaxyx()[1]
        if w >= 49:
            col = max(25, w//2)
            self.put(4, 2, "TODAY", "dim")
            self.put(5, 2, fmt_duration(day_total), "good")
            self.put(4, col, "THIS SESSION", "dim")
            self.put(5, col, fmt_duration(now-active['start']) if active else "--:--:--", "good" if active else "dim")
        else:
            self.put(4, 2, f"Today       {fmt_duration(day_total)}", "good")
            self.put(5, 2, f"Session     {fmt_duration(now-active['start']) if active else '--:--:--'}")
        self.put(7, 2, f"● {active['category']}  since {datetime.fromtimestamp(active['start']):%H:%M}" if active else "○ Not tracking — choose a category", "good" if active else "dim")
        self.progress(9, "Today", day_total, DAILY_GOAL)
        self.rule(12)
        self.put(13, 2, "ACTIVITY", "title")
        self.put(13, 25, "TODAY", "dim")
        for i, cat in enumerate(CATEGORIES):
            running = active and active["category"] == cat
            self.put(15+i, 2, f"{'›' if i == self.selected else ' '} {i+1}. {cat:<12} {'●' if running else ' '}  {fmt_duration(daily[cat])}", "good" if running else "normal", curses.A_REVERSE if i == self.selected else 0)
        self.rule(20)
        self.progress(21, "This week", total(items, week, now), WEEKLY_GOAL)
        self.put(24, 2, f"ALL TIME   {fmt_duration(total(items), True)}", "good")

    def draw_reports(self, items, now):
        today = date.today()
        day, week, month = period_starts(today)
        periods = [totals_between(items, start, now) for start in (day, week, month)]
        col = max(9, min(12, (self.s.getmaxyx()[1]-15)//3))
        self.put(4, 2, f"{'ACTIVITY':<12}" + "".join(f"{v:>{col}}" for v in ("TODAY", "WEEK", "MONTH")), "title")
        for i, cat in enumerate(CATEGORIES):
            self.put(6+i, 2, f"{cat:<12}" + "".join(f"{fmt_duration(p[cat], True):>{col}}" for p in periods))
        self.put(10, 2, f"{'Total':<12}" + "".join(f"{fmt_duration(sum(p.values()), True):>{col}}" for p in periods), "good")
        self.progress(12, "Month", sum(periods[2].values()), MONTHLY_GOAL)
        last7 = now - 7*86400
        prev7 = now - 14*86400
        last30 = now - 30*86400
        a, b = total(items,last7,now), total(items,prev7,last7)
        change = f"  ({(a/b-1):+.0%})" if b else ""
        self.put(15, 2, f"Last 7 days   {fmt_duration(a, True)}   vs {fmt_duration(b, True)} prior{change}")
        self.put(16, 2, f"Daily average {fmt_duration(a/7, True)}  |  Last 30 days {fmt_duration(total(items,last30,now),True)}")
        self.put(17, 2, f"All time      {fmt_duration(total(items), True)}", "good")
        self.rule(19)
        self.put(20, 2, "LAST 8 WEEKS  (current week partial)", "title")
        monday = today-timedelta(days=today.weekday())
        weeks = []
        for i in range(7,-1,-1):
            d = monday-timedelta(weeks=i)
            weeks.append((d, total(items,bounds_for_day(d)[0], min(now,bounds_for_day(d+timedelta(days=7))[0]))))
        scale = max([v for _,v in weeks]+[WEEKLY_GOAL,1])
        width = max(4, min(28, self.s.getmaxyx()[1]-26))
        for i,(d,v) in enumerate(weeks):
            self.put(21+i, 2, f"{d:%d %b} {fmt_duration(v,True):>9} ")
            self.put(21+i, 19, "█" * max(0, round(v/scale*width)), "good" if i==7 else "title")
        # Weekly record across all history, assigning each interval to actual calendar weeks.
        weekly = {}
        for item in items:
            d = datetime.fromtimestamp(item['start']).date()
            d -= timedelta(days=d.weekday())
            while bounds_for_day(d)[0] < item['end']:
                lo = bounds_for_day(d)[0]
                hi = bounds_for_day(d+timedelta(days=7))[0]
                weekly[d] = weekly.get(d,0) + max(0,min(hi,item['end'])-max(lo,item['start']))
                d += timedelta(days=7)
        self.put(30, 2, f"Best calendar week  {fmt_duration(max(weekly.values(),default=0),True)}", "good")

    def draw_calendar(self, items, now):
        m = month_start(self.day)
        today = date.today()
        if self.heatmap:
            self.draw_heatmap(items, now)
            return
        self.put(4, 2, m.strftime("%B %Y"), "title")
        cell = max(4,min(9,(self.s.getmaxyx()[1]-5)//7))
        for i,name in enumerate(("Mo","Tu","We","Th","Fr","Sa","Su")):
            self.put(6,2+i*cell,name,"dim")
        for row, week in enumerate(calendar.Calendar().monthdatescalendar(m.year,m.month)):
            for i,d in enumerate(week):
                if d.month != m.month:
                    continue
                v=total(items,*bounds_for_day(d))
                level=0 if not v else 1 if v<2*3600 else 2 if v<4*3600 else 3 if v<6*3600 else 4
                label=f"{d.day:2d}" + ("*" if d==today else " ")
                marker=[" ","·",":","#","+"][level]
                self.put(8+row*2,2+i*cell,(label+marker).ljust(cell-1), f"heat{level}" if level else "dim", curses.A_REVERSE if d==self.day else 0)
        self.put(21,2,"· <2h   : 2–4h   # 4–6h   + 6h+   * today","dim")
        selected=totals_between(items,*bounds_for_day(self.day))
        self.rule(23)
        self.put(24,2,f"{self.day:%a %d %b}  {fmt_duration(sum(selected.values()))}","good")
        for i,cat in enumerate(CATEGORIES):
            self.put(25+i,2,f"{cat:<12} {fmt_duration(selected[cat])}")
        end=bounds_for_day(shift_month(m,1))[0]
        start=bounds_for_day(m)[0]
        month_total=total(items,start,end)
        days=[total(items,*bounds_for_day(m+timedelta(days=i))) for i in range(calendar.monthrange(m.year,m.month)[1])]
        elapsed_days=max(0,min(len(days),(today-m).days+1))
        self.put(30,2,f"Month {fmt_duration(month_total,True)} | {sum(v>0 for v in days)}/{elapsed_days} days studied", "good")
        if elapsed_days:
            self.put(31,2,f"Daily avg {fmt_duration(month_total/elapsed_days,True)} | Best {fmt_duration(max(days),True)}", "dim")

    def draw_heatmap(self, items, now):
        today = date.today()
        end = max(today, self.day)
        monday = end - timedelta(days=end.weekday()) - timedelta(weeks=15)
        if self.day < monday:
            monday = self.day - timedelta(days=self.day.weekday())
        self.put(4, 2, "STUDY ACTIVITY / 16 WEEKS", "title")
        self.put(5, 2, f"{monday:%d %b %Y} – {monday+timedelta(days=111):%d %b %Y}", "dim")
        w = self.s.getmaxyx()[1]
        cell = 3 if w >= 56 else 2
        for row, name in enumerate(("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")):
            self.put(8+row, 2, name, "dim")
            for i in range(16):
                d = monday+timedelta(weeks=i, days=row)
                v = total(items, *bounds_for_day(d)) if d <= today else 0
                level = 0 if not v else 1 if v<7200 else 2 if v<14400 else 3 if v<21600 else 4
                marker = " " if d>today else ["·", "░", "▒", "▓", "█"][level]
                self.put(8+row, 6+i*cell, marker*2, f"heat{level}" if level else "dim", curses.A_REVERSE if d==self.day else 0)
        self.put(16, 2, "· 0h  ░ <2h  ▒ 2–4h  ▓ 4–6h  █ 6h+", "dim")
        selected = totals_between(items, *bounds_for_day(self.day))
        self.put(19, 2, f"{self.day:%a %d %b}  {fmt_duration(sum(selected.values()))}", "good")
        for i, cat in enumerate(CATEGORIES):
            self.put(21+i, 2, f"{cat:<12} {fmt_duration(selected[cat])}")
        self.put(27, 2, "Left/right week, up/down day. v month view.", "dim")

    def body_limit(self):
        last = {"timer": 24, "reports": 30, "calendar": 27 if self.heatmap else 31, "history": 0}[self.view]
        return max(0, last - (self.s.getmaxyx()[0]-10)) if self.view != "history" else 0

    def history_records(self, records):
        if self.history_day:
            lo,hi=bounds_for_day(self.history_day)
            records=[r for r in records if r['start']<hi and r['end']>lo]
        return sorted(records,key=lambda r:r['start'],reverse=True)

    def draw_history(self, records):
        rows=self.history_records(records)
        self.history_index=max(0,min(self.history_index,len(rows)-1))
        self.put(4,2,self.history_day.strftime("%a %d %B %Y") if self.history_day else "ALL COMPLETED SESSIONS", "title")
        self.put(5,2,"! needs review   M manual   E edited", "dim")
        if not rows:
            self.put(7,2,"No completed sessions.","dim")
            return
        height=max(1,self.s.getmaxyx()[0]-16)
        offset=max(0,self.history_index-height+1)
        for i,r in enumerate(rows[offset:offset+height],offset):
            start=datetime.fromtimestamp(r['start'])
            end=datetime.fromtimestamp(r['end'])
            flag="!" if r.get('review_required') else "M" if r.get('closed_by')=='manual' else "E" if r.get('edited') else " "
            endfmt=end.strftime('%H:%M' if end.date()==start.date() else '%d %b %H:%M')
            self.put(7+i-offset,2,f"{flag} {start:%d %b %H:%M}–{endfmt} {r['category']:<10} {fmt_duration(r['end']-r['start'],True)}", "warn" if flag=='!' else "normal", curses.A_REVERSE if i==self.history_index else 0)

    def dialog(self, title, lines, prompt="Esc cancel"):
        self.s.erase()
        self.put(1,2,title,"title")
        for i,line in enumerate(lines):
            self.put(3+i,2,line)
        self.put(4+len(lines),2,prompt,"dim")
        self.s.refresh()

    def choose(self,title,lines,valid):
        self.s.timeout(-1)
        try:
            while True:
                self.dialog(title,lines)
                key=self.s.getch()
                if key in (27,ord('q')):
                    return None
                if 0<=key<256 and chr(key) in valid:
                    return chr(key)
        finally:
            self.s.timeout(1000)

    def input_text(self,title,lines):
        self.s.timeout(-1)
        value=""
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        try:
            while True:
                self.dialog(title,lines,"> "+value)
                h,w=self.s.getmaxyx()
                try:
                    self.s.move(min(h-1,4+len(lines)),min(w-2,4+len(value)))
                except curses.error:
                    pass
                key=self.s.getch()
                if key==27:
                    return None
                if key in (10,13,curses.KEY_ENTER):
                    return value.strip()
                if key in (curses.KEY_BACKSPACE,127,8):
                    value=value[:-1]
                elif 32<=key<127 and len(value)<40:
                    value+=chr(key)
        finally:
            try:
                curses.curs_set(0)
            except curses.error:
                pass
            self.s.timeout(1000)

    def parse_time(self,value,reference):
        # HH:MM uses the reference date; use an explicit date for midnight crossings.
        try:
            if len(value)==5 or len(value)==8:
                fmt='%H:%M' if len(value)==5 else '%H:%M:%S'
                return datetime.combine(datetime.fromtimestamp(reference).date(),datetime.strptime(value,fmt).time()).timestamp()
            for fmt in ('%Y-%m-%d %H:%M','%Y-%m-%d %H:%M:%S'):
                try:
                    return datetime.strptime(value,fmt).timestamp()
                except ValueError:
                    pass
        except ValueError:
            pass
        raise ValueError("Use HH:MM or YYYY-MM-DD HH:MM (local time).")

    def correct(self,kind,r):
        now=now_ts()
        limit=r['end'] if kind=='history' else now
        title="CORRECT END TIME"
        desc=f"{r['category']} | started {datetime.fromtimestamp(r['start']):%Y-%m-%d %H:%M:%S}"
        if kind=='pending':
            value=self.input_text(title,[desc,"Previous boot: enter the actual time you stopped.","YYYY-MM-DD HH:MM (or HH:MM on start date)"])
            end=self.parse_time(value,r['start']) if value is not None else None
        else:
            choice=self.choose(title,[desc,f"Current end: {datetime.fromtimestamp(limit):%Y-%m-%d %H:%M:%S}","1. Current end   2. 5 min earlier   3. 15 min earlier","4. 30 min earlier   5. 1 hour earlier","6. Exact end time"],"123456")
            if choice is None:
                return
            if choice=='6':
                value=self.input_text(title,[desc,"HH:MM on end date, or YYYY-MM-DD HH:MM"])
                end=self.parse_time(value,limit) if value is not None else None
            else:
                end=limit-dict(zip('12345',(0,300,900,1800,3600)))[choice]
        if end is not None:
            self.message=act_on(kind,r['id'],"end",end,expected=r)

    def discard(self,kind,r):
        if self.choose("DISCARD SESSION",[f"{r['category']} | {datetime.fromtimestamp(r['start']):%d %b %H:%M}","Discard this session permanently? [y] Yes"],"y"):
            self.message=act_on(kind,r['id'],"discard",expected=r)

    def manual(self):
        choice=self.choose("ADD MISSED SESSION",[f"{i+1}. {cat}" for i,cat in enumerate(CATEGORIES)]+["Only add time actually spent studying."],"1234")
        if choice is None:
            return
        ref=datetime.combine(self.history_day or date.today(),time.min).timestamp()
        start=self.input_text("ADD MISSED SESSION",["Start: HH:MM on selected day or YYYY-MM-DD HH:MM"])
        if start is None:
            return
        start=self.parse_time(start,ref)
        end=self.input_text("ADD MISSED SESSION",["End: HH:MM on start day or YYYY-MM-DD HH:MM"])
        if end is not None:
            self.message=add_manual(CATEGORIES[int(choice)-1],start,self.parse_time(end,start))

    def handle(self,key,state,now):
        records,_,active,pending=state
        if key == ord('q'):
            return False
        if key in (curses.KEY_NPAGE, curses.KEY_PPAGE):
            self.body_scroll = max(0, min(self.body_limit(), self.body_scroll + (8 if key == curses.KEY_NPAGE else -8)))
            return True
        if key in (ord('t'),ord('r'),ord('c'),ord('H')):
            self.body_scroll = 0
            self.view={ord('t'):'timer',ord('r'):'reports',ord('c'):'calendar',ord('H'):'history'}[key]
            if key==ord('H'):
                self.history_day=None
                self.history_index=0
            return True
        if key in (ord('h'),ord('l')):
            self.body_scroll = 0
            views=['timer','reports','calendar','history']
            self.view=views[(views.index(self.view)+(1 if key==ord('l') else -1))%len(views)]
            return True
        warns=warnings(records,active,pending,now)
        if key==ord('w') and warns:
            self.warning_index=(self.warning_index+1)%len(warns)
            return True
        if self.view!='history' and warns and key in (ord('a'),ord('e'),ord('d')):
            kind,r=warns[self.warning_index%len(warns)]
            if key==ord('d'):
                self.discard(kind,r)
            elif key==ord('e') or kind=='pending':
                self.correct(kind,r)
            else:
                self.message=act_on(kind,r['id'],'accept',expected=r)
            return True
        # Stop remains global so the user need not switch screens first.
        if key==ord('s'):
            _,self.message=stop_timer()
            return True
        if key==ord('S'):
            if active:
                self.correct('active',active)
            else:
                self.message="No timer running."
            return True
        if self.view=='timer':
            if key == ord('u'):
                r = undo_candidate(records, active, now)
                if not r:
                    self.message = "No recent stop to undo."
                elif self.choose("UNDO ACCIDENTAL STOP", [f"Resume {r['category']}?", "The gap since stopping will count as study time.", "Only resume if you were studying. [y] Yes"], "y"):
                    self.message = undo_stop(r)
            elif key in (curses.KEY_DOWN,ord('j')):
                self.selected=(self.selected+1)%len(CATEGORIES)
            elif key in (curses.KEY_UP,ord('k')):
                self.selected=(self.selected-1)%len(CATEGORIES)
            elif key in (10,13,curses.KEY_ENTER) or key in map(ord,'1234'):
                if key in map(ord,'1234'):
                    self.selected=int(chr(key))-1
                self.message=switch_timer(CATEGORIES[self.selected])
        elif self.view=='calendar':
            step, vertical = (7,1) if self.heatmap else (1,7)
            movement={curses.KEY_LEFT:-step,curses.KEY_RIGHT:step,curses.KEY_UP:-vertical,curses.KEY_DOWN:vertical,ord('j'):vertical,ord('k'):-vertical}
            if key in movement:
                self.day+=timedelta(days=movement[key])
            elif key in (ord('['),ord(']')):
                target=shift_month(self.day,1 if key==ord(']') else -1)
                self.day=target.replace(day=min(self.day.day,calendar.monthrange(target.year,target.month)[1]))
            elif key==ord('v'):
                self.heatmap=not self.heatmap
                self.body_scroll=0
            elif key==ord('g'):
                self.day=date.today()
            elif key in (10,13,curses.KEY_ENTER):
                self.history_day=self.day
                self.history_index=0
                self.view='history'
                self.body_scroll=0
        elif self.view=='history':
            rows=self.history_records(records)
            if key in (curses.KEY_DOWN,ord('j')):
                self.history_index=min(max(0,len(rows)-1),self.history_index+1)
            elif key in (curses.KEY_UP,ord('k')):
                self.history_index=max(0,self.history_index-1)
            elif key==ord('g'):
                self.history_day=None
                self.history_index=0
            elif key==ord('A'):
                self.manual()
            elif rows:
                r=rows[min(self.history_index,len(rows)-1)]
                if key in (ord('e'),10,13,curses.KEY_ENTER):
                    self.correct('history',r)
                elif key==ord('d'):
                    self.discard('history',r)
                elif key==ord('x'):
                    choice=self.choose('CHANGE CATEGORY',[f"{i+1}. {cat}" for i,cat in enumerate(CATEGORIES)],'1234')
                    if choice:
                        self.message=act_on('history',r['id'],'category',CATEGORIES[int(choice)-1],expected=r)
        return True

    def run(self):
        while True:
            self.s.erase()
            try:
                state=snapshot()
                records,invalid,active,pending=state
                now=now_ts()
                items=intervals(records,active,now)
                self.header(now)
                h,w=self.s.getmaxyx()
                if w >= 48 and (any(r.get("review_required") for r in records) or warning_due(active, now)):
                    self.put(1, 2, "* Totals include time awaiting review.", "warn")
                self.body_scroll=min(self.body_scroll,self.body_limit())
                if h<19 or w<43:
                    self.put(4,2,"Resize for full view (19 rows, 43 columns).","dim")
                    self.put(6,2,f"Today: {fmt_duration(total(items,period_starts(date.today())[0],now))}","good")
                else:
                    self.drawing_body=True
                    try:
                        if self.view=='timer':
                            self.draw_timer(state,now,items)
                        elif self.view=='reports':
                            self.draw_reports(items,now)
                        elif self.view=='calendar':
                            self.draw_calendar(items,now)
                        else:
                            self.draw_history(records)
                    finally:
                        self.drawing_body=False
                self.footer(state,now)
                self.s.refresh()
                key=self.s.getch()
                if not self.handle(key,state,now):
                    return
            except (OSError,ValueError,OverflowError) as exc:
                self.message=f"! {exc}"
                self.put(3,2,self.message,"warn")
                self.s.refresh()
                # Recover without destroying data. Return to normal after next key/tick.
                if self.s.getch() in (ord('q'),27):
                    return


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stop',action='store_true',help='Stop immediately and send an optional desktop notification')
    args=parser.parse_args()
    try:
        if args.stop:
            quick_stop()
        else:
            curses.wrapper(lambda screen:UI(screen).run())
    except KeyboardInterrupt:
        pass
    except (OSError,ValueError) as exc:
        parser.exit(1,f"study: {exc}\n")


if __name__=='__main__':
    main()
