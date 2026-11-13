"""系统监控采集：CPU / 内存 / 硬盘 / 显卡（NVIDIA + AMD）/ 系统信息。

全部只读；GPU 工具缺失时优雅降级为空列表。
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess
import time
from pathlib import Path

import psutil

psutil.cpu_percent(interval=None)  # 预热，首次采样差值

_CACHE: dict = {"ts": 0.0, "data": None}
_LOCK = asyncio.Lock()
TTL = 2.0
_GOOD_FS = {"ext4", "ext3", "ext2", "xfs", "btrfs", "zfs", "f2fs", "ntfs", "exfat"}


def _cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "未知"


def _os_name() -> str:
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


CPU_MODEL = _cpu_model()
OS_NAME = _os_name()
BOOT_TIME = psutil.boot_time()


def _run(cmd: list[str], timeout: float = 8.0) -> str | None:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.stdout if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _nvidia() -> list[dict]:
    if not shutil.which("nvidia-smi"):
        return []
    out = _run(["nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,"
                            "temperature.gpu,power.draw",
                "--format=csv,noheader,nounits"])
    cards = []
    for line in (out or "").strip().splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) < 6:
            continue
        cards.append({
            "vendor": "NVIDIA",
            "name": f[0],
            "util_pct": _num(f[1]),
            "vram_used_mb": _num(f[2]),
            "vram_total_mb": _num(f[3]),
            "temp_c": _num(f[4]),
            "power_w": _num(f[5]),
        })
    return cards


def _amd() -> list[dict]:
    if not shutil.which("rocm-smi"):
        return []
    out = _run(["rocm-smi", "--showproductname", "--showuse",
                "--showmeminfo", "vram", "--showtemp", "--showpower", "--json"])
    try:
        data = json.loads(out or "")
    except json.JSONDecodeError:
        return []
    cards = []
    for card, d in data.items():
        if not isinstance(d, dict):
            continue

        def g(key):
            return _num(d.get(key))

        total = g("VRAM Total Memory (B)")
        used = g("VRAM Total Used Memory (B)")
        if used is None:
            used = g("VRAM Used Memory (B)")
        cards.append({
            "vendor": "AMD",
            "name": d.get("Card Series") or card,
            "util_pct": g("GPU use (%)"),
            "vram_used_mb": used / 1048576 if used is not None else None,
            "vram_total_mb": total / 1048576 if total is not None else None,
            "temp_c": g("Temperature (Sensor edge) (C)"),
            "temp_junction_c": g("Temperature (Sensor junction) (C)"),
            "temp_memory_c": g("Temperature (Sensor memory) (C)"),
            "power_w": g("Average Graphics Package Power (W)"),
        })
    return cards


def _disks() -> list[dict]:
    seen: set[str] = set()
    out = []
    for p in psutil.disk_partitions(all=False):
        if p.fstype not in _GOOD_FS or p.device in seen:
            continue
        if p.mountpoint.startswith(("/boot", "/snap")):
            continue
        seen.add(p.device)
        try:
            u = psutil.disk_usage(p.mountpoint)
        except OSError:
            continue
        out.append({
            "mount": p.mountpoint, "device": p.device, "fstype": p.fstype,
            "total": u.total, "used": u.used, "free": u.free, "percent": u.percent,
        })
    return out


def _collect_sync() -> dict:
    gpus = _nvidia() + _amd()
    vm = psutil.virtual_memory()
    sw = psutil.swap_memory()
    now = time.time()
    return {
        "ts": now,
        "cpu": {
            "model": CPU_MODEL,
            "cores": psutil.cpu_count(logical=True),
            "percent": psutil.cpu_percent(interval=None),
            "load": list(os.getloadavg()),
        },
        "memory": {
            "total": vm.total, "used": vm.used, "available": vm.available,
            "percent": vm.percent,
            "swap_total": sw.total, "swap_used": sw.used, "swap_percent": sw.percent,
        },
        "disks": _disks(),
        "gpus": gpus,
        "system": {
            "os": OS_NAME,
            "kernel": platform.release(),
            "hostname": socket.gethostname(),
            "arch": platform.machine(),
            "boot_time": BOOT_TIME,
            "uptime_s": now - BOOT_TIME,
        },
    }


async def collect() -> dict:
    async with _LOCK:
        if _CACHE["data"] is not None and time.time() - _CACHE["ts"] < TTL:
            return _CACHE["data"]
        data = await asyncio.to_thread(_collect_sync)
        _CACHE["ts"] = time.time()
        _CACHE["data"] = data
        return data
