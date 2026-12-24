/* Airbox: the plugin's page. CONTRACT.md describes the interface to the router. */
window.Airbox = (() => {
'use strict';
const $ = id => document.getElementById('ab-' + id);
const wait = ms => new Promise(done => setTimeout(done, ms));
const esc = text => text.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const icon = name => `<svg class="i" aria-hidden="true"><use href="#ab-i-${name}"/></svg>`;
// Leaves alone what is there already: a button that is pressed or has the focus has to stay the same button.
const put = (box, html) => { if (box.html !== html) box.innerHTML = box.html = html; };
const LINE = 20;            // height of a line in the editor
const PAINTED = 200000;     // longer texts are shown without colors, so that typing stays smooth

const EXAMPLE = `{
  "log": { "level": "info" },
  "dns": {
    "servers": [
      { "type": "https", "tag": "cn", "server": "223.5.5.5" },
      { "type": "fakeip", "tag": "fake", "inet4_range": "198.19.0.0/16" }
    ],
    "rules": [
      { "rule_set": "proxy-domains", "server": "fake" }
    ],
    "final": "cn"
  },
  "inbounds": [
    {
      "type": "tun",
      "address": ["172.19.0.1/30"],
      "auto_route": true,
      "auto_redirect": true,
      "include_interface": ["br0"],
      // 路由器开了 AiProtection 时需要这三行
      "auto_redirect_input_mark": "0x3",
      "auto_redirect_output_mark": "0x4",
      "auto_redirect_reset_mark": "0x5"
    }
  ],
  "outbounds": [
    { "type": "direct", "tag": "direct" },
    {
      "type": "vless",
      "tag": "proxy",
      "server": "example.com",
      "server_port": 443,
      "uuid": "00000000-0000-0000-0000-000000000000",
      "tls": { "enabled": true, "server_name": "example.com" }
    }
  ],
  "route": {
    "rules": [
      { "port": 53, "action": "hijack-dns" },
      { "ip_is_private": true, "action": "bypass" },
      { "rule_set": ["proxy-domains", "proxy-ips"], "outbound": "proxy" },
      { "network": ["tcp", "udp", "icmp"], "action": "bypass" } // 其余流量留在内核
    ],
    "rule_set": [
      { "type": "inline", "tag": "proxy-domains", "rules": [{ "domain_suffix": ["example.org"] }] },
      { "type": "inline", "tag": "proxy-ips", "rules": [{ "ip_cidr": ["203.0.113.0/24"] }] }
    ],
    "final": "direct",
    "auto_detect_interface": true,
    "default_domain_resolver": "cn"
  },
  "experimental": { "cache_file": { "enabled": true, "store_fakeip": true } }
}
`;

/* ---------- The router ---------- */

class Refused extends Error { constructor(code) { super(code); this.code = code; } }
const SAY = {
  offline: '连不上路由器，请稍后再试', login: '登录已过期，请刷新页面重新登录', busy: '有操作正在进行，请稍后再试',
  bad_name: '名字最长 64 个字，不能以点开头，也不能有斜杠', exists: '已经有同名的配置', not_found: '这份配置已经不在了',
  in_use: '使用中的配置不能删除', too_big: '文件超过 1 MiB', too_many: '最多放 32 份配置', no_space: '写不进去，存储空间可能满了',
  no_upload: '上传没有成功，请再试一次', bad_request: '插件不认识这个操作，请刷新页面', off: '开关已经关了，没有重启' };
const said = error => SAY[error.code] || SAY.offline;
const LOST = '没等到结果，请刷新页面看看', SILENT = '核心没有说明原因';
// Whether nobody knows what a longer action has done: its result is gone, or its process was ended on the way. For all else that fails the router names an error.
const unknown = task => task.state === 'lost' || task.state === 'failed' && !task.error;
// Why it did not do what it should.
const why = task => task.state === 'lost' ? LOST : SAY[task.error] || task.message || SILENT;

let number = Math.floor(Math.random() * 9e7), pending = 0, changes = 0;
async function ask(url, options = {}) {
  let answer;
  try { answer = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(20000), ...options }); } catch { throw new Refused('offline'); }
  if (!answer.ok) throw new Refused(answer.status === 401 || answer.status === 403 ? 'login' : 'offline');
  return answer;
}
async function call(...params) {
  number = number % 99999999 + 1;
  const answer = await ask('/_api/', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: number, method: 'airbox_api', params: params.map(String), fields: {} }) });
  let result;
  // Without a login the firmware answers with a number or with its login page.
  try { result = (await answer.json()).result; } catch { throw new Refused('login'); }
  if (result === -403) throw new Refused('login');
  try { if (typeof result === 'string') result = JSON.parse(result); } catch { throw new Refused('offline'); }
  if (!result || !result.ok) throw new Refused(result && result.error || 'offline');
  return result;
}
// The same for what changes something on the router. The polls need to know when that was.
async function change(...params) {
  pending++;
  try { return await call(...params); } finally { pending--; changes++; }
}
const wire = name => btoa(String.fromCharCode(...new TextEncoder().encode(name))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
async function upload(content) {
  const tag = String(1e8 + Math.floor(Math.random() * 8e8)), name = `airbox-${tag}.up`, form = new FormData(), blob = new Blob([content]);
  if (blob.size > 1048576) throw new Refused('too_big');
  form.append(name, blob, name);
  await ask('/_upload', { method: 'POST', body: form });
  return tag;
}
// A file that the router lends for a moment: a config, or the log.
const lent = async (...params) => (await ask('/_temp/' + (await call(...params)).file)).text();
const read = name => lent('read', wire(name));

// Longer actions: the router answers at once, and the result comes with a later poll.
const open_tasks = new Map();
async function operate(...params) {
  const { task } = await change(...params);
  S.task = { id: task, kind: params[0], state: 'running' };
  const result = new Promise(done => open_tasks.set(task, done));
  head(); rows(); soon();
  return result;
}

/* ---------- JSON with comments, checked the way the core does. It takes the names in any case: they come in small letters. ---------- */

function parse(src) {
  let i = 0; const n = src.length;
  const fail = (msg, at = i) => { throw { msg, at }; };
  const here = () => i >= n ? fail('unexpected end of JSON input', n - 1) : `'${src[i]}'`;
  const skip = () => { for (;;) {
    if (i < n && /\s/.test(src[i])) i++;
    else if (src.startsWith('//', i)) { while (i < n && src[i] !== '\n') i++; }
    else if (src.startsWith('/*', i)) { const end = src.indexOf('*/', i + 2); if (end < 0) fail('unexpected end of JSON input', n - 1); i = end + 2; }
    else return; } };
  const string = () => { const start = i++;
    while (src[i] !== '"') { if (i >= n) fail('unexpected end of JSON input', n - 1); if (src[i] === '\n') fail("invalid character '\\n' in string literal"); i += src[i] === '\\' ? 2 : 1; }
    i++;
    try { return JSON.parse(src.slice(start, i)); } catch (error) { if (error instanceof RangeError) throw error; fail('invalid string literal', start); } };
  const items = (end, one, after) => { i++; skip(); if (src[i] === end) { i++; return; }
    for (;;) { skip(); one(); skip(); if (src[i] === ',') { i++; skip(); if (src[i] !== end) continue; } if (src[i] === end) { i++; return; } fail(`invalid character ${here()} after ${after}`); } };
  // As deep as the core's decoder goes. A browser's stack may end before, and that counts the same.
  const value = (depth = 0) => { skip(); const c = src[i];
    if (depth >= 10000 && (c === '{' || c === '[')) fail('exceeded max depth');
    if (c === '{') { const found = {};
      items('}', () => { if (src[i] !== '"') fail(`invalid character ${here()} looking for beginning of object key string`);
        const key = string(); skip(); if (src[i] !== ':') fail(`invalid character ${here()} after object key`); i++; found[key.toLowerCase()] = value(depth + 1); }, 'object key:value pair');
      return found; }
    if (c === '[') { const found = []; items(']', () => found.push(value(depth + 1)), 'array element'); return found; }
    if (c === '"') return string();
    const m = /^(true|false|null|-?\d+(\.\d+)?([eE][+-]?\d+)?)/.exec(src.slice(i, i + 40));
    if (!m) fail(`invalid character ${here()} looking for beginning of value`);
    i += m[0].length; return JSON.parse(m[0]); };
  try { const found = value(); skip(); if (i < n) fail(`invalid character ${here()} after top-level value`); return { value: found, error: null }; }
  catch (error) {
    const at = error.at ?? i, before = src.slice(0, at), msg = error.msg || (error instanceof RangeError ? 'exceeded max depth' : error.message);
    return { value: null, error: { msg, row: before.split('\n').length, col: at - before.lastIndexOf('\n') } };
  }
}

const list = x => x == null ? [] : [].concat(x);
// The bits that the core takes in the marks of connections, where it remembers what it has decided: those of two of the marks. Over IPv6
// it needs one more value, and takes the next free bit for it when they have only two.
function taken(tun) {
  const [input, output, reset] = ['input', 'output', 'reset'].map((x, k) => Number(tun[`auto_redirect_${x}_mark`]) || 0x2023 + k);
  let bits = (input | output) >>> 0, spare = 1;
  if (bits.toString(2).split('1').length !== 3 || !list(tun.address).some(x => /:/.test(x))) return bits;
  while (bits & spare || spare === reset) spare *= 2;
  return bits + spare;
}
// What works, but differently from what most people expect. Nothing is blocked or changed because of it.
// DPI is whether AiProtection's engine runs, QOS whether the firmware's traditional QoS does.
function hints(src, dpi, qos) {
  const config = parse(src).value, tuns = list(config && config.inbounds).filter(x => x && x.type === 'tun');
  if (!tuns.length) return [];
  const found = new Set(), rules = list(config.route && config.route.rules).filter(x => x && typeof x === 'object');
  const bypass = rules.findIndex(x => x.action === 'bypass'), sniff = rules.findIndex(x => x.action === 'sniff');
  const home = rules.some(x => x.action === 'bypass' && (x.ip_is_private === true || list(x.ip_cidr).some(y => /^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)/.test(y))));
  // The engine leaves the core the lowest three bits, and QoS takes these for itself, with three more for its shaping.
  for (const tun of tuns.filter(x => x.auto_redirect)) {
    if (dpi && qos) found.add('路由器同时开着传统 QoS 和 AiProtection，没有哪组标记能用，有的连接会不通，要关掉其中一个。');
    else if (dpi && taken(tun) > 7) found.add(Number(tun.auto_redirect_input_mark) && Number(tun.auto_redirect_output_mark) ? '路由器开着 AiProtection，三行标记要照示例写 0x3、0x4、0x5，换成别的值它可能不保留。'
      : '路由器开着 AiProtection，tun 里要加三行标记，否则直连 UDP 会逐包经过核心，端口转发会失效。');
    else if (qos && taken(tun) & 63) found.add('路由器开着传统 QoS，三行标记要写成 0x3000、0x4000、0x5000，否则有的连接会不通。');
  }
  if (tuns.some(x => !list(x.include_interface).length && !list(x.exclude_interface).length)) found.add('tun 没写 include_interface，会连路由器自己和访客网络一起接管。');
  if (tuns.some(x => !x.auto_redirect)) found.add('tun 没开 auto_redirect，直连流量也会全部经过核心。');
  if (!home) found.add('没有让内网地址走 bypass，访问其他网段和端口回流可能不通。');
  if (sniff >= 0 && sniff < bypass) found.add('sniff 写在 bypass 前面，所有 TCP 连接都会先进核心。');
  return [...found];
}

