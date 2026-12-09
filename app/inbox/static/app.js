/* Lily Inbox. Talks only to /inbox/api (session cookie, same origin).
   Speed: every screen paints at once from memory, then refreshes quietly in the background;
   actions update the screen first and save in the background (rolled back if the save fails).
   Customers' text is untrusted: everything from the API is escaped before it reaches the page. */
'use strict';

const API = '/inbox/api';
const POLL_MS = 12000;
const URGENT_MIN = 15;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const REASONS = {
  under_24h: ['Booking in less than 24 hours', 'حجز خلال أقل من 24 ساعة'],
  period_full: ['The slot is full: allow one more?', 'الفترة ممتلئة'],
  outside_window_time: ['Delivery time outside the window', 'وقت خارج فترة التوصيل'],
  hostess_request: ['Hostess requested', 'طلب عاملة ضيافة'],
  tawziat_request: ['Stand Tawziat requested', 'طلب ستاند توزيعات'],
  add_to_existing_booking: ['Add to an existing booking', 'إضافة على حجز قائم'],
  unknown_area: ['Area not on the delivery list', 'منطقة غير معروفة'],
  stairs_check: ['Stairs need checking', 'التأكد من الدرج'],
  complaint: ['Complaint', 'شكوى'],
  delivery_issue: ['Delivery problem', 'مشكلة توصيل'],
  gift_order: ['Gift: contact the recipient?', 'طلب هدية'],
  other_policy: ['Special request', 'طلب خاص'],
  technical: ['Something went wrong', 'مشكلة تقنية'],
  booking_ready_for_payment: ['Ready for the payment link', 'حجز جاهز للدفع'],
  payment_proof_received: ['Payment proof received', 'وصل إشعار دفع'],
};
const MODE = { bot: 'Assistant', waiting_owner: 'Needs you', human: 'With you' };
const STAGE = { new: 'New chat', browsing: 'Looking at packages', collecting: 'Giving details', quoted: 'Bill sent',
  awaiting_payment: 'Waiting for payment', confirmed: 'Booked', hold_expired: 'Hold ran out' };
const FIELDS = [['package', 'Package'], ['date', 'Date'], ['slot', 'Period'], ['preferred_time', 'Preferred time'],
  ['customer_name', 'Name'], ['area', 'Area'], ['block', 'Block'], ['street', 'Street'], ['house', 'House'],
  ['floor', 'Floor'], ['stairs_wide', 'Wide stairs'], ['notes', 'Notes'], ['payment_method', 'Payment']];

const S = {
  route: { view: 'chats', id: null }, user: null,
  snap: null, convs: null, holds: [], threads: new Map(), decisions: { open: null, all: null }, decisionTab: 'open',
  rules: null, stats: null, settings: null, filter: '', search: '', known: null, timer: null, inflight: new Map(),
};

// ------------------------------------------------------------------ helpers
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const uid = (v) => (UUID.test(String(v || '')) ? String(v) : '');
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
const reason = (r) => (REASONS[r] || [r, ''])[0];
const reasonAr = (r) => (REASONS[r] || ['', ''])[1];
const touch = matchMedia('(pointer: coarse)').matches;

function minutesSince(iso) { return iso ? Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000)) : 0; }
function ago(iso) {
  if (!iso) return '';
  const m = minutesSince(iso);
  if (m < 1) return 'now';
  if (m < 60) return `${m} min`;
  if (m < 24 * 60) return `${Math.round(m / 60)} h`;
  return new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
}
function waited(iso) {
  const m = minutesSince(iso);
  if (m < 1) return 'just now';
  if (m < 60) return `waiting ${m} min`;
  if (m < 24 * 60) return `waiting ${Math.round(m / 60)} h`;
  return `since ${new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })}`;
}
const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : '');
const when = (iso) => (iso ? new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '');
function dayLabel(iso) {
  const d = new Date(iso); const today = new Date(); const y = new Date(); y.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return 'Today';
  if (d.toDateString() === y.toDateString()) return 'Yesterday';
  return d.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' });
}
function initial(name, phone) {
  const n = String(name || '').replace(/[()（）\s]/g, '');
  return esc(n ? Array.from(n)[0] : String(phone || '#').slice(-2));
}
function needsYou(c) { return c.open_alerts > 0 || c.drafts > 0 || c.mode === 'waiting_owner'; }
function unread(c) { return c.last_customer_msg_at && (!c.last_bot_msg_at || new Date(c.last_customer_msg_at) > new Date(c.last_bot_msg_at)); }

let toastTimer;
function toast(msg, err) {
  const t = $('toast');
  t.textContent = msg; t.className = 'toast' + (err ? ' err' : ''); t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 3200);
}

