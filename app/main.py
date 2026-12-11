"""Strata + Hermes Web 控制面板 — FastAPI 入口。

环境变量：
  PANEL_TOKEN  必填，访问令牌（install.sh 自动生成）
  PANEL_HOST   监听地址，默认 0.0.0.0
  PANEL_PORT   监听端口，默认 8090
  PANEL_CONFIG 服务配置 JSON，默认 ~/.hermes-panel/services.json
"""
from __future__ import annotations

import hmac
import os
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

import monitor
import services

VERSION = "1.0.5"
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TOKEN = os.environ.get("PANEL_TOKEN", "")
HOST = os.environ.get("PANEL_HOST", "0.0.0.0")
PORT = int(os.environ.get("PANEL_PORT", "8090"))

app = FastAPI(title="Strata + Hermes Panel", docs_url=None, redoc_url=None)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path != "/api/health":
        authz = request.headers.get("authorization", "")
        supplied = (authz[7:] if authz.lower().startswith("bearer ")
                    else request.headers.get("x-api-token", ""))
        if not hmac.compare_digest(supplied, TOKEN):
            return JSONResponse({"error": "未授权：token 无效或缺失"}, status_code=401)
    return await call_next(request)


@app.get("/api/health")
async def health():
    return {"ok": True, "version": VERSION}


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/services")
async def get_services():
    return {"services": await services.snapshot(), "ts": time.time()}


@app.post("/api/services/{sid}/{action}")
async def control(sid: str, action: str):
    if action not in ("start", "stop", "restart"):
        raise HTTPException(status_code=400, detail="action 必须是 start/stop/restart")
    try:
        job = await services.request_action(sid, action)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"未知服务: {sid}")
    except services.BusyError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"ok": True, "job": job}


@app.get("/api/system")
async def system():
    return await monitor.collect()


def main():
    if not TOKEN:
        raise SystemExit("错误：PANEL_TOKEN 未设置。请通过 install.sh 安装，"
                         "或在 ~/.hermes-panel/.env 中配置 PANEL_TOKEN。")
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
