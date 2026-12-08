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


def rows_from(counts, start=dt.date(2026, 3, 1), logged=None):
    """Synthetic day rows; `logged` lists indexes that have no record."""
    return [{"date": (start + dt.timedelta(days=i)).isoformat(), "prayers": n,
             "logged": i not in (logged or ()), "goal": 5} for i, n in enumerate(counts)]


class InsightTests(unittest.TestCase):
    def test_low_days_in_summary_and_groups(self):
        rows = rows_from([0, 1, 2, 1, 5])
        self.assertEqual(prayer.summarize(rows)["low_days"], 3)
        self.assertEqual(prayer.group(rows, lambda r: "all")[0]["low_days"], 3)

    def test_streaks_all_levels_by_default(self):
        self.assertEqual([s["at_least"] for s in prayer.streaks(rows_from([1]))], [1, 2, 3, 4, 5])

    def test_today_in_progress_does_not_break_streak(self):
        rows = rows_from([3, 3, 3, 1])            # last day is today, 1 prayer so far
        today = dt.date.fromisoformat(rows[-1]["date"])
        by = {s["at_least"]: s for s in prayer.streaks(rows, today=today)}
        self.assertEqual((by[3]["current"], by[3]["needed_today"]), (3, 2))
        self.assertEqual(by[3]["current_from"], "2026-03-01")
        self.assertEqual((by[1]["current"], by[1]["needed_today"]), (4, 0))
        self.assertEqual((by[4]["current"], by[4]["needed_today"]), (0, 3))

    def test_streaks_without_today(self):
        by = {s["at_least"]: s for s in prayer.streaks(rows_from([3, 3, 1]))}
        self.assertEqual((by[3]["current"], by[3]["needed_today"]), (0, None))

    def test_complete_rows_drops_today_only(self):
        rows = rows_from([1, 2])
        self.assertEqual(len(prayer.complete_rows(rows, dt.date(2026, 3, 2))), 1)
        self.assertEqual(len(prayer.complete_rows(rows, dt.date(2026, 3, 9))), 2)

    def test_trend_and_dip(self):
        rows = rows_from([4] * 23 + [2] * 7)      # 30 days, last week weaker
        t = prayer.trend(rows)
        self.assertEqual(t["last7"]["avg_per_day"], 2)
        self.assertEqual(t["prev7"]["avg_per_day"], 4)
        self.assertEqual(t["change_7_vs_prev7"], -2)
        self.assertAlmostEqual(t["last30"]["avg_per_day"], 3.53, places=2)
        self.assertTrue(t["dip"])
        self.assertIsNone(t["prev30"])

    def test_no_dip_when_steady(self):
        self.assertFalse(prayer.trend(rows_from([3] * 30))["dip"])

    def test_window_counts_unlogged(self):
        w = prayer.window(rows_from([0, 0, 2], logged=[0]))
        self.assertEqual((w["unlogged_days"], w["low_days"]), (1, 2))

    def test_best_window_prefers_latest_on_tie(self):
        rows = rows_from([5, 5, 1, 5, 5])
        b = prayer.best_window(rows, 2)
        self.assertEqual((b["from"], b["avg_per_day"]), ("2026-03-04", 5))
        self.assertIsNone(prayer.best_window(rows, 9))

    def test_best_and_pace(self):
        rows = rows_from([4] * 7 + [2] * 7)
        b = prayer.best(rows)
        self.assertEqual(b["best7"]["from"], "2026-03-01")
        self.assertEqual(b["pace_vs_best7_pct"], 50)
        self.assertIsNone(b["best30"])
        self.assertIsNone(b["best_month"])         # no month with 28+ days

    def test_checkin_excludes_today_from_averages(self):
        rows = rows_from([3] * 14 + [0])          # today has 0 so far
        today = dt.date.fromisoformat(rows[-1]["date"])
        c = prayer.checkin(rows, today)
        self.assertEqual(c["through"], "2026-03-14")
        self.assertEqual(c["today_so_far"], 0)
        self.assertEqual(c["week"]["avg_per_day"], 3)
        self.assertEqual(c["change_vs_prev_week"], 0)
        by = {s["at_least"]: s for s in c["streaks"]}
        self.assertEqual((by[3]["current"], by[3]["needed_today"]), (14, 3))


class PeriodTests(unittest.TestCase):
    def notes(self, obj):
        d = Path(tempfile.mkdtemp()) / "periods.json"
        d.write_text(json.dumps(obj))
        return prayer.load_periods(d)

    def test_period_stats_and_open_end(self):
        rows = rows_from([1, 1, 4, 4, 4, 2])
        notes = self.notes([{"name": "before", "from": "2026-03-01", "until": "2026-03-02"},
                            {"name": "after", "from": "2026-03-03", "note": "ongoing"}])
        by = {p["period"]: p for p in prayer.periods(rows, notes)}
        self.assertEqual((by["before"]["avg_per_day"], by["before"]["low_days"]), (1, 2))
        self.assertEqual((by["after"]["days"], by["after"]["until"], by["after"]["ongoing"]),
                         (4, "2026-03-06", True))
        self.assertEqual(by["after"]["avg_per_day"], 3.5)

    def test_overlapping_periods_allowed(self):
        rows = rows_from([2, 3, 4])
        notes = self.notes([{"name": "a", "from": "2026-03-01", "until": "2026-03-03"},
                            {"name": "b", "from": "2026-03-02", "until": "2026-03-02"}])
        self.assertEqual([p["days"] for p in prayer.periods(rows, notes)], [3, 1])

    def test_period_outside_data(self):
        notes = self.notes([{"name": "later", "from": "2027-01-01", "until": "2027-01-05"}])
        p = prayer.periods(rows_from([3]), notes)[0]
        self.assertEqual((p["days"], p["avg_per_day"]), (0, None))

    def test_bad_period_notes_fail(self):
        for bad in ({"name": "x"}, [{"name": "x"}], [{"name": "x", "from": "2026-03-05", "until": "2026-03-01"}]):
            with self.assertRaises(prayer.FormatError):
                self.notes(bad)


if __name__ == "__main__":
    unittest.main()
