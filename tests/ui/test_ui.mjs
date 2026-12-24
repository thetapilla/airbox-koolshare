// The page in a real browser, against a stand-in for the router.
//
//   node tests/ui/test_ui.mjs [--shots FOLDER] [TEXT]     only the tests whose name has TEXT
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { browser } from './cdp.mjs';
import { contrast } from './contrast.mjs';
import { Router } from './fake_router.mjs';

const args = process.argv.slice(2), shots = args[0] === '--shots' ? args.splice(0, 2)[1] : '', only = args[0] || '';
if (shots) mkdirSync(shots, { recursive: true });
const EXAMPLE = readFileSync(new URL('../example.jsonc', import.meta.url), 'utf8');
const BROKEN = EXAMPLE.replace('"auto_route": true,', '"auto_route": true');
const b = await browser(), { js, click, type, key, until, sleep } = b;
const router = await new Router().listen();
// The page's waits run ten times as fast, in the same proportions.
await b.send('Page.addScriptToEvaluateOnNewDocument', { source: `{ const real = window.setTimeout; window.setTimeout = (run, ms, ...rest) => real(run, ms >= 1000 ? ms / 10 : ms, ...rest); }` });
await b.size(1180, 900);

let failed = 0, checks = 0, current = '';
const ok = (what, good, found) => { checks++; if (!good) { failed++; console.log(`FAIL ${current}: ${what}${found === undefined ? '' : '\n     found ' + JSON.stringify(found)}`); } };
const same = (what, found, wanted) => ok(what, JSON.stringify(found) === JSON.stringify(wanted), found);

const row = name => `[...document.querySelectorAll('#ab-list>li')].find(l => l.querySelector('.ab-name b')?.textContent === ${JSON.stringify(name)})`;
const inRow = (name, selector) => `${row(name)}.querySelector(${JSON.stringify(selector)})`;
const text = element => js(`(${element})?.innerText ?? ''`), text_of = text;
const names = () => js(`[...document.querySelectorAll('#ab-list .ab-name b')].map(x => x.textContent).join()`);
const using = () => js(`[...document.querySelectorAll('#ab-list>li.on .ab-name b')].map(x => x.textContent).join()`);
const state = () => js(`document.querySelector('#ab-st').textContent + '|' + document.querySelector('#ab-stx').textContent`);
const button = (inside, label) => `[...document.querySelectorAll(${JSON.stringify(inside + ' button')})].find(x => x.textContent === ${JSON.stringify(label)})`;
const runs = `document.querySelector('#ab-st').textContent === '运行中'`;
const message = name => inRow(name, '.ab-msg');
const choose = (id, value) => js(`(() => { const e = document.querySelector('#ab-${id}'); e.value = ${JSON.stringify(value)}; e.onchange(); })()`);
const actions = () => router.requests.map(x => x.params[0]).filter(x => x !== 'poll');
const write = (name, value) => js(`(() => { const t = ${inRow(name, 'textarea')}; t.value = ${JSON.stringify(value)}; t.oninput(); })()`);
const edit = async name => { await click(inRow(name, '[data-a=edit]')); await until(`${inRow(name, 'textarea')}.value.length > 100`); };
// Has the page read everything again, as it does when the user comes back to its tab.
const again = () => js(`document.dispatchEvent(new Event('visibilitychange'))`);
const asked = async action => { for (let k = 0; k < 500 && !router.requests.some(x => x.params[0] === action); k++) await sleep(10); };
const over = async () => { for (let k = 0; k < 500 && router.task?.state === 'running'; k++) await sleep(10); await sleep(400); };
async function open(configs = {}, running = true) {
  router.calm(); router.reset(configs); if (running) router.run(); router.requests.length = 0;
  await b.go(router.url); await until(`!document.querySelector('#ab-st').textContent.includes('读取')`);
}
const three = { 'home.json': EXAMPLE, 'travel.json': EXAMPLE.replaceAll('example.com', 'travel.example.com'), 'draft.json': BROKEN };

