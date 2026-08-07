import os
import shutil

# 需要删除的 pathlib 相关文件
files_to_remove = [
    r"D:\anaconda3\2024\Lib\site-packages\pathlib.py",
    r"D:\anaconda3\2024\Lib\site-packages\pathlib-1.0.1.dist-info",
    r"D:\anaconda3\2024\Lib\site-packages\__pycache__\pathlib.cpython-311.pyc",
]

for path in files_to_remove:
    try:
        if os.path.isfile(path):
            os.remove(path)
            print(f"已删除文件: {path}")
        elif os.path.isdir(path):
            shutil.rmtree(path)
            print(f"已删除目录: {path}")
        else:
            print(f"不存在: {path}")
    except Exception as e:
        print(f"删除失败 {path}: {e}")

print("\n清理完成")
