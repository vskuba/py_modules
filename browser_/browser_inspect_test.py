"""Тесты инспектора живого окна — офлайн: Chromium не поднимается, скрипт гоняется в Node.

Инспектор живёт на двух берегах. Python-берег — очередь выбранного, порядок
установки на сессию и подписка на всплывающие окна; он проверяется на подставных
страницах. JavaScript-берег — разбор кликнутого элемента на селекторы; пересказывать
его на Python бессмысленно, проверялся бы пересказ, поэтому подставной DOM собирается
в Node (он есть в системе), а скрипт берётся **дословно из модуля**: проверяется и сам
разбор, и подстановка плейсхолдеров, и то, что скрипт зовёт ровно ту привязку, какую
Python объявил.
"""
import asyncio
import json
import shutil
import subprocess

import pytest

import browser_.browser_inspect as insp

NODE = shutil.which('node')


def _node():
    if not NODE:
        pytest.skip('нужен node, чтобы проверить скрипт инспектора')

    return NODE


@pytest.fixture(autouse=True)
def _pages_from_the_entry(monkeypatch):
    """Страницы сессии берём из подставной записи: живой пул Chromium не нужен."""
    monkeypatch.setattr(insp, 'browser_pool_pages', lambda entry: entry['pages'])


class _Context:
    """Подменный контекст Playwright: помнит привязку, init-скрипт и подписки."""

    def __init__(self):
        self.exposed = []
        self.scripts = []
        self.handlers = {}

    async def expose_binding(self, name, callback):
        self.exposed.append(name)

    async def add_init_script(self, script):
        self.scripts.append(script)

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)


class _Page:
    """Подменная страница: пишет, что на неё ставили, и умеет быть закрытой."""

    def __init__(self, closed=False, broken=False):
        self.closed = closed
        self.broken = broken
        self.calls = []
        self.waited = []

    def is_closed(self):
        return self.closed

    async def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        if self.broken:
            raise RuntimeError('страница закрыта')

    async def wait_for_load_state(self, state):
        self.waited.append(state)


def _entry(*pages) -> dict:
    return {'session_id': 's1', 'context': _Context(), 'pages': list(pages)}


def _switch_calls(page: _Page) -> list:
    """Только переключения режима: установка скрипта — это evaluate без аргумента."""
    return [arg for script, arg in page.calls if script != insp.BROWSER_INSPECT_JS]


# ————— очередь выбранного —————

def test_inspect_queue_lives_in_the_session_and_holds_a_handful():
    """Очередь одна на сессию: живое окно читает из неё, а не заводит свою."""
    entry = _entry()

    queue = insp.browser_inspect_queue(entry)

    assert entry['inspect_queue'] is queue
    assert insp.browser_inspect_queue(entry) is queue
    assert queue.maxsize == 8


def test_inspect_pick_puts_one_plain_message():
    entry = _entry()

    insp._pick_put(entry, {'selector': '[data-testid="checkout"]',
                           'selectors': [{'label': 'устойчивый',
                                          'value': '[data-testid="checkout"]', 'count': 1}],
                           'html': '<button data-testid="checkout">Оформить</button>',
                           'tag': 'BUTTON'})

    assert insp.browser_inspect_queue(entry).get_nowait() == {
        'type': 'inspect',
        'selector': '[data-testid="checkout"]',
        'selectors': [{'label': 'устойчивый', 'value': '[data-testid="checkout"]', 'count': 1}],
        'html': '<button data-testid="checkout">Оформить</button>',
        'tag': 'BUTTON'}


def test_inspect_pick_cuts_every_field_to_its_limit():
    """Попап в углу окна, а не редактор: простыня разметки вытеснила бы выбор целиком."""
    entry = _entry()

    insp._pick_put(entry, {'selector': 'x' * 900, 'html': '<i>' + 'y' * 5000,
                           'tag': 't' * 90, 'selectors': 'не список'})

    message = insp.browser_inspect_queue(entry).get_nowait()

    assert len(message['selector']) == insp.BROWSER_INSPECT_SELECTOR_LIMIT
    assert len(message['html']) == insp.BROWSER_INSPECT_HTML_LIMIT
    assert len(message['tag']) == 50
    assert message['selectors'] == []


