# PGworkMerge Linux 部署使用手册

> PostgreSQL 多源数据库合并管理平台 — Linux 生产环境版

---

## 一、环境要求

| 组件 | 要求 |
|------|------|
| 操作系统 | Ubuntu 22.04+ / Debian 12+ / RHEL 9+ / Rocky 9+ |
| Python | 3.9+（源码运行时需要） |
| PostgreSQL | 所有源库和目标库 9.6+ |
| 网络 | 部署机器需能访问所有源库和目标库的 5432 端口 |

---

## 二、部署方式选择

### 方式 A：源码运行（推荐，兼容性最好）

适用于任何 Linux 发行版，不依赖 glibc 版本。

```bash
# 1. 克隆项目
git clone git@github.com:zhouchao0012/PGwork-linux.git
cd PGwork-linux

# 2. 一键安装核心依赖（无 GUI）
bash install.sh

# 3. 确认 config.yaml 配置正确
vim config.yaml
```

### 方式 B：二进制运行（需要 glibc ≥ 2.35）

如果服务器系统较新（Ubuntu 22.04+），可下载 GitHub Actions 构建好的可执行文件，无需安装 Python。

1. 打开 https://github.com/zhouchao0012/PGwork-linux/actions
2. 点击最新一次成功的 workflow
3. 下载 Artifact：**`PGworkMerge-linux-x86_64`**（CLI版，不需要 GUI版）
4. 上传到服务器：

```bash
chmod +x PGworkMerge-linux-x86_64

# 同目录下放好 config.yaml

# 运行
./PGworkMerge-linux-x86_64 --once
```

> 检查兼容性：`ldd --version | head -1`，如果 glibc < 2.35 就用方式 A。

---

## 三、配置说明（config.yaml）

配置文件已包含生产环境完整配置，部署前确认以下几点：

### 3.1 数据库连接

```yaml
target:           # 合并结果存放的目标库
  host: 192.168.11.93
  port: 5432
  dbname: master
  user: master_user
  password: Master@2026#Hlxs

sources:          # 6 个源库
  - source_id: hangzhou    # 杭州
    host: 192.168.60.206
    ...
  - source_id: jiaxing     # 嘉兴
    ...
  # ... 共 6 个
```

### 3.2 调度策略

```yaml
schedule:
  enabled: true              # 启用定时合并
  start_time: "02:00"        # 首次执行时间
  interval_minutes: 1440     # 间隔 1440 分钟 = 每天 1 次
```

### 3.3 增量合并

```yaml
incremental:
  enabled: true
  default_strategy: full_refresh    # 未配置的表默认全量
  tables:
    energy_report:                  # 按主键增量
      strategy: pk_watermark
      key_column: id
    erp_api:                        # 时间窗口增量
      strategy: time_window
      time_column: time
      lookback_hours: 72
    # ... 共 8 张表配置了增量
```

> 配置了增量的表：energy_report / erp_api / mix_alarm / mix_status_record1 / process_parameters / product_attributes / thickness / thickness_gauge_data

---

## 四、使用命令

### 4.1 启动

```bash
# 定时合并模式（默认，推荐生产环境）
bash start.sh

# 一次性合并（立即执行一次后退出，适合验证配置）
bash start.sh cli

# 后台运行定时合并
nohup bash start.sh > /dev/null 2>&1 &
```

### 4.2 查看日志

```bash
# 实时日志
tail -f logs/merge_*.log

# 查看最近 100 行
tail -100 logs/merge_*.log

# 搜索错误
grep -i error logs/merge_*.log
grep -i 失败 logs/merge_*.log
```

### 4.3 停止

```bash
bash stop.sh
```

先发 SIGTERM 优雅退出，3 秒后残留进程强制 SIGKILL。

### 4.4 监控与诊断

```bash
bash start.sh status    # 检查目标库连接状态
bash start.sh check     # 检查残留连接和锁
bash start.sh monitor   # 实时监控所有数据库连接
```

### 4.5 辅助工具

```bash
source venv/bin/activate  # 源码运行需先激活虚拟环境

# 检查表结构差异
python check_table_structure.py

# 修复目标表 serial 列默认值
python fix_target_table_serial.py

# 清理残留数据库连接
python cleanup_locks.py

# 运行测试套件
bash start.sh test
```

---

## 五、systemd 托管（推荐）

### 5.1 创建服务文件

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

### 5.2 启用

```bash
sudo systemctl daemon-reload
sudo systemctl enable pgwork-merge
sudo systemctl start pgwork-merge
```

### 5.3 日常管理

```bash
sudo systemctl status pgwork-merge   # 查看状态
sudo systemctl restart pgwork-merge  # 重启
sudo systemctl stop pgwork-merge     # 停止
journalctl -u pgwork-merge -f        # 查看日志
journalctl -u pgwork-merge -n 50     # 最近 50 条
```

---

## 六、通知

当前配置使用 **Server酱** 推送合并结果。notification 配置：

```yaml
notification:
  enabled: true
  on_success: true      # 成功时通知
  on_failure: true      # 失败时通知
  on_skip: true         # 跳过时通知
  server_chan:
    enabled: true
    sendkey: SCT374121Te7CI51MdwukJgJYPtdZxvYGI
```

每次合并完成后会推送微信消息，包含合并的表数、行数、耗时等。

---

## 七、合并流程说明

```
┌──────────────────────────────────────────────┐
│  1. 检查配置文件、数据库连接                     │
│  2. 获取数据库级 advisory lock（防并发）          │
│  3. 自动探测所有源库共有的表                      │
│  4. 逐表逐源执行合并：                           │
│     ├── 源库 SELECT → spool 临时文件             │
│     ├── COPY 写入目标库 stage 表                 │
│     ├── 校验行数 → 失败则丢弃 stage               │
│     ├── 校验通过 → DROP 旧表 → RENAME stage      │
│     └── 记录进度到 checkpoint.json               │
│  5. VACUUM ANALYZE 回收空间                      │
│  6. 释放锁，推送通知                             │
└──────────────────────────────────────────────┘
```

特性：
- **源库只读**：所有源库连接使用 `BEGIN READ ONLY`，绝不修改源库数据
- **Stage 隔离**：写入失败不影响已有数据，原子性 swap
- **断点续传**：中断后从 `checkpoint.json` 恢复，不重复已合并的数据
- **幂等合并**：按 source_id 覆盖写入，重复执行安全

---

## 八、故障排查

| 现象 | 排查方法 |
|------|---------|
| 连接失败 | `ping 192.168.11.93` 检查网络；确认 pg_hba.conf 允许部署机器 IP |
| 合并卡住 | `bash start.sh check` 检查残留锁 |
| 定时不执行 | 确认 `schedule.enabled: true`；查看 `logs/` 日志 |
| 增量数据不对 | 确认表中存在 `time_column` 指定的列；检查列名中英文是否匹配 |
| serial 列异常 | 运行 `python fix_target_table_serial.py` |
| 通知收不到 | 检查 Server酱 sendkey 是否有效 |
