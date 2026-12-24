"""其他測試：Google Sheet 回寫、商品與人員管理、PIN 鎖定、發票、線上更新、資料遷移。
壞了不會算錯錢；核心（算錢、結帳）在 test_core.py。
全部執行：py -3 -m unittest discover -s tests"""
import unittest

from tests.fixtures import *  # noqa: F401,F403


class PricingOtherTest(unittest.TestCase):
    def test_invoice_fields(self):
        ok = service.check_invoice_fields({"carrier": "/abc+123", "buyer_ban": ""})
        self.assertEqual(ok["carrier"], "/ABC+123")
        self.assertTrue(service._valid_ban("04595257"))
        self.assertFalse(service._valid_ban("12345678"))
        for bad in ({"carrier": "ABC1234"}, {"buyer_ban": "12345678"}, {"donate_code": "12"}, {"donate_code": "123", "carrier": "/ABC1234"},
                    {"buyer_title": "羽球館"}):
            with self.assertRaises(PosError):
                service.check_invoice_fields(bad)


class PinLockTest(FlowBase):
    def test_wrong_pin_locks_then_unlocks(self):
        for left in (4, 3, 2, 1):
            with self.assertRaises(PosError) as e:
                service.login(self.c, 2, "0000")
            self.assertEqual(e.exception.status, 401)
            self.assertIn(f"再錯 {left} 次", str(e.exception))
        with self.assertRaises(PosError) as e:
            service.login(self.c, 2, "0000")                  # 第 5 次：鎖住
        self.assertEqual(e.exception.status, 429)
        with self.assertRaises(PosError) as e:
            service.login(self.c, 2, "1111")                  # 鎖住期間 PIN 對了也不行
        self.assertIn("15:05", str(e.exception))
        self.clock("2026-11-24T15:05")
        self.assertTrue(service.login(self.c, 2, "1111"))     # 時間到就能登入，次數歸零
        self.assertEqual(self.c.execute("select failed_pins, locked_until from staff where id = 2").fetchone()[:], (0, None))

    def test_correct_pin_resets_count_and_reset_pin_unlocks(self):
        for _ in range(3):
            with self.assertRaises(PosError):
                service.login(self.c, 3, "0000")
        service.login(self.c, 3, "2222")
        for left in (4, 3, 2, 1):                             # 對一次就重算
            with self.assertRaises(PosError) as e:
                service.login(self.c, 3, "0000")
            self.assertIn(f"再錯 {left} 次", str(e.exception))
        with self.assertRaises(PosError):
            service.login(self.c, 3, "0000")
        service.update_staff(self.c, self.boss, 3, pin="5555")   # 店長以上重設 PIN 就解鎖
        self.assertTrue(service.login(self.c, 3, "5555"))


class CourtPeriodTest(FlowBase):
    def test_court_period_hint(self):
        from datetime import datetime as dt
        self.assertEqual(service.court_period(dt(2026, 11, 24, 15, 0)), "活動價")    # 週二下午
        self.assertEqual(service.court_period(dt(2026, 11, 24, 18, 0)), "平日尖峰")
        self.assertEqual(service.court_period(dt(2026, 11, 24, 7, 59)), None)
        self.assertEqual(service.court_period(dt(2026, 11, 28, 10, 0)), "假日")        # 週六
        self.assertEqual(service.catalog(self.c)["court_now"], "活動價")             # 照 POS 時間（測試設成週二 15:00）


class FlowTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.open()

    def test_import_products_all_or_nothing(self):
        bad = service.import_products(self.c, self.boss, "條碼,名稱,分類,售價\nS-1,襪子,商品,120\nS-2,毛巾,不知道,80", apply=True)
        self.assertEqual(len(bad["errors"]), 1)
        self.assertIsNone(self.c.execute("select 1 from products where barcode = 'S-1'").fetchone())
        ok = service.import_products(self.c, self.boss, "S-1\t襪子\t商品\t120\n20000010,可樂,飲料食品,22", apply=True)
        self.assertEqual((ok["new"], ok["update"], ok["errors"]), (1, 1, []))
        self.assertEqual(self.c.execute("select price from products where barcode = '20000010'").fetchone()[0], 22)

    def test_xlsx_import(self):
        def cell(ref, value):
            if isinstance(value, (int, float)):
                return f'<c r="{ref}"><v>{value}</v></c>'
            return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'
        rows = [["條碼", "名稱", "分類", "售價"], [4710000000001, "運動襪", "商品", 120], ["X-2", "毛巾", "商品", 80.0]]
        sheet = "".join(f'<row r="{i}">' + "".join(cell(f"{'ABCD'[j]}{i}", v) for j, v in enumerate(r)) + "</row>" for i, r in enumerate(rows, 1))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="a" sheetId="1"/></sheets></workbook>')
            z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{sheet}</sheetData></worksheet>')
        text = xlsx.to_import_text(base64.b64decode(base64.b64encode(buf.getvalue())))
        self.assertEqual(text.splitlines()[1], "4710000000001,運動襪,商品,120")
        r = service.import_products(self.c, self.boss, text, apply=True)
        self.assertEqual((r["new"], r["errors"]), (2, []))

    def test_import_sample_xlsx_passes_check(self):
        from pathlib import Path
        sample = Path(__file__).resolve().parent.parent / "web" / "assets" / "import-sample.xlsx"
        text = xlsx.to_import_text(sample.read_bytes())
        r = service.import_products(self.c, self.boss, text, apply=False)
        self.assertEqual((r["new"], r["errors"]), (4, []))

    def test_every_finished_tx_queued_for_sheet(self):
        r = self.sell(self.pt, "20000010")
        service.void(self.c, self.boss, r["id"], "刷錯")
        rows = self.c.execute("select payload from outbox where kind = 'transaction'").fetchall()
        self.assertEqual(len(rows), 1)                                # 同一張單只留最新內容
        self.assertIn('"VOIDED"', rows[0]["payload"])

    def test_sheet_flush_sends_retries_and_skips_unsupported(self):
        self.sell(self.pt, "20000010")
        service.create_feedback(self.c, self.pt, "系統問題", "掃描槍有時候沒反應")
        lock, calls, real = threading.Lock(), [], sheet_sync.call_sheet
        try:
            self.assertEqual(sheet_sync.flush(self.c, lock), 0)            # 沒設定就不送、不丟資料
            with db.tx(self.c):
                for k, v in (("sheet_endpoint", "https://script.google.com/x"), ("sheet_token", "t"), ("sheet_url", "https://docs.google.com/spreadsheets/d/x")):
                    service.set_setting(self.c, k, v)
            sheet_sync.call_sheet = lambda ep, body, timeout=15: (_ for _ in ()).throw(OSError("斷網"))
            self.assertEqual(sheet_sync.flush(self.c, lock), 0)
            row = self.c.execute("select status, last_error from outbox order by id").fetchone()
            self.assertEqual((row["status"], row["last_error"]), ("PENDING", "斷網"))

            def old_script(ep, body, timeout=15):
                if body["action"] == "upsertFeedback":
                    raise RuntimeError("不支援的動作")
                calls.append(body)
                return {"ok": True}
            sheet_sync.call_sheet = old_script
            self.assertEqual(sheet_sync.flush(self.c, lock), 2)            # 交易＋當天暫時日結；舊版 Apps Script 不擋交易
            self.assertEqual([b["action"] for b in calls], ["upsertTransaction", "upsertDay"])
            self.assertEqual(calls[0]["data"]["id"], "20261124-0001")
            self.assertEqual(self.c.execute("select status from outbox where kind = 'feedback'").fetchone()[0], "UNSUPPORTED")
        finally:
            sheet_sync.call_sheet = real

    def test_late_write_from_timed_out_request_is_corrected(self):
        """2026-12-24 館方：Sheet 日結停在 180，實際 230。逾時的舊請求在 Google 端晚到，蓋掉新的 → 時間到再送一次最新內容。"""
        with db.tx(self.c):
            for k, v in (("sheet_endpoint", "https://script.google.com/x"), ("sheet_token", "t"), ("sheet_url", "https://docs.google.com/spreadsheets/d/x")):
                service.set_setting(self.c, k, v)
        lock, real_call, real_time = threading.Lock(), sheet_sync.call_sheet, sheet_sync.time.time
        sheet, late, now = {}, [], [1000.0]

        def write(body):
            if body["action"] == "upsertDay":
                sheet["drink"] = body["data"]["summary"]["drink"]

        def ok(ep, body, timeout=30):
            write(body)
            return {"ok": True}

        def slow(ep, body, timeout=30):
            if body["action"] != "upsertDay":
                return {"ok": True}
            late.append(body)                                              # Google 收到了，但還沒寫就逾時
            raise TimeoutError("逾時")
        try:
            sheet_sync.time.time = lambda: now[0]
            self.sell(self.pt, "20000010")
            sheet_sync.call_sheet = slow
            sheet_sync.flush(self.c, lock)
            self.sell(self.pt, "20000010")
            sheet_sync.call_sheet = ok
            sheet_sync.flush(self.c, lock)
            self.assertEqual(sheet["drink"], 40)
            write(late[0])
            self.assertEqual(sheet["drink"], 20)                           # 舊的晚到，蓋掉新的
            now[0] += 60
            self.assertEqual(sheet_sync.flush(self.c, lock), 0)            # 還沒到時間，不重送
            now[0] += sheet_sync.RECHECK_AFTER
            self.assertEqual(sheet_sync.flush(self.c, lock), 1)
            self.assertEqual(sheet["drink"], 40)
            now[0] += sheet_sync.RECHECK_AFTER * 2
            self.assertEqual(sheet_sync.flush(self.c, lock), 0)            # 只補送一次，不會一直送
        finally:
            sheet_sync.call_sheet, sheet_sync.time.time = real_call, real_time

    def test_promotion_percent_and_category_created(self):
        with self.assertRaises(PosError):
            service.create_promotion(self.c, self.pt, {})                  # 工讀生不能設折扣
        service.create_promotion(self.c, self.boss, {"name": "飲料 85 折", "kind": "PERCENT", "percent": "85", "scope": "CATEGORY",
                                                     "category": "drink", "date_from": "2026-11-24", "date_to": "2026-11-24"})
        with self.assertRaises(PosError):
            service.create_promotion(self.c, self.boss, {"name": "方案打折", "kind": "PERCENT", "percent": "9", "scope": "PRODUCTS",
                                                         "product_ids": [31], "date_from": "2026-11-24", "date_to": "2026-11-24"})
        service.add_product(self.c, self.pt, barcode="20000010")             # 可樂 20 → 17
        self.assertEqual(service.cart_view(self.c, self.pt)["lines"][0]["final"], 17)

    def test_delete_only_unused_products_and_staff(self):
        pid = lambda name: self.c.execute("select id from products where name = ?", (name,)).fetchone()[0]
        service.create_product(self.c, self.boss, "TYPO-1", "打錯的商品", "goods", 10)
        with self.assertRaises(PosError):
            service.delete_product(self.c, self.pt, pid("打錯的商品"))            # 工讀生沒有商品管理權限
        service.delete_product(self.c, self.boss, pid("打錯的商品"))
        self.assertIsNone(self.c.execute("select 1 from products where barcode = 'TYPO-1'").fetchone())
        cola = self.c.execute("select barcode from products where name = '可樂'").fetchone()[0]
        self.sell(self.pt, cola)
        with self.assertRaises(PosError):
            service.delete_product(self.c, self.boss, pid("可樂"))                # 賣過只能停售
        with self.assertRaises(PosError):
            service.delete_product(self.c, self.boss, pid("寶礦力"))              # 用在期間折扣裡
        flags = {p["name"]: p["used"] for p in service.catalog(self.c)["products"]}
        self.assertEqual((flags["可樂"], flags["寶礦力"], flags["雪碧"]), (True, True, False))
        # 人員：小明開過帳（有紀錄）只能停用；阿華沒任何紀錄可以刪
        with self.assertRaises(PosError):
            service.delete_staff(self.c, self.boss, 2)
        with self.assertRaises(PosError):
            service.delete_staff(self.c, self.boss, 1)                          # 不能刪自己
        with self.assertRaises(PosError):
            service.delete_staff(self.c, {"id": 3, "name": "阿華", "role": "店長"}, 1)   # 店長不能刪老闆
        used = {x["name"]: x["used"] for x in service.list_staff(self.c, include_inactive=True)}
        self.assertEqual((used["小明"], used["阿華"]), (True, False))
        service.delete_staff(self.c, self.boss, 3)
        self.assertEqual([x["name"] for x in service.list_staff(self.c, include_inactive=True)], ["老闆", "小明"])

    def test_deleted_seed_products_do_not_come_back(self):
        with db.tx(self.c):
            self.c.execute("delete from products where category = 'court'")
        db.init(self.c, "2026-11-25 08:00")
        self.assertIsNone(self.c.execute("select 1 from products where category = 'court'").fetchone())


class InvoiceTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.open()

    def test_invoice_fields_kept_on_transaction(self):
        with self.assertRaises(PosError):
            self.sell(self.pt, "20000010", invoice_info={"carrier": "ABC"})          # 載具格式錯
        service.unlock(self.c, self.pt)
        service.cancel_draft(self.c, self.pt)
        r = self.sell(self.pt, "20000010", invoice_info={"buyer_ban": "04595257", "buyer_title": "羽球館"})
        t = service.transaction_payload(self.c, r["id"])
        self.assertEqual((t["buyer_ban"], t["buyer_title"]), ("04595257", "羽球館"))
        self.assertIsNone(self.c.execute("select 1 from invoices").fetchone())       # 不再開立模擬發票

    def test_reissue_preview(self):
        r = self.sell(self.pt, "20000010", "20000010", db.court_barcode(1))
        with self.assertRaises(PosError):
            service.invoice_preview(self.c, self.pt)                         # 工讀生沒有補開發票權限
        p = service.invoice_preview(self.c, self.clerk, None, r["id"])
        self.assertEqual({c["name"]: c["amount"] for c in p["detail"]["by_category"]}, {"飲料食品": 40, "場租": 350})


class MaintenanceTest(FlowBase):
    def test_backup_local_and_extra_folder(self):
        extra = os.path.join(self.tmp, "usb")
        with db.tx(self.c):
            service.set_setting(self.c, "backup_dir", extra)
        info = backup.run(self.c)
        self.assertTrue(os.path.isfile(info["file"]))
        self.assertIn("不存在", info["error"])                                 # 隨身碟沒插：提醒但不失敗
        os.makedirs(extra)
        info = backup.run(self.c)
        self.assertIsNone(info["error"])
        self.assertTrue(os.path.isfile(info["copied_to"]))

    def test_feedback_validation(self):
        with self.assertRaises(PosError):
            service.create_feedback(self.c, self.pt, "系統問題", "x" * 201)
        service.create_feedback(self.c, self.pt, "建議", "希望可以印收據")
        self.assertEqual(service.list_feedback(self.c)["items"][0]["sync"], "PENDING")


class PartnerTest(FlowBase):
    """合作單位包場：設定頁新增單位與每小時價格，營收算場租一般，日結另送各單位時數、金額給月總表統計。"""

    def test_partner_hours_in_day_payload(self):
        service.create_partner(self.c, self.boss, "甲醫院", 400, "每週三晚上")
        service.create_partner(self.c, self.boss, " 乙大學 ", 200)
        with self.assertRaises(PosError):
            service.create_partner(self.c, self.boss, "甲醫院", 450)              # 同一單位不能建兩筆
        with self.assertRaises(PosError):
            service.create_partner(self.c, self.boss, "台大", 0)
        with self.assertRaises(PosError):
            service.create_partner(self.c, self.pt, "台大", 300)               # 工讀生沒有商品權限
        rows = {r["partner"]: dict(r) for r in self.c.execute("select * from products where partner is not null")}
        self.assertEqual(set(rows), {"甲醫院", "乙大學"})
        self.assertEqual((rows["甲醫院"]["category"], rows["甲醫院"]["name"], rows["甲醫院"]["note"]), ("court", "包場 甲醫院（每小時）", "每週三晚上"))
        self.assertTrue(rows["乙大學"]["barcode"].startswith("29000003"))
        service.update_product(self.c, self.boss, rows["乙大學"]["id"], note="合約到 2027-06")
        self.open()
        rz, pk = rows["甲醫院"]["barcode"], rows["乙大學"]["barcode"]
        normal = self.c.execute("select barcode from products where name like '場租 活動價%'").fetchone()[0]
        self.sell(self.pt, rz, rz, normal)
        self.sell(self.pt, pk)
        voided = self.sell(self.pt, pk)
        service.void(self.c, self.boss, voided["id"], "刷錯")
        service.close_day(self.c, self.pt)
        p = json.loads(self.c.execute("select payload from outbox where kind = 'day'").fetchone()[0])
        self.assertEqual(p["partners"], [{"partner": "乙大學", "hours": 1, "amount": 200}, {"partner": "甲醫院", "hours": 2, "amount": 800}])
        self.assertEqual(p["summary"]["court_general"], 800 + 200 + 350)    # 合作單位算在場租一般

    def test_old_string_names_renamed_once(self):
        with db.tx(self.c):
            self.c.execute("update products set name = '穿線 Bg65' where name = '穿線 BG65'")
            self.c.execute("update products set name = '穿線 我改過的' where name = '穿線 VS-100'")
            self.c.execute("delete from settings where key = 'string_names_v1'")
        db.init(self.c, "2026-11-24 08:00")
        names = {r[0] for r in self.c.execute("select name from products where name like '穿線 %'")}
        self.assertIn("穿線 BG65", names)
        self.assertNotIn("穿線 Bg65", names)
        self.assertIn("穿線 我改過的", names)          # 館方自己改過的名字不動

    def test_old_manual_partner_products_migrated(self):
        with db.tx(self.c):
            self.c.execute("insert into products (barcode, name, category, price, updated_at) values ('999001', '甲醫院400', 'goods', 400, 'x')")
            self.c.execute("insert into products (barcode, name, category, price, updated_at) values ('999002', '乙大學 200', 'court', 200, 'x')")
            self.c.execute("delete from settings where key = 'partner_v1'")
        db.init(self.c, "2026-11-24 08:00")
        got = {r["barcode"]: (r["partner"], r["category"], r["name"]) for r in self.c.execute("select * from products where barcode like '9990%'")}
        self.assertEqual(got, {"999001": ("甲醫院", "court", "包場 甲醫院（每小時）"), "999002": ("乙大學", "court", "包場 乙大學（每小時）")})
        self.assertIsNone(self.c.execute("select partner from products where name like '場租 活動價%'").fetchone()[0])