def test_inspect_pick_survives_a_payload_that_is_not_a_dict():
    """Привязка приходит из страницы: вместо объекта там может оказаться что угодно."""
    entry = _entry()

    insp._pick_put(entry, 'мусор')

    assert insp.browser_inspect_queue(entry).get_nowait() == {
        'type': 'inspect', 'selector': '', 'selectors': [], 'html': '', 'tag': ''}


def test_inspect_pick_drops_the_oldest_when_the_queue_is_full():
    """Смотрят последний ткнутый элемент; придержанные кадры только отстали бы от курсора."""
    entry = _entry()

    for at in range(10):
        insp._pick_put(entry, {'tag': str(at)})

    left = [insp.browser_inspect_queue(entry).get_nowait()['tag'] for _ in range(8)]

    assert left == ['2', '3', '4', '5', '6', '7', '8', '9']


# ————— варианты селектора —————

def test_inspect_variants_come_out_in_one_shape():
    variants = insp._variants([{'label': 'устойчивый', 'value': '#buy', 'count': 1},
                               {'label': 'по тексту', 'value': 'button:has-text("Buy")'}])

    assert variants == [{'label': 'устойчивый', 'value': '#buy', 'count': 1},
                        {'label': 'по тексту', 'value': 'button:has-text("Buy")', 'count': -1}]


def test_inspect_variants_trim_and_cut_the_fields():
    variants = insp._variants([{'label': 'л' * 60, 'value': '  ' + 'v' * 600 + '  '}])

    assert len(variants[0]['label']) == 40
    assert len(variants[0]['value']) == insp.BROWSER_INSPECT_SELECTOR_LIMIT


def test_inspect_variants_skip_rows_without_a_selector():
    """Пустой селектор — не вариант: показывать нечего, а в сценарий не вставить."""
    assert insp._variants(['строка', 7, {'label': 'пусто', 'value': '   '},
                           {'value': None}, {'value': '  #ok  '}]) == [
        {'label': '', 'value': '#ok', 'count': -1}]


def test_inspect_variants_offer_no_more_than_the_declared_maximum():
    raw = [{'value': f'.c{at}'} for at in range(12)]

    assert len(insp._variants(raw)) == insp.BROWSER_INSPECT_SELECTOR_VARIANTS


def test_inspect_variants_count_is_a_number_even_when_the_page_sent_a_string():
    """Строку в поле «сколько совпало» человек прочитал бы как неоднозначность там, где одно."""
    assert insp._variants([{'value': '#a', 'count': '4'}])[0]['count'] == 4


def test_inspect_variants_mark_what_the_browser_cannot_parse():
    for count in ('-1', '-x', None, 1.5, 'много'):
        assert insp._variants([{'value': '#a', 'count': count}])[0]['count'] == -1


def test_inspect_variants_of_nothing_is_an_empty_list():
    assert insp._variants(None) == [] and insp._variants({'a': 1}) == []


@pytest.mark.xfail(strict=True, reason='BUG: вариант, не совпавший ни с чем (count 0), уходит '
                                       'как -1: `str(0 or \'\')` — не цифра; человеку показывают '
                                       '«браузер не разбирает» там, где надо сказать «не нашлось»')
def test_inspect_variants_keep_a_selector_that_matched_nothing():
    assert insp._variants([{'label': 'в родителе', 'value': 'li a:first-child',
                            'count': 0}])[0]['count'] == 0


# ————— включение режима на сессии —————

