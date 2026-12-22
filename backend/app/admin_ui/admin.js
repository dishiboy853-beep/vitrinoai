'use strict';
/* VITRINO AI STUDIO — boshqaruv paneli.
   Xavfsizlik: barcha ma'lumotlar faqat textContent orqali chiqariladi (innerHTML ishlatilmaydi) va CSP inline-skriptni taqiqlaydi. */

const app = document.getElementById('app');
let csrf = null, me = null, timer = null, navToken = 0;

/* ---------- yordamchilar ---------- */
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'selected') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c === undefined || c === null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}
const qs = (obj) => Object.entries(obj).filter(([, v]) => v !== '' && v != null).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
const fmtBytes = (n) => { n = Number(n) || 0; const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0; while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; } return `${n.toFixed(i ? 1 : 0)} ${u[i]}`; };
const fmtDate = (s) => { if (!s) return '—'; const d = new Date(s); return isNaN(d) ? s : d.toLocaleString(); };
const badge = (t, kind) => h('span', { class: `badge ${kind || ''}` }, t);
const canWrite = () => me && me.role === 'admin';

function toast(msg, kind) {
  const t = h('div', { class: `toast ${kind || ''}`, role: 'status' }, msg);
  document.getElementById('toasts').append(t);
  setTimeout(() => t.remove(), kind === 'bad' ? 7000 : 3500);
}

// Portfolio admin ichida /ai-studio-admin/ ostida ochilganda API yo'li /ai-studio-api bo'ladi.
const API_BASE = location.pathname.startsWith('/ai-studio-admin') ? '/ai-studio-api' : '/api';
const apiUrl = (u) => (u.startsWith('/api/') ? API_BASE + u.slice(4) : u);
async function api(method, url, body) {
  url = apiUrl(url);
  const opts = { method, headers: {}, credentials: 'same-origin' };
  if (csrf) opts.headers['X-CSRF-Token'] = csrf;
  if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  let r;
  try { r = await fetch(url, opts); } catch (e) { throw Object.assign(new Error('Serverga ulanib bo‘lmadi. Backend ishlayaptimi?'), { status: 0 }); }
  let data = null;
  try { data = await r.json(); } catch (e) { /* JSON emas */ }
  if (!r.ok) {
    let msg = (data && data.detail) || `Xatolik (${r.status})`;
    if (typeof msg !== 'string') msg = JSON.stringify(msg);
    if (data && data.info && data.info.errors && data.info.errors.length) msg += ': ' + data.info.errors.map((x) => x.message || x.field).join('; ');
    throw Object.assign(new Error(msg), { status: r.status, data });
  }
  return data;
}

function modal(title, content, actions) {
  const prev = document.activeElement;
  const close = () => { ov.remove(); document.removeEventListener('keydown', onKey); if (prev && prev.focus) prev.focus(); };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  const box = h('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
    h('h3', null, title), content, h('div', { class: 'row', style: 'margin-top:14px;justify-content:flex-end' }, (actions || []).map((a) => a)));
  const ov = h('div', { class: 'overlay', onclick: (e) => { if (e.target === ov) close(); } }, box);
  document.body.append(ov);
  document.addEventListener('keydown', onKey);
  const first = box.querySelector('input,select,textarea,button');
  if (first) first.focus();
  return { close, box };
}

function confirmBox(title, text, danger) {
  return new Promise((resolve) => {
    const m = modal(title, h('p', null, text), [
      h('button', { class: 'btn ghost', onclick: () => { m.close(); resolve(false); } }, 'Bekor qilish'),
      h('button', { class: `btn ${danger ? 'danger' : ''}`, onclick: () => { m.close(); resolve(true); } }, 'Tasdiqlash'),
    ]);
  });
}

function setTimer(fn, ms) { clearInterval(timer); timer = fn ? setInterval(fn, ms) : null; }

function skeleton() { return h('div', { class: 'grid' }, h('div', { class: 'skel' }), h('div', { class: 'skel' })); }

/** Sahifa tanasini yuklaydi: skelet → natija yoki xato holati. */
async function load(body, fn) {
  const token = navToken;
  body.replaceChildren(skeleton());
  try {
    const node = await fn();
    if (token !== navToken) return;
    body.replaceChildren(node);
  } catch (e) {
    if (token !== navToken) return;
    if (e.status === 401) return showLogin();
    body.replaceChildren(h('div', { class: 'err' }, h('p', null, e.message), h('button', { class: 'btn ghost', onclick: () => load(body, fn) }, 'Qayta urinish')));
  }
}

async function act(btn, fn, okMsg) {
  btn.disabled = true;
  try { const r = await fn(); if (okMsg) toast(okMsg, 'ok'); return r; }
  catch (e) { toast(e.message, 'bad'); return undefined; }
  finally { btn.disabled = false; }
}

function field(label, input) { return h('label', { class: 'f' }, h('span', null, label), input); }
function pager(state, total, size, reload) {
  const pages = Math.max(1, Math.ceil(total / size));
  return h('div', { class: 'pager' }, h('span', { class: 'muted small' }, `${total} ta · ${state.page}/${pages}`),
    h('button', { class: 'btn ghost sm', disabled: state.page <= 1, onclick: () => { state.page--; reload(); } }, '← Oldingi'),
    h('button', { class: 'btn ghost sm', disabled: state.page >= pages, onclick: () => { state.page++; reload(); } }, 'Keyingi →'));
}
const table = (heads, rows) => h('div', { class: 'tw' }, h('table', null, h('thead', null, h('tr', null, heads.map((x) => h('th', null, x)))), h('tbody', null, rows)));
const empty = (t) => h('div', { class: 'empty' }, t);

/* ---------- kirish ---------- */
function showLogin(msg) {
  setTimer(null);
  csrf = null; me = null;
  const email = h('input', { type: 'email', required: true, autocomplete: 'username', 'aria-label': 'Email' });
  const pass = h('input', { type: 'password', required: true, autocomplete: 'current-password', 'aria-label': 'Parol' });
  const err = h('p', { class: 'small', style: 'color:#fca5a5;min-height:18px', role: 'alert' }, msg || '');
  const btn = h('button', { class: 'btn', type: 'submit', style: 'width:100%' }, 'Kirish');
  const form = h('form', { onsubmit: async (e) => {
    e.preventDefault(); err.textContent = ''; btn.disabled = true;
    try {
      const d = await api('POST', '/api/auth/login', { email: email.value, password: pass.value });
      csrf = d.csrf_token; me = d.user; enter();
    } catch (ex) { err.textContent = ex.message; } finally { btn.disabled = false; }
  } }, field('Email', email), field('Parol', pass), err, btn);
  app.replaceChildren(h('div', { class: 'login-wrap' }, h('div', { class: 'login' },
    h('div', { class: 'brand' }, 'VITRINO AI STUDIO'), h('h1', null, 'Boshqaruv paneli'),
    h('p', null, 'Faqat administratorlar va moderatorlar uchun.'), form)));
  email.focus();
}

