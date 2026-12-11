"""量自動測試實際執行到 server/ 的哪些程式行（只用標準函式庫，不用裝 coverage）。

用法：py -3 tools/coverage_report.py
輸出一張 Markdown 表：每個檔案「核心測試」與「全部測試」各執行到幾行。
README 與 docs/TESTS.md 裡的覆蓋率就是這支跑出來的。
"""
import json
import os
import subprocess
import sys
import threading
import trace
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "server"


def measure(target):
    """在子行程裡跑：target 是 tests.test_core 或 all。回傳 {檔名: [執行到, 可執行]}。"""
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    hits = {}
    prefix = str(SERVER)

    def tracer(frame, event, arg):
        if not frame.f_code.co_filename.startswith(prefix):
            return None

        def local(fr, ev, a):
            if ev == "line":
                hits.setdefault(fr.f_code.co_filename, set()).add(fr.f_lineno)
            return local
        return local

    sys.settrace(tracer)
    threading.settrace(tracer)
    loader = unittest.defaultTestLoader
    suite = loader.discover("tests") if target == "all" else loader.loadTestsFromName(target)
    with open(os.devnull, "w") as sink:
        result = unittest.TextTestRunner(stream=sink).run(suite)
    sys.settrace(None)
    files = {}
    for p in sorted(SERVER.glob("*.py")):
        if p.name == "__init__.py":
            continue
        exe = set(trace._find_executable_linenos(str(p)))
        files[p.name] = [len(hits.get(str(p), set()) & exe), len(exe)]
    return {"tests": result.testsRun, "failed": len(result.failures) + len(result.errors), "files": files}


def run(target):
    out = subprocess.run([sys.executable, __file__, "--measure", target], cwd=ROOT, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def pct(h, n):
    return f"{h * 100 // n}%" if n else "—"


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--measure":
        print(json.dumps(measure(sys.argv[2])))
        return
    core, full = run("tests.test_core"), run("all")
    print(f"核心 {core['tests']} 個（失敗 {core['failed']}）、全部 {full['tests']} 個（失敗 {full['failed']}）\n")
    print("| 檔案 | 可執行行數 | 核心測試 | 全部測試 |")
    print("| --- | ---: | ---: | ---: |")
    tot = [0, 0, 0]
    for name, (h, n) in full["files"].items():
        c = core["files"][name][0]
        tot[0] += c; tot[1] += h; tot[2] += n
        print(f"| `{name}` | {n} | {pct(c, n)} | {pct(h, n)} |")
    print(f"| **合計** | {tot[2]} | {pct(tot[0], tot[2])} | {pct(tot[1], tot[2])} |")


if __name__ == "__main__":
    main()
