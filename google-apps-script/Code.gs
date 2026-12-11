/**
 * 羽球館 POS → Google Sheet 即時回寫
 *
 * 部署方式見 web/sheet-guide.html（POS 設定頁裡的「設定教學」）。
 * 這支程式用「部署者本人」的身分開啟 POS 送來的 Sheet 網址，
 * 所以只要部署者對那份 Sheet 有「編輯」權限就能寫入，不需要開放「知道連結的人可編輯」。
 * 金鑰放在：專案設定 → 指令碼屬性 → POS_TOKEN（不要寫在程式碼裡）。
 *
 * 自動更新：POS 更新後會用 selfUpdate 把新版 Code.gs 推上來並重新部署（同一個網址）。
 * 需要部署者開啟「Google Apps Script API」，並用新版 appsscript.json 授權過一次。
 * 改了這支程式就把 CODE_VERSION 加 1，POS 才知道 Sheet 上的是舊版。
 */
var CODE_VERSION = 3;
var TX_HEADERS = ['單號', '營業日', '狀態', '完成時間', '付款方式', '應收', '品項小計', '議價折抵', '折扣原因', '停車代收', '會員', '收銀員', '作廢時間', '作廢人', '更新時間', '組合折扣', '套用組合', '作廢原因'];
// POS停車：停車費是幫停車場代收（每小時 30、最多 90），月底整筆繳給停車場。欄位之後照館方停車表再對。
var PARKING_HEADERS = ['單號', '營業日', '完成時間', '停車時數', '停車費', '狀態', '收銀員', '更新時間'];
var LINE_HEADERS = ['單號', '序', '品名', '分類', '類型', '原價', '成交價', '數量', '小計', '套用折扣', '組合名稱'];
// POS日結：對齊館方「羽球館｜每日結帳」底部的每日摘要列（前面多一欄營業日當鍵）
var DAY_BASE_HEADERS = ['營業日', '場租一般', '方案使用', '投幣機', '飲料食品', '商品', '活動其他', '娃娃機', '使用營收', '方案預收', '支出', '實際收款', '存銀行', '現金差額', '備註'];
// 報表範本要的原始數字接在後面（舊欄位位置不變）
var COURTS = ['1', '2', '3', '4', '5', '6', 'A', 'B'];
var DENOMS = [1000, 500, 100, 50, 10, 5, 1];
var DAY_HEADERS = DAY_BASE_HEADERS.concat(['已結帳', '開店零用金', '今日現金收款', '今日非現金收款', '現金支出', '應有現金', '實點現金',
  '議價組合折抵', '活動其他備註', '停車代收', '穿線師傅代收'])
  .concat(COURTS.reduce(function (a, c) { return a.concat([c + '號電燈', c + '號冷氣']); }, []))
  .concat(DENOMS.map(function (d) { return d + '元張數'; }));
var ITEM_HEADERS = ['營業日', '分類', '品名', '單價', '數量', '小計'];
var EXPENSE_HEADERS = ['營業日', '類別', '金額', '付款方式', '備註', '登記人'];
var PARTNER_HEADERS = ['營業日', '合作單位', '時數', '金額'];   // 合作單位包場（營收已含在場租一般）
var FEEDBACK_HEADERS = ['編號', '時間', '類型', '內容', '回報人', '更新時間'];
var STATUS = { DONE: '完成', VOIDED: '已作廢', CANCELLED: '已取消' };
var CATS = { drink: '飲料食品', goods: '商品', court: '場租', plan: '方案（預收）', agency: '代收', event: '活動（暢打）' };

function doPost(e) {
  try {
    var body = JSON.parse(e.postData.contents);
    var token = PropertiesService.getScriptProperties().getProperty('POS_TOKEN');
    if (!token || body.token !== token) return json_({ ok: false, error: '金鑰不正確（請確認指令碼屬性 POS_TOKEN）' });
    var ss = SpreadsheetApp.openByUrl(body.sheetUrl);
    var lock = LockService.getScriptLock();
    lock.waitLock(20000);
    try {
      if (body.action === 'ping') return json_({ ok: true, title: ss.getName() });
      if (body.action === 'info') return json_(info_(ss));
      if (body.action === 'selfUpdate') return json_(selfUpdate_(body.data || {}));
      if (body.action === 'upsertTransaction') { upsertTransaction_(ss, body.data); return json_({ ok: true }); }
      if (body.action === 'upsertDay') { upsertDay_(ss, body.data); return json_({ ok: true }); }
      if (body.action === 'upsertFeedback') { upsertFeedback_(ss, body.data); return json_({ ok: true }); }
      if (body.action === 'buildReport') return json_(buildReport_(ss, body.data || {}));
      return json_({ ok: false, error: '不支援的動作' });
    } finally {
      lock.releaseLock();
    }
  } catch (err) {
    return json_({ ok: false, error: String(err && err.message || err) });
  }
}

// ---------- 自動更新 ----------
var SCRIPT_API = 'https://script.googleapis.com/v1/projects/';

