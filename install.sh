#!/usr/bin/env bash
# Strata + Hermes Web 控制面板 — 一键安装（原生 systemd 用户服务，无需 Docker）
# 用法: bash install.sh
# 可选环境变量: PANEL_DIR(安装目录,默认 ~/.hermes-panel) PANEL_PORT(默认 8090) PANEL_HOST(默认 0.0.0.0)
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${PANEL_DIR:-$HOME/.hermes-panel}"
PORT="${PANEL_PORT:-8090}"
HOST="${PANEL_HOST:-0.0.0.0}"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT_NAME="hermes-panel.service"

echo "==> 安装目录: $INSTALL_DIR"
echo "==> 监听: $HOST:$PORT"

# 1. Python 环境（优先 uv，其次 python3 -m venv）
if [ ! -x "$INSTALL_DIR/venv/bin/python" ]; then
  if command -v uv >/dev/null 2>&1; then
    echo "==> 使用 uv 创建虚拟环境"
    uv venv --python 3.12 "$INSTALL_DIR/venv" 2>/dev/null \
      || uv venv "$INSTALL_DIR/venv"
  else
    echo "==> 使用 python3 -m venv 创建虚拟环境"
    python3 -m venv "$INSTALL_DIR/venv"
  fi
fi
PY="$INSTALL_DIR/venv/bin/python"

echo "==> 安装依赖"
if command -v uv >/dev/null 2>&1; then
  uv pip install --python "$PY" -r "$SRC_DIR/requirements.txt"
else
  "$PY" -m pip install --upgrade pip >/dev/null
  "$PY" -m pip install -r "$SRC_DIR/requirements.txt"
fi

# 2. 复制程序文件
echo "==> 复制程序文件"
mkdir -p "$INSTALL_DIR"
cp -r "$SRC_DIR/app" "$INSTALL_DIR/"
cp "$SRC_DIR/requirements.txt" "$INSTALL_DIR/"
if [ ! -f "$INSTALL_DIR/services.json" ]; then
  cp "$SRC_DIR/config/services.json" "$INSTALL_DIR/services.json"
  echo "    已写入默认服务配置 services.json（可自定义）"
else
  echo "    保留已有 services.json"
fi

# 3. 生成/保留访问令牌
if [ -f "$INSTALL_DIR/.env" ] && grep -q '^PANEL_TOKEN=..*' "$INSTALL_DIR/.env"; then
  echo "==> 保留已有访问令牌"
else
  TOKEN="$("$PY" -c 'import secrets;print(secrets.token_hex(24))')"
  cat > "$INSTALL_DIR/.env" <<EOF
PANEL_TOKEN=$TOKEN
PANEL_HOST=$HOST
PANEL_PORT=$PORT
PANEL_CONFIG=$INSTALL_DIR/services.json
EOF
  chmod 600 "$INSTALL_DIR/.env"
  echo "==> 已生成新的访问令牌"
fi
# 同步 HOST/PORT/CONFIG（保留 TOKEN）
TOKEN_LINE="$(grep '^PANEL_TOKEN=' "$INSTALL_DIR/.env")"
cat > "$INSTALL_DIR/.env" <<EOF
$TOKEN_LINE
PANEL_HOST=$HOST
PANEL_PORT=$PORT
PANEL_CONFIG=$INSTALL_DIR/services.json
EOF
chmod 600 "$INSTALL_DIR/.env"

# 4. systemd 用户服务
echo "==> 安装 systemd 用户服务 $UNIT_NAME"
mkdir -p "$UNIT_DIR"
sed "s|@INSTALL_DIR@|$INSTALL_DIR|g" "$SRC_DIR/systemd/$UNIT_NAME" > "$UNIT_DIR/$UNIT_NAME"
systemctl --user daemon-reload
systemctl --user enable --now "$UNIT_NAME"

# 5. 健康检查
echo "==> 等待面板启动…"
OK=0
for i in $(seq 1 20); do
  if curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then OK=1; break; fi
  sleep 1
done
if [ "$OK" != "1" ]; then
  echo "!! 面板未通过健康检查，请查看日志: journalctl --user -u $UNIT_NAME -n 50" >&2
  exit 1
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
TOKEN_SHOW="$(sed -n 's/^PANEL_TOKEN=//p' "$INSTALL_DIR/.env")"
echo ""
echo "==================== 安装完成 ===================="
echo "  本机访问:   http://127.0.0.1:$PORT"
[ -n "$IP" ] && echo "  局域网访问: http://$IP:$PORT"
echo "  访问令牌:   $TOKEN_SHOW"
echo "  令牌文件:   $INSTALL_DIR/.env (权限 600)"
echo "  服务管理:   systemctl --user {status|restart|stop} $UNIT_NAME"
echo "  查看日志:   journalctl --user -u $UNIT_NAME -f"
echo "=================================================="