class DayReportPayloadTest(FlowBase):
    """日結送 Sheet 的內容要夠報表範本用：品項彙總、支出明細、零用金、投幣次數、面額。"""

    def code(self, name):
        return self.c.execute("select barcode from products where name = ?", (name,)).fetchone()[0]

    def test_day_payload_has_items_and_expenses(self):
        self.open()
        cola, tea, racket, ace = (self.code(n) for n in ("可樂", "冰鎮紅茶", "球拍代收", "勝利比賽級 ACE"))
        self.sell(self.pt, cola, cola, tea, racket)
        self.sell(self.pt, ace, method="轉帳")
        self.sell(self.pt, self.code("穿線 BG65"), self.code("換孔丁（全換）"))   # 穿線：館方 50 記成球拍代收，換孔丁不列
        service.add_expense(self.c, self.pt, "耗材", 120, "衛生紙")
        service.add_expense(self.c, self.pt, "進貨", 900, "飲料", "轉帳")
        with self.assertRaises(PosError):
            service.add_expense(self.c, self.pt, "雜支", 10, "")            # 舊類別不收
        with self.assertRaises(PosError):
            service.add_expense(self.c, self.pt, "耗材", 10, "", "信用卡")
        service.update_day(self.c, self.pt, {"coin": {"2": {"light": 3, "ac": 1}}, "denoms": {"1000": 5}})
        service.close_day(self.c, self.pt)
        p = json.loads(self.c.execute("select payload from outbox where kind = 'day'").fetchone()[0])
        s = p["summary"]
        drinks = [i for i in p["items"] if i["category"] == "飲料食品"]
        goods = [i for i in p["items"] if i["category"] == "商品服務"]
        self.assertEqual(sum(i["amount"] for i in drinks), s["drink"])
        self.assertEqual(sum(i["amount"] for i in goods), s["goods"] + s["agency"])
        self.assertEqual(next(i["qty"] for i in drinks if i["name"] == "可樂"), 2)
        racket = [i for i in goods if i["name"] == "球拍代收"]
        self.assertEqual([(i["unit"], i["qty"], i["amount"]) for i in racket], [(50, 2, 100)])
        self.assertFalse([i for i in goods if "穿線" in i["name"] or "孔丁" in i["name"]])
        self.assertEqual([(e["category"], e["method"]) for e in p["expenses"]], [("耗材", "現金"), ("進貨", "轉帳")])
        self.assertEqual((s["expenses"], s["cash_expenses"]), (1020, 120))
        self.assertEqual((p["day"]["float"], p["day"]["coin"]["2"], p["day"]["denoms"]["1000"]), (5000, {"light": 3, "ac": 1}, 5))
        # 建立月報表：月份要對、要先設定 Sheet；會把當月日結重送，再請 Apps Script 建表
        with self.assertRaises(PosError):
            sheet_sync.build_report(self.c, "2026-11")                        # 還沒設定 Sheet
        with db.tx(self.c):
            for k, v in (("sheet_endpoint", "https://script.google.com/x"), ("sheet_token", "t"),
                         ("sheet_url", "https://docs.google.com/spreadsheets/d/x")):
                service.set_setting(self.c, k, v)
            self.c.execute("update outbox set status = 'SENT'")
        with self.assertRaises(PosError):
            sheet_sync.build_report(self.c, "2026-13")
        calls, real = [], sheet_sync.call_sheet
        sheet_sync.call_sheet = lambda ep, body, timeout=15: calls.append(body) or {"ok": True}
        try:
            r = sheet_sync.build_report(self.c, "2026-11")
        finally:
            sheet_sync.call_sheet = real
        self.assertEqual((r["days"], calls[0]["action"], calls[0]["data"]), (1, "buildReport", {"month": "2026-11"}))
        self.assertEqual(self.c.execute("select status from outbox where kind = 'day'").fetchone()[0], "PENDING")
        if os.environ.get("GAS_PAYLOAD"):   # 給 Apps Script 模擬測試用
            with open(os.environ["GAS_PAYLOAD"], "w", encoding="utf-8") as f:
                json.dump(p, f, ensure_ascii=False)


