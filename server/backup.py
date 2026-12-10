"""資料庫自動備份：每次日結後備份一份到本機 backups\\，再複製一份到設定頁指定的資料夾（隨身碟或雲端同步資料夾）。

備份失敗不會擋住日結，只會記下錯誤，設定頁與頁首會提醒。
"""
import json
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from . import service


def _db_path(conn):
    for row in conn.execute("pragma database_list"):
        if row["name"] == "main":
            return Path(row["file"])
    raise RuntimeError("找不到資料庫檔案")


def backup_dir(conn):
    return _db_path(conn).parent / "backups"


def status(conn):
    try:
        info = json.loads(service.get_setting(conn, "backup_last", "") or "{}")
    except ValueError:
        info = {}
    return info


def run(conn, reason="日結"):
    """用 SQLite 線上備份 API 複製，服務開著也安全。回傳狀態 dict。"""
    folder = backup_dir(conn)
    folder.mkdir(parents=True, exist_ok=True)
    when = service.now(conn)
    target = folder / f"pos-{when:%Y%m%d-%H%M}.sqlite"
    info = {"at": service.stamp(conn), "reason": reason, "file": str(target), "copied_to": None, "error": None}
    try:
        dest = sqlite3.connect(target)
        try:
            conn.backup(dest)
        finally:
            dest.close()
        keep = int(service.get_setting(conn, "backup_keep_days") or 30)
        limit = datetime.now() - timedelta(days=keep)
        for old in folder.glob("pos-*.sqlite"):
            if old != target and datetime.fromtimestamp(old.stat().st_mtime) < limit:
                old.unlink(missing_ok=True)
        extra = (service.get_setting(conn, "backup_dir") or "").strip()
        if extra:
            extra_path = Path(extra)
            if not extra_path.is_dir():
                info["error"] = f"額外備份資料夾「{extra}」不存在（隨身碟沒插？），只備份在本機"
            else:
                shutil.copy2(target, extra_path / target.name)
                info["copied_to"] = str(extra_path / target.name)
    except Exception as exc:   # 備份失敗不能讓日結失敗
        info["error"] = f"備份失敗：{exc}"
    with service.tx(conn):
        service.set_setting(conn, "backup_last", json.dumps(info, ensure_ascii=False))
    return info
