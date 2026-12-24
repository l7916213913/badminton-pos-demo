"""業務動作：每個函式就是一個櫃台操作。都在一個資料庫交易內完成，錯誤用 PosError 回給畫面。"""
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from . import pricing
from . import db
from .db import ROLES, tx

TAIPEI = timezone(timedelta(hours=8))
ADMIN_ROLES = ("老闆", "開發者")          # 權限固定全開，不能被勾掉，避免把自己鎖在外面
EDITABLE_ROLES = ("店長", "店員", "工讀生")
PAY_METHODS = ("現金", "轉帳", "TWQR", "LINE Pay")
CAT_NAMES = {"drink": "飲料食品", "goods": "商品", "court": "場租", "plan": "方案（預收）", "agency": "代收", "event": "活動／暢打"}
VOID_REASONS = ("刷錯", "客人取消", "重複結帳", "付款方式錯")

PERMISSIONS = [
    ("CHECKOUT", "結帳、記支出"),
    ("OPEN_CASH", "開帳"),
    ("CORRECT_CASH", "更正開帳與交接"),
    ("CLOSE_DAY", "日結（填報與鎖定）"),
    ("REOPEN_DAY", "日結更正（解鎖）"),
    ("VIEW_ALL_RECORDS", "看全部交易與操作紀錄"),
    ("VOID", "作廢沖銷"),
    ("OVERRIDE_PRICE", "逐項改價"),
    ("MANUAL_DISCOUNT", "手動折抵"),
    ("MANAGE_PRODUCTS", "商品主檔與匯入"),
    ("MANAGE_PROMOTIONS", "期間折扣"),
    ("REISSUE_INVOICE", "補開發票"),
    ("MANAGE_SETTINGS", "系統設定（Sheet、提示音、備份、營業設定）"),
    ("MANAGE_USERS", "人員與權限"),
]
PERM_KEYS = [k for k, _ in PERMISSIONS]
# 固定的權限：不能在設定頁勾選。人員帳號（新增、改角色、停用、重設 PIN）只有老闆、開發者、店長能管。
FIXED_PERMS = {"MANAGE_USERS": {"店長"}}
DEFAULT_PERMS = {
    "店長": set(PERM_KEYS),
    "店員": {"CHECKOUT", "OPEN_CASH", "CLOSE_DAY", "OVERRIDE_PRICE", "MANUAL_DISCOUNT", "MANAGE_PRODUCTS", "REISSUE_INVOICE"},
    "工讀生": {"CHECKOUT", "OPEN_CASH", "CLOSE_DAY", "OVERRIDE_PRICE", "MANUAL_DISCOUNT"},
}
SETTING_DEFAULTS = {"day_cutoff": "00:30", "cash_target_last": "5000", "scan_volume": "70",
                    "backup_keep_days": "30", "backup_dir": ""}
FEEDBACK_CATS = ("系統問題", "商品或價格", "設備（掃描槍、印表機）", "建議", "其他")


class PosError(Exception):
    def __init__(self, message, status=400, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# ---------- 時間（Demo 可設定模擬時間） ----------
def now(conn):
    row = conn.execute("select value from settings where key = 'clock_override'").fetchone()
    if row and row["value"]:
        return datetime.strptime(row["value"], "%Y-%m-%dT%H:%M")
    return datetime.now(TAIPEI).replace(tzinfo=None, second=0, microsecond=0)


def stamp(conn):
    return now(conn).strftime("%Y-%m-%d %H:%M")


def calendar_date(conn):
    return now(conn).strftime("%Y-%m-%d")


def get_setting(conn, key, default=None):
    row = conn.execute("select value from settings where key = ?", (key,)).fetchone()
    if row:
        return row["value"]
    return SETTING_DEFAULTS.get(key, "") if default is None else default


def set_setting(conn, key, value):
    conn.execute("insert into settings (key, value) values (?, ?) on conflict(key) do update set value = excluded.value", (key, str(value)))


def log(conn, staff, type_, text):
    conn.execute("insert into op_log (at, type, text, staff_name, staff_role, business_date) values (?,?,?,?,?,?)",
                 (stamp(conn), type_, text, staff["name"], staff.get("role"), business_date(conn)))


# ---------- 權限 ----------
def can(conn, staff, perm):
    if staff["role"] in ADMIN_ROLES:
        return True
    if perm in FIXED_PERMS:
        return staff["role"] in FIXED_PERMS[perm]
    row = conn.execute("select allowed from role_permissions where role = ? and permission = ?", (staff["role"], perm)).fetchone()
    if row:
        return bool(row["allowed"])
    return perm in DEFAULT_PERMS.get(staff["role"], set())


def require(conn, staff, perm):
    if not can(conn, staff, perm):
        raise PosError(f"你的帳號沒有「{dict(PERMISSIONS)[perm]}」權限，請找有權限的人操作", 403, code="NO_PERMISSION")


def my_permissions(conn, staff):
    return [k for k in PERM_KEYS if can(conn, staff, k)]


def permissions_view(conn):
    matrix = {r: [k for k in PERM_KEYS if can(conn, {"role": r}, k)] for r in EDITABLE_ROLES}
    return {"permissions": [{"key": k, "label": v} for k, v in PERMISSIONS], "roles": list(EDITABLE_ROLES),
            "admin_roles": list(ADMIN_ROLES), "matrix": matrix, "fixed": list(FIXED_PERMS)}


def set_permissions(conn, staff, matrix):
    require(conn, staff, "MANAGE_USERS")
    if not isinstance(matrix, dict):
        raise PosError("權限資料格式不正確")
    with tx(conn):
        changes = []
        for role in EDITABLE_ROLES:
            wanted = set(matrix.get(role) or [])
            if not wanted <= set(PERM_KEYS):
                raise PosError("有不認得的權限項目")
            editable = [k for k in PERM_KEYS if k not in FIXED_PERMS]
            before = {k for k in editable if can(conn, {"role": role}, k)}
            wanted &= set(editable)
            for k in editable:
                conn.execute("""insert into role_permissions (role, permission, allowed) values (?,?,?)
                    on conflict(role, permission) do update set allowed = excluded.allowed""", (role, k, 1 if k in wanted else 0))
            added, removed = wanted - before, before - wanted
            if added or removed:
                names = dict(PERMISSIONS)
                changes.append(f"{role}：" + "、".join([f"+{names[k]}" for k in sorted(added)] + [f"−{names[k]}" for k in sorted(removed)]))
        if changes:
            log(conn, staff, "員工與權限", "修改角色權限｜" + "；".join(changes))
    return permissions_view(conn)


# ---------- 人員與登入 ----------
def _hash_pin(pin, salt=None):
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 120_000).hex()
    return f"{salt}:{digest}"


def _check_pin(pin, stored):
    salt, _ = stored.split(":", 1)
    return secrets.compare_digest(_hash_pin(pin, salt), stored)


def _valid_pin(pin):
    if not (isinstance(pin, str) and pin.isdigit() and 4 <= len(pin) <= 8):
        raise PosError("PIN 要 4 到 8 位數字")


def needs_setup(conn):
    return conn.execute("select count(*) from staff").fetchone()[0] == 0


def setup_first_manager(conn, name, pin):
    """第一次使用：建立老闆帳號（權限全開）。"""
    if not needs_setup(conn):
        raise PosError("已經設定過老闆帳號", 409)
    name = (name or "").strip()
    if not name:
        raise PosError("請填名稱")
    _valid_pin(pin)
    with tx(conn):
        conn.execute("insert into staff (name, role, pin_hash, created_at) values (?,?,?,?)", (name, "老闆", _hash_pin(pin), stamp(conn)))


def create_staff(conn, staff, name, role, pin):
    require(conn, staff, "MANAGE_USERS")
    name = (name or "").strip()
    if not name or role not in ROLES:
        raise PosError("請填名稱並選角色")
    if role in ADMIN_ROLES and staff["role"] not in ADMIN_ROLES:
        raise PosError("只有老闆或開發者可以建立老闆、開發者帳號", 403)
    _valid_pin(pin)
    with tx(conn):
        if conn.execute("select 1 from staff where name = ?", (name,)).fetchone():
            raise PosError("這個名稱已經有人用了", 409)
        conn.execute("insert into staff (name, role, pin_hash, created_at) values (?,?,?,?)", (name, role, _hash_pin(pin), stamp(conn)))
        log(conn, staff, "員工與權限", f"新增{role}「{name}」")


def update_staff(conn, staff, staff_id, role=None, active=None, pin=None):
    require(conn, staff, "MANAGE_USERS")
    with tx(conn):
        row = conn.execute("select * from staff where id = ?", (staff_id,)).fetchone()
        if not row:
            raise PosError("找不到這個人", 404)
        touches_admin = row["role"] in ADMIN_ROLES or role in ADMIN_ROLES
        if touches_admin and staff["role"] not in ADMIN_ROLES:
            raise PosError("只有老闆或開發者可以調整老闆、開發者帳號", 403)
        admins_left = conn.execute("select count(*) from staff where active = 1 and role in ('老闆','開發者') and id != ?", (staff_id,)).fetchone()[0]
        if role is not None and role != row["role"]:
            if role not in ROLES:
                raise PosError("角色不正確")
            if row["role"] in ADMIN_ROLES and role not in ADMIN_ROLES and admins_left == 0:
                raise PosError("至少要留一個老闆或開發者帳號", 409)
            conn.execute("update staff set role = ? where id = ?", (role, staff_id))
            log(conn, staff, "員工與權限", f"「{row['name']}」角色 {row['role']} → {role}")
        if active is not None and bool(active) != bool(row["active"]):
            if not active:
                if staff_id == staff["id"]:
                    raise PosError("不能停用自己的帳號", 409)
                if row["role"] in ADMIN_ROLES and admins_left == 0:
                    raise PosError("至少要留一個老闆或開發者帳號", 409)
                conn.execute("delete from sessions where staff_id = ?", (staff_id,))
            conn.execute("update staff set active = ? where id = ?", (1 if active else 0, staff_id))
            log(conn, staff, "員工與權限", f"「{row['name']}」{'恢復使用' if active else '停用'}")
        if pin:
            _valid_pin(pin)
            conn.execute("update staff set pin_hash = ?, failed_pins = 0, locked_until = null where id = ?", (_hash_pin(pin), staff_id))
            conn.execute("delete from sessions where staff_id = ?", (staff_id,))
            log(conn, staff, "員工與權限", f"重設「{row['name']}」的 PIN")


def _used_staff_names(conn):
    """出現在任何帳務或紀錄裡的人名。用過的人員只能停用，不能刪除，舊帳才對得回去。"""
    names = set()
    for sql in ("select staff_name from transactions", "select voided_by from transactions", "select manual_by from transactions",
                "select override_by from transaction_lines", "select opened_by from business_days", "select closed_by from business_days",
                "select machine_taken_by from business_days", "select staff_name from cash_counts", "select owner from shifts",
                "select staff_name from expenses", "select staff_name from op_log", "select staff_name from feedback"):
        names.update(r[0] for r in conn.execute(sql) if r[0])
    return names


def delete_staff(conn, staff, staff_id):
    require(conn, staff, "MANAGE_USERS")
    with tx(conn):
        row = conn.execute("select * from staff where id = ?", (staff_id,)).fetchone()
        if not row:
            raise PosError("找不到這個人", 404)
        if staff_id == staff["id"]:
            raise PosError("不能刪除自己的帳號", 409)
        if row["role"] in ADMIN_ROLES and staff["role"] not in ADMIN_ROLES:
            raise PosError("只有老闆或開發者可以刪除老闆、開發者帳號", 403)
        if row["role"] in ADMIN_ROLES and not conn.execute(
                "select count(*) from staff where active = 1 and role in ('老闆','開發者') and id != ?", (staff_id,)).fetchone()[0]:
            raise PosError("至少要留一個老闆或開發者帳號", 409)
        if conn.execute("select 1 from transactions where staff_id = ?", (staff_id,)).fetchone() or row["name"] in _used_staff_names(conn):
            raise PosError(f"「{row['name']}」已經有帳務或操作紀錄，只能停用，不能刪除", 409)
        conn.execute("delete from sessions where staff_id = ?", (staff_id,))
        conn.execute("delete from staff where id = ?", (staff_id,))
        log(conn, staff, "員工與權限", f"刪除{row['role']}「{row['name']}」（沒有任何紀錄）")


