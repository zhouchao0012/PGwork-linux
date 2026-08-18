"""PGwork test runner.

Default mode runs fast pytest tests with database calls mocked.
Use --integration when you intentionally want to create/drop local PostgreSQL
test databases.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def run_pytest(extra_args, *, run_db_tests=False):
    try:
        import pytest  # noqa: F401
    except ModuleNotFoundError:
        print("pytest is not installed. Install dependencies with:")
        print(f"  {sys.executable} -m pip install -r {PROJECT_ROOT / 'requirements.txt'}")
        return 2

    env = os.environ.copy()
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if run_db_tests:
        env["PGWORK_RUN_DB_TESTS"] = "1"

    cmd = [
        sys.executable,
        "-B",
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        *extra_args,
    ]
    return subprocess.run(cmd, cwd=PROJECT_ROOT, env=env).returncode


def main():
    parser = argparse.ArgumentParser(description="Run PGwork regression tests.")
    parser.add_argument(
        "--integration",
        action="store_true",
        help="run tests that create/drop local PostgreSQL databases",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="run fast tests plus integration tests",
    )
    parser.add_argument(
        "pytest_args",
        nargs=argparse.REMAINDER,
        help="extra arguments passed to pytest after --",
    )
    args = parser.parse_args()

    pytest_args = args.pytest_args
    if pytest_args and pytest_args[0] == "--":
        pytest_args = pytest_args[1:]

    if args.integration:
        selector = ["-m", "integration"]
        run_db_tests = True
    elif args.all:
        selector = []
        run_db_tests = True
    else:
        selector = ["-m", "not integration"]
        run_db_tests = False

    return run_pytest(["tests", *selector, *pytest_args], run_db_tests=run_db_tests)


if __name__ == "__main__":
    raise SystemExit(main())
