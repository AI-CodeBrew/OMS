"use client";

import { useEffect, useRef, useState } from "react";
import Button from "../shared/Button";
import {
  CheckIcon,
  CrossIcon,
  isTouchDevice,
  MUTE_STORAGE_KEY,
  preloadBarcodeCamera,
  primeBeeper,
  readScanMuted,
  useBeeper,
} from "./barcodeCamera";
import CameraScanner from "./CameraScanner";
import ReturnTallyChips from "./ReturnTallyChips";
import PhoneScanPairing from "./PhoneScanPairing";
import { describeScanOutcome, SCAN_DESKS } from "../../lib/scanDesks";
import {
  claimPhoneDesk,
  closePhoneScanner,
  endPhoneScanner,
  openPhoneScanner,
  retryPhoneScanner,
  usePhoneScanStore,
} from "../../lib/phoneScanSession";

// A barcode gun fires its whole payload in a few milliseconds per keystroke;
// a person types an order of magnitude slower. Used only to label an entry
// as scanned vs typed - it never blocks a submit.
const SCANNER_KEY_INTERVAL_MS = 50;
// Guns commonly double-fire the same code, and a paired phone can send the
// same parcel twice - both look like the same code arriving over and over.
// Re-reading it this soon is treated as the same parcel and ignored, rather
// than reported as an "already received" failure the operator has to
// interpret.
const DUPLICATE_WINDOW_MS = 2000;
const MIN_CODE_LENGTH = 3;

function SoundIcon({ muted }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="h-4 w-4">
      <path d="M11 5L6 9H2v6h4l5 4V5z" strokeLinecap="round" strokeLinejoin="round" />
      {muted ? (
        <path d="M23 9l-6 6M17 9l6 6" strokeLinecap="round" strokeLinejoin="round" />
      ) : (
        <path d="M15.5 8.5a5 5 0 010 7M19 5a9 9 0 010 14" strokeLinecap="round" strokeLinejoin="round" />
      )}
    </svg>
  );
}

function CameraIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="h-5 w-5">
      <path
        d="M4 8a2 2 0 012-2h1.5l1-1.5h7l1 1.5H18a2 2 0 012 2v10a2 2 0 01-2 2H6a2 2 0 01-2-2V8z"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="12" cy="13" r="3.5" />
    </svg>
  );
}

/**
 * Barcode station shared by the Returns Desk, the Packing bench, and the
 * Orders page's pack and dispatch popups.
 *
 * onScan(code) must resolve to the {success, order_number, reason} shape
 * the wms scan endpoints return; whatever it resolves to is handed
 * straight to renderSuccess for the detail line. `code` is a tracking
 * number (what's actually printed as a barcode on a parcel's courier
 * label) - see fieldLabel below.
 *
 * Three ways in: a barcode gun's keystrokes or typing (submit() below), a
 * phone paired by the QR code Scan shows on a laptop (lib/phoneScanSession.js
 * - it keeps scanning for deskId once this panel is closed), and this
 * device's own camera - Scan on a phone, "Use this device's camera" on a
 * laptop - which opens the full-screen phone scanner (CameraScanner), the
 * same screen and flow as the paired phone's (user, 2026-12-11).
 *
 * onAfterSuccess: after a scan here changed something - each one from the
 * gun or typing, and once when the camera screen closes (not after every
 * parcel, which would only slow the phone while it scans). A desk whose
 * parcels are counted (phoneCount - Returns) changes nothing on its scan
 * here, only on the count: there it follows the camera's receives, and the
 * page hears of a paired phone's itself (usePhoneScanStore.returnRecordedAt).
 */
