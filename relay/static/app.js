// printgui on a phone: join a friend's printer by invitation, send photos and text as receipts,
// read the receipts friends send back. Protocol and keys: core.js. Everything else is here.
import { Pocket, PocketError, MemoryStore, parseInvite } from './core.js';

const W = 576;              // dots across 80 mm paper; receivers with narrower paper scale down
const DPM = 8;              // dots per mm
const MAX_PHOTOS = 4;
const MAX_PHOTO_H = 1024;   // a tall screenshot still fits in about 13 cm

/* ================================================================ words */
const T = {
  en: {
    tagline: 'Write to your friends’ thermal printers.',
    startHow: 'Open the invitation link a friend sent you, or scan the QR code on their invitation card.',
    pasteLabel: 'Or paste the invitation link here',
    open: 'Open', invitedBy: '{name} invites you', invitedTo: 'to write to their printer',
    yourName: 'What’s your name?', namePh: 'Your name', connect: 'Connect', connecting: 'Connecting…',
    e2e: 'Messages are encrypted on this phone. Only {name} can read them.',
    havePrinter: 'Have a printer with printgui? Paste this link there instead: Friends → Add a friend.',
    waiting: 'waiting for the printer to answer', printer: 'printer', phone: 'phone',
    waitingNote: 'You can write as soon as {name}’s printer answers.',
    waitingLong: 'Taking long? The printer may be off, or this invitation was already used. Ask {name} for a new one.',
    write: 'Write to {name}…', photo: 'Add photos', send: 'Send', sending: 'Sending…',
    willPrint: 'This is how it prints', cm: '{n} cm', darker: 'Darker', lighter: 'Lighter', remove: 'Remove',
    maxPhotos: 'Up to {n} photos in one message.',
    empty: 'Nothing here yet', emptyHow: 'Write to {name}: your message comes out of their printer.',
    sent: 'sent', printed: 'printed', seen: 'seen', failed: 'not sent',
    today: 'Today', yesterday: 'Yesterday',
    menu: 'Menu', friends: 'Friends', addFriend: 'Add a friend', addHow: 'Paste an invitation link from another friend.',
    yourNameTitle: 'Your name', save: 'Save', saved: 'Saved', language: 'Language',
    removeAsk: 'Remove {name}? Their printer stops accepting your messages.',
    keys: 'Your keys live only in this browser. If you clear its data, ask for a new invitation.',
    close: 'Close', noFriends: 'No friends yet.', unfriend: 'Remove',
    not_invite: 'This is not a printgui invitation.',
    damaged_invite: 'The invitation is damaged. Copy the whole link again.',
    invite_expired: 'This invitation has expired. Ask for a new one.',
    own_invite: 'This is your own invitation.',
    name_empty: 'Write your name first.',
    relay_unreachable: 'No connection. Check the internet and try again.',
    relay_error: 'The server answered with an error ({detail}).',
    too_many: 'Too many messages this hour. Wait a little.',
    mailbox_full: 'Your friend’s mailbox is full.',
    too_big: 'The message is too big. Remove a photo.',
    no_friend: 'This friend is gone.',
    error: 'Something went wrong ({detail}).',
  },
  ru: {
    tagline: 'Пиши друзьям прямо на их термопринтеры.',
    startHow: 'Открой ссылку-приглашение, которую прислал друг, или отсканируй QR-код с его карточки.',
    pasteLabel: 'Или вставь ссылку-приглашение сюда',
    open: 'Открыть', invitedBy: '{name} приглашает тебя', invitedTo: 'писать на свой принтер',
    yourName: 'Как тебя зовут?', namePh: 'Имя', connect: 'Подключиться', connecting: 'Подключаюсь…',
    e2e: 'Сообщения шифруются прямо в телефоне. Прочитать их сможет только {name}.',
    havePrinter: 'Есть свой принтер с printgui? Тогда вставь ссылку туда: «Друзья» → «Добавить друга».',
    waiting: 'ждём ответа принтера', printer: 'принтер', phone: 'телефон',
    waitingNote: 'Писать можно, как только принтер {name} ответит.',
    waitingLong: 'Долго? Возможно, принтер выключен или приглашение уже использовали. Попроси у {name} новое.',
    write: 'Напиши {name}…', photo: 'Добавить фото', send: 'Отправить', sending: 'Отправляю…',
    willPrint: 'Так напечатается', cm: '{n} см', darker: 'Темнее', lighter: 'Светлее', remove: 'Убрать',
    maxPhotos: 'В одном сообщении до {n} фото.',
    empty: 'Пока пусто', emptyHow: 'Напиши {name}: сообщение выйдет из принтера.',
    sent: 'отправлено', printed: 'напечатано', seen: 'просмотрено', failed: 'не отправлено',
    today: 'Сегодня', yesterday: 'Вчера',
    menu: 'Меню', friends: 'Друзья', addFriend: 'Добавить друга', addHow: 'Вставь ссылку-приглашение от другого друга.',
    yourNameTitle: 'Твоё имя', save: 'Сохранить', saved: 'Сохранено', language: 'Язык',
    removeAsk: 'Удалить {name}? Принтер перестанет принимать твои сообщения.',
    keys: 'Ключи хранятся только в этом браузере. Если очистить его данные, попроси новое приглашение.',
    close: 'Закрыть', noFriends: 'Друзей пока нет.', unfriend: 'Удалить',
    not_invite: 'Это не приглашение printgui.',
    damaged_invite: 'Приглашение повреждено. Скопируй ссылку целиком.',
    invite_expired: 'Срок приглашения истёк. Попроси новое.',
    own_invite: 'Это твоё собственное приглашение.',
    name_empty: 'Сначала напиши своё имя.',
    relay_unreachable: 'Нет связи. Проверь интернет и попробуй ещё раз.',
    relay_error: 'Сервер ответил ошибкой ({detail}).',
    too_many: 'Слишком много сообщений за час. Подожди немного.',
    mailbox_full: 'Почтовый ящик друга переполнен.',
    too_big: 'Сообщение слишком большое. Убери фото.',
    no_friend: 'Этого друга больше нет.',
    error: 'Что-то пошло не так ({detail}).',
  },
};
const prefs = (() => { try { return JSON.parse(localStorage.getItem('printgui-pocket') || '{}'); } catch { return {}; } })();
let lang = prefs.lang || ((navigator.language || 'en').toLowerCase().startsWith('ru') ? 'ru' : 'en');
const tr = (k, v = {}) => String(T[lang][k] ?? T.en[k] ?? k).replace(/\{(\w+)\}/g, (_, n) => v[n] ?? '');
const errText = (e) => e instanceof PocketError ? tr(e.code, { detail: e.detail }) : tr('error', { detail: e?.message || e });
function savePrefs() { try { localStorage.setItem('printgui-pocket', JSON.stringify(prefs)); } catch { /* private mode */ } }

