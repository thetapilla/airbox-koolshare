// Drives a headless Chrome with a profile of its own.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const CHROME = process.env.CHROME || ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium'].find(existsSync);

export async function browser() {
  const profile = mkdtempSync(join(tmpdir(), 'airbox-ui-'));
  const chrome = spawn(CHROME, ['--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', ...(process.platform === 'linux' ? ['--no-sandbox'] : []),
    '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const address = await new Promise((found, failed) => {
    let text = '';
    chrome.stderr.on('data', data => { text += data; const m = /ws:\/\/\S+/.exec(text); if (m) found(m[0]); });
    chrome.on('exit', () => failed(new Error('Chrome did not start:\n' + text)));
  });
  const target = (await (await fetch(`http://127.0.0.1:${new URL(address).port}/json`)).json()).find(x => x.type === 'page');
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(done => { socket.onopen = done; });
  let last = 0, loaded = () => {}; const waiting = new Map(), errors = [], dialogs = [];
  socket.onmessage = message => {
    const data = JSON.parse(message.data);
    if (data.id) { waiting.get(data.id)(data); waiting.delete(data.id); }
    else if (data.method === 'Runtime.exceptionThrown') errors.push(data.params.exceptionDetails.exception?.description || data.params.exceptionDetails.text);
    else if (data.method === 'Page.loadEventFired') loaded();
    else if (data.method === 'Page.javascriptDialogOpening') { dialogs.push(data.params.message); send('Page.handleJavaScriptDialog', { accept: true }); }
  };
  const send = (method, params = {}) => new Promise(done => { const id = ++last; waiting.set(id, done); socket.send(JSON.stringify({ id, method, params })); });
  const sleep = ms => new Promise(done => setTimeout(done, ms));
  const js = async expression => {
    const { result } = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (result.exceptionDetails) throw new Error(`${expression}\n${result.exceptionDetails.exception?.description}`);
    return result.result.value;
  };
  const until = async (expression, ms = 15000) => {
    const end = Date.now() + ms;
    for (;;) { const value = await js(expression); if (value) return value; if (Date.now() > end) return value; await sleep(20); }
  };
  // ACT has the browser leave the page. Returns when the next one is there.
  const next = async act => { const done = new Promise(resolve => { loaded = resolve; }); await act(); await done; };
  await send('Runtime.enable'); await send('Page.enable');
  return {
    send, js, until, sleep, next, errors, dialogs,
    size: (width, height) => send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false }),
    // A page with unsaved text asks before it goes away, and the answer is yes.
    go: url => next(() => { send('Page.navigate', { url }); }),
    shot: async file => writeFileSync(file, Buffer.from((await send('Page.captureScreenshot', { format: 'png' })).result.data, 'base64')),
    click: async element => {
      const [x, y] = await js(`(() => { const e = ${element}; e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
      for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 });
      await sleep(30);
    },
    type: text => send('Input.insertText', { text }),
    key: async (key, code, modifiers = 0) => {
      for (const type of ['keyDown', 'keyUp']) await send('Input.dispatchKeyEvent', { type, key, code: key.length === 1 ? 'Key' + key.toUpperCase() : key, windowsVirtualKeyCode: code, modifiers });
      await sleep(30);
    },
    files: async (selector, files) => {
      const { result: { root } } = await send('DOM.getDocument'), { result: { nodeId } } = await send('DOM.querySelector', { nodeId: root.nodeId, selector });
      await send('DOM.setFileInputFiles', { nodeId, files });
    },
    // Chrome's updater may live longer and keep this pipe, which would keep the test waiting.
    close: () => new Promise(done => {
      const clear = () => { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 }); done(); };
      socket.close(); chrome.stderr.destroy();
      if (chrome.exitCode === null && chrome.signalCode === null) { chrome.on('exit', clear); chrome.kill(); } else clear();
    }),
  };
}