// The core's words about a config, as the editor needs them.
const trouble = task => ({ msg: task.message || SILENT, row: task.row || 0, col: task.column || 0 });

function paint(src, bad) {
  const mark = lines => lines.split('\n').map((line, k) => `<div${k + 1 === bad ? ' class="bad"' : ''}>${line}</div>`).join('');
  if (src.length > PAINTED) return mark(esc(src));
  const re = /\/\/[^\n]*|\/\*[\s\S]*?(?:\*\/|$)|"(?:\\.|[^"\\\n])*"?|\b(?:true|false|null)\b|-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b/g;
  let out = '', at = 0, m;
  while ((m = re.exec(src))) {
    const t = m[0], k = t[0] === '/' ? 'c' : t[0] === '"' ? (/^\s*:/.test(src.slice(re.lastIndex, re.lastIndex + 6)) ? 'k' : 's') : 'n';
    out += esc(src.slice(at, m.index)) + t.split('\n').map(p => `<span class="t-${k}">${esc(p)}</span>`).join('\n');
    at = re.lastIndex;
  }
  return mark(out + esc(src.slice(at)));
}

/* ---------- State ---------- */

const S = { list: [], active: '', phase: 'stopped', reason: '', text: '', since: 0, enabled: false, memory: 0, core: null, channel: '', dpi: false, qos: false,
  task: null, doing: '', lost: '', ready: false, left: false };
