# 自動測試

80 個測試，分兩級：

| 級別 | 檔案 | 數量 | 範圍 | 沒過的後果 |
| --- | --- | --- | --- | --- |
| **核心** | `tests/test_core.py` | 37 | 算錢、結帳收款、開帳日結、資料庫升級 | **一律不准發版** |
| 其他 | `tests/test_pos.py` | 43 | Google Sheet 回寫、管理功能、線上更新、資料遷移 | 預設不發版；確定不影響算錢時可加 `--allow-other-fail` |

共用的測試資料（建好的資料庫、三位測試人員、假日期）在 `tests/fixtures.py`。測試只用 Python 標準函式庫，不連網路、不碰正式資料庫：每個測試開一個暫存 SQLite，Google Sheet 和 GitHub 都用假的回應代替；Code.gs 用 `tests/gas_harness.js` 在 node 裡配假的試算表執行。

## 怎麼跑

```powershell
py -3 -m unittest tests.test_core          # 只跑核心（約 2 秒）
py -3 -m unittest discover -s tests        # 全部（約 8 秒）
```

`tools/release.py` 發版前自動照這個順序跑：核心 → 其他。核心沒全過就停在那裡，不打包、不上傳。

## 核心（37）

**價格計算**（純函式，`server/pricing.py`）

| 測試 | 確認的事 |
| --- | --- |
| category_and_multi_product_take_cheapest | 同一商品有好幾個折扣時取最便宜的 |
| override_beats_promo | 手動改價優先於特價 |
| parking_is_agency_added_to_total | 停車費是代收：加進應收、不受折抵上限 |
| parse_percent_taiwan_style | 「8 折」「85 折」換算正確 |
| percent_rounds_half_up | 打折後四捨五入到元 |
| plan_and_agency_never_get_promo | 方案、代收不會被打折 |
| promo_end_date_inclusive | 特價結束當天仍有效 |
| promo_in_time_window | 限時特價只在指定星期與時段生效 |
| stringing_pass_through | 穿線：館方 50，其餘歸教練 |

**組合優惠**

| 測試 | 確認的事 |
| --- | --- |
| cheaper_of_promo_and_bundle_wins | 特價與組合二選一，取對客人便宜的 |
| manual_limit_uses_net_amount | 議價上限以扣掉組合後的金額計 |
| override_and_plan_lines_excluded | 改過價、方案品項不套組合 |
| pair_same_price_only | 「兩件一組」只配同價商品 |
| pair_second_item_percent_repeats | 第二件幾折可重複套用 |
| period_and_unlimited_uses | 組合的期間與次數限制 |
| set_needs_every_slot | 套組每項都買齊才成立 |
| set_percent_victor_three_piece | 三件套整組打折 |
| set_price | 套組固定價 |
| bundle_end_to_end_accounting | 組合從結帳到日結入帳整段；折扣攤回品項，舊單照舊整筆扣 |
| promo_bundle_manual_parking_all_add_up | 期間折扣＋組合＋議價＋停車同一單（同一行混兩種折扣）：結帳、交易、日結、Sheet 品項與明細、補開發票金額都一致，作廢歸零 |
| unlock_recomputes_and_end_bundle | 取消鎖定後重算、結束組合 |

**結帳收款**

| 測試 | 確認的事 |
| --- | --- |
| scan_price_and_complete | 掃條碼 → 算價 → 收款找零 |
| complete_twice_charges_once | 確認收款連按兩次只收一次 |
| court_barcode_qty_and_parking_code | 場租條碼、數量、停車條碼 |
| ids_are_continuous_and_cancel_keeps_number | 單號連續，取消的單號保留 |
| manual_discount_with_limit | 議價折抵與上限 |
| override_price_logged | 改價必填原因並留紀錄 |
| parking_is_collected_not_discount | 停車費是代收，不是折扣 |
| stringing_and_free_play | 穿線、暢打、急件的帳 |
| unknown_barcode_then_create_on_the_spot | 不認識的條碼可當場建商品（看權限） |
| void_needs_permission_and_keeps_record | 作廢要權限，紀錄保留 |
| permissions_matrix | 各角色能做與不能做的事 |

**開帳、日結、營業日**

| 測試 | 確認的事 |
| --- | --- |
| must_open_with_confirmation | 沒開帳不能結帳 |
| after_midnight_counts_as_opening_day | 過午夜仍算開帳那天 |
| closed_day_shown_until_cutoff | 日結後到換日時間前不能再收款 |
| day_summary_machines_not_in_drawer | 日結：投幣機、娃娃機的錢不算進抽屜 |

**資料庫升級**

| 測試 | 確認的事 |
| --- | --- |
| old_database_upgrades_without_losing_data | 舊版資料庫升級後資料一筆不少，重跑不出錯 |

## 其他（34）

