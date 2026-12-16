"""服务注册表 + systemd 控制。

系统级服务（scope=system）通过 `sudo -n systemctl` 控制（需要 NOPASSWD sudoers）；
用户级服务（scope=user）通过 `systemctl --user` 控制。
状态读取一律用无特权的 `systemctl show`。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

import httpx

CONFIG_PATH = Path(os.environ.get(
    "PANEL_CONFIG", str(Path.home() / ".hermes-panel" / "services.json")))

DEFAULT_SERVICES = [
    {
        "id": "strata",
        "name": "Strata 推理引擎",
        "description": "Qwen3.8-Flash-Next IQ3_S · AMD RX 7900 XTX · 端口 8085",
        "scope": "system",
        "unit": "strata.service",
        "health_url": "http://127.0.0.1:8085/v1/models",
    },
    {
        "id": "hermes-gateway",
        "name": "Hermes Gateway",
        "description": "Hermes Agent 消息平台网关",
        "scope": "user",
        "unit": "hermes-gateway.service",
        "health_url": None,
    },
    {
        "id": "hermes-webui",
        "name": "Hermes WebUI",
        "description": "当前对话使用的 Web UI（nesquena/hermes-webui）· 端口 8787",
        "scope": "user",
        "unit": "hermes-webui.service",
        "health_url": "http://127.0.0.1:8787/health",
    },
]

ACTION_TIMEOUT = {"start": 320, "stop": 200, "restart": 400,
                  "enable": 60, "disable": 60,
                  "restart_on": 60, "restart_off": 60}
SHOW_PROPS = [
    "LoadState", "ActiveState", "SubState", "MainPID",
    "ExecMainStartTimestamp", "ExecMainStartTimestampUSec",
    "MemoryCurrent", "TasksCurrent", "NRestarts",
    "UnitFileState", "Restart",
]
PROBE_TTL = 2.0
_UINT64_MAX = 2**64 - 1

# 自动重启开关：以 drop-in 覆盖单元自身的 Restart=（daemon-reload 后即对
# 运行中的单元生效，且跨重启保留）。
DROPIN_NAME = "panel-autorestart.conf"
AUTORESTART_ON = ("[Service]\n# hermes-panel 自动重启开关：开\n"
                  "Restart=always\nRestartSec=5\n")
AUTORESTART_OFF = ("[Service]\n# hermes-panel 自动重启开关：关\n"
                   "Restart=no\n")


class BusyError(RuntimeError):
    """同一服务已有操作在进行。"""


# 自动发现：匹配 PANEL_AUTO_PATTERN 的 systemd 单元自动生成卡片（user+system
# 两级都扫）；services.json 里同 id 的条目优先（保留手写描述与端口探测）。
# 排除表 PANEL_AUTO_EXCLUDE 为逗号分隔的 id（面板自身必须排除）。
AUTO_PATTERN = re.compile(
    os.environ.get("PANEL_AUTO_PATTERN", r"^(hermes|strata|llama)"))
AUTO_EXCLUDE = {x.strip() for x in
                os.environ.get("PANEL_AUTO_EXCLUDE", "hermes-panel").split(",")
                if x.strip()}
DISCOVER_TTL = 5.0

_registry_cache: dict = {"mtime": None, "services": None}


def load_services() -> list[dict]:
    """按 mtime 缓存读取注册表；services.json 改后无需重启进程。"""
    try:
        mtime = CONFIG_PATH.stat().st_mtime
    except OSError:
        mtime = None
    c = _registry_cache
    if c["services"] is not None and c["mtime"] == mtime:
        return c["services"]
    loaded = None
    if mtime is not None:
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                loaded = data
        except (json.JSONDecodeError, OSError):
            pass
    if loaded is None:
        loaded = DEFAULT_SERVICES
    c["mtime"], c["services"] = mtime, loaded
    return loaded


_discover_cache: dict = {"ts": 0.0, "units": []}


def _match_auto(unit: str) -> bool:
    if "@" in unit or unit.startswith("app-"):
        return False
    sid = unit[: -len(".service")]
    return bool(AUTO_PATTERN.match(sid)) and sid not in AUTO_EXCLUDE


async def _run_text(cmd: list[str]) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 10)
        return out.decode(errors="replace")
    except Exception:  # noqa: BLE001
        return ""


async def _list_unit_files(scope: str) -> list[str]:
    base = ["systemctl", "--user"] if scope == "user" else ["systemctl"]
    out = await _run_text(base + ["list-unit-files", "--type=service",
                                  "--no-pager"])
    units = []
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0].endswith(".service") and _match_auto(parts[0]):
            units.append(parts[0])
    return units


async def discover() -> list[dict]:
    """枚举匹配模式的单元（Description 作卡片名），结果缓存 DISCOVER_TTL 秒。"""
    now = time.time()
    if now - _discover_cache["ts"] < DISCOVER_TTL:
        return _discover_cache["units"]
    scoped: list[tuple[str, str]] = []
    for scope in ("user", "system"):
        scoped += [(scope, u) for u in await _list_unit_files(scope)]
    descs = await asyncio.gather(*(
        _run_text((["systemctl", "--user"] if scope == "user" else ["systemctl"])
                  + ["show", unit, "-p", "Description", "--no-pager",
                     "--value"])
        for scope, unit in scoped))
    auto = []
    for (scope, unit), desc in zip(scoped, descs):
        sid = unit[: -len(".service")]
        auto.append({
            "id": sid,
            "name": desc.strip() or sid,
            "description": f"自动发现 · systemd {scope} 级单元",
            "scope": scope,
            "unit": unit,
            "health_url": None,
            "auto": True,
        })
    _discover_cache["ts"], _discover_cache["units"] = now, auto
    return auto


async def get_services() -> list[dict]:
    """注册表（手写条目优先）+ 自动发现的并集。"""
    registry = load_services()
    reg_ids = {s["id"] for s in registry}
    auto = [a for a in await discover() if a["id"] not in reg_ids]
    return registry + auto


JOBS: dict[str, dict] = {}
LOCKS: dict[str, asyncio.Lock] = {}
_probe_cache: dict[str, tuple[float, dict]] = {}


def _base_cmd(s: dict) -> list[str]:
    if s.get("scope") == "user":
        return ["systemctl", "--user"]
    return ["systemctl"]


async def _show(s: dict) -> dict:
    cmd = _base_cmd(s) + ["show", s["unit"], "--no-pager"] + \
        [f"-p{p}" for p in SHOW_PROPS]
    info: dict = {"error": None}
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), 10)
        if proc.returncode != 0:
            info["error"] = (err or out).decode(errors="replace").strip()[:300]
            return info
        for line in out.decode(errors="replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                info[k] = v
    except asyncio.TimeoutError:
        info["error"] = "systemctl show 超时"
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)
    return info


async def _probe(s: dict) -> dict:
    """端口健康探测：收到任何 HTTP 响应（含 401/404）都算进程在监听。"""
    url = s.get("health_url")
    if not url:
        return {"checked": False}
    now = time.time()
    cached = _probe_cache.get(s["id"])
    if cached and now - cached[0] < PROBE_TTL:
        return cached[1]
    result: dict
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(url)
        result = {"checked": True, "ok": True, "status": resp.status_code}
    except Exception as e:  # noqa: BLE001
        result = {"checked": True, "ok": False, "error": type(e).__name__}
    _probe_cache[s["id"]] = (now, result)
    return result


def _uptime_s(info: dict) -> float | None:
    if info.get("MainPID") in (None, "0", 0):
        return None
    # 首选微秒级 epoch 时间戳（不受时区缩写影响）
    usec = _int_or_none(info.get("ExecMainStartTimestampUSec"))
    if usec and usec > 0:
        return max(0.0, time.time() - usec / 1e6)
    ts = info.get("ExecMainStartTimestamp") or ""
    if not ts:
        return None
    try:
        # 形如 "Fri 2026-11-13 14:07:22 WIB"：去掉星期与末尾时区缩写
        parts = ts.split()
        if len(parts) >= 3:
            started = datetime.strptime(" ".join(parts[1:3]), "%Y-%m-%d %H:%M:%S")
            return max(0.0, (datetime.now() - started).total_seconds())
    except (ValueError, TypeError):
        pass
    return None


def _int_or_none(v) -> int | None:
    try:
        n = int(v)
        return None if n >= _UINT64_MAX else n
    except (TypeError, ValueError):
        return None


def _display_state(info: dict, probe: dict, job: dict | None) -> str:
    if job and job.get("state") == "running":
        return "working"
    if info.get("LoadState") == "not-found":
        return "notfound"
    active = info.get("ActiveState")
    if active == "active":
        if probe.get("checked") and not probe.get("ok"):
            return "starting"  # 进程已起、端口未就绪（如 Strata 冷启动）
        return "running"
    if active == "activating":
        return "starting"
    if active == "deactivating":
        return "stopping"
    if active == "failed":
        return "failed"
    if active == "inactive":
        return "stopped"
    return "unknown"


async def snapshot() -> list[dict]:
    current = await get_services()

    async def one(s: dict) -> dict:
        info, probe = await asyncio.gather(_show(s), _probe(s))
        job = JOBS.get(s["id"])
        ufs = info.get("UnitFileState") or ""
        restart = info.get("Restart") or ""
        return {
            "id": s["id"],
            "name": s.get("name", s["id"]),
            "description": s.get("description", ""),
            "scope": s.get("scope", "system"),
            "unit": s["unit"],
            "auto": bool(s.get("auto")),
            "health_url": s.get("health_url"),
            "load_state": info.get("LoadState"),
            "active_state": info.get("ActiveState"),
            "sub_state": info.get("SubState"),
            "pid": _int_or_none(info.get("MainPID")) or None,
            "uptime_s": _uptime_s(info),
            "memory_bytes": _int_or_none(info.get("MemoryCurrent")),
            "tasks": _int_or_none(info.get("TasksCurrent")),
            "n_restarts": _int_or_none(info.get("NRestarts")),
            "unit_file_state": ufs or None,
            "enabled": ufs.startswith("enabled") or ufs == "static",
            "restart_policy": restart or None,
            "auto_restart": bool(restart) and restart != "no",
            "health": probe,
            "display_state": _display_state(info, probe, job),
            "job": job,
            "show_error": info.get("error"),
        }

    entries = list(await asyncio.gather(*(one(s) for s in current)))
    # 单元文件已被删除（LoadState=not-found）的注册条目自动隐藏；
    # 单元装回来后卡片自动恢复。进行中的操作不隐藏，避免任务消失。
    return [e for e in entries
            if not (e["display_state"] == "notfound"
                    and not (e["job"] and e["job"]["state"] == "running"))]


def _dropin_path(s: dict) -> Path:
    if s.get("scope") == "user":
        return Path.home() / ".config" / "systemd" / "user" / \
            f'{s["unit"]}.d' / DROPIN_NAME
    return Path("/etc/systemd/system") / f'{s["unit"]}.d' / DROPIN_NAME


def _action_steps(s: dict, action: str) -> tuple[list, str]:
    """返回 ([(cmd, stdin_text|None), ...], 人类可读描述)。"""
    unit = s["unit"]
    sudo = s.get("scope") != "user"
    if action in ("start", "stop", "restart"):
        cmd = (["sudo", "-n"] if sudo else []) + _base_cmd(s) + [action, unit]
        return [(cmd, None)], " ".join(cmd)
    if action in ("enable", "disable"):
        cmd = (["sudo", "-n", "systemctl"] if sudo
               else ["systemctl", "--user"]) + [action, unit]
        return [(cmd, None)], " ".join(cmd)
    if action in ("restart_on", "restart_off"):
        content = AUTORESTART_ON if action == "restart_on" else AUTORESTART_OFF
        path = _dropin_path(s)
        if sudo:
            steps = [(["sudo", "-n", "install", "-d", str(path.parent)], None),
                     (["sudo", "-n", "tee", str(path)], content),
                     (["sudo", "-n", "systemctl", "daemon-reload"], None)]
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            steps = [(["tee", str(path)], content),
                     (["systemctl", "--user", "daemon-reload"], None)]
        label = "开" if action == "restart_on" else "关"
        return steps, f"写入 {path}（自动重启：{label}）+ daemon-reload"
    raise ValueError(f"未知操作: {action}")


async def request_action(sid: str, action: str) -> dict:
    s = next((x for x in await get_services() if x["id"] == sid), None)
    if s is None:
        raise KeyError(sid)
    if action not in ACTION_TIMEOUT:
        raise ValueError(f"不支持的操作: {action}")
    lock = LOCKS.setdefault(sid, asyncio.Lock())
    if lock.locked():
        raise BusyError(f"{s.get('name', sid)} 已有操作正在进行，请等待完成")
    # 同步持锁（不能等 create_task 调度后才加锁，否则并发请求会漏过检查）
    await lock.acquire()
    job = {
        "action": action,
        "state": "running",
        "started_at": time.time(),
        "finished_at": None,
        "returncode": None,
        "error": None,
    }
    JOBS[sid] = job
    asyncio.create_task(_run_job(sid, s, action, job, lock))
    return dict(job)


async def _run_job(sid: str, s: dict, action: str, job: dict,
                   lock: asyncio.Lock) -> None:
    try:
        steps, desc = _action_steps(s, action)
        job["cmd"] = desc
        rc, err_msg = 0, ""
        for cmd, stdin_text in steps:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE if stdin_text is not None
                else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await asyncio.wait_for(
                    proc.communicate(
                        stdin_text.encode() if stdin_text is not None else None),
                    ACTION_TIMEOUT[action])
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                job["state"] = "error"
                job["error"] = (f"操作超时（>{ACTION_TIMEOUT[action]} 秒），"
                                f"已中止：{' '.join(cmd)}")
                return
            if proc.returncode != 0:
                rc = proc.returncode
                err_msg = (err or out).decode(errors="replace").strip()
                break
        if rc == 0:
            job["state"] = "done"
        else:
            job["state"] = "error"
            job["error"] = err_msg[-500:] or f"命令退出码 {rc}"
    except Exception as e:  # noqa: BLE001
        job["state"] = "error"
        job["error"] = str(e)
    finally:
        job["finished_at"] = time.time()
        lock.release()
