# prayer-insights

Tools Claude uses to answer the user's questions about their prayer routine, based on daily counts logged in the HabitKit iOS app. The user talks to Claude about their prayers, not about this repo: answer in terms of prayers and dates, and mention the tooling only when it matters, for example when the data can't be trusted.

## Data source and its caveats
- With iCloud backups turned on, HabitKit writes them to `~/Library/Mobile Documents/iCloud~com~roehl~habitkit/Documents/habitkit_backup_<id>_<epoch-ms>.json` on a Mac signed in to the same iCloud account. Several backups are kept; the newest has the largest epoch-ms. On other machines, pass `--file`.
- Reading these files is **not a supported interface**. The format is internal to HabitKit and can change at any time. `prayer.py` validates `formatVersion` (known: 2) and the fields it uses, and exits with `error:` instead of guessing. If that happens, inspect the new structure in pieces (a backup holds every habit the user tracks, so don't read the whole file into context), update `prayer.py` and the tests, and tell the user the format changed.
- **Read only.** Never write to, move or delete anything in the backup folder.
- **Never commit backup files or real data**, and never put the user's numbers in code, tests or docs. This repo is public. Tests use made-up data only.

## Data model (formatVersion 2)
- `habits[]`: the user's habits. The tool uses the one named by `--habit` (default "Prayer", case-insensitive).
- `completions[]`: one record per local day. `amountOfCompletions` is the day's total (for example, prayers prayed), not an increment. `date` is UTC: add `timezoneOffsetInMinutes` to get the local day. Days filled in later sit at local midnight. Days logged on the day itself carry the real time and may also have `capturedAt`.
- `intervals[]`: goal periods with UTC bounds. `requiredNumberOfCompletionsPerDay` is the daily goal (normally 5).
- The data gives only a count per day. It says **nothing about which prayers** (Fajr, Dhuhr, etc.) were prayed or when. Don't claim otherwise.
- A day with no record is counted as 0 (`logged: false` in `daily`). Say so when it affects an answer, because "didn't pray" and "didn't log" can't be told apart.

## How to use
Run `python3 -I prayer.py check` first. It reports which backup was read, how old it is, the last logged day, and warnings (today still in progress, stale backup, format oddities).

```
python3 -I prayer.py summary  [--since YYYY-MM-DD] [--until YYYY-MM-DD]
python3 -I prayer.py months | weekdays | streaks | daily
python3 -I prayer.py <cmd> --json          # machine-readable
python3 -I prayer.py <cmd> --file PATH     # a specific backup
python3 -I prayer.py <cmd> --habit NAME    # if the habit isn't called "Prayer"
```
Any period comparison (Ramadan, a given week, before and after a change) is `--since/--until` on these commands. For one-off questions the commands don't cover, use `daily --json` as the base instead of re-parsing the backup. If a kind of question keeps coming up, add a command and a test.

Tests: `python3 -I -m unittest discover -s tests`
