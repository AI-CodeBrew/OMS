"use client";

// A customer's delivery ratio (backend oms.customers): delivered ÷
// (delivered + returned) over every store - an order on its way back counts
// as returned. Red under LOW (even one returned order, 0%), amber up to
// GOOD, green from GOOD on, grey "New" with no finished order yet.
export const LOW_RATIO = 30;
export const GOOD_RATIO = 70;

const TONES = {
  low: "border-red-200 bg-red-50 text-red-700",
  mid: "border-amber-200 bg-amber-50 text-amber-800",
  good: "border-green-200 bg-green-50 text-green-700",
  new: "border-slate-200 bg-slate-50 text-slate-500",
};

export function ratioTone(stats, low = LOW_RATIO, good = GOOD_RATIO) {
  if (!stats || stats.ratio === null || stats.ratio === undefined) return "new";
  if (stats.low) return "low";
  return stats.ratio >= good ? "good" : stats.ratio >= low ? "mid" : "low";
}

// "4 orders in all stores: 1 delivered, 3 returned, ..." - the pill's tooltip.
export function ratioSummary(stats) {
  if (!stats) return "";
  const parts = [`${stats.delivered} delivered`, `${stats.returned} returned`];
  if (stats.cancelled) parts.push(`${stats.cancelled} cancelled`);
  if (stats.in_progress) parts.push(`${stats.in_progress} in progress`);
  return `${stats.orders} order${stats.orders === 1 ? "" : "s"} in all stores: ${parts.join(", ")}`;
}

// compact: just "25%" (tables); otherwise "Delivery 25% · 1/4".
export default function RatioPill({ stats, compact = false, className = "", low, good, title }) {
  const tone = ratioTone(stats, low, good);
  const finished = stats ? stats.delivered + stats.returned : 0;
  const text =
    tone === "new"
      ? "New"
      : compact
        ? `${stats.ratio}%`
        : `Delivery ${stats.ratio}% · ${stats.delivered}/${finished}`;
  return (
    <span
      className={`inline-flex items-center whitespace-nowrap rounded-full border px-2 py-0.5 text-xs font-semibold ${TONES[tone]} ${className}`}
      title={title || ratioSummary(stats) || "No delivered or returned order yet"}
    >
      {text}
    </span>
  );
}
