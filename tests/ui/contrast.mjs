// An expression that finds the texts of the page with a contrast below 4.5 to their background.
export const contrast = `(() => {
  const parse = c => { let m = /^rgba?\\(([^)]+)\\)/.exec(c); if (m) { const p = m[1].split(/[ ,/]+/).map(Number); return [p[0] / 255, p[1] / 255, p[2] / 255, p[3] ?? 1]; }
    m = /^color\\(srgb ([^)]+)\\)/.exec(c); const p = m[1].split(/[ /]+/).map(Number); return [p[0], p[1], p[2], p[3] ?? 1]; };
  const over = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const lum = c => { const [r, g, b] = c.map(x => x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4); return .2126 * r + .7152 * g + .0722 * b; };
  const back = e => { const c = parse(getComputedStyle(e).backgroundColor); return c[3] === 1 ? c : over(c, e.parentElement ? back(e.parentElement) : [1, 1, 1, 1]); };
  const low = [], walker = document.createTreeWalker(document.querySelector('#ab'), NodeFilter.SHOW_TEXT);
  for (let n; (n = walker.nextNode());) { const e = n.parentElement; if (!n.data.trim() || !e.offsetParent || e.closest('textarea, [disabled], option')) continue;
    const b = back(e), f = over(parse(getComputedStyle(e).color), b), [x, y] = [lum(f), lum(b)].sort((p, q) => q - p), r = (x + .05) / (y + .05); if (r < 4.5) low.push(e.className + ' ' + n.data.trim().slice(0, 20) + ' ' + r.toFixed(2)); }
  return low; })()`;
