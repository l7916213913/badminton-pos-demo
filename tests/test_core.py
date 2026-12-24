"""核心測試（core）：算錢、結帳、收款、開帳日結、資料庫升級。
這些錯了帳就會不對，所以 tools/release.py 發版前一定先跑這支，沒全過就不准發版。
執行：py -3 -m unittest tests.test_core"""
import unittest

from tests.fixtures import *  # noqa: F401,F403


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
        self.assertEqual(pricing.totals(lines, 0, 5)["parking"], 90)                       # 一台上限 90（3 小時）
        self.assertEqual(pricing.totals(lines, 0, [2, 3, 5])["parking"], 240)               # 多台各算各的，加起來沒有上限
        self.assertTrue(pricing.totals(lines, 30, 0)["over_limit"])                        # 手動 30 > 飲料 20；方案不算

    def test_stringing_pass_through(self):
        l = dict(line("agency", 320), total=320, qty=1, house_cut=50)
        self.assertEqual(pricing.pass_through(l), 270)
        self.assertEqual(pricing.pass_through(dict(l, qty=2, total=640)), 540)
        self.assertEqual(pricing.pass_through(dict(line("agency", 50), total=50)), 0)


class BundlePricingTest(unittest.TestCase):
    """組合優惠的帳：品項照原價記，整單另記一行組合折扣；品項小計 − 組合折扣 = 應收。
    2026-12-20 起折扣也攤回品項（bundle_discount），攤回的加總要剛好等於組合折扣，報表才看得到折後價。"""

    def check_balanced(self, lines, apps):
        tot = pricing.totals(lines, bundle=pricing.bundle_total(apps))
        self.assertEqual(tot["gross"], sum(l["total"] for l in lines))
        self.assertEqual(tot["total"], tot["gross"] - sum(a["discount"] for a in apps))
        self.assertEqual(sum(l["bundle_discount"] for l in lines), sum(a["discount"] for a in apps))
        self.assertTrue(all(0 <= l["bundle_discount"] <= l["total"] for l in lines))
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
        # 2026-12-20 起組合折扣攤回品項：分類是折後金額（可樂 40−20、球 2090−418），不再另扣
        self.assertEqual((day["drink"], day["goods"], day["bundle"]), (20, 1672, 0))
        self.assertEqual(day["reconcile"], day["actual"])
        items = {i["name"]: (i["unit"], i["amount"]) for i in service.day_items(self.c, t["business_date"])}
        self.assertEqual(items["可樂"], (10, 20))                                           # Sheet 每日頁品項也是折後價
        sheet = json.loads(self.c.execute("select payload from outbox where kind = 'transaction'").fetchone()[0])
        self.assertEqual(sum(l["total"] for l in sheet["lines"]), 1692)                    # POS明細小計加起來＝應收
        # 舊單（沒攤回品項）照舊：分類是折扣前金額，組合折扣整筆扣
        with db.tx(self.c):
            self.c.execute("update transaction_lines set bundle_discount = 0 where tx_id = ?", (r["id"],))
        day = service.day_view(self.c)["summary"]
        self.assertEqual((day["drink"], day["goods"], day["bundle"]), (40, 2090, 438))
        self.assertEqual(day["reconcile"], day["actual"])
        prev = service.invoice_preview(self.c, self.boss, tx_id=r["id"])["detail"]
        self.assertEqual(sum(i["amount"] for i in prev["by_item"]) + sum(d["amount"] for d in prev["deductions"]), 1692)
        self.assertIn("折扣（球組 8 折）", [d["name"] for d in prev["deductions"]])         # 舊單：折扣另列一行
        self.assertTrue(self.c.execute("select 1 from op_log where type = '組合優惠'").fetchone())
        service.void(self.c, self.boss, r["id"], "刷錯")
        self.assertEqual(service.day_view(self.c)["summary"]["bundle"], 0)

    def test_promo_bundle_manual_parking_all_add_up(self):
        """期間折扣＋組合優惠＋議價折抵＋停車同一單：每個出口（結帳、交易、日結、Sheet 每日品項與明細、補開發票）金額一致、沒跑掉。
        可樂特價 15（原 20）又有買一送一：3 瓶裡 2 瓶進組合（原價 40 − 送 20），1 瓶特價 15 → 同一行混兩種折扣。"""
        self.add_cola_bogo()
        service.create_promotion(self.c, self.boss, {"name": "可樂特價", "kind": "PRICE", "price": 15, "scope": "PRODUCTS",
                                                     "product_ids": [self.cola], "date_from": "2026-11-24", "date_to": "2026-11-30"})
        service.create_bundle(self.c, self.boss, {"name": "球組 8 折", "kind": "SET_PERCENT", "percent": "8", "date_from": "2026-11-24", "date_to": "2026-11-30",
                                                  "slots": [{"scope": "PRODUCTS", "product_ids": [self.ace], "qty": 1},
                                                            {"scope": "PRODUCTS", "product_ids": [self.blue], "qty": 1}]})
        for b in (self.cola_code,) * 3 + (self.ace_code, self.blue_code):               # 可樂 ×3、ACE 1160、藍蓋 930
            service.add_product(self.c, self.pt, barcode=b)
        service.set_parking(self.c, self.pt, 1)                                           # 停車 30（代收）
        service.set_manual(self.c, self.pt, 50, "預約已付")
        cart = service.cart_view(self.c, self.pt)
        self.assertEqual({a["name"]: a["discount"] for a in cart["bundles"]}, {"可樂買一送一": 20, "球組 8 折": 418})
        # 品項小計 15 + 40 + 1160 + 930 = 2145；應收 2145 − 組合 438 − 議價 50 + 停車 30 = 1687
        self.assertEqual((cart["totals"]["gross"], cart["totals"]["total"]), (2145, 1687))
        service.lock(self.c, self.pt)
        r = service.complete(self.c, self.pt, "現金", 2000, True)
        t = service.transaction_payload(self.c, r["id"])
        self.assertEqual((t["total"], t["gross"], t["bundle_amount"], t["manual_amount"], t["parking_amount"]), (1687, 2145, 438, 50, 30))
        cola = next(l for l in t["lines"] if l["product_id"] == self.cola)
        self.assertEqual((cola["qty"], cola["bundle_qty"], cola["total"], cola["bundle_discount"]), (3, 2, 55, 20))
        self.assertEqual(sum(l["bundle_discount"] for l in t["lines"]), 438)              # 攤回的加總＝組合折扣，一塊都不差
        net = 2145 - 438                                                                  # 品項折後合計 1707
        # 日結：分類是折後金額，組合不再另扣；對帳＝實收
        day = service.day_view(self.c)["summary"]
        self.assertEqual((day["drink"], day["goods"], day["bundle"], day["manual"], day["parking"]), (35, 1672, 0, 50, 30))
        self.assertEqual(day["usage"], net - 50)
        self.assertEqual((day["actual"], day["reconcile"]), (1687, 1687))
        # Sheet 每日頁品項：折後金額，加總＝品項折後合計
        items = service.day_items(self.c, t["business_date"])
        self.assertEqual(sum(i["amount"] for i in items), net)
        self.assertEqual({i["name"]: i["amount"] for i in items}["可樂"], 35)
        # Sheet POS明細：小計加總＝品項折後合計；POS交易的應收、組合、議價照記
        sheet = json.loads(self.c.execute("select payload from outbox where kind = 'transaction'").fetchone()[0])
        self.assertEqual(sum(l["total"] for l in sheet["lines"]), net)
        self.assertEqual((sheet["total"], sheet["bundle_amount"], sheet["manual_amount"]), (1687, 438, 50))
        # 補開發票：品項（含停車代收）＋折抵＝應收，組合不重複扣
        prev = service.invoice_preview(self.c, self.boss, tx_id=r["id"])["detail"]
        self.assertEqual(sum(i["amount"] for i in prev["by_item"]) + sum(d["amount"] for d in prev["deductions"]), 1687)
        self.assertNotIn("折扣", "".join(d["name"] for d in prev["deductions"] if not d["name"].startswith("手動")))
        # 作廢後全部歸零
        service.void(self.c, self.boss, r["id"], "刷錯")
        day = service.day_view(self.c)["summary"]
        self.assertEqual((day["drink"], day["goods"], day["manual"], day["actual"]), (0, 0, 0, 0))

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


