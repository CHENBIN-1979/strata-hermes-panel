# Changelog

## v1.0.0 (2026-11-13)

### Added
- Web 控制面板：Strata / Hermes Gateway / Hermes Studio 启动·停止·重启（异步任务 + 启动中过渡态 + 防重复下发 409 保护）
- 系统监控：CPU / 内存 / 硬盘 / 双显卡（NVIDIA nvidia-smi + AMD rocm-smi）/ 系统信息，3 秒自动刷新
- 一键 install.sh（uv 虚拟环境 + 随机 token + systemd 用户服务 + 健康检查）与 uninstall.sh
- Token 鉴权（/api/health 除外），services.json 可自定义被管理服务
- scripts/smoke_test.py API 冒烟测试脚本
