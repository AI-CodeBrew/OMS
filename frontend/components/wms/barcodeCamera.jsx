"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// Loaded from a CDN rather than an npm dependency - staff scan from
// whatever phone they have (Android Chrome, iPhone Safari, ...), and this
// library's pure-JS barcode decoder runs identically on all of them,
// unlike the browser's native BarcodeDetector API which Safari doesn't
// implement at all. Cached at module scope so navigating between Returns
// and Packing (each with their own ScanPanel) only fetches it once.
const HTML5_QRCODE_SRC = "https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js";
let html5QrcodeLoadPromise = null;

function loadHtml5Qrcode() {
  if (typeof window === "undefined") return Promise.reject(new Error("No window"));
  if (window.Html5Qrcode) return Promise.resolve();
  if (html5QrcodeLoadPromise) return html5QrcodeLoadPromise;

  html5QrcodeLoadPromise = new Promise((resolve, reject) => {
    const existing = document.querySelector(`script[src="${HTML5_QRCODE_SRC}"]`);
    const script = existing || document.createElement("script");
    script.addEventListener("load", () => resolve(), { once: true });
    script.addEventListener("error", () => reject(new Error("Could not load the camera library")), {
      once: true,
    });
    if (!existing) {
      script.src = HTML5_QRCODE_SRC;
      script.async = true;
      document.head.appendChild(script);
    }
  }).catch((err) => {
    html5QrcodeLoadPromise = null; // let a retry try fetching again
    throw err;
  });
  return html5QrcodeLoadPromise;
}

/**
 * Starts fetching the camera library before anyone presses Scan - a
 * scanning page opening on a phone - so Scan only has the camera itself to
 * wait for. Best-effort: Scan loads it anyway if this didn't.
 */
export function preloadBarcodeCamera() {
  loadHtml5Qrcode().catch(() => {});
}

// A touch-first device is the phone itself, so Scan opens its camera directly;
// anything with a mouse gets the QR code that hands scanning to a phone.
export function isTouchDevice() {
  return typeof window !== "undefined" && Boolean(window.matchMedia?.("(pointer: coarse)").matches);
}

// The scan sound's on/off switch (ScanPanel's speaker button), kept per browser.
export const MUTE_STORAGE_KEY = "oms.scanPanel.muted";

export function readScanMuted() {
  try {
    return window.localStorage.getItem(MUTE_STORAGE_KEY) === "1";
  } catch {
    return false; // Private mode / blocked storage - default to sound on.
  }
}

// One sound context for every scanner on the page. A phone only lets sound
// start from a tap, and the beeps come later - after the server answers - so
// the tap that opens a scanner starts it (primeBeeper) and each beep reuses it.
let audioContext = null;

function getAudioContext() {
  const Ctor = window.AudioContext || window.webkitAudioContext;
  if (!Ctor) return null;
  if (!audioContext) audioContext = new Ctor();
  if (audioContext.state === "suspended") audioContext.resume();
  return audioContext;
}

/**
 * Call from the tap that opens a scanner (see above), so its beeps play on
 * an iPhone too. Best-effort, and silent.
 */
export function primeBeeper() {
  try {
    const ctx = getAudioContext();
    if (!ctx) return;
    // A silent blip inside the tap is what unlocks sound on iPhones.
    const oscillator = ctx.createOscillator();
    const gain = ctx.createGain();
    gain.gain.value = 0;
    oscillator.connect(gain);
    gain.connect(ctx.destination);
    oscillator.start();
    oscillator.stop(ctx.currentTime + 0.01);
  } catch {
    // Sound is a convenience - never let it break opening the scanner.
  }
}

/**
 * Plays a short tone without any audio asset. The sound context is created
 * on first use and shared (see getAudioContext). Every call is best-effort:
 * a browser with audio blocked or unavailable must still scan normally.
 */
