# PGworkMerge

> PostgreSQL 多源数据库合并管理平台 — Linux 版

将多个子公司（或分支机构）的 PostgreSQL 数据库自动合并到一个统一的目标数据库中。支持 CLI 命令行和 GUI 图形界面两种运行模式，内置定时调度、断点续传、增量合并、数据校验、消息通知等功能。

[![Build Linux Binary](https://github.com/zhouchao0012/PGwork-linux/actions/workflows/build.yml/badge.svg)](https://github.com/zhouchao0012/PGwork-linux/actions/workflows/build.yml)

---

## 目录

- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [生产环境部署](#生产环境部署)
- [命令行用法](#命令行用法)
- [配置说明](#配置说明)
- [合并策略](#合并策略)
- [增量合并](#增量合并)
- [断点续传](#断点续传)
- [数据库安全配置](#数据库安全配置)
- [通知推送](#通知推送)
- [CLI vs GUI](#cli-vs-gui)
- [项目结构](#项目结构)
- [构建](#构建)
- [系统要求](#系统要求)
- [故障排查](#故障排查)
- [从 Windows 版迁移](#从-windows-版迁移)
- [License](#license)

---

## 功能特性

-   **Schema 自动探测** — 自动发现所有源库中可合并的同名表，字段取并集，缺失填 NULL
-   **高性能合并** — 使用 PostgreSQL COPY 协议批量写入，百万行约 20 秒；大数据量表自动禁用索引加速写入
-   **断点续传** — 合并中断后自动记录进度（`checkpoint.json`），下次从断点继续，已完成的部分不重复处理
-   **增量合并** — 支持主键水位和时间窗口两种增量策略，大幅减少大数据量表的 WAL 日志和 IO 压力
-   **定时调度** — 按设定间隔自动执行合并，支持准点对齐；合并过程中自动加文件锁防止并发冲突
-   **数据校验** — 合并后自动逐源库逐表校验行数一致性，区分 PASS / WARN / FAIL 三种状态
-   **消息通知** — 支持 Server酱 / 企业微信 / 钉钉推送合并结果，可按成功/失败/跳过分别控制
-   **安全可靠** — 源库严格只读（仅 SELECT），所有连接设置超时自动释放，无残留锁和长事务
-   **幂等合并** — 按 source_id 覆盖写入，重复执行不产生重复数据
-   **VACUUM 后处理** — 合并成功后自动执行 `VACUUM ANALYZE` 回收磁盘空间并更新统计信息

---

## 快速开始

### 方式一：预编译二进制（推荐，无需 Python）

从 [GitHub Actions](https://github.com/zhouchao0012/PGwork-linux/actions) 下载最新构建产物 `PGworkMerge-linux-x86_64`，解压得到 `PGworkMerge` 文件。

```bash
# 1. 上传到服务器
scp PGworkMerge config.yaml user@your-server:/opt/PGworkMerge/

# 2. SSH 进入服务器
ssh user@your-server

# 3. 添加执行权限并编辑配置
cd /opt/PGworkMerge
chmod +x PGworkMerge
vim config.yaml    # 填入真实数据库连接信息

# 4. 试跑一次
./PGworkMerge --once
```

### 方式二：源码运行（需要 Python 3.9 及以上，推荐 3.11）

```bash
git clone https://github.com/zhouchao0012/PGwork-linux.git
cd PGwork-linux
chmod +x install.sh start.sh stop.sh
./install.sh      # 自动安装依赖
vim config.yaml   # 编辑配置
./start.sh merge  # 启动合并
```

---

## 生产环境部署

### 1. 服务器部署结构

```
/opt/PGworkMerge/
├── PGworkMerge          # 可执行文件
├── config.yaml          # 配置文件（必须同目录）
├── logs/                # 自动创建的日志目录
│   ├── manual_20260801_020000.log
│   └── auto_20260801_030000.log
└── checkpoint.json       # 断点文件（合并中自动生成，完成后自动删除）
```

### 2. 数据库端安全配置（必须先做）

```sql
-- 对所有源库和目标库执行
ALTER DATABASE your_db SET idle_in_transaction_session_timeout = '120s';
ALTER DATABASE your_db SET statement_timeout = '600s';
ALTER DATABASE your_db SET lock_timeout = '30s';
```

> 这是数据库级别的永久防线。即使程序异常退出，PostgreSQL 也会自动释放空闲事务和锁。

### 3. 配置 crontab 定时执行

```bash
crontab -e
```

```cron
# 每天凌晨 2 点执行合并
0 2 * * * /opt/PGworkMerge/PGworkMerge --once >> /opt/PGworkMerge/logs/cron.log 2>&1

# 每 30 分钟执行一次（适合数据变更频繁的场景）
*/30 * * * * /opt/PGworkMerge/PGworkMerge --once >> /opt/PGworkMerge/logs/cron.log 2>&1
```

### 4. 日志管理（防止磁盘写满）

```bash
# 只保留最近 30 天的日志
0 3 * * * find /opt/PGworkMerge/logs -name "*.log" -mtime +30 -delete
```

---

## 命令行用法

```bash
./PGworkMerge --once              # 执行一次合并后退出（最常用）
./PGworkMerge                     # 定时模式（按 config.yaml 中 schedule 配置循环执行）
./PGworkMerge --once --resume     # 断点续传模式（从上次中断处继续）
PGworkMerge /path/to/other.yaml   # 使用指定的配置文件
```

### start.sh 封装的快捷命令（源码运行方式）

```bash
./start.sh merge     # == ./PGworkMerge --once
./start.sh schedule  # == 定时模式
./start.sh monitor   # 启动数据库连接实时监控
./start.sh gui       # 启动 GUI 图形界面
./start.sh help      # 查看帮助
```

---

## 配置说明

配置文件为 `config.yaml`，完整示例：

```yaml
# ── 合并参数 ──
merge:
  batch_size: 15000        # 批量写入行数（大数据量可调大）
  fetch_size: 7500         # 每次从源库读取行数
  connect_timeout: 10      # 连接超时（秒）

# ── 目标数据库（合并结果存入此库）──
target:
  host: 192.168.1.100
  port: 5432
  dbname: merged_db        # 不存在会自动创建
  user: postgres
  password: your_password

# ── 源数据库列表 ──
sources:
  - source_id: company_a   # 唯一标识，会写入目标表的 source_id 列
    host: 192.168.1.10
    port: 5432
    dbname: sales_db
    user: postgres
    password: abc123
  - source_id: company_b
    host: 192.168.1.20
    port: 5432
    dbname: sales_db
    user: postgres
    password: xyz789

# ── 定时任务 ──
schedule:
  enabled: false           # 是否启用内置定时循环
  start_time: "02:00"      # 起始对齐时间（HH:MM）
  interval_minutes: 60     # 执行间隔（分钟）

# ── 增量合并（可选）──
incremental:
  enabled: false
  default_strategy: full_refresh  # full_refresh | pk_watermark | time_window
  default_lookback_hours: 72
  tables: {}

# ── 通知配置 ──
notification:
  enabled: true            # 通知总开关
  on_success: true         # 成功时通知
  on_failure: true         # 失败时通知
  on_skip: false           # 无表可合并时通知
  server_chan:
    enabled: true
    sendkey: SCTxxxxx      # 从 https://sct.ftqq.com 获取
  wecom:
    enabled: false
    webhook_key: ''
  dingtalk:
    enabled: false
    webhook_token: ''
    secret: ''
```

### source_id 命名建议

-   用有意义的英文标识，如 `company_a`、`branch_bj`、`db_hangzhou`
-   支持中文，但不建议（日志和数据库兼容性）
-   合并后目标表的每一行会标记 `source_id`，方便追溯数据来源

### 密码安全

不在配置文件中明文写密码，改用环境变量：

```bash
# 设置环境变量（命名规则：SRC_{SOURCE_ID大写}_PASSWORD 或 TARGET_DB_PASSWORD）
export TARGET_DB_PASSWORD="目标库密码"
export SRC_COMPANY_A_PASSWORD="源库A密码"
export SRC_COMPANY_B_PASSWORD="源库B密码"

# 然后在 config.yaml 中将 password 留空：password: ''
./PGworkMerge --once
```

---

## 合并策略

### 表选择规则（交集）

只有**所有源库都存在的同名表**才会被合并。

| 表名      | 源库A | 源库B | 源库C | 结果   |
| --------- | ----- | ----- | ----- | ------ |
| orders    | ✓     | ✓     | ✓     | 合并   |
| products  | ✓     | ✓     | ✗     | 不合并 |
| customers | ✓     | ✓     | ✓     | 合并   |

### 字段处理（并集）

目标表包含所有源库字段的并集，某源库缺失的字段自动填 NULL。

| 字段   | 源库A | 源库B | 目标表   |
| ------ | ----- | ----- | -------- |
| id     | ✓     | ✓     | id       |
| name   | ✓     | ✓     | name     |
| email  | ✓     | ✗     | email    |
| phone  | ✗     | ✓     | phone    |

源库B 的数据在 `email` 列填 NULL，源库A 的数据在 `phone` 列填 NULL。

### 写入策略（幂等）

```
按 source_id 删除旧数据 → COPY 批量写入新数据 → VACUUM ANALYZE
```

-   重复执行不会产生重复数据
-   源库数据变更会自动同步到目标库
-   每次合并完全覆盖该 source_id 的全部数据

### 目标表结构

每张目标表会增加 `source_id` 列标记数据来源。有主键的表使用 `(原主键, source_id)` 作为复合主键确保唯一性。无主键的表不添加主键约束，通过 `source_id` 索引加速查询。

---

## 增量合并

对于数据量大的表（百万行以上），全量 DELETE + COPY 会产生大量 WAL 日志。增量合并只同步变化的数据，大幅降低服务器负担。

### 策略对比

| 策略            | 原理                        | 适用场景               |
| --------------- | --------------------------- | ---------------------- |
| `full_refresh`  | 全量 DELETE + COPY（默认）  | 表较小或首次合并       |
| `pk_watermark`  | 只同步主键大于上次水位的行  | 有单列递增主键的表     |
| `time_window`   | 重刷最近 N 小时的时间窗口   | 有可靠时间字段的表     |

### 配置示例

```yaml
incremental:
  enabled: true
  default_strategy: full_refresh
  default_lookback_hours: 72
  tables:
    large_log:
      strategy: pk_watermark
      key_column: id
    orders:
      strategy: time_window
      time_column: updated_at
      lookback_hours: 24
```

### 全量校准建议

增量合并无法发现窗口之外的删除和修改。建议：

-   **日常定时**：增量合并
-   **每周低峰期**：手动执行一次全量合并（将 `incremental.enabled` 设为 `false` 跑一次）

---

## 断点续传

合并过程中如果被中断（手动停止 / 网络断开 / 进程异常），可以使用续传功能从断点处继续：

```bash
./PGworkMerge --once --resume
```

-   续传自动跳过已完成的 `source_id + table` 组合
-   中断时正在处理的表会重做，已完成的表不会重复处理
-   合并全部成功后 `checkpoint.json` 自动删除
-   `checkpoint.json` 损坏时会自动忽略并全量重做，不影响数据正确性

---

## 数据库安全配置

### 程序内置的客户端超时

[merge.py](merge.py) 中已对源库连接设置三层超时：

| 超时类型                             | 值        | 作用                     |
| ------------------------------------ | --------- | ------------------------ |
| `statement_timeout`                  | 300000ms  | 单条查询超时 5 分钟      |
| `lock_timeout`                       | 30000ms   | 锁等待超时 30 秒         |
| `idle_in_transaction_session_timeout` | 120000ms  | 空闲事务超时 2 分钟      |
| TCP keepalive                        | 30/10/5s  | 网络断开检测             |

### 数据库级永久防线（强烈建议）

```sql
-- 对所有源库和目标库执行，这是兜底保护
ALTER DATABASE your_db SET idle_in_transaction_session_timeout = '120s';
ALTER DATABASE your_db SET statement_timeout = '600s';
ALTER DATABASE your_db SET lock_timeout = '30s';
```

### 源库安全保障

-   **严格只读**：始终使用 `BEGIN READ ONLY` 事务包裹源库操作
-   **事务隔离**：每个表处理完后立即 `rollback` 释放源库 `AccessShareLock`
-   **不修改数据**：源库只执行 `SELECT` / `FETCH` / `COPY ... TO STDOUT`，不会执行任何 DML/DDL

---

## 通知推送

### Server酱（已实现）

1.  访问 https://sct.ftqq.com 注册并获取 SendKey
2.  配置：

```yaml
notification:
  enabled: true
  server_chan:
    enabled: true
    sendkey: SCTxxxxxxxxxxxxx
```

合并完成后微信收到通知：
```
手动合并✅ 成功 - merged_db
目标库: merged_db
合并表数: 12
总行数: 3,005,000
校验: 通过
```

### 企业微信 / 钉钉（预留接口）

配置了 `enabled: true` 和对应的 `webhook_key` / `webhook_token` 即可启用（待后续版本实现发送逻辑）。

---

## CLI vs GUI

|                    | CLI (`PGworkMerge`)                      | GUI (`PGworkMerge-gui`)                    |
| ------------------ | ---------------------------------------- | ------------------------------------------ |
| **运行环境**       | 纯命令行，无需桌面                       | 需要 X11 / Wayland 图形环境                |
| **适用场景**       | SSH 远程服务器、crontab 定时任务         | 有桌面的 Linux 工作站                      |
| **启动命令**       | `./PGworkMerge --once`                   | `./PGworkMerge-gui`                        |
| **配置修改**       | `vim config.yaml` 手动编辑               | 图形界面表单直接编辑保存                   |
| **合并执行**       | 命令行参数控制                           | 点击按钮操作                               |
| **Schema 探测**    | 合并前自动执行                           | 点击「开始探测」查看结果                   |
| **实时日志**       | 终端直接输出                             | 文本框滚动显示                             |
| **定时调度**       | `config.yaml` 配置或 crontab             | 「定时任务」页面勾选开关                   |
| **glibc 兼容性**   | ≥ 2.31 (Ubuntu 20.04+)                   | ≥ 2.35 (Ubuntu 22.04+)                     |

> 两个版本的合并引擎是同一份代码，合并效果、性能、安全机制完全一致。

---

## 项目结构

```
PGwork-linux/
├── gui/
│   ├── __init__.py
│   └── main.py              # GUI 主程序（CustomTkinter 框架）
├── merge.py                  # 核心合并引擎（跨平台）
├── monitor.py                # 数据库连接实时监控工具
├── lock_helper.py            # 目标库加锁测试工具
├── ddl_helper.py             # DDL 冲突测试工具
├── check_status.py           # 合并状态检查工具
├── check_target.py           # 目标库检查工具
├── config.yaml               # 示例配置文件
├── requirements.txt          # Python 依赖清单
├── start.sh                  # 启动脚本（支持 gui/merge/schedule/monitor 等模式）
├── install.sh                # 一键安装脚本（自动适配 Ubuntu/Debian/CentOS/Arch）
├── stop.sh                   # 安全停止脚本（优雅退出 + 超时强杀）
├── build.sh                  # 本地 PyInstaller 打包脚本
├── .github/
│   └── workflows/
│       └── build.yml         # GitHub Actions 自动构建流水线
├── test_suite.py             # 自动化测试套件
├── integration_test.py       # 集成测试
├── test_merge_runner.py      # 合并流程测试
├── test_safety_static.py     # 安全机制静态测试
├── test_incremental_regression.py  # 增量合并回归测试
├── debug_merge.py            # 调试工具
├── create_test_data.py       # 测试数据生成工具
├── create_date_test.py       # 日期字段增量测试数据生成
├── create_date_test2.py      # 日期字段增量测试数据生成（变体）
├── add_incremental_data.py   # 增量数据追加工具
├── add_date_incremental.py   # 日期增量数据追加工具
├── .gitignore
└── README.md
```

---

## 构建

### GitHub Actions（推荐）

推送代码到 `master` 分支自动触发。产物在 [Actions](https://github.com/zhouchao0012/PGwork-linux/actions) 页面下载，保留 90 天。

两个产物：

| Artifact                         | 构建环境      | glibc | 说明             |
| -------------------------------- | ------------- | ----- | ---------------- |
| `PGworkMerge-linux-x86_64`       | Ubuntu 20.04  | 2.31  | CLI 命令行版     |
| `PGworkMerge-gui-ubuntu22-x86_64` | Ubuntu 22.04  | 2.35  | GUI 图形界面版   |

### 本地构建

```bash
chmod +x build.sh && ./build.sh
# 产物在 dist/ 目录
```

---

## 系统要求

| 组件        | 要求                        |
| ----------- | --------------------------- |
| **Python**  | 3.9 及以上（推荐 3.11）|
| **PostgreSQL** | 9.6+（源库和目标库）    |
| **操作系统** | Linux x86_64，glibc ≥ 2.31 |
| **网络**    | 能访问所有源库和目标库      |
| **磁盘**    | 目标库预留 所有源库总大小 × 1.5 的空间 |

### 兼容的 Linux 发行版

| 发行版               | CLI 兼容 | GUI 兼容 |
| -------------------- | -------- | -------- |
| Ubuntu 20.04+        | ✓        | -        |
| Ubuntu 22.04+        | ✓        | ✓        |
| Debian 11+           | ✓        | ✓        |
| RHEL / Rocky 8+      | ✓        | ✓        |
| AlmaLinux 8+         | ✓        | ✓        |
| CentOS 7             | ✗        | ✗        |

---

## 故障排查

### 运行报 `GLIBC_2.xx not found`

**原因**：服务器 glibc 版本比构建环境低。

**解决**：升级系统包 `yum update glibc` 或 `apt upgrade libc6`，或者在服务器上源码安装运行。

### 报 `config.yaml` 找不到

**原因**：配置文件不在 `PGworkMerge` 同目录。

**解决**：确保 `PGworkMerge` 和 `config.yaml` 放在同一个文件夹下。

### 报 `permission denied`

**原因**：Linux 下载的文件没有执行权限。

**解决**：`chmod +x PGworkMerge`

### 合并报连接超时

1.  检查服务器之间网络是否通：`ping 数据库IP`
2.  检查 PostgreSQL 端口是否开放：`telnet 数据库IP 5432`
3.  检查 `config.yaml` 中 host/port/user/password 是否正确
4.  确认目标服务器防火墙未拦截 5432 端口

### 忘记加 crontab 导致定时任务没跑

`config.yaml` 中 `schedule.enabled: true` **只在程序持续运行时生效**。如果用 crontab 调度，需要把 `schedule.enabled` 设为 `false`，然后用 `--once` 参数由 crontab 控制执行频率。

---

## 从 Windows 版迁移

| 改动项           | Windows 原版                  | Linux 版                        |
| ---------------- | ----------------------------- | ------------------------------- |
| 单实例锁         | `CreateMutexW` 互斥体         | `fcntl.flock` 文件锁            |
| 进程终止         | `taskkill /F`                 | `kill -TERM` + 原生 `SIGTERM`   |
| 压缩包检测       | 检测 TEMP 目录运行            | 添加 `sys.platform` 保护，跳过  |
| 启动脚本         | `start.bat` (批处理)          | `start.sh` (bash)               |
| 打包方式         | PyInstaller onefile           | PyInstaller onefile + GitHub Actions |
| 安装             | 手动                          | `install.sh` 一键安装           |

核心合并逻辑（[merge.py](merge.py)）已实现跨平台，同一份代码在 Windows 和 Linux 下行为一致。

---

## License

MIT
