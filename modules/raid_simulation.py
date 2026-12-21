"""Threaded RAID simulation module.

Each simulated "disk" is a folder (disk0, disk1, ...) holding chunk files.
One Python thread serves each disk (a disk handles one I/O at a time, disks
work in parallel). An I/O costs ``time.sleep(service_time_ms / 1000)``.

* RAID 0  : striping.
* RAID 1  : every block is mirrored on all disks.
* RAID 5  : striping + rotating XOR parity (P).
* RAID 6  : striping + rotating P (XOR) and Q (Reed-Solomon over GF(256)).
* RAID 10 : mirrored pairs, striped across the pairs.
"""
import hashlib
import math
import os
import shutil
import threading
import time

import numpy as np

from .raid_calculations import normalize_level, validate_disks

# ----------------------------------------------------------------- GF(256)
def _build_gf():
    exp = np.zeros(512, dtype=np.uint8)
    log = np.zeros(256, dtype=np.int32)
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    exp[255:510] = exp[0:255]
    mul = np.zeros((256, 256), dtype=np.uint8)
    for c in range(1, 256):
        mul[c, 1:] = exp[log[1:] + log[c]]
    return exp, mul


_EXP, _MUL = _build_gf()


def xor_blocks(blocks, size):
    """Byte-wise XOR of equal-size blocks (zero block if the list is empty)."""
    acc = np.zeros(size, dtype=np.uint8)
    for b in blocks:
        acc ^= np.frombuffer(b, dtype=np.uint8)
    return acc.tobytes()


def q_parity(blocks_by_slot, size):
    """RAID 6 Q parity: XOR of g^slot * block over GF(256)."""
    acc = np.zeros(size, dtype=np.uint8)
    for slot, b in blocks_by_slot:
        acc ^= _MUL[int(_EXP[slot % 255])][np.frombuffer(b, dtype=np.uint8)]
    return acc.tobytes()


# ------------------------------------------------------------ data helpers
def split_into_blocks(data, strip_size_kb):
    """Cut bytes into equal blocks of strip_size_kb (last one zero-padded)."""
    size = int(strip_size_kb * 1024)
    if size <= 0:
        raise ValueError("Strip size must be positive.")
    blocks = [data[i:i + size] for i in range(0, len(data), size)] or [b""]
    blocks[-1] = blocks[-1].ljust(size, b"\0")
    return blocks


def create_virtual_disks(num_disks, base_path):
    """Create (or empty) N folders that represent the disks; return their paths."""
    os.makedirs(base_path, exist_ok=True)
    paths = []
    for d in range(num_disks):
        p = os.path.join(base_path, f"disk{d}")
        if os.path.isdir(p):
            shutil.rmtree(p)
        os.makedirs(p)
        paths.append(p)
    return paths


def simulate_failure(base_path, disk_id):
    """Simulate a disk failure by deleting that disk's folder."""
    p = os.path.join(base_path, f"disk{disk_id}")
    if not os.path.isdir(p):
        raise FileNotFoundError(f"Disk {disk_id} does not exist (or already failed).")
    shutil.rmtree(p)


