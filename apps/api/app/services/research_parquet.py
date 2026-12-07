"""Versioned Apache Parquet data lake & DuckDB analytical engine (Research VM only).

STRICT ISOLATION:
- Reads historical gzip CSV datasets and NSE daily bhavcopy files from the research
  data root and materialises deterministic, ZSTD-compressed, partitioned Apache Parquet
  files with SHA-256 manifests under ``RESEARCH_PARQUET_DIR`` (default ``/app/parquet_lake``).
- ``DuckDBResearchEngine`` executes strictly read-only analytical queries over Parquet
  files with bounded memory and thread caps. It NEVER connects to operational
  PostgreSQL and NEVER stores live order-management data.
- Manifest listing & SHA-256 verification use only the Python standard library so the
  slim NAS API container can inspect lake metadata without installing ``pyarrow`` or
  ``duckdb``.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

DEFAULT_PARQUET_ROOT = "/app/parquet_lake"
RESEARCH_LAKE_SUMMARY_KEY = "research:lake:summary"
RESEARCH_LAKE_SUMMARY_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
MANIFEST_SCHEMA_VERSION = 1


def parquet_root() -> Path:
    return Path(os.environ.get("RESEARCH_PARQUET_DIR", DEFAULT_PARQUET_ROOT))


def _require_pyarrow():
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise RuntimeError(
            "pyarrow is required for Parquet conversion. Install the research extra: pip install -e '.[research]'"
        ) from exc
    return pa, pq


def _require_duckdb():
    try:
        import duckdb
    except ImportError as exc:
        raise RuntimeError(
            "duckdb is required for analytical lake queries. Install the research extra: pip install -e '.[research]'"
        ) from exc
    return duckdb


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _instrument_key_from_dir(dir_name: str) -> str:
    """Recover canonical Upstox instrument_key from research_data safe directory name."""
    if dir_name.startswith("NSE_EQ_"):
        return "NSE_EQ|" + dir_name[len("NSE_EQ_") :]
    if dir_name == "NSE_INDEX_Nifty_50":
        return "NSE_INDEX|Nifty 50"
    if dir_name.startswith("NSE_INDEX_"):
        return "NSE_INDEX|" + dir_name[len("NSE_INDEX_") :].replace("_", " ")
    if "_" in dir_name:
        prefix, rest = dir_name.split("_", 1)
        return f"{prefix}|{rest}"
    return dir_name


def _write_manifest(dataset_dir: Path, manifest: dict[str, Any]) -> Path:
    manifest_path = dataset_dir / "manifest.json"
    tmp_path = dataset_dir / "manifest.json.part"
    tmp_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, manifest_path)
    return manifest_path


def compute_dataset_sha256(parquet_files: list[dict[str, Any]]) -> str:
    lines = sorted(f"{item['relative_path']}|{item['rows']}|{item['sha256']}" for item in parquet_files)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def convert_minute_dataset_to_parquet(
    dataset_name: str,
    source_dir: Path,
    target_root: Path,
    *,
    compression: str = "zstd",
    compression_level: int = 3,
    limit_months: set[str] | None = None,
) -> dict[str, Any]:
    """Convert a SIDRA gzip CSV minute dataset into year/month partitioned Parquet files.

    Source layout: ``<source_dir>/<safe_instrument_dir>/<YYYY-MM>.csv.gz`` with columns
    ``at,open,high,low,close,volume``.
    Target layout: ``<target_root>/<dataset_name>/year=YYYY/month=MM/bars.parquet``
    plus a deterministic ``manifest.json`` with per-file and dataset SHA-256 digests.
    """
    pa, pq = _require_pyarrow()
    started = time.perf_counter()
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Source dataset directory not found: {source_dir}")

    # Group files by YYYY-MM so peak RAM stays bounded to one month at a time.
    files_by_month: dict[str, list[tuple[str, Path]]] = defaultdict(list)
    source_bytes = 0
    source_file_count = 0
    for inst_dir in sorted(source_dir.iterdir()):
        if not inst_dir.is_dir():
            continue
        instrument_key = _instrument_key_from_dir(inst_dir.name)
        for csv_gz in sorted(inst_dir.glob("*.csv.gz")):
            month_tag = csv_gz.name[:7]  # YYYY-MM
            if limit_months is not None and month_tag not in limit_months:
                continue
            files_by_month[month_tag].append((instrument_key, csv_gz))
            source_bytes += csv_gz.stat().st_size
            source_file_count += 1

    dataset_dir = Path(target_root) / dataset_name
    dataset_dir.mkdir(parents=True, exist_ok=True)

    schema = pa.schema(
        [
            ("instrument_key", pa.dictionary(pa.int32(), pa.string())),
            ("at", pa.string()),
            ("session_date", pa.string()),
            ("open", pa.float64()),
            ("high", pa.float64()),
            ("low", pa.float64()),
            ("close", pa.float64()),
            ("volume", pa.int64()),
        ]
    )

    parquet_files: list[dict[str, Any]] = []
    instruments_seen: set[str] = set()
    total_rows = 0
    parquet_bytes = 0
    min_session: str | None = None
    max_session: str | None = None

    for month_tag in sorted(files_by_month):
        year_str, month_str = month_tag.split("-", 1)
        inst_col: list[str] = []
        at_col: list[str] = []
        day_col: list[str] = []
        open_col: list[float] = []
        high_col: list[float] = []
        low_col: list[float] = []
        close_col: list[float] = []
        vol_col: list[int] = []

        for instrument_key, csv_gz in sorted(files_by_month[month_tag], key=lambda item: item[0]):
            seen_ts: set[str] = set()
            with gzip.open(csv_gz, "rt", encoding="utf-8", newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, None)
                if not header:
                    continue
                for row in reader:
                    if len(row) < 6:
                        continue
                    ts = row[0]
                    if ts in seen_ts:
                        continue
                    seen_ts.add(ts)
                    day = ts[:10]
                    inst_col.append(instrument_key)
                    at_col.append(ts)
                    day_col.append(day)
                    open_col.append(float(row[1]))
                    high_col.append(float(row[2]))
                    low_col.append(float(row[3]))
                    close_col.append(float(row[4]))
                    vol_col.append(int(row[5] or 0))
            if seen_ts:
                instruments_seen.add(instrument_key)

        if not inst_col:
            continue

        month_min = min(day_col)
        month_max = max(day_col)
        min_session = month_min if min_session is None else min(min_session, month_min)
        max_session = month_max if max_session is None else max(max_session, month_max)

        rel_path = f"year={year_str}/month={month_str}/bars.parquet"
        out_path = dataset_dir / rel_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(".parquet.part")

        table = pa.table(
            {
                "instrument_key": pa.array(inst_col, type=pa.string()).dictionary_encode(),
                "at": pa.array(at_col, type=pa.string()),
                "session_date": pa.array(day_col, type=pa.string()),
                "open": pa.array(open_col, type=pa.float64()),
                "high": pa.array(high_col, type=pa.float64()),
                "low": pa.array(low_col, type=pa.float64()),
                "close": pa.array(close_col, type=pa.float64()),
                "volume": pa.array(vol_col, type=pa.int64()),
            },
            schema=schema,
        )
        pq.write_table(
            table,
            tmp_path,
            compression=compression,
            compression_level=compression_level if compression == "zstd" else None,
            use_dictionary=True,
            write_statistics=True,
        )
        os.replace(tmp_path, out_path)
        size = out_path.stat().st_size
        digest = _sha256_file(out_path)
        rows = len(inst_col)
        total_rows += rows
        parquet_bytes += size
        parquet_files.append(
            {
                "relative_path": rel_path,
                "partition": month_tag,
                "rows": rows,
                "bytes": size,
                "sha256": digest,
            }
        )

    elapsed_s = round(time.perf_counter() - started, 3)
    manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "dataset_name": dataset_name,
        "kind": "minute_bars",
        "timeframe": "1minute",
        "price_adjustment": "ADJUSTED_BY_PROVIDER",
        "compression": compression,
        "created_at": datetime.now(UTC).isoformat(),
        "source_dir": str(source_dir),
        "source_file_count": source_file_count,
        "source_bytes": source_bytes,
        "parquet_file_count": len(parquet_files),
        "parquet_bytes": parquet_bytes,
        "compression_ratio": round(source_bytes / parquet_bytes, 3) if parquet_bytes > 0 else None,
        "instrument_count": len(instruments_seen),
        "row_count": total_rows,
        "min_date": min_session,
        "max_date": max_session,
        "build_seconds": elapsed_s,
        "dataset_sha256": compute_dataset_sha256(parquet_files),
        "parquet_files": parquet_files,
    }
    _write_manifest(dataset_dir, manifest)
    return manifest


def convert_bhavcopy_to_parquet(
    bhavcopy_dir: Path,
    target_root: Path,
    *,
    dataset_name: str = "nse-bhavcopy-daily",
    compression: str = "zstd",
    compression_level: int = 3,
) -> dict[str, Any]:
    """Convert daily NSE Bhavcopy ``YYYY-MM-DD.csv.gz`` files into yearly Parquet partitions."""
    pa, pq = _require_pyarrow()
    started = time.perf_counter()
    bhavcopy_dir = Path(bhavcopy_dir)
    if not bhavcopy_dir.is_dir():
        raise FileNotFoundError(f"Bhavcopy directory not found: {bhavcopy_dir}")

    files_by_year: dict[str, list[Path]] = defaultdict(list)
    source_bytes = 0
    source_file_count = 0
    for path in sorted(bhavcopy_dir.glob("*.csv.gz")):
        year_str = path.name[:4]
        files_by_year[year_str].append(path)
        source_bytes += path.stat().st_size
        source_file_count += 1

    dataset_dir = Path(target_root) / dataset_name
    dataset_dir.mkdir(parents=True, exist_ok=True)

    schema = pa.schema(
        [
            ("session_date", pa.string()),
            ("symbol", pa.string()),
            ("series", pa.string()),
            ("isin", pa.string()),
            ("open", pa.float64()),
            ("high", pa.float64()),
            ("low", pa.float64()),
            ("close", pa.float64()),
            ("prevclose", pa.float64()),
            ("traded_value", pa.float64()),
        ]
    )

    parquet_files: list[dict[str, Any]] = []
    symbols_seen: set[str] = set()
    isins_seen: set[str] = set()
    total_rows = 0
    parquet_bytes = 0
    min_session: str | None = None
    max_session: str | None = None

    for year_str in sorted(files_by_year):
        dates_col: list[str] = []
        sym_col: list[str] = []
        ser_col: list[str] = []
        isin_col: list[str] = []
        open_col: list[float] = []
        high_col: list[float] = []
        low_col: list[float] = []
        close_col: list[float] = []
        prev_col: list[float] = []
        val_col: list[float] = []

        for path in sorted(files_by_year[year_str]):
            day = path.name[:10]
            with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
                reader = csv.reader(fh)
                next(reader, None)
                for row in reader:
                    if len(row) < 9:
                        continue
                    try:
                        o = float(row[3])
                        h = float(row[4])
                        lo = float(row[5])
                        c = float(row[6])
                        pv = float(row[7]) if row[7] else 0.0
                        val = float(row[8]) if row[8] else 0.0
                    except ValueError:
                        continue
                    if o <= 0 or h <= 0 or lo <= 0 or c <= 0:
                        continue
                    sym = row[0].strip()
                    ser = row[1].strip()
                    isin = row[2].strip()
                    dates_col.append(day)
                    sym_col.append(sym)
                    ser_col.append(ser)
                    isin_col.append(isin)
                    open_col.append(o)
                    high_col.append(h)
                    low_col.append(lo)
                    close_col.append(c)
                    prev_col.append(pv)
                    val_col.append(val)
                    symbols_seen.add(sym)
                    if isin:
                        isins_seen.add(isin)

        if not dates_col:
            continue

        year_min = min(dates_col)
        year_max = max(dates_col)
        min_session = year_min if min_session is None else min(min_session, year_min)
        max_session = year_max if max_session is None else max(max_session, year_max)

        rel_path = f"year={year_str}/bhavcopy.parquet"
        out_path = dataset_dir / rel_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(".parquet.part")

        table = pa.table(
            {
                "session_date": pa.array(dates_col, type=pa.string()),
                "symbol": pa.array(sym_col, type=pa.string()),
                "series": pa.array(ser_col, type=pa.string()),
                "isin": pa.array(isin_col, type=pa.string()),
                "open": pa.array(open_col, type=pa.float64()),
                "high": pa.array(high_col, type=pa.float64()),
                "low": pa.array(low_col, type=pa.float64()),
                "close": pa.array(close_col, type=pa.float64()),
                "prevclose": pa.array(prev_col, type=pa.float64()),
                "traded_value": pa.array(val_col, type=pa.float64()),
            },
            schema=schema,
        )
        pq.write_table(
            table,
            tmp_path,
            compression=compression,
            compression_level=compression_level if compression == "zstd" else None,
            use_dictionary=True,
            write_statistics=True,
        )
        os.replace(tmp_path, out_path)
        size = out_path.stat().st_size
        digest = _sha256_file(out_path)
        rows = len(dates_col)
        total_rows += rows
        parquet_bytes += size
        parquet_files.append(
            {
                "relative_path": rel_path,
                "partition": year_str,
                "rows": rows,
                "bytes": size,
                "sha256": digest,
            }
        )

    elapsed_s = round(time.perf_counter() - started, 3)
    manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "dataset_name": dataset_name,
        "kind": "daily_bhavcopy",
        "timeframe": "day",
        "price_adjustment": "RAW_WITH_NSE_PREVCLOSE",
        "compression": compression,
        "created_at": datetime.now(UTC).isoformat(),
        "source_dir": str(bhavcopy_dir),
        "source_file_count": source_file_count,
        "source_bytes": source_bytes,
        "parquet_file_count": len(parquet_files),
        "parquet_bytes": parquet_bytes,
        "compression_ratio": round(source_bytes / parquet_bytes, 3) if parquet_bytes > 0 else None,
        "instrument_count": len(isins_seen) or len(symbols_seen),
        "symbol_count": len(symbols_seen),
        "row_count": total_rows,
        "min_date": min_session,
        "max_date": max_session,
        "build_seconds": elapsed_s,
        "dataset_sha256": compute_dataset_sha256(parquet_files),
        "parquet_files": parquet_files,
    }
    _write_manifest(dataset_dir, manifest)
    return manifest


def verify_parquet_manifest(dataset_dir: Path) -> dict[str, Any]:
    """Verify every Parquet file's SHA-256 and the overall dataset digest (stdlib only)."""
    dataset_dir = Path(dataset_dir)
    manifest_path = dataset_dir / "manifest.json"
    if not manifest_path.is_file():
        return {"valid": False, "error": f"Manifest missing: {manifest_path}", "checked_files": 0}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("parquet_files", [])
    mismatches: list[str] = []
    for entry in files:
        fpath = dataset_dir / entry["relative_path"]
        if not fpath.is_file():
            mismatches.append(f"missing:{entry['relative_path']}")
            continue
        actual = _sha256_file(fpath)
        if actual != entry["sha256"]:
            mismatches.append(f"sha_mismatch:{entry['relative_path']}")
    expected_digest = compute_dataset_sha256(files)
    if expected_digest != manifest.get("dataset_sha256"):
        mismatches.append("dataset_sha256_mismatch")
    return {
        "valid": not mismatches,
        "dataset_name": manifest.get("dataset_name"),
        "dataset_sha256": manifest.get("dataset_sha256"),
        "checked_files": len(files),
        "mismatches": mismatches,
    }


