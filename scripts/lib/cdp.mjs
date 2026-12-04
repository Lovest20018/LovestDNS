export const python = process.env.LOVESTDNS_TEST_PYTHON || process.env.PYTHON || 'python';
export const chromeBin = process.env.LOVESTDNS_TEST_CHROME || process.env.CHROME_BIN ||
  (process.platform === 'win32' ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'google-chrome');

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
