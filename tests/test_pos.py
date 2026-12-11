"""自動測試：價格規則與櫃台流程。執行：py -3 -m unittest discover -s tests -t ."""
import base64
import io
import json
import os
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime

from server import backup, db, pricing, service, sheet_sync, updater, xlsx
from server.service import PosError


def line(cat, unit, qty=1, product_id=None, kind="sale", **extra):
    return dict({"category": cat, "unit": unit, "qty": qty, "product_id": product_id, "kind": kind, "value": 0}, **extra)


PROMO = {"name": "午後特價", "product_id": 5, "price": 25, "date_from": "2026-11-20", "date_to": "2026-11-30",
         "dows": [1, 2, 3, 4, 5], "time_start": "14:00", "time_end": "17:00", "ended_at": None}
WHEN = datetime(2026, 11, 24, 15, 0)
FIVE_THOUSAND = {"1000": 5}


class PricingTest(unittest.TestCase):
    def test_promo_in_time_window(self):
        r = pricing.price_line(line("drink", 30, 2, product_id=5), WHEN, [PROMO])
        self.assertEqual((r["final"], r["total"], r["label"]), (25, 50, "午後特價"))
        r = pricing.price_line(line("drink", 30, 1, product_id=5), datetime(2026, 11, 24, 17, 0), [PROMO])
        self.assertEqual(r["final"], 30)

    def test_promo_end_date_inclusive(self):
        p = dict(PROMO, dows=None, time_start=None, time_end=None)
        self.assertTrue(pricing.promo_active(p, datetime(2026, 11, 30, 23, 59)))
        self.assertFalse(pricing.promo_active(p, datetime(2026, 12, 1, 0, 0)))

    def test_override_beats_promo(self):
        r = pricing.price_line(line("drink", 30, 2, product_id=5, override_price=10, override_reason="熟客"), WHEN, [PROMO])
        self.assertEqual((r["final"], r["total"], r["label"]), (10, 20, "改價：熟客"))

    def test_plan_and_agency_never_get_promo(self):
        r = pricing.price_line(line("plan", 3150, product_id=5), WHEN, [PROMO])
        self.assertEqual(r["final"], 3150)
        cat_promo = dict(PROMO, kind="PERCENT", percent=50, scope="CATEGORY", category="drink", product_id=None)
        self.assertEqual(pricing.price_line(line("agency", 50), WHEN, [cat_promo])["final"], 50)

    def test_percent_rounds_half_up(self):
        p = dict(PROMO, kind="PERCENT", percent=85, price=None, product_ids=[5], product_id=None)
        self.assertEqual(pricing.price_line(line("drink", 25, product_id=5), WHEN, [p])["final"], 21)     # 21.25 → 21
        self.assertEqual(pricing.price_line(line("drink", 30, product_id=5), WHEN, [p])["final"], 26)     # 25.5 → 26

    def test_category_and_multi_product_take_cheapest(self):
        cat = dict(PROMO, name="飲料 9 折", kind="PERCENT", percent=90, scope="CATEGORY", category="drink", product_id=None, dows=None, time_start=None)
        multi = dict(PROMO, name="指定兩樣 20 元", kind="PRICE", price=20, scope="PRODUCTS", product_ids=[5, 6], product_id=None, dows=None, time_start=None)
        r = pricing.price_line(line("drink", 30, product_id=6), WHEN, [cat, multi])
        self.assertEqual((r["final"], r["label"]), (20, "指定兩樣 20 元"))
        r = pricing.price_line(line("drink", 30, product_id=7), WHEN, [cat, multi])
        self.assertEqual((r["final"], r["label"]), (27, "飲料 9 折"))
        r = pricing.price_line(line("goods", 100, product_id=8), WHEN, [cat, multi])
        self.assertEqual(r["final"], 100)

    def test_parse_percent_taiwan_style(self):
        self.assertEqual([service.parse_percent(x) for x in ("8", "85", "9.5", "8折")], [80, 85, 95, 80])
        with self.assertRaises(PosError):
            service.parse_percent("0")

    def test_parking_is_agency_added_to_total(self):
        lines = [dict(line("drink", 20), total=20), dict(line("plan", 3150), total=3150)]
        t = pricing.totals(lines, 0, 1)
        self.assertEqual((t["parking"], t["total"], t["over_limit"]), (30, 3200, False))   # 停車是代收，加進總額、不受折抵上限
        self.assertEqual(pricing.totals(lines, 0, 5)["parking"], 90)                       # 上限 90（3 小時）
        self.assertTrue(pricing.totals(lines, 30, 0)["over_limit"])                        # 手動 30 > 飲料 20；方案不算

    def test_stringing_pass_through(self):
        l = dict(line("agency", 320), total=320, qty=1, house_cut=50)
        self.assertEqual(pricing.pass_through(l), 270)
        self.assertEqual(pricing.pass_through(dict(l, qty=2, total=640)), 540)
        self.assertEqual(pricing.pass_through(dict(line("agency", 50), total=50)), 0)

    def test_invoice_fields(self):
        ok = service.check_invoice_fields({"carrier": "/abc+123", "buyer_ban": ""})
        self.assertEqual(ok["carrier"], "/ABC+123")
        self.assertTrue(service._valid_ban("04595257"))
        self.assertFalse(service._valid_ban("12345678"))
        for bad in ({"carrier": "ABC1234"}, {"buyer_ban": "12345678"}, {"donate_code": "12"}, {"donate_code": "123", "carrier": "/ABC1234"},
                    {"buyer_title": "羽球館"}):
            with self.assertRaises(PosError):
                service.check_invoice_fields(bad)


class FlowBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.c = db.connect(os.path.join(self.tmp, "t.sqlite"))
        db.init(self.c, "2026-11-24 08:00")
        self.clock("2026-11-24T15:00")
        service.setup_first_manager(self.c, "老闆", "1234")
        self.boss = {"id": 1, "name": "老闆", "role": "老闆"}
        service.create_staff(self.c, self.boss, "小明", "工讀生", "1111")
        self.pt = {"id": 2, "name": "小明", "role": "工讀生"}
        service.create_staff(self.c, self.boss, "阿華", "店員", "2222")
        self.clerk = {"id": 3, "name": "阿華", "role": "店員"}

    def tearDown(self):
        self.c.close()

    def clock(self, value):
        with db.tx(self.c):
            service.set_setting(self.c, "clock_override", value)

    def open(self, staff=None, denoms=FIVE_THOUSAND, target=5000):
        service.open_day(self.c, staff or self.pt, target, denoms, "", True)

    def sell(self, staff, *barcodes, method="現金", received=None, invoice_info=None):
        for b in barcodes:
            service.add_product(self.c, staff, barcode=b)
        service.lock(self.c, staff)
        total = service.cart_view(self.c, staff)["totals"]["total"]
        return service.complete(self.c, staff, method, received if received is not None else total, True, invoice_info)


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
        self.assertEqual(service.court_period(dt(2026, 11, 24, 15, 0)), "平日離峰")    # 週二下午
        self.assertEqual(service.court_period(dt(2026, 11, 24, 18, 0)), "平日尖峰")
        self.assertEqual(service.court_period(dt(2026, 11, 24, 7, 59)), None)
        self.assertEqual(service.court_period(dt(2026, 11, 28, 10, 0)), "假日")        # 週六
        self.assertEqual(service.catalog(self.c)["court_now"], "平日離峰")             # 照 POS 時間（測試設成週二 15:00）


class FlowTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.open()

    def test_scan_price_and_complete(self):
        bao = self.c.execute("select barcode from products where name = '寶礦力'").fetchone()[0]
        r = self.sell(self.pt, bao, bao, received=100)
        self.assertEqual((r["id"], r["change"]), ("20261124-0001", 50))     # 特價 25 × 2
        t = service.transaction_payload(self.c, r["id"])
        self.assertEqual((t["status"], t["total"], t["lines"][0]["label"], t["shift_no"]), ("DONE", 50, "午後寶礦力特價", 1))

    def test_unknown_barcode_then_create_on_the_spot(self):
        with self.assertRaises(PosError) as ctx:
            service.add_product(self.c, self.pt, barcode="ABC-123")
        self.assertEqual(ctx.exception.code, "UNKNOWN_BARCODE")
        with self.assertRaises(PosError):
            service.create_product(self.c, self.pt, "ABC-123", "運動襪", "goods", 120)   # 工讀生預設不能建檔
        service.create_product(self.c, self.clerk, "ABC-123", "運動襪", "goods", 120)   # 店員可以
        self.assertEqual(service.add_product(self.c, self.pt, barcode="ABC-123"), "運動襪")

    def test_override_price_logged(self):
        service.add_product(self.c, self.pt, barcode="20000007")                # 冰鎮紅茶 25
        line_id = service.cart_view(self.c, self.pt)["lines"][0]["id"]
        with self.assertRaises(PosError):
            service.set_line_price(self.c, self.pt, line_id, 20, "")             # 要原因
        with self.assertRaises(PosError):
            service.set_line_price(self.c, self.pt, line_id, 30, "x")            # 不能高於原價
        service.set_line_price(self.c, self.pt, line_id, 20, "老闆同意")
        service.lock(self.c, self.pt)
        r = service.complete(self.c, self.pt, "現金", 20, True)
        t = service.transaction_payload(self.c, r["id"])
        self.assertEqual((t["total"], t["lines"][0]["final"]), (20, 20))
        log = self.c.execute("select type, text from op_log where type = '人工改價'").fetchone()
        self.assertIn("25 → 20", log["text"])
        self.assertEqual(service.day_view(self.c)["summary"]["override_discount"], 5)

    def test_complete_twice_charges_once(self):
        self.sell(self.pt, "20000010")
        with self.assertRaises(PosError):
            service.complete(self.c, self.pt, "現金", 100, True)
        self.assertEqual(self.c.execute("select count(*) from transactions where status = 'DONE'").fetchone()[0], 1)

    def test_parking_is_collected_not_discount(self):
        service.add_product(self.c, self.pt, barcode="20000010")                # 可樂 20
        service.set_parking(self.c, self.pt, 4)                                 # 4 小時也只收 90
        tot = service.cart_view(self.c, self.pt)["totals"]
        self.assertEqual((tot["parking"], tot["total"]), (90, 110))
        service.lock(self.c, self.pt)
        service.complete(self.c, self.pt, "現金", 110, True)
        s = service.day_view(self.c)["summary"]
        self.assertEqual((s["parking"], s["usage"], s["actual"]), (90, 20, 110))  # 停車不算館方營收，但算實際收款
        self.assertEqual(s["reconcile"], s["actual"])

    def test_stringing_and_free_play(self):
        bg65 = self.c.execute("select barcode from products where name = '穿線 BG65'").fetchone()[0]
        play = self.c.execute("select barcode from products where name = '暢打 單時段（每人）'").fetchone()[0]
        top = self.c.execute("select barcode from products where name = '暢打 補全天（下午已付）'").fetchone()[0]
        rush = self.c.execute("select barcode from products where name = '穿線急件加價'").fetchone()[0]
        self.sell(self.pt, bg65, play, rush)
        self.sell(self.pt, top, method="轉帳")
        s = service.day_view(self.c)["summary"]
        self.assertEqual((s["agency"], s["stringer"]), (50, 370))               # 館方 50，師傅 270＋急件 100
        self.assertEqual((s["event"], s["other_total"]), (150, 150))            # 暢打記活動／其他收入
        self.assertEqual(s["reconcile"], s["actual"])
        service.add_product(self.c, self.pt, barcode=bg65)
        line_id = service.cart_view(self.c, self.pt)["lines"][0]["id"]
        with self.assertRaises(PosError):
            service.set_line_price(self.c, self.pt, line_id, 300, "熟客")        # 有師傅代收的不能改價

    def test_court_barcode_qty_and_parking_code(self):
        court = db.court_barcode(2)                                           # 平日尖峰 450
        parking = service.get_setting(self.c, "parking_code")
        self.assertEqual(service.add_product(self.c, self.pt, barcode=court), "場租 平日尖峰（每小時）")
        line_id = service.cart_view(self.c, self.pt)["lines"][0]["id"]
        service.set_qty(self.c, self.pt, line_id, 3)
        self.assertIn("共 1 小時", service.add_product(self.c, self.pt, barcode=parking))
        service.add_product(self.c, self.pt, barcode=parking)
        tot = service.cart_view(self.c, self.pt)["totals"]
        self.assertEqual((tot["gross"], tot["parking"], tot["total"]), (1350, 60, 1410))
        service.lock(self.c, self.pt)
        r = service.complete(self.c, self.pt, "轉帳", None, True)
        s = service.day_view(self.c)["summary"]
        self.assertEqual((s["court_general"], s["parking"]), (1350, 60))
        self.assertEqual(service.transaction_payload(self.c, r["id"])["parking_amount"], 60)
        with self.assertRaises(PosError):
            service.create_product(self.c, self.boss, parking, "亂建", "goods", 1)    # 折抵碼不能當商品

    def test_manual_discount_with_limit(self):
        service.add_product(self.c, self.pt, barcode=db.court_barcode(1))          # 350
        service.add_product(self.c, self.pt, barcode="20000031")                   # 方案 3150 不能折
        with self.assertRaises(PosError):
            service.set_manual(self.c, self.pt, 400, "預約已付")
        service.set_manual(self.c, self.pt, 350, "預約已付")
        service.lock(self.c, self.pt)
        r = service.complete(self.c, self.pt, "現金", 3150, True)
        t = service.transaction_payload(self.c, r["id"])
        self.assertEqual((t["total"], t["manual_amount"], t["manual_by"]), (3150, 350, "小明"))
        self.assertIsNotNone(self.c.execute("select 1 from op_log where type = '手動折抵'").fetchone())

    def test_void_needs_permission_and_keeps_record(self):
        r = self.sell(self.pt, "20000010")
        with self.assertRaises(PosError):
            service.void(self.c, self.pt, r["id"], "刷錯")
        with self.assertRaises(PosError):
            service.void(self.c, self.boss, r["id"], "  ")                        # 一定要有原因
        service.void(self.c, self.boss, r["id"], "刷錯")
        t = service.transaction_payload(self.c, r["id"])
        self.assertEqual((t["status"], t["void_reason"]), ("VOIDED", "刷錯"))
        self.assertIn("原因：刷錯", self.c.execute("select text from op_log where type = '作廢退款'").fetchone()[0])
        self.assertEqual(service.day_view(self.c)["summary"]["drink"], 0)

    def test_day_summary_machines_not_in_drawer(self):
        self.sell(self.pt, "20000010")                              # 可樂 20 現金
        self.sell(self.pt, "20000031", method="轉帳")                # 個人 10 小時包 3150 預收
        service.update_day(self.c, self.pt, {"coin": {"1": {"light": 2, "ac": 4}}, "claw": 50, "machine_taken_by": "老闆",
                                             "bank": 1000, "denoms": {"1000": 3, "500": 1, "100": 3, "10": 4}})
        service.add_expense(self.c, self.pt, "耗材", 180, "")
        service.add_expense(self.c, self.pt, "進貨", 500, "匯款", "轉帳")      # 非現金支出不扣抽屜
        s = service.day_view(self.c)["summary"]
        self.assertEqual(s["reconcile"], s["actual"])
        self.assertEqual((s["coin"], s["machine"]), (300, 350))                 # 投幣機填次數：(2+4)×50
        self.assertEqual(s["actual"], 20 + 3150)                                # 實際收款＝現金＋非現金，不含投幣機、娃娃機
        self.assertEqual(s["expected"], 5000 + 20 - 180 - 1000)     # 投幣機、娃娃機不算抽屜現金；轉帳支出不扣
        self.assertEqual((s["expenses"], s["cash_expenses"]), (680, 180))
        self.assertEqual(s["diff"], 3840 - s["expected"])
        service.close_day(self.c, self.pt)
        with self.assertRaises(PosError):
            service.add_product(self.c, self.pt, barcode="20000010")
        with self.assertRaises(PosError):
            service.reopen_day(self.c, self.pt, "點錯")                   # 工讀生沒有日結更正權限
        service.reopen_day(self.c, self.boss, "點錯")
        self.assertFalse(service.day_state(self.c)["closed"])

    def test_ids_are_continuous_and_cancel_keeps_number(self):
        self.sell(self.pt, "20000010")
        service.add_product(self.c, self.pt, barcode="20000010")
        service.cancel_draft(self.c, self.pt)
        r = self.sell(self.pt, "20000010")
        ids = [x[0] for x in self.c.execute("select id from transactions order by id")]
        self.assertEqual(ids, ["20261124-0001", "20261124-0002", "20261124-0003"])
        self.assertEqual(r["id"], "20261124-0003")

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
            self.assertEqual(sheet_sync.flush(self.c, lock), 1)            # 舊版 Apps Script 不擋交易
            self.assertEqual((calls[0]["action"], calls[0]["data"]["id"]), ("upsertTransaction", "20261124-0001"))
            self.assertEqual(self.c.execute("select status from outbox where kind = 'feedback'").fetchone()[0], "UNSUPPORTED")
        finally:
            sheet_sync.call_sheet = real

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

    def test_permissions_matrix(self):
        self.assertFalse(service.can(self.c, self.pt, "VOID"))
        with self.assertRaises(PosError):
            service.set_permissions(self.c, self.clerk, {})
        matrix = service.permissions_view(self.c)["matrix"]
        matrix["工讀生"] = matrix["工讀生"] + ["VOID"]
        service.set_permissions(self.c, self.boss, matrix)
        self.assertTrue(service.can(self.c, self.pt, "VOID"))
        self.assertTrue(service.can(self.c, {"role": "開發者"}, "MANAGE_USERS"))
        with self.assertRaises(PosError):
            service.update_staff(self.c, self.boss, 1, active=False)        # 不能停用自己
        with self.assertRaises(PosError):
            service.create_staff(self.c, {"id": 9, "name": "店長甲", "role": "店長"}, "x", "老闆", "1234")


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


