"use client";

import { useEffect, useId, useRef, useState } from "react";
import { CameraViewport, CheckIcon, CloseIcon, CrossIcon, useBarcodeCamera, useBeeper } from "./barcodeCamera";
import ReturnBreakdownModal from "./ReturnBreakdownModal";
import { describeScanOutcome, notATrackingNumber, SCAN_DESKS } from "../../lib/scanDesks";
import { REPEAT_MESSAGE, useReturnTally } from "../../lib/returnTally";
import ReturnTallyChips, { ReturnTallySummary } from "./ReturnTallyChips";

const MIN_CODE_LENGTH = 3;
// The camera re-reads a barcode on every frame it's in view, so the same code
// only counts again once it has been out of view this long - holding a parcel
// still must not send it twice.
const SAME_CODE_GAP_MS = 2000;
// Kept on this phone only, newest first - enough for a long shift, bounded so
// an all-day session can't grow without limit.
const HISTORY_LIMIT = 500;

function newEntryId() {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function vibrate(pattern) {
  try {
    navigator.vibrate?.(pattern);
  } catch {
    // Not every phone can - iPhones don't.
  }
}

/**
 * The phone's scanning screen - camera, a box to type a code the camera can't
 * read, the latest result and everything scanned so far - and the flow behind
 * it. One screen and one flow for both ways a phone scans (user, 2026-12-11):
 * a phone paired with the laptop by its QR code (app/scan/page.jsx, calls
 * carry the session token) and a phone logged in itself (CameraScanner, calls
 * go under its login).
 *
 * A parcel the desk counts (its phoneCount - the Returns desk) opens its count
 * here. Confirm closes the count at once and the receive runs in the
 * background, so the next parcel can be scanned meanwhile; its row in the
 * list shows how it went. Other desks take one parcel at a time, each answer
 * shown as it comes.
 *
 * desk: { id, title, field } - id a lib/scanDesks.js key ("" until known).
 * linked: false holds every scan (a paired phone whose token isn't confirmed yet).
 * calls: { scan(deskId, code), receive(orderNumber, breakdown, orderId) } -
 *   each a promise of the API's answer.
 * onReport(deskId, entry): every result as it settles - a receive's under
 *   "returns". With lateReports, also one that settles after this closed.
 * onCallError(err): true when the error ended the session (paired phone) -
 *   the caller then shows why, and nothing more is shown for it here.
 * onClose: the ✕.
 * subtitle / statusMessage: the paired phone's laptop state - under the title,
 *   and in place of "Point the camera…".
 */
export default function PhoneScanner({
  desk,
  linked = true,
  calls,
  onReport,
  onCallError,
  onClose,
  subtitle = "",
  statusMessage = "",
  muted = false,
  lateReports = false,
}) {
  // Colons stripped - safe for getElementById and the camera's CSS selector.
  const elementId = `phone-scan-camera-${useId().replace(/:/g, "")}`;
  // The result card under the camera: { tone, title, message }.
  const [card, setCard] = useState(null);
  // The returned parcel being counted here: { orderNumber, orderId, lines }.
  // Scanning waits until it's confirmed or cancelled.
  const [counting, setCounting] = useState(null);
  // Every code scanned or typed here and how it went: { id, code, title, tone:
  // "pending" | "success" | "error" | "info", message, manual, at, retry }
  // (retry: what its Retry button sends again - see showOutcome).
  const [history, setHistory] = useState([]);
  const [manualCode, setManualCode] = useState("");
  const manualInputRef = useRef(null);
  // The Returns desk's running summary (lib/returnTally) - blue chips while
  // scanning, and the whole summary when ✕ is pressed.
  const tally = useReturnTally();
  const [summaryOpen, setSummaryOpen] = useState(false);

  const beep = useBeeper(muted);
  const deskRef = useRef(desk);
  deskRef.current = desk;
  const linkedRef = useRef(linked);
  linkedRef.current = linked;
  // The caller's latest - an answer can arrive several renders after its call.
  const propsRef = useRef(null);
  propsRef.current = { calls, onReport, onCallError, lateReports };
  const countingRef = useRef(counting);
  countingRef.current = counting;
  // { entryId } while a scan is in flight - one at a time, so a parcel held
  // in view can't be sent twice.
  const pendingRef = useRef(null);
  // The history row of the parcel being counted (see `counting`).
  const countEntryRef = useRef(null);
  // Returns confirmed here and still being recorded in the background:
  // order number -> its history row. Scanning one of them again mustn't open
  // a second count - its lookup can't see the first receive yet.
  const receivingRef = useRef(new Map());
  // The history row the result card is currently about, so a background
  // receive finishing late doesn't replace a newer parcel's card.
  const cardEntryRef = useRef(null);
  const lastCodeRef = useRef({ code: "", at: 0 });
  // Bumped when this screen closes, so an answer still in flight is dropped
  // instead of shown.
  const runRef = useRef(0);

  useEffect(
    () => () => {
      runRef.current += 1;
    },
    []
  );

  function updateEntry(id, patch) {
    if (!id) return;
    setHistory((list) => list.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)));
  }

  function report(deskId, entry) {
    propsRef.current.onReport?.(deskId, entry);
  }

  // An answer that came after this screen closed - nothing left to show it
  // on, but with lateReports the caller still hears of it.
  function reportAfterClose(deskId, entry) {
    if (propsRef.current.lateReports) report(deskId, entry);
  }

  function endedSession(err) {
    return Boolean(propsRef.current.onCallError?.(err));
  }

  function showCard(entryId, nextCard) {
    cardEntryRef.current = entryId;
    setCard(nextCard);
  }

  // `background`: a result arriving after the operator may have moved on to
  // the next parcel. Its row is always updated, but a success only takes the
  // card (and beeps) if nothing newer has - a failure always does, so it
  // can't go unnoticed.
  // `retry`: what the row's Retry button sends again - only for a request
  // that got no answer (no connection, timeout, server error). A refusal the
  // server did answer ("not Returned", "Already received") gets none: it
  // would only answer the same.
  function showOutcome(entryId, success, title, message, { background = false, retry = null } = {}) {
    const text = message || (success ? "Done" : "Failed");
    updateEntry(entryId, { tone: success ? "success" : "error", title, message: text, retry });
    if (background && success && cardEntryRef.current !== entryId) return;
    showCard(entryId, { tone: success ? "success" : "error", title, message: text });
    beep(success ? "success" : "error");
    vibrate(success ? 80 : [200, 80, 200]);
  }

  // A parcel scanned again once it's counting or received in this session:
  // "Already scanned", with the tracking number as scanned - never counted
  // again (lib/returnTally). `entryId`: the row its lookup already made.
  function showRepeat(code, orderNumber = "", entryId = null) {
    tally.noteRepeat();
    const id = entryId || newEntryId();
    const message = orderNumber && orderNumber !== code ? `${REPEAT_MESSAGE} (${orderNumber})` : REPEAT_MESSAGE;
    if (entryId) updateEntry(entryId, { tone: "info", title: code, message, retry: null });
    else setHistory((list) => [{ id, code, title: code, tone: "info", message, at: new Date() }, ...list].slice(0, HISTORY_LIMIT));
    showCard(id, { tone: "info", title: code, message });
    beep("error");
    vibrate([60, 60, 60]);
  }

  // A scan call's answer.
  function settleScan(entryId, deskId, code, response) {
    const deskConfig = SCAN_DESKS[deskId];
    const entry = { ...response, order_number: response.order_number || code };
    // Confirmed a moment ago and still being recorded, or already counted in
    // this session (found by another of its codes): its lookup can't see that
    // yet, and a second count would only fail.
    if (
      entry.success &&
      deskConfig.phoneCount &&
      (receivingRef.current.has(entry.order_number) || tally.isRepeat("", entry.order_number))
    ) {
      showRepeat(code, entry.order_number, entryId);
      return;
    }
    if (deskConfig.phoneCount) tally.noteLookup(code, entry);
    // Found, but only received once it's counted on this phone. The lookup's
    // order id goes with the receive, so it can't land on another store's
    // order with the same number (Dispatch Hub).
    if (entry.success && deskConfig.phoneCount) {
      showCard(entryId, null);
      countEntryRef.current = entryId;
      updateEntry(entryId, { title: entry.order_number, message: "Counting on this phone…" });
      setCounting({ orderNumber: entry.order_number, orderId: entry.order_id, lines: entry.lines || [], code });
      beep("success");
      vibrate(80);
      return;
    }
    report(deskId, entry);
    showOutcome(entryId, Boolean(entry.success), entry.order_number, describeScanOutcome(deskConfig, entry));
  }

  // Scans one code - camera-read, typed, or a failed row's Retry, which
  // passes that row (`entryId`) and the desk it was scanned for.
  function runScan(code, { manual = false, deskId = deskRef.current.id, entryId: retryOf = null } = {}) {
    if (!SCAN_DESKS[deskId]) return;
    // Counted already in this session - said so, without asking the server.
    if (!retryOf && SCAN_DESKS[deskId].phoneCount && tally.isRepeat(code)) {
      lastCodeRef.current = { code, at: Date.now() };
      showRepeat(code);
      return;
    }

    const run = runRef.current;
    const entryId = retryOf || newEntryId();
    lastCodeRef.current = { code, at: Date.now() };
    pendingRef.current = { entryId };
    showCard(entryId, { tone: "info", title: code, message: "Checking…" });
    if (retryOf) {
      updateEntry(entryId, { tone: "pending", message: "Checking…", retry: null });
    } else {
      setHistory((list) =>
        [{ id: entryId, code, title: code, tone: "pending", message: "Checking…", manual, at: new Date() }, ...list].slice(
          0,
          HISTORY_LIMIT
        )
      );
    }

    Promise.resolve()
      .then(() => propsRef.current.calls.scan(deskId, code))
      .then((response) => {
        if (run === runRef.current) {
          settleScan(entryId, deskId, code, response);
        } else if (!SCAN_DESKS[deskId].phoneCount) {
          // A lookup for a count records nothing - only the rest is reported.
          reportAfterClose(deskId, { ...response, order_number: response.order_number || code });
        }
      })
      .catch((err) => {
        if (run !== runRef.current || endedSession(err)) return;
        showOutcome(entryId, false, code, err.message || "Scan failed", {
          retry: { kind: "scan", deskId, code },
        });
      })
      .finally(() => {
        if (run === runRef.current && pendingRef.current?.entryId === entryId) pendingRef.current = null;
      });
  }

  // Records a counted return in the background - from the count form's
  // Confirm, or a failed receive's Retry (`retrying`). Its row shows
  // "Receiving…" until the answer comes.
  function sendReceive(entryId, orderNumber, breakdown, { orderId, retrying = false, code = "" } = {}) {
    const run = runRef.current;
    receivingRef.current.set(orderNumber, entryId);
    updateEntry(entryId, { tone: "pending", title: orderNumber, message: "Receiving…", retry: null });
    showCard(entryId, { tone: "info", title: orderNumber, message: "Receiving…" });

    Promise.resolve()
      .then(() => propsRef.current.calls.receive(orderNumber, breakdown, orderId))
      .then((response) => {
        const entry = { ...response, order_number: response.order_number || orderNumber };
        if (run !== runRef.current) {
          reportAfterClose("returns", entry);
          return;
        }
        report("returns", entry);
        // An earlier try most likely went through (see below) - counted with
        // the count it was sent with.
        tally.noteReceive(
          orderNumber,
          retrying && !entry.success && entry.reason === "Already received" ? { success: true, breakdown } : entry,
          code
        );
        if (retrying && !entry.success && entry.reason === "Already received") {
          // The earlier try most likely went through and only its answer was
          // lost - not a failure to show in red.
          const message = "Already received - most likely by the earlier try. Check it in the Returns list.";
          updateEntry(entryId, { tone: "info", title: entry.order_number, message });
          if (cardEntryRef.current === entryId) showCard(entryId, { tone: "info", title: entry.order_number, message });
          return;
        }
        const message = describeScanOutcome(SCAN_DESKS.returns, entry);
        showOutcome(
          entryId,
          Boolean(entry.success),
          entry.order_number,
          entry.success ? message : `Not received - ${message || "could not record this count."}`,
          { background: true }
        );
      })
      .catch((err) => {
        if (run !== runRef.current || endedSession(err)) return;
        tally.noteReceive(orderNumber, { success: false, reason: err.message || "could not record this count" }, code);
        showOutcome(entryId, false, orderNumber, `Not received - ${err.message || "could not record this count."}`, {
          background: true,
          retry: { kind: "receive", orderNumber, orderId, breakdown },
        });
      })
      .finally(() => {
        if (receivingRef.current.get(orderNumber) === entryId) receivingRef.current.delete(orderNumber);
      });
  }

  // The count form's Confirm. The form closes straight away and the receive
  // runs in the background, so the next parcel can be scanned meanwhile. The
  // scan's lookup already checked the parcel is receivable, so this rarely
  // fails; when it does (received elsewhere in between, no connection) its
  // row turns red with the reason, with the error beep.
  function confirmCount(breakdown) {
    const current = countingRef.current;
    if (!current) return;
    const entryId = countEntryRef.current;
    setCounting(null);
    countEntryRef.current = null;
    sendReceive(entryId, current.orderNumber, breakdown, { orderId: current.orderId, code: current.code });
  }

  // A failed row's Retry: the same request again, without scanning or
  // counting the parcel again.
  function retryEntry(entry) {
    const { retry } = entry;
    if (!retry) return;
    if (retry.kind === "receive") {
      if (!receivingRef.current.has(retry.orderNumber)) {
        sendReceive(entry.id, retry.orderNumber, retry.breakdown, { orderId: retry.orderId, retrying: true, code: entry.code });
      }
      return;
    }
    if (pendingRef.current || countingRef.current) {
      showCard(entry.id, {
        tone: "info",
        title: retry.code,
        message: "Finish the current parcel first, then retry this one.",
      });
      return;
    }
    runScan(retry.code, { deskId: retry.deskId, entryId: entry.id });
  }

  function handleDecode(raw) {
    const code = (raw || "").trim();
    if (code.length < MIN_CODE_LENGTH) return;
    // The slip's COD-amount barcode or payment QR caught first - skipped, so
    // the camera carries on to the tracking barcode (notATrackingNumber).
    if (SCAN_DESKS[deskRef.current.id]?.trackingOnly && notATrackingNumber(code)) return;

    const now = Date.now();
    const last = lastCodeRef.current;
    if (code === last.code) {
      const stillInView = now - last.at < SAME_CODE_GAP_MS;
      last.at = now;
      if (stillInView) return;
    }
    if (pendingRef.current || countingRef.current || !deskRef.current.id || !linkedRef.current) return;

    runScan(code);
  }

  // For a label the camera can't read: the code typed in instead. Unlike the
  // camera, every refusal is said out loud - the operator pressed a button
  // and needs to know why nothing happened. (The two "laptop" waits only
  // happen on a paired phone.)
  function submitManual(event) {
    event.preventDefault();
    const code = manualCode.trim();
    const field = (desk.field || "tracking number").toLowerCase();
    if (code.length < MIN_CODE_LENGTH) {
      setCard({ tone: "error", message: `Enter the full ${field}.` });
      return;
    }
    if (countingRef.current) return; // the count popup is open over this
    if (!linkedRef.current) {
      setCard({
        tone: "info",
        title: code,
        message: "Still connecting to the laptop's scan session - submit again in a moment.",
      });
      return;
    }
    if (!deskRef.current.id) {
      setCard({
        tone: "error",
        title: code,
        message: "Waiting for the laptop to say what to scan for. Submit again once it's connected.",
      });
      return;
    }
    if (pendingRef.current) {
      setCard({ tone: "info", title: code, message: "Wait for the last parcel's result, then submit again." });
      return;
    }
    runScan(code, { manual: true });
    setManualCode("");
    manualInputRef.current?.blur(); // drops the keyboard so the result is in view
  }

  // The count popup closed without a confirm - the parcel wasn't received.
  function cancelCount() {
    tally.noteCancel(countingRef.current?.orderNumber);
    updateEntry(countEntryRef.current, { tone: "info", message: "Not received - the count was cancelled." });
    countEntryRef.current = null;
    setCounting(null);
  }

  const camera = useBarcodeCamera({
    open: true,
    elementId,
    onDecode: handleDecode,
    highResolution: true,
  });
  const restartCamera = camera.retry;

  // Scanning means long stretches without touching the screen, so keep it on
  // (best-effort). A phone locked anyway loses both the wake lock and, on some
  // phones, the camera feed - both are taken again on return, so the work
  // carries on where it stopped.
  useEffect(() => {
    let lock = null;
    let cancelled = false;

    async function keepAwake() {
      try {
        const next = await navigator.wakeLock?.request("screen");
        if (cancelled) next?.release();
        else lock = next;
      } catch {
        // Unsupported or refused - the screen just follows its normal timeout.
      }
    }
    function onVisibilityChange() {
      if (document.visibilityState !== "visible") return;
      keepAwake();
      restartCamera();
    }

    keepAwake();
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", onVisibilityChange);
      lock?.release();
    };
  }, [restartCamera]);

  const field = (desk.field || "tracking number").toLowerCase();
  const countDesk = Boolean(SCAN_DESKS[desk.id]?.phoneCount);

  return (
    <div className="fixed inset-0 z-[110] flex flex-col bg-black">
      <div className="flex items-center justify-between gap-3 px-4 py-3">
        <div className="min-w-0">
          <p className="truncate text-sm font-medium text-white">{desk.title || "Phone scanner"}</p>
          {subtitle ? <p className="text-xs text-amber-300">{subtitle}</p> : null}
        </div>
        <button
          type="button"
          // The Returns desk shows its summary first (lib/returnTally).
          onClick={() => (countDesk && tally.summary.scanned ? setSummaryOpen(true) : onClose())}
          aria-label="Close scanner"
          className="shrink-0 rounded-full bg-white/10 p-2 text-white hover:bg-white/20"
        >
          <CloseIcon />
        </button>
      </div>

      {countDesk ? <ReturnTallyChips summary={tally.summary} dark className="px-4 pb-2" /> : null}

      <form onSubmit={submitManual} className="flex gap-2 px-4 pb-3">
        <input
          ref={manualInputRef}
          type="text"
          value={manualCode}
          onChange={(e) => setManualCode(e.target.value)}
          placeholder={`Type ${field}`}
          aria-label={`Type the ${field}`}
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="none"
          spellCheck={false}
          enterKeyHint="send"
          // 16px+ text, or iPhones zoom the page in on focus.
          className="min-w-0 flex-1 rounded-md border border-white/20 bg-white/10 px-3 py-2 text-base text-white placeholder:text-slate-400 focus:border-brand-300 focus:outline-none"
        />
        <button
          type="submit"
          disabled={!manualCode.trim()}
          className="shrink-0 rounded-md bg-brand-800 px-4 text-sm font-semibold text-white disabled:opacity-50"
        >
          Submit
        </button>
      </form>

      {/* Square (user, 2026-12-11), and a fixed size, so the list growing
          below never resizes the camera (the scan box is laid out once, when
          the camera opens). */}
      <div className="flex shrink-0 justify-center bg-slate-900">
        <CameraViewport
          id={elementId}
          className="relative h-[min(100vw,52vh)] w-[min(100vw,52vh)] overflow-hidden bg-slate-900"
        />
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-3 bg-black px-4 py-3">
        <p className={`text-center text-sm ${camera.status === "error" ? "text-red-400" : "text-slate-300"}`}>
          {camera.status === "loading"
            ? "Opening camera…"
            : camera.status === "error"
              ? camera.error
              : statusMessage || `Point the camera at the ${(desk.field || "parcel").toLowerCase()} barcode.`}
          {camera.status === "error" ? (
            <button type="button" onClick={camera.retry} className="ml-2 font-medium text-brand-300 underline">
              Try again
            </button>
          ) : null}
        </p>
        {card ? <ResultCard card={card} /> : null}
        <ScanHistory entries={history} onRetry={retryEntry} />
      </div>

      {/* Above this screen - and this screen is above any popup it was
          opened from (Modal is z-[100]). */}
      <ReturnBreakdownModal
        request={counting}
        onConfirm={confirmCount}
        onClose={cancelCount}
        layerClassName="z-[120]"
      />

      {summaryOpen ? (
        <div className="fixed inset-0 z-[130] flex items-end justify-center bg-black/70 p-4 sm:items-center">
          <div className="w-full max-w-sm space-y-4 rounded-lg bg-slate-900 p-4 text-white shadow-xl">
            <p className="text-sm font-semibold">Scanning summary</p>
            <ReturnTallySummary summary={tally.summary} dark />
            {tally.summary.counting ? (
              <p className="text-xs text-amber-300">
                {tally.summary.counting} still being recorded - their results show in the list.
              </p>
            ) : null}
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setSummaryOpen(false)}
                className="flex-1 rounded-md bg-white/10 px-4 py-2.5 text-sm font-semibold"
              >
                Keep scanning
              </button>
              <button
                type="button"
                onClick={() => {
                  setSummaryOpen(false);
                  onClose();
                }}
                className="flex-1 rounded-md bg-brand-800 px-4 py-2.5 text-sm font-semibold"
              >
                Close scanner
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function ResultCard({ card }) {
  const toneClass = {
    success: "border-green-200 bg-green-50 text-green-800",
    error: "border-red-200 bg-red-50 text-red-700",
    info: "border-slate-200 bg-slate-50 text-slate-700",
  }[card.tone];

  return (
    <div className={`flex items-start gap-3 rounded-md border px-3 py-3 ${toneClass}`}>
      {card.tone === "success" ? <CheckIcon /> : null}
      {card.tone === "error" ? <CrossIcon /> : null}
      <div className="min-w-0 flex-1">
        {card.title ? <p className="break-all text-sm font-semibold">{card.title}</p> : null}
        <p className="text-xs">{card.message}</p>
      </div>
    </div>
  );
}

const HISTORY_DOT = {
  success: "bg-green-400",
  error: "bg-red-400",
  info: "bg-slate-400",
  pending: "animate-pulse bg-amber-300",
};

// What this phone has scanned, newest first, under the camera - scrolls on
// its own so the camera and the latest result stay put.
function ScanHistory({ entries, onRetry }) {
  const done = entries.filter((e) => e.tone === "success").length;
  const failed = entries.filter((e) => e.tone === "error").length;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-baseline justify-between border-b border-white/10 pb-2">
        <p className="text-sm font-semibold text-white">Scanned ({entries.length})</p>
        <p className="text-xs">
          <span className="text-green-400">{done} done</span>
          <span className="text-slate-500"> · </span>
          <span className="text-red-400">{failed} failed</span>
        </p>
      </div>
      {entries.length === 0 ? (
        <p className="py-3 text-center text-xs text-slate-500">Scanned parcels will be listed here.</p>
      ) : (
        <ul className="min-h-0 flex-1 divide-y divide-white/10 overflow-y-auto overscroll-contain">
          {entries.map((entry) => (
            <li key={entry.id} className="flex items-start gap-3 py-2">
              <span aria-hidden="true" className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${HISTORY_DOT[entry.tone]}`} />
              <div className="min-w-0 flex-1">
                <p className="break-all text-sm font-medium text-white">{entry.title}</p>
                {entry.message ? <p className="text-xs text-slate-400">{entry.message}</p> : null}
                {entry.tone === "error" && entry.retry ? (
                  <button
                    type="button"
                    onClick={() => onRetry(entry)}
                    className="mt-1.5 rounded-md border border-white/25 px-3 py-1 text-xs font-semibold text-white hover:bg-white/10"
                  >
                    Retry
                  </button>
                ) : null}
              </div>
              <div className="shrink-0 text-right text-[11px] leading-4 text-slate-500">
                <p>{entry.at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</p>
                {entry.manual ? <p>Typed</p> : null}
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
