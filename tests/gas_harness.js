// 在 node 裡實際執行 google-apps-script/Code.gs：用記憶體假的試算表代替 Google 服務。
// 用法：node tests/gas_harness.js <Code.gs 路徑>，從 stdin 讀 JSON 陣列 [{action, data?}, ...]，
// 依序丟進 doPost，最後印出 {results: [...], sheets: {分頁名: 2D 值}}。
// 目的：抓到「語法對、但執行時才會壞」的錯（例如少了變數定義），不是驗證排版。
'use strict';
const fs = require('fs');
const vm = require('vm');

const TOKEN = 'test-token';

function colNum(s) { let n = 0; for (const ch of s) n = n * 26 + (ch.charCodeAt(0) - 64); return n; }
function parseA1(a1, sh) {
  const m = /^([A-Z]*)(\d*)(?::([A-Z]*)(\d*))?$/.exec(a1);
  if (!m) throw new Error('看不懂的範圍 ' + a1);
  const c1 = m[1] ? colNum(m[1]) : 1, r1 = m[2] ? +m[2] : 1;
  const hasEnd = m[3] !== undefined;
  const c2 = hasEnd ? (m[3] ? colNum(m[3]) : sh.getMaxColumns()) : c1;
  const r2 = hasEnd ? (m[4] ? +m[4] : Math.max(sh.getLastRow(), 1)) : r1;
  return [r1, c1, r2 - r1 + 1, c2 - c1 + 1];
}

// 沒實作的排版方法（setBackground、merge…）一律回傳自己，可以一直串下去
const noop = new Proxy({}, { get: (t, k) => (typeof k === 'symbol' ? undefined : function () { return this; }) });
function chain(obj) { Object.setPrototypeOf(obj, noop); return obj; }

class Sheet {
  constructor(ss, name) { this.ss = ss; this.name = name; this.rows = []; this.maxRows = 1000; this.maxCols = 26; this.meta = []; }
  getName() { return this.name; }
  setName(n) { this.name = n; return this; }
  getLastRow() {
    for (let i = this.rows.length - 1; i >= 0; i--) if ((this.rows[i] || []).some(v => v !== '' && v != null)) return i + 1;
    return 0;
  }
  getLastColumn() { return this.rows.reduce((m, r) => { let c = 0; (r || []).forEach((v, i) => { if (v !== '' && v != null) c = i + 1; }); return Math.max(m, c); }, 0); }
  getMaxRows() { return Math.max(this.maxRows, this.rows.length); }
  getMaxColumns() { return Math.max(this.maxCols, this.getLastColumn()); }
  insertRowsAfter(_, n) { this.maxRows += n; return this; }
  insertColumnsAfter(_, n) { this.maxCols += n; return this; }
  get(r, c) { const v = (this.rows[r - 1] || [])[c - 1]; return v == null ? '' : v; }
  set(r, c, v) { while (this.rows.length < r) this.rows.push([]); const row = this.rows[r - 1]; while (row.length < c) row.push(''); row[c - 1] = v; }
  appendRow(v) { this.maxCols = Math.max(this.maxCols, v.length); const r = this.getLastRow() + 1; v.forEach((x, i) => this.set(r, i + 1, x)); return this; }
  deleteRow(r) { this.rows.splice(r - 1, 1); return this; }
  getRange(a, b, c, d) {
    const [r, col, nr, nc] = typeof a === 'string' ? parseA1(a, this) : [a, b, c || 1, d || 1];
    if (col + nc - 1 > this.getMaxColumns()) throw new Error('範圍超出工作表的欄數（' + this.name + '）');   // Google 也會這樣報錯
    return new Range(this, r, col, nr, nc);
  }
  getDataRange() { return this.getRange(1, 1, Math.max(this.getLastRow(), 1), Math.max(this.getLastColumn(), 1)); }
  clear() { this.rows = []; return this; }
  getDeveloperMetadata() { return this.meta; }
  addDeveloperMetadata(k, v) { this.meta.push({ getKey: () => k, getValue: () => v }); return this; }
  copyTo(ss) { const s = ss.insertSheet(this.name + ' 的副本'); s.rows = this.rows.map(r => r.slice()); return s; }
}
Object.setPrototypeOf(Sheet.prototype, noop);

