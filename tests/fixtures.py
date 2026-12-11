"""測試共用的底座：假資料、建好的資料庫和人員。test_core.py 與 test_pos.py 都從這裡拿。"""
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



def bundle(kind, slots, bid=1, name="組合", percent=None, price=None, max_uses=None, **period):
    b = {"id": bid, "name": name, "kind": kind, "percent": percent, "price": price, "max_uses": max_uses, "slots": slots,
         "date_from": "2026-11-01", "date_to": "2026-12-31", "dows": None, "time_start": None, "time_end": None, "ended_at": None}
    b.update(period)
    return b


def slot(product_ids=None, category=None, qty=1):
    return {"scope": "CATEGORY" if category else "PRODUCTS", "category": category, "product_ids": product_ids or [], "qty": qty}

