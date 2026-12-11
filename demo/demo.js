// GitHub Pages 展示版：沒有伺服器，改在瀏覽器裡用 Pyodide 跑 server/ 的 Python 程式。
// 這支要在 common.js 之前載入：它把頁面對 /api/* 的 fetch 攔下來交給 demo/pyapi.py。
// 資料庫存在這台瀏覽器的 IndexedDB，訪客之間互不影響；按「重設展示資料」就回到初始狀態。
(function () {
  window.POS_DEMO = true;   // 頁面用這個判斷要不要顯示「展示版不同步」之類的說明
  const PYODIDE = 'https://cdn.jsdelivr.net/pyodide/v0.27.7/full/';
  const BASE = new URL('./', document.currentScript.src.replace(/demo\/demo\.js.*$/, '')).href;
  const DB_NAME = 'courtpos-demo', STORE = 'kv', KEY = 'pos-db', TOKEN = 'courtpos-demo-token';

  // ---------- IndexedDB：只存一份資料庫檔 ----------
  function idb() {
    return new Promise((ok, bad) => {
      const r = indexedDB.open(DB_NAME, 1);
      r.onupgradeneeded = () => r.result.createObjectStore(STORE);
      r.onsuccess = () => ok(r.result); r.onerror = () => bad(r.error);
    });
  }
  async function idbDo(mode, fn) {
    const d = await idb();
    return new Promise((ok, bad) => {
      const t = d.transaction(STORE, mode), req = fn(t.objectStore(STORE));
      t.oncomplete = () => ok(req && req.result); t.onerror = () => bad(t.error);
    });
  }
  const load = () => idbDo('readonly', s => s.get(KEY));
  const save = bytes => idbDo('readwrite', s => s.put(bytes, KEY));
  const wipe = () => idbDo('readwrite', s => s.delete(KEY));

  // ---------- 啟動畫面（第一次要下載約 10 MB，之後瀏覽器會快取） ----------
  const cover = document.createElement('div');
  cover.style.cssText = 'position:fixed;inset:0;z-index:9999;display:flex;align-items:center;justify-content:center;' +
    'background:rgba(255,255,255,.92);font:16px/1.6 system-ui,sans-serif;color:#333;text-align:center;padding:24px';
  cover.innerHTML = '<div><div style="font-size:20px;font-weight:600">正在啟動展示版…</div>' +
    '<div style="color:#777">第一次開啟要下載執行環境，約需十幾秒；之後換頁會快很多。</div></div>';
  const showCover = setTimeout(() => document.documentElement.appendChild(cover), 300);

  let api, py;
  const ready = (async () => {
    await new Promise((ok, bad) => {
      const s = document.createElement('script');
      s.src = PYODIDE + 'pyodide.js'; s.onload = ok; s.onerror = () => bad(new Error('下載執行環境失敗，請檢查網路後重新整理'));
      document.head.appendChild(s);
    });
    py = await loadPyodide({ indexURL: PYODIDE });
    await py.loadPackage(['sqlite3', 'hashlib']);
    const files = await (await fetch(BASE + 'py/files.json')).json();
    await Promise.all(files.map(async f => {
      const text = await (await fetch(BASE + 'py/' + f)).text();
      py.FS.mkdirTree('/app/' + f.split('/').slice(0, -1).join('/'));
      py.FS.writeFile('/app/' + f, text);
    }));
    py.runPython('import sys; sys.path.insert(0, "/app")');
    api = py.pyimport('demo.pyapi');
    const saved = await load().catch(() => null);
    api.boot(saved ? py.toPy(saved) : null);
    if (!saved) await persist();
  })();
  ready.then(() => { clearTimeout(showCover); cover.remove(); }, e => {
    clearTimeout(showCover);
    cover.querySelector('div').innerHTML = '<div style="font-size:20px;font-weight:600">展示版啟動失敗</div><div>' + e.message + '</div>';
    document.documentElement.appendChild(cover);
  });

  async function persist() {
    const p = api.dump(); const bytes = p.toJs(); p.destroy();
    await save(bytes);
  }

  // ---------- 攔截 /api/* ----------
  const realFetch = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    const url = new URL(typeof input === 'string' ? input : input.url, location.href);
    const at = url.pathname.indexOf('/api/');
    if (at < 0) return realFetch(input, init);
    await ready;
    const method = ((init && init.method) || 'GET').toUpperCase();
    const out = JSON.parse(api.handle(method, url.pathname.slice(at), url.search.slice(1),
      (init && init.body) || '', sessionStorage.getItem(TOKEN) || ''));
    if (out.token) sessionStorage.setItem(TOKEN, out.token);
    if (out.clear) sessionStorage.removeItem(TOKEN);
    if (out.data && typeof out.data.next === 'string' && out.data.next.startsWith('/')) out.data.next = '.' + out.data.next;
    if (method === 'POST' && out.status < 400) await persist();
    return new Response(JSON.stringify(out.data), { status: out.status, headers: { 'Content-Type': 'application/json' } });
  };

  // ---------- 展示版提示條 ----------
  function banner() {
    const bar = document.createElement('div');
    bar.style.cssText = 'background:#fff4d6;border-bottom:1px solid #e8d49a;padding:6px 12px;font:14px/1.5 system-ui,sans-serif;' +
      'display:flex;gap:12px;align-items:center;flex-wrap:wrap;justify-content:center';
    const onLogin = location.pathname.endsWith('login.html');
    bar.innerHTML = '<span><b>展示版</b>：資料只存在你這台瀏覽器（換裝置、無痕視窗或清除瀏覽器資料就會不見）；' +
      'Google Sheet 同步、線上更新、備份在展示版都不會動作。正式版裝在櫃台電腦、搭配條碼掃描槍使用。</span>' +
      (onLogin ? '<span>示範帳號 PIN：示範老闆 <b>1111</b>、示範店長 <b>2222</b>、示範店員 <b>3333</b></span>' : '') +
      '<button type="button" style="font:inherit;padding:2px 10px;cursor:pointer">重設展示資料</button>';
    bar.querySelector('button').onclick = async () => {
      if (!confirm('清掉這台瀏覽器裡的展示資料，回到剛開始的樣子？')) return;
      await wipe(); sessionStorage.removeItem(TOKEN); location.href = BASE + 'login.html';
    };
    document.body.prepend(bar);
  }
  if (document.body) banner(); else document.addEventListener('DOMContentLoaded', banner);
})();
