"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Button from "../../../components/shared/Button";
import DateInput, { formatDmy } from "../../../components/shared/DateInput";
import Modal from "../../../components/shared/Modal";
import usePageAccess from "../../../lib/usePageAccess";
import receivingsService from "../../../services/receivingsService";
import { shrinkImage } from "../../../lib/shrinkImage";
import { isTouchDevice } from "../../../components/wms/barcodeCamera";
import PhotoCamera from "../../../components/shared/PhotoCamera";

// "Take photo": OMS's own camera (components/shared/PhotoCamera) - it stays
// open, so 4-5 pictures are taken one after another, each added here as it's
// taken (user, 2026-12-18). The phone's camera app (capture input) is kept as
// the fallback when that camera can't start. Shown on touch devices only.
function CameraIcon({ className = "h-6 w-6" }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" className={className} aria-hidden="true">
      <path
        d="M4 8.5A1.5 1.5 0 0 1 5.5 7h2.1l1.3-2h6.2l1.3 2h2.1A1.5 1.5 0 0 1 20 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 17.5z"
        strokeLinejoin="round"
      />
      <circle cx="12" cy="13" r="3.5" />
    </svg>
  );
}

// In the Dispatch Hub: the Hub's own receivings (the `store` value the
// backend reads, oms/receivings_api.py HUB_OWNER).
const HUB_OWNER = "hub";

// The three kinds (backend oms.models.Receiving.KIND_CHOICES).
const KINDS = [
  {
    key: "loadsheet",
    label: "Load Sheet Receiving",
    hint: "The courier's signed load sheet / waybills at pickup.",
    courierRequired: true,
  },
  {
    key: "return",
    label: "Return Receiving",
    hint: "Returned parcels as the courier hands them back.",
    courierRequired: true,
  },
  {
    key: "inventory",
    label: "Inventory Receiving",
    hint: "New stock arriving at the warehouse.",
    courierRequired: false,
  },
];
const KIND_LABEL = Object.fromEntries(KINDS.map((k) => [k.key, k.label]));
const MAX_IMAGES = 20;
const MAX_BYTES = 15 * 1024 * 1024;

// Today in the browser's own time zone, as yyyy-mm-dd.
function todayLocal() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function formatDate(iso) {
  return new Date(iso).toLocaleString("en-PK", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function KindIcon({ kind, className = "h-5 w-5" }) {
  const paths = {
    loadsheet: "M6 2.5h6l3 3v12H6v-15ZM12 2.5v3h3M8.5 9h4M8.5 12h4M8.5 15h2.5",
    return: "M8 6 4.5 9.5 8 13M4.5 9.5h8a3.5 3.5 0 0 1 0 7H10",
    inventory: "m10 2.5 6.5 3.25v8.5L10 17.5l-6.5-3.25v-8.5L10 2.5ZM3.5 5.75 10 9l6.5-3.25M10 9v8.5",
  };
  return (
    <svg viewBox="0 0 20 20" fill="none" className={className} aria-hidden="true">
      <path d={paths[kind]} stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

// Any picture type (user, 2026-11-23) - the browser's image/* or, when it
// can't tell (HEIC on Windows), the file name. SVG is refused: it can carry
// script. Same rules as the server (oms/receivings_api.py).
const PICTURE_EXT = /\.(jpe?g|jfif|png|webp|gif|bmp|tiff?|avif|heic|heif)$/i;
const SVG_FILE = /\.svgz?$/i;

function pictureProblem(file) {
  if (SVG_FILE.test(file.name) || file.type === "image/svg+xml") {
    return `${file.name} is an SVG file (not allowed)`;
  }
  if (!file.type.startsWith("image/") && !PICTURE_EXT.test(file.name)) return `${file.name} isn't a picture`;
  if (file.size > MAX_BYTES) return `${file.name} is bigger than 15 MB`;
  return "";
}

// A picture, or - for a type this browser can't show (HEIC/TIFF outside
// Safari) - a plain tile with its type, instead of a broken image.
function Picture({ url, name, className = "h-full w-full object-cover" }) {
  const [broken, setBroken] = useState(false);
  if (broken) {
    const ext = (name.split(".").pop() || "").toUpperCase().slice(0, 5);
    return (
      <span className="flex h-full w-full flex-col items-center justify-center bg-slate-100 p-1 text-center text-[10px] leading-tight text-slate-500">
        <span className="font-semibold">{ext || "FILE"}</span>
        <span>No preview</span>
      </span>
    );
  }
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={url} alt={name} className={className} onError={() => setBroken(true)} />;
}

// The big view: the picture, or a Download link when it can't be shown here.
function PicturePreview({ url, name }) {
  const [broken, setBroken] = useState(false);
  if (broken) {
    return (
      <div className="py-10 text-center text-sm text-slate-600">
        <p>This browser can&apos;t show {name}.</p>
        <a href={url} download={name} className="mt-3 inline-block font-medium text-brand-700 underline">
          Download it
        </a>
      </div>
    );
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={url}
      alt={name}
      className="mx-auto max-h-[65vh] w-auto rounded-md"
      onError={() => setBroken(true)}
    />
  );
}

// Saved pictures load a few at a time, only once they're on screen, and
// retry. The page used to fetch every full-size photo at once (~30 x 2-4 MB
// through one small server) and some never came back - all shown as "Not
// found" although they were safe in storage (live log, 2026-12-04).
const MAX_PARALLEL = 4;
const RETRY_DELAYS_MS = [1500, 4000];
let activeLoads = 0;
const waitingLoads = [];

function runQueued(task) {
  return new Promise((resolve, reject) => {
    const start = () => {
      activeLoads += 1;
      task()
        .then(resolve, reject)
        .finally(() => {
          activeLoads -= 1;
          const next = waitingLoads.shift();
          if (next) next();
        });
    };
    if (activeLoads < MAX_PARALLEL) start();
    else waitingLoads.push(start);
  });
}

function wait(ms, signal) {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      resolve();
    });
  });
}