async function api(path, body) {
  const opts = { method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.headers['X-Requested-With'] = 'lily-inbox';
    opts.body = JSON.stringify(body);
  }
  let res;
  try { res = await fetch(API + path, opts); } catch (e) { $('offline-notice').hidden = false; throw new Error("Can't reach the server"); }
  $('offline-notice').hidden = true;
  if (res.status === 401 && path !== '/login') { showLogin(); throw new Error('Please sign in again'); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Something went wrong (${res.status})`);
  return data;
}
// one request per path at a time (polling never piles up)
function once(path) {
  if (!S.inflight.has(path)) S.inflight.set(path, api(path).finally(() => S.inflight.delete(path)));
  return S.inflight.get(path);
}

function ask(title, text, opt = {}) {
  const dlg = $('sheet'); const input = $('sheet-input');
  $('sheet-title').textContent = title; $('sheet-text').textContent = text || '';
  input.hidden = !opt.input; input.value = opt.value || ''; input.placeholder = opt.placeholder || '';
  $('sheet-ok').textContent = opt.ok || 'OK';
  $('sheet-ok').className = 'btn ' + (opt.danger ? 'btn-rose' : 'btn-ink');
  return new Promise((resolve) => {
    const done = (v) => { dlg.close(); $('sheet-form').onsubmit = null; $('sheet-cancel').onclick = null; resolve(v); };
    $('sheet-form').onsubmit = (e) => {
      e.preventDefault();
      if (opt.input && opt.required && !input.value.trim()) { input.focus(); return; }
      done(opt.input ? input.value.trim() : true);
    };
    $('sheet-cancel').onclick = () => done(null);
    dlg.onclose = () => resolve(null);
    dlg.showModal();
    if (opt.input) input.focus();
  });
}

// ------------------------------------------------------------------ sign in
function showLogin() {
  clearInterval(S.timer);
  $('app').hidden = true; $('login').hidden = false;
  setTimeout(() => $('login-user').focus(), 30);
}
$('login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('login-error').textContent = ''; $('login-btn').disabled = true;
  try {
    const r = await api('/login', { username: $('login-user').value, password: $('login-pass').value });
    $('login-pass').value = '';
    start(r.user);
  } catch (err) { $('login-error').textContent = err.message; }
  $('login-btn').disabled = false;
});
$('logout').addEventListener('click', async () => { await api('/logout', {}).catch(() => {}); showLogin(); });

function start(user) {
  S.user = user;
  $('login').hidden = true; $('app').hidden = false;
  route();
  refresh();
  clearInterval(S.timer);
  S.timer = setInterval(() => { if (!document.hidden) refresh(true); }, POLL_MS);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && S.user) refresh(true); });

// ------------------------------------------------------------------ routing (#/chats/<id>)
function route() {
  const [, view = 'chats', id = null] = (location.hash || '#/chats').split('/');
  S.route = { view: ['chats', 'decisions', 'rules', 'overview'].includes(view) ? view : 'chats', id: uid(id) || null };
  document.querySelectorAll('[data-view]').forEach((v) => { v.hidden = v.dataset.view !== S.route.view; });
  document.querySelectorAll('[data-nav]').forEach((a) => a.classList.toggle('on', a.dataset.nav === S.route.view));
  $('view-chats').classList.toggle('has-chat', Boolean(S.route.id));
  $('details-col').classList.remove('open');
  paint();
  refresh(true);
}
window.addEventListener('hashchange', route);
function go(hash) { if (location.hash !== hash) location.hash = hash; else route(); }

// paint = draw from memory (instant); refresh = fetch and paint again
function paint() {
  paintChrome();
  const v = S.route.view;
  if (v === 'chats') { paintList(); paintThread(); }
  if (v === 'decisions') paintDecisions();
  if (v === 'rules') paintRules();
  if (v === 'overview') paintOverview();
}

async function refresh(quiet) {
  const v = S.route.view;
  const jobs = [once('/snapshot').then((s) => { S.snap = s; notifyNew(s.alerts); paintChrome(); if (v === 'chats') paintThread(); })];
  if (v === 'chats') {
    jobs.push(Promise.all([once('/conversations?limit=200'), once('/holds')]).then(([c, h]) => { S.convs = c; S.holds = h; paintList(); paintDetails(); }));
    if (S.route.id) { const id = S.route.id; jobs.push(once(`/conversations/${id}`).then((t) => { S.threads.set(id, t); if (S.route.id === id) paintThread(); })); }
  }
  if (v === 'decisions') {
    const st = S.decisionTab;
    jobs.push(once(`/alerts?status=${st}`).then((a) => { S.decisions[st] = a; paintDecisions(); }));
  }
  if (v === 'rules') jobs.push(once('/rules').then((r) => { S.rules = r; paintRules(); }));
  if (v === 'overview') {
    jobs.push(Promise.all([once('/stats'), once('/settings'), once('/holds')]).then(([st, se, h]) => { S.stats = st; S.settings = se; S.holds = h; paintOverview(); }));
  }
  const results = await Promise.allSettled(jobs);
  const failed = results.find((r) => r.status === 'rejected');
  if (failed && !quiet) toast(failed.reason.message, true);
}

// optimistic action: change the screen now, save in the background, undo on failure
async function act(change, call, okMsg) {
  const undo = change ? change() : null;
  paint();
  try {
    const r = await call();
    if (okMsg) toast(okMsg);
    refresh(true);
    return r ?? true;
  } catch (e) {
    if (undo) undo();
    paint();
    toast(e.message, true);
    return null;
  }
}

// ------------------------------------------------------------------ chrome (counts, mode, paused)
function paintChrome() {
  const s = S.snap;
  const decisions = s ? s.alerts.length : 0;
  const rules = s ? s.rules.length : 0;
  const unreadCount = S.convs ? S.convs.filter(unread).length : 0;
  for (const [a, b, n] of [['n-decisions', 'm-decisions', decisions], ['n-rules', 'm-rules', rules], ['n-chats', 'm-chats', unreadCount]]) {
    $(a).textContent = n || ''; $(b).textContent = n || '';
  }
  document.title = (decisions ? `(${decisions}) ` : '') + 'Lily Inbox';
  const mode = s ? s.bot_mode : null;
  const chip = $('mode-chip');
  chip.textContent = mode === 'auto' ? 'Replies on its own' : mode ? 'You approve replies' : '';
  chip.className = 'mode-chip ' + (mode || '');
  $('paused-notice').hidden = !(s && s.rules.some((r) => r.kind === 'pause_bot'));
}

function notifyNew(alerts) {
  const ids = new Set(alerts.map((a) => a.id));
  if (S.known && localStorage.getItem('lily-notify') === '1' && 'Notification' in window && Notification.permission === 'granted') {
    alerts.filter((a) => !S.known.has(a.id)).forEach((a) => {
      const n = new Notification(reason(a.reason), { body: `${a.customer_name || a.phone || ''}\n${a.summary || ''}`.slice(0, 180), tag: a.id });
      n.onclick = () => { window.focus(); go(`#/chats/${uid(a.conversation_id)}`); };
    });
  }
  S.known = ids;
}

