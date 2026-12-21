"""Data loading, inspection and cleaning (Pandas) for CSV / TXT files."""
import io
import os
import re
import zlib

import pandas as pd

DELIMITERS = [",", "\t", ";", "|"]


def _detect_delimiter(path):
    """Return a delimiter if (almost) every line has the same count of it."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = [ln for ln in (next(fh, "") for _ in range(50)) if ln.strip()]
    if len(lines) < 2:
        return None
    for delim in DELIMITERS:
        counts = [ln.count(delim) for ln in lines]
        common = max(set(counts), key=counts.count)
        if common > 0 and counts.count(common) / len(counts) >= 0.8:
            return delim
    return None


def load_file(path):
    """Load a CSV or TXT file as a DataFrame of strings (messy data stays messy)."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".csv", ".txt"):
        raise ValueError("Only .csv and .txt files are supported.")
    if ext == ".csv":
        return pd.read_csv(path, dtype=str, on_bad_lines="skip", encoding_errors="replace")
    delim = _detect_delimiter(path)
    if delim:
        return pd.read_csv(path, sep=delim, dtype=str, on_bad_lines="skip",
                           encoding_errors="replace")
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return pd.DataFrame({"line": [ln.rstrip("\r\n") for ln in fh]})


def _blank_mask(df):
    """True where a cell is NaN or only whitespace."""
    return df.isna() | df.apply(lambda col: col.astype(str).str.strip().eq(""))


def inspect_dataframe(df, path):
    """File size, missing values and duplicates BEFORE cleaning."""
    blank = _blank_mask(df)
    return {
        "file_name": os.path.basename(path),
        "file_size_bytes": os.path.getsize(path),
        "rows": int(len(df)),
        "columns": int(df.shape[1]),
        "column_names": list(df.columns),
        "missing_total": int(blank.values.sum()),
        "missing_per_column": {c: int(blank[c].sum()) for c in df.columns},
        "duplicate_rows": int(df.duplicated().sum()),
    }


def clean_dataframe(df):
    """Strip/collapse spaces, mark blanks as NaN, drop NaN rows and duplicates."""
    work = df.copy()
    changed = 0
    for col in work.columns:
        before = work[col]
        after = before.str.replace(r"\s+", " ", regex=True).str.strip()
        changed += int(((before != after) & before.notna()).sum())
        work[col] = after
    work = work.mask(work == "")
    rows_before = len(work)
    work = work.dropna()
    dropped_nan = rows_before - len(work)
    rows_mid = len(work)
    work = work.drop_duplicates().reset_index(drop=True)
    ops = {
        "rows_before": int(rows_before),
        "dropped_nan_rows": int(dropped_nan),
        "dropped_duplicates": int(rows_mid - len(work)),
        "cells_whitespace_fixed": changed,
        "rows_after": int(len(work)),
    }
    return work, ops


def _zlib_size_of_file(path, chunk=1 << 20):
    comp = zlib.compressobj(6)
    total = 0
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            total += len(comp.compress(block))
    return total + len(comp.flush())


def cleaned_bytes_of(df):
    """The cleaned dataset serialised as CSV bytes (this is what gets stored)."""
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    return buf.getvalue().encode("utf-8")


def process_file(path):
    """Full Idea-4 pipeline: load -> inspect -> clean -> size/compression stats."""
    raw = load_file(path)
    before = inspect_dataframe(raw, path)
    clean, ops = clean_dataframe(raw)
    data = cleaned_bytes_of(clean)
    orig = before["file_size_bytes"]
    new = len(data)
    comp_before = _zlib_size_of_file(path)
    comp_after = len(zlib.compress(data, 6))
    stats = {
        **before, **ops,
        "cleaned_size_bytes": new,
        "space_saved_bytes": orig - new,
        "space_saved_pct": (orig - new) / orig * 100 if orig else 0.0,
        "size_ratio": orig / new if new else float("inf"),
        "compressed_before_bytes": comp_before,
        "compressed_after_bytes": comp_after,
        "compression_ratio_before": orig / comp_before if comp_before else 0.0,
        "compression_ratio_after": new / comp_after if comp_after else 0.0,
    }
    return {"path": path, "raw_df": raw, "clean_df": clean,
            "clean_bytes": data, "stats": stats}


def format_report(stats):
    """Human-readable cleaning report."""
    miss = ", ".join(f"{c}={n}" for c, n in stats["missing_per_column"].items())
    return "\n".join([
        f"File: {stats['file_name']}",
        f"Size on disk: {stats['file_size_bytes']:,} bytes",
        f"Rows x Columns: {stats['rows']:,} x {stats['columns']}",
        f"Missing values (before): {stats['missing_total']:,}  [{miss}]",
        f"Duplicate rows (before): {stats['duplicate_rows']:,}",
        "",
        "--- Cleaning ---",
        f"Cells with extra spaces fixed: {stats['cells_whitespace_fixed']:,}",
        f"Rows dropped (missing values): {stats['dropped_nan_rows']:,}",
        f"Rows dropped (duplicates): {stats['dropped_duplicates']:,}",
        f"Rows after cleaning: {stats['rows_after']:,}",
        "",
        "--- Size & compression ---",
        f"Size before: {stats['file_size_bytes']:,} bytes",
        f"Size after:  {stats['cleaned_size_bytes']:,} bytes",
        f"Space saved: {stats['space_saved_bytes']:,} bytes ({stats['space_saved_pct']:.2f}%)",
        f"Size ratio (before/after): {stats['size_ratio']:.3f}",
        f"Compression ratio before cleaning (original/zlib): {stats['compression_ratio_before']:.3f}",
        f"Compression ratio after cleaning (cleaned/zlib):   {stats['compression_ratio_after']:.3f}",
    ])
