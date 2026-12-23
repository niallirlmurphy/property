// Figures for page <title>/description, from the same baked page data the page
// shows (refreshed monthly), so search snippets carry a number worth clicking.
import type { TrendPoint } from "./types";

/** €520k, €1.25m */
export function shortEuro(n: number): string {
  if (n >= 1_000_000) return `€${(n / 1_000_000).toFixed(2).replace(/\.?0+$/, "")}m`;
  return `€${Math.round(n / 1000)}k`;
}

/**
 * The latest year with enough sales for a median worth quoting: at least
 * `minCount` sales and, so a January-only year isn't quoted, at least a quarter
 * of the year before's count.
 */
export function latestYearMedian(trends: TrendPoint[] | undefined, minCount = 20):
    { year: number; median: number; count: number } | null {
  if (!trends) return null;
  for (let i = trends.length - 1; i >= 0; i--) {
    const t = trends[i];
    const prev = trends[i - 1];
    if (t.median_price == null || t.count < minCount) continue;
    if (prev && t.count < prev.count / 4) continue;
    return { year: t.year, median: t.median_price, count: t.count };
  }
  return null;
}