const size = n => n < 1024 ? n + ' B' : (n / 1024).toFixed(1) + ' KB';
const mib = n => (n / 1048576).toFixed(1);
const active = () => S.list.find(c => c.name === S.active);
const busy = () => !!S.task && S.task.state === 'running';
// Whether the switch is on. The command line can stop the core without touching it.
const switched = () => S.enabled || S.phase !== 'stopped';
// Whether saving the config in use restarts the core, as the router decides it.
const live = c => c.name === S.active && (S.enabled || !['stopped', 'gaveup', 'stopping'].includes(S.phase));
const dirty = c => c.draft !== null && c.draft !== c.saved;
const where = e => `第 ${e.row} 行，第 ${e.col} 列`;
function when(time) {
  const then = new Date(time * 1000), now = new Date(), day = d => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const age = Date.now() / 1000 - time, clock = then.toTimeString().slice(0, 5), days = Math.round((day(now) - day(then)) / 864e5);
  if (age > -60 && age < 60) return '刚刚修改';
  if (days === 0) return `今天 ${clock} 修改`;
  if (days === 1) return `昨天 ${clock} 修改`;
  return `${then.getFullYear() === now.getFullYear() ? '' : then.getFullYear() + ' 年 '}${then.getMonth() + 1} 月 ${then.getDate()} 日修改`;
}

/* ---------- Polling ---------- */

let timer = 0, polling = false, full = true, at = '0:0';
const refresh = () => { full = true; return soon(); };
const soon = () => { clearTimeout(timer); timer = setTimeout(poll, 0); };
async function poll() {
  clearTimeout(timer);
  if (document.hidden) return;
  if (polling || pending) { timer = setTimeout(poll, 100); return; }
  polling = true;
  const whole = full, before = changes; full = false;
  let old = false;
  try {
    const answer = await call('poll', at, whole ? 1 : 0);
    // What the page has changed meanwhile may not be in this answer yet. The next one has it all.
    old = pending > 0 || changes !== before;
    if (old) full = full || whole; else take(answer, whole);
    S.lost = '';
  } catch (error) { full = full || whole; S.lost = error.code === 'login' ? '登录已过期，请刷新页面重新登录' : '连不上路由器，正在重试…'; }
  polling = false;
  head();
  if (!document.hidden) timer = setTimeout(poll, old || full && !S.lost ? 0 : busy() ? 1000 : 3000);
}
function take(answer, whole) {
  const phase = S.phase, ran = S.task, worked = busy();
  Object.assign(S, { phase: answer.phase, reason: answer.reason, text: answer.text, since: Date.now() - answer.for * 1000, enabled: answer.enabled, memory: answer.memory, task: answer.task,
    left: !!answer.left });
  // Another page may have begun it: once an action is over, the list and the core may be others.
  if (S.ready && S.task && !busy() && (worked || !ran || ran.id !== S.task.id)) full = true;
  logs(answer.log);
  if (whole) {
    Object.assign(S, { active: answer.active, core: answer.core, dpi: answer.dpi, qos: answer.qos });
    if (!S.channel) { $('channel').value = S.channel = answer.channel; $('edition').value = answer.core.edition || 'lite'; }
    reconcile(answer.configs);
    core();
    S.ready = true;
  }
  if (busy()) step();
  // The router keeps the latest action only: once another one is there, the result of this page's is gone.
  for (const [id, done] of open_tasks) {
    if (busy() && S.task.id === id) continue;
    open_tasks.delete(id); done(S.task?.id === id ? S.task : { state: 'lost' }); full = true;
  }
  if (whole || phase !== S.phase || worked !== busy()) rows();
}
// The router's list is the truth. What the page knows about a config stays as long as its file has not changed. The first list
// after the page's own save tells about that save, as far as the size is the one of what was saved.
function reconcile(configs) {
  const known = new Map(S.list.map(c => [c.name, c]));
  S.list = configs.map(({ name, size, time }) => {
    const c = known.get(name) || cfg(name);
    known.delete(name);
    if ((c.size !== size || c.time !== time) && c.size !== null && c.fresh !== size) {
      // A draft that is back to the saved text is no change, unless it was changed back while the page saves another text. A
      // reading that has not come back yet is from before, and so is what a check of the old text found.
      if (!c.storing && !dirty(c)) c.draft = null;
      c.saved = c.loading = c.err = null; c.bad = 0;
      if (c.ed && !c.ed.hidden && !dirty(c)) load(c);
    }
    Object.assign(c, { size, time, fresh: null, gone: false });
    return c;
  });
  known.forEach(c => {
    // Text that was not saved stays, even without its file.
    if (dirty(c)) { c.gone = true; S.list.push(c); } else { big(c, false); c.li && c.li.remove(); }
  });
  const c = active();
  if (c && c.saved === null) load(c);
}
const cfg = name => ({ name, size: null, time: 0, saved: null, draft: null, err: null, fail: '', slot: '', say: '', li: null, ed: null, fresh: null, gone: false, loading: null });

// Fetches a config's text: for the editor, for the download, and to look for hints in the one in use.
function load(c) {
  if (c.loading) return c.loading;
  const mine = c.loading = read(c.name).catch(() => null).then(text => {
    // The file has changed since this reading began: a later one counts.
    if (c.loading !== mine) return c.loading;
    c.loading = null;
    if (text === null) return;
    c.saved = text;
    // What was said about another text is gone with it.
    if (c.ed && c.draft === null) { const t = c.ed.querySelector('textarea'); if (t.value !== text) { t.value = text; c.bad = 0; say(c); } t.readOnly = false; show(c); foot(c); }
    sync(c);
  });
  return mine;
}

/* ---------- Head ---------- */

