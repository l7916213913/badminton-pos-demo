// 每一頁共用：呼叫後端、金額格式、頁首導覽、提示訊息、提示音、條碼圖、小計算機、面額清點、新手教學。
window.POS = (function () {
  const P = {};
  P.CATS = { drink: '飲料食品', goods: '商品', court: '場租', event: '活動／暢打', plan: '方案（預收）', agency: '代收' };
  P.CAT_NAMES = P.CATS;
  P.DENOMS = [1000, 500, 100, 50, 10, 5, 1];
  P.money = n => (n < 0 ? '−' : '') + 'NT$' + Math.abs(Math.round(n || 0)).toLocaleString('zh-TW');
  P.esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  P.$ = s => document.querySelector(s);
  P.time = s => (s || '').slice(11, 16);
  P.dateTime = s => s ? s.slice(5, 16).replace('-', '/') : '';

  P.api = async function (path, body) {
    const res = await fetch(path, body === undefined ? { cache: 'no-store' } : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && !location.pathname.endsWith('login.html') && !path.startsWith('/api/login')) {
      location.href = '/login.html'; throw new Error('請先登入');
    }
    if (!res.ok) { const err = new Error(data.error || '操作失敗'); err.code = data.code; err.status = res.status; throw err; }
    return data;
  };

  P.toast = function (text, bad) {
    let t = document.getElementById('toast');
    if (!t) { t = document.createElement('div'); t.id = 'toast'; t.setAttribute('role', 'status'); document.body.appendChild(t); }
    t.textContent = text; t.className = 'toast' + (bad ? ' bad' : ''); t.hidden = false;
    clearTimeout(P.toast._t); P.toast._t = setTimeout(() => { t.hidden = true; }, bad ? 5000 : 3000);
  };

  // 包住會改資料的動作：失敗就提示，成功回傳結果
  P.run = async function (fn) {
    try { return await fn(); } catch (e) { P.toast(e.message, true); P.sound('error'); return null; }
  };

  P.can = perm => !!(P.me && P.me.perms.includes(perm));

  // ---------- 提示音（web/sounds/ 裡的 wav，可以直接換成別的音效檔） ----------
  const sounds = {};
  P.sound = function (kind) {
    try {
      const vol = P.me ? P.me.scan_volume / 100 : 0.7;
      if (!vol) return;
      if (!sounds[kind]) sounds[kind] = new Audio(`/sounds/${kind}.wav`);
      const a = sounds[kind].cloneNode(); a.volume = Math.min(1, vol); a.play().catch(() => {});
    } catch (e) { /* 沒有音效裝置也不影響結帳 */ }
  };

  // ---------- EAN-13 條碼圖（在本機畫，不需要網路） ----------
  const L = ['0001101', '0011001', '0010011', '0111101', '0100011', '0110001', '0101111', '0111011', '0110111', '0001011'];
  const G = ['0100111', '0110011', '0011011', '0100001', '0011101', '0111001', '0000101', '0010001', '0001001', '0010111'];
  const R = L.map(s => s.replace(/./g, c => (c === '0' ? '1' : '0')));
  const PARITY = ['LLLLLL', 'LLGLGG', 'LLGGLG', 'LLGGGL', 'LGLLGG', 'LGGLLG', 'LGGGLL', 'LGLGLG', 'LGLGGL', 'LGGLGL'];
  P.ean13svg = function (code) {
    if (!/^\d{13}$/.test(code)) return `<div class="num" style="font-size:18px;padding:12px">${P.esc(code)}</div>`;
    const d = code.split('').map(Number);
    let bits = '101';
    for (let i = 1; i <= 6; i++) bits += (PARITY[d[0]][i - 1] === 'L' ? L : G)[d[i]];
    bits += '01010';
    for (let i = 7; i <= 12; i++) bits += R[d[i]];
    bits += '101';
    // 每個模組 2 單位寬、條高 52：條碼是橫向長條，掃描槍比較好對準
    const m = 2, q = 11, w = (bits.length + q * 2) * m, h = 52, th = 14;
    let bars = '';
    for (let i = 0; i < bits.length; i++) {
      if (bits[i] !== '1') continue;
      const guard = i < 3 || (i >= 45 && i < 50) || i >= 92;
      bars += `<rect x="${(q + i) * m}" y="0" width="${m}" height="${guard ? h + 6 : h}"/>`;
    }
    // 數字逐字對齊：左半 6 位在第 3–44 模組、右半 6 位在第 50–91 模組，每位 7 模組
    let text = `<text x="${(q - 5) * m}" y="${h + th}">${d[0]}</text>`;
    for (let i = 1; i <= 12; i++) {
      const start = i <= 6 ? 3 + (i - 1) * 7 : 50 + (i - 7) * 7;
      text += `<text x="${(q + start + 3.5) * m}" y="${h + th}">${d[i]}</text>`;
    }
    return `<svg viewBox="0 0 ${w} ${h + th + 4}" role="img" aria-label="條碼 ${code}" xmlns="http://www.w3.org/2000/svg">
      <rect width="${w}" height="${h + th + 4}" fill="#fff"/><g fill="#000">${bars}</g>
      <g font-family="Consolas,monospace" font-size="15" text-anchor="middle" fill="#000">${text}</g></svg>`;
  };

  // ---------- 對話框 ----------
  P.modal = function (html, opts) {
    const back = document.createElement('div');
    back.className = 'backdrop';
    back.innerHTML = `<section class="dialog ${opts && opts.wide ? 'wide' : ''}" role="dialog" aria-modal="true">${html}</section>`;
    document.body.appendChild(back);
    const close = () => { back.remove(); if (opts && opts.onClose) opts.onClose(); };
    back.addEventListener('mousedown', e => { if (e.target === back && !(opts && opts.sticky)) close(); });
    back.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
    const first = back.querySelector('[autofocus]') || back.querySelector('input,button');
    if (first) setTimeout(() => first.focus(), 0);
    return { el: back, close };
  };

  // ---------- 小計算機（手動折抵用）：只認數字與 + − × ÷，不用 eval ----------
  function evaluate(expr) {
    const s = expr.replace(/×/g, '*').replace(/÷/g, '/').replace(/−/g, '-').replace(/\s/g, '');
    if (!s) return 0;
    if (!/^[\d+\-*/.]+$/.test(s)) throw new Error('只能用數字與 + − × ÷');
    let i = 0;
    const num = () => { const m = /^\d+(\.\d+)?/.exec(s.slice(i)); if (!m) throw new Error('算式不完整'); i += m[0].length; return parseFloat(m[0]); };
    const factor = () => { if (s[i] === '-') { i++; return -factor(); } return num(); };
    const term = () => { let v = factor(); while (s[i] === '*' || s[i] === '/') { const op = s[i++]; const r = factor(); if (op === '/' && r === 0) throw new Error('不能除以 0'); v = op === '*' ? v * r : v / r; } return v; };
    const exprFn = () => { let v = term(); while (s[i] === '+' || s[i] === '-') { const op = s[i++]; const r = term(); v = op === '+' ? v + r : v - r; } return v; };
    const v = exprFn();
    if (i !== s.length) throw new Error('算式不完整');
    return v;
  }
  P.evaluate = evaluate;

  // opts.base 有給時是「應付金額」模式：輸入議價後客人要付多少，系統用 base − 應付 算出折抵金額。
  // 計算機本身是完整的輔助計算機（含小數點），按 = 可以先算出結果再繼續算；套用時四捨五入到元。
  P.calculator = function (opts) {
    return new Promise(resolve => {
      const payMode = opts.base != null;
      let expr = opts.initial != null && opts.initial !== '' ? String(opts.initial) : '';
      let reason = opts.reason || '';
      const reasons = opts.reasons || ['預約已付', '會員價', '其他'];
      const keys = ['C', '⌫', '÷', '×', '7', '8', '9', '−', '4', '5', '6', '+', '1', '2', '3', '.', '0', '00', '='];
      const m = P.modal(`<h2>${P.esc(opts.title || '手動折抵')}</h2>
        <p class="small muted">${P.esc(opts.hint || '')}</p>
        ${payMode ? `<div class="tot"><span>原本應收</span><span class="num">${P.money(opts.base)}</span></div><p class="small" style="margin:4px 0"><b>輸入議價後客人要付的金額：</b></p>` : ''}
        <div class="calc-expr" id="calcExpr"></div><div class="calc-display" id="calcOut" aria-live="polite">0</div>
        ${payMode ? '<div class="tot big" style="margin-top:6px"><span>折抵</span><span class="num" id="calcOff">—</span></div>' : ''}
        <div class="calc-keys">${keys.map(k => `<button type="button" data-k="${k}" class="${/[÷×−+]/.test(k) ? 'op' : ''}" ${k === '=' ? 'style="grid-column:span 2"' : ''}>${k}</button>`).join('')}</div>
        <div class="field" style="margin-top:12px">折抵原因（可以不填）
          <div class="seg">${reasons.map(r => `<button type="button" data-reason="${P.esc(r)}" aria-pressed="${reason === r}">${P.esc(r)}</button>`).join('')}</div>
          <input id="calcReason" value="${P.esc(reason)}" placeholder="或自己寫原因" maxlength="60"></div>
        <div class="actions">${opts.allowClear ? '<button type="button" class="danger" data-clear>取消折抵</button>' : ''}
          <button type="button" data-cancel>不要</button><button type="button" class="primary" data-apply>套用</button></div>`, { sticky: true, onClose: () => resolve(null) });
      const out = m.el.querySelector('#calcOut'), exprEl = m.el.querySelector('#calcExpr'), offEl = m.el.querySelector('#calcOff');
      const fmt = v => (Number.isInteger(v) ? P.money(v) : 'NT$' + (Math.round(v * 100) / 100).toLocaleString('zh-TW'));
      function show() {
        exprEl.textContent = expr || '';
        try {
          const v = evaluate(expr); out.textContent = fmt(v);
          if (offEl) offEl.textContent = !expr ? '—' : (Math.round(v) > opts.base || v < 0) ? '超過原本應收' : P.money(-(opts.base - Math.round(v)));
        } catch (e) { out.textContent = '…'; if (offEl) offEl.textContent = '—'; }
      }
      function press(k) {
        if (k === 'C') expr = '';
        else if (k === '⌫') expr = expr.slice(0, -1);
        else if (k === '=') { try { const v = evaluate(expr); expr = String(Math.round(v * 100) / 100); } catch (e) { P.toast(e.message, true); } }
        else expr += k;
        show();
      }
      const finish = val => { m.el.remove(); resolve(val); };
      m.el.addEventListener('click', e => {
        const b = e.target.closest('button'); if (!b) return;
        if (b.dataset.k) press(b.dataset.k);
        else if (b.dataset.reason) { reason = b.dataset.reason; m.el.querySelector('#calcReason').value = reason; m.el.querySelectorAll('[data-reason]').forEach(x => x.setAttribute('aria-pressed', String(x === b))); }
        else if ('cancel' in b.dataset) finish(null);
        else if ('clear' in b.dataset) finish({ amount: 0, reason: '' });
        else if ('apply' in b.dataset) {
          let v; try { v = Math.round(evaluate(expr)); } catch (err) { P.toast(err.message, true); return; }
          if (payMode) {
            if (!expr) { P.toast('請輸入客人要付的金額', true); return; }
            if (!(v >= 0) || v > opts.base) { P.toast(`應付金額要在 0 到 ${P.money(opts.base)} 之間`, true); return; }
            v = opts.base - v;
          }
          if (!(v >= 0)) { P.toast('折抵金額不能是負的', true); return; }
          finish({ amount: v, reason: m.el.querySelector('#calcReason').value.trim() });
        }
      });
      m.el.addEventListener('keydown', e => {
        if (e.target.id === 'calcReason') { if (e.key === 'Enter') m.el.querySelector('[data-apply]').click(); return; }
        const map = { '*': '×', '/': '÷', '-': '−', '+': '+', '.': '.', '=': '=', Backspace: '⌫', Delete: 'C' };
        if (/^[0-9]$/.test(e.key)) { press(e.key); e.preventDefault(); }
        else if (map[e.key]) { press(map[e.key]); e.preventDefault(); }
        else if (e.key === 'Enter') { m.el.querySelector('[data-apply]').click(); e.preventDefault(); }
      });
      const dlg = m.el.querySelector('.dialog'); dlg.tabIndex = -1; setTimeout(() => dlg.focus(), 0);
      show();
    });
  };

  // ---------- 面額清點（開帳、日結點鈔共用） ----------
  P.denomEditor = function (el, values, onChange, opts) {
    const v = Object.assign({}, values || {});
    const dis = opts && opts.disabled ? 'disabled' : '';
    const key = el.id || 'den';
    el.innerHTML = `<div class="denom-grid">${P.DENOMS.map(d => `<div class="denom">
        <label for="dn-${key}-${d}"><span>NT$${d}</span><span class="sub" data-sub="${d}"></span></label>
        <input id="dn-${key}-${d}" data-d="${d}" type="number" inputmode="numeric" min="0" step="1" value="${v[d] || 0}" ${dis}>
        <div class="btns"><button type="button" data-step="-1" data-d="${d}" ${dis}>−1</button><button type="button" data-step="1" data-d="${d}" ${dis}>+1</button><button type="button" data-step="5" data-d="${d}" ${dis}>+5</button></div>
      </div>`).join('')}</div>`;
    const total = () => P.DENOMS.reduce((s, d) => s + d * (v[d] || 0), 0);
    const refresh = () => { P.DENOMS.forEach(d => { el.querySelector(`[data-sub="${d}"]`).textContent = P.money(d * (v[d] || 0)); }); if (onChange) onChange(total(), v); };
    el.addEventListener('click', e => {
      const b = e.target.closest('button[data-step]'); if (!b) return;
      const d = b.dataset.d; v[d] = Math.max(0, (v[d] || 0) + Number(b.dataset.step));
      el.querySelector(`input[data-d="${d}"]`).value = v[d]; refresh();
    });
    el.addEventListener('input', e => {
      const t = e.target; if (!t.dataset.d) return;
      const n = parseInt(t.value, 10); v[t.dataset.d] = n >= 0 ? n : 0; refresh();
    });
    refresh();
    return { get: () => Object.fromEntries(P.DENOMS.map(d => [String(d), v[d] || 0])), total };
  };

  // ---------- 新手教學 ----------
  const TUTORIAL_KEY = 'courtpos-tutorial-v1';
  const STEPS = [
    ['先確認值班人員', '右上角是目前登入的人。每筆掃描、改價、收款都記在這個帳號下。換人顧櫃台時，請先「下班登出」，再由下一位登入。'],
    ['先完成今日開帳', '每天第一次登入會先帶到「開帳」。依面額清點抽屜備用金，勾選人工確認後送出，完成後才能結帳。點錯了由有權限的人按「修改開帳」，系統會記下改前改後。'],
    ['掃條碼加入購物車', '先點一下掃碼欄，用掃描槍刷商品、場租、暢打或停車費條碼；完整條碼會自動加入。場租條碼在結帳頁可以直接刷螢幕，也可以印成卡片。掃不到就展開「手動找商品」，可以打中文、也可以按分類找。場地租給別人辦活動時按「活動費」，自己填活動名稱和金額。'],
    ['確認購物車', '數量可以直接改（例如場租刷一次改成 ×3）。單價要讓價請按「改價」並填原因；跟預約系統時數有關的議價按「議價（輸入應付金額）」，直接打客人要付多少，系統自己算折抵。停車費是幫停車場代收，會加進應收；一次結好幾台車，就在「停車費」分頁一台按一下。客人不買了用「整筆取消」，單號會保留。'],
    ['選付款方式並完成', '按「確認」後選付款方式：現金要輸入收到的金額，系統算找零；轉帳、TWQR、LINE Pay 要勾「款項已收到」。發票資訊（載具、統編）在收款區填。'],
  ];
  P.tutorial = function () {
    let i = 0;
    const m = P.modal('<div id="tut"></div>', { onClose: () => { try { localStorage.setItem(TUTORIAL_KEY, 'seen'); } catch (e) { /* 無痕視窗 */ } } });
    const box = m.el.querySelector('#tut');
    function show() {
      box.innerHTML = `<div class="spread small muted"><span>快速教學</span><span class="num">${i + 1} / ${STEPS.length}</span></div>
        <div class="tutorial-dots">${STEPS.map((_, k) => `<span class="${k <= i ? 'on' : ''}"></span>`).join('')}</div>
        <p class="eyebrow green">有人員值班版</p><h2>${STEPS[i][0]}</h2><p>${STEPS[i][1]}</p>
        <div class="actions"><button type="button" data-x>${i === 0 ? '略過' : '關閉'}</button>${i > 0 ? '<button type="button" data-prev>上一步</button>' : ''}
          <button type="button" class="primary" data-next>${i === STEPS.length - 1 ? '開始使用' : '下一步'}</button></div>`;
      box.querySelector('[data-next]').focus();
    }
    box.addEventListener('click', e => {
      const b = e.target.closest('button'); if (!b) return;
      if ('x' in b.dataset) m.close();
      else if ('prev' in b.dataset) { i--; show(); }
      else if ('next' in b.dataset) { if (i === STEPS.length - 1) m.close(); else { i++; show(); } }
    });
    show();
  };

  // ---------- 頁首 ----------
  const NAV = [
    ['checkout.html', '結帳', '▣'], ['cash.html', '開帳', '＄'], ['records.html', '交易紀錄', '≡'], ['day.html', '日結', '▥'],
    // 補開發票（invoice.html）先隱藏：電子發票正式串接後再放回來
    ['feedback.html', '問題回報', '?'],
    ['settings.html', '設定', '⚙', ['MANAGE_PRODUCTS', 'MANAGE_PROMOTIONS', 'MANAGE_SETTINGS', 'MANAGE_USERS']],
  ];
  P.header = async function (opts) {
    opts = opts || {};
    const me = await P.api('/api/me');
    P.me = me;
    const page = location.pathname.split('/').pop() || 'checkout.html';
    const day = me.day, sync = me.sync;
    const syncText = !sync.configured ? 'Sheet 未設定' : sync.pending ? `Sheet 待送 ${sync.pending} 筆` : 'Sheet 已同步';
    const nav = NAV.filter(n => !n[3] || [].concat(n[3]).some(p => me.perms.includes(p)));
    const el = document.getElementById('app-header');
    el.className = 'topbar';
    el.innerHTML = `<div class="topbar-in">
        <a class="brand" href="/checkout.html"><span class="brand-mark" aria-hidden="true">羽</span><span><b>羽球館 POS</b><small>櫃台系統 · 本機</small></span></a>
        <nav class="nav" aria-label="主要功能">${nav.map(([href, label, ic]) => `<a href="/${href}" class="${href === 'cash.html' ? 'nav-cash' : ''}" ${href === page ? 'aria-current="page"' : ''}><span class="ic" aria-hidden="true">${ic}</span>${label}</a>`).join('')}</nav>
        <div class="account">
          <button type="button" class="small" id="btnTutorial">？教學</button>
          <span class="user-chip"><span class="avatar" aria-hidden="true">${P.esc(me.staff.name.slice(0, 1))}</span><span><b>${P.esc(me.staff.name)}</b><small>${P.esc(me.staff.role)}</small></span></span>
          <button type="button" class="small" id="btnLogout">下班登出</button>
        </div></div>
      <div class="status-line">
        <span>營業日 <b class="num">${day.business_date}</b>${day.opened ? `（開帳 ${P.time(day.opened_at)}${day.closed ? `，已日結 ${P.time(day.closed_at)}` : ''}）` : '（尚未開帳）'}</span>
        <span>現在 <span class="num">${P.time(me.now)}</span></span>
        ${me.clock_override ? '<span class="demo-tag" title="設定 → 營業與備份 可改回實際時間">模擬時間</span>' : ''}
        <span class="sync ${sync.configured && !sync.pending ? 'ok' : 'warn'}" title="${P.esc(sync.last_error || '')}">${syncText}</span>
        ${me.backup && me.backup.error ? `<span class="chip red" title="${P.esc(me.backup.error)}">備份有問題</span>` : ''}
        ${me.update ? `<a class="chip" href="/settings.html#update" title="到設定頁決定要不要更新">有新版本 ${P.esc(me.update.latest)}</a>` : ''}
      </div>`;
    document.getElementById('btnLogout').onclick = () => P.run(async () => { await P.api('/api/logout', {}); location.href = '/login.html'; });
    document.getElementById('btnTutorial').onclick = () => P.tutorial();

    // 狀態提醒：忘了日結、還沒開帳
    let banner = document.getElementById('app-banner');
    if (!banner) { banner = document.createElement('div'); banner.id = 'app-banner'; el.insertAdjacentElement('afterend', banner); }
    const notes = [];
    if (day.overdue) notes.push(`<p class="notice bad banner"><b>營業日 ${day.business_date} 還沒日結，已經過了換日時間 ${day.cutoff}。</b>請先到 <a href="/day.html">日結</a> 點鈔並鎖定，再開新的一天。</p>`);
    else if (!day.opened && !day.closed && page !== 'cash.html' && page !== 'settings.html') notes.push(`<p class="notice gold banner"><b>今天還沒開帳。</b>請先到 <a href="/cash.html">開帳</a> 清點備用金，完成後才能結帳。</p>`);
    else if (day.late_open_needed && page !== 'cash.html' && page !== 'settings.html') notes.push(`<p class="notice gold banner"><b>早班已交班，晚班還沒開帳。</b>請先到 <a href="/cash.html">開帳</a> 點錢箱的錢，完成後才能結帳。</p>`);
    banner.innerHTML = notes.join('');
    let seen = true;
    try { seen = !!localStorage.getItem(TUTORIAL_KEY); } catch (e) { seen = true; }
    if (!seen && !opts.noTutorial) setTimeout(P.tutorial, 300);
    return me;
  };
  return P;
})();