export default function ScanPanel({
  deskId,
  title,
  hint,
  actionLabel = "Submit",
  fieldLabel = "Order number",
  onScan,
  renderSuccess,
  onAfterSuccess,
  decision,
  phoneCount,
  autoFocusInput = false,
  tally = null,
}) {
  // This device's camera (CameraScanner) only ever opens from an explicit tap
  // on Scan below - never on mount/default, so landing on the page doesn't
  // throw an unexpected camera-permission prompt at anyone.
  const [cameraOpen, setCameraOpen] = useState(false);
  const cameraOpenRef = useRef(false);
  // Something succeeded on the camera screen since it opened - the page's
  // lists catch up when it closes.
  const cameraChangedRef = useRef(false);
  // Scan on a laptop: the QR code and phone connection instead of the camera.
  const [pairingOpen, setPairingOpen] = useState(false);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [log, setLog] = useState([]);
  const [muted, setMuted] = useState(false);
  // Set only when `decision` is provided and a scan just found a
  // receivable parcel - the panel pauses here, showing the tick plus the
  // decision's own buttons, until one is picked. Undefined `decision`
  // (e.g. the Packing station) means this never gets set and the panel
  // behaves exactly as it always has.
  const [pendingDecision, setPendingDecision] = useState(null);

  const inputRef = useRef(null);
  const keyTimesRef = useRef([]);
  const lastSubmitRef = useRef({ code: "", at: 0 });
  const beep = useBeeper(muted);

  const phone = usePhoneScanStore();
  const phoneHasPaired = ["paired", "away", "reconnecting"].includes(phone.status);
  const showPairing = pairingOpen || (phoneHasPaired && phone.deskId === deskId);
  const phoneElsewhere = phoneHasPaired && phone.deskId && phone.deskId !== deskId;

  const phoneCallbacksRef = useRef(null);
  phoneCallbacksRef.current = { handlePhoneCode, notePhoneEntry };
  useEffect(
    () =>
      claimPhoneDesk(
        deskId,
        (code) => phoneCallbacksRef.current.handlePhoneCode(code),
        (entry) => phoneCallbacksRef.current.notePhoneEntry(entry)
      ),
    [deskId]
  );

  useEffect(() => {
    setMuted(readScanMuted());
    // On a phone, Scan opens the camera - its library starts loading with the
    // page, so the camera opens without that wait.
    if (isTouchDevice()) preloadBarcodeCamera();
  }, []);

  function toggleMuted() {
    setMuted((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(MUTE_STORAGE_KEY, next ? "1" : "0");
      } catch {
        // Preference just won't persist; the toggle still works this session.
      }
      return next;
    });
  }

  function wasScanned() {
    const times = keyTimesRef.current;
    if (times.length < MIN_CODE_LENGTH) return false;
    const gaps = times.slice(1).map((t, i) => t - times[i]);
    return gaps.every((gap) => gap < SCANNER_KEY_INTERVAL_MS);
  }

  // Resolves to the entry it recorded, or {ignored: "busy" | "repeat"} when
  // the code didn't count as a scan - the phone needs to hear either way.
  async function submit(raw, { forceScanned } = {}) {
    // The current parcel's decision must be resolved before the next one
    // can be scanned - otherwise a Good/Bad click could land on the wrong
    // parcel. The busy guard also keeps a second code (a paired phone's,
    // a gun's double fire) from going out while the first is in flight.
    if (pendingDecision || busy) return { ignored: "busy" };

    const code = (raw || "").trim();
    const scanned = forceScanned !== undefined ? forceScanned : wasScanned();

    if (code.length < MIN_CODE_LENGTH) {
      // A half-read barcode or a stray Enter - clear and wait rather than
      // firing a request that can only fail.
      setValue("");
      keyTimesRef.current = [];
      return { ignored: "repeat" };
    }

    const now = Date.now();
    if (code === lastSubmitRef.current.code && now - lastSubmitRef.current.at < DUPLICATE_WINDOW_MS) {
      setValue("");
      keyTimesRef.current = [];
      return { ignored: "repeat" };
    }
    lastSubmitRef.current = { code, at: now };

    setBusy(true);
    try {
      const response = await onScan(code);
      const orderNumber = response.order_number || code;

      if (response.success && decision) {
        // Pause here instead of finalizing - the tick shows now, but
        // nothing is recorded (and the log line isn't written) until the
        // operator picks an outcome below.
        const pendingEntry = { ...response, order_number: orderNumber, scanned, at: new Date(), pending: true };
        setResult(pendingEntry);
        setPendingDecision({ orderNumber, scanned });
        beep("success");
        return pendingEntry;
      }

      const entry = { ...response, order_number: orderNumber, scanned, at: new Date() };
      setResult(entry);
      setLog((prev) => [entry, ...prev].slice(0, 12));
      beep(entry.success ? "success" : "error");
      // A counted desk's scan only found the parcel - its count records it.
      if (entry.success && !phoneCount) await onAfterSuccess?.();
      return entry;
    } catch (err) {
      const entry = {
        success: false,
        order_number: code,
        reason: err.message || "Scan failed",
        scanned,
        at: new Date(),
      };
      setResult(entry);
      setLog((prev) => [entry, ...prev].slice(0, 12));
      beep("error");
      return entry;
    } finally {
      setBusy(false);
      setValue("");
      keyTimesRef.current = [];
      inputRef.current?.focus();
    }
  }

  // A code from the paired phone: the normal scan, with its outcome worded
  // for the phone's screen.
  async function handlePhoneCode(code) {
    const outcome = await submit(code, { forceScanned: true });
    if (outcome.ignored) {
      return {
        status: "ignored",
        order_number: code,
        message: outcome.ignored === "busy" ? "Laptop is busy with the last parcel - scan this one again." : "",
      };
    }
    return {
      status: outcome.success ? "ok" : "fail",
      order_number: outcome.order_number,
      message: outcome.pending ? `${decision.prompt} (choose on the laptop)` : outcomeText(outcome),
    };
  }

  // A result the phone got without going through submit() - see claimPhoneDesk.
  // Refreshes the page's lists on a success, as a scan made here does - except
  // a counted desk's, whose page refreshes on returnRecordedAt itself.
  // A paired phone's or this device's camera's result, into the Returns
  // summary (`tally`, lib/returnTally): a receive's answer carries its count
  // (breakdown) or "Already received"; anything else is a lookup.
  function noteInTally(entry) {
    if (!tally || !phoneCount) return;
    const isReceive = Boolean(entry.breakdown || entry.restocked) || entry.reason === "Already received";
    if (isReceive) tally.noteReceive(entry.order_number, entry, entry.order_number);
    else if (entry.success && tally.isRepeat("", entry.order_number)) tally.noteRepeat();
    else tally.noteLookup(entry.order_number, entry);
  }

  function notePhoneEntry(response) {
    const entry = { ...response, scanned: true, at: new Date() };
    noteInTally(entry);
    setResult(entry);
    setLog((prev) => [entry, ...prev].slice(0, 12));
    beep(entry.success ? "success" : "error");
    if (entry.success && !phoneCount) onAfterSuccess?.();
  }

  // This device's camera, full screen. Opened from the tap itself, which is
  // what lets a phone play the beeps that follow.
  function openCamera() {
    primeBeeper();
    cameraChangedRef.current = false;
    cameraOpenRef.current = true;
    setCameraOpen(true);
  }

  function closeCamera() {
    cameraOpenRef.current = false;
    setCameraOpen(false);
    if (cameraChangedRef.current) onAfterSuccess?.();
    cameraChangedRef.current = false;
    inputRef.current?.focus();
  }

  // The panel going away with the camera still open (its popup closed under
  // it - Escape on a laptop): the page still catches up on what the camera
  // changed, and noteCameraEntry on anything finishing later.
  const afterSuccessRef = useRef(onAfterSuccess);
  afterSuccessRef.current = onAfterSuccess;
  useEffect(() => {
    const open = cameraOpenRef;
    const changed = cameraChangedRef;
    return () => {
      if (!open.current) return;
      open.current = false;
      if (changed.current) afterSuccessRef.current?.();
      changed.current = false;
    };
  }, []);

  // A result from the camera screen, into this panel's log (the screen beeped
  // already). One that finishes after the screen closed refreshes the page's
  // lists itself.
  function noteCameraEntry(response) {
    const entry = { ...response, scanned: true, at: new Date() };
    noteInTally(entry);
    setResult(entry);
    setLog((prev) => [entry, ...prev].slice(0, 12));
    if (!entry.success) return;
    if (cameraOpenRef.current) cameraChangedRef.current = true;
    else onAfterSuccess?.();
  }

  async function resolveDecision(choice) {
    if (!pendingDecision) return;
    const { orderNumber, scanned } = pendingDecision;
    setBusy(true);
    try {
      const response = await decision.onDecide(orderNumber, choice);
      const entry = { ...response, order_number: response.order_number || orderNumber, scanned, at: new Date() };
      setResult(entry);
      setLog((prev) => [entry, ...prev].slice(0, 12));
      beep(entry.success ? "success" : "error");
      if (entry.success) await onAfterSuccess?.();
    } catch (err) {
      const entry = {
        success: false,
        order_number: orderNumber,
        reason: err.message || "Failed",
        scanned,
        at: new Date(),
      };
      setResult(entry);
      setLog((prev) => [entry, ...prev].slice(0, 12));
      beep("error");
    } finally {
      setBusy(false);
      setPendingDecision(null);
      inputRef.current?.focus();
    }
  }

  function outcomeText(entry) {
    return describeScanOutcome({ renderSuccess, fieldLabel }, entry);
  }

  function pressScan() {
    if (isTouchDevice()) {
      openCamera();
      return;
    }
    setPairingOpen(true);
    openPhoneScanner(deskId);
  }

  function closePairing() {
    setPairingOpen(false);
    closePhoneScanner(deskId);
  }

  const resultCard = result ? (
    <div
      className={`flex items-start gap-3 rounded-md border px-3 py-3 ${
        result.success
          ? "border-green-200 bg-green-50 text-green-800"
          : "border-red-200 bg-red-50 text-red-700"
      }`}
    >
      <span className="shrink-0">{result.success ? <CheckIcon /> : <CrossIcon />}</span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold">{result.order_number}</p>
        {result.pending && pendingDecision ? (
          <div className="mt-1.5">
            <p className="text-xs">{decision.prompt}</p>
            <div className="mt-2 flex gap-2">
              {decision.options.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  disabled={busy}
                  onClick={() => resolveDecision(opt.value)}
                  className={`rounded-md px-3 py-1.5 text-xs font-semibold text-white transition disabled:opacity-50 ${
                    opt.tone === "danger" ? "bg-red-600 hover:bg-red-700" : "bg-green-600 hover:bg-green-700"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <p className="text-xs">{outcomeText(result)}</p>
        )}
      </div>
    </div>
  ) : null;

  return (
    <div className="h-fit rounded-lg border border-surface-border bg-white p-5">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
          {hint ? <p className="mt-1 text-xs text-slate-500">{hint}</p> : null}
        </div>
        <button
          type="button"
          onClick={toggleMuted}
          title={muted ? "Sound off" : "Sound on"}
          aria-label={muted ? "Turn scan sound on" : "Turn scan sound off"}
          className={`shrink-0 rounded-md border p-1.5 transition ${
            muted
              ? "border-surface-border bg-white text-slate-400 hover:bg-surface"
              : "border-brand-200 bg-brand-50 text-brand-700"
          }`}
        >
          <SoundIcon muted={muted} />
        </button>
      </div>

      {showPairing ? (
        <PhoneScanPairing
          session={phone}
          onRetry={retryPhoneScanner}
          onClose={closePairing}
          onEnd={() => {
            setPairingOpen(false);
            endPhoneScanner();
          }}
          onUseThisCamera={() => {
            closePairing();
            openCamera();
          }}
        />
      ) : (
        <button
          type="button"
          onClick={pressScan}
          className="mt-3 flex w-full items-center justify-center gap-2 rounded-md bg-brand-800 px-4 py-3 text-sm font-semibold text-white transition hover:bg-brand-900"
        >
          <CameraIcon />
          Scan
        </button>
      )}
      {phoneElsewhere && !showPairing ? (
        <p className="mt-2 text-xs text-amber-700">
          Your phone is scanning for &ldquo;{SCAN_DESKS[phone.deskId]?.title}&rdquo;. Press Scan to switch it here.
        </p>
      ) : null}

      <p className="mt-2 text-[11px] text-slate-400">
        Or type the {fieldLabel.toLowerCase()} below, then press {actionLabel}.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit(value);
        }}
        className="mt-2 flex gap-2"
      >
        <input
          ref={inputRef}
          autoFocus={autoFocusInput}
          value={value}
          disabled={busy || Boolean(pendingDecision)}
          onKeyDown={() => {
            keyTimesRef.current = [...keyTimesRef.current, Date.now()].slice(-40);
          }}
          onChange={(e) => setValue(e.target.value)}
          placeholder={fieldLabel}
          className="w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500 disabled:bg-slate-50"
        />
        <Button type="submit" disabled={!value.trim()} loading={busy}>
          {actionLabel}
        </Button>
      </form>

      {resultCard ? <div className="mt-4">{resultCard}</div> : null}

      {cameraOpen ? (
        <CameraScanner deskId={deskId} muted={muted} onEntry={noteCameraEntry} onClose={closeCamera} />
      ) : null}

      {tally ? <ReturnTallyChips summary={tally.summary} className="mt-4" /> : null}

      {log.length > 0 ? (
        <div className="mt-4 space-y-1.5">
          <p className="text-[11px] font-medium uppercase tracking-wide text-slate-500">
            Recent scans
          </p>
          {log.map((entry, i) => (
            <div
              key={i}
              className={`flex items-baseline gap-1.5 rounded-md px-2.5 py-1.5 text-xs ${
                entry.success ? "bg-green-50 text-green-800" : "bg-red-50 text-red-700"
              }`}
            >
              <span className="font-medium">{entry.order_number}</span>
              <span className="min-w-0 truncate">
                {entry.success
                  ? renderSuccess?.(entry) || "Done"
                  : entry.reason === "not_found"
                    ? `No order with that number${entry.searched_in ? ` in ${entry.searched_in}` : ""}`
                    : entry.reason}
              </span>
              <span className="ml-auto shrink-0 text-[10px] uppercase tracking-wide opacity-60">
                {entry.scanned ? "Scanned" : "Typed"}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
