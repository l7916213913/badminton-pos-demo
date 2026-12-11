"""產生 GitHub Pages 展示版網站（不用伺服器，Python 程式在瀏覽器裡跑）。

用法：python tools/build_pages.py [輸出資料夾，預設 _site]
- web/ 整包複製，頁面裡的絕對路徑（/checkout.html、/assets/...）改成相對路徑，
  因為 Pages 網址會多一層 repo 名稱（/repo-name/checkout.html）。
- 每一頁在 common.js 前面加上 demo/demo.js，由它把 /api/* 交給瀏覽器裡的 Python。
- server/*.py 與 demo/pyapi.py 放到 py/，demo.js 依 py/files.json 載入。
"""
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ABS_PATH = re.compile(r"""(["'`])/(assets/|sounds/|\$\{|[A-Za-z0-9_-]+\.html)""")


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "_site").resolve()
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "web", out)

    for f in list(out.rglob("*.html")) + list(out.rglob("*.js")):
        text = ABS_PATH.sub(r"\1./\2", f.read_text(encoding="utf-8"))
        if f.suffix == ".html":
            text = text.replace('<script src="./assets/common.js"></script>',
                                '<script src="./demo/demo.js"></script>\n<script src="./assets/common.js"></script>')
        f.write_text(text, encoding="utf-8")

    (out / "demo").mkdir()
    shutil.copy2(ROOT / "demo" / "demo.js", out / "demo" / "demo.js")
    files = [p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "server").glob("*.py"))] + ["demo/pyapi.py"]
    for rel in files:
        dest = out / "py" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dest)
    (out / "py" / "VERSION.txt").write_text("demo", encoding="ascii")
    (out / "py" / "files.json").write_text(json.dumps(files + ["VERSION.txt"]), encoding="utf-8")

    graph = ROOT / "docs" / "graph" / "graph.html"   # 程式碼關係圖（graphify 產出），README 連到這裡
    if graph.exists():
        (out / "graph").mkdir()
        shutil.copy2(graph, out / "graph" / "index.html")

    (out / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=./login.html">'
        '<a href="./login.html">進入展示版</a>', encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"展示版網站已輸出到 {out}（{len(files)} 個 Python 檔）")


if __name__ == "__main__":
    main()
