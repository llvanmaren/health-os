/*
 * Health OS live barcode scanner.
 *
 * Owns the camera (getUserMedia, environment-facing) and decodes frames on the
 * main thread using the locally vendored, pinned ZXing-JS engine
 * (app/static/vendor/zxing/). It deliberately does NOT use ZXing's own
 * BrowserMultiFormatReader.decodeFromVideoDevice, so ZXing never opens or holds
 * a MediaStream: the camera lifecycle and guaranteed track cleanup stay entirely
 * here. Works on iPhone Safari (no BarcodeDetector required).
 *
 * Privacy/security: no third-party network, no Web Worker, no eval, no
 * WebAssembly — runs under the app CSP (script-src 'self') unchanged. The one
 * request this file makes is for the same-origin, SRI-pinned decoder below, and
 * only on the first scanner open. Manual barcode entry (in index.html) is the
 * permanent fallback for every failure path below.
 */
(function () {
  'use strict';

  // The decoder is ~1.1 MB of parse work that only a scanning session needs, so
  // the shell no longer loads it: it is fetched on the first start(), with the
  // same pinned file and the same SRI digest index.html used to carry. The
  // service worker still precaches it, so a scan works offline after one visit.
  var DECODER_SRC = '/static/vendor/zxing/zxing-0.21.3.min.js';
  var DECODER_INTEGRITY = 'sha256-18yPad1wvc86wAya5XK/KsufQTK6N5xy34QuTbkYZS0=';
  var decoderLoad = null;       // the one in-flight/settled load, never repeated
  var decoderUnavailable = false; // a failed load degrades to manual entry

  var DECODE_INTERVAL_MS = 200; // throttle: ~5 decode attempts per second
  var CONFIRM_REPEATS = 2;      // duplicate-scan suppression: require N equal reads
  var MAX_FRAME_WIDTH = 1024;   // downscale wide frames to keep decoding responsive

  var stream = null;   // the live MediaStream we are responsible for stopping
  var video = null;
  var canvas = null;
  var ctx = null;
  var reader = null;
  var hints = null;
  var timer = null;
  var active = false;
  var lastCode = null;      // candidate being confirmed across consecutive reads
  var lastCodeCount = 0;
  var emitted = false;      // a code has been accepted this session (emit once)
  var callbacks = {};
  var onVisibilityBound = null;
  var onPageHideBound = null;

  function hasCamera() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia) &&
      window.isSecureContext !== false;
  }
  function hasDecoder() {
    return !!(window.ZXing && window.ZXing.MultiFormatReader);
  }
  // Supported means "a scan can be attempted": the decoder is either already
  // here or still loadable. Only a failed load reports the scanner unsupported,
  // which is exactly when the UI must fall back to manual entry.
  function isSupported() {
    return hasCamera() && (hasDecoder() || !decoderUnavailable);
  }
  function loadDecoder() {
    if (hasDecoder()) return Promise.resolve(true);
    if (decoderLoad) return decoderLoad;
    decoderLoad = new Promise(function (resolve) {
      var script = document.createElement('script');
      script.src = DECODER_SRC;
      script.integrity = DECODER_INTEGRITY;  // same-origin SRI: bytes are pinned
      script.async = true;
      script.onload = function () {
        if (!hasDecoder()) decoderUnavailable = true;
        resolve(hasDecoder());
      };
      script.onerror = function () {
        decoderUnavailable = true;
        decoderLoad = null;                   // a later open may retry once more
        resolve(false);
      };
      document.head.appendChild(script);
    });
    return decoderLoad;
  }

  function status(state) { if (callbacks.onStatus) callbacks.onStatus(state); }
  function fail(reason) { if (callbacks.onError) callbacks.onError(reason); }

  function buildReader() {
    var ZX = window.ZXing;
    var r = new ZX.MultiFormatReader();
    var h = new Map();
    // Restrict to the packaged-food symbologies we support; nothing else is tried.
    h.set(ZX.DecodeHintType.POSSIBLE_FORMATS, [
      ZX.BarcodeFormat.EAN_13, ZX.BarcodeFormat.EAN_8,
      ZX.BarcodeFormat.UPC_A, ZX.BarcodeFormat.UPC_E
    ]);
    h.set(ZX.DecodeHintType.TRY_HARDER, true);
    r.setHints(h);
    return { reader: r, hints: h };
  }

  // --- throttled decode loop -------------------------------------------------
  function scheduleNext() {
    if (!active) return;
    timer = window.setTimeout(tick, DECODE_INTERVAL_MS);
  }

  function tick() {
    if (!active) return;
    try {
      decodeFrame();
    } catch (err) {
      // No barcode in this frame (NotFound/Checksum/Format) — keep scanning.
    }
    scheduleNext();
  }

  function decodeFrame() {
    if (!video || video.readyState < 2 || !video.videoWidth) return;
    var ZX = window.ZXing;
    var vw = video.videoWidth, vh = video.videoHeight;
    var scale = Math.min(1, MAX_FRAME_WIDTH / vw);
    var w = Math.max(1, Math.round(vw * scale));
    var h = Math.max(1, Math.round(vh * scale));
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    ctx.drawImage(video, 0, 0, w, h);
    var source = new ZX.HTMLCanvasElementLuminanceSource(canvas);
    var bitmap = new ZX.BinaryBitmap(new ZX.HybridBinarizer(source));
    var result;
    try {
      result = reader.decode(bitmap, hints);
    } catch (err) {
      return; // normal "no code found" outcome while hunting
    }
    if (!result) return;
    var text = String(result.getText() || '').replace(/\D/g, '');
    if (text.length < 8) return;
    confirmCode(text);
  }

  // Duplicate-scan suppression: only accept a code after CONFIRM_REPEATS
  // consecutive identical reads, and emit at most once per scanning session.
  function confirmCode(code) {
    if (emitted) return;
    if (code === lastCode) {
      lastCodeCount += 1;
    } else {
      lastCode = code;
      lastCodeCount = 1;
    }
    if (lastCodeCount < CONFIRM_REPEATS) return;
    emitted = true;
    var onDetected = callbacks.onDetected;
    stop();                       // release the camera immediately on a good read
    if (onDetected) onDetected(code);
  }

  // --- lifecycle -------------------------------------------------------------
  function start(opts) {
    opts = opts || {};
    stop(true);                   // idempotent: never stack cameras or loops
    callbacks = opts;
    video = opts.video || null;
    if (!video) { fail('novideo'); return Promise.resolve(false); }
    if (!hasCamera()) { fail('unsupported'); return Promise.resolve(false); }
    // Fetch the decoder before asking for the camera, so a failed load never
    // opens a camera it cannot use.
    return loadDecoder().then(function (ready) {
      // Superseded or stopped while the decoder was loading: do nothing.
      if (callbacks !== opts || video !== opts.video) return false;
      if (!ready) { fail('decoder'); return false; }
      return beginCapture(opts);
    });
  }

  function beginCapture(opts) {
    canvas = canvas || document.createElement('canvas');
    ctx = ctx || canvas.getContext('2d', { willReadFrequently: true });
    var built = buildReader();
    reader = built.reader;
    hints = built.hints;
    lastCode = null; lastCodeCount = 0; emitted = false;

    var constraints = {
      audio: false,
      video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } }
    };
    return navigator.mediaDevices.getUserMedia(constraints).then(function (s) {
      // If the caller stopped/superseded us while the permission prompt was open,
      // do not leak the freshly granted camera.
      if (callbacks !== opts || video !== opts.video) {
        s.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
        return false;
      }
      stream = s;
      active = true;
      video.setAttribute('playsinline', '');
      video.muted = true;
      video.srcObject = s;
      addBackgroundGuards();
      var playing = video.play();
      if (playing && playing.catch) playing.catch(function () {});
      status('scanning');
      scheduleNext();
      return true;
    }).catch(function (err) {
      releaseStream();
      fail(mapCameraError(err));
      return false;
    });
  }

  function mapCameraError(err) {
    var name = (err && err.name) || '';
    if (name === 'NotAllowedError' || name === 'SecurityError' || name === 'PermissionDeniedError') return 'permission';
    if (name === 'NotFoundError' || name === 'DevicesNotFoundError' || name === 'OverconstrainedError') return 'nocamera';
    if (name === 'NotReadableError' || name === 'TrackStartError' || name === 'AbortError') return 'busy';
    return 'camera';
  }

  function releaseStream() {
    if (stream) {
      stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
      stream = null;
    }
    if (video) {
      try { video.pause(); } catch (e) {}
      try { video.srcObject = null; } catch (e) {}
    }
  }

  // Public stop(). `silent` keeps callbacks (used by start()'s idempotent reset);
  // an external stop() clears them so a pending getUserMedia cannot resurrect.
  function stop(silent) {
    active = false;
    if (timer) { window.clearTimeout(timer); timer = null; }
    removeBackgroundGuards();
    releaseStream();
    lastCode = null; lastCodeCount = 0;
    if (!silent) { callbacks = {}; video = null; }
  }

  // Guarantee the camera is released when the tab is hidden/backgrounded or the
  // page is being torn down — iOS Safari does not reliably stop tracks otherwise.
  function addBackgroundGuards() {
    onVisibilityBound = function () { if (document.hidden) stop(); };
    onPageHideBound = function () { stop(); };
    document.addEventListener('visibilitychange', onVisibilityBound);
    window.addEventListener('pagehide', onPageHideBound);
  }
  function removeBackgroundGuards() {
    if (onVisibilityBound) { document.removeEventListener('visibilitychange', onVisibilityBound); onVisibilityBound = null; }
    if (onPageHideBound) { window.removeEventListener('pagehide', onPageHideBound); onPageHideBound = null; }
  }

  window.HealthOSScanner = {
    isSupported: isSupported,
    hasCamera: hasCamera,
    hasDecoder: hasDecoder,
    start: start,
    stop: stop,
    formats: ['EAN_13', 'EAN_8', 'UPC_A', 'UPC_E']
  };
})();
