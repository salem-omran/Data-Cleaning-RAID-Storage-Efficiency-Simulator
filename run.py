"""RAID Performance & Disk I/O Analyzer - Data Cleaning & RAID Storage Efficiency Simulator.

Main entry point:  python run.py
"""
import datetime
import json
import os
import queue
import shutil
import tempfile
import threading
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

import numpy as np
import pandas as pd
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from modules import data_analysis as da
from modules import data_cleaning as dc
from modules import raid_calculations as rc
from modules import raid_simulation as rs
from modules import visualization as viz

MAX_BLOCKS = 20000
COMPARE_LEVELS = ["RAID 0", "RAID 5", "RAID 6"]
GRAPHS = ["Idea 4: Cleaning & RAID capacity", "RAID level vs Total Time", "RAID level vs IOPS",
          "Data Size vs Time", "Capacity breakdown (pie)"]

FORMULAS = """FORMULAS USED
Rotational latency (ms)  = 0.5 * 60000 / RPM
Transfer time (ms)       = IO size (bytes) / (rate MB/s * 10^6) * 1000
Service time (ms)        = seek + rotational latency + transfer time
IOPS per disk            = 1000 / service time (ms)
Write penalty            = RAID0:1  RAID1:2  RAID5:4  RAID6:6  RAID10:2
Disk load (IOPS)         = total IOPS * read% + total IOPS * write% * write penalty
Usable capacity          = RAID0: n*s | RAID1: s | RAID5: (n-1)*s | RAID6: (n-2)*s | RAID10: (n/2)*s
Redundancy %             = (1 - usable / raw) * 100
Disks for performance    = ceil(disk load / IOPS per disk)
Effective IOPS           = simulated I/Os / total time
Throughput (MB/s)        = data size (MB) / total time

HOW TO READ THE OUTPUT
* Calculations tab: theoretical numbers from the formulas above.
* Simulation tab: live log of the threaded run (one thread per virtual disk).
* RAID Table tab: usable capacity, redundancy % and time to store for RAID 0/5/6.
* Cleaning tab: file size, missing values, duplicates, space saved, compression ratio.
* Graph tab: bar charts, line chart and pie chart (also saved as PNG on export).
* Simulate Failure deletes one disk folder; Rebuild recovers it with parity and verifies it.
"""


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("RAID Performance & Disk I/O Analyzer - Data Cleaning & Storage Efficiency")
        self.geometry("1280x800")
        self.minsize(1100, 700)
        self.q = queue.Queue()
        self.runs = da.new_runs_df()
        self.size_log = []
        self.dataset = None          # result of dc.process_file
        self.folder_files = []       # files for the file-level mode
        self.compare_rows = []
        self.last_calc_text = ""
        self.last_run = None         # info needed for failure / rebuild
        self.sim_dir = tempfile.mkdtemp(prefix="raid_sim_")
        self.buttons = []
        self.vars = {}
        self._build_menu()
        self._build_top()
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=6, pady=4)
        self._build_left(body)
        self._build_center(body)
        self._build_bottom()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        self.draw_graph()

    # ------------------------------------------------------------ layout
    def _build_menu(self):
        bar = tk.Menu(self)
        f = tk.Menu(bar, tearoff=0)
        f.add_command(label="Load Dataset...", command=self.load_dataset)
        f.add_command(label="Load Folder (file-level mode)...", command=self.load_folder)
        f.add_separator()
        f.add_command(label="Export Report...", command=self.export_report)
        f.add_command(label="Save Log...", command=self.save_log)
        f.add_separator()
        f.add_command(label="Exit", command=self._on_close)
        h = tk.Menu(bar, tearoff=0)
        h.add_command(label="Formulas & Guide", command=self.show_help)
        bar.add_cascade(label="File", menu=f)
        bar.add_cascade(label="Help", menu=h)
        self.config(menu=bar)

    def _build_top(self):
        top = ttk.Frame(self)
        top.pack(fill="x", padx=6, pady=(6, 0))
        ttk.Label(top, text="Data Cleaning & RAID Storage Efficiency Simulator",
                  font=("Arial", 15, "bold")).pack(anchor="w")
        ttk.Label(top, text="1) Load a CSV/TXT file (it is checked and cleaned)  2) Set the disk parameters  "
                            "3) Run Calculation / Run Simulation / Compare RAID 0-5-6  4) Export Report").pack(anchor="w")

    def _build_left(self, body):
        left = ttk.LabelFrame(body, text="Parameters")
        left.pack(side="left", fill="y", padx=(0, 6))
        self.load_btn = ttk.Button(left, text="Load Dataset", command=self.load_dataset)
        self.load_btn.grid(row=0, column=0, sticky="ew", padx=4, pady=3)
        self.load_folder_btn = ttk.Button(left, text="Load Folder", command=self.load_folder)
        self.load_folder_btn.grid(row=0, column=1, sticky="ew", padx=4, pady=3)
        self.buttons += [self.load_btn, self.load_folder_btn]
        self.dataset_label = ttk.Label(left, text="No dataset loaded", wraplength=260, foreground="#555")
        self.dataset_label.grid(row=1, column=0, columnspan=2, sticky="w", padx=4)
        fields = [("Number of disks", "num_disks", "4"), ("Disk size (GB)", "disk_size", "200"),
                  ("Disk RPM", "rpm", "15000"), ("Avg seek time (ms)", "seek", "5"),
                  ("Transfer rate (MB/s)", "rate", "40"), ("Total workload IOPS", "total_iops", "1200"),
                  ("Read % (0-100)", "read_pct", "67"), ("IO size (KB)", "io_kb", "4"),
                  ("Block / strip size (KB)", "strip_kb", "64"), ("Simulation data size", "sim_size", "4")]
        row = 2
        for label, key, default in fields:
            ttk.Label(left, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=2)
            self.vars[key] = tk.StringVar(value=default)
            ttk.Entry(left, textvariable=self.vars[key], width=12).grid(row=row, column=1, sticky="ew", padx=4)
            if key == "sim_size":
                self.vars["sim_unit"] = tk.StringVar(value="MB")
                row += 1
                ttk.Label(left, text="Size unit").grid(row=row, column=0, sticky="w", padx=4)
                ttk.Combobox(left, textvariable=self.vars["sim_unit"], values=["MB", "blocks"],
                             state="readonly", width=9).grid(row=row, column=1, sticky="ew", padx=4)
            row += 1
        self.write_label = ttk.Label(left, text="Write % (auto) = 33")
        self.write_label.grid(row=row, column=0, columnspan=2, sticky="w", padx=4)
        self.vars["read_pct"].trace_add("write", self._update_write_label)
        row += 1
        ttk.Label(left, text="RAID level").grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.vars["raid"] = tk.StringVar(value="RAID 5")
        ttk.Combobox(left, textvariable=self.vars["raid"], values=rc.RAID_LEVELS, state="readonly",
                     width=9).grid(row=row, column=1, sticky="ew", padx=4)
        row += 1
        self.vars["mode"] = tk.StringVar(value="block")
        ttk.Radiobutton(left, text="Block-level simulation", variable=self.vars["mode"],
                        value="block").grid(row=row, column=0, columnspan=2, sticky="w", padx=4)
        row += 1
        ttk.Radiobutton(left, text="File-level simulation", variable=self.vars["mode"],
                        value="file").grid(row=row, column=0, columnspan=2, sticky="w", padx=4)
        row += 1
        self.vars["use_dataset"] = tk.BooleanVar(value=True)
        ttk.Checkbutton(left, text="Store the cleaned dataset (use its size)",
                        variable=self.vars["use_dataset"]).grid(row=row, column=0, columnspan=2, sticky="w", padx=4)
        row += 1
        ttk.Label(left, text="Failed disk #").grid(row=row, column=0, sticky="w", padx=4, pady=2)
        self.vars["failed"] = tk.StringVar(value="0")
        ttk.Spinbox(left, from_=0, to=63, textvariable=self.vars["failed"], width=10).grid(
            row=row, column=1, sticky="ew", padx=4)
        left.columnconfigure(1, weight=1)

    def _build_center(self, body):
        nb = ttk.Notebook(body)
        nb.pack(side="left", fill="both", expand=True)
        self.nb = nb
        mono = ("Consolas", 10)
        self.calc_text = scrolledtext.ScrolledText(nb, font=mono, wrap="word")
        nb.add(self.calc_text, text="Calculations")
        sim = ttk.Frame(nb)
        nb.add(sim, text="Simulation")
        self.progress = ttk.Progressbar(sim, mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=4, pady=4)
        self.log_text = scrolledtext.ScrolledText(sim, font=mono, wrap="word", state="disabled")
        self.log_text.pack(fill="both", expand=True)
        gr = ttk.Frame(nb)
        nb.add(gr, text="Graph")
        self.graph_choice = tk.StringVar(value=GRAPHS[0])
        cb = ttk.Combobox(gr, textvariable=self.graph_choice, values=GRAPHS, state="readonly")
        cb.pack(fill="x", padx=4, pady=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self.draw_graph())
        self.fig = Figure(figsize=(7, 4.5))
        self.canvas = FigureCanvasTkAgg(self.fig, master=gr)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        data = ttk.Frame(nb)
        nb.add(data, text="Data")
        self.data_tree = self._make_tree(data, da.COLUMNS, height=10)
        self.stats_text = scrolledtext.ScrolledText(data, font=mono, height=9, wrap="none")
        self.stats_text.pack(fill="both", expand=True)
        tab = ttk.Frame(nb)
        nb.add(tab, text="RAID Table")
        cols = ["RAID", "RawGB", "UsableGB", "Redundancy_%", "TimeToStore_s", "IOPS_effective"]
        self.raid_tree = self._make_tree(tab, cols, height=8)
        ttk.Label(tab, text="Click 'Compare RAID 0 / 5 / 6' to store the cleaned dataset on each RAID level.").pack(
            anchor="w", padx=4)
        self.clean_text = scrolledtext.ScrolledText(nb, font=mono, wrap="word")
        nb.add(self.clean_text, text="Cleaning")

    def _make_tree(self, parent, cols, height):
        frame = ttk.Frame(parent)
        frame.pack(fill="x", padx=4, pady=4)
        tree = ttk.Treeview(frame, columns=cols, show="headings", height=height)
        for c in cols:
            tree.heading(c, text=c)
            tree.column(c, width=95, anchor="center")
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return tree

    def _build_bottom(self):
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=6, pady=4)
        specs = [("Run Calculation", self.run_calculation), ("Run Simulation", self.run_simulation),
                 ("Compare RAID 0 / 5 / 6", self.compare_raids), ("Run Sweep", self.run_sweep),
                 ("Simulate Failure", self.simulate_failure), ("Rebuild", self.rebuild),
                 ("Export Report", self.export_report), ("Save Log", self.save_log),
                 ("Reset", self.reset)]
        for text, cmd in specs:
            b = ttk.Button(bar, text=text, command=cmd)
            b.pack(side="left", padx=3)
            self.buttons.append(b)
        self.status = tk.StringVar(value="Ready")
        ttk.Label(self, textvariable=self.status, relief="sunken", anchor="w").pack(fill="x", side="bottom")

    # ---------------------------------------------------------- plumbing
    def _update_write_label(self, *_):
        try:
            self.write_label.config(text=f"Write % (auto) = {100 - float(self.vars['read_pct'].get()):g}")
        except ValueError:
            self.write_label.config(text="Write % (auto) = ?")

    def set_status(self, text):
        self.status.set(text)

    def log(self, text):
        self.log_text.config(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def set_busy(self, busy):
        for b in self.buttons:
            b.config(state="disabled" if busy else "normal")

    def run_background(self, fn, on_done, status):
        """Run fn in a worker thread so the window stays responsive."""
        self.set_busy(True)
        self.set_status(status)

        def target():
            try:
                self.q.put(("result", on_done, fn()))
            except Exception as exc:
                self.q.put(("error", exc, traceback.format_exc()))

        threading.Thread(target=target, daemon=True).start()

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self.log(msg[1])
                elif kind == "progress":
                    self.progress["value"] = 100.0 * msg[1] / max(msg[2], 1)
                elif kind == "result":
                    self.set_busy(False)
                    try:
                        msg[1](msg[2])
                    except Exception as exc:
                        self._show_error(exc, traceback.format_exc())
                elif kind == "error":
                    self.set_busy(False)
                    self._show_error(msg[1], msg[2])
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _show_error(self, exc, tb=""):
        self.set_status("Error")
        if tb:
            self.log(tb)
        messagebox.showerror("Error", str(exc))

    def _cb_log(self, text):
        self.q.put(("log", text))

    def _cb_progress(self, done, total):
        self.q.put(("progress", done, total))

    # -------------------------------------------------------- parameters
    def get_params(self):
        """Read and validate every field (raises ValueError with a clear message)."""
        v = self.vars

        def num(key, label, kind=float, low=None, high=None):
            try:
                x = kind(v[key].get())
            except ValueError:
                raise ValueError(f"'{label}' must be a valid {'integer' if kind is int else 'number'}.")
            if low is not None and x < low:
                raise ValueError(f"'{label}' must be at least {low}.")
            if high is not None and x > high:
                raise ValueError(f"'{label}' must be at most {high}.")
            return x

        p = {
            "num_disks": num("num_disks", "Number of disks", int, 2),
            "disk_size": num("disk_size", "Disk size (GB)", float, 0.001),
            "rpm": num("rpm", "Disk RPM", int, 1),
            "seek": num("seek", "Average seek time", float, 0),
            "rate": num("rate", "Transfer rate", float, 0.001),
            "total_iops": num("total_iops", "Total workload IOPS", float, 0),
            "read_pct": num("read_pct", "Read %", float, 0, 100),
            "io_kb": num("io_kb", "IO size (KB)", float, 0.001),
            "strip_kb": num("strip_kb", "Block / strip size (KB)", float, 1),
            "sim_size": num("sim_size", "Simulation data size", float, 0.001),
            "sim_unit": v["sim_unit"].get(),
            "raid": v["raid"].get(),
            "mode": v["mode"].get(),
            "use_dataset": bool(v["use_dataset"].get()),
            "failed": num("failed", "Failed disk #", int, 0),
        }
        rc.validate_disks(p["num_disks"], p["raid"])
        return p

    def service_ms(self, p, io_bytes=None):
        io = io_bytes if io_bytes is not None else p["io_kb"] * 1024
        return rc.service_time_ms(p["seek"], p["rpm"], io, p["rate"])

    def sim_bytes(self, p):
        """Bytes to store: the cleaned dataset, or synthetic data of the chosen size."""
        strip_bytes = int(p["strip_kb"] * 1024)
        if p["use_dataset"] and self.dataset:
            data = self.dataset["clean_bytes"]
        else:
            n = int(p["sim_size"] * (strip_bytes if p["sim_unit"] == "blocks" else 1024 * 1024))
            data = np.random.default_rng(0).integers(0, 256, n, dtype=np.uint8).tobytes()
        if -(-len(data) // strip_bytes) > MAX_BLOCKS:
            raise ValueError(f"Too many blocks (max {MAX_BLOCKS}). Increase the strip size or use less data.")
        return data

    # ----------------------------------------------------------- dataset
    def load_dataset(self):
        path = filedialog.askopenfilename(title="Select a CSV or TXT file",
                                          filetypes=[("CSV / TXT", "*.csv *.txt"), ("All files", "*.*")])
        if not path:
            return
        self.run_background(lambda: dc.process_file(path), self._dataset_loaded, "Loading and cleaning dataset...")

    def _dataset_loaded(self, res):
        self.dataset = res
        self.folder_files = [res["path"]]
        s = res["stats"]
        self.dataset_label.config(
            text=f"{s['file_name']}  |  {s['rows']:,} rows -> {s['rows_after']:,} after cleaning", foreground="#1F3864")
        self.clean_text.delete("1.0", "end")
        self.clean_text.insert("end", dc.format_report(s) + "\n\nPreview of the cleaned data (first 5 rows):\n"
                               + res["clean_df"].head(5).to_string(index=False))
        self.compare_rows = []
        self.fill_tree(self.raid_tree, pd.DataFrame())
        self.nb.select(self.clean_text)
        self.draw_graph()
        self.set_status(f"Loaded and cleaned {s['file_name']}")

    def load_folder(self):
        folder = filedialog.askdirectory(title="Select a folder of files")
        if not folder:
            return
        files = [os.path.join(folder, f) for f in sorted(os.listdir(folder))
                 if os.path.isfile(os.path.join(folder, f))]
        if not files:
            messagebox.showwarning("Empty folder", "The selected folder has no files.")
            return
        self.folder_files = files
        total = sum(os.path.getsize(f) for f in files)
        exts = sorted({os.path.splitext(f)[1].lower() or "(none)" for f in files})
        self.dataset_label.config(text=f"Folder: {os.path.basename(folder)} | {len(files)} files, "
                                       f"{total / 1e6:.2f} MB", foreground="#1F3864")
        self.clean_text.delete("1.0", "end")
        self.clean_text.insert("end", f"Folder: {folder}\nFiles: {len(files)}\nTotal size: {total:,} bytes\n"
                                      f"Formats: {', '.join(exts)}\n\nUse 'File-level simulation' to copy "
                                      f"these files across the virtual disks.")
        self.vars["mode"].set("file")
        self.set_status("Folder loaded - file-level mode selected")

    # ------------------------------------------------------ calculations
    def build_calculation(self, p):
        rl = rc.rotational_latency_ms(p["rpm"])
        tt = rc.transfer_time_ms(p["io_kb"] * 1024, p["rate"])
        st = self.service_ms(p)
        ipd = rc.iops_from_service_time(st)
        pen = rc.write_penalty(p["raid"])
        rr, wr = p["read_pct"] / 100.0, 1 - p["read_pct"] / 100.0
        load = rc.disk_load(p["total_iops"], rr, wr, p["raid"])
        raw = rc.raw_capacity_gb(p["num_disks"], p["disk_size"])
        use = rc.usable_capacity_gb(p["num_disks"], p["disk_size"], p["raid"])
        red = rc.redundancy_percent(p["num_disks"], p["raid"])
        need_perf = rc.disks_for_performance(load, ipd)
        if self.dataset:
            req_gb, req_txt = len(self.dataset["clean_bytes"]) / 1e9, "cleaned dataset size"
        else:
            req_gb, req_txt = use, "current usable capacity"
        need_cap = rc.disks_for_capacity(req_gb, p["disk_size"], p["raid"])
        return "\n".join([
            f"RAID level: {p['raid']}   Disks: {p['num_disks']} x {p['disk_size']:g} GB",
            "",
            f"Rotational latency = 0.5 * 60000 / {p['rpm']} = {rl:.3f} ms",
            f"Transfer time ({p['io_kb']:g} KB IO) = {tt:.4f} ms",
            f"Service time = {p['seek']:g} + {rl:.3f} + {tt:.4f} = {st:.3f} ms",
            f"IOPS per disk = 1000 / {st:.3f} = {ipd:.1f}",
            f"Write penalty ({p['raid']}) = {pen}",
            f"Disk load = {p['total_iops']:g}*{rr:.2f} + {p['total_iops']:g}*{wr:.2f}*{pen} = {load:.1f} IOPS",
            "",
            f"Raw capacity = {p['num_disks']} x {p['disk_size']:g} = {raw:g} GB",
            f"Usable capacity = {use:g} GB   Redundancy = {red:.1f}%",
            f"Disks needed for performance = ceil({load:.1f} / {ipd:.1f}) = {need_perf}",
            f"Disks needed for capacity ({req_txt}: {req_gb:.6f} GB) = {need_cap}",
        ])

    def run_calculation(self):
        try:
            p = self.get_params()
            self.last_calc_text = self.build_calculation(p)
        except ValueError as exc:
            messagebox.showerror("Invalid input", str(exc))
            return
        self.calc_text.delete("1.0", "end")
        self.calc_text.insert("end", self.last_calc_text)
        self.nb.select(self.calc_text)
        self.set_status("Calculation done")

    # -------------------------------------------------------- simulation
    def _simulate_once(self, p, level, data, files):
        """Run one simulation (block or file level); returns (info, run_row)."""
        pp = dict(p, raid=level)
        strip_bytes = int(p["strip_kb"] * 1024)
        if p["mode"] == "file":
            res = rs.run_file_level_simulation(files, p["num_disks"], self.sim_dir, level,
                                               self._cb_progress, self._cb_log)
            blocks_n, mapping, svc = res["TotalBlocks"], None, 0.0
        else:
            blocks = rs.split_into_blocks(data, p["strip_kb"])
            mapping = rs.strip_data_to_disks(blocks, p["num_disks"], p["strip_kb"], level)
            svc = self.service_ms(pp, strip_bytes)
            res = rs.run_simulation(p["num_disks"], mapping, svc, simulate_parity=level in ("RAID 5", "RAID 6"),
                                    data_blocks=blocks, base_path=self.sim_dir, strip_size_kb=p["strip_kb"],
                                    progress_cb=self._cb_progress, log_cb=self._cb_log)
            blocks_n = len(blocks)
        rr = p["read_pct"] / 100.0
        row = {"RAID": level, "NumDisks": p["num_disks"], "BlockSizeKB": p["strip_kb"], "TotalBlocks": blocks_n,
               "TotalTime_s": round(res["TotalTime_s"], 4), "IOPS_effective": round(res["IOPS_effective"], 2),
               "Throughput_MBps": round(res["Throughput_MBps"], 3),
               "UsableCapacity_GB": rc.usable_capacity_gb(p["num_disks"], p["disk_size"], level),
               "DiskLoad_IOPS": round(rc.disk_load(p["total_iops"], rr, 1 - rr, level), 2)}
        info = {"params": pp, "mapping": mapping, "manifest": res["manifest"], "service_ms": svc,
                "DataMB": res["DataMB"], "level": level, "mode": p["mode"]}
        return info, row

    def _prepare(self):
        p = self.get_params()
        data = self.sim_bytes(p) if p["mode"] == "block" else None
        files = self.folder_files if p["mode"] == "file" else None
        if p["mode"] == "file" and not files:
            raise ValueError("Load a dataset or a folder first for the file-level simulation.")
        return p, data, files

    def _record(self, row, info):
        self.runs = da.append_run(self.runs, row)
        info["DataMB"] = float(info["DataMB"])
        self.size_log.append({"RAID": row["RAID"], "DataMB": round(info["DataMB"], 4),
                              "TotalTime_s": row["TotalTime_s"]})

    def run_simulation(self):
        try:
            p, data, files = self._prepare()
        except ValueError as exc:
            messagebox.showerror("Invalid input", str(exc))
            return
        self.nb.select(1)
        self.progress["value"] = 0
        self.log(f"--- {p['raid']} ({p['mode']}-level) started ---")

        def task():
            return self._simulate_once(p, p["raid"], data, files)

        def done(res):
            info, row = res
            self.last_run = info
            self._record(row, info)
            self.refresh_data_tab()
            msg = (f"Simulation finished: TotalTime={row['TotalTime_s']:.2f} s, IOPS={row['IOPS_effective']:.0f}, "
                   f"Throughput={row['Throughput_MBps']:.2f} MB/s")
            self.log(msg)
            self.set_status(msg)
            self.draw_graph()

        self.run_background(task, done, "Simulation running...")

    def compare_raids(self):
        try:
            p, data, files = self._prepare()
        except ValueError as exc:
            messagebox.showerror("Invalid input", str(exc))
            return
        self.nb.select(1)
        levels = []
        for lv in COMPARE_LEVELS:
            try:
                rc.validate_disks(p["num_disks"], lv)
                levels.append(lv)
            except ValueError as exc:
                self.log(f"Skipping {lv}: {exc}")
        if not levels:
            messagebox.showerror("Invalid input", "No RAID level of 0/5/6 is valid for this disk count.")
            return

        def task():
            out = []
            for lv in levels:
                self._cb_log(f"--- {lv} started ---")
                self.q.put(("progress", 0, 1))
                out.append(self._simulate_once(p, lv, data, files))
            return out

        def done(results):
            self.compare_rows = []
            for info, row in results:
                self._record(row, info)
                self.compare_rows.append({
                    "RAID": row["RAID"], "RawGB": rc.raw_capacity_gb(p["num_disks"], p["disk_size"]),
                    "UsableGB": row["UsableCapacity_GB"],
                    "Redundancy_%": round(rc.redundancy_percent(p["num_disks"], row["RAID"]), 2),
                    "TimeToStore_s": row["TotalTime_s"], "IOPS_effective": row["IOPS_effective"]})
            self.last_run = results[-1][0]
            self.fill_tree(self.raid_tree, pd.DataFrame(self.compare_rows))
            self.refresh_data_tab()
            self.nb.select(4)
            self.graph_choice.set(GRAPHS[0])
            self.draw_graph()
            self.set_status("Comparison finished")

        self.run_background(task, done, "Comparing RAID levels...")

    def run_sweep(self):
        try:
            p, data, files = self._prepare()
        except ValueError as exc:
            messagebox.showerror("Invalid input", str(exc))
            return
        if p["mode"] == "file":
            messagebox.showinfo("Sweep", "Run Sweep works in block-level mode.")
            return
        self.nb.select(1)

        def task():
            out = []
            for frac in (0.25, 0.5, 0.75, 1.0):
                part = data[: max(int(len(data) * frac), int(p["strip_kb"] * 1024))]
                self._cb_log(f"--- sweep {int(frac * 100)}% of the data ---")
                out.append(self._simulate_once(p, p["raid"], part, None))
            return out

        def done(results):
            for info, row in results:
                self._record(row, info)
                self.last_run = info
            self.refresh_data_tab()
            self.graph_choice.set("Data Size vs Time")
            self.nb.select(3)
            self.draw_graph()
            self.set_status("Sweep finished")

        self.run_background(task, done, "Running size sweep...")

    # ---------------------------------------------------- failure/rebuild
    def simulate_failure(self):
        if not self.last_run or self.last_run["mode"] != "block":
            messagebox.showinfo("Simulate Failure", "Run a block-level simulation first.")
            return
        try:
            d = int(self.vars["failed"].get())
            n = self.last_run["params"]["num_disks"]
            if not 0 <= d < n:
                raise ValueError(f"Failed disk # must be between 0 and {n - 1}.")
            rs.simulate_failure(self.sim_dir, d)
        except (ValueError, FileNotFoundError) as exc:
            messagebox.showerror("Simulate Failure", str(exc))
            return
        self.last_run["failed"] = d
        self.log(f"!!! Disk{d} FAILED (folder deleted). Click Rebuild to recover it.")
        self.set_status(f"Disk{d} failed")
        self.nb.select(1)

    def rebuild(self):
        lr = self.last_run
        if not lr or lr.get("failed") is None:
            messagebox.showinfo("Rebuild", "Click 'Simulate Failure' first.")
            return
        d = lr["failed"]
        self.progress["value"] = 0

        def task():
            return rs.simulate_rebuild(d, lr["mapping"], lr["service_ms"], self.sim_dir, lr["level"],
                                       lr["params"]["strip_kb"], lr["manifest"], self._cb_progress, self._cb_log)

        def done(res):
            lr["failed"] = None
            text = (f"Rebuild of Disk{d}: {'SUCCESS' if res['success'] else 'FAILED'} in "
                    f"{res['RebuildTime_s']:.2f} s ({res['blocks_rebuilt']} blocks). {res['message']}")
            self.log(text)
            self.set_status(text)
            (messagebox.showinfo if res["success"] else messagebox.showwarning)("Rebuild result", text)

        self.run_background(task, done, f"Rebuilding Disk{d}...")

    # --------------------------------------------------------- data tab
    def fill_tree(self, tree, df):
        tree.delete(*tree.get_children())
        for _, r in df.iterrows():
            tree.insert("", "end", values=[f"{x:.4g}" if isinstance(x, float) else x for x in r])

    def refresh_data_tab(self):
        self.fill_tree(self.data_tree, self.runs)
        lines = ["Summary statistics over all runs:"]
        for m, s in da.summary_statistics(self.runs).items():
            lines.append(f"{m:<20} mean={s['mean']:.3f} std={s['std']:.3f} median={s['median']:.3f} "
                         f"min={s['min']:.3f} max={s['max']:.3f}")
        self.stats_text.delete("1.0", "end")
        self.stats_text.insert("end", "\n".join(lines))

    # -------------------------------------------------------------- graph
    def capacity_rows(self, p=None):
        if self.compare_rows:
            return self.compare_rows
        try:
            p = p or self.get_params()
        except ValueError:
            return []
        rows = []
        for lv in COMPARE_LEVELS:
            try:
                rows.append({"RAID": lv, "RawGB": rc.raw_capacity_gb(p["num_disks"], p["disk_size"]),
                             "UsableGB": rc.usable_capacity_gb(p["num_disks"], p["disk_size"], lv)})
            except ValueError:
                pass
        return rows

    def draw_into(self, choice, fig, save_path=None):
        """Draw the chosen graph on fig (also used for PNG export)."""
        if choice == GRAPHS[0]:
            viz.plot_cleaning_and_capacity(self.dataset["stats"] if self.dataset else None,
                                           self.capacity_rows(), fig=fig, save_path=save_path)
            return
        fig.clear()
        ax = fig.add_subplot(111)
        if choice == GRAPHS[1]:
            viz.plot_raid_comparison(self.runs, "TotalTime_s", ax=ax, save_path=save_path)
        elif choice == GRAPHS[2]:
            viz.plot_raid_comparison(self.runs, "IOPS_effective", ax=ax, save_path=save_path)
        elif choice == GRAPHS[3]:
            viz.plot_time_vs_size(self.size_log, ax=ax, save_path=save_path)
        else:
            try:
                p = self.get_params()
                viz.plot_capacity_breakdown(p["num_disks"], p["disk_size"], p["raid"], ax=ax, save_path=save_path)
            except ValueError as exc:
                ax.text(0.5, 0.5, str(exc), ha="center", va="center", wrap=True)

    def draw_graph(self):
        self.draw_into(self.graph_choice.get(), self.fig)
        self.canvas.draw_idle()

    # ------------------------------------------------------------- export
    def export_report(self):
        if self.runs.empty:
            messagebox.showwarning("Export Report", "Run at least one simulation first.")
            return
        base = filedialog.askdirectory(title="Choose the folder where the report will be saved")
        if not base:
            return
        out = os.path.join(base, "RAID_Result_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
        try:
            os.makedirs(out)
            da.save_report_csv(self.runs, os.path.join(out, "RAID_Report.csv"))
            n = 0
            for choice in GRAPHS:
                n += 1
                fig = Figure(figsize=(9 if choice == GRAPHS[0] else 6.4, 4.2))
                self.draw_into(choice, fig, os.path.join(out, f"plot_{n}.png"))
            with open(os.path.join(out, "config.json"), "w", encoding="utf-8") as fh:
                json.dump(self.get_params(), fh, indent=2)
            if self.dataset:
                self.dataset["clean_df"].to_csv(os.path.join(out, "cleaned_dataset.csv"), index=False)
            rows = self.compare_rows or [dict(r, **{"Redundancy_%": None, "TimeToStore_s": None, "IOPS_effective": None})
                                         for r in self.capacity_rows()]
            pd.DataFrame(rows).to_csv(os.path.join(out, "storage_report.csv"), index=False)
            with open(os.path.join(out, "Summary.txt"), "w", encoding="utf-8") as fh:
                fh.write(self.build_summary())
        except Exception as exc:
            self._show_error(exc, traceback.format_exc())
            return
        self.set_status(f"Report exported to {out}")
        messagebox.showinfo("Export Report", f"Report saved to:\n{out}")

    def build_summary(self):
        parts = ["RAID PERFORMANCE & STORAGE EFFICIENCY - SUMMARY",
                 datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "", FORMULAS]
        try:
            parts += ["CALCULATION (current parameters)", self.build_calculation(self.get_params()), ""]
        except ValueError:
            pass
        if self.dataset:
            parts += ["DATASET CLEANING", dc.format_report(self.dataset["stats"]), ""]
        if self.compare_rows:
            parts += ["RAID COMPARISON", pd.DataFrame(self.compare_rows).to_string(index=False), ""]
        parts += ["LAST RUN", self.runs.tail(1).T.to_string(), "",
                  "SUMMARY STATISTICS"]
        for m, s in da.summary_statistics(self.runs).items():
            parts.append(f"{m}: mean={s['mean']:.3f} std={s['std']:.3f} min={s['min']:.3f} max={s['max']:.3f}")
        return "\n".join(parts) + "\n"

    def save_log(self):
        path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text", "*.txt")],
                                            initialfile="simulation_log.txt")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.log_text.get("1.0", "end"))
        self.set_status(f"Log saved to {path}")

    # ---------------------------------------------------------- misc
    def show_help(self):
        win = tk.Toplevel(self)
        win.title("Formulas & Guide")
        txt = scrolledtext.ScrolledText(win, width=100, height=32, font=("Consolas", 10))
        txt.pack(fill="both", expand=True)
        txt.insert("end", FORMULAS)
        txt.config(state="disabled")

    def reset(self):
        defaults = {"num_disks": "4", "disk_size": "200", "rpm": "15000", "seek": "5", "rate": "40",
                    "total_iops": "1200", "read_pct": "67", "io_kb": "4", "strip_kb": "64",
                    "sim_size": "4", "sim_unit": "MB", "raid": "RAID 5", "mode": "block", "failed": "0"}
        for k, val in defaults.items():
            self.vars[k].set(val)
        self.vars["use_dataset"].set(True)
        self.runs = da.new_runs_df()
        self.size_log = []
        self.compare_rows = []
        self.last_run = None
        self.dataset = None
        self.folder_files = []
        self.dataset_label.config(text="No dataset loaded", foreground="#555")
        for w in (self.calc_text, self.clean_text, self.stats_text):
            w.delete("1.0", "end")
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")
        self.fill_tree(self.data_tree, self.runs)
        self.fill_tree(self.raid_tree, pd.DataFrame())
        self.progress["value"] = 0
        self.draw_graph()
        self.set_status("Reset")

    def _on_close(self):
        shutil.rmtree(self.sim_dir, ignore_errors=True)
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