function scriptApi_(method, path, payload) {
  var opt = { method: method, muteHttpExceptions: true, contentType: 'application/json',
              headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() } };
  if (payload) opt.payload = JSON.stringify(payload);
  var res = UrlFetchApp.fetch(SCRIPT_API + ScriptApp.getScriptId() + path, opt);
  var data = JSON.parse(res.getContentText() || '{}');
  if (res.getResponseCode() >= 300) {
    var msg = (data.error && data.error.message) || ('HTTP ' + res.getResponseCode());
    if (/has not been used|is disabled|SERVICE_DISABLED|User has not enabled/i.test(msg)) msg = '還沒開啟 Google Apps Script API';
    else if (/insufficient|scope|PERMISSION_DENIED/i.test(msg)) msg = '權限不足：請貼上新版 appsscript.json 後重新部署並授權';
    throw new Error(msg);
  }
  return data;
}

// POS 用來判斷要不要推新版：版本、能不能自動更新、月報表目前顯示哪個月
function info_(ss) {
  var out = { ok: true, version: CODE_VERSION, scriptId: ScriptApp.getScriptId(), title: ss.getName(), canSelfUpdate: false, reason: '' };
  try { scriptApi_('get', ''); out.canSelfUpdate = true; } catch (err) { out.reason = String(err && err.message || err); }
  var sh = ss.getSheetByName('月總表');
  if (sh && isReport_(sh)) {
    var y = sh.getRange('P2').getValue(), m = sh.getRange('Q2').getValue();
    if (y && m) out.reportMonth = y + '-' + ('0' + m).slice(-2);
  }
  return out;
}

// 換掉自己的程式、建新版本、把 POS 正在用的那個部署指到新版本（網址不變）
function selfUpdate_(data) {
  var files = data.files || [];
  if (!data.deploymentId || !files.some(function (f) { return f.name === 'Code'; }) || !files.some(function (f) { return f.name === 'appsscript'; })) {
    throw new Error('更新資料不完整');
  }
  var scopes = function (src) { return ((JSON.parse(src || '{}').oauthScopes) || []).slice().sort().join(' '); };
  var current = scriptApi_('get', '/content').files || [];
  var oldManifest = current.filter(function (f) { return f.name === 'appsscript'; })[0];
  var newManifest = files.filter(function (f) { return f.name === 'appsscript'; })[0];
  if (!oldManifest || scopes(oldManifest.source) !== scopes(newManifest.source)) {
    throw new Error('新版需要不同的權限，不能自動更新：請照 POS 設定頁的步驟手動貼上並重新授權');
  }
  scriptApi_('put', '/content', { files: files });
  var v = scriptApi_('post', '/versions', { description: 'POS 自動更新 ' + (data.label || '') });
  scriptApi_('put', '/deployments/' + data.deploymentId, { deploymentConfig: {
    scriptId: ScriptApp.getScriptId(), versionNumber: v.versionNumber, manifestFileName: 'appsscript',
    description: 'POS 自動更新 ' + (data.label || '') } });
  return { ok: true, versionNumber: v.versionNumber, from: CODE_VERSION };
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function sheet_(ss, name, headers) {
  var sh = ss.getSheetByName(name) || ss.insertSheet(name);
  if (sh.getLastRow() === 0) {
    sh.appendRow(headers);
    sh.setFrozenRows(1);
    sh.getRange(1, 1, 1, headers.length).setFontWeight('bold');
  } else {
    var current = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0].join('|');
    if (current !== headers.join('|') && sh.getLastColumn() <= headers.length) {
      // 新版欄位只會「改名」或「加在最後面」，位置不變：直接換成新版表頭，舊資料不動
      sh.getRange(1, 1, 1, headers.length).setValues([headers]).setFontWeight('bold');
    }
  }
  return sh;
}

// 依第一欄找出所有相同 key 的列號（由下往上，方便刪除）
function rowsWithKey_(sh, key) {
  var found = sh.getRange('A:A').createTextFinder(String(key)).matchEntireCell(true).findAll();
  return found.map(function (r) { return r.getRow(); }).filter(function (r) { return r > 1; }).sort(function (a, b) { return b - a; });
}

