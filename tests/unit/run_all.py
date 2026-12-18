"""依次运行 tests/unit/test_*.py（每个测试文件独立进程，离线、不依赖外部服务）。"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> int:
    files = sorted(HERE.glob("test_*.py"))
    failed = []
    for path in files:
        print(f"\n=== {path.name} ===")
        code = subprocess.run([sys.executable, str(path)]).returncode
        if code != 0:
            failed.append(path.name)
    print("\n" + "=" * 48)
    if failed:
        print(f"失败 {len(failed)}/{len(files)}: {', '.join(failed)}")
        return 1
    print(f"全部通过（{len(files)} 个测试文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())