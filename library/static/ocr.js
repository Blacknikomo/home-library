// Reads ISBNs printed as digits. Runs in the browser; images never leave the device.
const VENDOR = new URL('/static/vendor/tesseract-7.0.0/', location.href).href;
const PHOTO = 2400; // longest side of a photo given to the recogniser
let engine;

function load() {
  engine ??= (async () => {
    const {default: tesseract} = await import(VENDOR + 'tesseract.esm.min.js');
    const worker = await tesseract.createWorker('eng', 1, {workerPath: VENDOR + 'worker.min.js',
      corePath: VENDOR + 'tesseract-core-simd-lstm.wasm.js', langPath: VENDOR.slice(0, -1),
      workerBlobURL: false, cacheMethod: 'none', errorHandler: () => {}});
    await worker.setParameters({tessedit_pageseg_mode: '11'}); // sparse text: the line may be anywhere
    return worker;
  })().catch(error => { engine = undefined; throw error; });
  return engine;
}

const check13 = s => [...s].reduce((sum, c, i) => sum + Number(c) * (i % 2 ? 3 : 1), 0) % 10 === 0;
const check10 = s => [...s].reduce((sum, c, i) => sum + (c === 'X' ? 10 : Number(c)) * (10 - i), 0) % 11 === 0;
function to13(s) {
  const body = '978' + s.slice(0, 9);
  return [...'0123456789'].map(d => body + d).find(check13);
}

/** Valid ISBNs in recognised text, as ISBN-13. Ten digits count only after the word ISBN,
 * whose first letter may be cut off by the frame. */
export function parse(text) {
  const found = new Set();
  const line = text.toUpperCase().replace(/[\u2010-\u2015\u2212~]/g, '-').replace(/\u0425/g, 'X')
    .replace(/(?<=[\d-] ?)[OQ](?=[\d -]|$)/gm, '0').replace(/(?<=[\d-] ?)[IL|](?=[\d -]|$)/gm, '1');
  for (const [raw] of line.matchAll(/(?<!\d)9[ -]?7[ -]?[89](?:[ .-]{0,3}\d){10}(?!\d)/g)) {
    const code = raw.replace(/\D/g, '');
    if (check13(code)) found.add(code);
  }
  for (const [, raw] of line.matchAll(/[S5$][B8][NH](?:[ -]?10)?[^\dA-Z\n]{0,4}(\d(?:[ .-]{0,3}\d){8}[ .-]{0,3}[\dX])(?![ .-]?\d)/g)) {
    const code = raw.replace(/[^\dX]/g, '');
    if (check10(code)) found.add(to13(code));
  }
  return [...found];
}

export async function read(canvas) {
  const worker = await load();
  return parse((await worker.recognize(canvas)).data.text);
}

export async function readPhoto(file) {
  const image = await createImageBitmap(file);
  const scale = Math.min(1, PHOTO / Math.max(image.width, image.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(image.width * scale);
  canvas.height = Math.round(image.height * scale);
  canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
  image.close();
  return read(canvas);
}
