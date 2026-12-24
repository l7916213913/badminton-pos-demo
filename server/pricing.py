"""價格與日結計算。只有純函式，不碰資料庫；tests/test_core.py 直接測。"""

PARKING_RATE = 30          # 停車費（幫停車場代收）：每小時元
PARKING_MAX = 90           # 一台車的上限：3 小時以上都收 90；一次結多台就各算各的再加總
COIN_UNIT = 50             # 投幣機一次 50 元，日結填次數
COURTS = ["1", "2", "3", "4", "5", "6", "A", "B"]   # 投幣機以場地區分
DENOMS = [1000, 500, 100, 50, 10, 5, 1]
REVENUE_CATS = ("drink", "goods", "court")          # 會套折扣的分類；方案、代收、活動（暢打）不折


def parking_amount(cars):
    """cars 是每台車的小時數，例 [2, 3, 5]；只給一個數字就是一台。"""
    return sum(min(h * PARKING_RATE, PARKING_MAX) for h in ([cars] if isinstance(cars, int) else cars))


def pass_through(line):
    """穿線這類「館方只收一部分、其餘給教練」的品項：回傳應付教練的金額（線材＋工資）。house_cut 是館方每件留下的錢。"""
    cut = line.get("house_cut")
    if cut is None:
        return 0
    total = line["total"] if line.get("total") is not None else line["unit"] * line["qty"]
    return max(0, total - cut * line["qty"])


def stringing_split(lines):
    """穿線的錢怎麼分：收款總額＝應付教練＋館方服務費。只算有設館方每件留多少的品項（穿線、換孔丁、急件）。"""
    out = {"total": 0, "coach": 0, "house": 0}
    for l in lines:
        if l.get("house_cut") is None or l["kind"] == "planuse":
            continue
        total = l["total"] if l.get("total") is not None else l["unit"] * l["qty"]
        coach = pass_through(l)
        out["total"] += total
        out["coach"] += coach
        out["house"] += total - coach
    return out


def promo_price(p, unit):
    """這個折扣讓單價變多少。打折四捨五入到元（85 折 → percent 85）。"""
    if p.get("kind") == "PERCENT":
        return (unit * int(p["percent"]) + 50) // 100
    return p["price"]


def promo_applies(p, line):
    """指定商品（可多個）或整個分類。舊資料的單一 product_id 也認得。"""
    if p.get("scope") == "CATEGORY":
        return line["category"] == p.get("category")
    ids = p.get("product_ids") or ([p["product_id"]] if p.get("product_id") else [])
    return bool(line.get("product_id")) and line["product_id"] in ids


def promo_active(p, when):
    """p: dict，date_from/date_to 為 YYYY-MM-DD，兩天都算；dows 為 0=週日 的清單或 None。"""
    if p.get("ended_at"):
        return False
    d = when.strftime("%Y-%m-%d")
    if d < p["date_from"] or d > p["date_to"]:
        return False
    if p.get("dows") and (when.isoweekday() % 7) not in p["dows"]:
        return False
    if p.get("time_start"):
        t = when.strftime("%H:%M")
        if t < p["time_start"] or t >= p["time_end"]:
            return False
    return True


def price_line(line, when, promos):
    """手動改價優先（老闆當場談的價）；沒改價時套進行中期間折扣的最低價。方案、代收不打折。"""
    if line.get("override_price") is not None:
        unit, label = line["override_price"], f"改價：{line.get('override_reason') or ''}"
    else:
        unit, label = line["unit"], None
        if line["kind"] == "sale" and line["category"] in REVENUE_CATS:
            for p in promos:   # 多個折扣不疊加，取最便宜
                if promo_applies(p, line) and promo_active(p, when):
                    price = promo_price(p, line["unit"])
                    if price < unit:
                        unit, label = price, p["name"]
    return {"final": unit, "label": label, "total": unit * line["qty"]}


# ---------- 組合優惠 ----------
# 三種：SET_PERCENT 整組打 N 折、SET_PRICE 整組固定 N 元、PAIR 同價位兩件（第二件打 N 折，0 = 免費＝買一送一）。
# 帳務：進組合的品項照原價記，整單另記一行「組合折扣 −N」；2026-12-20 起折扣也照原價比例攤回各品項（bundle_discount），
# 日結分類營收、Sheet 品項與明細都是折後金額（館方回報：組合折的小豆漿，後台還是原價）。舊單沒攤，日結照舊整筆扣。
# 跟期間折扣比：一件商品只套一種，誰讓客人付得比較少就套誰；改價的品項不參加。一單可套幾次不限。

def _pct(amount, percent):
    return (amount * percent + 50) // 100


def bundle_slot_match(slot, unit):
    if slot.get("scope") == "CATEGORY":
        return unit["category"] == slot.get("category")
    return unit["product_id"] in (slot.get("product_ids") or [])


