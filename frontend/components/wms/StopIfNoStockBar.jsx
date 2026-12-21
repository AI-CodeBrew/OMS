"use client";

// IMS > Inventory: the "Stop If No Stock" switch (user, 2026-12-19 - backend
// wms.services.stops_without_stock). On: an order without enough stock isn't
// booked with a courier. Off: it's booked and the stock goes into minus. One
// switch per inventory - stores sharing it share the switch.

import { useEffect, useState } from "react";
import Switch from "../shared/Switch";
import wmsService from "../../services/wmsService";

export default function StopIfNoStockBar({ canWrite }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let alive = true;
    wmsService
      .stopWithoutStock()
      .then((res) => alive && setData(res))
      .catch((err) => alive && setError(err.message || "Failed to load Stop If No Stock"));
    return () => {
      alive = false;
    };
  }, []);

  const stores = data?.stores || [];

  async function onChange(enabled) {
    if (
      enabled &&
      !window.confirm(
        "Stop orders when there is no stock?\n\n" +
          "An order without enough stock will not be booked with a courier. It stays in Approved, tagged " +
          "Stock Not Available, until you add the stock." +
          (stores.length ? `\n\nThis applies to every store using this inventory: ${stores.join(", ")}.` : ""),
      )
    ) {
      return;
    }
    setSaving(true);
    setError("");
    try {
      setData(await wmsService.setStopWithoutStock(enabled));
    } catch (err) {
      setError(err.message || "Could not change Stop If No Stock");
    } finally {
      setSaving(false);
    }
  }

  if (!data) {
    return error ? <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p> : null;
  }

  return (
    <div className="mt-3 rounded-lg border border-surface-border bg-white px-3 py-2.5">
      <div className="flex items-center gap-3">
        <Switch
          checked={data.enabled}
          disabled={!canWrite || saving}
          label="Stop If No Stock"
          onChange={onChange}
        />
        <div className="min-w-0">
          <p className="text-sm font-semibold text-slate-900">
            Stop If No Stock: {data.enabled ? "On" : "Off"}
          </p>
          <p className="mt-0.5 text-xs text-slate-500">
            {data.enabled
              ? "An order without enough stock is not booked with a courier - it stays in Approved."
              : "Orders are booked even without stock - the stock goes into minus."}
            {stores.length ? ` Applies to ${stores.join(", ")}.` : ""}
          </p>
        </div>
      </div>
      {error ? <p className="mt-2 rounded-md bg-red-50 px-3 py-1.5 text-xs text-red-700">{error}</p> : null}
    </div>
  );
}
