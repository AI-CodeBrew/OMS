"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import ordersService from "../../services/ordersService";
import Modal from "../shared/Modal";
import Button from "../shared/Button";

// Orders per request - each can take a few Shopify calls (~2 a second).
const BATCH_SIZE = 5;

function Value({ children, muted = false }) {
  const text = children === "" || children === null || children === undefined ? "(empty)" : children;
  return <span className={muted ? "text-slate-500 line-through" : "font-medium text-slate-900"}>{text}</span>;
}

function allTicked(orders) {
  const picked = {};
  orders.forEach((o) => {
    picked[o.id] = new Set(o.lines.map((l) => l.key));
  });
  return picked;
}

/**
 * Push to Shopify (Orders): every OMS edit and cancel not on Shopify yet
 * (backend integrations.shopify_order_push) - nothing goes by itself. All
 * lines start ticked; an unticked line stays in the list for later (user,
 * 2026-12-15). Each line is sent with the `rev` the list showed, so the
 * server refuses one that changed after the list loaded.
 */
export default function OrderShopifyPushModal({ open, onClose, onPushed }) {
  const [summary, setSummary] = useState(null);
  const [picked, setPicked] = useState({});
  const [loading, setLoading] = useState(false);
  const [pushing, setPushing] = useState(false);
  const [progress, setProgress] = useState({ done: 0, total: 0 });
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);

  const loadSummary = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await ordersService.shopifyPending();
      setSummary(data);
      setPicked(allTicked(data.orders || []));
    } catch (err) {
      setSummary(null);
      setError(err.message || "Failed to load the changes waiting for Shopify");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setResult(null);
    setProgress({ done: 0, total: 0 });
    loadSummary();
  }, [open, loadSummary]);

  const orders = useMemo(() => summary?.orders || [], [summary]);
  const tickedCount = useMemo(
    () => orders.reduce((n, o) => n + (picked[o.id]?.size || 0), 0),
    [orders, picked]
  );
  const lineCount = useMemo(() => orders.reduce((n, o) => n + o.lines.length, 0), [orders]);

  if (!open) return null;

  function toggleLine(orderId, key) {
    setPicked((prev) => {
      const next = new Set(prev[orderId] || []);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return { ...prev, [orderId]: next };
    });
  }

  function toggleOrder(order) {
    setPicked((prev) => {
      const all = (prev[order.id]?.size || 0) === order.lines.length;
      return { ...prev, [order.id]: all ? new Set() : new Set(order.lines.map((l) => l.key)) };
    });
  }

  function toggleEverything() {
    setPicked(tickedCount === lineCount ? {} : allTicked(orders));
  }

  async function onConfirm() {
    if (pushing || tickedCount === 0 || !summary?.connected) return;
    setPushing(true);
    setError("");
    setResult(null);
    const payload = orders
      .filter((o) => picked[o.id]?.size)
      .map((o) => ({
        id: o.id,
        lines: Object.fromEntries(o.lines.filter((l) => picked[o.id].has(l.key)).map((l) => [l.key, l.rev])),
      }));
    setProgress({ done: 0, total: payload.length });
    const results = [];
    let stopError = "";
    for (let i = 0; i < payload.length; i += BATCH_SIZE) {
      try {
        const data = await ordersService.pushToShopify(payload.slice(i, i + BATCH_SIZE));
        results.push(...(data.results || []));
      } catch (err) {
        // A connection error - stop here; the rest stay in the list.
        stopError = err.message || "Push failed";
        break;
      }
      setProgress({ done: Math.min(i + BATCH_SIZE, payload.length), total: payload.length });
    }
    const failed = results.filter((r) => !r.success);
    setResult({ pushed: results.length - failed.length, failed, notSent: payload.length - results.length });
    if (stopError) setError(stopError);
    setPushing(false);
    await onPushed?.();
    await loadSummary();
  }

  const footer = (
    <>
      <Button variant="secondary" onClick={onClose} disabled={pushing}>
        {result ? "Close" : "Cancel"}
      </Button>
      <Button
        onClick={onConfirm}
        loading={pushing}
        disabled={loading || tickedCount === 0 || !summary?.connected}
      >
        Push ticked{tickedCount ? ` (${tickedCount})` : ""}
      </Button>
    </>
  );

  return (
    <Modal
      open
      title="Push order changes to Shopify"
      onClose={pushing ? undefined : onClose}
      footer={footer}
      width="max-w-3xl"
    >
      {pushing ? (
        <p className="mb-3 rounded-md bg-brand-50 px-3 py-2 text-sm text-brand-800">
          Pushing to Shopify… {progress.done} of {progress.total} orders sent. Keep this window open.
        </p>
      ) : null}

      {result ? (
        <div
          className={`mb-3 rounded-md px-3 py-2 text-sm ${
            result.failed.length || result.notSent ? "bg-amber-50 text-amber-800" : "bg-green-50 text-green-700"
          }`}
        >
          <p>
            {result.pushed} order{result.pushed === 1 ? "" : "s"} updated on Shopify.
            {result.failed.length ? ` ${result.failed.length} had a problem - kept in the list.` : ""}
            {result.notSent ? ` ${result.notSent} not sent.` : ""}
          </p>
          {result.failed.length ? (
            <ul className="mt-1 list-disc pl-5">
              {result.failed.map((r) => (
                <li key={r.id}>
                  <strong>{r.order_number || r.id}</strong>
                  {r.pushed?.length ? ` (sent: ${r.pushed.join(", ")})` : ""}: {r.errors.join("; ")}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {error ? <p className="mb-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p> : null}

      {loading && !summary ? (
        <p className="py-6 text-center text-sm text-slate-500">Loading changes…</p>
      ) : summary && orders.length === 0 ? (
        <p className="py-6 text-center text-sm text-slate-500">
          Nothing waiting — every edit and cancel made here is on Shopify.
        </p>
      ) : summary ? (
        <>
          {!result ? (
            <p className="mb-3 text-sm text-slate-500">
              Edits and cancels made in OMS wait here until you push them. Untick anything you don&apos;t
              want to send now — it stays in this list for later. Customers aren&apos;t emailed; a cancel
              puts the items back in stock on Shopify and refunds nothing.
            </p>
          ) : null}
          {!summary.connected ? (
            <p className="mb-3 rounded-md bg-red-50 px-3 py-2 text-xs text-red-700">
              This store isn&apos;t connected to Shopify, so nothing can be pushed right now.
            </p>
          ) : !summary.live ? (
            <p className="mb-3 rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-800">
              Couldn&apos;t read the orders from Shopify, so Shopify&apos;s side isn&apos;t shown. Pushing
              still works if Shopify accepts it. {summary.live_error}
            </p>
          ) : null}
          <div className="mb-2 flex items-center justify-between text-xs text-slate-500">
            <span>
              {orders.length} order{orders.length === 1 ? "" : "s"}
              {summary.total > orders.length ? ` shown of ${summary.total} waiting (newest first)` : ""} ·{" "}
              {tickedCount} of {lineCount} changes ticked
            </span>
            <button
              type="button"
              onClick={toggleEverything}
              disabled={pushing}
              className="font-medium text-brand-700 hover:underline"
            >
              {tickedCount === lineCount ? "Untick all" : "Tick all"}
            </button>
          </div>
          <ul className="divide-y divide-surface-border rounded-lg border border-surface-border">
            {orders.map((o) => {
              const mine = picked[o.id] || new Set();
              return (
                <li key={o.id} className="px-3 py-2.5">
                  <label className="flex cursor-pointer flex-wrap items-baseline justify-between gap-2">
                    <span className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                      <input
                        type="checkbox"
                        checked={mine.size === o.lines.length}
                        ref={(el) => {
                          if (el) el.indeterminate = mine.size > 0 && mine.size < o.lines.length;
                        }}
                        onChange={() => toggleOrder(o)}
                        disabled={pushing}
                      />
                      {o.order_number}
                      {o.customer_name ? (
                        <span className="font-normal text-slate-500">· {o.customer_name}</span>
                      ) : null}
                    </span>
                    <span className="text-xs text-slate-500">{o.status_label}</span>
                  </label>
                  <ul className="mt-1 space-y-0.5 pl-6">
                    {o.lines.map((line) => (
                      <li key={line.key} className="text-sm text-slate-600">
                        <label className="flex cursor-pointer items-start gap-2">
                          <input
                            type="checkbox"
                            className="mt-1"
                            checked={mine.has(line.key)}
                            onChange={() => toggleLine(o.id, line.key)}
                            disabled={pushing}
                          />
                          <span>
                            <span className="font-medium text-slate-700">{line.label}:</span>{" "}
                            {line.shopify !== null && line.shopify !== undefined ? (
                              <>
                                Shopify <Value muted>{line.shopify}</Value> →{" "}
                              </>
                            ) : null}
                            <Value>{line.oms}</Value>
                          </span>
                        </label>
                      </li>
                    ))}
                  </ul>
                  {o.error ? <p className="mt-1 pl-6 text-xs text-red-600">Last attempt failed: {o.error}</p> : null}
                  {o.note ? <p className="mt-1 pl-6 text-xs text-amber-700">{o.note}</p> : null}
                </li>
              );
            })}
          </ul>
        </>
      ) : null}
    </Modal>
  );
}