def test_inspect_set_switches_every_page_of_the_session():
    """Сайт открывает дочерние окна, и человек смотрит уже на них: одна страница — не режим."""
    first, second = _Page(), _Page()
    entry = _entry(first, second)

    asyncio.run(insp.browser_inspect_set(entry, True))

    assert _switch_calls(first) == [True] and _switch_calls(second) == [True]
    assert entry['inspect'] is True


def test_inspect_set_arms_the_script_once_and_the_mode_every_time():
    """Привязка и init-скрипт — один раз на сессию: снять init-скрипт Playwright не умеет."""
    page = _Page()
    entry = _entry(page)

    asyncio.run(insp.browser_inspect_set(entry, True))
    asyncio.run(insp.browser_inspect_set(entry, False))

    assert entry['context'].exposed == [insp.BROWSER_INSPECT_BINDING]
    assert entry['context'].scripts == [insp.BROWSER_INSPECT_JS]
    assert _switch_calls(page) == [True, False]
    assert entry['inspect_installed'] is True


def test_inspect_set_gives_the_script_to_pages_that_are_already_open():
    """Init-скрипт догоняет только следующие переходы: без этого режим встал бы со второго захода."""
    page = _Page()
    entry = _entry(page)

    asyncio.run(insp.browser_inspect_set(entry, True))

    assert insp.BROWSER_INSPECT_JS in [script for script, _ in page.calls]


def test_inspect_set_survives_a_page_that_died_on_the_way():
    """Окно могло закрыться между списком страниц и evaluate: выключать режим это не должно."""
    alive, dead = _Page(), _Page(broken=True)
    entry = _entry(alive, dead)

    asyncio.run(insp.browser_inspect_set(entry, True))

    assert entry['inspect'] is True and _switch_calls(alive) == [True]


def test_inspect_new_window_gets_the_mode_when_it_is_on():
    """Флаг живёт в Python: чужое окно не наследует `sessionStorage` родителя."""
    entry = _entry(_Page())

    async def scenario():
        await insp.browser_inspect_set(entry, True)
        popup = _Page()
        entry['context'].handlers['page'][0](popup)
        for _ in range(6):
            await asyncio.sleep(0)

        return popup

    popup = asyncio.run(scenario())

    assert insp.BROWSER_INSPECT_JS in [script for script, _ in popup.calls]
    assert _switch_calls(popup) == [True]
    assert popup.waited == ['domcontentloaded']


def test_inspect_new_window_is_left_alone_when_the_mode_is_off():
    entry = _entry(_Page())

    async def scenario():
        await insp.browser_inspect_set(entry, False)
        popup = _Page()
        entry['context'].handlers['page'][0](popup)
        for _ in range(6):
            await asyncio.sleep(0)

        return popup

    popup = asyncio.run(scenario())

    assert popup.calls == []


def test_inspect_closed_page_is_not_fed_the_script():
    """`_page_evaluate` смотрит `is_closed`: evaluate на мёртвой странице — ошибка в журнал."""
    page = _Page(closed=True)

    asyncio.run(insp._page_evaluate(page, insp.BROWSER_INSPECT_JS))

    assert page.calls == []


# ————— скрипт: сборка —————

def test_inspect_script_has_no_placeholders_left():
    assert '__SELECTOR_ONE__' not in insp.BROWSER_INSPECT_JS
    assert '__LIMIT__' not in insp.BROWSER_INSPECT_JS
    assert '__HTML_LIMIT__' not in insp.BROWSER_INSPECT_JS
    assert f'out.slice(0, {insp.BROWSER_INSPECT_SELECTOR_VARIANTS})' in insp.BROWSER_INSPECT_JS
    assert f'slice(0, {insp.BROWSER_INSPECT_HTML_LIMIT})' in insp.BROWSER_INSPECT_JS


def test_inspect_script_calls_the_binding_python_declares():
    """Переименуют одну сторону — клик молча перестанет доходить до Python."""
    assert insp.BROWSER_INSPECT_BINDING in insp.BROWSER_INSPECT_JS


