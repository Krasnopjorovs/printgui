// printgui pocket: the printgui/1 friends protocol for a phone without a printer.
// No DOM in here, so the tests run it in Node against the Python printgui and relay.
//
// The phone keeps its keys (Ed25519 address + X25519 box key) in the browser. It joins by an
// invitation like any printgui, uses the relay that served the page as its own mailbox, sends
// receipts as 1-bit PNGs and shows the receipts friends send back.
import { ed25519, x25519, sha256, hkdf, randomBytes, chacha20poly1305 } from './crypto.js';

export const PROTO = 'printgui/1';
export const INVITE_PREFIX = 'pg1:';
export const MAX_PNG = 1_200_000;
const KEEP_MESSAGES = 300;
const KEEP_SEEN = 1000;

const enc = new TextEncoder();
const dec = new TextDecoder();

/** An error the user can act on; `code` picks the translated text, `detail` adds context. */
export class PocketError extends Error {
  constructor(code, detail = '') {
    super(detail ? `${code}: ${detail}` : code);
    this.code = code;
    this.detail = detail;
  }
}

// ------------------------------------------------------------------ encodings
export function b64u(bytes) {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function unb64u(s) {
  const b = atob(String(s).replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (s.length % 4)) % 4));
  const out = new Uint8Array(b.length);
  for (let i = 0; i < b.length; i++) out[i] = b.charCodeAt(i);
  return out;
}

const B32 = 'abcdefghijklmnopqrstuvwxyz234567';

export function base32(bytes) {
  let out = '', bits = 0, value = 0;
  for (const byte of bytes) {
    value = (value << 8) | byte; bits += 8;
    while (bits >= 5) { out += B32[(value >>> (bits - 5)) & 31]; bits -= 5; }
  }
  if (bits > 0) out += B32[(value << (5 - bits)) & 31];
  return out;
}

export function unbase32(s) {
  const out = [];
  let bits = 0, value = 0;
  for (const ch of String(s).toLowerCase()) {
    const v = B32.indexOf(ch);
    if (v < 0) throw new PocketError('bad_address');
    value = (value << 5) | v; bits += 5;
    if (bits >= 8) { out.push((value >>> (bits - 8)) & 255); bits -= 8; }
  }
  return new Uint8Array(out);
}

const hex = (b) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
const concat = (...parts) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
};
const cleanName = (s, fallback = '') => String(s ?? '').split(/\s+/).filter(Boolean).join(' ').slice(0, 40) || fallback;
const pubOf = (address) => {
  const b = unbase32(address);
  if (b.length !== 32) throw new PocketError('bad_address');
  return b;
};

/** Height of a PNG in pixels, from its IHDR chunk (0 if it is not a PNG). */
export function pngSize(png) {
  if (png.length < 24 || png[0] !== 0x89 || png[1] !== 0x50) return { w: 0, h: 0 };
  const v = new DataView(png.buffer, png.byteOffset, png.byteLength);
  return { w: v.getUint32(16), h: v.getUint32(20) };
}