class CheckoutFlowTest(FlowBase):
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


    def test_activity_fee(self):
        """活動費：自訂名稱與金額，算活動／其他，不跟暢打混、不能折；現金與轉帳都對得上，作廢後不算。"""
        for name, amount in (("", 3000), ("  ", 3000), ("字" * 31, 3000), ("特賣會", 0), ("特賣會", -5), ("特賣會", 1_000_000), ("特賣會", None), ("特賣會", True)):
            with self.assertRaises(PosError):
                service.add_activity(self.c, self.pt, name, amount)
        service.create_promotion(self.c, self.boss, dict(name="場租半價", kind="PERCENT", percent="5", scope="CATEGORY", category="court",
                                                         date_from="2020-01-01", date_to="2099-12-31"))
        service.add_activity(self.c, self.pt, "陀螺比賽", 3000)
        with self.assertRaises(PosError):
            service.set_manual(self.c, self.pt, 100, "熟客")                     # 活動費不能議價折抵
        service.lock(self.c, self.pt)
        with self.assertRaises(PosError):
            service.add_activity(self.c, self.pt, "特賣會", 100)                  # 鎖定後不能加
        service.complete(self.c, self.pt, "現金", 3000, True)
        play = self.c.execute("select barcode from products where name = '暢打 單時段（每人）'").fetchone()[0]
        self.sell(self.pt, play)
        service.add_activity(self.c, self.pt, "特賣會", 8500)
        tx_id = service.cart_view(self.c, self.pt)["tx"]["id"]
        service.lock(self.c, self.pt)
        service.complete(self.c, self.pt, "轉帳", None, True)
        s = service.day_view(self.c)["summary"]
        self.assertEqual((s["activity"], s["event"], s["other_total"], s["court_general"]), (11500, 100, 11600, 0))
        self.assertEqual((s["cash_in"], s["noncash_tx"], s["expected"]), (3100, 8500, 8100))
        self.assertEqual(s["reconcile"], s["actual"])
        payload = lambda: json.loads(self.c.execute("select payload from outbox where kind = 'day'").fetchone()[0])
        self.assertEqual(payload()["day"]["other_note"], "陀螺比賽 3000、特賣會 8500")
        self.assertEqual(self.c.execute("select count(*) from op_log where type = '活動費'").fetchone()[0], 2)
        service.void(self.c, self.boss, tx_id, "客人取消")
        s = service.day_view(self.c)["summary"]
        self.assertEqual((s["activity"], s["other_total"]), (3000, 3100))
        self.assertEqual(payload()["day"]["other_note"], "陀螺比賽 3000")

    def test_parking_several_cars(self):
        """一次結 2～3 台：每台最多 90，加總沒有上限；日結對得上，舊單（沒有分台）金額不變。"""
        for h in (0, -1, 100, None, True):
            with self.assertRaises(PosError):
                service.add_car(self.c, self.pt, h)
        for h in (2, 3, 5):
            service.add_car(self.c, self.pt, h)
        v = service.cart_view(self.c, self.pt)
        self.assertEqual([(c["hours"], c["amount"]) for c in v["parking_cars"]], [(2, 60), (3, 90), (5, 90)])
        self.assertEqual(v["totals"]["total"], 240)
        code = service.get_setting(self.c, "parking_code")
        service.set_parking(self.c, self.pt, 1, 2)
        self.assertIn("第 3 台共 2 小時", service.add_product(self.c, self.pt, barcode=code))   # 刷條碼加在最後一台
        service.set_parking(self.c, self.pt, 0, 0)                               # 0 小時＝拿掉第 1 台
        self.assertEqual([c["hours"] for c in service.cart_view(self.c, self.pt)["parking_cars"]], [3, 2])
        with self.assertRaises(PosError):
            service.set_parking(self.c, self.pt, 1, 2)                           # 沒有第 3 台了
        service.lock(self.c, self.pt)
        r = service.complete(self.c, self.pt, "現金", 200, True)
        self.assertEqual(r["change"], 50)
        p = service.transaction_payload(self.c, r["id"])
        self.assertEqual((p["parking_cars"], p["parking_hours"], p["parking_amount"], p["total"]), ([3, 2], 5, 150, 150))
        s = service.day_view(self.c)["summary"]
        self.assertEqual((s["parking"], s["usage"], s["expected"], s["reconcile"]), (150, 0, 5150, s["actual"]))
        self.assertEqual(service.parking_cars({"parking_json": None, "parking_hours": 5}), [5])   # 舊單當一台
        for _ in range(service.MAX_CARS):
            service.add_car(self.c, self.pt, 1)
        with self.assertRaises(PosError):
            service.add_car(self.c, self.pt, 1)

    def test_stringing_and_free_play(self):
        bg65 = self.c.execute("select barcode from products where name = '穿線 BG65'").fetchone()[0]
        play = self.c.execute("select barcode from products where name = '暢打 單時段（每人）'").fetchone()[0]
        top = self.c.execute("select barcode from products where name = '暢打 補全天（下午已付）'").fetchone()[0]
        rush = self.c.execute("select barcode from products where name = '穿線急件加價'").fetchone()[0]
        self.sell(self.pt, bg65, play, rush)
        self.sell(self.pt, top, method="轉帳")
        s = service.day_view(self.c)["summary"]
        self.assertEqual((s["agency"], s["stringer"]), (50, 370))               # 館方 50，教練 270＋急件 100
        self.assertEqual((s["stringing"], s["stringing_house"]), (420, 50))     # 穿線收款＝應付教練＋館方服務費
        self.assertEqual((s["event"], s["other_total"]), (150, 150))            # 暢打記活動／其他收入
        self.assertEqual(s["reconcile"], s["actual"])
        service.add_product(self.c, self.pt, barcode=bg65)
        line_id = service.cart_view(self.c, self.pt)["lines"][0]["id"]
        with self.assertRaises(PosError):
            service.set_line_price(self.c, self.pt, line_id, 300, "熟客")        # 有應付教練的不能改價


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