export function useBeeper(muted) {
  return useCallback(
    (kind) => {
      if (muted) return;
      try {
        const ctx = getAudioContext();
        if (!ctx) return;

        // Success: a quick rising two-tone chirp. Failure: one lower,
        // longer buzz - deliberately unlike the success sound so they
        // can't be confused across a noisy warehouse.
        const notes =
          kind === "success"
            ? [
                { freq: 880, start: 0, duration: 0.09 },
                { freq: 1320, start: 0.1, duration: 0.12 },
              ]
            : [{ freq: 180, start: 0, duration: 0.42 }];

        notes.forEach(({ freq, start, duration }) => {
          const oscillator = ctx.createOscillator();
          const gain = ctx.createGain();
          oscillator.type = kind === "success" ? "sine" : "square";
          oscillator.frequency.value = freq;
          gain.gain.setValueAtTime(0.0001, ctx.currentTime + start);
          gain.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + start + 0.01);
          gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + start + duration);
          oscillator.connect(gain);
          gain.connect(ctx.destination);
          oscillator.start(ctx.currentTime + start);
          oscillator.stop(ctx.currentTime + start + duration + 0.02);
        });
      } catch {
        // Audio is a convenience - never let it break the scan itself.
      }
    },
    [muted]
  );
}

// A square scan box, as large as the camera area allows. Square suits QR codes
// and still spans the width a long 1D barcode needs (user, 2026-12-11: square
// on every phone, as the paired phone's scanner always was).
export function squareQrbox(viewfinderWidth, viewfinderHeight) {
  const side = Math.floor(Math.min(viewfinderWidth, viewfinderHeight) * 0.9);
  return { width: side, height: side };
}

// The barcodes on courier labels and order slips. Phones without a built-in
// barcode reader (iPhones) - and, every other frame, phones with one - decode
// in JavaScript, which tries every format asked for on every frame. Leaving
// out the ones no label here uses (PDF417, Aztec, MaxiCode, GS1 DataBar)
// keeps each frame quick, so the camera stays smooth.
const SCAN_FORMAT_NAMES = [
  "CODE_128",
  "CODE_39",
  "CODE_93",
  "CODABAR",
  "ITF",
  "EAN_13",
  "EAN_8",
  "UPC_A",
  "UPC_E",
  "QR_CODE",
  "DATA_MATRIX",
];

function scanFormats() {
  const all = window.Html5QrcodeSupportedFormats || {};
  const picked = SCAN_FORMAT_NAMES.map((name) => all[name]).filter((v) => typeof v === "number");
  return picked.length ? picked : undefined;
}

// The rear camera found last time, so the next Scan opens it straight away
// instead of first listing every camera - which opens and closes one, the
// slow part of opening on a phone. Forgotten as soon as it doesn't open
// (another device, site data cleared).
const CAMERA_STORAGE_KEY = "oms.scanCameraId";

