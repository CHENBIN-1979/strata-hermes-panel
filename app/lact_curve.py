"""LACT 风扇曲线读写：直接编辑 /etc/lact/config.yaml。

lactd 守护进程按 apply_settings_timer（本机 5 秒）监视该文件并自动应用，
无需重启任何服务。LACT 对 RDNA3 的硬性限制：恰好 5 个点、温度递增、
转速不得递减（否则 LACT 报 "fan curve speeds must be in increasing order"）。
曲线锚点由固件按结温（junction）评估，非壳温。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

CONFIG_PATH = "/etc/lact/config.yaml"
BACKUP_PREFIX = CONFIG_PATH + ".bak-panel."
BACKUP_KEEP = 5


def _load() -> dict:
    return yaml.safe_load(Path(CONFIG_PATH).read_text()) or {}


def _gpu_entry(cfg: dict):
    gpus = cfg.get("gpus") or {}
    if not gpus:
        raise ValueError("LACT 配置中没有 GPU 条目")
    key = next(iter(gpus))
    return key, gpus[key]


def get_curve() -> dict:
    cfg = _load()
    key, entry = _gpu_entry(cfg)
    fcs = entry.get("fan_control_settings") or {}
    curve = fcs.get("curve") or {}
    pmfw = entry.get("pmfw_options") or {}
    return {
        "gpu": key,
        "enabled": bool(entry.get("fan_control_enabled")),
        "mode": fcs.get("mode"),
        "power_cap": entry.get("power_cap"),
        "apply_timer_s": cfg.get("apply_settings_timer"),
        "curve": [[int(t), round(float(s) * 100)] for t, s in sorted(curve.items())],
        # 零转速停转：PMFW 固件功能。开启时低于阈值直接停转，风扇曲线不参与。
        "zero_rpm": bool(pmfw.get("zero_rpm", True)),
        "zero_rpm_threshold": int(pmfw.get("zero_rpm_threshold", 50)),
    }


def validate(curve) -> str | None:
    """返回 None 表示合法，否则返回中文错误说明。"""
    if not isinstance(curve, list) or len(curve) != 5:
        return "曲线必须恰好 5 个点（LACT 对 RDNA3 的限制）"
    temps: list[float] = []
    pcts: list[float] = []
    for i, p in enumerate(curve, 1):
        try:
            t, v = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            return f"第 {i} 点格式错误：需要 [温度°C, 转速%]"
        if not 25 <= t <= 100:
            return f"第 {i} 点温度须在 25~100°C 之间（当前 {t}）"
        if not 15 <= v <= 100:
            return f"第 {i} 点转速须在 15~100% 之间（当前 {v}）"
        temps.append(t)
        pcts.append(v)
    for i in range(1, 5):
        if temps[i] <= temps[i - 1]:
            return f"第 {i + 1} 点温度（{temps[i]}°C）必须高于第 {i} 点（{temps[i - 1]}°C）"
    for i in range(1, 5):
        if pcts[i] < pcts[i - 1]:
            return (f"第 {i + 1} 点转速（{pcts[i]:g}%）低于第 {i} 点（{pcts[i - 1]:g}%），"
                    "LACT 会拒绝——转速不得递减")
    return None


def _backup() -> None:
    """轮转备份：.1 最新，保留 BACKUP_KEEP 份。"""
    for i in range(BACKUP_KEEP - 1, 0, -1):
        subprocess.run(["sudo", "-n", "mv",
                        f"{BACKUP_PREFIX}{i}", f"{BACKUP_PREFIX}{i + 1}"],
                       capture_output=True)
    subprocess.run(["sudo", "-n", "cp", CONFIG_PATH, f"{BACKUP_PREFIX}1"],
                   check=True, capture_output=True)


def validate_zero_rpm(zero_rpm, threshold) -> str | None:
    """零转速停转参数校验。返回 None 表示合法。"""
    if not isinstance(zero_rpm, bool):
        return "零转速停转必须是布尔值"
    try:
        t = int(threshold)
    except (TypeError, ValueError):
        return "零转速阈值必须是整数"
    if not 25 <= t <= 100:
        return f"零转速阈值须在 25~100°C 之间（当前 {t}）"
    return None


def save_curve(curve, zero_rpm=None, zero_rpm_threshold=None) -> dict:
    err = validate(curve)
    if err:
        raise ValueError(err)
    cfg = _load()
    key, entry = _gpu_entry(cfg)
    fcs = entry.setdefault("fan_control_settings", {})
    fcs["mode"] = "curve"
    fcs["curve"] = {int(t): round(v / 100, 2) for t, v in curve}
    pmfw = entry.setdefault("pmfw_options", {})
    if zero_rpm is not None or zero_rpm_threshold is not None:
        cur_enabled = bool(pmfw.get("zero_rpm", True))
        cur_threshold = int(pmfw.get("zero_rpm_threshold", 50))
        new_enabled = cur_enabled if zero_rpm is None else bool(zero_rpm)
        new_threshold = cur_threshold if zero_rpm_threshold is None else int(zero_rpm_threshold)
        zerr = validate_zero_rpm(new_enabled, new_threshold)
        if zerr:
            raise ValueError(zerr)
        pmfw["zero_rpm"] = new_enabled
        pmfw["zero_rpm_threshold"] = new_threshold
    text = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False)
    _backup()
    subprocess.run(["sudo", "-n", "tee", CONFIG_PATH],
                   input=text, text=True, check=True, capture_output=True)
    return {
        "gpu": key,
        "curve": [[t, round(v * 100)] for t, v in sorted(fcs["curve"].items())],
        "zero_rpm": bool(pmfw.get("zero_rpm", True)),
        "zero_rpm_threshold": int(pmfw.get("zero_rpm_threshold", 50)),
    }
