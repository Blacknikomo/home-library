import * as scanner from './scanner.js';
import * as ocr from './ocr.js';

const $ = (s, root = document) => root.querySelector(s);
const dialog = $('#dialog'), filters = $('#filters'), photo = $('#photo');
const kiosk = new URLSearchParams(location.search).has('kiosk');
document.body.classList.toggle('kiosk', kiosk);
const STATUS = {unread: 'Не читали', want: 'Хочу прочитать', reading: 'Читаю', read: 'Прочитано', abandoned: 'Брошено'};
const CONFIDENCE = {high: 'высокая', medium: 'средняя', low: 'низкая, мало данных'};
const SOURCES = {loc: 'Библиотека Конгресса', libris: 'Libris', dnb: 'DNB', k10plus: 'K10plus', openlibrary: 'Open Library', fantlab: 'FantLab'};
const languages = new Intl.DisplayNames('ru', {type: 'language'});
const languageName = code => { try { return languages.of(code); } catch { return code; } };
let facets = {languages: [], owners: [], shelves: [], people: []}, request = 0;
let generation = 0; // changes whenever the dialog does, so that a late reply cannot replace newer work
let stopCamera = null; // set while the scanner is open
let busy = false;   // a save is in flight: the dialog must stay
const remembered = key => localStorage.getItem('library.' + key) || '';

// Text always goes through textContent: records come from outside catalogues.
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (k in node && k !== 'list') node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...children.flat().filter(c => c !== null && c !== undefined && c !== false && c !== ''));
  return node;
}

async function api(path, method = 'GET', body) {
  const options = {method, headers: {'X-Library': '1'}, signal: AbortSignal.timeout(40000)};
  if (body instanceof Blob) options.body = body;
  else if (body) { options.body = JSON.stringify(body); options.headers['Content-Type'] = 'application/json'; }
  let response;
  try { response = await fetch('/api/' + path, options); }
  catch { throw new Error('Нет связи с библиотекой. Проверьте, что Мак не спит.'); }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const d = data.detail;
    throw Object.assign(new Error(typeof d === 'string' ? d : d?.message || 'Проверьте заполненные поля'), {id: d?.id, status: response.status});
  }
  return data;
}

function say(text = '', error = false) {
  $('#message').textContent = text;
  $('#message').classList.toggle('error', error);
}

function cover(book) {
  const hue = [...book.title].reduce((h, c) => (h * 31 + c.codePointAt(0)) % 360, 7);
  const box = el('div', {className: 'cover'}, book.has_cover
    ? el('img', {src: `/api/books/${book.id}/cover?v=${book.revision}`, alt: '', loading: 'lazy'})
    : el('span', {}, book.title));
  box.style.setProperty('--hue', hue);
  return box;
}

async function load() {
  const mine = ++request;
  try {
    const query = new URLSearchParams([...new FormData(filters)].filter(([, v]) => v));
    const [books, f] = await Promise.all([api('books?' + query), api('facets')]);
    if (mine !== request) return;
    facets = f;
    $('#count').textContent = f.total || '';
    $('#unresolved').hidden = !f.unresolved;
    $('#unresolved').textContent = `На разбор: ${f.unresolved}`;
    fill('language', 'Все языки', f.languages.map(c => [c, languageName(c)]));
    fill('owner', 'Чьи угодно', f.owners.map(o => [o, o]));
    fill('shelf', 'Все полки', f.shelves.map(o => [o, o]));
    fill('status', 'Любой статус', Object.entries(STATUS));
    $('#books').replaceChildren(...(books.length ? books.map(b =>
      el('button', {className: 'book', type: 'button', onclick: () => show(b)}, cover(b),
        el('strong', {}, b.title), el('span', {className: 'meta'}, b.authors.join(', ')))) :
      [el('p', {className: 'empty'}, f.total ? 'Ничего не нашлось. Измените поиск или фильтры.'
        : 'Каталог пуст. Снимите штрихкод на обложке первой книги.')]));
    if ($('#message').classList.contains('error')) say();
  } catch (error) { if (mine === request) say(error.message, true); }
}

function fill(name, all, options) {
  const select = filters.elements[name], value = select.value;
  select.replaceChildren(new Option(all, ''), ...options.map(([v, t]) => new Option(t, v)));
  select.value = value;
  if (select.selectedIndex < 0) select.value = '';
  select.hidden = !options.length;
}

