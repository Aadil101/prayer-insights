#!/usr/bin/env python3
"""Read-only prayer analysis over HabitKit iCloud backups.

HabitKit's backup JSON is an internal format, not a public API: it can change
without notice. Everything here validates what it reads and fails loudly
rather than guessing. Standard library only.

Usage: python3 prayer.py [--file PATH] [--habit NAME] [--since DATE] [--until DATE] [--json] COMMAND
Commands: check, summary, daily, months, weekdays, streaks, trend, best, checkin, periods
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

BACKUP_DIR = Path.home() / "Library/Mobile Documents/iCloud~com~roehl~habitkit/Documents"
BACKUP_GLOB = "habitkit_backup_*.json"
KNOWN_FORMAT_VERSIONS = {2}
DEFAULT_HABIT = "Prayer"
# Personal notes on life periods. Kept outside the repo so they are never committed.
PERIODS_FILE = Path.home() / ".config/prayer-insights/periods.json"
DEFAULT_GOAL = 5  # used only for days no goal interval covers
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
LOW_DAY_MAX = 1        # a "low day" has at most this many prayers
DIP_THRESHOLD = 0.5    # 7-day avg this far below the 30-day avg counts as a dip


class FormatError(Exception):
    """The backup does not look the way this tool expects."""


# ---------------------------------------------------------------- loading

def find_latest_backup(directory: Path = BACKUP_DIR) -> Path:
    files = list(directory.glob(BACKUP_GLOB))
    if not files:
        raise FileNotFoundError(f"no {BACKUP_GLOB} in {directory}")
    # The trailing number is the export time in epoch ms; fall back to mtime.
    return max(files, key=lambda p: (export_time(p) or dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc)))


def export_time(path: Path) -> dt.datetime | None:
    m = re.search(r"_(\d{13})\.json$", path.name)
    if not m:
        return None
    return dt.datetime.fromtimestamp(int(m.group(1)) / 1000, dt.timezone.utc)


def parse_utc(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def require(obj: dict, keys: tuple[str, ...], where: str) -> None:
    missing = [k for k in keys if k not in obj]
    if missing:
        raise FormatError(f"{where}: missing keys {missing}; present: {sorted(obj)}")


@dataclass
class Data:
    path: Path
    exported: dt.datetime | None
    habit: dict
    counts: dict[dt.date, int]          # local date -> prayers logged
    intervals: list[dict]               # goal periods for this habit
    tz_offset_min: int                  # most recent offset seen
    warnings: list[str]

    def goal_on(self, day: dt.date) -> int | None:
        # Intervals carry UTC bounds; test local noon converted to UTC.
        t = dt.datetime.combine(day, dt.time(12), dt.timezone.utc) - dt.timedelta(minutes=self.tz_offset_min)
        for iv in self.intervals:
            start = parse_utc(iv["startDate"])
            end = parse_utc(iv["endDate"]) if iv.get("endDate") else None
            if start <= t and (end is None or t <= end):
                return iv.get("requiredNumberOfCompletionsPerDay")
        return None


def load(path: Path, habit_name: str = DEFAULT_HABIT) -> Data:
    with open(path) as f:
        raw = json.load(f)
    warnings: list[str] = []

    if not isinstance(raw, dict):
        raise FormatError(f"top level is {type(raw).__name__}, expected object")
    require(raw, ("formatVersion", "habits", "completions", "intervals"), "top level")
    if raw["formatVersion"] not in KNOWN_FORMAT_VERSIONS:
        raise FormatError(
            f"formatVersion {raw['formatVersion']!r} is not one of {sorted(KNOWN_FORMAT_VERSIONS)}; "
            "the app's format changed — re-inspect the file before trusting any numbers"
        )

    habits = [h for h in raw["habits"] if str(h.get("name", "")).strip().lower() == habit_name.lower()]
    if len(habits) != 1:
        names = [h.get("name") for h in raw["habits"]]
        raise FormatError(f"expected exactly one habit named {habit_name!r}, found {len(habits)}; habits: {names}")
    habit = habits[0]
    require(habit, ("id", "name"), "habit")
    if habit.get("archived"):
        warnings.append(f"the {habit['name']!r} habit is archived in the app")

    counts: dict[dt.date, int] = {}
    offset = None
    last_seen = None
    for c in raw["completions"]:
        if c.get("habitId") != habit["id"]:
            continue
        require(c, ("date", "timezoneOffsetInMinutes", "amountOfCompletions"), "completion")
        when = parse_utc(c["date"])
        day = (when + dt.timedelta(minutes=c["timezoneOffsetInMinutes"])).date()
        n = c["amountOfCompletions"]
        if not isinstance(n, int) or n < 0:
            raise FormatError(f"completion on {day}: amountOfCompletions={n!r}")
        if day in counts:
            # Format 2 has held one record per day with that day's total.
            raise FormatError(f"{day}: more than one record ({counts[day]} and {n}); unsure whether to add or replace")
        counts[day] = n
        if last_seen is None or when > last_seen:
            last_seen, offset = when, c["timezoneOffsetInMinutes"]

    intervals = [iv for iv in raw["intervals"] if iv.get("habitId") == habit["id"]]
    for iv in intervals:
        require(iv, ("startDate", "requiredNumberOfCompletionsPerDay"), "interval")
        if iv.get("type") not in (None, "none", "day"):
            warnings.append(f"interval from {iv['startDate'][:10]} has type {iv.get('type')!r}; goals may not be per-day")

    if not counts:
        raise FormatError(f"the {habit['name']!r} habit has no completions")
    return Data(path, export_time(path), habit, counts, intervals, offset or 0, warnings)


# ---------------------------------------------------------------- analysis

def day_rows(data: Data, since: dt.date | None, until: dt.date | None) -> list[dict]:
    """One row per calendar day. Days with no record are 0, marked logged=False."""
    start = since or min(data.counts)
    end = until or default_end(data)
    rows = []
    d = start
    while d <= end:
        rows.append({
            "date": d.isoformat(),
            "prayers": data.counts.get(d, 0),
            "logged": d in data.counts,
            "goal": data.goal_on(d),
        })
        d += dt.timedelta(days=1)
    return rows


def default_end(data: Data) -> dt.date:
    last = max(data.counts)
    if data.exported:
        exp_local = (data.exported + dt.timedelta(minutes=data.tz_offset_min)).date()
        return max(last, exp_local)
    return last


def summarize(rows: list[dict], goal_default: int = DEFAULT_GOAL) -> dict:
    if not rows:
        return {"days": 0}
    vals = [r["prayers"] for r in rows]
    goal = sum((r["goal"] or goal_default) for r in rows)
    return {
        "from": rows[0]["date"],
        "to": rows[-1]["date"],
        "days": len(rows),
        "days_logged": sum(r["logged"] for r in rows),
        "prayers": sum(vals),
        "goal_prayers": goal,
        "pct_of_goal": round(100 * sum(vals) / goal, 1) if goal else None,
        "avg_per_day": round(sum(vals) / len(vals), 2),
        "full_days": sum(1 for r in rows if r["prayers"] >= (r["goal"] or goal_default)),
        "zero_days": vals.count(0),
        "low_days": sum(1 for v in vals if v <= LOW_DAY_MAX),
        "distribution": dict(sorted(collections.Counter(vals).items())),
    }


def group(rows: list[dict], key) -> list[dict]:
    buckets: dict[str, list[dict]] = collections.OrderedDict()
    for r in rows:
        buckets.setdefault(key(r), []).append(r)
    out = []
    for k, rs in buckets.items():
        s = summarize(rs)
        out.append({"group": k, **{f: s[f] for f in ("days", "prayers", "avg_per_day", "pct_of_goal", "full_days", "zero_days", "low_days")}})
    return out


def streaks(rows: list[dict], thresholds=(1, 2, 3, 4, 5), today: dt.date | None = None) -> list[dict]:
    """Longest and current runs of days with at least N prayers.

    If the last row is `today` (still in progress) and hasn't reached N yet, the
    current streak is counted through yesterday and `needed_today` says how many
    more prayers today keep it alive. It is 0 once today has reached N.
    """
    in_progress = bool(rows) and today is not None and rows[-1]["date"] == today.isoformat()
    out = []
    for th in thresholds:
        best = cur = 0
        best_end = cur_start = best_start = None
        for r in rows:
            if r["prayers"] >= th:
                cur += 1
                if cur == 1:
                    cur_start = r["date"]
                if cur > best:
                    best, best_start, best_end = cur, cur_start, r["date"]
            else:
                cur = 0
        needed = None
        if in_progress:
            needed = max(0, th - rows[-1]["prayers"])
            if needed:  # today hasn't broken anything yet: count through yesterday
                cur = 0
                for r in reversed(rows[:-1]):
                    if r["prayers"] < th:
                        break
                    cur += 1
                    cur_start = r["date"]
        out.append({
            "at_least": th,
            "longest": best, "longest_from": best_start, "longest_to": best_end,
            "current": cur, "current_from": cur_start if cur else None,
            "needed_today": needed,
        })
    return out


def complete_rows(rows: list[dict], today: dt.date | None) -> list[dict]:
    """Rows without today, whose count may still grow."""
    if rows and today is not None and rows[-1]["date"] == today.isoformat():
        return rows[:-1]
    return rows


def window(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    vals = [r["prayers"] for r in rows]
    return {
        "from": rows[0]["date"], "to": rows[-1]["date"], "days": len(rows),
        "prayers": sum(vals),
        "avg_per_day": round(sum(vals) / len(vals), 2),
        "low_days": sum(1 for v in vals if v <= LOW_DAY_MAX),
        "full_days": sum(1 for r in rows if r["prayers"] >= (r["goal"] or DEFAULT_GOAL)),
        "unlogged_days": sum(1 for r in rows if not r["logged"]),
    }


def last_n(rows: list[dict], n: int, skip: int = 0) -> dict | None:
    """The n days ending `skip` days before the end, if there are that many."""
    end = len(rows) - skip
    return window(rows[end - n:end]) if end - n >= 0 else None


def trend(rows: list[dict]) -> dict:
    """Recent averages against the ones before. Pass complete days only."""
    w7, p7, w30, p30 = last_n(rows, 7), last_n(rows, 7, 7), last_n(rows, 30), last_n(rows, 30, 30)
    diff = lambda a, b: round(a["avg_per_day"] - b["avg_per_day"], 2) if a and b else None
    dip = diff(w7, w30)
    return {
        "last7": w7, "prev7": p7, "last30": w30, "prev30": p30,
        "change_7_vs_prev7": diff(w7, p7),
        "change_30_vs_prev30": diff(w30, p30),
        "last7_vs_last30": dip,
        "dip": dip is not None and dip <= -DIP_THRESHOLD,
    }


def best_window(rows: list[dict], n: int) -> dict | None:
    """The n-day stretch with the highest average (the most recent one on ties)."""
    if len(rows) < n:
        return None
    vals = [r["prayers"] for r in rows]
    total = best_total = sum(vals[:n])
    best_end = n
    for i in range(n, len(vals)):
        total += vals[i] - vals[i - n]
        if total >= best_total:
            best_total, best_end = total, i + 1
    return window(rows[best_end - n:best_end])


def best(rows: list[dict]) -> dict:
    """Personal bests and how the last 7 / 30 days compare. Pass complete days only."""
    out = {}
    for n in (7, 30):
        b, cur = best_window(rows, n), last_n(rows, n)
        pace = round(100 * cur["avg_per_day"] / b["avg_per_day"]) if b and cur and b["avg_per_day"] else None
        out[f"best{n}"] = b
        out[f"pace_vs_best{n}_pct"] = pace
    full_months = [g for g in group(rows, lambda r: r["date"][:7]) if g["days"] >= 28]
    out["best_month"] = max(full_months, key=lambda g: g["avg_per_day"]) if full_months else None
    return out


def checkin(rows: list[dict], today: dt.date | None) -> dict:
    """A weekly check-in: last 7 complete days, trend, pace vs best, streaks."""
    done = complete_rows(rows, today)
    t = trend(done)
    in_progress = len(done) < len(rows)
    return {
        "through": done[-1]["date"] if done else None,
        "today_so_far": rows[-1]["prayers"] if in_progress else None,
        "week": t["last7"],
        "prev_week": t["prev7"],
        "change_vs_prev_week": t["change_7_vs_prev7"],
        "last30": t["last30"],
        "week_vs_last30": t["last7_vs_last30"],
        "dip": t["dip"],
        "best": best(done),
        "streaks": streaks(rows, today=today),
    }


def load_periods(path: Path) -> list[dict]:
    """Read the user's period notes: a JSON list of {name, from, until?, note?}."""
    if not path.exists():
        raise FileNotFoundError(f"no period notes at {path}")
    with open(path) as f:
        raw = json.load(f)
    if not isinstance(raw, list):
        raise FormatError(f"{path}: expected a JSON list of periods")
    out = []
    for i, p in enumerate(raw):
        if not isinstance(p, dict) or "name" not in p or "from" not in p:
            raise FormatError(f"{path}: period {i} needs at least 'name' and 'from'")
        start = dt.date.fromisoformat(p["from"])
        end = dt.date.fromisoformat(p["until"]) if p.get("until") else None
        if end and end < start:
            raise FormatError(f"{path}: period {p['name']!r} ends before it starts")
        out.append({"name": p["name"], "from": start, "until": end, "note": p.get("note")})
    return out


