"""Collect simulation runs in a DataFrame, summarise and export them."""
import pandas as pd

COLUMNS = ["RunID", "RAID", "NumDisks", "BlockSizeKB", "TotalBlocks", "TotalTime_s",
           "IOPS_effective", "Throughput_MBps", "UsableCapacity_GB", "DiskLoad_IOPS"]
METRICS = ["TotalTime_s", "IOPS_effective", "Throughput_MBps", "UsableCapacity_GB", "DiskLoad_IOPS"]


def new_runs_df():
    return pd.DataFrame(columns=COLUMNS)


def append_run(df, run_info_dict):
    """Add one run (a dict with the COLUMNS keys; RunID is auto-assigned)."""
    row = dict(run_info_dict)
    row.setdefault("RunID", len(df) + 1)
    missing = [c for c in COLUMNS if c not in row]
    if missing:
        raise ValueError(f"Run info is missing: {missing}")
    new = pd.DataFrame([{c: row[c] for c in COLUMNS}])
    return new if df.empty else pd.concat([df, new], ignore_index=True)


def save_report_csv(df, path):
    """Export the runs DataFrame to CSV."""
    df.to_csv(path, index=False)
    return path


def summary_statistics(df):
    """mean / std / median / min / max for each measured metric."""
    out = {}
    for m in METRICS:
        if m in df.columns and len(df):
            s = pd.to_numeric(df[m], errors="coerce")
            out[m] = {"mean": float(s.mean()), "std": float(s.std(ddof=0)),
                    "median": float(s.median()), "min": float(s.min()),
                    "max": float(s.max())}
    return out
