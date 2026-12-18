// Makes a phone photo small enough to upload quickly, before it leaves the
// browser (user, 2026-12-18: "pictures upload to bunny takes much time").
// Receivings photos averaged ~2 MB at full size, and sending them over a
// mobile or office uplink was the slow part (the server and Bunny are both in
// Singapore, 15 ms apart). 2000 px on the long side keeps a load sheet's
// small print readable; JPEG at 0.82 brings a typical photo to ~300-500 KB.
//
// Anything that can't be shrunk here goes up as it is: a picture already
// small, an animated GIF, a format this browser can't open (HEIC on Windows
// Chrome) - the server accepts those exactly as before.

const MAX_SIDE = 2000;
const QUALITY = 0.82;
// Smaller than this already uploads quickly - left as it is.
const SKIP_BELOW_BYTES = 500 * 1024;

async function decode(file) {
  // createImageBitmap honours the photo's rotation (EXIF) with this option;
  // older browsers that don't take options fall back to an <img>, which
  // every current browser draws the right way up too.
  if (typeof createImageBitmap === "function") {
    try {
      return await createImageBitmap(file, { imageOrientation: "from-image" });
    } catch {
      // Fall through to the <img> route.
    }
  }
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.decoding = "async";
    img.src = url;
    await img.decode();
    return img;
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** `file`, shrunk to a JPEG of at most MAX_SIDE px - or `file` itself when
 * it's small already, can't be read here, or wouldn't come out smaller. */
export async function shrinkImage(file) {
  if (!file || typeof document === "undefined") return file;
  const type = (file.type || "").toLowerCase();
  if (!type.startsWith("image/") || type === "image/gif" || type === "image/svg+xml") return file;
  if (file.size < SKIP_BELOW_BYTES) return file;
  try {
    const picture = await decode(file);
    const width = picture.width || picture.naturalWidth;
    const height = picture.height || picture.naturalHeight;
    if (!width || !height) return file;
    const scale = Math.min(1, MAX_SIDE / Math.max(width, height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    const ctx = canvas.getContext("2d");
    // A transparent PNG goes on white, not black, as a JPEG.
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(picture, 0, 0, canvas.width, canvas.height);
    picture.close?.();
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", QUALITY));
    canvas.width = canvas.height = 0; // frees the pixels at once on phones
    if (!blob || blob.size >= file.size) return file;
    const base = (file.name || "picture").replace(/\.[^.]+$/, "") || "picture";
    return new File([blob], `${base}.jpg`, { type: "image/jpeg", lastModified: file.lastModified || Date.now() });
  } catch {
    return file;
  }
}
