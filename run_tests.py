"""test_core.py をテスト単位で並列に実行する。 python run_tests.py"""
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))


def names(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from names(t)
        else:
            yield t.id()


def run(name):
    r = subprocess.run([sys.executable, "-m", "unittest", name], cwd=HERE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env={**os.environ, "PYTHONUTF8": "1"})
    return name, r.returncode, r.stderr


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    ids = list(names(unittest.defaultTestLoader.loadTestsFromName("test_core")))
    with ThreadPoolExecutor(max(1, min(6, (os.cpu_count() or 2) // 2))) as ex:
        res = list(ex.map(run, ids))
    bad = [r for r in res if r[1]]
    for n, _, err in bad:
        print("FAIL", n, "\n", err)
    print(f"{len(res) - len(bad)}/{len(res)} 件成功")
    sys.exit(bool(bad))