/* ================================================================ dom helpers */
const $ = (s, r = document) => r.querySelector(s);
function h(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) e.append(kid);
  return e;
}
const ICONS = {
  camera: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M4 8h3l1.6-2.4h6.8L17 8h3v11H4z"/><circle cx="12" cy="13.2" r="3.6"/></svg>',
  send: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3.4 20.4 21 12 3.4 3.6 3.3 10l12.4 2-12.4 2z"/></svg>',
  menu: '<svg viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="19" cy="12" r="2"/></svg>',
};
const icon = (name) => { const s = h('span'); s.innerHTML = ICONS[name]; return s.firstChild; };
const slip = (content, extra = '') => h('div', { class: 'slipwrap ' + extra }, h('div', { class: 'slip' }, content));
const sleep = (ms, signal) => new Promise((ok) => {
  const t = setTimeout(ok, ms);
  signal?.addEventListener('abort', () => { clearTimeout(t); ok(); });
});

/* ================================================================ storage (IndexedDB) */
class IdbStore {
  static async open() {
    const db = await new Promise((ok, fail) => {
      const r = indexedDB.open('printgui-pocket', 1);
      r.onupgradeneeded = () => r.result.createObjectStore('kv');
      r.onsuccess = () => ok(r.result);
      r.onerror = () => fail(r.error);
    });
    return Object.assign(new IdbStore(), { db });
  }
  tx(mode, fn) {
    return new Promise((ok, fail) => {
      const t = this.db.transaction('kv', mode);
      const r = fn(t.objectStore('kv'));
      t.oncomplete = () => ok(r?.result);
      t.onerror = () => fail(t.error);
    });
  }
  get(k) { return this.tx('readonly', (s) => s.get(k)); }
  set(k, v) { return this.tx('readwrite', (s) => s.put(v, k)); }
  del(k) { return this.tx('readwrite', (s) => s.delete(k)); }
}

/* ================================================================ receipts: render to 1 bit */
const canvas = (w, h2) => Object.assign(document.createElement('canvas'), { width: w, height: h2 });
const clamp = (v) => (v < 0 ? 0 : v > 255 ? 255 : v);
const FONT = (size) => `600 ${size}px "IBM Plex Sans", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`;

function resizeTo(src, sw, sh, tw, th) {
  let cur = src, cw = sw, ch = sh;
  while (cw >= tw * 2 && ch >= th * 2) {             // halve first: smooth big downscales
    const nw = Math.round(cw / 2), nh = Math.round(ch / 2), c = canvas(nw, nh), x = c.getContext('2d');
    x.imageSmoothingQuality = 'high'; x.drawImage(cur, 0, 0, nw, nh);
    cur = c; cw = nw; ch = nh;
  }
  const out = canvas(tw, th), x = out.getContext('2d', { willReadFrequently: true });
  x.fillStyle = '#fff'; x.fillRect(0, 0, tw, th);      // transparency prints as paper
  x.imageSmoothingQuality = 'high'; x.drawImage(cur, 0, 0, tw, th);
  return x.getImageData(0, 0, tw, th).data;
}

