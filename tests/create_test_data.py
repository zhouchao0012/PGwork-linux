import psycopg2
import random
import time

DB_CONFIG = {
    "host": "localhost",
    "port": 5432,
    "user": "postgres",
    "password": "199906",
    "database": "postgres"
}

def connect(dbname=None):
    config = DB_CONFIG.copy()
    if dbname:
        config["database"] = dbname
    return psycopg2.connect(**config)

def create_database(dbname):
    print(f"创建数据库: {dbname}")
    conn = connect()
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(f"DROP DATABASE IF EXISTS {dbname}")
        cur.execute(f"CREATE DATABASE {dbname}")
        cur.close()
    finally:
        conn.close()

def create_source_tables(dbname, source_name):
    print(f"在 {dbname} 中创建测试表")
    conn = connect(dbname)
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE energy_report (
                id SERIAL PRIMARY KEY,
                device_id VARCHAR(50) NOT NULL,
                energy_value NUMERIC(10,2) NOT NULL,
                report_time TIMESTAMP NOT NULL,
                status VARCHAR(20)
            )
        """)
        cur.execute("""
            CREATE TABLE mix_alarm (
                id SERIAL PRIMARY KEY,
                alarm_code VARCHAR(50) NOT NULL,
                alarm_msg TEXT,
                发生时间 TIMESTAMP NOT NULL,
                level INT
            )
        """)
        conn.commit()
        cur.close()
    finally:
        conn.close()

def generate_test_data(dbname, source_name, initial_rows=1000):
    print(f"在 {dbname} 中生成测试数据（初始 {initial_rows} 行）")
    conn = connect(dbname)
    try:
        cur = conn.cursor()
        
        devices = [f"device_{i:04d}" for i in range(1, 51)]
        for i in range(1, initial_rows + 1):
            device_id = random.choice(devices)
            energy_value = round(random.uniform(0, 10000), 2)
            hours = 10 + (i // 1440)
            mins = (i % 1440) // 60
            secs = i % 60
            report_time = f"2026-07-15 {hours:02d}:{mins:02d}:{secs:02d}"
            status = random.choice(["normal", "warning", "error"])
            cur.execute("""
                INSERT INTO energy_report (device_id, energy_value, report_time, status)
                VALUES (%s, %s, %s, %s)
            """, (device_id, energy_value, report_time, status))
        
        alarm_codes = ["ALM_001", "ALM_002", "ALM_003", "ALM_004", "ALM_005"]
        for i in range(1, initial_rows + 1):
            alarm_code = random.choice(alarm_codes)
            alarm_msg = f"报警信息 {i}"
            hours = 10 + (i // 1440)
            mins = (i % 1440) // 60
            secs = i % 60
            发生时间 = f"2026-07-15 {hours:02d}:{mins:02d}:{secs:02d}"
            level = random.randint(1, 5)
            cur.execute("""
                INSERT INTO mix_alarm (alarm_code, alarm_msg, "发生时间", level)
                VALUES (%s, %s, %s, %s)
            """, (alarm_code, alarm_msg, 发生时间, level))
        
        conn.commit()
        cur.close()
    finally:
        conn.close()

def add_incremental_data(dbname, source_name, new_rows=200):
    print(f"在 {dbname} 中添加增量数据（{new_rows} 行）")
    conn = connect(dbname)
    try:
        cur = conn.cursor()
        
        devices = [f"device_{i:04d}" for i in range(1, 51)]
        cur.execute("SELECT MAX(id) FROM energy_report")
        start_id = cur.fetchone()[0] or 0
        for i in range(start_id + 1, start_id + new_rows + 1):
            device_id = random.choice(devices)
            energy_value = round(random.uniform(0, 10000), 2)
            hours = 10 + ((i - 1) // 1440)
            mins = ((i - 1) % 1440) // 60
            secs = (i - 1) % 60
            report_time = f"2026-07-16 {hours:02d}:{mins:02d}:{secs:02d}"
            status = random.choice(["normal", "warning", "error"])
            cur.execute("""
                INSERT INTO energy_report (device_id, energy_value, report_time, status)
                VALUES (%s, %s, %s, %s)
            """, (device_id, energy_value, report_time, status))
        
        start_id = cur.execute("SELECT MAX(id) FROM mix_alarm")
        start_id = cur.fetchone()[0] or 0
        alarm_codes = ["ALM_001", "ALM_002", "ALM_003", "ALM_004", "ALM_005"]
        for i in range(start_id + 1, start_id + new_rows + 1):
            alarm_code = random.choice(alarm_codes)
            alarm_msg = f"增量报警 {i}"
            hours = 10 + ((i - 1) // 1440)
            mins = ((i - 1) % 1440) // 60
            secs = (i - 1) % 60
            发生时间 = f"2026-07-16 {hours:02d}:{mins:02d}:{secs:02d}"
            level = random.randint(1, 5)
            cur.execute("""
                INSERT INTO mix_alarm (alarm_code, alarm_msg, "发生时间", level)
                VALUES (%s, %s, %s, %s)
            """, (alarm_code, alarm_msg, 发生时间, level))
        
        conn.commit()
        cur.close()
    finally:
        conn.close()

def count_data(dbname):
    print(f"统计 {dbname} 数据:")
    conn = connect(dbname)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM energy_report")
        print(f"  energy_report: {cur.fetchone()[0]} 行")
        cur.execute("SELECT COUNT(*) FROM mix_alarm")
        print(f"  mix_alarm: {cur.fetchone()[0]} 行")
        cur.close()
    finally:
        conn.close()

if __name__ == "__main__":
    create_database("test_source_hangzhou")
    create_database("test_source_jiaxing")
    create_database("test_target")
    
    create_source_tables("test_source_hangzhou", "hangzhou")
    create_source_tables("test_source_jiaxing", "jiaxing")
    
    generate_test_data("test_source_hangzhou", "hangzhou", 5000)
    generate_test_data("test_source_jiaxing", "jiaxing", 3000)
    
    print("\n源库初始数据统计:")
    count_data("test_source_hangzhou")
    count_data("test_source_jiaxing")
    
    print("\n测试数据创建完成！")
    print("\n接下来可以运行：")
    print("1. 全量合并测试：python merge.py --config config_test.yaml")
    print("2. 添加增量数据：修改脚本中的 add_incremental_data 调用并运行")
    print("3. 增量合并测试：启用增量配置后运行")