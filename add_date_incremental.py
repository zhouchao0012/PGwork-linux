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

def add_incremental_data(dbname, source_name):
    print(f"在 {dbname} 中添加增量数据...")
    conn = connect(dbname)
    try:
        cur = conn.cursor()
        
        sensors = [f"{source_name}_sensor_{i:03d}" for i in range(1, 21)]
        
        base_time = datetime.datetime(2026, 7, 16, 0, 0, 0)
        for hour in range(6):
            for minute in range(5):
                timestamp = base_time + datetime.timedelta(hours=hour, minutes=minute)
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
        cur.execute("SELECT COUNT(*) FROM sensor_data")
        print(f"  总计: {cur.fetchone()[0]} 行")
        cur.close()
    finally:
        conn.close()

if __name__ == "__main__":
    add_incremental_data("test_date_source1", "src1")
    add_incremental_data("test_date_source2", "src2")
    
    count_by_date("test_date_source1")
    count_by_date("test_date_source2")
    
    print("\n增量数据添加完成！")
    print("新增数据：6小时 × 5分钟 = 30 行/库")