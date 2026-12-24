// A router for the page: the firmware's files as far as the page needs them, and the plugin's interface as
// CONTRACT.md describes it. Two comments in a config decide what the core makes of it:
//   // check: TEXT   the core objects        // fail: TEXT   it does not start
import { createServer } from 'node:http';
import { readFileSync } from 'node:fs';

const PLUGIN = new URL('../../plugin/', import.meta.url);
const sleep = ms => new Promise(done => setTimeout(done, ms));
const unwire = text => Buffer.from(text, 'base64url').toString();
const now = () => Math.floor(Date.now() / 1000);
// Stands in for a picture of the firmware.
const BACK = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><circle cx="20" cy="20" r="18" fill="#2b62ad" stroke="#dfe8eb" stroke-width="2"/><path d="M10 18l9-7v4c8 0 12 5 10 13-2-4-5-5-10-5v3z" fill="#fff"/></svg>';

export class Router {
  constructor() {
    this.requests = []; this.uploads = new Map(); this.lent = new Map();
    this.calm(); this.reset();
    this.server = createServer((request, response) => this.serve(request, response));
  }
  async listen() { await new Promise(done => this.server.listen(0, '127.0.0.1', done)); this.url = `http://127.0.0.1:${this.server.address().port}/Module_airbox.asp`; return this; }
  close() { this.server.closeAllConnections(); this.server.close(); }

  // What a test may change: how long the parts of an action take; how many milliseconds lie between what an action, such as
  // "poll", has done and its answer; how long the next files take to arrive; how long the next choices of a channel take before
  // they are stored; whether the storage is full; an error that every longer action ends with; and the time that files get.
  calm() { Object.assign(this, { skin: 'ASUSWRT', pause: 120, late: {}, reads: [], waits: [], uploads_late: [], full: false, refuse: null, finish: null, frozen: null }); }
  stamp() { return this.frozen ?? now(); }
  reset(configs = {}) {
    Object.assign(this, { configs: new Map(), active: '', phase: 'stopped', reason: '', text: '', since: now(), enabled: false, memory: 0, task: null, channel: 'beta', dpi: false, qos: false, left: false,
      core: { id: '1.15.0-beta.4-r1', edition: 'lite', arch: 'arm64', size: 9363456 }, generation: (this.generation || 100) + 1, log: '', broken: '', offers: {}, update: null });
    for (const [name, text] of Object.entries(configs)) { this.configs.set(name, { text, time: now() - 7200 }); this.active ||= name; }
  }
  run() { Object.assign(this, { phase: 'running', enabled: true, since: now() - 192 * 60, memory: 41 * 1024 }); }
  say(text, kind = 'c') { this.log += `${now()}\t${kind}\t${text}\n`; }

