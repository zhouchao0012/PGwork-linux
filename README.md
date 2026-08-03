# PGworkMerge

> PostgreSQL 多源数据库合并管理平台 — Linux 版

将多个子公司（或分支机构）的 PostgreSQL 数据库自动合并到一个统一的目标数据库中。支持 GUI 图形界面和 CLI 命令行模式，内置定时调度、断点续传、增量合并、消息通知等功能。

---

## 功能特性

- **Schema 自动探测** — 自动发现所有源库中可合并的同名表，字段取并集，缺失填 NULL
- **高性能合并** — 使用 PostgreSQL COPY 协议批量写入，百万行约 20 秒
- **断点续传** — 合并中断后自动记录进度，下次从断点继续，无需重头开始
- **增量合并** — 支持主键水位和时间窗口两种增量策略，减少大数据量表的 WAL 压力
- **定时调度** — 按设定的时间间隔自动执行合并，支持准点对齐
- **数据校验** — 合并后自动逐表校验源目标行数一致性
- **消息通知** — 支持 Server酱 / 企业微信 / 钉钉 推送合并结果
- **安全可靠** — 源库只读，所有连接超时自动释放，无残留锁和长事务

---

## 快速开始

### 方式一：直接运行（需要 Python 环境）

```bash
# 1. 安装依赖
chmod +x install.sh && ./install.sh

# 2. 编辑配置文件
vim config.yaml

# 3. 启动
./start.sh          # GUI 图形界面（需要桌面环境）
./start.sh merge    # CLI 一次性合并
./start.sh schedule # CLI 定时合并（推荐服务器使用）
```

### 方式二：使用预编译二进制（无需 Python）

从 [GitHub Actions](https://github.com/zhouchao0012/PGwork-linux/actions) 下载最新构建产物，或从 [Releases](https://github.com/zhouchao0012/PGwork-linux/releases) 下载。

```bash
# 1. 上传到服务器并添加执行权限
chmod +x PGworkMerge

# 2. 在同目录下放置 config.yaml 配置文件

# 3. 运行
./PGworkMerge              # 启动合并（读取同目录下的 config.yaml）
```

> 构建环境基于 CentOS 7 内核（glibc 2.17），兼容绝大多数 Linux 发行版。

---

## 配置说明

配置文件为 `config.yaml`，完整示例：

```yaml
# 合并参数
merge:
  batch_size: 15000        # 批量写入行数
  fetch_size: 7500         # 每次从源库读取行数
  connect_timeout: 10      # 连接超时（秒）

# 目标数据库（合并后的数据库）
target:
  host: localhost
  port: 5432
  dbname: merged_db
  user: postgres
  password: your_password

# 源数据库列表
sources:
  - source_id: company_a   # 唯一标识，会写入目标表区分数据来源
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

# 定时任务
schedule:
  enabled: false           # 是否启用
  start_time: "02:00"      # 起始时间（HH:MM，用于准点对齐）
  interval_minutes: 60     # 执行间隔（分钟）

# 增量合并（可选）
incremental:
  enabled: false
  default_strategy: full_refresh  # full_refresh | pk_watermark | time_window
  default_lookback_hours: 72
  tables: {}               # 各表单独配置，格式见使用手册

# 通知配置
notification:
  enabled: true
  on_success: true
  on_failure: true
  on_skip: false
  server_chan:
    enabled: true
    sendkey: SCTxxxxx       # Server酱 SendKey，从 https://sct.ftqq.com 获取
  wecom:
    enabled: false
    webhook_key: ''
  dingtalk:
    enabled: false
    webhook_token: ''
    secret: ''
```

---

## 项目结构

```
PGwork-linux/
├── gui/
│   ├── __init__.py
│   └── main.py              # GUI 主程序（CustomTkinter）
├── merge.py                  # 核心合并引擎
├── monitor.py                # 数据库连接实时监控
├── lock_helper.py            # 目标库加锁测试工具
├── ddl_helper.py             # DDL 冲突测试工具
├── config.yaml               # 配置文件
├── requirements.txt          # Python 依赖清单
├── start.sh                  # 启动脚本（支持多模式）
├── install.sh                # 一键安装脚本
├── stop.sh                   # 安全停止脚本
├── build.sh                  # 本地 PyInstaller 打包脚本
├── .github/workflows/
│   └── build.yml             # GitHub Actions 自动构建
├── integration_test.py       # 集成测试
├── test_suite.py             # 测试套件
└── debug_merge.py            # 调试工具
```

---

## 合并策略

### 表选择规则（交集）

只有**所有源库都存在的同名表**才会被合并：

| 表名 | 源库A | 源库B | 源库C | 结果 |
|------|-------|-------|-------|------|
| orders | ✓ | ✓ | ✓ | 合并 |
| products | ✓ | ✓ | ✗ | 不合并 |

### 字段处理（并集）

目标表包含所有源库字段的并集，缺失字段自动填 NULL。

### 写入策略（幂等）

```
按 source_id 删除旧数据 → COPY 批量写入新数据
```

- 重复执行不会产生重复数据
- 源库数据变更会自动同步
- 每次合并覆盖该 source_id 的全部数据

### 目标表结构

每张目标表额外增加 `source_id` 字段用于区分数据来源。有主键的表使用 `(原主键, source_id)` 作为复合主键。

---

## 数据库安全配置（强烈建议）

在 PostgreSQL 服务端执行以下命令，作为数据库级别的永久防线：

```sql
-- 对所有源库和目标库执行
ALTER DATABASE your_db SET idle_in_transaction_session_timeout = '120s';
ALTER DATABASE your_db SET statement_timeout = '600s';
ALTER DATABASE your_db SET lock_timeout = '30s';
```

即使程序异常退出，PostgreSQL 也会自动释放空闲事务和锁。

---

## 构建

### GitHub Actions（推荐）

推送代码到 `master` 分支即可自动触发构建，产物在 Actions 页面下载。构建环境基于 `manylinux2014`（CentOS 7, glibc 2.17），兼容性最佳。

### 本地构建

```bash
chmod +x build.sh && ./build.sh
```

构建产物在 `dist/` 目录。

---

## 系统要求

| 组件 | 要求 |
|------|------|
| Python | 3.9+（直接运行方式） |
| PostgreSQL | 9.6+（源库和目标库） |
| 操作系统 | Linux（glibc ≥ 2.17）+ 网络连通 |

---

## 从 Windows 版迁移的改动

| 改动项 | 说明 |
|--------|------|
| 单实例锁 | `CreateMutexW` → `fcntl.flock` 文件锁 |
| 进程终止 | 原生 `SIGTERM` 支持，`stop.sh` 优雅退出 |
| 压缩包检测 | 添加 `sys.platform` 保护，Linux 下自动跳过 |
| 打包方式 | PyInstaller onefile，基于 manylinux2014 构建 |
| 脚本 | `.bat` → `.sh`（start/install/stop/build） |

核心合并逻辑（[merge.py](merge.py)）已支持跨平台，无需修改。

---

## License

MIT
