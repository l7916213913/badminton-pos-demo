"""本機 HTTP 服務：提供 web/ 底下的頁面與 /api/* JSON。只聽 127.0.0.1，只有這台 POS 用。

啟動：雙擊 start-pos.cmd（背景執行，系統匣有圖示）；開發時也可以 py -3 -m server.app
"""
import base64
import contextlib
import json
import mimetypes
import os
import sys
import threading
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import backup, db, service, sheet_sync, updater, xlsx
from .service import PosError

WEB = db.ROOT / "web"
PORT = int(os.environ.get("POS_PORT", "3200"))
COOKIE = "pos_session"
LOCK = threading.Lock()     # 一次只處理一個寫入，單櫃台夠用，也避免同時改同一張單
CONN = None
APP_ID = "courtpos"

PUBLIC = {("GET", "/api/setup"), ("POST", "/api/setup"), ("GET", "/api/staff"), ("POST", "/api/login"), ("GET", "/api/health")}


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _q(query, key):
    return (query.get(key) or [None])[0]


def route(method, path, staff, body, query, token):
    c, s = CONN, service
    key = (method, path)
    if key == ("GET", "/api/health"):
        return {"app": APP_ID, "status": "ready", "pid": os.getpid(), "version": updater.current_version()}
    if key == ("GET", "/api/setup"):
        return {"needs_setup": s.needs_setup(c)}
    if key == ("POST", "/api/setup"):
        s.setup_first_manager(c, body.get("name"), body.get("pin")); return {"ok": True}
    if key == ("GET", "/api/staff"):
        return {"staff": s.list_staff(c)}
    if key == ("POST", "/api/login"):
        tok = s.login(c, _int(body.get("staff_id")), body.get("pin"))
        return {"ok": True, "next": s.landing_page(c), "_token": tok}
    if key == ("POST", "/api/logout"):
        s.logout(c, token); return {"ok": True, "_clear": True}
    if key == ("GET", "/api/me"):
        return {"staff": staff, "perms": s.my_permissions(c, staff), "now": s.stamp(c), "business_date": s.business_date(c),
                "day": s.day_state(c), "clock_override": s.get_setting(c, "clock_override", ""), "sync": s.sync_status(c),
                "scan_volume": int(s.get_setting(c, "scan_volume") or 70),
                "backup": backup.status(c), "update": updater.brief(c, staff)}
    if key == ("GET", "/api/catalog"):
        return s.catalog(c)

    # 開帳
    if key == ("GET", "/api/cash"):
        return s.cash_view(c, staff)
    if key == ("POST", "/api/cash/open"):
        s.open_day(c, staff, _int(body.get("target")), body.get("denoms"), body.get("note"), body.get("confirmed")); return s.cash_view(c, staff)
    if key == ("POST", "/api/cash/correct"):
        s.correct_open(c, staff, _int(body.get("target")), body.get("denoms"), body.get("note"), body.get("confirmed")); return s.cash_view(c, staff)

    if key == ("POST", "/api/cash/late"):
        s.open_late(c, staff, body.get("denoms"), body.get("note"), body.get("confirmed")); sheet_sync.kick(); return s.cash_view(c, staff)

    # 結帳
    if key == ("GET", "/api/cart"):
        return s.cart_view(c, staff)
    if method == "POST" and path.startswith("/api/cart/"):
        act = path[len("/api/cart/"):]
        result = None
        if act == "scan": result = {"added": s.add_product(c, staff, barcode=body.get("barcode"))}
        elif act == "add": result = {"added": s.add_product(c, staff, product_id=_int(body.get("product_id")))}
        elif act == "activity": result = {"added": s.add_activity(c, staff, body.get("name"), _int(body.get("amount")))}
        elif act == "qty": s.change_qty(c, staff, _int(body.get("line_id")), 1 if body.get("delta") == 1 else -1)
        elif act == "setqty": s.set_qty(c, staff, _int(body.get("line_id")), _int(body.get("qty")))
        elif act == "price": s.set_line_price(c, staff, _int(body.get("line_id")), _int(body.get("price")) if body.get("price") is not None else None, body.get("reason"))
        elif act == "manual": s.set_manual(c, staff, _int(body.get("amount")), body.get("reason"))
        elif act == "parking" and "add" in body: s.add_car(c, staff, _int(body.get("add")))
        elif act == "parking": s.set_parking(c, staff, _int(body.get("hours")), _int(body.get("car", 0)))
        elif act == "lock": s.lock(c, staff)
        elif act == "unlock": s.unlock(c, staff)
        elif act == "complete":
            result = s.complete(c, staff, body.get("method"), _int(body.get("received")), body.get("confirmed"), body.get("invoice"))
            sheet_sync.kick()
        elif act == "cancel": s.cancel_draft(c, staff); sheet_sync.kick()
        else: raise PosError("不支援的操作", 404)
        view = s.cart_view(c, staff)
        view["result"] = result
        return view

    # 交易紀錄、補開發票
    if key == ("GET", "/api/transactions"):
        return s.list_transactions(c, staff, _q(query, "date"))
    if key == ("POST", "/api/transactions/void"):
        s.void(c, staff, body.get("id"), body.get("reason")); sheet_sync.kick(); return {"ok": True}
    if key == ("GET", "/api/invoice-preview"):
        return s.invoice_preview(c, staff, _q(query, "date"), _q(query, "tx"))

    # 日結
    if key == ("GET", "/api/day"):
        return s.day_page(c, staff)
    if key == ("POST", "/api/day/update"):
        s.update_day(c, staff, body); sheet_sync.kick(); return s.day_page(c, staff)
    if key == ("POST", "/api/day/expense"):
        s.add_expense(c, staff, body.get("category"), _int(body.get("amount")), body.get("note"), body.get("method")); sheet_sync.kick(); return s.day_page(c, staff)
    if key == ("POST", "/api/day/expense/update"):
        s.update_expense(c, staff, _int(body.get("id")), body.get("category"), _int(body.get("amount")), body.get("note"), body.get("method"))
        sheet_sync.kick(); return s.day_page(c, staff)
    if key == ("POST", "/api/day/expense/delete"):
        s.delete_expense(c, staff, _int(body.get("id"))); sheet_sync.kick(); return s.day_page(c, staff)
    if key == ("POST", "/api/day/handover"):
        s.handover(c, staff, body.get("denoms"), body.get("note"), body.get("confirmed")); sheet_sync.kick(); return s.day_page(c, staff)
    if key == ("POST", "/api/day/handover/cancel"):
        s.cancel_handover(c, staff); sheet_sync.kick(); return s.day_page(c, staff)
    if key == ("POST", "/api/day/close"):
        s.close_day(c, staff); sheet_sync.kick()
        view = s.day_page(c, staff)
        view["backup"] = backup.run(c, "日結")
        return view
    if key == ("POST", "/api/day/reopen"):
        s.reopen_day(c, staff, body.get("reason")); sheet_sync.kick(); return s.day_page(c, staff)

    # 問題回報
    if key == ("GET", "/api/feedback"):
        return s.list_feedback(c)
    if key == ("POST", "/api/feedback"):
        s.create_feedback(c, staff, body.get("category"), body.get("message")); sheet_sync.kick(); return s.list_feedback(c)

    # 商品、折扣
    if key == ("POST", "/api/products"):
        s.create_product(c, staff, body.get("barcode"), body.get("name"), body.get("category"), _int(body.get("price"))); return s.catalog(c)
    if key == ("POST", "/api/products/import"):
        return s.import_products(c, staff, body.get("text"), bool(body.get("apply")))
    if key == ("POST", "/api/products/import-xlsx"):
        s.require(c, staff, "MANAGE_PRODUCTS")
        try:
            text = xlsx.to_import_text(base64.b64decode(body.get("data") or ""))
        except (ValueError, KeyError) as exc:
            raise PosError(f"讀不到這個 Excel 檔：{exc}")
        result = s.import_products(c, staff, text, bool(body.get("apply")))
        result["text"] = text
        return result
    if key == ("POST", "/api/products/update"):
        s.update_product(c, staff, _int(body.get("id")), _int(body.get("price")) if "price" in body else None,
                         body.get("active") if "active" in body else None, body.get("note") if "note" in body else None,
                         body.get("name") if "name" in body else None); return s.catalog(c)
    if key == ("POST", "/api/partners"):
        s.create_partner(c, staff, body.get("partner"), _int(body.get("price")), body.get("note")); return s.catalog(c)
    if key == ("POST", "/api/products/delete"):
        s.delete_product(c, staff, _int(body.get("id"))); return s.catalog(c)
    if key == ("POST", "/api/promotions"):
        s.create_promotion(c, staff, body); return s.catalog(c)
    if key == ("POST", "/api/promotions/end"):
        s.end_promotion(c, staff, _int(body.get("id"))); return s.catalog(c)
    if key == ("POST", "/api/bundles"):
        s.create_bundle(c, staff, body); return s.catalog(c)
    if key == ("POST", "/api/bundles/end"):
        s.end_bundle(c, staff, _int(body.get("id"))); return s.catalog(c)

    # 人員與權限
    if key == ("GET", "/api/staff/all"):
        s.require(c, staff, "MANAGE_USERS"); return {"staff": s.list_staff(c, include_inactive=True)}
    if key == ("POST", "/api/staff"):
        s.create_staff(c, staff, body.get("name"), body.get("role"), body.get("pin")); return {"staff": s.list_staff(c, include_inactive=True)}
    if key == ("POST", "/api/staff/update"):
        s.update_staff(c, staff, _int(body.get("id")), body.get("role"), body.get("active") if "active" in body else None, body.get("pin"))
        return {"staff": s.list_staff(c, include_inactive=True)}
    if key == ("POST", "/api/staff/delete"):
        s.delete_staff(c, staff, _int(body.get("id"))); return {"staff": s.list_staff(c, include_inactive=True)}
    if key == ("GET", "/api/permissions"):
        return s.permissions_view(c)
    if key == ("POST", "/api/permissions"):
        return s.set_permissions(c, staff, body.get("matrix"))

    # 系統設定
    if key == ("GET", "/api/settings"):
        return s.settings_view(c)
    if key == ("POST", "/api/settings"):
        return s.save_settings(c, staff, body)
    if key == ("POST", "/api/backup"):
        s.require(c, staff, "MANAGE_SETTINGS"); return {"backup": backup.run(c, "手動")}
    if key == ("POST", "/api/settings/clock"):
        s.require(c, staff, "MANAGE_SETTINGS")
        value = body.get("value") or ""
        if value:   # 開模擬時間只給開發者；改回實際時間，能管設定的人都可以
            if staff["role"] != "開發者":
                raise PosError("只有開發者可以設定模擬時間", 403)
            try:
                datetime.strptime(value, "%Y-%m-%dT%H:%M")
            except ValueError:
                raise PosError("時間格式不正確")
        with db.tx(c):
            s.set_setting(c, "clock_override", value)
            s.log(c, staff, "系統設定", f"模擬時間 → {value or '關閉（實際時間）'}")
        return {"ok": True}
    if key == ("POST", "/api/settings/sheet"):
        s.require(c, staff, "MANAGE_SETTINGS")
        endpoint = (body.get("endpoint") or "").strip() or s.get_setting(c, "sheet_endpoint")
        tok = (body.get("token") or "").strip() or s.get_setting(c, "sheet_token")
        sheet_url = (body.get("sheet_url") or "").strip()
        if not endpoint.startswith("https://script.google.com/") or not tok or not sheet_url.startswith("https://docs.google.com/spreadsheets/"):
            raise PosError("請填 Apps Script 網址（script.google.com）、金鑰與 Google Sheet 網址")
        try:
            info = sheet_sync.test_connection(endpoint, tok, sheet_url)
        except Exception as exc:
            raise PosError(f"測試連線失敗，沒有切換：{exc}", 502)
        with db.tx(c):
            s.set_setting(c, "sheet_endpoint", endpoint)
            s.set_setting(c, "sheet_token", tok)
            s.set_setting(c, "sheet_url", sheet_url)
            # 換表後把這個營業日已完成的單重送一次，新表也有完整當天資料；舊版擱著的問題回報也重送
            for r in c.execute("select id from transactions where business_date = ? and status in ('DONE','VOIDED','CANCELLED')", (s.business_date(c),)).fetchall():
                s.enqueue_transaction(c, r["id"])
            c.execute("update outbox set status = 'PENDING' where status = 'UNSUPPORTED'")
            s.log(c, staff, "員工與權限", f"Google Sheet 切換為「{info.get('title', '')}」")
        sheet_sync.kick_code()
        return {"ok": True, "title": info.get("title"), "sync": s.sync_status(c)}
    # 系統更新（只有老闆、開發者）
    if key == ("GET", "/api/update"):
        return updater.view(c, staff)
    if key == ("POST", "/api/update/check"):
        updater.view(c, staff); return updater.check(c)
    if key == ("POST", "/api/update/config"):
        return updater.save_config(c, staff, body.get("repo"), body.get("token"))
    if key == ("POST", "/api/update/apply"):
        return updater.apply(c, staff)
    if key == ("POST", "/api/update/rollback"):
        return updater.rollback(c, staff)
    if key == ("POST", "/api/sheet/report"):
        s.require(c, staff, "MANAGE_SETTINGS")
        r = sheet_sync.build_report(c, str(body.get("month") or ""))
        s.log(c, staff, "系統設定", f"建立 Google Sheet 月報表 {r['month']}")
        return r
    if key == ("POST", "/api/sheet/code"):          # 設定頁「檢查並更新 Sheet 程式」：已在 LOCK 裡，不能再拿一次
        s.require(c, staff, "MANAGE_SETTINGS")
        r = sheet_sync.check_code(c, contextlib.nullcontext())
        if r is None:
            raise PosError("請先設定 Google Sheet")
        if r["message"].startswith("已更新"):
            s.log(c, staff, "系統設定", r["message"])
        return {"code": r}
    if key == ("GET", "/api/sheet/code/source"):   # 更新 Sheet 程式用：一鍵複製 Code.gs／appsscript.json
        s.require(c, staff, "MANAGE_SETTINGS")
        return {"files": {f["name"]: f["source"] for f in sheet_sync.code_files()}}
    if key == ("POST", "/api/sync/retry"):
        with db.tx(c):
            c.execute("update outbox set status = 'PENDING' where status = 'UNSUPPORTED'")
        sheet_sync.kick(); return {"ok": True}
    raise PosError("找不到這個功能", 404)