const BUSY = { on: '正在启动', off: '正在停止', restart: '正在重启', use: '正在切换', save: '正在应用', core_update: '正在重启' };
function head() {
  const p = S.phase, c = active(), up = Math.max(0, Math.floor((Date.now() - S.since) / 60000)), moving = !['running', 'stopped', 'gaveup'].includes(p);
  const own = busy() && BUSY[S.task.kind];
  const working = moving || (own && ['on', 'off', 'restart'].includes(S.task.kind)) || (own && p !== 'running' && S.enabled && S.task.kind !== 'core_update');
  const text = own && p !== 'retrying' && p !== 'waiting' ? own
    : { starting: '正在启动', stopping: '正在停止', retrying: '核心退出，正在重试', waiting: S.reason === 'clock' ? '正在等路由器对好时间' : '正在等网络连通' }[p] || own || '正在启动';
  $('top').dataset.phase = S.ready ? working ? 'busy' : p : 'stopped';
  $('st').textContent = !S.ready ? S.lost ? '' : '正在读取…' : working ? text : { running: '运行中', stopped: '已停止', gaveup: '已停用代理' }[p];
  $('stx').textContent = S.lost ? S.lost : !S.ready ? ''
    : working ? S.left && (p === 'retrying' || p === 'waiting') ? LEFT : ''
    : p === 'running' ? (up < 1 ? '刚刚启动' : `已运行 ${up >= 60 ? Math.floor(up / 60) + ' 小时 ' : ''}${up % 60} 分钟`) + (S.memory ? `，占用内存 ${Math.round(S.memory / 1024)} MiB` : '')
    : S.left ? LEFT
    : p === 'stopped' ? (!c ? '先添加一份配置' : S.enabled ? '开关还开着，重新拨号或重启路由器后会再启动' : '流量按固件原来的方式走') : '网络已恢复成固件默认';
  $('power').setAttribute('aria-checked', String(S.ready && switched()));
  // Switching off has to work at any time, also while the core keeps failing.
  $('power').disabled = !S.ready || busy() || (!switched() && !c);
  $('restart').hidden = working || !(p === 'running' || p === 'stopped' && S.enabled && c);
  $('restart').disabled = busy();
  $('restart').textContent = p === 'stopped' ? '启动' : '重启';
  notice();
}
// Rules of the core that could not be taken away
const LEFT = '有规则没能撤掉，重启路由器可以清除';
function notice() {
  const n = $('notice'), shown = S.phase === 'gaveup' && !busy(), name = esc(S.active), words = S.text ? `<code>${esc(S.text)}</code>` : '';
  const gone = S.left ? '' : '，已撤掉全部规则', now = S.left ? LEFT.replace('，', '，上网可能受影响，') + '。' : '现在上网不受影响，但不走代理。';
  const say = {
    config: [`${name} 有问题，核心没有启动`, `${words}改好以后点“再试一次”，或者换一份配置。`],
    conflict: [`${esc(S.text)} 正在运行，Airbox 没有启动`, '两个插件同时接管流量会互相影响。先停用它，再回来打开。'],
    kernel: ['这台路由器跑不了核心', `内核里缺少 ${esc(S.text)}。`],
    ipv6: ['固件没有开启 IPv6，核心没有启动', `${name} 的 tun 写了 IPv6 地址。在固件里打开 IPv6，或者删掉这个地址，再点“再试一次”。`],
    no_core: ['找不到核心', '重新安装插件就能补上，配置会保留。'],
    no_config: ['没有选用的配置', '添加或者切换到一份配置，再点“再试一次”。'],
    start: [`核心连续启动失败${gone}`, `${words}${now}处理好以后点“再试一次”，或者换一份配置。`],
  }[S.reason] || [`核心启动失败${gone}`, `${words}${now}处理好以后点“再试一次”，或者换一份配置。`];
  const html = shown ? `${icon('warn')}<p><b>${say[0]}</b>${say[1]}</p><div class="ab-acts"><button class="ab-btn" id="ab-again">再试一次</button></div>` : '';
  put(n, html); n.hidden = !shown;
  if (shown) $('again').onclick = () => act('on');
}
// The switch and the buttons beside it.
async function act(kind) {
  if (busy()) return;
  try {
    const task = await operate(kind);
    // The state above the list and the notice tell about a start that failed.
    if (task.state !== 'ok' && task.error !== 'start_failed') tell(`没能${{ on: '启动', off: '停止', restart: '重启' }[kind]}：${why(task)}`);
  } catch (error) { tell(said(error)); }
  rows();
}

/* ---------- The list of configs ---------- */

let told = 0;
function tell(text = '') {
  const tip = $('tip'); clearTimeout(told);
  tip.textContent = text || '也可以把文件拖到上面的列表里。'; tip.classList.toggle('bad', !!text);
  tip.hidden = !text && !S.list.length;
  if (text) told = setTimeout(tell, 12000);
}
function build(c) {
  const li = c.li = document.createElement('li');
  li.innerHTML = `<div class="ab-row"><span class="ab-mark">${icon('ok')}</span>
    <div style="min-width:0"><div class="ab-name"></div><div class="ab-sub"></div><div class="ab-hints"></div></div>
    <div class="ab-side"><span class="ab-slot"></span>
      <button class="ab-btn bare" data-a="edit" aria-expanded="false">编辑${icon('down')}</button>
      <button class="ab-btn bare icon" data-a="more" aria-haspopup="true" aria-expanded="false">${icon('more')}</button></div></div>`;
  li.querySelector('[data-a=edit]').onclick = () => c.ed && !c.ed.hidden ? shut(c) : open(c);
  li.querySelector('[data-a=more]').onclick = e => { e.stopPropagation(); menu(c, e.currentTarget); };
  return li;
}
function sync(c) {
  const li = c.li; if (!li) return;
  const on = c.name === S.active, q = s => li.querySelector(s);
  li.classList.toggle('on', on);
  if (!q('.ab-name input') && li.dataset.name !== c.name) {
    li.dataset.name = c.name;
    q('.ab-name').innerHTML = `<b title="${esc(c.name)}">${esc(c.name)}</b><button class="ab-btn bare icon" aria-label="重命名 ${esc(c.name)}" title="重命名">${icon('pen')}</button>`;
    q('.ab-name button').onclick = () => rename(c);
    q('[data-a=edit]').setAttribute('aria-label', '编辑 ' + c.name);
    q('[data-a=more]').setAttribute('aria-label', c.name + ' 的更多操作');
    if (c.ed) { c.ed.dataset.name = c.name; c.ed.querySelector('textarea').setAttribute('aria-label', '编辑 ' + c.name); }
  }
  const sub = q('.ab-sub'), editing = c.ed && !c.ed.hidden;
  if (!c.asking && !q('.ab-name input')) {
    if (c.gone) put(sub, '<span class="bad">路由器上已经没有这份配置，没保存的修改还在编辑框里。</span>');
    else if (c.say) put(sub, `<span class="bad">${esc(c.say)}</span>`);
    else if (c.fail) put(sub, `<span class="bad">${esc(c.fail)}</span>`);
    else if (c.err && editing) put(sub, '<span class="bad">检查没通过</span>');
    else if (c.err) {
      put(sub, `<span class="bad">检查没通过：${c.err.row ? where(c.err) : esc(c.err.msg)}。</span> <button>去修改</button>`);
      sub.querySelector('button').onclick = async () => { await open(c); jump(c, c.err); };
    } else put(sub, (c.size === null ? '' : `${size(c.size)}，${when(c.time)}`) + (dirty(c) ? '，<span class="warn">有未保存的修改</span>' : ''));
  }
  put(q('.ab-hints'), c.saved === null || c.err ? '' : hints(c.saved, S.dpi, S.qos).map(text => `<div class="ab-hint">${esc(text)}</div>`).join(''));
  const slot = q('.ab-slot');
  if (c.slot) put(slot, `<span class="ab-wait">${c.slot}</span>`);
  else if (c.gone) put(slot, '');
  else if (on) put(slot, `<span class="ab-using">${S.phase === 'stopped' || S.phase === 'gaveup' ? '已选用' : '使用中'}</span>`);
  else { put(slot, `<button class="ab-btn" aria-label="切换到 ${esc(c.name)}">切换</button>`); slot.firstChild.disabled = busy() || c.working || !!c.storing; slot.firstChild.onclick = () => use(c); }
}
function rows() {
  const ul = $('list');
  S.list.forEach((c, k) => { const li = c.li || build(c); if (ul.children[k] !== li) ul.insertBefore(li, ul.children[k] || null); sync(c); if (c.ed && !c.ed.hidden) foot(c); });
  const none = S.ready && !S.list.length;
  ul.hidden = !S.list.length; $('cfg-acts').hidden = !S.list.length; $('empty').hidden = !none;
  if (!$('tip').classList.contains('bad')) $('tip').hidden = !S.list.length;
}

