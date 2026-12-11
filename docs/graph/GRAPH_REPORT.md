# Graph Report - src  (2026-12-12)

## Corpus Check
- Corpus is ~23,897 words - fits in a single context window. You may not need a graph.

## Summary
- 485 nodes · 1249 edges · 30 communities (16 shown, 14 thin omitted)
- Extraction: 99% EXTRACTED · 1% INFERRED · 0% AMBIGUOUS · INFERRED: 13 edges (avg confidence: 0.87)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- HTTP 伺服器與路由
- 展示版（Pyodide）接線
- 登入、線上更新與 Excel
- 服務層：查詢與畫面資料
- 核心測試：組合優惠計算
- 服務層：結帳與日結動作
- 價格計算
- 服務層：建立與設定
- 購物車與鎖單
- 測試底座與營業日測試
- 營業日與時間
- 核心測試：結帳流程
- 其他測試：線上更新
- 其他測試：維護與遷移
- 其他測試：管理與 Sheet 佇列
- 交易與登入
- Apps Script 權限設定
- 其他測試：Sheet 程式更新
- 提示音產生
- 展示版前端
- 商品建立與匯入
- 核心測試：組合入帳
- 其他測試：日結回寫
- 系統匣
- 前端計算機

## God Nodes (most connected - your core abstractions)
1. `PosError` - 66 edges
2. `tx()` - 50 edges
3. `stamp()` - 30 edges
4. `require()` - 30 edges
5. `log()` - 27 edges
6. `route()` - 23 edges
7. `apply()` - 23 edges
8. `FlowBase` - 19 edges
9. `_is_int()` - 18 edges
10. `get_setting()` - 17 edges

## Surprising Connections (you probably didn't know these)
- `handle()` --uses--> `PosError`  [INFERRED]
  demo/pyapi.py → server/service.py
- `call()` --indirect_call--> `can()`  [INFERRED]
  tests/test_pos.py → server/service.py
- `boot()` --calls--> `connect()`  [EXTRACTED]
  demo/pyapi.py → server/db.py
- `boot()` --calls--> `needs_setup()`  [EXTRACTED]
  demo/pyapi.py → server/service.py
- `_seed()` --calls--> `create_partner()`  [EXTRACTED]
  demo/pyapi.py → server/service.py

## Import Cycles
- None detected.

## Communities (30 total, 14 thin omitted)

### Community 0 - "HTTP 伺服器與路由"
Cohesion: 0.05
Nodes (60): _int(), main(), _q(), route(), backup_dir(), _db_path(), run(), status() (+52 more)

### Community 1 - "展示版（Pyodide）接線"
Cohesion: 0.07
Nodes (14): boot(), handle(), _seed(), Handler, court_barcode(), ean13(), init(), _migrate_partners() (+6 more)

### Community 2 - "登入、線上更新與 Excel"
Cohesion: 0.11
Nodes (13): _check_pin(), _hash_pin(), _new_session(), _safe_extract(), _col(), _number_text(), read_rows(), to_import_text() (+5 more)

### Community 3 - "服務層：查詢與畫面資料"
Cohesion: 0.11
Nodes (22): _bundle_desc(), _bundles(), can(), cart_view(), cash_view(), catalog(), _count_view(), _counts() (+14 more)

### Community 4 - "核心測試：組合優惠計算"
Cohesion: 0.15
Nodes (6): bundle(), line(), slot(), BundlePricingTest, PricingTest, UpgradeTest

### Community 5 - "服務層：結帳與日結動作"
Cohesion: 0.12
Nodes (22): _add_line(), business_date(), cancel_draft(), check_invoice_fields(), close_day(), complete(), create_feedback(), _current_tx() (+14 more)

### Community 6 - "價格計算"
Cohesion: 0.12
Nodes (13): _best_application(), bundle_slot_match(), coin_amount(), day_summary(), parking_amount(), pass_through(), _pct(), price_cart() (+5 more)

### Community 7 - "服務層：建立與設定"
Cohesion: 0.15
Nodes (17): add_expense(), _assert_day_editable(), _check_period(), correct_open(), create_bundle(), create_partner(), create_promotion(), create_staff() (+9 more)

### Community 8 - "購物車與鎖單"
Cohesion: 0.16
Nodes (14): bundle_total(), add_product(), _assert_can_sell(), change_qty(), _check_limit(), _draft(), lock(), _locked() (+6 more)

### Community 9 - "測試底座與營業日測試"
Cohesion: 0.17
Nodes (4): FlowBase, BusinessDayTest, InvoiceTest, PinLockTest

### Community 10 - "營業日與時間"
Cohesion: 0.18
Nodes (12): calendar_date(), _day_row(), day_state(), display_day(), landing_page(), log(), now(), open_day() (+4 more)

### Community 13 - "其他測試：維護與遷移"
Cohesion: 0.14
Nodes (4): CourtPeriodTest, MaintenanceTest, PartnerTest, PricingOtherTest

### Community 15 - "交易與登入"
Cohesion: 0.22
Nodes (7): tx(), end_bundle(), end_promotion(), login(), logout(), unlock(), _verify()

### Community 16 - "Apps Script 權限設定"
Cohesion: 0.22
Nodes (8): dependencies, exceptionLogging, oauthScopes, runtimeVersion, timeZone, webapp, access, executeAs

### Community 21 - "商品建立與匯入"
Cohesion: 0.40
Nodes (4): _assert_not_parking_code(), _check_product(), create_product(), import_products()

### Community 25 - "前端計算機"
Cohesion: 1.00
Nodes (3): evaluate(), press(), show()

## Knowledge Gaps
- **14 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `FlowBase` connect `測試底座與營業日測試` to `展示版（Pyodide）接線`, `核心測試：組合優惠計算`, `核心測試：結帳流程`, `其他測試：線上更新`, `其他測試：維護與遷移`, `其他測試：管理與 Sheet 佇列`, `其他測試：Sheet 程式更新`, `核心測試：組合入帳`, `其他測試：日結回寫`?**
  _High betweenness centrality (0.126) - this node is a cross-community bridge._
- **Are the 3 inferred relationships involving `PosError` (e.g. with `handle()` and `Handler`) actually correct?**
  _`PosError` has 3 INFERRED edges - model-reasoned connections that need verification._
- **Should `HTTP 伺服器與路由` be split into smaller, more focused modules?**
  _Cohesion score 0.05101807366735301 - nodes in this community are weakly interconnected._
- **Why does `PosError` connect `購物車與鎖單` to `HTTP 伺服器與路由`, `展示版（Pyodide）接線`, `登入、線上更新與 Excel`, `服務層：查詢與畫面資料`, `服務層：結帳與日結動作`, `服務層：建立與設定`, `營業日與時間`, `交易與登入`, `商品建立與匯入`?**
  _High betweenness centrality (0.104) - this node is a cross-community bridge._
- **Should `展示版（Pyodide）接線` be split into smaller, more focused modules?**
  _Cohesion score 0.07373737373737374 - nodes in this community are weakly interconnected._
- **Why does `UpdaterTest` connect `其他測試：線上更新` to `測試底座與營業日測試`, `其他測試：維護與遷移`?**
  _High betweenness centrality (0.045) - this node is a cross-community bridge._
- **Should `登入、線上更新與 Excel` be split into smaller, more focused modules?**
  _Cohesion score 0.10752688172043011 - nodes in this community are weakly interconnected._