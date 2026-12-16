# Strata + Hermes 控制面板

一个原生安装（无 Docker）的中文 Web 控制面板，用于在本机 **启动 / 停止 / 重启** Strata 推理引擎与 Hermes Agent 服务，并实时显示 **CPU、内存、硬盘、双显卡（NVIDIA + AMD）与系统状态**。

![界面](docs/screenshot.png)

## 功能

**服务控制**（注册表卡片 + 自动发现卡片，独立操作）
| 服务 | systemd 单元 | 级别 | 说明 |
|---|---|---|---|
| Strata 推理引擎 | `strata.service` | 系统级 | 通过 `sudo -n systemctl` 控制（需 NOPASSWD sudoers） |
| Hermes Gateway | `hermes-gateway.service` | 用户级 | Hermes Agent 消息平台网关 |
| Hermes WebUI | `hermes-webui.service` | 用户级 | 对话用 Web UI（端口 8787） |
| llama-server 等 | 自动发现 | 两级 | 匹配 `PANEL_AUTO_PATTERN` 的单元自动生成卡片 |

- 每张卡显示：运行状态、PID、运行时长、内存占用、端口健康探测、累计重启次数
- 启动/停止/重启为异步任务，界面显示"执行中"过渡态与耗时（Strata 冷启动约 90 秒、优雅停止最长 120 秒，不会卡住界面）
- 停止/重启前有确认弹窗；同一服务操作进行中时按钮自动禁用，防止重复下发
- 每 3 秒自动刷新；页面切到后台时暂停轮询

**系统监控**
- CPU：型号、线程数、总使用率、1/5/15 分钟负载
- 内存：总量/已用/可用、Swap
- 硬盘：各挂载点容量/已用/剩余/百分比
- 显卡：NVIDIA 走 `nvidia-smi`、AMD 走 `rocm-smi --json`（利用率、显存、温度、功耗）；工具缺失时自动降级
- LACT：AMD 风扇曲线/零转速停转状态与面板内编辑（经 lactd）
- UPS：状态、电量、电压、负载、后备时间（经 NUT `upsc`）
- 系统：发行版、内核、主机名、架构、运行时长

## 安装

要求：Linux + systemd（用户级 lingering 已开启）、Python ≥ 3.10（推荐 [uv](https://docs.astral.sh/uv/)，无 uv 时自动改用 `python3 -m venv`）、`curl`。

```bash
git clone https://github.com/CHENBIN-1979/strata-hermes-panel.git
cd strata-hermes-panel
bash install.sh
```

安装脚本自动完成：建虚拟环境 → 装依赖 → 生成随机访问令牌（存 `~/.hermes-panel/.env`，权限 600）→ 安装并启动 systemd 用户服务 `hermes-panel.service` → 健康检查。结束后打印访问地址与令牌。

可选环境变量：`PANEL_DIR`（安装目录，默认 `~/.hermes-panel`）、`PANEL_PORT`（默认 `8090`）、`PANEL_HOST`（默认 `0.0.0.0`）。

### 控制 Strata 的前提

系统级服务需要免密 sudo。若你的机器没有配置，执行（把 `youruser` 换成实际用户名）：

```bash
echo 'youruser ALL=(root) NOPASSWD: /usr/bin/systemctl start strata.service, /usr/bin/systemctl stop strata.service, /usr/bin/systemctl restart strata.service' | sudo tee /etc/sudoers.d/strata-panel
sudo chmod 440 /etc/sudoers.d/strata-panel
```

Hermes 两个用户级服务不需要任何额外权限。

## 使用

浏览器打开 `http://<主机IP>:8090`，输入安装时生成的令牌即可。令牌保存在浏览器 localStorage，只需输入一次。

```bash
systemctl --user status hermes-panel     # 面板自身状态
journalctl --user -u hermes-panel -f     # 面板日志
bash uninstall.sh                        # 卸载（保留配置）
bash uninstall.sh --purge --yes          # 彻底卸载
```

## 自定义服务与自动发现（v1.1.0）

**自动发现**：匹配 `~/.hermes-panel/.env` 中 `PANEL_AUTO_PATTERN`（默认 `'^(hermes|strata|llama)'`）的 systemd 单元（user + system 两级）自动生成卡片，名称取自单元 `Description=`，带「自动」角标；单元创建/删除后 ≤8 秒卡片自动增删，无需改配置或重启。`PANEL_AUTO_EXCLUDE`（逗号分隔）排除不想要的 id，`@` 模板与 `app-*` 单元不参与。

**注册表覆盖**：编辑 `~/.hermes-panel/services.json` 添加同 `id` 条目可覆盖自动卡（自定义名称/描述、增加端口探测），文件按 mtime 热加载，**改后免重启**；单元文件被删除的条目自动隐藏（装回自动恢复）：

```json
{
  "id": "my-service",
  "name": "显示名称",
  "description": "卡片副标题",
  "scope": "system",
  "unit": "my-service.service",
  "health_url": "http://127.0.0.1:9000/health"
}
```

- `scope`: `system`（走 `sudo -n systemctl`）或 `user`（走 `systemctl --user`）
- `health_url`: 可选。收到任何 HTTP 响应（含 401/404）都视为"端口在监听"；进程已起但探测未通时卡片显示"启动中"

## 安全说明

- 面板需要控制 systemd 服务，**等价于持有本机服务管理权限**，因此所有 API 强制 token 鉴权（`/api/health` 除外）
- 默认监听 `0.0.0.0` 方便局域网/Tailscale 访问；**不要直接暴露到公网**，远程访问建议走 Tailscale 或 SSH 隧道
- 令牌文件 `~/.hermes-panel/.env` 权限 600；重装时保留原令牌

## 技术栈

Python 3.12 · FastAPI · uvicorn · psutil · httpx · 原生 HTML/JS 单页（无前端构建）· systemd 用户服务

## 目录结构

```
app/            后端（main.py / services.py / monitor.py）+ 前端 static/index.html
config/         默认服务配置 services.json
systemd/        hermes-panel.service 模板
install.sh      一键安装
uninstall.sh    卸载
```

## License

MIT
