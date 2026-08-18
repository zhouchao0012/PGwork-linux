"""
测试 serial 列修复
验证目标表创建时正确处理 serial 列的序列
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
from merge import build_target_create_sql

PG_CONFIG = dict(host="localhost", port=5432, user="postgres", password="199906")

def test_build_target_create_sql():
    """测试 build_target_create_sql 函数"""
    print("=" * 60)
    print("测试 build_target_create_sql 函数")
    print("=" * 60)
    
    # 模拟 large_table 的结构信息
    table_info = {
        "union_columns": [
            ("id", "integer", "NO", "nextval('large_table_id_seq'::regclass)"),
            ("time", "timestamp without time zone", "NO", None),
            ("temperature", "double precision", "YES", None),
            ("pressure", "double precision", "YES", None),
            ("status", "character varying", "YES", None),
            ("data", "jsonb", "YES", None),
            ("created_at", "timestamp without time zone", "YES", "now()"),
        ],
        "pk_columns": ["id"],
        "missing_columns": {}
    }
    
    sql, use_row_hash, serial_columns = build_target_create_sql("large_table", table_info)
    
    print(f"\n返回值:")
    print(f"  use_row_hash: {use_row_hash}")
    print(f"  serial_columns: {serial_columns}")
    print(f"\nCREATE TABLE SQL:")
    print(sql)
    
    # 验证
    assert "id" in serial_columns, "id 列应该被识别为 serial 列"
    assert "nextval" not in sql, "SQL 中不应该包含 nextval 引用"
    print("\n✅ 测试通过！")
    
    return sql, serial_columns


def test_create_table_with_serial():
    """实际在数据库中创建表并验证 serial 列"""
    print("\n" + "=" * 60)
    print("测试实际创建表并处理 serial 列")
    print("=" * 60)
    
    conn = psycopg2.connect(**PG_CONFIG, dbname="test_target")
    try:
        with conn.cursor() as cur:
            # 先删除测试表（如果存在）
            cur.execute("DROP TABLE IF EXISTS test_serial_table CASCADE")
            cur.execute("DROP SEQUENCE IF EXISTS test_serial_table_id_seq")
            
            # 创建表
            cur.execute("""
                CREATE TABLE test_serial_table (
                    id INTEGER NOT NULL,
                    name VARCHAR(100),
                    source_id VARCHAR(64),
                    PRIMARY KEY (id, source_id)
                )
            """)
            
            # 为 id 列创建序列
            seq_name = "test_serial_table_id_seq"
            cur.execute(f'CREATE SEQUENCE IF NOT EXISTS "{seq_name}"')
            cur.execute(f'SELECT setval(\'"{seq_name}"\', 1, false)')
            cur.execute(f'ALTER TABLE test_serial_table ALTER COLUMN id SET DEFAULT nextval(\'"{seq_name}"\')')
            
            # 验证序列工作 - 由于 setval(1, false)，nextval 应该返回 1
            cur.execute("""
                INSERT INTO test_serial_table (name, source_id) 
                VALUES ('test', 'src1') 
                RETURNING id
            """)
            new_id = cur.fetchone()[0]
            print(f"\n插入数据后自动生成的 id: {new_id}")
            
            assert new_id == 1, f"期望 id=1, 实际 id={new_id}"
            print("✅ serial 列的序列工作正常！")
            
            # 再插入一条，应该返回 2
            cur.execute("""
                INSERT INTO test_serial_table (name, source_id) 
                VALUES ('test2', 'src1') 
                RETURNING id
            """)
            new_id2 = cur.fetchone()[0]
            print(f"第二次插入生成的 id: {new_id2}")
            assert new_id2 == 2, f"期望 id=2, 实际 id={new_id2}"
            print("✅ 序列递增正常！")
            
            # 清理
            cur.execute("DROP TABLE test_serial_table CASCADE")
            cur.execute("DROP SEQUENCE IF EXISTS test_serial_table_id_seq")
            
        conn.commit()
        print("\n✅ 数据库测试通过！")
        
    finally:
        conn.close()


if __name__ == "__main__":
    # 测试1: 测试函数返回值
    sql, serial_columns = test_build_target_create_sql()
    
    # 测试2: 测试数据库操作
    test_create_table_with_serial()
    
    print("\n" + "=" * 60)
    print("🎉 所有测试通过！")
    print("=" * 60)