def test_inspect_script_is_valid_javascript(tmp_path):
    script = tmp_path / 'inspect.js'
    script.write_text(insp.BROWSER_INSPECT_JS, encoding='utf-8')

    proc = subprocess.run([_node(), '--check', str(script)], capture_output=True,
                          text=True, timeout=30)

    assert proc.returncode == 0, proc.stderr


# ————— скрипт: разбор кликнутого элемента —————

# Подставной DOM понимает ровно тот синтаксис, который инспектор сам и выдаёт:
# `#id`, `тег[атрибут="значение"]`, `тег.класс`, `тег` и связки через пробел и `>`.
# Псевдоклассы Playwright (`:has-text`, `>> nth=-1`) бросают — ровно как настоящий
# браузер: именно так человек и должен видеть их как -1.
HARNESS = r"""
const fs = require('fs');

class El {
  constructor(spec, parent) {
    this.tagName = String(spec.t).toUpperCase();
    this._attrs = {};
    for (const name of Object.keys(spec.a || {})) this._attrs[name] = String(spec.a[name]);
    this.parentElement = parent || null;
    this.childNodes = (spec.c || []).map((kid) => new El(kid, this));
    this.id = this._attrs.id || '';
    this.attributes = Object.keys(this._attrs).map((name) => ({name: name, value: this._attrs[name]}));
    this.style = {cssText: '', display: '', left: '', top: '', width: '', height: ''};
    this._text = spec.text || '';
    if (spec.want) WANTS.push(this);
  }
  get children() { return this.childNodes; }
  get textContent() {
    return (this._text + ' ' + this.childNodes.map((kid) => kid.textContent).join(' ')).trim();
  }
  get outerHTML() {
    const attrs = Object.keys(this._attrs).map((name) => name + '="' + this._attrs[name] + '"').join(' ');
    const tag = this.tagName.toLowerCase();

    return '<' + tag + (attrs ? ' ' + attrs : '') + '>' + this.textContent + '</' + tag + '>';
  }
  getAttribute(name) {
    const key = String(name).toLowerCase();

    return Object.prototype.hasOwnProperty.call(this._attrs, key) ? this._attrs[key] : null;
  }
  getBoundingClientRect() { return {left: 10, top: 20, width: 120, height: 40}; }
  appendChild(node) { node.parentElement = this; this.childNodes.push(node); return node; }
  remove() { this.style.display = 'none'; }
}

const unesc = (value) => value.replace(/\\(.)/g, '$1');

function parseSimple(token) {
  const out = {tag: '*', id: null, classes: [], attrs: []};
  let rest = token;
  const tag = /^[a-zA-Z][\w-]*/.exec(rest);
  if (tag) { out.tag = tag[0].toLowerCase(); rest = rest.slice(tag[0].length); }
  while (rest.length) {
    const id = /^#([\w-]+)/.exec(rest);
    if (id) { out.id = unesc(id[1]); rest = rest.slice(id[0].length); continue; }
    const cls = /^\.([\w-]+)/.exec(rest);
    if (cls) { out.classes.push(unesc(cls[1])); rest = rest.slice(cls[0].length); continue; }
    const attr = /^\[([\w-]+)=(?:"((?:[^"\\]|\\.)*)"|([\w-]+))\]/.exec(rest);
    if (attr) {
      out.attrs.push([attr[1].toLowerCase(), unesc(attr[2] === undefined ? attr[3] : attr[2])]);
      rest = rest.slice(attr[0].length);
      continue;
    }
    throw new Error('не разбираю: ' + rest);
  }

  return out;
}

function matchesSimple(el, simple) {
  if (simple.tag !== '*' && el.tagName.toLowerCase() !== simple.tag) return false;
  if (simple.id !== null && el.getAttribute('id') !== simple.id) return false;
  const classes = (el.getAttribute('class') || '').split(/\s+/).filter(Boolean);
  for (const cls of simple.classes) { if (!classes.includes(cls)) return false; }
  for (const pair of simple.attrs) {
    if ((el.getAttribute(pair[0]) || '') !== pair[1]) return false;
  }

  return true;
}

function collect(el, out) {
  for (const kid of el.childNodes) { out.push(kid); collect(kid, out); }

  return out;
}

let ROOT = null;
let WANTS = [];
const LISTENERS = {};
const PICKS = [];

function queryAll(selector) {
  const chain = [];
  let direct = false;
  for (const token of String(selector).trim().split(/\s+/)) {
    if (token === '>') { direct = true; continue; }
    chain.push({simple: parseSimple(token), direct: direct});
    direct = false;
  }
  const last = chain[chain.length - 1];

  return collect(ROOT, [ROOT]).filter((el) => {
    if (!matchesSimple(el, last.simple)) return false;
    let node = el.parentElement;
    for (let at = chain.length - 2; at >= 0; at--) {
      if (chain[at + 1].direct) {
        if (!node || !matchesSimple(node, chain[at].simple)) return false;
        node = node.parentElement;
        continue;
      }
      let found = null;
      while (node) {
        if (matchesSimple(node, chain[at].simple)) { found = node; break; }
        node = node.parentElement;
      }
      if (!found) return false;
      node = found.parentElement;
    }

    return true;
  });
}

global.document = {
  get documentElement() { return ROOT; },
  get body() { return ROOT; },
  createElement: (tag) => new El({t: tag}, null),
  addEventListener: (type, handler) => { LISTENERS[type] = handler; LOG.push(type); },
  removeEventListener: (type) => { delete LISTENERS[type]; LOG.push('-' + type); },
  querySelectorAll: (selector) => queryAll(selector),
  getElementsByTagName: (tag) => collect(ROOT, [ROOT])
    .filter((el) => el.tagName === String(tag).toUpperCase()),
};
global.window = {};
global.sessionStorage = {
  store: {},
  getItem(key) { return Object.prototype.hasOwnProperty.call(this.store, key) ? this.store[key] : null; },
  setItem(key, value) { this.store[key] = String(value); },
  removeItem(key) { delete this.store[key]; },
};
const LOG = [];

const code = fs.readFileSync(process.argv[2], 'utf8');
const cases = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const out = {};
for (const name of Object.keys(cases)) {
  WANTS = [];
  PICKS.length = 0;
  LOG.length = 0;
  for (const key of Object.keys(LISTENERS)) delete LISTENERS[key];
  for (const key of Object.keys(global.sessionStorage.store)) delete global.sessionStorage.store[key];
  ROOT = new El(cases[name].tree, null);
  global.document.__browserInspectOn = false;
  global.window = {};
  global.window.__browserInspectPick = (payload) => PICKS.push(payload);

  // Скрипт ставится так же, как `add_init_script`: дословно и в глобальную область.
  (0, eval)(code);
  if (cases[name].again) (0, eval)(code);

  const got = {api: typeof global.window.__browserInspect === 'object'};
  global.window.__browserInspect.on();
  for (const at of (cases[name].click || [0])) {
    LISTENERS.click({target: WANTS[at], preventDefault() {}, stopPropagation() {}});
  }
  if (cases[name].off) global.window.__browserInspect.off();
  if (cases[name].after_off) {
    if (LISTENERS.click) LISTENERS.click({target: WANTS[0], preventDefault() {}, stopPropagation() {}});
  }
  got.pick = PICKS[0] || null;
  got.count = PICKS.length;
  got.log = LOG.slice();
  out[name] = got;
}
console.log(JSON.stringify(out));
"""