async function logout() {
  try { await api('POST', '/api/auth/logout'); } catch (e) { /* e'tiborsiz */ }
  showLogin();
}

function enter() {
  if (!me || !['admin', 'moderator'].includes(me.role)) {
    app.replaceChildren(h('div', { class: 'login-wrap' }, h('div', { class: 'login' }, h('h1', null, 'Ruxsat yo‘q'),
      h('p', null, 'Bu hisob administrator emas. Panelga faqat admin yoki moderator kira oladi.'),
      h('button', { class: 'btn', onclick: logout }, 'Chiqish'))));
    return;
  }
  shell();
}

/* ---------- qobiq ---------- */
const PAGES = [
  ['overview', 'Umumiy ko‘rinish', pOverview], ['users', 'Foydalanuvchilar', pUsers], ['projects', 'Loyihalar', pProjects],
  ['renders', 'Render va ishlar', pRenders], ['models', 'AI modellar', pModels], ['settings', 'Platforma sozlamalari', pSettings],
  ['notifications', 'E’lonlar va yangiliklar', pNotifs], ['templates', 'Shablonlar', pTemplates], ['trends', 'Trendlar', pTrends],
  ['storage', 'Saqlash hajmi', pStorage], ['backups', 'Zaxira nusxalar', pBackups], ['logs', 'Jurnallar', pLogs],
];

function shell() {
  const side = h('nav', { class: 'side', 'aria-label': 'Asosiy menyu' },
    h('div', { class: 'brand' }, 'VITRINO AI STUDIO'),
    PAGES.map(([id, label]) => h('button', { class: 'nav', 'data-id': id, onclick: () => { location.hash = id; side.classList.remove('open'); } }, label)),
    h('div', { class: 'grow' }),
    h('div', { class: 'who' }, h('div', null, me.email), h('div', null, me.role === 'admin' ? 'Administrator' : 'Moderator (faqat ko‘rish)')),
    h('button', { class: 'nav', onclick: logout }, 'Chiqish'));
  const main = h('main', { class: 'main', id: 'main' });
  app.replaceChildren(h('div', null,
    h('div', { class: 'topbar' }, h('button', { class: 'btn ghost sm', 'aria-label': 'Menyu', onclick: () => side.classList.toggle('open') }, '☰ Menyu'), h('span', { class: 'brand' }, 'VITRINO')),
    h('div', { class: 'shell' }, side, main)));
  route();
}

function route() {
  if (!me) return;
  navToken++;
  setTimer(null);
  const id = (location.hash || '#overview').slice(1);
  const page = PAGES.find((p) => p[0] === id) || PAGES[0];
  document.querySelectorAll('.nav[data-id]').forEach((b) => { if (b.dataset.id === page[0]) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); });
  const main = document.getElementById('main');
  const body = h('div');
  main.replaceChildren(h('h2', null, page[1]), body);
  page[2](body, page[1]);
}
window.addEventListener('hashchange', route);

/* ---------- Umumiy ko'rinish ---------- */
function resCard(r) {
  const bar = (label, pct, text) => h('div', { style: 'margin-bottom:10px' }, h('div', { class: 'row sp' }, h('span', null, label), h('span', { class: 'muted small' }, text)),
    h('div', { class: `bar ${pct > 85 ? 'hot' : ''}`, role: 'progressbar', 'aria-valuenow': Math.round(pct), 'aria-valuemin': 0, 'aria-valuemax': 100 }, h('i', { style: `width:${Math.min(100, pct)}%` })));
  return h('div', null,
    bar('CPU', r.cpu_percent, `${r.cpu_percent}% · ${r.cpu_count} yadro`),
    bar('RAM', r.ram_percent, `${r.ram_used_gb} / ${r.ram_total_gb} GB`),
    bar('Disk', r.disk_percent, `${r.disk_free_gb} GB bo‘sh / ${r.disk_total_gb} GB`),
    h('div', { class: 'row' }, r.light_mode ? badge('Yengil rejim YOQILGAN', 'warn') : badge('Yengil rejim o‘chiq', 'ok'),
      h('span', { class: 'muted small' }, r.light_mode ? 'RAM kam: 1 ta render, 4K va og‘ir modellar o‘chiq' : 'To‘liq imkoniyatlar')));
}

async function pOverview(body) {
  await load(body, async () => {
    const d = await api('GET', '/api/admin/overview');
    const s = d.stats;
    const stat = (l, v, sub) => h('div', { class: 'card stat' }, h('div', { class: 'l' }, l), h('div', { class: 'v' }, v), h('div', { class: 'muted small' }, sub || '\u00a0'));
    const resBox = h('div', null, resCard(d.resources));
    const nav = navToken;
    setTimer(async () => { try { const r = await api('GET', '/api/admin/resources'); if (nav === navToken) resBox.replaceChildren(resCard(r)); } catch (e) { /* keyingi urinishda */ } }, 5000);
    const ff = d.ffmpeg;
    return h('div', null, h('p', { class: 'sub' }, 'Platformaning joriy holati. Resurslar har 5 soniyada yangilanadi.'),
      h('div', { class: 'grid g4' },
        stat('Foydalanuvchilar', s.users, `${s.users_blocked} ta bloklangan · 7 kunda faol: ${s.users_active_7d}`),
        stat('Loyihalar', s.projects, `${s.assets} ta fayl · ${fmtBytes(s.storage_bytes)}`),
        stat('Render', `${s.renders_running} / ${s.renders_queued}`, `jarayonda / navbatda · tugagan ${s.renders_done} · xato ${s.renders_error}`),
        stat('Faol tahlil ishlari', s.analysis_active),
        stat('Xatolar (24 soat)', s.errors_24h), stat('Xavfsizlik hodisalari (24 soat)', s.security_24h)),
      h('div', { class: 'grid g2', style: 'margin-top:14px' },
        h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Server resurslari'), resBox),
        h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'FFmpeg (video dvigateli)'),
          ff.available ? badge('Ishlayapti', 'ok') : badge('Muammo', 'bad'), h('p', { class: 'muted small' }, ff.version || ff.error || ''),
          h('h3', null, 'So‘nggi 14 kun: ro‘yxatdan o‘tganlar'),
          d.signups.length ? h('div', null, d.signups.map((x) => h('div', { class: 'row sp small' }, h('span', null, x.d), h('span', null, `${x.n} ta`)))) : empty('Ma’lumot yo‘q'))));
  });
}