// ------------------------------------------------------------------ chat list
document.querySelectorAll('#filters button').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('#filters button').forEach((x) => x.classList.toggle('on', x === b));
  S.filter = b.dataset.filter; paintList();
}));
$('search').addEventListener('input', (e) => { S.search = e.target.value.trim().toLowerCase(); paintList(); });

function paintList() {
  const box = $('conv-list');
  if (!S.convs) { box.innerHTML = '<div class="skeleton"></div>'.repeat(6); return; }
  const needs = S.convs.filter(needsYou).length;
  const unreadN = S.convs.filter(unread).length;
  $('list-summary').innerHTML = needs || unreadN
    ? [needs ? `<b>${needs} need${needs === 1 ? 's' : ''} you</b>` : '', unreadN ? `${unreadN} unread` : ''].filter(Boolean).join(', ')
    : 'Nothing waiting. The assistant has it covered.';
  let rows = S.convs;
  if (S.filter === 'needs') rows = rows.filter(needsYou);
  else if (S.filter === 'unanswered') rows = rows.filter(unread);
  else if (S.filter === 'human') rows = rows.filter((c) => c.mode === 'human');
  if (S.search) rows = rows.filter((c) => `${c.customer_name || ''} ${c.phone}`.toLowerCase().includes(S.search));
  if (!rows.length) { box.innerHTML = `<p class="list-empty">${S.search ? 'No chat matches that name or number.' : 'No chats here right now.'}</p>`; return; }
  box.innerHTML = rows.map((c) => {
    const last = [c.last_customer_msg_at, c.last_bot_msg_at].filter(Boolean).sort().pop();
    const state = c.open_alerts ? `<span class="tag saffron">${c.open_alerts} decision${c.open_alerts > 1 ? 's' : ''}</span>`
      : c.drafts ? `<span class="tag saffron">${c.drafts} to approve</span>`
      : `<span class="tag ${esc(c.mode)}">${esc(MODE[c.mode] || c.mode)}</span>`;
    return `<a class="conv${c.id === S.route.id ? ' on' : ''}${unread(c) ? ' unread' : ''}" href="#/chats/${uid(c.id)}">
      <span class="avatar">${initial(c.customer_name, c.phone)}</span>
      <span class="conv-name" dir="auto">${esc(c.customer_name || c.phone)}</span>
      <span class="conv-time">${ago(last)}</span>
      <span class="conv-line">${state}${c.role === 'gift_recipient' ? `<span class="tag">${icon('gift')}Gift</span>` : ''}<span class="stage-text">${esc(STAGE[c.stage] || c.stage)}</span></span>
    </a>`;
  }).join('');
}

// ------------------------------------------------------------------ thread
function paintThread() {
  const id = S.route.id;
  $('thread-empty').hidden = Boolean(id);
  $('thread').hidden = !id;
  if (!id) { paintDetails(); return; }
  const t = S.threads.get(id);
  const fromList = S.convs && S.convs.find((c) => c.id === id);
  const c = (t && t.conversation) || fromList;
  if (!c) { $('messages').innerHTML = '<div class="skeleton"></div>'.repeat(4); return; }
  $('t-avatar').innerHTML = initial(c.customer_name, c.phone);
  $('t-name').textContent = c.customer_name || c.phone;
  $('t-phone').textContent = c.phone;
  $('t-mode').textContent = MODE[c.mode] || c.mode;
  $('t-mode').className = `tag ${c.mode}`;
  $('t-wa').href = 'https://wa.me/' + String(c.phone).replace(/\D/g, '');

  const open = (t ? t.alerts.filter((a) => a.status === 'open') : (S.snap ? S.snap.alerts.filter((a) => a.conversation_id === id) : []));
  $('t-decisions').innerHTML = open.map((a) => decisionStrip(a, c)).join('');
  bindDecisionButtons($('t-decisions'));

  const box = $('messages');
  if (!t) { box.innerHTML = '<div class="skeleton"></div>'.repeat(4); paintTools(c, 0); paintDetails(); return; }
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  const fresh = box.dataset.id !== id;
  const msgs = [...t.messages].sort((a, b) => new Date(a.created_at) - new Date(b.created_at));
  let day = ''; let prev = null;
  box.innerHTML = msgs.map((m) => {
    const d = new Date(m.created_at).toDateString();
    const sep = d !== day ? `<div class="day">${dayLabel(m.created_at)}</div>` : '';
    const same = !sep && prev && prev.direction === m.direction && prev.author === m.author && !prev.is_draft && !m.is_draft;
    day = d; prev = m;
    return sep + bubble(m, same);
  }).join('') || '<p class="list-empty">No messages yet.</p>';
  box.dataset.id = id;
  box.querySelectorAll('[data-draft]').forEach((b) => b.addEventListener('click', () => draftAction(b.dataset.id, b.dataset.draft)));
  box.querySelectorAll('[data-rate]').forEach((b) => b.addEventListener('click', () => rate(b.dataset.id, Number(b.dataset.rate), b)));
  box.querySelectorAll('img.b-media').forEach((img) => img.addEventListener('click', () => { $('lightbox-img').src = img.src; $('lightbox').hidden = false; }));
  if (fresh || atBottom) box.scrollTop = box.scrollHeight;

  const drafts = msgs.filter((m) => m.is_draft).length;
  const bar = $('draft-bar');
  bar.hidden = drafts < 2;
  bar.innerHTML = drafts >= 2 ? `<span>${drafts} replies are waiting for you</span><button class="btn btn-lav btn-sm" type="button" id="send-all">Send all ${drafts}</button>` : '';
  if (drafts >= 2) $('send-all').onclick = () => convAction(id, 'drafts/approve-all');
  paintTools(c, drafts);
  paintDetails();
}