def _clicks(tmp_path, cases: dict) -> dict:
    """Прогнать скрипт инспектора дословно на подставном DOM и вернуть разбор кликов."""
    script = tmp_path / 'inspect.js'
    script.write_text(insp.BROWSER_INSPECT_JS, encoding='utf-8')
    spec = tmp_path / 'cases.json'
    spec.write_text(json.dumps(cases, ensure_ascii=False), encoding='utf-8')
    harness = tmp_path / 'harness.js'
    harness.write_text(HARNESS, encoding='utf-8')

    proc = subprocess.run([_node(), str(harness), str(script), str(spec)],
                          capture_output=True, text=True, timeout=30)

    assert proc.returncode == 0, proc.stderr

    return json.loads(proc.stdout)


def _button(text='Оформить', want=True, **attrs) -> dict:
    return {'t': 'button', 'a': {'class': 'btn', **attrs}, 'text': text, 'want': want}


def test_inspect_click_reports_the_stable_selector(tmp_path):
    """Ради этого всё и затевалось: человек должен увидеть, чем звать элемент в сценарии."""
    got = _clicks(tmp_path, {'testid': {'tree': _button(**{'data-testid': 'checkout'})}})[
        'testid']['pick']

    assert got['selector'] == '[data-testid="checkout"]'
    assert got['tag'] == 'button'
    assert got['selectors'][0] == {'label': 'устойчивый', 'value': '[data-testid="checkout"]',
                                   'count': 1}


