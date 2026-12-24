"""SQLite 連線、資料表結構、舊資料庫升級與初始資料。資料只有這一份。"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("POS_DATA_DIR") or (ROOT / "data"))
DEFAULT_DB = DATA_DIR / "pos.sqlite"

ROLES = ("老闆", "開發者", "店長", "店員", "工讀生")
CATEGORIES = ("drink", "goods", "court", "plan", "agency", "event")

_ROLE_CHECK = "check (role in ('老闆','開發者','店長','店員','工讀生'))"
_CAT_CHECK = "check (category in ('drink','goods','court','plan','agency','event'))"

STAFF_SQL = f"""create table if not exists staff (
  id integer primary key, name text not null unique, role text not null {_ROLE_CHECK},
  pin_hash text not null, active integer not null default 1, created_at text not null
)"""
PRODUCTS_SQL = f"""create table if not exists products (
  id integer primary key, barcode text not null unique, name text not null,
  category text not null {_CAT_CHECK},
  price integer not null check (price >= 0), active integer not null default 1, updated_at text not null,
  house_cut integer
)"""
PROMOTIONS_SQL = """create table if not exists promotions (
  id integer primary key, name text not null,
  kind text not null default 'PRICE' check (kind in ('PRICE','PERCENT')),
  price integer check (price >= 0), percent integer check (percent between 1 and 99),
  scope text not null default 'PRODUCTS' check (scope in ('PRODUCTS','CATEGORY')), category text,
  product_id integer references products(id),
  date_from text not null, date_to text not null,
  dows text, time_start text, time_end text, ended_at text, created_by text not null, created_at text not null,
  check (date_to >= date_from)
)"""

SCHEMA = STAFF_SQL + ";\n" + PRODUCTS_SQL + ";\n" + PROMOTIONS_SQL + ";\n" + """
create table if not exists sessions (
  token_hash text primary key, staff_id integer not null references staff(id), expires_at text not null
);
create table if not exists promotion_products (
  promo_id integer not null references promotions(id), product_id integer not null references products(id),
  primary key (promo_id, product_id)
);
create table if not exists bundles (
  id integer primary key, name text not null,
  kind text not null check (kind in ('SET_PERCENT','SET_PRICE','PAIR')),
  percent integer check (percent between 0 and 99), price integer check (price >= 0),
  max_uses integer, date_from text not null, date_to text not null,
  dows text, time_start text, time_end text, ended_at text, created_by text not null, created_at text not null,
  check (date_to >= date_from)
);
create table if not exists bundle_slots (
  id integer primary key, bundle_id integer not null references bundles(id), seq integer not null,
  scope text not null check (scope in ('PRODUCTS','CATEGORY')), category text, qty integer not null check (qty between 1 and 20)
);
create table if not exists bundle_slot_products (
  slot_id integer not null references bundle_slots(id), product_id integer not null references products(id),
  primary key (slot_id, product_id)
);
create table if not exists role_permissions (
  role text not null, permission text not null, allowed integer not null, primary key (role, permission)
);
create table if not exists transactions (
  id text primary key, business_date text not null,
  status text not null check (status in ('DRAFT','LOCKED','DONE','CANCELLED','VOIDED')),
  staff_id integer not null references staff(id), staff_name text not null,
  member_tier text, member_last4 text,
  parking_hours integer not null default 0, parking_amount integer not null default 0,
  manual_amount integer not null default 0, manual_reason text, manual_note text, manual_by text,
  gross integer not null default 0, total integer not null default 0,
  bundle_amount integer not null default 0, bundle_json text,
  method text, received integer,
  carrier text, buyer_ban text, buyer_title text, donate_code text, shift_no integer,
  created_at text not null, locked_at text, done_at text, voided_at text, voided_by text
);
create index if not exists idx_tx_date on transactions(business_date, status);
create table if not exists transaction_lines (
  id integer primary key, tx_id text not null references transactions(id), line_key text not null,
  product_id integer references products(id), name text not null,
  category text not null, kind text not null check (kind in ('sale','planuse')),
  unit integer not null, qty integer not null check (qty > 0),
  final integer, total integer, label text, value integer not null default 0, created_at text not null,
  override_price integer, override_reason text, override_by text,
  bundle_discount integer not null default 0, bundle_qty integer not null default 0, bundle_label text,
  unique (tx_id, line_key)
);
create table if not exists business_days (
  business_date text primary key, float integer not null default 5000,
  opened_at text, opened_by text, claw integer not null default 0, other integer not null default 0,
  other_note text not null default '', bank integer not null default 0, note text not null default '',
  coin_json text not null default '{}', denoms_json text not null default '{}',
  machine_taken_by text not null default '',
  closed_at text, closed_by text
);
create table if not exists cash_counts (
  id integer primary key, business_date text not null, kind text not null check (kind in ('OPEN','HANDOVER')),
  shift_no integer not null, version integer not null default 0,
  staff_name text not null, target integer, counted integer not null, denoms_json text not null,
  expected integer, note text not null default '', created_at text not null,
  unique (business_date, kind, shift_no, version)
);
create table if not exists shifts (
  business_date text not null, shift_no integer not null, owner text not null,
  started_at text not null, ended_at text, primary key (business_date, shift_no)
);
create table if not exists expenses (
  id integer primary key, business_date text not null, category text not null,
  amount integer not null check (amount > 0), note text not null default '', staff_name text not null, created_at text not null,
  shift_no integer
);
create table if not exists op_log (
  id integer primary key, at text not null, type text not null, text text not null, staff_name text not null,
  staff_role text, business_date text
);
create table if not exists outbox (
  id integer primary key, kind text not null, key text not null, payload text not null,
  status text not null default 'PENDING', attempts integer not null default 0, last_error text,
  created_at text not null, sent_at text, unique (kind, key)
);
create table if not exists invoices (
  id integer primary key, tx_id text not null unique references transactions(id),
  status text not null check (status in ('DRAFT','QUEUED','ISSUING','ISSUED','FAILED','VOID_PENDING','VOIDED',
                                          'ALLOWANCE_PENDING','PARTIALLY_ALLOWED','FULLY_ALLOWED')),
  provider text not null, amount integer not null, carrier text, buyer_ban text, buyer_title text, donate_code text,
  number text, random_code text, issued_at text, attempts integer not null default 0, last_error text,
  idempotency_key text not null, created_at text not null, updated_at text not null
);
create table if not exists invoice_events (
  id integer primary key, invoice_id integer not null references invoices(id), at text not null,
  from_status text, to_status text not null, detail text not null default ''
);
create table if not exists feedback (
  id integer primary key, category text not null, message text not null, staff_name text not null,
  business_date text not null, created_at text not null
);
create table if not exists settings (key text primary key, value text not null);
"""

SEED_PRODUCTS = {
    "drink": [("禾風竹炭水（小）", 10), ("禾風竹炭水（大）", 20), ("動元素", 30), ("水蠻牛", 30), ("寶礦力", 30),
              ("台鹽水", 30), ("冰鎮紅茶", 25), ("水果茶", 25), ("芭樂綠", 25), ("可樂", 20), ("雪碧", 20),
              ("零卡可樂", 20), ("原萃綠茶", 20), ("魔爪", 60), ("威德", 40), ("麥香", 10), ("小雞麵", 10),
              ("無糖豆漿", 40), ("有糖豆漿", 40)],
    "goods": [("勝利比賽級 ACE", 1160), ("勝利藍蓋", 930), ("九火 F30", 720), ("VOLAR-30", 690), ("FALOMI", 590),
              ("VINA", 590), ("握把皮 20", 20), ("握把皮 30", 30), ("握把皮 40", 40), ("租羽球拍", 50), ("租匹克球拍", 50)],
    "plan": [("個人 10 小時包", 3150), ("個人 30 小時包", 8550), ("團體 40 小時方案", 10800), ("月會員", 399)],
    "agency": [("球拍代收", 50)],
}

# 場租：每種費率一個店內條碼（EAN-13，開頭 29 是店內碼範圍）。改價不換條碼。
SEED_COURTS = [("場租 活動價（每小時）", 350), ("場租 平日尖峰（每小時）", 450), ("場租 假日（每小時）", 450)]


def ean13(first12):
    """補上 EAN-13 檢查碼。"""
    digits = [int(c) for c in first12]
    check = (10 - sum(d * (3 if i % 2 else 1) for i, d in enumerate(digits)) % 10) % 10
    return first12 + str(check)


def court_barcode(n):
    return ean13(f"29000000{n:04d}")


PARKING_CODE_DEFAULT = ean13("290000009001")


def connect(path=None):
    db_path = Path(path or os.environ.get("POS_DB") or DEFAULT_DB)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    conn.execute("pragma journal_mode = wal")
    return conn


@contextmanager
def tx(conn):
    """一個寫入動作一個交易：全部成功或全部不算。"""
    conn.execute("begin immediate")
    try:
        yield conn
        conn.execute("commit")
    except BaseException:
        conn.execute("rollback")
        raise


MIGRATIONS = [   # 舊資料庫補欄位；只加不刪，舊資料保留
    ("transaction_lines", "override_price", "integer"),
    ("transaction_lines", "override_reason", "text"),
    ("transaction_lines", "override_by", "text"),
    ("business_days", "machine_taken_by", "text not null default ''"),
    ("transactions", "carrier", "text"),
    ("transactions", "buyer_ban", "text"),
    ("transactions", "buyer_title", "text"),
    ("transactions", "donate_code", "text"),
    ("transactions", "shift_no", "integer"),
    ("expenses", "shift_no", "integer"),
    ("expenses", "method", "text not null default '現金'"),   # 館方：應有現金只扣付款方式＝現金的支出
    ("op_log", "staff_role", "text"),
    ("op_log", "business_date", "text"),
    ("transaction_lines", "bundle_discount", "integer not null default 0"),
    ("transaction_lines", "bundle_qty", "integer not null default 0"),
    ("transaction_lines", "bundle_label", "text"),
    ("transactions", "bundle_amount", "integer not null default 0"),
    ("transactions", "bundle_json", "text"),
    ("products", "house_cut", "integer"),
    ("transaction_lines", "house_cut", "integer"),
    ("transactions", "void_reason", "text"),
    ("products", "partner", "text"),   # 合作單位包場：單位名稱（例：甲醫院）；一般商品是 null
    ("products", "note", "text"),      # 合作單位談的條件、合約期間
    ("staff", "failed_pins", "integer not null default 0"),   # PIN 連續打錯次數
    ("staff", "locked_until", "text"),                        # 打錯太多次：這個時間以前不能登入
    ("transactions", "parking_json", "text"),                 # 每台車的停車小時 [2, 3]；舊單是 null，當一台
    ("outbox", "recheck_at", "real"),                         # 送出後沒收到回覆：這個時間過後再送一次最新內容
    ("cash_counts", "left_json", "text"),                     # 六日班結：留給晚班的面額；舊版換班交接的紀錄是 null
]

# 2026-12 新增的固定品項（館方回覆）：暢打條碼記「活動／其他收入」；穿線館方每支只收 50，其餘是師傅的代收。
# 只在資料庫第一次升級到這版時補一次；之後使用者刪掉的不會再跑回來。
SEED_V2 = [
    ("event", "暢打 單時段（每人）", 100, None),
    ("event", "暢打 全天（每人）", 150, None),
    ("event", "暢打 補全天（下午已付）", 50, None),
] + [("agency", f"穿線 {name}", price, 50) for name, price in (
    ("BG65", 320), ("BG65Ti", 350), ("BG80", 400), ("BG66UM", 380), ("ION65", 380),
    ("N65", 380), ("N68", 380), ("N69", 360), ("VS-100", 250), ("自備線", 200))] + [
    ("agency", "換孔丁（單顆）", 5, 0),
    ("agency", "換孔丁（全換）", 250, 0),
]
# 2026-12-12：穿線急件加價，跟換孔丁一樣全部歸師傅（館方 0）。條碼接在 SEED_V2 後面。
SEED_V3 = [("agency", "穿線急件加價", 100, 0)]
# 2026-12-12：線材改用廠商正式寫法。舊資料庫裡沒被改過名的才跟著改，只跑一次。
STRING_RENAMES = {"Bg65": "BG65", "Bg65ti": "BG65Ti", "Bg80": "BG80", "Bg66um": "BG66UM",
                  "Ion65": "ION65", "Vs100": "VS-100"}


def _table_sql(conn, table):
    row = conn.execute("select sql from sqlite_master where type = 'table' and name = ?", (table,)).fetchone()
    return row["sql"] if row else ""


def _rebuild(conn, table, create_sql, columns):
    """SQLite 不能改 check 條件，只能換新表：建新表 → 複製 → 刪舊表 → 改名。資料一筆不少。"""
    old_cols = {r["name"] for r in conn.execute(f"pragma table_info({table})")}
    cols = [c for c in columns if c in old_cols]
    conn.execute("pragma foreign_keys = off")
    try:
        with tx(conn):
            conn.execute(create_sql.replace(f"create table if not exists {table} ", f"create table {table}__new "))
            conn.execute(f"insert into {table}__new ({', '.join(cols)}) select {', '.join(cols)} from {table}")
            conn.execute(f"drop table {table}")
            conn.execute(f"alter table {table}__new rename to {table}")
    finally:
        conn.execute("pragma foreign_keys = on")


def _upgrade_old_tables(conn):
    staff_sql = _table_sql(conn, "staff")
    if staff_sql and "'老闆'" not in staff_sql:
        _rebuild(conn, "staff", STAFF_SQL, ["id", "name", "role", "pin_hash", "active", "created_at"])
        # 舊版只有店長、工讀生：最早建立的店長升為老闆，才有人能管人員與權限
        with tx(conn):
            if not conn.execute("select 1 from staff where role in ('老闆','開發者')").fetchone():
                conn.execute("update staff set role = '老闆' where id = (select min(id) from staff where role = '店長')")
    prod_sql = _table_sql(conn, "products")
    if prod_sql and "'event'" not in prod_sql:
        _rebuild(conn, "products", PRODUCTS_SQL, ["id", "barcode", "name", "category", "price", "active", "updated_at", "house_cut"])
    promo_sql = _table_sql(conn, "promotions")
    if promo_sql and "'PERCENT'" not in promo_sql:
        _rebuild(conn, "promotions", PROMOTIONS_SQL, ["id", "name", "price", "product_id", "date_from", "date_to", "dows",
                                                      "time_start", "time_end", "ended_at", "created_by", "created_at"])
        with tx(conn):   # 舊折扣全部是「指定商品＋特價 X 元」
            conn.execute("""insert or ignore into promotion_products (promo_id, product_id)
                select id, product_id from promotions where product_id is not null""")


STANDARD_COURTS = {court_barcode(i) for i in (1, 2, 3)}


def partner_product_name(partner):
    return f"包場 {partner}（每小時）"


def partner_barcode(conn):
    """合作單位包場的店內條碼：29000003NNNN＋檢查碼，取下一個沒用過的。"""
    n = 1
    while conn.execute("select 1 from products where barcode = ?", (ean13(f"29000003{n:04d}"),)).fetchone():
        n += 1
    return ean13(f"29000003{n:04d}")


def _migrate_partners(conn, now_text):
    """改版前手動建的合作單位場租（例：場租分類的「甲醫院400」，或建在別的分類的「甲醫院」「乙大學」）
    改成合作單位包場：分類改場租、名稱去掉後面的價格，以前刷過的交易照樣算進統計。只跑一次。"""
    import re
    with tx(conn):
        for p in conn.execute("select * from products where partner is null").fetchall():
            name = p["name"].strip()
            if p["category"] == "court":
                if p["barcode"] in STANDARD_COURTS or name.startswith("場租"):
                    continue
            elif not re.match(r"^(甲醫院|乙大學)", name):
                continue
            partner = re.sub(r"[\s　]*(NT\$)?\d+\s*(元)?$", "", re.sub(r"^包場\s*", "", name)).strip() or name
            conn.execute("update products set category = 'court', partner = ?, name = ?, updated_at = ? where id = ?",
                         (partner, partner_product_name(partner), now_text, p["id"]))
        conn.execute("insert into settings (key, value) values ('partner_v1', '1')")


def init(conn, now_text):
    if _table_sql(conn, "staff") or _table_sql(conn, "products") or _table_sql(conn, "promotions"):
        conn.execute("""create table if not exists promotion_products (
            promo_id integer not null references promotions(id), product_id integer not null references products(id),
            primary key (promo_id, product_id))""")
        _upgrade_old_tables(conn)
    conn.executescript(SCHEMA)
    for table, column, decl in MIGRATIONS:
        if column not in {r["name"] for r in conn.execute(f"pragma table_info({table})")}:
            conn.execute(f"alter table {table} add column {column} {decl}")
    # 範例商品與場租只在第一次建立資料庫時補一次；之後使用者刪掉的不會在重開時又跑回來
    seeded = conn.execute("select 1 from settings where key = 'seed_done'").fetchone()
    if not seeded and conn.execute("select count(*) from products").fetchone()[0] == 0:
        with tx(conn):
            n = 1
            for cat, rows in SEED_PRODUCTS.items():
                for name, price in rows:
                    # 範例店內條碼；正式上線時從商品主檔匯入真條碼
                    conn.execute("insert into products (barcode, name, category, price, updated_at) values (?,?,?,?,?)",
                                 (f"20000{n:03d}", name, cat, price, now_text))
                    n += 1
            pid = lambda name: conn.execute("select id from products where name = ?", (name,)).fetchone()[0]
            for name, pname, price, date_from, dows, ts, te in (
                    ("午後寶礦力特價", "寶礦力", 25, "2026-11-20", "1,2,3,4,5", "14:00", "17:00"),
                    ("ACE 11 月特價", "勝利比賽級 ACE", 1100, "2026-11-01", None, None, None)):
                cur = conn.execute("""insert into promotions (name, kind, price, scope, product_id, date_from, date_to,
                    dows, time_start, time_end, created_by, created_at) values (?, 'PRICE', ?, 'PRODUCTS', ?, ?, '2026-11-30', ?, ?, ?, '系統範例', ?)""",
                                   (name, price, pid(pname), date_from, dows, ts, te, now_text))
                conn.execute("insert into promotion_products values (?, ?)", (cur.lastrowid, pid(pname)))
    if not seeded and not conn.execute("select 1 from products where category = 'court'").fetchone():
        with tx(conn):
            for i, (name, price) in enumerate(SEED_COURTS, 1):
                code = court_barcode(i)
                if not conn.execute("select 1 from products where barcode = ?", (code,)).fetchone():
                    conn.execute("insert into products (barcode, name, category, price, updated_at) values (?,?,?,?,?)",
                                 (code, name, "court", price, now_text))
    if not seeded:
        with tx(conn):
            conn.execute("insert or ignore into settings (key, value) values ('seed_done', '1')")
    if not conn.execute("select 1 from settings where key = 'seed_v2'").fetchone():
        with tx(conn):
            for i, (cat, name, price, cut) in enumerate(SEED_V2, 1):
                code = ean13(f"2900000020{i:02d}")
                if not conn.execute("select 1 from products where barcode = ? or name = ?", (code, name)).fetchone():
                    conn.execute("insert into products (barcode, name, category, price, house_cut, updated_at) values (?,?,?,?,?,?)",
                                 (code, name, cat, price, cut, now_text))
            conn.execute("insert into settings (key, value) values ('seed_v2', '1')")
    if not conn.execute("select 1 from settings where key = 'seed_v3'").fetchone():
        with tx(conn):
            for i, (cat, name, price, cut) in enumerate(SEED_V3, len(SEED_V2) + 1):
                code = ean13(f"2900000020{i:02d}")
                if not conn.execute("select 1 from products where barcode = ? or name = ?", (code, name)).fetchone():
                    conn.execute("insert into products (barcode, name, category, price, house_cut, updated_at) values (?,?,?,?,?,?)",
                                 (code, name, cat, price, cut, now_text))
            conn.execute("insert into settings (key, value) values ('seed_v3', '1')")
    if not conn.execute("select 1 from settings where key = 'string_names_v1'").fetchone():
        with tx(conn):
            for old, new in STRING_RENAMES.items():
                if not conn.execute("select 1 from products where name = ?", (f"穿線 {new}",)).fetchone():
                    conn.execute("update products set name = ? where name = ?", (f"穿線 {new}", f"穿線 {old}"))
            conn.execute("insert into settings (key, value) values ('string_names_v1', '1')")
    if not conn.execute("select 1 from settings where key = 'court_rename_v1'").fetchone():
        # 2026-12-20 館方要求：「平日離峰」改叫「活動價」（價錢不變；舊交易保留原名）
        with tx(conn):
            if not conn.execute("select 1 from products where name = '場租 活動價（每小時）'").fetchone():
                conn.execute("update products set name = '場租 活動價（每小時）', updated_at = ? where name = '場租 平日離峰（每小時）' and category = 'court'", (now_text,))
            conn.execute("insert into settings (key, value) values ('court_rename_v1', '1')")
    if not conn.execute("select 1 from settings where key = 'partner_v1'").fetchone():
        _migrate_partners(conn, now_text)
    if not conn.execute("select 1 from settings where key = 'parking_code'").fetchone():
        with tx(conn):
            conn.execute("insert into settings (key, value) values ('parking_code', ?)", (PARKING_CODE_DEFAULT,))
