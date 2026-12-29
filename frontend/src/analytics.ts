// Google Analytics 4 events (gtag is loaded in index.html). Events say what a visitor
// did, never what they typed: no search text, addresses or Eircodes go into params.
// Vercel Web Analytics custom events need a paid plan, so GA4 is the only sink.

type Params = Record<string, string | number | boolean | undefined>;

declare global {
  interface Window { gtag?: (...args: unknown[]) => void }
}

export function track(name: string, params: Params = {}): void {
  if (typeof window === "undefined" || typeof window.gtag !== "function") return;
  window.gtag("event", name, { page_path: window.location.pathname, ...params });
}

// One document-level listener: any element with data-track="name" sends a cta_click
// with that name, and links to .gpx files send a file_download (GA4's automatic
// download tracking doesn't know the extension).
export function installClickTracking(): void {
  if (typeof document === "undefined") return;
  document.addEventListener("click", (e) => {
    const el = (e.target as Element | null)?.closest?.("[data-track], a[href$='.gpx']");
    if (!el) return;
    const cta = (el as HTMLElement).dataset.track;
    if (cta) track("cta_click", { cta });
    const href = el.getAttribute("href") ?? "";
    if (href.endsWith(".gpx")) track("file_download", { file_name: href.split("/").pop() });
  }, { capture: true });
}
