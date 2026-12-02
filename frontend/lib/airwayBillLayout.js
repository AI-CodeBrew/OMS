// How many PostEx / Leopards airway bills (one per order) go on one A4
// sheet of the download (user, 2026-12-02) - 2 or 4, like BarqRaftar's
// labels. Before this the packers set "4 pages per sheet" in the printer
// each time. The backend cuts each bill out of the courier's PDF and lays
// them out (integrations/pdf_layout.py). It is remembered in this browser,
// so the printing computer keeps its choice. 1 = the courier's own layout.

const KEY = "oms.airwayBillsPerPage";
const EVENT = "oms:airway-bills-per-page";

export const PER_PAGE_CHOICES = [1, 2, 4];

export function getAirwayBillsPerPage() {
  try {
    const value = Number(window.localStorage.getItem(KEY));
    return PER_PAGE_CHOICES.includes(value) ? value : 1;
  } catch {
    return 1;
  }
}

export function setAirwayBillsPerPage(value) {
  try {
    window.localStorage.setItem(KEY, String(value));
  } catch {
    // Private window / blocked storage: the choice just isn't kept.
  }
  // Every picker on screen shows the new choice.
  window.dispatchEvent(new CustomEvent(EVENT, { detail: value }));
}

// Calls `listener(value)` whenever the choice changes. Returns the unsubscribe.
export function onAirwayBillsPerPageChange(listener) {
  const handler = (e) => listener(e.detail);
  window.addEventListener(EVENT, handler);
  return () => window.removeEventListener(EVENT, handler);
}
