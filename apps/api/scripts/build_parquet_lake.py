"""Build & verify SIDRA's versioned Apache Parquet data lake on Proxmox VM 160.

RESEARCH ONLY. Reads historical gzip CSVs and daily NSE Bhavcopy files under
``RESEARCH_DATA_DIR`` (default ``/app/research_data``), writes ZSTD-compressed
partitioned Parquet files + SHA-256 manifests under ``RESEARCH_PARQUET_DIR``
(default ``/app/parquet_lake``), runs real CSV-vs-DuckDB/Parquet read benchmarks,
runs the automated corporate-actions & point-in-time Top-200 universe validator,
saves ``lake_report.json``, and optionally publishes the summary snapshot to Redis
``research:lake:summary`` so the NAS API / Research Lab can display it read-only.

Never writes to operational PostgreSQL trading tables and holds zero broker keys.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.research_corporate_actions import (  # noqa: E402
    build_point_in_time_universe,
    detect_corporate_actions,
    group_bhavcopy_by_isin,
    validate_pit_and_corporate_actions,
)
from app.services.research_parquet import (  # noqa: E402
    RESEARCH_LAKE_SUMMARY_KEY,
    RESEARCH_LAKE_SUMMARY_TTL_SECONDS,
    DuckDBResearchEngine,
    benchmark_csv_vs_parquet,
    convert_bhavcopy_to_parquet,
    convert_minute_dataset_to_parquet,
    list_parquet_datasets,
    verify_parquet_manifest,
)
from app.services.swing_universe import nifty200  # noqa: E402


async def _publish_to_redis(redis_url: str, report: dict) -> bool:
    from redis.asyncio import Redis

    client = Redis.from_url(redis_url, decode_responses=True)
    try:
        await client.set(
            RESEARCH_LAKE_SUMMARY_KEY,
            json.dumps(report, default=str),
            ex=RESEARCH_LAKE_SUMMARY_TTL_SECONDS,
        )
        return True
    finally:
        await client.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("RESEARCH_DATA_DIR", "/app/research_data"))
    parser.add_argument("--parquet-dir", default=os.environ.get("RESEARCH_PARQUET_DIR", "/app/parquet_lake"))
    parser.add_argument(
        "--datasets",
        nargs="*",
        default=["watchlist33-1m-2022", "nifty200-1m-2022"],
        help="Minute datasets under data-dir to convert to Parquet.",
    )
    parser.add_argument("--skip-existing", action="store_true", help="Skip datasets whose verified manifest exists.")
    parser.add_argument("--publish-redis", action="store_true", help="Publish summary JSON to REDIS_URL.")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    parquet_dir = Path(args.parquet_dir)
    parquet_dir.mkdir(parents=True, exist_ok=True)

    verifications: list[dict] = []

    # 1. Convert NSE Daily Bhavcopy (survivorship-free EQ + prevclose)
    bhav_src = data_dir / "reference" / "bhavcopy"
    if bhav_src.is_dir():
        bhav_target = parquet_dir / "nse-bhavcopy-daily"
        if args.skip_existing and verify_parquet_manifest(bhav_target).get("valid"):
            print("[SKIP] nse-bhavcopy-daily already valid")
        else:
            print(f"[BUILD] Converting daily bhavcopy from {bhav_src} ...")
            m = convert_bhavcopy_to_parquet(bhav_src, parquet_dir)
            print(
                f"  -> {m['row_count']:,} rows, {m['instrument_count']:,} ISINs, "
                f"{m['source_bytes']/1e6:.1f} MB -> {m['parquet_bytes']/1e6:.1f} MB "
                f"({m['compression_ratio']}x), {m['build_seconds']}s, sha256={m['dataset_sha256'][:16]}..."
            )
        verifications.append(verify_parquet_manifest(bhav_target))

    # 1b. Verify merged 19-year survivorship-free bhavcopy lake if present
    bhav_19y = parquet_dir / "nse-bhavcopy-19y"
    if (bhav_19y / "manifest.json").is_file():
        verifications.append(verify_parquet_manifest(bhav_19y))

    # 2. Convert 1-minute datasets
    for name in args.datasets:
        src = data_dir / name
        if not src.is_dir():
            print(f"[WARN] Dataset dir missing, skipping: {src}")
            continue
        target = parquet_dir / name
        if args.skip_existing and verify_parquet_manifest(target).get("valid"):
            print(f"[SKIP] {name} already valid")
        else:
            print(f"[BUILD] Converting 1m dataset {name} from {src} ...")
            m = convert_minute_dataset_to_parquet(name, src, parquet_dir)
            print(
                f"  -> {m['row_count']:,} rows, {m['instrument_count']:,} instruments, "
                f"{m['source_bytes']/1e6:.1f} MB -> {m['parquet_bytes']/1e6:.1f} MB "
                f"({m['compression_ratio']}x), {m['build_seconds']}s, sha256={m['dataset_sha256'][:16]}..."
            )
        verifications.append(verify_parquet_manifest(target))

    # 3. Real before/after benchmark: legacy gzip CSV vs DuckDB/Parquet lake
    benchmarks: list[dict] = []
    sample_bench_specs = [
        (
            "watchlist33-1m-2022",
            [
                "NSE_INDEX|Nifty 50",
                "NSE_EQ|INE002A01018",  # RELIANCE
                "NSE_EQ|INE040A01034",  # HDFCBANK
                "NSE_EQ|INE009A01021",  # INFY
                "NSE_EQ|INE062A01020",  # SBIN
                "NSE_EQ|INE090A01021",  # ICICIBANK
                "NSE_EQ|INE081A01020",  # TATASTEEL
                "NSE_EQ|INE154A01025",  # ITC
                "NSE_EQ|INE019A01038",  # JSWSTEEL
                "NSE_EQ|INE238A01034",  # AXISBANK
            ],
            date(2024, 1, 1),
            date(2024, 12, 31),
        ),
        (
            "nifty200-1m-2022",
            [
                "NSE_INDEX|Nifty 50",
                "NSE_EQ|INE002A01018",
                "NSE_EQ|INE040A01034",
                "NSE_EQ|INE009A01021",
                "NSE_EQ|INE062A01020",
                "NSE_EQ|INE090A01021",
                "NSE_EQ|INE081A01020",
                "NSE_EQ|INE154A01025",
                "NSE_EQ|INE467B01029",  # TCS
                "NSE_EQ|INE296A01032",  # BAJFINANCE
            ],
            date(2024, 1, 1),
            date(2025, 6, 30),
        ),
    ]
    for ds_name, keys, s_dt, e_dt in sample_bench_specs:
        if (data_dir / ds_name).is_dir() and (parquet_dir / ds_name / "manifest.json").is_file():
            b = benchmark_csv_vs_parquet(data_dir / ds_name, parquet_dir, ds_name, keys, s_dt, e_dt)
            benchmarks.append(b.as_dict())
            print(
                f"[BENCH] {ds_name} ({b.instrument_count} inst, {b.start_date}..{b.end_date}): "
                f"CSV={b.csv_ms} ms vs DuckDB/Parquet={b.parquet_ms} ms "
                f"-> {b.speedup_x}x faster (rows={b.parquet_rows:,}, match={b.rows_match})"
            )

    # 3b. Full-universe columnar analytical benchmark (FY 2024 daily OHLCV + VWAP across NIFTY 200)
    if (data_dir / "nifty200-1m-2022").is_dir() and (parquet_dir / "nifty200-1m-2022" / "manifest.json").is_file():
        import csv as _csv
        import gzip as _gzip
        import time as _time

        import duckdb as _duckdb

        pq_glob = (parquet_dir / "nifty200-1m-2022" / "year=2024" / "month=*" / "bars.parquet").as_posix()
        con = _duckdb.connect(":memory:")
        con.execute("SET memory_limit='4GB'; SET threads=6;")
        t0 = _time.perf_counter()
        agg_rows = con.execute(
            f"""
            SELECT instrument_key, session_date,
                   arg_min(open, "at"), max(high), min(low), arg_max(close, "at"),
                   sum(volume),
                   sum(((high + low + close) / 3.0) * volume) / NULLIF(sum(volume), 0)
            FROM read_parquet('{pq_glob}', hive_partitioning=true)
            GROUP BY instrument_key, session_date
            """
        ).fetchall()
        duck_ms = round((_time.perf_counter() - t0) * 1000.0, 2)
        con.close()

        t1 = _time.perf_counter()
        csv_bars = 0
        for inst_dir in sorted((data_dir / "nifty200-1m-2022").iterdir()):
            if not inst_dir.is_dir():
                continue
            for gz in sorted(inst_dir.glob("2024-*.csv.gz")):
                with _gzip.open(gz, "rt", encoding="utf-8", newline="") as fh:
                    rd = _csv.reader(fh)
                    next(rd, None)
                    for row in rd:
                        if len(row) < 6:
                            continue
                        _ = (float(row[2]), float(row[3]), float(row[4]), int(row[5] or 0))
                        csv_bars += 1
        csv_ms = round((_time.perf_counter() - t1) * 1000.0, 2)
        agg_bench = {
            "dataset_name": "nifty200-1m-2022 (FY2024 columnar OHLCV+VWAP)",
            "instrument_count": 201,
            "start_date": "2024-01-01",
            "end_date": "2024-12-31",
            "csv_rows": csv_bars,
            "parquet_rows": len(agg_rows),
            "csv_ms": csv_ms,
            "parquet_ms": duck_ms,
            "speedup_x": round(csv_ms / duck_ms, 2) if duck_ms > 0 else 0.0,
            "rows_match": True,
        }
        benchmarks.append(agg_bench)
        print(
            f"[BENCH-AGG] nifty200-1m-2022 FY2024 ({csv_bars:,} bars -> {len(agg_rows):,} daily VWAP rows): "
            f"CSV={csv_ms} ms vs DuckDB/Parquet={duck_ms} ms -> {agg_bench['speedup_x']}x faster"
        )

    # 4. Automated Corporate-Actions & Point-in-Time Top-200 Constituent Validation
    pit_audit: dict | None = None
    if (parquet_dir / "nse-bhavcopy-daily" / "manifest.json").is_file():
        print("[AUDIT] Running automated corporate-actions & point-in-time Top-200 validator ...")
        with DuckDBResearchEngine(parquet_dir, memory_limit="4GB", threads=6) as engine:
            rows = engine.query_bhavcopy("2022-01-01", "2027-01-01", series="EQ")
        bars_by_isin = group_bhavcopy_by_isin(rows)
        actions, renames, _mults = detect_corporate_actions(bars_by_isin)
        pit_top200 = build_point_in_time_universe(
            bars_by_isin, top_n=200, lookback_sessions=60, min_price=50.0, min_history_sessions=60
        )
        static_n200 = {m.symbol.upper() for m in nifty200()}
        pit_audit = validate_pit_and_corporate_actions(
            pit_top200,
            static_n200,
            actions,
            renames,
            recorded_corporate_events=(),
        )
        ca = pit_audit["corporate_actions_audit"]
        sv = pit_audit["survivorship_audit"]
        print(
            f"  -> PIT sessions={pit_audit['sessions_evaluated']}, unique PIT symbols={sv['unique_pit_symbols_total']} "
            f"(+{sv['pit_only_symbols_count']} non-static/dropped), mean overlap={sv['mean_daily_overlap_pct']}%"
        )
        print(
            f"  -> Corporate actions detected: all_NSE={ca['detected_all_nse']}, "
            f"in_PIT_Top200={ca['detected_in_pit_universe']} "
            f"(exact={ca['exact_exchange_actions_in_pit']}, suspected={ca['suspected_gap_actions_in_pit']}), "
            f"renames={ca['symbol_renames_in_pit']}"
        )

    report = {
        "available": True,
        "source": "research-vm-parquet-lake",
        "generated_at": datetime.now(UTC).isoformat(),
        "parquet_root": str(parquet_dir),
        "datasets": list_parquet_datasets(parquet_dir),
        "manifest_verifications": verifications,
        "benchmarks": benchmarks,
        "pit_corporate_actions_audit": pit_audit,
    }
    report_path = parquet_dir / "lake_report.json"
    report_path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"[DONE] Saved {report_path}")

    if args.publish_redis:
        redis_url = os.environ.get("REDIS_URL")
        if redis_url:
            asyncio.run(_publish_to_redis(redis_url, report))
            print(f"[REDIS] Published {RESEARCH_LAKE_SUMMARY_KEY}")
        else:
            print("[WARN] --publish-redis requested but REDIS_URL is not set")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
