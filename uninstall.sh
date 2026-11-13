#!/usr/bin/env bash
# Strata + Hermes Web 控制面板 — 卸载
# 用法: bash uninstall.sh          仅停止并移除服务（保留程序与配置）
#       bash uninstall.sh --purge  同时删除安装目录（含令牌与配置）
#       bash uninstall.sh --yes    跳过确认（可叠加 --purge）
set -euo pipefail

INSTALL_DIR="${PANEL_DIR:-$HOME/.hermes-panel}"
UNIT_NAME="hermes-panel.service"
UNIT_FILE="$HOME/.config/systemd/user/$UNIT_NAME"
PURGE=0; ASSUME_YES=0
for a in "$@"; do
  case "$a" in
    --purge) PURGE=1 ;;
    --yes|-y) ASSUME_YES=1 ;;
  esac
done

if [ "$ASSUME_YES" != "1" ]; then
  printf "确认卸载面板服务%s? [y/N] " "$([ "$PURGE" = 1 ] && echo "并删除 $INSTALL_DIR")"
  read -r ans
  case "$ans" in y|Y|yes|YES) ;; *) echo "已取消"; exit 0 ;; esac
fi

echo "==> 停止并禁用服务"
systemctl --user disable --now "$UNIT_NAME" 2>/dev/null || true
rm -f "$UNIT_FILE"
systemctl --user daemon-reload
echo "==> 已移除 systemd 服务"

if [ "$PURGE" = "1" ]; then
  rm -rf "$INSTALL_DIR"
  echo "==> 已删除 $INSTALL_DIR"
else
  echo "==> 程序与配置保留在 $INSTALL_DIR（彻底删除请加 --purge）"
fi
echo "卸载完成。被管理的服务（Strata / Hermes）不受影响。"
