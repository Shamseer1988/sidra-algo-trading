# Watchlist refresh from the screen (plan, 24 December 2026)

Status: built on 24 December 2026 (`app/services/watchlist_refresh.py`), approved by Shamseer. Differences from the plan:
the evening run is on by default at his request, it retries at 8:45 PM and 8:33 AM, and shares short of volume history
are named on the screen and retried each evening rather than refused by the gap fade.

## Problem

- The "top 500 by traded value" button reads a file in the code, ranked to 16 December. Pressing it again adds nothing.
- On 24 December 55 of that day's top 500 were missing from it; for the next session it is 50. JBMA was one.
- About 8 names change a day (27 sessions measured, at most 12).
- A share added on the screen has no 1-minute history. Its volume baseline is empty on the first day, so the gap fade
  refuses it, and rests on one session on the second, so a "5x volume" reading means little.

## What would be built

1. **Refresh button** on Watchlist: "Refresh the top 500 from NSE". The API reads NSE's daily files for the last 20
   sessions (checked: the NAS can fetch them, about 200 KB each) and ranks by mean traded value: series EQ, close Rs 50
   or more, ISIN starting INE. Same rule as the backtest.
2. **A preview** before anything is saved: shares coming in, shares going out, the date ranked to. Save asks for a reason,
   as today.
3. **What never leaves by itself:** shares ticked Live and shares with an open position.
4. **New shares are paper only.** The Live list is never widened by a refresh.
5. **History is filled on save:** 15 sessions of 1-minute candles and the daily candles for the new shares only
   (`backfill_intraday_range`, already in the code). After 3:40 PM on trading days. A share without 10 sessions of
   baseline is shown as "not ready" and the gap fade refuses it.
6. **Later, optional:** the same job by itself each trading evening at 6:45 PM, with a Telegram line saying what changed.
   Off by default, switched on in Settings.

The ranking is stored in `application_settings`, so no migration. The file stays as the fallback. The Manual Desk and the
sector map read the same file: the Manual Desk keeps it for now, and a share with no sector group is shown as
"Own group", as today.

## Limits

- The list holds at most 600 shares. It has 506, so refreshes must also remove, not only add.
- The scanner uses about 0.6 GB of its 5 GB, so 500 to 600 shares are fine.

## Steps

1. Ranking service, preview and save, with tests.
2. Backfill for the new shares and the "not ready" mark.
3. The evening job, only if wanted.

Each step is one PR, deployed after 3:40 PM with its own go. It changes which shares the paper test scans, so the
100-trade count should start after step 2.