/* ---------- Foydalanuvchilar ---------- */
async function pUsers(body) {
  const st = { q: '', status: '', role: '', page: 1 };
  const list = h('div');
  const search = h('input', { type: 'search', placeholder: 'Email yoki ism bo‘yicha qidirish', 'aria-label': 'Qidirish' });
  const status = h('select', { 'aria-label': 'Holat' }, h('option', { value: '' }, 'Barcha holatlar'), h('option', { value: 'active' }, 'Faol'), h('option', { value: 'blocked' }, 'Bloklangan'));
  const role = h('select', { 'aria-label': 'Rol' }, h('option', { value: '' }, 'Barcha rollar'), h('option', { value: 'user' }, 'Foydalanuvchi'), h('option', { value: 'moderator' }, 'Moderator'), h('option', { value: 'admin' }, 'Admin'));
  let t;
  const reset = () => { st.q = search.value.trim(); st.status = status.value; st.role = role.value; st.page = 1; reload(); };
  search.addEventListener('input', () => { clearTimeout(t); t = setTimeout(reset, 300); });
  status.addEventListener('change', reset); role.addEventListener('change', reset);
  body.replaceChildren(h('p', { class: 'sub' }, 'Hisoblarni bloklash, rolini o‘zgartirish va o‘chirish. Har bir amal audit jurnaliga yoziladi.'),
    h('div', { class: 'row', style: 'margin-bottom:12px' }, h('div', { style: 'flex:2;min-width:220px' }, search), h('div', { style: 'flex:1;min-width:140px' }, status), h('div', { style: 'flex:1;min-width:140px' }, role)), list);
  async function reload() {
    const token = navToken;
    list.replaceChildren(skeleton());
    try {
      const d = await api('GET', '/api/admin/users?' + qs(st));
      if (token !== navToken) return;
      const rows = d.users.map((u) => {
        const self = u.id === me.id;
        const b = (label, fn, cls) => h('button', { class: `btn sm ${cls || 'ghost'}`, disabled: !canWrite() || (self && cls === 'danger'), onclick: (e) => fn(e.currentTarget) }, label);
        return h('tr', null,
          h('td', null, h('div', null, u.name), h('div', { class: 'muted small' }, u.email)),
          h('td', null, u.role === 'admin' ? badge('Admin', 'info') : u.role === 'moderator' ? badge('Moderator', 'info') : badge('Foydalanuvchi')),
          h('td', null, u.status === 'active' ? badge('Faol', 'ok') : badge('Bloklangan', 'bad'), u.email_verified ? '' : h('div', { class: 'small muted' }, 'email tasdiqlanmagan')),
          h('td', null, u.project_count), h('td', null, fmtBytes(u.storage_bytes)), h('td', { class: 'small' }, fmtDate(u.last_active_at)),
          h('td', null, h('div', { class: 'row' },
            b('Batafsil', () => userDetail(u.id, reload)),
            b(u.status === 'active' ? 'Bloklash' : 'Faollashtirish', async (btn) => {
              if (u.status === 'active' && !(await confirmBox('Hisobni bloklash', `${u.email} bloklansinmi? Uning barcha sessiyalari yopiladi.`, true))) return;
              if (await act(btn, () => api('PATCH', `/api/admin/users/${u.id}`, { status: u.status === 'active' ? 'blocked' : 'active' }), 'Holat o‘zgartirildi')) reload();
            }, self ? 'ghost' : ''),
            h('select', { class: 'sm', style: 'width:auto', 'aria-label': 'Rol', disabled: !canWrite() || self, onchange: async (e) => {
              const val = e.target.value;
              if (!(await confirmBox('Rolni o‘zgartirish', `${u.email} roli "${val}" ga o‘zgartirilsinmi?`, val === 'admin'))) { e.target.value = u.role; return; }
              if (await act(e.target, () => api('PATCH', `/api/admin/users/${u.id}`, { role: val }), 'Rol o‘zgartirildi')) reload(); else e.target.value = u.role;
            } }, ['user', 'moderator', 'admin'].map((r) => h('option', { value: r, selected: r === u.role }, r))),
            b('O‘chirish', async (btn) => {
              if (!(await confirmBox('Foydalanuvchini o‘chirish', `${u.email} va uning BARCHA loyihalari va fayllari butunlay o‘chiriladi. Bu amalni qaytarib bo‘lmaydi.`, true))) return;
              if (await act(btn, () => api('DELETE', `/api/admin/users/${u.id}`), 'O‘chirildi')) reload();
            }, 'danger'))));
      });
      list.replaceChildren(d.users.length ? table(['Foydalanuvchi', 'Rol', 'Holat', 'Loyiha', 'Hajm', 'Oxirgi faollik', 'Amallar'], rows) : empty('Foydalanuvchi topilmadi.'), pager(st, d.total, d.page_size, reload));
    } catch (e) { if (e.status === 401) return showLogin(); list.replaceChildren(h('div', { class: 'err' }, e.message)); }
  }
  reload();
}

async function userDetail(id, reloadList) {
  let d;
  try { d = await api('GET', `/api/admin/users/${id}`); } catch (e) { return toast(e.message, 'bad'); }
  const u = d.user;
  const quota = h('input', { type: 'number', min: 0, value: u.storage_quota_mb || '', placeholder: 'Standart', disabled: !canWrite() });
  const body = h('div', null,
    h('div', { class: 'grid', style: 'grid-template-columns:1fr 1fr' },
      h('div', null, h('div', { class: 'muted small' }, 'Email'), u.email), h('div', null, h('div', { class: 'muted small' }, 'Ro‘yxatdan o‘tgan'), fmtDate(u.created_at)),
      h('div', null, h('div', { class: 'muted small' }, 'Oxirgi kirish'), fmtDate(u.last_login_at)), h('div', null, h('div', { class: 'muted small' }, 'Faol sessiyalar'), d.active_sessions),
      h('div', null, h('div', { class: 'muted small' }, 'Fayllar'), `${d.asset_count} ta · ${fmtBytes(d.storage_bytes)}`)),
    field('Saqlash kvotasi (MB, bo‘sh = platforma standarti)', quota),
    h('h4', null, `Loyihalar (${d.projects.length})`),
    d.projects.length ? table(['Nomi', 'Holat', 'Clip', 'Yangilangan'], d.projects.slice(0, 20).map((p) => h('tr', null, h('td', null, p.name), h('td', null, p.status), h('td', null, p.clips), h('td', { class: 'small' }, fmtDate(p.updated_at))))) : empty('Loyiha yo‘q'),
    h('h4', null, 'So‘nggi xavfsizlik hodisalari'),
    d.security.length ? h('div', null, d.security.map((x) => h('div', { class: 'small row sp' }, h('span', null, x.kind), h('span', { class: 'muted' }, `${x.ip || ''} · ${fmtDate(x.created_at)}`)))) : h('p', { class: 'muted small' }, 'Yo‘q'));
  const m = modal(`Foydalanuvchi: ${u.name}`, body, [
    h('button', { class: 'btn ghost', disabled: !canWrite(), onclick: async (e) => { if (await act(e.currentTarget, () => api('POST', `/api/admin/users/${id}/revoke-sessions`), 'Sessiyalar yopildi')) { m.close(); reloadList(); } } }, 'Sessiyalarni yopish'),
    h('button', { class: 'btn', disabled: !canWrite(), onclick: async (e) => { if (await act(e.currentTarget, () => api('PATCH', `/api/admin/users/${id}`, { storage_quota_mb: quota.value === '' ? 0 : Number(quota.value) }), 'Saqlandi')) { m.close(); reloadList(); } } }, 'Kvotani saqlash'),
    h('button', { class: 'btn ghost', onclick: () => m.close() }, 'Yopish')]);
}

