import { useId, useLayoutEffect, useRef, useState } from 'react';
import { Eye, EyeOff, LockKeyhole } from 'lucide-react';
import { Checkbox } from './ui/Switch';
import { browserAuth, errorText } from '../suiteApi';
import type { BrowserSession } from '../suiteApi';

interface Props {
  onAuthenticated: (value: BrowserSession) => void;
  onDismiss: () => void;
}

export default function ReauthDialog({ onAuthenticated, onDismiss }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const titleId = useId();
  const passwordId = useId();
  const [password, setPassword] = useState('');
  const [remember, setRemember] = useState(false);
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState('');

  useLayoutEffect(() => {
    const node = ref.current;
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (node && !node.open) {
      node.showModal();
      node.scrollTop = 0;
    }
    inputRef.current?.focus({ preventScroll: true });
    return () => {
      if (node?.open) node.close();
      const restoreFocus = () => {
        if (trigger?.isConnected && trigger.offsetParent !== null) {
          trigger.focus({ preventScroll: true });
          if (document.activeElement === trigger) return;
        }
        const fallback = document.querySelector<HTMLElement>('.suite-page-heading, main h1, main h2, main');
        if (fallback) {
          if (!fallback.hasAttribute('tabindex')) fallback.setAttribute('tabindex', '-1');
          fallback.focus({ preventScroll: true });
        }
      };
      restoreFocus();
      queueMicrotask(() => {
        if (!document.activeElement || document.activeElement === document.body) restoreFocus();
      });
    };
  }, []);

  const dismiss = () => {
    if (busy) return;
    setPassword('');
    setVisible(false);
    setFailure('');
    onDismiss();
  };

  const submit = async () => {
    if (busy || !password) return;
    setBusy(true);
    setFailure('');
    try {
      const value = await browserAuth('login', { password, remember });
      setPassword('');
      setVisible(false);
      onAuthenticated(value);
    } catch (e) {
      setFailure(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return <dialog ref={ref} className="ui-dialog suite-reauth-dialog" aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); dismiss(); }}>
    <form className="suite-reauth-form" onSubmit={event => { event.preventDefault(); void submit(); }}>
      <header className="ui-dialog-header">
        <div className="suite-reauth-head">
          <span className="suite-login-symbol"><LockKeyhole size={18} /></span>
          <h2 id={titleId}>重新登录</h2>
        </div>
      </header>
      <p className="suite-note">会话已失效。重新验证管理员密码后，当前页面与非敏感草稿将继续保留。</p>
      <div className="suite-field">
        <label htmlFor={passwordId}>管理员密码</label>
        <div className="suite-password-input">
          <input ref={inputRef} id={passwordId} className="form-input" name="password" type={visible ? 'text' : 'password'}
            autoComplete="current-password" required maxLength={256} value={password}
            onChange={event => setPassword(event.target.value)} disabled={busy} />
          <button type="button" onClick={() => setVisible(!visible)} aria-label={visible ? '隐藏密码' : '显示密码'}>
            {visible ? <EyeOff size={17} /> : <Eye size={17} />}
          </button>
        </div>
      </div>
      <Checkbox className="suite-login-remember" label="记住登录状态（7 天）" checked={remember}
        onChange={event => setRemember(event.target.checked)} disabled={busy} />
      {failure && <div className="suite-login-error" role="alert">{failure}</div>}
      <div className="ui-dialog-footer">
        <button type="button" className="btn btn-secondary" disabled={busy} onClick={dismiss}>返回查看草稿</button>
        <button type="submit" className="btn btn-primary" disabled={busy || !password}>{busy ? '正在验证…' : '重新登录'}</button>
      </div>
    </form>
  </dialog>;
}