def periods(rows: list[dict], notes: list[dict]) -> list[dict]:
    """Stats for each noted period. Pass complete days only; an open period runs to the last one."""
    out = []
    for p in notes:
        lo, hi = p["from"].isoformat(), p["until"].isoformat() if p["until"] else "9999-12-31"
        w = window([r for r in rows if lo <= r["date"] <= hi])
        out.append({
            "period": p["name"],
            "from": lo, "until": w["to"] if w else (p["until"].isoformat() if p["until"] else None),
            "days": w["days"] if w else 0,
            "avg_per_day": w["avg_per_day"] if w else None,
            "low_days": w["low_days"] if w else None,
            "full_days": w["full_days"] if w else None,
            "unlogged_days": w["unlogged_days"] if w else None,
            "ongoing": p["until"] is None,
        })
    return out


def local_today(data: Data, now: dt.datetime | None = None) -> dt.date:
    now = now or dt.datetime.now(dt.timezone.utc)
    return (now + dt.timedelta(minutes=data.tz_offset_min)).date()


def check(data: Data, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    last = max(data.counts)
    today_local = local_today(data, now)
    info = {
        "file": str(data.path),
        "exported_utc": data.exported.isoformat() if data.exported else None,
        "backup_age_hours": round((now - data.exported).total_seconds() / 3600, 1) if data.exported else None,
        "habit": data.habit["name"],
        "records": len(data.counts),
        "first_day": min(data.counts).isoformat(),
        "last_day": last.isoformat(),
        "last_day_count": data.counts[last],
        "current_goal": data.goal_on(today_local),
        "today_local": today_local.isoformat(),
        "warnings": list(data.warnings),
    }
    if last == today_local:
        info["warnings"].append("today is still in progress; its count may be incomplete")
    if data.exported and now - data.exported > dt.timedelta(hours=36):
        info["warnings"].append("newest backup is over 36h old; open HabitKit on the phone so it writes a fresh one")
    return info


# ---------------------------------------------------------------- CLI

def emit(obj, as_json: bool) -> None:
    if as_json:
        json.dump(obj, sys.stdout, indent=2, default=str)
        print()
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, dict):
                print(f"{k}:")
                for k2, v2 in v.items():
                    print(f"  {k2}: {v2}")
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                print(f"{k}:")
                emit(v, False)
            else:
                print(f"{k}: {v}")
    elif isinstance(obj, list) and obj and isinstance(obj[0], dict):
        cols = list(obj[0])
        print(",".join(cols))
        for r in obj:
            print(",".join("" if r[c] is None else str(r[c]) for c in cols))
    else:
        print(obj)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["check", "summary", "daily", "months", "weekdays", "streaks",
                                      "trend", "best", "checkin", "periods"])
    p.add_argument("--file", type=Path, help="backup to read (default: newest in the HabitKit iCloud folder)")
    p.add_argument("--habit", default=DEFAULT_HABIT, help=f"habit name in HabitKit (default: {DEFAULT_HABIT})")
    p.add_argument("--since", type=dt.date.fromisoformat, help="first local date, YYYY-MM-DD")
    p.add_argument("--until", type=dt.date.fromisoformat, help="last local date, YYYY-MM-DD")
    p.add_argument("--periods", type=Path, default=PERIODS_FILE,
                   help=f"period notes for the periods command (default: {PERIODS_FILE})")
    p.add_argument("--json", action="store_true", help="JSON output (default: text/CSV)")
    a = p.parse_args(argv)

    try:
        data = load(a.file or find_latest_backup(), a.habit)
    except (FormatError, FileNotFoundError, json.JSONDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    if a.command == "check":
        emit(check(data), a.json)
        return 0
    notes = []
    if a.command == "periods":
        try:
            notes = load_periods(a.periods)
        except (FormatError, FileNotFoundError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    rows = day_rows(data, a.since, a.until)
    today = local_today(data)
    result = {
        "summary": lambda: summarize(rows),
        "daily": lambda: rows,
        "months": lambda: group(rows, lambda r: r["date"][:7]),
        "weekdays": lambda: sorted(group(rows, lambda r: WEEKDAYS[dt.date.fromisoformat(r["date"]).weekday()]),
                                   key=lambda g: WEEKDAYS.index(g["group"])),
        "streaks": lambda: streaks(rows, today=today),
        "trend": lambda: trend(complete_rows(rows, today)),
        "best": lambda: best(complete_rows(rows, today)),
        "checkin": lambda: checkin(rows, today),
        "periods": lambda: periods(complete_rows(rows, today), notes),
    }[a.command]()
    emit(result, a.json)
    for w in data.warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
