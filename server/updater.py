"""線上更新：從 GitHub 私人 repo 的 Release 檢查新版，老闆／開發者在設定頁手動按「更新」才會換。

流程：檢查 releases/latest → 下載更新包 → 比對 SHA-256 → 解壓到暫存 → 備份資料庫與目前程式
→ 只覆蓋程式檔（server、web、tools、google-apps-script 與根目錄的啟動檔），data 與 python 完全不碰
→ 重新啟動服務（啟動時資料庫自動升級）。新版有問題可以「還原上一版」。

金鑰（GitHub fine-grained token，只要該 repo 的 Contents 唯讀）存在本機資料庫，不進安裝包。
"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import backup, db, service
from .service import PosError

DEFAULT_REPO = "l7916213913/badminton-pos"
ASSET_RE = re.compile(r"^pos-update-[\w.]+\.zip$")
SHA_RE = re.compile(r"sha256:\s*([0-9a-fA-F]{64})")
MANAGED_DIRS = ("server", "web", "tools", "google-apps-script")
KEEP_NAMES = {"__pycache__"}
MAX_SIZE = 80 * 1024 * 1024
CHECK_EVERY = 6 * 3600
ADMIN_ROLES = service.ADMIN_ROLES

_wake = threading.Event()


# ---------- 版本 ----------
def current_version(root=None):
    f = Path(root or db.ROOT) / "VERSION.txt"
    try:
        return f.read_text(encoding="ascii").strip() or "dev"
    except OSError:
        return "dev"


def parse_version(text):
    nums = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in nums) if nums else ()


def is_newer(latest, current):
    if not parse_version(latest):
        return False
    if current == "dev":
        return True
    return parse_version(latest) > parse_version(current)


# ---------- 網路（測試時可替換） ----------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _headers(token, accept="application/vnd.github+json"):
    h = {"Accept": accept, "User-Agent": "pos-updater", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def http_json(url, token, timeout=15):
    req = urllib.request.Request(url, headers=_headers(token))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_download(url, token, timeout=60):
    """下載 Release 附件：GitHub 會轉址到外部儲存，轉址後不能再帶金鑰（否則會被拒絕）。"""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers=_headers(token, "application/octet-stream"))
    try:
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        location = exc.headers.get("Location")
        resp = urllib.request.urlopen(urllib.request.Request(location, headers={"User-Agent": "pos-updater"}), timeout=timeout)
    with resp:
        data = resp.read(MAX_SIZE + 1)
    if len(data) > MAX_SIZE:
        raise PosError("更新包太大，已停止下載")
    return data


# ---------- 設定 ----------
TOKEN_FILE = "update_token.txt"   # 放在 data 資料夾：不進 git、不進安裝包、更新也不會動


def _token_file():
    return db.DATA_DIR / TOKEN_FILE


TOKEN_RE = re.compile(r"\b(github_pat_[A-Za-z0-9_]+|gh[pousr]_[A-Za-z0-9]+)\b")


def _clean_token(text):
    """檔案裡可能多貼了標題或說明：只取出金鑰本身；認不出來又含非 ASCII 字元就當作沒有。"""
    text = (text or "").strip()
    m = TOKEN_RE.search(text)
    if m:
        return m.group(1)
    return text if text.isascii() and " " not in text and "\n" not in text else ""


def _env_token():
    """環境變數 POS_UPDATE_TOKEN，或程式資料夾的 .env（POS_UPDATE_TOKEN=...）。.env 不進 git、更新也不會覆蓋。"""
    if os.environ.get("POS_UPDATE_TOKEN", "").strip():
        return _clean_token(os.environ["POS_UPDATE_TOKEN"])
    try:
        for line in (db.ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "POS_UPDATE_TOKEN":
                return _clean_token(value.strip().strip('"').strip("'"))
    except OSError:
        pass
    return ""


def _config(conn):
    """金鑰順序：設定頁輸入的 → POS_UPDATE_TOKEN（環境變數或 .env）→ data\\update_token.txt。"""
    repo = (service.get_setting(conn, "update_repo") or DEFAULT_REPO).strip()
    token = _clean_token(service.get_setting(conn, "update_token")) or _env_token()
    if not token:
        try:
            token = _clean_token(_token_file().read_text(encoding="utf-8-sig"))
        except OSError:
            token = ""
    return repo, token


def _load(conn, key):
    try:
        return json.loads(service.get_setting(conn, key, "") or "{}")
    except ValueError:
        return {}


def _updates_dir():
    d = db.DATA_DIR / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _rollback_dirs():
    d = db.DATA_DIR / "updates"
    return sorted(d.glob("rollback-*"), key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []


def status(conn):
    repo, token = _config(conn)
    last = _load(conn, "update_last_check")
    cur = current_version()
    rb = _rollback_dirs()
    return {"current": cur, "repo": repo, "token_set": bool(token), "token_file": str(_token_file()),
            "token_from_file": bool(token) and not (service.get_setting(conn, "update_token") or "").strip(),"checked_at": last.get("at"), "error": last.get("error"),
            "latest": last.get("latest"), "notes": last.get("notes"), "published_at": last.get("published_at"),
            "available": bool(last.get("latest")) and is_newer(last.get("latest"), cur),
            "rollback": rb[0].name[len("rollback-"):] if rb else None, "last_update": _load(conn, "update_last") or None,
            "dev_folder": (db.ROOT / ".git").exists()}


def brief(conn, staff):
    """頁首用：只告訴老闆／開發者有沒有新版。"""
    if not staff or staff["role"] not in ADMIN_ROLES:
        return None
    s = status(conn)
    return {"available": True, "latest": s["latest"]} if s["available"] else None


def _require_admin(conn, staff):
    service.require(conn, staff, "MANAGE_SETTINGS")
    if staff["role"] not in ADMIN_ROLES:
        raise PosError("只有老闆或開發者可以管理系統更新", 403, code="NO_PERMISSION")


def view(conn, staff):
    _require_admin(conn, staff)
    return status(conn)


def save_config(conn, staff, repo, token):
    _require_admin(conn, staff)
    repo = (repo or "").strip() or DEFAULT_REPO
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise PosError("repo 格式要像 帳號/名稱")
    token = (token or "").strip()
    with db.tx(conn):
        service.set_setting(conn, "update_repo", repo)
        if token:
            service.set_setting(conn, "update_token", token)
        service.log(conn, staff, "系統設定", f"更新來源 → {repo}" + ("（已更換金鑰）" if token else ""))
    return status(conn)


# ---------- 檢查 ----------
def fetch_latest(repo, token):
    try:
        rel = http_json(f"https://api.github.com/repos/{repo}/releases/latest", token)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PosError("GitHub 金鑰無效或沒有權限，請到設定頁更新金鑰")
        if exc.code == 404:
            raise PosError("找不到更新來源（repo 名稱錯、金鑰看不到這個 repo，或還沒有發佈任何版本）")
        raise PosError(f"GitHub 回應錯誤 {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PosError(f"連不上 GitHub（網路有問題？）：{exc}")
    except (UnicodeError, ValueError):   # 例外訊息可能含金鑰，不能印出來
        raise PosError("金鑰格式不正確，請重新貼上（只要金鑰本身）")
    asset = next((a for a in rel.get("assets") or [] if ASSET_RE.match(a.get("name", ""))), None)
    m = SHA_RE.search(rel.get("body") or "")
    notes = SHA_RE.sub("", rel.get("body") or "").strip()
    return {"latest": str(rel.get("tag_name") or "").lstrip("vV"), "notes": notes[:2000], "published_at": rel.get("published_at"),
            "asset_url": asset and asset.get("url"), "asset_name": asset and asset.get("name"), "sha256": m and m.group(1).lower()}


def check(conn, lock=None):
    """查最新版並記下結果。網路呼叫時不拿鎖，櫃台不會卡住（lock=None 表示呼叫端已經拿著鎖）。"""
    def locked(fn):
        if lock is None:
            return fn()
        with lock:
            return fn()
    repo, token = locked(lambda: _config(conn))
    result = {"at": locked(lambda: service.stamp(conn))}
    if not token:
        result["error"] = "還沒設定 GitHub 金鑰"
    else:
        try:
            info = fetch_latest(repo, token)
            result.update({k: info[k] for k in ("latest", "notes", "published_at")})
            if not info["asset_url"] or not info["sha256"]:
                result["error"] = "最新版本缺少更新包或 SHA-256，請重新發版"
        except PosError as exc:
            result["error"] = str(exc)

    def save():
        with db.tx(conn):
            service.set_setting(conn, "update_last_check", json.dumps(result, ensure_ascii=False))
        return status(conn)
    return locked(save)


def start_worker(make_conn, lock, first_delay=60):
    def loop():
        conn = make_conn()
        _wake.wait(timeout=first_delay)
        while True:
            _wake.clear()
            try:
                check(conn, lock)
            except Exception as exc:   # 背景檢查失敗不能讓服務掛掉
                print("檢查更新錯誤：", exc, flush=True)
            _wake.wait(timeout=CHECK_EVERY)
    threading.Thread(target=loop, name="update-check", daemon=True).start()


# ---------- 套用 ----------
def _safe_extract(zip_bytes, dest):
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            parts = Path(name).parts
            if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
                raise PosError(f"更新包內有不安全的路徑：{info.filename}")
            if parts and parts[0] in ("data", "python"):
                raise PosError("更新包不能包含 data 或 python 資料夾")
        z.extractall(dest)


def _code_items(folder):
    """一份程式裡屬於「程式」的項目：管理的資料夾＋根目錄檔案（不含 data、python）。"""
    folder = Path(folder)
    items = [folder / d for d in MANAGED_DIRS if (folder / d).is_dir()]
    items += [f for f in folder.iterdir() if f.is_file()]
    return items


def _copy_code(src, dst, prune):
    """把 src 的程式覆蓋到 dst。prune=True 時，管理的資料夾裡 src 沒有的檔案會刪掉。"""
    src, dst = Path(src), Path(dst)
    for item in _code_items(src):
        target = dst / item.name
        if item.is_dir():
            if prune and target.is_dir():
                keep = {p.relative_to(item) for p in item.rglob("*")}
                for old in sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                    rel = old.relative_to(target)
                    if rel not in keep and not (set(rel.parts) & KEEP_NAMES):
                        old.rmdir() if old.is_dir() else old.unlink()
            shutil.copytree(item, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(item, target)
    _make_executable(dst)


def _make_executable(root):
    """Mac：更新包是 zip，解出來的檔案沒有「可執行」；啟動用的 .command 與 tools/*.sh 要補回來，不然雙擊會失敗。"""
    if os.name == "nt":
        return
    root = Path(root)
    for f in list(root.glob("*.command")) + list((root / "tools").glob("*.sh")):
        f.chmod(f.stat().st_mode | 0o755)


def _guard_folder():
    if (db.ROOT / ".git").exists():
        raise PosError("這是開發中的程式資料夾（有 .git），不能自動更新；請用 git pull")


def apply(conn, staff):
    _require_admin(conn, staff)
    _guard_folder()
    repo, token = _config(conn)
    if not token:
        raise PosError("還沒設定 GitHub 金鑰")
    cur = current_version()
    info = fetch_latest(repo, token)
    if not is_newer(info["latest"], cur):
        raise PosError(f"目前版本 {cur} 已經是最新")
    if not info["asset_url"] or not info["sha256"]:
        raise PosError("最新版本缺少更新包或 SHA-256，不能更新")

    try:
        data = http_download(info["asset_url"], token)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PosError(f"下載更新包失敗，沒有更新：{exc}")
    except (UnicodeError, ValueError):
        raise PosError("金鑰格式不正確，請重新貼上（只要金鑰本身）")
    if hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise PosError("更新包驗證失敗（SHA-256 不符），沒有更新；請重試或聯絡開發者")

    work = _updates_dir()
    staging = work / f"staging-{info['latest']}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        _safe_extract(data, staging)
        if not (staging / "server" / "app.py").is_file() or current_version(staging) != info["latest"]:
            raise PosError("更新包內容不完整或版本不符，沒有更新")

        bk = backup.run(conn, f"更新前（{cur} → {info['latest']}）")
        # 只有額外資料夾（隨身碟）失敗不擋；本機那份一定要成功
        if (bk.get("error") or "").startswith("備份失敗") or not Path(bk.get("file") or "").is_file():
            raise PosError(f"更新前備份資料庫失敗，沒有更新：{bk['error']}")

        for old in _rollback_dirs():
            shutil.rmtree(old, ignore_errors=True)
        rb = work / f"rollback-{cur}"
        rb.mkdir()
        _copy_code(db.ROOT, rb, prune=False)
        try:
            _copy_code(staging, db.ROOT, prune=True)
        except Exception as exc:
            _copy_code(rb, db.ROOT, prune=True)   # 換到一半失敗：放回原本的程式
            raise PosError(f"更新失敗，已放回原本的版本：{exc}")
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    with db.tx(conn):
        service.set_setting(conn, "update_last", json.dumps({"from": cur, "to": info["latest"], "at": service.stamp(conn),
                                                              "by": staff["name"], "kind": "更新"}, ensure_ascii=False))
        service.log(conn, staff, "系統更新", f"{cur} → {info['latest']}，重新啟動服務")
    schedule_restart()
    return {"ok": True, "from": cur, "to": info["latest"], "restarting": True}


def rollback(conn, staff):
    _require_admin(conn, staff)
    _guard_folder()
    dirs = _rollback_dirs()
    if not dirs:
        raise PosError("沒有可以還原的上一版")
    src = dirs[0]
    cur, prev = current_version(), src.name[len("rollback-"):]
    backup.run(conn, f"還原前（{cur} → {prev}）")
    _copy_code(src, db.ROOT, prune=True)
    shutil.rmtree(src, ignore_errors=True)
    with db.tx(conn):
        service.set_setting(conn, "update_last", json.dumps({"from": cur, "to": prev, "at": service.stamp(conn),
                                                              "by": staff["name"], "kind": "還原"}, ensure_ascii=False))
        service.log(conn, staff, "系統更新", f"還原上一版：{cur} → {prev}，重新啟動服務")
    schedule_restart()
    return {"ok": True, "from": cur, "to": prev, "restarting": True}


# ---------- 重新啟動 ----------
def restart_command(platform=None, root=None):
    """重新啟動要跑的指令與 Popen 參數。Windows 用 PowerShell 腳本，Mac 用 tools/mac.sh。"""
    platform = platform or sys.platform
    tools = Path(root or db.ROOT) / "tools"
    if platform == "win32":
        script = (f"Start-Sleep -Milliseconds 500; & '{tools / 'stop-pos.ps1'}' -Quiet; Start-Sleep -Seconds 1; "
                  f"& '{tools / 'start-pos.ps1'}' -NoBrowser -Quiet")
        # 不能加 DETACHED_PROCESS：PowerShell 沒有主控台會直接不執行（實測）。
        # Windows 父程序被停掉時子程序不會跟著結束，所以 CREATE_NO_WINDOW 就夠了。
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], {"creationflags": flags}
    # Mac：開新的 session，這個服務被停掉時重啟的腳本才不會跟著被收掉；路徑當參數傳，不怕空白
    script = 'sleep 0.5; /bin/bash "$0" stop --quiet; sleep 1; /bin/bash "$0" start --no-browser --quiet'
    return ["/bin/bash", "-c", script, str(tools / "mac.sh")], {"start_new_session": True}


def schedule_restart(delay=1.5):
    """回應送出後，另開一個獨立的程序停掉這個服務，再用新程式啟動。"""
    def go():
        time.sleep(delay)
        args, extra = restart_command()
        subprocess.Popen(args, cwd=str(db.ROOT), close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)
    threading.Thread(target=go, name="update-restart", daemon=True).start()
