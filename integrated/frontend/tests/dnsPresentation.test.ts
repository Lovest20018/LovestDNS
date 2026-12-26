import assert from 'node:assert/strict';
import test from 'node:test';
import { captureResult, elapsedLabel, diagnosticResult, recordLabel, responseLabel } from '../src/dnsPresentation.ts';
import { ApiError, displayError, errorText } from '../src/suiteApi.ts';

test('capture describes observed answers without inferring requested type or filter intent', () => {
  const event = { outcome: 'response_observed', rcode: 'NOERROR', answer_count: 1, truncated: false } as const;
  assert.equal(captureResult(event).label, '已返回记录');
  assert.equal(captureResult({ ...event, answer_count: 0 }).label, '无记录（空应答）');
  const policy = { ...event, answer_count: 0, resolution: { route: 'local_policy' } } as const;
  assert.equal(captureResult(policy).label, '策略空应答');
  assert.equal(captureResult({ ...policy, rcode: 'SERVFAIL' }).label, '解析失败');
  assert.equal(captureResult({ ...policy, truncated: true }).label, '应答不完整');
  assert.equal(captureResult({ ...event, answer_count: null }).tone, 'neutral');
  assert.equal(captureResult({ ...event, truncated: true }).label, '应答不完整');
  assert.equal(captureResult({ ...event, outcome: 'no_response_observed' }).label, '未采集到应答');
  for (const rcode of ['NOERROR', 'NXDOMAIN', 'REFUSED']) {
    assert.equal(captureResult({ ...event, rcode, filter: { action: 'block', revision: '1' } }).label, '本地拦截');
  }
});

test('elapsed times use consistent precision without rounding tiny values to zero', () => {
  assert.deepEqual([null, 0, .001, .01, .076, 1, 14.292, 100, 181.18].map(elapsedLabel),
    ['—', '0 ms', '<0.01 ms', '0.01 ms', '0.08 ms', '1.0 ms', '14.3 ms', '100.0 ms', '181.2 ms']);
});

test('diagnostics require positive evidence and highlight incomplete or failed probes', () => {
  const empty = { available: false, rcode: 'NOERROR' };
  assert.equal(diagnosticResult(empty).tone, 'warning');
  assert.equal(diagnosticResult({ ...empty, status: 'no_records' }).label, '未取得目标记录');
  assert.equal(diagnosticResult({ ...empty, available: true, status: 'ok' }).tone, 'good');
  assert.equal(diagnosticResult({ ...empty, available: true, truncated: true }).tone, 'warning');
  for (const status of ['timeout', 'network_error', 'invalid_response'] as const) {
    assert.equal(diagnosticResult({ ...empty, status }).tone, 'error');
  }
  assert.equal(diagnosticResult({ ...empty, rcode: 'BADVERS' }).tone, 'error');
});

test('details preserve wire codes, unknown values and request identifiers', () => {
  assert.equal(responseLabel('NOERROR'), '无错误（NOERROR）');
  assert.equal(recordLabel('PTR'), '反向解析（PTR）');
  assert.match(responseLabel('RCODE11'), /RCODE11/);
  assert.match(recordLabel('TYPE42'), /TYPE42/);
  assert.equal(displayError('Unsupported record type: X'), '不支持此记录类型：X');
  assert.equal(displayError('other error'), 'other error');
  assert.equal(errorText(new ApiError('File not found', 404, 'abc')), '文件不存在 · 请求 abc');
});