function bubble(m, same) {
  const mid = uid(m.id);
  const out = m.direction !== 'in';
  const kind = !out ? 'in' : m.is_draft ? 'out draft' : m.author === 'owner' ? 'out owner' : m.author === 'system' ? 'out system' : 'out';
  const who = !out ? '' : m.is_draft ? 'Waiting for your approval' : m.author === 'owner' ? 'You' : m.author === 'system' ? 'Automatic message' : '';
  let media = '';
  if (m.local_file && mid) {
    media = m.kind === 'image' ? `<img class="b-media" src="${API}/messages/${mid}/file" alt="Photo from the customer" loading="lazy">`
      : `<a class="b-file" href="${API}/messages/${mid}/file" target="_blank" rel="noopener">${icon('link')}Open the file</a>`;
  } else if (m.kind && m.kind !== 'text' && !m.text) {
    media = `<span class="muted small">${esc(m.kind === 'audio' ? 'Voice note' : m.kind)}</span>`;
  }
  const status = !out || m.is_draft ? '' : m._sending ? `<span class="muted">Sending</span>`
    : m.wa_status === 'failed' ? `<span class="fail">${icon('x')}Not delivered</span>`
    : m.wa_status === 'read' ? `<span class="read">${icon('checks')}</span>`
    : m.wa_status === 'delivered' ? icon('checks') : m.wa_status ? icon('check') : '';
  const rate = out && !m.is_draft && m.author === 'bot' && mid
    ? `<span class="rate"><button data-rate="1" data-id="${mid}" title="Good reply" aria-label="Good reply">👍</button><button data-rate="-1" data-id="${mid}" title="Needs work" aria-label="Needs work">👎</button></span>` : '';
  const actions = m.is_draft && mid ? `<div class="b-actions">
      <button class="btn btn-lav btn-sm" data-draft="approve" data-id="${mid}">${icon('send')}Send</button>
      <button class="btn btn-quiet btn-sm" data-draft="edit" data-id="${mid}">Edit</button>
      <button class="btn btn-quiet btn-sm" data-draft="discard" data-id="${mid}">Discard</button></div>` : '';
  return `<div class="bubble ${kind}${same ? ' same' : ''}${m._sending ? ' sending' : ''}${m.wa_status === 'failed' ? ' failed' : ''}" data-text="${esc(m.text || '')}">
    ${who ? `<div class="b-who">${who}</div>` : ''}${media}<div class="b-text" dir="auto">${esc(m.text || '')}</div>
    <div class="b-meta">${rate}<span>${clock(m.created_at)}</span>${status}</div>${actions}</div>`;
}

function paintTools(c, drafts) {
  const id = uid(c.id);
  const tools = [
    c.mode === 'human'
      ? `<button class="btn btn-lav btn-sm" data-conv="handback">${icon('return')}Give back to the assistant</button>`
      : `<button class="btn btn-quiet btn-sm" data-conv="takeover">${icon('hand')}Take over</button>`,
    `<button class="btn btn-quiet btn-sm" data-conv="payment-link">${icon('link')}Send payment link</button>`,
    `<button class="btn btn-quiet btn-sm" data-conv="deema-confirm">${icon('wallet')}Confirm Deema payment</button>`,
  ];
  $('composer-tools').innerHTML = tools.join('');
  $('composer-tools').querySelectorAll('[data-conv]').forEach((b) => b.addEventListener('click', () => convAction(id, b.dataset.conv)));
  $('composer-hint').textContent = c.mode === 'human' ? 'You are handling this chat. The assistant stays quiet until you give it back.'
    : 'Sending a message pauses the assistant for this chat until you give it back.';
}

function paintDetails() {
  const id = S.route.id;
  const body = $('details-body');
  if (!id) { body.innerHTML = '<p class="empty-note">Open a chat to see what the customer has told the assistant so far.</p>'; return; }
  const t = S.threads.get(id);
  const c = (t && t.conversation) || (S.convs && S.convs.find((x) => x.id === id));
  if (!c) { body.innerHTML = ''; return; }
  const d = c.booking_draft || {};
  const rows = FIELDS.filter(([k]) => d[k] !== undefined && d[k] !== null && d[k] !== '')
    .map(([k, label]) => `<dt>${label}</dt><dd dir="auto">${esc(typeof d[k] === 'object' ? JSON.stringify(d[k]) : d[k])}</dd>`).join('');
  const holds = S.holds.filter((h) => h.conversation_id === id).map((h) => `<div class="hold-card">
      <b dir="auto">${esc(h.package)}</b><span>${esc(h.booking_date)}, ${h.slot === 'morning' ? 'morning' : 'evening'}</span>
      <span class="muted small">${h.hold_type === 'payment' ? 'Held while they pay' : 'Held while they decide'}, until ${clock(h.expires_at)}</span></div>`).join('');
  const bill = d.quote && d.quote.text ? `<div><p class="side-label">Bill sent</p><div class="bill" dir="auto">${esc(d.quote.text)}</div></div>` : '';
  const past = t ? t.alerts.filter((a) => a.status !== 'open') : [];
  const history = past.length ? `<div><p class="side-label">Earlier decisions</p>${past.slice(0, 6).map((a) =>
    `<p class="small"><b>${esc(reason(a.reason))}</b>, ${esc(a.status)}${a.resolved_by ? ` by ${esc(a.resolved_by)}` : ''}${a.owner_note ? `<br><span class="muted" dir="auto">${esc(a.owner_note)}</span>` : ''}</p>`).join('')}</div>` : '';
  body.innerHTML = `
    <div><p class="side-label">Where they are</p><p>${esc(STAGE[c.stage] || c.stage)}${c.language === 'en' ? ', in English' : ''}</p></div>
    ${holds ? `<div><p class="side-label">Held slot</p>${holds}</div>` : ''}
    ${rows ? `<div><p class="side-label">Details so far</p><dl class="kv">${rows}</dl></div>` : '<p class="empty-note">No booking details yet.</p>'}
    ${bill}${history}`;
}

