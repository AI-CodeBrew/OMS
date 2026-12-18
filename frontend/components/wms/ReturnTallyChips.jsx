"use client";

// The Returns desk's running summary as blue number chips (lib/returnTally):
// Scanned · Good · Damaged · Problems, plus Counting / Not counted / repeats
// when there are any. `dark`: on the phone's black scanning screen.
export default function ReturnTallyChips({ summary, dark = false, className = "" }) {
  if (!summary || !summary.scanned) return null;
  const chips = [
    { label: "Scanned", value: summary.scanned, tone: "blue" },
    { label: "Good", value: summary.good, tone: "green" },
    { label: "Damaged", value: summary.damaged, tone: "amber" },
    { label: "Problems", value: summary.problem, tone: "red" },
  ];
  if (summary.counting) chips.push({ label: "Counting", value: summary.counting, tone: "blue" });
  if (summary.not_counted) chips.push({ label: "Not counted", value: summary.not_counted, tone: "slate" });
  const tones = dark
    ? {
        blue: "bg-blue-500/20 text-blue-200",
        green: "bg-emerald-500/20 text-emerald-200",
        amber: "bg-amber-500/20 text-amber-200",
        red: "bg-red-500/20 text-red-200",
        slate: "bg-white/10 text-white/80",
      }
    : {
        blue: "bg-blue-50 text-blue-700",
        green: "bg-emerald-50 text-emerald-700",
        amber: "bg-amber-50 text-amber-700",
        red: "bg-red-50 text-red-700",
        slate: "bg-slate-100 text-slate-600",
      };
  return (
    <div className={`flex flex-wrap items-center gap-1.5 ${className}`}>
      {chips.map((c) => (
        <span key={c.label} className={`rounded-full px-2.5 py-1 text-xs font-medium ${tones[c.tone]}`}>
          <span className="font-semibold tabular-nums">{c.value}</span> {c.label}
        </span>
      ))}
      {summary.repeats ? (
        <span className={`text-[11px] ${dark ? "text-white/60" : "text-slate-500"}`}>
          {summary.repeats} repeat scan{summary.repeats === 1 ? "" : "s"} not counted
        </span>
      ) : null}
    </div>
  );
}

// The end-of-session summary: the chips, and every problem parcel with why.
export function ReturnTallySummary({ summary, dark = false }) {
  if (!summary) return null;
  if (!summary.scanned) {
    return <p className={`text-sm ${dark ? "text-white/80" : "text-slate-600"}`}>Nothing was scanned.</p>;
  }
  return (
    <div className="space-y-3">
      <ReturnTallyChips summary={summary} dark={dark} />
      {summary.problems.length ? (
        <div className={`max-h-48 overflow-y-auto rounded-md px-3 py-2 text-xs ${dark ? "bg-red-500/10 text-red-100" : "bg-red-50 text-red-700"}`}>
          {summary.problems.map((p, i) => (
            <div key={`${p.label}-${i}`}>
              <span className="font-semibold">{p.label}</span>
              {p.reason ? ` - ${p.reason === "not_found" ? "No matching order" : p.reason}` : ""}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
