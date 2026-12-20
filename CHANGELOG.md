# Changelog

## v1.2.0 (2026-12-20)

### Added
- 硬盘卡片新增「温度」「寿命」行：温度每 tick 读 hwmon Composite 传感器（无特权，NVMe 与 SATA/drivetemp 均支持），寿命每 60 秒经 `sudo -n nvme smart-log` 读 SMART（磨损百分比、备用空间、通电时长）；温度 >45°C 琥珀、>55°C 红，磨损 ≥50% 黄、≥80% 红；SMART 不可用时优雅降级为不显示
- API `disks[]` 新增 `phys` 字段（`{name, model, temp_c, smart}` 列表，穿透 LVM/分区），替代原 `models` 字符串列表

## v1.1.0 (2026-12-16)

### Added
- 服务卡片自动发现：匹配 `PANEL_AUTO_PATTERN`（默认 `^(hermes|strata|llama)`）的 systemd 单元（user + system 两级）自动生成卡片，名称取自单元 `Description=`；单元创建/删除后 ≤8 秒卡片自动增删，无需改配置或重启面板；`PANEL_AUTO_EXCLUDE` 排除表（面板自身默认排除），`@` 模板与 `app-*` 单元不参与
- `services.json` 按 mtime 热加载：修改注册表免重启生效；同 id 手写条目优先覆盖自动卡（用于自定义描述与端口健康探测）
- 死卡自动隐藏：单元文件被删除（`LoadState=not-found`）的注册条目不再显示，单元装回自动恢复；有进行中操作时不隐藏
- 自动发现卡片带「自动」角标

### Changed
- 默认注册表移除 Hermes Studio（`hermes-dashboard`，Ekko Studio 的 dashboard，已退役），新增 Hermes WebUI（`hermes-webui`，:8787）
- "停止会断开当前聊天页面"确认提示改绑到实际承载聊天的 `hermes-webui` 卡片

## v1.0.8 (2026-12-15)

### Added
- LACT 卡片新增「零转速停转」状态行与开关：零转速（Zero RPM）是 PMFW 固件级功能，开启时低于阈值直接停转、风扇曲线不参与运算，是「低温时风扇不转」的常见根因。编辑器内可直接开关并设置停转阈值（25~100°C），保存即写入 `pmfw_options.zero_rpm` / `zero_rpm_threshold`

### Fixed
- 修正面板曲线编辑器写入 `pmfw_options` 时会丢失既有零转速设置的问题（保存曲线前先读回当前值再合并）

## v1.0.7 (2026-12-13)

### Added
- LACT 卡片新增「编辑曲线」：面板内弹出编辑器直接设定 5 点风扇曲线（结温 → 转速），保存后 lactd 约 5 秒自动应用，无需重启；按 LACT 硬性限制先行校验（恰好 5 点、温度严格递增、转速不得递减），旧配置保存前自动轮转备份（保留 5 份）

## v1.0.6 (2026-12-13)

### Added
- 显卡区新增独立 LACT 卡片（经 lactd 读取 AMD GPU 调校状态）：风扇转速百分比与 RPM、风扇控制模式（自定义曲线 / 固件自动 / 手动）、GPU 核心频率、VRAM 频率、降频状态；lactd 未运行时徽章变红、lact 未安装时显示"不可用"，不影响其它区块

## v1.0.5 (2026-12-11)

### Added
- 系统监控新增 UPS 卡片（经 NUT 读取）：状态徽章（市电正常 / 电池供电 / 电量低 / 旁路 / 输出关闭 / 不可用）、电池电量进度条、输入/输出电压、负载、预计后备时间、UPS 温度；电池供电时徽章闪烁提醒，NUT 不可达时显示"不可用"不影响其它区块

## v1.0.4 (2026-11-16)

### Added
- 硬盘卡片显示底层物理盘品牌型号（自动穿透 LVM / 分区 / 加密层，从 sysfs 读取；解析失败时自动省略该行）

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