function unsharp(v, w, h2, amount) {
  const sigma = 1.6, r = Math.ceil(sigma * 3), k = [];
  let ks = 0;
  for (let i = -r; i <= r; i++) { const g = Math.exp(-(i * i) / (2 * sigma * sigma)); k.push(g); ks += g; }
  for (let i = 0; i < k.length; i++) k[i] /= ks;
  const tmp = new Float32Array(v.length), blur = new Float32Array(v.length);
  for (let y = 0; y < h2; y++) for (let x = 0; x < w; x++) {
    let acc = 0;
    for (let i = -r; i <= r; i++) acc += v[y * w + (x + i < 0 ? 0 : x + i >= w ? w - 1 : x + i)] * k[i + r];
    tmp[y * w + x] = acc;
  }
  for (let y = 0; y < h2; y++) for (let x = 0; x < w; x++) {
    let acc = 0;
    for (let i = -r; i <= r; i++) acc += tmp[(y + i < 0 ? 0 : y + i >= h2 ? h2 - 1 : y + i) * w + x] * k[i + r];
    blur[y * w + x] = acc;
  }
  const a = amount / 100;
  for (let i = 0; i < v.length; i++) { const d = v[i] - blur[i]; if (d > 2 || d < -2) v[i] = clamp(v[i] + d * a); }
}

function diffuse(v, w, h2) {                           // Floyd-Steinberg, serpentine -> 1 = black dot
  const out = new Uint8Array(w * h2);
  for (let y = 0; y < h2; y++) {
    const ltr = (y & 1) === 0, dir = ltr ? 1 : -1;
    for (let n = 0; n < w; n++) {
      const x = ltr ? n : w - 1 - n, i = y * w + x, old = v[i], val = old < 128 ? 0 : 255;
      out[i] = val ? 0 : 1;
      const e = old - val;
      if (!e) continue;
      const xn = x + dir, xp = x - dir;
      if (xn >= 0 && xn < w) v[i + dir] += e * 7 / 16;
      if (y + 1 < h2) {
        if (xp >= 0 && xp < w) v[i + w - dir] += e * 3 / 16;
        v[i + w] += e * 5 / 16;
        if (xn >= 0 && xn < w) v[i + w + dir] += e / 16;
      }
    }
  }
  return out;
}

/** A photo as dots: the tuned printgui pipeline (autocontrast, gamma 1.4, paper-white clip, unsharp, diffusion). */
function photoDots(p, tone) {
  let tw = W, th = Math.max(1, Math.round(p.h * W / p.w));
  if (th > MAX_PHOTO_H) { tw = Math.max(8, Math.round(p.w * MAX_PHOTO_H / p.h)); th = MAX_PHOTO_H; }
  const key = `${tw}x${th}`;
  if (p.grayKey !== key) {
    const d = resizeTo(p.bitmap, p.w, p.h, tw, th);
    p.gray = new Float32Array(tw * th);
    for (let i = 0, j = 0; i < p.gray.length; i++, j += 4) p.gray[i] = 0.299 * d[j] + 0.587 * d[j + 1] + 0.114 * d[j + 2];
    p.grayKey = key;
  }
  const v = Float32Array.from(p.gray), n = v.length;
  const hist = new Uint32Array(256);
  for (let i = 0; i < n; i++) hist[clamp(Math.round(v[i]))]++;
  const cut = n * 0.01;
  let lo = 0, hi = 255, acc = 0;
  while (lo < 255 && (acc += hist[lo]) <= cut) lo++;
  acc = 0;
  while (hi > 0 && (acc += hist[hi]) <= cut) hi--;
  const span = hi > lo ? 255 / (hi - lo) : 1, off = hi > lo ? lo : 0;
  const B = tone * 2.55, lut = new Float32Array(256);
  for (let i = 0; i < 256; i++) {
    const x = clamp(i + B);
    lut[i] = x >= 240 ? 255 : 255 * Math.pow(x / 255, 1 / 1.4);
  }
  for (let i = 0; i < n; i++) v[i] = lut[clamp(Math.round((v[i] - off) * span))];
  unsharp(v, tw, th, 120);
  return { dots: diffuse(v, tw, th), w: tw, h: th };
}

function wrapText(ctx, text, maxW) {
  const lines = [];
  for (const para of text.replace(/\t/g, '    ').split('\n')) {
    let line = '';
    for (const word of para.split(' ')) {
      const cand = line ? line + ' ' + word : word;
      if (ctx.measureText(cand).width <= maxW) { line = cand; continue; }
      if (line) lines.push(line);
      line = '';
      for (const ch of word) {
        if (line && ctx.measureText(line + ch).width > maxW) { lines.push(line); line = ''; }
        line += ch;
      }
    }
    lines.push(line);
  }
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  return lines;
}