def _best_application(b, free):
    """在還沒被用掉的單件裡，找這個組合最划算的一次套法。回傳 (省下的錢, 用到的單件, 組合折扣) 或 None。
    省下的錢 = 這幾件原本（套期間折扣後）要付的 − 套組合後要付的。"""
    if b["kind"] == "PAIR":
        slot = b["slots"][0]
        groups = {}
        for u in free:
            if bundle_slot_match(slot, u):
                groups.setdefault(u["unit"], []).append(u)   # 只有同價位（含同品項）能配對
        best = None
        for price, us in groups.items():
            if len(us) < 2:
                continue
            pair = sorted(us, key=lambda u: -u["base"])[:2]
            disc = price - _pct(price, b["percent"])
            saving = sum(u["base"] for u in pair) - (price * 2 - disc)
            if saving > 0 and (best is None or saving > best[0]):
                best = (saving, pair, disc)
        return best
    used, chosen = set(), []
    for slot in b["slots"]:
        cands = [u for u in free if u["uid"] not in used and bundle_slot_match(slot, u)]
        if len(cands) < slot["qty"]:
            return None
        if b["kind"] == "SET_PERCENT":
            cands.sort(key=lambda u: -(u["base"] - _pct(u["unit"], b["percent"])))
        else:
            cands.sort(key=lambda u: -u["base"])
        for u in cands[:slot["qty"]]:
            used.add(u["uid"])
            chosen.append(u)
    orig = sum(u["unit"] for u in chosen)
    cost = _pct(orig, b["percent"]) if b["kind"] == "SET_PERCENT" else min(b["price"], orig)
    saving = sum(u["base"] for u in chosen) - cost
    if saving <= 0 or orig == 0:
        return None
    return (saving, chosen, orig - cost)


def price_cart(lines, when, promos, bundles):
    """整台購物車計價。先逐項算期間折扣（price_line），再找組合。回傳 (lines, 套用紀錄)。
    每行多出：bundle_qty（幾件進組合）、bundle_label、bundle_discount。進組合的件數照原價算進 total，
    組合折扣整單另計（totals 的 bundle），同時把折扣攤回各品項記在 bundle_discount，報表才看得到折後金額。"""
    priced = []
    for l in lines:
        l = dict(l)
        l.update(price_line(l, when, promos))
        l.update(bundle_qty=0, bundle_label=None, bundle_discount=0)
        priced.append(l)
    active = [b for b in (bundles or []) if promo_active(b, when)]
    apps = []
    if active:
        free = []
        for i, l in enumerate(priced):
            if l["kind"] != "sale" or l["category"] not in REVENUE_CATS or l.get("override_price") is not None:
                continue
            for k in range(l["qty"]):
                free.append({"uid": (i, k), "line": i, "unit": l["unit"], "base": l["final"],
                             "product_id": l.get("product_id"), "category": l["category"]})
        while True:
            best = None
            for b in active:
                r = _best_application(b, free)
                if r and (best is None or r[0] > best[1][0]):
                    best = (b, r)
            if not best:
                break
            b, (saving, chosen, disc) = best
            ids = {u["uid"] for u in chosen}
            free = [u for u in free if u["uid"] not in ids]
            for u in chosen:
                l = priced[u["line"]]
                l["bundle_qty"] += 1
                names = [x for x in (l["bundle_label"] or "").split("、") if x]
                if b["name"] not in names:
                    l["bundle_label"] = "、".join(names + [b["name"]])
            for u, share in zip(chosen, allocate(disc, [u["unit"] for u in chosen])):
                priced[u["line"]]["bundle_discount"] += share
            apps.append({"bundle_id": b["id"], "name": b["name"], "discount": disc})
        for l in priced:
            if l["bundle_qty"]:
                # 進組合的件數用原價計（折扣另列），其餘件數用期間折扣後的單價
                l["total"] = l["final"] * (l["qty"] - l["bundle_qty"]) + l["unit"] * l["bundle_qty"]
                if l["bundle_qty"] == l["qty"]:
                    l["final"], l["label"] = l["unit"], None
    merged = {}
    for a in apps:
        m = merged.setdefault(a["bundle_id"], {"bundle_id": a["bundle_id"], "name": a["name"], "times": 0, "discount": 0})
        m["times"] += 1
        m["discount"] += a["discount"]
    return priced, list(merged.values())