$('t-details-btn').addEventListener('click', () => $('details-col').classList.add('open'));
$('details-close').addEventListener('click', () => $('details-col').classList.remove('open'));
$('lightbox').addEventListener('click', () => { $('lightbox').hidden = true; });
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { $('lightbox').hidden = true; $('details-col').classList.remove('open'); }
});

// ------------------------------------------------------------------ decisions
function decisionStrip(a, c) {
  const urgent = minutesSince(a.created_at) >= URGENT_MIN;
  return `<div class="decision-strip${urgent ? ' urgent' : ''}">
    <div><div class="ds-title">${icon('decision')}${esc(reason(a.reason))}</div><div class="ds-wait">${waited(a.created_at)}</div></div>
    <div class="ds-actions">${decisionButtons(a)}</div>
    <div class="ds-summary" dir="auto">${esc(a.summary)}</div></div>`;
}
function decisionButtons(a) {
  const id = uid(a.id); const conv = uid(a.conversation_id);
  if (a.status !== 'open') return `<span class="tag">${esc(a.status === 'approved' ? 'Approved' : a.status === 'rejected' ? 'Declined' : 'Done')}${a.resolved_by ? ` by ${esc(a.resolved_by)}` : ''}</span>`;
  if (a.reason === 'booking_ready_for_payment') return `<button class="btn btn-lav btn-sm" data-pay="${conv}">${icon('link')}Send payment link</button><button class="btn btn-quiet btn-sm" data-alert="resolve" data-id="${id}">Done</button>`;
  if (a.reason === 'payment_proof_received') return `<button class="btn btn-lav btn-sm" data-deema="${conv}">${icon('wallet')}Confirm payment</button><button class="btn btn-quiet btn-sm" data-alert="resolve" data-id="${id}">Done</button>`;
  if (!a.blocking) return `<button class="btn btn-quiet btn-sm" data-alert="resolve" data-id="${id}">Done</button>`;
  return `<button class="btn btn-ink btn-sm" data-alert="approve" data-id="${id}">${icon('check')}Approve</button><button class="btn btn-rose btn-sm" data-alert="reject" data-id="${id}">Decline</button>`;
}
function bindDecisionButtons(root) {
  root.querySelectorAll('[data-alert]').forEach((b) => b.addEventListener('click', () => decide(b.dataset.id, b.dataset.alert)));
  root.querySelectorAll('[data-pay]').forEach((b) => b.addEventListener('click', () => convAction(b.dataset.pay, 'payment-link')));
  root.querySelectorAll('[data-deema]').forEach((b) => b.addEventListener('click', () => convAction(b.dataset.deema, 'deema-confirm')));
}

document.querySelectorAll('#alert-tabs button').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('#alert-tabs button').forEach((x) => x.classList.toggle('on', x === b));
  S.decisionTab = b.dataset.status; paintDecisions(); refresh(true);
}));

function paintDecisions() {
  const box = $('decision-list');
  const list = S.decisionTab === 'open' ? (S.decisions.open || (S.snap && S.snap.alerts)) : S.decisions.all;
  if (!list) { box.innerHTML = '<div class="skeleton"></div>'.repeat(3); return; }
  if (!list.length) { box.innerHTML = `<div class="empty-state"><b>Nothing waiting for you</b>The assistant is handling every chat on its own.</div>`; return; }
  box.innerHTML = list.map((a) => {
    const open = a.status === 'open';
    const urgent = open && minutesSince(a.created_at) >= URGENT_MIN;
    return `<article class="decision${open ? ' waiting' : ''}${urgent ? ' urgent' : ''}">
      <div><div class="d-title">${esc(reason(a.reason))}<span class="d-ar">${esc(reasonAr(a.reason))}</span></div>
        <div class="d-who"><span dir="auto">${esc(a.customer_name || '')}</span><span dir="ltr">${esc(a.phone || '')}</span>
        <span class="tag ${open ? (urgent ? 'rose' : 'saffron') : ''}">${open ? waited(a.created_at) : when(a.created_at)}</span>
        <a href="#/chats/${uid(a.conversation_id)}">Open the chat</a></div></div>
      <div class="d-actions">${decisionButtons(a)}</div>
      <div class="d-summary" dir="auto">${esc(a.summary)}</div>
      ${a.owner_note ? `<div class="d-note" dir="auto">Your note: ${esc(a.owner_note)}</div>` : ''}</article>`;
  }).join('');
  bindDecisionButtons(box);
}

