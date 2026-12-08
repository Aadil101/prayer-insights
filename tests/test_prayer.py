"""Tests on synthetic data only; no real backups belong in this repo."""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import prayer  # noqa: E402

PID = "prayer-id"


def backup(completions, version=2, habits=None, intervals=None):
    return {
        "formatVersion": version,
        "habits": habits if habits is not None else [
            {"id": PID, "name": "Prayer", "archived": False},
            {"id": "other", "name": "Shower", "archived": False},
        ],
        "completions": completions,
        "intervals": intervals if intervals is not None else [
            {"habitId": PID, "startDate": "2026-01-01T05:00:00.000Z", "endDate": None,
             "type": "day", "requiredNumberOfCompletionsPerDay": 5},
        ],
        "reminders": [], "categories": [], "categoryMappings": [],
    }


def comp(date, n, tz=-300, habit=PID):
    return {"id": date, "date": date, "habitId": habit, "timezoneOffsetInMinutes": tz,
            "amountOfCompletions": n, "note": None}


def write(obj, name="habitkit_backup_x_1767330000000.json"):
    d = Path(tempfile.mkdtemp())
    p = d / name
    p.write_text(json.dumps(obj))
    return p


class LoadTests(unittest.TestCase):
    def test_utc_converted_to_local_day(self):
        # 03:30Z on Jan 3 is 22:30 on Jan 2 at UTC-5.
        data = prayer.load(write(backup([comp("2026-01-03T03:30:00Z", 4)])))
        self.assertEqual(data.counts, {dt.date(2026, 1, 2): 4})

    def test_midnight_backfill_records(self):
        data = prayer.load(write(backup([comp("2026-06-01T04:00:00.000Z", 3, tz=-240)])))
        self.assertEqual(data.counts, {dt.date(2026, 6, 1): 3})

    def test_custom_habit_name(self):
        habits = [{"id": PID, "name": "Salah"}]
        data = prayer.load(write(backup([comp("2026-01-02T05:00:00Z", 2)], habits=habits)), "salah")
        self.assertEqual(data.habit["name"], "Salah")

    def test_ignores_other_habits(self):
        data = prayer.load(write(backup([comp("2026-01-02T05:00:00Z", 2),
                                         comp("2026-01-02T05:00:00Z", 1, habit="other")])))
        self.assertEqual(sum(data.counts.values()), 2)

    def test_unknown_format_version_fails(self):
        with self.assertRaises(prayer.FormatError):
            prayer.load(write(backup([comp("2026-01-02T05:00:00Z", 2)], version=3)))

    def test_missing_field_fails(self):
        c = comp("2026-01-02T05:00:00Z", 2)
        del c["amountOfCompletions"]
        with self.assertRaises(prayer.FormatError):
            prayer.load(write(backup([c])))

    def test_missing_habit_fails(self):
        with self.assertRaises(prayer.FormatError):
            prayer.load(write(backup([], habits=[{"id": "x", "name": "Shower"}])))

    def test_duplicate_day_fails(self):
        with self.assertRaises(prayer.FormatError):
            prayer.load(write(backup([comp("2026-01-02T05:00:00Z", 2), comp("2026-01-02T20:00:00Z", 3)])))

    def test_export_time_from_filename(self):
        p = write(backup([comp("2026-01-02T05:00:00Z", 2)]))
        self.assertEqual(prayer.export_time(p), dt.datetime(2026, 1, 2, 5, 0, tzinfo=dt.timezone.utc))

    def test_latest_backup_by_filename_epoch(self):
        d = Path(tempfile.mkdtemp())
        for ms in ("1767330000000", "1767500000000", "1767400000000"):
            (d / f"habitkit_backup_x_{ms}.json").write_text("{}")
        self.assertTrue(prayer.find_latest_backup(d).name.endswith("1767500000000.json"))


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        days = {1: 5, 2: 5, 3: 0, 5: 3, 6: 5}   # Jan 4 not logged
        self.data = prayer.load(write(backup([comp(f"2026-01-{d:02d}T05:00:00Z", n) for d, n in days.items()]),
                                      name="habitkit_backup_x_1767700000000.json"))  # exported Jan 6
        self.rows = prayer.day_rows(self.data, None, None)

    def test_unlogged_days_are_zero(self):
        self.assertEqual(len(self.rows), 6)
        jan4 = self.rows[3]
        self.assertEqual((jan4["prayers"], jan4["logged"]), (0, False))

    def test_summary(self):
        s = prayer.summarize(self.rows)
        self.assertEqual(s["prayers"], 18)
        self.assertEqual(s["goal_prayers"], 30)
        self.assertEqual(s["full_days"], 3)
        self.assertEqual(s["zero_days"], 2)
        self.assertEqual(s["days_logged"], 5)

    def test_streaks(self):
        by = {s["at_least"]: s for s in prayer.streaks(self.rows)}
        self.assertEqual(by[5]["longest"], 2)
        self.assertEqual(by[5]["longest_from"], "2026-01-01")
        self.assertEqual(by[1]["current"], 2)
        self.assertEqual(by[1]["current_from"], "2026-01-05")

    def test_goal_from_intervals(self):
        self.assertEqual(self.data.goal_on(dt.date(2026, 1, 2)), 5)
        self.assertIsNone(self.data.goal_on(dt.date(2025, 12, 30)))

    def test_since_until(self):
        rows = prayer.day_rows(self.data, dt.date(2026, 1, 2), dt.date(2026, 1, 3))
        self.assertEqual([r["prayers"] for r in rows], [5, 0])


if __name__ == "__main__":
    unittest.main()
