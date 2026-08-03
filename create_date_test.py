import psycopg2
import random
import datetime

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

def create_test_db():
    print("创建日期增量测试数据库...")
    conn = connect()
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute("DROP DATABASE IF EXISTS test_date_increment")
        cur.execute("CREATE DATABASE test_date_increment")
        cur.close()
    finally:
        conn.close()

def create_test_table():
    print("创建测试表...")
    conn = connect("test_date_increment")
    try:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE sensor_data (
                id SERIAL PRIMARY KEY,
                sensor_id VARCHAR(50) NOT NULL,
                value NUMERIC(10,2) NOT NULL,
                collect_time TIMESTAMP NOT NULL
            )
        """)
        conn.commit()
        cur.close()
    finally:
        conn.close()

def generate_date_data():
    print("生成不同日期的测试数据...")
    conn = connect("test_date_increment")
    try:
        cur = conn.cursor()
        
        sensors = [f"sensor_{i:03d}" for i in range(1, 21)]
        
        base_time = datetime.datetime(2026, 7, 10, 0, 0, 0)
        for day_offset in range(7):
            for hour in range(24):
                for minute in range(5):
                    timestamp = base_time + datetime.timedelta(days=day_offset, hours=hour, minutes=minute)
                    sensor_id = random.choice(sensors)
                    value = round(random.uniform(0, 1000), 2)
                    cur.execute("""
                        INSERT INTO sensor_data (sensor_id, value, collect_time)
                        VALUES (%s, %s, %s)
                    """, (sensor_id, value, timestamp))
        
        conn.commit()
        cur.close()
    finally:
        conn.close()

def count_by_date():
    print("\n按日期统计数据:")
    conn = connect("test_date_increment")
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT DATE(collect_time), COUNT(*) 
            FROM sensor_data 
            GROUP BY DATE(collect_time) 
            ORDER BY DATE(collect_time)
        """)
        for row in cur.fetchall():
            print(f"  {row[0]}: {row[1]} 行")
        cur.close()
    finally:
        conn.close()

if __name__ == "__main__":
    create_test_db()
    create_test_table()
    generate_date_data()
    count_by_date()
    
    print("\n测试数据创建完成！")
    print("总数据量：7天 × 24小时 × 5分钟 = 840 行")