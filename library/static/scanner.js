// Live ISBN scanner: barcodes, and printed digits inside the frame. Images never leave the device.
import * as ocr from './ocr.js';

const VENDOR = '/static/vendor/zxing-wasm-3.1.9/reader/';
const OPTIONS = {formats: ['EAN13'], tryHarder: true, tryRotate: true, tryInvert: false, maxNumberOfSymbols: 4};
const PREVIEW = 1280; // longest side of a reduced frame; every third frame is read at full size
const DIGITS_AFTER = 2000; // ms without a barcode before reading digits
let decoder;

export const available = () => Boolean(window.isSecureContext && navigator.mediaDevices?.getUserMedia);

function loadDecoder() {
  decoder ??= (async () => {
    const zxing = await import(VENDOR + 'index.js');
    await zxing.prepareZXingModule({overrides: {locateFile: name => VENDOR + name}, fireImmediately: true});
    return zxing;
  })().catch(() => {
    decoder = undefined; // the next attempt may succeed
    throw new Error('Не удалось загрузить сканер. Снимите штрихкод на фото.');
  });
  return decoder;
}

/** Copies the part of the picture under the frame. The video fills its box and is cropped (object-fit: cover). */
function cropGuide(video, guide, canvas) {
  const box = video.getBoundingClientRect(), area = guide.getBoundingClientRect();
  const scale = Math.max(box.width / video.videoWidth, box.height / video.videoHeight);
  const width = area.width / scale, height = area.height / scale;
  const x = (video.videoWidth - box.width / scale) / 2 + (area.left - box.left) / scale;
  const y = (video.videoHeight - box.height / scale) / 2 + (area.top - box.top) / scale;
  const size = Math.min(2, 1200 / width);
  canvas.width = Math.round(width * size);
  canvas.height = Math.round(height * size);
  canvas.getContext('2d', {willReadFrequently: true}).drawImage(video, x, y, width, height, 0, 0, canvas.width, canvas.height);
}

async function openCamera() {
  try {
    return await navigator.mediaDevices.getUserMedia({audio: false,
      video: {facingMode: {ideal: 'environment'}, width: {ideal: 1920}, height: {ideal: 1080}}});
  } catch (error) {
    throw new Error(error.name === 'NotAllowedError'
      ? 'Нет доступа к камере. Разрешите его в настройках сайта в браузере или снимите штрихкод на фото.'
      : error.name === 'NotFoundError' ? 'Камера не найдена.' : 'Камера не запустилась. Возможно, её занимает другое приложение.');
  }
}

/** Resolves with an ISBN other than `skip`, or null after the signal aborts. The camera is always released. */
export async function scan(video, signal, {guide, onhint, ontorch, skip}) {
  let stream;
  const release = () => { stream?.getTracks().forEach(t => t.stop()); video.srcObject = null; };
  const stopped = new Promise(resolve => signal.addEventListener('abort', () => { release(); resolve(null); }, {once: true}));
  const run = async () => {
    const loading = loadDecoder();
    loading.catch(() => {}); // reported below, after the camera
    stream = await openCamera();
    if (signal.aborted) { release(); return null; } // closed while the permission prompt was open
    const [track] = stream.getVideoTracks();
    const ended = new Promise((_, reject) => track.addEventListener('ended',
      () => reject(new Error('Камера отключилась. Откройте сканер ещё раз.')), {once: true}));
    video.srcObject = stream;
    await video.play();
    if (track.getCapabilities?.().torch) ontorch(on => track.applyConstraints({advanced: [{torch: on}]}));
    return Promise.race([ended, read(await loading), readDigits()]);
  };
  let seen = 0; // when a barcode was last in view
  const readDigits = async () => {
    const canvas = document.createElement('canvas'), reads = {};
    seen = Date.now();
    while (!signal.aborted) {
      if (Date.now() - seen > DIGITS_AFTER && video.videoWidth) {
        if (guide.hidden) { guide.hidden = false; onhint('Штрихкода нет? Поместите в рамку номер ISBN, напечатанный цифрами.'); }
        cropGuide(video, guide, canvas);
        let isbns;
        try { isbns = await ocr.read(canvas); }
        catch { guide.hidden = true; break; } // barcodes still work
        if (isbns.length > 1) onhint('В рамке несколько номеров. Оставьте один.');
        else if (isbns.length && isbns[0] === skip) onhint('Эта книга уже сохранена. Наведите камеру на следующую.');
        else if (isbns.length && (reads[isbns[0]] = (reads[isbns[0]] || 0) + 1) > 1) return isbns[0];
      }
      await new Promise(resolve => setTimeout(resolve, 150));
    }
    return new Promise(() => {}); // the barcode reader decides
  };
  const read = async zxing => {
    const canvas = document.createElement('canvas');
    const context = canvas.getContext('2d', {willReadFrequently: true});
    let previous = '';
    for (let frame = 1; !signal.aborted; frame++) {
      if (video.readyState >= 2 && video.videoWidth) {
        const longest = Math.max(video.videoWidth, video.videoHeight);
        const scale = frame % 3 ? Math.min(1, PREVIEW / longest) : 1;
        canvas.width = Math.round(video.videoWidth * scale);
        canvas.height = Math.round(video.videoHeight * scale);
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        const found = await zxing.readBarcodes(context.getImageData(0, 0, canvas.width, canvas.height), OPTIONS);
        const codes = [...new Set(found.filter(c => c.isValid).map(c => c.text))];
        const isbns = codes.filter(c => /^97[89]\d{10}$/.test(c));
        if (codes.length) { seen = Date.now(); guide.hidden = true; }
        if (isbns.length > 1) onhint('В кадре несколько книг. Оставьте одну.');
        else if (isbns.length && isbns[0] === skip) onhint('Эта книга уже сохранена. Наведите камеру на следующую.');
        else if (isbns.length && isbns[0] === previous) return isbns[0]; // two reads must agree
        else if (codes.length && !isbns.length) onhint('Это не ISBN. Найдите код, который начинается с 978 или 979, или номер ISBN цифрами.');
        if (isbns.length === 1) previous = isbns[0];
        else if (isbns.length) previous = '';
      }
      await new Promise(resolve => setTimeout(resolve, 80));
    }
    return null;
  };
  try { return await Promise.race([stopped, run()]); }
  finally { release(); }
}
