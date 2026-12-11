"""GitHub Pages 展示版：在瀏覽器（Pyodide）裡直接跑 server/ 的程式，取代本機 HTTP 服務。

demo.js 攔下頁面對 /api/* 的請求，交給 handle()；資料庫放在記憶體，
每次寫入後由 demo.js 用 dump() 存進瀏覽器的 IndexedDB，下次開頁用 boot(bytes) 還原。
"""
import json
import os
from datetime import datetime
from urllib.parse import parse_qs

os.environ.setdefault("POS_DB", ":memory:")

from server import app, db, service  # noqa: E402
from server.service import PosError  # noqa: E402

# 展示用帳號：只存在訪客自己的瀏覽器裡，登入頁會直接顯示
DEMO_STAFF = [("示範老闆", "老闆", "1111"), ("示範店長", "店長", "2222"), ("示範店員", "店員", "3333")]
DEMO_PARTNERS = [("甲醫院", 400, "展示資料"), ("乙大學", 200, "展示資料")]


def boot(saved=None):
    conn = db.connect(":memory:")
    if saved:
        conn.deserialize(bytes(saved))
    db.init(conn, datetime.now(service.TAIPEI).strftime("%Y-%m-%d %H:%M"))
    app.CONN = conn
    if service.needs_setup(conn):
        _seed(conn)


def _seed(conn):
    name, _role, pin = DEMO_STAFF[0]
    service.setup_first_manager(conn, name, pin)
    boss = dict(conn.execute("select * from staff where name = ?", (name,)).fetchone())
    for name, role, pin in DEMO_STAFF[1:]:
        service.create_staff(conn, boss, name, role, pin)
    for partner, price, note in DEMO_PARTNERS:
        service.create_partner(conn, boss, partner, price, note)


def dump():
    return app.CONN.serialize()


def handle(method, path, query, body_text, token):
    """回傳 JSON 字串：{status, data, token?, clear?}，token 由 demo.js 存在 sessionStorage。"""
    def out(status, data, **extra):
        return json.dumps({"status": status, "data": data, **extra}, ensure_ascii=False)

    try:
        body = json.loads(body_text or "{}") if method == "POST" else {}
    except ValueError:
        return out(400, {"error": "資料格式不正確"})
    conn = app.CONN
    staff = service.staff_from_token(conn, token or None)
    if (method, path) not in app.PUBLIC and not staff:
        return out(401, {"error": "請先登入"})
    try:
        result = app.route(method, path, staff, body, parse_qs(query or ""), token or None)
    except PosError as exc:
        return out(exc.status, {"error": str(exc), "code": exc.code})
    except Exception as exc:  # 連網功能（Google Sheet、線上更新、備份到資料夾）在瀏覽器裡跑不了
        print("展示版不支援：", path, repr(exc))
        return out(500, {"error": "展示版不支援這個功能（需要安裝在店裡的電腦上才能用）"})
    extra = {}
    if "_token" in result:
        extra["token"] = result.pop("_token")
    if result.pop("_clear", False):
        extra["clear"] = True
    return out(200, result, **extra)