// Every change of the dialog passes here, so the camera cannot outlive the scanner.
function advance() { generation++; stopCamera?.(); stopCamera = null; }

dialog.addEventListener('close', advance);
dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });

function open(title, ...content) {
  advance();
  dialog.replaceChildren(el('div', {className: 'top'}, el('h2', {}, title),
    el('button', {type: 'button', onclick: () => { if (!busy) dialog.close(); }}, 'Закрыть')), ...content.filter(Boolean));
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}

function field(label, name, value = '', props = {}, wide = false) {
  const {options, area, suggestions, ...rest} = props;
  let input;
  if (options) {
    input = el('select', {name}, options.map(([v, t]) => new Option(t, v)));
    input.value = value ?? '';
  } else input = el(area ? 'textarea' : 'input', {name, value: value ?? '', ...(area ? {rows: 4} : {}), ...rest});
  const list = suggestions?.length ? el('datalist', {id: 'list-' + name}, suggestions.map(s => new Option(s, s))) : null;
  if (list) input.setAttribute('list', list.id);
  return el('label', {className: wide ? 'wide' : ''}, label, input, list);
}

function form(fields, submitLabel, save, extra, cancellable = false) {
  const error = el('p', {className: 'wide danger', role: 'alert'});
  const button = el('button', {className: 'primary'}, submitLabel);
  return el('form', {className: 'fields', onsubmit: async event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.target));
    if (busy) return;
    const buttons = event.target.querySelectorAll('.actions button');
    busy = !cancellable; buttons.forEach(b => { b.disabled = true; }); error.textContent = '';
    try { await save(values, event.submitter); }
    catch (e) { error.textContent = e.message; }
    finally { if (!cancellable) busy = false; buttons.forEach(b => { b.disabled = false; }); }
  }}, fields, error, el('div', {className: 'actions'}, button, extra));
}

const int = v => v ? Number(v) : null;
const bookFields = b => [
  field('Название', 'title', b.title, {required: true, maxLength: 500}, true),
  field('Авторы, через точку с запятой', 'authors', (b.authors || []).join('; '), {}, true),
  field('Язык, код (ru, de, en)', 'language', b.language, {maxLength: 10, autocapitalize: 'none'}),
  field('Год', 'year', b.year, {type: 'number', min: 1400, max: 2100}),
  field('Издательство', 'publisher', b.publisher),
  field('Страниц', 'pages', b.pages, {type: 'number', min: 1}),
  field('Описание', 'description', b.description, {area: true}, true)];
const bookValues = v => ({title: v.title, authors: v.authors.split(';').map(a => a.trim()).filter(Boolean),
  language: v.language.trim().toLowerCase(), publisher: v.publisher, year: int(v.year), pages: int(v.pages),
  description: v.description});
const copyFields = (c = {}) => [
  field('Чья', 'owner', c.owner, {suggestions: facets.owners, maxLength: 60}),
  field('Полка', 'shelf', c.shelf, {suggestions: facets.shelves, maxLength: 60})];
const lastCopy = () => ({owner: remembered('owner'), shelf: remembered('shelf')});
const copyValues = (v, note = '') => {
  for (const k of ['owner', 'shelf']) localStorage.setItem('library.' + k, v[k].trim());
  return {owner: v.owner, shelf: v.shelf, note};
};

function addForm(isbn, book = {}, sources = {}, copy = lastCopy()) {
  const found = Object.entries(sources).filter(([, s]) => s === 'found').map(([n]) => SOURCES[n]);
  const failed = Object.entries(sources).filter(([, s]) => s === 'error').map(([n]) => SOURCES[n]);
  const again = isbn && scanner.available();
  const hint = !isbn ? 'Для книг без ISBN или без штрихкода.' :
    [found.length ? `Найдено: ${found.join(', ')}. Проверьте данные.` : 'В каталогах этой книги нет. Заполните карточку сами.',
      failed.length && `Не ответили: ${failed.join(', ')}.`].filter(Boolean).join(' ');
  open(isbn ? 'Новая книга' : 'Добавить вручную', el('p', {className: 'meta'}, isbn && `ISBN ${isbn}. `, hint),
    !isbn && form([field('Есть ISBN? Найдём данные', 'isbn', '', {inputMode: 'text', required: true}, true)],
      'Найти по ISBN', v => lookup(v.isbn), null, true),
    form([...bookFields(book), ...copyFields(copy)], again ? 'Сохранить и сканировать дальше' : 'Сохранить', async (v, submitter) => {
      try { await api('books', 'POST', {isbn, book: bookValues(v), copy: copyValues(v)}); }
      catch (e) { if (e.id) return show(await api('books/' + e.id), e.message); throw e; }
      if (again && submitter?.value !== 'close') {
        scanLive({saved: v.title, skip: isbn}); // not awaited: it runs until the next book is found
        load();
        return;
      }
      dialog.close(); say(`Добавлено: ${v.title}`); await load();
    }, again && el('button', {value: 'close'}, 'Сохранить')));
}