def list_parquet_datasets(target_root: Path | None = None) -> list[dict[str, Any]]:
    """List versioned Parquet dataset summaries without requiring pyarrow/duckdb."""
    root = Path(target_root) if target_root is not None else parquet_root()
    if not root.is_dir():
        return []
    summaries: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        manifest_path = child / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        summaries.append(
            {
                "dataset_name": manifest.get("dataset_name", child.name),
                "kind": manifest.get("kind"),
                "timeframe": manifest.get("timeframe"),
                "price_adjustment": manifest.get("price_adjustment"),
                "compression": manifest.get("compression"),
                "instrument_count": manifest.get("instrument_count"),
                "row_count": manifest.get("row_count"),
                "min_date": manifest.get("min_date"),
                "max_date": manifest.get("max_date"),
                "source_bytes": manifest.get("source_bytes"),
                "parquet_bytes": manifest.get("parquet_bytes"),
                "compression_ratio": manifest.get("compression_ratio"),
                "parquet_file_count": manifest.get("parquet_file_count"),
                "build_seconds": manifest.get("build_seconds"),
                "dataset_sha256": manifest.get("dataset_sha256"),
                "created_at": manifest.get("created_at"),
            }
        )
    return summaries


@dataclass(frozen=True)
class LakeBenchmarkResult:
    dataset_name: str
    instrument_count: int
    start_date: str
    end_date: str
    csv_rows: int
    parquet_rows: int
    csv_ms: float
    parquet_ms: float
    speedup_x: float
    rows_match: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "dataset_name": self.dataset_name,
            "instrument_count": self.instrument_count,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "csv_rows": self.csv_rows,
            "parquet_rows": self.parquet_rows,
            "csv_ms": self.csv_ms,
            "parquet_ms": self.parquet_ms,
            "speedup_x": self.speedup_x,
            "rows_match": self.rows_match,
        }