async function use(c) {
  if (busy() || c.working || c.storing) return;
  const old = S.active;
  S.list.forEach(x => { x.fail = x.say = ''; });
  // Saving meanwhile waits: two saves of the same config would come back in any order.
  c.err = null; c.slot = '检查中…'; c.working = true; rows();
  try {
    // Whoever switches to a config means the text that is in its editor.
    const kept = dirty(c) ? await store(c) : null;
    if (kept && !kept.saved) c.say = unknown(kept) ? '没有切换：' + LOST : '没有切换，因为修改没有保存：' + why(kept);
    else {
      const task = await operate('use', wire(c.name));
      if (task.error === 'start_failed') { await poll_full(); c.fail = `启动失败${S.active !== c.name ? `，已换回 ${S.active}` : ''}：${task.message || SILENT}`; }
      else if (task.error === 'check_failed') c.err = trouble(task);
      else if (task.state !== 'ok') c.say = why(task);
    }
  } catch (error) { c.say = said(error); }
  c.slot = ''; c.working = false; if (c.ed) foot(c); rows(); head();
  if (S.active !== old) { const now = active(); if (now && now.saved === null) load(now); }
}
async function poll_full() { full = true; do { while (polling || pending) await wait(50); await poll(); } while (full && !S.lost && !document.hidden); }

function rename(c) {
  closeMenu();
  const box = c.li.querySelector('.ab-name'), sub = c.li.querySelector('.ab-sub'), dot = c.name.lastIndexOf('.');
  box.innerHTML = '<input type="text" maxlength="64" aria-label="新名字" spellcheck="false">';
  const input = box.firstChild; let done = false;
  c.li.dataset.name = ''; c.say = c.fail = '';
  input.value = c.name; input.focus(); input.setSelectionRange(0, dot > 0 ? dot : c.name.length);
  const object = text => { put(sub, `<span class="bad">${text}</span>`); done = false; input.disabled = false; input.focus(); };
  const finish = async keep => {
    if (done) return;
    done = true;
    let name = input.value.trim();
    if (keep && name && !/\.jsonc?$/i.test(name)) name += '.json';
    if (keep && name !== c.name) {
      if (!name) return object('名字不能为空');
      if (/[/\\]/.test(name)) return object('名字里不能有斜杠');
      if (S.list.some(x => x !== c && x.name === name)) return object(SAY.exists);
      input.disabled = true;
      try { await change('rename', wire(c.name), wire(name)); } catch (error) { return object(said(error)); }
      if (S.active === c.name) S.active = name;
      c.name = name; refresh();
    }
    input.remove(); sync(c); c.li.querySelector('.ab-name button').focus();
  };
  input.onkeydown = e => { if (e.key === 'Enter') finish(true); if (e.key === 'Escape') { e.stopPropagation(); finish(false); } };
  input.onblur = () => finish(true);
}

let openMenu = null;
function closeMenu() { if (openMenu) { openMenu.box.remove(); openMenu.btn.setAttribute('aria-expanded', 'false'); openMenu = null; } }
function menu(c, btn) {
  const again = openMenu && openMenu.btn === btn; closeMenu(); if (again) return;
  const box = document.createElement('div'); box.className = 'ab-menu';
  const on = c.name === S.active;
  [['重命名', () => rename(c)], ['下载', () => download(c)], ['复制一份', () => copy(c)], ['删除', () => remove(c), 'danger']].forEach(([text, run, kind]) => {
    const b = document.createElement('button'); b.textContent = text; if (kind) b.className = kind;
    if (kind && on) { b.disabled = true; b.title = SAY.in_use; }
    b.onclick = e => { e.stopPropagation(); closeMenu(); run(); }; box.append(b);
  });
  btn.parentNode.append(box); btn.setAttribute('aria-expanded', 'true'); openMenu = { box, btn }; box.firstChild.focus();
}
function remove(c) {
  const sub = c.li.querySelector('.ab-sub'); c.asking = true;
  put(sub, '<span class="bad">删除后无法找回。</span> <button>删除</button>&ensp;<button>取消</button>');
  const [yes, no] = sub.querySelectorAll('button');
  yes.onclick = async () => {
    yes.disabled = true;
    try { await change('remove', wire(c.name)); S.list = S.list.filter(x => x !== c); c.li.remove(); rows(); } catch (error) { c.say = said(error); }
    c.asking = false; sync(c); refresh();
  };
  no.onclick = () => { c.asking = false; sync(c); }; no.focus();
}
async function copy(c) {
  try { const { name } = await change('copy', wire(c.name)); await poll_full(); flash(name); } catch (error) { c.say = said(error); sync(c); }
}
async function download(c) {
  try { give(c.name, await read(c.name)); } catch (error) { c.say = said(error); sync(c); }
}
function give(name, text) { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text])); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000); }
function flash(name) { const c = S.list.find(x => x.name === name); if (c && c.li) { c.li.classList.remove('flash'); void c.li.offsetWidth; c.li.classList.add('flash'); } return c; }

// Adds a config with CONTENT, a text or a file, and returns it.
async function add(name, content) {
  const text = typeof content === 'string' ? content : await content.text();
  if (!/\.jsonc?$/i.test(name)) name += '.json';
  const final = (await change('add', wire(name), await upload(content))).name;
  await poll_full();
  const c = flash(final);
  if (c) { c.saved = text; c.err = parse(text).error; sync(c); }
  return c;
}
async function addFiles(files) {
  const failed = [];
  for (const file of files) {
    if (file.size > 1048576) { failed.push(`${file.name}：${SAY.too_big}`); continue; }
    try { await add(file.name, file); } catch (error) { failed.push(`${file.name}：${said(error)}`); }
  }
  $('file').value = '';
  if (failed.length) tell('没有添加 ' + failed.join('；'));
}
async function create() {
  try { const c = await add('新配置.json', EXAMPLE); if (c) { await open(c); rename(c); } } catch (error) { tell('没有添加：' + said(error)); }
}

