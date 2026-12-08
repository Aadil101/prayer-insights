# prayer-insights

Read-only analysis of daily prayer counts logged in HabitKit, an iOS habit tracker. The tool reads HabitKit's iCloud backup file and reports averages, goal completion, monthly and weekday patterns, and streaks.

It's mainly meant to be used through [Claude Code](https://claude.com/claude-code): `CLAUDE.md` explains to Claude how to use the tool, so you can just ask things like "how were my prayers during Ramadan?" It works fine as a plain CLI too.

> **Not affiliated with HabitKit.** The backup JSON is an internal format, not a supported API. The app's developer doesn't recommend reading it directly, and it can change without notice. The tool checks the format version and every field it uses, and stops with an error when something doesn't match, rather than returning numbers it can't vouch for.

## Setup
- **A habit for prayers in HabitKit** with a daily goal (normally 5), where each completion is one prayer. By default the tool looks for a habit named "Prayer". Use `--habit NAME` for another name.
- **iCloud backups turned on in HabitKit.** On a Mac signed in to the same iCloud account, they show up in `~/Library/Mobile Documents/iCloud~com~roehl~habitkit/Documents/`, and the tool picks the newest one automatically. Anywhere else, export a backup and pass `--file PATH`.
- **Python 3.9+.** It uses only the standard library, so there's nothing to install.

## Usage
```
python3 prayer.py check                       # which backup, how fresh, any warnings
python3 prayer.py summary --since 2026-05-01  # totals, % of goal, distribution
python3 prayer.py months                      # also: weekdays, streaks, daily
python3 prayer.py streaks --json              # runs of days with at least 1–5 prayers
python3 prayer.py checkin                     # weekly check-in: last 7 days, trend, pace vs best, streaks
python3 prayer.py trend                       # also: best
python3 prayer.py periods                     # stats per period you note in ~/.config/prayer-insights/periods.json
```
Days with no record count as 0 prayers. HabitKit can't tell "didn't pray" apart from "didn't log". It also stores only a count per day, not which prayers were prayed.

## Privacy
Backups contain all your habits, not just prayer. Everything runs locally. `.gitignore` excludes `habitkit_*.json`, and the tests use made-up data. Don't commit your own backups.

## Tests
```
python3 -m unittest discover -s tests
```

## License
MIT. See `LICENSE`.