class DuckDBResearchEngine:
    """Read-only in-memory DuckDB analytical engine over SIDRA's versioned Parquet lake.

    Never connects to operational PostgreSQL or mutates trading state.
    """

    def __init__(
        self,
        root: Path | None = None,
        *,
        memory_limit: str = "4GB",
        threads: int = 4,
    ) -> None:
        duckdb = _require_duckdb()
        self.root = Path(root) if root is not None else parquet_root()
        self._conn = duckdb.connect(":memory:")
        self._conn.execute(f"SET memory_limit='{memory_limit}'")
        self._conn.execute(f"SET threads={max(1, int(threads))}")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> DuckDBResearchEngine:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _glob(self, dataset_name: str, pattern: str) -> str:
        path = (self.root / dataset_name / pattern).as_posix()
        return path

    def query_bars(
        self,
        dataset_name: str,
        instrument_keys: list[str],
        start_date: date | str,
        end_date: date | str,
    ) -> list[tuple[Any, ...]]:
        """Return ``(instrument_key, at, session_date, open, high, low, close, volume)`` sorted by time."""
        if not instrument_keys:
            return []
        glob = self._glob(dataset_name, "year=*/month=*/bars.parquet")
        start_s = start_date.isoformat() if isinstance(start_date, date) else str(start_date)
        end_s = end_date.isoformat() if isinstance(end_date, date) else str(end_date)
        placeholders = ", ".join(["?"] * len(instrument_keys))
        sql = f"""
            SELECT instrument_key, "at", session_date, open, high, low, close, volume
            FROM read_parquet('{glob}', hive_partitioning=true)
            WHERE instrument_key IN ({placeholders})
              AND session_date >= ?
              AND session_date <= ?
            ORDER BY instrument_key, "at"
        """
        return self._conn.execute(sql, [*instrument_keys, start_s, end_s]).fetchall()

    def query_daily_from_minute(
        self,
        dataset_name: str,
        instrument_key: str,
        start_date: date | str,
        end_date: date | str,
    ) -> list[tuple[str, float, float, float, float, int]]:
        """Aggregate 1-minute Parquet bars into exact daily OHLCV tuples ``(session_date, o, h, l, c, v)``."""
        glob = self._glob(dataset_name, "year=*/month=*/bars.parquet")
        start_s = start_date.isoformat() if isinstance(start_date, date) else str(start_date)
        end_s = end_date.isoformat() if isinstance(end_date, date) else str(end_date)
        sql = f"""
            SELECT
                session_date,
                arg_min(open, "at") AS day_open,
                max(high) AS day_high,
                min(low) AS day_low,
                arg_max(close, "at") AS day_close,
                CAST(sum(volume) AS BIGINT) AS day_volume
            FROM read_parquet('{glob}', hive_partitioning=true)
            WHERE instrument_key = ?
              AND session_date >= ?
              AND session_date <= ?
            GROUP BY session_date
            ORDER BY session_date
        """
        return self._conn.execute(sql, [instrument_key, start_s, end_s]).fetchall()

    def query_bhavcopy(
        self,
        start_date: date | str,
        end_date: date | str,
        *,
        series: str = "EQ",
        dataset_name: str = "nse-bhavcopy-daily",
    ) -> list[tuple[str, str, str, float, float, float, float, float, float]]:
        """Return ``(session_date, symbol, isin, open, high, low, close, prevclose, traded_value)``."""
        glob = self._glob(dataset_name, "year=*/bhavcopy.parquet")
        start_s = start_date.isoformat() if isinstance(start_date, date) else str(start_date)
        end_s = end_date.isoformat() if isinstance(end_date, date) else str(end_date)
        sql = f"""
            SELECT session_date, symbol, isin, open, high, low, close, prevclose, traded_value
            FROM read_parquet('{glob}', hive_partitioning=true)
            WHERE series = ?
              AND session_date >= ?
              AND session_date <= ?
            ORDER BY session_date, isin
        """
        return self._conn.execute(sql, [series, start_s, end_s]).fetchall()

    def query_pit_top_universe(
        self,
        as_of_date: date | str,
        *,
        top_n: int = 200,
        lookback_sessions: int = 60,
        min_price: float = 50.0,
        min_sessions: int = 40,
        dataset_name: str = "nse-bhavcopy-daily",
    ) -> list[tuple[str, str, float, float, int]]:
        """Point-in-time Top-N NSE EQ universe on ``as_of_date`` using ONLY data ``<= as_of_date``.

        Returns ``(isin, symbol, median_traded_value, last_close, sessions_in_window)``.
        """
        glob = self._glob(dataset_name, "year=*/bhavcopy.parquet")
        as_of_s = as_of_date.isoformat() if isinstance(as_of_date, date) else str(as_of_date)
        sql = f"""
            WITH recent_days AS (
                SELECT DISTINCT session_date
                FROM read_parquet('{glob}', hive_partitioning=true)
                WHERE series = 'EQ' AND session_date <= ?
                ORDER BY session_date DESC
                LIMIT ?
            ),
            window_rows AS (
                SELECT b.session_date, b.isin, b.symbol, b.close, b.traded_value
                FROM read_parquet('{glob}', hive_partitioning=true) b
                INNER JOIN recent_days d ON b.session_date = d.session_date
                WHERE b.series = 'EQ' AND b.isin <> ''
            ),
            agg AS (
                SELECT
                    isin,
                    arg_max(symbol, session_date) AS latest_symbol,
                    median(traded_value) AS median_value,
                    arg_max(close, session_date) AS latest_close,
                    count(*) AS n_sessions
                FROM window_rows
                GROUP BY isin
            )
            SELECT isin, latest_symbol, median_value, latest_close, CAST(n_sessions AS INTEGER)
            FROM agg
            WHERE latest_close >= ? AND n_sessions >= ?
            ORDER BY median_value DESC, latest_symbol ASC
            LIMIT ?
        """
        return self._conn.execute(sql, [as_of_s, lookback_sessions, min_price, min_sessions, top_n]).fetchall()


