"""Matplotlib charts. Every function accepts ``ax`` (embed) or ``save_path`` (PNG)."""
from matplotlib.figure import Figure

import pandas as pd


def _axes(ax):
    if ax is None:
        fig = Figure(figsize=(6.4, 4.2))
        return fig, fig.add_subplot(111)
    return ax.figure, ax


def _finish(fig, save_path):
    fig.tight_layout()
    if save_path:
        fig.savefig(save_path, dpi=120)
    return fig


def plot_raid_comparison(df, metric="TotalTime_s", ax=None, save_path=None):
    """Bar chart: RAID level vs a metric (mean over the recorded runs)."""
    fig, ax = _axes(ax)
    if df is None or df.empty:
        ax.text(0.5, 0.5, "No simulation runs yet", ha="center", va="center")
    else:
        vals = df.assign(**{metric: pd.to_numeric(df[metric])}).groupby("RAID")[metric].mean()
        bars = ax.bar(vals.index, vals.values, color="#2F5496")
        ax.bar_label(bars, fmt="%.2f", fontsize=8)
        ax.set_xlabel("RAID level")
        ax.set_ylabel(metric)
        ax.set_title(f"RAID level vs {metric}")
    return _finish(fig, save_path)


def plot_capacity_breakdown(num_disks, disk_size_gb, raid_level, ax=None, save_path=None):
    """Pie chart: usable vs parity vs mirror capacity."""
    from .raid_calculations import capacity_breakdown
    fig, ax = _axes(ax)
    parts = {k: v for k, v in capacity_breakdown(num_disks, disk_size_gb, raid_level).items() if v > 0}
    ax.pie(list(parts.values()), labels=list(parts.keys()), autopct="%1.1f%%",
           colors=["#2F5496", "#C55A11", "#548235"][:len(parts)], startangle=90)
    ax.set_title(f"{raid_level}: capacity breakdown ({num_disks} x {disk_size_gb:g} GB)")
    return _finish(fig, save_path)


def plot_time_vs_size(results_list, ax=None, save_path=None):
    """Line chart: data size vs time, one line per RAID level.

    results_list: list of dicts with keys RAID, DataMB, TotalTime_s.
    """
    fig, ax = _axes(ax)
    df = pd.DataFrame(results_list)
    if df.empty or df.groupby("RAID")["DataMB"].nunique().max() < 2:
        ax.text(0.5, 0.5, "Run the simulation with at least two\ndata sizes (or use Run Sweep)",
                ha="center", va="center")
    else:
        for raid, g in df.groupby("RAID"):
            g = g.groupby("DataMB", as_index=False)["TotalTime_s"].mean().sort_values("DataMB")
            ax.plot(g["DataMB"], g["TotalTime_s"], marker="o", label=raid)
        ax.set_xlabel("Data size (MB)")
        ax.set_ylabel("Total time (s)")
        ax.set_title("Data size vs time")
        ax.legend()
    return _finish(fig, save_path)


def plot_cleaning_and_capacity(clean_stats, capacity_rows, fig=None, save_path=None):
    """Idea-4 bar charts: space saved after cleaning + usable capacity per RAID."""
    fig = fig or Figure(figsize=(9, 4.2))
    fig.clear()
    a1, a2 = fig.add_subplot(121), fig.add_subplot(122)
    if clean_stats:
        sizes = [clean_stats["file_size_bytes"] / 1024, clean_stats["cleaned_size_bytes"] / 1024,
                 max(clean_stats["space_saved_bytes"], 0) / 1024]
        bars = a1.bar(["Before", "After", "Saved"], sizes, color=["#7F7F7F", "#2F5496", "#548235"])
        a1.bar_label(bars, fmt="%.1f", fontsize=8)
        a1.set_ylabel("KB")
        a1.set_title(f"Space saved after cleaning ({clean_stats['space_saved_pct']:.1f}%)")
    else:
        a1.text(0.5, 0.5, "Load a dataset first", ha="center", va="center")
    if capacity_rows:
        names = [r["RAID"] for r in capacity_rows]
        raw = capacity_rows[0]["RawGB"]
        usable = [r["UsableGB"] for r in capacity_rows]
        x = range(len(names))
        a2.bar([i - 0.2 for i in x], [raw] * len(names), width=0.4, color="#BFBFBF", label="Raw")
        bars = a2.bar([i + 0.2 for i in x], usable, width=0.4, color="#2F5496", label="Usable")
        a2.bar_label(bars, fmt="%.0f", fontsize=8)
        a2.set_xticks(list(x))
        a2.set_xticklabels(names)
        a2.set_ylabel("GB")
        a2.set_title("Usable capacity under each RAID")
        a2.legend()
    fig.tight_layout()
    if save_path:
        fig.savefig(save_path, dpi=120)
    return fig