/* ---------- Loyihalar ---------- */
async function pProjects(body) {
  const st = { q: '', page: 1 };
  const list = h('div');
  const search = h('input', { type: 'search', placeholder: 'Loyiha nomi yoki egasi emaili', 'aria-label': 'Qidirish' });
  let t; search.addEventListener('input', () => { clearTimeout(t); t = setTimeout(() => { st.q = search.value.trim(); st.page = 1; reload(); }, 300); });
  body.replaceChildren(h('p', { class: 'sub' }, 'Barcha foydalanuvchilar loyihalarining metama’lumotlari. Foydalanuvchi media fayllarining mazmuni bu yerda ko‘rsatilmaydi.'), h('div', { style: 'margin-bottom:12px' }, search), list);
  async function reload() {
    const token = navToken; list.replaceChildren(skeleton());
    try {
      const d = await api('GET', '/api/admin/projects?' + qs(st)); if (token !== navToken) return;
      list.replaceChildren(d.projects.length ? table(['Loyiha', 'Egasi', 'Uslub', 'Holat', 'Clip', 'Yangilangan'], d.projects.map((p) => h('tr', null, h('td', null, p.name), h('td', null, p.email), h('td', null, p.style_id || '—'), h('td', null, badge(p.status)), h('td', null, p.clips), h('td', { class: 'small' }, fmtDate(p.updated_at))))) : empty('Loyiha topilmadi.'), pager(st, d.total, d.page_size, reload));
    } catch (e) { list.replaceChildren(h('div', { class: 'err' }, e.message)); }
  }
  reload();
}

/* ---------- Render va ishlar ---------- */
const STATUS_KIND = { done: 'ok', running: 'info', queued: 'warn', error: 'bad', canceled: '' };
const STATUS_LABEL = { done: 'Tayyor', running: 'Jarayonda', queued: 'Navbatda', error: 'Xato', canceled: 'Bekor qilingan' };
async function pRenders(body) {
  const st = { status: '', page: 1 };
  const list = h('div'), jobs = h('div');
  const sel = h('select', { 'aria-label': 'Holat', style: 'max-width:220px' }, h('option', { value: '' }, 'Barcha holatlar'), Object.entries(STATUS_LABEL).map(([k, v]) => h('option', { value: k }, v)));
  sel.addEventListener('change', () => { st.status = sel.value; st.page = 1; reload(); });
  body.replaceChildren(h('p', { class: 'sub' }, 'Render navbati va tahlil ishlari. Sahifa har 5 soniyada yangilanadi.'), h('div', { style: 'margin-bottom:12px' }, sel), list,
    h('h3', null, 'Tahlil va model yuklash ishlari'), jobs);
  async function reload(silent) {
    const token = navToken; if (!silent) list.replaceChildren(skeleton());
    try {
      const [d, j] = await Promise.all([api('GET', '/api/admin/renders?' + qs(st)), api('GET', '/api/admin/analysis-jobs')]); if (token !== navToken) return;
      list.replaceChildren(d.renders.length ? table(['Loyiha', 'Egasi', 'Holat', 'Bosqich', 'Yaratilgan', 'Amal'], d.renders.map((r) => h('tr', null,
        h('td', null, r.project), h('td', null, r.email), h('td', null, badge(STATUS_LABEL[r.status] || r.status, STATUS_KIND[r.status]), r.status === 'running' ? h('div', { class: 'bar' }, h('i', { style: `width:${Math.round(r.progress * 100)}%` })) : null,
          r.error ? h('div', { class: 'small', style: 'color:#fca5a5;max-width:340px' }, r.error.slice(0, 160)) : null),
        h('td', { class: 'small' }, r.stage || '—'), h('td', { class: 'small' }, fmtDate(r.created_at)),
        h('td', null, ['queued', 'running'].includes(r.status) ? h('button', { class: 'btn danger sm', disabled: !canWrite(), onclick: async (e) => { if (await confirmBox('Renderni bekor qilish', 'Bu render to‘xtatiladi.', true)) { if (await act(e.currentTarget, () => api('POST', `/api/admin/renders/${r.id}/cancel`), 'Bekor qilish so‘raldi')) reload(); } } }, 'Bekor qilish') : null)))) : empty('Render vazifalari yo‘q.'), pager(st, d.total, d.page_size, reload));
      jobs.replaceChildren(j.jobs.length ? table(['Tur', 'Egasi', 'Holat', 'Bosqich', 'Yaratilgan'], j.jobs.map((x) => h('tr', null, h('td', null, x.kind), h('td', null, x.email), h('td', null, badge(STATUS_LABEL[x.status] || x.status, STATUS_KIND[x.status]), x.error ? h('div', { class: 'small', style: 'color:#fca5a5' }, x.error.slice(0, 140)) : null), h('td', { class: 'small' }, x.stage || '—'), h('td', { class: 'small' }, fmtDate(x.created_at))))) : empty('Ishlar yo‘q.'));
    } catch (e) { list.replaceChildren(h('div', { class: 'err' }, e.message)); }
  }
  reload(); setTimer(() => reload(true), 5000);
}