def benchmark_csv_vs_parquet(
    csv_dataset_dir: Path,
    parquet_dir_root: Path,
    dataset_name: str,
    instrument_keys: list[str],
    start_date: date,
    end_date: date,
) -> LakeBenchmarkResult:
    """Measure legacy gzip CSV scan speed vs DuckDB/Parquet lake on the exact same slice."""
    start_s = start_date.isoformat()
    end_s = end_date.isoformat()
    start_ym = f"{start_date.year:04d}-{start_date.month:02d}"
    end_ym = f"{end_date.year:04d}-{end_date.month:02d}"

    # 1. Legacy gzip CSV scan
    t0 = time.perf_counter()
    csv_rows = 0
    for key in instrument_keys:
        safe = key.replace("|", "_").replace("/", "_").replace(" ", "_")
        inst_dir = Path(csv_dataset_dir) / safe
        if not inst_dir.is_dir():
            continue
        for gz in sorted(inst_dir.glob("*.csv.gz")):
            ym = gz.name[:7]
            if not (start_ym <= ym <= end_ym):
                continue
            seen: set[str] = set()
            with gzip.open(gz, "rt", encoding="utf-8", newline="") as fh:
                rd = csv.reader(fh)
                next(rd, None)
                for row in rd:
                    if len(row) < 6:
                        continue
                    ts = row[0]
                    day = ts[:10]
                    if ts in seen or not (start_s <= day <= end_s):
                        continue
                    seen.add(ts)
                    _ = (float(row[1]), float(row[2]), float(row[3]), float(row[4]), int(row[5] or 0))
                    csv_rows += 1
    csv_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    # 2. DuckDB/Parquet analytical query
    with DuckDBResearchEngine(parquet_dir_root) as engine:
        t1 = time.perf_counter()
        pq_rows_list = engine.query_bars(dataset_name, instrument_keys, start_date, end_date)
        parquet_ms = round((time.perf_counter() - t1) * 1000.0, 2)
    parquet_rows = len(pq_rows_list)
    speedup = round(csv_ms / parquet_ms, 2) if parquet_ms > 0 else 0.0
    return LakeBenchmarkResult(
        dataset_name=dataset_name,
        instrument_count=len(instrument_keys),
        start_date=start_s,
        end_date=end_s,
        csv_rows=csv_rows,
        parquet_rows=parquet_rows,
        csv_ms=csv_ms,
        parquet_ms=parquet_ms,
        speedup_x=speedup,
        rows_match=(csv_rows == parquet_rows),
    )