// No source knows the book: the ISBN is stored at once, and the card can wait.
async function keepUnresolved({isbn, sources}) {
  const mine = generation;
  let kept;
  try { kept = await api('unresolved', 'POST', {isbn, copy: lastCopy()}); }
  catch (error) {
    if (mine !== generation) return;
    addForm(isbn, {}, sources);
    dialog.append(el('p', {className: 'danger', role: 'alert'}, `Отложить ISBN не удалось: ${error.message}`));
    return;
  }
  load();
  if (mine !== generation) return;
  const again = scanner.available();
  const failed = Object.entries(sources).filter(([, s]) => s === 'error').map(([n]) => SOURCES[n]);
  open('Сохранено на разбор',
    el('p', {role: 'status'}, `ISBN ${isbn} сохранён. В каталогах этой книги нет, данные можно добавить позже.`,
      failed.length && ` Не ответили: ${failed.join(', ')}.`),
    form(copyFields(kept), again ? 'Сканировать дальше' : 'Готово', async v => {
      const changed = v.owner.trim() !== kept.owner || v.shelf.trim() !== kept.shelf;
      const copy = copyValues(v, kept.note);
      if (changed) await api('unresolved', 'POST', {isbn, copy, replace: true});
      if (again) scanLive({saved: `ISBN ${isbn}`, skip: isbn});
      else dialog.close();
    }),
    el('div', {className: 'actions', style: 'margin-top:12px'},
      el('button', {type: 'button', onclick: () => addForm(isbn, {}, sources, kept)}, 'Заполнить сейчас')));
}

async function showUnresolved() {
  try {
    const rows = await api('unresolved');
    if (!rows.length) { dialog.close(); await load(); return; }
    open('На разбор', el('p', {className: 'meta'}, 'Этих книг нет в каталогах. Попросите агента разобрать список или заполните сами.'),
      ...rows.map(r => el('div', {className: 'copy'},
        el('span', {}, r.isbn, el('br'), el('span', {className: 'meta'}, [r.owner, r.shelf].filter(Boolean).join(' · ') || 'полка не указана')),
        el('div', {className: 'actions'},
          el('button', {type: 'button', onclick: () => addForm(r.isbn, {}, {}, r)}, 'Заполнить'),
          el('button', {type: 'button', className: 'danger', onclick: async () => {
            try { await api('unresolved/' + r.isbn, 'DELETE'); await showUnresolved(); await load(); }
            catch (e) { dialog.close(); say(e.message, true); }
          }}, 'Убрать')))));
  } catch (error) { dialog.close(); say(error.message, true); }
}

async function lookup(isbn) {
  const mine = generation;
  const result = await api('lookup/' + encodeURIComponent(isbn));
  if (mine !== generation) return;
  if (result.existing) show(result.existing, 'Эта книга уже есть в каталоге.');
  else if (result.book.title) addForm(result.isbn, result.book, result.sources);
  else await keepUnresolved(result);
}

photo.addEventListener('change', async () => {
  const file = photo.files[0];
  if (!file) return;
  photo.value = '';
  const mine = ++generation;
  say('Читаю штрихкод…');
  try {
    let {isbns} = await api('scan', 'POST', file);
    if (mine !== generation) return;
    if (!isbns.length) {
      say('Штрихкода не видно, читаю цифры…');
      isbns = await ocr.readPhoto(file).catch(() => []);
      if (mine !== generation) return;
    }
    if (!isbns.length) {
      say('ISBN не прочитался. Снимите штрихкод или номер ближе и без бликов либо введите его вручную.', true);
    } else if (isbns.length > 1) {
      say();
      open('На фото несколько книг', el('p', {}, 'Какую добавить?'),
        el('div', {className: 'actions'}, isbns.map(i => el('button', {type: 'button', onclick: () => find(i)}, i))));
    } else await find(isbns[0]);
  } catch (error) { if (mine === generation) say(error.message, true); }

});