# ----------------------------------------------------------------- layout
def strip_data_to_disks(data_blocks, num_disks, strip_size_kb, raid_level="RAID 0"):
    """Return the mapping {disk_id: [entry, ...]} for the chosen RAID level.

    ``data_blocks`` is a list of blocks (or just the number of blocks).
    Entry keys: file, role (data/mirror/P/Q), stripe, slot, block, data_blocks.
    """
    level = validate_disks(num_disks, raid_level)
    nb = data_blocks if isinstance(data_blocks, int) else len(data_blocks)
    n = num_disks
    mapping = {d: [] for d in range(n)}

    def add(disk, file, role, stripe, slot=None, block=None, blocks=None):
        mapping[disk].append({"file": file, "role": role, "stripe": stripe,
                            "slot": slot, "block": block, "data_blocks": blocks})

    if level == "RAID 0":
        for b in range(nb):
            add(b % n, f"blk{b}.bin", "data", b // n, b % n, b)
    elif level == "RAID 1":
        for b in range(nb):
            for d in range(n):
                add(d, f"blk{b}.bin", "data" if d == 0 else "mirror", b, 0, b)
    elif level == "RAID 10":
        pairs = n // 2
        for b in range(nb):
            pr = b % pairs
            add(2 * pr, f"blk{b}.bin", "data", b // pairs, 0, b)
            add(2 * pr + 1, f"blk{b}.bin", "mirror", b // pairs, 0, b)
    else:  # RAID 5 / RAID 6
        parity_count = 1 if level == "RAID 5" else 2
        k = n - parity_count
        for s in range(math.ceil(nb / k)):
            p = (n - 1 - s) % n
            q = (p + 1) % n if parity_count == 2 else None
            data_disks = [d for d in range(n) if d != p and d != q]
            ids = [s * k + i for i in range(k) if s * k + i < nb]
            for slot, b in enumerate(ids):
                add(data_disks[slot], f"s{s}_d{slot}.bin", "data", s, slot, b)
            add(p, f"s{s}_P.bin", "P", s, None, None, ids)
            if q is not None:
                add(q, f"s{s}_Q.bin", "Q", s, None, None, ids)
    return mapping


# ----------------------------------------------------------- block writes
def simulate_write(disk_id, block, service_time_ms, disk_path=None, filename=None):
    """Thread target: model the disk service time, then store the block."""
    time.sleep(service_time_ms / 1000.0)
    if disk_path is not None and block is not None and filename:
        with open(os.path.join(disk_path, filename), "wb") as fh:
            fh.write(block)


def _payload(entry, data_blocks, size):
    """Bytes to store for an entry (computes parity for P/Q entries)."""
    role = entry["role"]
    if role in ("data", "mirror"):
        return data_blocks[entry["block"]]
    ids = entry["data_blocks"]
    if role == "P":
        return xor_blocks([data_blocks[b] for b in ids], size)
    return q_parity([(i, data_blocks[b]) for i, b in enumerate(ids)], size)


def _hash_tree(base_path, num_disks):
    out = {}
    for d in range(num_disks):
        dp = os.path.join(base_path, f"disk{d}")
        for name in sorted(os.listdir(dp)):
            with open(os.path.join(dp, name), "rb") as fh:
                out[f"disk{d}/{name}"] = hashlib.sha256(fh.read()).hexdigest()
    return out


def run_simulation(num_disks, strip_map, service_time_ms, simulate_parity=False,
                   data_blocks=None, base_path=None, strip_size_kb=64,
                   progress_cb=None, log_cb=None):
    """Run the threaded block-level simulation and measure it.

    With ``data_blocks`` + ``base_path`` real chunk files (and real parity) are
    written. Without them only the timing is simulated; ``simulate_parity``
    then adds a modelled CPU cost for every parity block.
    Returns a dict with TotalTime_s, IOPS_effective, Throughput_MBps, ...
    """
    size = int(strip_size_kb * 1024)
    disk_paths = create_virtual_disks(num_disks, base_path) if base_path else [None] * num_disks
    total_ios = sum(len(v) for v in strip_map.values())
    unique_blocks = {e["block"] for v in strip_map.values() for e in v if e["block"] is not None}
    lock = threading.Lock()
    state = {"done": 0}
    errors = []
    step = max(1, total_ios // 50)
    real = data_blocks is not None and base_path is not None
    parity_cost_s = 0.0001 * strip_size_kb  # modelled CPU cost per parity block

    def worker(d):
        try:
            for e in strip_map[d]:
                is_parity = e["role"] in ("P", "Q")
                block = _payload(e, data_blocks, size) if real else None
                if is_parity and not real and simulate_parity:
                    time.sleep(parity_cost_s)
                simulate_write(d, block, service_time_ms, disk_paths[d], e["file"])
                with lock:
                    state["done"] += 1
                    done = state["done"]
                if done % step == 0 or done == total_ios:
                    if progress_cb:
                        progress_cb(done, total_ios)
                    if log_cb:
                        kind = "parity" if is_parity else "block"
                        log_cb(f"Writing {kind} {done}/{total_ios} to Disk{d}")
        except Exception as exc:  # reported after join
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(d,), name=f"disk-{d}") for d in range(num_disks)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    total_time = max(time.perf_counter() - t0, 1e-9)
    if errors:
        raise errors[0]
    data_mb = len(unique_blocks) * strip_size_kb / 1024.0
    result = {
        "TotalTime_s": total_time,
        "TotalIOs": total_ios,
        "TotalBlocks": len(unique_blocks),
        "IOPS_effective": total_ios / total_time,
        "Throughput_MBps": data_mb / total_time,
        "DataMB": data_mb,
        "manifest": _hash_tree(base_path, num_disks) if real else None,
    }
    return result


# ---------------------------------------------------------------- rebuild
def _stripe_index(mapping):
    idx = {}
    for d, entries in mapping.items():
        for e in entries:
            s = idx.setdefault(e["stripe"], {"data": {}, "P": None, "Q": None})
            if e["role"] == "data":
                s["data"][e["slot"]] = (d, e["file"])
            elif e["role"] in ("P", "Q"):
                s[e["role"]] = (d, e["file"])
    return idx


def _read(base_path, disk, filename):
    with open(os.path.join(base_path, f"disk{disk}", filename), "rb") as fh:
        return fh.read()


def simulate_rebuild(failed_disk_id, parity_map, service_time_ms, base_path=None,
                     raid_level="RAID 5", strip_size_kb=64, manifest=None,
                     progress_cb=None, log_cb=None):
    """Rebuild a failed disk (folder deleted) from the surviving disks.

    Returns {RebuildTime_s, success, blocks_rebuilt, message}.
    """
    level = normalize_level(raid_level)
    entries = parity_map[failed_disk_id]
    if level == "RAID 0":
        return {"RebuildTime_s": 0.0, "success": False, "blocks_rebuilt": 0,
                "message": "RAID 0 has no redundancy - data cannot be recovered."}
    size = int(strip_size_kb * 1024)
    idx = _stripe_index(parity_map)
    mirrors = {}
    for d, es in parity_map.items():
        for e in es:
            if e["block"] is not None and level in ("RAID 1", "RAID 10"):
                mirrors.setdefault(e["block"], []).append((d, e["file"]))
    disk_dir = os.path.join(base_path, f"disk{failed_disk_id}") if base_path else None
    if disk_dir:
        os.makedirs(disk_dir, exist_ok=True)
    t0 = time.perf_counter()
    rebuilt = 0
    try:
        for e in entries:
            time.sleep(2 * service_time_ms / 1000.0)  # read survivors + write spare
            if base_path:
                role = e["role"]
                if level in ("RAID 1", "RAID 10"):
                    src = [x for x in mirrors[e["block"]] if x[0] != failed_disk_id][0]
                    block = _read(base_path, *src)
                else:
                    st = idx[e["stripe"]]
                    slots = {s: _read(base_path, *loc) for s, loc in st["data"].items()
                             if not (role == "data" and s == e["slot"])}
                    if role == "data":
                        p = _read(base_path, *st["P"])
                        block = xor_blocks(list(slots.values()) + [p], size)
                    elif role == "P":
                        block = xor_blocks(list(slots.values()), size)
                    else:
                        block = q_parity(sorted(slots.items()), size)
                with open(os.path.join(disk_dir, e["file"]), "wb") as fh:
                    fh.write(block)
            rebuilt += 1
            if progress_cb:
                progress_cb(rebuilt, len(entries))
            if log_cb and (rebuilt % max(1, len(entries) // 20) == 0 or rebuilt == len(entries)):
                log_cb(f"Rebuilding Disk{failed_disk_id}: {rebuilt}/{len(entries)} blocks")
    except (FileNotFoundError, KeyError, IndexError) as exc:
        return {"RebuildTime_s": time.perf_counter() - t0, "success": False,
                "blocks_rebuilt": rebuilt,
                "message": f"Rebuild failed: another disk is missing ({exc})."}
    elapsed = time.perf_counter() - t0
    ok, msg = True, "Rebuild finished."
    if base_path and manifest:
        bad = 0
        for e in entries:
            digest = hashlib.sha256(_read(base_path, failed_disk_id, e["file"])).hexdigest()
            if digest != manifest.get(f"disk{failed_disk_id}/{e['file']}"):
                bad += 1
        ok = bad == 0
        msg = ("Recovery verified: all rebuilt blocks match the originals."
               if ok else f"Recovery FAILED: {bad} block(s) differ from the originals.")
    return {"RebuildTime_s": elapsed, "success": ok, "blocks_rebuilt": rebuilt, "message": msg}


# -------------------------------------------------------- file-level mode
def run_file_level_simulation(files, num_disks, base_path, raid_level="RAID 0",
                              progress_cb=None, log_cb=None):
    """Copy real files across the virtual disks and time it (file-level mode).

    RAID 0 round-robin, RAID 1 full mirror, RAID 10 mirrored pairs,
    RAID 5/6 groups of files + XOR (P) / Reed-Solomon (Q) parity files.
    """
    level = validate_disks(num_disks, raid_level)
    if not files:
        raise ValueError("No files loaded for the file-level simulation.")
    disk_paths = create_virtual_disks(num_disks, base_path)
    jobs = {d: [] for d in range(num_disks)}   # disk -> [(kind, src_or_bytes, name)]
    n = num_disks
    if level == "RAID 0":
        for i, f in enumerate(files):
            jobs[i % n].append(("copy", f, os.path.basename(f)))
    elif level == "RAID 1":
        for f in files:
            for d in range(n):
                jobs[d].append(("copy", f, os.path.basename(f)))
    elif level == "RAID 10":
        pairs = n // 2
        for i, f in enumerate(files):
            for d in (2 * (i % pairs), 2 * (i % pairs) + 1):
                jobs[d].append(("copy", f, os.path.basename(f)))
    else:
        pc = 1 if level == "RAID 5" else 2
        k = n - pc
        for g in range(math.ceil(len(files) / k)):
            group = files[g * k:(g + 1) * k]
            p = (n - 1 - g) % n
            q = (p + 1) % n if pc == 2 else None
            dd = [d for d in range(n) if d != p and d != q]
            for slot, f in enumerate(group):
                jobs[dd[slot]].append(("copy", f, os.path.basename(f)))
            jobs[p].append(("P", group, f"group{g}_P.bin"))
            if q is not None:
                jobs[q].append(("Q", group, f"group{g}_Q.bin"))
    total = sum(len(v) for v in jobs.values())
    lock, state, errors = threading.Lock(), {"done": 0}, []

    def worker(d):
        try:
            for kind, src, name in jobs[d]:
                dst = os.path.join(disk_paths[d], name)
                if kind == "copy":
                    shutil.copyfile(src, dst)
                else:
                    datas = []
                    for f in src:
                        with open(f, "rb") as fh:
                            datas.append(fh.read())
                    size = max(len(b) for b in datas)
                    datas = [b.ljust(size, b"\0") for b in datas]
                    out = xor_blocks(datas, size) if kind == "P" else q_parity(list(enumerate(datas)), size)
                    with open(dst, "wb") as fh:
                        fh.write(out)
                with lock:
                    state["done"] += 1
                    done = state["done"]
                if progress_cb:
                    progress_cb(done, total)
                if log_cb:
                    log_cb(f"Copied {name} to Disk{d} ({done}/{total})")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(d,), name=f"disk-{d}") for d in range(n)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    total_time = max(time.perf_counter() - t0, 1e-9)
    if errors:
        raise errors[0]
    data_mb = sum(os.path.getsize(f) for f in files) / 1e6
    return {"TotalTime_s": total_time, "TotalIOs": total, "TotalBlocks": len(files),
            "IOPS_effective": total / total_time, "Throughput_MBps": data_mb / total_time,
            "DataMB": data_mb, "manifest": None}
