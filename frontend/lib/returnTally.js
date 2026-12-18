"use client";

import { useMemo, useRef, useState } from "react";

// The Returns desk's running summary for one scanning session - the laptop's
// Scan popup or a phone's scanning screen (user, 2026-12-18: "at the end of
// each scanning show summary like 20 scanned, 15 received good, 3 damage, 2
// any error ... if scanned and again scanned show already scanned, it should
// not be counted").
//
// Each parcel is counted once - by its order number once the lookup found
// it, else by the code scanned - in exactly one bucket:
//   good        received, every unit good
//   damaged     received with any unit damaged or lost
//   problem     not found, not receivable, already received before, failed
//   not_counted found, but its count was cancelled
//   counting    found, its count still open / being recorded
// A parcel scanned again once it's counting or received is a "repeat": shown
// as "Already scanned", never counted again.

const FINAL = new Set(["good", "damaged", "counting"]);

// What a scanner typed, the way the backend looks it up (oms/scan_codes.py):
// trimmed, and only the part before a comma (Leopards' QR "CN,code,COD").
export function tallyCode(raw) {
  const text = String(raw || "").trim();
  const code = text.includes(",") ? text.split(",").map((p) => p.trim()).find(Boolean) || "" : text;
  return code.toUpperCase();
}

// A receive's answer -> its bucket.
export function receiveOutcome(response) {
  if (!response?.success) return "problem";
  const lines = response.breakdown || [];
  const bad = lines.some((l) => (Number(l.damaged) || 0) > 0 || (Number(l.lost) || 0) > 0);
  return bad ? "damaged" : "good";
}

export const REPEAT_MESSAGE = "Already scanned - counted once in this session";

export function useReturnTally() {
  // key -> { key, orderNumber, codes: Set, outcome, reason }
  const recordsRef = useRef(new Map());
  const repeatsRef = useRef(0);
  const [version, setVersion] = useState(0);
  const bump = () => setVersion((v) => v + 1);

  const api = useMemo(() => {
    const records = () => recordsRef.current;

    function find({ code, orderNumber }) {
      if (orderNumber && records().has(`o:${orderNumber}`)) return records().get(`o:${orderNumber}`);
      const c = tallyCode(code);
      if (!c) return null;
      for (const record of records().values()) if (record.codes.has(c)) return record;
      return null;
    }

    function put({ code, orderNumber }, outcome, reason = "") {
      const c = tallyCode(code);
      let record = find({ code, orderNumber });
      if (record && orderNumber && record.key !== `o:${orderNumber}`) {
        // First seen by its code (not found), now known by its order.
        records().delete(record.key);
        record = { ...record, key: `o:${orderNumber}`, orderNumber };
      }
      if (!record) {
        record = { key: orderNumber ? `o:${orderNumber}` : `c:${c}`, orderNumber: orderNumber || "", codes: new Set(), outcome };
      }
      if (c) record.codes.add(c);
      record.outcome = outcome;
      record.reason = reason;
      records().set(record.key, record);
      bump();
    }

    function isRepeat(code, orderNumber = "") {
      const record = find({ code, orderNumber });
      return Boolean(record && FINAL.has(record.outcome));
    }

    return {
      /** A code already counting or received in this session. */
      isRepeat,
      noteRepeat() {
        repeatsRef.current += 1;
        bump();
      },
      /** A lookup's answer: found -> counting; refused -> problem. */
      noteLookup(code, response) {
        const orderNumber = response?.success ? response.order_number || "" : "";
        if (response?.success) put({ code, orderNumber }, "counting");
        else if (!isRepeat(code, response?.order_number)) put({ code, orderNumber: "" }, "problem", response?.reason || "");
      },
      /** A receive's answer for `orderNumber` (code: what was scanned, when known). */
      noteReceive(orderNumber, response, code = "") {
        put({ code, orderNumber }, receiveOutcome(response), response?.success ? "" : response?.reason || "");
      },
      /** The count was cancelled - found, but not received. */
      noteCancel(orderNumber) {
        const record = find({ orderNumber });
        if (record && record.outcome === "counting") put({ orderNumber }, "not_counted");
      },
      reset() {
        recordsRef.current = new Map();
        repeatsRef.current = 0;
        bump();
      },
    };
  }, []);

  const summary = useMemo(() => {
    const s = { scanned: 0, good: 0, damaged: 0, problem: 0, not_counted: 0, counting: 0, repeats: repeatsRef.current, problems: [] };
    for (const record of recordsRef.current.values()) {
      s.scanned += 1;
      s[record.outcome] = (s[record.outcome] || 0) + 1;
      if (record.outcome === "problem") {
        s.problems.push({ label: record.orderNumber || [...record.codes][0] || "", reason: record.reason });
      }
    }
    return s;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version]);

  return { ...api, summary };
}
