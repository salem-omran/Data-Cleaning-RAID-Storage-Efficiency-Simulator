# Data Cleaning & RAID Storage Efficiency Simulator (Idea 4)

Tkinter application that loads a messy CSV/TXT file, checks and cleans it with Pandas,
then simulates storing the cleaned data on RAID 0 / 5 / 6 (and RAID 1 / 10) using
one thread per virtual disk.

## Run
```
pip install -r requirements.txt      # numpy, pandas, matplotlib (Tkinter ships with Python)
python run.py
```
Quick demo: **Load Dataset** -> `data/sample_dataset_large.csv` -> **Compare RAID 0 / 5 / 6**.

## Idea 4 requirements -> where they are
| Requirement | Where |
|---|---|
| Load file (CSV or TXT) | Load Dataset button, `modules/data_cleaning.py` |
| Check file size, missing values, duplicates | Cleaning tab (`inspect_dataframe`) |
| Clean (drop NaN, strip extra spaces, duplicates) | `clean_dataframe` |
| Compression ratio before/after cleaning | Cleaning tab (size ratio + zlib compression ratio) |
| Simulate storing on RAID 0, 5, 6 | Compare RAID 0 / 5 / 6, `modules/raid_simulation.py` |
| Usable capacity, redundancy %, time to store | RAID Table tab |
| Bar chart: space saved + usable capacity | Graph tab -> "Idea 4" (exported as `plot_1.png`) |
| Extra: export cleaned dataset + storage report to a user-selected folder | Export Report |

## Detailed-specification features
Parameters panel with validation, Calculation module, threaded Block-level and File-level
simulation, parity cost (real XOR for RAID 5, XOR + Reed-Solomon for RAID 6), disk failure +
rebuild with byte-for-byte verification, DataFrame of runs with summary stats, bar / line /
pie charts, tabs (Calculations, Simulation, Graph, Data), Save Log, Reset, Help menu.

`Export Report` creates a folder with `RAID_Report.csv`, `Summary.txt`, `plot_1..5.png`,
`config.json`, `cleaned_dataset.csv`, `storage_report.csv`.

## Design notes
* MB = 10^6 bytes. Default IO size for the formulas is 4 KB (gives Scenario A: 2 ms, ~7.1 ms, ~140 IOPS).
* RAID 1 = n-way mirror (usable = one disk). RAID 10 = mirrored pairs (usable = n/2 disks).
* Minimum disks: RAID 0/1: 2, RAID 5: 3, RAID 6/10: 4 (RAID 10 needs an even number).
* One I/O costs `time.sleep(service_time)` where service time = seek + rotational latency + transfer time of the strip.
* Simulation only writes inside a temporary folder; it never touches real disks.

## Tests
```
python -m unittest discover -s tests -v
```
Covers: calculation sanity (Scenario A), striping (100 blocks / 2 disks -> 50 each), no orphan threads,
rebuild correctness (RAID 5 / 6 / 1 / 10, byte-for-byte), export integrity, cleaning, file-level mode.

## Structure
```
run.py  requirements.txt  README.md
modules/ raid_calculations.py raid_simulation.py data_analysis.py visualization.py data_cleaning.py
data/    sample_dataset.csv (1000 rows)  sample_dataset_large.csv (12,000 rows)  sample_log.txt
reports/ (exported reports)    docs/ (project_documentation.pdf goes here)    tests/
```
