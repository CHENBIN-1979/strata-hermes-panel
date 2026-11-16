# Changelog

## v1.0.3 (2026-11-16)

### Changed
- 硬盘卡片挂载点 `/` 显示为 `/（根目录）`，避免与文件系统标签粘连产生误读

## v1.0.2 (2026-11-14)

### Changed
- 硬盘区域由紧凑行列表改为独立卡片，与显卡/系统监控卡片风格统一：挂载点标题 + 文件系统标签、设备名、大数字使用率 + 进度条、已用/总量、剩余

## v1.0.1 (2026-11-14)

### Fixed
- 网络瞬时抖动（Tailscale 唤醒、后台节流、网络切换）不再立刻显示"连接失败"：请求加 10 秒超时，连续失败 3 次才转红，期间显示黄色"重连中…"并保留上次数据
- 页面从后台切回前台时立即重试并清除错误状态
- 修复 CPU 卡片渲染时一处空引用导致整页数据刷新中断的问题

## v1.0.0 (2026-11-13)

### Added
- Web 控制面板：Strata / Hermes Gateway / Hermes Studio 启动·停止·重启（异步任务 + 启动中过渡态 + 防重复下发 409 保护）
- 系统监控：CPU / 内存 / 硬盘 / 双显卡（NVIDIA nvidia-smi + AMD rocm-smi）/ 系统信息，3 秒自动刷新
- 一键 install.sh（uv 虚拟环境 + 随机 token + systemd 用户服务 + 健康检查）与 uninstall.sh
- Token 鉴权（/api/health 除外），services.json 可自定义被管理服务
- scripts/smoke_test.py API 冒烟测试脚本
