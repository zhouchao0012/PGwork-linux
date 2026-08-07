# PGwork2.0

> PostgreSQL 多源数据库合并管理平台 — Windows 版

将多个子公司（或分支机构）的 PostgreSQL 数据库自动合并到一个统一的目标数据库中。提供 GUI 图形界面管理平台，内置定时调度、断点续传、增量合并、数据校验、消息通知等功能。

---

## 目录

- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [项目结构](#项目结构)
- [合并策略](#合并策略)
- [配置说明](#配置说明)
- [数据库安全配置](#数据库安全配置)
- [打包发布](#打包发布)
- [系统要求](#系统要求)
- [从 Windows 版迁移到 Linux](#从-windows-版迁移到-linux)
- [相关仓库](#相关仓库)

---

## 功能特性

- **Schema 自动探测** — 自动发现所有源库中可合并的同名表，字段取并集，缺失填 NULL
- **高性能合并** — 使用 PostgreSQL COPY 协议批量写入，百万行级数据快速完成
- **Stage 表架构** — 先写入临时 stage 表，校验通过后原子性 swap 到目标表，失败不影响已有数据
- **断点续传** — 合并中断后自动记录进度（`checkpoint.json`），下次从断点继续
- **增量合并** — 支持主键水位 (`pk_watermark`) 和时间窗口 (`time_window`) 两种增量策略
- **定时调度** — 按设定间隔自动执行合并，支持准点对齐
- **数据校验** — 合并后自动逐源库逐表校验行数一致性
- **消息通知** — 支持 Server酱 / 企业微信 / 钉钉推送合并结果
- **安全可靠** — 源库严格只读，所有连接超时自动释放，无残留锁和长事务
- **幂等合并** — 按 source_id 覆盖写入，重复执行不产生重复数据
- **GUI 管理平台** — CustomTkinter 桌面应用，支持配置编辑、Schema 探测、手动/定时合并、日志查看

---

## 快速开始

### 方式一：源码运行

```powershell
# 1. 创建虚拟环境
python -m venv venv
venv\Scripts\activate

# 2. 安装依赖
pip install -r requirements.txt

# 3. 编辑配置文件
notepad config.yaml

# 4. 启动 GUI
python gui/main.py

# 或命令行一次性合并
python merge.py --once
```

### 方式二：使用打包好的 EXE

1. 从 [PGwork 仓库 Releases](https://github.com/zhouchao0012/PGwork/releases) 下载最新 `PGworkMerge.zip`
2. 解压后运行 `PGworkMerge.exe`
3. 编辑同目录下的 `config.yaml`，填入数据库连接信息
4. 点击「保存配置」→「开始合并」

### 命令行模式

```powershell
python merge.py              # 定时模式（按 schedule 配置循环执行）
python merge.py --once       # 执行一次合并后退出
python merge.py --help       # 帮助信息
```

---

## 项目结构

```
PGwork2.0/
├── gui/
│   ├── __init__.py
│   ├── main.py              # GUI 主程序（CustomTkinter）
│   └── start.bat            # GUI 启动脚本
├── merge.py                  # 核心合并引擎
├── monitor.py                # 数据库连接实时监控
├── lock_helper.py            # 目标库加锁测试工具
├── ddl_helper.py             # DDL 冲突测试工具
├── check_status.py           # 合并状态检查工具
├── check_target.py           # 目标库检查工具
├── debug_merge.py            # 调试工具
├── build.bat                 # PyInstaller 打包脚本
├── build.spec                # PyInstaller 规格文件
├── config.yaml               # 示例配置文件
├── requirements.txt          # Python 依赖清单
├── integration_test.py       # 集成测试
├── test_suite.py             # 测试套件
├── test_merge_runner.py      # 合并流程测试
├── test_incremental_regression.py  # 增量合并回归测试
├── test_safety_static.py     # 安全机制静态测试
├── create_test_data.py       # 测试数据生成
├── create_date_test.py       # 日期字段增量测试数据生成
├── add_incremental_data.py   # 增量数据追加工具
├── PGwork2.0使用手册.md       # 用户使用手册
├── PGwork2.0技术说明文档.md   # 技术架构与设计文档
└── README.md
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

### 写入策略（Stage 表 + 原子 swap）

```
源库导出到临时文件 → COPY 写入目标库 Stage 表 → 校验行数
                                              ↓
                             校验通过: DROP 目标表 → RENAME Stage 表
                             校验失败: DROP Stage 表，目标表数据不受影响
```

- 重复执行不产生重复数据（按 source_id 覆盖）
- 写入失败不影响已有数据（使用 stage 表隔离）
- 合并完成后执行 `VACUUM ANALYZE` 回收磁盘空间并更新统计信息

### 目标表结构

每张目标表额外增加 `source_id` 列用于区分数据来源。有主键的表使用 `(原主键, source_id)` 作为复合主键。

---

## 配置说明

配置文件为 `config.yaml`，完整示例：

```yaml
# 合并参数
merge:
  batch_size: 15000        # 批量写入行数
  fetch_size: 7500         # 每次从源库读取行数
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

---

## 数据库安全配置

### 程序内置的客户端超时

| 超时类型                              | 值       | 作用                |
| ------------------------------------- | -------- | ------------------- |
| `statement_timeout`                   | 300000ms | 单条查询超时 5 分钟 |
| `lock_timeout`                        | 30000ms  | 锁等待超时 30 秒    |
| `idle_in_transaction_session_timeout` | 120000ms | 空闲事务超时 2 分钟 |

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

---

## 打包发布

```powershell
# 一键打包
build.bat

# 产物在 dist/PGworkMerge/ 目录
```

打包后目录结构：
```
dist/PGworkMerge/
├── PGworkMerge.exe        # 主程序
├── config.yaml            # 配置文件
├── start.bat              # 启动脚本
└── _internal/             # 运行时依赖
```

---

## 系统要求

| 组件          | 要求               |
| ------------- | ------------------ |
| Python        | 3.9 及以上（推荐 3.11）|
| PostgreSQL    | 9.6+（源库和目标库）|
| 操作系统      | Windows 10/11, Server 2016+ |
| 网络          | 能访问所有源库和目标库 |

---

## 从 Windows 版迁移到 Linux

核心合并逻辑 (`merge.py`) 已实现跨平台支持。Linux 版独立仓库：[PGwork-linux](https://github.com/zhouchao0012/PGwork-linux)

主要差异：

| 功能       | Windows 版      | Linux 版           |
| ---------- | --------------- | ------------------ |
| 单实例锁   | `CreateMutexW`  | `fcntl.flock`      |
| 进程信号   | Windows 控制台  | 原生 `SIGTERM`     |
| GUI 依赖   | Tkinter (Windows原生) | 需要 `python3-tk` |
| 打包方式   | PyInstaller     | PyInstaller + GitHub Actions |
| 兼容范围   | glibc ≥ 2.35（ubuntu-22.04 构建）| glibc ≥ 2.35 |

---

## 相关仓库

| 仓库                                                         | 说明               |
| ------------------------------------------------------------ | ------------------ |
| [PGwork](https://github.com/zhouchao0012/PGwork)             | Windows 版（当前） |
| [PGwork-linux](https://github.com/zhouchao0012/PGwork-linux) | Linux 版           |
