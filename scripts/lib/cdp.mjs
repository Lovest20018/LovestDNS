export const python = process.env.LOVESTDNS_TEST_PYTHON || process.env.PYTHON || 'python';
export const chromeBin = process.env.LOVESTDNS_TEST_CHROME || process.env.CHROME_BIN ||
  (process.platform === 'win32' ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'google-chrome');

// CDP acknowledges navigation before the old execution context is gone.
// Subscribe first so even cached reloads finish before the next evaluation.
export async function loadPage(ws, send, url) {
  let listener, timer;
  const loaded = new Promise((resolve, reject) => {
    listener = ({ data }) => {
      if (JSON.parse(data).method === 'Page.loadEventFired') resolve();
    };
    ws.addEventListener('message', listener);
    timer = setTimeout(() => reject(Error('Page load timed out')), 10000);
  });
  try {
    await Promise.all([url ? send('Page.navigate', { url }) : send('Page.reload'), loaded]);
    await send('Page.bringToFront');
  } finally {
    clearTimeout(timer);
    ws.removeEventListener('message', listener);
  }
}

export function chromeArgs(userDataDir, extra = []) {
  const args = ['--headless=new', '--disable-gpu'];
  if (process.platform === 'linux') {
    args.push('--no-sandbox', '--disable-dev-shm-usage');
  } else {
    args.push('--in-process-gpu');
  }
  return [
    ...args,
    '--no-proxy-server',
    '--no-first-run',
    '--no-default-browser-check',
    ...extra,
    '--remote-debugging-port=0',
    '--user-data-dir=' + userDataDir,
    'about:blank',
  ];
}