const tests = {
  async 'the page shows what runs'() {
    await open(three); router.say('INFO network: up'); router.say('检查 home.json：通过', 'i'); router.say('WARN old option'); router.say('FATAL no');
    same('every file of the page loads', await js(`performance.getEntriesByType('resource').filter(e => e.responseStatus >= 400).map(e => e.name)`), []);
    same('state', await state(), '运行中|已运行 3 小时 12 分钟，占用内存 41 MiB');
    same('configs', [await names(), await using()], ['home.json,travel.json,draft.json', 'home.json']);
    ok('size and date', /^1\.6 KB，(今天|昨天) \d\d:\d\d 修改$/.test(await text(inRow('home.json', '.ab-sub'))), await text(inRow('home.json', '.ab-sub')));
    same('the one in use', await text(inRow('home.json', '.ab-slot')), '使用中');
    ok('log', await until(`document.querySelectorAll('#ab-log div').length === 4`));
    same('log lines', await js(`[...document.querySelectorAll('#ab-log div')].map(d => d.className + '|' + d.lastChild.textContent)`),
      ['|INFO network: up', 'own|[Airbox] 检查 home.json：通过', 'warn|WARN old option', 'bad|FATAL no']);
    same('core', await text(`document.querySelector('#ab-core-now')`), '1.15.0-beta.4-r1 lite，占用存储 8.9 MiB');
    same('channel and edition', await js(`document.querySelector('#ab-channel').value + document.querySelector('#ab-edition').value`), 'betalite');
    same('menu', await js(`tablink[tablink.length - 1][1] + tabtitle[tabtitle.length - 1][1]`), 'Module_airbox.aspAirbox');
    same('the example is the one that is tested with the core', await js(`fetch('/res/airbox.js').then(x => x.text()).then(x => /const EXAMPLE = \`([\\s\\S]*?)\`;/.exec(x)[1])`), EXAMPLE);
  },
  async 'the way back to the software center'() {
    await open(three);
    const back = `document.querySelector('#ab-back')`;
    same('restart, the switch and the way back are in a row', await js(`(() => { const [a, b, c] = ['restart', 'power', 'back'].map(id => document.querySelector('#ab-' + id).getBoundingClientRect()), middle = r => r.top + r.height / 2;
      return [a.right < b.left, b.right < c.left, middle(a) === middle(b), middle(b) === middle(c)]; })()`), [true, true, true, true]);
    same('it says where it leads', await js(`[${back}.title, ${back}.ariaLabel]`), ['返回软件中心', '返回软件中心']);
    const picture = () => js(`(async () => { const url = /url\\("(.*?)"\\)/.exec(getComputedStyle(${back}).backgroundImage)[1], image = new Image(); image.src = url; await image.decode(); return [new URL(url).pathname, image.naturalWidth, image.naturalHeight]; })()`);
    same('it has the picture of the firmware', await picture(), ['/images/backprev.png', 40, 40]);
    const [x, y] = await js(`(() => { const r = ${back}.getBoundingClientRect(); return [r.x + 20, r.y + 20]; })()`);
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
    same('and the other one under the mouse', await picture(), ['/images/backprevclick.png', 40, 40]);
    await b.next(() => click(back));
    same('it leads there', await js('location.pathname'), '/Module_Softcenter.asp');
  },
  async 'switching'() {
    await open(three);
    await click(inRow('travel.json', '.ab-slot button'));
    ok('shows that it checks', await until(`${inRow('travel.json', '.ab-slot')}.textContent === '检查中…'`));
    ok('then that it switches', await until(`document.querySelector('#ab-st').textContent === '正在切换'`));
    ok('the new one is in use', await until(`${runs} && ${row('travel.json')}.classList.contains('on')`), await using());
    same('a switch is one request', actions().filter(x => x === 'use').length, 1);
    await click(inRow('draft.json', '.ab-slot button'));
    ok('a broken one is refused, with the place', await until(`${row('draft.json')}.innerText.includes('检查没通过：第 18 行，第 7 列')`), await text(row('draft.json')));
    same('the old one stays', await using(), 'travel.json');
    await click(inRow('draft.json', '.ab-sub button'));
    ok('go and fix it', await until(`(() => { const t = ${inRow('draft.json', 'textarea')}; return document.activeElement === t && t.value.slice(0, t.selectionStart).split('\\n').length === 18 && t.scrollTop > 0 && ${row('draft.json')}.querySelectorAll('.ab-paint .bad').length === 1; })()`));
  },
  async 'editing'() {
    await open(three);
    await click(inRow('draft.json', '[data-a=edit]'));
    await until(`${inRow('draft.json', 'textarea')}.value.length > 100`);
    await js(`(() => { const t = ${inRow('draft.json', 'textarea')}, p = t.value.split('\\n').slice(0, 17).join('\\n').length; t.focus(); t.setSelectionRange(p, p); })()`);
    await type(',');
    ok('an edit is marked', (await text(inRow('draft.json', '.ab-sub'))).includes('有未保存的修改'));
    ok('it can be discarded', (await text(inRow('draft.json', '.ab-foot'))).includes('放弃修改'));
    await key('s', 83, 2);
    ok('Ctrl+S saves', await until(`${message('draft.json')}.textContent === '已保存'`), await text(message('draft.json')));
    same('the router has it', router.configs.get('draft.json').text, EXAMPLE);
    same('nothing was restarted', actions(), ['read', 'read', 'save']);
    await click(inRow('draft.json', '.ab-slot button'));
    ok('it can be used now', await until(`${runs} && ${row('draft.json')}.classList.contains('on')`));
    // Another editor closes this one.
    await click(inRow('travel.json', '[data-a=edit]'));
    same('one editor at a time', await js(`[...document.querySelectorAll('.ab-edit')].filter(e => !e.hidden).length`), 1);
    await click(inRow('travel.json', '.ab-full'));
    ok('full screen', await js(`(() => { const r = document.querySelector('.ab-edit.full').getBoundingClientRect(); return r.width === innerWidth && r.height === innerHeight; })()`));
    await key('Escape', 27);
    ok('Esc leaves it', await js(`!document.querySelector('.ab-edit.full')`));
    await js(`${inRow('travel.json', 'textarea')}.focus()`); await key('Tab', 9);
    ok('Tab indents', (await js(`${inRow('travel.json', 'textarea')}.value`)).startsWith('  {'));
    await click(inRow('travel.json', '[data-a=undo]'));
    same('discarded', await js(`${inRow('travel.json', 'textarea')}.value === ${JSON.stringify(three['travel.json'])}`), true);
    same('a tab is as wide in the colors as in the text', await js(`[...new Set(['textarea', '.ab-paint'].map(x => getComputedStyle(${row('travel.json')}.querySelector(x)).tabSize))]`), ['2']);
  },
  async 'saving the config in use'() {
    await open({ 'home.json': EXAMPLE });
    await click(inRow('home.json', '[data-a=edit]')); await until(`${inRow('home.json', 'textarea')}.value.length > 100`);
    same('the button says what it does', await text(inRow('home.json', '[data-a=save]')), '保存并应用');
    // A core that runs while the switch reads off, because it could not be written: saving restarts it all the same.
    const polls = () => router.requests.filter(x => x.params[0] === 'poll').length, before = polls();
    router.enabled = false;
    for (let k = 0; k < 1500 && polls() < before + 2; k++) await sleep(10);
    await write('home.json', EXAMPLE + ' ');
    same('and says so then too', await text(inRow('home.json', '[data-a=save]')), '保存并应用');
    await click(inRow('home.json', '[data-a=undo]')); router.enabled = true;
    await write('home.json', '[' + EXAMPLE);
    await click(inRow('home.json', '[data-a=save]'));
    ok('a syntax error is not saved', (await text(message('home.json'))).startsWith('没有保存，仍在用原来的内容。'), await text(message('home.json')));
    same('the router was not asked', actions(), ['read']);
    await write('home.json', EXAMPLE + '// check: initialize outbound[1]: missing server\n');
    await click(inRow('home.json', '[data-a=save]'));
    ok('nor is one that the core finds', await until(`${message('home.json')}.textContent.includes('没有保存') && ${message('home.json')}.textContent.includes('missing server')`), await text(message('home.json')));
    same('the old text stays', router.configs.get('home.json').text, EXAMPLE);
    await write('home.json', EXAMPLE.replace('"info"', '"debug"'));
    await click(inRow('home.json', '[data-a=save]'));
    ok('applied', await until(`${message('home.json')}.textContent === '已保存并应用' && ${runs}`), await text(message('home.json')));
    ok('saved', router.configs.get('home.json').text.includes('"debug"'));
    await write('home.json', EXAMPLE + '// fail: start service: port taken\n');
    await click(inRow('home.json', '[data-a=save]'));
    ok('saved, but it does not start', await until(`${message('home.json')}.textContent.startsWith('已保存，但启动失败：')`), await text(message('home.json')));
  },
  async 'the check button'() {
    await open({ 'home.json': EXAMPLE });
    await click(inRow('home.json', '[data-a=edit]')); await until(`${inRow('home.json', 'textarea')}.value.length > 100`);
    await click(inRow('home.json', '[data-a=check]'));
    ok('passes', await until(`${message('home.json')}.textContent === '检查通过'`), await text(message('home.json')));
    await js(`(() => { const t = ${inRow('home.json', 'textarea')}; t.value += '// check: decode config at home.json: no such field: row 3, column 5\\n'; t.oninput(); })()`);
    await click(inRow('home.json', '[data-a=check]'));
    ok('the place that the core names', await until(`${message('home.json')}.innerText.includes('第 3 行，第 5 列')`), await text(message('home.json')));
    same('is selected', await js(`(() => { const t = ${inRow('home.json', 'textarea')}; return t.value.slice(0, t.selectionStart).split('\\n').length; })()`), 3);
    ok('nothing was saved', !router.configs.get('home.json').text.includes('no such field'));
  },
  async 'a new text from the router clears the check result'() {
    await open(three); await edit('travel.json');
    const change = async text => {
      router.configs.set('travel.json', { text, time: router.stamp() }); await js(`window.dispatchEvent(new Event('focus'))`);
      ok('the editor has the new text', await until(`${inRow('travel.json', 'textarea')}.value === ${JSON.stringify(text)}`));
    };
    await click(inRow('travel.json', '[data-a=check]'));
    ok('passes', await until(`${message('travel.json')}.textContent === '检查通过'`));
    await change('{');
    same('the old result is gone', await text(message('travel.json')), '');
    await click(inRow('travel.json', '[data-a=check]'));
    ok('a bad line is marked', await until(inRow('travel.json', '.ab-paint .bad')));
    await change('{}');
    same('the error and the mark are gone', [await text(message('travel.json')), await js(`!!${inRow('travel.json', '.ab-paint .bad')}`)], ['', false]);
  },
  async 'a switch that fails comes back'() {
    await open({ 'home.json': EXAMPLE, 'travel.json': EXAMPLE + '// fail: start service: listen tcp 127.0.0.1:2080: bind: address already in use\n' });
    await click(inRow('travel.json', '.ab-slot button'));
    ok('says so with the reason', await until(`${inRow('travel.json', '.ab-sub')}.innerText === '启动失败，已换回 home.json：start service: listen tcp 127.0.0.1:2080: bind: address already in use'`), await text(inRow('travel.json', '.ab-sub')));
    ok('the old one runs', await until(runs) && await using() === 'home.json', await using());
  },
  async 'an answer from before the action'() {
    // A poll reads the state, the action begins, and only then the answer arrives. The action goes on for longer.
    const during = async (pause, act) => {
      Object.assign(router, { late: { poll: 500 }, pause }); const polls = () => router.requests.filter(x => x.params[0] === 'poll').length, before = polls();
      while (polls() === before) await sleep(5);
      await act();
    };
    await open({ 'home.json': EXAMPLE, 'travel.json': EXAMPLE + '// check: initialize outbound[1]: missing server\n' }); await until(runs);
    await during(1500, () => click(inRow('travel.json', '.ab-slot button')));
    await sleep(800); same('the switch is still under way', await text(inRow('travel.json', '.ab-slot')), '检查中…');
    router.late = {}; ok('and its result is shown', await until(`${row('travel.json')}.innerText.includes('missing server')`), await text(row('travel.json')));
    // A list from before a new name must not cost the text that is being written.
    await open(three); await until(runs); await click(inRow('travel.json', '[data-a=edit]')); await until(`${inRow('travel.json', 'textarea')}.value.length > 100`);
    await js(`(() => { const t = ${inRow('travel.json', 'textarea')}; t.value = 'half done'; t.oninput(); })()`);
    await click(inRow('travel.json', '.ab-name button')); await js(`document.activeElement.select()`); await type('trip');
    Object.assign(router, { late: { poll: 500 } }); const before = router.requests.length; await again();
    while (!router.requests.slice(before).some(x => x.params[0] === 'poll' && x.params[2] === '1')) await sleep(5);
    await key('Enter', 13); ok('renamed', await until(`${row('trip.json')}`), await names());
    await sleep(800); router.late = {}; await until(`document.querySelector('#ab-stx').textContent.startsWith('已运行')`);
    same('the text is still there', await js(`${inRow('trip.json', 'textarea')}?.value`), 'half done');
    same('every config once', await names(), 'home.json,trip.json,draft.json');
    // And the other way round: the router has the new name, and its answer takes a while.
    router.late = { rename: 600 }; router.requests.length = 0;
    await click(inRow('trip.json', '.ab-name button')); await js(`document.activeElement.select()`); await type('tour'); await key('Enter', 13);
    await asked('rename'); await again(); await sleep(1000); router.late = {};
    same('the text is there with the next name', await js(`${inRow('tour.json', 'textarea')}?.value`), 'half done');
    same('and every config once', await names(), 'home.json,tour.json,draft.json');
  },
  async 'a config that is gone'() {
    await open(three); await until(runs); await edit('travel.json'); await write('travel.json', 'half done');
    router.configs.delete('travel.json'); router.configs.delete('draft.json'); await again();
    ok('goes from the list', await until(`!${row('draft.json')}`), await names());
    same('with unsaved text it stays', [await names(), await js(`${inRow('travel.json', 'textarea')}?.value`)], ['home.json,travel.json', 'half done']);
    ok('and tells why', (await text(inRow('travel.json', '.ab-sub'))).includes('路由器上已经没有这份配置'), await text(inRow('travel.json', '.ab-sub')));
    same('there is nothing to switch to', await text(inRow('travel.json', '.ab-slot')), '');
    await click(inRow('travel.json', '[data-a=undo]')); await again();
    ok('until the text is given up', await until(`!${row('travel.json')}`), await names());
  },
  async 'a switch with unsaved text'() {
    await open(three); await until(runs); await edit('travel.json'); await write('travel.json', EXAMPLE + '// mine\n');
    router.full = true; await click(inRow('travel.json', '.ab-slot button')); await asked('save'); await over();
    same('does not use the text from before', [actions().includes('use'), await using()], [false, 'home.json']);
    same('says why', await text(inRow('travel.json', '.ab-sub')), '没有切换，因为修改没有保存：写不进去，存储空间可能满了');
    ok('and keeps the text', (await js(`${inRow('travel.json', 'textarea')}.value`)).endsWith('// mine\n') && !(await js(`${inRow('travel.json', '[data-a=save]')}.disabled`)));
    router.finish = ({ id, kind, name }) => ({ id, kind, state: 'failed', message: '操作意外中断', name }); router.requests.length = 0;
    await click(inRow('travel.json', '.ab-slot button')); await asked('save'); await over();
    same('nor one that nobody knows', [actions().includes('use'), await text(inRow('travel.json', '.ab-sub'))], [false, '没有切换：没等到结果，请刷新页面看看']);
    router.full = false; await click(inRow('travel.json', '.ab-slot button'));
    ok('works once there is room', await until(`${runs} && ${row('travel.json')}.classList.contains('on')`), await using());
    same('with that text', router.configs.get('travel.json').text, EXAMPLE + '// mine\n');
    for (const [refuse, words] of [[{ error: 'no_space' }, '写不进去，存储空间可能满了'], [{ message: '操作意外中断' }, '操作意外中断']]) {
      router.refuse = refuse; router.requests.length = 0; await click(inRow('home.json', '.ab-slot button')); await asked('use'); await over();
      same('what is wrong has nothing to do with the config', await text(inRow('home.json', '.ab-sub')), words);
    }
  },
  async 'a core that was stopped from the command line'() {
    await open(three); await until(runs); router.phase = 'stopped';
    ok('what the page says', await until(`document.querySelector('#ab-st').textContent === '已停止'`) && (await state()).split('|')[1] === '开关还开着，重新拨号或重启路由器后会再启动', await state());
    same('the switch is on', await js(`document.querySelector('#ab-power').getAttribute('aria-checked')`), 'true');
    await edit('home.json'); same('saving starts it', await text(inRow('home.json', '[data-a=save]')), '保存并应用');
    await click(`document.querySelector('#ab-power')`); await until(`document.querySelector('#ab-power').getAttribute('aria-checked') === 'false'`);
    same('it can be switched off', [actions().at(-1), router.enabled, await state()], ['off', false, '已停止|流量按固件原来的方式走']);
    ok('then there is nothing to start again', await js(`document.querySelector('#ab-restart').hidden`)); same('and saving is only saving', await text(inRow('home.json', '[data-a=save]')), '保存');
    router.run(); await until(runs); router.phase = 'stopped'; await until(`document.querySelector('#ab-st').textContent === '已停止'`);
    same('or started', await text(`document.querySelector('#ab-restart')`), '启动');
    await click(`document.querySelector('#ab-restart')`); ok('which it does', await until(runs), await state());
    same('and can be started again later', await text(`document.querySelector('#ab-restart')`), '重启');
  },
  async 'a stop that was cut off'() {
    // The minute task does the rest. Until then the router only saves.
    await open(three); await until(runs); Object.assign(router, { phase: 'stopping', enabled: false });
    await until(`document.querySelector('#ab-power').getAttribute('aria-checked') === 'true' && document.querySelector('#ab-st').textContent !== '运行中'`);
    await edit('home.json'); same('saving is only saving', await text(inRow('home.json', '[data-a=save]')), '保存');
    await write('home.json', '{ "log": '); await click(inRow('home.json', '[data-a=save]'));
    ok('also of a text with an error', await until(`${message('home.json')}.textContent.startsWith('已保存，但检查没通过：')`), await text(message('home.json')));
  },
  async 'an action of another page'() {
    await open(three); await until(runs); await edit('travel.json'); await write('travel.json', EXAMPLE);
    const blocked = () => js(`[${inRow('draft.json', '.ab-slot button')}?.disabled, ${inRow('travel.json', '[data-a=save]')}.disabled, document.querySelector('#ab-power').disabled].join()`);
    router.task = { id: '777', kind: 'core_check', state: 'running', message: '', name: '' };
    ok('keeps the buttons busy', await until(`document.querySelector('#ab-power').disabled && ${inRow('draft.json', '.ab-slot button')}.disabled`), await blocked());
    same('the restart, too', await js(`document.querySelector('#ab-restart').disabled`), true);
    router.task = { ...router.task, state: 'ok' };
    ok('until it is over', await until(`!document.querySelector('#ab-power').disabled && !${inRow('draft.json', '.ab-slot button')}.disabled && !${inRow('travel.json', '[data-a=save]')}.disabled`), await blocked());
    // One that begins and ends between two polls
    Object.assign(router, { active: 'travel.json', core: { ...router.core, id: '1.15.1-r1' }, task: { id: '778', kind: 'use', state: 'ok', message: '', name: 'travel.json' } });
    ok('what it changed is shown', await until(`${row('travel.json')}.classList.contains('on') && document.querySelector('#ab-core-now').textContent.startsWith('1.15.1-r1')`), [await using(), await text(`document.querySelector('#ab-core-now')`)]);
  },
  async 'a stop that does not happen'() {
    await open(three); await until(runs);
    for (const [refuse, words] of [[{ error: 'busy' }, '没能停止：有操作正在进行，请稍后再试'], [{ message: '操作意外中断' }, '没能停止：操作意外中断']]) {
      router.refuse = refuse; router.requests.length = 0; await click(`document.querySelector('#ab-power')`); await asked('off'); await over();
      same('is told', [await text(`document.querySelector('#ab-tip')`), (await state()).split('|')[0]], [words, '运行中']);
    }
  },
  async 'writing on while the router works'() {
    const bad = EXAMPLE + '// check: decode config at home.json: no such field: row 3, column 5\n', cursor = () => js(`${inRow('home.json', 'textarea')}.selectionStart`);
    await open(three); await until(runs); await edit('home.json'); router.pause = 600;
    for (const [action, text_sent, words] of [['check', EXAMPLE, ''], ['check', bad, ''], ['save', bad, '没有保存，仍在用原来的内容。检查没通过：\ndecode config at home.json: no such field: row 3, column 5']]) {
      router.requests.length = 0; await write('home.json', text_sent + ' '); await click(inRow('home.json', `[data-a=${action}]`)); await asked(action);
      await write('home.json', text_sent + '  '); await js(`${inRow('home.json', 'textarea')}.setSelectionRange(7, 7)`); await over();
      same(`${action}: the result is for what was sent`, [await text(message('home.json')), await cursor(), await js(`${row('home.json')}.querySelectorAll('.ab-paint .bad').length`)], [words, 7, 0]);
    }
    await write('home.json', EXAMPLE + '// new\n'); router.requests.length = 0; await click(inRow('home.json', '[data-a=save]')); await asked('save');
    ok('what is being saved cannot be discarded', await js(`${inRow('home.json', '[data-a=undo]')}.disabled`)); await over();
    same('after that there is nothing to discard', [router.configs.get('home.json').text, await js(`${inRow('home.json', '[data-a=undo]')}.hidden`)], [EXAMPLE + '// new\n', true]);
    await write('home.json', 'x'); ok('and the next text can be', !(await js(`${inRow('home.json', '[data-a=undo]')}.disabled`)));
  },
  async 'a save while a switch saves its draft'() {
    // The switch uploads the draft first, and a quicker upload of a newer draft would come back before it.
    await open(three); await edit('travel.json');
    const first = EXAMPLE + '// one\n', second = EXAMPLE + '// two\n';
    await write('travel.json', first);
    router.uploads_late = [1500, 0];
    await click(inRow('travel.json', '.ab-slot button'));
    await write('travel.json', second); await js(`${inRow('travel.json', 'textarea')}.focus()`); await key('s', 83, 2);
    await asked('use'); await over(); await sleep(1600);
    same('the switch saved what it found', router.configs.get('travel.json').text, first);
    same('the newer text stays, not saved', [await js(`${inRow('travel.json', 'textarea')}.value`), await js(`!${inRow('travel.json', '[data-a=undo]')}.hidden`)], [second, true]);
    same('and was not sent', actions().filter(x => x === 'save').length, 1);
  },
  async 'the switch is disabled while a config is being saved or checked'() {
    await open(three); await edit('travel.json');
    const first = EXAMPLE, second = EXAMPLE.replace('"info"', '"debug"'), to = inRow('travel.json', '.ab-slot button');
    const sent = () => actions().filter(x => x === 'save' || x === 'use');
    await write('travel.json', first); router.uploads_late = [1500, 0];
    await click(inRow('travel.json', '[data-a=save]'));
    same('disabled during the upload', await js(`${to}.disabled`), true);
    await write('travel.json', second); await click(to); await sleep(300);
    same('nothing overtakes the upload', sent(), []);
    ok('the save ends', await until(`${message('travel.json')}.textContent === '已保存'`));
    same('only the first text was saved', [sent(), router.active, router.configs.get('travel.json').text], [['save'], 'home.json', first]);
    same('the second is still a draft', [await js(`${inRow('travel.json', 'textarea')}.value`), await js(`${inRow('travel.json', '[data-a=undo]')}.hidden`)], [second, false]);
    same('enabled after saving', await js(`${to}?.disabled`), false);
    router.uploads_late = [500]; await click(inRow('travel.json', '[data-a=check]'));
    same('disabled while the check uploads', await js(`${to}?.disabled`), true);
    ok('the check ends', await until(`${message('travel.json')}.textContent === '检查通过'`));
    same('enabled after checking', await js(`${to}?.disabled`), false);
  },
  async 'a refresh during a save keeps a draft changed back to the old text'() {
    await open(three); await edit('travel.json');
    const was = three['travel.json'], written = Promise.withResolvers(), end = Promise.withResolvers();
    router.finish = async task => { written.resolve(); await end.promise; return task; };
    await write('travel.json', '{}'); await click(inRow('travel.json', '[data-a=save]')); await written.promise;
    await write('travel.json', was); await js(`window.dispatchEvent(new Event('focus'))`);
    ok('the page sees the new file before the save ends', await until(`${inRow('travel.json', '.ab-sub')}.textContent.startsWith('2 B，')`));
    end.resolve(); await over();
    same('the saved text and the draft', [router.configs.get('travel.json').text, await js(`${inRow('travel.json', 'textarea')}.value`)], ['{}', was]);
    ok('the draft is unsaved', (await text(inRow('travel.json', '.ab-sub'))).includes('有未保存的修改'));
  },
  async 'a save without a result keeps a draft changed back to the old text'() {
    // Another page has begun something before this one could ask how its save went. Or the action's process was ended after it had written the file.
    const was = three['travel.json'];
    for (const [why, result] of [['another action', () => ({ id: 'other', kind: 'core_check', state: 'ok', message: '', name: '' })],
      ['cut off', ({ id, kind, name }) => ({ id, kind, state: 'failed', message: '操作意外中断', name })]]) {
      await open(three); await edit('travel.json');
      const written = Promise.withResolvers(), end = Promise.withResolvers();
      router.finish = async task => { written.resolve(); await end.promise; return result(task); };
      await write('travel.json', '{}'); await click(inRow('travel.json', '[data-a=save]')); await written.promise;
      await write('travel.json', was); end.resolve();
      ok(`${why}: the result is lost`, await until(`${message('travel.json')}.textContent === '没等到结果，请刷新页面看看'`), await text(message('travel.json')));
      ok(`${why}: the page sees the new file`, await until(`${inRow('travel.json', '.ab-sub')}.textContent.startsWith('2 B，')`)); await sleep(300);
      same(`${why}: the saved text and the draft`, [router.configs.get('travel.json').text, await js(`${inRow('travel.json', 'textarea')}.value`)], ['{}', was]);
      ok(`${why}: the draft is unsaved`, (await text(inRow('travel.json', '.ab-sub'))).includes('有未保存的修改'), await text(inRow('travel.json', '.ab-sub')));
      await click(inRow('travel.json', '[data-a=undo]'));
      same(`${why}: giving it up shows what the router has`, await js(`${inRow('travel.json', 'textarea')}.value`), '{}');
    }
    // Nothing was saved, and nothing was typed meanwhile.
    router.finish = async () => ({ id: 'third', kind: 'core_check', state: 'ok', message: '', name: '' }); router.full = true;
    await write('travel.json', '{ }'); await click(inRow('travel.json', '[data-a=save]')); await until(`${message('travel.json')}.textContent === '没等到结果，请刷新页面看看'`); await sleep(300);
    ok('what was not saved is still a draft', (await text(inRow('travel.json', '.ab-sub'))).includes('有未保存的修改'), await text(inRow('travel.json', '.ab-sub')));
  },
  async 'an editor and a file that changes on the router'() {
    // The page reads the config in use first.
    await open(three); await until(runs); await asked('read'); await sleep(100);
    const change = (name, text) => router.configs.set(name, { text, time: router.configs.get(name).time + 60 });
    // While the text is on its way, Tab changes nothing.
    router.reads = [1500]; await click(inRow('travel.json', '[data-a=edit]'));
    await js(`${inRow('travel.json', 'textarea')}.focus()`); await key('Tab', 9);
    ok('the text comes', await until(`${inRow('travel.json', 'textarea')}.value === ${JSON.stringify(three['travel.json'])}`), await js(`${inRow('travel.json', 'textarea')}.value.slice(0, 20)`));
    ok('and nothing is changed', await js(`${inRow('travel.json', '[data-a=undo]')}.hidden`));
    // A draft that is back to the saved text is no change, also when the file changes then.
    const was = three['travel.json'];
    await write('travel.json', was + ' '); await write('travel.json', was);
    change('travel.json', EXAMPLE + '// new\n'); await again();
    ok('the new text is shown', await until(`${inRow('travel.json', 'textarea')}.value === ${JSON.stringify(EXAMPLE + '// new\n')}`), await js(`${inRow('travel.json', 'textarea')}.value.slice(-20)`));
    ok('as no change', await js(`${inRow('travel.json', '[data-a=undo]')}.hidden`));
    // What the check of an old text found says nothing about a new one.
    await click(inRow('travel.json', '[data-a=edit]'));
    change('travel.json', EXAMPLE + '// check: initialize outbound[1]: missing server\n'); await again(); await sleep(500);
    await click(inRow('travel.json', '.ab-slot button')); await asked('use'); await over();
    ok('a check that failed', (await text(inRow('travel.json', '.ab-sub'))).startsWith('检查没通过'), await text(inRow('travel.json', '.ab-sub')));
    change('travel.json', EXAMPLE); await again();
    ok('is gone with the text that it was about', await until(`!${inRow('travel.json', '.ab-sub')}.textContent.startsWith('检查没通过')`), await text(inRow('travel.json', '.ab-sub')));
  },
  async 'a text that is too large'() {
    await open(three); await edit('draft.json'); await write('draft.json', `{ "x": "${'a'.repeat(1048577)}" }`); router.requests.length = 0;
    await click(inRow('draft.json', '[data-a=check]'));
    ok('is not checked', await until(`${message('draft.json')}.textContent === '没有检查：文件超过 1 MiB'`), await text(message('draft.json')));
    await click(inRow('draft.json', '[data-a=save]'));
    ok('nor saved', await until(`${message('draft.json')}.textContent === '没有保存：文件超过 1 MiB'`), await text(message('draft.json')));
    same('and nothing was sent', actions(), []);
  },
  async 'what is on the router'() {
    await open(three); await until(runs); await asked('read'); await sleep(100);
    const change = (name, text) => router.configs.set(name, { text, time: router.configs.get(name).time + 60 });
    // Changed from the command line, while the page has read it before
    await b.send('Browser.setDownloadBehavior', { behavior: 'deny' });
    await js(`{ const real = URL.createObjectURL; URL.createObjectURL = blob => { blob.text().then(text => { window.given = text; }); return real(blob); }; }`);
    change('home.json', '{ "changed": 1 }'); await click(inRow('home.json', '[data-a=more]')); await click(button('.ab-menu', '下载'));
    same('is what a download has', await until(`window.given`), '{ "changed": 1 }');
    // The file changes while it is being read, and the older reading arrives last.
    router.reads = [900]; await click(inRow('travel.json', '[data-a=edit]')); router.requests.length = 0; await sleep(100);
    change('travel.json', '{ "changed": 2 }'); await again(); await asked('read'); await sleep(1200);
    same('the newer one stays', await js(`${inRow('travel.json', 'textarea')}.value`), '{ "changed": 2 }');
    ok('and can be edited', !(await js(`${inRow('travel.json', 'textarea')}.readOnly`)) && (await text(message('travel.json'))) === '', await text(message('travel.json')));
    router.configs.set('ssh.json', { text: '{}', time: 1797740000 }); await js(`window.dispatchEvent(new Event('focus'))`);
    ok('coming back from another window is enough to see a new file', await until(`${row('ssh.json')}`), await names());
  },
  async 'what changes on the router while the page reads it'() {
    // The first reading of the config in use, without an editor, is slow, and the file changes meanwhile.
    router.calm(); router.reset(three); router.run(); router.reads = [900]; router.requests.length = 0;
    await b.go(router.url); await asked('read');
    router.configs.set('home.json', { text: EXAMPLE.replace('"info"', '"warn"'), time: router.configs.get('home.json').time + 60 }); await again();
    await sleep(1300); await edit('home.json');
    ok('the newer text is the one in the editor', (await js(`${inRow('home.json', 'textarea')}.value`)).includes('"warn"'), await js(`${inRow('home.json', 'textarea')}.value.slice(0, 40)`));
    // Two saves of the same size in the same second, and a change from the command line after them.
    await click(inRow('draft.json', '[data-a=edit]')); await until(`${inRow('draft.json', 'textarea')}.value.length > 100`);
    router.frozen = Math.floor(Date.now() / 1000);
    for (const text of [EXAMPLE + '// one\n', EXAMPLE + '// two\n']) {
      await write('draft.json', text); await click(inRow('draft.json', '[data-a=save]'));
      ok('saved', await until(`${message('draft.json')}.textContent === '已保存'`), await text_of(message('draft.json')));
      await js(`${message('draft.json')}.textContent = ''`);
    }
    await sleep(500);
    router.configs.set('draft.json', { text: '{ "from": "ssh" }', time: router.frozen + 60 }); await again();
    ok('is not taken for what the page saved', await until(`${inRow('draft.json', 'textarea')}.value === '{ "from": "ssh" }'`), await js(`${inRow('draft.json', 'textarea')}.value.slice(-20)`));
    // Unsaved text stays when the file changes, and can be checked all the same.
    await write('draft.json', '{ "mine": 1 }'); router.configs.set('draft.json', { text: '{ "from": "ssh", "again": 1 }', time: router.frozen + 120 }); await again(); await sleep(300);
    same('the text stays', await js(`${inRow('draft.json', 'textarea')}.value`), '{ "mine": 1 }');
    same('and can be checked', await js(`${inRow('draft.json', '[data-a=check]')}.disabled`), false);
  },
  async 'a button that is held while the list is refreshed'() {
    // Coming back to the page by pressing a button refreshes the list, and the answer may be there before the button is let go.
    await open({ ...three, 'old.json': EXAMPLE, 'count.json': '', 'last.json': EXAMPLE }); await until(runs);
    const hold = async (what, selector) => {
      const buttons = `[...document.querySelectorAll(${JSON.stringify(selector)})].filter(x => !x.disabled && x.offsetParent)`, count = await js(`${buttons}.length`), lost = [];
      for (let k = 0; k < count; k++) {
        const [x, y, label] = await js(`(() => { const e = window.held = ${buttons}[${k}]; window.clicked = null; e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, e.getAttribute('aria-label') || e.textContent]; })()`);
        const mouse = type => b.send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 }), size = (router.configs.get('count.json').text += ' ').length;
        await mouse('mousePressed'); await js(`dispatchEvent(new Event('focus'))`);
        await until(`${inRow('count.json', '.ab-sub')}.textContent.startsWith('${size} B，')`);
        await mouse('mouseReleased');
        if (!await js(`window.clicked === window.held`)) lost.push(label);
      }
      ok(`${what}: there are some`, count > 0); same(`${what}: all ${count} are clicked`, lost, []);
    };
    // As many buttons as the page can show at one time. What they do is for the other tests.
    router.offers = { beta: '1.15.1-r1' }; await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换'));
    await click(inRow('draft.json', '.ab-slot button')); await until(inRow('draft.json', '.ab-sub button'));
    await click(inRow('old.json', '[data-a=more]')); await click(button('.ab-menu', '删除'));
    await edit('travel.json'); await write('travel.json', EXAMPLE + '//');
    await js(`addEventListener('click', e => { e.stopImmediatePropagation(); window.clicked = e.target.closest('button'); }, true)`);
    await hold('the page', '#ab button');
    Object.assign(router, { phase: 'gaveup', reason: 'start', text: 'x' }); await until(`document.querySelector('#ab-again')`);
    await hold('the notice', '#ab-notice button');
    await js(`${inRow('last.json', '[data-a=more]')}.onclick({ stopPropagation() {}, currentTarget: ${inRow('last.json', '[data-a=more]')} })`);
    await hold('the menu', '.ab-menu button');
  },
  async 'renaming'() {
    await open(three);
    await click(inRow('home.json', '.ab-name button'));
    same('only the base name is selected', await js(`(() => { const i = document.activeElement; return i.value.slice(i.selectionStart, i.selectionEnd); })()`), 'home');
    await type('家里'); await key('Enter', 13);
    ok('the extension stays', await until(`[...document.querySelectorAll('#ab-list .ab-name b')][0]?.textContent === '家里.json'`), await names());
    same('still in use', await using(), '家里.json');
    same('never restarts', [actions().includes('restart'), (await state()).split('|')[0]], [false, '运行中']);
    for (const [name, words] of [['travel.json', '已经有同名的配置'], ['a/b', '名字里不能有斜杠'], [' ', '名字不能为空']]) {
      await click(inRow('家里.json', '.ab-name button')); await js(`document.activeElement.select()`); await type(name); await key('Enter', 13);
      same(`refused: ${name}`, await text(`document.querySelector('#ab-list>li .ab-sub')`), words);
      await key('Escape', 27);
    }
    same('Esc keeps the old name', (await names()).split(',')[0], '家里.json');
  },
  async 'adding and deleting'() {
    const folder = mkdtempSync(join(tmpdir(), 'airbox-files-'));
    for (const [name, content] of Object.entries({ 'uploaded.json': EXAMPLE, 'broken.json': '{ "log": { "level": "info" } "x": 1 }', 'big.json': ' '.repeat(1048577), 'notes.txt': '{}' })) writeFileSync(join(folder, name), content);
    await open({ 'home.json': EXAMPLE });
    await b.files('#ab-file', [join(folder, 'uploaded.json'), join(folder, 'broken.json')]);
    ok('two files added', await until(`document.querySelectorAll('#ab-list>li').length === 3`), await names());
    same('none switched to', await using(), 'home.json');
    ok('the broken one says where', await until(`${row('broken.json')}?.innerText.includes('检查没通过：第 1 行，第 30 列')`), await text(row('broken.json')));
    same('as they were', router.configs.get('uploaded.json').text, EXAMPLE);
    await b.files('#ab-file', [join(folder, 'uploaded.json'), join(folder, 'big.json'), join(folder, 'notes.txt')]);
    ok('a name that is taken gets a number', await until(`${row('uploaded-2.json')} && ${row('notes.txt.json')}`), await names());
    same('what is too big is named', await text(`document.querySelector('#ab-tip')`), '没有添加 big.json：文件超过 1 MiB');
    await click(inRow('uploaded-2.json', '[data-a=more]'));
    await click(button('.ab-menu', '复制一份'));
    ok('copied', await until(`${row('uploaded-2-2.json')}`), await names());
    await click(inRow('uploaded-2.json', '[data-a=more]'));
    await click(button('.ab-menu', '删除'));
    ok('asks first', (await text(row('uploaded-2.json'))).includes('删除后无法找回'));
    same('not yet', router.configs.has('uploaded-2.json'), true);
    await click(`${row('uploaded-2.json')}.querySelectorAll('.ab-sub button')[0]`);
    ok('deleted', await until(`!${row('uploaded-2.json')}`) && !router.configs.has('uploaded-2.json'), await names());
    await click(inRow('home.json', '[data-a=more]'));
    ok('the one in use cannot be deleted', await js(`${button('.ab-menu', '删除')}.disabled`)); await key('Escape', 27);
    // Dropping files on the list
    await js(`(() => { const d = new DataTransfer(); d.items.add(new File(['{}'], '拖进来.json')); for (const type of ['dragenter', 'drop']) document.querySelector('#ab-list').dispatchEvent(new DragEvent(type, { dataTransfer: d, bubbles: true })); })()`);
    ok('dropped', await until(`${row('拖进来.json')}`), await names());
    rmSync(folder, { recursive: true });
  },
  async 'polling continues after adding a deeply nested config'() {
    await open({ 'home.json': EXAMPLE });
    await js(`(() => { const d = new DataTransfer(); d.items.add(new File(['['.repeat(5000) + ']'.repeat(5000)], 'deep.json'));
      document.querySelector('#ab-list').dispatchEvent(new DragEvent('drop', { dataTransfer: d, bubbles: true })); })()`);
    ok('listed', await until(`${row('deep.json')}`), await names());
    same('no failure adding it', await js(`document.querySelector('#ab-tip').classList.contains('bad')`), false);
    router.say('after the upload'); await again();
    ok('the list can be refreshed', await until(`document.querySelector('#ab-log').textContent.includes('after the upload')`));
    router.say('next poll');
    ok('polling continues', await until(`document.querySelector('#ab-log').textContent.includes('next poll')`));
    ok('still connected', (await state()).split('|')[1].startsWith('已运行'), await state());
  },
  async 'the first visit'() {
    await open({}, false);
    same('state', await state(), '已停止|先添加一份配置');
    ok('the switch has nothing to start', await js(`document.querySelector('#ab-power').disabled`));
    await click(`document.querySelector('#ab-new2')`);
    ok('a config from the example', await until(`document.activeElement?.value === '新配置.json'`));
    await key('Enter', 13);
    same('selected', [await using(), router.configs.get('新配置.json').text], ['新配置.json', EXAMPLE]);
    await click(`document.querySelector('#ab-power')`);
    ok('started', await until(runs), await state());
    same('it starts as it is', await text(inRow('新配置.json', '.ab-hints')), '');
  },
  async 'the switch'() {
    await open(three);
    await click(`document.querySelector('#ab-power')`);
    ok('says that it stops', await until(`document.querySelector('#ab-st').textContent === '正在停止'`));
    ok('off', await until(`document.querySelector('#ab-st').textContent === '已停止'`)); same('what that means', (await state()).split('|')[1], '流量按固件原来的方式走');
    await click(inRow('travel.json', '.ab-slot button'));
    ok('while off a switch only selects', await until(`${inRow('travel.json', '.ab-slot')}.textContent === '已选用'`) && (await state()).startsWith('已停止'), await state());
    await click(`document.querySelector('#ab-power')`); ok('on', await until(runs));
    await click(`document.querySelector('#ab-restart')`); ok('restart', await until(`document.querySelector('#ab-st').textContent === '正在重启'`) && await until(runs));
    Object.assign(router, { phase: 'retrying', text: 'x' });
    ok('a core that fails', await until(`document.querySelector('#ab-st').textContent === '核心退出，正在重试'`));
    ok('can be switched off at any time', !(await js(`document.querySelector('#ab-power').disabled`)));
    for (const [reason, words] of [['wan', '正在等网络连通'], ['clock', '正在等路由器对好时间']]) { Object.assign(router, { phase: 'waiting', reason }); ok(words, await until(`document.querySelector('#ab-st').textContent === ${JSON.stringify(words)}`)); }
  },
  async 'rules left behind are shown while retrying or waiting'() {
    await open(three);
    for (const [phase, words] of [['retrying', '核心退出，正在重试'], ['waiting', '正在等网络连通']]) {
      Object.assign(router, { phase, reason: phase === 'waiting' ? 'wan' : '', left: true });
      await until(`document.querySelector('#ab-st').textContent === '${words}'`);
      same(phase, await state(), words + '|有规则没能撤掉，重启路由器可以清除');
      router.left = false;
      ok('cleared when no rules remain', await until(`document.querySelector('#ab-stx').textContent === ''`), await state());
    }
  },
  async 'notices'() {
    await open(three);
    const cases = [
      [{ reason: 'config', text: 'decode config at home.json: row 3, column 7' }, 'home.json 有问题，核心没有启动\ndecode config at home.json: row 3, column 7\n改好以后点“再试一次”，或者换一份配置。'],
      [{ reason: 'conflict', text: 'fancyss' }, 'fancyss 正在运行，Airbox 没有启动\n两个插件同时接管流量会互相影响。先停用它，再回来打开。'],
      [{ reason: 'start', text: 'start service: port taken' }, '核心连续启动失败，已撤掉全部规则\nstart service: port taken\n现在上网不受影响，但不走代理。处理好以后点“再试一次”，或者换一份配置。'],
      [{ reason: 'kernel', text: 'addrtype' }, '这台路由器跑不了核心\n内核里缺少 addrtype。'],
      [{ reason: 'ipv6', text: 'tun 写了 IPv6 地址，但固件没有开启 IPv6' }, '固件没有开启 IPv6，核心没有启动\nhome.json 的 tun 写了 IPv6 地址。在固件里打开 IPv6，或者删掉这个地址，再点“再试一次”。']];
    for (const [set, words] of cases) {
      Object.assign(router, { phase: 'gaveup', ...set });
      ok(set.reason, await until(`document.querySelector('#ab-notice p')?.innerText === ${JSON.stringify(words)}`), await text(`document.querySelector('#ab-notice p')`));
    }
    same('state', await state(), '已停用代理|网络已恢复成固件默认');
    // Rules of the core that could not be taken away
    Object.assign(router, { reason: 'start', text: 'start service: port taken', left: true });
    ok('rules that stay', await until(`document.querySelector('#ab-notice p')?.innerText === ${JSON.stringify('核心连续启动失败\nstart service: port taken\n有规则没能撤掉，上网可能受影响，重启路由器可以清除。处理好以后点“再试一次”，或者换一份配置。')}`),
      await text(`document.querySelector('#ab-notice p')`));
    same('state with rules that stay', await state(), '已停用代理|有规则没能撤掉，重启路由器可以清除');
    Object.assign(router, { phase: 'stopped', reason: '' });
    ok('and when it is off', await until(`document.querySelector('#ab-stx').textContent === '有规则没能撤掉，重启路由器可以清除'`), await state());
    Object.assign(router, { phase: 'gaveup', reason: 'start', left: false });
    same('nothing is in use', await text(inRow('home.json', '.ab-slot')), '已选用');
    await click(`document.querySelector('#ab-again')`);
    ok('try again', await until(`${runs} && document.querySelector('#ab-notice').hidden`), await state());
  },
  async 'hints'() {
    const change = (from, to) => { const changed = EXAMPLE.replace(from, to); if (changed === EXAMPLE) throw new Error('the example has changed: ' + from); return changed; };
    const cases = [
      ['路由器开着 AiProtection，tun 里要加三行标记，否则直连 UDP 会逐包经过核心，端口转发会失效。', change(/ +"auto_redirect_input_mark": "0x3",\n/, '')],
      ['tun 没写 include_interface，会连路由器自己和访客网络一起接管。', change('"include_interface": ["br0"],', '')],
      ['tun 没开 auto_redirect，直连流量也会全部经过核心。', change('"auto_redirect": true,', '')],
      ['没有让内网地址走 bypass，访问其他网段和端口回流可能不通。', change('{ "ip_is_private": true, "action": "bypass" },', '')],
      ['sniff 写在 bypass 前面，所有 TCP 连接都会先进核心。', change('{ "port": 53,', '{ "action": "sniff" }, { "port": 53,')]];
    for (const [words, config] of cases) {
      await open({ 'home.json': config }); router.dpi = true; await b.go(router.url);
      ok(words, await until(`${row('home.json')} && ${inRow('home.json', '.ab-hints')}.innerText === ${JSON.stringify(words)}`), await text(row('home.json')));
      ok('does not get in the way', await until(runs));
    }
    // Which marks last depends on what else the router runs. The core takes the bits of two of them, and over IPv6 one more where two bits have no room for another value.
    const marks = (...values) => ['0x3', '0x4', '0x5'].reduce((text, old, k) => text.replace(`"${old}"`, JSON.stringify(values[k])), EXAMPLE), high = marks('0x3000', '0x4000', '0x5000');
    const dual = config => config.replace('["172.19.0.1/30"]', '["172.19.0.1/30", "fdfe:dcba:9876::1/126"]'), two = dual(high.replace('"tun",', '"tun", "tag": "one", "auto_route": true }, { "type": "tun",'));
    const low = '路由器开着 AiProtection，三行标记要照示例写 0x3、0x4、0x5，换成别的值它可能不保留。', up = '路由器开着传统 QoS，三行标记要写成 0x3000、0x4000、0x5000，否则有的连接会不通。',
      none = '路由器同时开着传统 QoS 和 AiProtection，没有哪组标记能用，有的连接会不通，要关掉其中一个。';
    for (const [dpi, qos, config, words] of [[true, false, high, low], [true, false, dual(EXAMPLE), ''], [true, false, marks('0x3', '0x4', '0x2025'), ''], [true, false, change(/,\n +"auto_redirect_reset_mark": "0x5"/, ''), ''],
      [true, false, marks(1, '2', '0X4'), ''], [true, false, dual(marks(1, '2', '0X4')), low], [true, false, dual(marks(1, 2, 5)), ''], [true, false, EXAMPLE.replace('"auto_redirect_input_mark"', '"Auto_Redirect_Input_Mark"'), ''],
      [false, true, EXAMPLE, up], [false, true, cases[0][1], up], [false, true, high, ''], [false, true, dual(high), ''], [false, true, marks(64, 128, 256), ''], [false, true, dual(marks(64, 128, 256)), up],
      [true, true, EXAMPLE, none], [true, true, high, none], [true, true, cases[0][1], none], [false, false, high, ''],
      // Each tun counts, and the names of its options in any case.
      [true, false, two, `${low}\ntun 没写 include_interface，会连路由器自己和访客网络一起接管。\ntun 没开 auto_redirect，直连流量也会全部经过核心。`], [false, false, EXAMPLE.replace('"auto_redirect"', '"AUTO_REDIRECT"'), ''],
      // Whoever leaves something out has thought of what is covered.
      [false, false, EXAMPLE.replace('"include_interface": ["br0"]', '"exclude_interface": ["lo", "br1"]'), '']]) {
      router.reset({ 'home.json': config }); router.run(); Object.assign(router, { dpi, qos }); router.requests.length = 0; await b.go(router.url);
      await until(`${runs}`); while (!actions().includes('read')) await sleep(20); await sleep(100);
      same(`${dpi ? 'AiProtection' : 'no engine'}, ${qos ? 'QoS' : 'no QoS'}, ${/"tun",[^}]*/.exec(config)[0].replace(/\s+/g, ' ')}`, await text(inRow('home.json', '.ab-hints')), words);
    }
    router.reset({ 'home.json': EXAMPLE }); router.run(); router.dpi = true; router.requests.length = 0; await b.go(router.url);
    await until(`${runs}`); while (!actions().includes('read')) await sleep(20); await sleep(100);
    same('the example has none', await text(inRow('home.json', '.ab-hints')), '');
    await open({ 'home.json': cases[0][1] }); while (!actions().includes('read')) await sleep(20); await sleep(100);
    same('without AiProtection the marks do not matter', await text(inRow('home.json', '.ab-hints')), '');
  },
  async 'a core update names the installed core used for the comparison'() {
    await open(three); router.core.id = 'A'; router.offers = { beta: 'B' };
    router.finish = task => { router.core.id = 'C'; return task; };
    await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换'));
    same('the comparison came before the change', [router.task.relation, router.task.installed], ['newer', 'A']);
    ok('the page already shows C', (await text(`document.querySelector('#ab-core-now')`)).startsWith('C '));
    await click(button('#ab-offer', '下载并更换')); await asked('core_update');
    same('the update still says A', router.requests.find(x => x.params[0] === 'core_update').params.slice(1), ['beta', 'lite', 'B', 'A']);
    ok('the new comparison warns about the older core', await until(button('#ab-offer', '仍然更换')), await text(`document.querySelector('#ab-offer')`));
    same('checked again without replacing C', [actions().filter(x => x.startsWith('core_')), router.core.id], [['core_check', 'core_update', 'core_check'], 'C']);
  },
  async 'a core update loses its result as soon as another update takes its place'() {
    await open(three); router.offers = { beta: '1.15.1-r1' };
    await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换'));
    router.finish = () => ({ id: 'other', kind: 'core_update', state: 'running', message: '', name: '', stage: 'download', core: '1.16.0-r1', size: 9363456, done: 1234567 });
    await js(`{ const o = document.querySelector('#ab-offer'); window.other = false;
      new MutationObserver(() => { if (o.textContent.includes('1.16.0-r1') || o.querySelector('progress')?.value === 1234567) window.other = true; }).observe(o, { childList: true }); }`);
    await click(button('#ab-offer', '下载并更换'));
    ok('the result is lost, and nothing is said about the core', await until(`document.querySelector('#ab-offer').textContent === '没等到结果，请刷新页面看看。'`), await text(`document.querySelector('#ab-offer')`));
    same('the other download is still running', [router.task.id, router.task.state], ['other', 'running']);
    same('none of its progress or core was shown', await js(`window.other`), false);
    same('this replacement has ended', await js(`document.querySelector('#ab-edition').disabled`), false);
  },
  async 'replacing the core'() {
    await open(three); const offer = () => text(`document.querySelector('#ab-offer')`), shows = words => until(`document.querySelector('#ab-offer').innerText.replace(/\\s+/g, '').includes(${JSON.stringify(words.replace(/\s+/g, ''))})`);
    await choose('channel', 'release'); await click(`document.querySelector('#ab-core-check')`);
    ok('an empty channel', await shows('Release 通道里还没有 1.15 的版本。可以改选 beta 或 alpha。'), await offer());
    same('the channel is remembered', router.channel, 'release');
    router.offers = { beta: '1.15.0-beta.4-r1', alpha: '1.16.0-alpha.1-r1' };
    await choose('channel', 'beta'); await click(`document.querySelector('#ab-core-check')`);
    ok('the same', await shows('已经是最新版本。'), await offer());
    await choose('edition', 'full'); await click(`document.querySelector('#ab-core-check')`);
    ok('another edition', await shows('可以换成 1.15.0-beta.4-r1 full 需要下载 13.9 MiB，换好后会重启核心。'), await offer());
    await click(button('#ab-offer', '下载并更换'));
    ok('progress', await until(`document.querySelector('#ab-offer progress')?.value > 0`), await offer());
    same('the choices wait meanwhile', await js(`[document.querySelector('#ab-channel').disabled, document.querySelector('#ab-edition').disabled]`), [true, true]);
    ok('done', await shows('已换成 1.15.0-beta.4-r1 full。') && await until(`${runs} && document.querySelector('#ab-core-now').textContent.startsWith('1.15.0-beta.4-r1 full')`), await offer());
    same('and they can be changed again', await js(`[document.querySelector('#ab-channel').disabled, document.querySelector('#ab-edition').disabled]`), [false, false]);
    same('the router was told which core the user saw', router.shown, '1.15.0-beta.4-r1');
    // Another one has taken its place since the page looked.
    router.offers = { beta: '1.15.1-r1' }; await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换')); router.offers = { beta: '1.15.2-r1' };
    await click(button('#ab-offer', '下载并更换')); ok('what came instead is named', await shows('已换成 1.15.2-r1 full。'), await offer());
    // Another page replaces the core: this one shows nothing of it, though it has looked for one before.
    const before = router.task;
    router.task = { id: 'other', kind: 'core_update', state: 'running', message: '', name: '', stage: 'download', size: 9363456, done: 1000000 };
    await sleep(3500);
    same('no progress of another page', (await offer()).includes('正在下载'), false);
    router.task = { ...router.task, state: 'ok' }; await sleep(3500); router.task = before;
    // Another choice while the page looks
    router.requests.length = 0; await click(`document.querySelector('#ab-core-check')`); await asked('core_check'); await choose('edition', 'lite'); await over();
    same('an answer to the choice from before is no offer', [await offer(), await js(`document.querySelector('#ab-core-check').disabled`)], ['', false]);
    // Older
    router.core = { id: '1.16.0-alpha.1-r1', edition: 'lite', arch: 'arm64', size: 9363456 }; router.offers = { release: '1.15.0-r1' }; router.channel = 'release'; await b.go(router.url); await until(runs);
    router.requests.length = 0; await click(`document.querySelector('#ab-core-check')`);
    ok('an older one', await shows('可以换成 1.15.0-r1 lite，比现在用的 1.16.0-alpha.1-r1 旧。旧核心可能不认配置里的新写法，更换前会先检查。'), await offer());
    same('nothing happens by itself', actions().includes('core_update'), false);
    // Rejected
    router.update = { error: 'rejected', message: 'decode config at home.json: outbounds[0].old: unknown field' };
    await click(button('#ab-offer', '仍然更换'));
    ok('rejected', await shows('新核心不接受现在的配置 decode config at home.json: outbounds[0].old: unknown field 更换后代理会停下，改好配置才能恢复。'), await offer());
    same('still the old one', router.core.id, '1.16.0-alpha.1-r1');
    await click(button('#ab-offer', '仍然更换'));
    ok('replaced all the same', await shows('已换成 1.15.0-r1 lite。'), await offer());
    same('by force', router.requests.at(-1) && router.requests.filter(x => x.params[0] === 'core_update').map(x => x.params.slice(1)),
      [['release', 'lite', '1.15.0-r1', '1.16.0-alpha.1-r1'], ['release', 'lite', '1.15.0-r1', '1.16.0-alpha.1-r1', 'force']]);
    // The list offers another core by now, which is older than the one in use.
    router.offers = { release: '1.14.9-r1' }; router.update = { error: 'changed' }; router.requests.length = 0;
    await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '仍然更换')); router.offers = { release: '1.14.8-r1' };
    await click(button('#ab-offer', '仍然更换'));
    ok('is offered again', await shows('可以换成 1.14.8-r1 lite，比现在用的'), await offer());
    same('after another look', actions(), ['core_check', 'core_update', 'core_check']);
    router.update = null;
    // The list offers a newer core by now, which objects as well: the user is asked about that one.
    router.offers = { release: '1.15.1-r1' }; router.requests.length = 0;
    await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换'));
    router.offers = { release: '1.15.2-r1' }; router.update = { error: 'rejected', message: 'decode config at home.json: outbounds[0].new: unknown field' };
    await click(button('#ab-offer', '下载并更换'));
    ok('the one that objects is named', await shows('新核心 1.15.2-r1 lite 不接受现在的配置 decode config at home.json: outbounds[0].new: unknown field 更换后代理会停下，改好配置才能恢复。'), await offer());
    await click(button('#ab-offer', '仍然更换'));
    ok('and it is the one replaced', await shows('已换成 1.15.2-r1 lite。'), await offer());
    same('the confirmation names it', router.requests.filter(x => x.params[0] === 'core_update').map(x => x.params.slice(1)),
      [['release', 'lite', '1.15.1-r1', '1.15.0-r1'], ['release', 'lite', '1.15.2-r1', '1.15.0-r1', 'force']]);
    router.update = null; router.core = { ...router.core, id: '1.15.0-r1' }; router.run();
    // Another page has replaced the core since this one looked: what it offers would be older now.
    router.offers = { release: '1.15.1-r1' }; router.requests.length = 0;
    await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换'));
    router.core = { ...router.core, id: '1.16.0-r1' };
    await click(button('#ab-offer', '下载并更换'));
    ok('is offered anew', await shows('可以换成 1.15.1-r1 lite，比现在用的 1.16.0-r1 旧。'), await offer());
    same('after a look at the core in use', [actions(), router.core.id], [['core_check', 'core_update', 'core_check'], '1.16.0-r1']);
    router.core = { ...router.core, id: '1.15.0-r1' }; router.run(); await b.go(router.url); await until(runs);
    // A core that does not start
    router.configs.set(router.active, { ...router.configs.get(router.active), text: EXAMPLE + '// fail: start service: port taken\n' }); router.offers = { release: '1.15.1-r1' };
    await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换')); await click(button('#ab-offer', '下载并更换'));
    ok('is named as such', await shows('已换成 1.15.1-r1 lite，但核心没有启动，原因见页面顶部。'), await offer());
    router.configs.set(router.active, { ...router.configs.get(router.active), text: EXAMPLE }); router.core = { ...router.core, id: '1.15.0-r1' }; router.run();
    for (const [update, words] of [[{ error: 'no_space', message: '3072' }, '没有更换核心。存储空间不够，还差 3.0 MiB。'], [{ error: 'no_space', message: '0' }, '没有更换核心。写不进去，存储空间可能满了。'],
      [{ message: '操作意外中断' }, '没等到结果，请刷新页面看看。'], [{ error: 'no_memory', message: '20480' }, '内存不够，还差 20.0 MiB。'],
      [{ error: 'bad_signature', message: '' }, '下载的内容没有通过签名校验，没有采用。'], [{ error: 'cannot_run', message: '' }, '在这台路由器上跑不起来，没有更换。'],
      [{ error: 'start_failed', message: 'start service: x' }, '新核心启动失败，已换回原来的核心 start service: x'],
      [{ error: 'lost', message: '' }, '原来的核心没能放回去，存储空间可能满了。腾出空间后再检查一次更新，它会先回到原处。']]) {
      router.offers = { release: '1.15.1-r1' }; router.update = update;
      await click(`document.querySelector('#ab-core-check')`); await until(button('#ab-offer', '下载并更换')); await click(button('#ab-offer', '下载并更换'));
      ok(words, await shows(words), await offer());
    }
    // The last of two quick choices is the one that the router keeps.
    router.waits = [300]; await choose('channel', 'beta'); await choose('channel', 'release'); await sleep(600);
    same('the last choice stays', router.channel, 'release');
    router.update = { error: 'offline' }; await click(`document.querySelector('#ab-core-check')`);
    ok('offline', await shows('没能检查更新。下载失败，GitHub 和镜像都连不上，过几分钟再试。'), await offer());
    router.refuse = { message: '操作意外中断' }; await click(`document.querySelector('#ab-core-check')`);
    ok('cut off', await shows('没能检查更新。操作意外中断。'), await offer());
  },
  async 'the rhythm of requests'() {
    // The times between polls, shortest first. A slow machine makes them longer, never shorter.
    const polls = () => router.requests.filter(x => x.params[0] === 'poll');
    const gaps = async () => {
      const first = polls().length; while (polls().length < first + 7) await sleep(10);
      const times = polls().slice(first).map(x => x.time); return times.slice(1).map((time, k) => time - times[k]).sort((a, b) => a - b);
    };
    const steady = (found, wait) => found[0] >= wait - 5 && found[3] < wait * 2;
    await open(three); await until(runs);
    // In the page's own time: every 3 seconds, and every second while something is under way.
    const idle = await gaps(); ok('idle', steady(idle, 300), idle);
    router.pause = 4000; await click(`document.querySelector('#ab-restart')`); await until(`!(${runs})`);
    const working = await gaps(); ok('working', steady(working, 100), working); router.pause = 50; await until(runs);
    await js(`Object.defineProperty(document, 'hidden', { configurable: true, get: () => true }); document.dispatchEvent(new Event('visibilitychange'))`);
    await sleep(200); router.requests.length = 0; await sleep(1000);
    same('hidden', router.requests.length, 0);
    await js(`Object.defineProperty(document, 'hidden', { configurable: true, get: () => false }); document.dispatchEvent(new Event('visibilitychange'))`);
    ok('back', await (async () => { for (let k = 0; k < 100 && !router.requests.length; k++) await sleep(10); return router.requests[0]?.params[2] === '1'; })(), router.requests[0]);
  },
  async 'a router that cannot be reached'() {
    await open(three);
    await click(inRow('travel.json', '[data-a=edit]')); await until(`${inRow('travel.json', 'textarea')}.value.length > 100`);
    await js(`(() => { const t = ${inRow('travel.json', 'textarea')}; t.value = 'half done'; t.oninput(); })()`);
    for (let k = 0; k < 3; k++) {
      router.broken = 'offline'; ok('says so', await until(`document.querySelector('#ab-stx').textContent === '连不上路由器，正在重试…'`), await state());
      router.broken = ''; ok('recovers', await until(`document.querySelector('#ab-stx').textContent.startsWith('已运行')`), await state());
    }
    same('the edit is still there', await js(`${inRow('travel.json', 'textarea')}.value`), 'half done');
    router.broken = 'offline'; await click(inRow('travel.json', '[data-a=check]'));
    router.broken = 'login'; ok('login', await until(`document.querySelector('#ab-stx').textContent === '登录已过期，请刷新页面重新登录'`), await state());
    router.broken = '';
    ok('a config that changed on the router', await until(`document.querySelector('#ab-stx').textContent.startsWith('已运行')`));
    router.configs.set('ssh.json', { text: '{}', time: 1797740000 }); await b.go(router.url); ok('is listed', await until(`${row('ssh.json')}`), await names());
  },
  async 'the whole log'() {
    await open(three); for (let k = 0; k < 700; k++) router.say(`INFO line ${k}`);
    await until(`document.querySelectorAll('#ab-log div').length === 500`);
    await b.send('Browser.setDownloadBehavior', { behavior: 'deny' });
    await js(`{ const real = URL.createObjectURL; URL.createObjectURL = blob => { blob.text().then(text => { window.given = text; }); return real(blob); }; }`);
    await click(`document.querySelector('#ab-log-save')`);
    const saved = await until(`window.given`);
    same('a download has every line on the router', [saved.trim().split('\n').length, /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d INFO line 0$/.test(saved.split('\n')[0])], [700, true]);
  },
  async 'a firmware whose menu fails'() {
    router.reset(three); router.run(); router.broken = 'menu'; await b.go(router.url);
    ok('the page works without it', await until(runs), await state());
    router.broken = ''; same('the error is the menu', b.errors.splice(0).map(x => x.split('\n')[0]), ['Error: the menu is broken']);
  },
  async 'odd names and texts'() {
    const odd = '家里 <img src=x onerror=alert(1)> & "配置".json';
    await open({ 'home.json': EXAMPLE, [odd]: EXAMPLE });
    same('a name is only a name', (await names()).split(',')[1], odd);
    await click(inRow(odd, '.ab-slot button')); ok('switch', await until(`${runs} && ${row(odd)}.classList.contains('on')`), await using());
    Object.assign(router, { phase: 'gaveup', reason: 'config', text: '<b>x</b>' }); router.say('INFO <i>y</i>');
    ok('words are only words', await until(`document.querySelector('#ab-notice code')?.textContent === '<b>x</b>' && document.querySelector('#ab-log').textContent.includes('<i>y</i>')`));
    same('no element came of it', await js(`document.querySelectorAll('#ab img, #ab i:not(.ab-dot), #ab-notice code b').length`), 0);
  },
  async 'skins'() {
    for (const skin of ['ASUSWRT', 'ROG', 'TUF', 'TS']) {
      router.reset({ ...three, 'home.json': EXAMPLE.replace('"include_interface": ["br0"],', '') }); Object.assign(router, { phase: 'gaveup', reason: 'config', text: 'decode config at home.json: x', enabled: true, skin });
      for (const kind of 'iwec') router.say('WARN line', kind); router.say('FATAL line');
      // The hint comes a moment after the list and moves the rows below it.
      await b.go(router.url); await until(`${row('home.json')} && ${inRow('home.json', '.ab-hint')}`);
      await click(inRow('draft.json', '.ab-slot button')); await until(inRow('draft.json', '.ab-sub button')); await click(inRow('draft.json', '.ab-sub button')); await until(`${inRow('draft.json', '.ab-paint .bad')}`);
      same(`${skin}: text is readable`, await js(contrast), []);
      same(`${skin}: its own colors`, await js(`getComputedStyle(document.querySelector('#ab')).getPropertyValue('--accent')`), { ASUSWRT: '#83cfdf', ROG: '#ff7b8d', TUF: '#ffb650', TS: '#4fdfcb' }[skin]);
      if (shots) { await b.size(1180, 1500); await b.shot(join(shots, `${skin}.png`)); await b.size(1180, 900); }
    }
  },
};

for (const [name, run] of Object.entries(tests)) {
  if (!name.includes(only)) continue;
  current = name; const before = failed, began = Date.now();
  // A wait without an end has a name, too.
  const stuck = setTimeout(async () => { console.log(`FAIL ${name}: no end after a minute`); await b.close(); process.exit(1); }, 60000);
  try { await run(); } catch (error) { failed++; console.log(`FAIL ${name}: ${error.message}`); }
  clearTimeout(stuck);
  // Leaving a page with unsaved text asks, and nothing else does.
  if (b.errors.length) { failed++; console.log(`FAIL ${name}: script errors\n` + b.errors.splice(0).join('\n')); }
  console.log(`${failed === before ? 'ok  ' : 'FAIL'} ${name} (${((Date.now() - began) / 1000).toFixed(1)} s)`);
}
ok('no dialogs of the page', b.dialogs.every(x => x === ''), b.dialogs);
console.log(failed ? `${failed} failed` : `all ${checks} checks passed`);
router.close(); b.close();
process.exitCode = failed ? 1 : 0;
