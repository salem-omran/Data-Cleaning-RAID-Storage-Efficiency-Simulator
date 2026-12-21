"""RAID calculation module (no GUI).

All formulas used by the project live here so they can be tested and shown
in the report. Units: ms = milliseconds, MB = 10^6 bytes, GB = capacity unit.
"""
import math

RAID_LEVELS = ["RAID 0", "RAID 1", "RAID 5", "RAID 6", "RAID 10"]
MIN_DISKS = {"RAID 0": 2, "RAID 1": 2, "RAID 5": 3, "RAID 6": 4, "RAID 10": 4}
WRITE_PENALTY = {"RAID 0": 1, "RAID 1": 2, "RAID 5": 4, "RAID 6": 6, "RAID 10": 2}


def normalize_level(raid_level):
    """Accept 'RAID 5', 'raid5', '5' ... and return the canonical 'RAID 5'."""
    text = str(raid_level).upper().replace("RAID", "").strip()
    name = "RAID " + text
    if name not in RAID_LEVELS:
        raise ValueError(f"Unknown RAID level: {raid_level!r}")
    return name


def validate_disks(num_disks, raid_level):
    """Raise ValueError if the disk count is not valid for the RAID level."""
    level = normalize_level(raid_level)
    if int(num_disks) != num_disks or num_disks < MIN_DISKS[level]:
        raise ValueError(f"{level} needs at least {MIN_DISKS[level]} disks.")
    if level == "RAID 10" and num_disks % 2 != 0:
        raise ValueError("RAID 10 needs an even number of disks.")
    return level


def rotational_latency_ms(rpm):
    """Average rotational latency = half a rotation = 0.5 * 60000 / RPM."""
    if rpm <= 0:
        raise ValueError("RPM must be positive.")
    return 0.5 * 60000.0 / rpm


def transfer_time_ms(io_size_bytes, transfer_rate_MBps):
    """Transfer time = IO size / transfer rate (converted to ms)."""
    if io_size_bytes <= 0 or transfer_rate_MBps <= 0:
        raise ValueError("IO size and transfer rate must be positive.")
    return io_size_bytes / (transfer_rate_MBps * 1e6) * 1000.0


def service_time_ms(seek_ms, rpm, io_size_bytes, transfer_rate_MBps):
    """Service time = seek + rotational latency + transfer time."""
    if seek_ms < 0:
        raise ValueError("Seek time cannot be negative.")
    return (seek_ms + rotational_latency_ms(rpm)
            + transfer_time_ms(io_size_bytes, transfer_rate_MBps))


def iops_from_service_time(service_time):
    """IOPS of one physical disk = 1000 / service time (ms)."""
    if service_time <= 0:
        raise ValueError("Service time must be positive.")
    return 1000.0 / service_time


def write_penalty(raid_level):
    """Number of back-end I/Os caused by one front-end write."""
    return WRITE_PENALTY[normalize_level(raid_level)]


def disk_load(total_iops, read_ratio, write_ratio, raid_level):
    """Disk load = reads + writes * write_penalty (ratios are 0..1)."""
    if total_iops < 0:
        raise ValueError("Total IOPS cannot be negative.")
    if abs(read_ratio + write_ratio - 1.0) > 1e-9:
        raise ValueError("Read ratio + write ratio must equal 1.")
    return (total_iops * read_ratio
            + total_iops * write_ratio * write_penalty(raid_level))


def usable_capacity_gb(num_disks, disk_size_gb, raid_level):
    """Usable capacity after RAID overhead.

    RAID 0: n*s | RAID 1 (n-way mirror): s | RAID 5: (n-1)*s
    RAID 6: (n-2)*s | RAID 10: (n/2)*s
    """
    level = validate_disks(num_disks, raid_level)
    if level == "RAID 0":
        return num_disks * disk_size_gb
    if level == "RAID 1":
        return disk_size_gb
    if level == "RAID 5":
        return (num_disks - 1) * disk_size_gb
    if level == "RAID 6":
        return (num_disks - 2) * disk_size_gb
    return (num_disks // 2) * disk_size_gb


def raw_capacity_gb(num_disks, disk_size_gb):
    return num_disks * disk_size_gb


def redundancy_percent(num_disks, raid_level):
    """Share of raw capacity spent on parity/mirroring, in percent."""
    usable = usable_capacity_gb(num_disks, 1.0, raid_level)
    return (1.0 - usable / num_disks) * 100.0


def disks_for_capacity(required_gb, disk_size_gb, raid_level=None):
    """Disks needed to hold required_gb (RAID-aware if raid_level is given)."""
    if required_gb < 0 or disk_size_gb <= 0:
        raise ValueError("Invalid capacity values.")
    if raid_level is None:
        return max(1, math.ceil(required_gb / disk_size_gb))
    level = normalize_level(raid_level)
    n = MIN_DISKS[level]
    while True:
        if level == "RAID 10" and n % 2:
            n += 1
        if usable_capacity_gb(n, disk_size_gb, level) >= required_gb:
            return n
        n += 1


def disks_for_performance(required_iops, iops_per_disk):
    """Disks needed so that the disk load can be served."""
    if iops_per_disk <= 0:
        raise ValueError("IOPS per disk must be positive.")
    return max(1, math.ceil(required_iops / iops_per_disk))


def capacity_breakdown(num_disks, disk_size_gb, raid_level):
    """Usable / parity / mirror capacity (GB) for the pie chart."""
    level = validate_disks(num_disks, raid_level)
    raw = raw_capacity_gb(num_disks, disk_size_gb)
    usable = usable_capacity_gb(num_disks, disk_size_gb, level)
    overhead = raw - usable
    parity = overhead if level in ("RAID 5", "RAID 6") else 0.0
    mirror = overhead if level in ("RAID 1", "RAID 10") else 0.0
    return {"Usable": usable, "Parity": parity, "Mirror": mirror}