async function scanLive({saved, skip} = {}) {
  const video = el('video', {className: 'camera', muted: true, playsInline: true, autoplay: true});
  const hint = el('p', {role: 'status'}, saved
    ? `Сохранено: ${saved}. Наведите камеру на следующую книгу.` : 'Наведите камеру на штрихкод на задней обложке.');
  const tools = el('div', {className: 'actions'}, el('button', {type: 'button', onclick: () => {
    advance(); dialog.close(); photo.click(); // the close event is late, and the phone needs the camera now
  }}, 'Снять на фото'));
  const guide = el('div', {className: 'guide', hidden: true});
  say();
  open('Сканировать ISBN', el('div', {className: 'viewfinder'}, video, guide), hint, tools);
  const mine = generation, control = new AbortController();
  let torch;
  stopCamera = () => control.abort();
  try {
    const isbn = await scanner.scan(video, control.signal, {
      guide, skip,
      onhint: text => { hint.textContent = text; },
      ontorch: set => {
        let on = false;
        const button = el('button', {type: 'button', onclick: async () => {
          try { await set(!on); on = !on; button.textContent = on ? 'Выключить фонарик' : 'Включить фонарик'; }
          catch { button.remove(); }
        }}, 'Включить фонарик');
        torch = button;
        tools.append(button);
      }});
    if (!isbn || mine !== generation) return;
    video.parentNode.hidden = true; torch?.remove();
    navigator.vibrate?.(60);
    hint.textContent = `ISBN ${isbn}: ищу в каталогах…`;
    await find(isbn);
  } catch (error) {
    if (mine !== generation) return;
    video.parentNode.hidden = true; torch?.remove(); hint.textContent = error.message; hint.classList.add('danger');
  }
}

async function find(isbn) {
  const mine = generation;
  say(`ISBN ${isbn}: ищу в каталогах…`);
  try { await lookup(isbn); say(); }
  catch (error) { if (mine === generation) { dialog.close(); say(error.message, true); } else say(); }
}

function show(book, notice, scanNext = scanner.available()) {
  const refresh = async updated => { show(updated); await load(); };
  const facts = [languageName(book.language || '') , book.publisher, book.year, book.pages && `${book.pages} с.`]
    .filter(Boolean).join(' · ');
  const r = book.review;
  open(book.title, notice && el('p', {role: 'status'}, notice),
    notice && scanNext && el('div', {className: 'actions edit'},
      el('button', {type: 'button', className: 'primary', onclick: () => scanLive()}, 'Сканировать дальше')),
    el('div', {className: 'detail'}, el('div', {}, cover(book),
      el('button', {type: 'button', className: 'edit cover-edit', onclick: () => coverForm(book, {notice, scanNext: Boolean(notice && scanNext)})},
        book.has_cover ? 'Заменить обложку' : 'Добавить обложку')), el('div', {},
      el('p', {}, book.authors.join(', ') || 'Автор не указан'), el('p', {className: 'meta'}, facts),
      book.isbn && el('p', {className: 'meta'}, 'ISBN ' + book.isbn),
      book.reading.map(x => el('p', {}, `${x.person}: ${STATUS[x.status].toLowerCase()}`,
        x.rating && `, оценка ${x.rating} из 5`, x.recall && `, помню на ${x.recall} из 5`,
        x.note && el('span', {className: 'prose meta'}, '\n' + x.note))))),
    el('h3', {}, 'Обзор'),
    r ? el('div', {}, el('p', {className: 'prose'}, r.summary),
      el('div', {className: 'tags'}, r.themes.map(t => el('span', {}, t))),
      el('p', {className: 'meta'}, `Уверенность: ${CONFIDENCE[r.confidence]}. Автор: ${r.author}. `,
        r.sources.length && `Источники: ${r.sources.join('; ')}`)) :
      el('p', {className: 'meta'}, 'Пока нет. Попросите агента разобрать очередь обзоров.'),
    book.description && el('h3', {}, 'Описание'), book.description && el('p', {className: 'prose'}, book.description),
    el('h3', {}, 'Экземпляры'),
    ...book.copies.map(c => el('div', {className: 'copy'},
      el('span', {}, [c.owner || 'Владелец не указан', c.shelf || 'полка не указана'].join(' · ')),
      el('button', {type: 'button', className: 'edit', onclick: () => open('Экземпляр',
        form(copyFields(c), 'Сохранить', async v => {
          await api('copies/' + c.id, 'PUT', {owner: v.owner, shelf: v.shelf, note: c.note});
          await refresh(await api('books/' + book.id));
        }, book.copies.length > 1 && el('button', {type: 'button', className: 'danger', onclick: async () => {
          try { await api('copies/' + c.id, 'DELETE'); await refresh(await api('books/' + book.id)); }
          catch (e) { dialog.close(); say(e.message, true); }
        }}, 'Удалить экземпляр')))}, 'Изменить'))),
    el('div', {className: 'actions edit', style: 'margin-top:20px'},
      el('button', {type: 'button', className: 'primary', onclick: () => readingForm(book, refresh)}, 'Отметить чтение'),
      el('button', {type: 'button', onclick: () => open('Ещё один экземпляр', form(copyFields(lastCopy()), 'Добавить',
        async v => refresh(await api(`books/${book.id}/copies`, 'POST', copyValues(v)))))}, 'Есть второй экземпляр'),
      el('button', {type: 'button', onclick: () => open('Изменить книгу', form(bookFields(book), 'Сохранить',
        async v => refresh(await api('books/' + book.id, 'PUT', {...bookValues(v), revision: book.revision}))))}, 'Изменить'),
      el('button', {type: 'button', className: 'danger', onclick: () => open(`Удалить «${book.title}»?`,
        el('p', {}, 'Удалятся карточка, обзор и отметки о чтении. Отменить нельзя.'),
        el('div', {className: 'actions'}, el('button', {type: 'button', className: 'danger', onclick: async () => {
          try { await api('books/' + book.id, 'DELETE'); dialog.close(); say('Книга удалена'); await load(); }
          catch (e) { dialog.close(); say(e.message, true); }
        }}, 'Удалить книгу'), el('button', {type: 'button', onclick: () => show(book)}, 'Оставить')))}, 'Удалить')));
}