// One picture: queued, then retried twice on a dropped connection. 404 / 403
// are final - the picture really is missing / not this login's.
async function loadPicture(id, signal) {
  for (let attempt = 0; ; attempt += 1) {
    try {
      // A picture scrolled away / closed while it waited doesn't load at all.
      return await runQueued(() => (signal.aborted ? Promise.resolve("") : receivingsService.imageUrl(id, { signal })));
    } catch (err) {
      const final = err.status === 404 || err.status === 403 || err.name === "AbortError";
      if (final || attempt >= RETRY_DELAYS_MS.length || signal.aborted) throw err;
      await wait(RETRY_DELAYS_MS[attempt], signal);
    }
  }
}

// A saved picture: the storage zone is private, so it's fetched with the
// login's headers and shown from a blob: URL.
function Thumb({ image, onOpen }) {
  const ref = useRef(null);
  const [visible, setVisible] = useState(false);
  const [attempt, setAttempt] = useState(0); // bumped by "Retry"
  const [url, setUrl] = useState("");
  const [state, setState] = useState("waiting"); // waiting | loaded | missing | failed

  // Start only when on screen (or nearly).
  useEffect(() => {
    const el = ref.current;
    if (!el || visible) return undefined;
    if (typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return undefined;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "300px" }
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [visible]);

  useEffect(() => {
    if (!visible) return undefined;
    const controller = new AbortController();
    let made = "";
    setState("waiting");
    loadPicture(image.id, controller.signal)
      .then((u) => {
        if (!u) return;
        made = u;
        if (controller.signal.aborted) URL.revokeObjectURL(u);
        else {
          setUrl(u);
          setState("loaded");
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) setState(err.status === 404 ? "missing" : "failed");
      });
    return () => {
      controller.abort();
      if (made) URL.revokeObjectURL(made);
    };
  }, [visible, attempt, image.id]);

  function onClick() {
    if (url) onOpen(url, image.name);
    else if (state === "failed") setAttempt((n) => n + 1);
  }

  return (
    <button
      ref={ref}
      type="button"
      onClick={onClick}
      title={state === "failed" ? `${image.name} - couldn't load, tap to try again` : image.name}
      className="h-16 w-16 shrink-0 overflow-hidden rounded-md border border-surface-border bg-slate-100 hover:ring-2 hover:ring-brand-500"
    >
      {url ? (
        <Picture url={url} name={image.name} />
      ) : state === "failed" ? (
        <span className="flex h-full w-full flex-col items-center justify-center text-[10px] leading-tight text-slate-500">
          <span aria-hidden="true" className="text-sm">↻</span>
          Retry
        </span>
      ) : (
        <span className="text-[10px] text-slate-400">{state === "missing" ? "Missing" : "…"}</span>
      )}
    </button>
  );
}

// The popup: courier, pictures from the gallery, optional note. In the
// Dispatch Hub (`stores` given) also who it's for: the Hub itself, or one
// of its stores - then that store sees it on its own Receivings page too.
function ReceivingModal({ kind, couriers, stores, defaultStore, onClose, onSaved }) {
  const meta = KINDS.find((k) => k.key === kind);
  const [store, setStore] = useState(defaultStore || HUB_OWNER);
  const [courier, setCourier] = useState("");
  // The day the goods came in: today by default, changeable.
  const [receivedOn, setReceivedOn] = useState(todayLocal);
  const [note, setNote] = useState("");
  const [files, setFiles] = useState([]); // [{file, url}]
  const [saving, setSaving] = useState(false);
  // While saving: "Preparing 2/5…", "Uploading 40%…", then "Saving…".
  const [stage, setStage] = useState("");
  const [error, setError] = useState("");
  const inputRef = useRef(null);
  const cameraRef = useRef(null);
  // A phone / tablet gets "Take photo" too (worked out after mounting, so
  // the first render matches the server's).
  const [canUseCamera, setCanUseCamera] = useState(false);
  useEffect(() => setCanUseCamera(isTouchDevice()), []);
  const [cameraOpen, setCameraOpen] = useState(false);
  // Previews are freed one by one on Remove, and the rest when the popup closes.
  const filesRef = useRef(files);
  filesRef.current = files;
  useEffect(() => () => filesRef.current.forEach((f) => URL.revokeObjectURL(f.url)), []);

  function onPick(e) {
    const picked = Array.from(e.target.files || []);
    e.target.value = "";
    addFiles(picked);
  }

  // Gallery picks, the phone camera app's picture, and each picture the
  // in-page camera takes all come in here.
  function addFiles(picked) {
    setError("");
    const problems = [];
    const ok = picked.filter((file) => {
      const problem = pictureProblem(file);
      if (problem) problems.push(problem);
      return !problem;
    });
    setFiles((list) => {
      const room = MAX_IMAGES - list.length;
      if (ok.length > room) problems.push(`only ${MAX_IMAGES} pictures at a time`);
      return [...list, ...ok.slice(0, Math.max(room, 0)).map((file) => ({ file, url: URL.createObjectURL(file) }))];
    });
    if (problems.length) setError(`Skipped: ${problems.join(", ")}.`);
  }

  function removeFile(index) {
    setFiles((list) => {
      URL.revokeObjectURL(list[index].url);
      return list.filter((_, i) => i !== index);
    });
  }

  async function onSave() {
    if (meta.courierRequired && !courier) {
      setError("Pick a courier.");
      return;
    }
    if (!receivedOn) {
      setError("Pick the date.");
      return;
    }
    if (!files.length) {
      setError("Choose at least one picture.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      // Shrunk one at a time - all at once would hold every full-size photo
      // in a phone's memory together (lib/shrinkImage).
      const ready = [];
      for (let i = 0; i < files.length; i += 1) {
        setStage(`Preparing ${i + 1}/${files.length}…`);
        ready.push(await shrinkImage(files[i].file));
      }
      setStage("Uploading 0%…");
      const data = await receivingsService.create({
        kind,
        courier,
        receivedOn,
        note,
        files: ready,
        store: stores ? store : undefined,
        onProgress: (fraction) =>
          setStage(fraction >= 1 ? "Saving…" : `Uploading ${Math.round(fraction * 100)}%…`),
      });
      onSaved(data.receiving);
    } catch (err) {
      setError(err.message || "Couldn't save the pictures");
      setSaving(false);
      setStage("");
    }
  }

  return (
    <Modal
      open
      onClose={saving ? undefined : onClose}
      title={meta.label}
      width="max-w-xl"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button onClick={onSave} loading={saving} disabled={!files.length}>
            {saving ? stage || "Uploading…" : `Save${files.length ? ` ${files.length} picture${files.length === 1 ? "" : "s"}` : ""}`}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {stores ? (
          <label className="block">
            <span className="text-xs font-medium text-slate-700">For</span>
            <select
              value={store}
              onChange={(e) => setStore(e.target.value)}
              disabled={saving}
              className="mt-1 w-full rounded-md border border-surface-border bg-white px-3 py-2 text-sm outline-none focus:border-brand-500"
            >
              <option value={HUB_OWNER}>Dispatch Hub</option>
              {stores.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
            <span className="mt-1 block text-xs text-slate-500">
              {store === HUB_OWNER
                ? "Kept in the Dispatch Hub only."
                : "Also shows on this store's own Receivings page."}
            </span>
          </label>
        ) : null}
        <div className="grid gap-4 sm:grid-cols-2">
        <label className="block">
          <span className="text-xs font-medium text-slate-700">Date</span>
          <DateInput
            value={receivedOn}
            onChange={(e) => setReceivedOn(e.target.value)}
            max={todayLocal()}
            aria-label="Received date"
            className="mt-1 w-full rounded-md border border-surface-border bg-white px-3 py-2 text-sm outline-none focus:border-brand-500"
          />
        </label>
        <label className="block">
          <span className="text-xs font-medium text-slate-700">
            Courier{meta.courierRequired ? "" : " (optional)"}
          </span>
          <select
            value={courier}
            onChange={(e) => setCourier(e.target.value)}
            className="mt-1 w-full rounded-md border border-surface-border bg-white px-3 py-2 text-sm outline-none focus:border-brand-500"
          >
            <option value="">{meta.courierRequired ? "Select a courier" : "No courier"}</option>
            {couriers.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        </div>

        <div>
          <span className="text-xs font-medium text-slate-700">Pictures</span>
          <input ref={inputRef} type="file" accept="image/*" multiple onChange={onPick} className="hidden" />
          <input ref={cameraRef} type="file" accept="image/*" capture="environment" onChange={onPick} className="hidden" />
          <PhotoCamera
            open={cameraOpen}
            remaining={MAX_IMAGES - files.length}
            onCapture={(file) => addFiles([file])}
            onClose={() => setCameraOpen(false)}
            onFallback={() => {
              setCameraOpen(false);
              cameraRef.current?.click();
            }}
          />
          {files.length ? (
            <div className="mt-1 grid grid-cols-3 gap-2 sm:grid-cols-4">
              {files.map((f, i) => (
                <div key={f.url} className="relative aspect-square overflow-hidden rounded-md border border-surface-border">
                  <Picture url={f.url} name={f.file.name} />
                  {!saving ? (
                    <button
                      type="button"
                      onClick={() => removeFile(i)}
                      aria-label={`Remove ${f.file.name}`}
                      className="absolute right-1 top-1 flex h-6 w-6 items-center justify-center rounded-full bg-slate-900/70 text-xs text-white hover:bg-slate-900"
                    >
                      ✕
                    </button>
                  ) : null}
                </div>
              ))}
              {files.length < MAX_IMAGES && !saving && canUseCamera ? (
                <button
                  type="button"
                  onClick={() => setCameraOpen(true)}
                  className="flex aspect-square flex-col items-center justify-center gap-1 rounded-md border-2 border-dashed border-surface-border text-xs font-medium text-slate-500 hover:border-brand-500 hover:text-brand-700"
                >
                  <CameraIcon className="h-6 w-6" />
                  Take photo
                </button>
              ) : null}
              {files.length < MAX_IMAGES && !saving ? (
                <button
                  type="button"
                  onClick={() => inputRef.current?.click()}
                  className="flex aspect-square flex-col items-center justify-center rounded-md border-2 border-dashed border-surface-border text-xs font-medium text-slate-500 hover:border-brand-500 hover:text-brand-700"
                >
                  <span className="text-xl leading-none">+</span>
                  {canUseCamera ? "Gallery" : "Add more"}
                </button>
              ) : null}
            </div>
          ) : (
            <div className={`mt-1 grid gap-2 ${canUseCamera ? "grid-cols-2" : "grid-cols-1"}`}>
              {canUseCamera ? (
                <button
                  type="button"
                  onClick={() => setCameraOpen(true)}
                  className="flex w-full flex-col items-center justify-center gap-1 rounded-lg border-2 border-dashed border-surface-border px-4 py-8 text-sm text-slate-500 hover:border-brand-500 hover:text-brand-700"
                >
                  <CameraIcon className="h-7 w-7" />
                  <span className="font-medium">Take photo</span>
                  <span className="text-xs text-slate-400">Several in a row</span>
                </button>
              ) : null}
              <button
                type="button"
                onClick={() => inputRef.current?.click()}
                className="flex w-full flex-col items-center justify-center gap-1 rounded-lg border-2 border-dashed border-surface-border px-4 py-8 text-sm text-slate-500 hover:border-brand-500 hover:text-brand-700"
              >
                <KindIcon kind={kind} className="h-7 w-7" />
                <span className="font-medium">Choose from gallery</span>
                <span className="text-xs text-slate-400">Any picture - JPG, PNG, WEBP, HEIC… · up to {MAX_IMAGES}, 15 MB each</span>
              </button>
            </div>
          )}
        </div>

        <label className="block">
          <span className="text-xs font-medium text-slate-700">Note (optional)</span>
          <textarea
            value={note}
            onChange={(e) => setNote(e.target.value)}
            rows={2}
            placeholder="e.g. 42 parcels, 2 boxes damaged"
            className="mt-1 w-full rounded-md border border-surface-border px-3 py-2 text-sm outline-none focus:border-brand-500"
          />
        </label>

        {error ? <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p> : null}
      </div>
    </Modal>
  );
}

export default function ReceivingsPage() {
  const { canWrite } = usePageAccess("oms.receivings");
  // An organization with several stores sees all of them - with the store's name.
  const [grouped, setGrouped] = useState(false);
  const [receivings, setReceivings] = useState([]);
  const [counts, setCounts] = useState({});
  const [couriers, setCouriers] = useState([]);
  const [filter, setFilter] = useState("");
  // The Dispatch Hub only: its stores ([{id, name}] - null outside it), and
  // the list's store filter ("" every one, "hub" the Hub's own, or an id).
  const [hubStores, setHubStores] = useState(null);
  const [storeFilter, setStoreFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [openKind, setOpenKind] = useState(null);
  const [preview, setPreview] = useState(null); // {url, name}
  // Which load is the latest - an older one answering late (a tab clicked,
  // then another) must not put its rows back.
  const latestLoad = useRef(0);

  // quiet: keep the rows on screen while refreshing (after a save); else
  // the old tab's rows go at once and "Loading…" shows (user, 2026-12-09).
  const load = useCallback(async (kind, store, { quiet = false } = {}) => {
    const call = ++latestLoad.current;
    if (!quiet) setReceivings([]);
    setLoading(true);
    setError("");
    try {
      const data = await receivingsService.list(kind, store);
      if (call !== latestLoad.current) return;
      setReceivings(data.receivings || []);
      setCounts(data.counts || {});
      setCouriers(data.couriers || []);
      setGrouped(Boolean(data.grouped));
      setHubStores(data.hub ? data.stores || [] : null);
    } catch (err) {
      if (call !== latestLoad.current) return;
      setError(err.message || "Failed to load receivings");
    } finally {
      if (call === latestLoad.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    load(filter, storeFilter);
  }, [filter, storeFilter, load]);

  function onSaved(receiving) {
    setOpenKind(null);
    const n = receiving.images.length;
    setNotice(
      `${receiving.kind_label}${receiving.courier ? ` · ${receiving.courier}` : ""}${
        hubStores && receiving.store ? ` · ${receiving.store}` : ""
      } - ${n} picture${n === 1 ? "" : "s"} saved.`
    );
    load(filter, storeFilter, { quiet: true });
  }

  async function onRemove(receiving) {
    const n = receiving.images.length;
    if (!window.confirm(`Delete this ${receiving.kind_label} and its ${n} picture${n === 1 ? "" : "s"}?`)) return;
    setError("");
    try {
      await receivingsService.remove(receiving.id);
      setReceivings((list) => list.filter((r) => r.id !== receiving.id));
      setCounts((c) => ({ ...c, [receiving.kind]: Math.max(0, (c[receiving.kind] || 1) - 1) }));
    } catch (err) {
      setError(err.message || "Failed to delete");
    }
  }

  const total = Object.values(counts).reduce((a, b) => a + b, 0);

  return (
    <div>
      <div>
        <h1 className="text-2xl font-semibold text-slate-900">Receivings</h1>
        <p className="mt-1 text-sm text-slate-500">
          {hubStores
            ? "Pictures of what comes in at the Dispatch Hub and its stores - load sheets at pickup, returned parcels and new stock."
            : "Pictures of what comes in - load sheets at pickup, returned parcels and new stock."}
        </p>
      </div>

      {error ? <div className="mt-4 rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">{error}</div> : null}
      {notice ? <div className="mt-4 rounded-md bg-emerald-50 px-3 py-2 text-sm text-emerald-700">{notice}</div> : null}

      <div className="mt-5 grid gap-4 sm:grid-cols-3">
        {KINDS.map((kind) => (
          <button
            key={kind.key}
            type="button"
            disabled={!canWrite}
            onClick={() => {
              setNotice("");
              setOpenKind(kind.key);
            }}
            className="group flex flex-col items-start rounded-lg border border-surface-border bg-white p-4 text-left transition enabled:hover:border-brand-500 enabled:hover:shadow-sm disabled:cursor-default"
          >
            <span className="flex h-9 w-9 items-center justify-center rounded-md bg-brand-50 text-brand-800">
              <KindIcon kind={kind.key} />
            </span>
            <span className="mt-3 text-sm font-semibold text-slate-900">{kind.label}</span>
            <span className="mt-0.5 text-xs text-slate-500">{kind.hint}</span>
            <span className="mt-3 flex w-full items-center justify-between text-xs">
              <span className="text-slate-400">{counts[kind.key] || 0} saved</span>
              {canWrite ? <span className="font-medium text-brand-700 group-hover:underline">Add pictures →</span> : null}
            </span>
          </button>
        ))}
      </div>

      <div className="mt-6 rounded-lg border border-surface-border bg-white">
        <div className="flex flex-wrap items-center gap-1 border-b border-surface-border p-2">
          {[{ key: "", label: "All", count: total }, ...KINDS.map((k) => ({ ...k, count: counts[k.key] || 0 }))].map(
            (tab) => (
              <button
                key={tab.key || "all"}
                type="button"
                onClick={() => setFilter(tab.key)}
                className={`rounded-md px-3 py-1.5 text-sm font-medium ${
                  filter === tab.key ? "bg-brand-50 text-brand-800" : "text-slate-600 hover:bg-slate-50"
                }`}
              >
                {tab.label} <span className="text-xs text-slate-400">{tab.count}</span>
              </button>
            )
          )}
          {hubStores ? (
            <select
              value={storeFilter}
              onChange={(e) => setStoreFilter(e.target.value)}
              aria-label="Store"
              className="ml-auto w-full rounded-md border border-surface-border bg-white px-2 py-1.5 text-sm text-slate-700 outline-none focus:border-brand-500 sm:w-56"
            >
              <option value="">All stores + Dispatch Hub</option>
              <option value={HUB_OWNER}>Dispatch Hub only</option>
              {hubStores.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          ) : null}
        </div>
        {loading && !receivings.length ? (
          <p className="px-4 py-8 text-center text-sm text-slate-500">Loading…</p>
        ) : !receivings.length ? (
          <p className="px-4 py-8 text-center text-sm text-slate-500">
            {canWrite ? "No receivings yet - pick one of the options above to add pictures." : "No receivings yet."}
          </p>
        ) : (
          <ul className="divide-y divide-surface-border">
            {receivings.map((r) => (
              <li key={r.id} className="px-4 py-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-slate-900">
                      {KIND_LABEL[r.kind] || r.kind_label}
                      {r.courier ? <span className="text-slate-500"> · {r.courier}</span> : null}
                      {grouped && r.store ? (
                        <span className="ml-2 rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                          {r.store}
                        </span>
                      ) : null}
                    </p>
                    <p className="text-xs text-slate-500">
                      Received {formatDmy(r.received_on)} · uploaded {formatDate(r.created_at)}
                      {r.created_by_email ? ` · ${r.created_by_email}` : ""} · {r.images.length} picture
                      {r.images.length === 1 ? "" : "s"}
                    </p>
                    {r.note ? <p className="mt-1 text-sm text-slate-700">{r.note}</p> : null}
                  </div>
                  {canWrite ? (
                    <button
                      type="button"
                      onClick={() => onRemove(r)}
                      className="text-xs font-medium text-red-600 hover:underline"
                    >
                      Delete
                    </button>
                  ) : null}
                </div>
                <div className="mt-2 flex flex-wrap gap-2">
                  {r.images.map((image) => (
                    <Thumb key={image.id} image={image} onOpen={(url, name) => setPreview({ url, name })} />
                  ))}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>

      {openKind ? (
        <ReceivingModal
          kind={openKind}
          couriers={couriers}
          stores={hubStores}
          // The store the list is filtered to, if any - else the Hub's own.
          defaultStore={storeFilter || HUB_OWNER}
          onClose={() => setOpenKind(null)}
          onSaved={onSaved}
        />
      ) : null}

      {preview ? (
        <Modal open onClose={() => setPreview(null)} title={preview.name} width="max-w-4xl">
          <PicturePreview url={preview.url} name={preview.name} />
        </Modal>
      ) : null}
    </div>
  );
}