/* ---------- AI modellar ---------- */
const STATE_KIND = { ready: 'ok', not_installed: 'warn', not_downloaded: 'warn', too_heavy: 'warn', unreachable: 'warn', model_missing: 'warn', disabled: '', error: 'bad', not_implemented: 'bad', missing: 'bad' };
const STATE_LABEL = { ready: 'Tayyor', not_installed: 'O‘rnatilmagan', not_downloaded: 'Model yuklanmagan', too_heavy: 'Resurs uchun og‘ir', unreachable: 'Ulanib bo‘lmadi', model_missing: 'Model yo‘q', disabled: 'O‘chirilgan', error: 'Xato', not_implemented: 'Hozircha mavjud emas' };
async function pModels(body) {
  await load(body, async () => {
    const d = await api('GET', '/api/admin/models');
    const cards = d.models.map((m) => {
      const cfg = m.config || {}; const inputs = {};
      const cfgForm = h('div');
      if (m.id === 'whisper') {
        inputs.model_size = h('select', { disabled: !canWrite() }, Object.keys(d.whisper_sizes).map((s) => h('option', { value: s, selected: s === cfg.model_size }, `${s} (~${d.whisper_sizes[s]} GB RAM)`)));
        inputs.compute_type = h('select', { disabled: !canWrite() }, ['int8', 'int8_float16', 'float16', 'float32'].map((s) => h('option', { value: s, selected: s === cfg.compute_type }, s)));
        inputs.device = h('select', { disabled: !canWrite() }, ['cpu', 'cuda'].map((s) => h('option', { value: s, selected: s === cfg.device }, s)));
        cfgForm.append(field('Model o‘lchami', inputs.model_size), field('Hisoblash turi', inputs.compute_type), field('Qurilma', inputs.device));
      } else if (m.id === 'ollama-llm') {
        inputs.model = h('input', { type: 'text', value: cfg.model || '', disabled: !canWrite() });
        inputs.url = h('input', { type: 'text', value: cfg.url || '', placeholder: 'http://127.0.0.1:11434', disabled: !canWrite() });
        inputs.timeout = h('input', { type: 'number', min: 10, max: 600, value: cfg.timeout || 90, disabled: !canWrite() });
        cfgForm.append(field('Model nomi (ollama pull ...)', inputs.model), field('Ollama manzili (faqat lokal)', inputs.url), field('Kutish vaqti (soniya)', inputs.timeout));
      }
      const toggle = h('input', { type: 'checkbox', checked: m.enabled, disabled: !canWrite() || m.id === 'algorithmic-core' || m.id === 'vision-language', 'aria-label': `${m.name} yoqilgan` });
      toggle.addEventListener('change', async () => { const ok = await act(toggle, () => api('PATCH', `/api/admin/models/${m.id}`, { enabled: toggle.checked }), toggle.checked ? 'Yoqildi' : 'O‘chirildi'); if (!ok) toggle.checked = !toggle.checked; else pModels(body); });
      const actions = h('div', { class: 'row' });
      if (Object.keys(inputs).length) actions.append(h('button', { class: 'btn', disabled: !canWrite(), onclick: async (e) => {
        const config = {}; for (const [k, el] of Object.entries(inputs)) { if (k === 'timeout') config[k] = Number(el.value); else if (el.value !== '' || k !== 'url') config[k] = el.value; }
        if (!config.url) delete config.url;
        await act(e.currentTarget, () => api('PATCH', `/api/admin/models/${m.id}`, { config }), 'Sozlama saqlandi'); pModels(body);
      } }, 'Sozlamani saqlash'));
      if (m.id === 'whisper') actions.append(h('button', { class: 'btn ghost', disabled: !canWrite(), onclick: async (e) => {
        if (await confirmBox('Modelni yuklab olish', `"${inputs.model_size.value}" modeli internetdan yuklab olinadi (bir martalik). Davom etamizmi?`)) await act(e.currentTarget, () => api('POST', '/api/admin/models/whisper/download', { size: inputs.model_size.value }), 'Yuklash navbatga qo‘yildi (Render va ishlar bo‘limida kuzating)');
      } }, 'Modelni yuklab olish'));
      return h('div', { class: 'card' },
        h('div', { class: 'row sp' }, h('h3', { style: 'margin:0' }, m.name), h('label', { class: 'chk small' }, toggle, 'Yoqilgan')),
        h('div', { class: 'row', style: 'margin:8px 0' }, badge(STATE_LABEL[m.status.state] || m.status.state, STATE_KIND[m.status.state]), m.usable ? badge('Ishlatilmoqda', 'ok') : badge('Ishlatib bo‘lmaydi', 'warn'), badge(m.kind)),
        h('p', { class: 'muted small' }, m.description), h('p', { class: 'small' }, m.status.message), h('p', { class: 'muted small' }, `Litsenziya: ${m.license || '—'} · Minimal RAM: ${m.min_ram_gb} GB`), cfgForm, actions);
    });
    return h('div', null, h('p', { class: 'sub' }, `Server RAM: ${d.ram_total_gb} GB. ${d.light_mode ? 'Yengil rejim yoqilgan: og‘ir modellar bloklanadi.' : 'Yengil rejim o‘chiq.'} Model "Yoqilgan" bo‘lsa ham, o‘rnatilmagan/yuklanmagan bo‘lsa "Ishlatib bo‘lmaydi" deb ko‘rsatiladi — foydalanuvchilarga yolg‘on AI ko‘rsatilmaydi.`), h('div', { class: 'grid g2' }, cards));
  });
}

