"use client";

import { useEffect, useMemo } from "react";
import Portal from "../shared/Portal";
import PhoneScanner from "./PhoneScanner";
import { SCAN_DESKS } from "../../lib/scanDesks";

// Each desk's own calls (lib/scanDesks.js), under this device's login.
const LOGGED_IN_CALLS = {
  scan: (deskId, code) => SCAN_DESKS[deskId].onScan(code),
  receive: (orderNumber, breakdown, orderId) => SCAN_DESKS.returns.phoneCount.receive(orderNumber, breakdown, orderId),
};

/**
 * This device's own camera, full screen: Scan on a phone that is logged in
 * itself (the Returns page, every ScanPanel), and a laptop's "Use this
 * device's camera". The same screen and flow as a phone paired by the
 * laptop's QR code (PhoneScanner) - user, 2026-12-11: a square camera, and a
 * counted return is received in the background while the next parcel is
 * scanned.
 *
 * onEntry(entry): each result as it settles - a received return, a packed or
 * dispatched parcel, or a refusal. One still in flight when the screen closes
 * arrives after onClose, so the page can still catch up on it.
 */
export default function CameraScanner({ deskId, muted = false, onEntry, onClose }) {
  const config = SCAN_DESKS[deskId];
  const desk = useMemo(
    () => ({ id: deskId, title: config?.title || "", field: config?.fieldLabel || "" }),
    [deskId, config]
  );

  // The page underneath stays where it was - nothing scrolls behind the camera.
  useEffect(() => {
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, []);

  return (
    <Portal>
      <PhoneScanner
        desk={desk}
        calls={LOGGED_IN_CALLS}
        muted={muted}
        lateReports
        onReport={(_deskId, entry) => onEntry?.(entry)}
        onClose={onClose}
      />
    </Portal>
  );
}