class Handler(BaseHTTPRequestHandler):
    server_version = "CourtPOS/2.0"

    def log_message(self, fmt, *args):
        pass

    def _token(self):
        jar = SimpleCookie(self.headers.get("Cookie") or "")
        return jar[COOKIE].value if COOKIE in jar else None

    def _send(self, status, payload, extra_headers=()):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for k, v in extra_headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _api(self, method):
        url = urlparse(self.path)
        body = {}
        if method == "POST":
            if (self.headers.get("Origin") or "") not in ("", f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"):
                return self._send(403, {"error": "來源不正確"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > 20 * 1024 * 1024:
                return self._send(413, {"error": "檔案太大"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._send(400, {"error": "資料格式不正確"})
        token = self._token()
        with LOCK:
            staff = service.staff_from_token(CONN, token)
            if (method, url.path) not in PUBLIC and not staff:
                return self._send(401, {"error": "請先登入"})
            try:
                result = route(method, url.path, staff, body, parse_qs(url.query), token)
            except PosError as exc:
                return self._send(exc.status, {"error": str(exc), "code": exc.code})
            except Exception as exc:
                print("未預期錯誤：", repr(exc), flush=True)
                return self._send(500, {"error": "系統錯誤，請重試；一直發生請用「問題回報」或聯絡管理員"})
        headers = []
        if "_token" in result:
            headers.append(("Set-Cookie", f"{COOKIE}={result.pop('_token')}; HttpOnly; SameSite=Strict; Path=/; Max-Age=50400"))
        if result.pop("_clear", False):
            headers.append(("Set-Cookie", f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"))
        self._send(200, result, headers)

    def _static(self):
        path = urlparse(self.path).path
        if path == "/":
            path = "/checkout.html"
        file = (WEB / path.lstrip("/")).resolve()
        if WEB.resolve() not in file.parents or not file.is_file():
            self.send_response(404); self.end_headers(); return
        data = file.read_bytes()
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/api/"):
            return self._api("GET")
        return self._static()

    def do_POST(self):
        if self.path.startswith("/api/"):
            return self._api("POST")
        self.send_response(405); self.end_headers()


def main():
    global CONN
    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("audio/wav", ".wav")
    CONN = db.connect()
    db.init(CONN, datetime.now(service.TAIPEI).strftime("%Y-%m-%d %H:%M"))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"Port {PORT} 已被占用：POS 可能已經在執行，或有其他程式用了這個 port。", flush=True)
        sys.exit(2)
    pid_file = db.DATA_DIR / "pos.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    sheet_sync.start_worker(db.connect, LOCK)
    sheet_sync.kick()
    updater.start_worker(db.connect, LOCK)
    print(f"羽球館 POS 已啟動：http://localhost:{PORT}  （資料庫：{os.environ.get('POS_DB') or db.DEFAULT_DB}）", flush=True)
    try:
        server.serve_forever()
    finally:
        try:
            if pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                pid_file.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