/** Text as dots: short notes come out big; letters stay crisp, colour emoji get dithered so they still show. */
function textDots(text) {
  const n = [...text.trim()].length;
  const size = n <= 16 ? 64 : n <= 48 ? 50 : n <= 160 ? 38 : 30;
  const m = canvas(8, 8).getContext('2d');
  m.font = FONT(size);
  const lines = wrapText(m, text.trim(), W - 8);
  const center = n <= 48 && lines.length <= 3;
  const lh = Math.round(size * 1.28), h2 = lines.length * lh + 6;
  const c = canvas(W, h2), x = c.getContext('2d', { willReadFrequently: true });
  x.fillStyle = '#fff'; x.fillRect(0, 0, W, h2);
  x.fillStyle = '#000'; x.font = FONT(size); x.textBaseline = 'middle'; x.textAlign = center ? 'center' : 'left';
  lines.forEach((ln, i) => x.fillText(ln, center ? W / 2 : 4, 3 + i * lh + lh / 2));
  const d = x.getImageData(0, 0, W, h2).data, v = new Float32Array(W * h2);
  for (let i = 0, j = 0; i < v.length; i++, j += 4) {
    const r = d[j], g = d[j + 1], b = d[j + 2], y = 0.299 * r + 0.587 * g + 0.114 * b;
    const colour = Math.max(r, g, b) - Math.min(r, g, b) > 40;
    v[i] = colour ? 255 * Math.pow(y / 255, 1.8) : (y < 160 ? 0 : 255);
  }
  return { dots: diffuse(v, W, h2), w: W, h: h2 };
}

/** The whole receipt: text first, then the photos, as one 1-bit picture W dots wide. */
function composeDots(text, photos, tone) {
  const parts = [];
  if (text.trim()) parts.push(textDots(text));
  for (const p of photos) parts.push(photoDots(p, tone));
  if (!parts.length) return null;
  const gap = 20, pad = 8;
  const H = pad * 2 + parts.reduce((s, p) => s + p.h, 0) + gap * (parts.length - 1);
  const dots = new Uint8Array(W * H);
  let y0 = pad;
  for (const p of parts) {
    const x0 = (W - p.w) >> 1;
    for (let y = 0; y < p.h; y++) dots.set(p.dots.subarray(y * p.w, (y + 1) * p.w), (y0 + y) * W + x0);
    y0 += p.h + gap;
  }
  return { dots, h: H };
}

function dotsCanvas({ dots, h: H }) {
  const c = canvas(W, H), x = c.getContext('2d'), id = x.createImageData(W, H), d32 = new Uint32Array(id.data.buffer);
  for (let i = 0; i < dots.length; i++) d32[i] = dots[i] ? 0xFF1C1C1A : 0xFFFFFFFF;
  x.putImageData(id, 0, 0);
  return c;
}

/* ---------------------------------------------------------------- 1-bit PNG */
const CRC = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; }
  return t;
})();
function crc32(bytes) { let c = 0xFFFFFFFF; for (const b of bytes) c = CRC[(c ^ b) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; }
function chunk(type, data) {
  const out = new Uint8Array(12 + data.length), v = new DataView(out.buffer);
  v.setUint32(0, data.length);
  out.set([...type].map((ch) => ch.charCodeAt(0)), 4);
  out.set(data, 8);
  v.setUint32(8 + data.length, crc32(out.subarray(4, 8 + data.length)));
  return out;
}

async function encodePng(img) {
  if (typeof CompressionStream === 'undefined') {                // old browsers: a normal PNG, a bit bigger
    const blob = await new Promise((ok) => dotsCanvas(img).toBlob(ok, 'image/png'));
    return new Uint8Array(await blob.arrayBuffer());
  }
  const stride = W / 8 + 1, raw = new Uint8Array(stride * img.h);
  for (let y = 0; y < img.h; y++) {
    const row = y * stride;                                      // filter byte 0, then 8 dots per byte, 1 = white
    for (let x = 0; x < W; x++) if (!img.dots[y * W + x]) raw[row + 1 + (x >> 3)] |= 0x80 >> (x & 7);
  }
  const z = new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new CompressionStream('deflate'))).arrayBuffer());
  const ihdr = new Uint8Array(13), v = new DataView(ihdr.buffer);
  v.setUint32(0, W); v.setUint32(4, img.h); ihdr.set([1, 0, 0, 0, 0], 8);
  const parts = [new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr), chunk('IDAT', z), chunk('IEND', new Uint8Array(0))];
  const out = new Uint8Array(parts.reduce((s, p) => s + p.length, 0));
  let o = 0;
  for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}

async function loadPhoto(file) {
  let bitmap;
  try { bitmap = await createImageBitmap(file); } catch {
    bitmap = await new Promise((ok, fail) => {
      const im = new Image();
      im.onload = () => ok(im); im.onerror = fail; im.src = URL.createObjectURL(file);
    });
  }
  const w = bitmap.width || bitmap.naturalWidth, h2 = bitmap.height || bitmap.naturalHeight;
  return { bitmap, w, h: h2, url: URL.createObjectURL(file) };
}

