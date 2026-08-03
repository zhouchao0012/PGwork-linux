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

def create_test_db(dbname):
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

def create_test_table(dbname):
    print(f"创建测试表: {dbname}")
    conn = connect(dbname)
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

def generate_date_data(dbname, source_name):
    print(f"生成测试数据: {dbname}")
    conn = connect(dbname)
    try:
        cur = conn.cursor()
        
        sensors = [f"{source_name}_sensor_{i:03d}" for i in range(1, 21)]
        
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

def count_by_date(dbname):
    print(f"\n{dbname} 按日期统计:")
    conn = connect(dbname)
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
    create_test_db("test_date_source1")
    create_test_db("test_date_source2")
    create_test_db("test_date_target")
    
    create_test_table("test_date_source1")
    create_test_table("test_date_source2")
    
    generate_date_data("test_date_source1", "src1")
    generate_date_data("test_date_source2", "src2")
    
    count_by_date("test_date_source1")
    count_by_date("test_date_source2")
    
    print("\n测试数据创建完成！")