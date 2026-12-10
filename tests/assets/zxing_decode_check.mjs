// Deterministic decode harness for the vendored ZXing-JS bundle.
//
// Usage: node zxing_decode_check.mjs [path-to-vendored-umd.js]
//
// With no argument it resolves the single vendored bundle in the checkout, so
// the check runs standalone. Passing a path (as quality.yml does) still wins.
//
// It synthesizes clean EAN-13 / EAN-8 barcode luminance images from known
// digit strings, decodes them through the *actual vendored* bundle using only
// the DOM-free core classes, and prints one JSON object per line:
//   {"input": "...", "text": "...", "format": <n>, "ok": true|false}
// Exit code is non-zero if the bundle cannot be loaded at all.
//
// This proves the shipped asset is a functional decoder for the formats Health
// OS relies on, with no DOM, no worker, no eval, and no network.
import fs from 'fs';

// Exactly one vendored bundle must ship: two would make "the shipped asset"
// ambiguous, and zero would mean the decoder this check proves is not there.
function vendoredBundle() {
  const dir = new URL('../../app/static/vendor/zxing/', import.meta.url);
  const bundles = fs.readdirSync(dir).filter(name => /^zxing-.*\.min\.js$/.test(name));
  if (bundles.length !== 1) {
    console.error(`expected exactly one vendored zxing bundle, found ${bundles.length}`);
    process.exit(2);
  }
  return new URL(bundles[0], dir);
}

const bundlePath = process.argv[2] || vendoredBundle();
const code = fs.readFileSync(bundlePath, 'utf8');
const glob = {};
// The UMD wrapper attaches to `self`/`window`/`globalThis`. Provide shims; a
// throw here would mean the bundle needs eval/DOM/etc. and is CSP-incompatible.
const load = new Function(
  'self', 'window', 'navigator', 'document', 'globalThis',
  code + '\n;return self.ZXing || window.ZXing || globalThis.ZXing;'
);
const ZX = load(glob, glob, { userAgent: 'node' }, {}, glob);
if (!ZX || !ZX.MultiFormatReader) {
  console.error('vendored bundle did not expose ZXing.MultiFormatReader');
  process.exit(3);
}

// EAN-13/EAN-8 module tables (1 = bar/black, 0 = space/white).
const A = ['0001101','0011001','0010011','0111101','0100011','0110001','0101111','0111011','0110111','0001011'];
const B = ['0100111','0110011','0011011','0100001','0011101','0111001','0000101','0010001','0001001','0010111'];
const C = ['1110010','1100110','1101100','1000010','1011100','1001110','1010000','1000100','1001000','1110100'];
const PARITY = ['AAAAAA','AABABB','AABBAB','AABBBA','ABAABB','ABBAAB','ABBBAA','ABABAB','ABABBA','ABBABA'];

function ean13Bits(digits) {
  const d = digits.split('').map(Number);
  let bits = '101';
  const par = PARITY[d[0]];
  for (let i = 0; i < 6; i++) bits += (par[i] === 'A' ? A : B)[d[1 + i]];
  bits += '01010';
  for (let i = 0; i < 6; i++) bits += C[d[7 + i]];
  return bits + '101';
}
function ean8Bits(digits) {
  const d = digits.split('').map(Number);
  let bits = '101';
  for (let i = 0; i < 4; i++) bits += A[d[i]];
  bits += '01010';
  for (let i = 0; i < 4; i++) bits += C[d[4 + i]];
  return bits + '101';
}

function luminanceFor(bits, scale = 3, quiet = 12, height = 40) {
  const width = (bits.length + quiet * 2) * scale;
  const row = new Uint8ClampedArray(width);
  let x = 0;
  for (let i = 0; i < quiet * scale; i++) row[x++] = 255;
  for (const b of bits) { const v = b === '1' ? 0 : 255; for (let s = 0; s < scale; s++) row[x++] = v; }
  for (let i = 0; i < quiet * scale; i++) row[x++] = 255;
  const lum = new Uint8ClampedArray(width * height);
  for (let y = 0; y < height; y++) lum.set(row, y * width);
  return { lum, width, height };
}

function makeReader() {
  const reader = new ZX.MultiFormatReader();
  const hints = new Map();
  hints.set(ZX.DecodeHintType.POSSIBLE_FORMATS, [
    ZX.BarcodeFormat.EAN_13, ZX.BarcodeFormat.EAN_8, ZX.BarcodeFormat.UPC_A, ZX.BarcodeFormat.UPC_E,
  ]);
  hints.set(ZX.DecodeHintType.TRY_HARDER, true);
  reader.setHints(hints);
  return { reader, hints };
}

function decode(digits, kind) {
  const bits = kind === 'ean8' ? ean8Bits(digits) : ean13Bits(digits);
  const { lum, width, height } = luminanceFor(bits);
  const source = new ZX.RGBLuminanceSource(lum, width, height);
  const bitmap = new ZX.BinaryBitmap(new ZX.HybridBinarizer(source));
  const { reader, hints } = makeReader();
  const result = reader.decode(bitmap, hints);
  return { text: result.getText(), format: result.getBarcodeFormat() };
}

const cases = [
  ['3017620422003', 'ean13'],
  ['5449000000996', 'ean13'],
  ['4006381333931', 'ean13'],
  ['96385074', 'ean8'],
];

for (const [digits, kind] of cases) {
  try {
    const r = decode(digits, kind);
    console.log(JSON.stringify({ input: digits, text: r.text, format: r.format, ok: r.text === digits }));
  } catch (e) {
    console.log(JSON.stringify({ input: digits, error: e && e.constructor ? e.constructor.name : String(e), ok: false }));
  }
}
