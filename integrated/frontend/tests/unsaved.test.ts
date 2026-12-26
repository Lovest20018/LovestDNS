import assert from 'node:assert/strict';
import test from 'node:test';
import { clearFileDrafts, rememberFileDraft } from '../src/fileDrafts.ts';
import { stubImports } from './support.ts';

const effects: (() => void)[] = [];
Object.defineProperty(globalThis, 'lovestdnsTestEffect', { value: (effect: () => () => void) => effects.push(effect()) });
stubImports(new URL('../src/unsaved.ts', import.meta.url), {
  react: 'export const useEffect = globalThis.lovestdnsTestEffect;',
});
const unsaved = await import('../src/unsaved.ts');
type Listener = (event: { preventDefault(): void; returnValue: string }) => void;

test('shares a single beforeunload listener and removes it with the last editor', t => {
  const registered = new Map<string, Listener>();
  let additions = 0;
  let removals = 0;
  let confirms = 0;
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    addEventListener: (type: string, listener: Listener) => {
      assert.equal(registered.has(type), false);
      registered.set(type, listener);
      additions++;
    },
    removeEventListener: (type: string, listener: unknown) => {
      assert.equal(registered.get(type), listener);
      registered.delete(type);
      removals++;
    },
    confirm: () => { confirms++; return false; },
  } });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else Reflect.deleteProperty(globalThis, 'window');
    clearFileDrafts();
  });
  const attemptUnload = () => {
    let prevented = false;
    const event = { preventDefault: () => { prevented = true; }, returnValue: 'unchanged' };
    registered.get('beforeunload')!(event);
    return { prevented, returnValue: event.returnValue };
  };

  unsaved.useUnsavedChanges(false);
  assert.equal(unsaved.confirmDiscard(), true);
  assert.deepEqual(attemptUnload(), { prevented: false, returnValue: 'unchanged' });
  unsaved.useUnsavedChanges(true);
  assert.equal(additions, 1);
  assert.equal(unsaved.confirmDiscard(), false);
  assert.equal(confirms, 1);
  assert.deepEqual(attemptUnload(), { prevented: true, returnValue: '' });
  effects.pop()!();
  assert.equal(removals, 0);
  assert.equal(unsaved.hasUnsavedChanges(), false);
  rememberFileDraft('rules.txt', { content: 'draft', baseline: 'saved', revision: 'a', loaded: true });
  assert.deepEqual(attemptUnload(), { prevented: true, returnValue: '' });
  effects.pop()!();
  assert.equal(registered.size, 0);
  assert.equal(removals, 1);
  unsaved.useUnsavedChanges(false);
  effects.pop()!();
  assert.equal(additions, 2);
  assert.equal(removals, 2);
});
