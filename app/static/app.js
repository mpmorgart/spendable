/* Spendable client: live updates, animated charts, sheets, toasts.
 * Everything here is progressive enhancement: every page and form works without it.
 */
(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const currency = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' });
  const money = (v) => (v < 0 ? '-' + currency.format(-v) : currency.format(v));
  const parse = (html) => new DOMParser().parseFromString(html, 'text/html');
  const isLogin = (url) => new URL(url, location.href).pathname === '/login';

  /* ---------------- Toasts ---------------- */
  const ICON_OK = '<svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
  const ICON_ERR = '<svg viewBox="0 0 24 24"><path d="M12 7v6M12 17h.01"/></svg>';

  function toast(message, kind = 'ok') {
    const host = $('#toasts');
    if (!host || !message) return;
    const el = document.createElement('div');
    el.className = 'toast ' + kind;
    el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    const icon = document.createElement('span');
    icon.className = 't-icon';
    icon.innerHTML = kind === 'error' ? ICON_ERR : ICON_OK;
    const text = document.createElement('span');
    text.textContent = message;
    el.append(icon, text);
    host.append(el);
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 320);
    }, kind === 'error' ? 5200 : 3200);
  }

  function adoptFlashes(root = document) {
    for (const el of $$('[data-toast]', root)) {
      toast(el.textContent.trim(), el.classList.contains('error') ? 'error' : 'ok');
      el.remove();
    }
  }

  const errorText = (doc) =>
    ($('.flash.error', doc) || $('.empty-state .muted', doc) || { textContent: 'Something went wrong.' }).textContent.trim();

  /* ---------------- Number animation ---------------- */
  function countUp(el, from, to, ms = 700) {
    if (reduceMotion || from === to || !isFinite(from) || !isFinite(to)) {
      el.textContent = money(to);
      return;
    }
    const t0 = performance.now();
    const step = (now) => {
      const p = Math.min((now - t0) / ms, 1);
      const eased = 1 - (1 - p) ** 3;
      el.textContent = money(from + (to - from) * eased);
      if (p < 1) requestAnimationFrame(step);
      else el.textContent = money(to);
    };
    requestAnimationFrame(step);
  }

  /* ---------------- Charts ---------------- */
  // Animate an SVG presentation attribute through its CSS property so transitions run.
  function tween(el, prop, attr, from) {
    const target = el.getAttribute(attr);
    if (reduceMotion || target == null) return;
    el.style.transition = 'none';
    el.style[prop] = from;
    el.getBoundingClientRect();
    el.style.transition = '';
    requestAnimationFrame(() => requestAnimationFrame(() => { el.style[prop] = target; }));
  }

  function tweenPx(el, prop, from) {
    const target = el.getAttribute(prop);
    if (reduceMotion || target == null) return;
    el.style.transition = 'none';
    el.style[prop] = from + 'px';
    el.getBoundingClientRect();
    el.style.transition = '';
    requestAnimationFrame(() => requestAnimationFrame(() => { el.style[prop] = target + 'px'; }));
  }

  function snapshot() {
    const snap = { donuts: {}, rings: {}, bars: {} };
    for (const d of $$('[data-donut]')) {
      const byLabel = {};
      $$('.seg', d).forEach((s, i) => {
        const li = $$('.legend li', d)[i];
        if (li) byLabel[$('.lg-name', li).textContent] = {
          a: s.style.strokeDasharray || s.getAttribute('stroke-dasharray'),
          o: s.style.strokeDashoffset || s.getAttribute('stroke-dashoffset'),
        };
      });
      snap.donuts[d.id] = byLabel;
    }
    for (const r of $$('.ring')) {
      const v = $('.ring-val', r);
      const name = $('.ring-name', r);
      if (v && name) snap.rings[name.textContent] = v.getAttribute('stroke-dasharray');
    }
    $$('.bar-row').forEach((row, i) => {
      snap.bars[i] = $$('.bar-seg', row).map((s) => ({ x: +s.getAttribute('x'), w: +s.getAttribute('width') }));
    });
    snap.goals = {};
    for (const g of $$('.goal')) {
      const v = $('.goal-ring .ring-val', g);
      if (v) snap.goals[g.id] = v.getAttribute('stroke-dasharray');
    }
    return snap;
  }

  function initDonut(d, prev) {
    const segs = $$('.seg', d);
    const items = $$('.legend li', d);
    const val = $('.dc-val', d);
    const lbl = $('.dc-lbl', d);
    if (!val || !lbl) return;
    const base = { val: val.textContent, lbl: lbl.textContent };
    const info = items.map((li) => ({
      name: $('.lg-name', li).textContent,
      value: $('.lg-val', li).textContent,
      pct: $('.lg-pct', li).textContent,
    }));
    const highlight = (i) => {
      d.classList.toggle('hovering', i != null);
      segs.forEach((s, j) => s.classList.toggle('hl', j === i));
      items.forEach((s, j) => s.classList.toggle('hl', j === i));
      val.textContent = i == null ? base.val : info[i].value;
      lbl.textContent = i == null ? base.lbl : info[i].name + ' · ' + info[i].pct;
      val.classList.toggle('long', val.textContent.length > 9);
    };
    segs.forEach((s, i) => {
      s.addEventListener('mouseenter', () => highlight(i));
      s.addEventListener('mouseleave', () => highlight(null));
      s.addEventListener('click', () => {
        // A slice with a breakdown opens it, the same as its line in the legend.
        const link = items[i] && $('a[data-sheet]', items[i]);
        if (link) link.click(); else highlight(i);
      });
    });
    items.forEach((li, i) => {
      li.addEventListener('mouseenter', () => highlight(i));
      li.addEventListener('mouseleave', () => highlight(null));
      li.addEventListener('focusin', () => highlight(i));
      li.addEventListener('focusout', () => highlight(null));
    });
    segs.forEach((s, i) => {
      const old = prev && info[i] && prev[info[i].name];
      if (old) {
        tween(s, 'strokeDasharray', 'stroke-dasharray', old.a);
        tween(s, 'strokeDashoffset', 'stroke-dashoffset', old.o);
      } else {
        tween(s, 'strokeDasharray', 'stroke-dasharray', '0 100');
      }
    });
  }

  function initRegion(root, prev) {
    for (const d of $$('[data-donut]', root)) initDonut(d, prev.donuts[d.id]);
    for (const r of $$('.ring', root)) {
      const name = $('.ring-name', r);
      for (const c of $$('.ring-val, .ring-over', r)) {
        const old = c.classList.contains('ring-val') && name ? prev.rings[name.textContent] : null;
        tween(c, 'strokeDasharray', 'stroke-dasharray', old || '0 100');
      }
    }
    // Bars live in a 0-100 viewBox, so CSS px equal user units.
    $$('.bar-row', root).forEach((row, i) => {
      $$('.bar-seg', row).forEach((s, j) => {
        const old = prev.bars[i] && prev.bars[i][j];
        tweenPx(s, 'width', old ? old.w : 0);
        tweenPx(s, 'x', old ? old.x : 0);
      });
    });
    for (const fill of $$('.pb-fill', root)) tweenPx(fill, 'width', 0);
    for (const g of $$('.goal-ring .ring-val', root)) {
      const id = g.closest('.goal').id;
      tween(g, 'strokeDasharray', 'stroke-dasharray', (prev.goals && prev.goals[id]) || '0 100');
    }
    for (const w of $$('[data-whatif]', root)) whatIf(w);
  }

  /* Debt what-if: the server renders every option; the slider shows one at a time. */
  let whatIfStep = 0;
  function whatIf(range) {
    const card = range.closest('.whatif');
    const items = $$('.whatif-list li', card);
    if (!items.length) return;
    const amt = $('.whatif-amt', card);
    range.max = String(items.length - 1);
    range.value = String(Math.min(whatIfStep, items.length - 1));
    const show = () => {
      whatIfStep = +range.value;
      items.forEach((li, i) => li.classList.toggle('on', i === whatIfStep));
      const extra = +items[whatIfStep].dataset.extra;
      amt.textContent = '$' + extra.toLocaleString();
      range.setAttribute('aria-valuetext', '$' + extra + ' extra a month');
    };
    range.addEventListener('input', show);
    $('.whatif-control', card).hidden = false;
    card.classList.add('js-on');
    show();
  }

  /* ---------------- Live updates ---------------- */
  const liveEl = () => $('#live');
  let refreshing = false;
  let queued = false;

  function pulseLive() {
    const el = liveEl();
    if (!el) return;
    const text = $('.live-text', el);
    el.classList.add('flash');
    if (text) text.textContent = 'Updated';
    setTimeout(() => {
      el.classList.remove('flash');
      if (text) text.textContent = 'Live';
    }, 1800);
  }

  async function refresh() {
    if (refreshing) { queued = true; return; }
    refreshing = true;
    try {
      const res = await fetch(location.href, { credentials: 'same-origin', headers: { Accept: 'text/html' } });
      if (isLogin(res.url)) { location.href = '/login'; return; }
      if (!res.ok) return;
      const doc = parse(await res.text());
      const prev = snapshot();
      let changed = false;
      for (const el of $$('[data-live-region]')) {
        const fresh = el.id && doc.getElementById(el.id);
        if (!fresh || fresh.innerHTML === el.innerHTML) continue;
        const oldMoney = $$('[data-money]', el).map((m) => parseFloat(m.dataset.money));
        el.innerHTML = fresh.innerHTML;
        el.className = fresh.className;
        changed = true;
        initRegion(el, prev);
        $$('[data-money]', el).forEach((m, i) => {
          const to = parseFloat(m.dataset.money);
          if (oldMoney[i] !== undefined && oldMoney[i] !== to) countUp(m, oldMoney[i], to);
        });
        if (!reduceMotion && el.classList.contains('card')) {
          el.classList.add('updated');
          setTimeout(() => el.classList.remove('updated'), 1300);
        }
      }
      if (changed) pulseLive();
    } catch (_) {
      /* offline: the next change event retries */
    } finally {
      refreshing = false;
      if (queued) { queued = false; refresh(); }
    }
  }

  function startLive() {
    if (!document.body.hasAttribute('data-live') || !('EventSource' in window)) return;
    let connectedBefore = false;
    const es = new EventSource('/api/events');
    es.addEventListener('hello', () => {
      liveEl()?.classList.add('on');
      if (connectedBefore) refresh(); // catch up on anything missed while disconnected
      connectedBefore = true;
    });
    es.addEventListener('change', () => refresh());
    es.addEventListener('logout', () => { es.close(); location.href = '/login'; });
    es.onerror = () => liveEl()?.classList.remove('on');
    addEventListener('pagehide', () => es.close());
  }

  /* ---------------- Sheets ---------------- */
  const sheet = $('#sheet');
  const sheetBody = $('#sheet-body');

  function closeSheet() {
    if (!sheet || !sheet.open) return;
    sheet.classList.add('closing');
    setTimeout(() => {
      sheet.classList.remove('closing');
      sheet.close();
      sheetBody.replaceChildren();
    }, reduceMotion ? 0 : 200);
  }

  function fillSheet(content) {
    sheetBody.replaceChildren(document.importNode(content, true));
    const first = $('input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea', sheetBody);
    if (first && matchMedia('(hover: hover)').matches) first.focus({ preventScroll: true });
  }

  async function openSheet(url) {
    if (!sheet || typeof sheet.showModal !== 'function') { location.href = url; return; }
    const loading = document.createElement('div');
    loading.className = 'sheet-loading';
    loading.textContent = 'Loading…';
    sheetBody.replaceChildren(loading);
    sheet.showModal();
    try {
      const res = await fetch(url, { credentials: 'same-origin' });
      if (isLogin(res.url)) { location.href = '/login'; return; }
      const content = $('.sheet-content', parse(await res.text()));
      if (!content) { sheet.close(); location.href = url; return; }
      fillSheet(content);
    } catch (_) {
      sheet.close();
      location.href = url;
    }
  }

  if (sheet) {
    sheet.addEventListener('click', (e) => { if (e.target === sheet) closeSheet(); });
    sheet.addEventListener('cancel', (e) => { e.preventDefault(); closeSheet(); });
  }

  document.addEventListener('click', (e) => {
    const close = e.target.closest('[data-close]');
    if (close && sheet && sheet.contains(close)) { e.preventDefault(); closeSheet(); return; }
    const link = e.target.closest('a[data-sheet]');
    if (!link || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    openSheet(link.href);
  });

  /* Chart tooltips: [data-tip] on hover, keyboard focus, or tap. */
  let tipEl = null;
  let tipFor = null;
  function showTip(target) {
    if (!tipEl) { tipEl = document.createElement('div'); tipEl.className = 'tip'; tipEl.setAttribute('role', 'status'); document.body.appendChild(tipEl); }
    if (tipFor) tipFor.classList.remove('tip-on');
    tipFor = target;
    target.classList.add('tip-on');
    tipEl.textContent = target.dataset.tip;
    const r = target.getBoundingClientRect();
    const half = tipEl.offsetWidth / 2 + 8;
    tipEl.style.left = Math.min(Math.max(r.left + r.width / 2, half), innerWidth - half) + 'px';
    tipEl.style.top = Math.max(r.top, 40) + 'px';
    tipEl.classList.add('on');
  }
  function hideTip() {
    if (tipEl) tipEl.classList.remove('on');
    if (tipFor) tipFor.classList.remove('tip-on');
    tipFor = null;
  }
  document.addEventListener('pointerover', (e) => {
    const t = e.target.closest('[data-tip]');
    if (t && e.pointerType === 'mouse') showTip(t);
  });
  document.addEventListener('pointerout', (e) => {
    const t = e.target.closest('[data-tip]');
    if (t && e.pointerType === 'mouse' && !t.contains(e.relatedTarget)) hideTip();
  });
  document.addEventListener('focusin', (e) => { const t = e.target.closest('[data-tip]'); if (t) showTip(t); });
  document.addEventListener('focusout', (e) => { if (e.target.closest('[data-tip]')) hideTip(); });
  document.addEventListener('pointerdown', (e) => {
    if (e.pointerType === 'mouse') return;
    const t = e.target.closest('[data-tip]');
    if (t && t !== tipFor) showTip(t); else hideTip();
  });
  addEventListener('scroll', hideTip, { passive: true });

  /* Split expense: start with one part, add more on request (all show without JS). */
  document.addEventListener('click', (e) => {
    const summary = e.target.closest('.split-box > summary');
    if (summary) {
      const box = summary.parentElement;
      if (!box.classList.contains('js')) {
        box.classList.add('js');
        const add = $('.add-split', box);
        add.hidden = !$('.split-row.more:not(.shown)', box);
      }
      return;
    }
    const add = e.target.closest('.add-split');
    if (!add) return;
    const box = add.closest('.split-box');
    const next = $('.split-row.more:not(.shown)', box);
    if (next) { next.classList.add('shown'); $('input', next).focus(); }
    add.hidden = !$('.split-row.more:not(.shown)', box);
  });

  /* ---------------- iPhone: suggest installing to the Home Screen (once) ---------------- */
  (function installHint() {
    const hint = $('#install-hint');
    if (!hint) return;
    const ua = navigator.userAgent;
    const iphone = /iPhone|iPod/.test(ua);
    const safari = /Safari/.test(ua) && !/CriOS|FxiOS|EdgiOS|OPiOS|GSA|FBAN|Instagram/.test(ua);
    let dismissed = false;
    try { dismissed = localStorage.getItem('ft-install-hint') === 'no'; } catch (e) { /* private mode */ }
    if (!iphone || !safari || navigator.standalone || dismissed) return;
    hint.hidden = false;
    $('[data-dismiss-install]', hint).addEventListener('click', () => {
      hint.hidden = true;
      try { localStorage.setItem('ft-install-hint', 'no'); } catch (e) { /* ignore */ }
    });
  })();

  /* ---------------- Forms ---------------- */
  document.addEventListener('change', (e) => {
    const form = e.target.closest('form[data-autosubmit]');
    if (form) form.requestSubmit ? form.requestSubmit() : form.submit();
  });

  document.addEventListener('submit', async (e) => {
    const form = e.target;
    if (form.dataset.confirm && !confirm(form.dataset.confirm)) { e.preventDefault(); return; }
    if (new URL(form.action, location.href).pathname === '/logout' && !form.dataset.ready) {
      e.preventDefault();
      await beforeLogout(form);
      return;
    }
    const inSheet = !!(sheet && sheet.contains(form));
    if (!navigator.onLine && form.method.toLowerCase() === 'post' && queueable(form) && !inSheet
        && !form.hasAttribute('data-ajax')) {
      // Full-page new-expense form while offline: keep it on the device and go back to the list.
      e.preventDefault();
      await queueForm(form, false);
      setTimeout(() => { location.href = '/transactions'; }, 1200);
      return;
    }
    if ((!inSheet && !form.hasAttribute('data-ajax')) || form.method.toLowerCase() !== 'post') return;
    e.preventDefault();
    if (!navigator.onLine && queueable(form)) { await queueForm(form, inSheet); return; }
    const buttons = $$('button', form);
    buttons.forEach((b) => { b.disabled = true; });
    try {
      const res = await fetch(form.action, { method: 'POST', body: new FormData(form), credentials: 'same-origin' });
      if (isLogin(res.url)) { location.href = '/login'; return; }
      const doc = parse(await res.text());
      if (res.ok && res.redirected) {
        const flash = $('[data-toast]', doc);
        toast(flash ? flash.textContent.trim() : 'Saved');
        if (inSheet) closeSheet();
        if (form.hasAttribute('data-ajax')) {
          form.reset();
          $('input[name=amount]', form)?.focus();
        }
        refresh();
      } else if (inSheet && $('.sheet-content', doc)) {
        fillSheet($('.sheet-content', doc));
      } else {
        toast(errorText(doc), 'error');
      }
    } catch (_) {
      if (queueable(form)) await queueForm(form, inSheet);
      else toast("Couldn't reach the server. Check your connection and try again.", 'error');
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
    }
  });

  /* ---------------- Scan a receipt ---------------- */
  // The photo is read on our own server; the answers only fill in the form for you to check.
  document.addEventListener('change', async (e) => {
    const input = e.target.closest('input[data-scan]');
    if (!input || !input.files || !input.files[0]) return;
    const form = input.form;
    const box = input.closest('[data-scan-box]');
    const msg = $('[data-scan-msg]', box);
    const say = (text, bad) => { msg.textContent = text; msg.classList.toggle('bad', !!bad); };
    // Keep the photo as the receipt when the form is saved.
    const rec = $('input[type=file][name=receipt]', form);
    if (rec) {
      try { rec.files = input.files; } catch (err) { rec.removeAttribute('name'); input.name = 'receipt'; }
    } else { input.name = 'receipt'; }
    if (!navigator.onLine) { say("You're offline, so the receipt can't be read now. Fill it in by hand; the photo is attached."); return; }
    box.classList.add('busy');
    say('Reading the receipt…');
    try {
      const body = new FormData();
      body.append('csrf_token', $('input[name=csrf_token]', form).value);
      body.append('receipt', input.files[0]);
      const res = await fetch('/receipts/scan', { method: 'POST', body, credentials: 'same-origin' });
      if (isLogin(res.url)) { location.href = '/login'; return; }
      const data = await res.json();
      if (!res.ok) { say(data.error || "That receipt couldn't be read.", true); return; }
      const set = (name, value, onlyIfEmpty) => {
        const el = $(`[name=${name}]`, form);
        if (!el || !value || (onlyIfEmpty && el.value.trim())) return;
        el.value = value;
        el.classList.add('filled');
        setTimeout(() => el.classList.remove('filled'), 2400);
      };
      set('amount', data.amount, false);
      set('date', data.date, false);
      set('description', data.vendor, true);
      set('party', data.vendor, true);
      say(data.found ? 'Filled in from the receipt. Check the amount and date, then save.'
        : "Couldn't make out this receipt. Fill it in by hand; the photo is still attached.", !data.found);
      if (data.found) $('[name=amount]', form)?.focus({ preventScroll: true });
    } catch (err) {
      say("Couldn't reach the server to read it. Fill it in by hand; the photo is still attached.", true);
    } finally {
      box.classList.remove('busy');
    }
  });

  /* ---------------- iPhone touches ---------------- */
  // Large title: show the small toolbar title once the page heading scrolls under it.
  function largeTitle() {
    const bar = $('.toolbar');
    const h1 = $('#main h1');
    if (!bar) return;
    if (!h1 || !('IntersectionObserver' in window)) { bar.classList.add('scrolled'); return; }
    const io = new IntersectionObserver(([e]) => bar.classList.toggle('scrolled', !e.isIntersecting),
      { rootMargin: `-${bar.offsetHeight}px 0px 0px 0px` });
    io.observe(h1);
  }

  // Drag a sheet down to dismiss it, like iOS.
  function swipeToClose() {
    if (!sheet) return;
    let y0 = null, dy = 0, t0 = 0;
    sheet.addEventListener('touchstart', (e) => {
      const fromTop = e.target.closest('.sheet-bar') || sheet.scrollTop <= 0;
      if (!fromTop || e.target.closest('input, textarea, select')) { y0 = null; return; }
      y0 = e.touches[0].clientY; dy = 0; t0 = Date.now();
    }, { passive: true });
    sheet.addEventListener('touchmove', (e) => {
      if (y0 == null) return;
      dy = Math.max(0, e.touches[0].clientY - y0);
      if (dy > 0) {
        sheet.classList.add('dragging');
        sheet.style.transform = `translateY(${dy}px)`;
      }
    }, { passive: true });
    sheet.addEventListener('touchend', () => {
      if (y0 == null) return;
      y0 = null;
      const fast = dy > 60 && Date.now() - t0 < 250;
      sheet.classList.remove('dragging');
      if (dy > sheet.offsetHeight * 0.3 || fast) {
        sheet.style.transition = 'transform .22s ease-in';
        sheet.style.transform = 'translateY(100%)';
        setTimeout(() => { sheet.style.transition = ''; sheet.style.transform = ''; sheet.close(); sheetBody.replaceChildren(); }, 220);
      } else {
        sheet.style.transition = 'transform .25s cubic-bezier(.2, .9, .3, 1)';
        sheet.style.transform = '';
        setTimeout(() => { sheet.style.transition = ''; }, 260);
      }
    });
  }

  // iOS suspends background tabs and home-screen apps: catch up when the app comes back.
  let hiddenAt = 0;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if (hiddenAt && Date.now() - hiddenAt > 3000 && document.body.hasAttribute('data-live')) refresh();
  });

  /* ---------------- Offline ----------------
   * The service worker keeps pages you've opened for offline viewing. New
   * expenses made offline wait in this device's IndexedDB and are sent, with a
   * fresh CSRF token, as soon as the connection is back. */
  const QUEUE_PATHS = ['/transactions/new'];
  const queueable = (form) => QUEUE_PATHS.includes(new URL(form.action, location.href).pathname);

  function idb() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open('ft-offline', 1);
      req.onupgradeneeded = () => req.result.createObjectStore('queue', { keyPath: 'id', autoIncrement: true });
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  async function store(mode, fn) {
    const db = await idb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction('queue', mode);
      const out = fn(tx.objectStore('queue'));
      tx.oncomplete = () => resolve(out && out.result);
      tx.onerror = () => reject(tx.error);
    });
  }
  const queuedItems = () => store('readonly', (s) => s.getAll());

  async function queueForm(form, inSheet) {
    const fields = [];
    for (const [k, v] of new FormData(form).entries()) {
      if (k === 'csrf_token' || (v instanceof File && !v.size)) continue;
      fields.push([k, v instanceof File ? { blob: v, name: v.name } : v]);
    }
    try {
      await store('readwrite', (s) => s.add({ action: new URL(form.action, location.href).pathname, fields, at: Date.now() }));
    } catch (_) {
      toast("You're offline and this couldn't be saved on the device.", 'error');
      return;
    }
    toast("You're offline. Saved on this device; it'll be added when you're back online.");
    if (inSheet) closeSheet();
    if (form.hasAttribute('data-ajax')) form.reset();
    syncBadge();
  }

  let flushing = false;
  async function flushQueue() {
    if (flushing || !navigator.onLine || !('indexedDB' in window)) return;
    const token = $('input[name=csrf_token]')?.value;
    if (!token) return;
    flushing = true;
    let sent = 0;
    try {
      for (const item of await queuedItems()) {
        const body = new FormData();
        body.append('csrf_token', token);
        for (const [k, v] of item.fields) {
          if (v && v.blob) body.append(k, v.blob, v.name); else body.append(k, v);
        }
        let res;
        try { res = await fetch(item.action, { method: 'POST', body, credentials: 'same-origin' }); } catch (_) { break; }
        if (isLogin(res.url)) break;           // signed out: keep it for after sign-in
        if (res.ok && res.redirected) sent++;
        else {
          const desc = (item.fields.find(([k]) => k === 'description') || [])[1] || 'an expense';
          toast(`Couldn't add "${desc}" from offline: ${errorText(parse(await res.text()))}`, 'error');
        }
        await store('readwrite', (s) => s.delete(item.id));
      }
    } finally {
      flushing = false;
      syncBadge();
    }
    if (sent) { toast(`Back online: added ${sent} expense${sent === 1 ? '' : 's'} saved offline.`); refresh(); }
  }

  async function syncBadge() {
    const pill = $('#sync-pill');
    if (!pill || !('indexedDB' in window)) return;
    let n = 0;
    try { n = (await queuedItems()).length; } catch (_) { /* private mode */ }
    pill.hidden = !n;
    pill.textContent = `${n} waiting to sync`;
  }

  function offlineBanner() {
    const banner = $('#offline-banner');
    if (!banner) return;
    banner.hidden = navigator.onLine;
    const at = $('meta[name=rendered-at]')?.content;
    if (at) {
      const d = new Date(at);
      $('.ob-time', banner).textContent = d.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
    }
  }
  addEventListener('online', () => { offlineBanner(); flushQueue(); });
  addEventListener('offline', offlineBanner);

  async function beforeLogout(form) {
    let pending = [];
    try { pending = await queuedItems(); } catch (_) { /* none */ }
    if (pending.length && !confirm(`${pending.length} expense${pending.length === 1 ? " hasn't" : "s haven't"} synced yet and will be lost if you sign out now. Sign out anyway?`)) return;
    try {
      const reg = await navigator.serviceWorker?.getRegistration();
      const sub = await reg?.pushManager?.getSubscription();
      if (sub) {
        const input = document.createElement('input');
        input.type = 'hidden'; input.name = 'push_endpoint'; input.value = sub.endpoint;
        form.appendChild(input);
        await sub.unsubscribe();
      }
      reg?.active?.postMessage({ type: 'clear' });
      if ('indexedDB' in window) indexedDB.deleteDatabase('ft-offline');
    } catch (_) { /* best effort; the server also sends Clear-Site-Data */ }
    form.dataset.ready = '1';
    form.requestSubmit ? form.requestSubmit() : form.submit();
  }

  /* ---------------- Push notifications ---------------- */
  const b64ToBytes = (s) => {
    const raw = atob((s + '='.repeat((4 - (s.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  };
  const bytesToB64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

  async function pushStatus() {
    const box = $('[data-push]');
    if (!box) return;
    const state = $('.push-state', box);
    const on = $('[data-push-enable]', box);
    const off = $('[data-push-disable]', box);
    const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone;
    if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
      state.textContent = /iPhone|iPad/.test(navigator.userAgent) && !standalone
        ? 'On iPhone, add this app to your Home Screen first (Share, then Add to Home Screen), then open it from there to turn on notifications.'
        : "This browser doesn't support notifications.";
      on.hidden = off.hidden = true;
      return;
    }
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    if (Notification.permission === 'denied') {
      state.textContent = 'Notifications are blocked for this site. Allow them in your browser or iPhone Settings.';
      on.hidden = off.hidden = true;
    } else {
      state.textContent = sub ? 'On for this device.' : 'Off for this device.';
      on.hidden = !!sub; off.hidden = !sub;
    }
  }

  async function pushToggle(enable) {
    const token = $('input[name=csrf_token]')?.value;
    const reg = await navigator.serviceWorker.ready;
    try {
      if (enable) {
        if (await Notification.requestPermission() !== 'granted') { pushStatus(); return; }
        const { key } = await (await fetch('/push/key', { credentials: 'same-origin' })).json();
        const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(key) });
        const body = new FormData();
        body.append('csrf_token', token);
        body.append('endpoint', sub.endpoint);
        body.append('p256dh', bytesToB64(sub.getKey('p256dh')));
        body.append('auth_key', bytesToB64(sub.getKey('auth')));
        const res = await fetch('/push/subscribe', { method: 'POST', body, credentials: 'same-origin' });
        if (!res.ok) { await sub.unsubscribe(); throw new Error(errorText(parse(await res.text()))); }
        toast('Notifications are on for this device.');
      } else {
        const sub = await reg.pushManager.getSubscription();
        if (sub) {
          const body = new FormData();
          body.append('csrf_token', token);
          body.append('endpoint', sub.endpoint);
          await fetch('/push/unsubscribe', { method: 'POST', body, credentials: 'same-origin' });
          await sub.unsubscribe();
        }
        toast('Notifications are off for this device.');
      }
    } catch (err) {
      toast(`Couldn't change notifications: ${err.message || err}`, 'error');
    }
    pushStatus();
    refresh();
  }
  document.addEventListener('click', (e) => {
    if (e.target.closest('[data-push-enable]')) { e.preventDefault(); pushToggle(true); }
    if (e.target.closest('[data-push-disable]')) { e.preventDefault(); pushToggle(false); }
  });

  /* ---------------- Service worker ---------------- */
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').then(() => {
      // A new person signing in on this device starts from an empty offline cache.
      if (location.pathname === '/login') navigator.serviceWorker.ready.then((r) => r.active?.postMessage({ type: 'clear' }));
      pushStatus();
    }).catch(() => {});
  }

  /* ---------------- Start ---------------- */
  offlineBanner();
  syncBadge();
  flushQueue();
  adoptFlashes();
  initRegion(document, { donuts: {}, rings: {}, bars: {} });
  const hero = $('.hero-value[data-money]');
  if (hero) countUp(hero, 0, parseFloat(hero.dataset.money), 900);
  startLive();
  largeTitle();
  swipeToClose();
})();
