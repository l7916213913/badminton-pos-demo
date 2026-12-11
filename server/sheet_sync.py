"""把待送佇列即時送到 Google Sheet（透過 Apps Script 網頁應用程式）。

每筆完成、作廢、取消與日結都會進佇列，寫入後立刻叫醒這個背景執行緒送出；
送不出去就保留，每 30 秒重試，所以斷網也不會掉資料。
"""
import contextlib
import functools
import json
import re
import threading
import time
import urllib.error
import urllib.request

from . import db, service

_wake = threading.Event()
_code_wake = threading.Event()
CODE_DIR = db.ROOT / "google-apps-script"
CODE_CHECK_EVERY = 6 * 3600   # 平常每 6 小時看一次 Sheet 程式版本；POS 一啟動（含更新後重開）也會先看一次
NET_ERRORS = (urllib.error.URLError, ValueError, TimeoutError, OSError)


def kick():
    _wake.set()


def kick_code():
    _code_wake.set(); _wake.set()


def call_sheet(endpoint, body, timeout=30):   # 建月報表時 Apps Script 會被佔住一陣子
    req = urllib.request.Request(endpoint, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:   # Apps Script 會 302 轉址，urllib 會自動跟
        data = json.loads(resp.read().decode("utf-8") or "{}")
    if not data.get("ok"):
        raise RuntimeError(data.get("error") or "Apps Script 回傳失敗")
    return data


def config(conn):
    return (service.get_setting(conn, "sheet_endpoint"), service.get_setting(conn, "sheet_token"), service.get_setting(conn, "sheet_url"))


def test_connection(endpoint, token, sheet_url):
    """設定頁「測試連線」：只確認能打開這份 Sheet，不寫資料。"""
    return call_sheet(endpoint, {"token": token, "sheetUrl": sheet_url, "action": "ping"})


def build_report(conn, month, editable=False):
    """設定頁「建立月報表」：在 Sheet 建好館方格式的月總表與 1日～31日（只放公式），
    並把這個月每天的日結重送一次，舊的日結也補上品項、支出明細等報表要用的欄位。
    editable：另外產生一份只有數字的可編輯版新檔（館方手改用），回傳它的網址。"""
    endpoint, token, sheet_url = config(conn)
    if not (endpoint and token and sheet_url):
        raise service.PosError("請先設定 Google Sheet")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month or ""):
        raise service.PosError("月份格式要像 2026-12")
    with service.tx(conn):
        days = [r[0] for r in conn.execute("select business_date from business_days where business_date like ?", (month + "-%",))]
        for d in days:
            service.enqueue_day(conn, d)
    data = {"month": month}
    if editable:
        flush(conn, contextlib.nullcontext(), limit=500)   # 可編輯版是當下數字的快照：日結要先送到 Sheet
        data["editable"] = True
    else:
        kick()
    try:
        r = call_sheet(endpoint, {"token": token, "sheetUrl": sheet_url, "action": "buildReport", "data": data}, timeout=300)
    except RuntimeError as exc:
        if "不支援的動作" in str(exc):
            raise service.PosError("Apps Script 還是舊版，請先貼上新版 Code.gs 並重新部署", 409)
        raise service.PosError(f"建立月報表失敗：{exc}", 502)
    except (urllib.error.URLError, ValueError, TimeoutError, OSError) as exc:
        raise service.PosError(f"連不到 Apps Script：{exc}", 502)
    out = {"ok": True, "month": month, "days": len(days)}
    if editable:
        if not (isinstance(r, dict) and str(r.get("editableUrl", "")).startswith("https://docs.google.com/")):
            raise service.PosError("Sheet 程式還是舊版，不會產生可編輯版；請到下面「Sheet 程式」按「檢查」更新後再試", 409)
        out["editable"] = {"month": month, "url": r["editableUrl"], "name": r.get("editableName", ""), "at": service.stamp(conn)}
        with service.tx(conn):
            service.set_setting(conn, "sheet_editable", json.dumps(out["editable"], ensure_ascii=False))
    return out


# ---------- Sheet 程式（Code.gs）自動更新 ----------
@functools.lru_cache(maxsize=1)   # 程式檔只會在更新後重開時換掉
def local_code_version():
    m = re.search(r"var CODE_VERSION = (\d+);", (CODE_DIR / "Code.gs").read_text(encoding="utf-8"))
    return int(m.group(1)) if m else 0


def code_files():
    return [{"name": "Code", "type": "SERVER_JS", "source": (CODE_DIR / "Code.gs").read_text(encoding="utf-8")},
            {"name": "appsscript", "type": "JSON", "source": (CODE_DIR / "appsscript.json").read_text(encoding="utf-8")}]


def deployment_id(endpoint):
    m = re.search(r"/macros/(?:[^/]+/)*s/([^/]+)/exec", endpoint or "")
    return m.group(1) if m else None


def _save_code_status(conn, lock, status):
    status["checked_at"] = service.stamp(conn)
    with lock:
        with service.tx(conn):
            service.set_setting(conn, "sheet_code", json.dumps(status, ensure_ascii=False))