def list_staff(conn, include_inactive=False):
    where = "" if include_inactive else "where active = 1"
    order = "case role when '老闆' then 0 when '開發者' then 1 when '店長' then 2 when '店員' then 3 else 4 end, name"
    rows = [dict(r) for r in conn.execute(f"select id, name, role, active from staff {where} order by {order}")]
    if include_inactive:  # 管理畫面才需要：沒用過的才顯示「刪除」
        used_ids = {r[0] for r in conn.execute("select distinct staff_id from transactions")}
        used_names = _used_staff_names(conn)
        for r in rows:
            r["used"] = r["id"] in used_ids or r["name"] in used_names
    return rows


def _new_session(conn, staff_id):
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(TAIPEI) + timedelta(hours=14)).isoformat()
    conn.execute("insert into sessions values (?,?,?)", (hashlib.sha256(token.encode()).hexdigest(), staff_id, expires))
    return token


PIN_MAX_TRIES = 5      # 連續打錯幾次就鎖
PIN_LOCK_MINUTES = 5   # 鎖多久


def _verify(conn, staff_id, pin):
    row = conn.execute("select * from staff where id = ? and active = 1", (staff_id,)).fetchone()
    if not row:
        raise PosError("名稱或 PIN 不對", 401)
    t = now(conn)
    until = row["locked_until"]
    if until and t.strftime("%Y-%m-%d %H:%M") < until:
        raise PosError(f"PIN 錯太多次，先鎖住到 {until[11:16]}。急用請店長以上幫忙重設 PIN。", 429)
    if not _check_pin(str(pin or ""), row["pin_hash"]):
        tries = row["failed_pins"] + 1
        with tx(conn):
            if tries >= PIN_MAX_TRIES:
                lock_to = (t + timedelta(minutes=PIN_LOCK_MINUTES)).strftime("%Y-%m-%d %H:%M")
                conn.execute("update staff set failed_pins = 0, locked_until = ? where id = ?", (lock_to, row["id"]))
                log(conn, {"id": row["id"], "name": row["name"], "role": row["role"]}, "員工與權限",
                    f"「{row['name']}」PIN 連續錯 {PIN_MAX_TRIES} 次，鎖 {PIN_LOCK_MINUTES} 分鐘")
            else:
                conn.execute("update staff set failed_pins = ? where id = ?", (tries, row["id"]))
        if tries >= PIN_MAX_TRIES:
            raise PosError(f"PIN 連續錯 {PIN_MAX_TRIES} 次，先鎖 {PIN_LOCK_MINUTES} 分鐘。急用請店長以上幫忙重設 PIN。", 429)
        raise PosError(f"PIN 不對（再錯 {PIN_MAX_TRIES - tries} 次會鎖 {PIN_LOCK_MINUTES} 分鐘）", 401)
    if row["failed_pins"] or until:
        with tx(conn):
            conn.execute("update staff set failed_pins = 0, locked_until = null where id = ?", (row["id"],))
    return row


def login(conn, staff_id, pin):
    row = _verify(conn, staff_id, pin)
    with tx(conn):
        return _new_session(conn, row["id"])


def landing_page(conn):
    """登入後先去哪：今天還沒開帳（或早班交班後晚班還沒開帳）就先開帳（舊版「步驟 1／2」）。"""
    st = day_state(conn)
    return "/cash.html" if (not st["opened"] and not st["closed"]) or st["late_open_needed"] else "/checkout.html"


