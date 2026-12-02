"use client";

import { useEffect, useState } from "react";
import {
  PER_PAGE_CHOICES,
  getAirwayBillsPerPage,
  onAirwayBillsPerPageChange,
  setAirwayBillsPerPage,
} from "../../lib/airwayBillLayout";

// 1 = the courier's own PDF (PostEx puts 3 bills on a page, Leopards 1).
const LABELS = { 1: "Courier's layout", 2: "2 per page", 4: "4 per page" };

// "Airway bills: Courier's layout / 2 / 4 per page" - PostEx and Leopards
// airway bill downloads only (lib/airwayBillLayout.js): exactly that many
// bills (orders) on each A4 sheet, like BarqRaftar's labels. The choice is
// kept in this browser and every Print Airway Bill uses it.
export default function AirwayBillsPerPage({ className = "" }) {
  // 1 on the server render; the saved choice is read after mount.
  const [value, setValue] = useState(1);

  useEffect(() => {
    setValue(getAirwayBillsPerPage());
    return onAirwayBillsPerPageChange(setValue);
  }, []);

  return (
    <label
      className={`inline-flex items-center gap-2 text-xs text-slate-500 ${className}`}
      title="PostEx and Leopards airway bills: how many orders' bills on each A4 sheet. Print at Actual size."
    >
      Airway bills
      <select
        value={value}
        onChange={(e) => setAirwayBillsPerPage(Number(e.target.value))}
        className="rounded-md border border-surface-border bg-white px-2 py-1 text-xs text-slate-700 outline-none focus:border-brand-500"
      >
        {PER_PAGE_CHOICES.map((n) => (
          <option key={n} value={n}>
            {LABELS[n]}
          </option>
        ))}
      </select>
    </label>
  );
}
