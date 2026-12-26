// Reproducible browser regression against loopback-only synthetic state.
// Build first. Override LOVESTDNS_TEST_PYTHON or LOVESTDNS_TEST_CHROME as needed.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { chromeArgs, chromeBin, loadPage, python } from './lib/cdp.mjs';

const root = process.cwd();
const output = path.join(root, '.build', `console-navigation-${Date.now()}`);
await fs.mkdir(output, { recursive: true });
const fixture = spawn(python, ['scripts/console-navigation-fixture.py', '--root', output], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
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
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++nextId;
    const timer = setTimeout(() => { pending.delete(id); reject(new Error(`Browser command timed out: ${method}`)); }, 10000);
    pending.set(id, { resolve: (result) => { clearTimeout(timer); resolve(result); }, reject: (error) => { clearTimeout(timer); reject(error); } });
    ws.send(JSON.stringify({ id, method, params }));
  });
  evaluate = async (expression) => { const result = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }); if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text); return result.result.value; };
  const wait = async (expression) => { for (let i = 0; i < 120; i++) { if (await evaluate(`Boolean(${expression})`)) return; await sleep(100); } throw new Error('Timed out: ' + expression); };
  const click = async (text, scope = 'body') => { for (let i = 0; i < 120; i++) { if (await evaluate(`(()=>{const button=[...document.querySelectorAll(${JSON.stringify(`${scope} button`)})].find(x=>x.textContent.trim()===${JSON.stringify(text)});if(!button||button.matches(':disabled'))return false;button.click();return true;})()`)) return; await sleep(100); } throw new Error('Missing enabled button: ' + text); };
  const change = async (selector, value) => evaluate(`(()=>{const input=document.querySelector(${JSON.stringify(selector)});if(!input)throw Error('Missing input');Object.getOwnPropertyDescriptor(input.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype,'value').set.call(input,${JSON.stringify(value)});input.dispatchEvent(new Event('input',{bubbles:true}));})()`);
  const go = async (hash, title) => { await evaluate(`location.hash=${JSON.stringify(hash)}`); await wait(`document.querySelector('.suite-breadcrumb strong')?.textContent===${JSON.stringify(title)} || document.querySelector('.suite-page-heading h1')?.textContent===${JSON.stringify(title)}`); await wait("!document.querySelector('.suite-content')?.textContent.includes('正在加载页面…')"); await sleep(120); };
  screenshot = async (name) => { const result = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }); await fs.writeFile(path.join(output, name), Buffer.from(result.data, 'base64')); };
  const assertFits = async (label) => assert(await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth'), label + ' overflows horizontally');
  await send('Page.enable'); await send('Runtime.enable');
  await loadPage(ws, send, origin);
  await send('Page.bringToFront');
  await wait("document.activeElement?.matches('input[name=password]')");
  assert(await evaluate(`(() => {
    const input = document.querySelector('input[name=password]');
    const label = input.labels[0];
    const toggle = document.querySelector('.suite-password-input button');
    return input.id && input.autocomplete === 'current-password' && label?.htmlFor === input.id
      && label.textContent.trim() === '管理员密码' && !toggle.closest('label') && toggle.type === 'button';
  })()`), 'Password label should be associated with only the password field');
  assert.equal(await evaluate("document.querySelector('.suite-login-card h1').textContent"), '登录 DNS 管理面板');
  assert.equal(await evaluate("document.querySelector('.suite-login-footer code').textContent"), 'sudo lovestdnsctl password');

  const press = async (key, windowsVirtualKeyCode, text = '') => {
    const params = { key, code: key, windowsVirtualKeyCode };
    await send('Input.dispatchKeyEvent', { type: 'keyDown', ...params, text });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', ...params });
  };
  const focusRing = () => evaluate(`(() => {
    const style = getComputedStyle(document.activeElement);
    return { color: style.outlineColor, style: style.outlineStyle, width: style.outlineWidth, offset: style.outlineOffset };
  })()`);
  const contrast = (foreground, background) => {
    const luminance = (color) => color.match(/[\d.]+/g).slice(0, 3).map((channel) => {
      const value = Number(channel) / 255;
      return value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4;
    }).reduce((sum, channel, index) => sum + channel * [.2126, .7152, .0722][index], 0);
    const [low, high] = [luminance(foreground), luminance(background)].sort((a, b) => a - b);
    return (high + .05) / (low + .05);
  };
  const viewports = [[1440, 900], [1280, 720], [768, 1024], [390, 844], [667, 375], [360, 640]];
  for (const theme of ['light', 'dark']) {
    await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: theme }] });
    await wait(`document.documentElement.dataset.theme === '${theme}'`);
    await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 720, deviceScaleFactor: 1, mobile: false });
    await evaluate("document.querySelector('input[name=password]').focus()");
    await press('Tab', 9);
    await wait("document.activeElement.matches('.suite-password-input button[aria-label=显示密码]:focus-visible')");
    const toggleRing = await focusRing();
    await press('Enter', 13, '\r');
    await wait("document.activeElement.getAttribute('aria-label') === '隐藏密码' && document.querySelector('input[name=password]').type === 'text'");
    await press('Enter', 13, '\r');
    await wait("document.activeElement.getAttribute('aria-label') === '显示密码' && document.querySelector('input[name=password]').type === 'password'");
    await press('Tab', 9);
    await wait("document.activeElement.matches('.suite-login-remember input:checked:focus-visible')");
    const rememberRing = await focusRing();
    await screenshot(`login-focus-${theme}.png`);
    await press('Tab', 9);
    await wait("document.activeElement.matches('.suite-login-submit:focus-visible')");
    assert.deepEqual(rememberRing, toggleRing, `${theme} password toggle and checkbox focus rings should match`);
    assert.deepEqual(rememberRing, await focusRing(), `${theme} submit and checkbox focus rings should match`);
    assert.equal(rememberRing.style, 'solid');
    assert.equal(rememberRing.width, '2px');
    assert(Number.parseFloat(rememberRing.offset) >= 2);
    assert.match(rememberRing.color, /^rgb\(/, `${theme} checkbox focus ring should be opaque`);

    const colors = await evaluate(`(() => {
      const style = (selector) => getComputedStyle(document.querySelector(selector));
      const card = style('.suite-login-card').backgroundColor;
      const password = style('input[name=password]');
      const submit = style('.suite-login-submit');
      return { card, pairs: {
        heading: [style('.suite-login-card h1').color, card],
        description: [style('.suite-login-card > p').color, card],
        passwordLabel: [style('.suite-field > label').color, card],
        passwordText: [password.color, password.backgroundColor],
        passwordBorder: [password.borderColor, card],
        toggle: [style('.suite-password-input button').color, password.backgroundColor],
        rememberLabel: [style('.suite-login-remember').color, card],
        rememberChecked: [style('.suite-login-remember input').accentColor, card],
        submitText: [submit.color, submit.backgroundColor],
        submitFill: [submit.backgroundColor, card],
        resetHint: [style('.suite-login-footer').color, style('.suite-login').backgroundColor],
      } };
    })()`);
    assert(contrast(rememberRing.color, colors.card) >= 3, `${theme} checkbox focus ring contrast`);
    for (const [part, pair] of Object.entries(colors.pairs)) {
      const ratio = contrast(...pair);
      assert(ratio >= 4.5, `${theme} login ${part} contrast is ${ratio.toFixed(2)}`);
    }

    for (const [width, height] of viewports) {
      await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: width <= 768 });
      const viewport = `${width}x${height} ${theme}`;
      await assertFits(`Login at ${viewport}`);
      const layout = await evaluate(`(() => {
        const label = document.querySelector('.suite-login-remember');
        const row = label.getBoundingClientRect();
        const box = label.control.getBoundingClientRect();
        return { labelHeight: row.height, checkboxSize: [box.width, box.height], pageHeight: document.documentElement.scrollHeight,
          touchX: box.left + box.width / 2, touchTop: row.top + 3, touchBottom: row.bottom - 3 };
      })()`);
      assert(layout.pageHeight <= height, `Login should fit vertically at ${viewport}: ${layout.pageHeight}px`);
      assert(layout.labelHeight >= 44, `Remember login touch target at ${viewport}`);
      assert(layout.checkboxSize.every((size) => size >= 16 && size <= 18), `Remember login checkbox size at ${viewport}`);
      if (width === 360) {
        await send('Emulation.setTouchEmulationEnabled', { enabled: true });
        for (const [y, checked] of [[layout.touchTop, false], [layout.touchBottom, true]]) {
          await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: layout.touchX, y }] });
          await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
          await wait(`document.querySelector('.suite-login-remember input').checked === ${checked}`);
          if (!checked) {
            const border = await evaluate("getComputedStyle(document.querySelector('.suite-login-remember input')).borderColor");
            assert(contrast(border, colors.card) >= 4.5, `${theme} unchecked checkbox border contrast`);
          }
        }
        await send('Emulation.setTouchEmulationEnabled', { enabled: false });
      }
      if (width === 390 || width === 667) await screenshot(`login-${width}x${height}-${theme}.png`);
    }
  }
  await send('Emulation.setEmulatedMedia', { features: [] });
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 960, deviceScaleFactor: 1, mobile: false });
  console.log('PASS: login semantics, keyboard focus, contrast, touch targets and layout across six viewports in light and dark mode');
  await evaluate("localStorage.removeItem('lovestdns-theme'); localStorage.setItem('paopaodns-theme','light'); localStorage.setItem('paopaodns-token','retired-fixture')");
  const previousLoginPage = await evaluate('performance.timeOrigin');
  await loadPage(ws, send);
  await wait(`performance.timeOrigin !== ${previousLoginPage}`);
  await wait("localStorage.getItem('lovestdns-theme') === 'light' && !localStorage.getItem('paopaodns-theme') && !localStorage.getItem('paopaodns-token')");
  const login = async () => { await wait("document.querySelector('input[name=password]')"); await change('input[name=password]', 'synthetic-browser-password'); await evaluate("document.querySelector('.suite-login-submit').click()"); await wait("document.querySelector('.suite-page-heading')"); };
  await login();
  await evaluate('window.confirm = () => true');
  const nav = async (text, scope = '.suite-nav') => {
    await wait(`[...document.querySelectorAll(${JSON.stringify(scope + ' a')})].some(link => link.textContent.trim() === ${JSON.stringify(text)})`);
    await evaluate(`[...document.querySelectorAll(${JSON.stringify(scope + ' a')})].find(link => link.textContent.trim() === ${JSON.stringify(text)}).click()`);
  };
  const selected = async (scope, text) => wait(`document.querySelector(${JSON.stringify(scope + ' a[aria-current=page]')})?.textContent.trim() === ${JSON.stringify(text)}`);
  const assertSidebarAlignment = async () => {
    const positions = await evaluate(`Array.from(document.querySelectorAll('.suite-nav a'), (link) => {
      const label = link.querySelector('span');
      return { name: label.textContent, text: label.getBoundingClientRect().left, icon: link.querySelector('svg').getBoundingClientRect().left };
    })`);
    assert.equal(new Set(positions.map(item => item.text)).size, 1, `Sidebar labels should align: ${JSON.stringify(positions)}`);
    assert.equal(new Set(positions.map(item => item.icon)).size, 1, 'Sidebar icons should align');
  };
  const configNav = '[aria-label="解析配置分区"]';
  const tabMetrics = () => evaluate(`[...document.querySelectorAll('.suite-page-tabs > *')].map(item => {
    const range = document.createRange();
    range.selectNodeContents(item);
    const {top, height} = item.getBoundingClientRect();
    const style = getComputedStyle(item);
    return { label: item.textContent, top, height, lines: new Set([...range.getClientRects()].map(rect => rect.top)).size,
      active: item.matches('[aria-current=page], [aria-pressed=true]'), style: [style.color, style.borderBottomColor, style.fontWeight] };
  })`);
  const settingsNav = '[aria-label="系统设置分区"]';
  const settingsLinks = () => evaluate(`Array.from(document.querySelectorAll(${JSON.stringify(settingsNav + ' a')}), (link) => link.textContent)`);
  const assertCompactDetails = async (selector) => {
    const measured = await evaluate(`(() => {
      const list = document.querySelector(${JSON.stringify(selector)});
      const fontSizes = (query) => [...new Set([...list.querySelectorAll(query)].map(node => getComputedStyle(node).fontSize))];
      const weights = [...new Set([...list.querySelectorAll('dd')].map(node => getComputedStyle(node).fontWeight))];
      return { labels: fontSizes('dt'), values: fontSizes('dd'), weights };
    })()`);
    assert.deepEqual(measured, { labels: ['12px'], values: ['13px'], weights: ['500'] }, `${selector} should use compact metadata typography`);
  };
  const back = async (expected) => {
    await evaluate('history.back()');
    await wait(`location.hash === ${JSON.stringify(expected)}`);
  };
  const routingBreadcrumb = async (label) => {
    const expected = JSON.stringify(label);
    await wait(`document.querySelector('.suite-breadcrumb strong')?.textContent === ${expected} &&
      document.querySelector('.suite-list-tabs button[aria-pressed="true"]')?.textContent === ${expected}`);
    assert.equal(await evaluate("document.querySelector('.suite-breadcrumb > span')?.textContent"), '域名分流');
  };

  await wait("document.querySelectorAll('.suite-nav a').length===7");
  assert.deepEqual(await evaluate("[...document.querySelectorAll('.suite-nav a')].map(link=>link.querySelector('span').textContent)"),
    ['概览', '查询与诊断', '广告过滤', '域名分流', '解析配置', '维护', '系统设置']);
  await nav('域名分流');
  await wait("document.querySelector('textarea')?.value.includes('domain:example.com')");
  await routingBreadcrumb('DNSCrypt');
  await assertSidebarAlignment();
  await screenshot('sidebar-desktop.png');
  await click('强制转发');
  await wait("location.hash.includes('force_forward_list.txt')");
  await routingBreadcrumb('强制转发');
  await wait("document.querySelector('textarea') && !document.querySelector('textarea').disabled");
  await change('textarea', 'domain:unsaved-navigation.example\n');
  await click('可视化编辑');
  await nav('自定义转发', '.suite-local-links');
  await wait("document.activeElement.id==='settings-custom_forward'");
  assert(await evaluate("document.activeElement.getBoundingClientRect().top >= document.querySelector('.suite-file-toolbar').getBoundingClientRect().bottom"),
    'A setting reached from the list editor must be visible below the sticky toolbar');
  await back('#/lists?file=force_forward_list.txt');
  await routingBreadcrumb('强制转发');
  await wait("[...document.querySelectorAll('button')].some(button=>button.textContent==='可视化编辑' && button.classList.contains('active'))");
  await wait("[...document.querySelectorAll('input')].some(input=>input.value==='unsaved-navigation.example')");
  await nav('概览');
  await wait("document.querySelector('.suite-page-heading h1')?.textContent === '概览'");
  await nav('域名分流');
  await wait("location.hash === '#/lists?file=force_forward_list.txt'");
  await routingBreadcrumb('强制转发');
  await click('强制递归', '.suite-list-tabs');
  await wait("location.hash === '#/lists?file=force_recurse_list.txt'");
  await routingBreadcrumb('强制递归');
  await go('#/lists?file=custom_cn_mark.txt', '域名分流');
  await routingBreadcrumb('自定义 CN 域名标记');
  await screenshot('routing-breadcrumb-desktop.png');
  await click('BT Tracker 列表', '.suite-list-tabs');
  await routingBreadcrumb('BT Tracker 列表');
  await back('#/lists?file=custom_cn_mark.txt');
  await routingBreadcrumb('自定义 CN 域名标记');
  await go('#/lists?file=unknown.txt&context=fixture', '域名分流');
  await wait("location.hash === '#/lists?file=custom_cn_mark.txt&context=fixture'");
  await routingBreadcrumb('自定义 CN 域名标记');

  await nav('解析配置');
  await wait("document.querySelector('#settings-search')");
  await selected(configNav, '运行参数');
  await go('#/env', '运行参数');
  await go('#/ttl', 'TTL 规则');
  await wait("document.querySelector('textarea')?.value.includes('example.com@@')");
  await click('可视化编辑');
  await change('[aria-label="规则 1 记录值"]', '');
  await click('保存配置');
  await wait("document.body.textContent.includes('需要有效的 IP 地址或 CNAME')");
  await change('[aria-label="规则 1 记录值"]', 'alias.example');
  await nav('查看此文件历史', '.suite-file-toolbar');
  await selected('[aria-label="维护分区"]', '配置历史');
  await wait("document.querySelector('[aria-label=历史配置文件]')?.value==='force_ttl_rules.txt'");
  await back('#/ttl');
  await go('#/deploy', '服务信息');
  await selected(settingsNav, '服务信息');
  await go('#/settings', '服务信息');
  await nav('查看主机命令', '.suite-notice');
  await wait("document.activeElement.id==='host-commands'");

  await go('#/status', '运行状态');
  await selected('[aria-label="维护分区"]', '运行状态');
  await wait("document.querySelector('details.suite-home-component dd')");
  await evaluate("document.querySelector('details.suite-home-component').open = true");
  await assertCompactDetails('.suite-home-component[open] dl');
  await nav('缓存与快照', '[aria-label="维护分区"]');
  await selected('[aria-label="维护分区"]', '缓存与快照');
  await back('#/status');
  await go('#/cache', '缓存与快照');
  await selected('[aria-label="维护分区"]', '缓存与快照');
  await wait("document.querySelector('.suite-cache')?.textContent.includes('持久共享缓存') && document.querySelector('.cache-layers')?.textContent.includes('境外转发缓存')");
  await go('#/system?tab=tasks', '运行状态');
  await wait("document.activeElement.id==='maintenance-tasks'");
  assert(await evaluate("parseFloat(getComputedStyle(document.activeElement).scrollMarginTop) >= document.querySelector('.suite-topbar').getBoundingClientRect().height"));
  await go('#/', '概览');
  await nav('updater', '.suite-notice');
  await selected('[aria-label="维护分区"]', '组件日志');
  await wait("document.querySelector('.suite-log')?.textContent.includes('synthetic updater diagnostic')");
  await back('#/');

  await go('#/diagnostics?tab=query&domain=example.com', '主动查询');
  const draftSelector = '[aria-label="查询域名"]';
  await change(draftSelector, 'draft.example');
  await wait(`document.querySelector(${JSON.stringify(draftSelector)})?.value==='draft.example'`);
  assert.equal(await evaluate('location.hash'), '#/diagnostics?tab=query&domain=example.com');
  await go('#/diagnostics?tab=query&domain=linked.example&record=TXT', '主动查询');
  await wait(`document.querySelector(${JSON.stringify(draftSelector)})?.value==='linked.example'`);
  await change(draftSelector, 'submitted.example');
  assert.equal(await evaluate('location.hash'), '#/diagnostics?tab=query&domain=linked.example&record=TXT');
  await change('[aria-label="DNS 服务"]', '192.0.2.5');
  await change('[aria-label="DNS 端口"]', '5300');
  await evaluate(`document.querySelector('[aria-label="DNS 传输"]').value='tcp'; document.querySelector('[aria-label="DNS 传输"]').dispatchEvent(new Event('change',{bubbles:true}))`);
  await click('开始查询');
  await wait("document.querySelector('.suite-report-heading')");
  const submittedQuery = '#/diagnostics?tab=query&domain=submitted.example&record=TXT';
  assert.equal(await evaluate('location.hash'), submittedQuery);
  assert.equal(await evaluate("document.querySelector('.suite-result h3')?.textContent"), 'submitted.example');
  await evaluate(`window.__dnsFetch = window.fetch;
    window.fetch = async (...args) => {
      const response = await window.__dnsFetch(...args);
      if (args[0] === '/api/v1/dns-test') {
        window.__dnsSignal = args[1].signal;
        await new Promise(resolve => { window.__releaseDns = resolve; });
      }
      return response;
    }`);
  await click('开始查询');
  await wait('!!window.__releaseDns');
  await nav('链路对照', '[aria-label="查询与诊断分区"]');
  await wait('window.__dnsSignal.aborted');
  await evaluate("window.fetch = window.__dnsFetch; window.__releaseDns()");
  assert.equal(await evaluate("document.querySelector('.suite-report-heading')"), null);
  await go('#/settings?tab=service', '服务信息');
  assert.deepEqual(await settingsLinks(), ['服务信息', '软件更新', '来源设备']);
  assert(!await evaluate("document.body.textContent.includes('外部接入')"));
  await go('#/diagnostics?tab=query', '主动查询');
  assert(!await evaluate("document.body.textContent.includes('网关观测')"));

  await go('#/system?tab=updates', '软件更新');
  await wait("location.hash==='#/settings?tab=updates'");
  await wait("document.querySelector('.suite-update-notes')?.textContent.includes('Synthetic browser fixture')");
  await wait("document.querySelector('.suite-software-versions')?.textContent.includes('仅正式版')");
  assert(await evaluate("document.querySelector('.suite-software-versions').textContent.includes('0.2.2')"));
  assert(await evaluate("document.body.textContent.includes('当前版本高于所选通道的最新版本') && !document.querySelector('.suite-update-actions')"));
  await screenshot('update-older-release-1280-light.png');
  await evaluate("document.querySelector('.suite-update-network-panel').open=true");
  await wait("document.querySelector('.suite-update-network-panel select')?.value==='stable'");
  assert.equal(await evaluate("getComputedStyle(document.querySelector('.suite-update-network-panel select')).appearance"), 'auto');
  await evaluate("const select=document.querySelector('.suite-update-network-panel select');select.value='preview';select.dispatchEvent(new Event('change',{bubbles:true}))");
  await evaluate("const mode=document.querySelectorAll('.suite-update-network-panel select')[1];mode.value='socks5';mode.dispatchEvent(new Event('change',{bubbles:true}))");
  await wait("document.querySelector('.suite-update-proxy-fields input')");
  await change('.suite-update-proxy-fields input[placeholder]', '192.0.2.10');
  await change('.suite-update-proxy-fields input[type=number]', '1080');
  await click('保存并检查更新');
  await wait("document.body?.textContent.includes('已提交版本检查')");
  const updateSettings = await (await fetch(origin + '/fixture/navigation-state')).json();
  assert.deepEqual(updateSettings.network, { channel: 'preview', mode: 'socks5', host: '192.0.2.10', port: 1080 });
  await nav('广告过滤');
  await wait("document.querySelector('.suite-page-heading h1')?.textContent==='广告过滤' && document.querySelector('.suite-breadcrumb strong')?.textContent==='拦截记录'");
  assert.equal((await (await fetch(origin + '/fixture/navigation-state')).json()).filter_refreshes, 0);
  await back('#/settings?tab=updates');

  await send('Emulation.setDeviceMetricsOverride', { width: 2560, height: 1000, deviceScaleFactor: 1, mobile: false });
  let workspaceLeft, wideTabStyle;
  for (const [route, title, file] of [
    ['#/', '概览', 'overview'],
    ['#/lists?file=force_dnscrypt_list.txt', '域名分流', 'routing'],
    ['#/diagnostics?tab=compare', '链路对照', 'diagnostics'],
    ['#/filter', '拦截记录', 'filtering'],
    ['#/system?tab=status', '运行状态', 'maintenance'],
    ['#/settings?tab=runtime', '运行参数', 'config'],
    ['#/settings?tab=service', '服务信息', 'settings'],
  ]) {
    await go(route, title);
    const frame = await evaluate(`(() => {
      const bounds = (selector) => document.querySelector(selector).getBoundingClientRect();
      const main = bounds('.suite-main');
      const content = bounds('.suite-content');
      return {
        left: content.left - main.left,
        right: main.right - content.right,
        heading: bounds('.suite-page-heading h1').left - bounds('.suite-breadcrumb').left,
      };
    })()`);
    assert.deepEqual(frame, { left: 0, right: 0, heading: 0 }, `${title} should fill the workspace and align with the breadcrumb`);
    const geometry = await evaluate(`(() => {
      const box = document.querySelector('.suite-content-inner').getBoundingClientRect();
      const left = selector => document.querySelector(selector).getBoundingClientRect().left;
      return { left: box.left, width: box.width, heading: left('h1'), breadcrumb: left('.suite-breadcrumb'),
        tabs: document.querySelector('.suite-page-tabs')?.getBoundingClientRect().left ?? box.left };
    })()`);
    if (file !== 'overview') {
      const tabs = await tabMetrics();
      assert(tabs.length && tabs.every(t => t.lines === 1));
      const active = tabs.find(t => t.active);
      assert(active);
      wideTabStyle ??= active.style;
      assert.deepEqual(active.style, wideTabStyle);
    }
    workspaceLeft ??= geometry.left;
    assert.deepEqual(geometry, {left: workspaceLeft, width: 1480, heading: workspaceLeft, breadcrumb: workspaceLeft, tabs: workspaceLeft});
    await assertFits(`${title} at 2560px`);
    await screenshot(`wide-${file}.png`);
  }

  for (const width of [1360, 1024, 1023, 901, 900, 390, 320]) {
    await send('Emulation.setDeviceMetricsOverride', { width, height: 900, deviceScaleFactor: 1, mobile: false });
    for (const theme of ['light', 'dark']) {
      await evaluate(`document.documentElement.dataset.theme=${JSON.stringify(theme)}`);
      await go('#/system?tab=status', '运行状态');
      assert.equal(await evaluate("!!document.querySelector('[aria-label=打开导航]').getClientRects().length"), width <= 900);
      if (width <= 900) {
        await evaluate("document.querySelector('[aria-label=打开导航]').click()");
        await wait("document.querySelector('.suite-sidebar.is-open')?.getBoundingClientRect().left === 0");
        await wait("document.activeElement.matches('.suite-mobile-close') && document.querySelector('.suite-main').inert");
        if (width === 900) {
          await press('Escape', 27);
          await wait("document.activeElement.matches('[aria-label=打开导航]') && !document.querySelector('.suite-main').inert");
          await evaluate("document.activeElement.click()");
          await wait("document.activeElement.matches('.suite-mobile-close')");
        }
        await assertSidebarAlignment();
        if (width === 390 && theme === 'dark') await screenshot('sidebar-mobile-dark.png');
      }
      await nav('解析配置');
      await selected(configNav, '运行参数');
      if (width <= 900) await wait("document.activeElement.matches('.suite-page-heading h1') && document.querySelector('.suite-sidebar').getBoundingClientRect().right <= 0");
      let activeStyle;
      for (const [scope, labels] of [
        [configNav, ['运行参数', '配置状态与应用', 'TTL 规则', '高级配置文件']],
        ['[aria-label="维护分区"]', ['运行状态', '组件日志', '缓存与快照', '配置历史']],
        [settingsNav, ['服务信息', '软件更新', '来源设备']],
      ]) {
        if (scope.includes('维护分区')) await go('#/system', '运行状态');
        if (scope === settingsNav) await go('#/settings?tab=service', '服务信息');
        const tabs = await tabMetrics();
        const style = tabs.find(item => item.active).style;
        activeStyle ??= style;
        assert.deepEqual(style, activeStyle);
        assert(tabs.every(t => t.lines === 1));
        assert.deepEqual(tabs.map(t => t.label), labels);
        assert(tabs.every(t => t.top === tabs[0].top && t.height >= 44));
        assert(!await evaluate("!!document.querySelector('.suite-settings-nav, .suite-settings-shell')"));
        await assertFits(`${scope} ${width} ${theme}`);
      }
      await screenshot(`settings-${width}-${theme}.png`);
    }
  }

  await go('#/lists?file=custom_cn_mark.txt', '域名分流');
  await routingBreadcrumb('自定义 CN 域名标记');
  await assertFits('domain routing at 320px');
  await screenshot('routing-breadcrumb-320.png');
  await go('#/settings?tab=service', '服务信息');
  assert.equal(errors.length, 0, JSON.stringify(errors));
  console.log('PASS: aligned sidebar, list breadcrumbs, grouped settings navigation, aliases, editor and task returns, native settings, release channel, full-width pages, mobile and themes');
  console.log('Screenshots: ' + output);
} catch (error) {
  if (evaluate) console.error(await evaluate('location.hash + "\\n" + document.body.innerText').catch(() => fixtureLog));
  if (screenshot) await screenshot('failure.png').catch(() => {});
  throw error;
} finally { ws?.close(); chrome?.kill(); fixture.kill(); }
