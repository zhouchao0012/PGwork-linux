# PGwork2.0 技术说明文档

## 目录

- [1. 系统架构](#1-系统架构)
- [2. 合并引擎设计](#2-合并引擎设计)
- [3. Stage 表机制](#3-stage-表机制)
- [4. 增量合并](#4-增量合并)
- [5. 断点续传](#5-断点续传)
- [6. 安全机制](#6-安全机制)
- [7. 并发控制](#7-并发控制)
- [8. 通知系统](#8-通知系统)
- [9. GUI 架构](#9-gui-架构)
- [10. 数据流](#10-数据流)
- [11. 关键配置参数说明](#11-关键配置参数说明)

---

## 1. 系统架构

```
┌──────────────────────────────────────────────────┐
│                   GUI 管理平台                      │
│              (gui/main.py, CustomTkinter)           │
│  Dashboard │ Sources │ Merge │ Schedule │ Logs     │
├──────────────────────────────────────────────────┤
│                  核心合并引擎 (merge.py)             │
│  ┌─────────────┬──────────────┬─────────────────┐ │
│  │ Schema 探测   │  数据传输      │  校验与收尾       │ │
│  │ discover_*() │  COPY/INSERT  │  verify_*()     │ │
│  └─────────────┴──────────────┴─────────────────┘ │
├──────────────────────────────────────────────────┤
│            PostgreSQL 连接层 (psycopg2)             │
│     源库 (只读)           目标库 (读写)             │
└──────────────────────────────────────────────────┘
```

### 核心模块

| 文件          | 职责                                             |
| ------------- | ------------------------------------------------ |
| `merge.py`    | 合并引擎：Schema 探测、数据传输、增量、断点、通知 |
| `gui/main.py` | GUI 界面：配置管理、合并触发、日志展示、定时控制  |
| `monitor.py`  | 数据库连接状态实时监控                            |
| `lock_helper.py` | 目标库加锁测试工具                            |
| `ddl_helper.py`  | DDL 冲突测试工具                               |

---

## 2. 合并引擎设计

### 2.1 整体流程

```
load_config() → Schema 探测 → 目标库初始化 → 逐源库逐表合并 → 行数校验 → VACUUM ANALYZE → 发送通知
```

#### 详细步骤

**1) Schema 探测** (`discover_common_tables`, 第 759 行)

- 遍历所有源库，获取每张表的列结构（含 PostgreSQL 类型 DD）
- 取所有源库的交集作为待合并表列表
- 取所有源库字段的并集作为目标表结构
- 识别自增列（`DEFAULT nextval(...)`），写入时排除

**2) 目标库初始化** (`init_target_database`, 第 1017 行)

- 自动创建目标数据库（如不存在）
- 创建合并状态表 `__merge_status` (第 492 行)
- 创建增量状态表 `__incremental_state` (第 1238 行)
- 为每张待合并表构建并执行 `CREATE TABLE`

**3) 源库连接建立** (`connect_pg`, 第 363 行)

- 设置三层超时：`statement_timeout`、`lock_timeout`、`idle_in_transaction_session_timeout`
- 配置 TCP keepalive (30/10/5s) 检测网络断开
- 使用 `BEGIN READ ONLY` 确保源库数据安全

**4) 逐表传输**

- 见下方 [数据传输策略](#23-数据传输策略)

**5) 行数校验** (`verify_row_counts`, 第 2336 行)

- 逐源库逐表对比目标表行数与源表行数
- 差值 ≤ 10 行 → PASS（允许少量同步差异）
- 差值 > 10 行 → WARN
- 查询失败 → FAIL

**6) VACUUM ANALYZE** (`_vacuum_analyze`, 第 2514 行)

- 合并成功后自动在目标库执行 `VACUUM ANALYZE`
- 回收 dead tuple 空间，更新查询优化器统计信息

### 2.2 Schema 探测细节

**表交集**：只合并所有源库都存在的同名表。

```
源库A: [orders, products, customers]
源库B: [orders, products]
待合并: [orders, products]          # customers 被排除
```

**字段并集**：目标表 = 所有源库字段的并集。

```
源库A orders:  [id, name, email]
源库B orders:  [id, name, phone]
目标表 orders: [id, name, email, phone]   # 字段 A 无 → NULL，字段 B 无 → NULL
```

**字段去重规则**：同名字段只保留一次；针对 `bpchar`（固定长度字符）与 `varchar` 冲突，保留 `varchar`。

### 2.3 数据传输策略

系统根据表是否有主键自动选择最优策略：

| 表特征   | 传输策略             | 说明                         |
| -------- | -------------------- | ---------------------------- |
| 有主键   | **Stage 表 + COPY**  | 先写临时表，校验后原子 swap  |
| 无主键   | **INSERT**           | 直写目标表（回退方案）       |

**Stage 表流程**（有主键表，`_stage_and_publish_table_data`, 第 1610 行）：

```
源库 → COPY TO STDOUT → 临时文件 → COPY FROM STDIN → Stage 表
                                                           ↓
                                              校验通过: DROP 目标表 → RENAME Stage 表
                                              校验失败: DROP Stage 表（目标表不受影响）
```

**INSERT 流程**（无主键表，`_insert_table_data`, 第 1770 行）：

```
源库 → SELECT + 批量 INSERT 到目标表
```

**大数据量表优化**：写入 Stage 表前自动 DROP 目标表上的索引(`_prepare_target_table`)，swap 完成后 RE-CREATE 索引，大幅提升写入速度。

---

## 3. Stage 表机制

### 3.1 设计目的

防止合并中途失败导致目标表数据损坏。整个写入过程在 Stage 表内完成，校验通过后才原子性替换。

### 3.2 流程

```
1. 计算源库数据行数 N
2. 创建 stage 表: {原表名}_{source_id}_stage
3. 创建 stage 表索引（与目标表相同的索引结构）
4. 禁用目标表索引
5. COPY 源库数据到 stage 表
6. 校验 stage 表行数 == N
7. BEGIN TRANSACTION
8.   DROP {原表名}
9.   ALTER TABLE stage 表 RENAME TO {原表名}
10.  RENAME INDEX（stage 索引 → 目标表索引名）
11. COMMIT
12. 清理残留 stage 表
```

### 3.3 原子性保证

- 步骤 7-11 在同一事务中执行
- 任何步骤失败，目标表旧数据完好
- 校验失败时只 DROP stage 表，不影响目标表

---

## 4. 增量合并

对于大数据量表（百万行级别），全量 DELETE + COPY 会产生大量 WAL 日志和 IO 压力。增量合并可以大幅减少负担。

### 4.1 策略对比

| 策略            | 原理                         | 适用场景               | 配置要求     |
| --------------- | ---------------------------- | ---------------------- | ------------ |
| `full_refresh`  | 全量替换（默认）             | 小表或首次合并         | 无           |
| `pk_watermark`  | 只同步主键 > 上次水位的行    | 有单列递增主键的表     | `key_column` |
| `time_window`   | 重刷最近 N 小时的时间窗口    | 有可靠时间字段的表     | `time_column`, `lookback_hours` |

### 4.2 水位管理

增量状态存储在目标库的 `__incremental_state` 表 (第 1238 行)：

```sql
CREATE TABLE IF NOT EXISTS __incremental_state (
    source_id   TEXT,
    table_name  TEXT,
    strategy    TEXT,
    pk_watermark TEXT,          -- 上次合并的最大主键值
    last_run    TIMESTAMPTZ,    -- 上次合并的时间
    PRIMARY KEY (source_id, table_name)
);
```

### 4.3 全量校准

增量合并无法发现时间窗口之外的删除和修改。建议：

- **日常定时**：增量合并
- **每周一次**：全量合并（将 `incremental.enabled` 设为 `false` 执行一次）

---

## 5. 断点续传

### 5.1 设计

合并过程中如果被中断（手动停止 / 进程异常退出），使用 `checkpoint.json` 记录已完成的 `(source_id, table_name)` 组合。

```
merge.py --once            # 正常合并
merge.py --once --resume    # 从断点续传
```

### 5.2 续传逻辑 (`run_merge_once`, 第 2641 行)

```
1. 加载 config.yaml
2. 如果 --resume 参数存在，加载 checkpoint.json，获取已完成列表
3. Schema 探测（全局只做一次）
4. 遍历源库: 已完成的 → 跳过，未完成的 → 执行合并
5. 每完成一张表: 写入 checkpoint.json
6. 全部完成: 删除 checkpoint.json
```

### 5.3 异常处理

- checkpoint.json 损坏 → 自动忽略，按全量合并处理
- 中断时正在处理的表 → 重做该表，不依赖上一次的部分数据
- 增量合并模式 → 断点续传同样生效

---

## 6. 安全机制

### 6.1 源库保护

**严格只读事务** (`BEGIN READ ONLY`)：
```python
# merge.py 第 455 行 safe_execute()
conn.set_session(readonly=True)
```

源库连接上绝不执行 INSERT / UPDATE / DELETE / DDL。

### 6.2 连接超时三层防护

每建立一个源库连接，立即设置以下 PostgreSQL 参数：

| 超时类型                              | 值       | 源码位置   |
| ------------------------------------- | -------- | ---------- |
| `statement_timeout`                   | 300000ms | merge.py L1890 |
| `lock_timeout`                        | 30000ms  | merge.py L1891 |
| `idle_in_transaction_session_timeout` | 120000ms | merge.py L1892 |

### 6.3 TCP Keepalive

```python
# merge.py 第 364 行
keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=5
```

如果网络断开或程序无响应，TCP keepalive 在 ~30 秒后检测到断开，PostgreSQL 端自动释放连接。

### 6.4 数据库级永久防线（强烈建议）

```sql
ALTER DATABASE your_db SET idle_in_transaction_session_timeout = '120s';
ALTER DATABASE your_db SET statement_timeout = '600s';
ALTER DATABASE your_db SET lock_timeout = '30s';
```

这是数据库端的兜底保护，不依赖程序正确退出。

### 6.5 目标表写入安全

- Stage 表机制确保写入失败不影响已有数据
- 事务中 DROP + RENAME 保证原子性
- 行数校验在 swap 前确保数据完整

---

## 7. 并发控制

### 7.1 合并锁 (`_try_acquire_merge_lock`, 第 66 行)

防止多进程或多 GUI 实例同时执行合并：

| 平台      | 实现                            |
| --------- | ------------------------------- |
| Windows   | `msvcrt.locking` 文件锁         |
| Linux     | `fcntl.flock` 排他锁            |

锁文件路径：`{程序目录}/.merge.lock`

获取失败时输出警告并跳过本次合并，不会崩溃。

### 7.2 GUI 单实例锁

| 平台      | 实现                            |
| --------- | ------------------------------- |
| Windows   | `CreateMutexW` 命名互斥体       |
| Linux     | `fcntl.flock` 文件锁            |

### 7.3 停止信号机制

```python
# merge.py 第 48-54 行
_merge_stop_event = threading.Event()    # 全局停止事件

def request_stop():                      # GUI 调用
    _merge_stop_event.set()

# 每张表处理前检查 (第 1848 行)
if _merge_stop_event.is_set():
    break
```

---

## 8. 通知系统

### 8.1 架构

```
run_merge_once()
    → send_notification()         (第 2591 行)
        → _create_notification_channels()  (第 2485 行)
            → Server酱 (已实现)
            → 企业微信机器人 (预留)
            → 钉钉机器人 (预留)
```

### 8.2 通知内容

合并完成后通知包含：
- 合并状态（成功/失败/跳过）
- 目标库名称
- 合并表数
- 总行数
- 校验结果（通过/失败）

### 8.3 Server酱 配置

1. 访问 https://sct.ftqq.com 获取 SendKey
2. 在 `config.yaml` 中配置 `notification.server_chan.sendkey`

---

## 9. GUI 架构

### 9.1 技术栈

- **框架**: CustomTkinter (基于 Tkinter 的现代化 UI 库)
- **配色**: 深色主题，青色 (#06b6d4) 作为强调色
- **布局**: 左侧边栏导航 + 右侧内容区（5 个页面）

### 9.2 页面结构

| 页面       | 类方法                        | 功能                               |
| ---------- | ----------------------------- | ---------------------------------- |
| Dashboard  | `_build_dashboard_page()`     | 概览面板：状态摘要、快捷操作       |
| Sources    | `_build_sources_page()`       | 源库/目标库配置表单，输入校验      |
| Merge      | `_build_merge_page()`         | Schema 探测、手动合并、实时日志    |
| Schedule   | `_build_schedule_page()`      | 定时任务开关、时间设置             |
| Logs       | `_build_logs_page()`          | 历史日志查看                       |

### 9.3 合并执行模式

GUI 支持两种合并模式：

| 模式       | 入口            | 行为                           |
| ---------- | --------------- | ------------------------------ |
| 手动合并   | Merge 页点击按钮| 在后台线程执行一次，完成后通知 |
| 定时合并   | Schedule 页配置 | 按间隔自动执行，结果弹窗通知   |

---

## 10. 数据流

### 10.1 完整数据流（有主键表）

```
源库 PostgreSQL
    │
    ├─ BEGIN READ ONLY
    ├─ DECLARE cursor CURSOR FOR SELECT ...
    ├─ FETCH FORWARD {fetch_size} FROM cursor
    │       ↓
    │   写入临时文件 (Python io)
    │       ↓
    │   COPY FROM STDIN → Stage 表
    │
    └─ ROLLBACK (释放源库连接)

目标库 PostgreSQL
    │
    ├─ CREATE STAGE TABLE (含索引)
    ├─ COPY FROM STDIN
    ├─ 校验行数
    ├─ BEGIN
    ├─   DROP 目标表
    ├─   ALTER RENAME Stage → 目标表
    ├─   RENAME INDEXES
    ├─ COMMIT
    └─ VACUUM ANALYZE
```

### 10.2 大数据量表流程

```
百万级行数表:
    1. DROP 目标表索引 (加速写入)
    2. 按源库 SELECT + COPY TO STDOUT
    3. COPY FROM STDIN → Stage 表
    4. 校验行数
    5. 原子 swap
    6. RE-CREATE 索引 (写入后重建)
    7. VACUUM ANALYZE
```

---

## 11. 关键配置参数说明

| 参数                    | 默认值     | 说明                                         |
| ----------------------- | ---------- | -------------------------------------------- |
| `merge.batch_size`      | 15000      | Stage 表 COPY 写入批次大小                    |
| `merge.fetch_size`      | 7500       | 每次从源库 FETCH 的行数                       |
| `merge.connect_timeout` | 10         | 数据库连接超时（秒）                          |
| `schedule.interval_minutes` | 60     | 定时合并间隔                                 |
| `incremental.default_lookback_hours` | 72 | 时间窗口策略的回顾时长                       |
