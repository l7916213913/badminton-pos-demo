"""發佈線上更新：把目前已推上 GitHub 的程式打成更新包，建立私人 repo 的 Release。

用法：python tools/release.py "這版改了什麼（館方在設定頁會看到）"
條件：工作目錄沒有未提交的修改、已 push、測試全過。需要已登入的 gh。
館方 POS 會在設定頁看到新版本，按「更新」才會換。
"""
import hashlib
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "installer"))
sys.path.insert(0, str(ROOT))
import build_package  # noqa: E402
from server import updater  # noqa: E402


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


def main():
    args = [a for a in sys.argv[1:] if a != "--allow-other-fail"]
    allow_other_fail = len(args) != len(sys.argv) - 1
    if not args or not args[0].strip():
        sys.exit('請寫更新說明：python tools/release.py "這版改了什麼" [--allow-other-fail]')
    notes = args[0].strip()
    if git("status", "--porcelain"):
        sys.exit("還有沒提交的修改，請先 commit 並 push")
    git("fetch", "-q", "origin")
    head = git("rev-parse", "HEAD")
    if head != git("rev-parse", "origin/main"):
        sys.exit("本機和 GitHub 上的 main 不一致，請先 push（或 pull）")
    # 先跑核心測試（算錢、結帳、開帳日結、資料庫升級）：錯了帳就不對，沒全過一律不准發版
    core = subprocess.run([sys.executable, "-m", "unittest", "tests.test_core", "-q"], cwd=ROOT, capture_output=True, text=True)
    if core.returncode:
        print(core.stderr[-3000:])
        sys.exit("核心測試（結帳、算錢）沒過，不發版")
    # 其他測試（Sheet 回寫、管理功能、線上更新…）：也要過；真的要先發，加 --allow-other-fail
    other = subprocess.run([sys.executable, "-m", "unittest", "tests.test_pos", "-q"], cwd=ROOT, capture_output=True, text=True)
    if other.returncode:
        print(other.stderr[-3000:])
        if not allow_other_fail:
            sys.exit("其他測試沒過（核心都過了，不影響算錢）。確定要先發版請加 --allow-other-fail")
        print("注意：其他測試沒過，照 --allow-other-fail 繼續發版")

    version = build_package.make_version()
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "app"
        build_package.stage_app_code(app, version)
        zip_path = Path(tmp) / f"pos-update-{version}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for f in sorted(app.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(app).as_posix())
        sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        body = f"{notes}\n\nsha256: {sha}"
        subprocess.run(["gh", "release", "create", f"v{version}", str(zip_path), "--repo", updater.DEFAULT_REPO,
                        "--target", head, "--title", version, "--notes", body], cwd=ROOT, check=True)
    print(f"已發佈 {version}（{zip_path.name}，sha256 {sha[:12]}…）。館方 POS 6 小時內會看到，或到設定頁按「檢查更新」。")


if __name__ == "__main__":
    main()
