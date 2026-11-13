"""服务注册表 + systemd 控制。

系统级服务（scope=system）通过 `sudo -n systemctl` 控制（需要 NOPASSWD sudoers）；
用户级服务（scope=user）通过 `systemctl --user` 控制。
状态读取一律用无特权的 `systemctl show`。
"""
from __future__ import annotations

import asyncio
import json
import os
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
        "id": "hermes-dashboard",
        "name": "Hermes Studio",
        "description": "Hermes Web UI 仪表盘 · 端口 8648",
        "scope": "user",
        "unit": "hermes-dashboard.service",
        "health_url": "http://127.0.0.1:8648/health",
    },
]

ACTION_TIMEOUT = {"start": 320, "stop": 200, "restart": 400}
SHOW_PROPS = [
    "LoadState", "ActiveState", "SubState", "MainPID",
    "ExecMainStartTimestamp", "ExecMainStartTimestampUSec",
    "MemoryCurrent", "TasksCurrent", "NRestarts",
]
PROBE_TTL = 2.0
_UINT64_MAX = 2**64 - 1


class BusyError(RuntimeError):
    """同一服务已有操作在进行。"""


def load_services() -> list[dict]:
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return DEFAULT_SERVICES


SERVICES = load_services()
BY_ID = {s["id"]: s for s in SERVICES}
JOBS: dict[str, dict] = {}
LOCKS: dict[str, asyncio.Lock] = {s["id"]: asyncio.Lock() for s in SERVICES}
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
    async def one(s: dict) -> dict:
        info, probe = await asyncio.gather(_show(s), _probe(s))
        job = JOBS.get(s["id"])
        return {
            "id": s["id"],
            "name": s.get("name", s["id"]),
            "description": s.get("description", ""),
            "scope": s.get("scope", "system"),
            "unit": s["unit"],
            "health_url": s.get("health_url"),
            "load_state": info.get("LoadState"),
            "active_state": info.get("ActiveState"),
            "sub_state": info.get("SubState"),
            "pid": _int_or_none(info.get("MainPID")) or None,
            "uptime_s": _uptime_s(info),
            "memory_bytes": _int_or_none(info.get("MemoryCurrent")),
            "tasks": _int_or_none(info.get("TasksCurrent")),
            "n_restarts": _int_or_none(info.get("NRestarts")),
            "health": probe,
            "display_state": _display_state(info, probe, job),
            "job": job,
            "show_error": info.get("error"),
        }

    return list(await asyncio.gather(*(one(s) for s in SERVICES)))


async def request_action(sid: str, action: str) -> dict:
    s = BY_ID.get(sid)
    if s is None:
        raise KeyError(sid)
    lock = LOCKS[sid]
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
    if s.get("scope") == "user":
        cmd = ["systemctl", "--user", action, s["unit"]]
    else:
        cmd = ["sudo", "-n", "systemctl", action, s["unit"]]
    job["cmd"] = " ".join(cmd)
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), ACTION_TIMEOUT[action])
        job["returncode"] = proc.returncode
        if proc.returncode == 0:
            job["state"] = "done"
        else:
            job["state"] = "error"
            msg = (err or out).decode(errors="replace").strip()
            job["error"] = msg[-500:] or f"systemctl 退出码 {proc.returncode}"
    except asyncio.TimeoutError:
        if proc is not None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        job["state"] = "error"
        job["error"] = (f"操作超时（>{ACTION_TIMEOUT[action]} 秒），已中止 systemctl；"
                        "服务可能仍在过渡中，请观察状态")
    except Exception as e:  # noqa: BLE001
        job["state"] = "error"
        job["error"] = str(e)
    finally:
        job["finished_at"] = time.time()
        lock.release()
