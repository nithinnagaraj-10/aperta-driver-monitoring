// pdf.js - a small PDF 1.4 writer: text in the standard Helvetica fonts, lines,
// rectangles, polylines and JPEG images. Enough for the session report, with no
// library and nothing leaving the browser. Coordinates are in points from the
// top-left of an A4 page (the writer flips them to PDF's bottom-left origin).

export const A4 = { w: 595.28, h: 841.89 };

// Advance widths (1/1000 em) for ASCII 32..126, from the Helvetica AFM files.
const W_REG = [278,278,355,556,556,889,667,191,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,278,278,584,584,584,556,1015,667,667,722,722,667,611,778,722,278,500,667,556,833,722,778,667,778,722,667,611,722,667,944,667,667,611,278,278,278,469,556,333,556,556,500,556,556,278,556,556,222,222,500,222,833,556,556,556,556,333,500,278,556,500,722,500,500,500,334,260,334,584];
const W_BOLD = [278,333,474,556,556,889,722,238,333,333,389,584,278,333,278,278,556,556,556,556,556,556,556,556,556,556,333,333,584,584,584,611,975,722,722,722,722,667,611,778,722,278,556,722,611,833,722,778,667,778,722,667,611,722,667,944,667,667,611,333,278,333,584,556,333,556,611,556,611,556,333,611,611,278,278,556,278,889,611,611,611,611,389,556,333,611,556,778,556,556,500,389,280,389,584];
// The few non-ASCII characters the report uses, mapped to WinAnsi bytes and widths.
const EXTRA = { "·": [0xb7, 278], "–": [0x96, 556], "—": [0x97, 1000], "×": [0xd7, 584], "°": [0xb0, 400], "“": [0x93, 333], "”": [0x94, 333], "’": [0x92, 222], "‘": [0x91, 222], "…": [0x85, 1000], "é": [0xe9, 556], "±": [0xb1, 584] };
const SUBST = { "→": "->", "≥": ">=", "≤": "<=", "✓": "", "✕": "x", " ": " " };

function clean(str) {
  let out = "";
  for (const ch of String(str ?? "")) out += SUBST[ch] ?? ch;
  return out;
}
export function textWidth(str, size, bold = false) {
  const t = bold ? W_BOLD : W_REG;
  let w = 0;
  for (const ch of clean(str)) {
    const c = ch.charCodeAt(0);
    w += c >= 32 && c <= 126 ? t[c - 32] : EXTRA[ch] ? EXTRA[ch][1] : 556;
  }
  return (w * size) / 1000;
}
/** Greedy word wrap to `maxW` points. */
export function wrap(str, size, maxW, bold = false) {
  const lines = [];
  for (const para of clean(str).split("\n")) {
    let line = "";
    for (const word of para.split(/\s+/).filter(Boolean)) {
      const next = line ? `${line} ${word}` : word;
      if (textWidth(next, size, bold) <= maxW || !line) line = next;
      else { lines.push(line); line = word; }
    }
    lines.push(line);
  }
  return lines;
}
function pdfString(str) {
  let out = "(";
  for (const ch of clean(str)) {
    const c = ch.charCodeAt(0);
    if (ch === "(" || ch === ")" || ch === "\\") out += "\\" + ch;
    else if (c >= 32 && c <= 126) out += ch;
    else if (EXTRA[ch]) out += "\\" + EXTRA[ch][0].toString(8).padStart(3, "0");
    else out += "?";
  }
  return out + ")";
}
const num = (v) => (Math.round(v * 100) / 100).toString();
function rgb(hex) {
  const h = hex.replace("#", "");
  return [0, 2, 4].map((i) => num(parseInt(h.slice(i, i + 2), 16) / 255)).join(" ");
}