/* ---------- Platforma sozlamalari ---------- */
const SPEC = [
  ['site_name', 'text', 'Platforma nomi'], ['registration_open', 'bool', 'Ro‘yxatdan o‘tish ochiq'],
  ['maintenance_mode', 'bool', 'Texnik ishlar rejimi (faqat adminlar kira oladi)'], ['require_email_verification', 'tri', 'Email tasdiqlash majburiy'],
  ['allow_4k', 'bool', '4K eksportga ruxsat'], ['max_upload_mb', 'num', 'Maksimal fayl hajmi (MB)'],
  ['max_project_minutes', 'num', 'Maksimal loyiha davomiyligi (daqiqa, 1–45)'], ['user_quota_mb', 'num', 'Foydalanuvchi saqlash kvotasi (MB)'],
  ['max_concurrent_renders', 'int', 'Bir vaqtdagi renderlar soni (1–8)'], ['light_mode_forced', 'tri', 'Yengil rejim'],
];
async function pSettings(body) {
  await load(body, async () => {
    const d = await api('GET', '/api/admin/settings'); const els = {};
    const rows = SPEC.map(([key, type, label]) => {
      const v = d.settings[key]; let el;
      if (type === 'bool') el = h('input', { type: 'checkbox', checked: !!v, disabled: !canWrite() });
      else if (type === 'tri') el = h('select', { disabled: !canWrite() }, h('option', { value: 'auto', selected: v === null }, 'Avtomatik'), h('option', { value: 'on', selected: v === true }, 'Yoqilgan'), h('option', { value: 'off', selected: v === false }, 'O‘chirilgan'));
      else if (type === 'text') el = h('input', { type: 'text', value: v || '', maxlength: 80, disabled: !canWrite() });
      else el = h('input', { type: 'number', min: 1, value: v ?? '', placeholder: type === 'num' ? 'Avtomatik (.env)' : '', disabled: !canWrite() });
      els[key] = [type, el, v];
      return type === 'bool' ? h('label', { class: 'chk', style: 'margin-bottom:12px' }, el, label) : field(label, el);
    });
    const read = ([type, el]) => type === 'bool' ? el.checked : type === 'tri' ? (el.value === 'auto' ? null : el.value === 'on') : type === 'text' ? el.value.trim() : type === 'int' ? Number(el.value) : (el.value === '' ? null : Number(el.value));
    const save = h('button', { class: 'btn', disabled: !canWrite(), onclick: async (e) => {
      const values = {}; for (const [k, tup] of Object.entries(els)) { const nv = read(tup); if (JSON.stringify(nv) !== JSON.stringify(tup[2])) values[k] = nv; }
      if (!Object.keys(values).length) return toast('O‘zgarish yo‘q');
      if (await act(e.currentTarget, () => api('PATCH', '/api/admin/settings', { values }), 'Sozlamalar saqlandi')) pSettings(body);
    } }, 'Saqlash');
    const eff = d.effective;
    return h('div', { class: 'grid g2' }, h('div', { class: 'card' }, rows, save),
      h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Amaldagi qiymatlar'), h('p', { class: 'muted small' }, 'Bo‘sh qoldirilgan maydonlar uchun .env dagi standart ishlatiladi.'),
        [['Maksimal fayl', `${eff.max_upload_mb} MB`], ['Maksimal loyiha', `${eff.max_project_minutes} daqiqa`], ['Kvota', `${eff.user_quota_mb} MB`], ['Bir vaqtdagi render', eff.max_concurrent_renders], ['Email tasdiqlash', eff.require_email_verification ? 'ha' : 'yo‘q'], ['Ro‘yxatdan o‘tish', eff.registration_open ? 'ochiq' : 'yopiq'], ['Texnik ishlar', eff.maintenance_mode ? 'YOQILGAN' : 'o‘chiq'], ['4K', eff.allow_4k ? 'ruxsat' : 'taqiq']].map(([a, b]) => h('div', { class: 'row sp small', style: 'padding:3px 0' }, h('span', { class: 'muted' }, a), h('span', null, b)))));
  });
}

/* ---------- E'lonlar ---------- */
async function pNotifs(body) {
  await load(body, async () => {
    const d = await api('GET', '/api/admin/notifications');
    const title = h('input', { type: 'text', maxlength: 140, disabled: !canWrite() }); const text = h('textarea', { rows: 4, maxlength: 3000, disabled: !canWrite() });
    const kind = h('select', { disabled: !canWrite() }, h('option', { value: 'announcement' }, 'E’lon'), h('option', { value: 'news' }, 'Yangilik'), h('option', { value: 'system' }, 'Tizim xabari'));
    const days = h('input', { type: 'number', min: 1, max: 365, placeholder: 'Muddatsiz', disabled: !canWrite() });
    const send = h('button', { class: 'btn', disabled: !canWrite(), onclick: async (e) => {
      if (!title.value.trim()) return toast('Sarlavhani kiriting', 'bad');
      if (await act(e.currentTarget, () => api('POST', '/api/admin/notifications', { title: title.value, body: text.value, kind: kind.value, expires_days: days.value ? Number(days.value) : null }), 'Barcha foydalanuvchilarga yuborildi')) pNotifs(body);
    } }, 'Barcha foydalanuvchilarga joylash');
    return h('div', { class: 'grid g2' }, h('div', { class: 'card' }, h('h3', { style: 'margin-top:0' }, 'Yangi e’lon'), field('Sarlavha', title), field('Matn', text), field('Turi', kind), field('Necha kun ko‘rinadi', days), send),
      h('div', null, d.notifications.length ? d.notifications.map((n) => h('div', { class: 'card', style: 'margin-bottom:10px' }, h('div', { class: 'row sp' }, h('strong', null, n.title), badge(n.kind)), h('p', { class: 'small', style: 'white-space:pre-wrap' }, n.body), h('div', { class: 'row sp' }, h('span', { class: 'muted small' }, `${fmtDate(n.created_at)} · o‘qigan: ${n.reads}`), h('button', { class: 'btn danger sm', disabled: !canWrite(), onclick: async (e) => { if (await confirmBox('E’lonni o‘chirish', n.title, true)) { if (await act(e.currentTarget, () => api('DELETE', `/api/admin/notifications/${n.id}`), 'O‘chirildi')) pNotifs(body); } } }, 'O‘chirish')))) : empty('E’lonlar yo‘q.')));
  });
}