def bundle(kind, slots, bid=1, name="組合", percent=None, price=None, max_uses=None, **period):
    b = {"id": bid, "name": name, "kind": kind, "percent": percent, "price": price, "max_uses": max_uses, "slots": slots,
         "date_from": "2026-11-01", "date_to": "2026-12-31", "dows": None, "time_start": None, "time_end": None, "ended_at": None}
    b.update(period)
    return b


def slot(product_ids=None, category=None, qty=1):
    return {"scope": "CATEGORY" if category else "PRODUCTS", "category": category, "product_ids": product_ids or [], "qty": qty}


class BundlePricingTest(unittest.TestCase):
    """組合優惠的帳：品項照原價記，整單另記一行組合折扣（不分攤）；品項小計 − 組合折扣 = 應收。"""

    def check_balanced(self, lines, apps):
        tot = pricing.totals(lines, bundle=pricing.bundle_total(apps))
        self.assertEqual(tot["gross"], sum(l["total"] for l in lines))
        self.assertEqual(tot["total"], tot["gross"] - sum(a["discount"] for a in apps))
        self.assertNotIn("bundle_discount", lines[0])
        return tot

    def test_set_percent_victor_three_piece(self):
        # Victor 衣服 1200 ＋ 球拍 3000 ＋ 球袋 1800，一起買整組 8 折
        b = bundle("SET_PERCENT", [slot([1]), slot([2]), slot([3])], name="Victor 三件組", percent=80)
        lines = [line("goods", 1200, product_id=1), line("goods", 3000, product_id=2), line("goods", 1800, product_id=3)]
        priced, apps = pricing.price_cart(lines, WHEN, [], [b])
        self.assertEqual(apps, [{"bundle_id": 1, "name": "Victor 三件組", "times": 1, "discount": 1200}])
        self.assertEqual([l["total"] for l in priced], [1200, 3000, 1800])           # 品項照原價
        tot = self.check_balanced(priced, apps)
        self.assertEqual((tot["gross"], tot["total"]), (6000, 4800))

    def test_set_needs_every_slot(self):
        b = bundle("SET_PERCENT", [slot([1]), slot([2]), slot([3])], percent=80)
        priced, apps = pricing.price_cart([line("goods", 1200, product_id=1), line("goods", 3000, product_id=2)], WHEN, [], [b])
        self.assertEqual((apps, pricing.totals(priced)["total"]), ([], 4200))

    def test_set_price(self):
        b = bundle("SET_PRICE", [slot(category="drink", qty=3)], name="任選三瓶 50", price=50)
        lines = [line("drink", 25, product_id=1), line("drink", 20, product_id=2), line("drink", 30, product_id=3)]
        priced, apps = pricing.price_cart(lines, WHEN, [], [b])
        self.assertEqual(apps[0]["discount"], 25)
        self.assertEqual(self.check_balanced(priced, apps)["total"], 50)

    def test_pair_same_price_only(self):
        b = bundle("PAIR", [slot(category="drink", qty=2)], name="飲料買一送一", percent=0)
        # 可樂 20 ×3、寶礦力 30 ×1：只有可樂能配一對，第三瓶和寶礦力原價
        priced, apps = pricing.price_cart([line("drink", 20, 3, product_id=1), line("drink", 30, product_id=2)], WHEN, [], [b])
        self.assertEqual((apps[0]["times"], apps[0]["discount"]), (1, 20))
        self.assertEqual((priced[0]["bundle_qty"], priced[0]["total"], priced[1]["total"]), (2, 60, 30))
        self.assertEqual(self.check_balanced(priced, apps)["total"], 70)

    def test_pair_second_item_percent_repeats(self):
        b = bundle("PAIR", [slot([1], qty=2)], name="第二件 6 折", percent=60)
        priced, apps = pricing.price_cart([line("drink", 30, 5, product_id=1)], WHEN, [], [b])
        self.assertEqual((apps[0]["times"], apps[0]["discount"], priced[0]["total"]), (2, 24, 150))
        self.assertEqual(self.check_balanced(priced, apps)["total"], 126)                             # 30+18+30+18+30

    def test_cheaper_of_promo_and_bundle_wins(self):
        promo = dict(PROMO, name="飲料 5 折", kind="PERCENT", percent=50, scope="CATEGORY", category="drink",
                     product_id=None, dows=None, time_start=None, time_end=None)
        pair = bundle("PAIR", [slot(category="drink", qty=2)], name="第二件 8 折", percent=80)
        priced, apps = pricing.price_cart([line("drink", 30, 2, product_id=1)], WHEN, [promo], [pair])
        self.assertEqual((apps, priced[0]["total"], priced[0]["label"]), ([], 30, "飲料 5 折"))   # 5 折比較便宜
        free = bundle("PAIR", [slot(category="drink", qty=2)], name="買一送一", percent=0)
        priced, apps = pricing.price_cart([line("drink", 30, 2, product_id=1)], WHEN, [promo], [free])
        self.assertEqual(apps, [])                       # 一樣便宜（都付 30）就維持期間折扣
        promo7 = dict(promo, name="飲料 7 折", percent=70)
        priced, apps = pricing.price_cart([line("drink", 30, 3, product_id=1)], WHEN, [promo7], [free])
        # 兩瓶套買一送一（付 30，比 7 折的 42 便宜），第三瓶套 7 折（付 21）：品項 60＋21，組合折扣 30
        self.assertEqual((apps[0]["name"], priced[0]["total"], apps[0]["discount"]), ("買一送一", 81, 30))
        self.assertEqual(self.check_balanced(priced, apps)["total"], 51)

    def test_override_and_plan_lines_excluded(self):
        b = bundle("PAIR", [slot([1], qty=2)], percent=0)
        lines = [line("drink", 30, 2, product_id=1, override_price=25, override_reason="熟客")]
        self.assertEqual(pricing.price_cart(lines, WHEN, [], [b])[1], [])
        self.assertEqual(pricing.price_cart([line("plan", 3150, 2, product_id=1)], WHEN, [], [b])[1], [])

    def test_period_and_unlimited_uses(self):
        b = bundle("PAIR", [slot([1], qty=2)], percent=0, date_from="2026-12-01")
        self.assertEqual(pricing.price_cart([line("drink", 30, 4, product_id=1)], WHEN, [], [b])[1], [])   # 還沒生效
        b["date_from"] = "2026-11-01"
        self.assertEqual(pricing.price_cart([line("drink", 30, 4, product_id=1)], WHEN, [], [b])[1][0]["times"], 2)

    def test_manual_limit_uses_net_amount(self):
        b = bundle("PAIR", [slot([1], qty=2)], percent=0)
        priced, apps = pricing.price_cart([line("drink", 20, 2, product_id=1)], WHEN, [], [b])
        self.assertTrue(pricing.totals(priced, 30, 0, pricing.bundle_total(apps))["over_limit"])   # 扣組合後 20 < 手動 30