/* ================================================================ app state */
const app = $('#app');
const bc = 'BroadcastChannel' in self ? new BroadcastChannel('printgui-pocket') : null;
let pocket;
const ui = {
  friend: prefs.friend || null,        // the conversation on screen
  invite: null,                        // parsed invitation from the link, if any
  inviteText: '',
  joinError: '', busy: false,
  draft: { text: '', photos: [], tone: 0 }, sending: false, sendError: '',
  conn: '', fresh: new Set(), known: null, urls: new Map(),
  screen: '', since: 0,
};

function pickFriend() {
  const list = pocket.friends();
  if (!list.length) return null;
  if (!list.some((f) => f.id === ui.friend)) ui.friend = list[0].id;
  return list.find((f) => f.id === ui.friend);
}

function render() {
  const wantJoin = ui.invite && !(pocket.ready && pocket.state.friends[ui.invite.address]);
  const screen = wantJoin ? 'join' : pocket.friends().length ? 'chat' : 'start';
  if (screen !== ui.screen) { ui.screen = screen; app.replaceChildren(); }
  if (screen === 'join') return renderJoin();
  if (screen === 'start') return renderStart();
  return renderChat();
}

/* ---------------------------------------------------------------- start and join */
function renderStart() {
  if (app.childElementCount) return;
  const input = h('input', { class: 'input', type: 'url', inputmode: 'url', autocomplete: 'off', placeholder: 'https://…/#pg1:…' });
  const err = h('p', { class: 'err', hidden: true });
  const go = () => {
    try { ui.invite = parseInvite(input.value); ui.inviteText = input.value; ui.joinError = ''; render(); }
    catch (e) { err.textContent = errText(e); err.hidden = false; }
  };
  app.append(h('main', { class: 'screen' },
    slip(h('div', { class: 'card' }, h('div', { class: 'env', 'aria-hidden': 'true', text: '✉' }),
      h('h1', { text: 'printgui' }), h('p', { text: tr('tagline') }))),
    h('p', { text: tr('startHow') }),
    h('label', { class: 'field' }, tr('pasteLabel'), input),
    err,
    h('button', { class: 'btn', type: 'button', onclick: go, text: tr('open') })));
}

function renderJoin() {
  const inv = ui.invite;
  let form = $('#join');
  if (!form) {
    const name = h('input', { class: 'input', id: 'joinName', autocomplete: 'given-name', maxlength: '40',
                              placeholder: tr('namePh'), value: pocket.name || '' });
    form = h('form', { id: 'join', onsubmit: (e) => { e.preventDefault(); join(name.value); } },
      h('label', { class: 'field' }, tr('yourName'), name),
      h('p', { class: 'err', id: 'joinErr', hidden: true }),
      h('button', { class: 'btn primary', id: 'joinBtn', type: 'submit', text: tr('connect') }));
    app.append(h('main', { class: 'screen' },
      slip(h('div', { class: 'card' }, h('div', { class: 'env', 'aria-hidden': 'true', text: '✉' }),
        h('h1', { text: tr('invitedBy', { name: inv.name }) }), h('p', { text: tr('invitedTo') }))),
      form,
      h('p', { class: 'small', text: tr('e2e', { name: inv.name }) }),
      h('p', { class: 'small', text: tr('havePrinter') })));
    if (!pocket.name) setTimeout(() => name.focus(), 50);
  }
  const err = $('#joinErr');
  err.textContent = ui.joinError; err.hidden = !ui.joinError;
  const btn = $('#joinBtn');
  btn.disabled = ui.busy; btn.textContent = ui.busy ? tr('connecting') : tr('connect');
}

async function join(name) {
  if (ui.busy) return;
  ui.busy = true; ui.joinError = ''; render();
  try {
    const f = await pocket.accept(ui.inviteText, name);
    navigator.storage?.persist?.().catch(() => {});
    ui.friend = f.id; prefs.friend = f.id; savePrefs();
    ui.invite = null; ui.inviteText = ''; ui.since = Date.now();
    history.replaceState(null, '', location.pathname);         // the one-time secret leaves the address bar
    bc?.postMessage('changed');
    startPolling(true);
  } catch (e) {
    ui.joinError = errText(e);
  } finally {
    ui.busy = false;
    render();
  }
}