const COVER_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif'];
const COVER_NAME = /\.(jpe?g|png|webp|hei[cf])$/i; // some systems give HEIC files no type
const MAX_COVER = 25_000_000;
const COVER_ERRORS = {413: 'Файл больше 25 МБ. Выберите фото поменьше.',
  422: 'Изображение не открывается или слишком большое. Выберите другой файл: JPEG, PNG, WebP или HEIC.'};

// The page policy forbids blob: images, so the preview is drawn on a canvas.
async function drawPreview(file) {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 600 / Math.max(bitmap.width, bitmap.height));
  const canvas = el('canvas', {width: Math.max(1, Math.round(bitmap.width * scale)),
    height: Math.max(1, Math.round(bitmap.height * scale)), role: 'img', 'aria-label': 'Новая обложка'});
  canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return canvas;
}

// `context` is what the card showed before; `draft` is a file that still waits for confirmation.
function coverForm(book, context, draft, warning) {
  const replacing = book.has_cover, limits = 'JPEG, PNG, WebP или HEIC, до 25 МБ.';
  let file = null;
  const input = el('input', {id: 'cover-file', type: 'file', className: 'visually-hidden',
    accept: [...COVER_TYPES, '.heic', '.heif'].join(','), onchange: () => choose(input.files[0])});
  const info = el('p', {className: 'meta', role: 'status'}, limits);
  const blank = () => cover({...book, has_cover: false});
  const preview = el('div', {}, blank());
  const back = (fresh, notice) => { show(fresh, notice, context.scanNext); $('.cover-edit', dialog).focus(); };

  const node = form([el('div', {className: 'wide cover-form'},
    el('div', {className: 'covers'},
      replacing && el('div', {}, cover(book), el('p', {className: 'meta'}, 'Сейчас')),
      el('div', {}, preview, el('p', {className: 'meta'}, 'Новая'))),
    el('div', {}, input, el('label', {className: 'button', htmlFor: 'cover-file'}, 'Выбрать фото или файл')), info,
    replacing && el('p', {}, 'Прежняя обложка удалится. Вернуть её нельзя.'))],
  replacing ? 'Заменить обложку' : 'Сохранить обложку', async () => {
    if (!file) return;
    const chosenInfo = info.textContent;
    input.disabled = true; info.textContent = 'Сохраняю обложку…';
    try {
      const query = new URLSearchParams({revision: book.revision, ...(replacing && {replace: 'true'})});
      back(await api(`books/${book.id}/cover?${query}`, 'PUT', file), 'Обложка сохранена.');
    } catch (e) {
      if (e.status !== 409) throw COVER_ERRORS[e.status] ? new Error(COVER_ERRORS[e.status]) : e;
      coverForm(await api('books/' + book.id), context, file,
        'Карточка изменилась, пока форма была открыта. Сверьте книгу и текущую обложку, затем подтвердите ещё раз.');
    } finally { input.disabled = false; info.textContent = chosenInfo; }
    void load(); // the grid catches up by itself; the dialog can already be closed
  }, el('button', {type: 'button', onclick: () => back(book, context.notice)}, 'Отмена'));
  const submit = $('.primary', node), error = $('[role=alert]', node);
  submit.disabled = true;

  async function choose(chosen) {
    file = null; submit.disabled = true; info.textContent = limits;
    preview.replaceChildren(blank());
    error.textContent = !chosen ? '' : !chosen.size ? 'Файл пустой. Выберите другой.'
      : chosen.size > MAX_COVER ? COVER_ERRORS[413]
      : !COVER_TYPES.includes(chosen.type) && !COVER_NAME.test(chosen.name) ? COVER_ERRORS[422] : '';
    if (!chosen || error.textContent) return;
    file = chosen; submit.disabled = false;
    info.textContent = `Выбрано: ${chosen.name}`;
    try {
      const canvas = await drawPreview(chosen);
      if (file === chosen) preview.firstChild.replaceChildren(canvas);
    } catch { if (file === chosen && !input.disabled) info.textContent += '. Показать его здесь не получится, но отправить можно.'; }
  }

  open(replacing ? 'Заменить обложку' : 'Добавить обложку', warning && el('p', {role: 'alert'}, warning),
    el('p', {className: 'meta'}, [book.title, book.authors.join(', '), book.year].filter(Boolean).join(' · ')), node);
  if (draft) choose(draft);
  input.focus();
}