/** JPEG bytes -> { width, height, components } from the SOF marker. */
export function jpegInfo(bytes) {
  if (bytes[0] !== 0xff || bytes[1] !== 0xd8) return null;
  let i = 2;
  while (i + 9 < bytes.length) {
    if (bytes[i] !== 0xff) { i++; continue; }
    const marker = bytes[i + 1], len = (bytes[i + 2] << 8) | bytes[i + 3];
    if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) {
      return { height: (bytes[i + 5] << 8) | bytes[i + 6], width: (bytes[i + 7] << 8) | bytes[i + 8], components: bytes[i + 9] };
    }
    i += 2 + len;
  }
  return null;
}
export function dataUrlBytes(url) {
  const b64 = String(url).split(",")[1] || "";
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export class PdfDoc {
  constructor() { this.pages = []; this.images = []; this.addPage(); }
  addPage() { this.page = { ops: [], images: new Set() }; this.pages.push(this.page); return this; }
  get pageCount() { return this.pages.length; }
  usePage(i) { this.page = this.pages[i]; return this; }
  Y(y) { return A4.h - y; }

  /** y is the text baseline, measured from the top of the page. */
  text(x, y, str, { size = 10, bold = false, color = "#111111", align = "left" } = {}) {
    const s = clean(str);
    let tx = x;
    if (align !== "left") { const w = textWidth(s, size, bold); tx = align === "right" ? x - w : x - w / 2; }
    this.page.ops.push(`BT /${bold ? "F2" : "F1"} ${num(size)} Tf ${rgb(color)} rg ${num(tx)} ${num(this.Y(y))} Td ${pdfString(s)} Tj ET`);
    return this;
  }
  line(x1, y1, x2, y2, { width = 1, color = "#000000", cap = 0 } = {}) {
    this.page.ops.push(`${num(width)} w ${cap} J ${rgb(color)} RG ${num(x1)} ${num(this.Y(y1))} m ${num(x2)} ${num(this.Y(y2))} l S`);
    return this;
  }
  rect(x, y, w, h, { fill = null, stroke = null, width = 1, opacity = 1 } = {}) {
    const g = opacity < 1 ? `/GS${Math.round(opacity * 100)} gs ` : "";
    if (opacity < 1) (this.alphas ||= new Set()).add(Math.round(opacity * 100));
    const ops = [`q ${g}`];
    if (fill) ops.push(`${rgb(fill)} rg`);
    if (stroke) ops.push(`${num(width)} w ${rgb(stroke)} RG`);
    ops.push(`${num(x)} ${num(this.Y(y + h))} ${num(w)} ${num(h)} re ${fill && stroke ? "B" : fill ? "f" : "S"} Q`);
    this.page.ops.push(ops.join(" "));
    return this;
  }
  /** Rounded rectangle (fill only), for badges and stat boxes. */
  roundRect(x, y, w, h, r, fill) {
    const k = 0.5523 * r, X = x, Yt = this.Y(y), Yb = this.Y(y + h);
    this.page.ops.push(`q ${rgb(fill)} rg ${num(X + r)} ${num(Yt)} m ${num(X + w - r)} ${num(Yt)} l ${num(X + w - r + k)} ${num(Yt)} ${num(X + w)} ${num(Yt - r + k)} ${num(X + w)} ${num(Yt - r)} c ` +
      `${num(X + w)} ${num(Yb + r)} l ${num(X + w)} ${num(Yb + r - k)} ${num(X + w - r + k)} ${num(Yb)} ${num(X + w - r)} ${num(Yb)} c ${num(X + r)} ${num(Yb)} l ` +
      `${num(X + r - k)} ${num(Yb)} ${num(X)} ${num(Yb + r - k)} ${num(X)} ${num(Yb + r)} c ${num(X)} ${num(Yt - r)} l ${num(X)} ${num(Yt - r + k)} ${num(X + r - k)} ${num(Yt)} ${num(X + r)} ${num(Yt)} c f Q`);
    return this;
  }
  /** points: [[x,y]|null,...]; null breaks the line. */
  polyline(points, { width = 1, color = "#000000" } = {}) {
    let d = "", pen = false;
    for (const p of points) {
      if (!p) { pen = false; continue; }
      d += `${num(p[0])} ${num(this.Y(p[1]))} ${pen ? "l" : "m"} `;
      pen = true;
    }
    if (d) this.page.ops.push(`${num(width)} w 1 J 1 j ${rgb(color)} RG ${d}S`);
    return this;
  }
  circle(cx, cy, r, { fill = null, stroke = null, width = 1 } = {}) {
    const k = 0.5523 * r, X = cx, Y = this.Y(cy);
    const path = `${num(X + r)} ${num(Y)} m ${num(X + r)} ${num(Y + k)} ${num(X + k)} ${num(Y + r)} ${num(X)} ${num(Y + r)} c ${num(X - k)} ${num(Y + r)} ${num(X - r)} ${num(Y + k)} ${num(X - r)} ${num(Y)} c ` +
      `${num(X - r)} ${num(Y - k)} ${num(X - k)} ${num(Y - r)} ${num(X)} ${num(Y - r)} c ${num(X + k)} ${num(Y - r)} ${num(X + r)} ${num(Y - k)} ${num(X + r)} ${num(Y)} c`;
    const style = [fill ? `${rgb(fill)} rg` : "", stroke ? `${num(width)} w ${rgb(stroke)} RG` : ""].join(" ");
    this.page.ops.push(`q ${style} ${path} ${fill && stroke ? "B" : fill ? "f" : "S"} Q`);
    return this;
  }
  /** Draws a JPEG (bytes) into the box; returns false if the bytes are not a usable JPEG. */
  image(bytes, x, y, w, h) {
    const info = jpegInfo(bytes);
    if (!info || !info.width || !info.height) return false;
    const id = this.images.length;
    this.images.push({ bytes, ...info });
    this.page.images.add(id);
    this.page.ops.push(`q ${num(w)} 0 0 ${num(h)} ${num(x)} ${num(this.Y(y + h))} cm /Im${id} Do Q`);
    return true;
  }

  toBlob(title = "Aperta report") {
    const enc = (s) => { const b = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) b[i] = s.charCodeAt(i) & 0xff; return b; };
    const chunks = [], offsets = [];
    let size = 0;
    const push = (b) => { chunks.push(b); size += b.length; };
    push(enc("%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"));
    // object numbers: 1 catalog, 2 pages, 3 F1, 4 F2, 5 info, then images, then page+content pairs
    const nImg = this.images.length, firstImg = 6, firstPage = firstImg + nImg;
    const pageIds = this.pages.map((_, i) => firstPage + i * 2);
    const total = firstPage + this.pages.length * 2 - 1;
    const obj = (n, body) => { offsets[n] = size; push(enc(`${n} 0 obj\n`)); for (const b of [].concat(body)) push(typeof b === "string" ? enc(b) : b); push(enc("\nendobj\n")); };
    obj(1, "<< /Type /Catalog /Pages 2 0 R >>");
    obj(2, `<< /Type /Pages /Count ${this.pages.length} /Kids [${pageIds.map((n) => `${n} 0 R`).join(" ")}] >>`);
    obj(3, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>");
    obj(4, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>");
    obj(5, `<< /Title ${pdfString(title)} /Producer (Aperta web app) >>`);
    this.images.forEach((im, i) => obj(firstImg + i, [
      `<< /Type /XObject /Subtype /Image /Width ${im.width} /Height ${im.height} /ColorSpace /${im.components === 1 ? "DeviceGray" : im.components === 4 ? "DeviceCMYK" : "DeviceRGB"} ` +
      `/BitsPerComponent 8 /Filter /DCTDecode /Length ${im.bytes.length} >>\nstream\n`, im.bytes, "\nendstream"]));
    const gs = [...(this.alphas || [])].map((a) => `/GS${a} << /ca ${a / 100} /CA ${a / 100} >>`).join(" ");
    this.pages.forEach((p, i) => {
      const content = enc(p.ops.join("\n"));
      const xo = [...p.images].map((id) => `/Im${id} ${firstImg + id} 0 R`).join(" ");
      obj(pageIds[i], `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${A4.w} ${A4.h}] /Contents ${pageIds[i] + 1} 0 R ` +
        `/Resources << /Font << /F1 3 0 R /F2 4 0 R >>${xo ? ` /XObject << ${xo} >>` : ""}${gs ? ` /ExtGState << ${gs} >>` : ""} >> >>`);
      obj(pageIds[i] + 1, [`<< /Length ${content.length} >>\nstream\n`, content, "\nendstream"]);
    });
    const xref = size;
    let x = `xref\n0 ${total + 1}\n0000000000 65535 f \n`;
    for (let n = 1; n <= total; n++) x += `${String(offsets[n]).padStart(10, "0")} 00000 n \n`;
    push(enc(`${x}trailer\n<< /Size ${total + 1} /Root 1 0 R /Info 5 0 R >>\nstartxref\n${xref}\n%%EOF\n`));
    return new Blob(chunks, { type: "application/pdf" });
  }
}