/* ---------------------------------------------------------------- the conversation */
function buildChat() {
  const photoInput = h('input', { type: 'file', accept: 'image/*', multiple: true, hidden: true, id: 'photoInput',
    onchange: async (e) => { await addPhotos([...e.target.files]); e.target.value = ''; } });
  const text = h('textarea', { class: 'text', id: 'text', rows: '1', enterkeyhint: 'enter', 'aria-label': tr('send'),
    oninput: (e) => { ui.draft.text = e.target.value; grow(e.target); schedulePreview(); },
    onkeydown: (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); send(); } } });
  app.append(
    h('header', { class: 'bar' },
      h('button', { class: 'who', id: 'who', type: 'button', onclick: openMenu },
        h('span', { class: 'led', id: 'led' }), h('span', { class: 'grow' }, h('b', { id: 'whoName' }), h('small', { id: 'whoSub' }))),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': tr('menu'), onclick: openMenu }, icon('menu'))),
    h('main', { class: 'feed', id: 'feed', 'aria-live': 'polite' }),
    h('footer', { class: 'dock' },
      h('div', { class: 'preview', id: 'preview', hidden: true }),
      h('p', { class: 'note', id: 'note', hidden: true }),
      h('div', { class: 'row' },
        h('button', { class: 'icon-btn', type: 'button', id: 'photoBtn', 'aria-label': tr('photo'), onclick: () => photoInput.click() }, icon('camera')),
        text,
        h('button', { class: 'send', type: 'button', id: 'sendBtn', 'aria-label': tr('send'), onclick: send }, icon('send'))),
      photoInput));
  text.value = ui.draft.text; grow(text);
}

function grow(t) { t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight + 2, 136) + 'px'; }

function renderChat() {
  if (!$('#feed')) buildChat();
  const f = pickFriend();
  $('#whoName').textContent = f.name;
  $('#whoSub').textContent = f.confirmed ? tr(f.device === 'phone' ? 'phone' : 'printer') : tr('waiting');
  $('#led').className = 'led ' + ui.conn;
  $('#text').placeholder = tr('write', { name: f.name });
  renderFeed(f);
  renderDock(f);
}

function dayLabel(t) {
  const d = new Date(t * 1000), today = new Date();
  const y = new Date(today); y.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return tr('today');
  if (d.toDateString() === y.toDateString()) return tr('yesterday');
  return d.toLocaleDateString(lang, { day: 'numeric', month: 'long' });
}
const clock = (t) => new Date(t * 1000).toLocaleTimeString(lang, { hour: '2-digit', minute: '2-digit' });

async function pngUrl(id) {
  if (ui.urls.has(id)) return ui.urls.get(id);
  const png = await pocket.png(id);
  const url = png ? URL.createObjectURL(new Blob([png], { type: 'image/png' })) : '';
  ui.urls.set(id, url);
  return url;
}

function renderFeed(f) {
  const feed = $('#feed');
  const list = pocket.messages(f.id);
  const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80;
  const sig = list.map((m) => m.id + m.status).join() + '|' + lang;
  if (feed.dataset.sig === sig && feed.dataset.friend === f.id) return;
  const fresh = feed.dataset.friend === f.id;
  feed.dataset.sig = sig; feed.dataset.friend = f.id;
  if (!list.length) {
    feed.replaceChildren(h('div', { class: 'empty' }, h('b', { text: tr('empty') }), tr('emptyHow', { name: f.name })));
    return;
  }
  const nodes = [];
  let lastDay = '';
  for (const m of list) {
    const day = dayLabel(m.time);
    if (day !== lastDay) { nodes.push(h('div', { class: 'day', text: day })); lastDay = day; }
    const img = h('img', { alt: '', decoding: 'async' });
    pngUrl(m.id).then((u) => { img.src = u; img.onload = () => { if (nearBottom || !fresh) feed.scrollTop = feed.scrollHeight; }; });
    const isFresh = fresh && m.dir === 'in' && ui.fresh.has(m.id);
    ui.fresh.delete(m.id);
    const status = m.dir === 'out' ? h('span', { class: m.status, text: ' · ' + tr(m.status) + (m.status === 'printed' ? ' ✓' : '') }) : null;
    nodes.push(h('div', { class: 'item ' + m.dir },
      h('button', { class: 'slipwrap' + (isFresh ? ' fresh' : ''), type: 'button', 'aria-label': `${m.name} ${clock(m.time)}`,
                    onclick: () => view(m.id) }, h('span', { class: 'slip' }, img)),
      h('div', { class: 'meta' }, clock(m.time), status)));
  }
  feed.replaceChildren(...nodes);
  if (nearBottom || !fresh) feed.scrollTop = feed.scrollHeight;
  if (!document.hidden) for (const m of list) if (m.dir === 'in' && m.status === 'new') pocket.markSeen(m.id).catch(() => {});
}

/* ---------------------------------------------------------------- composing */
let previewTimer = 0, composed = null;
function schedulePreview() { clearTimeout(previewTimer); previewTimer = setTimeout(renderPreview, 220); renderButtons(); }

async function addPhotos(files) {
  const room = MAX_PHOTOS - ui.draft.photos.length;
  ui.sendError = files.length > room ? tr('maxPhotos', { n: MAX_PHOTOS }) : '';
  for (const file of files.slice(0, Math.max(0, room))) {
    try { ui.draft.photos.push(await loadPhoto(file)); } catch { /* not a picture the browser can read */ }
  }
  renderPreview();
}

