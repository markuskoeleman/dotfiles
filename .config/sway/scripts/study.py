#!/usr/bin/env python3
"""On-demand, local-first study tracker for Linux / Sway (standard library only)."""
from __future__ import annotations

import argparse
import calendar
import curses
import sqlite3
from bisect import bisect_right
from collections import OrderedDict
import math
import os
import subprocess
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

# Settings (seconds). Set a goal to 0 to hide its progress bar.
CATEGORIES = ["Reading", "Problems", "Homework", "Coding"]
DAILY_GOAL = 4 * 3600
WEEKLY_GOAL = 30 * 3600
MONTHLY_GOAL = 120 * 3600
LONG_SESSION_THRESHOLD = 4 * 3600
UNDO_WINDOW = 120  # seconds; accidental stops only
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share").expanduser()
DATA_DIR = DATA_HOME / "study-time"
DB_FILE = DATA_DIR / "study.db"

def boot_id():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


BOOT_ID = boot_id()


def now_ts():
    return datetime.now().timestamp()


# The database is the sole source of truth. Completed intervals never overlap.
# A partial index serves both interval lookup and history browsing.
SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id TEXT PRIMARY KEY NOT NULL,
    category TEXT NOT NULL,
    start REAL NOT NULL,
    end REAL,
    state TEXT NOT NULL CHECK(state IN ('active','pending','history')),
    boot_id TEXT,
    ack_until REAL,
    closed_by TEXT,
    review_required INTEGER NOT NULL DEFAULT 0 CHECK(review_required IN (0,1)),
    edited INTEGER NOT NULL DEFAULT 0 CHECK(edited IN (0,1)),
    CHECK((state='history' AND end IS NOT NULL AND end>start)
          OR (state!='history' AND end IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active ON entries(state) WHERE state='active';
CREATE INDEX IF NOT EXISTS history_start ON entries(start) WHERE state='history';
CREATE INDEX IF NOT EXISTS history_end ON entries(end) WHERE state='history';
CREATE INDEX IF NOT EXISTS review_index ON entries(start) WHERE state='history' AND review_required=1;
CREATE INDEX IF NOT EXISTS pending_index ON entries(start) WHERE state='pending';
CREATE TABLE IF NOT EXISTS lifetime (id INTEGER PRIMARY KEY CHECK(id=1), seconds REAL NOT NULL);
INSERT OR IGNORE INTO lifetime VALUES(1,0);
CREATE TRIGGER IF NOT EXISTS lifetime_insert AFTER INSERT ON entries WHEN NEW.state='history'
BEGIN UPDATE lifetime SET seconds=seconds+(NEW.end-NEW.start) WHERE id=1; END;
CREATE TRIGGER IF NOT EXISTS lifetime_delete AFTER DELETE ON entries WHEN OLD.state='history'
BEGIN UPDATE lifetime SET seconds=seconds-(OLD.end-OLD.start) WHERE id=1; END;
CREATE TRIGGER IF NOT EXISTS lifetime_update AFTER UPDATE OF state,start,end ON entries
WHEN OLD.state='history' OR NEW.state='history'
BEGIN UPDATE lifetime SET seconds=seconds
    -(CASE WHEN OLD.state='history' THEN OLD.end-OLD.start ELSE 0 END)
    +(CASE WHEN NEW.state='history' THEN NEW.end-NEW.start ELSE 0 END) WHERE id=1; END;
"""


def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_FILE, timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA synchronous=FULL')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            # Schema and initial metadata are committed together, even on first launch.
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('BEGIN IMMEDIATE;\n'+SCHEMA+'\nPRAGMA user_version=1;\nCOMMIT;')
        elif version != 1:
            raise ValueError(f'Unsupported study database version: {version}')
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def transaction(db, write=False):
    db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def record(row):
    if row is None:
        return None
    r = {k: row[k] for k in ('id','category','start')}
    for k in ('boot_id','ack_until','closed_by'):
        if row[k] is not None:
            r[k] = row[k]
    if row['end'] is not None:
        r.update(end=row['end'], duration=row['end']-row['start'])
    for k in ('review_required','edited'):
        if row[k]:
            r[k] = True
    return r


def get_active(db):
    return record(db.execute("SELECT * FROM entries WHERE state='active'").fetchone())


def recover(db):
    # Unknown downtime is never counted. Move the old timer to pending atomically.
    if BOOT_ID:
        db.execute("UPDATE entries SET state='pending' WHERE state='active' AND boot_id IS NOT NULL AND boot_id!=?", (BOOT_ID,))


@contextmanager
def writer():
    db = connect()
    try:
        with transaction(db, True):
            recover(db)
            yield db
    finally:
        db.close()


def warning_due(item, end):
    return bool(item and LONG_SESSION_THRESHOLD > 0 and end >= item.get('ack_until', item['start']+LONG_SESSION_THRESHOLD))


def new_active(category, start):
    r = {'id': str(uuid.uuid4()), 'category': category, 'start': start}
    if BOOT_ID:
        r['boot_id'] = BOOT_ID
    return r


def insert(db, r, state):
    db.execute('INSERT INTO entries(id,category,start,end,state,boot_id,ack_until,closed_by,review_required,edited) VALUES(?,?,?,?,?,?,?,?,?,?)',
               (r['id'],r['category'],r['start'],r.get('end'),state,r.get('boot_id'),r.get('ack_until'),r.get('closed_by'),int(bool(r.get('review_required'))),int(bool(r.get('edited')))))


def has_overlap(db, start, end, exclude=None, active=None, now=None):
    # With nonoverlapping completed sessions, only the last interval starting
    # before the proposed end can overlap. No full-history scan is needed.
    if end <= start:
        return False
    row = db.execute("SELECT end FROM entries WHERE state='history' AND start<? AND id!=? ORDER BY start DESC LIMIT 1", (end,exclude or '')).fetchone()
    return bool((row and row['end']>start) or (active and active['id']!=exclude and active['start']<end and now>start and now>active['start']))


def completed(item, end, reason, review=False):
    start = item['start']
    if not math.isfinite(end) or end < start:
        raise ValueError('End must not be before the start.')
    r = dict(item, end=end, duration=end-start, closed_by=reason)
    if review:
        r['review_required'] = True
    else:
        r.pop('review_required',None)
    return r


def finish(db, active, end, reason, review):
    r = completed(active,end,reason,review)
    if has_overlap(db,r['start'],end):
        raise ValueError('Session overlaps existing study time; correct its end or the history.')
    if end > r['start']:
        db.execute("UPDATE entries SET state='history',end=?,closed_by=?,review_required=? WHERE id=?", (end,reason,int(review),r['id']))
    else:
        db.execute('DELETE FROM entries WHERE id=?',(r['id'],))
    return r


def switch_timer(category):
    if category not in CATEGORIES:
        raise ValueError('Unknown category.')
    with writer() as db:
        active, now = get_active(db), now_ts()
        if active and active['category']==category:
            return f'Already tracking {category}.'
        message=''
        if active:
            r=finish(db,active,now,'switch',warning_due(active,now))
            message=f"+{fmt_duration(r['duration'])} {r['category']} | "
        insert(db,new_active(category,now),'active')
        return message+f'Tracking {category}.'


def lifetime(db):
    return max(0,db.execute('SELECT seconds FROM lifetime WHERE id=1').fetchone()[0])


def has_reviews(db):
    return db.execute("SELECT 1 FROM entries WHERE state='history' AND review_required=1 LIMIT 1").fetchone() is not None


def range_lower(db, lo):
    # Include the single possible interval crossing the left boundary. This
    # makes old calendar queries bounded at both ends of the start-time index.
    row=db.execute("SELECT start FROM entries WHERE state='history' AND start<=? ORDER BY start DESC LIMIT 1",(lo,)).fetchone()
    return row[0] if row else lo


def range_rows(db, lo, hi):
    if hi <= lo:
        return []
    return [dict(r) for r in db.execute("SELECT category,start,end FROM entries WHERE state='history' AND start>=? AND start<? AND end>? ORDER BY start",(range_lower(db,lo),hi,lo))]


def range_totals(db, lo, hi):
    if hi<=lo:
        return {}
    return {r[0]:r[1] for r in db.execute("SELECT category,SUM(MIN(end,?)-MAX(start,?)) FROM entries WHERE state='history' AND start>=? AND start<? AND end>? GROUP BY category",(hi,lo,range_lower(db,lo),hi,lo))}


def stop_timer(expected=None,end=None,notification=False):
    # Notification figures are calculated in the same transaction as the stop,
    # so a simultaneous start/stop cannot change the reported achievement.
    with writer() as db:
        active=get_active(db)
        if not active:
            pending=db.execute("SELECT 1 FROM entries WHERE state='pending' LIMIT 1").fetchone()
            message='No timer running.'+(' Previous session needs review.' if pending else '')
            return (None,message,None) if notification else (None,message)
        if expected is not None and active['id']!=expected:
            raise ValueError('Timer changed; try again.')
        now=now_ts()
        if end is not None and end>now:
            raise ValueError('End cannot be in the future.')
        r=finish(db,active,now if end is None else end,'stop' if end is None else 'corrected-stop',end is None and warning_due(active,now))
        message=f"Saved {r['category']}  +{fmt_duration(r['duration'])}"
        today,week,_=period_starts(datetime.fromtimestamp(now).date())
        today_total=sum(range_totals(db,today,now).values())
        week_total=sum(range_totals(db,week,now).values())
        body=f"+{fmt_duration(r['duration'],True)}\nToday: {fmt_duration(today_total,True)}  |  Week: {fmt_duration(week_total,True)}"
        if r.get('review_required'):
            message+=' (review needed)'
            body+='\nLong session saved provisionally — Super+m to review.'
        elif not has_reviews(db):
            for label,goal,lo,amount in (('daily',DAILY_GOAL,today,today_total),('weekly',WEEKLY_GOAL,week,week_total)):
                contribution=max(0,min(r['end'],now)-max(r['start'],lo))
                if goal and amount-contribution<goal<=amount:
                    message+=f' | {label} goal reached!'
                    body+=f'\n{label.capitalize()} goal reached!'
            amount=lifetime(db)
            if int(amount//360000)>int(max(0,amount-r['duration'])//360000):
                milestone=int(amount//360000)*100
                message+=f' | {milestone}h studied!'
                body+=f'\n{milestone} hours studied!'
        return (r,message,body) if notification else (r,message)


def act_on(kind,item_id,action,value=None,expected=None):
    with writer() as db:
        item=record(db.execute('SELECT * FROM entries WHERE id=? AND state=?',(item_id,kind)).fetchone())
        if item is None or (expected is not None and item!=expected):
            raise ValueError('Session changed; reopen the action and try again.')
        now=now_ts()
        if action=='accept':
            if kind=='active':
                db.execute('UPDATE entries SET ack_until=? WHERE id=?',(now+LONG_SESSION_THRESHOLD,item_id))
            elif kind=='history':
                db.execute('UPDATE entries SET review_required=0 WHERE id=?',(item_id,))
            else:
                raise ValueError('Previous-boot sessions require an actual end time.')
            return 'Session accepted.'
        if action=='discard':
            db.execute('DELETE FROM entries WHERE id=?',(item_id,))
            return 'Session discarded.'
        if action=='category':
            if kind!='history' or value not in CATEGORIES:
                raise ValueError('Unknown category or invalid action.')
            db.execute('UPDATE entries SET category=? WHERE id=?',(value,item_id))
            return f'Category changed to {value}.'
        if action=='end':
            limit=item['end'] if kind=='history' else now
            if not math.isfinite(value) or not item['start']<value<=limit:
                raise ValueError('End must be after start and no later than the current end.')
            if has_overlap(db,item['start'],value,item_id,get_active(db),now):
                raise ValueError('Overlaps another study session.')
            if kind=='active':
                r=finish(db,item,value,'corrected-stop',False)
            elif kind=='pending':
                r=completed(item,value,'recovered-corrected')
                db.execute("UPDATE entries SET state='history',end=?,closed_by=?,review_required=0 WHERE id=?",(value,r['closed_by'],item_id))
            else:
                db.execute('UPDATE entries SET end=?,edited=1,review_required=0 WHERE id=?',(value,item_id))
                r=dict(item,end=value,duration=value-item['start'])
            return f"Saved {r['category']}  {fmt_duration(r['duration'])}"
        raise ValueError('Unknown action.')


def add_manual(category,start,end):
    with writer() as db:
        now=now_ts()
        if category not in CATEGORIES or not math.isfinite(start) or not math.isfinite(end) or not start<end<=now:
            raise ValueError('Invalid category or time interval.')
        if has_overlap(db,start,end,active=get_active(db),now=now):
            raise ValueError('Overlaps another study session.')
        r=completed(new_active(category,start),end,'manual')
        insert(db,r,'history')
        return f"Added {category}  +{fmt_duration(r['duration'])} (manual)"


def latest(db):
    return record(db.execute("SELECT * FROM entries WHERE state='history' ORDER BY end DESC LIMIT 1").fetchone())


def undo_candidate(records,active,now):
    if active:
        return None
    r=records.latest
    if r and r.get('closed_by')=='stop' and not r.get('edited') and BOOT_ID and r.get('boot_id')==BOOT_ID and 0<=now-r['end']<=UNDO_WINDOW:
        return r
    return None


def undo_stop(expected):
    with writer() as db:
        r=latest(db)
        if (get_active(db) or not r or r!=expected or r.get('closed_by')!='stop' or r.get('edited') or not BOOT_ID or r.get('boot_id')!=BOOT_ID or not 0<=now_ts()-r['end']<=UNDO_WINDOW):
            raise ValueError('Only the latest accidental stop can be undone within two minutes.')
        db.execute("UPDATE entries SET state='active',end=NULL,closed_by=NULL,review_required=0 WHERE id=?",(r['id'],))
        return f"Resumed {r['category']} (gap included)."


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


def totals_between(items, start, end):
    if isinstance(items, LiveStats):
        return items.totals(start,end)
    totals = dict.fromkeys(CATEGORIES, 0.0)
    for r in items:
        overlap = max(0, min(r["end"], end) - max(r["start"], start))
        if overlap:
            totals[r["category"]] = totals.get(r["category"], 0) + overlap
    return totals


def total(items, start=-math.inf, end=math.inf):
    if isinstance(items, LiveStats) and start == -math.inf and end == math.inf:
        return items.lifetime()
    return sum(totals_between(items, start, end).values())


def period_starts(today):
    return (bounds_for_day(today)[0], bounds_for_day(today - timedelta(days=today.weekday()))[0], bounds_for_day(month_start(today))[0])


def monday_of(day):
    return day - timedelta(days=day.weekday())


def heat_level(seconds):
    return 0 if seconds <= 0 else 1 if seconds < 7200 else 2 if seconds < 14400 else 3 if seconds < 21600 else 4


def day_totals(items, first, count):
    if isinstance(items, LiveStats):
        return items.days(first,count)
    return [total(items, *bounds_for_day(first + timedelta(days=i))) for i in range(count)]


def weekly_totals(items):
    """Split sessions at local calendar-week boundaries, including DST changes."""
    if isinstance(items, LiveStats):
        return items.weeks()
    result = {}
    lo = hi = 0
    d = None
    for item in items:
        start, end = item['start'], item['end']
        if end <= start:
            continue
        # SQL streams records in chronological order: reuse the current week
        # boundaries for every interval in that week, including DST changes.
        if d is None or not lo <= start < hi:
            d = monday_of(datetime.fromtimestamp(start).date())
            lo = bounds_for_day(d)[0]
            hi = bounds_for_day(d + timedelta(days=7))[0]
        while True:
            overlap = max(0, min(hi, end) - max(lo, start))
            if overlap:
                result[d] = result.get(d, 0) + overlap
            if end <= hi:
                break
            d += timedelta(days=7)
            lo = hi
            hi = bounds_for_day(d + timedelta(days=7))[0]
    return result


def full_week_average(weekly, current_monday):
    # Include zero-hour weeks since the first recorded week; never count this week.
    completed = {d: v for d, v in weekly.items() if d < current_monday}
    if not completed:
        return None
    count = (current_monday - min(completed)).days // 7
    return sum(completed.values()) / count


def goal_pace(value, goal, now, monday):
    start = bounds_for_day(monday)[0]
    end = bounds_for_day(monday + timedelta(days=7))[0]
    expected = goal * max(0, min(1, (now-start)/(end-start)))
    days_left = 7 - datetime.fromtimestamp(now).weekday()
    return expected, max(0, goal-value), days_left


def cell_duration(seconds, width):
    """Compact but distinguish a nonzero session from an empty day."""
    if not seconds:
        return '—'
    minutes = int(seconds // 60)
    hours, mins = divmod(minutes, 60)
    label = f'{hours}h{mins:02d}' if hours else (f'{minutes}m' if minutes else '<1m')
    if len(label) > width:
        label = f'{seconds/3600:.1f}h'
    if len(label) > width:
        label = f'{hours}h'
    return label if len(label) <= width else '+' * width


class HistoryRows:
    """A lazy, indexed history sequence. Cache only the pages that are visited."""
    def __init__(self, cache, day):
        self.cache=cache
        self.day=day
        self.where="state='history'"
        self.args=()
        if day is not None:
            lo,hi=bounds_for_day(day)
            self.where+=' AND start>=? AND start<? AND end>?'
            self.args=(range_lower(cache.db,lo),hi,lo)

    def __len__(self):
        return self.cache.get(('history-count',self.day),lambda: self.cache.db.execute('SELECT COUNT(*) FROM entries WHERE '+self.where,self.args).fetchone()[0])

    def page(self,offset):
        return self.cache.get(('history-page',self.day,offset),lambda: [record(r) for r in self.cache.db.execute('SELECT * FROM entries WHERE '+self.where+' ORDER BY start DESC LIMIT 64 OFFSET ?',(*self.args,offset))])

    def __getitem__(self,key):
        if isinstance(key,slice):
            start,stop,step=key.indices(len(self))
            return [self[i] for i in range(start,stop,step)]
        if key<0:
            key+=len(self)
        if not 0<=key<len(self):
            raise IndexError(key)
        return self.page(key//64*64)[key%64]


class Cache:
    """One read connection for the TUI; bounded caches invalidated on any commit.

    All writers use separate short-lived connections, including local UI actions,
    so data_version detects both those and the Sway quick-stop process.
    """
    def __init__(self,db):
        self.db=db
        self.version=None
        self.values=OrderedDict()

    def refresh(self):
        version=self.db.execute('PRAGMA data_version').fetchone()[0]
        if version!=self.version:
            self.values.clear()
            self.version=version

    def get(self,key,compute):
        if key not in self.values:
            self.values[key]=compute()
            if len(self.values)>256:
                self.values.popitem(last=False)
        self.values.move_to_end(key)
        return self.values[key]

    @property
    def latest(self):
        return self.get('latest',lambda: latest(self.db))

    @property
    def reviews(self):
        return self.get('reviews',lambda: [record(r) for r in self.db.execute("SELECT * FROM entries WHERE state='history' AND review_required=1 ORDER BY start DESC")])

    def snapshot(self):
        active=self.get('active',lambda: get_active(self.db))
        pending=self.get('pending',lambda: [record(r) for r in self.db.execute("SELECT * FROM entries WHERE state='pending' ORDER BY start")])
        return self,active,pending

    def history(self,day):
        return self.get(('history',day),lambda: HistoryRows(self,day))

    def fixed_totals(self,lo,hi):
        return self.get(('totals',lo,hi),lambda: range_totals(self.db,lo,hi))

    def day_rows(self,day):
        return self.get(('day-rows',day),lambda: range_rows(self.db,*bounds_for_day(day)))

    def historical_totals(self,lo,hi):
        # Only endpoints move on each tick (rolling windows). Cache fixed whole
        # days in SQL and clip boundary-day rows in memory for exact seconds.
        if hi<=lo:
            return {}
        first=datetime.fromtimestamp(lo).date()
        last=datetime.fromtimestamp(hi).date()
        first_lo,first_hi=bounds_for_day(first)
        last_lo,last_hi=bounds_for_day(last)
        if first==last:
            if lo==first_lo and hi==first_hi:
                return self.fixed_totals(lo,hi)
            return totals_between(self.day_rows(first),lo,hi)
        result={}
        middle_lo=lo if lo==first_lo else first_hi
        middle_hi=last_lo
        if middle_hi>middle_lo:
            result.update(self.fixed_totals(middle_lo,middle_hi))
        if lo!=first_lo:
            merge_totals(result,totals_between(self.day_rows(first),lo,first_hi))
        if hi>last_lo:
            merge_totals(result,totals_between(self.day_rows(last),last_lo,hi))
        return result

    def historical_days(self,first,count):
        def compute():
            # Fetch the displayed period once, then split each interval at local
            # midnight. No per-day SQL query or repeated history scan.
            edges=[bounds_for_day(first+timedelta(days=i))[0] for i in range(count+1)]
            values=[0.0]*count
            for r in range_rows(self.db,edges[0],edges[-1]):
                i=max(0,bisect_right(edges,r['start'])-1)
                while i<count and edges[i]<r['end']:
                    values[i]+=max(0,min(r['end'],edges[i+1])-max(r['start'],edges[i]))
                    i+=1
            return values
        return self.get(('days',first,count),compute)

    def historical_weeks(self):
        # Full-history calculation only when reports are first opened or the DB
        # changes. Stream just the two needed columns; never load all records.
        return self.get('weeks',lambda: weekly_totals(self.db.execute("SELECT start,end FROM entries WHERE state='history' ORDER BY start")))


def merge_totals(target,source):
    for k,v in source.items():
        target[k]=target.get(k,0)+v


class LiveStats:
    def __init__(self,cache,active,now):
        self.cache=cache
        self.active=dict(active,end=max(active['start'],now)) if active else None

    def totals(self,lo,hi):
        result=dict.fromkeys(CATEGORIES,0.0)
        merge_totals(result,self.cache.historical_totals(lo,hi))
        if self.active:
            merge_totals(result,totals_between([self.active],lo,hi))
        return result

    def lifetime(self):
        return self.cache.get('lifetime',lambda: lifetime(self.cache.db))+(self.active['end']-self.active['start'] if self.active else 0)

    def days(self,first,count):
        values=list(self.cache.historical_days(first,count))
        if self.active:
            lo=self.active['start']; hi=self.active['end']
            first_day=max(first,datetime.fromtimestamp(lo).date())
            last_day=min(first+timedelta(days=count-1),datetime.fromtimestamp(hi).date())
            for i in range((first_day-first).days,(last_day-first).days+1):
                a,b=bounds_for_day(first+timedelta(days=i))
                values[i]+=max(0,min(hi,b)-max(lo,a))
        return values

    def weeks(self):
        result=dict(self.cache.historical_weeks())
        if self.active:
            merge_totals(result,weekly_totals([self.active]))
        return result


def warnings(records, active, pending, now):
    result = []
    if active and warning_due(active, now):
        result.append(("active", active))
    result.extend(("pending", r) for r in pending)
    result.extend(("history", r) for r in records.reviews)
    return result


def notify(title, body):
    try:
        subprocess.run(["notify-send", "-a", "Study Time", title, body], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=False, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        pass


def quick_stop():
    try:
        r,message,body=stop_timer(notification=True)
        notify(f"{r['category']} — session saved" if r else "Study Time",body if r else message)
        print(message)
    except (OSError,ValueError,sqlite3.Error) as exc:
        notify("Study Time — error",str(exc))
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
        self.body_end = 0
        self.drawing_body = False
        self.heatmap = False
        self.heatmap_start = monday_of(self.day) - timedelta(weeks=15)
        self.colors = {"title": curses.A_BOLD, "good": curses.A_BOLD, "warn": curses.A_BOLD,
                       "dim": curses.A_DIM, "normal": 0, "selected": curses.A_REVERSE,
                       "heat1": curses.A_DIM, "heat2": curses.A_BOLD, "heat3": 0, "heat4": curses.A_BOLD}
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
                if curses.COLORS >= 256:
                    # Calendar-only colors: increasing green intensity, legible text.
                    for i, (fg, bg) in enumerate(((252, 22), (255, 28), (255, 29), (16, 77)), 4):
                        curses.init_pair(i, fg, bg)
                        self.colors[f"heat{i-3}"] = curses.color_pair(i)
            except curses.error:
                pass
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.s.keypad(True)
        curses.set_escdelay(10)
        self.s.timeout(1000)

    def put(self, y, x, text, style="normal", extra=0):
        h, w = self.s.getmaxyx()
        if self.drawing_body:
            if not 3 <= y < self.body_end:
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

    def footer(self, state, now, warns):
        records, active, pending = state
        h, w = self.s.getmaxyx()
        # Only reserve rows for content that is actually present.
        if self.message:
            self.put(h-7 if warns else h-4, 2, self.message,
                     "warn" if self.message.startswith("! ") else "good")
        if warns:
            self.warning_index %= len(warns)
            kind, r = warns[self.warning_index]
            title = "Previous boot — not counted" if kind == "pending" else "Long session — verify study time"
            self.put(h-6, 2, f"! {title} ({self.warning_index+1}/{len(warns)})", "warn")
            detail = f"{r['category']} | {datetime.fromtimestamp(r['start']):%d %b %H:%M}"
            if kind != "pending":
                detail += f" | {fmt_duration(r.get('end', now)-r['start'])} (provisional)"
            self.put(h-5, 2, detail, "warn")
            actions = ("a save end" if kind == "pending" else "a accept") + "  e edit  d discard  w next"
            if self.view == "history":
                actions = "t timer to resolve warning   w next warning"
            self.put(h-4, 2, actions, "dim")
        self.rule(h-3)
        keys = {"timer": "1–4 start/switch  s stop  S correct  j/k select" + ("  u undo" if undo_candidate(records, active, now) else ""),
                "reports": "s stop  S correct",
                "calendar": "hjkl/arrows  [ ] " + ("16 weeks" if self.heatmap else "month") + "  g today  v view  Enter history",
                "history": "j/k select  e shorten  x category  d delete  A add  g all days"}
        self.put(h-2, 2, keys[self.view], "dim")
        self.put(h-1, 2, "t timer  r reports  c calendar  H history  q close", "dim")

    def draw_timer(self, state, now, items):
        _, active, _ = state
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
        today = datetime.fromtimestamp(now).date()
        _, week, month = period_starts(today)
        monday = monday_of(today)
        weekly = weekly_totals(items)
        weeks = [(monday-timedelta(weeks=i), weekly.get(monday-timedelta(weeks=i), 0))
                 for i in range(7, -1, -1)]
        w = self.s.getmaxyx()[1]
        monthly = totals_between(items, month, now)
        month_total = sum(monthly.values())
        breakdown_count = len(self.breakdown_rows(monthly))
        # Fit the chart to the remaining space after reserving every statistic.
        fixed_rows = 1 + 3 + (4 if WEEKLY_GOAL else 1) + 4 + 1 + breakdown_count + (2 if MONTHLY_GOAL else 1) + 1
        chart_budget = self.body_end - 3 - fixed_rows
        separators = min(3, max(0, chart_budget - 6))
        rows = min(8, chart_budget - separators)
        if rows < 3:
            self.resize_notice(3 + fixed_rows + 3)
            return
        self.put(3, 2, "WEEKLY PERFORMANCE / LAST 8 WEEKS", "title")
        peak = max([v for _, v in weeks] + [WEEKLY_GOAL, 3600])
        raw_step = peak / rows / 3600
        magnitude = 10 ** math.floor(math.log10(raw_step))
        step_hours = max(1, next(k*magnitude for k in (1, 2, 2.5, 5, 10) if k*magnitude >= raw_step))
        step = step_hours * 3600
        cell = max(4, min(10, (w-9)//8))
        x0 = 7
        bar = max(2, cell-2)
        goal_row = max(1, min(rows, round(WEEKLY_GOAL/step))) if WEEKLY_GOAL else None
        heights = ' ▁▂▃▄▅▆▇█'
        for row in range(rows, 0, -1):
            y = 4 + rows-row
            goal_line = row == goal_row
            if row in (rows, 1) or row % 2 == 0:
                self.put(y, 2, f'{row*step_hours:g}h', 'dim')
            if goal_line:
                self.put(y, x0, '┄'*(cell*8-1), 'warn')
            for i, (_, value) in enumerate(weeks):
                fraction = max(0, min(1, value/step-(row-1)))
                level = min(8, math.ceil(fraction*8))
                if level:
                    self.put(y, x0+i*cell, heights[level]*bar, 'title' if i==7 else 'good')
        y = 4 + rows
        for i, (d, value) in enumerate(weeks):
            label = d.strftime('%d/%m') if cell >= 6 else f'W{d.isocalendar().week:02d}'
            self.put(y, x0+i*cell, label, 'title' if i==7 else 'dim')
            self.put(y+1, x0+i*cell, cell_duration(value, cell-1), 'title' if i==7 else 'normal')
        legend = 'Cyan: current (partial)' + (f' | ┄ goal {fmt_duration(WEEKLY_GOAL, True)}' if WEEKLY_GOAL else '')
        self.put(y+2, 2, legend, 'dim')
        y += 3
        if separators >= 2:
            self.rule(y)
            y += 1
        # Pace is a neutral linear reference, not a prescription for daily work.
        value = weekly.get(monday, 0)
        if WEEKLY_GOAL:
            expected, remaining, days_left = goal_pace(value, WEEKLY_GOAL, now, monday)
            delta = value - expected
            pace = 'on pace' if abs(delta) < 60 else f'{fmt_duration(abs(delta), True)} {"ahead" if delta > 0 else "behind"} linear pace'
            self.put(y, 2, f'Week  {fmt_duration(value, True)} / {fmt_duration(WEEKLY_GOAL, True)}', 'good' if value >= WEEKLY_GOAL else 'normal')
            n = max(12, min(40, w-5))
            filled = min(n, int(value/WEEKLY_GOAL*n))
            self.put(y+1, 2, '█'*filled, 'good')
            self.put(y+1, 2+filled, '░'*(n-filled), 'dim')
            self.put(y+1, 2+min(n-1, int(expected/WEEKLY_GOAL*n)), '│', 'warn')
            self.put(y+2, 2, pace + ' (│)', 'good' if delta >= 0 else 'dim')
            self.put(y+3, 2, f'Left {fmt_duration(remaining, True)} | {fmt_duration(remaining/days_left, True)}/day ({days_left} incl. today)', 'dim')
        else:
            self.put(y, 2, f'This week  {fmt_duration(value, True)}', 'good')
        y += 4 if WEEKLY_GOAL else 1
        if separators >= 1:
            self.rule(y)
            y += 1
        a, b = total(items, now-7*86400, now), total(items, now-14*86400, now-7*86400)
        last30 = total(items, now-30*86400, now)
        delta = a-b
        sign = '+' if delta >= 0 else '−'
        average = full_week_average(weekly, monday)
        self.put(y, 2, f'LAST 7 DAYS   {fmt_duration(a, True)}', 'good')
        self.put(y+1, 2, f'{sign}{fmt_duration(abs(delta), True)} vs prior 7 days', 'dim')
        self.put(y+2, 2, f'LAST 30 DAYS  {fmt_duration(last30, True)}  |  {fmt_duration(last30/30, True)}/day')
        self.put(y+3, 2, f'AVG FULL WEEK {fmt_duration(average, True) if average is not None else "—"}  |  Best {fmt_duration(max(weekly.values(), default=0), True)}')
        y += 4
        if separators >= 3:
            self.rule(y)
            y += 1
        self.put(y, 2, 'THIS MONTH / ACTIVITY', 'title')
        bottom = self.draw_breakdown(y+1, monthly)
        self.progress(bottom, 'Month', month_total, MONTHLY_GOAL)
        self.put(bottom+(2 if MONTHLY_GOAL else 1), 2, f'ALL TIME   {fmt_duration(total(items), True)}', 'good')

    def breakdown_rows(self, totals):
        # Retain historical categories without crowding the screen.
        rows = [(cat, totals.get(cat, 0)) for cat in CATEGORIES]
        other = set(totals)-set(CATEGORIES)
        if other:
            rows.append(('Other', sum(totals[c] for c in other)))
        return rows

    def draw_breakdown(self, y, totals):
        rows = self.breakdown_rows(totals)
        amount = sum(totals.values())
        w = self.s.getmaxyx()[1]
        n = max(3, min(24, w-35))
        for i, (cat, seconds) in enumerate(rows):
            ratio = seconds/amount if amount else 0
            self.put(y+i, 2, f'{cat[:12]:<12} {fmt_duration(seconds, True):>10}')
            fill = min(n, math.ceil(ratio*n))
            self.put(y+i, 26, '█'*fill, 'good')
            self.put(y+i, 26+fill, '░'*(n-fill), 'dim')
            self.put(y+i, 27+n, f'{ratio:>4.0%}', 'dim')
        return y+len(rows)

    def draw_calendar(self, items, now):
        if self.heatmap:
            self.draw_heatmap(items, now)
            return
        m = month_start(self.day)
        today = datetime.fromtimestamp(now).date()
        count = calendar.monthrange(m.year, m.month)[1]
        days = day_totals(items, m, count)
        weeks = calendar.Calendar().monthdatescalendar(m.year, m.month)
        selected = totals_between(items, *bounds_for_day(self.day))
        # Calendar content uses its actual number of weeks (4–6), not a fixed grid.
        required = 3 + 2 + 2*len(weeks) + 2 + 1 + len(self.breakdown_rows(selected)) + 2
        if self.body_end < required:
            self.resize_notice(required)
            return
        spare = self.body_end - required
        top = 4 if spare >= 4 else 3
        grid = top + (3 if spare >= 4 else 2)
        self.put(top, 2, f'{m:%B %Y}   [ ]', 'title')
        cell = max(5, min(12, (self.s.getmaxyx()[1]-5)//7))
        for i, name in enumerate(('Mo','Tu','We','Th','Fr','Sa','Su')):
            self.put(grid-1, 2+i*cell, name.center(cell-1), 'dim')
        for row, week in enumerate(weeks):
            for i, d in enumerate(week):
                if d.month != m.month:
                    continue
                v = days[d.day-1]
                level = heat_level(v)
                style = f'heat{level}' if level else 'dim'
                highlight = curses.A_REVERSE if d == self.day else 0
                x = 2+i*cell
                label = f'{d.day:2d}' + ('*' if d==today else ' ')
                self.put(grid+row*2, x, label.center(cell-1), 'title' if d==today and not level else style, highlight)
                value = '' if d>today else cell_duration(v, cell-1)
                self.put(grid+1+row*2, x, value.center(cell-1), style, highlight)
        y = grid + 2*len(weeks) + (1 if spare >= 4 else 0)
        self.put(y, 2, 'Hours: ', 'dim')
        x = 9
        for level, label in enumerate(('0h', '<2h', '2–4h', '4–6h', '6h+')):
            self.put(y, x, label, f'heat{level}' if level else 'dim')
            x += len(label)+2
        self.put(y+1, 2, '* today  |  highlighted = selected', 'dim')
        y += 2
        if spare >= 4:
            self.rule(y)
            y += 1
        self.put(y, 2, f'{self.day:%a %d %b}  {fmt_duration(sum(selected.values()))}', 'good')
        bottom = self.draw_breakdown(y+1, selected)
        elapsed = max(0, min(count, (today-m).days+1))
        month_total = sum(days[:elapsed])
        if spare >= 5:
            self.rule(bottom)
            bottom += 1
        self.put(bottom, 2, f'MONTH TOTAL  {fmt_duration(month_total, True)}  |  {sum(v>0 for v in days[:elapsed])}/{elapsed} days studied', 'good')
        self.put(bottom+1, 2, f'Daily avg {fmt_duration(month_total/elapsed, True) if elapsed else "—"}  |  Best {fmt_duration(max(days[:elapsed], default=0), True)}', 'dim')

    def draw_heatmap(self, items, now):
        today = datetime.fromtimestamp(now).date()
        first = self.heatmap_start
        last = first + timedelta(days=111)
        values = day_totals(items, first, 112)
        selected = totals_between(items, *bounds_for_day(self.day))
        required = 3 + 2 + 1 + 7 + 1 + 1 + len(self.breakdown_rows(selected)) + 3
        if self.body_end < required:
            self.resize_notice(required)
            return
        spare = self.body_end - required
        top = 4 if spare >= 5 else 3
        grid = top + (4 if spare >= 5 else 3)
        self.put(top, 2, 'STUDY ACTIVITY / 16 WEEKS', 'title')
        self.put(top+1, 2, f'{first:%d %b %Y} – {last:%d %b %Y}', 'dim')
        w = self.s.getmaxyx()[1]
        cell = max(2, min(4, (w-7)//16))
        # Label the first displayed month and each visible month boundary.
        for i in range(16):
            d = first+timedelta(weeks=i)
            if i==0 or d.month != (d-timedelta(weeks=1)).month:
                self.put(grid-1, 6+i*cell, d.strftime('%b'), 'dim')
        for row, name in enumerate(('Mo','Tu','We','Th','Fr','Sa','Su')):
            self.put(grid+row, 2, name, 'dim')
            for i in range(16):
                d = first+timedelta(weeks=i, days=row)
                level = heat_level(values[i*7+row])
                mark = ' ' if d>today else ['·','░','▒','▓','█'][level]
                label = (mark*(cell-1) + ('*' if d==today else '')).ljust(cell)
                self.put(grid+row, 6+i*cell, label, f'heat{level}' if level else 'dim', curses.A_REVERSE if d==self.day else 0)
        y = grid + 7 + (1 if spare >= 5 else 0)
        self.put(y, 2, '· 0h  ░ <2h  ▒ 2–4h  ▓ 4–6h  █ 6h+', 'dim')
        y += 1
        if spare >= 5:
            self.rule(y)
            y += 1
        self.put(y, 2, f'{self.day:%a %d %b}  {fmt_duration(sum(selected.values()))}', 'good')
        bottom = self.draw_breakdown(y+1, selected)
        elapsed = max(0, min(112, (today-first).days+1))
        amount = sum(values[:elapsed])
        if spare >= 5:
            self.rule(bottom)
            bottom += 1
        self.put(bottom, 2, f'PERIOD TOTAL  {fmt_duration(amount, True)} | {sum(v>0 for v in values[:elapsed])}/{elapsed} days studied', 'good')
        daily = amount/elapsed if elapsed else 0
        self.put(bottom+1, 2, f'Daily avg {fmt_duration(daily, True) if elapsed else "—"}  |  Weekly avg {fmt_duration(daily*7, True) if elapsed else "—"}', 'dim')
        self.put(bottom+2, 2, 'Weekly avg normalized to seven elapsed days.', 'dim')

    def resize_notice(self, required_end):
        h, w = self.s.getmaxyx()
        required_height = required_end + (h - self.body_end)
        self.put(3, 2, f"Resize for full view: {required_height} rows, 72 columns.", "warn")
        self.put(4, 2, f"Current terminal: {h} rows, {w} columns.", "dim")

    def history_records(self, records):
        return records.history(self.history_day)

    def draw_history(self, records):
        rows=self.history_records(records)
        self.history_index=max(0,min(self.history_index,len(rows)-1))
        self.put(4,2,self.history_day.strftime("%a %d %B %Y") if self.history_day else "ALL COMPLETED SESSIONS", "title")
        self.put(5,2,"! needs review   M manual   E edited", "dim")
        if not rows:
            self.put(7,2,"No completed sessions.","dim")
            return
        height=max(1,self.body_end-7)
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
        records,active,pending=state
        if key in (ord('q'),27):
            return False
        if key in (ord('t'),ord('r'),ord('c'),ord('H')):
            self.view={ord('t'):'timer',ord('r'):'reports',ord('c'):'calendar',ord('H'):'history'}[key]
            if key==ord('H'):
                self.history_day=None
                self.history_index=0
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
            movement={curses.KEY_LEFT:-step,curses.KEY_RIGHT:step,curses.KEY_UP:-vertical,curses.KEY_DOWN:vertical,ord('h'):-step,ord('l'):step,ord('j'):vertical,ord('k'):-vertical}
            if key in movement:
                self.day+=timedelta(days=movement[key])
                if self.heatmap:
                    offset=(self.day-self.heatmap_start).days//112
                    self.heatmap_start+=timedelta(days=112*offset)
            elif key in (ord('['),ord(']')):
                direction=1 if key==ord(']') else -1
                if self.heatmap:
                    self.day+=timedelta(weeks=16*direction)
                    self.heatmap_start+=timedelta(weeks=16*direction)
                else:
                    target=shift_month(self.day,direction)
                    self.day=target.replace(day=min(self.day.day,calendar.monthrange(target.year,target.month)[1]))
            elif key==ord('v'):
                self.heatmap=not self.heatmap
                if self.heatmap:
                    self.heatmap_start=monday_of(max(self.day,date.today()))-timedelta(weeks=15)
                    if self.day<self.heatmap_start:
                        self.heatmap_start=monday_of(self.day)-timedelta(weeks=15)
            elif key==ord('g'):
                self.day=date.today()
                self.heatmap_start=monday_of(self.day)-timedelta(weeks=15)
            elif key in (10,13,curses.KEY_ENTER):
                self.history_day=self.day
                self.history_index=0
                self.view='history'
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
        # Recovery is a single transaction on launch; never block on a review.
        with writer():
            pass
        db=connect()
        cache=Cache(db)
        try:
            while True:
                self.s.erase()
                try:
                    # No transaction remains open while waiting for input or a dialog.
                    cache.refresh()
                    with transaction(db):
                        state=cache.snapshot()
                        records,active,pending=state
                        now=now_ts()
                        items=LiveStats(cache,active,now)
                        self.header(now)
                        h,w=self.s.getmaxyx()
                        if w>=48 and (records.reviews or warning_due(active,now)):
                            self.put(1,2,"* Totals include time awaiting review.","warn")
                        warns = warnings(records, active, pending, now)
                        self.body_end = h - 3 - (3 if warns else 0) - bool(self.message)
                        if h < 12 or w < 30:
                            self.s.erase()
                            self.put(0, 0, "Enlarge terminal. q close", "warn")
                        elif w < 72:
                            self.put(3, 2, "Resize to at least 72 columns.", "warn")
                            self.put(4, 2, f"Current terminal: {h} rows, {w} columns.", "dim")
                        elif h < 19 or (self.view == 'timer' and self.body_end < 25):
                            self.resize_notice(25 if self.view == 'timer' else 16)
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
                        if h >= 12 and w >= 30:
                            self.footer(state,now,warns)
                    self.s.refresh()
                    key=self.s.getch()
                    if not self.handle(key,state,now):
                        return
                    cache.refresh()
                except (OSError,ValueError,OverflowError,sqlite3.Error) as exc:
                    cache.values.clear()
                    self.message=f"! {exc}"
                    self.put(3,2,self.message,"warn")
                    self.s.refresh()
                    if self.s.getch() in (ord('q'),27):
                        return
        finally:
            db.close()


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
    except (OSError,ValueError,sqlite3.Error) as exc:
        parser.exit(1,f"study: {exc}\n")


if __name__=='__main__':
    main()