class BundleFlowTest(FlowBase):
    def setUp(self):
        super().setUp()
        self.open()
        pid = lambda n: self.c.execute("select id from products where name = ?", (n,)).fetchone()[0]
        self.cola, self.ace, self.blue = pid("可樂"), pid("勝利比賽級 ACE"), pid("勝利藍蓋")
        code = lambda i: self.c.execute("select barcode from products where id = ?", (i,)).fetchone()[0]
        self.cola_code, self.ace_code, self.blue_code = code(self.cola), code(self.ace), code(self.blue)

    def add_cola_bogo(self):
        service.create_bundle(self.c, self.boss, {"name": "可樂買一送一", "kind": "PAIR", "percent": "0", "date_from": "2026-11-24", "date_to": "2026-11-30",
                                                  "slots": [{"scope": "PRODUCTS", "product_ids": [self.cola]}]})

    def test_bundle_end_to_end_accounting(self):
        with self.assertRaises(PosError):
            service.create_bundle(self.c, self.pt, {})                                      # 工讀生不能設
        with self.assertRaises(PosError):
            service.create_bundle(self.c, self.boss, {"name": "x", "kind": "PAIR", "slots": [{"scope": "CATEGORY", "category": "drink"}]})  # 沒填日期
        self.add_cola_bogo()
        service.create_bundle(self.c, self.boss, {"name": "球組 8 折", "kind": "SET_PERCENT", "percent": "8", "date_from": "2026-11-24", "date_to": "2026-11-30",
                                                  "slots": [{"scope": "PRODUCTS", "product_ids": [self.ace], "qty": 1},
                                                            {"scope": "PRODUCTS", "product_ids": [self.blue], "qty": 1}]})
        self.assertEqual(len(service.catalog(self.c)["bundles"]), 2)
        for b in (self.cola_code, self.cola_code, self.ace_code, self.blue_code):          # 可樂 20 ×2、ACE 1160、藍蓋 930
            service.add_product(self.c, self.pt, barcode=b)
        cart = service.cart_view(self.c, self.pt)
        self.assertEqual({a["name"]: a["discount"] for a in cart["bundles"]}, {"可樂買一送一": 20, "球組 8 折": 418})
        self.assertEqual((cart["totals"]["gross"], cart["totals"]["total"]), (2130, 1692))
        service.lock(self.c, self.pt)
        r = service.complete(self.c, self.pt, "現金", 2000, True)
        t = service.transaction_payload(self.c, r["id"])
        self.assertEqual((t["total"], t["gross"], t["bundle_amount"]), (1692, 2130, 438))
        day = service.day_view(self.c)["summary"]
        self.assertEqual((day["drink"], day["goods"], day["bundle"]), (40, 2090, 438))    # 分類是折扣前金額，組合折扣整筆扣
        self.assertEqual(day["reconcile"], day["actual"])
        prev = service.invoice_preview(self.c, self.boss, tx_id=r["id"])["detail"]
        self.assertEqual(sum(i["amount"] for i in prev["by_item"]) + sum(d["amount"] for d in prev["deductions"]), 1692)
        self.assertIn("折扣（球組 8 折）", [d["name"] for d in prev["deductions"]])
        self.assertTrue(self.c.execute("select 1 from op_log where type = '組合優惠'").fetchone())
        service.void(self.c, self.boss, r["id"], "刷錯")
        self.assertEqual(service.day_view(self.c)["summary"]["bundle"], 0)

    def test_unlock_recomputes_and_end_bundle(self):
        self.add_cola_bogo()
        service.add_product(self.c, self.pt, barcode=self.cola_code)
        service.add_product(self.c, self.pt, barcode=self.cola_code)
        service.lock(self.c, self.pt)
        self.assertEqual(service.cart_view(self.c, self.pt)["totals"]["total"], 20)
        service.unlock(self.c, self.pt)
        service.end_bundle(self.c, self.boss, service.catalog(self.c)["bundles"][0]["id"])
        self.assertEqual(service.cart_view(self.c, self.pt)["totals"]["total"], 40)


