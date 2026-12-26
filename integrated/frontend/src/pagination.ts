export const LIST_PAGE_SIZE = 50;

export function pageWindow(total: number, requestedPage: number, size = LIST_PAGE_SIZE) {
  const pages = Math.max(1, Math.ceil(total / size));
  const page = Math.max(1, Math.min(requestedPage, pages));
  const start = (page - 1) * size;
  return { page, pages, start, end: Math.min(total, start + size) };
}
