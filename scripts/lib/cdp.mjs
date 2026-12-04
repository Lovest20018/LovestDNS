export const python = process.env.LOVESTDNS_TEST_PYTHON || process.env.PYTHON || 'python';
export const chromeBin = process.env.LOVESTDNS_TEST_CHROME || process.env.CHROME_BIN ||
  (process.platform === 'win32' ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'google-chrome');