function dropAlert(id) {
  const saved = { snap: S.snap && [...S.snap.alerts], open: S.decisions.open && [...S.decisions.open], threads: new Map() };
  if (S.snap) S.snap.alerts = S.snap.alerts.filter((a) => a.id !== id);
  if (S.decisions.open) S.decisions.open = S.decisions.open.filter((a) => a.id !== id);
  for (const [k, t] of S.threads) {
    if (t.alerts.some((a) => a.id === id)) { saved.threads.set(k, t.alerts); t.alerts = t.alerts.map((a) => (a.id === id ? { ...a, status: 'resolved' } : a)); }
  }
  return () => {
    if (S.snap && saved.snap) S.snap.alerts = saved.snap;
    S.decisions.open = saved.open;
    for (const [k, alerts] of saved.threads) { const t = S.threads.get(k); if (t) t.alerts = alerts; }
  };
}

async function decide(id, action) {
  if (!uid(id)) return;
  let note = null;
  if (action === 'approve') {
    note = await ask('Approve', 'Add a note for the assistant if it helps. It continues the chat with your answer.', { input: true, placeholder: 'e.g. Yes, we can deliver at 11', ok: 'Approve' });
    if (note === null) return;
  } else if (action === 'reject') {
    note = await ask('Decline', 'Tell the assistant why, and it will let the customer know kindly.', { input: true, placeholder: 'e.g. We are fully booked that day', ok: 'Decline', danger: true });
    if (note === null) return;
  }
  const msg = { approve: 'Approved. The assistant is replying to the customer.', reject: 'Declined. The assistant will tell the customer.', resolve: 'Marked as done' }[action];
  return act(() => dropAlert(id), () => api(`/alerts/${id}/${action}`, { note: note || null }), msg);
}

// ------------------------------------------------------------------ conversation actions
async function convAction(id, action) {
  id = uid(id);
  if (!id) return;
  if (action === 'payment-link') {
    const url = await ask('Send payment link', 'Paste the KNET or Deema link. The customer gets it on WhatsApp right away.', { input: true, placeholder: 'https://', required: true, ok: 'Send link' });
    if (!url) return;
    return act(null, () => api(`/conversations/${id}/payment-link`, { url }), 'Payment link sent');
  }
  if (action === 'deema-confirm') {
    if (!(await ask('Confirm Deema payment', 'The customer will be told their payment is confirmed.', { ok: 'Confirm payment' }))) return;
    return act(null, () => api(`/conversations/${id}/deema-confirm`, {}), 'Payment confirmed');
  }
  const setMode = (mode) => () => {
    const t = S.threads.get(id); const c = S.convs && S.convs.find((x) => x.id === id);
    const before = [t && t.conversation.mode, c && c.mode];
    if (t) t.conversation.mode = mode; if (c) c.mode = mode;
    return () => { if (t) t.conversation.mode = before[0]; if (c) c.mode = before[1]; };
  };
  if (action === 'takeover') return act(setMode('human'), () => api(`/conversations/${id}/takeover`, {}), 'You are handling this chat');
  if (action === 'handback') return act(setMode('bot'), () => api(`/conversations/${id}/handback`, {}), 'The assistant is back on this chat');
  if (action === 'drafts/approve-all') {
    return act(() => markDrafts(id, () => true), () => api(`/conversations/${id}/drafts/approve-all`, {}), 'All replies sent');
  }
}

function markDrafts(convId, pick, text) {
  const t = S.threads.get(convId);
  if (!t) return null;
  const before = t.messages;
  t.messages = t.messages.map((m) => (m.is_draft && pick(m) ? { ...m, is_draft: false, _sending: true, text: text ?? m.text } : m));
  return () => { t.messages = before; };
}

async function draftAction(mid, action) {
  if (!uid(mid)) return;
  const convId = S.route.id;
  if (action === 'discard') {
    return act(() => { const t = S.threads.get(convId); const before = t.messages; t.messages = t.messages.filter((m) => m.id !== mid); return () => { t.messages = before; }; },
      () => api(`/messages/${mid}/discard`, {}), 'Reply discarded');
  }
  let text = null;
  if (action === 'edit') {
    const el = document.querySelector(`[data-draft="edit"][data-id="${mid}"]`).closest('.bubble');
    text = await ask('Edit the reply', 'Change it as you like, then send it to the customer.', { input: true, value: el.dataset.text, required: true, ok: 'Send' });
    if (!text) return;
  }
  return act(() => markDrafts(convId, (m) => m.id === mid, text), () => api(`/messages/${mid}/approve`, { text }), 'Sent');
}

async function rate(mid, rating, btn) {
  if (!uid(mid)) return;
  let note = null;
  if (rating < 0) {
    note = await ask('What should change?', 'Your note helps improve the assistant.', { input: true, placeholder: 'Too long, wrong tone, wrong information…', ok: 'Save' });
    if (note === null) return;
  }
  btn.parentElement.querySelectorAll('button').forEach((b) => b.classList.toggle('chosen', b === btn));
  try { await api(`/messages/${mid}/feedback`, { rating, note: note || null }); toast('Thanks, noted'); } catch (e) { toast(e.message, true); }
}

const compose = $('compose');
compose.addEventListener('input', () => { compose.style.height = 'auto'; compose.style.height = Math.min(compose.scrollHeight, 180) + 'px'; });
compose.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !touch) { e.preventDefault(); $('composer').requestSubmit(); } });
$('composer').addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = compose.value.trim(); const id = uid(S.route.id);
  if (!text || !id) return;
  compose.value = ''; compose.style.height = 'auto';
  const ok = await act(() => {
    const t = S.threads.get(id); const c = S.convs && S.convs.find((x) => x.id === id);
    const temp = { id: 'tmp', direction: 'out', author: 'owner', kind: 'text', text, created_at: new Date().toISOString(), _sending: true };
    const before = t && [t.messages, t.conversation.mode]; const beforeMode = c && c.mode;
    if (t) { t.messages = [...t.messages, temp]; t.conversation.mode = 'human'; }
    if (c) c.mode = 'human';
    return () => { if (t) { t.messages = before[0]; t.conversation.mode = before[1]; } if (c) c.mode = beforeMode; compose.value = text; };
  }, () => api(`/conversations/${id}/messages`, { text }));
  if (ok) $('messages').scrollTop = $('messages').scrollHeight;
});

