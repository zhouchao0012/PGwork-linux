# PGwork-linux

> PostgreSQL 多源数据库合并管理平台 — Linux 生产环境版

将多个子公司（或分支机构）的 PostgreSQL 数据库自动合并到一个统一的目标数据库中。提供 CLI 命令行、定时调度、systemd 托管、断点续传、增量合并、数据校验、消息通知等功能。核心合并引擎 (`merge.py`) 与 Windows 版完全一致，针对 Linux 服务器环境优化部署方式。

---

## 目录

- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [项目结构](#项目结构)
- [合并策略](#合并策略)
- [配置说明](#配置说明)
- [数据库安全配置](#数据库安全配置)
- [使用命令](#使用命令)
- [systemd 托管](#systemd-托管推荐)
- [打包发布](#打包发布)
- [系统要求](#系统要求)
- [与 Windows 版的差异](#与-windows-版的差异)
- [相关仓库](#相关仓库)

---

## 功能特性

- **Schema 自动探测** — 自动发现所有源库中可合并的同名表，字段取并集，缺失填 NULL
- **高性能合并** — 使用 PostgreSQL COPY 协议批量写入，百万行级数据快速完成
- **Stage 表架构** — 先写入临时 stage 表，校验通过后原子性 DELETE + INSERT 到目标表，失败不影响已有数据
- **断点续传** — 合并中断后自动记录进度（`checkpoint.json`），下次从断点继续
- **增量合并** — 支持主键水位 (`pk_watermark`) 和时间窗口 (`time_window`) 两种增量策略
- **定时调度** — 按设定间隔自动执行合并，支持准点对齐
- **数据校验** — 合并后自动逐源库逐表校验行数一致性
- **消息通知** — 支持 Server酱 / 企业微信 / 钉钉推送合并结果
- **安全可靠** — 源库严格只读，所有连接超时自动释放，无残留锁和长事务
- **幂等合并** — 按 source_id 覆盖写入，重复执行不产生重复数据
- **systemd 托管** — 原生支持 systemd 服务管理，开机自启、崩溃自动重启
- **监控诊断** — 内置实时连接监控、残留锁检查、状态查询等运维工具

---

## 快速开始

### 方式一：源码运行（推荐，兼容性最好）

适用于任何 Linux 发行版，不依赖 glibc 版本。

```bash
# 1. 克隆仓库
git clone https://github.com/zhouchao0012/PGwork-linux.git
cd PGwork-linux

# 2. 一键安装核心依赖（自动识别 Ubuntu/Debian/CentOS/RHEL/Arch）
bash install.sh

# 3. 编辑配置文件
vim config.yaml

# 4. 启动定时合并（默认模式，前台运行）
bash start.sh

# 或执行一次性合并
bash start.sh cli

# 5. 后台运行定时合并
nohup bash start.sh > /dev/null 2>&1 &
```

### 方式二：二进制运行（需要 glibc ≥ 2.35）

如果服务器系统较新（Ubuntu 22.04+），可下载 GitHub Actions 构建好的可执行文件，无需安装 Python。

```bash
# 1. 下载 PGworkMerge-linux-x86_64（从 Releases 页面）
chmod +x PGworkMerge-linux-x86_64

# 2. 同目录下放好 config.yaml
vim config.yaml

# 3. 运行
./PGworkMerge-linux-x86_64 --once
```

> 检查兼容性：`ldd --version | head -1`，如果 glibc < 2.35 就用方式 A。

### 方式三：GUI 模式（可选，需桌面环境）

```bash
# 额外安装 GUI 依赖
bash install.sh --gui

# 启动 GUI
bash start.sh gui
```

> 无头服务器不需要 GUI，CLI 模式即可完成所有合并功能。

---

## 项目结构

```
PGwork-linux/
├── merge.py                   # 核心合并引擎（跨平台，与 Windows 版一致）
├── monitor.py                 # 数据库连接实时监控
├── lock_helper.py             # 目标库加锁测试工具
├── ddl_helper.py              # DDL 冲突测试工具
├── check_status.py            # 合并状态检查工具
├── check_residual.py          # 残留连接检查工具
├── start.sh                   # 启动脚本（多模式：schedule/cli/monitor/gui/test 等）
├── stop.sh                    # 停止脚本（SIGTERM → 3s → SIGKILL）
├── install.sh                 # 一键安装依赖（多发行版适配）
├── build.sh                   # PyInstaller 打包脚本（CLI/GUI 两种产物）
├── config.yaml                # 生产环境配置文件
├── requirements.txt           # Python 依赖清单
├── pytest.ini                 # 测试配置
├── .github/workflows/build.yml # GitHub Actions 自动构建
├── gui/
│   ├── __init__.py
│   └── main.py                # GUI 主程序（CustomTkinter，可选）
├── doc/
│   └── DEPLOY.md              # Linux 部署使用手册（详细）
├── tests/                     # 测试与辅助工具脚本（37 个）
│   ├── test_safety_static.py          # 安全机制静态测试
│   ├── test_merge_unit.py             # 合并单元测试
│   ├── test_incremental_regression.py # 增量合并回归测试
│   ├── test_incremental_full.py       # 增量合并完整测试
│   ├── test_safety_integration.py     # 安全机制集成测试
│   ├── test_serial_fix.py             # serial 列修复测试
│   ├── test_multi_table_source.py     # 多表多源测试
│   ├── conftest.py                    # pytest 配置
│   ├── config_test.yaml               # 测试配置
│   ├── create_test_data.py            # 测试数据生成
│   ├── add_incremental_data*.py       # 增量数据追加工具
│   ├── check_table_structure.py       # 表结构检查
│   ├── clean_target_for_test.py       # 测试目标库清理
│   ├── fix_target_table_serial.py     # serial 列修复工具
│   ├── cleanup_locks.py               # 残留锁清理
│   └── ...                            # 其他辅助脚本
└── README.md
```

> **根目录仅保留 6 个运行时脚本**（start.sh / stop.sh 直接引用），所有测试和辅助工具统一在 `tests/` 目录下。

---

## 合并策略

### 表选择规则（至少 2 个源库）

只要**至少在 2 个源库中存在**的同名表就会被合并（不要求所有源库都有）。缺失该表的源库不参与该表的合并，其他源库正常合并。

| 表名      | 源库A | 源库B | 源库C | 出现次数 | 结果   |
| --------- | ----- | ----- | ----- | -------- | ------ |
| orders    | ✓     | ✓     | ✓     | 3        | 合并   |
| products  | ✓     | ✓     | ✗     | 2        | 合并（源库C 不参与） |
| customers | ✓     | ✗     | ✗     | 1        | 不合并 |

### 字段处理（并集）

目标表包含所有源库字段的并集，某源库缺失的字段自动填 NULL。

### 写入策略（Stage 表 + 短事务发布）

```
源库 SELECT → spool 本地临时文件 → 释放源库事务
                                     ↓
                              COPY 写入目标库 Stage 表
                                     ↓
                         ┌─────────────────────────────┐
                         │  _validate_stage_table()    │  ← 第一层校验
                         │  ① 行数一致 (expected=actual)│
                         │  ② source_id 全部正确       │
                         │  ③ 主键 (pk+source_id) 不重复│
                         │  失败 → rollback → 丢弃 stage│
                         └─────────────────────────────┘
                                     ↓ 通过
                         ┌─────────────────────────────┐
                         │  _publish_stage_table()     │  ← 短事务发布
                         │  DELETE + INSERT (单事务)    │
                         │  inserted != expected → 回滚│
                         └─────────────────────────────┘
                                     ↓ 所有表合并完成
                         ┌─────────────────────────────┐
                         │  verify_row_counts()        │  ← 第二层全局校验
                         │  源库 COUNT vs 目标库 COUNT │
                         │  PASS / WARN / FAIL         │
                         └─────────────────────────────┘
                                     ↓
                              VACUUM ANALYZE / 通知推送
```

- 重复执行不产生重复数据（按 source_id 覆盖）
- 写入失败不影响已有数据（使用 stage 表隔离）
- 合并完成后执行 `VACUUM ANALYZE` 回收磁盘空间并更新统计信息

### 目标表结构

每张目标表额外增加 `source_id` 列用于区分数据来源。有主键的表使用 `(原主键, source_id)` 作为复合主键。

### 增量合并策略

| 策略 | 配置 | 适用场景 | 行为 |
|------|------|----------|------|
| `full_refresh` | 默认 | 小表 / 需要完全刷新 | 每次全量合并 |
| `pk_watermark` | `key_column: id` | 只新增不修改的表 | 只同步主键 > 上次水位的新增数据 |
| `time_window` | `time_column: time, lookback_hours: 72` | 可能被更新的表 | 重刷最近 N 小时的所有数据 |

增量状态持久化在目标库的 `__pgwork_incremental_state` 表中。

---

## 配置说明

配置文件为 `config.yaml`，完整示例：

```yaml
# 合并参数
merge:
  batch_size: 15000        # 批量写入行数
  fetch_size: 2500         # 每次从源库读取行数
  connect_timeout: 10      # 连接超时（秒）

# 目标数据库
target:
  host: localhost
  port: 5432
  dbname: merged_db
  user: postgres
  password: your_password

# 源数据库列表
sources:
  - source_id: company_a
    host: 192.168.1.10
    port: 5432
    dbname: sales_db
    user: postgres
    password: your_password
  - source_id: company_b
    host: 192.168.1.20
    port: 5432
    dbname: sales_db
    user: postgres
    password: your_password

# 定时任务
schedule:
  enabled: false
  start_time: "02:00"
  interval_minutes: 60

# 增量合并（可选）
incremental:
  enabled: false
  default_strategy: full_refresh
  default_lookback_hours: 72
  tables: {}

# 通知配置
notification:
  enabled: true
  on_success: true
  on_failure: true
  on_skip: false
  server_chan:
    enabled: true
    sendkey: SCTxxxxx
  wecom:
    enabled: false
    webhook_key: ''
  dingtalk:
    enabled: false
    webhook_token: ''
    secret: ''
```

> **密码安全**：所有 `password` 字段为空时，自动从环境变量读取（如 `SRC_COMPANY_A_PASSWORD`、`TARGET_DB_PASSWORD`），避免明文存储。

---

## 数据库安全配置

### 程序内置的客户端超时

程序对目标库和源库设置不同的超时策略（源库允许更长时间，因为大表 COPY 需要时间；目标库更严格，防止锁阻塞时连接残留）：

| 超时类型                              | 目标库   | 源库     | 作用                       |
| ------------------------------------- | -------- | -------- | -------------------------- |
| `statement_timeout`                   | 30000ms  | 300000ms | 单条查询超时（大表动态调整到上限 120s） |
| `lock_timeout`                        | 30000ms  | 30000ms  | 锁等待超时                 |
| `idle_in_transaction_session_timeout` | 30000ms  | 120000ms | 空闲事务超时               |
| `tcp_user_timeout`                    | 60000ms  | 60000ms  | TCP 连接超时（进程被 kill 后加速释放）|

> **大表动态调整**：当预估行数 > 100,000 时，目标库 `statement_timeout` 会在 30s ~ 120s 之间动态调整（`预估秒数 * 2`，上限 120s）。

### 数据库级永久防线（强烈建议执行）

```sql
-- 对所有源库和目标库执行
ALTER DATABASE your_db SET idle_in_transaction_session_timeout = '120s';
ALTER DATABASE your_db SET statement_timeout = '600s';
ALTER DATABASE your_db SET lock_timeout = '30s';
```

即使程序异常退出，PostgreSQL 也会自动释放空闲事务和锁。

### 源库安全保障

- **严格只读**：始终使用 `BEGIN READ ONLY` 事务包裹源库操作
- **不修改源库**：源库只执行 `SELECT` / `FETCH` / `COPY ... TO STDOUT`
- **短事务**：源库 SELECT 完成后立即 `rollback()` 释放锁，不持有长事务

---

## 使用命令

### 启动

```bash
# 定时合并模式（默认，推荐生产环境）
bash start.sh

# 一次性合并（立即执行一次后退出，适合验证配置）
bash start.sh cli

# 后台运行定时合并
nohup bash start.sh > /dev/null 2>&1 &
```

### 查看日志

```bash
# 实时日志
tail -f logs/merge_*.log

# 查看最近 100 行
tail -100 logs/merge_*.log

# 搜索错误
grep -i error logs/merge_*.log
grep -i 失败 logs/merge_*.log
```

### 停止

```bash
bash stop.sh
```

先发 SIGTERM 优雅退出，3 秒后残留进程强制 SIGKILL。

### 监控与诊断

```bash
bash start.sh status    # 检查目标库连接状态
bash start.sh check     # 检查残留连接和锁
bash start.sh monitor   # 实时监控所有数据库连接
bash start.sh lock      # 启动锁辅助工具
bash start.sh ddl       # 启动 DDL 辅助工具
bash start.sh test      # 运行测试套件（pytest）
bash start.sh help      # 显示帮助
```

### 辅助工具

```bash
source venv/bin/activate  # 源码运行需先激活虚拟环境

# 检查表结构差异
python tests/check_table_structure.py

# 修复目标表 serial 列默认值
python tests/fix_target_table_serial.py

# 清理残留数据库连接
python tests/cleanup_locks.py
```

---

## systemd 托管（推荐）

生产环境推荐使用 systemd 托管，实现开机自启、崩溃自动重启。

### 创建服务

```bash
sudo tee /etc/systemd/system/pgwork-merge.service > /dev/null << 'EOF'
[Unit]
Description=PGworkMerge 数据库定时合并服务
After=network.target postgresql.service

[Service]
Type=simple
User=root
WorkingDirectory=/opt/PGwork-linux
ExecStart=/opt/PGwork-linux/start.sh
ExecStop=/opt/PGwork-linux/stop.sh
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
```

### 启用

```bash
sudo systemctl daemon-reload
sudo systemctl enable pgwork-merge
sudo systemctl start pgwork-merge
```

### 日常管理

```bash
sudo systemctl status pgwork-merge   # 查看状态
sudo systemctl restart pgwork-merge  # 重启
sudo systemctl stop pgwork-merge     # 停止
journalctl -u pgwork-merge -f        # 查看日志
journalctl -u pgwork-merge -n 50     # 最近 50 条
```

---

## 打包发布

### 本地打包

```bash
# CLI 版（默认，无 GUI 依赖，体积小）
bash build.sh

# GUI 版（包含 customtkinter，体积大）
bash build.sh --gui
```

产物在 `dist/PGworkMerge/` 目录。

### GitHub Actions 自动构建

仓库配置了 [.github/workflows/build.yml](.github/workflows/build.yml)，push 到 master 分支时自动触发 Ubuntu 22.04 环境构建，产物上传到 Releases。

---

## 系统要求

| 组件       | 要求                                      |
| ---------- | ----------------------------------------- |
| Python     | 3.9+（源码运行时需要）                    |
| PostgreSQL | 9.6+（源库和目标库）                      |
| 操作系统   | Ubuntu 22.04+ / Debian 12+ / RHEL 9+ / Rocky 9+ |
| glibc      | ≥ 2.35（仅二进制运行需要，源码运行无此限制）|
| 网络       | 能访问所有源库和目标库的 5432 端口        |

### 一键安装依赖

```bash
bash install.sh          # 核心依赖（无 GUI）
bash install.sh --gui    # 包含 GUI 依赖
```

自动识别发行版（Ubuntu/Debian/CentOS/RHEL/Arch）并安装对应系统包。

---

## 与 Windows 版的差异

核心合并逻辑 (`merge.py`) 完全一致，主要差异在部署和运维层面：

| 功能       | Windows 版                  | Linux 版                    |
| ---------- | --------------------------- | --------------------------- |
| 单实例锁   | `CreateMutexW`              | `fcntl.flock`               |
| 进程信号   | Windows 控制台              | 原生 `SIGTERM` / `SIGKILL`  |
| GUI 依赖   | Tkinter (Windows 原生)      | 需要 `python3-tk`           |
| 打包方式   | PyInstaller (`build.bat`)   | PyInstaller (`build.sh`) + GitHub Actions |
| 服务托管   | 计划任务 / 手动启动         | systemd（原生支持）         |
| 启动脚本   | `start.bat` / `PGworkMerge.exe` | `start.sh` / `stop.sh`  |
| 配置文件   | `config.yaml`（本地测试）   | `config.yaml`（生产环境）   |

---

## 相关仓库

| 仓库                                                         | 说明               |
| ------------------------------------------------------------ | ------------------ |
| [PGwork](https://github.com/zhouchao0012/PGwork)             | Windows 版（开发主仓库） |
| [PGwork-linux](https://github.com/zhouchao0012/PGwork-linux) | Linux 版（当前）   |

---

## 详细文档

- [doc/DEPLOY.md](doc/DEPLOY.md) — Linux 部署使用手册（详细安装、配置、运维、故障排查）