/* ---------- Editor ---------- */

async function open(c) {
  S.list.forEach(x => x !== c && shut(x));
  c.fail = '';
  if (!c.ed) {
    const d = c.ed = document.createElement('div'); d.className = 'ab-edit'; d.dataset.name = c.name;
    d.innerHTML = `<div class="ab-code"><div class="ab-gut" aria-hidden="true"><div></div></div><div class="ab-pane"><div class="ab-paint" aria-hidden="true"></div>
      <textarea wrap="off" spellcheck="false" autocapitalize="off" autocomplete="off"></textarea><button class="ab-btn icon ab-full" title="全屏" aria-label="全屏编辑">${icon('full')}</button></div></div>
      <div class="ab-foot"><div class="ab-msg" role="status"></div><div class="ab-acts"><button class="ab-btn bare" data-a="undo">放弃修改</button><button class="ab-btn" data-a="check">检查</button><button class="ab-btn main" data-a="save"></button></div></div>`;
    c.li.append(d);
    const t = d.querySelector('textarea'), q = s => d.querySelector(s);
    t.setAttribute('aria-label', '编辑 ' + c.name);
    t.oninput = () => { c.draft = t.value; c.bad = 0; show(c); say(c); sync(c); foot(c); };
    t.onscroll = () => scroll(c);
    t.onkeydown = e => {
      if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); if (!t.readOnly) { t.setRangeText('  ', t.selectionStart, t.selectionEnd, 'end'); t.oninput(); } }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') { e.preventDefault(); keep(c); }
    };
    q('.ab-full').onclick = () => big(c, !d.classList.contains('full'));
    q('[data-a=undo]').onclick = () => {
      c.draft = null; t.value = c.saved ?? ''; c.bad = 0; show(c); say(c); sync(c); foot(c);
      // The file has changed on the router meanwhile, or is gone.
      if (c.saved === null) open(c);
      if (c.gone) refresh();
    };
    q('[data-a=check]').onclick = () => look(c);
    q('[data-a=save]').onclick = () => keep(c);
  }
  c.ed.hidden = false;
  const b = c.li.querySelector('[data-a=edit]'), t = c.ed.querySelector('textarea'); b.classList.add('open'); b.setAttribute('aria-expanded', 'true');
  t.readOnly = c.saved === null;
  foot(c); sync(c);
  if (c.saved === null) {
    say(c, '正在读取…');
    await load(c);
    if (c.saved === null) { say(c, '读取失败，请收起后再打开', 'bad'); return; }
    say(c);
  } else if (c.draft === null && t.value !== c.saved) t.value = c.saved;
  t.readOnly = false;
  if (!dirty(c)) t.setSelectionRange(0, 0);
  show(c); foot(c); sync(c);
}
function shut(c) { if (!c.ed || c.ed.hidden) return; big(c, false); c.ed.hidden = true; const b = c.li.querySelector('[data-a=edit]'); b.classList.remove('open'); b.setAttribute('aria-expanded', 'false'); sync(c); }
function big(c, on) {
  if (!c.ed || c.ed.classList.contains('full') === on) return;
  c.ed.classList.toggle('full', on); document.body.style.overflow = on ? 'hidden' : '';
  const b = c.ed.querySelector('.ab-full'); b.title = on ? '退出全屏' : '全屏'; b.setAttribute('aria-label', on ? '退出全屏' : '全屏编辑'); b.innerHTML = icon(on ? 'small' : 'full');
  if (on) c.ed.querySelector('textarea').focus();
  scroll(c);
}
function show(c) {
  const text = c.ed.querySelector('textarea').value, n = text.split('\n').length;
  c.ed.querySelector('.ab-paint').innerHTML = paint(text, c.bad);
  c.ed.querySelector('.ab-gut div').innerHTML = Array.from({ length: n }, (_, k) => k + 1 === c.bad ? `<span class="bad">${k + 1}</span>` : k + 1).join('\n');
  scroll(c);
}
function scroll(c) { const t = c.ed.querySelector('textarea'); c.ed.querySelector('.ab-paint').style.transform = `translate(${-t.scrollLeft}px,${-t.scrollTop}px)`; c.ed.querySelector('.ab-gut div').style.transform = `translateY(${-t.scrollTop}px)`; }
function foot(c) {
  const q = s => c.ed.querySelector(s);
  q('[data-a=undo]').hidden = !dirty(c);
  q('[data-a=undo]').disabled = !!c.storing;
  q('[data-a=save]').textContent = live(c) ? '保存并应用' : '保存';
  q('[data-a=save]').disabled = !dirty(c) || busy() || c.working || !!c.storing;
  q('[data-a=check]').disabled = busy() || c.working || q('textarea').readOnly;
}
function say(c, text = '', kind = '', e = null) {
  const m = c.ed.querySelector('.ab-msg'); m.className = 'ab-msg ' + kind; m.textContent = text;
  if (e) { m.innerHTML = `${esc(text)}${e.row ? `<button>${where(e)}</button>` : ''}<code>${esc(e.msg)}</code>`; const b = m.querySelector('button'); if (b) b.onclick = () => jump(c, e, text); }
}
// Shows what is wrong, and the place when there is one.
function jump(c, e, text = '检查没通过：') {
  const t = c.ed.querySelector('textarea'), lines = t.value.split('\n');
  c.bad = e.row; show(c); say(c, text, 'bad', e);
  if (!e.row || e.row > lines.length) return;
  let pos = 0;
  for (let k = 0; k < e.row - 1; k++) pos += lines[k].length + 1;
  pos += Math.min(Math.max(0, e.col - 1), lines[e.row - 1].length);
  t.focus({ preventScroll: true }); t.setSelectionRange(pos, pos);
  t.scrollTop = Math.max(0, (e.row - 1) * LINE - t.clientHeight / 2 + LINE); t.scrollLeft = 0; scroll(c);
}
const typed = c => c.ed.querySelector('textarea').value;
// Syntax is checked here at once. Only a text without such errors is worth the core's time.
async function look(c) {
  const text = typed(c), e = parse(text).error;
  if (e) { jump(c, e); return; }
  c.bad = 0; show(c); say(c, '正在检查…'); c.working = true; foot(c); sync(c);
  try {
    const task = await operate('check', wire(c.name), await upload(text));
    // The result is about what was sent, and says nothing about a text that has changed since.
    if (typed(c) === text) {
      if (task.state === 'ok') say(c, '检查通过', 'good');
      else task.error === 'check_failed' ? jump(c, trouble(task)) : say(c, '没有检查：' + why(task), 'bad');
    }
  } catch (error) { say(c, '没有检查：' + said(error), 'bad'); }
  c.working = false; foot(c); rows();
}
// Uploads the draft and has the router save it. Returns the finished task. Until then the changes cannot be given
// up: the text from before may be gone.
async function store(c) {
  const text = c.draft, hold = on => { c.storing = on; if (c.ed) foot(c); };
  hold(true);
  try {
    const task = await operate('save', wire(c.name), await upload(text));
    if (task.saved) { c.loading = null; c.saved = text; if (c.draft === text) c.draft = null; c.fresh = new Blob([text]).size; c.err = task.state === 'ok' && task.message ? trouble(task) : null; }
    // Nobody knows which text the router has now. Until it has been read again, whatever was typed here counts as not saved.
    if (unknown(task)) { c.saved = null; await poll_full(); await load(c); }
    return task;
  } finally { hold(false); }
}
const REFUSED = '没有保存，仍在用原来的内容。检查没通过：';
async function keep(c) {
  if (!dirty(c) || busy() || c.working || c.storing) return;
  const on = live(c), text = c.draft, e = parse(text).error;
  if (on && e) { jump(c, e, REFUSED); return; }   // otherwise the next boot would fail
  c.working = true; c.fail = ''; c.bad = 0; show(c); foot(c); sync(c); say(c, on ? '正在检查…' : '正在保存…');
  try {
    const task = await store(c), found = trouble(task);
    // A place in what was sent is none in a text that has changed since.
    if (typed(c) !== text) found.row = 0;
    if (unknown(task)) say(c, LOST, 'bad');
    else if (!task.saved) task.error === 'check_failed' ? jump(c, found, REFUSED) : say(c, '没有保存：' + why(task), 'bad');
    else if (task.state === 'failed') say(c, '已保存，但启动失败：', 'bad', found);
    else if (task.message) jump(c, found, '已保存，但检查没通过：');
    else say(c, on ? '已保存并应用' : '已保存', 'good');
  } catch (error) { say(c, '没有保存：' + said(error), 'bad'); }
  c.working = false; rows(); foot(c);
}

