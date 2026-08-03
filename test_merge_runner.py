
import sys
sys.path.insert(0, 'D:\\dbwork\\PGwork2.0')
import merge
config = merge.load_config('D:\\dbwork\\PGwork2.0\\config_test.yaml')
print('[TEST] 开始合并...', flush=True)
try:
    merge.run_merge_once(config, log_prefix='test', resume=False)
    print('[TEST] 合并完成', flush=True)
except Exception as e:
    print(f'[TEST] 合并异常: {e}', flush=True)
    raise
