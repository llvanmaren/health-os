# Vendored: ZXing-JS (`@zxing/library`)

This directory contains a **pinned, locally served** copy of the ZXing-JS barcode
decoder. It is used only as an **offline, in-browser decode engine** for live
barcode scanning in the Nutrition capture flow (`app/static/scanner.js`). Health OS
owns the camera (`getUserMedia`) and frame capture; this library only turns a
canvas frame into a decoded EAN/UPC number. **It performs no network I/O.**

## Why vendored (not a CDN)

- This is private health-data infrastructure. Runtime dependencies must be
  auditable, pinned, and served from our own origin — no third-party runtime
  fetch and no third-party data transmission.
- The existing Content-Security-Policy is intentionally tight:
  `script-src 'self' 'unsafe-inline'` (no `unsafe-eval`, no `wasm-unsafe-eval`,
  no worker `blob:`). This bundle is **pure JavaScript**, decodes on the main
  thread, and contains no `eval`, `new Function`, `Worker`, `importScripts`, or
  `WebAssembly` — so it runs under the current CSP **unchanged**. See
  `tests/test_static_scanner.py` for the enforced static assertions.

## Provenance

| Field | Value |
| --- | --- |
| Package | `@zxing/library` |
| Version | `0.21.3` (pinned) |
| File | `zxing-0.21.3.min.js` (UMD build, upstream `umd/index.min.js`) |
| Upstream source | https://unpkg.com/@zxing/library@0.21.3/umd/index.min.js |
| Project | https://github.com/zxing-js/library |
| Retrieved | 2026-07-11 |
| Size | 336008 bytes |
| SHA-256 (hex) | `d7cc8f69dd70bdcf3ac00c9ae572bf2acb9f4132ba379c72df842e4db918652d` |
| SRI (sha256) | `sha256-18yPad1wvc86wAya5XK/KsufQTK6N5xy34QuTbkYZS0=` |
| SRI (sha384) | `sha384-BzBxP10ZE72aitqj5UMmUsbKFliP/DZqA8Wq+BNNhlIJDGoEd1tpkMYXOg9+n6sB` |

The SHA-256 matches the upstream unpkg `content-digest` response header for the
pinned artifact, confirming the vendored bytes are byte-identical to the release.
The same SHA-256 is asserted in `tests/test_static_scanner.py` so any drift or
tampering fails CI. `zxing-0.21.3.min.js` is also referenced from
`app/static/index.html` with an `integrity="sha256-..."` Subresource-Integrity
attribute for defense-in-depth.

## License

Upstream ships a permissive license. There is a known cosmetic discrepancy in the
package metadata, documented here for accuracy:

- `package.json` declares `"license": "MIT"`.
- The distributed `LICENSE` file (retained here verbatim as `./LICENSE`) is the
  **Apache License 2.0**.

Both MIT and Apache-2.0 are permissive and place no copyleft obligation on this
private, self-hosted, non-redistributed application. We retain the upstream
`LICENSE` verbatim and attribute the ZXing-JS project. No source modifications
were made to the vendored bundle.

## What Health OS uses from it

Only the core, DOM-free decode classes (via the UMD global `ZXing`):
`MultiFormatReader`, `HTMLCanvasElementLuminanceSource`, `HybridBinarizer`,
`BinaryBitmap`, `DecodeHintType`, `BarcodeFormat`, `NotFoundException`.
Decoding is constrained to `EAN_13`, `EAN_8`, `UPC_A`, `UPC_E`. We deliberately
do **not** use `BrowserMultiFormatReader.decodeFromVideoDevice`, so ZXing never
opens or holds a `MediaStream`; camera lifecycle and track cleanup stay entirely
under Health OS control in `scanner.js`.

## How to update

1. Download the new pinned UMD build from unpkg for the target version.
2. Re-run the CSP-hostile-construct scan (no `eval`/`new Function`/`Worker`/
   `importScripts`/`WebAssembly`/`blob:`).
3. Recompute the SHA-256/SRI hashes and update this README, the
   `integrity="..."` attribute in `index.html`, the pinned hash in
   `tests/test_static_scanner.py`, and the filename + service-worker cache list.
4. Run `python3 -m pytest -q` (the decode + static assertions must stay green).
