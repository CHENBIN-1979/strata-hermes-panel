#!/usr/bin/env python3
"""面板 API 冒烟测试：对指定服务执行 start/stop/restart 并轮询验证最终状态。

用法:
  python3 scripts/smoke_test.py <service-id> <start|stop|restart> [--base URL] [--timeout N]

令牌自动从 ~/.hermes-panel/.env 读取（也可用 PANEL_TOKEN 环境变量覆盖）。
退出码 0 = 通过，1 = 失败。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ENV_FILE = Path(os.environ.get("PANEL_ENV", str(Path.home() / ".hermes-panel" / ".env")))


def load_token() -> str:
    tok = os.environ.get("PANEL_TOKEN", "")
    if tok:
        return tok
    for line in ENV_FILE.read_text().splitlines():
        if line.startswith("PANEL_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit(f"未找到令牌: {ENV_FILE}")


def api(base: str, token: str, path: str, method: str = "GET"):
    req = urllib.request.Request(base + path, method=method,
                                 headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("service")
    ap.add_argument("action", choices=["start", "stop", "restart"])
    ap.add_argument("--base", default="http://127.0.0.1:8090")
    ap.add_argument("--timeout", type=int, default=0,
                    help="秒；0 = 按动作取默认值(start 320/stop 200/restart 420)")
    args = ap.parse_args()
    token = load_token()
    timeout = args.timeout or {"start": 320, "stop": 200, "restart": 420}[args.action]
    expect = "stopped" if args.action == "stop" else "running"

    t0 = time.time()
    print(f"[{time.strftime('%H:%M:%S')}] POST /api/services/{args.service}/{args.action}", flush=True)
    try:
        r = api(args.base, token, f"/api/services/{args.service}/{args.action}", "POST")
    except urllib.error.HTTPError as e:
        print("FAIL: HTTP", e.code, e.read().decode()[:300])
        return 1
    print("  job:", json.dumps(r.get("job", {}), ensure_ascii=False), flush=True)

    last = None
    while time.time() - t0 < timeout:
        time.sleep(3)
        svcs = api(args.base, token, "/api/services")["services"]
        s = next((x for x in svcs if x["id"] == args.service), None)
        if s is None:
            print("FAIL: 服务不存在:", args.service)
            return 1
        state, job = s["display_state"], s.get("job") or {}
        line = (f"[{time.strftime('%H:%M:%S')}] state={state} pid={s['pid']} "
                f"job={job.get('state')} health={s['health'].get('ok')}")
        if line != last:
            print(line, flush=True)
            last = line
        if job.get("state") == "error":
            print("FAIL: 操作失败:", job.get("error"))
            return 1
        if state == expect and job.get("state") in ("done", None):
            if expect == "running" and s["health"].get("checked") and not s["health"].get("ok"):
                continue  # 端口未就绪，继续等
            dt = time.time() - t0
            up = s["uptime_s"]
            up_txt = f"{up:.0f}s" if up is not None else "—"
            print(f"PASS: {args.service} {args.action} -> {state}，用时 {dt:.1f} 秒，"
                  f"pid={s['pid']} uptime={up_txt} health={s['health']}")
            return 0
    print(f"FAIL: 超时 {timeout}s，最终状态 {last}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
