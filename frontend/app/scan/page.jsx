"use client";

import { useEffect, useRef, useState } from "react";
import { preloadBarcodeCamera, useBeeper } from "../../components/wms/barcodeCamera";
import PhoneScanner from "../../components/wms/PhoneScanner";
import { PHONE_SCAN_CALLS, receiveReturn, ScanSessionEndedError } from "../../lib/phoneScanApi";
import { SCAN_DESKS } from "../../lib/scanDesks";
import { connectScanSession } from "../../lib/scanSessionSocket";

// The desk the laptop last pointed this phone at, kept for this tab so a
// reload with the laptop shut still knows what it's scanning for.
const DESK_STORAGE_KEY = "oms.phoneScan.desk";
// How long the connection must stay open before its token counts as accepted.
// A refused token (an old QR code, an ended session) is closed by the backend
// within milliseconds of opening; a QR code's token is confirmed at once by the
// "session" frame that swaps it for the lasting one.
const LINK_CONFIRM_MS = 1500;
const NO_DESK = { id: "", title: "", field: "" };

function readSavedDesk() {
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(DESK_STORAGE_KEY) || "null");
    return saved && SCAN_DESKS[saved.id] ? saved : NO_DESK;
  } catch {
    return NO_DESK; // Blocked storage - the laptop's next hello says it again.
  }
}

function saveDesk(desk) {
  try {
    if (desk.id) window.sessionStorage.setItem(DESK_STORAGE_KEY, JSON.stringify(desk));
    else window.sessionStorage.removeItem(DESK_STORAGE_KEY);
  } catch {
    // As above.
  }
}

// The laptop's hello names its desk. A laptop page loaded before hello carried
// the desk's id is matched by its title instead.
function deskFromHello(frame) {
  const id = SCAN_DESKS[frame.desk]
    ? frame.desk
    : Object.values(SCAN_DESKS).find((d) => d.title === frame.title)?.deskId || "";
  return { id, title: frame.title || "", field: frame.field || "" };
}