function renderPreview() {
  const box = $('#preview');
  if (!box) return;
  const { text, photos, tone } = ui.draft;
  composed = composeDots(text, photos, tone);
  if (!composed) { box.hidden = true; box.replaceChildren(); renderButtons(); return; }
  const c = dotsCanvas(composed);
  const cm = Math.round(composed.h / DPM / 5) / 2;
  const thumbs = h('div', { class: 'thumbs' }, photos.map((p, i) => h('div', { class: 'thumb' }, h('img', { src: p.url, alt: '' }),
    h('button', { type: 'button', 'aria-label': tr('remove'), text: '×', onclick: () => { ui.draft.photos.splice(i, 1); renderPreview(); } }))));
  const toneCtl = photos.length ? h('label', { class: 'tone' }, tr('darker'),
    h('input', { type: 'range', min: '-40', max: '40', step: '4', value: String(ui.draft.tone),
                 oninput: (e) => { ui.draft.tone = Number(e.target.value); schedulePreview(); } }), tr('lighter')) : null;
  box.replaceChildren(
    h('button', { class: 'slipwrap', type: 'button', 'aria-label': tr('willPrint'), onclick: () => viewCanvas(c) }, h('span', { class: 'slip' }, c)),
    h('div', { class: 'preview-side' }, h('div', {}, h('b', { text: tr('willPrint') }), h('div', { class: 'len', text: tr('cm', { n: cm.toLocaleString(lang) }) })),
      photos.length ? thumbs : null, toneCtl));
  box.hidden = false;
  renderButtons();
}

function renderDock(f) {
  const note = $('#note');
  let text = ui.sendError, bad = Boolean(ui.sendError);
  if (!f.confirmed) {
    text = tr('waitingNote', { name: f.name });
    if (ui.since && Date.now() - ui.since > 30000) text += ' ' + tr('waitingLong', { name: f.name });
    bad = false;
  }
  note.textContent = text; note.hidden = !text; note.className = 'note' + (bad ? ' bad' : '');
  renderButtons();
}

function renderButtons() {
  const f = pocket.state.friends[ui.friend];
  const btn = $('#sendBtn');
  if (!btn) return;
  const has = ui.draft.text.trim() || ui.draft.photos.length;
  btn.disabled = !f?.confirmed || ui.sending || !has;
  btn.setAttribute('aria-label', ui.sending ? tr('sending') : tr('send'));
}

async function send() {
  const f = pocket.state.friends[ui.friend];
  if (!f?.confirmed || ui.sending) return;
  clearTimeout(previewTimer);
  const img = composeDots(ui.draft.text, ui.draft.photos, ui.draft.tone);
  if (!img) return;
  ui.sending = true; ui.sendError = ''; renderButtons();
  try {
    const png = await encodePng(img);
    await pocket.send(ui.friend, png);
    for (const p of ui.draft.photos) URL.revokeObjectURL(p.url);
    ui.draft = { text: '', photos: [], tone: ui.draft.tone };
    const t = $('#text'); t.value = ''; grow(t);
    bc?.postMessage('changed');
  } catch (e) {
    ui.sendError = errText(e);
  } finally {
    ui.sending = false;
    renderPreview();
    render();
  }
}

/* ---------------------------------------------------------------- viewer and menu */
function overlay(content, cls = 'overlay') {
  const o = h('div', { class: cls, role: 'dialog', 'aria-modal': 'true', onclick: (e) => { if (e.target === o || cls === 'viewer') close(); } }, content);
  const key = (e) => { if (e.key === 'Escape') close(); };
  function close() { o.remove(); document.removeEventListener('keydown', key); }
  document.addEventListener('keydown', key);
  document.body.append(o);
  return close;
}
async function view(id) { overlay(h('img', { src: await pngUrl(id), alt: '' }), 'viewer'); }
function viewCanvas(c) { overlay(h('img', { src: c.toDataURL('image/png'), alt: '' }), 'viewer'); }