/* ---------- Shablonlar ---------- */
async function pTemplates(body) {
  await load(body, async () => {
    const [d, st] = await Promise.all([api('GET', '/api/admin/templates'), api('GET', '/api/director/styles')]);
    const form = (t) => {
      const s = t ? t.settings : {};
      const I = { name: h('input', { type: 'text', value: t ? t.name : '', maxlength: 120 }), description: h('input', { type: 'text', value: t ? t.description : '', maxlength: 500 }),
        style_id: h('select', null, st.styles.map((x) => h('option', { value: x.id, selected: t && x.id === t.style_id }, x.name))),
        width: h('input', { type: 'number', value: s.width || 1920 }), height: h('input', { type: 'number', value: s.height || 1080 }),
        fps: h('select', null, [24, 25, 30, 50, 60].map((f) => h('option', { value: f, selected: f === (s.fps || 30) }, f))), target: h('input', { type: 'number', value: s.target_duration || '' }),
        enabled: h('input', { type: 'checkbox', checked: t ? !!t.enabled : true }) };
      const m = modal(t ? 'Shablonni tahrirlash' : 'Yangi shablon', h('div', null, field('Nomi', I.name), field('Tavsif', I.description), field('Uslub', I.style_id),
        h('div', { class: 'row' }, field('Kenglik', I.width), field('Balandlik', I.height), field('FPS', I.fps)), field('Maqsad davomiyligi (soniya)', I.target), h('label', { class: 'chk' }, I.enabled, 'Foydalanuvchilarga ko‘rinadi')), [
        h('button', { class: 'btn ghost', onclick: () => m.close() }, 'Bekor qilish'),
        h('button', { class: 'btn', onclick: async (e) => {
          const settings = { width: Number(I.width.value), height: Number(I.height.value), fps: Number(I.fps.value) }; if (I.target.value) settings.target_duration = Number(I.target.value);
          const payload = { name: I.name.value, description: I.description.value, style_id: I.style_id.value, settings, enabled: I.enabled.checked };
          if (await act(e.currentTarget, () => t ? api('PUT', `/api/admin/templates/${t.id}`, payload) : api('POST', '/api/admin/templates', payload), 'Saqlandi')) { m.close(); pTemplates(body); }
        } }, 'Saqlash')]);
    };
    return h('div', null, h('div', { class: 'row sp', style: 'margin-bottom:12px' }, h('p', { class: 'sub', style: 'margin:0' }, 'Foydalanuvchilar "Yangi loyiha" da tanlaydigan tayyor sozlamalar.'), h('button', { class: 'btn', disabled: !canWrite(), onclick: () => form(null) }, '+ Yangi shablon')),
      d.templates.length ? table(['Nomi', 'Uslub', 'O‘lcham', 'Holat', 'Amallar'], d.templates.map((t) => h('tr', null, h('td', null, h('div', null, t.name), h('div', { class: 'muted small' }, t.description)), h('td', null, t.style_id), h('td', { class: 'small' }, `${t.settings.width || '—'}×${t.settings.height || '—'} · ${t.settings.fps || '—'} FPS`), h('td', null, t.enabled ? badge('Faol', 'ok') : badge('Yashirin')),
        h('td', null, h('div', { class: 'row' }, h('button', { class: 'btn ghost sm', disabled: !canWrite(), onclick: () => form(t) }, 'Tahrirlash'), h('button', { class: 'btn danger sm', disabled: !canWrite(), onclick: async (e) => { if (await confirmBox('Shablonni o‘chirish', t.name, true)) { if (await act(e.currentTarget, () => api('DELETE', `/api/admin/templates/${t.id}`), 'O‘chirildi')) pTemplates(body); } } }, 'O‘chirish')))))) : empty('Shablon yo‘q.'));
  });
}

/* ---------- Trendlar ---------- */
async function pTrends(body) {
  await load(body, async () => {
    const d = await api('GET', '/api/admin/trends');
    const form = (t) => {
      const I = { name: h('input', { type: 'text', value: t ? t.name : '', maxlength: 120 }), category: h('input', { type: 'text', value: t ? t.category : '', maxlength: 60 }),
        description: h('textarea', { rows: 2, value: t ? t.description : '' }), how: h('textarea', { rows: 3, value: t ? t.how_it_works : '' }),
        support: h('select', null, [['yes', 'Ha — dvigatel qila oladi'], ['partial', 'Qisman'], ['no', 'Yo‘q — hozircha mavjud emas']].map(([v, l]) => h('option', { value: v, selected: t ? t.engine_support === v : v === 'no' }, l))),
        url: h('input', { type: 'text', value: t && t.source_url ? t.source_url : '', placeholder: 'https://…' }), enabled: h('input', { type: 'checkbox', checked: t ? !!t.enabled : true }) };
      const m = modal(t ? 'Trendni tahrirlash' : 'Yangi trend', h('div', null, field('Nomi', I.name), field('Kategoriya', I.category), field('Tavsif', I.description), field('Qanday ishlaydi (halol tavsif)', I.how), field('Dvigatel qo‘llab-quvvatlashi', I.support), field('Manba havolasi (ixtiyoriy)', I.url), h('label', { class: 'chk' }, I.enabled, 'Foydalanuvchilarga ko‘rinadi')), [
        h('button', { class: 'btn ghost', onclick: () => m.close() }, 'Bekor qilish'),
        h('button', { class: 'btn', onclick: async (e) => {
          const payload = { name: I.name.value, category: I.category.value, description: I.description.value, how_it_works: I.how.value, engine_support: I.support.value, source_url: I.url.value || null, enabled: I.enabled.checked };
          if (await act(e.currentTarget, () => t ? api('PUT', `/api/admin/trends/${t.id}`, payload) : api('POST', '/api/admin/trends', payload), 'Saqlandi')) { m.close(); pTrends(body); }
        } }, 'Saqlash')]);
    };
    const sup = { yes: ['Ha', 'ok'], partial: ['Qisman', 'warn'], no: ['Yo‘q', 'bad'] };
    return h('div', null, h('div', { class: 'row sp', style: 'margin-bottom:12px' }, h('p', { class: 'sub', style: 'margin:0' }, 'Trendlar katalogi qo‘lda yuritiladi — internetdan avtomatik yangilanmaydi.'), h('button', { class: 'btn', disabled: !canWrite(), onclick: () => form(null) }, '+ Yangi trend')),
      d.trends.length ? table(['Trend', 'Kategoriya', 'Dvigatel', 'Manba', 'Amallar'], d.trends.map((t) => h('tr', null, h('td', null, h('div', null, t.name), h('div', { class: 'muted small' }, t.description)), h('td', null, t.category), h('td', null, badge(...sup[t.engine_support])), h('td', null, t.source), h('td', null, h('div', { class: 'row' }, h('button', { class: 'btn ghost sm', disabled: !canWrite(), onclick: () => form(t) }, 'Tahrirlash'), h('button', { class: 'btn danger sm', disabled: !canWrite(), onclick: async (e) => { if (await confirmBox('Trendni o‘chirish', t.name, true)) { if (await act(e.currentTarget, () => api('DELETE', `/api/admin/trends/${t.id}`), 'O‘chirildi')) pTrends(body); } } }, 'O‘chirish')))))) : empty('Trend yo‘q.'));
  });
}