// ------------------------------------------------------------------ rules
function paintRules() {
  const r = S.rules;
  const active = r ? r.active : (S.snap ? S.snap.rules : null);
  if (!active) { $('rules-active').innerHTML = '<div class="skeleton"></div>'; return; }
  const on = (kind, pkg) => active.find((x) => x.kind === kind && (!pkg || (x.value && x.value.package === pkg)));
  const sw = (el, kind, title, textOn, textOff, alarm) => {
    const rule = on(kind);
    const enabled = !rule; // the switch shows "working normally"
    el.innerHTML = `<div><b>${title}</b><span>${enabled ? textOn : textOff}</span></div>
      <button class="switch${alarm ? ' off-is-alarm' : ''}" role="switch" aria-checked="${enabled}" aria-label="${title}"></button>`;
    el.querySelector('button').onclick = async () => {
      if (rule) return act(() => removeRule(rule.id), () => api(`/rules/${uid(rule.id)}/cancel`, {}), `${title}: back on`);
      if (kind === 'pause_bot' && !(await ask('Pause the assistant?', 'It stops replying to every customer until you turn it back on.', { ok: 'Pause', danger: true }))) return;
      return act(() => addRuleLocal(kind, {}), () => api('/rules', { kind }), `${title}: paused`);
    };
  };
  sw($('sw-bot'), 'pause_bot', 'Assistant replies', 'Replying to customers', 'Paused. Every chat waits for you.', true);
  sw($('sw-deema'), 'pause_deema', 'Deema payments', 'Offered at the bill', 'Paused. Only the payment link is offered.');
  if (r) {
    $('pkg-switches').innerHTML = r.packages.map((p) => {
      const rule = on('pause_package', p.key);
      return `<div class="switch-row"><div><b dir="auto">${esc(p.name_ar)}</b><span>${esc(p.name_en)}${rule ? ', paused' : ''}</span></div>
        <button class="switch" role="switch" aria-checked="${!rule}" aria-label="${esc(p.name_en)}" data-pkg="${esc(p.key)}"></button></div>`;
    }).join('');
    $('pkg-switches').querySelectorAll('[data-pkg]').forEach((b) => b.addEventListener('click', () => {
      const key = b.dataset.pkg; const rule = on('pause_package', key);
      if (rule) return act(() => removeRule(rule.id), () => api(`/rules/${uid(rule.id)}/cancel`, {}), 'Package back on');
      return act(() => addRuleLocal('pause_package', { package: key }), () => api('/rules', { kind: 'pause_package', value: { package: key } }), 'Package paused');
    }));
  }
  const row = (x, ended) => `<div class="rule${ended ? ' ended' : ''}"><div><div class="r-label" dir="auto">${esc(x.label)}</div>
      <div class="r-meta">Set by ${esc(x.created_by)} on ${when(x.created_at)}${x.ends_at ? `, ends ${when(x.ends_at)}` : ended ? '' : ', until you remove it'}${x.cancelled_at ? `, removed by ${esc(x.cancelled_by)}` : ''}</div></div>
      ${ended || !uid(x.id) ? '' : `<button class="btn btn-quiet btn-sm" data-cancel="${uid(x.id)}">Remove</button>`}</div>`;
  $('rules-active').innerHTML = active.length ? active.map((x) => row(x, false)).join('') : '<p class="empty-note">No changes active. The assistant works with its normal rules.</p>';
  $('rules-recent').innerHTML = r && r.recent.length ? r.recent.slice(0, 10).map((x) => row(x, true)).join('') : '<p class="empty-note">Nothing ended recently.</p>';
  $('rules-active').querySelectorAll('[data-cancel]').forEach((b) => b.addEventListener('click', () => act(() => removeRule(b.dataset.cancel), () => api(`/rules/${b.dataset.cancel}/cancel`, {}), 'Removed')));
}
function removeRule(id) {
  const before = [S.rules && S.rules.active, S.snap && S.snap.rules];
  if (S.rules) S.rules.active = S.rules.active.filter((x) => x.id !== id);
  if (S.snap) S.snap.rules = S.snap.rules.filter((x) => x.id !== id);
  return () => { if (S.rules) S.rules.active = before[0]; if (S.snap) S.snap.rules = before[1]; };
}
function addRuleLocal(kind, value) {
  const temp = { id: 'tmp-' + kind, kind, value, label: 'Saving…', created_by: S.user, created_at: new Date().toISOString() };
  const before = [S.rules && S.rules.active, S.snap && S.snap.rules];
  if (S.rules) S.rules.active = [...S.rules.active, temp];
  if (S.snap) S.snap.rules = [...S.snap.rules, temp];
  return () => { if (S.rules) S.rules.active = before[0]; if (S.snap) S.snap.rules = before[1]; };
}
$('close-btn').addEventListener('click', () => {
  const from = $('close-from').value; const to = $('close-to').value || from;
  if (!from) return toast('Choose the first day to close', true);
  act(null, () => api('/rules', { kind: 'close_dates', value: { from, to } }), 'Dates closed').then((r) => { if (r) { $('close-from').value = ''; $('close-to').value = ''; } });
});
$('note-btn').addEventListener('click', () => {
  const text = $('note-text').value.trim();
  if (!text) return toast('Write the instruction first', true);
  const until = $('note-until').value; // Kuwait local time
  act(null, () => api('/rules', { kind: 'note', value: { text }, ends_at: until ? `${until}:00+03:00` : null }), 'Instruction added')
    .then((r) => { if (r) { $('note-text').value = ''; $('note-until').value = ''; } });
});