def check_code(conn, lock, update=True):
    """看 Sheet 上的 Code.gs 是第幾版；比這版 POS 附的舊、又已開啟自動更新，就推新版並重建月報表。
    結果存在設定 sheet_code，設定頁顯示用。失敗不影響交易回寫。"""
    with lock:
        endpoint, token, sheet_url = config(conn)
    if not (endpoint and token and sheet_url):
        return None
    base = {"token": token, "sheetUrl": sheet_url}
    local = local_code_version()
    status = {"local": local, "remote": None, "can_self_update": False, "reason": "", "script_id": None, "state": "checking", "message": ""}
    try:
        try:
            info = call_sheet(endpoint, {**base, "action": "info"})
        except RuntimeError as exc:
            if "不支援的動作" not in str(exc):
                raise
            info = {"version": 0, "canSelfUpdate": False, "reason": "Sheet 上是還沒有自動更新功能的舊版"}
        status.update(remote=info.get("version", 0), can_self_update=bool(info.get("canSelfUpdate")),
                      reason=info.get("reason") or "", script_id=info.get("scriptId"))
        if status["remote"] >= local:
            status.update(state="ok", message="Sheet 程式是最新版")
        elif not status["can_self_update"]:
            status.update(state="manual", message="Sheet 程式比較舊，要照下面的步驟手動更新一次")
        elif not update:
            status.update(state="outdated", message="有新版 Sheet 程式，按「檢查並更新」就會推上去")
        else:
            dep = deployment_id(endpoint)
            if not dep:
                raise RuntimeError("看不懂 Apps Script 網址，請確認是「…/macros/s/…/exec」")
            call_sheet(endpoint, {**base, "action": "selfUpdate", "data": {"files": code_files(), "deploymentId": dep, "label": f"v{local}"}}, timeout=120)
            after = call_sheet(endpoint, {**base, "action": "info"})
            status["remote"] = after.get("version", 0)
            if status["remote"] < local:
                raise RuntimeError("推上去了，但 Sheet 還是回報舊版，請到 Apps Script「管理部署作業」確認")
            status.update(state="updated", message=f"已自動更新到第 {local} 版")
            month = after.get("reportMonth")
            if month:
                build_report(conn, month)   # 版面可能改了：照原本顯示的月份重建一次
                status["message"] += f"，並重建 {month} 月報表"
    except (RuntimeError, service.PosError) as exc:
        status.update(state="failed", message=f"Sheet 程式檢查或更新失敗：{exc}")
    except NET_ERRORS:
        status.update(state="failed", message="連不到 Apps Script（網路斷了或網址有誤），稍後會自動再試")
    _save_code_status(conn, lock, status)
    return status


def flush(conn, lock, limit=20):
    """讀佇列、寫結果時拿鎖；呼叫網路時不拿鎖，櫃台不會因為 Sheet 慢而卡住。"""
    with lock:
        endpoint, token, sheet_url = config(conn)
        if not (endpoint and token and sheet_url):
            return 0
        rows = [dict(r) for r in conn.execute("select * from outbox where status = 'PENDING' order by id limit ?", (limit,))]
    sent = 0
    actions = {"transaction": "upsertTransaction", "day": "upsertDay", "feedback": "upsertFeedback"}
    for row in rows:
        action = actions.get(row["kind"], "upsertDay")
        try:
            call_sheet(endpoint, {"token": token, "sheetUrl": sheet_url, "action": action, "data": json.loads(row["payload"])})
            with lock:
                # 送出期間若內容又被更新（例如剛作廢），payload 不同就留給下一輪再送
                conn.execute("update outbox set status = 'SENT', attempts = attempts + 1, last_error = null, sent_at = ? where id = ? and payload = ?",
                             (service.stamp(conn), row["id"], row["payload"]))
            sent += 1
        except RuntimeError as exc:
            if "不支援的動作" in str(exc):
                # Apps Script 還是舊版（沒有問題回報分頁）：這筆先擱著，不擋住後面的交易
                with lock:
                    conn.execute("update outbox set status = 'UNSUPPORTED', attempts = attempts + 1, last_error = ? where id = ?",
                                 ("Apps Script 是舊版，請重新部署新版 Code.gs", row["id"]))
                continue
            with lock:
                conn.execute("update outbox set attempts = attempts + 1, last_error = ? where id = ?", (str(exc)[:300], row["id"]))
            break
        except (urllib.error.URLError, ValueError, TimeoutError, OSError) as exc:
            with lock:
                conn.execute("update outbox set attempts = attempts + 1, last_error = ? where id = ?", (str(exc)[:300], row["id"]))
            break   # 網路或設定有問題時後面也會失敗，等下一輪
    return sent


def start_worker(make_conn, lock):
    def loop():
        conn = make_conn()
        next_code_check = 0
        while True:
            if _code_wake.is_set() or time.time() >= next_code_check:
                _code_wake.clear()
                next_code_check = time.time() + CODE_CHECK_EVERY
                try:
                    check_code(conn, lock)
                except Exception as exc:
                    print("Sheet 程式檢查錯誤：", exc)
            _wake.wait(timeout=30)
            _wake.clear()
            try:
                if flush(conn, lock) == 20:
                    _wake.set()   # 還有剩，馬上再送一輪
            except Exception as exc:   # 背景送出失敗不能讓服務掛掉
                print("Sheet 同步錯誤：", exc)
    threading.Thread(target=loop, name="sheet-sync", daemon=True).start()