class BusinessDayTest(FlowBase):
    def test_must_open_with_confirmation(self):
        with self.assertRaises(PosError) as ctx:
            service.add_product(self.c, self.pt, barcode="20000010")
        self.assertEqual(ctx.exception.code, "NOT_OPENED")
        self.assertEqual(service.landing_page(self.c), "/cash.html")
        with self.assertRaises(PosError):
            service.open_day(self.c, self.pt, 5000, FIVE_THOUSAND, "", False)   # 沒勾人工清點
        self.open(denoms={"1000": 4, "500": 1, "100": 4})                         # 4900，差 100
        cv = service.cash_view(self.c, self.pt)
        self.assertEqual((cv["opening"]["counted"], cv["opening"]["target"], cv["state"]["float"]), (4900, 5000, 4900))
        with self.assertRaises(PosError):
            self.open()                                                              # 不能覆寫
        with self.assertRaises(PosError):
            service.correct_open(self.c, self.pt, 5000, FIVE_THOUSAND, "", True)     # 工讀生不能修改
        service.correct_open(self.c, self.boss, 5000, FIVE_THOUSAND, "少點一張百元", True)
        cv = service.cash_view(self.c, self.pt)
        self.assertEqual((cv["opening"]["counted"], cv["opening"]["note"]), (5000, "少點一張百元"))
        self.assertEqual(self.c.execute("select count(*) from cash_counts where kind = 'OPEN'").fetchone()[0], 1)   # 直接改，不留版本
        self.assertTrue(self.c.execute("select 1 from op_log where text like '修改開帳：清點 4900 → 5000%'").fetchone())
        self.assertEqual(service.day_view(self.c)["day"]["float"], 5000)
        self.assertEqual(service.landing_page(self.c), "/checkout.html")
        self.assertEqual(service.cash_view(self.c, self.pt)["default_target"], 5000)

    def test_after_midnight_counts_as_opening_day(self):
        self.clock("2026-11-24T18:00")
        self.open()
        self.clock("2026-11-25T00:20")
        r = self.sell(self.pt, "20000010")
        self.assertEqual(r["id"], "20261124-0001")
        self.assertEqual(service.transaction_payload(self.c, r["id"])["business_date"], "2026-11-24")
        self.clock("2026-11-25T00:30")                                         # 過了換日時間（預設 00:30）還沒日結
        with self.assertRaises(PosError) as ctx:
            service.add_product(self.c, self.pt, barcode="20000010")
        self.assertEqual(ctx.exception.code, "OVERDUE")
        with self.assertRaises(PosError):
            self.open()                                                        # 先日結才能開新的一天
        service.update_day(self.c, self.pt, {"denoms": {"1000": 5, "10": 2}})
        self.assertEqual(service.close_day(self.c, self.pt), "2026-11-24")
        self.open()
        self.assertEqual(service.business_date(self.c), "2026-11-25")
        self.assertEqual(self.sell(self.pt, "20000010")["id"], "20261125-0001")

    def test_closed_day_shown_until_cutoff(self):
        self.clock("2026-11-24T18:00")
        self.open()
        self.clock("2026-11-25T00:10")
        service.close_day(self.c, self.pt)
        st = service.day_state(self.c)
        self.assertEqual((st["business_date"], st["closed"]), ("2026-11-24", True))
        with self.assertRaises(PosError):
            self.open()
        service.reopen_day(self.c, self.boss, "漏記一筆支出")                  # 換日前可以更正
        service.close_day(self.c, self.pt)
        self.clock("2026-11-25T09:00")
        st = service.day_state(self.c)
        self.assertEqual((st["business_date"], st["opened"]), ("2026-11-25", False))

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

    def test_old_database_upgrades_without_losing_data(self):
        path = os.path.join(self.tmp, "old.sqlite")
        conn = db.connect(path)
        conn.executescript("""
            create table staff (id integer primary key, name text not null unique, role text not null check (role in ('店長','工讀生')),
              pin_hash text not null, active integer not null default 1, created_at text not null);
            create table products (id integer primary key, barcode text not null unique, name text not null,
              category text not null check (category in ('drink','goods','plan','agency')),
              price integer not null check (price >= 0), active integer not null default 1, updated_at text not null);
            create table promotions (id integer primary key, name text not null, product_id integer not null references products(id),
              price integer not null check (price >= 0), date_from text not null, date_to text not null,
              dows text, time_start text, time_end text, ended_at text, created_by text not null, created_at text not null);
            create table transaction_lines (id integer primary key);
            create table business_days (business_date text primary key);
            insert into staff values (1, '老王', '店長', 'x:y', 1, '2026-11-01 08:00'), (2, '小李', '工讀生', 'x:y', 1, '2026-11-02 08:00');
            insert into products values (1, '111', '可樂', 'drink', 20, 1, '2026-11-01 08:00');
            insert into promotions values (1, '可樂特價', 1, 15, '2026-11-01', '2026-11-30', null, null, null, null, '老王', '2026-11-01 08:00');
        """)
        db.init(conn, "2026-11-24 08:00")
        self.assertEqual([tuple(r) for r in conn.execute("select name, role from staff order by id")], [("老王", "老闆"), ("小李", "工讀生")])
        self.assertEqual(conn.execute("select count(*) from products where category = 'court'").fetchone()[0], 3)
        promo = service._promos(conn)[0]
        self.assertEqual((promo["kind"], promo["product_ids"], promo["price"]), ("PRICE", [1], 15))
        cols = {r["name"] for r in conn.execute("pragma table_info(transaction_lines)")}
        self.assertTrue({"override_price", "override_reason", "override_by"} <= cols)
        db.init(conn, "2026-11-24 08:00")                                     # 重跑不會出事
        self.assertEqual(conn.execute("select count(*) from products").fetchone()[0], 4 + len(db.SEED_V2) + len(db.SEED_V3))   # 舊商品＋3 場租＋暢打、穿線、急件
        conn.close()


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
        normal = self.c.execute("select barcode from products where name like '場租 平日離峰%'").fetchone()[0]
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
        self.assertIsNone(self.c.execute("select partner from products where name like '場租 平日離峰%'").fetchone()[0])