function upsertTransaction_(ss, t) {
  var txSheet = sheet_(ss, 'POS交易', TX_HEADERS);
  var lineSheet = sheet_(ss, 'POS明細', LINE_HEADERS);
  var row = [t.id, t.business_date, STATUS[t.status] || t.status, t.done_at || '', t.method || '', t.total, t.gross,
    t.manual_amount, t.manual_reason ? t.manual_reason + (t.manual_note ? '：' + t.manual_note : '') : '', t.parking_amount,
    t.member_tier ? t.member_tier + ' ' + (t.member_last4 || '') : '', t.staff_name, t.voided_at || '', t.voided_by || '',
    Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss'), t.bundle_amount || 0, bundleNames_(t.bundle_json), t.void_reason || ''];
  var existing = rowsWithKey_(txSheet, t.id);
  if (existing.length) txSheet.getRange(existing[existing.length - 1], 1, 1, row.length).setValues([row]);
  else txSheet.appendRow(row);
  upsertParking_(ss, t);

  rowsWithKey_(lineSheet, t.id).forEach(function (r) { lineSheet.deleteRow(r); });
  var lines = (t.lines || []).map(function (l, i) {
    return [t.id, i + 1, l.name, CATS[l.category] || l.category, l.kind === 'planuse' ? '時數方案使用' : '銷售',
      l.unit, l.final == null ? l.unit : l.final, l.qty, l.total == null ? l.unit * l.qty : l.total,
      (l.label || '') + (l.override_by ? '（' + l.override_by + '）' : ''), l.bundle_label || ''];
  });
  if (lines.length) lineSheet.getRange(lineSheet.getLastRow() + 1, 1, lines.length, LINE_HEADERS.length).setValues(lines);
}

// POS停車：有收停車費的單才寫一列；作廢會更新狀態，取消或改成 0 小時就刪掉
function upsertParking_(ss, t) {
  var sh = ss.getSheetByName('POS停車');
  var has = t.parking_amount && (t.status === 'DONE' || t.status === 'VOIDED');
  if (!sh && !has) return;
  sh = sheet_(ss, 'POS停車', PARKING_HEADERS);
  var existing = rowsWithKey_(sh, t.id);
  if (!has) { existing.forEach(function (r) { sh.deleteRow(r); }); return; }
  var row = [t.id, t.business_date, t.done_at || '', t.parking_hours, t.parking_amount, STATUS[t.status] || t.status, t.staff_name,
    Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss')];
  if (existing.length) sh.getRange(existing[existing.length - 1], 1, 1, row.length).setValues([row]);
  else sh.appendRow(row);
}

// 組合套用紀錄（JSON）→「套餐A ×2、買一送一」
function bundleNames_(raw) {
  if (!raw) return '';
  try {
    return JSON.parse(raw).map(function (a) { return a.name + (a.times > 1 ? ' ×' + a.times : ''); }).join('、');
  } catch (e) { return ''; }
}

function upsertDay_(ss, d) {
  var sh = sheet_(ss, 'POS日結', DAY_HEADERS);
  var s = d.summary;
  // 館方表把球拍代收算在商品裡，所以商品、使用營收都含代收（穿線館方的 50 也在這）；
  // 議價、組合折抵已從使用營收扣掉；停車費、穿線師傅的錢是代收，算在實際收款、不算營收，金額寫在備註
  var off = (s.manual || 0) + (s.bundle || 0);
  var note = [d.note || '', s.event ? '暢打 ' + s.event : '', off ? '含折抵 −' + off + '（議價、組合）' : '',
    s.parking ? '停車代收 ' + s.parking : '', s.stringer ? '穿線師傅代收 ' + s.stringer : '', d.closed ? '' : '尚未結帳'].filter(String).join('；');
  var other = s.other_total != null ? s.other_total : s.other;
  var row = [d.business_date, s.court_general, s.plan_use, s.coin, s.drink, s.goods + s.agency, other, s.claw,
    s.usage + s.agency, s.plan, s.expenses, s.actual, s.bank, s.diff, note];
  var day = d.day || {};
  var coin = day.coin || {}, denoms = day.denoms || {};
  row = row.concat([d.closed ? '是' : '否', day.float || 0, s.cash_in || 0, s.noncash_tx || 0,
    s.cash_expenses != null ? s.cash_expenses : s.expenses, s.expected || 0, s.counted || 0, -off, day.other_note || '',
    s.parking || 0, s.stringer || 0]);
  COURTS.forEach(function (c) { var v = coin[c] || {}; row.push(v.light || 0, v.ac || 0); });
  DENOMS.forEach(function (x) { row.push(denoms[String(x)] || 0); });
  textKeyColumn_(sh);
  var existing = rowsWithKey_(sh, d.business_date);
  if (existing.length) sh.getRange(existing[existing.length - 1], 1, 1, row.length).setValues([row]);
  else sh.getRange(sh.getLastRow() + 1, 1, 1, row.length).setValues([row]);
  // 每日頁要列的品項、支出明細：同一天整批換掉
  replaceByDate_(ss, 'POS日結品項', ITEM_HEADERS, d.business_date, (d.items || []).map(function (i) {
    return [d.business_date, i.category, i.name, i.unit, i.qty, i.amount];
  }));
  replaceByDate_(ss, 'POS支出', EXPENSE_HEADERS, d.business_date, (d.expenses || []).map(function (e) {
    return [d.business_date, e.category, e.amount, e.method || '現金', e.note || '', e.staff_name || ''];
  }));
  replaceByDate_(ss, 'POS包場', PARTNER_HEADERS, d.business_date, (d.partners || []).map(function (x) {
    return [d.business_date, x.partner, x.hours, x.amount];
  }));
}

// 第一欄（營業日）固定成純文字，避免被 Sheet 自動轉成日期，報表公式才比得到
function textKeyColumn_(sh) {
  var last = sh.getLastRow();
  if (last >= 2) {   // 舊資料若已被轉成日期，改回 yyyy-MM-dd 文字
    var rg = sh.getRange(2, 1, last - 1, 1), changed = false;
    var vals = rg.getValues().map(function (r) {
      if (r[0] instanceof Date) { changed = true; return [Utilities.formatDate(r[0], 'Asia/Taipei', 'yyyy-MM-dd')]; }
      return r;
    });
    rg.setNumberFormat('@');
    if (changed) rg.setValues(vals);
  }
  sh.getRange('A:A').setNumberFormat('@');
}

function replaceByDate_(ss, name, headers, date, rows) {
  var sh = sheet_(ss, name, headers);
  textKeyColumn_(sh);
  rowsWithKey_(sh, date).forEach(function (r) { sh.deleteRow(r); });
  if (rows.length) sh.getRange(sh.getLastRow() + 1, 1, rows.length, headers.length).setValues(rows);
}

// 問題回報：新分頁「POS問題回報」，依編號覆寫
function upsertFeedback_(ss, f) {
  var sh = sheet_(ss, 'POS問題回報', FEEDBACK_HEADERS);
  var row = [f.id, f.created_at, f.category, f.message, f.staff_name, Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd HH:mm:ss')];
  var existing = rowsWithKey_(sh, f.id);
  if (existing.length) sh.getRange(existing[existing.length - 1], 1, 1, row.length).setValues([row]);
  else sh.appendRow(row);
}


// ---------- 報表範本：照館方「每日結帳月報表」版面，公式從 POS 分頁抓 ----------
// POS 設定頁按「建立月報表」會呼叫這裡。報表頁只放公式，資料都在 POS日結／POS日結品項／POS支出，
// 所以作廢、更正日結後報表會自己跟著變；要換月份改「月總表」的 B2 就好。
var REPORT_KEY = 'posReport';
var ITEM_ROWS = 17;          // 每日頁品項表：第 5～21 列
var EXPENSE_ROWS = 8;        // 每日頁支出表：第 26～33 列
var REPORT_ITEM_HEADERS = ['表別', '報表品名', '單價', '對應 POS 品名（多個用「、」分隔；空白＝同報表品名）'];
var REPORT_ITEM_DEFAULTS = [
  ['飲料食品', '禾風竹炭水(小)', 10, '禾風竹炭水（小）'], ['飲料食品', '禾風埔里竹炭水(大)', 20, '禾風竹炭水（大）'],
  ['飲料食品', '動元素', 30, ''], ['飲料食品', '水蠻牛', 30, ''], ['飲料食品', '寶礦力', 30, ''], ['飲料食品', '台鹽水', 30, ''],
  ['飲料食品', '冰鎮紅茶/水果茶/芭樂綠', 25, '冰鎮紅茶、水果茶、芭樂綠'], ['飲料食品', '可樂/雪碧/零卡可樂', 20, '可樂、雪碧、零卡可樂'],
  ['飲料食品', '原萃綠茶', 20, ''], ['飲料食品', '魔爪', 60, ''], ['飲料食品', '威德', 40, ''],
  ['飲料食品', '麥香奶茶/紅茶/綠茶', 10, '麥香'], ['飲料食品', '小雞麵', 10, ''], ['飲料食品', '無糖豆漿', 40, ''], ['飲料食品', '有糖豆漿', 40, ''],
  ['商品服務', '勝利比賽級-ACE', 1160, '勝利比賽級 ACE'], ['商品服務', '勝利比賽級-藍蓋', 930, '勝利藍蓋'], ['商品服務', '九火F30', 720, '九火 F30'],
  ['商品服務', 'VOLAR-30', 690, ''], ['商品服務', 'FALOMI', 590, ''], ['商品服務', 'VINA', 590, ''],
  ['商品服務', '握把皮20', 20, '握把皮 20'], ['商品服務', '握把皮30', 30, '握把皮 30'], ['商品服務', '握把皮40', 40, '握把皮 40'],
  ['商品服務', '租羽球拍', 50, ''], ['商品服務', '租匹克球拍', 50, ''], ['商品服務', '球拍代收', 50, ''],
  ['商品服務', '襪子', '', ''], ['商品服務', '毛巾', '', '']
];

function buildReport_(ss, data) {
  var month = String(data.month || Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM'));
  if (!/^\d{4}-\d{2}$/.test(month)) throw new Error('月份格式要像 2026-12');
  var names = ['月總表'];
  for (var n = 1; n <= 31; n++) names.push(n + '日');
  names.forEach(function (name) {
    var sh = ss.getSheetByName(name);
    if (sh && !isReport_(sh)) throw new Error('這份 Sheet 已經有不是 POS 建的「' + name + '」分頁，為了不蓋掉資料先停下來；請改名或刪掉再試');
  });
  [['POS日結', DAY_HEADERS], ['POS日結品項', ITEM_HEADERS], ['POS支出', EXPENSE_HEADERS], ['POS包場', PARTNER_HEADERS]].forEach(function (x) {
    textKeyColumn_(sheet_(ss, x[0], x[1]));
  });
  var cfg = reportItems_(ss);
  var sheets = names.map(function (name, i) { return reportSheet_(ss, name, i); });   // 先全部建好，公式互相參照才不會 #REF
  buildSummary_(sheets[0], month);
  for (var d = 1; d <= 31; d++) buildDay_(sheets[d], d, cfg);
  ss.setActiveSheet(sheets[0]);
  if (!data.editable) return { ok: true, month: month };
  var ed = editableCopy_(ss, month);
  return { ok: true, month: month, editableUrl: ed.getUrl(), editableName: ed.getName() };
}

// 可編輯版：另開一個新檔，把月總表和這個月每天的分頁「只貼上值」（像選擇性貼上→僅值），
// 沒有公式、可以手改。時數方案和會員還沒接進來之前，館方在這份補數字。
// 每按一次就產生一個新檔（檔名有產生時間），舊檔不會被蓋掉，手改的內容不會不見。
function editableCopy_(ss, month) {
  SpreadsheetApp.flush();
  var y = +month.slice(0, 4), m = +month.slice(5, 7), days = new Date(y, m, 0).getDate();
  var stamp = Utilities.formatDate(new Date(), 'Asia/Taipei', 'MM/dd HH:mm');
  var dest = SpreadsheetApp.create(ss.getName() + '｜' + month + ' 月報表 可編輯版（' + stamp + ' 產生）');
  var blank = dest.getSheets()[0];
  var names = ['月總表'];
  for (var n = 1; n <= days; n++) names.push(n + '日');
  names.forEach(function (name) {
    var src = ss.getSheetByName(name);
    var rg = src.getDataRange(), values = rg.getValues();
    var c = src.copyTo(dest).setName(name);
    c.getRange(1, 1, values.length, values[0].length).setValues(values);   // 公式換成當下的值
    c.getDataRange().clearDataValidations();
  });
  dest.deleteSheet(blank);
  var sum = dest.getSheetByName('月總表');
  sum.getRange('C2').setValue('可編輯版：' + stamp + ' 從 POS 月報表產生的數字，可以直接手改；改了不會影響 POS 和原本的月報表。');
  try { ss.getEditors().forEach(function (u) { dest.addEditor(u.getEmail()); }); } catch (e) { }   // 原本能編輯月報表的人也能改這份
  return dest;
}

function isReport_(sh) {
  return sh.getDeveloperMetadata().some(function (m) { return m.getKey() === REPORT_KEY; });
}

function reportSheet_(ss, name, index) {
  var sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name, index);
    sh.addDeveloperMetadata(REPORT_KEY, '1');
  } else {
    sh.getRange(1, 1, sh.getMaxRows(), sh.getMaxColumns()).breakApart();
    sh.clear();
    sh.showColumns(1, sh.getMaxColumns());
  }
  if (sh.getMaxColumns() < 22) sh.insertColumnsAfter(sh.getMaxColumns(), 22 - sh.getMaxColumns());
  if (sh.getMaxRows() < 400) sh.insertRowsAfter(sh.getMaxRows(), 400 - sh.getMaxRows());
  return sh;
}

// 「報表品項」分頁：館方每日頁固定列出的品項，老闆可以自己改（改完再按一次「建立月報表」）
function reportItems_(ss) {
  var sh = ss.getSheetByName('報表品項');
  if (!sh) {
    sh = ss.insertSheet('報表品項');
    sh.getRange(1, 1, 1, REPORT_ITEM_HEADERS.length).setValues([REPORT_ITEM_HEADERS]).setFontWeight('bold');
    sh.getRange(2, 1, REPORT_ITEM_DEFAULTS.length, 4).setValues(REPORT_ITEM_DEFAULTS);
    sh.setFrozenRows(1);
    sh.setColumnWidth(2, 180); sh.setColumnWidth(4, 320);
  }
  var cfg = { '飲料食品': [], '商品服務': [] };
  var last = sh.getLastRow();
  if (last < 2) return cfg;
  sh.getRange(2, 1, last - 1, 4).getValues().forEach(function (r) {
    var table = String(r[0]).trim(), label = String(r[1]).trim();
    if (!cfg[table] || !label || cfg[table].length >= ITEM_ROWS) return;
    var aliases = String(r[3]).split(/[、,，]/).map(function (s) { return s.trim(); }).filter(String);
    cfg[table].push({ label: label, price: r[2] === '' ? '' : Number(r[2]), aliases: aliases.length ? aliases : [label] });
  });
  return cfg;
}

function col_(n) {   // 1 → A
  var s = '';
  while (n > 0) { var m = (n - 1) % 26; s = String.fromCharCode(65 + m) + s; n = Math.floor((n - 1) / 26); }
  return s;
}

function q_(s) { return '"' + String(s).replace(/"/g, '""') + '"'; }

// 從 POS日結 這天那一列取值（$Q$1 是列號；沒有資料就是 0 或空白）
function dv_(header, text) {
  var i = DAY_HEADERS.indexOf(header);
  if (i < 0) throw new Error('POS日結 沒有欄位：' + header);
  var c = col_(i + 1), ref = "INDEX('POS日結'!$" + c + ':$' + c + ',$Q$1)';
  return text ? '=IF($Q$1="","",' + ref + ')' : '=IF($Q$1="",0,N(' + ref + '))';
}

function grid_(rows, cols) {
  var g = [];
  for (var r = 0; r < rows; r++) { var row = []; for (var c = 0; c < cols; c++) row.push(''); g.push(row); }
  return g;
}

function buildDay_(sh, n, cfg) {
  var g = grid_(40, 22);
  function put(a1, v) {
    var m = /^([A-Z]+)(\d+)$/.exec(a1), c = 0;
    for (var i = 0; i < m[1].length; i++) c = c * 26 + (m[1].charCodeAt(i) - 64);
    g[Number(m[2]) - 1][c - 1] = v;
  }
  var y = "'月總表'!$P$2", mo = "'月總表'!$Q$2", dt = 'DATE(' + y + ',' + mo + ',' + n + ')';
  put('P1', '=IFERROR(IF(DAY(' + dt + ')<>' + n + ',"",TEXT(' + dt + ',"yyyy-mm-dd")),"")');
  put('Q1', "=IF($P$1=\"\",\"\",IFERROR(MATCH($P$1,ARRAYFORMULA(TO_TEXT('POS日結'!$A:$A)),0),\"\"))");
  put('R4', '當天品項（自動）');
  put('R5', "=IF($P$1=\"\",\"\",IFERROR(FILTER('POS日結品項'!$B$2:$F,ARRAYFORMULA(TO_TEXT('POS日結品項'!$A$2:$A))=$P$1),\"\"))");
  put('A1', '=' + q_('羽球館｜每日結帳｜' + n + '日') + '&IF($P$1="","（本月沒有這天）","　"&$P$1)');
  put('A3', '飲料／食品'); put('F3', '商品／服務'); put('K3', '收款／現金盤點');
  [0, 1].forEach(function (k) {
    var cols = k ? ['F', 'G', 'H', 'I'] : ['A', 'B', 'C', 'D'];
    put(cols[0] + '4', '品名'); put(cols[1] + '4', '單價'); put(cols[2] + '4', '數量'); put(cols[3] + '4', '小計');
    var table = k ? '商品服務' : '飲料食品', items = cfg[table];
    var all = [];
    items.forEach(function (it) { all = all.concat(it.aliases); });
    var allArr = '{' + (all.length ? all.map(q_).join(';') : '""') + '}';
    var isCat = "($R$5:$R$400=" + q_(table) + ')';   // R～V 欄是當天品項暫存：分類、品名、單價、數量、小計
    items.forEach(function (it, i) {
      var r = 5 + i, arr = '{' + it.aliases.map(q_).join(';') + '}';
      var hit = isCat + '*ISNUMBER(MATCH($S$5:$S$400,' + arr + ',0))';
      put(cols[0] + r, it.label);
      put(cols[2] + r, '=IFERROR(ARRAYFORMULA(SUMPRODUCT(' + hit + ',$U$5:$U$400)),0)');
      put(cols[3] + r, '=IFERROR(ARRAYFORMULA(SUMPRODUCT(' + hit + ',$V$5:$V$400)),0)');
      put(cols[1] + r, it.price === '' ? '=IF(' + cols[2] + r + '=0,"",' + cols[3] + r + '/' + cols[2] + r + ')' : it.price);
    });
    var free = ITEM_ROWS - items.length;
    var others = isCat + '*ISNA(MATCH($S$5:$S$400,' + allArr + ',0))';
    if (free > 0) {
      put(cols[0] + (5 + items.length), '=IFERROR(ARRAY_CONSTRAIN(SORT(FILTER($S$5:$V$400,$R$5:$R$400=' + q_(table) +
        ',ISNA(MATCH($S$5:$S$400,' + allArr + ',0))),4,FALSE),' + free + ',4),"")');
    }
    put(cols[0] + 23, '=IFERROR(ARRAYFORMULA(IF(SUMPRODUCT(' + others + ')>' + Math.max(free, 0) + ',"還有 "&(SUMPRODUCT(' + others + ')-' +
      Math.max(free, 0) + ')&" 項沒列出，見「POS日結品項」","")),"")');
  });
  put('A22', '飲料／食品小計'); put('D22', dv_('飲料食品'));
  put('F22', '商品／服務小計'); put('I22', dv_('商品'));
  // 收款／現金盤點
  put('K4', '面額'); put('L4', '數量'); put('M4', '金額');
  DENOMS.forEach(function (d, i) { var r = 5 + i; put('K' + r, d); put('L' + r, dv_(d + '元張數')); put('M' + r, '=K' + r + '*L' + r); });
  put('K12', '實點現金'); put('M12', '=SUM(M5:M11)');
  put('K14', '收款摘要'); put('L14', '金額');
  put('K15', '開店零用金'); put('L15', dv_('開店零用金'));
  put('K16', '今日現金收款'); put('L16', dv_('今日現金收款'));
  put('K17', '今日非現金收款'); put('L17', dv_('今日非現金收款'));
  put('K18', '今日存銀行'); put('L18', dv_('存銀行'));
  put('K19', '現金支出'); put('L19', dv_('現金支出'));
  put('K20', '應有現金'); put('L20', '=L15+L16-L19-L18');
  put('K21', '現金差額'); put('L21', '=IF(M12=0,"",M12-L20)');
  put('K22', '結帳狀態');
  put('L22', '=IF($Q$1="","尚未結帳",IF(' + dv_('已結帳', true).slice(1) + '<>"是","尚未結帳",IF(L21="","尚未結帳",IF(L21=0,"帳務相符","請確認"))))');
  // 投幣機
  put('A24', '投幣機'); put('A25', '場地'); put('B25', '電燈'); put('C25', '冷氣'); put('D25', '金額');
  COURTS.forEach(function (c, i) {
    var r = 26 + i;
    put('A' + r, c); put('B' + r, dv_(c + '號電燈')); put('C' + r, dv_(c + '號冷氣')); put('D' + r, '=(B' + r + '+C' + r + ')*50');
  });
  put('A34', '投幣機小計'); put('D34', '=SUM(D26:D33)');
  // 場地／活動／其他收入
  put('F24', '場地／活動／其他收入'); put('F25', '項目'); put('G25', '金額'); put('H25', '備註');
  put('F26', '場租－一般收款'); put('G26', dv_('場租一般'));
  put('F27', '場租－時數方案使用'); put('G27', dv_('方案使用'));
  put('F28', '方案銷售（預收）'); put('G28', dv_('方案預收'));
  put('F29', '活動／其他收入'); put('G29', dv_('活動其他')); put('H29', dv_('活動其他備註', true));
  put('F30', '娃娃機收零錢'); put('G30', dv_('娃娃機'));
  put('F31', '議價／組合折抵'); put('G31', dv_('議價組合折抵'));
  put('F33', '使用收入小計'); put('I33', '=G26+G27+G29+G30+G31+G32');
  put('F34', '方案預收'); put('I34', '=G28');
  // 支出
  put('K24', '支出'); put('K25', '類別'); put('L25', '金額'); put('M25', '付款方式'); put('N25', '備註');
  put('K26', "=IF($P$1=\"\",\"\",IFERROR(ARRAY_CONSTRAIN(FILTER('POS支出'!$B$2:$E,ARRAYFORMULA(TO_TEXT('POS支出'!$A$2:$A))=$P$1)," +
    EXPENSE_ROWS + ',4),""))');
  put('K34', '支出合計'); put('L34', dv_('支出'));
  put('K35', "=IF($P$1=\"\",\"\",IF(COUNTIF(ARRAYFORMULA(TO_TEXT('POS支出'!$A$2:$A)),$P$1)>" + EXPENSE_ROWS +
    ',"還有支出沒列出，見「POS支出」",""))');
  // 每日結帳摘要（第 38 列；第 40 列給月總表抓）
  put('A36', '每日結帳摘要');
  ['場租一般', '方案使用', '投幣機', '飲料食品', '商品服務', '活動其他', '娃娃機', '使用營收', '方案預收', '支出', '實際收款', '存銀行', '現金差額', '備註']
    .forEach(function (h, i) { put(col_(i + 1) + '37', h); });
  put('A38', '=G26'); put('B38', '=G27'); put('C38', '=D34'); put('D38', '=D22'); put('E38', '=I22'); put('F38', '=G29'); put('G38', '=G30');
  put('H38', '=SUM(A38:G38)+G31'); put('I38', '=G28'); put('J38', '=L34'); put('K38', '=L16+L17'); put('L38', '=L18'); put('M38', '=L21');
  put('N38', dv_('備註', true));
  for (var c = 1; c <= 14; c++) put(col_(c) + '40', '=' + col_(c) + '38');

  sh.getRange(1, 1, 40, 22).setValues(g);
  // 外觀：照館方表
  ['A1:N1', 'A3:D3', 'F3:I3', 'K3:N3', 'K12:L12', 'A24:D24', 'F24:I24', 'K24:N24', 'A36:N36'].forEach(function (a) { sh.getRange(a).merge(); });
  sh.getRange('A1').setFontSize(14).setFontWeight('bold');
  ['A3:N4', 'A24:N25', 'A36:N37', 'K14:L14', 'A22:I22', 'A34:D34', 'F33:I34', 'K34:L34'].forEach(function (a) { sh.getRange(a).setFontWeight('bold'); });
  ['A3:N3', 'A24:N24', 'A36:N36'].forEach(function (a) { sh.getRange(a).setBackground('#e8f0fe'); });
  sh.getRange('B5:D22').setNumberFormat('#,##0'); sh.getRange('G5:I22').setNumberFormat('#,##0');
  sh.getRange('L5:M22').setNumberFormat('#,##0'); sh.getRange('B26:D34').setNumberFormat('#,##0');
  sh.getRange('G26:I34').setNumberFormat('#,##0'); sh.getRange('L26:L34').setNumberFormat('#,##0');
  sh.getRange('A38:M40').setNumberFormat('#,##0');
  sh.getRange('A23:N23').setFontColor('#c5221f'); sh.getRange('K35').setFontColor('#c5221f');
  sh.setColumnWidth(1, 170); sh.setColumnWidth(6, 170); sh.setColumnWidth(11, 120); sh.setColumnWidth(14, 160);
  sh.hideColumns(16, 7);   // P～V：日期鍵、列號、當天品項暫存
  sh.setFrozenRows(1);
}

var PARTNER_ROWS = 20;       // 月總表合作單位統計：第 39～58 列
function buildSummary_(sh, month) {
  var rows = 38 + PARTNER_ROWS;
  var g = grid_(rows, 17);
  g[0][0] = '羽球館｜月營運總表';
  g[1][0] = '月份'; g[1][2] = '← 改這格（例如 2026-12），1日～31日 會跟著換成那個月';
  g[1][15] = '=IF(ISNUMBER(B2),YEAR(B2),VALUE(LEFT(B2,4)))';
  g[1][16] = '=IF(ISNUMBER(B2),MONTH(B2),VALUE(MID(B2,6,2)))';
  g[2][15] = '=TEXT(DATE(P2,Q2,1),"yyyy-mm")';   // P3：月份鍵（2026-12），給合作單位統計比對營業日開頭
  var heads = ['日期', '場租一般', '時數方案使用', '投幣機', '飲料/食品', '商品/服務', '活動/其他', '娃娃機', '使用營收', '方案預收', '支出', '實際收款', '存銀行', '現金差額'];
  heads.forEach(function (h, i) { g[2][i] = h; });
  for (var n = 1; n <= 31; n++) {
    var r = 3 + n - 1, ref = "'" + n + "日'!";
    g[r][0] = n + '日';
    for (var c = 1; c <= 12; c++) g[r][c] = '=' + ref + col_(c) + '40';
    g[r][13] = '=N(' + ref + 'M40)';
  }
  g[34][0] = '本月合計';
  for (var c2 = 2; c2 <= 14; c2++) g[34][c2 - 1] = '=SUM(' + col_(c2) + '4:' + col_(c2) + '34)';
  g[37][0] = '核心數字'; g[37][1] = '金額';
  [['本月使用營收', '=I35'], ['方案銷售（預收）', '=J35'], ['本月支出', '=K35'], ['本月實際收款', '=L35'], ['本月存銀行', '=M35'], ['現金短溢合計', '=N35']]
    .forEach(function (x, i) { g[38 + i][0] = x[0]; g[38 + i][1] = x[1]; });
  // 合作單位包場：這個月有來包場的單位各一列（時數、金額），資料來自 POS包場 分頁
  var last = 38 + PARTNER_ROWS;
  g[37][3] = '合作單位包場'; g[37][4] = '時數'; g[37][5] = '金額';
  g[38][3] = "=IFERROR(SORT(UNIQUE(FILTER('POS包場'!B2:B,LEFT('POS包場'!A2:A,7)=$P$3))),\"\")";
  g[38][4] = "=ARRAYFORMULA(IF(D39:D" + last + "=\"\",\"\",SUMIFS('POS包場'!C:C,'POS包場'!B:B,D39:D" + last + ",'POS包場'!A:A,$P$3&\"*\")))";
  g[38][5] = "=ARRAYFORMULA(IF(D39:D" + last + "=\"\",\"\",SUMIFS('POS包場'!D:D,'POS包場'!B:B,D39:D" + last + ",'POS包場'!A:A,$P$3&\"*\")))";
  sh.getRange('B2').setNumberFormat('@');
  sh.getRange(1, 1, rows, 17).setValues(g);
  sh.getRange('B2').setValue(month).setBackground('#fff2cc').setFontWeight('bold');
  sh.getRange('A1:N1').merge();
  sh.getRange('A1').setFontSize(14).setFontWeight('bold');
  sh.getRange('A3:N3').setFontWeight('bold').setBackground('#e8f0fe');
  sh.getRange('A35:N35').setFontWeight('bold');
  sh.getRange('A38:F38').setFontWeight('bold');
  sh.getRange('D38:F38').setBackground('#e8f0fe');
  sh.getRange('E39:F' + last).setNumberFormat('#,##0');
  sh.getRange('B4:N35').setNumberFormat('#,##0'); sh.getRange('B39:B44').setNumberFormat('#,##0');
  sh.setColumnWidth(1, 130);
  sh.hideColumns(16, 2);
  sh.setFrozenRows(3);
}