def staff_from_token(conn, token):
    if not token:
        return None
    row = conn.execute("""select s.id, s.name, s.role, x.expires_at from sessions x join staff s on s.id = x.staff_id
        where x.token_hash = ? and s.active = 1""", (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
    if not row or row["expires_at"] < datetime.now(TAIPEI).isoformat():
        return None
    return {"id": row["id"], "name": row["name"], "role": row["role"]}


def logout(conn, token):
    with tx(conn):
        conn.execute("delete from sessions where token_hash = ?", (hashlib.sha256((token or "").encode()).hexdigest(),))


# ---------- 營業日：開帳到日結為一輪，跨午夜仍算開帳那天 ----------
def _cutoff(conn):
    value = get_setting(conn, "day_cutoff")
    return value if re.fullmatch(r"\d\d:\d\d", value or "") else SETTING_DEFAULTS["day_cutoff"]


def _overdue_at(date, cutoff):
    h, m = (int(x) for x in cutoff.split(":"))
    return datetime.strptime(date, "%Y-%m-%d") + timedelta(days=1, hours=h, minutes=m)


def _day_row(conn, date):
    return conn.execute("select * from business_days where business_date = ?", (date,)).fetchone()


def _open_row(conn):
    return conn.execute("""select * from business_days where opened_at is not null and closed_at is null
        order by business_date desc limit 1""").fetchone()


def display_day(conn):
    """畫面上的「今天」：開著的營業日；剛日結完、還沒過換日時間的那天；否則 None（新的一天，還沒開帳）。"""
    row = _open_row(conn)
    if row:
        return row
    last = conn.execute("select * from business_days where closed_at is not null order by business_date desc limit 1").fetchone()
    if last and now(conn) < _overdue_at(last["business_date"], _cutoff(conn)):
        return last
    return None


def business_date(conn):
    row = display_day(conn)
    return row["business_date"] if row else calendar_date(conn)


def day_state(conn):
    row = display_day(conn)
    date = row["business_date"] if row else calendar_date(conn)
    opened, closed = bool(row and row["opened_at"]), bool(row and row["closed_at"])
    cutoff = _cutoff(conn)
    overdue = opened and not closed and now(conn) >= _overdue_at(date, cutoff)
    return {"business_date": date, "opened": opened, "closed": closed, "overdue": overdue, "cutoff": cutoff,
            "late_open_needed": opened and not closed and _late_open_needed(conn, date),
            "opened_at": row["opened_at"] if row else None, "opened_by": row["opened_by"] if row else None,
            "closed_at": row["closed_at"] if row else None, "float": row["float"] if row and opened else None}


def _assert_can_sell(conn):
    st = day_state(conn)
    if st["closed"]:
        raise PosError(f"營業日 {st['business_date']} 已日結鎖定，不能再收款。要改請到「日結」由有權限的人更正。", 409, code="DAY_CLOSED")
    if not st["opened"]:
        raise PosError("今天還沒開帳，請先完成開帳。", 409, code="NOT_OPENED")
    if st["overdue"]:
        raise PosError(f"營業日 {st['business_date']} 還沒日結，已經過了換日時間 {st['cutoff']}。請先日結，再開新的一天。", 409, code="OVERDUE")
    if st["late_open_needed"]:
        raise PosError("早班已交班，請晚班先點錢箱完成開帳，才能結帳。", 409, code="LATE_NOT_OPENED")
    return st


def _assert_day_editable(conn):
    st = day_state(conn)
    if not st["opened"]:
        raise PosError("今天還沒開帳", 409, code="NOT_OPENED")
    if st["closed"]:
        raise PosError("這個營業日已日結鎖定，要改請先更正解鎖", 409, code="DAY_CLOSED")
    return st


# ---------- 現金清點：開帳（點錯直接修改，操作紀錄留下改前改後） ----------
def _parse_denoms(denoms):
    if not isinstance(denoms, dict):
        raise PosError("請填各面額數量")
    out = {}
    for d in pricing.DENOMS:
        q = denoms.get(str(d), 0)
        if q in (None, ""):
            q = 0
        if not _is_int(q) or q < 0 or q > 10000:
            raise PosError("各面額數量要是 0 到 10000 的整數")
        out[str(d)] = q
    return out, sum(int(d) * q for d, q in out.items())


def _counts(conn, date, kind, shift_no):
    return [dict(r) for r in conn.execute("""select * from cash_counts where business_date = ? and kind = ? and shift_no = ?
        order by version""", (date, kind, shift_no))]


def _count_view(rows):
    if not rows:
        return None
    eff, first = rows[-1], rows[0]   # 舊資料可能有多個更正版本，以最後一筆為準
    return {"counted": eff["counted"], "target": eff["target"], "denoms": json.loads(eff["denoms_json"]), "note": eff["note"],
            "by": first["staff_name"], "at": first["created_at"]}


def open_day(conn, staff, target, denoms, note="", confirmed=False):
    """開帳：依面額清點備用金，人工確認後送出。點錯由有權限的人修改（correct_open）。"""
    require(conn, staff, "OPEN_CASH")
    if confirmed is not True:
        raise PosError("請勾選「我已人工清點上述面額與數量」")
    if not _is_int(target) or target < 0 or target > 1_000_000:
        raise PosError("目標備用金要是 0 到 1,000,000 的整數")
    denoms, counted = _parse_denoms(denoms)
    note = (note or "").strip()[:200]
    with tx(conn):
        if _open_row(conn):
            raise PosError("今天已經開帳；要改請由有權限的人按「修改開帳」", 409)
        shown = display_day(conn)
        if shown:
            raise PosError(f"營業日 {shown['business_date']} 已日結。{_cutoff(conn)} 後才能開新的一天；要再營業請先更正解鎖。", 409)
        date, at = calendar_date(conn), stamp(conn)
        row = _day_row(conn, date)
        if row and row["closed_at"]:
            raise PosError(f"{date} 已經日結過", 409)
        if row:
            conn.execute("update business_days set float = ?, opened_at = ?, opened_by = ? where business_date = ?", (counted, at, staff["name"], date))
        else:
            conn.execute("insert into business_days (business_date, float, opened_at, opened_by) values (?,?,?,?)", (date, counted, at, staff["name"]))
        conn.execute("""insert into cash_counts (business_date, kind, shift_no, version, staff_name, target, counted, denoms_json, note, created_at)
            values (?, 'OPEN', 1, 0, ?, ?, ?, ?, ?, ?)""", (date, staff["name"], target, counted, json.dumps(denoms), note, at))
        set_setting(conn, "cash_target_last", target)
        log(conn, staff, "開帳結班", f"開帳：清點 {counted} 元，目標 {target} 元，差額 {counted - target}" + (f"（{note}）" if note else ""))


def correct_open(conn, staff, target, denoms, note="", confirmed=False):
    """修改開帳：直接改開帳點鈔，操作紀錄留下誰在幾點把多少改成多少。"""
    require(conn, staff, "CORRECT_CASH")
    if confirmed is not True:
        raise PosError("請勾選「我已人工清點上述面額與數量」")
    if not _is_int(target) or target < 0 or target > 1_000_000:
        raise PosError("目標備用金要是 0 到 1,000,000 的整數")
    denoms, counted = _parse_denoms(denoms)
    with tx(conn):
        st = _assert_day_editable(conn)
        date = st["business_date"]
        rows = _counts(conn, date, "OPEN", 1)
        if not rows:
            raise PosError("找不到原始開帳紀錄", 409)
        before = rows[-1]
        conn.execute("update cash_counts set target = ?, counted = ?, denoms_json = ?, note = ? where id = ?",
                     (target, counted, json.dumps(denoms), (note or "").strip()[:200], before["id"]))
        conn.execute("update business_days set float = ? where business_date = ?", (counted, date))
        # 交班後才改開帳：差的是早班的起點，早班應有現金跟著調整
        conn.execute("update cash_counts set expected = expected + ? where business_date = ? and kind = 'HANDOVER' and left_json is not null",
                     (counted - before["counted"], date))
        log(conn, staff, "開帳結班", f"修改開帳：清點 {before['counted']} → {counted} 元，目標 {before['target']} → {target} 元")


def _late_open(conn, date):
    """晚班開帳：接班時點錢箱的紀錄（開帳的第 2 班）。"""
    return _count_view(_counts(conn, date, "OPEN", 2))


def _late_open_needed(conn, date):
    return bool(_handover(conn, date)) and not _late_open(conn, date)


def _can_redo_late(conn, staff, late):
    return late["by"] == staff["name"] or can(conn, staff, "CORRECT_CASH")


def open_late(conn, staff, denoms, note="", confirmed=False):
    """晚班開帳（六日）：交班後點錢箱，跟早班留下的錢核對；不一樣要填原因。只是核對，不改兩班差額的算法。
    點錯可以重點：自己點的，或有更正權限的人。"""
    require(conn, staff, "OPEN_CASH")
    if confirmed is not True:
        raise PosError("請勾選「我已人工清點上述面額與數量」")
    denoms, counted = _parse_denoms(denoms)
    note = (note or "").strip()[:200]
    with tx(conn):
        date = _assert_day_editable(conn)["business_date"]
        ho = _handover(conn, date)
        if not ho:
            raise PosError("早班還沒交班，不用做晚班開帳", 409)
        if counted != ho["left"] and not note:
            raise PosError(f"點到 {counted} 元，跟早班留下的 {ho['left']} 元不一樣，請填原因")
        before = ho["late_open"]
        if before and not _can_redo_late(conn, staff, before):
            raise PosError("晚班已經開帳；要重點請由本人或有更正權限的人處理", 403, code="NO_PERMISSION")
        conn.execute("delete from cash_counts where business_date = ? and kind = 'OPEN' and shift_no = 2", (date,))
        conn.execute("""insert into cash_counts (business_date, kind, shift_no, version, staff_name, target, counted, denoms_json, note, created_at)
            values (?, 'OPEN', 2, 0, ?, ?, ?, ?, ?, ?)""", (date, staff["name"], ho["left"], counted, json.dumps(denoms), note, stamp(conn)))
        log(conn, staff, "開帳結班", (f"晚班重新開帳：清點 {before['counted']} → {counted} 元" if before else f"晚班開帳：清點 {counted} 元")
            + f"，早班留下 {ho['left']} 元，差額 {counted - ho['left']}" + (f"（{note}）" if note else ""))
        enqueue_live_day(conn, date)


def cash_view(conn, staff):
    st = day_state(conn)
    date = st["business_date"]
    ho = _handover(conn, date) if st["opened"] else None
    late = ho and {"left": ho["left"], "by": ho["by"], "at": ho["at"], "reason": ho["note"] if ho["left"] != HANDOVER_FLOAT else "",
                   "open": ho["late_open"], "can_redo": bool(ho["late_open"]) and not st["closed"] and _can_redo_late(conn, staff, ho["late_open"])}
    opening = _count_view(_counts(conn, date, "OPEN", 1)) if st["opened"] else None
    return {"state": st, "opening": opening, "late": late,
            "denominations": pricing.DENOMS, "default_target": int(get_setting(conn, "cash_target_last") or 5000),
            "can_open": can(conn, staff, "OPEN_CASH"), "can_correct": can(conn, staff, "CORRECT_CASH")}


# ---------- 商品、折扣規則 ----------
def _promos(conn):
    links = {}
    for r in conn.execute("select promo_id, product_id from promotion_products"):
        links.setdefault(r["promo_id"], []).append(r["product_id"])
    promos = []
    for r in conn.execute("select * from promotions order by id"):
        p = dict(r)
        p["dows"] = [int(x) for x in p["dows"].split(",")] if p["dows"] else None
        p["product_ids"] = links.get(p["id"]) or ([p["product_id"]] if p["product_id"] else [])
        promos.append(p)
    return promos


def _bundles(conn):
    slot_products = {}
    for r in conn.execute("select slot_id, product_id from bundle_slot_products"):
        slot_products.setdefault(r["slot_id"], []).append(r["product_id"])
    slots = {}
    for r in conn.execute("select * from bundle_slots order by bundle_id, seq"):
        s_ = dict(r)
        s_["product_ids"] = slot_products.get(s_["id"], [])
        slots.setdefault(s_["bundle_id"], []).append(s_)
    out = []
    for r in conn.execute("select * from bundles order by id"):
        b = dict(r)
        b["dows"] = [int(x) for x in b["dows"].split(",")] if b["dows"] else None
        b["slots"] = slots.get(b["id"], [])
        out.append(b)
    return out


BUNDLE_KINDS = {"SET_PERCENT": "組合打折", "SET_PRICE": "組合價", "PAIR": "同價位兩件"}


def _bundle_desc(b, names):
    def slot_text(s_):
        what = f"{CAT_NAMES.get(s_['category'], s_['category'])}任選" if s_["scope"] == "CATEGORY" else "／".join(names.get(i, "?") for i in s_["product_ids"])
        return what if b["kind"] == "PAIR" else f"{what} ×{s_['qty']}"
    items = " ＋ ".join(slot_text(s_) for s_ in b["slots"])
    if b["kind"] == "SET_PERCENT":
        how = f"整組打 {b['percent'] / 10:g} 折"
    elif b["kind"] == "SET_PRICE":
        how = f"整組 {b['price']} 元"
    else:
        how = "買一送一（同價位）" if b["percent"] == 0 else f"同價位第二件 {b['percent'] / 10:g} 折"
    return f"{items}：{how}"


def court_period(when):
    """結帳頁標亮「現在這個時段」的場租費率（只是提示，店員還是自己選）。國定假日系統不知道，要店員自己看。"""
    if when.weekday() >= 5:
        return "假日"
    if when.hour >= 18:
        return "平日尖峰"
    if when.hour >= 8:
        return "活動價"   # 2026-12-20 平日離峰改名活動價，平日白天照樣標「現在」
    return None


def catalog(conn):
    when = now(conn)
    products = [dict(r) for r in conn.execute("select * from products order by category, id")]
    used = _used_product_ids(conn)
    sold = _sold_counts(conn, when)
    for p in products:
        p["used"] = p["id"] in used
        p["sold"] = sold.get(p["id"], 0)
    names = {p["id"]: p["name"] for p in products}
    today = when.strftime("%Y-%m-%d")
    promo_view = []
    for p in _promos(conn):
        status = "已結束" if p["ended_at"] or today > p["date_to"] else ("未開始" if today < p["date_from"] else "期間內")
        target = (f"整個分類：{CAT_NAMES.get(p['category'], p['category'])}" if p["scope"] == "CATEGORY"
                  else "、".join(names.get(i, "?") for i in p["product_ids"]))
        promo_view.append(dict(p, target=target, status=status, active_now=pricing.promo_active(p, when)))
    bundle_view = []
    for b in _bundles(conn):
        status = "已結束" if b["ended_at"] or today > b["date_to"] else ("未開始" if today < b["date_from"] else "期間內")
        bundle_view.append(dict(b, desc=_bundle_desc(b, names), status=status, active_now=pricing.promo_active(b, when),
                                kind_label=BUNDLE_KINDS[b["kind"]]))
    return {"products": products, "promotions": promo_view, "bundles": bundle_view, "parking_rate": pricing.PARKING_RATE,
            "parking_max": pricing.PARKING_MAX, "courts": pricing.COURTS,
            "parking_code": get_setting(conn, "parking_code"), "categories": CAT_NAMES, "court_now": court_period(when)}


POPULAR_DAYS = 30   # 結帳頁「常用」排序：看最近幾天


def _sold_counts(conn, when):
    """每個商品最近 30 天出現在幾張已完成的單裡（看張數不看件數，一次買一箱不會把它推到最前面）。"""
    since = (when - timedelta(days=POPULAR_DAYS)).strftime("%Y-%m-%d")
    return {r[0]: r[1] for r in conn.execute("""select l.product_id, count(distinct l.tx_id) from transaction_lines l
        join transactions t on t.id = l.tx_id where t.status = 'DONE' and t.business_date >= ? and l.product_id is not null
        group by l.product_id""", (since,))}


CATEGORY_NAMES = {"飲料食品": "drink", "飲料": "drink", "食品": "drink", "商品": "goods", "服務": "goods", "場租": "court",
                  "方案": "plan", "方案（預收）": "plan", "代收": "agency", "活動": "event", "暢打": "event", "活動（暢打）": "event", "活動／暢打": "event"}


def _check_product(barcode, name, category, price):
    barcode, name = (barcode or "").strip(), (name or "").strip()
    category = CATEGORY_NAMES.get(category, category)
    if not barcode or any(ch.isspace() for ch in barcode) or len(barcode) > 100:
        raise PosError(f"條碼「{barcode}」不能空白或含空格（數字、英數都可以）")
    if not name or category not in CAT_NAMES or not _is_int(price) or price < 0:
        raise PosError(f"條碼 {barcode}：請填名稱、分類（飲料食品／商品／場租／方案／代收／活動）與售價")
    return barcode, name, category, price


def _assert_not_parking_code(conn, barcode):
    if barcode == get_setting(conn, "parking_code"):
        raise PosError(f"條碼 {barcode} 是停車費條碼，不能當商品條碼", 409)


def create_product(conn, staff, barcode, name, category, price):
    require(conn, staff, "MANAGE_PRODUCTS")
    barcode, name, category, price = _check_product(barcode, name, category, price)
    _assert_not_parking_code(conn, barcode)
    with tx(conn):
        if conn.execute("select 1 from products where barcode = ?", (barcode,)).fetchone():
            raise PosError("這個條碼已經建過", 409)
        conn.execute("insert into products (barcode, name, category, price, updated_at) values (?,?,?,?,?)", (barcode, name, category, price, stamp(conn)))
        log(conn, staff, "費率與折扣變更", f"新增商品「{name}」{barcode} 售價 {price}")


def import_products(conn, staff, text, apply):
    """整批匯入：每行「條碼,名稱,分類,售價」。先全部檢查，有錯就整批不動；apply=False 只預覽。"""
    require(conn, staff, "MANAGE_PRODUCTS")
    rows, errors = [], []
    parking = get_setting(conn, "parking_code")
    for n, raw in enumerate((text or "").replace("\t", ",").splitlines(), 1):
        cells = [c.strip() for c in raw.split(",")]
        if not raw.strip() or cells[0] in ("條碼", "barcode"):
            continue
        try:
            if len(cells) < 4:
                raise PosError("欄位不足")
            price = int(cells[3]) if cells[3].lstrip("-").isdigit() else None
            row = _check_product(cells[0], cells[1], cells[2], price)
            if row[0] == parking:
                raise PosError("這是停車費條碼，不能當商品條碼")
            rows.append(row)
        except PosError as exc:
            errors.append(f"第 {n} 行：{exc}")
    codes = [r[0] for r in rows]
    dup = {c for c in codes if codes.count(c) > 1}
    if dup:
        errors.append("檔案裡條碼重複：" + "、".join(sorted(dup)))
    if not rows and not errors:
        errors.append("沒有讀到任何商品")
    existing = {r["barcode"] for r in conn.execute("select barcode from products")}
    preview = {"new": sum(1 for r in rows if r[0] not in existing), "update": sum(1 for r in rows if r[0] in existing), "errors": errors}
    if errors or not apply:
        return preview
    with tx(conn):
        for barcode, name, category, price in rows:
            conn.execute("""insert into products (barcode, name, category, price, updated_at) values (?,?,?,?,?)
                on conflict(barcode) do update set name = excluded.name, category = excluded.category, price = excluded.price,
                active = 1, updated_at = excluded.updated_at""", (barcode, name, category, price, stamp(conn)))
        log(conn, staff, "費率與折扣變更", f"整批匯入商品：新增 {preview['new']}、更新 {preview['update']}")
    preview["applied"] = True
    return preview


def create_partner(conn, staff, partner, price, note=""):
    """合作單位包場：老闆談好的單位與每小時價格。建成「場租」分類的商品，條碼自動產生，營收算場租一般。"""
    require(conn, staff, "MANAGE_PRODUCTS")
    partner, note = (partner or "").strip(), (note or "").strip()
    if not partner or len(partner) > 30:
        raise PosError("請填合作單位名稱（30 字以內）")
    if not _is_int(price) or price <= 0:
        raise PosError("每小時價格要是大於 0 的整數")
    with tx(conn):
        if conn.execute("select 1 from products where partner = ? and active = 1", (partner,)).fetchone():
            raise PosError(f"「{partner}」已經有包場價格了；要改價請直接改那一筆", 409)
        barcode = db.partner_barcode(conn)
        conn.execute("""insert into products (barcode, name, category, price, partner, note, updated_at)
            values (?, ?, 'court', ?, ?, ?, ?)""", (barcode, db.partner_product_name(partner), price, partner, note, stamp(conn)))
        log(conn, staff, "費率與折扣變更", f"新增合作單位包場「{partner}」每小時 {price}" + (f"（{note}）" if note else ""))


def update_product(conn, staff, product_id, price=None, active=None, note=None, name=None):
    require(conn, staff, "MANAGE_PRODUCTS")
    with tx(conn):
        p = conn.execute("select * from products where id = ?", (product_id,)).fetchone()
        if not p:
            raise PosError("找不到商品", 404)
        if note is not None and p["partner"]:
            conn.execute("update products set note = ?, updated_at = ? where id = ?", (str(note).strip()[:200], stamp(conn), product_id))
            log(conn, staff, "費率與折扣變更", f"「{p['name']}」備註改為：{str(note).strip()[:200] or '（空白）'}")
        title = p["name"]
        if name is not None and str(name).strip() != p["name"]:
            title = str(name).strip()
            if p["category"] in ("court", "event"):
                raise PosError("場租、包場、暢打的名稱是系統用來判斷時段和統計的，不能改")
            if not title or len(title) > 60:
                raise PosError("商品名稱要填，最多 60 字")
            if conn.execute("select 1 from products where name = ? and active = 1 and id <> ?", (title, product_id)).fetchone():
                raise PosError(f"已經有販售中的商品叫「{title}」，請換一個名稱", 409)
            conn.execute("update products set name = ?, updated_at = ? where id = ?", (title, stamp(conn), product_id))
            log(conn, staff, "費率與折扣變更", f"商品改名「{p['name']}」→「{title}」")
        if price is not None:
            if not _is_int(price) or price < 0:
                raise PosError("售價要是 0 以上的整數")
            if price != p["price"]:
                conn.execute("update products set price = ?, updated_at = ? where id = ?", (price, stamp(conn), product_id))
                log(conn, staff, "費率與折扣變更", f"「{title}」售價 {p['price']} → {price}")
        if active is not None:
            conn.execute("update products set active = ?, updated_at = ? where id = ?", (1 if active else 0, stamp(conn), product_id))
            log(conn, staff, "費率與折扣變更", f"「{p['name']}」{'恢復販售' if active else '停售'}")


def _used_product_ids(conn):
    """出現在交易明細、期間折扣、組合優惠裡的商品。用過的只能停售，不能刪除。"""
    ids = set()
    for sql in ("select product_id from transaction_lines", "select product_id from promotion_products",
                "select product_id from promotions", "select product_id from bundle_slot_products"):
        ids.update(r[0] for r in conn.execute(sql) if r[0] is not None)
    return ids


def delete_product(conn, staff, product_id):
    require(conn, staff, "MANAGE_PRODUCTS")
    with tx(conn):
        p = conn.execute("select * from products where id = ?", (product_id,)).fetchone()
        if not p:
            raise PosError("找不到商品", 404)
        if product_id in _used_product_ids(conn):
            raise PosError(f"「{p['name']}」已經用在交易或折扣裡，只能停售，不能刪除", 409)
        conn.execute("delete from products where id = ?", (product_id,))
        log(conn, staff, "費率與折扣變更", f"刪除商品「{p['name']}」（條碼 {p['barcode']}，沒有任何紀錄）")


def parse_percent(value):
    """台灣說法：8 折 = 80%、85 折 = 85%、9.5 折 = 95%。回傳 1–99 的整數百分比。"""
    s = str(value or "").strip().replace("折", "")
    try:
        x = float(s)
    except ValueError:
        raise PosError("折數請填像 8、85、9.5 這樣的數字")
    pct = round(x * 10) if x < 10 else round(x)
    if not 1 <= pct <= 99:
        raise PosError("折數要介於 0.1 折到 99 折之間")
    return pct


def create_promotion(conn, staff, body):
    require(conn, staff, "MANAGE_PROMOTIONS")
    name = (body.get("name") or "").strip()
    kind = body.get("kind") or "PRICE"
    scope = body.get("scope") or "PRODUCTS"
    try:
        datetime.strptime(body["date_from"], "%Y-%m-%d"); datetime.strptime(body["date_to"], "%Y-%m-%d")
    except (KeyError, ValueError, TypeError):
        raise PosError("請填生效日與截止日")
    if not name or body["date_to"] < body["date_from"]:
        raise PosError("名稱必填，截止日不能早於生效日")
    price = percent = None
    if kind == "PRICE":
        price = body.get("price")
        if not _is_int(price) or price < 0:
            raise PosError("特價要是 0 以上的整數")
    elif kind == "PERCENT":
        percent = parse_percent(body.get("percent"))
    else:
        raise PosError("折扣類型不正確")
    category, product_ids = None, []
    if scope == "CATEGORY":
        category = body.get("category")
        if category not in pricing.REVENUE_CATS:
            raise PosError("分類折扣只能選飲料食品、商品或場租（方案、代收不打折）")
        if kind == "PRICE":
            raise PosError("整個分類請用「打 N 折」，特價金額只能套在指定商品")
    elif scope == "PRODUCTS":
        product_ids = sorted({int(x) for x in (body.get("product_ids") or []) if str(x).isdigit()})
        if not product_ids:
            raise PosError("請至少選一個商品")
    else:
        raise PosError("套用範圍不正確")
    dows = body.get("dows") or None
    if dows and not all(_is_int(d) and 0 <= d <= 6 for d in dows):
        raise PosError("星期設定不正確")
    ts, te = body.get("time_start") or None, body.get("time_end") or None
    if (ts is None) != (te is None) or (ts and te <= ts):
        raise PosError("時段要同時填開始與結束，且結束晚於開始")
    with tx(conn):
        names = []
        for pid in product_ids:
            prod = conn.execute("select name, category from products where id = ?", (pid,)).fetchone()
            if not prod:
                raise PosError("找不到商品", 404)
            if prod["category"] not in pricing.REVENUE_CATS:
                raise PosError(f"「{prod['name']}」是方案或代收，不能打折")
            names.append(prod["name"])
        cur = conn.execute("""insert into promotions (name, kind, price, percent, scope, category, product_id, date_from, date_to,
            dows, time_start, time_end, created_by, created_at) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (name, kind, price, percent, scope, category, product_ids[0] if product_ids else None, body["date_from"], body["date_to"],
                            ",".join(str(int(d)) for d in sorted(set(dows))) if dows else None, ts, te, staff["name"], stamp(conn)))
        for pid in product_ids:
            conn.execute("insert into promotion_products (promo_id, product_id) values (?,?)", (cur.lastrowid, pid))
        what = f"整個{CAT_NAMES[category]}" if category else "、".join(names)
        how = f"{price} 元" if kind == "PRICE" else f"{percent / 10:g} 折"
        log(conn, staff, "費率與折扣變更", f"新增期間折扣「{name}」：{what} {how}，{body['date_from']}～{body['date_to']}")


def end_promotion(conn, staff, promo_id):
    """已開始的折扣不能改內容，只能提前結束再開新的。"""
    require(conn, staff, "MANAGE_PROMOTIONS")
    with tx(conn):
        p = conn.execute("select * from promotions where id = ? and ended_at is null", (promo_id,)).fetchone()
        if not p:
            raise PosError("找不到進行中的折扣", 404)
        conn.execute("update promotions set ended_at = ? where id = ?", (stamp(conn), promo_id))
        log(conn, staff, "費率與折扣變更", f"提前結束期間折扣「{p['name']}」")


def _check_period(body):
    try:
        datetime.strptime(body["date_from"], "%Y-%m-%d"); datetime.strptime(body["date_to"], "%Y-%m-%d")
    except (KeyError, ValueError, TypeError):
        raise PosError("請填生效日與截止日")
    if body["date_to"] < body["date_from"]:
        raise PosError("截止日不能早於生效日")
    dows = body.get("dows") or None
    if dows and not all(_is_int(d) and 0 <= d <= 6 for d in dows):
        raise PosError("星期設定不正確")
    ts, te = body.get("time_start") or None, body.get("time_end") or None
    if (ts is None) != (te is None) or (ts and te <= ts):
        raise PosError("時段要同時填開始與結束，且結束晚於開始")
    return (",".join(str(int(d)) for d in sorted(set(dows))) if dows else None), ts, te


def create_bundle(conn, staff, body):
    """組合優惠：slots 每個條件 {scope: PRODUCTS|CATEGORY, product_ids|category, qty}。
    SET_PERCENT 填 percent（折數）、SET_PRICE 填 price、PAIR 只要一個條件，percent 填第二件折數（0 = 免費）。"""
    require(conn, staff, "MANAGE_PROMOTIONS")
    name = (body.get("name") or "").strip()[:40]
    kind = body.get("kind")
    if not name:
        raise PosError("請填組合名稱")
    if kind not in BUNDLE_KINDS:
        raise PosError("請選優惠方式")
    dows, ts, te = _check_period(body)
    percent = price = None
    if kind == "SET_PERCENT":
        percent = parse_percent(body.get("percent"))
    elif kind == "SET_PRICE":
        price = body.get("price")
        if not _is_int(price) or price < 0:
            raise PosError("組合價要是 0 以上的整數")
    else:
        raw = str(body.get("percent") if body.get("percent") is not None else "").strip()
        percent = 0 if raw in ("0", "免費", "") else parse_percent(raw)
    slots = body.get("slots") or []
    if kind == "PAIR":
        slots = slots[:1]
    if not slots or len(slots) > 3:
        raise PosError("請設定 1 到 3 個條件")
    clean = []
    with tx(conn):
        for i, s_ in enumerate(slots, 1):
            scope = s_.get("scope") or "PRODUCTS"
            qty = 2 if kind == "PAIR" else s_.get("qty")
            if not _is_int(qty) or not 1 <= qty <= 20:
                raise PosError(f"條件 {i}：件數要是 1 到 20")
            if scope == "CATEGORY":
                if s_.get("category") not in pricing.REVENUE_CATS:
                    raise PosError(f"條件 {i}：分類只能選飲料食品、商品或場租")
                clean.append((scope, s_["category"], qty, []))
            elif scope == "PRODUCTS":
                ids = sorted({int(x) for x in (s_.get("product_ids") or []) if str(x).isdigit()})
                if not ids:
                    raise PosError(f"條件 {i}：請至少勾一個商品")
                for pid in ids:
                    prod = conn.execute("select name, category from products where id = ?", (pid,)).fetchone()
                    if not prod:
                        raise PosError("找不到商品", 404)
                    if prod["category"] not in pricing.REVENUE_CATS:
                        raise PosError(f"「{prod['name']}」是方案或代收，不能參加組合")
                clean.append((scope, None, qty, ids))
            else:
                raise PosError("套用範圍不正確")
        cur = conn.execute("""insert into bundles (name, kind, percent, price, max_uses, date_from, date_to, dows, time_start, time_end,
            created_by, created_at) values (?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (name, kind, percent, price, None, body["date_from"], body["date_to"], dows, ts, te, staff["name"], stamp(conn)))
        bid = cur.lastrowid
        for i, (scope, category, qty, ids) in enumerate(clean, 1):
            sid = conn.execute("insert into bundle_slots (bundle_id, seq, scope, category, qty) values (?,?,?,?,?)",
                               (bid, i, scope, category, qty)).lastrowid
            for pid in ids:
                conn.execute("insert into bundle_slot_products (slot_id, product_id) values (?,?)", (sid, pid))
        b = next(x for x in _bundles(conn) if x["id"] == bid)
        names = {r["id"]: r["name"] for r in conn.execute("select id, name from products")}
        log(conn, staff, "費率與折扣變更", f"新增組合優惠「{name}」：{_bundle_desc(b, names)}，{body['date_from']}～{body['date_to']}")


def end_bundle(conn, staff, bundle_id):
    """已開始的組合不能改內容，只能提前結束再開新的（跟期間折扣一樣，帳才追得回來）。"""
    require(conn, staff, "MANAGE_PROMOTIONS")
    with tx(conn):
        b = conn.execute("select * from bundles where id = ? and ended_at is null", (bundle_id,)).fetchone()
        if not b:
            raise PosError("找不到進行中的組合優惠", 404)
        conn.execute("update bundles set ended_at = ? where id = ?", (stamp(conn), bundle_id))
        log(conn, staff, "費率與折扣變更", f"提前結束組合優惠「{b['name']}」")


# ---------- 結帳 ----------
def _new_tx_id(conn):
    prefix = business_date(conn).replace("-", "")
    last = conn.execute("select id from transactions where id like ? order by id desc limit 1", (prefix + "-%",)).fetchone()
    seq = int(last["id"].split("-")[1]) + 1 if last else 1
    return f"{prefix}-{seq:04d}"


def _current_tx(conn, staff, create=True):
    date = business_date(conn)
    row = conn.execute("""select * from transactions where staff_id = ? and status in ('DRAFT','LOCKED')
        order by created_at desc, id desc limit 1""", (staff["id"],)).fetchone()
    if row and row["business_date"] != date:
        # 前一個營業日留下的單（通常是空單）：取消並留號，不讓它跑進新的一天
        conn.execute("update transactions set status = 'CANCELLED' where id = ?", (row["id"],))
        enqueue_transaction(conn, row["id"])
        row = None
    if row or not create:
        return row
    tx_id = _new_tx_id(conn)   # 單號一建立就占用，取消也留號，所以不跳號
    conn.execute("""insert into transactions (id, business_date, status, staff_id, staff_name, created_at)
        values (?,?,?,?,?,?)""", (tx_id, date, "DRAFT", staff["id"], staff["name"], stamp(conn)))
    return conn.execute("select * from transactions where id = ?", (tx_id,)).fetchone()


def _lines(conn, tx_id):
    return [dict(r) for r in conn.execute("select * from transaction_lines where tx_id = ? order by id", (tx_id,))]


def _priced_full(conn, t):
    """DRAFT 用現在時間即時算價（含組合優惠）；鎖定後用鎖定當下凍結的價格與組合。回傳 (lines, 組合套用)。"""
    lines = _lines(conn, t["id"])
    if t["status"] == "DRAFT":
        return pricing.price_cart(lines, now(conn), _promos(conn), _bundles(conn))
    return lines, json.loads(t["bundle_json"] or "[]")


def cart_view(conn, staff):
    st = day_state(conn)
    base = {"day": st, "parking_code": get_setting(conn, "parking_code"), "parking_rate": pricing.PARKING_RATE,
            "parking_max": pricing.PARKING_MAX, "perms": my_permissions(conn, staff)}
    if not st["opened"] or st["closed"] or st["overdue"] or st["late_open_needed"]:
        return dict(base, tx=None, lines=[], bundles=[], totals=pricing.totals([]))
    with tx(conn):
        t = _current_tx(conn, staff)
    lines, apps = _priced_full(conn, t)
    return dict(base, tx=dict(t), parking_cars=[{"hours": h, "amount": pricing.parking_amount(h)} for h in parking_cars(t)], lines=lines, bundles=apps,
                totals=pricing.totals(lines, t["manual_amount"], parking_cars(t), pricing.bundle_total(apps)))


def _draft(conn, staff):
    _assert_can_sell(conn)
    t = _current_tx(conn, staff)
    if t["status"] != "DRAFT":
        raise PosError("品項已鎖定。要改品項請先按「取消鎖定」。", 409)
    return t


def _open_tx(conn, staff):
    """DRAFT 或 LOCKED 都可以（折抵類動作）。"""
    _assert_can_sell(conn)
    return _current_tx(conn, staff)


def _add_line(conn, t, key, name, category, kind, unit, product_id=None, value=0, house_cut=None):
    existing = conn.execute("select id from transaction_lines where tx_id = ? and line_key = ?", (t["id"], key)).fetchone()
    if existing:
        conn.execute("update transaction_lines set qty = qty + 1 where id = ?", (existing["id"],))
    else:
        conn.execute("""insert into transaction_lines (tx_id, line_key, product_id, name, category, kind, unit, qty, value, created_at, house_cut)
            values (?,?,?,?,?,?,?,1,?,?,?)""", (t["id"], key, product_id, name, category, kind, unit, value, stamp(conn), house_cut))


def _check_limit(conn, t, manual, cars):
    lines, apps = _priced_full(conn, t)
    tot = pricing.totals(lines, manual, cars, pricing.bundle_total(apps))
    if tot["over_limit"]:
        raise PosError(f"手動折抵 {manual} 元不能超過飲料、商品、場租的金額 {tot['eligible']} 元（停車費、代收、暢打、活動費不能折）", 409)
    return tot


def add_product(conn, staff, product_id=None, barcode=None):
    require(conn, staff, "CHECKOUT")
    with tx(conn):
        if barcode is not None:
            code = str(barcode).strip()
            if not code:
                raise PosError("沒有讀到條碼內容", 422)
            if code == get_setting(conn, "parking_code"):
                t = _open_tx(conn, staff)
                cars = parking_cars(t) or [0]            # 刷條碼加在最後一台；要多加一台用畫面上的按鈕
                cars[-1] = min(cars[-1] + 1, 99)
                _save_cars(conn, t, cars)
                which = f"第 {len(cars)} 台" if len(cars) > 1 else ""
                return f"停車費（{which}共 {cars[-1]} 小時，{pricing.parking_amount(cars[-1])} 元）"
            t = _draft(conn, staff)
            if code.startswith("BW-BKG-"):
                raise PosError("這是預約條碼。預約系統還沒串接，請刷場租條碼，再用「手動折抵」扣掉已付的金額。", 422)
            # 條碼一律當字串比對：數字、英數、QR 內容都可以，只要商品主檔有建
            p = conn.execute("select * from products where barcode = ?", (code,)).fetchone()
            if not p:
                raise PosError(f"查無條碼「{code[:40]}」，沒有加入。", 404, code="UNKNOWN_BARCODE")
        else:
            t = _draft(conn, staff)
            p = conn.execute("select * from products where id = ?", (product_id,)).fetchone()
            if not p:
                raise PosError("找不到商品", 404)
        if not p["active"]:
            raise PosError(f"「{p['name']}」已停售", 409)
        _add_line(conn, t, f"p{p['id']}", p["name"], p["category"], "sale", p["price"], product_id=p["id"], house_cut=p["house_cut"])
        return p["name"]


ACTIVITY_MAX = 999_999


def add_activity(conn, staff, name, amount):
    """活動費：場地租給別人辦活動（特賣會、比賽），每次金額不同，由店員輸入。算「活動／其他」，不打折。"""
    require(conn, staff, "CHECKOUT")
    title = " ".join(str(name or "").split())
    if not title or len(title) > 30:
        raise PosError("請填活動名稱（最多 30 字），例：陀螺比賽")
    if not _is_int(amount) or not 1 <= amount <= ACTIVITY_MAX:
        raise PosError(f"活動費金額要是 1 到 {ACTIVITY_MAX:,} 的整數")
    with tx(conn):
        t = _draft(conn, staff)
        _add_line(conn, t, f"act:{amount}:{title}", f"活動費：{title}", "event", "sale", amount)
    return f"活動費：{title}（{amount:,} 元）"


def set_line_price(conn, staff, line_id, price, reason):
    """當場改成交價（例：原價 25 談成 20）。price 為 None 表示取消改價。完成時記進操作紀錄。"""
    require(conn, staff, "OVERRIDE_PRICE")
    with tx(conn):
        t = _draft(conn, staff)
        line = conn.execute("select * from transaction_lines where id = ? and tx_id = ?", (line_id, t["id"])).fetchone()
        if not line:
            raise PosError("購物車找不到這一項", 404)
        if price is None:
            conn.execute("update transaction_lines set override_price = null, override_reason = null, override_by = null where id = ?", (line_id,))
            return
        if line["house_cut"] is not None:
            raise PosError(f"「{line['name']}」有應付教練的部分，不能改價")
        if not _is_int(price) or price < 0 or price > line["unit"]:
            raise PosError(f"成交價要是 0 到原價 {line['unit']} 之間的整數")
        if not (reason or "").strip():
            raise PosError("請填改價原因")
        conn.execute("update transaction_lines set override_price = ?, override_reason = ?, override_by = ? where id = ?",
                     (price, reason.strip()[:60], staff["name"], line_id))


def change_qty(conn, staff, line_id, delta):
    with tx(conn):
        t = _draft(conn, staff)
        line = conn.execute("select * from transaction_lines where id = ? and tx_id = ?", (line_id, t["id"])).fetchone()
        if not line:
            raise PosError("購物車找不到這一項", 404)
        if line["qty"] + delta <= 0:
            conn.execute("delete from transaction_lines where id = ?", (line_id,))
        else:
            conn.execute("update transaction_lines set qty = qty + ? where id = ?", (delta, line_id))


def set_qty(conn, staff, line_id, qty):
    """直接改「× 數量」：刷一次場租再改成 ×3。0 表示移除。"""
    if not _is_int(qty) or qty < 0 or qty > 999:
        raise PosError("數量要是 0 到 999 的整數")
    with tx(conn):
        t = _draft(conn, staff)
        line = conn.execute("select * from transaction_lines where id = ? and tx_id = ?", (line_id, t["id"])).fetchone()
        if not line:
            raise PosError("購物車找不到這一項", 404)
        if qty == 0:
            conn.execute("delete from transaction_lines where id = ?", (line_id,))
        else:
            conn.execute("update transaction_lines set qty = ? where id = ?", (qty, line_id))


MAX_CARS = 20


def parking_cars(t):
    """這張單每台車的停車小時。舊單只有總時數，當成一台（當時整張單上限就是一台的 90）。"""
    if t["parking_json"]:
        return json.loads(t["parking_json"])
    return [t["parking_hours"]] if t["parking_hours"] else []


def _save_cars(conn, t, cars):
    conn.execute("update transactions set parking_hours = ?, parking_amount = ?, parking_json = ? where id = ?",
                 (sum(cars), pricing.parking_amount(cars), json.dumps(cars) if cars else None, t["id"]))


def parking_text(t):
    cars = parking_cars(t)
    return f"{len(cars)} 台（{'、'.join(str(h) for h in cars)} 小時）" if len(cars) > 1 else f"{t['parking_hours']} 小時"


def _check_hours(hours):
    if not _is_int(hours) or hours < 0 or hours > 99:
        raise PosError("停車時數要是 0 到 99 的整數")


def add_car(conn, staff, hours):
    """停車費多一台車。每台各自最多收 90，加起來沒有上限。"""
    _check_hours(hours)
    if not hours:
        raise PosError("停車時數至少 1 小時")
    with tx(conn):
        t = _open_tx(conn, staff)
        cars = parking_cars(t)
        if len(cars) >= MAX_CARS:
            raise PosError(f"一張單最多 {MAX_CARS} 台車，請分開結帳", 409)
        _save_cars(conn, t, cars + [hours])


def set_parking(conn, staff, hours, car=0):
    """改第 car 台（從 0 算）的小時數；0 小時就拿掉那台。還沒有車時，第 0 台就是新增。"""
    _check_hours(hours)
    with tx(conn):
        t = _open_tx(conn, staff)
        cars = parking_cars(t)
        if not cars and car == 0:
            cars = [0]
        if not _is_int(car) or not 0 <= car < len(cars):
            raise PosError("找不到這台車，請重新整理", 404)
        cars[car] = hours
        _save_cars(conn, t, [h for h in cars if h])


def set_manual(conn, staff, amount, reason):
    """整筆手動折抵：折扣跟預約系統掛勾，由店員用小計算機算好金額輸入。0 表示取消。"""
    require(conn, staff, "MANUAL_DISCOUNT")
    if not _is_int(amount) or amount < 0:
        raise PosError("折抵金額要是 0 以上的整數")
    with tx(conn):
        t = _open_tx(conn, staff)
        _check_limit(conn, t, amount, parking_cars(t))
        if amount == 0:
            conn.execute("update transactions set manual_amount = 0, manual_reason = null, manual_by = null where id = ?", (t["id"],))
        else:
            conn.execute("update transactions set manual_amount = ?, manual_reason = ?, manual_by = ? where id = ?",
                         (amount, (reason or "").strip()[:60] or None, staff["name"], t["id"]))


def lock(conn, staff):
    with tx(conn):
        t = _draft(conn, staff)
        lines, apps = _priced_full(conn, t)
        if not lines and not t["parking_hours"]:
            raise PosError("購物車是空的")
        tot = pricing.totals(lines, t["manual_amount"], parking_cars(t), pricing.bundle_total(apps))
        if tot["over_limit"]:
            raise PosError("手動折抵超過可折抵的金額，請調整手動折抵", 409)
        for l in lines:
            conn.execute("""update transaction_lines set final = ?, total = ?, label = ?, bundle_qty = ?, bundle_discount = ?, bundle_label = ?
                where id = ?""", (l["final"], l["total"], l["label"], l["bundle_qty"], l["bundle_discount"], l["bundle_label"], l["id"]))
        conn.execute("update transactions set status = 'LOCKED', locked_at = ?, gross = ?, bundle_amount = ?, bundle_json = ? where id = ?",
                     (stamp(conn), tot["gross"], tot["bundle"], json.dumps(apps, ensure_ascii=False) if apps else None, t["id"]))


def _locked(conn, staff):
    _assert_can_sell(conn)
    t = _current_tx(conn, staff, create=False)
    if not t or t["status"] != "LOCKED":
        raise PosError("請先按「確認」", 409)
    return t


def unlock(conn, staff):
    with tx(conn):
        t = _locked(conn, staff)
        conn.execute("""update transaction_lines set final = null, total = null, label = null, bundle_qty = 0, bundle_discount = 0,
            bundle_label = null where tx_id = ?""", (t["id"],))
        conn.execute("update transactions set status = 'DRAFT', locked_at = null, bundle_amount = 0, bundle_json = null where id = ?", (t["id"],))


# 發票欄位：載具、統編、捐贈只記在交易上，補開發票時看得到。正式電子發票開立等館方申請完成再做。
def _valid_ban(ban):
    if not re.fullmatch(r"\d{8}", ban):
        return False
    weights = [1, 2, 1, 2, 1, 2, 4, 1]
    total = sum(sum(divmod(int(d) * w, 10)) for d, w in zip(ban, weights))
    return total % 5 == 0 or (ban[6] == "7" and (total + 1) % 5 == 0)


def check_invoice_fields(info):
    info = info or {}
    carrier = (info.get("carrier") or "").strip().upper()
    ban = (info.get("buyer_ban") or "").strip()
    title = (info.get("buyer_title") or "").strip()[:60]
    donate = (info.get("donate_code") or "").strip()
    if carrier and not re.fullmatch(r"/[0-9A-Z.+\-]{7}", carrier):
        raise PosError("手機條碼載具格式不對：要是 / 開頭共 8 碼", code="BAD_CARRIER")
    if ban and not _valid_ban(ban):
        raise PosError("統一編號不正確，請再核對一次", code="BAD_BAN")
    if donate and not re.fullmatch(r"\d{3,7}", donate):
        raise PosError("捐贈碼要是 3 到 7 位數字", code="BAD_DONATE")
    if donate and (carrier or ban):
        raise PosError("捐贈發票不能同時使用載具或統編")
    if title and not ban:
        raise PosError("有抬頭就要填統一編號")
    return {"carrier": carrier or None, "buyer_ban": ban or None, "buyer_title": title or None, "donate_code": donate or None}


def complete(conn, staff, method, received, confirmed, invoice_info=None):
    require(conn, staff, "CHECKOUT")
    inv = check_invoice_fields(invoice_info)
    with tx(conn):
        t = _locked(conn, staff)
        lines = _lines(conn, t["id"])
        tot = pricing.totals(lines, t["manual_amount"], parking_cars(t), t["bundle_amount"] or 0)
        if tot["over_limit"]:
            raise PosError("折抵超過可折抵的金額", 409)
        if tot["total"] == 0:
            method, received = "不收款", None
        elif method not in PAY_METHODS:
            raise PosError("請選付款方式")
        elif method == "現金":
            if not _is_int(received) or received < tot["total"]:
                raise PosError("收到的現金不足")
        elif confirmed is not True:
            raise PosError(f"請確認 {method} 款項已收到")
        conn.execute("""update transactions set status = 'DONE', method = ?, received = ?, total = ?, done_at = ?, shift_no = ?,
            parking_amount = ?, carrier = ?, buyer_ban = ?, buyer_title = ?, donate_code = ? where id = ?""",
                     (method, received if method == "現金" else None, tot["total"], stamp(conn), 1,
                      tot["parking"], inv["carrier"], inv["buyer_ban"], inv["buyer_title"], inv["donate_code"], t["id"]))
        for l in lines:
            if l["override_price"] is not None:
                log(conn, {"name": l["override_by"]}, "人工改價",
                    f"{t['id']}「{l['name']}」{l['unit']} → {l['override_price']} 元 × {l['qty']}（{l['override_reason']}）")
            if pricing.is_activity(l):
                log(conn, staff, "活動費", f"{t['id']}「{l['name']}」{l['unit']} 元 × {l['qty']}")
        for a in json.loads(t["bundle_json"] or "[]"):
            log(conn, staff, "組合優惠", f"{t['id']}「{a['name']}」套用 {a['times']} 次，折扣 {a['discount']} 元")
        if t["manual_amount"]:
            log(conn, {"name": t["manual_by"] or staff["name"]}, "手動折抵",
                f"{t['id']} 折抵 {t['manual_amount']} 元" + (f"（{t['manual_reason']}）" if t["manual_reason"] else ""))
        enqueue_transaction(conn, t["id"])
        enqueue_live_day(conn, t["business_date"])
        return {"id": t["id"], "change": (received - tot["total"]) if method == "現金" else 0}


def cancel_draft(conn, staff):
    with tx(conn):
        t = _current_tx(conn, staff, create=False)
        if not t:
            return
        conn.execute("update transactions set status = 'CANCELLED' where id = ?", (t["id"],))
        enqueue_transaction(conn, t["id"])


# ---------- 交易紀錄與作廢 ----------
def transaction_payload(conn, tx_id):
    t = dict(conn.execute("select * from transactions where id = ?", (tx_id,)).fetchone())
    t["lines"] = _lines(conn, tx_id)
    t["parking_cars"] = parking_cars(t)
    t["stringing"] = pricing.stringing_split(t["lines"])
    return t


def list_transactions(conn, staff, date=None):
    date = date or business_date(conn)
    see_all = can(conn, staff, "VIEW_ALL_RECORDS")
    sql = "select id from transactions where business_date = ? and status in ('DONE','VOIDED','CANCELLED')"
    args = [date]
    if not see_all:
        sql += " and staff_id = ?"
        args.append(staff["id"])
    rows = conn.execute(sql + " order by id", args).fetchall()
    txs = [transaction_payload(conn, r["id"]) for r in rows]
    logs = [dict(r) for r in conn.execute("""select * from op_log where business_date = ? or (business_date is null and substr(at,1,10) = ?)
        order by id desc""", (date, date))] if see_all else []
    return {"date": date, "transactions": txs, "log": logs, "see_all": see_all, "void_reasons": list(VOID_REASONS)}


def void(conn, staff, tx_id, reason=None):
    """已完成的單不改不刪：標記作廢（一定要填原因），原單保留，畫面與 Sheet 另列沖銷；有發票就跟著作廢。"""
    require(conn, staff, "VOID")
    reason = (reason or "").strip()[:60]
    if not reason:
        raise PosError("請選或填作廢原因")
    with tx(conn):
        t = conn.execute("select * from transactions where id = ?", (tx_id,)).fetchone()
        if not t or t["status"] != "DONE":
            raise PosError("只有已完成的單可以作廢", 409)
        day = _day_row(conn, t["business_date"])
        if day and day["closed_at"]:
            raise PosError("這天已日結鎖定，要先由有權限的人更正解鎖", 409)
        conn.execute("update transactions set status = 'VOIDED', voided_at = ?, voided_by = ?, void_reason = ? where id = ?",
                     (stamp(conn), staff["name"], reason, tx_id))
        log(conn, staff, "作廢退款", f"{tx_id} 作廢，沖銷 {t['total']} 元（{t['method']}）｜原因：{reason}")
        enqueue_transaction(conn, tx_id)
        enqueue_live_day(conn, t["business_date"])


def invoice_preview(conn, staff, date=None, tx_id=None):
    """補開發票：依營業日列出已完成的交易；選一筆後依品項與分類彙總。只是預覽，不是正式發票。"""
    require(conn, staff, "REISSUE_INVOICE")
    date = date or business_date(conn)
    rows = conn.execute("""select id, done_at, total, method, staff_name, buyer_ban, carrier from transactions
        where business_date = ? and status = 'DONE' order by id""", (date,)).fetchall()
    result = {"date": date, "transactions": [dict(r) for r in rows], "detail": None}
    if tx_id:
        t = conn.execute("select * from transactions where id = ? and status = 'DONE'", (tx_id,)).fetchone()
        if not t:
            raise PosError("找不到這筆已完成的交易", 404)
        by_item, by_cat, allocated = [], {}, 0
        for l in _lines(conn, tx_id):
            # 品項列折後金額（期間折扣＋攤回的組合折扣）；舊單沒攤的組合折扣在下面另列一行「折扣」
            amount, unit = pricing.net_line(l)
            allocated += l["bundle_discount"] or 0
            key = CAT_NAMES.get(l["category"], l["category"])
            by_item.append({"name": l["name"], "qty": l["qty"], "unit": unit,
                            "amount": amount, "category": key})
            by_cat[key] = by_cat.get(key, 0) + amount
        if t["parking_amount"]:   # 停車費是幫停車場代收，加在品項裡
            by_item.append({"name": f"停車費（代收）{parking_text(t)}", "qty": 1, "unit": t["parking_amount"],
                            "amount": t["parking_amount"], "category": "代收"})
            by_cat["代收"] = by_cat.get("代收", 0) + t["parking_amount"]
        deductions = []
        for a in (json.loads(t["bundle_json"] or "[]") if not allocated else []):
            deductions.append({"name": f"折扣（{a['name']}" + (f" ×{a['times']}" if a["times"] > 1 else "") + "）", "amount": -a["discount"]})
        if t["manual_amount"]:
            deductions.append({"name": "手動折抵" + (f"（{t['manual_reason']}）" if t["manual_reason"] else ""), "amount": -t["manual_amount"]})
        result["detail"] = {"tx": dict(t), "by_item": by_item, "by_category": [{"name": k, "amount": v} for k, v in by_cat.items()],
                            "deductions": deductions}
    return result


# ---------- 日結 ----------
def _day_dict(conn, date):
    row = _day_row(conn, date)
    if not row:
        return {"business_date": date, "float": 0, "opened_at": None, "opened_by": None, "claw": 0, "other": 0, "other_note": "", "machine_taken_by": "",
                "bank": 0, "note": "", "coin": {c: {"light": 0, "ac": 0} for c in pricing.COURTS},
                "denoms": {str(d): 0 for d in pricing.DENOMS}, "closed_at": None, "closed_by": None}
    d = dict(row)
    coin = json.loads(d.pop("coin_json") or "{}")
    d["coin"] = {c: coin.get(c, {"light": 0, "ac": 0}) for c in pricing.COURTS}
    denoms = json.loads(d.pop("denoms_json") or "{}")
    d["denoms"] = {str(x): int(denoms.get(str(x), 0) or 0) for x in pricing.DENOMS}
    return d


def day_view(conn, date=None):
    date = date or business_date(conn)
    day = _day_dict(conn, date)
    expenses = [dict(r) for r in conn.execute("select * from expenses where business_date = ? order by id", (date,))]
    done = [transaction_payload(conn, r["id"]) for r in conn.execute("select id from transactions where business_date = ? and status = 'DONE'", (date,))]
    ho = _handover(conn, date)
    drawer = sum(int(d) * q for d, q in day["denoms"].items())
    # 早班收走的錢加回全天實點；晚班還沒點鈔前先不加，免得出現假的差額
    counted_denoms = day["denoms"]
    if ho and (drawer or day["closed_at"]):
        counted_denoms = {d: q + ho["taken_denoms"][d] for d, q in day["denoms"].items()}
    summary = pricing.day_summary(done, dict(day, denoms=counted_denoms), sum(e["amount"] for e in expenses),
                                  sum(e["amount"] for e in expenses if (e.get("method") or "現金") == "現金"))
    if ho:
        late = ho["left"] + summary["expected"] - ho["expected"]
        ho["late"] = {"expected": late, "counted": drawer, "diff": drawer - late, "ready": bool(drawer or day["closed_at"]),
                      "taken": max(0, drawer - HANDOVER_FLOAT)}   # 晚班也是留底金、其餘投保險箱
    last = conn.execute("select max(coalesce(done_at, created_at)) from transactions where business_date = ?", (date,)).fetchone()[0]
    return {"day": day, "expenses": expenses, "summary": summary, "state": day_state(conn),
            "two_shifts": is_two_shift_day(date), "handover": ho, "counted_denoms": counted_denoms, "float_target": HANDOVER_FLOAT,
            "range": {"from": day["opened_at"], "to": day["closed_at"] or last}}


def day_page(conn, staff):
    """日結頁用的資料。早班收走多少，只給做交班的人和有更正權限的人看；晚班只看自己抽屜的應有、實點、差額。"""
    v = day_view(conn)
    v.pop("counted_denoms")
    ho = v["handover"]
    if ho and ho["by"] != staff["name"] and not can(conn, staff, "CORRECT_CASH"):
        v["handover"] = {"by": ho["by"], "at": ho["at"], "left": ho["left"], "late": ho["late"], "late_open": ho["late_open"],
                         "note": ho["note"] if ho["left"] != HANDOVER_FLOAT else "", "hidden": True}   # 底金不是 5,000 的原因要讓晚班知道
        s = v["summary"]
        s.update({k: ho["late"][k] for k in ("expected", "counted", "diff")})
        del s["cash_in"], s["cash_tx"]
    return v


# ---------- 六日交班（docs/PLAN-班結.md）：早班點鈔、底金留錢箱、其餘投保險箱，晚班再開帳；不鎖帳 ----------
def is_two_shift_day(date):
    return datetime.strptime(date, "%Y-%m-%d").weekday() >= 5


HANDOVER_FLOAT = 5000   # 交班固定留給晚班的零用金，不跟當天開帳金額變（使用者 2026-12-23）


def _handover(conn, date):
    row = conn.execute("""select * from cash_counts where business_date = ? and kind = 'HANDOVER' and left_json is not null
        order by id desc limit 1""", (date,)).fetchone()
    if not row:
        return None
    denoms, left = json.loads(row["denoms_json"]), json.loads(row["left_json"])
    left_total = sum(int(d) * q for d, q in left.items())
    return {"by": row["staff_name"], "at": row["created_at"], "note": row["note"], "target": row["target"],
            "expected": row["expected"], "counted": row["counted"], "diff": row["counted"] - row["expected"],
            "left": left_total, "taken": row["counted"] - left_total, "left_denoms": left,
            "taken_denoms": {d: q - left[d] for d, q in denoms.items()}, "late_open": _late_open(conn, date)}


def _keep_float(denoms, total):
    """從大鈔開始拿走，直到錢箱剩下底金。面額互為倍數，錢夠就一定剛好剩 5,000；不夠就全部留下。"""
    left = dict(denoms)
    for d in pricing.DENOMS:
        take = min(left[str(d)], max(0, total - HANDOVER_FLOAT) // d)
        left[str(d)] -= take
        total -= take * d
    return left, total


def handover(conn, staff, denoms, note="", confirmed=False):
    require(conn, staff, "CLOSE_DAY")
    if confirmed is not True:
        raise PosError("請勾選「我已人工清點上述面額與數量」")
    denoms, counted = _parse_denoms(denoms)
    if not counted:
        raise PosError("請先點錢箱裡的錢")
    left, left_total = _keep_float(denoms, counted)
    note = (note or "").strip()[:200]
    if left_total != HANDOVER_FLOAT and not note:
        raise PosError(f"錢箱會留 {left_total} 元，不是 {HANDOVER_FLOAT} 元，請填原因")
    with tx(conn):
        date = _assert_day_editable(conn)["business_date"]
        if not is_two_shift_day(date):
            raise PosError("只有六日有兩班要交班，平日直接日結就好", 409)
        if _handover(conn, date):
            raise PosError("今天已經交班；點錯的話請先取消再重做", 409)
        view = day_view(conn, date)
        if sum(int(d) * q for d, q in view["day"]["denoms"].items()):
            raise PosError("日結點鈔已經有數字，請先歸零再交班", 409)
        expected = view["summary"]["expected"]
        conn.execute("""insert into cash_counts (business_date, kind, shift_no, version, staff_name, target, counted, denoms_json, left_json, expected, note, created_at)
            values (?, 'HANDOVER', 1, 0, ?, ?, ?, ?, ?, ?, ?, ?)""",
                     (date, staff["name"], HANDOVER_FLOAT, counted, json.dumps(denoms), json.dumps(left), expected, note, stamp(conn)))
        log(conn, staff, "開帳結班", f"交班（早班）：應有現金 {expected}、實點 {counted}、差額 {counted - expected}；收走 {counted - left_total}、留 {left_total}"
            + (f"（{note}）" if note else ""))
        enqueue_live_day(conn, date)


def cancel_handover(conn, staff):
    """點錯重做：做交班的人自己，或有更正權限的人。"""
    require(conn, staff, "CLOSE_DAY")
    with tx(conn):
        date = _assert_day_editable(conn)["business_date"]
        ho = _handover(conn, date)
        if not ho:
            raise PosError("今天還沒交班", 409)
        if ho["by"] != staff["name"] and not can(conn, staff, "CORRECT_CASH"):
            raise PosError("只能取消自己做的交班；別人做的要由有更正權限的人取消", 403, code="NO_PERMISSION")
        conn.execute("delete from cash_counts where business_date = ? and kind = 'HANDOVER' and left_json is not null", (date,))
        conn.execute("delete from cash_counts where business_date = ? and kind = 'OPEN' and shift_no = 2", (date,))   # 晚班也要重新開帳
        log(conn, staff, "開帳結班", f"取消交班：原為 {ho['by']} {ho['at']} 實點 {ho['counted']}、差額 {ho['diff']}、收走 {ho['taken']}、留 {ho['left']}")
        enqueue_live_day(conn, date)


def _handover_note(ho):
    if not ho:
        return ""
    text = f"早班收走 {ho['taken']}（{ho['by']}）、早班差額 {ho['diff']}"
    if ho["left"] != HANDOVER_FLOAT:                      # 不是正常底金：原因也帶到 Sheet
        text += f"、錢箱留 {ho['left']}（{ho['note']}）"
    opened = ho["late_open"]
    if opened and opened["counted"] != ho["left"]:
        text += f"、晚班開帳點到 {opened['counted']}（{opened['note']}）"
    late = ho["late"]
    return text + (f"、晚班差額 {late['diff']}；晚班繳回 {late['taken']}、兩班合計 {ho['taken'] + late['taken']}" if late["ready"] else "")


DAY_FIELDS = {"claw", "other", "bank", "other_note", "note", "machine_taken_by"}
TEXT_FIELDS = {"other_note", "note", "machine_taken_by"}


def update_day(conn, staff, body):
    require(conn, staff, "CLOSE_DAY")
    with tx(conn):
        st = _assert_day_editable(conn)
        date = st["business_date"]
        day = _day_dict(conn, date)
        for key in DAY_FIELDS & set(body):
            val = body[key]
            if key in TEXT_FIELDS:
                conn.execute(f"update business_days set {key} = ? where business_date = ?", (str(val)[:200], date))
            else:
                if not _is_int(val) or val < 0:
                    raise PosError("金額要是 0 以上的整數")
                conn.execute(f"update business_days set {key} = ? where business_date = ?", (val, date))
        if "coin" in body:
            for court, v in body["coin"].items():
                if court in day["coin"]:
                    for k in ("light", "ac"):
                        if k in v:
                            if not _is_int(v[k]) or v[k] < 0 or v[k] > 9999:
                                raise PosError("投幣機次數要是 0 到 9999 的整數（一次 50 元）")
                            day["coin"][court][k] = v[k]
            conn.execute("update business_days set coin_json = ? where business_date = ?", (json.dumps(day["coin"]), date))
        if "denoms" in body:
            for d, q in body["denoms"].items():
                if d in day["denoms"]:
                    if not _is_int(q) or q < 0:
                        raise PosError("張數要是 0 以上的整數")
                    day["denoms"][d] = q
            conn.execute("update business_days set denoms_json = ? where business_date = ?", (json.dumps(day["denoms"]), date))
        enqueue_live_day(conn, date)


# 照館方「每日結帳」支出欄的下拉選單
EXPENSE_CATS = ("進貨", "活動", "娃娃機補貨", "耗材", "維修", "設備", "行政/其他")
EXPENSE_METHODS = ("現金", "轉帳", "LINE Pay", "其他")


def _check_expense(category, amount, method):
    method = (method or "現金").strip()
    if category not in EXPENSE_CATS or not _is_int(amount) or amount <= 0:
        raise PosError("請選類別並填大於 0 的金額")
    if method not in EXPENSE_METHODS:
        raise PosError("請選付款方式")
    return method


def _expense_text(e):
    return f"{e['category']} {e['amount']} 元（{e['method'] or '現金'}）" + (f"「{e['note']}」" if e["note"] else "")


def _own_expense(conn, staff, expense_id):
    """改、刪支出：只能改這個營業日、還沒日結的；自己記的可以改，別人記的要有日結權限。"""
    st = _assert_day_editable(conn)
    e = conn.execute("select * from expenses where id = ?", (expense_id,)).fetchone() if _is_int(expense_id) else None
    if not e or e["business_date"] != st["business_date"]:
        raise PosError("找不到這筆支出（只能改這個營業日的）", 404)
    if e["staff_name"] != staff["name"] and not can(conn, staff, "CLOSE_DAY"):
        raise PosError("只能改自己記的支出；別人記的要由有日結權限的人改", 403, code="NO_PERMISSION")
    return st, dict(e)


def update_expense(conn, staff, expense_id, category, amount, note, method="現金"):
    require(conn, staff, "CHECKOUT")
    method = _check_expense(category, amount, method)
    with tx(conn):
        st, e = _own_expense(conn, staff, expense_id)
        new = {"category": category, "amount": amount, "note": (note or "").strip(), "method": method}
        conn.execute("update expenses set category = ?, amount = ?, note = ?, method = ? where id = ?",
                     (category, amount, new["note"], method, e["id"]))
        log(conn, staff, "開帳結班", f"修改支出（{e['staff_name']} 記的）：{_expense_text(e)} → {_expense_text(new)}")
        enqueue_live_day(conn, st["business_date"])


def delete_expense(conn, staff, expense_id):
    require(conn, staff, "CHECKOUT")
    with tx(conn):
        st, e = _own_expense(conn, staff, expense_id)
        conn.execute("delete from expenses where id = ?", (e["id"],))
        log(conn, staff, "開帳結班", f"刪除支出（{e['staff_name']} 記的）：{_expense_text(e)}")
        enqueue_live_day(conn, st["business_date"])


def add_expense(conn, staff, category, amount, note, method="現金"):
    require(conn, staff, "CHECKOUT")
    method = _check_expense(category, amount, method)
    with tx(conn):
        st = _assert_day_editable(conn)
        conn.execute("""insert into expenses (business_date, category, amount, note, staff_name, created_at, shift_no, method)
            values (?,?,?,?,?,?,?,?)""", (st["business_date"], category, amount, (note or "").strip(), staff["name"], stamp(conn), 1, method))
        enqueue_live_day(conn, st["business_date"])


def close_day(conn, staff):
    require(conn, staff, "CLOSE_DAY")
    with tx(conn):
        st = _assert_day_editable(conn)
        date = st["business_date"]
        if st["late_open_needed"]:
            raise PosError("早班已交班，晚班還沒開帳。請先完成晚班開帳再日結。", 409, code="LATE_NOT_OPENED")
        open_carts = conn.execute("""select count(*) from transactions where business_date = ? and status in ('DRAFT','LOCKED')
            and exists (select 1 from transaction_lines l where l.tx_id = transactions.id)""", (date,)).fetchone()[0]
        if open_carts:
            raise PosError("還有沒完成的結帳單，請先完成或取消", 409)
        at = stamp(conn)
        conn.execute("update business_days set closed_at = ?, closed_by = ? where business_date = ?", (at, staff["name"], date))
        s = day_view(conn, date)["summary"]
        log(conn, staff, "開帳結班", f"日結鎖定：應有現金 {s['expected']}、實點 {s['counted']}、差額 {s['diff']}")
        enqueue_day(conn, date)
    return date


def reopen_day(conn, staff, reason):
    require(conn, staff, "REOPEN_DAY")
    if not (reason or "").strip():
        raise PosError("請填更正原因")
    with tx(conn):
        row = display_day(conn)
        if not row or not row["closed_at"]:
            raise PosError("目前沒有可以更正的日結", 409)
        date = row["business_date"]
        conn.execute("update business_days set closed_at = null, closed_by = null where business_date = ?", (date,))
        log(conn, staff, "開帳結班", f"更正：解除 {date} 日結鎖定（{reason.strip()}）")
        enqueue_day(conn, date)


# ---------- 問題回報 ----------
def create_feedback(conn, staff, category, message):
    message = (message or "").strip()
    if category not in FEEDBACK_CATS:
        raise PosError("請選問題類型")
    if not message or len(message) > 200:
        raise PosError("請寫 1 到 200 字的內容")
    with tx(conn):
        cur = conn.execute("insert into feedback (category, message, staff_name, business_date, created_at) values (?,?,?,?,?)",
                           (category, message, staff["name"], business_date(conn), stamp(conn)))
        _enqueue(conn, "feedback", str(cur.lastrowid), {"id": cur.lastrowid, "category": category, "message": message,
                                                        "staff_name": staff["name"], "created_at": stamp(conn)})


def list_feedback(conn, limit=30):
    rows = [dict(r) for r in conn.execute("select * from feedback order by id desc limit ?", (limit,))]
    status = {r["key"]: r["status"] for r in conn.execute("select key, status from outbox where kind = 'feedback'")}
    for r in rows:
        r["sync"] = status.get(str(r["id"]), "PENDING")
    return {"categories": list(FEEDBACK_CATS), "items": rows}


# ---------- 設定 ----------
def settings_view(conn):
    from . import backup
    return {"day_cutoff": _cutoff(conn), "scan_volume": int(get_setting(conn, "scan_volume") or 70),
            "backup_keep_days": int(get_setting(conn, "backup_keep_days") or 30),
            "backup_dir": get_setting(conn, "backup_dir"), "backup": backup.status(conn), "clock_override": get_setting(conn, "clock_override", "")}


def save_settings(conn, staff, body):
    require(conn, staff, "MANAGE_SETTINGS")
    changes = []
    if "day_cutoff" in body:
        v = str(body["day_cutoff"])
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
            raise PosError("換日時間格式要像 00:30")
        changes.append(("day_cutoff", v))
    if "scan_volume" in body:
        v = body["scan_volume"]
        if not _is_int(v) or not 0 <= v <= 100:
            raise PosError("音量要是 0 到 100")
        changes.append(("scan_volume", v))
    if "backup_keep_days" in body:
        v = body["backup_keep_days"]
        if not _is_int(v) or not 1 <= v <= 3650:
            raise PosError("備份保留天數要是 1 到 3650")
        changes.append(("backup_keep_days", v))
    if "backup_dir" in body:
        changes.append(("backup_dir", str(body["backup_dir"] or "").strip()[:300]))
    labels = {"day_cutoff": "換日時間", "scan_volume": "掃碼音量",
              "backup_keep_days": "備份保留天數", "backup_dir": "額外備份資料夾"}
    with tx(conn):
        for key, value in changes:
            if str(get_setting(conn, key)) != str(value):
                set_setting(conn, key, value)
                log(conn, staff, "系統設定", f"{labels[key]} → {value if value != '' else '（空白）'}")
    return settings_view(conn)


# ---------- Google Sheet 待送佇列 ----------
def _enqueue(conn, kind, key, payload):
    """同一張單只保留最新內容；送出端用單號覆寫，所以重送不會重複。"""
    conn.execute("""insert into outbox (kind, key, payload, created_at) values (?,?,?,?)
        on conflict(kind, key) do update set payload = excluded.payload, status = 'PENDING', last_error = null""",
                 (kind, key, json.dumps(payload, ensure_ascii=False), stamp(conn)))


def enqueue_transaction(conn, tx_id):
    t = transaction_payload(conn, tx_id)
    for l in t["lines"]:
        if l.get("bundle_discount"):
            # Sheet「POS明細」的成交價、小計寫折後金額（組合折扣攤回品項）；整單的組合折扣欄照舊
            l["total"], l["final"] = pricing.net_line(l)
    _enqueue(conn, "transaction", tx_id, t)


REPORT_CATS = {"drink": "飲料食品", "goods": "商品服務", "agency": "商品服務"}   # 館方每日頁的兩張品項表


def day_items(conn, date):
    """當天已完成交易的飲料、商品逐項彙總（同品名同單價合併），給 Sheet 報表的每日頁列品項。
    金額扣掉穿線應付教練的部分，跟日結的飲料食品、商品服務小計一致。"""
    items = {}
    for r in conn.execute("select id from transactions where business_date = ? and status = 'DONE' order by id", (date,)):
        for l in _lines(conn, r["id"]):
            cat = REPORT_CATS.get(l["category"])
            if not cat or l["kind"] == "planuse":
                continue
            total, unit = pricing.net_line(l)          # 組合折扣攤回後的金額
            amount = total - pricing.pass_through(l)
            name = l["name"]
            if l.get("house_cut") is not None:
                # 穿線：館方表只記館方留下的錢，寫成「球拍代收」；全給教練的（換孔丁）不列
                if amount <= 0:
                    continue
                name, unit = "球拍代收", l["house_cut"]
            key = (cat, name, unit)
            it = items.setdefault(key, {"category": cat, "name": name, "unit": unit, "qty": 0, "amount": 0})
            it["qty"] += l["qty"]
            it["amount"] += amount
    return sorted(items.values(), key=lambda i: (i["category"], -i["amount"], i["name"]))


def day_partners(conn, date):
    """當天合作單位包場的時數與金額（已完成的交易），給 Sheet 月總表統計各單位來打幾小時。"""
    rows = conn.execute("""select p.partner, sum(l.qty) hours, sum(coalesce(l.total, l.unit * l.qty)) amount
        from transaction_lines l join transactions t on t.id = l.tx_id join products p on p.id = l.product_id
        where t.business_date = ? and t.status = 'DONE' and l.kind = 'sale' and p.partner is not null
        group by p.partner order by p.partner""", (date,)).fetchall()
    return [{"partner": r["partner"], "hours": r["hours"], "amount": r["amount"]} for r in rows]


def _activity_note(conn, date):
    """當天的活動費寫成「陀螺比賽 3000」，接在活動備註後面，館方每日頁才看得到是哪一場。"""
    sums = {}
    for r in conn.execute("select id from transactions where business_date = ? and status = 'DONE' order by id", (date,)):
        for l in _lines(conn, r["id"]):
            if pricing.is_activity(l):
                name = l["name"].removeprefix("活動費：")
                sums[name] = sums.get(name, 0) + pricing.net_line(l)[0]
    return "、".join(f"{name} {amount}" for name, amount in sums.items())


def enqueue_day(conn, date):
    v = day_view(conn, date)
    d = v["day"]
    _enqueue(conn, "day", date, {
        "business_date": date, "closed": bool(d["closed_at"]), "summary": v["summary"],
        "note": "；".join(x for x in (d["note"], _handover_note(v["handover"])) if x),
        # 報表範本要的原始數字：零用金、投幣機次數、面額張數、支出明細、品項彙總
        "day": {"float": d["float"], "other_note": "、".join(x for x in (d["other_note"], _activity_note(conn, date)) if x),
                "coin": d["coin"], "denoms": v["counted_denoms"]},
        "expenses": [{"category": e["category"], "amount": e["amount"], "note": e["note"] or "", "staff_name": e["staff_name"],
                      "method": e.get("method") or "現金"} for e in v["expenses"]],
        "items": day_items(conn, date), "partners": day_partners(conn, date)})


def enqueue_live_day(conn, date):
    """營業中也把當天到目前為止的日結送到 Sheet（「已日結」寫否、備註標尚未結帳），
    報表頁白天就會跟著更新；按日結時再送一次定案版蓋過去。同一天在佇列裡只留最新一份。"""
    row = _day_row(conn, date)
    if row and not row["closed_at"]:
        enqueue_day(conn, date)


def sync_status(conn):
    rows = conn.execute("select status, count(*) n from outbox group by status").fetchall()
    counts = {r["status"]: r["n"] for r in rows}
    last_err = conn.execute("select last_error from outbox where status = 'PENDING' and last_error is not null order by id desc limit 1").fetchone()
    return {"pending": counts.get("PENDING", 0), "sent": counts.get("SENT", 0), "unsupported": counts.get("UNSUPPORTED", 0),
            "last_error": last_err["last_error"] if last_err else None,
            "configured": bool(get_setting(conn, "sheet_endpoint") and get_setting(conn, "sheet_token") and get_setting(conn, "sheet_url")),
            "sheet_url": get_setting(conn, "sheet_url"), "endpoint_set": bool(get_setting(conn, "sheet_endpoint")),
            "code": json.loads(get_setting(conn, "sheet_code") or "null"), "code_local": _code_local_version()}


def _code_local_version():
    from . import sheet_sync   # sheet_sync 也 import service，放在函式裡避免循環
    try:
        return sheet_sync.local_code_version()
    except OSError:            # 展示版（瀏覽器裡跑）沒有附 Code.gs
        return None