class DayReportPayloadTest(FlowBase):
    """日結送 Sheet 的內容要夠報表範本用：品項彙總、支出明細、零用金、投幣次數、面額。"""

    def code(self, name):
        return self.c.execute("select barcode from products where name = ?", (name,)).fetchone()[0]

    def test_day_payload_has_items_and_expenses(self):
        self.open()
        cola, tea, racket, ace = (self.code(n) for n in ("可樂", "冰鎮紅茶", "球拍代收", "勝利比賽級 ACE"))
        self.sell(self.pt, cola, cola, tea, racket)
        self.sell(self.pt, ace, method="轉帳")
        self.sell(self.pt, self.code("穿線 BG65"), self.code("換孔丁（全換）"))   # 師傅代收：館方 50 記成球拍代收，換孔丁不列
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
        # 可編輯版：先把日結送出去（快照才是最新的），再請 Apps Script 另開新檔；網址記在設定
        def fake(ep, body, timeout=15):
            calls.append(body)
            return {"ok": True, "editableUrl": "https://docs.google.com/spreadsheets/d/new", "editableName": "可編輯版"} \
                if body["action"] == "buildReport" else {"ok": True}
        calls.clear()
        sheet_sync.call_sheet = fake
        try:
            r = sheet_sync.build_report(self.c, "2026-11", editable=True)
        finally:
            sheet_sync.call_sheet = real
        self.assertEqual([b["action"] for b in calls], ["upsertDay", "buildReport"])
        self.assertEqual(calls[-1]["data"], {"month": "2026-11", "editable": True})
        self.assertEqual(r["editable"]["url"], "https://docs.google.com/spreadsheets/d/new")
        self.assertEqual(service.sync_status(self.c)["editable"]["url"], "https://docs.google.com/spreadsheets/d/new")
        sheet_sync.call_sheet = lambda ep, body, timeout=15: {"ok": True, "month": "2026-11"}   # 舊版 Code.gs 不會回網址
        try:
            with self.assertRaises(PosError):
                sheet_sync.build_report(self.c, "2026-11", editable=True)
        finally:
            sheet_sync.call_sheet = real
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


