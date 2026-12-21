# Running the RSX-1 swing study on the research VM

`apps/api/scripts/rsx_swing_study.py` backtests RSX-1 and its three comparison
variants on the NSE bhavcopies. Rules, periods and pass gates:
`docs/research/rsx-swing-prereg-2026-12-21.md`.

**Research only.** Standard library Python, imports nothing from the app, reads
only the bhavcopy folders and the NIFTY file, writes only the output files you
name. No database, no broker, no orders. It does not need a rebuild or restart
of the research worker.

Branch: `research/rsx1-backtest`. Nothing here is merged into `main`.

## What it needs

| Input | Where it is on VM 160 (192.168.150.60) |
| --- | --- |
| Bhavcopies 2008-01 .. 2025-06 | `/opt/sidra-lab/cm_data/day` (in the worker: `/app/cm_data_18y`) |
| Bhavcopies 2025-07 .. 2026-11 | `/opt/sidra-lab/cm_data/val` (not mounted in the worker) |
| NIFTY 50 daily | `/opt/sidra-lab/fo_data/NIFTY_day.json` (in the worker: `/app/research_events/NIFTY_day.json`) |
| Code | `pro_swing_study.py`, `trend_swing_study.py`, `rsx_swing_study.py` from `apps/api/scripts/` on this branch |

Check first, on the VM:

```sh
ls /opt/sidra-lab/cm_data/day | head -1; ls /opt/sidra-lab/cm_data/day | tail -1   # 2008-01-01 ... 2025-06-30
ls /opt/sidra-lab/cm_data/val | tail -1                                            # 2026-11-30
python3 -c "import json;r=json.load(open('/opt/sidra-lab/fo_data/NIFTY_day.json'));print(r[0][0],r[-1][0])"
python3 --version                                                                  # 3.10 or newer
```

If `NIFTY_day.json` ends before 2026-11-30, the seen-market run's regime and
NIFTY comparison stop at its last day. Say so in the results.

## Run it (on the VM host, recommended)

The VM host can run it directly: it is plain Python and the data folders are
local. Do not run it while another long study is running (memory).

```sh
# 1. get the three scripts from the branch (from a machine that has the repo)
git fetch origin research/rsx1-backtest
for f in pro_swing_study.py trend_swing_study.py rsx_swing_study.py; do
  git show origin/research/rsx1-backtest:apps/api/scripts/$f > /tmp/$f
done
scp /tmp/pro_swing_study.py /tmp/trend_swing_study.py /tmp/rsx_swing_study.py research:/home/sidra/sidra-study/rsx/

# 2. on the VM: one run per period, in this order, each once
ssh research
cd /home/sidra/sidra-study/rsx && mkdir -p out
CM="--cm-dir /opt/sidra-lab/cm_data/day --cm-dir /opt/sidra-lab/cm_data/val"
NIFTY="--nifty /opt/sidra-lab/fo_data/NIFTY_day.json"

nohup python3 -I rsx_swing_study.py $CM $NIFTY --period in_sample \
  --json out/rsx_in_sample.json --trades-csv out/rsx_trades.csv > out/rsx_in_sample.txt 2>&1 &
tail -f out/rsx_in_sample.txt
```

Then, only after the in-sample result has been read and written into the
pre-registration file:

```sh
nohup python3 -I rsx_swing_study.py $CM $NIFTY --period out_of_sample \
  --json out/rsx_oos.json --trades-csv out/rsx_trades.csv > out/rsx_oos.txt 2>&1 &
nohup python3 -I rsx_swing_study.py $CM $NIFTY --period seen_market \
  --json out/rsx_seen.json --trades-csv out/rsx_trades.csv > out/rsx_seen.txt 2>&1 &
```

Each run loads only sessions up to its period's end (the loader asserts it),
uses the years before its start as warm-up, and starts with a fresh ₹10 lakh.

## Alternative: inside the research worker container

Only `cm_data/day` is mounted in the worker, so this works for `in_sample` and
`out_of_sample`, not `seen_market`. It copies files into the running container;
it does not rebuild or restart it.

```sh
ssh research
docker cp /home/sidra/sidra-study/rsx/. sidra-research-research-worker-1:/tmp/rsx/
docker exec sidra-research-research-worker-1 sh -c \
  "cd /tmp/rsx && python -I rsx_swing_study.py --cm-dir /app/cm_data_18y \
   --nifty /app/research_events/NIFTY_day.json --period in_sample \
   --json /app/logs/rsx_in_sample.json > /app/logs/rsx_in_sample.txt 2>&1"
# results on the host in /opt/sidra/logs/
```

## Options

| Flag | Meaning |
| --- | --- |
| `--period` | `in_sample` (2010-2020), `out_of_sample` (2021 - Jun 2025), `seen_market` (Jul 2025 - Nov 2026) |
| `--cm-dir` | a bhavcopy folder; repeat it for several |
| `--variants` | default all four: `V0_T2B V1_RSX V2_RSX_NO_BRAKE V3_RSX_NO_OFF` |
| `--controls` | random-entry control portfolios for V1 (default 20) |
| `--json`, `--trades-csv` | output files (trades: one CSV per period and variant) |

## Reading the result

- Check **V0_T2B first.** It is T2B unchanged. Over 2010 - Jun 2025 it gave
  14.23% after tax and -35.7%; the in-sample period here is shorter (2010-2020),
  so its figures differ, but its rules and engine are the earlier study's. If it
  errors or looks wrong, stop.
- Then V1 against V2 (what the brake buys and costs) and V3 (what the OFF exit
  buys and costs).
- Every figure is after costs; "after-tax CAGR" also pays tax. `MAR` is after-tax
  CAGR ÷ max drawdown. The gates print as `[x]`/`[ ]` and a final PASS/FAIL.
- Append the printed report unchanged under "Results" in
  `rsx-swing-prereg-2026-12-21.md`. Do not change a rule and re-run: a changed
  rule is a new variant.

## Tests

```sh
cd apps/api && python -m pytest -q --noconftest tests/test_rsx_swing_study_script.py
```

`--noconftest` is only needed where the app's dependencies are not installed;
in the app's own environment `scripts/run-tests.sh` runs them with everything
else. The tests build a synthetic market (40 shares, 2008 - mid 2011, a crash at
the end) and check the loader, the regime states, the stop cap, the brake steps
and an end-to-end run of all four variants.