function openMenu() {
  let close;
  const nameIn = h('input', { class: 'input', value: pocket.name, maxlength: '40', autocomplete: 'given-name', 'aria-label': tr('yourNameTitle') });
  const nameBtn = h('button', { class: 'btn', type: 'button', text: tr('save'), onclick: async () => {
    try { nameIn.value = await pocket.setName(nameIn.value); nameBtn.textContent = tr('saved'); bc?.postMessage('changed'); }
    catch (e) { nameBtn.textContent = errText(e); }
  } });
  const addIn = h('input', { class: 'input', type: 'url', autocomplete: 'off', placeholder: 'https://…/#pg1:…', 'aria-label': tr('addFriend') });
  const addErr = h('p', { class: 'err', hidden: true });
  const addBtn = h('button', { class: 'btn', type: 'button', text: tr('open'), onclick: () => {
    try { ui.invite = parseInvite(addIn.value); ui.inviteText = addIn.value; ui.joinError = ''; close(); render(); }
    catch (e) { addErr.textContent = errText(e); addErr.hidden = false; }
  } });
  const friends = pocket.friends().map((f) => h('div', { class: 'friend' },
    h('button', { class: 'pick grow', type: 'button', onclick: () => { ui.friend = f.id; prefs.friend = f.id; savePrefs(); close(); render(); } },
      h('b', { text: f.name }), h('small', { text: f.confirmed ? tr(f.device === 'phone' ? 'phone' : 'printer') : tr('waiting') })),
    h('button', { class: 'linkbtn', type: 'button', text: tr('unfriend'), onclick: async () => {
      if (!confirm(tr('removeAsk', { name: f.name }))) return;
      await pocket.remove(f.id); bc?.postMessage('changed'); close(); render();
    } })));
  const langs = h('div', { class: 'pair' }, ['ru', 'en'].map((l) => h('button', {
    class: 'btn' + (l === lang ? ' primary' : ''), type: 'button', text: l === 'ru' ? 'Русский' : 'English',
    onclick: () => { lang = l; prefs.lang = l; savePrefs(); document.documentElement.lang = l; close(); ui.screen = ''; render(); } })));
  close = overlay(h('div', { class: 'sheet' }, h('div', { class: 'grab' }),
    h('h2', { text: tr('friends') }), friends.length ? friends : h('p', { class: 'small', text: tr('noFriends') }),
    h('h2', { text: tr('addFriend') }), h('p', { class: 'small', text: tr('addHow') }), h('div', { class: 'pair' }, addIn, addBtn), addErr,
    h('h2', { text: tr('yourNameTitle') }), h('div', { class: 'pair' }, nameIn, nameBtn),
    h('h2', { text: tr('language') }), langs,
    h('p', { class: 'small', text: tr('keys') }),
    h('button', { class: 'btn', type: 'button', text: tr('close'), onclick: () => close() })));
}

/* ================================================================ the mailbox */
let pollCtl = null;
function setConn(c) { if (ui.conn !== c) { ui.conn = c; const led = $('#led'); if (led) led.className = 'led ' + c; } }

function startPolling(force = false) {
  if (force) stopPolling();
  if (pollCtl || !pocket.ready || document.hidden) return;
  const ctl = (pollCtl = new AbortController()), signal = ctl.signal;
  const run = async () => {
    let wait = 0, backoff = 1;
    while (!signal.aborted && pocket.ready) {
      try {
        const before = new Set(pocket.messages().map((m) => m.id));
        const changed = await pocket.poll(wait, signal);
        setConn('on'); wait = 25; backoff = 1;
        if (changed) {
          await pocket.load();
          for (const m of pocket.messages()) if (!before.has(m.id) && m.dir === 'in') ui.fresh.add(m.id);
          bc?.postMessage('changed');
          render();
        } else if (ui.screen === 'chat') renderDock(pickFriend());
      } catch (e) {
        if (signal.aborted) break;
        setConn('off');
        await sleep(backoff * 1000, signal);
        backoff = Math.min(30, backoff * 2);
      }
    }
  };
  const go = navigator.locks ? navigator.locks.request('printgui-pocket-poll', { signal }, run) : run();
  Promise.resolve(go).catch(() => {}).finally(() => { if (pollCtl === ctl) pollCtl = null; });
}
function stopPolling() { pollCtl?.abort(); pollCtl = null; }

document.addEventListener('visibilitychange', async () => {
  if (document.hidden) return stopPolling();
  await pocket.load(); render(); startPolling();
});
bc?.addEventListener('message', async () => { await pocket.load(); render(); });
addEventListener('hashchange', () => { if (readInvite()) render(); });

/* ================================================================ start */
/** An invitation in the address (#pg1:...): join it, or open that conversation if we are friends already. */
function readInvite() {
  if (!location.hash.includes('pg1:')) return false;
  try { ui.invite = parseInvite(location.hash); ui.inviteText = location.hash; ui.joinError = ''; }
  catch (e) { ui.invite = null; ui.joinError = errText(e); }
  if (ui.invite && pocket.state.friends[ui.invite.address]) {
    ui.friend = ui.invite.address; prefs.friend = ui.friend; savePrefs(); ui.invite = null;
    history.replaceState(null, '', location.pathname);
  }
  return true;
}

async function main() {
  document.documentElement.lang = lang;
  let store;
  try { store = await IdbStore.open(); } catch { store = new MemoryStore(); }
  pocket = await new Pocket({
    store, relay: location.origin,
    lock: navigator.locks ? (name, fn) => navigator.locks.request(name, fn) : null,
    log: (m) => console.info('printgui:', m),
  }).load();
  readInvite();
  document.fonts?.load(FONT(40), 'Aa Яя').catch(() => {});
  render();
  startPolling();
}
main();
