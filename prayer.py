#!/usr/bin/env python3
"""Read-only prayer analysis over HabitKit iCloud backups.

HabitKit's backup JSON is an internal format, not a public API: it can change
without notice. Everything here validates what it reads and fails loudly
rather than guessing. Standard library only.

Usage: python3 prayer.py [--file PATH] [--habit NAME] [--since DATE] [--until DATE] [--json] COMMAND
Commands: check, summary, daily, months, weekdays, streaks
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
DEFAULT_GOAL = 5  # used only for days no goal interval covers
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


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
        "distribution": dict(sorted(collections.Counter(vals).items())),
    }


def group(rows: list[dict], key) -> list[dict]:
    buckets: dict[str, list[dict]] = collections.OrderedDict()
    for r in rows:
        buckets.setdefault(key(r), []).append(r)
    out = []
    for k, rs in buckets.items():
        s = summarize(rs)
        out.append({"group": k, **{f: s[f] for f in ("days", "prayers", "avg_per_day", "pct_of_goal", "full_days", "zero_days")}})
    return out


def streaks(rows: list[dict], thresholds=(1, 3, 5)) -> list[dict]:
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
        out.append({
            "at_least": th,
            "longest": best, "longest_from": best_start, "longest_to": best_end,
            "current": cur, "current_from": cur_start if cur else None,
        })
    return out


def check(data: Data, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    last = max(data.counts)
    today_local = (now + dt.timedelta(minutes=data.tz_offset_min)).date()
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
    p.add_argument("command", choices=["check", "summary", "daily", "months", "weekdays", "streaks"])
    p.add_argument("--file", type=Path, help="backup to read (default: newest in the HabitKit iCloud folder)")
    p.add_argument("--habit", default=DEFAULT_HABIT, help=f"habit name in HabitKit (default: {DEFAULT_HABIT})")
    p.add_argument("--since", type=dt.date.fromisoformat, help="first local date, YYYY-MM-DD")
    p.add_argument("--until", type=dt.date.fromisoformat, help="last local date, YYYY-MM-DD")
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
    rows = day_rows(data, a.since, a.until)
    result = {
        "summary": lambda: summarize(rows),
        "daily": lambda: rows,
        "months": lambda: group(rows, lambda r: r["date"][:7]),
        "weekdays": lambda: sorted(group(rows, lambda r: WEEKDAYS[dt.date.fromisoformat(r["date"]).weekday()]),
                                   key=lambda g: WEEKDAYS.index(g["group"])),
        "streaks": lambda: streaks(rows),
    }[a.command]()
    emit(result, a.json)
    for w in data.warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
