"""系统监控采集：CPU / 内存 / 硬盘 / 显卡（NVIDIA + AMD）/ 系统信息。

全部只读；GPU 工具缺失时优雅降级为空列表。
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re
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


def _lact() -> dict | None:
    """经 LACT 守护进程读取 AMD GPU 调校状态；lact 未安装时返回 None。

    lactd 未运行时仍返回 dict（daemon 字段非 active，其余为 None），前端据此降级显示。
    """
    if not shutil.which("lact"):
        return None
    daemon = (_run(["systemctl", "is-active", "lactd"], timeout=3.0) or "").strip() or "unknown"
    out = _run(["lact", "cli", "-g", "0", "stats"], timeout=5.0) or ""

    def rx(pattern: str) -> str | None:
        m = re.search(pattern, out)
        return m.group(1).strip() if m else None

    fan = re.search(r"Fan Speed:\s*(\d+(?:\.\d+)?)\s*%\s*\((\d+)\s*RPM\)", out)
    return {
        "daemon": daemon,
        "fan_pct": _num(fan.group(1)) if fan else None,
        "fan_rpm": _num(fan.group(2)) if fan else None,
        "fan_mode": rx(r"Fan Control Mode:\s*(.+)"),
        "gpu_clock_mhz": _num(rx(r"GPU Clockspeed:\s*(\d+)")),
        "vram_clock_mhz": _num(rx(r"VRAM Clockspeed:\s*(\d+)")),
        "throttling": rx(r"Throttling:\s*(\w+)"),
        "zero_rpm": _amdgpu_zero_rpm(),
    }


def _amdgpu_zero_rpm() -> dict | None:
    """读 amdgpu 驱动的零转速停转设置（PMFW 固件功能，可读无需 root）。

    该功能开启时低于阈值直接停转，风扇曲线不参与运算——是"低温时风扇不转"的
    常见根因。sysfs 路径随枚举顺序变化，故用 glob 定位。
    """
    for path in glob.glob("/sys/class/drm/card*/device/gpu_od/fan_ctrl/fan_zero_rpm_enable"):
        try:
            lines = Path(path).read_text().splitlines()
        except OSError:
            continue
        # 形如 "FAN_ZERO_RPM_ENABLE:\n1\nOD_RANGE:\nZERO_RPM_ENABLE: 0 1"
        val = next((ln.strip() for ln in lines[1:] if ln.strip().isdigit()), None)
        if val is not None:
            return {"enabled": val == "1"}
    return None


def _block_model(disk: str) -> str | None:
    """读物理盘型号：/sys/block/<disk>/device/model（NVMe 同路径）。"""
    try:
        m = Path(f"/sys/block/{disk}/device/model").read_text().strip()
        if m:
            return m
    except OSError:
        pass
    return None


def _hwmon_disk_temps() -> dict[str, float]:
    """NVMe/SATA 盘温度：{整盘名: Composite °C}。读 hwmon temp1_input，无特权。

    hwmon 的 name 为 nvme（NVMe）或 drivetemp（SATA SMART 温度）；
    device 符号链接指向控制器（.../nvme/nvme1），需经 /sys/block/<ctrl>n* 映射到命名空间盘。
    """
    temps: dict[str, float] = {}
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            hname = Path(f"{h}/name").read_text().strip()
        except OSError:
            continue
        if hname not in ("nvme", "drivetemp"):
            continue
        wholes: list[str] = []
        dev = os.path.realpath(f"{h}/device")
        for comp in reversed(Path(dev).parts):
            if Path(f"/sys/block/{comp}").is_dir():
                wholes.append(comp)
            elif re.fullmatch(r"nvme\d+", comp):
                wholes.extend(os.path.basename(p)
                              for p in glob.glob(f"/sys/block/{comp}n[0-9]*"))
            if wholes:
                break
        try:
            t = _num(Path(f"{h}/temp1_input").read_text())
        except OSError:
            continue
        if t is None:
            continue
        t = t / 1000.0   # hwmon 单位是毫摄氏度
        for w in wholes:
            temps[w] = t
    return temps


_SMART: dict = {"ts": 0.0, "data": {}}
_SMART_TTL = 60.0


def _disk_smart() -> dict[str, dict]:
    """NVMe SMART 寿命数据：{整盘名: {...}}。需 sudo -n nvme-cli，缓存 60s，失败返回空。"""
    now = time.time()
    if now - _SMART["ts"] < _SMART_TTL:
        return _SMART["data"]
    out: dict[str, dict] = {}
    if shutil.which("nvme"):
        for ctrl_dev in sorted(glob.glob("/dev/nvme[0-9]*")):
            if not re.fullmatch(r"/dev/nvme\d+", ctrl_dev):
                continue
            raw = _run(["sudo", "-n", "nvme", "smart-log", ctrl_dev,
                        "-o", "json"], timeout=5.0)
            if not raw:
                continue
            try:
                j = json.loads(raw)
            except json.JSONDecodeError:
                continue
            info = {
                # nvme-cli JSON 键与文本输出不同：percent_used / avail_spare
                "used_pct": _num(j.get("percent_used", j.get("percentage_used"))),
                "spare_pct": _num(j.get("avail_spare", j.get("available_spare"))),
                "power_on_hours": _num(j.get("power_on_hours")),
                "media_errors": _num(j.get("media_errors")),
            }
            cname = os.path.basename(ctrl_dev)
            for ns in sorted(glob.glob(f"/sys/block/{cname}n[0-9]*")):
                out[os.path.basename(ns)] = info
    _SMART["ts"] = now
    _SMART["data"] = out
    return out


def _resolve_whole(name: str) -> str | None:
    """把分区/LVM/loop 名解析到 /sys/block 下的整盘名。"""
    if Path(f"/sys/block/{name}").is_dir():
        return name
    cands: list[str] = []
    if "p" in name:                       # nvme0n1p3 / mmcblk0p1 -> 去掉最后一段
        cands.append(name.rsplit("p", 1)[0])
    i = len(name)                          # sda3 / vda1 -> 去掉尾部数字
    while i > 0 and name[i - 1].isdigit():
        i -= 1
    cands.append(name[:i])
    for c in cands:
        if c and Path(f"/sys/block/{c}").is_dir():
            return c
    return None


def _disk_models(device: str) -> list[dict]:
    """挂载点设备 -> 底层物理盘列表（穿透 LVM/分区/加密层），含温度与 SMART 寿命。"""
    temps = _hwmon_disk_temps()
    smart = _disk_smart()
    start = os.path.basename(os.path.realpath(device))
    out: list[dict] = []
    seen: set[str] = set()
    stack = [start]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        slaves = f"/sys/block/{name}/slaves"   # LVM/dm/raid 的从属盘
        if Path(slaves).is_dir():
            try:
                stack.extend(p.name for p in Path(slaves).iterdir())
            except OSError:
                pass
            continue
        whole = _resolve_whole(name)
        if whole:
            m = _block_model(whole)
            if m and any(d["model"] == m for d in out):
                continue
            out.append({"name": whole, "model": m,
                        "temp_c": temps.get(whole), "smart": smart.get(whole)})
    return out


UPS_NAME = os.environ.get("PANEL_UPS", "ftups@localhost")


def _ups() -> dict | None:
    """经 NUT 的 upsc 读取 UPS 状态；upsd 不可达时返回 None（面板显示不可用）。"""
    if not shutil.which("upsc"):
        return None
    out = _run(["upsc", UPS_NAME], timeout=3.0)
    if not out:
        return None
    kv: dict[str, str] = {}
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kv[k.strip()] = v.strip()
    status = kv.get("ups.status")
    if not status:
        return None
    return {
        "status": status,
        "model": kv.get("device.model"),
        "type": kv.get("ups.type"),
        "charge_pct": _num(kv.get("battery.charge")),
        "runtime_s": _num(kv.get("battery.runtime")),
        "input_v": _num(kv.get("input.voltage")),
        "output_v": _num(kv.get("output.voltage")),
        "load_pct": _num(kv.get("ups.load")),
        "temp_c": _num(kv.get("ups.temperature")),
    }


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
            "phys": _disk_models(p.device),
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
        "lact": _lact(),
        "ups": _ups(),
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