if __name__ == "__main__":
    unittest.main()


class SheetCodeUpdateTest(FlowBase):
    """Sheet 上的 Code.gs 比較舊時：能自動更新就推新版並照原月份重建月報表，不能就提示手動步驟。"""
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

    def fake(self, remote, can=True, after=None, unsupported_info=False):
        state = {"v": remote}
        local = sheet_sync.local_code_version()

        def call(ep, body, timeout=30):
            self.calls.append(body)
            a = body["action"]
            if a == "info":
                if unsupported_info:
                    raise RuntimeError("不支援的動作")
                return {"ok": True, "version": state["v"], "canSelfUpdate": can, "scriptId": "SID", "reportMonth": "2026-11",
                        "reason": "" if can else "還沒開啟 Google Apps Script API"}
            if a == "selfUpdate":
                state["v"] = local if after is None else after
                return {"ok": True}
            return {"ok": True}
        sheet_sync.call_sheet = call

    def test_deployment_id_from_url(self):
        self.assertEqual(sheet_sync.deployment_id(self.EP), "FAKE-DEPLOY-ID")
        self.assertEqual(sheet_sync.deployment_id("https://script.google.com/a/macros/example.com/s/ABC/exec"), "ABC")
        self.assertIsNone(sheet_sync.deployment_id("https://script.google.com/home"))

    def test_outdated_sheet_is_updated_and_report_rebuilt(self):
        self.fake(remote=1)
        r = sheet_sync.check_code(self.c, threading.Lock())
        self.assertEqual((r["state"], r["remote"], r["local"]), ("updated", sheet_sync.local_code_version(), sheet_sync.local_code_version()))
        upd = next(b for b in self.calls if b["action"] == "selfUpdate")["data"]
        self.assertEqual(upd["deploymentId"], "FAKE-DEPLOY-ID")
        self.assertEqual({f["name"] for f in upd["files"]}, {"Code", "appsscript"})
        self.assertEqual(next(b for b in self.calls if b["action"] == "buildReport")["data"], {"month": "2026-11"})   # 照原本的月份
        self.assertEqual(service.sync_status(self.c)["code"]["state"], "updated")

    def test_up_to_date_does_nothing(self):
        self.fake(remote=sheet_sync.local_code_version())
        self.assertEqual(sheet_sync.check_code(self.c, threading.Lock())["state"], "ok")
        self.assertEqual([b["action"] for b in self.calls], ["info"])

    def test_old_sheet_without_api_needs_manual_steps(self):
        self.fake(remote=0, unsupported_info=True)
        r = sheet_sync.check_code(self.c, threading.Lock())
        self.assertEqual((r["state"], r["remote"], r["can_self_update"]), ("manual", 0, False))
        self.fake(remote=1, can=False)
        self.assertEqual(sheet_sync.check_code(self.c, threading.Lock())["state"], "manual")
        self.assertNotIn("selfUpdate", [b["action"] for b in self.calls])

    def test_failed_push_is_reported_not_raised(self):
        self.fake(remote=1, after=1)   # 推了但 Sheet 還是回報舊版
        r = sheet_sync.check_code(self.c, threading.Lock())
        self.assertEqual(r["state"], "failed")
        sheet_sync.call_sheet = lambda ep, body, timeout=30: (_ for _ in ()).throw(OSError("斷網"))
        self.assertEqual(sheet_sync.check_code(self.c, threading.Lock())["state"], "failed")

    def test_no_sheet_configured(self):
        with db.tx(self.c):
            service.set_setting(self.c, "sheet_endpoint", "")
        self.assertIsNone(sheet_sync.check_code(self.c, threading.Lock()))
