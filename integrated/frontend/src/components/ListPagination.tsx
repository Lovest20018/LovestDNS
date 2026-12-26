import type { pageWindow } from '../pagination';

export default function ListPagination({ window, onPage, label }: {
  window: ReturnType<typeof pageWindow>; onPage: (page: number) => void; label: string;
}) {
  const { page, pages } = window;
  if (pages <= 1) return null;
  return <nav className="suite-button-row suite-list-pagination" aria-label={label}>
    <button type="button" className="btn btn-secondary btn-sm" disabled={page === 1} onClick={() => onPage(page - 1)}>上一页</button>
    <span role="status" className="suite-note">第 {page} / {pages} 页</span>
    <button type="button" className="btn btn-secondary btn-sm" disabled={page === pages} onClick={() => onPage(page + 1)}>下一页</button>
  </nav>;
}
