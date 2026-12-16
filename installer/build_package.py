"""產生安裝包：dist/CourtPOS-Setup-<時間>/ 與同名 .zip。只用標準函式庫，不需下載任何工具。

做法：把這台電腦的 Python（只取標準函式庫，不含 site-packages）一起打包，目標電腦不用裝 Python。
初始資料庫：有 data/seed.sqlite（正式商品清單）就用它，沒有才用 data/pos.sqlite；複製後清掉所有營業資料與這台電腦專屬的設定（Sheet 網址金鑰、模擬時間、備份資料夾），
保留商品、人員（含 PIN）、權限與其他設定。原資料庫不會被改動。

執行：py -3 installer/build_package.py
"""
import shutil
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
PY = Path(sys.base_prefix)

APP_DIRS = ["server", "web", "tools", "google-apps-script"]
APP_FILES = ["start-pos.cmd", "stop-pos.cmd", "設定開機自動啟動.cmd", "取消開機自動啟動.cmd", "README.md"]
SKIP_TOOLS = {"make_sounds.py", "make_import_sample.py", "export_public.py", "release.py"}
PY_SKIP_LIB = {"site-packages", "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "__pycache__", "lib2to3", "venv"}
PY_SKIP_DLLS = {"_tkinter.pyd", "tcl90.dll", "tcl9tk90.dll"}
BUSINESS_TABLES = ["transaction_lines", "transactions", "business_days", "expenses", "op_log", "outbox", "sessions",
                   "cash_counts", "shifts", "invoice_events", "invoices", "feedback",
                   "promotion_products", "promotions", "bundle_slot_products", "bundle_slots", "bundles"]
MACHINE_SETTINGS = ["sheet_endpoint", "sheet_token", "sheet_url", "clock_override", "backup_dir",
                    "update_token", "update_last_check", "update_last",
                    "sheet_code", "sheet_editable", "backup_last"]

INSTALL_CMD = '@echo off\r\nchcp 65001 >nul\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"\r\nif errorlevel 1 pause\r\n'
UNINSTALL_CMD = '@echo off\r\nchcp 65001 >nul\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\\uninstall.ps1"\r\n'


def ignore_cache(_dir, names):
    return [n for n in names if n == "__pycache__" or n.endswith(".pyc")]


def with_bom(path):
    """Windows PowerShell 5.1 讀沒有 BOM 的 .ps1 會當成 Big5，中文變亂碼；一律存成 UTF-8 BOM。"""
    data = path.read_bytes()
    if not data.startswith(b"\xef\xbb\xbf"):
        path.write_bytes(b"\xef\xbb\xbf" + data)


def copy_python(dest):
    dest.mkdir(parents=True)
    for f in PY.iterdir():
        if f.is_file() and f.suffix.lower() in (".exe", ".dll") or f.name == "LICENSE.txt":
            shutil.copy2(f, dest / f.name)
    (dest / "DLLs").mkdir()
    for f in (PY / "DLLs").iterdir():
        if f.name not in PY_SKIP_DLLS and not f.name.startswith("_test") and f.is_file():
            shutil.copy2(f, dest / "DLLs" / f.name)
    shutil.copytree(PY / "Lib", dest / "Lib", ignore=lambda d, names: [n for n in names if n in PY_SKIP_LIB or n.endswith(".pyc")])
    (dest / "Lib" / "site-packages").mkdir()


def seed_db(dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    seed = ROOT / "data" / "seed.sqlite"
    src = sqlite3.connect(seed if seed.exists() else ROOT / "data" / "pos.sqlite")
    out = sqlite3.connect(dest)
    src.backup(out)
    src.close()
    tables = {r[0] for r in out.execute("select name from sqlite_master where type = 'table'")}
    for t in BUSINESS_TABLES:
        if t in tables:
            out.execute(f"delete from {t}")
    out.execute(f"delete from settings where key in ({','.join('?' * len(MACHINE_SETTINGS))})", MACHINE_SETTINGS)
    out.execute("delete from settings where key = 'cash_target_last'")
    out.commit()
    out.execute("pragma journal_mode = delete")
    out.execute("vacuum")
    staff = out.execute("select name, role, active from staff order by id").fetchall()
    products = out.execute("select count(*) from products").fetchone()[0]
    out.close()
    return staff, products


def make_version(when=None):
    """1.0.年月日.時分：同一天發好幾版也比得出先後（線上更新靠這個比大小）。"""
    return "1.0." + (when or datetime.now()).strftime("%Y%m%d.%H%M")


def stage_app_code(app, version):
    """把程式檔（不含 python 與 data）放到 app 資料夾；安裝包與線上更新包共用。"""
    app.mkdir(parents=True, exist_ok=True)
    for d in APP_DIRS:
        shutil.copytree(ROOT / d, app / d, ignore=ignore_cache)
    for name in SKIP_TOOLS:
        (app / "tools" / name).unlink(missing_ok=True)
    for f in APP_FILES:
        shutil.copy2(ROOT / f, app / f)
    (app / "解除安裝.cmd").write_text(UNINSTALL_CMD, encoding="ascii")
    (app / "VERSION.txt").write_text(version, encoding="ascii")
    guide = (HERE / "安裝說明.txt").read_text(encoding="utf-8").replace("\n", "\r\n")
    (app / "安裝說明.txt").write_text(guide, encoding="utf-8-sig", newline="")
    for ps1 in app.rglob("*.ps1"):
        with_bom(ps1)
    return guide


def main():
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    version = make_version()
    out = ROOT / "dist" / f"CourtPOS-Setup-{stamp}"
    if out.exists():
        sys.exit(f"{out} 已存在，請稍後再跑")
    app = out / "app"
    guide = stage_app_code(app, version)
    (out / "安裝說明.txt").write_text(guide, encoding="utf-8-sig", newline="")

    print("複製 Python 執行環境…", PY)
    copy_python(app / "python")
    staff, products = seed_db(app / "data" / "pos.sqlite")

    shutil.copy2(HERE / "install.ps1", out / "install.ps1")
    (out / "安裝.cmd").write_text(INSTALL_CMD, encoding="ascii")
    for ps1 in list(out.rglob("*.ps1")):
        if "python" not in ps1.relative_to(out).parts[:2]:
            with_bom(ps1)

    zip_path = out.with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                z.write(f, Path(out.name) / f.relative_to(out))

    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"版本 {version}")
    print(f"資料夾：{out}（{size / 1024 / 1024:.0f} MB）")
    print(f"壓縮檔：{zip_path}（{zip_path.stat().st_size / 1024 / 1024:.0f} MB）")
    print(f"初始資料：商品 {products} 筆；人員 " + "、".join(f"{n}（{r}{'' if a else '，已停用'}）" for n, r, a in staff))


if __name__ == "__main__":
    main()
