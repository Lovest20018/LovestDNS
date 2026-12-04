/** Reuse the previous value when a JSON API returns the same payload. */
export function reuseIfEqual<T>(previous: T, next: T): T {
  return JSON.stringify(previous) === JSON.stringify(next) ? previous : next;
}