// The phone's end of the laptop's Scan panel, opened from its QR code - no
// login here on purpose. The token after the # stands in for one: this page
// makes the scan calls itself with it (lib/phoneScanApi.js), as the login and
// store the laptop had when Scan was pressed, so scanning carries on with the
// laptop asleep or shut. The laptop, while open, picks the desk and hears of
// every scan (lib/phoneScanSession.js). Only the cross here ends it.
//
// The scanning itself - camera, count, history - is PhoneScanner, the same
// screen a phone logged in itself gets (user, 2026-12-11). This page keeps the
// session: the token, the link to the laptop, and the screens around it.
export default function PhoneScanPage() {
  const [token, setToken] = useState(null);
  const [started, setStarted] = useState(false);
  // The operator pressed the cross - the only thing that ends this session.
  const [closed, setClosed] = useState(false);
  // The laptop's side: "connecting", "waiting" (no laptop on the session),
  // "ready", "expired" (an old QR code) or "ended" (the session was ended).
  // Only the last two stop scanning - a laptop asleep or shut doesn't.
  const [link, setLink] = useState("connecting");
  // The token in hand has been accepted by the backend - scans wait for this,
  // so a scan never goes out on an old QR code (user, 2026-11-20: the first
  // scan after opening an old code came back "session ended").
  const [linked, setLinked] = useState(false);
  const linkedRef = useRef(false);
  const linkTimerRef = useRef(null);
  // Why this phone stopped (shown small under the message, so a screenshot
  // says what went wrong): "scan:<backend reason>" or "connection".
  const [stopReason, setStopReason] = useState("");
  const [desk, setDesk] = useState(NO_DESK);
  // A new QR code opened in this tab starts the scanner over (its key).
  const [scannerKey, setScannerKey] = useState(0);

  const beep = useBeeper(false);
  const sessionRef = useRef(null);
  // What the APIs are called with - the lasting token once the socket hands
  // it over (the QR code's own only lasts a minute or so).
  const tokenRef = useRef(null);
  // The scanner's calls, always with the token of the moment.
  const callsRef = useRef({
    scan: (deskId, code) => PHONE_SCAN_CALLS[deskId](tokenRef.current, code),
    receive: (orderNumber, breakdown, orderId) => receiveReturn(tokenRef.current, orderNumber, breakdown, orderId),
  });

  useEffect(() => {
    // The camera library loads while the operator reads the first screen.
    preloadBarcodeCamera();
    const first = window.location.hash.slice(1);
    tokenRef.current = first;
    setToken(first);
    setDesk(readSavedDesk());

    // A new QR code opened in a tab already on this page only changes what's
    // after the #, which doesn't reload it - without this it would sit on the
    // old "Scanner closed" screen. (replaceState below doesn't fire this.)
    function onHashChange() {
      const next = window.location.hash.slice(1);
      if (!next) return;
      // Anything still in flight from before is dropped with the old scanner.
      setScannerKey((key) => key + 1);
      setDesk(NO_DESK);
      saveDesk(NO_DESK);
      setLink("connecting");
      setClosed(false);
      setStopReason("");
      clearTimeout(linkTimerRef.current);
      markLinked(false);
      tokenRef.current = next;
      setToken(next);
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  function markLinked(value) {
    linkedRef.current = value;
    setLinked(value);
  }

  // Ends this phone's part for good, and drops its token from the address bar
  // so not even a reload can bring it back. The scanner closes with it,
  // dropping anything still in flight.
  function finish() {
    saveDesk(NO_DESK);
    window.history.replaceState(null, "", window.location.pathname);
    setStarted(false);
    setClosed(true);
  }

  // The backend refused the token: the session was ended, or it predates
  // phones making their own calls. Either way only a new QR code helps.
  function sessionEnded(reason = "") {
    saveDesk(NO_DESK);
    setStopReason(`scan:${reason || "unknown"}`);
    // An old QR code is told apart from a session whose cross was pressed.
    setLink(reason === "qr_expired" ? "expired" : "ended");
  }

  const handlersRef = useRef(null);
  handlersRef.current = { finish };

  useEffect(() => {
    if (!token || closed) return undefined;

    const session = connectScanSession(token, {
      onOpen: () => {
        setLink("waiting");
        // Still open a moment later = the backend accepted this token.
        clearTimeout(linkTimerRef.current);
        linkTimerRef.current = setTimeout(() => markLinked(true), LINK_CONFIRM_MS);
      },
      onFrame: (frame) => {
        if (frame.type === "session" || frame.type === "hello" || frame.type === "host_joined") {
          clearTimeout(linkTimerRef.current);
          markLinked(true);
        }
        if (frame.type === "session") {
          // The QR code's token only lasts 2 minutes. Reconnects, API
          // calls and a reload of this page need the lasting one from here on.
          tokenRef.current = frame.token;
          sessionRef.current?.setToken(frame.token);
          window.history.replaceState(null, "", `#${frame.token}`);
        } else if (frame.type === "hello") {
          setLink("ready");
          const next = deskFromHello(frame);
          setDesk(next);
          saveDesk(next);
        } else if (frame.type === "host_joined") {
          // The laptop is back - it needs to hear we're still here.
          sessionRef.current?.send({ type: "here" });
        } else if (frame.type === "host_left") {
          setLink("waiting");
          // A refreshing laptop's old connection can report leaving after its
          // new one has already joined - if so, this gets a hello straight back.
          sessionRef.current?.send({ type: "here" });
        } else if (frame.type === "ended") {
          // The cross was pressed on another scanner tab of this session.
          handlersRef.current.finish();
        }
      },
      onDown: () => {
        clearTimeout(linkTimerRef.current);
        setLink("connecting");
      },
      // Refused: a token that was working belongs to a session that has
      // ended; one never accepted is an old QR code.
      onRejected: () => {
        clearTimeout(linkTimerRef.current);
        setStopReason(linkedRef.current ? "connection:after-link" : "connection");
        setLink(linkedRef.current ? "ended" : "expired");
      },
    });
    sessionRef.current = session;

    return () => {
      clearTimeout(linkTimerRef.current);
      sessionRef.current = null;
      session.close();
    };
  }, [token, closed]);

  function closeScanner() {
    sessionRef.current?.send({ type: "end" });
    finish();
  }

  // Tells the laptop, if it's there, so its log and lists show this scan as
  // if it had been made on it. Nothing depends on it arriving.
  function report(deskId, entry) {
    sessionRef.current?.send({ type: "done", desk: deskId, entry });
  }

  // A call refused for the session itself - the scanner shows nothing more
  // for it, this page says why.
  function onCallError(err) {
    if (!(err instanceof ScanSessionEndedError)) return false;
    sessionEnded(err.reason);
    return true;
  }

  if (token === "" || link === "expired" || link === "ended") {
    return (
      <PhoneMessage>
        {token === ""
          ? "This link is incomplete. Press Scan on the laptop and scan the code showing there now."
          : link === "ended"
            ? "This scan session has ended (✕ was pressed on the phone or the laptop). Press Scan on the laptop and scan the code showing there now."
            : "This QR code is old. Press Scan on the laptop and scan the new code showing there."}
        {stopReason ? <p className="mt-3 text-xs text-slate-500">Reason: {stopReason}</p> : null}
      </PhoneMessage>
    );
  }

  if (closed) {
    return (
      <PhoneMessage>
        Scanner closed. You can close this tab now. To scan again, scan the QR code on the laptop.
      </PhoneMessage>
    );
  }

  if (!started) {
    return (
      <PhoneMessage>
        <p className="mb-4">{desk.title || "Phone scanner"}</p>
        <button
          type="button"
          onClick={() => {
            // This tap is what lets the browser play the scan beeps at all,
            // so it doubles as a sound check.
            beep("success");
            setStarted(true);
          }}
          className="w-full rounded-md bg-brand-800 px-4 py-3 text-sm font-semibold text-white"
        >
          Start scanning
        </button>
      </PhoneMessage>
    );
  }

  // Scanning only waits on the laptop until it has said what to scan for -
  // after that it carries on whether the laptop is there or not.
  const linkMessage = !linked
    ? "Connecting to the laptop's scan session…"
    : desk.id
    ? ""
    : link === "connecting"
      ? "Connecting…"
      : "Waiting for the laptop - open the system there in the same browser tab. No new QR code needed.";
  const laptopAway = Boolean(desk.id) && link !== "ready";

  return (
    <PhoneScanner
      key={scannerKey}
      desk={desk}
      linked={linked}
      calls={callsRef.current}
      onReport={report}
      onCallError={onCallError}
      onClose={closeScanner}
      subtitle={laptopAway ? "Laptop offline - scanning carries on." : ""}
      statusMessage={linkMessage}
    />
  );
}

function PhoneMessage({ children }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-black px-6 text-center text-sm text-white">
      <div className="w-full max-w-sm">{children}</div>
    </div>
  );
}