// ------------------------------------------------------------------ overview
function paintOverview() {
  const st = S.stats;
  $('ov-sub').textContent = st ? `Updated at ${clock(new Date().toISOString())}` : 'Loading…';
  const fig = (num, label, sub, attention) => `<div class="figure${attention ? ' attention' : ''}"><div class="f-num">${num ?? '–'}</div><div class="f-label">${label}</div><div class="f-sub">${sub || ''}</div></div>`;
  $('figures').innerHTML = st ? [
    fig(st.chats_today, 'Chats today', `${st.chats_7_days} this week, ${st.chats_this_month} this month`),
    fig(st.open_alerts + st.drafts_waiting, 'Waiting for you', `${st.open_alerts} decisions, ${st.drafts_waiting} replies`, st.open_alerts + st.drafts_waiting > 0),
    fig(st.paid_whatsapp_bookings_this_month, 'Paid bookings', 'from WhatsApp this month'),
    fig(st.owner_answer_minutes_median != null ? `${st.owner_answer_minutes_median}m` : '–', 'Your answer time', 'typical, last 30 days'),
    fig(`$${Number(st.ai_cost_this_month_usd).toFixed(2)}`, 'AI cost this month', `${st.ai_replies_this_month} replies${st.ai_cost_per_reply_usd ? `, $${st.ai_cost_per_reply_usd} each` : ''}`),
  ].join('') : '<div class="figure"><div class="skeleton"></div></div>'.repeat(5);

  const mode = (S.snap && S.snap.bot_mode) || (S.settings && S.settings.editable.bot_mode.value);
  document.querySelectorAll('#mode-pick button').forEach((b) => {
    b.classList.toggle('on', b.dataset.mode === mode);
    b.onclick = async () => {
      if (b.dataset.mode === mode) return;
      const auto = b.dataset.mode === 'auto';
      if (!(await ask(auto ? 'Let the assistant reply on its own?' : 'Approve every reply yourself?',
        auto ? 'Customers will get answers right away, without waiting for you.' : 'Each reply will wait in the chat until you send it.', { ok: 'Switch' }))) return;
      act(() => { const before = S.snap && S.snap.bot_mode; if (S.snap) S.snap.bot_mode = b.dataset.mode; return () => { if (S.snap) S.snap.bot_mode = before; }; },
        () => api('/settings', { key: 'bot_mode', value: b.dataset.mode }), auto ? 'The assistant now replies on its own' : 'Replies now wait for your approval');
    };
  });
  if (S.settings) {
    const i = S.settings.info;
    const win = (w) => (w ? `${w.start} to ${w.end}, stays until ${w.ends_at}` : '–');
    $('facts').innerHTML = `<dt>Morning delivery</dt><dd>${esc(win(i.morning_window))}</dd><dt>Evening delivery</dt><dd>${esc(win(i.evening_window))}</dd>
      <dt>Slot held while deciding</dt><dd>${esc(i.soft_hold_minutes)} minutes</dd><dt>Slot held while paying</dt><dd>${esc(i.payment_hold_minutes)} minutes</dd>
      <dt>Reminder if you haven't answered</dt><dd>after ${esc(i.owner_alert_reminder_minutes)} minutes</dd>`;
  }
  $('holds').innerHTML = S.holds.length ? S.holds.map((h) => `<a class="hold-row" href="#/chats/${uid(h.conversation_id)}">
      <span><b dir="auto">${esc(h.package)}</b><br><span class="muted small">${esc(h.booking_date)}, ${h.slot === 'morning' ? 'morning' : 'evening'}</span></span>
      <span class="small"><span dir="auto">${esc(h.customer_name || h.phone)}</span><br><span class="muted">${h.hold_type === 'payment' ? 'paying' : 'deciding'}, until ${clock(h.expires_at)}</span></span></a>`).join('')
    : '<p class="empty-note">No slots are being held right now.</p>';
  const reasons = st ? Object.entries(st.alerts_30_days || {}) : [];
  const max = Math.max(1, ...reasons.map(([, n]) => n));
  $('reasons').innerHTML = reasons.length ? reasons.map(([k, n]) => `<div class="reason"><span>${esc(reason(k))}</span><span class="bar"><span data-pct="${Math.round((n / max) * 100)}"></span></span><span class="n">${n}</span></div>`).join('')
    : `<p class="empty-note">${st ? 'Nothing in the last 30 days.' : ''}</p>`;
  $('reasons').querySelectorAll('[data-pct]').forEach((el) => { el.style.width = `${el.dataset.pct}%`; });
}
$('notify-toggle').checked = localStorage.getItem('lily-notify') === '1';
$('notify-toggle').addEventListener('change', async (e) => {
  if (e.target.checked && 'Notification' in window && Notification.permission !== 'granted') {
    if ((await Notification.requestPermission()) !== 'granted') { e.target.checked = false; toast('This browser blocks notifications for the Inbox', true); }
  }
  localStorage.setItem('lily-notify', e.target.checked ? '1' : '0');
});

// ------------------------------------------------------------------ boot
(async () => {
  try { const me = await api('/me'); start(me.user); } catch (e) { showLogin(); }
})();