  // What the core makes of a text, in its words.
  check(name, text) {
    const said = /\/\/ check: (.*)/.exec(text); if (said) return said[1];
    const plain = text.replace(/"(?:\\.|[^"\\\n])*"|\/\/[^\n]*|\/\*[\s\S]*?\*\//g, m => m[0] === '"' ? m : m.replace(/[^\n]/g, ' ')).replace(/,(?=\s*[}\]])/g, ' ');
    try { JSON.parse(plain); return ''; } catch (error) {
      const place = /position (\d+)/.exec(error.message), at = place ? Number(place[1]) : plain.length - 1, before = plain.slice(0, at);
      return `decode config at ${name}: invalid character '${plain[at]}': row ${before.split('\n').length}, column ${at - before.lastIndexOf('\n')}`;
    }
  }
  async boot() {
    this.phase = 'starting'; await sleep(this.pause);
    const fail = /\/\/ fail: (.*)/.exec(this.configs.get(this.active)?.text || '');
    if (fail) { Object.assign(this, { phase: 'gaveup', reason: 'start', text: fail[1] }); this.say('FATAL ' + fail[1]); return fail[1]; }
    this.run(); this.since = now(); this.say('INFO sing-box started (3.20s)'); return '';
  }
  async halt() { this.phase = 'stopping'; await sleep(this.pause / 2); Object.assign(this, { phase: 'stopped', memory: 0 }); }

  async job(kind, name, work) {
    const id = this.id; this.task = { id, kind, state: 'running', message: '', name };
    (async () => {
      await sleep(this.pause);
      const result = this.refuse ? { state: 'failed', ...this.refuse } : await work(id) || {}, place = /row (\d+), column (\d+)/.exec(result.message || '');
      const task = { id, kind, state: 'ok', message: '', name, ...result, ...(place ? { row: Number(place[1]), column: Number(place[2]) } : {}) };
      const finish = this.finish; this.finish = null;
      this.task = finish ? await finish(task) : task;
    })();
    return { task: id };
  }
  async use(name) {
    const old = this.active, words = this.check(name, this.configs.get(name).text);
    if (words) { this.say(`检查 ${name}：没通过`, 'w'); return { state: 'failed', error: 'check_failed', message: words }; }
    if (this.full) return { state: 'failed', error: 'no_space' };
    this.active = name; if (!this.enabled) return;
    const worked = this.phase === 'running';
    await this.halt(); const failed = await this.boot();
    if (!failed) return;
    if (worked) { this.active = old; await this.halt(); await this.boot(); }
    return { state: 'failed', error: 'start_failed', message: failed };
  }
  async save(name, text) {
    const words = this.check(name, text), live = name === this.active && this.enabled;
    if (live && words) return { state: 'failed', error: 'check_failed', saved: false, message: words };
    if (this.full) return { state: 'failed', error: 'no_space', saved: false };
    this.configs.set(name, { text, time: this.stamp() });
    if (!live) return { saved: true, message: words };
    await this.halt(); const failed = await this.boot();
    return failed ? { state: 'failed', error: 'start_failed', saved: true, message: failed } : { saved: true };
  }
  async replace(channel, edition, core, seen, force) {
    const offer = this.offers[channel], size = edition === 'full' ? 14600000 : 9363456;
    this.shown = core;
    // As on the router: another page has replaced the core since this one looked.
    if (seen !== (this.core.id || '-')) return { state: 'failed', error: 'changed' };
    // As on the router: the core that the list offers by now is the one that is fetched, and the confirmation is only for the one that was shown.
    if (offer !== core) force = undefined;
    for (let k = 0; k <= 4; k++) { this.task = { ...this.task, stage: 'download', size, done: size * k / 4, core: offer }; await sleep(this.pause); }
    if (this.update && !(this.update.error === 'rejected' && force)) return { state: 'failed', core: offer, ...this.update };
    this.task = { ...this.task, stage: 'switch' }; await sleep(this.pause);
    this.core = { id: offer, edition, arch: 'arm64', size };
    if (this.enabled) { await this.halt(); await this.boot(); }
  }

  free(name) { const m = /^(.*?)(\.[^.]*)?$/.exec(name); let k = 2, n = name; while (this.configs.has(n)) n = `${m[1]}-${k++}${m[2] || ''}`; return n; }
  take(tag) { const key = `airbox-${tag}.up`, text = this.uploads.get(key); this.uploads.delete(key); return text; }

  async answer([action, ...args]) {
    const has = name => this.configs.has(name), busy = this.task?.state === 'running', name = args[0] && /^[\w-]+$/.test(args[0]) ? unwire(args[0]) : '';
    if (action === 'poll') return this.poll(args);
    if (action === 'log_clear') { this.log = ''; this.generation++; return {}; }
    if (action === 'channel') { await sleep(this.waits.shift() || 0); this.channel = args[0]; return {}; }
    if (action === 'read') { if (!has(name)) return 'not_found'; const file = `airbox-${this.id}.txt`; this.lent.set(file, this.configs.get(name).text); return { file }; }
    if (action === 'log_read') { const file = `airbox-${this.id}.txt`; this.lent.set(file, this.log); return { file }; }
    if (busy) return 'busy';
    switch (action) {
      case 'add': { const text = this.take(args[1]); if (text === undefined) return 'no_upload'; if (!/\.jsonc?$/i.test(name) || /^\.|\//.test(name)) return 'bad_name';
        if (this.configs.size >= 32) return 'too_many';
        const final = this.free(name); this.configs.set(final, { text, time: now() }); this.active ||= final; return { name: final }; }
      case 'copy': { const final = this.free(name); this.configs.set(final, { ...this.configs.get(name) }); return { name: final }; }
      case 'rename': { const to = unwire(args[1]); if (has(to)) return 'exists'; this.configs = new Map([...this.configs].map(([n, c]) => [n === name ? to : n, c])); if (this.active === name) this.active = to; return {}; }
      case 'remove': if (name === this.active) return 'in_use'; this.configs.delete(name); return {};
      case 'on': return this.job('on', '', async () => { this.enabled = true; const message = await this.boot(); return message ? { state: 'failed', error: 'start_failed', message } : {}; });
      case 'off': return this.job('off', '', async () => { this.enabled = false; await this.halt(); });
      case 'restart': return this.job('restart', '', async () => { await this.halt(); await this.boot(); });
      case 'use': if (!has(name)) return 'not_found'; return this.job('use', name, () => this.use(name));
      case 'save': { const text = this.take(args[1]); return this.job('save', name, () => this.save(name, text)); }
      case 'check': { const text = args[1] === '-' ? this.configs.get(name).text : this.take(args[1]);
        return this.job('check', name, async () => { const message = this.check(name, text); return message ? { state: 'failed', error: 'check_failed', message } : {}; }); }
      case 'core_check': return this.job('core_check', '', async () => { const offer = this.offers[args[0]]; if (this.update?.error === 'offline') return { state: 'failed', error: 'offline' };
        const installed = this.core.id || '-';
        return offer ? { relation: this.relation(offer, args[1]), installed, core: offer, edition: args[1], arch: 'arm64', size: args[1] === 'full' ? 14600000 : 9363456 } : { relation: 'none', installed }; });
      case 'core_update': return this.job('core_update', '', () => this.replace(...args));
      default: return 'bad_request';
    }
  }
  relation(offer, edition) { return offer === this.core.id && edition === this.core.edition ? 'same' : offer === this.core.id ? 'different' : offer > this.core.id ? 'newer' : 'older'; }
  poll([place, full]) {
    const [generation, at] = place.split(':'), reset = generation !== String(this.generation) || at === '0', bytes = Buffer.from(this.log), from = reset ? 0 : Number(at);
    return { phase: this.phase, for: now() - this.since, reason: this.reason, text: this.text, enabled: this.enabled, memory: this.memory, task: this.task, left: !!this.left,
      ...(full === '1' ? { active: this.active, configs: [...this.configs].map(([name, c]) => ({ name, size: Buffer.byteLength(c.text), time: c.time })), core: this.core, channel: this.channel, dpi: this.dpi, qos: this.qos } : {}),
      log: { at: `${this.generation}:${bytes.length}`, reset, text: bytes.subarray(from).toString() } };
  }

  async serve(request, response) {
    const path = new URL(request.url, 'http://x').pathname, chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = Buffer.concat(chunks), send = (text, type = 'text/plain; charset=utf-8') => { response.setHeader('Content-Type', type); response.end(text); };
    if (path.startsWith('/_')) {
      if (this.broken === 'offline') { request.socket.destroy(); return; }
      if (this.broken === 'login') return send('{ "result": -403 }', 'application/json');
    }
    if (path === '/_api/') {
      const { id, method, params } = JSON.parse(body); this.id = String(id);
      this.requests.push({ time: Date.now(), method, params });
      const result = await this.answer(params), text = JSON.stringify(typeof result === 'string' ? { ok: false, error: result } : { ok: true, ...result });
      if (this.late[params[0]]) await sleep(this.late[params[0]]);
      return send(JSON.stringify({ result: text }), 'application/json');
    }
    if (path === '/_upload') {
      const text = body.toString(), name = /filename="([^"]+)"/.exec(text)[1], start = text.indexOf('\r\n\r\n') + 4;
      // Each upload in turn may take its time.
      await sleep(this.uploads_late.shift() || 0);
      this.uploads.set(name, text.slice(start, text.lastIndexOf('\r\n--'))); return send('{"status":"ok"}');
    }
    if (path.startsWith('/_temp/')) { const lent = this.lent.get(path.slice(7)) ?? ''; await sleep(this.reads.shift() || 0); return send(lent); }
    // The firmware's web server drops the query of a script or a page. It looks for everything else under the whole address.
    if (request.url.includes('?') && !/\.(js|asp)$/.test(path)) { response.statusCode = 404; return send('<HTML>404 Not Found</HTML>', 'text/html'); }
    if (path === '/Module_airbox.asp') return send(readFileSync(new URL('webs/Module_airbox.asp', PLUGIN), 'utf8').replace('<% nvram_get("sc_skin"); %>', this.skin), 'text/html; charset=utf-8');
    if (/^\/res\/(airbox\.(js|css)|icon-airbox\.png)$/.test(path)) return send(readFileSync(new URL('.' + path, PLUGIN)), path.endsWith('js') ? 'text/javascript' : path.endsWith('css') ? 'text/css' : 'image/png');
    if (path === '/state.js') return send('var tabtitle = [[]], tablink = [[]]; function show_menu(hook) { tabtitle.push([]); tablink.push([]); hook();' + (this.broken === 'menu' ? ' throw new Error("the menu is broken");' : '') + ' }', 'text/javascript');
    if (/^\/images\/backprev(click)?\.png$/.test(path)) return send(BACK, 'image/svg+xml');
    if (path === '/index_style.css') return send('body { background-color:#21333e; margin:10px auto; } .content { width:998px; }', 'text/css');
    send('', path.endsWith('css') ? 'text/css' : path.endsWith('js') ? 'text/javascript' : 'text/plain');
  }
}
