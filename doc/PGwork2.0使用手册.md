# PGwork2.0 使用手册

## 目录

- [1. 安装与启动](#1-安装与启动)
- [2. GUI 界面介绍](#2-gui-界面介绍)
  - [2.1 Dashboard（概览面板）](#21-dashboard概览面板)
  - [2.2 Sources（数据源配置）](#22-sources数据源配置)
  - [2.3 Merge（合并操作）](#23-merge合并操作)
  - [2.4 Schedule（定时任务）](#24-schedule定时任务)
  - [2.5 Logs（日志查看）](#25-logs日志查看)
- [3. 命令行模式](#3-命令行模式)
- [4. 配置详解](#4-配置详解)
- [5. 增量合并配置](#5-增量合并配置)
- [6. 通知配置](#6-通知配置)
- [7. 常见问题](#7-常见问题)

---

## 1. 安装与启动

### 1.1 方式一：使用 EXE（推荐）

1. 下载 `PGworkMerge.zip` 并解压
2. 双击 `PGworkMerge.exe` 启动
3. 首次启动会自动生成 `config.yaml` 配置文件

### 1.2 方式二：源码运行

```powershell
# 安装依赖
pip install -r requirements.txt

# 启动 GUI
python gui/main.py

# 启动命令行版本
python merge.py --once
```

### 1.3 依赖清单

```
psycopg2-binary
customtkinter
PyYAML
requests
```

---

## 2. GUI 界面介绍

启动后主窗口包含左侧导航栏和右侧内容区。

```
┌──────────────┬──────────────────────────────────────────┐
│  Dashboard    │                                          │
│  Sources      │         主内容区域                          │
│  Merge        │                                          │
│  Schedule     │                                          │
│  Logs         │                                          │
└──────────────┴──────────────────────────────────────────┘
```

### 2.1 Dashboard（概览面板）

显示系统状态概览：

- **数据库连接状态**：目标库和每个源库的连接状态（在线/离线）
- **最近合并记录**：展示最近几次合并的时间、表数、行数
- **快捷入口**：一键跳转到合并页面或调度页面
- **通知开关**：快速启用/禁用消息通知

### 2.2 Sources（数据源配置）

在此页面配置所有数据库连接信息。

**操作流程**：

1. 填写**目标数据库**信息（主机、端口、数据库名、用户名、密码）
2. 点击「测试连接」验证目标库是否可达
3. 添加**源数据库**（支持添加多个）
   - 每个源库需指定 `source_id`（唯一标识，建议用英文）
   - 填写连接信息后点击「测试连接」
4. 点击「保存配置」，写入 `config.yaml`

**字段说明**：

| 字段       | 说明                                        | 必填 |
| ---------- | ------------------------------------------- | ---- |
| source_id  | 源库唯一标识，写入目标表标记数据来源         | 是   |
| host       | 数据库主机地址（IP 或域名）                  | 是   |
| port       | 端口号，默认 5432                           | 是   |
| dbname     | 数据库名称                                   | 是   |
| user       | 数据库用户名                                 | 是   |
| password   | 数据库密码                                   | 是   |

**source_id 命名建议**：
- 使用有意义的英文标识：`company_a`、`branch_bj`、`db_shanghai`
- 支持中文但不推荐（日志和数据库兼容性）
- 保存后**不要随意修改**，否则会导致目标表数据来源标记不一致

### 2.3 Merge（合并操作）

#### Schema 探测

点击「开始探测」按钮，系统会：

1. 连接所有源库和目标库
2. 读取每个源库的表列表
3. 计算同名表交集（待合并表）
4. 获取每张表的字段结构
5. 在界面显示探测结果表格：
   - 表名
   - 各源库是否存在（✓/✗）
   - 目标表是否需要创建（新建/已存在）
   - 字段数量

> 如果某张表有字段不匹配（源库新增字段），探测时会标黄提示。

#### 手动合并

探测完成后，点击「开始合并」按钮：

1. 右下角日志区实时显示合并进度
2. 合并完成后弹窗提示结果（总表数、总行数、校验状态）
3. 通知消息（如已配置）自动推送到微信

#### 停止合并

合并过程中点击「停止合并」按钮，程序会：

1. 发送停止信号
2. 等待当前表处理完成（不中断正在传输的表）
3. 记录断点到 `checkpoint.json`

#### 中断后的处理

如果合并被中断（手动停止或程序异常），可以：

- **重新点击「开始合并」**：默认全量重做
- **使用续传**：在命令行执行 `python merge.py --once --resume`，从断点继续

### 2.4 Schedule（定时任务）

配置自动定时合并。

**参数说明**：

| 参数              | 说明                                     | 示例      |
| ----------------- | ---------------------------------------- | --------- |
| 启用定时任务      | 开关                                     | 勾选启用  |
| 起始时间          | 首次执行的时间（HH:MM），用于准点对齐    | 02:00     |
| 执行间隔          | 两次合并的间隔（分钟）                    | 60        |

**工作原理**：
- 启用后，程序保持在后台运行
- 从 `起始时间` 开始，每到 `间隔` 的整数倍时间点触发合并
- 例如 `02:00 + 60分钟` = 2:00、3:00、4:00... 各执行一次
- 合并过程中自动加文件锁，防止定时任务和手动合并冲突

### 2.5 Logs（日志查看）

- 展示 `logs/` 目录下的历史日志文件列表
- 点击文件查看完整日志内容
- 支持按前缀筛选：`manual_`（手动合并）、`auto_`（定时合并）
- 日志文件命名格式：`manual_20260801_143000.log`

---

## 3. 命令行模式

### 基本用法

```powershell
# 执行一次合并后退出
python merge.py --once

# 定时模式（按 config.yaml 的 schedule 配置循环执行）
python merge.py

# 断点续传模式
python merge.py --once --resume
```

### 日志输出

命令行模式下日志同时输出到：
- 终端控制台（标准输出）
- `logs/` 目录下的日志文件

### 退出

- 按 `Ctrl+C` 优雅退出（等待当前表处理完成）
- 进程退出时自动释放所有数据库连接和文件锁

---

## 4. 配置详解

### 完整配置示例

```yaml
# ─── 合并参数 ───
merge:
  batch_size: 15000          # COPY 批量写入行数（大数据量可调大至 50000）
  fetch_size: 7500           # 每次从源库读取行数
  connect_timeout: 10        # 数据库连接超时（秒）

# ─── 目标数据库 ───
target:
  host: 192.168.1.100
  port: 5432
  dbname: merged_db           # 不存在时自动创建
  user: postgres
  password: your_password

# ─── 源数据库列表 ───
sources:
  - source_id: company_a     # 唯一标识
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

# ─── 定时任务 ───
schedule:
  enabled: false
  start_time: "02:00"
  interval_minutes: 60

# ─── 增量合并 ───
incremental:
  enabled: false
  default_strategy: full_refresh
  default_lookback_hours: 72
  tables: {}                 # 各表单独配置（见下方增量合并章节）

# ─── 通知 ───
notification:
  enabled: true
  on_success: true           # 合并成功时通知
  on_failure: true           # 合并失败时通知
  on_skip: false             # 无表可合并时通知
  server_chan:
    enabled: true
    sendkey: SCTxxxxxxxxxxxxx
  wecom:
    enabled: false
    webhook_key: ''
  dingtalk:
    enabled: false
    webhook_token: ''
    secret: ''
```

### batch_size 和 fetch_size 调优建议

| 场景                 | batch_size | fetch_size |
| -------------------- | ---------- | ---------- |
| 万行级别小表         | 10000      | 5000       |
| 十万行级别           | 15000      | 7500       |
| 百万行级别           | 30000      | 10000      |
| 千万行级别           | 50000      | 15000      |

> 值越大，数据库端事务越大，WAL 日志越多。注意在低配置服务器上不要设太大。

---

## 5. 增量合并配置

对于千万行级大表，全量 DELETE + COPY 会产生大量 WAL 日志。增量合并只同步变化数据。

### 策略说明

| 策略            | 适用表特征               | 必要参数                 |
| --------------- | ------------------------ | ------------------------ |
| `full_refresh`  | 小表、首次合并（默认）   | 无                       |
| `pk_watermark`  | 有单列递增主键           | `key_column`             |
| `time_window`   | 有可靠时间字段           | `time_column`, `lookback_hours` |

### 配置示例

```yaml
incremental:
  enabled: true
  default_strategy: full_refresh       # 全局默认策略
  default_lookback_hours: 72
  tables:
    # large_log 表：使用主键水位策略，只同步新增数据
    large_log:
      strategy: pk_watermark
      key_column: id

    # orders 表：使用时间窗口策略，重刷最近 24 小时
    orders:
      strategy: time_window
      time_column: updated_at
      lookback_hours: 24

    # products 表：默认用全量刷新（不列在这里也行，default_strategy 生效）
```

### 增量合并的工作机制

**pk_watermark**：
1. 首次合并 → 全量写入
2. 后续合并 → `SELECT ... WHERE id > 上次最大id`
3. 只写入新增数据，旧数据不变

**time_window**：
1. `DELETE FROM target WHERE source_id=X AND time_col >= 当前时间 - lookback_hours`
2. 从源库拉取对应时间范围的完整数据
3. COPY 写入

> 因为 time_window 有 DELETE 操作，建议选择业务低峰期执行。

### 全量校准

增量合并**无法发现时间窗口之外的删除和修改**。建议定期全量合并：

- **日常**：增量合并（例如每天凌晨 2 点）
- **每周一次**：停用增量，全量合并一次

---

## 6. 通知配置

### 6.1 Server酱（微信通知）

**开通步骤**：
1. 访问 https://sct.ftqq.com
2. 微信扫码登录
3. 获取 SendKey
4. 填入 config.yaml：

```yaml
notification:
  enabled: true
  server_chan:
    enabled: true
    sendkey: SCTxxxxxxxxxxxxx
```

**通知示例**：
```
手动合并 ✅ 成功 - merged_db
目标库: merged_db
合并表数: 12
总行数: 3,005,000
校验: 通过
```

### 6.2 企业微信 / 钉钉

配置 webhook 即可使用（需要对应的机器人群机器人 webhook 地址）。

---

## 7. 常见问题

### 7.1 GUI 无法启动

**现象**：双击 `PGworkMerge.exe` 无反应或闪退

**解决**：
1. 确认 `config.yaml` 与 `PGworkMerge.exe` 在同一目录
2. 如果 config.yaml 损坏，删除后重新启动会自动生成
3. 查看 `logs/` 目录下最新的日志文件排查错误

### 7.2 合并报 "连接超时"

1. 用 `ping` 测试与数据库服务器的网络连通性
2. 检查数据库端口（默认 5432）是否被防火墙拦截
3. 确认 `config.yaml` 中 host、port、user、password 正确
4. 确认 PostgreSQL 已配置为允许远程连接（`pg_hba.conf`）

### 7.3 源库连接一直 idle in transaction

**原因**：合并被中断或源库网络异常，程序端的 TCP keepalive 需要一定时间才能检测到断开。

**解决**：
- **立即解决**：在 PostgreSQL 端手动终止连接：`SELECT pg_terminate_backend(pid)`
- **根本解决**：执行数据库级超时配置（见下方）

### 7.4 数据库端安全配置（强烈建议）

在 PostgreSQL 服务端执行以下 SQL：

```sql
ALTER DATABASE your_db SET idle_in_transaction_session_timeout = '120s';
ALTER DATABASE your_db SET statement_timeout = '600s';
ALTER DATABASE your_db SET lock_timeout = '30s';
```

即使程序崩溃，PostgreSQL 也会在 2 分钟后自动释放所有空闲事务。

### 7.5 合并中断后如何续传

```powershell
# 查看是否有断点文件
dir checkpoint.json

# 如果有，执行续传
python merge.py --once --resume
```

### 7.6 目标表数据不完整

检查 `logs/` 下最新日志文件，查找校验输出：

```
[校验] company_a.orders: PASS (目标: 500000, 源: 500000)
[校验] company_b.orders: WARN (目标: 498000, 源: 500000)  ← 数据不一致
```

WARN 表示该表行数不匹配，可能是合并中断后没有续传完成的表。

### 7.7 如何测试配置是否正确

1. 在 GUI 的 Sources 页面，对每个源库和目标库分别点击「测试连接」
2. 在 Merge 页面点击「开始探测」，确认能显示表列表
3. 如果探测成功，可以放心执行合并

### 7.8 定时任务没有按预期执行

**GUI 模式**：确认 Schedule 页面中：
- 「启用定时任务」已勾选
- 起始时间格式正确（如 `02:00`）
- 执行间隔 > 0

**命令行模式**：
- 程序必须保持运行（不要关闭窗口）
- 用 `python merge.py`（不带 `--once`）启动定时模式