class HandoverTest(FlowBase):
    """六日班結（docs/PLAN-班結.md）：早班收走營業額、留零用金；兩班差額加起來等於全天差額。"""
    def day(self):
        return service.day_view(self.c)

    def saturday(self):
        self.clock("2026-11-28T09:00")
        self.open()

    def drawer(self, amount):
        return {"1000": amount // 1000, "10": amount % 1000 // 10, "1": amount % 10}

    def late(self, staff=None, denoms=FIVE_THOUSAND, note=""):
        service.open_late(self.c, staff or self.clerk, denoms, note, True)

    def payload(self):
        return json.loads(self.c.execute("select payload from outbox where kind = 'day' and key = '2026-11-28'").fetchone()[0])

    def test_two_shifts_add_up_to_the_whole_day(self):
        self.saturday()
        first = self.sell(self.pt, "20000010")["id"]
        cash = service.transaction_payload(self.c, first)["total"]
        self.sell(self.pt, "20000010", method="轉帳")                          # 非現金不進抽屜
        service.add_expense(self.c, self.pt, "耗材", 100, "", "現金")
        early = self.day()["summary"]["expected"]
        self.assertEqual(early, 5000 + cash - 100)
        count = {"1000": 5, "500": 1, "100": 4, "10": 2}                        # 5920
        service.handover(self.c, self.pt, count, "錢放保險箱", True)
        self.late()
        v = self.day()
        h = v["handover"]
        self.assertEqual((h["expected"], h["diff"], h["left"], h["taken"]), (early, 5920 - early, 5000, 920))
        self.assertEqual((h["late"]["expected"], h["late"]["ready"], v["summary"]["counted"]), (5000, False, 0))   # 晚班沒點鈔前不加
        self.assertEqual(v["summary"]["bank"], 0)                               # 收走的錢不算存銀行
        self.sell(self.clerk, "20000010")                                       # 不鎖帳，晚班繼續收
        service.void(self.c, self.boss, first, "刷錯")                          # 作廢早班的單：退的現金算晚班
        service.add_expense(self.c, self.clerk, "耗材", 30, "", "現金")
        late = self.day()["handover"]["late"]["expected"]
        self.assertEqual(late, 5000 - 30)
        service.update_day(self.c, self.clerk, {"denoms": self.drawer(late - 3)})   # 晚班少 3
        service.close_day(self.c, self.clerk)
        v = self.day()
        h, s = v["handover"], v["summary"]
        self.assertEqual((h["late"]["diff"], s["diff"]), (-3, h["diff"] - 3))
        self.assertEqual(s["counted"], late - 3 + 920)
        p = self.payload()                                                      # Sheet：面額加總＝實點，備註有兩班差額
        self.assertEqual(sum(int(d) * q for d, q in p["day"]["denoms"].items()), s["counted"])
        self.assertIn(f"早班收走 920（小明）、早班差額 {h['diff']}、晚班差額 -3；晚班繳回 0、兩班合計 920", p["note"])

    def test_late_shift_cannot_see_what_early_shift_took(self):
        self.saturday()
        self.sell(self.pt, "20000010")
        service.handover(self.c, self.pt, {"1000": 5, "500": 1, "100": 4}, "給老闆", True)
        service.update_day(self.c, self.clerk, {"denoms": {"1000": 5}})
        for staff in (self.pt, self.boss):                                      # 做班結的人、有更正權限的人看得到
            self.assertEqual(service.day_page(self.c, staff)["handover"]["taken"], 900)
        v = service.day_page(self.c, self.clerk)
        self.assertEqual(set(v["handover"]), {"by", "at", "left", "late", "late_open", "note", "hidden"})
        self.assertEqual(v["handover"]["note"], "")                             # 早班的備註可能寫到金額，底金正常時不給
        self.assertEqual((v["summary"]["expected"], v["summary"]["counted"], v["summary"]["diff"]), (5000, 5000, 0))   # 只看晚班抽屜
        self.assertFalse({"cash_in", "cash_tx"} & set(v["summary"]))
        self.assertNotIn("counted_denoms", v)
        self.assertEqual(self.payload()["summary"]["counted"], 5900)            # Sheet 照送全天

    def test_weekday_not_allowed_and_forgotten_handover_still_closes(self):
        self.open()                                                             # 週二
        self.assertFalse(self.day()["two_shifts"])
        with self.assertRaises(PosError):
            service.handover(self.c, self.pt, FIVE_THOUSAND, "", True)
        service.update_day(self.c, self.pt, {"denoms": FIVE_THOUSAND})
        service.close_day(self.c, self.pt)
        self.saturday()
        service.update_day(self.c, self.pt, {"denoms": FIVE_THOUSAND})
        service.close_day(self.c, self.pt)                                      # 忘記班結：照樣能日結
        self.assertEqual((self.day()["handover"], self.day()["summary"]["diff"]), (None, 0))
        with self.assertRaises(PosError):
            service.handover(self.c, self.pt, FIVE_THOUSAND, "", True)

    def test_always_leaves_5000_whatever_the_opening_float(self):
        self.clock("2026-11-28T09:00")
        self.open(denoms={"1000": 3}, target=3000)
        self.assertEqual(self.day()["float_target"], 5000)
        service.handover(self.c, self.pt, {"1000": 6}, "", True)
        self.assertEqual(self.day()["handover"]["taken"], 1000)

    def test_after_midnight_is_still_saturday(self):
        self.saturday()
        self.clock("2026-11-29T00:10")
        service.handover(self.c, self.pt, FIVE_THOUSAND, "", True)
        self.assertEqual(self.day()["day"]["business_date"], "2026-11-28")

    def test_validation_short_drawer_and_cancel(self):
        self.saturday()
        for denoms, ok in ((FIVE_THOUSAND, False), ({}, True), ({"1000": 4}, True), ({"1000": 4, "500": 1, "100": 0}, True)):
            with self.assertRaises(PosError):
                service.handover(self.c, self.pt, denoms, "", ok)              # 沒勾確認、沒點、不足 5,000 沒填原因
        service.handover(self.c, self.pt, {"1000": 4}, "時數折抵", True)        # 錢箱不足底金：填原因，全部留下
        h = self.day()["handover"]
        self.assertEqual((h["taken"], h["diff"], h["late"]["expected"]), (0, -1000, 4000))
        with self.assertRaises(PosError):
            service.handover(self.c, self.pt, FIVE_THOUSAND, "", True)   # 一天一次
        with self.assertRaises(PosError):
            service.cancel_handover(self.c, self.clerk)                         # 別人做的，沒有更正權限不能取消
        service.cancel_handover(self.c, self.pt)
        self.assertIsNone(self.day()["handover"])
        self.assertTrue(self.c.execute("select 1 from op_log where text like '取消交班%'").fetchone())
        service.handover(self.c, self.pt, FIVE_THOUSAND, "", True)
        service.correct_open(self.c, self.boss, 5000, {"1000": 5, "100": 1}, "", True)   # 事後改開帳：差的算早班
        h = self.day()["handover"]
        self.assertEqual((h["expected"], h["diff"], h["late"]["expected"]), (5100, -100, 5000))

    def test_gym_example_8135_and_9150(self):
        """館方 2026-12-23 的例子：早班 8135 繳 3135，晚班 9150 繳 4150，合計 7285。"""
        self.saturday()
        service.handover(self.c, self.pt, {"1000": 7, "500": 1, "100": 5, "50": 1, "10": 8, "5": 1}, "", True)
        self.assertEqual((self.day()["handover"]["counted"], self.day()["handover"]["left"], self.day()["handover"]["taken"]), (8135, 5000, 3135))
        self.late()
        service.update_day(self.c, self.clerk, {"denoms": {"1000": 9, "100": 1, "50": 1}})
        service.close_day(self.c, self.clerk)
        self.assertEqual(self.day()["handover"]["late"]["taken"], 4150)
        p = self.payload()
        self.assertIn("早班收走 3135", p["note"])
        self.assertIn("晚班繳回 4150、兩班合計 7285", p["note"])
        self.assertEqual(p["summary"]["counted"], 7285 + 5000)

    def test_late_shift_must_open_before_selling_or_closing(self):
        self.saturday()
        with self.assertRaises(PosError):
            self.late()                                                         # 早班還沒交班
        service.handover(self.c, self.pt, {"1000": 4, "500": 1, "100": 3}, "時數折抵、支出 200", True)
        self.assertEqual(service.landing_page(self.c), "/cash.html")
        self.assertIsNone(service.cart_view(self.c, self.clerk)["tx"])
        for act in (lambda: self.sell(self.clerk, "20000010"), lambda: service.close_day(self.c, self.clerk), lambda: self.late()):
            with self.assertRaises(PosError):                                   # 沒開帳不能收款、日結；點到的和留下的不同要填原因
                act()
        self.assertEqual(service.day_page(self.c, self.clerk)["handover"]["note"], "時數折抵、支出 200")
        self.late(denoms={"1000": 4, "500": 1, "100": 3})                       # 跟早班留下的一樣，不用再填
        self.sell(self.clerk, "20000010")
        with self.assertRaises(PosError):
            self.late(self.pt, {"1000": 4, "500": 1, "100": 3})                 # 別人不能重點
        self.late(denoms={"1000": 4, "500": 1, "100": 2}, note="少一百")
        self.assertEqual(self.day()["handover"]["late_open"]["counted"], 4700)
        self.assertIn("錢箱留 4800（時數折抵、支出 200）、晚班開帳點到 4700（少一百）", self.payload()["note"])   # 原因帶到 Sheet
        self.assertEqual(self.day()["day"]["float"], 5000)                      # 不動到早上的開帳
        service.cancel_handover(self.c, self.pt)
        self.assertFalse(service.day_state(self.c)["late_open_needed"])
        self.sell(self.pt, "20000010")

    def test_float_is_always_exactly_5000_when_there_is_enough(self):
        for denoms in ({"1000": 4, "500": 3}, {"1000": 4, "100": 9, "50": 3}, {"500": 9, "100": 4, "50": 1, "10": 9, "1": 7},
                       {"1000": 0, "100": 49, "10": 9, "5": 1, "1": 9}):
            counts, total = service._parse_denoms(denoms)
            left, kept = service._keep_float(counts, total)
            self.assertEqual((kept, sum(int(d) * q for d, q in left.items())), (5000, 5000))
            self.assertTrue(all(0 <= left[d] <= counts[d] for d in counts))


class UpgradeTest(FlowBase):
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
