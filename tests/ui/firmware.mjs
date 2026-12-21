// The page on a real firmware: its files, its web server, its software center. tools/smoke_httpdb.py --page starts it.
//
//   node tests/ui/firmware.mjs URL MODEL [FOLDER for pictures]
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { browser } from './cdp.mjs';
import { contrast } from './contrast.mjs';

const [url, model, shots] = process.argv.slice(2), page = url + 'Module_airbox.asp', folder = mkdtempSync(join(tmpdir(), 'airbox-fw-'));
if (shots) mkdirSync(shots, { recursive: true });
const b = await browser(), { js, click, type, key, until } = b;
await b.size(1180, 1000);

let failed = 0, checks = 0;
const ok = (what, good, found) => { checks++; if (!good) failed++; console.log(`${good ? 'ok   ' : 'FAIL '} ${what}${good || found === undefined ? '' : ': ' + JSON.stringify(found)}`); };
const same = (what, found, wanted) => ok(what, JSON.stringify(found) === JSON.stringify(wanted), found);
const row = name => `[...document.querySelectorAll('#ab-list>li')].find(l => l.querySelector('.ab-name b')?.textContent === ${JSON.stringify(name)})`;
const inRow = (name, selector) => `${row(name)}.querySelector(${JSON.stringify(selector)})`;
const state = () => js(`document.querySelector('#ab-st').textContent + '|' + document.querySelector('#ab-stx').textContent`);
const runs = `document.querySelector('#ab-st').textContent === '运行中'`;
// The router is an emulated one, and slow.
const wait = (expression, ms = 90000) => until(expression, ms);
const ways = async () => (await fetch(url + 'lab/ways')).json();
const config = await (await fetch(url + 'lab/config')).text();

try {
  const file = join(folder, '家里 的.json'); writeFileSync(file, config);
  await b.go(page);
  ok('the page finds the router', await wait(`document.querySelector('#ab-st').textContent === '已停止' || document.querySelector('#ab-empty').offsetParent`), await state());
  ok('the menu of the firmware', await wait(`document.querySelector('#mainMenu').innerText.includes('软件中心')`), await js(`document.querySelector('#mainMenu').innerText`));
  // The firmware draws tabs only when there are several.
  same('the page belongs to the software center', await js(`[...document.querySelectorAll('#mainMenu .menuClicked')].map(e => e.innerText.trim())`), ['软件中心']);
  await b.files('#ab-file', [file]);
  ok('a config is uploaded', await wait(`${row('家里 的.json')}`), await state());
  await click(`document.querySelector('#ab-power')`);
  ok('it runs', await wait(runs), await state());
  same('listed sites take the proxy, others do not', await ways(), ['proxy', 'direct']);
  await click(inRow('家里 的.json', '[data-a=edit]')); await wait(`${inRow('家里 的.json', 'textarea')}.value.length > 100`);
  same('the editor has the file', await js(`${inRow('家里 的.json', 'textarea')}.value`), config);
  await js(`(() => { const t = ${inRow('家里 的.json', 'textarea')}; t.focus(); t.setSelectionRange(1, 1); })()`); await type(' // 改过 "x" \\ <b>&amp;');
  await key('s', 83, 2);
  ok('an edit is saved', await wait(`${inRow('家里 的.json', '.ab-msg')}.textContent.includes('已保存')`), await js(`${row('家里 的.json')}.innerText`));
  ok('and runs', await wait(runs), await state());
  await js(`(() => { const t = ${inRow('家里 的.json', 'textarea')}; t.value = t.value.replace('"auto_route": true,', '"auto_route": true'); t.oninput(); })()`);
  await key('s', 83, 2);
  ok('a mistake is not saved, and has a place', await wait(`/第 \\d+ 行/.test(${row('家里 的.json')}.innerText)`), await js(`${row('家里 的.json')}.innerText`));
  ok('the log has the words of the core', await wait(`document.querySelector('#ab-log').innerText.includes('sing-box started')`));

  const accents = { ASUSWRT: '#83cfdf', ROG: '#ff7b8d', TUF: '#ffb650', TS: '#4fdfcb' };
  for (const skin of Object.keys(accents)) {
    await fetch(url + 'lab/skin?' + skin); await b.go(page); await wait(`${runs} && document.querySelector('#mainMenu').innerText.includes('软件中心')`);
    await click(inRow('家里 的.json', '[data-a=edit]')); await wait(`${inRow('家里 的.json', 'textarea')}.value.length > 100`);
    same(`${skin}: its colors`, await js(`getComputedStyle(document.querySelector('#ab')).getPropertyValue('--accent')`), accents[skin]);
    same(`${skin}: text is readable`, await js(contrast), []);
    same(`${skin}: nothing is wider than its place`, await js(`[...document.querySelectorAll('#ab, #ab > *, #ab-list > li')].filter(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1).map(e => e.id || e.className)`), []);
    same(`${skin}: the menu and the page are side by side`, await js(`document.querySelector('#mainMenu').getBoundingClientRect().right <= document.querySelector('#ab').getBoundingClientRect().left + 1`), true);
    if (shots) { await b.size(1180, 1700); await b.shot(join(shots, `${model}-${skin}.png`)); await b.size(1180, 1000); }
  }
  await click(`document.querySelector('#ab-power')`);
  ok('it stops', await wait(`document.querySelector('#ab-st').textContent === '已停止'`), await state());
  same('everything goes direct again', await ways(), ['direct', 'direct']);
  same('the way back has the picture of the firmware', await js(`(async () => { const image = new Image(); image.src = /url\\("(.*?)"\\)/.exec(getComputedStyle(document.querySelector('#ab-back')).backgroundImage)[1]; await image.decode(); return [image.naturalWidth, image.naturalHeight]; })()`), [40, 40]);
  await b.next(() => click(`document.querySelector('#ab-back')`));
  // The software center's own page needs more of the firmware than there is here, so its list stays empty.
  same('it leads to the software center', await js(`[location.pathname, document.title.includes('软件中心')]`), ['/Module_Softcenter.asp', true]);
} catch (error) { ok('no accident', false, error.message); }
const own = b.errors.filter(text => /airbox/.test(text));
same('no script errors of the page', own, []);
if (b.errors.length > own.length) console.log(`      errors of the firmware's scripts: ${[...new Set(b.errors.filter(x => !own.includes(x)).map(x => x.split('\n').slice(0, 3).join(' ')))].join('; ')}`);
// Leaving a page with unsaved text asks, and nothing else does.
same('no dialogs of the page', b.dialogs.filter(x => x !== ''), []);
console.log(failed ? `${failed} failed` : `all ${checks} checks passed`);
b.close(); rmSync(folder, { recursive: true, force: true });
process.exitCode = failed ? 1 : 0;