/* ---------- Log ---------- */

const KINDS = { i: 'own', w: 'own warn', e: 'own bad' };
// The whole log as the router keeps it, for a download: each line with its date.
function whole(text) {
  const two = n => String(n).padStart(2, '0');
  return text.split('\n').filter(line => line.includes('\t')).map(line => {
    const [time, kind, ...rest] = line.split('\t'), d = new Date(time * 1000);
    return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${d.toTimeString().slice(0, 8)} ${KINDS[kind] ? '[Airbox] ' : ''}${rest.join('\t')}`;
  }).join('\n') + '\n';
}
function logs({ at: next, reset, text }) {
  const box = $('log');
  if (reset) box.replaceChildren();
  at = next;
  if (!text) return;
  const part = document.createDocumentFragment();
  text.split('\n').forEach(line => {
    const [time, kind, ...rest] = line.split('\t'); if (!kind) return;
    const words = rest.join('\t'), d = document.createElement('div'), t = document.createElement('time');
    d.className = KINDS[kind] || (/^(ERROR|FATAL|PANIC|panic:)/.test(words) ? 'bad' : /^WARN/.test(words) ? 'warn' : '');
    t.textContent = new Date(time * 1000).toTimeString().slice(0, 8);
    d.append(t, KINDS[kind] ? '[Airbox] ' + words : words); part.append(d);
  });
  box.append(part);
  while (box.childElementCount > 500) box.firstChild.remove();
  if ($('follow').checked) box.scrollTop = 1e9;
}

/* ---------- Core ---------- */

const CHANNELS = { release: 'Release', rc: 'rc', beta: 'beta', alpha: 'alpha' };
function core() {
  const now = S.core;
  $('core-now').textContent = now && now.id ? `${now.id} ${now.edition}，占用存储 ${mib(now.size)} MiB` : '没有安装核心';
  $('core-hint').textContent = ($('edition').value === 'full' ? 'full 在 lite 之外加上 NaiveProxy、OpenVPN、OpenConnect、IKEv2 和 SSTP，运行时约多占 18 MiB 内存。' : 'lite 包含常用的代理协议。')
    + { release: 'Release 通道只提供正式版。', rc: 'rc 通道提供正式版和 rc 中最新的一个。', beta: 'beta 通道提供正式版、rc 和 beta 中最新的一个。', alpha: 'alpha 通道提供所有版本中最新的一个。' }[$('channel').value];
}
let offered = null;
const offer = html => { const o = $('offer'); o.innerHTML = html; o.hidden = !html; return o.querySelector('button'); };
const FAILED = {
  offline: () => '下载失败，GitHub 和镜像都连不上，过几分钟再试。', bad_signature: () => '下载的内容没有通过签名校验，没有采用。', busy: () => SAY.busy + '。',
  none: () => '这个通道里已经没有可用的核心。', cannot_run: () => '下载的核心在这台路由器上跑不起来，没有更换。',
  no_space: n => n ? `存储空间不够，还差 ${mib(n * 1024)} MiB。` : SAY.no_space + '。', no_memory: n => `内存不够，还差 ${mib(n * 1024)} MiB。`,
  lost: () => '原来的核心没能放回去，存储空间可能满了。腾出空间后再检查一次更新，它会先回到原处。' };
const refused = task => FAILED[task.error] ? FAILED[task.error](Number(task.message)) : esc(why(task)) + '。';
async function lookForCore() {
  const b = $('core-check'), edition = $('edition').value, channel = $('channel').value;
  b.disabled = true; b.textContent = '正在检查…'; offer('');
  try {
    const task = await operate('core_check', channel, edition);
    // The offer is weighed against the core in use as the router has it now.
    await poll_full();
    // Another choice meanwhile has cleared the offer, and asks for another answer.
    if (edition === $('edition').value && channel === $('channel').value) propose(task, channel, edition);
  } catch (error) { offer(`<p><b>没能检查更新。</b>${said(error)}。</p>`); }
  b.disabled = false; b.textContent = '检查更新'; rows(); head();
}
function propose(task, channel, edition) {
  const name = `${task.core} ${edition}`, get = `需要下载 ${mib(task.size || 0)} MiB，换好后会重启核心。`;
  // The installed core that the user decides against: another page may replace it meanwhile.
  offered = { channel, edition, name, size: task.size, core: task.core, seen: task.installed || '-' };
  if (task.state !== 'ok') offer(`<p><b>没能检查更新。</b>${refused(task)}</p>`);
  else if (task.relation === 'none') offer(`<p><b>${CHANNELS[channel]} 通道里还没有 1.15 的版本。</b>${channel === 'alpha' ? '' : '可以改选 ' + (channel === 'beta' ? 'alpha' : 'beta 或 alpha') + '。'}</p>`);
  else if (task.relation === 'same') offer('<p><b>已经是最新版本。</b></p>');
  else if (task.relation === 'older') offer(`<p><b>可以换成 ${name}，比现在用的 ${S.core?.id} 旧。</b>旧核心可能不认配置里的新写法，更换前会先检查。${get}</p><button class="ab-btn">仍然更换</button>`).onclick = () => replaceCore();
  else offer(`<p><b>可以换成 ${name}</b><br>${get}</p><button class="ab-btn main">下载并更换</button>`).onclick = () => replaceCore();
}
// The choices wait while a core is replaced: what the page shows meanwhile is about that one.
let replacing = false;
async function replaceCore(force) {
  const { channel, edition, name, core, seen } = offered, choices = [$('core-check'), $('channel'), $('edition')];
  let again = false;
  offer(`<p><b>正在准备 ${name}…</b></p>`); choices.forEach(x => { x.disabled = true; }); replacing = true;
  try {
    const task = await operate('core_update', channel, edition, core, seen, ...(force ? ['force'] : [])), words = task.message ? `<code>${esc(task.message)}</code>` : '';
    // A newer core may have taken the place of the one that was offered. The user decides about the one that was fetched.
    if (task.core) adopt(task.core);
    if (task.state === 'ok') {
      await poll_full();
      offer(`<p><b>已换成 ${S.lost ? offered.name : `${S.core.id} ${S.core.edition}`}${!S.lost && S.enabled && S.phase === 'gaveup' ? '，但核心没有启动，原因见页面顶部' : ''}。</b></p>`);
    }
    // The list offers another core by now, and an older one than the one in use, or the core in use is another one by now:
    // the user decides anew.
    else if (task.error === 'changed') again = true;
    else if (task.error === 'rejected') offer(`<p><b>新核心${offered.core === core ? '' : ` ${offered.name} `}不接受现在的配置</b>${words}更换后代理会停下，改好配置才能恢复。</p><button class="ab-btn">仍然更换</button>`).onclick = () => replaceCore(true);
    else if (task.error === 'start_failed') offer(`<p><b>新核心启动失败，已换回原来的核心</b>${words}</p>`);
    else if (unknown(task)) offer(`<p><b>${LOST}。</b></p>`);
    else if (task.error === 'lost') offer(`<p><b>没能换好核心。</b>${refused(task)}</p>`);
    else offer(`<p><b>没有更换核心。</b>${refused(task)}</p>`);
  } catch (error) { offer(`<p><b>没有更换核心。</b>${said(error)}。</p>`); }
  replacing = false; choices.forEach(x => { x.disabled = false; }); rows(); head();
  if (again) await lookForCore();
}
// The core that the router fetches instead of the one that was offered.
const adopt = id => { if (id !== offered.core) offered = { ...offered, core: id, name: `${id} ${offered.edition}` }; };
// The progress of this page's own replacement, with every poll, and of no other page's.
function step() {
  const t = S.task; if (t.kind !== 'core_update' || !open_tasks.has(t.id) || !offered || !replacing) return;
  if (t.core) adopt(t.core);
  if (t.stage === 'download') offer(`<p><b>正在下载 ${offered.name}</b>，${mib(t.done || 0)} / ${mib(t.size)} MiB<progress max="${t.size}" value="${t.done || 0}"></progress></p>`);
  if (t.stage === 'check') offer('<p>正在核对和检查新核心…</p>');
  if (t.stage === 'switch') offer(`<p>正在换成 ${offered.name}…</p>`);
}

/* ---------- Start ---------- */

function init() {
  $('power').onclick = () => act(switched() ? 'off' : 'on');
  $('restart').onclick = () => act(S.phase === 'stopped' ? 'on' : 'restart');
  $('up').onclick = $('up2').onclick = () => $('file').click();
  $('file').onchange = e => addFiles([...e.target.files]);
  $('new').onclick = $('new2').onclick = create;
  $('log-clear').onclick = () => change('log_clear').then(soon, error => tell(said(error)));
  $('log-save').onclick = () => lent('log_read').then(text => give('airbox.log', whole(text)), error => tell(said(error)));
  $('edition').onchange = () => { offer(''); core(); };
  // One after the other, so that the last choice is the one that stays.
  let chosen = Promise.resolve();
  $('channel').onchange = () => {
    offer(''); core(); S.channel = $('channel').value;
    chosen = chosen.then(() => change('channel', S.channel)).catch(error => offer(`<p>${said(error)}。</p>`));
  };
  $('core-check').onclick = lookForCore;
  document.addEventListener('click', closeMenu);
  document.addEventListener('keydown', e => { if (e.key === 'Escape') { if (openMenu) openMenu.btn.focus(); closeMenu(); S.list.forEach(c => big(c, false)); } });
  document.addEventListener('visibilitychange', () => { clearTimeout(timer); if (!document.hidden) refresh(); });
  // Back from another window, such as a terminal: the files may be others.
  addEventListener('focus', refresh);
  // Nothing is asked unless there is something to lose.
  addEventListener('beforeunload', e => { if (S.list.some(dirty)) e.preventDefault(); });
  let deep = 0;
  const zone = document.getElementById('ab'), files = e => [...e.dataTransfer.types].includes('Files');
  const veil = on => { let v = $('drop'); if (on && !v) { v = document.createElement('div'); v.id = 'ab-drop'; v.className = 'ab-drop'; v.textContent = '松开就上传'; (S.list.length ? $('list') : $('empty')).append(v); $('empty').style.position = 'relative'; } if (!on && v) v.remove(); };
  zone.addEventListener('dragenter', e => { if (files(e)) { e.preventDefault(); deep++; veil(true); } });
  zone.addEventListener('dragover', e => { if (files(e)) e.preventDefault(); });
  zone.addEventListener('dragleave', e => { if (files(e) && --deep <= 0) { deep = 0; veil(false); } });
  zone.addEventListener('drop', e => { if (files(e)) { e.preventDefault(); deep = 0; veil(false); addFiles([...e.dataTransfer.files]); } });
  head(); core(); poll();
}
return { init };
})();
