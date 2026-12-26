import { useSyncExternalStore } from 'react';
import {
  dismissProgressTask, dismissToast, getFeedbackSnapshot, pauseProgressTask, pauseToast,
  resumeProgressTask, resumeToast, stopProgressTask, subscribeFeedback,
} from '../feedback';

export default function FeedbackLayer() {
  const { toasts, tasks } = useSyncExternalStore(subscribeFeedback, getFeedbackSnapshot, getFeedbackSnapshot);
  if (!toasts.length && !tasks.length) return null;
  return <div className="ui-feedback-layer">
    <div className="ui-toast-stack">
      {toasts.map(item => (
        <div key={item.id} className="ui-toast" data-tone={item.tone} role="status" aria-live="polite"
          onPointerEnter={() => pauseToast(item.id, 'hover')} onPointerLeave={() => resumeToast(item.id, 'hover')}
          onFocus={() => pauseToast(item.id, 'focus')} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) resumeToast(item.id, 'focus'); }}>
          <span className="ui-toast-message">{item.text}</span>
          {item.count > 1 && <span className="ui-toast-count">×{item.count}</span>}
          <button type="button" className="ui-toast-close" aria-label="关闭提示" onClick={() => dismissToast(item.id)}>×</button>
        </div>
      ))}
    </div>
    <div className="ui-progress-stack">
      {tasks.map(task => {
        const isSummary = task.phase !== 'running';
        const percent = task.total > 0 ? Math.min(100, Math.max(0, (task.completed / task.total) * 100)) : 0;
        return (
          <div key={task.id} className={`ui-progress-task${isSummary ? ' is-summary' : ''}`} data-state={task.phase} data-tone={task.tone} role="status" aria-live="polite"
            onPointerEnter={() => pauseProgressTask(task.id, 'hover')} onPointerLeave={() => resumeProgressTask(task.id, 'hover')}
            onFocus={() => pauseProgressTask(task.id, 'focus')} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) resumeProgressTask(task.id, 'focus'); }}>
            <div className="ui-progress-head">
              <span className="ui-progress-title">{task.title}</span>
              {!isSummary && task.cancellable && <button type="button" className="btn btn-ghost ui-progress-stop" disabled={task.stopping}
                aria-label={`停止${task.title}`} onClick={() => stopProgressTask(task.id)}>{task.stopping ? '正在停止…' : '停止'}</button>}
              {isSummary && <button type="button" className="btn btn-ghost ui-progress-dismiss" aria-label="关闭进度"
                onClick={() => dismissProgressTask(task.id)}>×</button>}
            </div>
            <div className="ui-progress-body" aria-hidden={isSummary || undefined}>
              <div className="ui-progress-track" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)}>
                <span className="ui-progress-fill" style={{ width: `${percent.toFixed(1)}%` }} />
              </div>
              <div className="ui-progress-meta">
                <span>{task.completed}/{task.total}</span>
                {(task.failed > 0 || task.timedOut > 0) && <span className="ui-progress-issues">
                  {task.failed > 0 && <span data-issue="failed">失败 {task.failed}</span>}
                  {task.timedOut > 0 && <span data-issue="timedOut">超时 {task.timedOut}</span>}
                </span>}
              </div>
            </div>
            {isSummary && <p className="ui-progress-summary">{task.summary}</p>}
          </div>
        );
      })}
    </div>
  </div>;
}
