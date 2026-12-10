"""把待送佇列即時送到 Google Sheet（透過 Apps Script 網頁應用程式）。

每筆完成、作廢、取消與日結都會進佇列，寫入後立刻叫醒這個背景執行緒送出；
送不出去就保留，每 30 秒重試，所以斷網也不會掉資料。
"""
import json
import re
import threading
import urllib.error
import urllib.request

from . import service

_wake = threading.Event()


def kick():
    _wake.set()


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


def build_report(conn, month):
    """設定頁「建立月報表」：在 Sheet 建好館方格式的月總表與 1日～31日（只放公式），
    並把這個月每天的日結重送一次，舊的日結也補上品項、支出明細等報表要用的欄位。"""
    endpoint, token, sheet_url = config(conn)
    if not (endpoint and token and sheet_url):
        raise service.PosError("請先設定 Google Sheet")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month or ""):
        raise service.PosError("月份格式要像 2026-12")
    with service.tx(conn):
        days = [r[0] for r in conn.execute("select business_date from business_days where business_date like ?", (month + "-%",))]
        for d in days:
            service.enqueue_day(conn, d)
    kick()
    try:
        call_sheet(endpoint, {"token": token, "sheetUrl": sheet_url, "action": "buildReport", "data": {"month": month}}, timeout=300)
    except RuntimeError as exc:
        if "不支援的動作" in str(exc):
            raise service.PosError("Apps Script 還是舊版，請先貼上新版 Code.gs 並重新部署", 409)
        raise service.PosError(f"建立月報表失敗：{exc}", 502)
    except (urllib.error.URLError, ValueError, TimeoutError, OSError) as exc:
        raise service.PosError(f"連不到 Apps Script：{exc}", 502)
    return {"ok": True, "month": month, "days": len(days)}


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
        while True:
            _wake.wait(timeout=30)
            _wake.clear()
            try:
                if flush(conn, lock) == 20:
                    _wake.set()   # 還有剩，馬上再送一輪
            except Exception as exc:   # 背景送出失敗不能讓服務掛掉
                print("Sheet 同步錯誤：", exc)
    threading.Thread(target=loop, name="sheet-sync", daemon=True).start()