class Range {
  constructor(sh, r, c, nr, nc) { Object.assign(this, { sh, r, c, nr, nc }); }
  getValues() { const out = []; for (let i = 0; i < this.nr; i++) { const row = []; for (let j = 0; j < this.nc; j++) row.push(this.sh.get(this.r + i, this.c + j)); out.push(row); } return out; }
  getValue() { return this.sh.get(this.r, this.c); }
  setValues(v) {
    if (v.length !== this.nr || v.some(row => row.length !== this.nc)) throw new Error(`setValues 大小不合：範圍 ${this.nr}x${this.nc}，資料 ${v.length}x${(v[0] || []).length}`);
    v.forEach((row, i) => row.forEach((x, j) => this.sh.set(this.r + i, this.c + j, x)));
    return this;
  }
  getFormulas() { return this.getValues().map(r => r.map(v => (String(v)[0] === '=' ? v : ''))); }
  getFormula() { return this.getFormulas()[0][0]; }
  setFormula(x) { return this.setValue(x); }
  setValue(x) { this.sh.set(this.r, this.c, x); return this; }
  getRow() { return this.r; }
  createTextFinder(text) {
    const self = this;
    return chain({
      matchEntireCell() { return this; },
      findAll() {
        const hits = [];
        for (let i = 0; i < self.nr; i++) for (let j = 0; j < self.nc; j++)
          if (String(self.sh.get(self.r + i, self.c + j)) === text) hits.push({ getRow: () => self.r + i });
        return hits;
      },
    });
  }
}
Object.setPrototypeOf(Range.prototype, noop);

class Spreadsheet {
  constructor(name) { this.name = name; this.sheets = [new Sheet(this, '工作表1')]; }
  getName() { return this.name; }
  getUrl() { return 'https://docs.google.com/spreadsheets/d/fake/edit'; }
  getId() { return 'fake'; }
  getSheets() { return this.sheets.slice(); }
  getSheetByName(n) { return this.sheets.find(s => s.name === n) || null; }
  insertSheet(n, i) {
    if (this.getSheetByName(n)) throw new Error('已有同名分頁 ' + n);
    const s = new Sheet(this, n);
    if (i == null) this.sheets.push(s); else this.sheets.splice(i, 0, s);
    return s;
  }
  deleteSheet(s) { this.sheets = this.sheets.filter(x => x !== s); }
  setActiveSheet(s) { return s; }
  getEditors() { return []; }
}
Object.setPrototypeOf(Spreadsheet.prototype, noop);

const ss = new Spreadsheet('測試表');
if (process.argv[3]) JSON.parse(fs.readFileSync(process.argv[3], 'utf8')).forEach(x => {   // 先放好的舊分頁 [{name, rows}]，欄數剛好用滿
  const s = ss.insertSheet(x.name); s.rows = x.rows; s.maxCols = x.rows[0].length;
});
const pad = n => String(n).padStart(2, '0');
const sandbox = {
  console,
  PropertiesService: { getScriptProperties: () => ({ getProperty: k => (k === 'POS_TOKEN' ? TOKEN : null) }) },
  SpreadsheetApp: { openByUrl: () => ss, create: n => new Spreadsheet(n), flush() {} },
  LockService: { getScriptLock: () => ({ waitLock() {}, releaseLock() {} }) },
  ScriptApp: { getScriptId: () => 'fake-script-id' },
  ContentService: { MimeType: { JSON: 'json' }, createTextOutput: s => ({ setMimeType() { return this; }, text: s }) },
  Utilities: {
    formatDate: (d, tz, fmt) => fmt.replace('yyyy', d.getFullYear()).replace('MM', pad(d.getMonth() + 1)).replace('dd', pad(d.getDate()))
      .replace('HH', pad(d.getHours())).replace('mm', pad(d.getMinutes())).replace('ss', pad(d.getSeconds())),
  },
  Session: { getEffectiveUser: () => ({ getEmail: () => 'me@example.com' }) },
  DriveApp: { getFileById: () => chain({}) },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox, { filename: 'Code.gs' });

const calls = JSON.parse(fs.readFileSync(0, 'utf8'));
const results = calls.map(c => {
  const body = Object.assign({ token: TOKEN, sheetUrl: 'https://docs.google.com/spreadsheets/d/fake/edit' }, c);
  return JSON.parse(sandbox.doPost({ postData: { contents: JSON.stringify(body) } }).text);
});
const sheets = {};
ss.sheets.forEach(s => { sheets[s.name] = s.rows; });
process.stdout.write(JSON.stringify({ results, sheets }));
