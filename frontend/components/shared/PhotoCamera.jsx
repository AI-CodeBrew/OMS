"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

// A camera that stays open: every tap of the round button takes a picture,
// shows it in the strip below and carries on, until Done (user, 2026-12-18:
// "1 clicked and shown there and camera still open so next clicked - 4, 5
// pictures"). The phone's own camera app (an <input capture>) closes after
// each shot, so this one runs in the page (getUserMedia) instead.
//
// Pictures come out as JPEGs of at most MAX_SIDE px - the same size the
// upload shrinks gallery photos to (lib/shrinkImage), so nothing big is held
// in memory or sent.

const MAX_SIDE = 2000;
const QUALITY = 0.85;
// The rear camera the barcode scanner found (components/wms/barcodeCamera) -
// opening it by id is reliable where "environment" is only a hint that some
// phones ignore (they open the selfie camera).
const CAMERA_STORAGE_KEY = "oms.scanCameraId";

function rememberedCameraId() {
  try {
    return window.localStorage.getItem(CAMERA_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

async function openStream() {
  const size = { width: { ideal: 1920 }, height: { ideal: 1080 } };
  const remembered = rememberedCameraId();
  if (remembered) {
    try {
      return await navigator.mediaDevices.getUserMedia({ video: { deviceId: { exact: remembered }, ...size }, audio: false });
    } catch {
      // Not this device's camera any more - the hint below still works.
    }
  }
  return navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" }, ...size }, audio: false });
}

/**
 * Full-screen camera. onCapture(file) for every picture taken; onClose()
 * on Done / ✕. `remaining`: how many more pictures fit (the shutter stops
 * at 0). `onFallback`: opens the phone's own camera app instead, offered
 * when this one can't start (no permission, an old browser).
 */
export default function PhotoCamera({ open, remaining, onCapture, onClose, onFallback }) {
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const [status, setStatus] = useState("starting"); // starting | ready | error
  const [error, setError] = useState("");
  const [shots, setShots] = useState([]); // [{url}] - this session's thumbnails
  const [flash, setFlash] = useState(false);
  const [busy, setBusy] = useState(false);
  const shotsRef = useRef(shots);
  shotsRef.current = shots;

  useEffect(() => {
    if (!open) return undefined;
    let cancelled = false;
    setStatus("starting");
    setError("");
    setShots([]);
    if (!navigator.mediaDevices?.getUserMedia) {
      setStatus("error");
      setError("This browser can't open the camera here.");
      return undefined;
    }
    openStream()
      .then((stream) => {
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        streamRef.current = stream;
        const video = videoRef.current;
        if (video) {
          video.srcObject = stream;
          video.play().catch(() => {});
        }
        setStatus("ready");
      })
      .catch((err) => {
        if (cancelled) return;
        setStatus("error");
        setError(
          /Permission|NotAllowed/i.test(err?.name || err?.message || "")
            ? "Camera permission was denied - allow camera access and try again."
            : "Could not open the camera."
        );
      });
    return () => {
      cancelled = true;
      streamRef.current?.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
      shotsRef.current.forEach((s) => URL.revokeObjectURL(s.url));
    };
  }, [open]);

  if (!open || typeof document === "undefined") return null;

  async function takePicture() {
    const video = videoRef.current;
    if (!video || busy || remaining <= 0 || !video.videoWidth) return;
    setBusy(true);
    try {
      const scale = Math.min(1, MAX_SIDE / Math.max(video.videoWidth, video.videoHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(video.videoWidth * scale);
      canvas.height = Math.round(video.videoHeight * scale);
      canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", QUALITY));
      canvas.width = canvas.height = 0;
      if (!blob) return;
      const stamp = new Date().toISOString().replace(/[-:T]/g, "").slice(0, 14);
      const file = new File([blob], `photo-${stamp}-${shotsRef.current.length + 1}.jpg`, {
        type: "image/jpeg",
        lastModified: Date.now(),
      });
      onCapture(file);
      setShots((list) => [...list, { url: URL.createObjectURL(blob) }]);
      // A quick white flash and a tap, so it's clear the picture was taken.
      setFlash(true);
      setTimeout(() => setFlash(false), 120);
      navigator.vibrate?.(30);
    } finally {
      setBusy(false);
    }
  }

  // On the page itself, not inside the popup that opened it - so it's always
  // the whole screen, whatever the popup's own styling does.
  return createPortal(
    <div className="fixed inset-0 z-[200] flex flex-col bg-black text-white">
      <div className="flex items-center justify-between px-4 py-3">
        <span className="text-sm font-medium">
          {shots.length ? `${shots.length} picture${shots.length === 1 ? "" : "s"} taken` : "Take pictures"}
        </span>
        <button type="button" onClick={onClose} className="rounded-md bg-white/15 px-4 py-1.5 text-sm font-semibold">
          Done
        </button>
      </div>

      <div className="relative flex-1 overflow-hidden">
        <video ref={videoRef} playsInline muted autoPlay className="h-full w-full object-cover" />
        {flash ? <div className="pointer-events-none absolute inset-0 bg-white/70" /> : null}
        {status === "starting" ? (
          <div className="absolute inset-0 flex items-center justify-center text-sm text-white/80">Opening camera…</div>
        ) : null}
        {status === "error" ? (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 px-8 text-center text-sm">
            <p>{error}</p>
            {onFallback ? (
              <button
                type="button"
                onClick={onFallback}
                className="rounded-md bg-white px-4 py-2 text-sm font-semibold text-slate-900"
              >
                Use the phone&apos;s camera app
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      {shots.length ? (
        <div className="flex gap-2 overflow-x-auto px-4 pt-3">
          {shots.map((s, i) => (
            // eslint-disable-next-line @next/next/no-img-element
            <img key={s.url} src={s.url} alt={`Picture ${i + 1}`} className="h-14 w-14 shrink-0 rounded object-cover ring-1 ring-white/30" />
          ))}
        </div>
      ) : null}

      <div className="flex items-center justify-center px-4 pb-8 pt-4">
        <button
          type="button"
          onClick={takePicture}
          disabled={status !== "ready" || busy || remaining <= 0}
          aria-label="Take picture"
          className="h-16 w-16 rounded-full border-4 border-white bg-white/90 disabled:opacity-40"
        />
      </div>
      {remaining <= 0 ? (
        <p className="pb-4 text-center text-xs text-white/70">That&apos;s the most pictures one receiving can have.</p>
      ) : null}
    </div>,
    document.body
  );
}