/* ---------- Saqlash hajmi ---------- */
async function pStorage(body) {
  await load(body, async () => {
    const d = await api('GET', '/api/admin/storage');
    return h('div', null, h('div', { class: 'grid g4', style: 'margin-bottom:14px' },
      h('div', { class: 'card stat' }, h('div', { class: 'l' }, 'Bo‘sh disk'), h('div', { class: 'v' }, `${d.disk_free_gb} GB`), h('div', { class: 'muted small' }, `jami ${d.disk_total_gb} GB`)),
      h('div', { class: 'card stat' }, h('div', { class: 'l' }, 'Ma’lumotlar bazasi'), h('div', { class: 'v' }, fmtBytes(d.db_bytes))),
      h('div', { class: 'card stat' }, h('div', { class: 'l' }, 'Vaqtinchalik fayllar'), h('div', { class: 'v' }, fmtBytes(d.tmp_bytes)),
        h('button', { class: 'btn ghost sm', disabled: !canWrite(), onclick: async (e) => { if (await confirmBox('Tozalash', 'Eskirgan vaqtinchalik fayllar, egasiz fayl papkalari va tugagan renderlarning ish papkalari o‘chiriladi. Foydalanuvchi fayllari va tayyor natijalar o‘chirilmaydi.')) { const r = await act(e.currentTarget, () => api('POST', '/api/admin/storage/cleanup'), 'Tozalandi'); if (r) { toast(`Bo‘shatildi: ${fmtBytes(r.freed_bytes)}`, 'ok'); pStorage(body); } } } }, 'Xavfsiz tozalash'))),
      d.users.length ? table(['Foydalanuvchi', 'Fayllar', 'Soni', 'Render natijalari'], d.users.map((u) => h('tr', null, h('td', null, u.email), h('td', null, fmtBytes(u.assets_bytes)), h('td', null, u.asset_count), h('td', null, fmtBytes(u.renders_bytes))))) : empty('Ma’lumot yo‘q.'));
  });
}

/* ---------- Zaxira ---------- */
async function pBackups(body) {
  await load(body, async () => {
    const d = await api('GET', '/api/admin/backups');
    return h('div', null, h('div', { class: 'row sp', style: 'margin-bottom:12px' }, h('p', { class: 'sub', style: 'margin:0;max-width:720px' }, d.restore_note),
      h('button', { class: 'btn', disabled: !canWrite(), onclick: async (e) => { if (await act(e.currentTarget, () => api('POST', '/api/admin/backups'), 'Zaxira yaratildi va tekshirildi')) pBackups(body); } }, '+ Baza zaxirasini yaratish')),
      d.backups.length ? table(['Fayl', 'Hajmi', 'Yaratilgan', 'Amallar'], d.backups.map((b) => h('tr', null, h('td', null, b.name), h('td', null, fmtBytes(b.size_bytes)), h('td', { class: 'small' }, b.created),
        h('td', null, h('div', { class: 'row' }, h('a', { class: 'btn ghost sm', href: apiUrl(`/api/admin/backups/${encodeURIComponent(b.name)}/download`), download: b.name, 'aria-disabled': !canWrite() }, 'Yuklab olish'),
          h('button', { class: 'btn danger sm', disabled: !canWrite(), onclick: async (e) => { if (await confirmBox('Zaxirani o‘chirish', b.name, true)) { if (await act(e.currentTarget, () => api('DELETE', `/api/admin/backups/${encodeURIComponent(b.name)}`), 'O‘chirildi')) pBackups(body); } } }, 'O‘chirish')))))) : empty('Zaxira yo‘q. Birinchi zaxirani yarating.'));
  });
}

/* ---------- Jurnallar ---------- */
async function pLogs(body) {
  let tab = 'errors';
  const tabs = h('div', { class: 'tabs', role: 'tablist' }); const content = h('div');
  [['errors', 'Xatolar'], ['security', 'Xavfsizlik'], ['audit', 'Admin audit']].forEach(([id, label]) => tabs.append(h('button', { class: 'tab', role: 'tab', 'data-id': id, onclick: () => { tab = id; draw(); } }, label)));
  body.replaceChildren(tabs, content);
  async function draw() {
    tabs.querySelectorAll('.tab').forEach((b) => b.setAttribute('aria-selected', b.dataset.id === tab ? 'true' : 'false'));
    const token = navToken; content.replaceChildren(skeleton());
    try {
      if (tab === 'errors') {
        const d = await api('GET', '/api/admin/errors'); if (token !== navToken) return;
        content.replaceChildren(d.errors.length ? table(['Vaqt', 'Manba', 'Xabar', ''], d.errors.map((x) => h('tr', null, h('td', { class: 'small' }, fmtDate(x.created_at)), h('td', null, badge(x.source, 'bad')), h('td', null, x.message), h('td', null, x.details ? h('button', { class: 'btn ghost sm', onclick: () => { const m = modal('Xato tafsilotlari', h('pre', { class: 'log' }, x.details), [h('button', { class: 'btn ghost', onclick: () => m.close() }, 'Yopish')]); } }, 'Batafsil') : null)))) : empty('Xatolar yo‘q — yaxshi!'));
      } else if (tab === 'security') {
        const d = await api('GET', '/api/admin/security'); if (token !== navToken) return;
        content.replaceChildren(h('div', { class: 'row', style: 'margin-bottom:12px' }, d.summary_7d.map((s) => badge(`${s.kind}: ${s.n}`, 'info')), d.summary_7d.length ? h('span', { class: 'muted small' }, '(so‘nggi 7 kun)') : null),
          d.events.length ? table(['Vaqt', 'Hodisa', 'Email', 'IP'], d.events.map((x) => h('tr', null, h('td', { class: 'small' }, fmtDate(x.created_at)), h('td', null, badge(x.kind, /fail|locked|csrf|forbidden|rate/.test(x.kind) ? 'warn' : '')), h('td', null, x.email || '—'), h('td', { class: 'small' }, x.ip || '—')))) : empty('Hodisa yo‘q.'));
      } else {
        const d = await api('GET', '/api/admin/audit'); if (token !== navToken) return;
        content.replaceChildren(d.logs.length ? table(['Vaqt', 'Admin', 'Amal', 'Maqsad', 'Tafsilot'], d.logs.map((x) => h('tr', null, h('td', { class: 'small' }, fmtDate(x.created_at)), h('td', null, x.admin_email || '—'), h('td', null, badge(x.action, 'info')), h('td', { class: 'small' }, `${x.target_type || ''} ${x.target_id ? x.target_id.slice(0, 8) : ''}`), h('td', { class: 'small muted', style: 'max-width:320px;word-break:break-word' }, JSON.stringify(x.details).slice(0, 200))))) : empty('Audit yozuvlari yo‘q.'));
      }
    } catch (e) { if (e.status === 401) return showLogin(); content.replaceChildren(h('div', { class: 'err' }, e.message)); }
  }
  draw();
}

/* ---------- ishga tushirish ---------- */
(async function boot() {
  try {
    const d = await api('GET', '/api/auth/me');
    csrf = d.csrf_token; me = d.user; enter();
  } catch (e) {
    if (e.status === 401 || e.status === 403) showLogin(e.status === 403 ? e.message : '');
    else app.replaceChildren(h('div', { class: 'login-wrap' }, h('div', { class: 'login' }, h('h1', null, 'Backend bilan aloqa yo‘q'), h('p', null, e.message), h('button', { class: 'btn', onclick: () => location.reload() }, 'Qayta urinish'))));
  }
})();
