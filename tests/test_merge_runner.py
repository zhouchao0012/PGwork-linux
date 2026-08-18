
import sys
import os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import merge


def main():
    config = merge.load_config(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config_test.yaml'))
    print('[TEST] 开始合并...', flush=True)
    try:
        merge.run_merge_once(config, log_prefix='test', resume=False)
        print('[TEST] 合并完成', flush=True)
    except Exception as e:
        print(f'[TEST] 合并异常: {e}', flush=True)
        raise


if __name__ == "__main__":
    main()