def test_inspect_click_adds_a_variant_by_text(tmp_path):
    """Текст переживает правку вёрстки лучше пути — но браузеру такой селектор не по зубам."""
    got = _clicks(tmp_path, {'text': {'tree': _button()}})['text']['pick']

    assert [row for row in got['selectors'] if row['label'] == 'по тексту'] == [
        {'label': 'по тексту', 'value': 'button:has-text("Оформить")', 'count': 1}]


def test_inspect_click_counts_a_selector_the_browser_cannot_parse_as_unknown(tmp_path):
    got = _clicks(tmp_path, {'edge': {'tree': {'t': 'ul', 'c': [
        _button('Оформить'), _button('Отменить', want=True)]}}})['edge']['pick']

    edges = {row['value']: row['count'] for row in got['selectors'] if ':first-child' in row['value']}

    assert edges and set(edges.values()) == {-1}


def test_inspect_click_offers_no_duplicate_selectors(tmp_path):
    """Варианты, отличающиеся ничем, — не выбор: показывать их значит путать человека."""
    got = _clicks(tmp_path, {'list': {'tree': {'t': 'ul', 'c': [
        _button('Оформить', **{'data-testid': 'checkout'}),
        _button('Отменить', want=True, **{'data-testid': 'cancel'})]}}})['list']['pick']

    values = [row['value'] for row in got['selectors']]

    assert len(values) == len(set(values))
    assert 0 < len(values) <= insp.BROWSER_INSPECT_SELECTOR_VARIANTS


def test_inspect_click_carries_the_markup_but_only_its_beginning(tmp_path):
    got = _clicks(tmp_path, {'long': {'tree': _button(text='с' * 6000)}})['long']['pick']

    assert got['html'].startswith('<button')
    assert len(got['html']) <= insp.BROWSER_INSPECT_HTML_LIMIT


def test_inspect_click_stops_reporting_after_the_mode_is_off(tmp_path):
    """Выключенный инспектор не перехватывает клики: `preventDefault` украл бы переход."""
    got = _clicks(tmp_path, {'off': {'tree': _button(**{'data-testid': 'checkout'}),
                                     'off': True, 'after_off': True}})['off']

    assert got['count'] == 1 and got['log'] == ['mousemove', 'click', '-mousemove', '-click']


def test_inspect_script_installs_itself_once_per_document(tmp_path):
    """Флаг на документе: повторный `evaluate` того же скрипта не должен вешать вторые слушатели."""
    got = _clicks(tmp_path, {'again': {'tree': _button(), 'again': True}})['again']

    assert got['api'] is True and got['log'] == ['mousemove', 'click']
