// Drives relay/static/core.js from the tests, one command per run, state kept in a JSON file.
//   node pocket_client.mjs STATE RELAY accept CODE NAME | poll WAIT | send NAME PNG | seen | png ID OUT | remove NAME | state
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { Pocket } from '../relay/static/core.js';

const [stateFile, relay, cmd, ...args] = process.argv.slice(2);

class FileStore {
  constructor(path) { this.path = path; this.data = existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) : {}; }
  async get(k) {
    const v = this.data[k];
    return v && v.$b !== undefined ? new Uint8Array(Buffer.from(v.$b, 'base64')) : structuredClone(v);
  }
  async set(k, v) {
    this.data[k] = v instanceof Uint8Array ? { $b: Buffer.from(v).toString('base64') } : structuredClone(v);
    writeFileSync(this.path, JSON.stringify(this.data));
  }
  async del(k) { delete this.data[k]; writeFileSync(this.path, JSON.stringify(this.data)); }
}

const p = await new Pocket({ store: new FileStore(stateFile), relay, log: (m) => console.error('pocket:', m) }).load();
const byName = (n) => p.friends().find((f) => f.name === n)?.id;
const summary = () => ({ address: p.address, name: p.name, friends: p.friends(), messages: p.messages() });

let out;
try {
  if (cmd === 'accept') out = await p.accept(args[0], args[1]);
  else if (cmd === 'poll') out = { changed: await p.poll(Number(args[0] || 0)), ...summary() };
  else if (cmd === 'send') out = await p.send(byName(args[0]), new Uint8Array(readFileSync(args[1])));
  else if (cmd === 'seen') { for (const m of p.messages()) if (m.dir === 'in') await p.markSeen(m.id); out = summary(); }
  else if (cmd === 'png') { writeFileSync(args[1], await p.png(args[0])); out = { ok: true }; }
  else if (cmd === 'remove') { await p.remove(byName(args[0])); out = summary(); }
  else if (cmd === 'state') out = summary();
  else throw new Error('unknown command ' + cmd);
} catch (e) {
  out = { error: e.code || 'error', detail: e.detail || e.message };
}
console.log(JSON.stringify(out));