// ------------------------------------------------------------------ invitations
/** Reads an invitation from a code ("pg1:...") or from a link that carries one ("https://relay/#pg1:..."). */
export function parseInvite(text) {
  let s = String(text ?? '');
  try { s = decodeURIComponent(s); } catch { /* keep as is */ }
  const at = s.indexOf(INVITE_PREFIX);
  if (at < 0) throw new PocketError('not_invite');
  const code = s.slice(at).replace(/\s+/g, '');
  let inv;
  try {
    inv = JSON.parse(dec.decode(unb64u(code.slice(INVITE_PREFIX.length))));
    pubOf(inv.a);
    if (unb64u(inv.b).length !== 32 || unb64u(inv.s).length !== 16) throw new Error('key size');
    if (!/^https?:\/\//.test(inv.r) || typeof inv.n !== 'string' || !Number.isFinite(Number(inv.e))) throw new Error('fields');
  } catch {
    throw new PocketError('damaged_invite');
  }
  return { relay: inv.r.replace(/\/+$/, ''), address: inv.a, box: inv.b, name: cleanName(inv.n, 'friend'),
           secret: inv.s, expires: Number(inv.e) };
}

// ------------------------------------------------------------------ storage
/** A store that keeps everything in memory (tests); the page uses IndexedDB with the same methods. */
export class MemoryStore {
  constructor() { this.m = new Map(); }
  async get(k) { return this.m.get(k); }
  async set(k, v) { this.m.set(k, v); }
  async del(k) { this.m.delete(k); }
}

const EMPTY = () => ({ identity: null, name: '', friends: {}, messages: [], seen: [] });

// ------------------------------------------------------------------ the pocket
export class Pocket {
  /**
   * store: { get, set, del } (async, values are structured-cloneable)
   * relay: this phone's mailbox relay, normally the origin that served the page
   * lock:  optional (name, fn) => Promise, e.g. navigator.locks.request, so two tabs never interleave
   */
  constructor({ store, relay, lock = null, fetchFn = null, log = () => {} }) {
    this.store = store;
    this.relay = String(relay).replace(/\/+$/, '');
    this.lock = lock || ((_name, fn) => fn());
    this.fetch = fetchFn || ((...a) => globalThis.fetch(...a));
    this.log = log;
    this.state = EMPTY();
    this.ed = null; this.x = null; this.address = ''; this.box = null;
  }

  async load() {
    this.state = { ...EMPTY(), ...((await this.store.get('state')) || {}) };
    const id = this.state.identity;
    if (id) {
      this.ed = unb64u(id.ed); this.x = unb64u(id.x);
      this.address = base32(ed25519.getPublicKey(this.ed));
      this.box = x25519.getPublicKey(this.x);
    }
    return this;
  }

  /** Re-read the state, change it, write it back: safe with several tabs open. */
  async mutate(fn) {
    return this.lock('printgui-pocket-state', async () => {
      await this.load();
      const out = await fn(this.state);
      await this.store.set('state', this.state);
      return out;
    });
  }

  get ready() { return Boolean(this.state.identity); }
  get name() { return this.state.name; }

  friends() {
    return Object.entries(this.state.friends)
      .map(([id, f]) => ({ id, ...f }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }

  messages(friend = null) {
    return this.state.messages.filter((m) => !friend || m.friend === friend);
  }

  async png(id) {
    return this.store.get('png:' + id);
  }

  async setName(name) {
    const clean = cleanName(name);
    if (!clean) throw new PocketError('name_empty');
    await this.mutate((st) => { st.name = clean; });
    return clean;
  }

  // ---------------------------------------------------------------- relay calls
  async call(base, method, path, payload = null, { timeout = 20000, signal = null } = {}) {
    const body = payload === null ? new Uint8Array(0) : enc.encode(JSON.stringify(payload));
    const ts = String(Math.floor(Date.now() / 1000));
    const signedPath = new URL(base).pathname.replace(/\/+$/, '') + path;
    const sig = ed25519.sign(enc.encode(`${method}\n${signedPath}\n${ts}\n${hex(sha256(body))}`), this.ed);
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeout);
    const stop = () => ctl.abort();
    signal?.addEventListener('abort', stop);
    let res;
    try {
      res = await this.fetch(base + path, {
        method, signal: ctl.signal, cache: 'no-store',
        body: method === 'POST' ? body : undefined,
        headers: { 'X-PG-Key': this.address, 'X-PG-Time': ts, 'X-PG-Sig': b64u(sig), 'Content-Type': 'application/json' },
      });
    } catch (e) {
      if (signal?.aborted) throw e;
      throw new PocketError('relay_unreachable', base);
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', stop);
    }
    let data = {};
    try { data = await res.json(); } catch { /* empty or not JSON */ }
    if (!res.ok) throw new PocketError(res.status === 429 ? 'too_many' : res.status === 507 ? 'mailbox_full' : 'relay_error',
                                       `${res.status} ${data.error || ''}`.trim());
    return data;
  }

  // ---------------------------------------------------------------- envelopes
  static signedPart(env) {
    return enc.encode([PROTO, env.from, env.to, env.id, env.box, env.eph, env.nonce, env.ct].join('\n'));
  }

  static key(shared, eph, boxTo, mid) {
    return hkdf(sha256, shared, concat(eph, boxTo), enc.encode(`${PROTO} ${mid}`), 32);
  }

  seal(to, toBox, mid, payload) {
    const eph = x25519.utils.randomSecretKey();
    const ephPub = x25519.getPublicKey(eph);
    const key = Pocket.key(x25519.getSharedSecret(eph, toBox), ephPub, toBox, mid);
    const nonce = randomBytes(12);
    const aad = enc.encode(`${this.address}|${to}|${mid}`);
    const ct = chacha20poly1305(key, nonce, aad).encrypt(enc.encode(JSON.stringify(payload)));
    const env = { v: 1, from: this.address, to, id: mid, box: b64u(this.box), eph: b64u(ephPub), nonce: b64u(nonce), ct: b64u(ct) };
    env.sig = b64u(ed25519.sign(Pocket.signedPart(env), this.ed));
    return env;
  }

  open(env) {
    if (env.v !== 1 || env.to !== this.address) throw new PocketError('not_for_me');
    if (!ed25519.verify(unb64u(env.sig), Pocket.signedPart(env), pubOf(env.from))) throw new PocketError('bad_signature');
    const eph = unb64u(env.eph);
    const key = Pocket.key(x25519.getSharedSecret(this.x, eph), eph, this.box, env.id);
    const aad = enc.encode(`${env.from}|${env.to}|${env.id}`);
    return JSON.parse(dec.decode(chacha20poly1305(key, unb64u(env.nonce), aad).decrypt(unb64u(env.ct))));
  }

  async post(to, toBox, relay, payload) {
    const mid = hex(randomBytes(16));
    const env = this.seal(to, typeof toBox === 'string' ? unb64u(toBox) : toBox, mid, payload);
    await this.call(relay, 'POST', '/v1/send', { to, id: mid, data: JSON.stringify(env) });
    return mid;
  }

  // ---------------------------------------------------------------- joining
  /** Accept an invitation (code or link) under `name`. Makes this phone's keys on first use. */
  async accept(text, name) {
    const inv = parseInvite(text);
    const me = cleanName(name);
    if (!me) throw new PocketError('name_empty');
    if (inv.expires < Date.now() / 1000) throw new PocketError('invite_expired');
    await this.mutate((st) => {
      if (!st.identity) st.identity = { ed: b64u(ed25519.utils.randomSecretKey()), x: b64u(x25519.utils.randomSecretKey()) };
      st.name = me;
    });
    await this.load();
    if (inv.address === this.address) throw new PocketError('own_invite');
    await this.post(inv.address, inv.box, inv.relay, {
      type: 'hello', invite: inv.secret, name: me, relay: this.relay, device: 'phone', sent: Math.floor(Date.now() / 1000),
    });
    await this.mutate((st) => {
      st.friends[inv.address] = { name: inv.name, box: inv.box, relay: inv.relay, since: Math.floor(Date.now() / 1000), confirmed: false };
    });
    this.log(`asked ${inv.name} to connect`);
    return { id: inv.address, ...this.state.friends[inv.address] };
  }

  async remove(id) {
    const f = this.state.friends[id];
    if (!f) return;
    await this.mutate((st) => { delete st.friends[id]; });
    try { await this.post(id, f.box, f.relay, { type: 'bye', sent: Math.floor(Date.now() / 1000) }); } catch { /* gone anyway */ }
  }

  // ---------------------------------------------------------------- messages
  async record(rec, png = null) {
    if (png) await this.store.set('png:' + rec.id, png);
    const dropped = await this.mutate((st) => {
      st.messages.push(rec);
      const old = st.messages.slice(0, Math.max(0, st.messages.length - KEEP_MESSAGES));
      st.messages = st.messages.slice(-KEEP_MESSAGES);
      return old;
    });
    for (const m of dropped) await this.store.del('png:' + m.id);
    return rec;
  }

  async updateMessage(id, changes) {
    return this.mutate((st) => {
      const m = st.messages.find((x) => x.id === id);
      if (m) Object.assign(m, changes);
      return m;
    });
  }

  /** Send a receipt (a 1-bit PNG, 576 dots wide) to a friend. */
  async send(id, png) {
    const f = this.state.friends[id];
    if (!f) throw new PocketError('no_friend');
    if (png.length > MAX_PNG) throw new PocketError('too_big');
    const mm = Math.round(pngSize(png).h / 8);
    const now = Math.floor(Date.now() / 1000);
    const mid = await this.post(id, f.box, f.relay, { type: 'message', name: this.name, sent: now, png: b64u(png), mm });
    return this.record({ id: mid, dir: 'out', friend: id, name: f.name, time: now, mm, status: 'sent' }, png);
  }

  /** Tell the sender that we have looked at their receipt. */
  async markSeen(mid) {
    const m = this.state.messages.find((x) => x.id === mid && x.dir === 'in');
    if (!m || m.status === 'seen') return;
    await this.updateMessage(mid, { status: 'seen' });
    const f = this.state.friends[m.friend];
    if (f) { try { await this.post(m.friend, f.box, f.relay, { type: 'seen', ref: mid }); } catch { /* best effort */ } }
  }

  // ---------------------------------------------------------------- the mailbox
  /** Fetch new envelopes (long-poll up to `wait` s), handle them, acknowledge. Returns how many changed something. */
  async poll(wait = 25, signal = null) {
    if (!this.ready) return 0;
    const nonce = hex(randomBytes(4));   // identical requests in the same second would look like a replay
    const got = await this.call(this.relay, 'GET', `/v1/inbox?wait=${wait}&n=${nonce}`, null, { timeout: (wait + 20) * 1000, signal });
    const ids = [];
    let changed = 0;
    for (const m of got.messages || []) {
      try { if (await this.handle(m)) changed++; } catch (e) { this.log(`dropped an envelope (${e.message})`); }
      ids.push(m.id);
    }
    if (ids.length) await this.call(this.relay, 'POST', '/v1/ack', { ids });
    return changed;
  }

  async handle(m) {
    const env = JSON.parse(m.data);
    const payload = this.open(env);
    const fresh = await this.mutate((st) => {
      if (st.seen.includes(env.id)) return false;
      st.seen = [...st.seen, env.id].slice(-KEEP_SEEN);
      return true;
    });
    if (!fresh) return false;
    const sender = env.from, kind = payload.type;
    const f = this.state.friends[sender];
    if (!f || f.box !== env.box) { this.log('ignored a message from someone who is not a friend'); return false; }
    const now = Math.floor(Date.now() / 1000);
    if (kind === 'welcome') {
      await this.mutate((st) => {
        Object.assign(st.friends[sender], { confirmed: true, last: now, name: cleanName(payload.name, f.name),
                                            device: payload.device === 'phone' ? 'phone' : 'printer' });
      });
      return true;
    }
    if (kind === 'message') {
      const png = unb64u(String(payload.png || ''));
      const { w, h } = pngSize(png);
      if (!w || png.length > MAX_PNG) throw new PocketError('bad_message');
      await this.mutate((st) => { st.friends[sender].last = now; });
      await this.record({ id: env.id, dir: 'in', friend: sender, name: f.name, time: now,
                          sent: Number(payload.sent) || now, mm: Math.round((h * 576) / w / 8), status: 'new' }, png);
      return true;
    }
    if (kind === 'printed' || kind === 'seen') {
      const m2 = this.state.messages.find((x) => x.id === payload.ref && x.dir === 'out');
      if (m2 && !(kind === 'seen' && m2.status === 'printed')) await this.updateMessage(m2.id, { status: kind });
      return Boolean(m2);
    }
    if (kind === 'bye') {
      await this.mutate((st) => { delete st.friends[sender]; });
      return true;
    }
    return false;
  }
}