function readingForm(book, refresh) {
  const name = remembered('person') || facets.people[0] || '';
  const recordOf = person => book.reading.find(x => x.person === person.trim()) || {};
  const now = recordOf(name);
  const scale = [['', 'Не указано'], ...[1, 2, 3, 4, 5].map(n => [String(n), String(n)])];
  const node = form([
    field('Кто', 'person', name, {required: true, suggestions: facets.people, maxLength: 60}),
    field('Статус', 'status', now.status || 'read', {options: Object.entries(STATUS).filter(([k]) => k !== 'unread')}),
    field('Оценка, 1–5', 'rating', now.rating, {options: scale}),
    field('Насколько помню, 1–5', 'recall', now.recall, {options: scale}),
    field('Заметка', 'note', now.note, {area: true}, true),
    field('Заметка в Literature (название)', 'vault_note', now.vault_note, {}, true)], 'Сохранить', async v => {
    localStorage.setItem('library.person', v.person.trim());
    await refresh(await api(`books/${book.id}/reading`, 'PUT', {...v, rating: int(v.rating), recall: int(v.recall),
      revision: recordOf(v.person).revision || 0}));
  });
  // Each reader has a separate record: show theirs, never carry over somebody else's.
  let shown = name;
  node.elements.person.addEventListener('input', event => {
    const person = event.target.value.trim(), record = recordOf(person);
    if (person === shown || (!record.person && !recordOf(shown).person)) { shown = person; return; }
    shown = person;
    for (const k of ['status', 'rating', 'recall', 'note', 'vault_note']) {
      node.elements[k].value = record[k] ?? (k === 'status' ? 'read' : '');
    }
  });
  open('Отметить чтение', node);
}

if (scanner.available()) {
  $('#scan').hidden = false;
  $('#photo-label').classList.remove('primary');
  $('#photo-label').textContent = 'По фото';
}
$('#scan').addEventListener('click', () => scanLive());
// Do not keep the camera on behind another app or tab.
document.addEventListener('visibilitychange', () => { if (document.hidden && stopCamera) dialog.close(); });
$('#unresolved').addEventListener('click', showUnresolved);
$('#manual').addEventListener('click', () => addForm(null));
filters.addEventListener('submit', e => e.preventDefault());
let timer;
filters.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(load, 200); });
if (kiosk) setInterval(() => { if (!dialog.open) load(); }, 60000);
load();
