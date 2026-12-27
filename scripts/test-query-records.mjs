// Disposable loopback fixture + isolated headless browser; synthetic UI evidence.
import fs from 'node:fs/promises';
import path from 'node:path';
import { spawn } from 'node:child_process';
import assert from 'node:assert/strict';
import { chromeArgs, chromeBin, loadPage, python } from './lib/cdp.mjs';

const root = process.cwd(), out = path.join(root, '.build', 'query-records-browser-' + Date.now());
const profile = path.join(out, 'chrome');
await fs.mkdir(out, { recursive: true });
const fixture = spawn(python, ['-B', 'scripts/query-records-fixture.py', '--root', path.join(out, 'fixture')], { cwd: root, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
let fixtureOutput = '', fixtureError = '';
fixture.stdout.on('data', data => fixtureOutput += data);
fixture.stderr.on('data', data => fixtureError = (fixtureError + data).slice(-20000));
fixture.on('error', error => fixtureError += error.message);
const chrome = spawn(chromeBin, chromeArgs(profile), { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true });
let chromeError = '';
chrome.stderr.on('data', data => chromeError = (chromeError + data).slice(-6000));
chrome.on('error', error => chromeError += error.message);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let ws, send, evaluate;
try {
  let port, base;
  for (let i = 0; i < 100; i++) {
    try { port = (await fs.readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]; } catch {}
    const value = fixtureOutput.match(/\{"port": (\d+)\}/); if (value) base = 'http://127.0.0.1:' + value[1];
    if (port && base) break;
    await sleep(100);
  }
  assert(port, 'isolated headless Chrome unavailable: ' + chromeError); assert(base, 'fixture unavailable: ' + fixtureError);
  const target = await (await fetch('http://127.0.0.1:' + port + '/json/new?about:blank', { method: 'PUT' })).json();
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.addEventListener('open', resolve, { once: true }); ws.addEventListener('error', reject, { once: true }); });
  let id = 0; const pending = new Map(), errors = [];
  ws.addEventListener('message', event => { const m = JSON.parse(event.data); if (m.id) { const p = pending.get(m.id); pending.delete(m.id); if (p) m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result); } else if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails); });
  send = (method, params = {}) => new Promise((resolve, reject) => { const next = ++id; const timer = setTimeout(() => { pending.delete(next); reject(new Error('Browser command timed out: ' + method)); }, 10000); pending.set(next, { resolve: value => { clearTimeout(timer); resolve(value); }, reject: error => { clearTimeout(timer); reject(error); } }); ws.send(JSON.stringify({ id: next, method, params })); });
  evaluate = async expression => { const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text); return r.result.value; };
  const wait = async expression => {
    for (let i = 0; i < 100; i++) {
      // Edge can background the fixture tab, which pauses task status polling.
      if (await evaluate('document.hidden')) await send('Page.bringToFront');
      if (await evaluate(expression)) return;
      await sleep(100);
    }
    throw Error('Timed out: ' + expression);
  };
  const click = (label, within = '') => evaluate(`(()=>{const b=[...document.querySelectorAll(${JSON.stringify((within ? within + ' ' : '') + 'button')})].find(b=>b.getClientRects().length&&b.textContent.trim()===${JSON.stringify(label)});if(!b)throw Error('Button missing: '+${JSON.stringify(label)});b.click();})()`);
  const input = (selector, value) => evaluate(`(() => {
    const input = document.querySelector(${JSON.stringify(selector)});
    const prototype = { SELECT: HTMLSelectElement, TEXTAREA: HTMLTextAreaElement, INPUT: HTMLInputElement }[input.tagName].prototype;
    Object.getOwnPropertyDescriptor(prototype, 'value').set.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event(input.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
  })()`);
  const control = async body => { const r = await fetch(base + '/fixture/query-control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }); assert(r.ok); };
  const shot = async name => { await sleep(200); const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }); await fs.writeFile(path.join(out, name + '.png'), Buffer.from(r.data, 'base64')); };
  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 1050, deviceScaleFactor: 1, mobile: false });
  await loadPage(ws, send, base); await wait("!!document.querySelector('input[name=password]')");
  assert(await evaluate("document.querySelector('.suite-login-footer').textContent.includes('重置。默认实例用')"));
  assert(await evaluate("(()=>{const input=document.querySelector('input[name=password]');input.focus();const s=getComputedStyle(input);return s.outlineWidth==='2px' && s.outlineOffset==='-2px' && s.boxShadow==='none'})()"));
  await input('input[name=password]', 'synthetic-browser-password'); await evaluate("document.querySelector('.suite-login-submit').click()");
  await wait("document.querySelectorAll('.suite-nav a')[2]?.textContent==='广告过滤'");
  await wait("document.body.textContent.includes('查询记录已关闭')");
  await evaluate("document.querySelector('.query-analytics-actions').scrollIntoView({block:'center'})");
  await shot('analytics-disabled');
  await evaluate("location.hash='#/diagnostics'");
  await wait("document.body.textContent.includes('未开启查询记录')");
  assert(await evaluate("document.body.textContent.includes('暂无符合条件的记录')"));
  await shot('default-off');
  await click('管理采集');
  await click('开启记录'); await wait("document.querySelector('.query-recording-status')?.textContent.includes('关闭记录')");
  await click('刷新记录'); await wait("document.querySelectorAll('.query-record-table tbody tr').length===50");
  assert(await evaluate("document.querySelector('.query-record-table tbody tr').textContent.includes('129.synthetic-query')"));
  assert.equal(await evaluate("document.querySelector('.query-record-unobserved')?.textContent"), '未采集到应答');
  assert.equal(await evaluate("document.querySelector('.query-record-table tbody tr .query-record-route')?.textContent"), '内存缓存命中');
  assert(await evaluate("document.querySelector('.query-record-table tr:has([data-query-focus=\"record:synthetic-browser:115\"])').textContent.includes('策略空应答')"));
  assert.equal(await evaluate("document.querySelector('.query-record-table tr:has([data-query-focus=\"record:synthetic-browser:115\"]) .query-elapsed').textContent"), '0.08 ms');
  await control({ packet_loss: true });
  await click('刷新记录');
  await wait("document.querySelector('.query-capture-change')?.textContent.includes('报文采集丢弃 +7')");
  const increments = await evaluate("document.querySelector('.query-capture-change').textContent");
  assert.match(increments, /关联重置丢弃 \+3/);
  assert.match(increments, /TCP 缺口 \+2/);
  assert.doesNotMatch(increments, /12 项|内核丢包/);
  await control({ switch_to_core: true });
  await click('刷新记录');
  await wait("document.querySelector('.query-capture-source')?.textContent.includes('MosDNS 核心事件')");
  assert.match(await evaluate("document.querySelector('.query-capture-source').textContent"), /核心事件丢弃累计 4/);
  assert.doesNotMatch(await evaluate("document.querySelector('.query-capture-change').textContent"), /\+\d/);
  await evaluate("document.querySelector('.query-capture-details summary').click()");
  await wait(`[...document.querySelectorAll('.query-capture-group[data-historical=true]')].some(g=>g.innerText.includes('报文采集丢弃') && g.innerText.includes('累计 7') && !g.innerText.includes('新增'))`);
  await evaluate("document.querySelector('.query-capture-summary').scrollIntoView({block:'start'}); window.scrollBy(0, -80)");
  await shot('capture-source-history');
  await evaluate("document.querySelector('.query-capture-details summary').click(); window.scrollTo(0,0)");
  await shot('recent-desktop');
  await evaluate("document.documentElement.dataset.theme='dark'"); await shot('recent-desktop-dark');
  await evaluate("document.documentElement.dataset.theme='light'");
  await click('查看较早记录'); await wait("document.querySelector('.query-record-table tbody tr')?.textContent.includes('79.synthetic-query')");
  await click('返回最近'); await wait("document.querySelector('.query-record-table tbody tr')?.textContent.includes('129.synthetic-query')");
  for (const hours of ['1', '24', 'recent']) {
    await input('[aria-label="查询时间范围"]', hours);
    await wait("document.querySelector('[aria-label=查询时间范围]')?.value==='" + hours + "' && document.querySelectorAll('.query-record-table tbody tr').length===50");
  }
  await evaluate("document.querySelector('.query-secondary summary').click()");
  await input('[aria-label="筛选来源 IP"]', '192.0.2.20'); await input('[aria-label="筛选查询类型"]', '1'); await click('筛选', '.query-record-filters');
  await wait("document.querySelector('.query-record-table tbody tr')?.textContent.includes('128.synthetic-query')");
  assert(await evaluate("[...document.querySelectorAll('.query-record-table tbody tr')].every(r=>r.textContent.includes('192.0.2.20') && r.textContent.includes('UDP'))"));
  const filteredHash = await evaluate('location.hash');
  await evaluate("location.hash='#/'"); await wait("!!document.querySelector('.suite-home')");
  await wait("[...document.querySelectorAll('.query-analytics-bucket')].some(node=>Number(node.firstElementChild.dataset.count)>0)");
  assert.equal(await evaluate("document.querySelector('[data-query-focus=blocked]').textContent"), '32');
  assert(await evaluate("document.querySelector('.query-analytics').textContent.includes('97.0%')"),
    'only the 32 blocks and one explicit pass enter the denominator');
  await wait("!!document.querySelector('.query-analytics-bucket[aria-label*=拦截]')");
  await send('Page.bringToFront');
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 0, y: 0 });
  await evaluate("document.querySelector('.query-analytics-bucket[aria-label*=拦截]').focus({preventScroll:true})");
  await wait("document.querySelector('.analytics-tooltip')?.textContent.includes('拦截')");
  assert(await evaluate("document.activeElement.getAttribute('aria-label').includes('拦截')"));
  await evaluate("document.activeElement.blur()");
  await control({unavailable:true});
  await evaluate("document.querySelector('[aria-label=刷新解析概览]').click()");
  await wait("document.querySelector('.query-analytics')?.textContent.includes('旧快照')");
  assert.equal(await evaluate("document.querySelector('[data-query-focus=blocked]').textContent"), '32');
  await control({unavailable:false});
  await input('[aria-label="统计时间范围"]', '24');
  await wait("document.querySelectorAll('.query-analytics-bucket').length===24");
  await send('Emulation.setDeviceMetricsOverride', {width: 768, height: 1024, deviceScaleFactor: 1, mobile: false});
  assert(await evaluate("[...document.querySelectorAll('.query-analytics-bucket')].every(bucket => bucket.getBoundingClientRect().width >= 44)"));
  await send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: false});
  const nearLatest = "(()=>{const el=document.querySelector('.analytics-scroll');return el.scrollWidth-el.clientWidth-el.scrollLeft<=1})()";
  await wait(nearLatest);
  await evaluate("document.querySelector('.analytics-scroll').scrollLeft=0");
  await wait("!"+nearLatest);
  await evaluate(`window.__summaryRequests = 0; window.__summaryFetch = window.fetch;
    window.fetch = async (...args) => {
      const response = await window.__summaryFetch(...args);
      if (String(args[0]).includes('/query-records/summary')) window.__summaryRequests++;
      return response;
    }`);
  try {
    await evaluate("document.querySelector('[aria-label=刷新解析概览]').click()");
    await wait("window.__summaryRequests>0 && !document.querySelector('[aria-label=刷新解析概览]').disabled");
    assert.equal(await evaluate("document.querySelector('.analytics-scroll').scrollLeft"), 0);
  } finally { await evaluate('window.fetch = window.__summaryFetch'); }
  await send('Emulation.setDeviceMetricsOverride', {width: 1360, height: 1050, deviceScaleFactor: 1, mobile: false});
  const overviewHref = await evaluate("document.querySelector('.query-analytics-chart-wrap .analytics-log-link').hash");
  const overviewRange = new URLSearchParams(overviewHref.split('?')[1]);
  assert.equal(Number(overviewRange.get('end')) - Number(overviewRange.get('start')), 86400);
  await evaluate("document.querySelector('.query-analytics-chart-wrap .analytics-log-link').click()");
  await wait("!!document.querySelector('.query-record-table tbody tr')");
  await evaluate('history.back()');
  await wait("document.activeElement?.classList.contains('analytics-log-link')");
  assert.equal(await evaluate("document.querySelector('[aria-label=统计时间范围]').value"), '24');
  assert.equal(await evaluate("document.querySelector('.query-analytics-chart-wrap .analytics-log-link').hash"), overviewHref);
  await shot('analytics-24h-restored');
  await input('[aria-label="统计时间范围"]', '1');
  await wait("document.querySelectorAll('.query-analytics-bucket').length===12");
  await evaluate("document.querySelector('.query-analytics-actions').scrollIntoView({block:'start'})");
  await shot('analytics-desktop');
  await wait("!!document.querySelector('.resolution-grid')");
  assert.deepEqual(await evaluate("[...document.querySelectorAll('.path-heading h4')].map(x=>x.textContent)"),
    ['国内解析', '境外与自定义转发', '本地直接处理', '异常与待关注']);
  assert(await evaluate("document.querySelectorAll('.cache-steps article').length===3 && document.querySelectorAll('.cache-meter').length===4"));
  assert(await evaluate("document.querySelector('.resolution-segment-bar').offsetHeight===18 && [...document.querySelectorAll('.resolution-segment-bar a')].every(n=>n.offsetWidth>=6)"));
  for (const theme of ['light', 'dark']) {
    await evaluate("document.documentElement.dataset.theme='" + theme + "'");
    await wait("document.querySelector('.path-latency span') && [...document.querySelectorAll('.path-latency span')].every(el=>getComputedStyle(el).borderTopWidth==='1px')");
    await evaluate("document.querySelector('.resolution-grid').scrollIntoView({block:'center'})");
    await shot('latency-' + theme);
  }
  await evaluate("document.documentElement.dataset.theme='light'");
  for (const source of ['bar-cn', 'legend-cn']) {
    await evaluate("document.querySelector('[data-query-focus=" + source + "]').focus()");
    await wait("document.querySelector('.path-group[data-group=cn]').dataset.highlight==='true'");
  }
  assert(await evaluate("document.querySelector('.path-group[data-group=attention]').textContent.includes('转发失败') && document.querySelector('.path-latency small')?.textContent.includes('上游仅')"));
  const pointer = await evaluate("(()=>{const node=document.querySelector('[data-query-focus=legend-overseas]');node.scrollIntoView({block:'center'});const r=node.getBoundingClientRect();return {x:r.x+8,y:r.y+8}})()");
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...pointer });
  await wait("document.querySelector('.path-group[data-group=overseas]').dataset.highlight==='true'");
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 0, y: 0 });
  const drill = '[data-query-focus=path-custom_forward-auto_forward]';
  const windowKeys = hash => ['start', 'end', 'snapshot'].map(k => new URLSearchParams(hash.split('?')[1]).get(k));
  const pin = windowKeys(await evaluate("document.querySelector('[data-query-focus=total]').hash"));
  assert(pin.every(Boolean));
  for (const [group, expected] of [['cn', 3], ['overseas', 3], ['direct', 35], ['attention', 50]]) {
    await evaluate("document.querySelector('[data-query-focus=group-" + group + "]').click()");
    await wait("location.hash.includes('route=" + group + "') && document.querySelectorAll('.query-record-table tbody tr').length===" + expected);
    assert.deepEqual(windowKeys(await evaluate('location.hash')), pin);
    await evaluate('history.back()');
    await wait("document.activeElement?.dataset.queryFocus==='group-" + group + "'");
  }
  assert(await evaluate("document.querySelector('.resolution-grid')?.textContent.includes('本地规则直出') && !!document.querySelector('[data-query-focus=path-unbound_raw-non_a_aaaa]')"));
  assert(await evaluate("!!document.querySelector('.query-analytics-bucket[aria-label*=慢查询][aria-label*=转发失败]')"));
  await evaluate("document.querySelector('[data-query-focus=slow]').click()");
  await wait("location.hash.includes('minMs=1000') && document.querySelector('.query-elapsed[data-level=error]')?.textContent.includes('上游 4.2 ms')");
  assert.deepEqual(windowKeys(await evaluate('location.hash')), pin);
  assert.equal(await evaluate("document.querySelectorAll('.query-record-table tbody tr').length"), 1);
  assert.equal(await evaluate("document.querySelector('.query-shortcuts [aria-pressed=true]').textContent"), '慢查询 ≥1s');
  await evaluate('history.back()');
  await wait("document.activeElement?.dataset.queryFocus==='slow'");

  for (const hash of await evaluate("[...document.querySelectorAll('.analytics-paths a')].map(a=>a.hash)")) {
    assert.deepEqual(windowKeys(hash), pin);
    assert.match(hash, /route=|decision=block/);
  }
  await evaluate("document.querySelectorAll('.analytics-rank-view button')[2].click()");
  await wait("document.querySelectorAll('.query-analytics-ranking')[1].querySelectorAll('a').length===2");
  const ranks = await evaluate("[...document.querySelectorAll('.query-analytics-ranking:nth-child(-n+2) a')].map(a=>a.hash)");
  assert(ranks.some(h => h.includes('exact=')) && ranks.some(h => h.includes('source=') || h.includes('device_id=')));
  for (const hash of ranks) {
    assert.deepEqual(windowKeys(hash), pin);
    assert.match(hash, /route=custom_forward/);
  }
  for (const width of [1280, 768, 375]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 1000, deviceScaleFactor: 1, mobile: false });
    await evaluate("document.querySelector('.analytics-paths').scrollIntoView({block:'center'})");
    for (const theme of ['light', 'dark']) {
      await evaluate("document.documentElement.dataset.theme='" + theme + "'");
      assert(await evaluate("[...document.querySelectorAll('.resolution-grid, .resolution-legend, .resolution-segment-bar, .cache-steps, .cache-steps article, .path-group, .path-row, .path-triggers, .path-latency, .path-heading')].every(n=>n.scrollWidth<=n.clientWidth+1 && n.getBoundingClientRect().right<=innerWidth+1)"));
      assert(await evaluate("document.documentElement.scrollWidth<=innerWidth"));
      assert.equal(await evaluate("getComputedStyle(document.querySelector('.resolution-grid')).gridTemplateColumns.split(' ').length"), width === 1280 ? 2 : 1);
      assert.equal(await evaluate("getComputedStyle(document.querySelector('.cache-steps')).gridTemplateColumns.split(' ').length"), width === 1280 ? 3 : 1);
      await evaluate("document.querySelector('.cache-summary').scrollIntoView({block:'center'})");
      await shot('cache-' + width + '-' + theme);
      await evaluate("document.querySelector('.analytics-paths').scrollIntoView({block:'center'})");
      await shot('routing-' + width + '-' + theme);
    }
  }
  await evaluate("document.documentElement.dataset.theme='light'; document.querySelector('" + drill + "').click()");
  await wait("document.querySelector('.query-record-card')?.textContent.includes('107.synthetic-query')");
  assert.deepEqual(windowKeys(await evaluate('location.hash')), pin);
  assert.equal(await evaluate("document.querySelectorAll('.query-record-card').length"), 1);
  await evaluate("document.querySelector('.query-record-card button').click()");
  await wait("document.querySelector('.query-record-detail')?.textContent.includes('自动识别境外')");
  await shot('routing-detail-375');
  await evaluate('history.back()');
  await wait("!!document.querySelector('.analytics-rank-view button:nth-of-type(3)[aria-pressed=true]')");
  await evaluate("document.querySelector('.analytics-rank-view button').click()");
  await send('Emulation.setDeviceMetricsOverride', { width:1360, height:1050, deviceScaleFactor:1, mobile:false });
  console.log('PASS: split routing, ranked sources/domains, snapshot, trigger drill and detail at 375px');
  assert.equal(await evaluate("document.querySelectorAll('.query-analytics-chart-wrap').length"), 1);
  await wait("!!document.querySelector('.analytics-rank-more')");
  await evaluate("document.querySelector('.analytics-rank-more').click()");
  await wait("document.querySelector('.analytics-rank-more')?.getAttribute('aria-expanded')==='true'");
  assert.equal(await evaluate("document.querySelectorAll('.query-analytics-chart-wrap').length"), 1);
  assert.equal(await evaluate("document.querySelectorAll('.blocked-queries').length"), 1);
  await evaluate("document.querySelector('.analytics-rank-more').click()");
  await wait("document.querySelector('.analytics-rank-more')?.getAttribute('aria-expanded')==='false'");
  assert.equal(await evaluate("document.querySelectorAll('.query-analytics-chart-wrap').length"), 1);
  await wait("!!document.querySelector('.blocked-queries .query-record-expand')");
  assert.equal(await evaluate("document.querySelectorAll('.blocked-queries').length"), 1);
  const homeBeforeExpand = await evaluate('location.hash');
  await click('全部拦截记录');
  await wait("!!document.querySelector('.blocked-query-pages') && !!document.querySelector('.blocked-query-summary')");
  assert.equal(await evaluate("document.querySelector('.blocked-query-summary .blocked-record-type').textContent"), 'A');
  const firstBlock = await evaluate("document.querySelector('.blocked-query-summary button').textContent");
  await click('下一页');
  await wait("document.querySelector('.blocked-query-pages')?.textContent.includes('第 2 页') && !!document.querySelector('.blocked-query-summary')");
  assert.notEqual(await evaluate("document.querySelector('.blocked-query-summary button').textContent"),firstBlock);
  await click('上一页');
  await wait("document.querySelector('.blocked-query-pages')?.textContent.includes('第 1 页') && !!document.querySelector('.blocked-query-summary')");
  assert.equal(await evaluate("document.querySelector('.blocked-query-summary button').textContent"),firstBlock);
  assert.equal(await evaluate('location.hash'),homeBeforeExpand);
  await click('下一页');
  await wait("document.querySelector('.blocked-query-pages')?.textContent.includes('第 2 页')");
  await input('[aria-label="统计时间范围"]', '24');
  await wait("document.querySelector('.blocked-query-summary') && !document.querySelector('.blocked-query-pages')");
  assert(await evaluate(`(() => {
    const params = selector => new URLSearchParams(document.querySelector(selector).hash.split('?')[1]);
    const chart = params('.query-analytics-chart-wrap .analytics-log-link'), blocks = params('.blocked-queries header a');
    return Number(chart.get('end')) - Number(chart.get('start')) === 86400 &&
      ['start','end','snapshot'].every(key => chart.get(key) === blocks.get(key));
  })()`));
  await input('[aria-label="统计时间范围"]', '1');
  await wait("document.querySelectorAll('.query-analytics-bucket').length === 12 && !!document.querySelector('.blocked-query-summary')");
  if (!await evaluate("!!document.querySelector('.blocked-query-pages')")) await click('全部拦截记录');
  await click('收起记录');
  await wait("!document.querySelector('.blocked-query-pages') && !!document.querySelector('.blocked-query-summary')");
  await evaluate("document.querySelector('.blocked-queries .query-record-expand').click()");
  await wait("document.querySelector('.blocked-queries .query-record-detail')?.textContent.includes('合成订阅')");
  assert(await evaluate("document.querySelector('.blocked-queries .query-record-detail').textContent.includes('本地过滤拦截')"));
  await wait("document.querySelector('.analytics-paths')?.textContent.includes('境外转发缓存')");
  assert(await evaluate("document.querySelector('.query-analytics-kpis').textContent.includes('常规响应速度') && document.querySelector('.analytics-panels details').textContent.includes('P99')"));
  await evaluate("document.querySelector('.blocked-queries .query-record-expand').click()");
  const sourceHref = await evaluate("document.querySelector('.query-analytics-ranking:not(.blocked-queries) a[href*=\"source=\"]').hash");
  await evaluate("document.querySelector('.query-analytics-ranking:not(.blocked-queries) a[href*=\"source=\"]').click()");
  await wait("!!document.querySelector('.query-record-table tbody tr')");
  assert.equal(await evaluate('location.hash'), sourceHref);
  await evaluate("document.querySelector('.suite-nav a[href=\"#/filter\"]').click()");
  await wait("!!document.querySelector('.dns-filter-page .blocked-queries .query-record-expand')");
  await shot('filter-records-desktop');
  await evaluate("document.querySelector('.dns-filter-page .blocked-queries .query-record-expand').click()");
  await wait("document.querySelector('.dns-filter-page .query-record-detail')?.textContent.includes('精确放行 10 分钟')");
  await click('全部拦截记录');
  await wait("document.querySelectorAll('.dns-filter-page .blocked-query-summary').length===25");
  assert.equal(await evaluate("document.querySelectorAll('.dns-filter-page .blocked-record-type').length"), 25);
  await click('下一页');
  await wait("document.querySelector('.dns-filter-page .blocked-query-pages')?.textContent.includes('第 2 页') && !!document.querySelector('.dns-filter-page .blocked-query-summary button')");
  await evaluate("document.querySelector('.dns-filter-page .blocked-query-summary button').click()");
  const blockedId = await evaluate("document.querySelector('.dns-filter-page .blocked-query-summary button[aria-expanded=true]').dataset.queryFocus");
  assert.equal(blockedId, 'block:synthetic-browser:28');
  await click('添加备注');
  await input('.dns-filter-page .source-device-editor input', '客厅电视');
  await click('保存备注');
  await wait("document.querySelector('.dns-filter-page .query-detail-device')?.textContent.includes('客厅电视')");
  await evaluate("[...document.querySelectorAll('.dns-filter-page .query-record-detail a')].find(a=>a.textContent==='检查当前规则').click()");
  await wait("location.hash.includes('check=32.synthetic-query.example.test.') && document.body.textContent.includes('当前规则判定 · 拦截')");
  await evaluate('history.back()');
  await wait(`document.activeElement?.dataset.queryFocus===${JSON.stringify(blockedId)} && document.querySelector('.blocked-query-pages')?.textContent.includes('第 2 页')`);
  await evaluate("document.querySelector('.dns-filter-page .query-record-query').click()");
  await wait("location.hash.includes('tab=query') && !!document.querySelector('[aria-label=查询域名]')");
  await evaluate('history.back()');
  await wait(`document.activeElement?.dataset.queryFocus===${JSON.stringify(blockedId)} && document.querySelector('.blocked-query-pages')?.textContent.includes('第 2 页')`);
  assert(await evaluate("document.querySelector('.dns-filter-page .query-record-detail')?.textContent.includes('客厅电视')"));
  await shot('filter-records-page-two-restored');
  await evaluate("location.hash='#/'");
  await wait("!!document.querySelector('.query-analytics-bucket')");
  await wait("[...document.querySelectorAll('.query-analytics-ranking .analytics-rank-link')].filter(a=>a.hash.includes('device_id=')&&a.textContent.includes('客厅电视')).length===2");
  await evaluate("location.hash='#/settings?tab=devices'");
  await wait("document.querySelector('.source-device-group')?.textContent.includes('客厅电视')");
  await input('.source-device-search input', '无匹配设备');
  await wait("!document.querySelector('.source-device-group')");
  await input('.source-device-search input', '192.0.2.20');
  await wait("document.querySelectorAll('.source-device-group').length===1");
  await click('编辑备注', '.source-device-group');
  await input('.source-device-group .source-device-editor input', '电视');
  await click('保存备注', '.source-device-group');
  await wait("document.querySelector('.source-device-group-head > a')?.textContent==='电视'");
  await wait("!![...document.querySelectorAll('.source-device-list > li')].find(row=>row.querySelector('code')?.textContent==='2001:db8::21')");
  assert(await evaluate("![...document.querySelectorAll('.source-device-group button')].some(b=>b.textContent==='查看 MAC') && !document.querySelector('.source-mac-hint')"));
  await evaluate("document.querySelector('.source-mac-settings summary').click()");
  await wait("!!document.querySelector('.source-mac-interfaces input')");
  assert(await evaluate("document.querySelector('.source-mac-interfaces').textContent.includes('192.0.2.0/24')"));
  await evaluate("document.querySelector('.source-mac-interfaces input').click()");
  await click('保存 MAC 设置');
  await wait("document.querySelector('.source-mac-settings').textContent.includes('MAC 建议设置已保存')");
  await evaluate("document.querySelectorAll('.source-mac-settings summary')[1].click()");
  await wait("!!document.querySelector('.source-mac-settings + .source-mac-settings input[type=checkbox]')");
  await evaluate("document.querySelector('.source-mac-settings + .source-mac-settings input[type=checkbox]').click()");
  await click('保存观测设置');
  await wait("document.body.textContent.includes('观测设置已保存')");
  await control({ seed_observations: true });
  await click('刷新观测');
  await wait("document.querySelector('.source-device-group .source-observation')?.textContent.includes('本地管理 MAC')");
  assert(await evaluate("document.querySelector('.source-device-group-head > a').textContent==='电视'"));
  await control({ mac_shared: true });
  await click('查看 MAC', '.source-device-group');
  await wait("document.querySelector('.source-mac-lookup')?.textContent.includes('可能由网关、代理或多个 IPv4 地址共用')");
  assert(await evaluate("![...document.querySelectorAll('.source-mac-lookup button')].some(b=>b.textContent==='确认此 MAC')"));
  await control({ mac_shared: false });
  await click('重读证据', '.source-mac-lookup');
  await wait("document.querySelector('.source-mac-lookup')?.textContent.includes('02:00:00:00:00:21')");
  await click('确认此 MAC', '.source-mac-lookup');
  await wait("document.querySelector('.source-mac-hint')?.textContent.includes('可能属于「电视」')");
  assert(await evaluate("!document.querySelector('.source-device-addresses')?.textContent.includes('2001:db8::21')"));
  await control({ mac_changed: true });
  await click('确认关联', '.source-mac-hint');
  await wait("document.body.textContent.includes('近期查询或 MAC 证据已变化')");
  assert(await evaluate("!document.querySelector('.source-device-addresses')?.textContent.includes('2001:db8::21')"));
  await control({ mac_changed: false });
  await sleep(3100); // Let the recorder's read-only neighbor snapshot expire.
  await click('刷新来源');
  await wait("!!document.querySelector('.source-mac-hint')");
  assert(await evaluate("!document.body.textContent.includes('近期查询或 MAC 证据已变化')"));
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 1000, deviceScaleFactor: 1, mobile: false });
  await evaluate("document.querySelector('.source-mac-hint').scrollIntoView({block:'center'})");
  await shot('pending-mac-suggestion-mobile');
  assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'));
  await click('确认关联', '.source-mac-hint');
  await wait("document.querySelector('.source-device-addresses')?.textContent.includes('2001:db8::21')");
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 1050, deviceScaleFactor: 1, mobile: false });
  await shot('dual-stack-source-device-desktop');
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 1000, deviceScaleFactor: 1, mobile: false });
  await evaluate("document.querySelector('.source-device-group').scrollIntoView({block:'center'})");
  await shot('dual-stack-source-device-mobile');
  assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'));
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 1050, deviceScaleFactor: 1, mobile: false });
  await evaluate(`window.fixtureSetInterval = window.setInterval;
    window.setInterval = (handler, delay, ...args) => window.fixtureSetInterval(handler, delay === 30000 ? 500 : delay, ...args);
    location.hash='#/'`);
  await wait("document.querySelector('.query-analytics-ranking a[href*=device_id]')?.textContent.includes('电视')");
  await control({ device_rename: '客厅双栈设备', catalog_failure: true });
  await wait("document.querySelector('.query-analytics-ranking a[href*=device_id]')?.textContent.includes('客厅双栈设备')");
  await evaluate("document.querySelector('.query-analytics-ranking a[href*=device_id]').click()");
  await wait("location.hash.includes('device_id=') && !!document.querySelector('.query-record-table')");
  await evaluate('history.back()');
  await wait("location.hash==='#/' && document.querySelector('.query-analytics-ranking a[href*=device_id]')?.textContent.includes('客厅双栈设备')");
  await control({ device_rename: '双栈终端' });
  await wait("document.querySelector('.query-analytics-ranking a[href*=device_id]')?.textContent.includes('双栈终端')");
  await evaluate("window.setInterval = window.fixtureSetInterval; location.hash='#/settings?tab=devices'");
  await wait("document.querySelector('.source-device-group-head > a')?.textContent==='双栈终端'");
  await control({ device_rename: '双栈电视' });
  await click('刷新来源');
  await wait("document.querySelector('.source-device-group-head > a')?.textContent==='双栈电视'");
  await evaluate("document.querySelector('.source-device-group-head > a').click()");
  await wait("location.hash.includes('device_id=') && document.querySelector('.query-record-desktop')?.textContent.includes('192.0.2.20') && document.querySelector('.query-record-desktop')?.textContent.includes('2001:db8::21')");
  await click('查看较早记录');
  await wait("location.hash.includes('device_revision=') && location.hash.includes('before=') && document.querySelector('.query-record-desktop')?.textContent.includes('2001:db8::21')");
  await evaluate("location.hash='#/settings?tab=devices'");
  await wait("document.querySelector('.source-device-addresses')?.textContent.includes('2001:db8::21')");
  await click('删除设备', '.source-device-group');
  await click('确认删除', '.source-device-group');
  await wait("!document.querySelector('.source-device-group')");
  await evaluate("location.hash='#/'");
  await wait("!!document.querySelector('.query-analytics-bucket')");
  await wait("!document.querySelector('.query-analytics-ranks').textContent.includes('双栈电视')");
  assert(await evaluate("document.querySelector('[data-query-focus=total]').textContent==='130'"));
  await shot('home-overview-desktop');
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 1000, deviceScaleFactor: 1, mobile: false });
  await evaluate("document.querySelector('.query-analytics-actions').closest('section').scrollIntoView({block:'start'}); window.scrollBy(0,-90)");
  await shot('analytics-mobile');
  assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'));
  const selectedHref = await evaluate(`(() => {
    const bucket = [...document.querySelectorAll('.query-analytics-bucket')].find(node=>Number(node.firstElementChild.dataset.count)>0);
    bucket.click();
    return bucket.hash;
  })()`);
  await wait("document.querySelector('.analytics-selection')?.innerText.includes('覆盖')");
  assert.equal(await evaluate('location.hash'), '#/');
  assert.equal(await evaluate("document.querySelector('.analytics-selection a').hash"), selectedHref);
  await evaluate("document.querySelector('.analytics-selection').scrollIntoView({block:'center'})");
  await shot('analytics-mobile-selection');
  await evaluate("document.querySelector('.analytics-selection a').click()");
  await wait("!!document.querySelector('.query-record-card')");
  assert.equal(await evaluate('location.hash'), selectedHref);
  await evaluate('history.back()');
  await wait("document.activeElement?.dataset.queryFocus==='selected-bucket'");
  assert.equal(await evaluate("document.querySelector('.analytics-selection a').hash"), selectedHref);
  await click('取消选择');
  await wait("document.activeElement?.classList.contains('query-analytics-bucket') && !document.querySelector('.analytics-selection')");
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 1050, deviceScaleFactor: 1, mobile: false });
  await wait("!document.querySelector('.suite-sidebar').inert");
  await evaluate("[...document.querySelectorAll('.query-analytics-bucket')].find(node=>Number(node.firstElementChild.dataset.count)>0).click()");
  await wait("location.hash.includes('snapshot=130') && !!document.querySelector('.query-record-table tbody tr')");
  const bucketHash = await evaluate('location.hash');
  await evaluate("document.querySelector('.query-record-desktop [aria-label=\"筛选来源 192.0.2.20\"]').click()");
  await wait("location.hash.includes('source=192.0.2.20') && [...document.querySelectorAll('.query-record-table tbody tr')].length>0 && [...document.querySelectorAll('.query-record-table tbody tr')].every(r=>r.textContent.includes('192.0.2.20'))");
  assert(new URLSearchParams(bucketHash.split('?')[1]).get('start') === new URLSearchParams((await evaluate('location.hash')).split('?')[1]).get('start'));
  await evaluate("[...document.querySelectorAll('.query-record-desktop .query-record-expand')].find(b=>b.textContent.startsWith('128.')).click()");
  await wait("document.querySelector('.query-record-desktop .query-record-detail').textContent.includes('合成订阅')");
  await click('精确放行 10 分钟');
  await wait("document.querySelector('.query-record-desktop .query-record-detail').textContent.includes('放行已生效')");
  await shot('analytics-block-and-allow');
  await evaluate('location.hash=' + JSON.stringify(filteredHash));
  await wait("document.querySelectorAll('.query-record-table tbody tr').length===50");
  await evaluate("document.querySelector('.suite-nav a[href=\"#/diagnostics\"]').click()");
  await wait("document.querySelector('[aria-label=\"筛选来源 IP\"]')?.value==='192.0.2.20' && document.querySelectorAll('.query-record-table tbody tr').length===50");
  assert.equal(await evaluate('location.hash'), filteredHash);
  const previousPage = await evaluate('performance.timeOrigin');
  await loadPage(ws, send);
  await wait(`performance.timeOrigin !== ${previousPage} && document.querySelector('[aria-label="筛选来源 IP"]')?.value==='192.0.2.20' && document.querySelectorAll('.query-record-table tbody tr').length===50`);
  assert.equal(await evaluate('location.hash'), filteredHash);
  await evaluate("document.querySelector('.query-record-table tbody .query-record-expand').click()");
  await wait("!!document.querySelector('.query-record-desktop .query-record-detail .query-record-query')");
  await evaluate("document.querySelector('.query-record-desktop .query-record-detail .query-record-query').click()");
  await wait("document.querySelector('[aria-label=\"查询域名\"]')?.value==='128.synthetic-query.example.test.'");
  assert.equal(await evaluate("document.querySelector('[aria-label=\"查询记录类型\"]').value"), 'A');
  assert(await evaluate("document.querySelector('[aria-label=\"查询域名\"]').getBoundingClientRect().bottom<innerHeight"));
  await evaluate("[...document.querySelectorAll('.suite-diagnostic-tabs a')].find(a=>a.textContent==='查询记录').click()");
  await wait("document.querySelector('[aria-label=\"筛选来源 IP\"]')?.value==='192.0.2.20' && document.querySelectorAll('.query-record-table tbody tr').length===50");
  await input('[aria-label="筛选查询域名"]', '%'); await click('筛选', '.query-record-filters'); await wait("!document.querySelector('.query-record-table')");
  await wait("[...document.querySelectorAll('.query-record-filters button')].find(b=>b.textContent==='清除筛选')?.disabled===false");
  await click('清除筛选', '.query-record-filters');
  await wait("document.querySelectorAll('.query-record-table tbody tr').length===50");
  await control({ unavailable: true }); await click('刷新记录'); await wait("document.body.textContent.includes('合成采集服务不可用')");
  assert.equal(await evaluate("document.querySelectorAll('.query-record-table tbody tr').length"), 50);
  await control({ unavailable: false, malformed: true }); await click('刷新记录'); await wait("document.body.textContent.includes('查询记录响应格式无效')");
  assert.equal(await evaluate("document.querySelectorAll('.query-record-table tbody tr').length"), 50);
  await control({ malformed: false }); await click('刷新记录');
  await wait("!document.querySelector('.suite-notice.is-error')");
  const longDomainButton = '[data-query-focus="record:synthetic-browser:124"]';
  const longDevice = '家庭网络固定地址设备'.repeat(6);
  for (const width of [701, 700, 1360]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 900, deviceScaleFactor: 1, mobile: false });
    await wait(width <= 700 ? "!!document.querySelector('.query-record-card')" : "!!document.querySelector('.query-record-table')");
    assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'), 'query overflow at ' + width);
  }
  await evaluate(`document.querySelector('.query-record-desktop '+${JSON.stringify(longDomainButton)}).click()`);
  await click('添加备注');
  await input('.query-record-desktop .source-device-editor input', longDevice);
  await click('保存备注');
  await wait(`document.querySelector('.query-record-desktop .query-detail-device')?.textContent.includes(${JSON.stringify(longDevice)})`);
  await evaluate(`document.querySelector('.query-record-desktop '+${JSON.stringify(longDomainButton)}).click()`);
  for (const width of [390, 375, 320]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 1000, deviceScaleFactor: 1, mobile: false });
    await wait("!document.querySelector('.query-record-desktop') && !!document.querySelector('.query-record-cards')?.getClientRects().length");
    assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'), 'page overflow at ' + width);
    await wait("document.querySelectorAll('.query-record-card').length===20");
    if (width === 390) {
      const height = await evaluate('document.documentElement.scrollHeight');
      console.log('390px query page height:', height);
      assert(height < 8000);
      await click('查看较早记录');
      await wait("document.querySelector('.query-record-card')?.textContent.includes('109.synthetic-query') && document.querySelectorAll('.query-record-card').length===20");
      await click('返回最近');
      await wait("document.querySelector('.query-record-card')?.textContent.includes('129.synthetic-query')");
    }
    assert(await evaluate("getComputedStyle(document.querySelector('.query-record-filters')).display==='none'"), 'mobile filters start collapsed');
    await evaluate("document.querySelector('.query-filter-mobile button').click()");
    assert(await evaluate("document.querySelector('.query-filter-mobile button').getAttribute('aria-expanded')==='true' && getComputedStyle(document.querySelector('.query-record-filters')).display!=='none'"));
    await evaluate("document.querySelector('.query-filter-mobile button').click()");
    assert(await evaluate("(()=>{const card=document.querySelector('.query-record-card');return [...card.querySelectorAll('code,strong,dt,dd')].every(n=>{const r=n.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1;});})()"), 'source, domain, response and elapsed time fit without sideways scrolling');
    await shot('recent-mobile-' + width);
    await evaluate("document.documentElement.dataset.theme='dark'"); await shot('recent-mobile-' + width + '-dark');
    await evaluate("document.documentElement.dataset.theme='light'");
    const longRow = '.query-record-card:has(' + longDomainButton + ')';
    assert(await evaluate(`(() => {
      const row = document.querySelector(${JSON.stringify(longRow)});
      const domain = row.querySelector('button.query-record-expand');
      const name = row.querySelector('.source-address-name');
      const ip = row.querySelector('.source-address code');
      const bounds = row.getBoundingClientRect();
      return domain.textContent.length > 190 && domain.offsetHeight >= 44 && domain.scrollWidth <= domain.clientWidth
        && name.getBoundingClientRect().right <= bounds.right && name.getBoundingClientRect().bottom <= ip.getBoundingClientRect().top
        && getComputedStyle(domain).fontFamily.includes('monospace');
    })()`), 'long domain or device name does not fit at ' + width);
    await evaluate(`document.querySelector(${JSON.stringify(longRow)}).scrollIntoView({block:'center'})`);
    await shot('long-query-name-' + width);
    await evaluate("document.querySelector('.query-record-card .query-record-expand').click()");
    await wait("!!document.querySelector('.query-record-card .query-record-detail')");
    await shot('recent-mobile-' + width + '-response');
    await evaluate("document.querySelector('.query-record-card .query-record-expand').click()");
  }
  const mobileRowCount = "document.querySelectorAll('.query-record-card').length";
  await click('管理采集');
  await wait(`(() => {
    const summary = [...document.querySelectorAll('.suite-editor-help > summary')].find(el => el.textContent.includes('采集管理'));
    const arrow = getComputedStyle(summary, '::after');
    return summary.parentElement.open && getComputedStyle(summary).listStyleType === 'none'
      && arrow.content === '"›"' && arrow.transform === 'matrix(0, 1, -1, 0, 0, 0)';
  })()`);
  await click('关闭记录'); await wait("document.body.textContent.includes('未开启查询记录')");
  assert.equal(await evaluate(mobileRowCount), 20);
  assert(await evaluate("[...document.querySelectorAll('button.btn-danger')].some(b=>b.textContent.trim()==='清空记录')"));
  await click('清空记录'); await click('取消');
  assert.equal(await evaluate(mobileRowCount), 20);
  await click('清空记录'); await click('确认清空记录');
  await wait(`${mobileRowCount} === 0 && document.body.textContent.includes('0 条')`);
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 1000, deviceScaleFactor: 1, mobile: false });
  await evaluate("location.hash='#/filter'");
  await wait("document.body.textContent.includes('按当前规则测试')");
  await evaluate("document.querySelector('.dns-filter-domain-tool summary').click()");
  await input('.dns-filter-domain-tool input', '128.synthetic-query.example.test');
  await click('按当前规则测试');
  await wait("document.body.textContent.includes('当前规则判定 · 拦截')");
  await evaluate("location.hash='#/filter?tab=records&check=128.synthetic-query.example.test.'");
  await wait("document.activeElement?.textContent==='检查 128.synthetic-query.example.test. 的当前规则' && document.body.textContent.includes('当前规则判定 · 拦截')");
  await evaluate("document.querySelector('a[href=\"#/filter?tab=allow\"]').click()");
  await wait("document.querySelector('.dns-filter-allow')?.textContent.includes('128.synthetic-query.example.test')");
  await evaluate("document.querySelector('a[href=\"#/filter?tab=rules\"]').click()");
  await wait("document.querySelector('.dns-filter-new')?.offsetWidth>0");
  const ttl = '.dns-filter-editor input[name=block_ttl]';
  const selectMode = mode => evaluate(`document.querySelector('.dns-filter-editor input[value=${mode}]').click()`);
  await wait(`document.querySelector('${ttl}').disabled && document.querySelector('${ttl}').value==='300'`);
  await selectMode('zero_ip');
  await input(ttl, '86401');
  await wait("document.querySelector('.dns-filter-editor-footer button').disabled");
  await input(ttl, '73');
  await selectMode('refused');
  await wait(`document.querySelector('${ttl}').disabled && document.querySelector('${ttl}').value==='73'`);
  await selectMode('nxdomain');
  await click('应用过滤设置');
  await wait("document.querySelector('.dns-filter-editor-footer')?.textContent.includes('无待应用修改')");
  await wait(`document.querySelector('.dns-filter-editor input[value=nxdomain]').checked && document.querySelector('${ttl}').value==='73'`);
  const localRules = 'ads.example.test\n   # 中文注释\n\n! comment\n||tracker.example.test^';
  await input('.dns-filter-editor textarea', localRules);
  await wait("document.querySelector('.dns-filter-rule-stats')?.textContent.includes('规则行 2 条')");
  assert.equal(await evaluate("document.querySelector('.dns-filter-rule-stats progress').value"), Buffer.byteLength(localRules));
  const applyReason = fragment => `(() => {
    const button = document.querySelector('.dns-filter-editor-footer button');
    return !!button?.disabled && document.getElementById(button.getAttribute('aria-describedby'))?.textContent.includes(${JSON.stringify(fragment)});
  })()`;
  await control({ filter_changed: true });
  await click('刷新过滤状态');
  await wait(applyReason('核对活动版本'));
  await control({ filter_changed: false, filter_available: false });
  await click('刷新过滤状态');
  await wait(applyReason('当前 DNS 入口'));
  await control({ filter_available: true });
  await click('刷新过滤状态');
  await wait("document.querySelector('.dns-filter-editor textarea')?.disabled===false");
  await input('.dns-filter-editor textarea', '# ' + '注'.repeat(5500));
  await wait("document.querySelector('.dns-filter-rule-stats[data-over-limit=true]') && document.querySelector('.dns-filter-editor-footer button').disabled");
  await input('.dns-filter-editor textarea', '');
  await wait("document.querySelector('.dns-filter-editor-footer')?.textContent.includes('无待应用修改')");
  await input('.dns-filter-new input[type="url"]', 'https://example.test/rules?access=fixture-secret');
  await input('.dns-filter-new input:not([type="url"])', '合成订阅兼容测试');
  await input('.dns-filter-new select[aria-label="刷新周期"], .dns-filter-new label:has(option[value="604800"]) select', '604800');
  await evaluate("location.hash='#/system'");
  await wait("!document.querySelector('.dns-filter-page')");
  await evaluate('history.back()');
  await wait("document.querySelector('.dns-filter-new input[type=url]')?.value==='https://example.test/rules?access=fixture-secret'");
  assert.equal(await evaluate("document.querySelector('.dns-filter-new input:not([type=url])').value"), '合成订阅兼容测试');
  assert.equal(await evaluate("document.querySelector('.dns-filter-new label:has(option[value=\"604800\"]) select').value"), '604800');
  assert(await evaluate("![location.href, JSON.stringify(localStorage), JSON.stringify(sessionStorage)].some(value=>value.includes('fixture-secret'))"));
  await control({ filter_delay: true });
  await click('获取预览');
  await wait("document.body.textContent.includes('正在处理过滤任务')");
  await wait(applyReason('过滤任务执行中'));
  await evaluate("location.hash='#/system'");
  await wait("!document.querySelector('.dns-filter-page')");
  await sleep(2400);
  await evaluate('history.back()');
  await wait("document.body.textContent.includes('有效 1 · 重复 0')");
  assert.equal(await evaluate("document.querySelector('.dns-filter-new input[type=url]').value"), '');
  await control({ filter_delay: false });
  assert(await evaluate("[...document.querySelectorAll('button')].find(b=>b.textContent==='应用订阅').disabled"));
  await evaluate("document.querySelector('.dns-filter-preview input[type=checkbox]').click()");
  await shot('filter-subscription-preview');
  await click('应用订阅');
  await wait("document.querySelector('.dns-filter-subscription')?.textContent.includes('合成订阅兼容测试')");
  await evaluate(`(() => {
    const settings = document.querySelector('.dns-source-tools details');
    settings.open = true;
    settings.querySelector('input[type=checkbox]').click();
  })()`);
  await click('白名单 (0)', '[aria-label="筛选订阅类型"]');
  await wait("!document.querySelector('.dns-filter-subscription')");
  await click('全部 (1)', '[aria-label="筛选订阅类型"]');
  await evaluate("location.hash='#/system'");
  await wait("!document.querySelector('.dns-filter-page')");
  await evaluate('history.back()');
  await wait("document.querySelector('.dns-source-settings input')?.checked === false");
  await evaluate("document.querySelector('.dns-source-tools details').open = true");
  await control({ filter_changed: true });
  await click('刷新过滤状态');
  await wait("document.querySelector('.dns-filter-subscription')?.textContent.includes('草稿已保留')");
  assert.equal(await evaluate("document.querySelector('.dns-source-settings input').checked"), false);
  await control({ filter_changed: false });
  await click('刷新过滤状态');
  await wait("!document.querySelector('.dns-filter-subscription')?.textContent.includes('草稿已保留')");
  await evaluate("document.querySelector('.dns-source-tools details').open = true");
  await click('保存订阅设置', '.dns-filter-subscription');
  await wait("document.querySelector('.dns-filter-subscription .dns-source-heading').textContent.includes('已停用')");
  assert(await evaluate("document.querySelector('.dns-source-tools details').open"), 'Saving must keep subscription details open');
  await evaluate("location.hash='#/filter?tab=allow'");
  await wait("!!document.querySelector('.dns-filter-allow')");
  const manualDomain = 'unseen.' + 'a'.repeat(60) + '.example.test';
  await input('input[placeholder="example.test"]', manualDomain);
  await control({ filter_failure: true });
  await click('添加放行');
  await wait("document.body.textContent.includes('合成过滤任务失败')");
  assert.equal(await evaluate("document.querySelector('input[placeholder=\"example.test\"]').value"), manualDomain);
  await control({ filter_failure: false });
  await click('添加放行');
  await wait(`document.querySelector('.dns-filter-allow')?.textContent.includes(${JSON.stringify(manualDomain)})`);
  await wait("document.querySelector('input[placeholder=\"example.test\"]').value===''");
  await control({ filter_uncertain: true, filter_delay: true });
  await input('input[placeholder="example.test"]', 'uncertain.example.test');
  await click('添加放行');
  await wait("document.body.textContent.includes('提交结果待核对')");
  assert(await evaluate("[...document.querySelectorAll('button')].find(button=>button.textContent.trim()==='添加放行').disabled"));
  assert(await evaluate(`(() => {
    const button = document.querySelector('.dns-filter-inline [aria-describedby]');
    return document.getElementById(button.getAttribute('aria-describedby')).textContent.includes('结果待核对');
  })()`));
  await wait("document.querySelector('.dns-filter-allow')?.textContent.includes('uncertain.example.test')");
  assert(await evaluate("document.querySelector('.dns-filter-jobs').open"));
  assert(await evaluate("[...document.querySelectorAll('button')].find(button=>button.textContent.trim()==='添加放行').disabled"));
  await click('已核对最近任务，恢复操作');
  await wait("!document.body.textContent.includes('提交结果待核对')");
  await control({ filter_uncertain: false, filter_delay: false });
  assert.equal(await evaluate("document.querySelector('.dns-filter-allow-search')"), null);
  await control({ seed_allow: true });
  await click('刷新过滤状态');
  await wait("!!document.querySelector('.dns-filter-allow-search input')");
  await input('.dns-filter-allow-search input', 'UNSEEN');
  await wait('document.querySelectorAll(".dns-filter-allow li").length===1');
  assert.equal(await evaluate("document.querySelector('.dns-filter-allow li code').textContent"), manualDomain);
  await click('转为永久', '.dns-filter-allow');
  await wait("document.querySelector('.dns-filter-allow li small')?.textContent==='永久' && !document.querySelector('.dns-filter-allow li [aria-label$=转为永久]')");
  await input('.dns-filter-allow-search input', 'missing.example.test');
  await wait("document.body.textContent.includes('没有匹配的放行域名')");
  await click('清除搜索', '.dns-filter-allow-search');
  await wait('document.querySelectorAll(".dns-filter-allow li").length>5');
  await click('添加白名单订阅');
  assert.equal(await evaluate("document.querySelector('.dns-filter-new select').value"), 'allow');
  await input('.dns-filter-new input[type="url"]', 'https://example.test/allow');
  await input('.dns-filter-new input:not([type="url"])', '白名单订阅合成夹具');
  await click('获取预览');
  await wait("document.body.textContent.includes('精确域名 1 · 域名及子域 2')");
  await shot('filter-allow-desktop');
  for (const width of [390, 375, 320]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 1000, deviceScaleFactor: 1, mobile: false });
    await evaluate("document.querySelector('.dns-filter-allow').scrollIntoView({block:'center'})");
    assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'), 'allow list overflows at ' + width);
    await shot('filter-allow-mobile-' + width);
  }
  await evaluate("location.hash='#/'");
  await wait("!!document.querySelector('a[href*=\"preview=\"]')");
  const previewLink = await evaluate("document.querySelector('a[href*=\"preview=\"]').getAttribute('href')");
  assert.match(previewLink, /^#\/filter\?tab=rules&preview=[a-f0-9]{32}$/);
  for (const width of [390, 375, 320]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 1000, deviceScaleFactor: 1, mobile: false });
    await evaluate(`location.hash=${JSON.stringify(previewLink)}`);
    await wait("document.activeElement?.textContent==='白名单订阅合成夹具'");
    assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'), 'subscription preview overflows at ' + width);
    await shot('filter-preview-mobile-' + width);
    await evaluate("document.documentElement.dataset.theme='dark'"); await shot('filter-preview-mobile-' + width + '-dark');
    await evaluate("document.documentElement.dataset.theme='light';location.hash='#/'");
    await wait("!!document.querySelector('.suite-home')");
  }
  await evaluate(`location.hash=${JSON.stringify(previewLink)}`);
  await wait("document.activeElement?.textContent==='白名单订阅合成夹具'");
  await evaluate("document.querySelector('.dns-filter-preview input[type=checkbox]').click()");
  await click('应用订阅');
  await wait("document.querySelector('.dns-filter-subscription:nth-of-type(n)') && [...document.querySelectorAll('.dns-filter-subscription')].some(row=>row.textContent.includes('白名单订阅合成夹具'))");
  await click('白名单 (1)', '.suite-segment');
  await wait("document.querySelector('.suite-segment [aria-pressed=true]')?.textContent==='白名单 (1)' && document.querySelectorAll('.dns-filter-subscription').length===1");
  assert(await evaluate("document.querySelector('.dns-filter-subscription').textContent.includes('白名单订阅合成夹具')"));
  await click('拦截 (1)', '.suite-segment');
  await wait("document.querySelector('.dns-filter-subscription')?.textContent.includes('合成订阅兼容测试')");
  await click('全部 (2)', '.suite-segment');
  await wait("document.querySelectorAll('.dns-filter-subscription').length===2");
  await evaluate("document.querySelector('.dns-source-tools details').open=true; document.querySelector('.dns-source-settings input').click()");
  await wait("document.querySelector('.dns-filter-subscription').textContent.includes('还原订阅设置')");
  await control({ remove_first_source: true });
  await click('刷新过滤状态');
  await wait("document.querySelectorAll('.dns-filter-subscription').length===1");
  await wait("(()=>{const event=new Event('beforeunload',{cancelable:true});return window.dispatchEvent(event)})()");
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 1050, deviceScaleFactor: 1, mobile: false });
  await control({ seed_records: true });
  await evaluate("location.hash='#/'");
  await wait(`!!document.querySelector('.query-analytics-ranking a[href*="device_id="]')`);
  await evaluate(`document.querySelector('.query-analytics-ranking a[href*="device_id="]').click()`);
  await wait("location.hash.includes('snapshot=') && !!document.querySelector('.query-record-table tbody .query-record-expand')");
  await evaluate("document.querySelector('.query-record-table tbody .query-record-expand').click()");
  await wait("!!document.querySelector('.query-record-desktop .query-record-query')");
  await evaluate("document.querySelector('.query-record-desktop .query-record-query').click()");
  await wait("location.hash.includes('tab=query')");
  await control({ clear_records: true, seed_records: true });
  await evaluate('history.back()');
  await wait("document.activeElement?.dataset.queryFocus==='records-recent'");
  await shot('query-cleared-history');
  await click('返回最近记录');
  await wait("location.hash.includes('device_id=') && !/[?&](start|end|snapshot|before)=/.test(location.hash) && !!document.querySelector('.query-record-table tbody tr')");
  assert.equal(await evaluate("document.activeElement?.getAttribute('aria-label')"), '查询结果');
  await evaluate("location.hash='#/filter?tab=records'");
  await wait("!!document.querySelector('.dns-filter-page .blocked-query-summary button')");
  await click('全部拦截记录');
  await wait("document.querySelectorAll('.dns-filter-page .blocked-query-summary').length===25");
  assert.equal(await evaluate("document.querySelectorAll('.dns-filter-page .blocked-record-type').length"), 25);
  await click('下一页');
  await wait("document.querySelector('.blocked-query-pages')?.textContent.includes('第 2 页') && !!document.querySelector('.dns-filter-page .blocked-query-summary button')");
  await evaluate("document.querySelector('.dns-filter-page .blocked-query-summary button').click()");
  await wait("!!document.querySelector('.dns-filter-page .query-record-query')");
  await evaluate("document.querySelector('.dns-filter-page .query-record-query').click()");
  await wait("location.hash.includes('tab=query')");
  await control({ clear_records: true, seed_records: true });
  await evaluate('history.back()');
  await wait("document.activeElement?.dataset.queryFocus==='blocks-recent' && document.querySelector('.blocked-query-pages')?.textContent.includes('第 2 页')");
  await shot('filter-cleared-history');
  await click('返回最近拦截');
  await wait("!document.querySelector('.blocked-query-pages') && document.querySelectorAll('.dns-filter-page .blocked-query-summary').length===5");
  assert.equal(await evaluate("document.activeElement?.textContent"), '全部拦截记录');
  for (const width of [390, 375, 320]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 1000, deviceScaleFactor: 1, mobile: false });
    await evaluate("document.documentElement.dataset.theme='dark'");
    assert(await evaluate(`(() => {
      const row = document.querySelector('.blocked-query-summary:has([data-query-focus="block:synthetic-browser:124"])');
      const button = row.querySelector('.query-record-expand');
      const name = row.querySelector('.source-address-name');
      const ip = row.querySelector('.source-address code');
      return document.documentElement.scrollWidth <= document.documentElement.clientWidth && button.offsetHeight >= 44
        && button.scrollWidth <= button.clientWidth && name.getBoundingClientRect().bottom <= ip.getBoundingClientRect().top;
    })()`), 'blocked domain or source name overflows at ' + width);
    await evaluate("document.querySelector('.blocked-query-summary').scrollIntoView({block:'center'})");
    await shot('blocked-long-name-' + width + '-dark');
  }
  assert.deepEqual(errors, []);
  await fs.writeFile(path.join(out, 'result.json'), JSON.stringify({
    passed: true,
    fixture: 'synthetic loopback browser fixture; no live DNS capture',
    widths: [1360, 768, 701, 700, 390, 375, 320],
    checks: [
      'default_off', 'explicit_enable_disable', 'capture_source_history_and_deltas', 'unobserved_answer',
      '50_row_cursor_pagination', '20_row_mobile_cursor_pagination', 'source_type_literal_domain_filters',
      'filter_navigation_and_reload', 'analytics_bucket_source_and_snapshot', 'analytics_24h_back_snapshot_and_focus',
      'blocked_page_two_repeated_domain_event_id_and_focus', 'source_device_detail_rankings_search_edit_and_clear',
      'cleared_query_and_block_events_recover_live_results_and_focus',
      'filter_rule_evidence_and_allow', 'record_to_active_query', 'unavailable_retains_previous_results',
      'malformed_response_rejected', 'clear_confirmation_cancel_and_apply', 'light_dark_mobile_cards_and_filter_panel',
      'filter_primary_navigation', 'home_and_filter_record_details', 'filter_tabs',
      'current_rule_check_and_partial_subscription_import', 'subscription_draft_and_task_resume', 'subscription_details_stay_open_after_save',
      'manual_allow_failure_and_unconfirmed_submit', 'allow_subscription_scopes_and_preview_focus',
      'block_mode_and_ttl', 'rule_lines_and_utf8_limit', 'counted_subscription_filters', 'search_and_promote_temporary_allow', 'no_runtime_exceptions',
      'long_domain_and_stacked_source_name', 'filter_disabled_action_reasons',
    ],
  }, null, 2));
  console.log('PASS: query recorder UI, filters, pagination, errors, clear, 1360/390/320 layouts. Output: ' + out);
} catch (error) {
  await fs.writeFile(path.join(out, 'failure.json'), JSON.stringify({ error: String(error), stack: error.stack, fixture: fixtureError.slice(-2500), chrome: chromeError }, null, 2));
  if (evaluate) try { console.log(await evaluate('document.body.innerText')); } catch { /* Preserve the original failure if the renderer stopped responding. */ }
  console.log(fixtureError.slice(-2500)); console.log(chromeError); throw error;
}
finally { if (send) try { await Promise.race([send('Browser.close'), sleep(500)]); } catch {} if (ws) ws.close(); chrome.kill(); fixture.kill(); }
