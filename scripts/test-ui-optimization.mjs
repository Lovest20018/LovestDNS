// Reproducible browser regression against loopback-only synthetic state.
// Build first. Override LOVESTDNS_TEST_PYTHON or LOVESTDNS_TEST_CHROME as needed.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { chromeArgs, chromeBin, loadPage, python } from './lib/cdp.mjs';

const root = process.cwd();
const output = path.join(root, '.build', `ui-optimization-${Date.now()}`);
await fs.mkdir(output, { recursive: true });
const fixture = spawn(python, ['scripts/ui-optimization-fixture.py', '--root', output], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
let fixtureLog = '';
fixture.stderr.on('data', (chunk) => { fixtureLog = (fixtureLog + chunk.toString()).slice(-20000); });
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let chrome, ws, evaluate, screenshot;
try {
  const port = await new Promise((resolve, reject) => {
    let text = '';
    const timer = setTimeout(() => reject(new Error('Fixture startup timed out: ' + fixtureLog)), 15000);
    fixture.once('exit', (code) => { clearTimeout(timer); reject(new Error(`Fixture exited ${code}: ${fixtureLog}`)); });
    fixture.stdout.on('data', (chunk) => { text += chunk.toString(); if (text.includes('\n')) { clearTimeout(timer); try { resolve(JSON.parse(text.split('\n')[0]).port); } catch (error) { reject(error); } } });
  });
  const origin = `http://127.0.0.1:${port}`;
  chrome = spawn(chromeBin, chromeArgs(path.join(output, 'chrome')), { windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'] });
  let chromeLog = '';
  chrome.stderr.on('data', (chunk) => { chromeLog = (chromeLog + chunk.toString()).slice(-8000); });
  chrome.on('error', (error) => { chromeLog += error.message; });
  let debugPort;
  for (let i = 0; i < 100; i++) { try { debugPort = (await fs.readFile(path.join(output, 'chrome/DevToolsActivePort'), 'utf8')).split('\n')[0]; break; } catch {} await sleep(100); }
  assert(debugPort, 'Chrome debugging endpoint unavailable: ' + chromeLog);
  const target = await (await fetch(`http://127.0.0.1:${debugPort}/json/new?about:blank`, { method: 'PUT' })).json();
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.addEventListener('open', resolve, { once: true }); ws.addEventListener('error', reject, { once: true }); });
  let nextId = 0;
  const pending = new Map(), errors = [];
  ws.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) { const item = pending.get(message.id); pending.delete(message.id); if (item) message.error ? item.reject(new Error(JSON.stringify(message.error))) : item.resolve(message.result); }
    else if (message.method === 'Runtime.exceptionThrown') errors.push(message.params.exceptionDetails.text);
  });
  const send = (method, params = {}) => new Promise((resolve, reject) => { const id = ++nextId; pending.set(id, { resolve, reject }); ws.send(JSON.stringify({ id, method, params })); });
  evaluate = async (expression) => { const result = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }); if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text); return result.result.value; };
  const wait = async (expression) => { for (let i = 0; i < 120; i++) { if (await evaluate(`Boolean(${expression})`)) return; await sleep(100); } throw new Error('Timed out: ' + expression); };
  const click = async (text, scope = 'body') => { for (let i = 0; i < 120; i++) { if (await evaluate(`(()=>{const button=[...document.querySelectorAll(${JSON.stringify(`${scope} button`)})].find(x=>x.textContent.trim()===${JSON.stringify(text)});if(!button||button.disabled)return false;button.click();return true;})()`)) return; await sleep(100); } throw new Error('Missing enabled button: ' + text); };
  const change = async (selector, value) => evaluate(`(()=>{const input=document.querySelector(${JSON.stringify(selector)});if(!input)throw Error('Missing input');Object.getOwnPropertyDescriptor(input.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:input.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype,'value').set.call(input,${JSON.stringify(value)});input.dispatchEvent(new Event(input.tagName==='SELECT'?'change':'input',{bubbles:true}));})()`);
  const go = async (hash, title) => { await evaluate(`location.hash=${JSON.stringify(hash)}`); await wait(`document.querySelector('.suite-breadcrumb strong')?.textContent===${JSON.stringify(title)} || document.querySelector('.suite-page-heading h1')?.textContent===${JSON.stringify(title)}`); await wait("!document.querySelector('.suite-content')?.textContent.includes('正在加载页面…')"); await sleep(120); };
  const control = (body) => fetch(origin + '/fixture/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const read = (file) => evaluate(`fetch('/api/v1/file/'+${JSON.stringify(file)}).then(r=>r.json()).then(v=>v.data.content)`);
  screenshot = async (name) => { const result = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }); await fs.writeFile(path.join(output, name), Buffer.from(result.data, 'base64')); };
  const assertFits = async (label) => assert(await evaluate('document.documentElement.scrollWidth<=document.documentElement.clientWidth'), label + ' overflows horizontally');
  await send('Page.enable'); await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 960, deviceScaleFactor: 1, mobile: false });
  await loadPage(ws, send, origin);
  const login = async () => { await wait("document.querySelector('input[name=password]')"); await change('input[name=password]', 'synthetic-browser-password'); await evaluate("document.querySelector('.suite-login-submit').click()"); await wait("document.querySelector('.suite-page-heading')"); };
  await login();
  await wait("document.querySelector('.suite-home-health')");
  await wait("[...document.querySelectorAll('.suite-home-alerts a')].some(a=>a.hash==='#/system?tab=status#compatibility-templates')");
  await send('Page.bringToFront');
  const themeButton = '.suite-top-actions [aria-label^="主题"]';
  const accountSummary = '.suite-account > summary';
  const clickVisible = selector => evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el?.getClientRects().length) throw Error('Theme control is hidden');
    el.click();
  })()`);
  const selectTheme = title => clickVisible('[aria-label="外观模式"] button[title="'+title+'"]');
  const openAccount = () => evaluate(`document.querySelector(${JSON.stringify(accountSummary)}).click()`);
  const key = async name => {
    const keyCode = { Tab: 9, Escape: 27 }[name];
    await send('Input.dispatchKeyEvent', { type: 'keyDown', key: name, code: name, windowsVirtualKeyCode: keyCode });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', key: name, code: name, windowsVirtualKeyCode: keyCode });
  };
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'dark' }] });
  await wait("document.querySelector('[aria-label=外观模式] button[aria-pressed=true] svg.lucide-monitor') && document.documentElement.dataset.theme==='dark'");
  assert.deepEqual(await evaluate("['.suite-topbar','.suite-brand'].map(selector=>document.querySelector(selector).getBoundingClientRect().height)"), [58, 58]);
  await openAccount();
  await wait("document.querySelector('.suite-account').open");
  await evaluate("document.querySelector('.suite-account > summary').focus()");
  await key('Tab');
  await wait("document.activeElement.textContent.includes('修改管理员密码')");
  await key('Escape');
  await wait("!document.querySelector('.suite-account').open && document.activeElement.matches('.suite-account > summary')");
  await openAccount();
  await evaluate("document.querySelector('.suite-page-heading h1').dispatchEvent(new PointerEvent('pointerdown', { bubbles:true }))");
  await wait("!document.querySelector('.suite-account').open");
  await openAccount();
  await go('#/lists', '域名分流');
  await wait("!document.querySelector('.suite-account').open && document.querySelector('textarea')?.value.includes('domain:example.com')");
  const baseline = await evaluate("document.querySelector('textarea').value");
  await change('textarea', baseline + '\n');
  await wait("!document.querySelector('.suite-file-toolbar .btn-primary')?.disabled");

  // Use the rendered theme colors, compositing translucent fills over their parent.
  const contrast = () => evaluate(`(() => {
    const channel = value => { const s = value / 255; return s <= .04045 ? s / 12.92 : ((s + .055) / 1.055) ** 2.4; };
    const luminance = color => color.slice(0, 3).reduce((sum, c, i) => sum + channel(c) * [.2126, .7152, .0722][i], 0);
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 1;
    const context = canvas.getContext('2d');
    function rgba(color) {
      context.clearRect(0, 0, 1, 1);
      context.fillStyle = color;
      context.fillRect(0, 0, 1, 1);
      return Array.from(context.getImageData(0, 0, 1, 1).data);
    }
    function background(element) {
      if (!element) return [255, 255, 255];
      const [r, g, b, opacity] = rgba(getComputedStyle(element).backgroundColor);
      if (opacity === 255) return [r, g, b];
      const alpha = opacity / 255;
      return background(element.parentElement).map((under, i) => [r, g, b][i] * alpha + under * (1 - alpha));
    }
    return ['.suite-file-toolbar .btn-primary', '.suite-list-tabs [aria-pressed=true]', '.suite-list-tabs [aria-pressed=false]',
      '.suite-editor-actions .btn-secondary', '.suite-nav a.is-active', '.suite-brand span',
      '.suite-sidebar-footer small', '.suite-page-heading h1', '.suite-file-toolbar small'].map(selector => {
      const element = document.querySelector(selector);
      const colors = [luminance(rgba(getComputedStyle(element).color)), luminance(background(element))].sort((a,b)=>a-b);
      return [selector, (colors[1] + .05) / (colors[0] + .05)];
    });
  })()`);
  const contrastResults = {};
  for (const [theme, icon] of [['light', 'sun'], ['dark', 'moon']]) {
    assert.equal(await evaluate(`!!document.querySelector(${JSON.stringify(themeButton)})`), false);
    await selectTheme(theme === 'light' ? '明亮' : '深色');
    await wait(`document.documentElement.dataset.theme===${JSON.stringify(theme)} && !!document.querySelector('[aria-label=外观模式] button[aria-pressed=true] svg.lucide-${icon}')`);
    contrastResults[theme] = Object.fromEntries(await contrast());
    for (const [selector, ratio] of Object.entries(contrastResults[theme])) {
      assert(ratio >= 4.5, `${theme} ${selector} contrast is ${ratio}`);
    }
    await screenshot('shell-' + theme + '.png');
  }
  await clickVisible('.suite-collapse');
  await clickVisible(themeButton);
  await wait("!!document.querySelector('button[aria-label^=主题] svg.lucide-monitor')");
  await clickVisible('.suite-collapse');
  await send('Emulation.setDeviceMetricsOverride', { width:390, height:844, deviceScaleFactor:1, mobile:false });
  await wait("!!document.querySelector('button[aria-label^=主题]')");
  for (const icon of ['sun','moon','monitor']) {
    await clickVisible(themeButton);
    await wait(`!!document.querySelector('button[aria-label^=主题] svg.lucide-${icon}')`);
  }
  await send('Emulation.setDeviceMetricsOverride', { width:1280, height:960, deviceScaleFactor:1, mobile:false });
  await wait("document.querySelector('[aria-label=外观模式] button[aria-pressed=true] svg.lucide-monitor') && document.documentElement.dataset.theme==='dark'");
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'light' }] });
  await wait("document.documentElement.dataset.theme==='light'");
  await change('textarea', baseline);
  await fs.writeFile(path.join(output, 'shell-contrast.json'), JSON.stringify(contrastResults, null, 2));

  await go('#/system?tab=status', '运行状态');
  await wait("document.body.textContent.includes('兼容模板处理建议') && document.body.textContent.includes('127.0.0.1:5304') && document.querySelector('.runtime-channels')?.textContent.includes('57.4%含过期复用 56.7%')");
  await go('#/system?tab=cache', '缓存与快照');
  await wait("document.body.textContent.includes('RDB 文件大小')");
  assert.equal(await evaluate("document.querySelectorAll('.shared-cache-metrics > div').length"), 6);
  const cacheText = await evaluate("document.querySelector('.suite-cache').textContent");
  for (const label of ['有效缓存命中率（含过期复用）57.4%', '新鲜内存命中率0.7%', '过期缓存复用5,669', '消息缓存', '记录集缓存', '修改数7,886']) {
    assert(cacheText.includes(label), label);
  }
  assert(!cacheText.includes('mem.cache.'));
  await screenshot('cache-ratios.png');
  assert(await evaluate("document.body.textContent.includes('90.0%') && document.body.textContent.includes('2.0 KiB')"));
  await evaluate("[...document.querySelectorAll('.suite-cache a')].find(a=>a.hash==='#/system?tab=status#compatibility-templates').click()");
  await wait("document.activeElement.id==='compatibility-templates'");
  await wait("document.querySelector('#compatibility-templates .is-warning')?.textContent.includes('6144')");
  assert(await evaluate("document.querySelector('#compatibility-templates .suite-log').textContent==='sudo lovestdns-labctl templates reset redis.conf'"));
  await evaluate("document.querySelector('#compatibility-templates summary').click()");
  await wait("document.querySelector('#compatibility-templates [data-kind=add]')?.innerText==='+ maxmemory 1572864000'");
  assert(await evaluate("document.querySelector('#compatibility-templates [data-kind=remove]').innerText==='- maxmemory {MEM4}'"));
  await click('复制', '#compatibility-templates');
  await wait("document.querySelector('#compatibility-templates .suite-copy-text').textContent.includes('已复制')");
  for (const width of [1280, 768, 375]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height:960, deviceScaleFactor:1, mobile:false });
    for (const theme of ['dark', 'light']) {
      await evaluate("document.documentElement.dataset.theme='" + theme + "'; document.querySelector('#compatibility-templates').scrollIntoView()");
      await assertFits('templates-' + width + '-' + theme);
      assert(await evaluate("[...document.querySelectorAll('#compatibility-templates, #compatibility-templates pre')].every(el=>el.scrollWidth<=el.clientWidth+1)"));
      await screenshot('templates-' + width + '-' + theme + '.png');
    }
  }
  await send('Emulation.setDeviceMetricsOverride', { width:1280, height:960, deviceScaleFactor:1, mobile:false });
  await wait("document.querySelectorAll('.suite-home-component').length===8");
  assert(await evaluate("!document.querySelector('.suite-home-auxiliary').open"));
  assert(await evaluate("!!document.querySelector('[aria-label=刷新状态] svg.lucide-refresh-cw')"));
  await control({ age: 24 });
  await evaluate("document.querySelector('[aria-label=暂停自动刷新]').click()");
  await evaluate("document.querySelector('[aria-label=刷新状态]').click()");
  await wait("document.querySelector('.suite-refresh-paused')?.textContent.includes('自动刷新已暂停')");
  const reads = () => evaluate("performance.getEntriesByType('resource').filter(r => new URL(r.name).pathname === '/api/v1/config/state').length");
  const beforeConfig = await reads();
  await go('#/config', '配置状态与应用');
  await wait(`performance.getEntriesByType('resource').filter(r => new URL(r.name).pathname === '/api/v1/config/state').length > ${beforeConfig}`);
  const afterConfig = await reads();
  await evaluate("document.querySelector('[aria-label=刷新配置版本]').click()");
  await wait(`performance.getEntriesByType('resource').filter(r => new URL(r.name).pathname === '/api/v1/config/state').length > ${afterConfig}`);
  await control({ age: 0 });
  await evaluate("document.querySelector('[aria-label=恢复自动刷新]').click()");
  await wait("!document.querySelector('.suite-refresh-paused')");

  await go('#/lists', '域名分流'); await wait("document.querySelector('textarea')?.value.includes('domain:example.com')");
  const originalList = await evaluate("document.querySelector('textarea').value");
  await click('可视化编辑'); await click('文本编辑');
  assert.equal(await evaluate("document.querySelector('textarea').value"), originalList);
  assert(await evaluate("[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='保存配置').disabled"));
  const largeList = Array.from({ length: 110 }, (_, index) => `domain:row-${index + 1}.example`).join('\n');
  await change('textarea', largeList);
  await click('可视化编辑');
  await wait("document.querySelectorAll('.domain-list-editor .domain-entry').length===50");
  await evaluate("document.querySelector('[title=下移此行]').focus(); document.activeElement.click()");
  await wait("document.activeElement.getAttribute('aria-label') === '下移第 2 行'");
  await evaluate("document.activeElement.click()");
  await wait("document.activeElement.getAttribute('aria-label') === '下移第 3 行'");
  await evaluate("const up = document.activeElement.parentElement.querySelector('[title=上移此行]'); up.focus(); up.click()");
  await wait("document.activeElement.getAttribute('aria-label') === '上移第 2 行'");
  await evaluate("document.activeElement.click()");
  await click('下一页', '[aria-label="域名列表分页"]');
  await wait("document.querySelector('.domain-entry-index')?.textContent==='51'");
  await click('下一页', '[aria-label="域名列表分页"]');
  assert.equal(await evaluate("document.querySelectorAll('.domain-list-editor .domain-entry').length"), 10);
  await click('文本编辑');
  assert.equal(await evaluate("document.querySelector('textarea').value"), largeList);
  await change('textarea', originalList + 'domain:draft.example\n');
  await go('#/ttl', 'TTL 规则'); await wait("document.querySelector('textarea')?.value.includes('example.com@@')");
  const ttl = await evaluate("document.querySelector('textarea').value");
  await click('可视化编辑'); await click('文本编辑'); assert.equal(await evaluate("document.querySelector('textarea').value"), ttl);
  await go('#/lists', '域名分流'); await wait("document.querySelector('textarea')?.value.includes('draft.example')");

  await go('#/advanced', '高级配置文件'); await wait("document.querySelector('textarea')?.value.includes('LOCAL_IP')");
  const yamlLoaded = "performance.getEntriesByType('resource').some(item => /\\/assets\\/browser-[^/]+\\.js$/.test(item.name))";
  assert.equal(await evaluate(yamlLoaded), false, 'The environment editor must not load the YAML parser');
  await click('可视化编辑'); await click('添加变量');
  const newVariable = await evaluate("document.querySelectorAll('input[aria-label$=名称]').length");
  await change(`[aria-label="变量 ${newVariable} 名称"]`, 'EXTRA_VALUE');
  await change(`[aria-label="变量 ${newVariable} 值"]`, 'kept');
  await click('文本编辑');
  assert((await evaluate("document.querySelector('textarea').value")).includes('EXTRA_VALUE="kept"'));
  const env = (await evaluate("document.querySelector('textarea').value")) + 'RULES_TTL="55"\n';
  await change('textarea', env);
  await go('#/env', '运行参数'); await wait("document.querySelector('#setting-RULES_TTL')?.value==='55'");
  await control({ expire: true }); await evaluate("document.querySelector('[aria-label=刷新状态]').click()");
  await wait("document.querySelector('.suite-reauth-dialog[open]')");
  assert.equal(await evaluate("document.querySelector('#setting-RULES_TTL')?.value"), '55');
  await change('.suite-reauth-dialog input[name=password]', 'synthetic-browser-password');
  await click('重新登录', '.suite-reauth-dialog');
  await wait("!document.querySelector('.suite-reauth-dialog[open]')");
  await wait("document.querySelector('#setting-RULES_TTL')?.value==='55'");
  await click('保存配置'); await wait("[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='保存配置')?.disabled");
  assert.equal(await read('custom_env.ini'), env);
  await change('#setting-RULES_TTL', '66'); await control({ external_change: true }); await click('保存配置');
  await wait("document.body.textContent.includes('已被其他页面或工具修改')");
  assert.equal(await evaluate("document.querySelector('#setting-RULES_TTL').value"), '66');
  assert.equal(await read('custom_env.ini'), 'VALUE="external"\n');

  await go('#/advanced?file=custom_mod.yaml', '高级配置文件'); await wait("document.querySelector('input[placeholder=\"a.com domain:b.com\"]')?.value==='nas.example'");
  assert(await evaluate(yamlLoaded), 'The custom-mod editor must load the YAML parser');
  // YAML node edits keep the existing comment instead of regenerating the file.
  await evaluate("document.querySelector('input[placeholder=\"a.com domain:b.com\"]').scrollIntoView()");
  await change('input[placeholder="a.com domain:b.com"]', 'changed.example');
  assert((await evaluate("document.querySelector('[aria-label=\"custom_mod.yaml 文件内容\"]').value")).includes('# preserve this comment'));
  await evaluate("[...document.querySelectorAll('.suite-file-tabs button')].find(button=>button.textContent.includes('custom_env.ini')).click()");
  await wait("document.querySelector('textarea')?.value.includes('RULES_TTL=\"66\"')");
  await wait("document.body.textContent.includes('磁盘文件已变化')");
  assert((await evaluate("document.querySelector('textarea').value")).includes('RULES_TTL="66"'));

  // Hold an already-committed save response across a route change and a newer
  // read/save. Releasing it must not roll the shared baseline back.
  await evaluate(`(()=>{const state={fetch:window.fetch,confirm:window.confirm,held:false};window.__saveOrder=state;window.confirm=()=>true;window.fetch=async(...args)=>{const response=await state.fetch.call(window,...args);if(!state.held&&String(args[0]).includes('/file/custom_env.ini')&&args[1]?.method==='PUT'){state.held=true;await new Promise(resolve=>state.release=resolve);state.released=true;}return response;};})()`);
  try {
    await go('#/env', '运行参数'); await wait("document.querySelector('#setting-RULES_TTL')?.value==='66'");
    await click('重新读取');
    await wait("document.querySelector('[aria-label=重新读取配置]')?.disabled===false&&[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='保存配置')?.disabled");
    assert.equal(await read('custom_env.ini'), 'VALUE="external"\n');
    await evaluate("document.querySelector('#setting-RULES_TTL').closest('.suite-setting').querySelector('input[type=checkbox]').click()");
    await wait("document.querySelector('#setting-RULES_TTL')?.disabled===false");
    await change('#setting-RULES_TTL', '55');
    await click('保存配置'); await wait('window.__saveOrder.release');
    await go('#/advanced', '高级配置文件');
    await go('#/env', '运行参数'); await wait("document.querySelector('#setting-RULES_TTL')?.value==='55'");
    await click('重新读取');
    await wait("document.querySelector('#setting-RULES_TTL')?.disabled===false&&[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='保存配置')?.disabled");
    await change('#setting-RULES_TTL', '66'); await click('保存配置');
    await wait("[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='保存配置')?.disabled");
    assert((await read('custom_env.ini')).includes('RULES_TTL="66"'));
    await evaluate('window.__saveOrder.release()'); await wait('window.__saveOrder.released'); await sleep(150);
    assert(await evaluate("[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='保存配置').disabled"), 'Late save response rolled back the shared baseline');
    await change('#setting-RULES_TTL', '77'); await click('保存配置');
    await wait("[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='保存配置')?.disabled");
    assert((await read('custom_env.ini')).includes('RULES_TTL="77"'));
    assert(!(await evaluate('document.body.textContent')).includes('已被其他页面或工具修改'));
  } finally {
    await evaluate('(()=>{const state=window.__saveOrder;state.release?.();window.fetch=state.fetch;window.confirm=state.confirm;delete window.__saveOrder;})()');
  }

  await go('#/system?component=updater', '组件日志'); await wait("document.querySelector('.suite-log')?.textContent.includes('synthetic updater')");
  assert.equal(await evaluate("document.querySelector('[aria-label=日志组件]').value"), 'updater');
  await change('.log-controls label:nth-child(2) select', 'warning');
  await wait("document.querySelectorAll('.suite-log-line').length===2 && !document.querySelector('.suite-log').textContent.includes('synthetic updater')");
  await change('.log-controls label:nth-child(2) select', 'all');
  await go('#/system?component=manager', '组件日志');
  await wait("document.querySelector('.suite-log')?.textContent.includes('synthetic manager')");
  assert.equal(await evaluate("document.querySelector('[aria-label=日志组件]').value"), 'manager');
  await evaluate('history.back()');
  await wait("document.querySelector('[aria-label=日志组件]')?.value==='updater'&&document.querySelector('.suite-log')?.textContent.includes('synthetic updater')");
  await evaluate("(()=>{const select=document.querySelector('[aria-label=日志组件]');select.value='manager';select.dispatchEvent(new Event('change',{bubbles:true}));})()");
  await wait("location.hash==='#/system?component=manager'&&document.querySelector('.suite-log')?.textContent.includes('synthetic manager')");
  await go('#/diagnostics?domain=example.com', '主动查询'); await click('开始查询'); await wait("document.querySelector('.suite-report-summary')");
  await click('开始查询');
  assert(await evaluate("document.querySelector('.suite-report-summary')!==null"));
  await wait("document.querySelector('.suite-report-heading')?.textContent.includes('本次')||![...document.querySelectorAll('button')].some(x=>x.textContent.includes('查询中'))");

  await send('Emulation.setDeviceMetricsOverride', { width: 375, height: 860, deviceScaleFactor: 1, mobile: false });
  for (const [tab, title] of [['status', '运行状态'], ['cache', '缓存与快照'], ['logs', '组件日志']]) {
    await go('#/system?tab=' + tab, title);
    for (const theme of ['dark', 'light']) {
      await evaluate("document.documentElement.dataset.theme='" + theme + "'");
      await assertFits(title + ' at 375px in ' + theme);
      await screenshot(tab + '-375-' + theme + '.png');
    }
  }
  for (const width of [390, 320]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 860, deviceScaleFactor: 1, mobile: false });
    await evaluate("document.querySelector('.suite-mobile-menu').click()");
    await wait("document.querySelector('.suite-sidebar').contains(document.activeElement)");
    await key('Escape');
    await wait("!document.querySelector('.suite-sidebar.is-open') && document.activeElement.matches('.suite-mobile-menu')");
    for (const [hash, title] of [['#/ttl', 'TTL 规则'], ['#/lists', '域名分流'], ['#/advanced', '高级配置文件'], ['#/env', '运行参数'], ['#/', '概览']]) {
      await go(hash, title);
      await assertFits(title + ' at ' + width);
      if (hash === '#/ttl') {
        await wait("document.querySelector('textarea')");
        assert(await evaluate("document.querySelector('textarea').getBoundingClientRect().top<800"), 'TTL editor is too far down');
      }
      if (hash !== '#/') {
        await wait("document.querySelector('.suite-file-toolbar button')");
        assert(await evaluate(`[...document.querySelectorAll('.suite-file-toolbar-actions :is(button, a)')].every(control => {
          const rect = control.getBoundingClientRect();
          return rect.height >= 44 && rect.width >= 44 && rect.right <= document.documentElement.clientWidth
            && Number.parseFloat(getComputedStyle(control).fontSize) >= 13;
        })`), 'Editor toolbar controls must fit, retain their text and meet the touch target at ' + width);
      }
      if (hash === '#/env') {
        assert(await evaluate("document.querySelector('[aria-label=重新读取配置]').textContent.trim()==='重新读取'"));
        await screenshot('settings-toolbar-' + width + '-light.png');
        await evaluate("document.documentElement.dataset.theme='dark'");
        await assertFits('dark settings toolbar at ' + width);
        await screenshot('settings-toolbar-' + width + '-dark.png');
        await evaluate("document.documentElement.dataset.theme='light'");
      }
      await screenshot(title + '-' + width + '-mobile.png');
    }
  }
  assert.equal(errors.length, 0, JSON.stringify(errors));
  console.log('PASS: theme and account menu, text contrast, editor and history round trips, draft and conflict handling, mobile toolbars at 390/320px, no runtime exceptions.');
  console.log('Screenshots: ' + output);
} catch (error) {
  if (evaluate) console.error(await evaluate('document.body.innerText').catch(() => fixtureLog));
  if (screenshot) await screenshot('failure.png').catch(() => {});
  throw error;
} finally { ws?.close(); chrome?.kill(); fixture.kill(); }