| 範圍 | 測試 | 確認的事 |
| --- | --- | --- |
| Google Sheet 回寫 | every_finished_tx_queued_for_sheet | 每筆完成的交易都排進待送佇列 |
| | sheet_flush_sends_retries_and_skips_unsupported | 送出、失敗重試、舊版 Sheet 程式先跳過 |
| | late_write_from_timed_out_request_is_corrected | 逾時的舊請求晚到蓋掉新數字時，7 分鐘後自動補送最新內容，只補一次 |
| | day_payload_has_items_and_expenses | 日結資料、建月報表 |
| | partner_hours_in_day_payload | 合作單位包場時數送到 Sheet |
| Sheet 程式版本 | outdated_sheet_shows_manual_steps | 舊版只提示三步手動更新，不自己推程式 |
| | report_rebuilt_once_after_manual_update | 手動更新上來後照原月份重建一次月報表 |
| | up_to_date_does_nothing | 已是最新版不動 |
| | very_old_sheet_without_info | 沒有版本號的舊版也提示更新 |
| | network_failure_is_reported_not_raised | 連不到只回報，不讓 POS 掛掉 |
| | no_sheet_configured | 沒設定 Sheet 時不動作 |
| 停車費多台 | parking_several_cars | 每台最多 90、加總沒有上限、刷條碼加在最後一台、舊單當一台、日結對帳 |
| | parking_report_counts_cars | POS停車 記台數；舊月報表只換數量公式，館方填的不動 |
| 活動費 | activity_fee | 自訂名稱與金額、算活動／其他、不能折、作廢後不算、Sheet 備註 |
| 商品改名與常用 | rename_product | 改名、改價有記錄，舊單保留當時名稱；空白、太長、重複、場租不能改；沒權限不能改 |
| 商品改名與常用 | sold_counts_recent_orders | 「常用」看最近 30 天的單數，作廢不算、買多件只算一次 |
| Sheet 程式實際執行 | stringing_columns | 穿線收款、應付教練、館方服務費寫進 POS交易、POS日結，月總表公式指到對的欄；作廢不算、館方服務費不重複算進商品 |
| | expense_edit_and_delete | 支出打錯可改可刪：自己記的才能改、別人記的要有日結權限，日結後要先解鎖；記操作紀錄、Sheet 跟著更新 |
| | court_rename_to_event_price | 「平日離峰」升級時改名「活動價」，價錢、條碼不變，不重複改 |
| | parking_only_checkout | 只收停車費（沒買東西）也能確認、結帳、找零；空的購物車還是不能確認 |
| | parking_month_report | 停車費月報表：第一次用到那個月就建「停車費 YYYY-MM」，每天一列、公式從 POS停車 算；已存在的分頁不覆寫 |
| | live_day_before_close | 營業中每結一筆、記支出就送當天暫時日結（已結帳＝否），日結後覆寫成定案版、Sheet 同一天只有一列 |
| Sheet 程式實際執行 | old_sheet_gets_new_columns | 舊版留下、欄數剛好用滿的分頁會自己補欄位，舊資料不動 |
| Sheet 程式實際執行 | pos_payloads_write_into_sheet | 用 node 真的跑 Code.gs（假的試算表）：交易、作廢、日結、支出、問題回報寫得進去，重送不重複，月報表建得起來；抓「少了變數定義」這種只有執行才會壞的錯（需要 node） |
| 商品與人員 | delete_only_unused_products_and_staff | 沒用過的才能刪 |
| | deleted_seed_products_do_not_come_back | 刪掉的預設品項不會跑回來 |
| | import_products_all_or_nothing | 匯入有錯整批不匯 |
| | xlsx_import / import_sample_xlsx_passes_check | 讀 Excel、範例檔可匯入 |
| | promotion_percent_and_category_created | 建立折扣的權限與資料 |
| 登入 | wrong_pin_locks_then_unlocks | 連錯 5 次鎖 5 分鐘，時間到解鎖 |
| | correct_pin_resets_count_and_reset_pin_unlocks | 打對歸零、重設 PIN 立即解鎖 |
| 發票 | invoice_fields / invoice_fields_kept_on_transaction | 載具、統編格式與保存 |
| | reissue_preview | 補開發票的權限與預覽 |
| 線上更新 | apply_then_rollback | 更新後可還原 |
| | bad_packages_change_nothing | 壞掉或被改過的更新包什麼都不改 |
| | check_and_header_only_for_admin | 只有老闆、店長、開發者看得到並管理更新 |
| | dev_folder_refuses_apply | 開發資料夾拒絕套用 |
| | token_cleanup / token_from_file_when_setting_empty | 金鑰清理與讀取 |
| | version_compare | 版本號比大小 |
| 遷移與維護 | old_manual_partner_products_migrated | 舊的手建合作單位品項自動轉換 |
| | old_string_names_renamed_once | 線材名稱只改一次、不動手改過的 |
| | backup_local_and_extra_folder | 備份到本機與指定資料夾 |
| | feedback_validation | 問題回報內容檢查 |
| 提示 | court_period_hint | 依時間標亮當下場租費率 |

測試名稱省略了 `test_` 開頭；同一列有兩個名稱的是兩個測試。

## 覆蓋率與關係圖

- `py -3 tools/coverage_report.py`：量測試實際執行到 `server/` 的行數（只用標準函式庫），輸出核心／全部兩欄的表。2026-12-12：核心 49%、全部 72%；`pricing.py` 96%、`db.py` 98%；`app.py`（HTTP 轉接層）0%，靠瀏覽器實測。
- [graph/GRAPH_REPORT.md](graph/GRAPH_REPORT.md)、[graph/graph.html](graph/graph.html)：graphify 從原始碼產生的關係圖與報告，只做程式碼結構分析（AST），沒有用 AI 模型（token 用量 0）；報告裡標 INFERRED 的 1% 關係是工具依程式結構推斷的。重新產生：用公開版的程式碼跑 `/graphify`，把 `graph.html`、`GRAPH_REPORT.md` 複製到這個資料夾。