class UpdaterTest(FlowBase):
    """線上更新：網路與重新啟動都換成假的，程式資料夾指到暫存區。"""

    def setUp(self):
        super().setUp()
        import hashlib
        self.sha = lambda b: hashlib.sha256(b).hexdigest()
        self.app = os.path.join(self.tmp, "app")
        for rel, text in {"VERSION.txt": "1.0.20261201.0900", "server/app.py": "old", "server/old_only.py": "old",
                          "web/a.html": "old", "start-pos.cmd": "old", "python/python.exe": "py", "data/keep.txt": "data"}.items():
            p = os.path.join(self.app, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="ascii") as f:
                f.write(text)
        self.saved = (db.ROOT, db.DATA_DIR, updater.http_json, updater.http_download, updater.schedule_restart)
        db.ROOT = updater.Path(self.app)
        db.DATA_DIR = updater.Path(self.app) / "data"
        self.restarts = []
        updater.schedule_restart = lambda: self.restarts.append(1)
        with db.tx(self.c):
            service.set_setting(self.c, "update_token", "t")

    def tearDown(self):
        db.ROOT, db.DATA_DIR, updater.http_json, updater.http_download, updater.schedule_restart = self.saved
        super().tearDown()

    def read(self, rel):
        with open(os.path.join(self.app, rel), encoding="ascii") as f:
            return f.read()

    def release(self, files, version="1.0.20261208.1000", sha=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, text in files.items():
                z.writestr(name, text)
        data = buf.getvalue()
        rel = {"tag_name": f"v{version}", "body": f"修正停車\n\nsha256: {sha or self.sha(data)}", "published_at": "x",
               "assets": [{"name": f"pos-update-{version}.zip", "url": "https://api/asset/1"}]}
        updater.http_json = lambda url, token: rel
        updater.http_download = lambda url, token: data

    def good(self, version="1.0.20261208.1000"):
        self.release({"VERSION.txt": version, "server/app.py": "new", "web/a.html": "new", "start-pos.cmd": "new"}, version)

    def test_version_compare(self):
        self.assertTrue(updater.is_newer("1.0.20261208.1000", "1.0.20261208"))
        self.assertTrue(updater.is_newer("1.0.20261208.1000", "1.0.20261208.0900"))
        self.assertFalse(updater.is_newer("1.0.20261208.0900", "1.0.20261208.0900"))
        self.assertTrue(updater.is_newer("1.0.20261208.0900", "dev"))
        self.assertFalse(updater.is_newer("", "1.0"))

    def test_check_and_header_only_for_admin(self):
        self.good()
        s = updater.check(self.c)
        self.assertEqual((s["latest"], s["available"], s["error"], s["notes"]), ("1.0.20261208.1000", True, None, "修正停車"))
        self.assertEqual(updater.brief(self.c, self.boss)["latest"], "1.0.20261208.1000")
        self.assertIsNone(updater.brief(self.c, self.clerk))
        mgr = {"id": 3, "name": "阿華", "role": "店長"}                       # 店長也能看到新版並管理更新
        self.assertEqual(updater.brief(self.c, mgr)["latest"], "1.0.20261208.1000")
        self.assertTrue(updater.view(self.c, mgr)["available"])
        for who in (self.clerk, self.pt):
            with self.assertRaises(PosError):
                updater.apply(self.c, who)
        with db.tx(self.c):
            service.set_setting(self.c, "update_token", "")
        self.assertEqual(updater.check(self.c)["error"], "還沒設定 GitHub 金鑰")

    def test_apply_then_rollback(self):
        self.good()
        r = updater.apply(self.c, self.boss)
        self.assertEqual((r["from"], r["to"]), ("1.0.20261201.0900", "1.0.20261208.1000"))
        self.assertEqual((self.read("server/app.py"), self.read("web/a.html"), self.read("start-pos.cmd")), ("new", "new", "new"))
        self.assertFalse(os.path.exists(os.path.join(self.app, "server/old_only.py")))      # 新版沒有的舊檔會清掉
        self.assertEqual((self.read("python/python.exe"), self.read("data/keep.txt")), ("py", "data"))   # python、data 不碰
        self.assertEqual(updater.current_version(), "1.0.20261208.1000")
        self.assertEqual(len(self.restarts), 1)
        self.assertTrue(any(f.startswith("pos-") for f in os.listdir(backup.backup_dir(self.c))))      # 更新前有備份資料庫
        self.assertEqual(updater.status(self.c)["rollback"], "1.0.20261201.0900")
        with self.assertRaises(PosError):
            updater.apply(self.c, self.boss)                                                 # 已是最新
        updater.rollback(self.c, self.boss)
        self.assertEqual((self.read("server/app.py"), self.read("server/old_only.py"), updater.current_version()),
                         ("old", "old", "1.0.20261201.0900"))
        self.assertEqual(updater.status(self.c)["last_update"]["kind"], "還原")
        self.assertIsNone(updater.status(self.c)["rollback"])

    def test_bad_packages_change_nothing(self):
        cases = [
            ({"VERSION.txt": "1.0.20261208.1000", "server/app.py": "new"}, "0" * 64),           # SHA 不符
            ({"VERSION.txt": "1.0.20261208.1000", "server/app.py": "new", "../evil.txt": "x"}, None),
            ({"VERSION.txt": "1.0.20261208.1000", "server/app.py": "new", "data/pos.sqlite": "x"}, None),
            ({"VERSION.txt": "1.0.20261208.1000", "web/a.html": "new"}, None),                  # 缺 server/app.py
            ({"VERSION.txt": "9.9", "server/app.py": "new"}, None),                             # 版本和標籤不符
        ]
        for files, sha in cases:
            self.release(files, sha=sha)
            with self.assertRaises(PosError):
                updater.apply(self.c, self.boss)
            self.assertEqual((self.read("server/app.py"), updater.current_version()), ("old", "1.0.20261201.0900"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil.txt")))
        self.assertEqual(self.restarts, [])

    def test_token_from_file_when_setting_empty(self):
        with db.tx(self.c):
            service.set_setting(self.c, "update_token", "")
        os.makedirs(db.DATA_DIR, exist_ok=True)
        with open(db.DATA_DIR / updater.TOKEN_FILE, "w", encoding="utf-8-sig") as f:
            f.write("  from-file\n")
        self.assertEqual(updater._config(self.c)[1], "from-file")
        self.assertTrue(updater.status(self.c)["token_from_file"])
        with db.tx(self.c):
            service.set_setting(self.c, "update_token", "typed")
        self.assertEqual(updater._config(self.c)[1], "typed")                 # 設定頁輸入的優先
        with db.tx(self.c):
            service.set_setting(self.c, "update_token", "")
        with open(db.ROOT / ".env", "w", encoding="utf-8") as f:
            f.write("# 註解\nOTHER=1\nPOS_UPDATE_TOKEN = \"from-env\"\n")
        self.assertEqual(updater._config(self.c)[1], "from-env")              # .env 優先於 update_token.txt

    def test_token_cleanup(self):
        tok = "github_pat_11ABC_def123"
        self.assertEqual(updater._clean_token(f"POS更新token：\n{tok}\n"), tok)       # 多貼了標題
        self.assertEqual(updater._clean_token(f"  {tok}  "), tok)
        self.assertEqual(updater._clean_token("ghp_abcDEF123"), "ghp_abcDEF123")
        self.assertEqual(updater._clean_token("金鑰還沒貼"), "")                         # 認不出又含中文：當作沒有
        updater.http_json = lambda url, token: token.encode("latin-1")                  # 模擬非 ASCII 標頭
        with self.assertRaises(PosError) as ctx:
            updater.fetch_latest("a/b", "壞金鑰")
        self.assertNotIn("壞金鑰", str(ctx.exception))                                   # 錯誤訊息不能帶出金鑰

    def test_dev_folder_refuses_apply(self):
        os.makedirs(os.path.join(self.app, ".git"))
        self.good()
        with self.assertRaises(PosError):
            updater.apply(self.c, self.boss)
        self.assertEqual(self.read("server/app.py"), "old")


class SheetCodeUpdateTest(FlowBase):
    """Sheet 上的 Code.gs 比較舊時提示三步手動更新；手動更新上來後照原月份重建月報表。"""
    EP = "https://script.google.com/macros/s/FAKE-DEPLOY-ID/exec"

    def setUp(self):
        super().setUp()
        with db.tx(self.c):
            service.set_setting(self.c, "sheet_endpoint", self.EP)
            service.set_setting(self.c, "sheet_token", "t")
            service.set_setting(self.c, "sheet_url", "https://docs.google.com/spreadsheets/d/x")
        self.real = sheet_sync.call_sheet
        self.calls = []
        self.addCleanup(setattr, sheet_sync, "call_sheet", self.real)

    def fake(self, remote, unsupported_info=False):
        def call(ep, body, timeout=30):
            self.calls.append(body)
            if body["action"] == "info":
                if unsupported_info:
                    raise RuntimeError("不支援的動作")
                return {"ok": True, "version": remote, "scriptId": "SID", "reportMonth": "2026-11"}
            return {"ok": True}
        sheet_sync.call_sheet = call

    def check(self):
        return sheet_sync.check_code(self.c, threading.Lock())

    def test_outdated_sheet_shows_manual_steps(self):
        self.fake(remote=1)
        r = self.check()
        self.assertEqual((r["state"], r["remote"], r["script_id"]), ("manual", 1, "SID"))   # 設定頁直接連到專案
        self.assertEqual([b["action"] for b in self.calls], ["info"])                     # 不會自己推程式
        self.assertEqual(service.sync_status(self.c)["code"]["state"], "manual")

    def test_report_rebuilt_once_after_manual_update(self):
        local = sheet_sync.local_code_version()
        self.fake(remote=local - 1); self.check()
        self.fake(remote=local)
        r = self.check()
        self.assertEqual(r["state"], "ok")
        self.assertIn("重建 2026-11 月報表", r["message"])
        self.assertEqual(next(b for b in self.calls if b["action"] == "buildReport")["data"], {"month": "2026-11"})   # 照原本的月份
        self.calls.clear()
        self.check()                                                                        # 已經是新版：只看版本
        self.assertEqual([b["action"] for b in self.calls], ["info"])

    def test_up_to_date_does_nothing(self):
        self.fake(remote=sheet_sync.local_code_version())
        self.assertEqual(self.check()["state"], "ok")
        self.assertEqual([b["action"] for b in self.calls], ["info"])

    def test_very_old_sheet_without_info(self):
        self.fake(remote=0, unsupported_info=True)
        r = self.check()
        self.assertEqual((r["state"], r["remote"]), ("manual", 0))

    def test_network_failure_is_reported_not_raised(self):
        sheet_sync.call_sheet = lambda ep, body, timeout=30: (_ for _ in ()).throw(OSError("斷網"))
        self.assertEqual(self.check()["state"], "failed")

    def test_no_sheet_configured(self):
        with db.tx(self.c):
            service.set_setting(self.c, "sheet_endpoint", "")
        self.assertIsNone(sheet_sync.check_code(self.c, threading.Lock()))


class ProductRenameAndPopularTest(FlowBase):
    def prod(self, name):
        return next(p for p in service.catalog(self.c)["products"] if p["name"] == name)

    def test_rename_product(self):
        self.open()
        cola = self.prod("可樂")
        sold = self.sell(self.pt, cola["barcode"])
        with self.assertRaises(PosError):
            service.update_product(self.c, self.pt, cola["id"], name="可口可樂")       # 工讀生沒有商品主檔權限
        service.update_product(self.c, self.boss, cola["id"], price=25, name=" 可口可樂 ")
        p = self.prod("可口可樂")
        self.assertEqual((p["id"], p["barcode"], p["price"]), (cola["id"], cola["barcode"], 25))
        logs = [r[0] for r in self.c.execute("select text from op_log order by id desc limit 2")]
        self.assertEqual(logs, ["「可口可樂」售價 20 → 25", "商品改名「可樂」→「可口可樂」"])
        self.assertEqual(service.transaction_payload(self.c, sold["id"])["lines"][0]["name"], "可樂")   # 舊單保留當時的名稱
        n = self.c.execute("select count(*) from op_log").fetchone()[0]
        service.update_product(self.c, self.boss, cola["id"], price=25, name="可口可樂")     # 沒改就不記錄
        self.assertEqual(self.c.execute("select count(*) from op_log").fetchone()[0], n)
        for bad in ("", "   ", "長" * 61, "雪碧"):                                       # 空白、太長、跟販售中的重複
            with self.assertRaises(PosError):
                service.update_product(self.c, self.boss, cola["id"], name=bad)
        court = next(p for p in service.catalog(self.c)["products"] if p["category"] == "court")
        with self.assertRaises(PosError):
            service.update_product(self.c, self.boss, court["id"], name="隨便")

    def test_sold_counts_recent_orders(self):
        self.open()
        cola, tea = self.prod("可樂"), self.prod("冰鎮紅茶")
        self.sell(self.pt, *[cola["barcode"]] * 5)                                       # 一張單買 5 罐只算一次
        self.sell(self.pt, tea["barcode"])
        gone = self.sell(self.pt, tea["barcode"])
        self.sell(self.pt, tea["barcode"])
        service.void(self.c, self.boss, gone["id"], "刷錯")                              # 作廢的不算
        self.assertEqual((self.prod("可樂")["sold"], self.prod("冰鎮紅茶")["sold"], self.prod("雪碧")["sold"]), (1, 2, 0))
        self.clock("2027-01-10T15:00")                                                   # 超過 30 天就不算常用
        self.assertEqual(self.prod("冰鎮紅茶")["sold"], 0)


class AppsScriptRunTest(FlowBase):
    """真的執行 Code.gs（node + 假的試算表）：POS 送出去的交易、日結、問題回報都要寫得進去，月報表要建得起來。
    只做語法檢查抓不到「少了變數定義」這種執行時才壞的錯（1.0.20261212.1411 就是少了 TX_HEADERS）。"""

    def run_gas(self, calls, old_sheets=None):
        import shutil
        import subprocess
        node = shutil.which("node")
        self.assertTrue(node, "這個測試需要 node（https://nodejs.org）")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        args = [node, os.path.join(root, "tests", "gas_harness.js"), os.path.join(root, "google-apps-script", "Code.gs")]
        if old_sheets:
            import tempfile
            fd, path = tempfile.mkstemp(suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(old_sheets, f, ensure_ascii=False)
            self.addCleanup(os.remove, path)
            args.append(path)
        r = subprocess.run(args,
                           input=json.dumps(calls, ensure_ascii=False), capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_pos_payloads_write_into_sheet(self):
        self.open()
        code = lambda n: self.c.execute("select barcode from products where name = ?", (n,)).fetchone()[0]
        sold = self.sell(self.pt, code("可樂"), code("可樂"))
        voided = self.sell(self.pt, code("冰鎮紅茶"))
        service.void(self.c, self.boss, voided["id"], "刷錯")
        service.add_expense(self.c, self.pt, "耗材", 120, "衛生紙")
        service.create_feedback(self.c, self.pt, "系統問題", "掃描槍有時候沒反應")
        service.close_day(self.c, self.pt)
        actions = {"transaction": "upsertTransaction", "day": "upsertDay", "feedback": "upsertFeedback"}
        rows = self.c.execute("select kind, payload from outbox order by id").fetchall()
        calls = [{"action": "ping"}, {"action": "info"}]
        calls += [{"action": actions[r["kind"]], "data": json.loads(r["payload"])} for r in rows]
        calls += [calls[2]]                                                   # 重送同一張單：覆寫不重複
        calls += [{"action": "buildReport", "data": {"month": "2026-11"}}, {"action": "info"}]
        out = self.run_gas(calls)
        for c, r in zip(calls, out["results"]):
            self.assertTrue(r.get("ok"), f"{c['action']} 失敗：{r.get('error')}")
        self.assertEqual(out["results"][1]["version"], sheet_sync.local_code_version())
        tx = out["sheets"]["POS交易"]
        self.assertEqual(tx[0][0], "單號")
        self.assertEqual(sorted(r[0] for r in tx[1:]), sorted([sold["id"], voided["id"]]))
        self.assertEqual(next(r[2] for r in tx[1:] if r[0] == voided["id"]), "已作廢")
        self.assertEqual([r[2] for r in out["sheets"]["POS明細"][1:] if r[0] == sold["id"]], ["可樂"])
        self.assertEqual([r[0] for r in out["sheets"]["POS日結"][1:]], ["2026-11-24"])
        self.assertEqual(out["sheets"]["POS支出"][1][2], 120)
        self.assertEqual(out["sheets"]["POS問題回報"][1][3], "掃描槍有時候沒反應")
        self.assertIn("月總表", out["sheets"])
        self.assertIn("reportMonth", out["results"][-1])                     # 月份是公式，假試算表不會算，只確認有回

    def test_expense_edit_and_delete(self):
        # 支出打錯可以改或刪：自己記的可以改，別人記的要有日結權限；日結後要先解鎖；每次都記操作紀錄、Sheet 跟著更新
        self.open()
        service.add_expense(self.c, self.pt, "耗材", 120, "衛生紙")
        service.add_expense(self.c, self.boss, "進貨", 500, "飲料", "轉帳")
        mine, boss = [r[0] for r in self.c.execute("select id from expenses order by id")]
        service.update_expense(self.c, self.pt, mine, "耗材", 102, "衛生紙兩串", "現金")
        with db.tx(self.c):                                                           # 工讀生預設有日結權限，先拿掉
            self.c.execute("insert into role_permissions (role, permission, allowed) values ('工讀生', 'CLOSE_DAY', 0)"
                           " on conflict(role, permission) do update set allowed = 0")
        with self.assertRaises(PosError):
            service.delete_expense(self.c, self.pt, boss)                              # 別人記的、沒有日結權限
        with self.assertRaises(PosError):
            service.update_expense(self.c, self.pt, mine, "耗材", 0, "", "現金")       # 金額要大於 0
        service.delete_expense(self.c, self.boss, boss)
        rows = [tuple(r) for r in self.c.execute("select category, amount, note, method from expenses")]
        self.assertEqual(rows, [("耗材", 102, "衛生紙兩串", "現金")])
        logs = [r[0] for r in self.c.execute("select text from op_log where text like '%支出%' order by id")]
        self.assertEqual(len(logs), 2)
        self.assertIn("120 元", logs[0]); self.assertIn("102 元", logs[0]); self.assertIn("刪除支出", logs[1])
        p = json.loads(self.c.execute("select payload from outbox where kind = 'day'").fetchone()[0])
        self.assertEqual([(e["amount"], e["note"]) for e in p["expenses"]], [(102, "衛生紙兩串")])
        self.assertEqual(p["summary"]["expenses"], 102)
        service.close_day(self.c, self.boss)
        with self.assertRaises(PosError):
            service.delete_expense(self.c, self.boss, mine)                            # 日結後要先解鎖

    def test_parking_month_report(self):
        # 停車費月報表：第一次用到那個月就建「停車費 2026-11」，每天一列、公式從 POS停車 算；已經有的分頁不覆寫（館方補記、備註保留）
        self.open()
        service.add_product(self.c, self.pt, barcode="20000010")                # 可樂 20＋停車 2 小時 60
        service.set_parking(self.c, self.pt, 2)
        service.lock(self.c, self.pt)
        service.complete(self.c, self.pt, "現金", 80, True)
        calls = [{"action": {"transaction": "upsertTransaction", "day": "upsertDay"}[r["kind"]], "data": json.loads(r["payload"])}
                 for r in self.c.execute("select kind, payload from outbox order by id").fetchall()]
        out = self.run_gas(calls)
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        sh = out["sheets"]["停車費 2026-11"]
        self.assertEqual(sh[2][:8], ["日期", "數量（POS）", "小計（POS）", "補記數量", "補記金額", "數量", "小計", "備註"])
        self.assertEqual((sh[3][0], sh[32][0], len(sh)), ("2026-11-01", "2026-11-30", 33))    # 11 月 30 天：第 4～33 列
        self.assertIn("'POS停車'", sh[3][1]); self.assertIn("完成", sh[3][1])
        self.assertEqual((sh[0][3], sh[0][5]), ("=SUM(F4:F33)", "=SUM(G4:G33)"))
        self.assertEqual(out["sheets"]["POS停車"][1][4], 60)
        kept = [["停車費 2026-11"], [""], ["日期", "數量", "館方自己加的欄"], ["2026-11-01", 3, "活動免收"]]
        out = self.run_gas(calls, old_sheets=[{"name": "停車費 2026-11", "rows": kept}])
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        self.assertEqual(out["sheets"]["停車費 2026-11"], kept)

    def test_parking_report_counts_cars(self):
        # 一張單 3 台：POS停車 記台數 3；第 11 版以前建的月報表只換掉系統的數量公式，補記、備註、館方改過的格子不動
        self.open()
        for h in (2, 3, 5):
            service.add_car(self.c, self.pt, h)
        service.lock(self.c, self.pt)
        service.complete(self.c, self.pt, "現金", 240, True)
        calls = [{"action": "upsertTransaction", "data": json.loads(r["payload"])}
                 for r in self.c.execute("select payload from outbox where kind = 'transaction'").fetchall()]
        out = self.run_gas(calls)
        self.assertEqual((out["sheets"]["POS停車"][1][4], out["sheets"]["POS停車"][1][8]), (240, 3))
        fresh = out["sheets"]["停車費 2026-11"]
        self.assertIn("$I$2", fresh[3][1])
        was = "=SUMPRODUCT((ARRAYFORMULA('POS停車'!$B$2:$B)=$A4)*('POS停車'!$F$2:$F=\"完成\"))"
        old = [["停車費 2026-11"] + [""] * 7, ["POS 自動帶入（一張單算一台、金額照實收）"] + [""] * 7, fresh[2][:8],
               ["2026-11-01", was, "=C", 2, 60, "=F", "=G", "活動免收"], ["2026-11-02", 7, "=C", "", "", "=F", "=G", "館方手改"]]
        out = self.run_gas(calls, old_sheets=[{"name": "停車費 2026-11", "rows": old}])
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        sh = out["sheets"]["停車費 2026-11"]
        self.assertEqual(sh[3][1], fresh[3][1])
        self.assertEqual((sh[3][2:], sh[4]), (old[3][2:], old[4]))
        self.assertIn("有幾台就算幾台", sh[1][0])

    def test_court_rename_to_event_price(self):
        # 館方要求「平日離峰」改叫「活動價」：舊資料庫升級時改名、價錢條碼不變；已經有新名稱就不重複改
        old = self.c.execute("select id, barcode, price from products where name = '場租 活動價（每小時）'").fetchone()
        self.c.execute("update products set name = '場租 平日離峰（每小時）' where id = ?", (old["id"],))
        self.c.execute("delete from settings where key = 'court_rename_v1'")
        db.init(self.c, "2026-12-20 10:00")
        p = self.c.execute("select name, barcode, price from products where id = ?", (old["id"],)).fetchone()
        self.assertEqual(tuple(p), ("場租 活動價（每小時）", old["barcode"], old["price"]))
        self.assertIsNone(self.c.execute("select 1 from products where name like '%平日離峰%'").fetchone())

    def test_parking_only_checkout(self):
        # 只收停車費（沒有買東西）也可以結帳；空的購物車還是不能確認
        self.open()
        with self.assertRaises(service.PosError):
            service.lock(self.c, self.pt)
        service.set_parking(self.c, self.pt, 2)
        service.lock(self.c, self.pt)
        r = service.complete(self.c, self.pt, "現金", 100, True)
        self.assertEqual(r["change"], 40)
        t = self.c.execute("select status, total, parking_amount from transactions where id = ?", (r["id"],)).fetchone()
        self.assertEqual(tuple(t), ("DONE", 60, 60))

    def test_live_day_before_close(self):
        # 營業中每結一筆就把當天累計送一份「暫時日結」，報表白天就會更新；日結時同一天覆寫成定案版，Sheet 只有一列
        self.open()
        code = self.c.execute("select barcode from products where name = '可樂'").fetchone()[0]
        self.sell(self.pt, code)
        day = lambda: [json.loads(r[0]) for r in self.c.execute("select payload from outbox where kind = 'day'")]
        self.assertEqual([(p["closed"], p["summary"]["drink"]) for p in day()], [(False, 20)])
        live = {"action": "upsertDay", "data": day()[0]}
        service.add_expense(self.c, self.pt, "耗材", 50, "膠帶")
        self.assertEqual(day()[0]["summary"]["expenses"], 50)
        self.sell(self.pt, code)
        service.close_day(self.c, self.pt)
        self.assertEqual([(p["closed"], p["summary"]["drink"]) for p in day()], [(True, 40)])
        out = self.run_gas([live, {"action": "upsertDay", "data": day()[0]}])
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        rows = out["sheets"]["POS日結"]
        self.assertEqual(len(rows), 2)                                        # 表頭＋同一天一列
        self.assertEqual(rows[1][rows[0].index("已結帳")], "是")
        # 日結後不會再被白天的暫時版蓋回去
        before = day()[0]
        service.enqueue_live_day(self.c, before["business_date"])
        self.assertEqual(day()[0], before)

    def stringing_calls(self):
        """穿線兩把（BG65 320＋N65 380）、一張普通單、一張作廢的穿線單。"""
        self.open()
        code = lambda n: self.c.execute("select barcode from products where name = ?", (n,)).fetchone()[0]
        two = self.sell(self.pt, code("穿線 BG65"), code("穿線 N65"))
        plain = self.sell(self.pt, code("可樂"))
        gone = self.sell(self.pt, code("穿線 BG80"))
        service.void(self.c, self.boss, gone["id"], "刷錯")
        service.close_day(self.c, self.pt)
        actions = {"transaction": "upsertTransaction", "day": "upsertDay"}
        calls = [{"action": actions[r["kind"]], "data": json.loads(r["payload"])}
                 for r in self.c.execute("select kind, payload from outbox order by id").fetchall()]
        return calls, two["id"], plain["id"]

    def test_stringing_columns(self):
        calls, two, plain = self.stringing_calls()
        out = self.run_gas(calls + [{"action": "buildReport", "data": {"month": "2026-11"}}])
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        names = ["穿線收款", "應付教練", "館方服務費"]
        tx = out["sheets"]["POS交易"]
        pick = lambda rows, key: [next(r for r in rows if r[0] == key)[rows[0].index(n)] for n in names]
        self.assertEqual(pick(tx, two), [700, 600, 100])                      # 館方每把 50，其餘給教練
        self.assertEqual(pick(tx, plain), ["", "", ""])                       # 沒有穿線的單留空白
        day = out["sheets"]["POS日結"]
        self.assertEqual(pick(day, "2026-11-24"), [700, 600, 100])            # 作廢的不算
        self.assertEqual(len(day[0]), len(day[1]))                            # 表頭和資料對齊
        self.assertEqual(day[1][day[0].index("商品")], 100)                   # 館方服務費已在商品裡，沒有重複加
        total = out["sheets"]["月總表"]
        self.assertEqual([r[0] for r in total[46:49]], ["本月" + n for n in names])
        for r, n in zip(total[46:49], names):                                 # 公式要指到對的那一欄
            i, col = day[0].index(n) + 1, ""
            while i:
                i, m = divmod(i - 1, 26)
                col = chr(65 + m) + col
            self.assertIn(f"'POS日結'!{col}:{col}", r[1])

    def test_old_sheet_gets_new_columns(self):
        """第 5 版留下的分頁：欄數剛好用滿，要能自己補欄、改表頭，舊資料不動。"""
        calls, two, _ = self.stringing_calls()
        fresh = self.run_gas(calls)["sheets"]
        old_day = ["穿線師傅代收" if h == "應付教練" else h for h in fresh["POS日結"][0][:-2]]
        old_tx = fresh["POS交易"][0][:-3]
        old = [{"name": "POS日結", "rows": [old_day, ["2026-11-01"] + [7] * (len(old_day) - 1)]},
               {"name": "POS交易", "rows": [old_tx, ["20261101-0001"] + ["舊"] * (len(old_tx) - 1)]}]
        out = self.run_gas(calls, old)
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        for name in ("POS日結", "POS交易"):
            self.assertEqual(out["sheets"][name][0], fresh[name][0])
            self.assertEqual(out["sheets"][name][1], next(o for o in old if o["name"] == name)["rows"][1])
            self.assertEqual(len(out["sheets"][name]), len(fresh[name]) + 1)