function rememberedCameraId() {
  try {
    return window.localStorage.getItem(CAMERA_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function rememberCameraId(id) {
  try {
    if (id) window.localStorage.setItem(CAMERA_STORAGE_KEY, id);
    else window.localStorage.removeItem(CAMERA_STORAGE_KEY);
  } catch {
    // Blocked storage - every Scan just looks the camera up again.
  }
}

// {facingMode: "environment"} is only a hint, and real devices (confirmed -
// it opened the front/selfie camera on a test device) can silently ignore it
// rather than reject it, so there's no error to react to, just the wrong
// camera. Naming an actual camera id is authoritative instead. getCameras()
// itself requests camera access (briefly opening and immediately releasing a
// stream) to unlock real device labels before enumerating, which is also what
// shows the permission prompt. Returns the id, or null.
async function findRearCamera(Html5Qrcode) {
  try {
    const cameras = await Html5Qrcode.getCameras();
    if (cameras && cameras.length > 0) {
      const rear = cameras.find((c) => /back|rear|environment/i.test(c.label));
      return (rear || cameras[cameras.length - 1]).id;
    }
  } catch {
    // Permission denied, or enumeration isn't supported here - the
    // facingMode hint still gives start() something to try, and start()
    // itself will surface a real denial to the caller.
  }
  return null;
}

/**
 * Runs the camera inside <CameraViewport id={elementId} /> while `open`,
 * decoding barcodes continuously and handing each to onDecode(text). Stops
 * the moment `open` goes false or the caller unmounts, so the camera light
 * doesn't stay on in the background.
 *
 * Optional: `qrbox(viewfinderWidth, viewfinderHeight) -> {width, height}`
 * shapes the scan box (default: the square above), and `highResolution`
 * asks the camera for a sharper feed, which thin 1D barcode bars need to be
 * read from arm's length. Both are read once, when the camera opens.
 *
 * status: "idle" before opening, "loading" while the camera library loads
 * and permission is requested, "active" once frames are being decoded,
 * "error" on a denied/unavailable camera. retry() re-runs after a failure.
 */
export function useBarcodeCamera({ open, elementId, onDecode, qrbox = squareQrbox, highResolution = false }) {
  const [status, setStatus] = useState("idle");
  const [error, setError] = useState("");
  // Bumped by retry() - included in the effect's dependencies purely to force
  // it to re-run after a denied/failed permission prompt, since `open` is
  // already true and wouldn't otherwise change.
  const [retryCount, setRetryCount] = useState(0);
  const retry = useCallback(() => setRetryCount((n) => n + 1), []);
  const onDecodeRef = useRef(onDecode); // always the latest - the camera outlives renders
  onDecodeRef.current = onDecode;
  const optionsRef = useRef({ qrbox, highResolution });
  optionsRef.current = { qrbox, highResolution };

  useEffect(() => {
    if (!open) return undefined;

    let cancelled = false;
    let scanner = null;
    setStatus("loading");
    setError("");

    // Can fail rather than stop if the camera isn't running yet - closing while
    // it's still opening must not take the page down.
    function stopScanner() {
      try {
        scanner
          ?.stop()
          .then(() => scanner.clear())
          .catch(() => {});
      } catch {
        // Still opening (or never opened) - the .then after start() stops it instead.
      }
    }

    loadHtml5Qrcode()
      .then(async () => {
        if (cancelled) return;
        const { Html5Qrcode } = window;
        const { qrbox: shapeBox, highResolution: sharp } = optionsRef.current;

        // Opens `target` - a camera id, or the facingMode hint - in a new
        // scanner on the element (start() clears whatever a failed try left).
        function openCamera(target) {
          const starting = new Html5Qrcode(elementId, { formatsToSupport: scanFormats(), verbose: false });
          scanner = starting;
          const startConfig = { fps: 10, qrbox: shapeBox };
          if (sharp) {
            // Same camera, only asking for more pixels. "ideal" is a
            // preference, never a failure - a camera that can't do it just
            // opens at its own best.
            startConfig.videoConstraints = {
              ...(typeof target === "string" ? { deviceId: { exact: target } } : target),
              width: { ideal: 1280 },
              height: { ideal: 720 },
            };
          }
          return starting.start(
            target,
            startConfig,
            (decodedText) => onDecodeRef.current?.(decodedText),
            () => {} // fires on every frame with no code in view - not an error
          );
        }

        const remembered = rememberedCameraId();
        if (remembered) {
          try {
            await openCamera(remembered);
            return;
          } catch {
            // Not this device's camera any more - forget it and look again.
            rememberCameraId("");
            if (cancelled) return;
          }
        }
        const found = await findRearCamera(Html5Qrcode);
        if (cancelled) return;
        await openCamera(found || { facingMode: "environment" });
        if (found) rememberCameraId(found);
      })
      .then(() => {
        if (!cancelled) setStatus("active");
        // Closed while the camera was still opening: the stop in the cleanup
        // below came too early, and this is the moment it can actually work.
        else stopScanner();
      })
      .catch((err) => {
        if (cancelled) return;
        // The library rejects with plain strings as well as Errors.
        const text = typeof err === "string" ? err : err?.message || "";
        setStatus("error");
        setError(
          /Permission|NotAllowed/i.test(text)
            ? "Camera permission was denied - allow camera access and try again."
            : text || "Could not open the camera."
        );
      });

    return () => {
      cancelled = true;
      stopScanner();
    };
  }, [open, elementId, retryCount]);

  return { status, error, retry };
}

export function CameraViewport({ id, className = "relative w-full flex-1 overflow-hidden bg-slate-900" }) {
  return (
    <>
      <style>{`
        #${id} video {
          width: 100% !important;
          height: 100% !important;
          object-fit: cover !important;
        }
      `}</style>
      <div id={id} className={className} />
    </>
  );
}

export function CloseIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className="h-6 w-6">
      <path d="M18 6L6 18M6 6l12 12" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function CheckIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" className="h-7 w-7">
      <path d="M20 6L9 17l-5-5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function CrossIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" className="h-7 w-7">
      <path d="M18 6L6 18M6 6l12 12" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