def allocate(amount, weights):
    """把 amount 照 weights（原價）比例拆成整數，尾差給權重最大的那一份。"""
    total = sum(weights)
    if not total:
        return [0] * len(weights)
    shares = [amount * w // total for w in weights]
    shares[max(range(len(weights)), key=lambda i: weights[i])] += amount - sum(shares)
    return shares


def net_line(l):
    """報表用：扣掉攤回來的組合折扣後的小計與單價（單價除不盡留一位小數）。"""
    total = l["total"] if l.get("total") is not None else l["unit"] * l["qty"]
    net = total - (l.get("bundle_discount") or 0)
    unit = l["final"] if l.get("final") is not None else l["unit"]
    if l.get("bundle_discount") and l["qty"]:
        unit = net // l["qty"] if net % l["qty"] == 0 else round(net / l["qty"], 1)
    return net, unit


def bundle_total(apps):
    return sum(a["discount"] for a in apps or [])


def is_activity(line):
    """活動費（自訂金額）：跟暢打同屬「活動」分類，但沒有商品主檔，用 line_key 分辨。"""
    return str(line.get("line_key") or "").startswith("act:")


def totals(priced_lines, manual=0, parking=0, bundle=0):
    """順序：品項價格（含改價、期間折扣）→ 組合折扣 → 手動折抵 → 加上停車費代收。
    手動折抵不得超過飲料、商品、場租扣掉組合折扣後的金額；停車費是幫停車場代收，不能折、也不受上限影響。"""
    gross = sum(l["total"] for l in priced_lines)
    eligible = sum(l["total"] for l in priced_lines if l["kind"] == "sale" and l["category"] in REVENUE_CATS) - bundle
    parking = parking_amount(parking)
    return {"gross": gross, "bundle": bundle, "eligible": eligible, "manual": manual, "parking": parking,
            "total": gross - bundle - manual + parking, "over_limit": manual > eligible}


def coin_amount(coin):
    """投幣機：日結填的是次數（電燈、冷氣），一次 50 元。"""
    return sum(int(v.get("light", 0) or 0) + int(v.get("ac", 0) or 0) for v in coin.values()) * COIN_UNIT


def day_summary(done_txs, day, expenses_total, cash_expenses=None):
    """日結全部從已完成交易推回去，欄位照館方「每日結帳月報表」。
    投幣機、娃娃機的錢不進抽屜，算使用營收，但不算實際收款與應有現金。
    停車費、穿線應付教練的錢是代收：進抽屜、算實際收款，不算館方營收。"""
    s = dict(court_general=0, plan_use=0, drink=0, goods=0, plan=0, agency=0, event=0, activity=0, stringer=0, stringing=0, stringing_house=0, parking=0, manual=0,
             cash_tx=0, noncash_tx=0, override_discount=0, bundle=0)
    keys = {"court": "court_general", "drink": "drink", "goods": "goods", "plan": "plan", "agency": "agency", "event": "event"}
    for t in done_txs:
        for l in t["lines"]:
            if l["kind"] == "planuse":
                s["plan_use"] += l["value"] * l["qty"]
                continue
            passed = pass_through(l)
            s["stringer"] += passed
            s["activity" if is_activity(l) else keys[l["category"]]] += net_line(l)[0] - passed   # 組合折扣已攤回品項，分類營收是折後金額
            if l.get("override_price") is not None:
                s["override_discount"] += (l["unit"] - l["override_price"]) * l["qty"]
        split = stringing_split(t["lines"])
        s["stringing"] += split["total"]                      # 穿線收款總額；館方留的那份已經在 agency 裡，只列出來不重複加
        s["stringing_house"] += split["house"]
        s["parking"] += t["parking_amount"]
        # 組合折扣：已攤回品項的部分在分類裡扣過了；這裡只扣沒攤到的（2026-12-20 以前的舊單）
        s["bundle"] += (t.get("bundle_amount") or 0) - sum(l.get("bundle_discount") or 0 for l in t["lines"])
        s["manual"] += t["manual_amount"]
        if t["method"] == "現金":
            s["cash_tx"] += t["total"]
        elif t["total"] > 0:
            s["noncash_tx"] += t["total"]
    s["coin"] = coin_amount(day["coin"])
    s["claw"], s["other"], s["bank"] = day["claw"], day["other"], day["bank"]
    s["other_total"] = s["other"] + s["event"] + s["activity"]   # 館方「活動／其他收入」＝手填＋暢打條碼＋活動費
    s["expenses"] = expenses_total                            # 支出合計（全部付款方式）
    s["cash_expenses"] = expenses_total if cash_expenses is None else cash_expenses   # 只有現金支出從抽屜拿
    s["usage"] = (s["court_general"] + s["plan_use"] + s["coin"] + s["drink"] + s["goods"] + s["other_total"] + s["claw"]
                  - s["manual"] - s["bundle"])
    s["machine"] = s["coin"] + s["claw"]                     # 收走、不進抽屜
    s["cash_in"] = s["cash_tx"] + s["other"]                 # 今日現金收款（進抽屜）
    s["actual"] = s["cash_in"] + s["noncash_tx"]             # 館方：實際收款＝現金收款＋非現金收款，不含投幣機
    s["expected"] = day["float"] + s["cash_in"] - s["cash_expenses"] - s["bank"]
    s["counted"] = sum(d * int(day["denoms"].get(str(d), 0) or 0) for d in DENOMS)
    s["diff"] = s["counted"] - s["expected"]
    # 對帳：使用營收扣掉方案使用、投幣機、娃娃機，加上預收、代收、應付教練、停車代收，應等於實際收款
    s["reconcile"] = (s["usage"] - s["plan_use"] - s["machine"] + s["plan"] + s["agency"] + s["stringer"] + s["parking"])
    return s
