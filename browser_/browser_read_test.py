"""Тесты читаемого текста страницы — офлайн: страница подменена, браузер не нужен.

Проверяются оба слоя. Со стороны Python — упаковка ответа `browser_read_page`
(обрезка, счётчик знаков, флаг усечения, поведение при сбое) на подставной
странице. Со стороны JavaScript — сам обход DOM: подставной DOM собирается в
Node, который есть в системе; сам обход берётся дословно из модуля, поэтому
проверяется рабочий код, а не его пересказ.
"""
import asyncio
import json
import shutil
import subprocess

import pytest

from browser_.browser_read import (
    BROWSER_READ_JS,
    BROWSER_READ_LINK_LIMIT,
    BROWSER_READ_LINK_TEXT_LIMIT,
    BROWSER_READ_TEXT_LIMIT,
    _url,
    browser_read_page,
    browser_read_squeeze,
)

NODE = shutil.which('node')


# ── слой Python: упаковка ответа ────────────────────────────────────────────


class _Page:
    """Страница Playwright: только evaluate, title и адрес — остальное не нужно."""

    def __init__(self, result=None, url='https://site.test/a', title='Страница', boom=''):
        self._result = result if result is not None else {'text': 'Привет', 'links': []}
        self._title = title
        self._boom = boom
        self._url = url
        self.calls = []

    @property
    def url(self):
        return self._url

    async def evaluate(self, script, args):
        self.calls.append((script, args))
        if self._boom:
            raise RuntimeError(self._boom)
        return self._result

    async def title(self):
        if self._title is None:
            raise RuntimeError('контекст страницы разрушен')
        return self._title


class _UrlOnlyBrokenPage(_Page):
    """Страница, адрес которой уже не прочитать — она закрыта."""

    @property
    def url(self):
        raise RuntimeError('страница закрыта')


def test_read_page_returns_the_declared_shape():
    page = _Page(result={'text': 'Первый\n\n\nвторой', 'links': [{'text': 'Дальше', 'href': '/x'}]})

    out = asyncio.run(browser_read_page(page))

    assert out == {'title': 'Страница', 'url': 'https://site.test/a', 'text': 'Первый\n\nвторой',
                   'chars': 14, 'truncated': False,
                   'links': [{'text': 'Дальше', 'href': '/x'}], 'error': ''}


def test_read_page_args_go_to_the_page_script():
    page = _Page()

    asyncio.run(browser_read_page(page, selector='', links='да', limit=500))

    script, args = page.calls[0]
    assert script is BROWSER_READ_JS
    assert args == ['body', 500, True, BROWSER_READ_LINK_LIMIT, BROWSER_READ_LINK_TEXT_LIMIT]

def test_read_page_selector_and_flags_pass_through():
    page = _Page()

    asyncio.run(browser_read_page(page, selector='main', links=False, limit=BROWSER_READ_TEXT_LIMIT))

    assert page.calls[0][1] == ['main', BROWSER_READ_TEXT_LIMIT, False,
                                BROWSER_READ_LINK_LIMIT, BROWSER_READ_LINK_TEXT_LIMIT]


def test_read_page_counts_and_flags_the_cut_text():
    page = _Page(result={'text': 'а' * 50})

    out = asyncio.run(browser_read_page(page, limit=20))

    assert out['text'] == 'а' * 20 and out['chars'] == 20
    assert out['truncated'] is True


def test_read_page_keeps_the_page_truncation_flag():
    page = _Page(result={'text': 'короткий', 'truncated': True})

    out = asyncio.run(browser_read_page(page, limit=1000))

    assert out['truncated'] is True and out['chars'] == 8


def test_read_page_of_empty_result_is_empty_but_clean():
    page = _Page(result={})

    out = asyncio.run(browser_read_page(page))

    assert out['text'] == '' and out['chars'] == 0 and out['links'] == [] and out['error'] == ''


def test_read_page_failure_comes_back_as_error_not_exception():
    # Страница могла уйти на другой адрес посреди обхода — ответ обязан остаться целым.
    page = _Page(boom='Execution context was destroyed\nвторая строка стека')

    out = asyncio.run(browser_read_page(page))

    assert out['text'] == '' and out['chars'] == 0 and out['truncated'] is False
    assert out['url'] == 'https://site.test/a'
    assert out['error'] == 'Execution context was destroyed'


def test_read_page_error_line_is_cut_to_two_hundred():
    page = _Page(boom='x' * 500)

    out = asyncio.run(browser_read_page(page))

    assert out['error'] == 'x' * 200


def test_read_page_survives_broken_title_and_address():
    page = _UrlOnlyBrokenPage(result={'text': 'текст'}, title=None)

    out = asyncio.run(browser_read_page(page))

    assert out['title'] == '' and out['url'] == '' and out['error'] == ''
    assert out['text'] == 'текст'


def test_url_helper_is_silent_about_a_closed_page():
    assert _url(_Page(url='https://site.test/b')) == 'https://site.test/b'
    assert _url(_UrlOnlyBrokenPage()) == ''


# ── слой Python: сжатие текста ───────────────────────────────────────────────


def test_squeeze_collapses_blank_runs():
    # Одна пустая строка остаётся: она разделяет абзацы, десять — лишнее.
    assert browser_read_squeeze('а\n\n\n\n\nб') == 'а\n\nб'


def test_squeeze_trims_line_whitespace_and_edges():
    assert browser_read_squeeze('   а   б  \n\n   в   ') == 'а б\n\nв'


def test_squeeze_drops_repeated_menu():
    # То же меню, отрисованное для широкого и узкого экрана, — не два меню.
    assert browser_read_squeeze('Меню\nПункт\nПункт\nПункт\nПодвал') == 'Меню\nПункт\nПодвал'


def test_squeeze_keeps_repeats_divided_by_a_blank_line():
    assert browser_read_squeeze('Меню\n\nМеню') == 'Меню\n\nМеню'


def test_squeeze_drops_lone_list_marker():
    assert browser_read_squeeze('- \nтекст списка') == 'текст списка'
    assert browser_read_squeeze('а\n-\nб') == 'а\nб'


def test_squeeze_of_nothing_is_empty():
    assert browser_read_squeeze('') == ''
    assert browser_read_squeeze('\n\n  \n') == ''
    assert browser_read_squeeze(None) == ''


def test_squeeze_leaves_single_newline_structure():
    assert browser_read_squeeze('# Заголовок\n\n- раз\n- два\n\nПодвал') == '# Заголовок\n\n- раз\n- два\n\nПодвал'


# ── слой JavaScript: обход DOM на подставном дереве ─────────────────────────

HARNESS = r"""
const fs = require('fs');

class Text {
  constructor(value) { this.nodeType = 3; this._t = value; }
  get textContent() { return this._t; }
}

class El {
  constructor(tag, attrs, kids, props) {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this._attrs = attrs || {};
    this.childNodes = kids || [];
    Object.assign(this, props || {});
    if (this.value === undefined) this.value = null;
    if (this.checked === undefined) this.checked = false;
    if (this.style === undefined) this.style = {};
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this._attrs, name) ? this._attrs[name] : null;
  }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(''); }
  get innerText() { return this.textContent; }
  get href() { return this.getAttribute('href') || ''; }
  querySelectorAll(selector) { return findAll(this, selector.replace('[href]', ''), []); }
}

const T = (value) => new Text(value);
const E = (tag, attrs, kids, props) => new El(tag, attrs, kids, props);

function findAll(node, tag, out) {
  for (const kid of node.childNodes) {
    if (kid.nodeType === 1) {
      if (kid.tagName === tag.toUpperCase()) out.push(kid);
      findAll(kid, tag, out);
    }
  }
  return out;
}

const body = E('BODY', {}, [
  E('H1', {}, [T('Отчёт   за   квартал')]),
  E('SCRIPT', {}, [T('var secret = 1;')]),
  E('STYLE', {}, [T('body { color: red }')]),
  E('DIV', {}, [T('шаблон будущего сообщения')], {style: {display: 'none'}}),
  E('DIV', {'aria-hidden': 'true'}, [T('заготовка модального окна')]),
  E('SPAN', {}, [T('свернутое меню')], {style: {visibility: 'hidden'}}),
  E('P', {}, [T('Первый   абзац'), E('BR'), T('вторая строка')]),
  E('UL', {}, [E('LI', {}, [T('пункт один')]), E('LI', {}, [T('   ')])]),
  E('H2', {}, [T('Профиль')]),
  E('FORM', {}, [
    E('INPUT', {type: 'text', name: 'login'}, [], {value: 'vasyl'}),
    E('INPUT', {type: 'password', name: 'pass'}, [], {value: 'секрет'}),
    E('INPUT', {type: 'checkbox', name: 'agree'}, [], {checked: true}),
    E('INPUT', {type: 'text', name: 'nick'}),
    E('TEXTAREA', {placeholder: 'Комментарий'}, [], {value: 'обычный текст'}),
    E('SELECT', {name: 'city'}, [E('OPTION', {}, [T('Москва')])], {value: 'Москва'}),
  ]),
  E('IMG', {alt: 'Логотип'}),
  E('A', {href: '/one'}, [T('Первая')]),
  E('A', {href: '/one'}, [T('Дубль')]),
  E('A', {href: 'javascript:void(0)'}, [T('Кнопка')]),
  E('A', {}, [T('Без адреса')]),
  E('A', {href: '/hidden'}, [T('Скрытая ссылка')], {style: {display: 'none'}}),
]);

const pick = (selector) => {
  if (!selector || selector === 'body') return body;
  if (selector.startsWith('.')) {
    const all = findAll(body, '*', []);
    return all.find((el) => (el.getAttribute('class') || '').split(' ').includes(selector.slice(1))) || null;
  }
  const found = findAll(body, selector, []);
  return found.length ? found[0] : null;
};

global.document = {
  body: body,
  querySelector: (selector) => pick(selector),
  querySelectorAll: (selector) => findAll(body, selector.replace('[href]', ''), []),
};
global.window = {getComputedStyle: (el) => ({display: el.style.display || 'block',
                                           visibility: el.style.visibility || 'visible'})};

const read = require(process.argv[2]);
console.log(JSON.stringify(read(JSON.parse(process.argv[3]))));
"""


def _run_js(tmp_path, args):
    """Собрать модуль обхода дословно из `BROWSER_READ_JS` и прогнать на подставном DOM."""
    if not NODE:
        pytest.skip('node нужен, чтобы проверить обход DOM')
    module = tmp_path / 'read.js'
    module.write_text('module.exports = ' + BROWSER_READ_JS + ';\n', encoding='utf-8')
    harness = tmp_path / 'harness.js'
    harness.write_text(HARNESS, encoding='utf-8')

    proc = subprocess.run([NODE, str(harness), str(module), json.dumps(list(args))],
                          capture_output=True, text=True, timeout=30)

    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_js_is_valid_javascript(tmp_path):
    if not NODE:
        pytest.skip('node нужен, чтобы проверить синтаксис обхода')
    script = tmp_path / 'read.js'
    script.write_text('module.exports = ' + BROWSER_READ_JS + ';\n', encoding='utf-8')

    proc = subprocess.run([NODE, '--check', str(script)], capture_output=True, text=True, timeout=30)

    assert proc.returncode == 0, proc.stderr


def test_js_keeps_structure_and_drops_the_invisible(tmp_path):
    out = _run_js(tmp_path, ['body', 20000, False, BROWSER_READ_LINK_LIMIT, BROWSER_READ_LINK_TEXT_LIMIT])
    text = out['text']

    assert '# Отчёт за квартал' in text
    assert '## Профиль' in text
    assert '- пункт один' in text
    assert 'Первый абзац' in text
    assert 'шаблон будущего сообщения' not in text
    assert 'заготовка модального окна' not in text
    assert 'свернутое меню' not in text
    assert 'var secret = 1;' not in text
    assert 'color: red' not in text
    assert out['links'] == []


def test_js_shows_field_values_but_never_a_password(tmp_path):
    out = _run_js(tmp_path, ['body', 20000, False, BROWSER_READ_LINK_LIMIT, BROWSER_READ_LINK_TEXT_LIMIT])
    text = out['text']

    assert '[login: vasyl]' in text
    assert '[nick: пусто]' in text
    assert '[agree: да]' in text
    assert '[Комментарий: обычный текст]' in text
    assert '[city: Москва]' in text
    assert 'секрет' not in text
    assert '[pass: ***]' in text


def test_js_shows_alt_of_image(tmp_path):
    out = _run_js(tmp_path, ['body', 20000, False, 200, 120])

    assert '![Логотип]' in out['text']


def test_js_collects_unique_visible_links(tmp_path):
    out = _run_js(tmp_path, ['body', 20000, True, BROWSER_READ_LINK_LIMIT, BROWSER_READ_LINK_TEXT_LIMIT])

    assert [link['href'] for link in out['links']] == ['/one']
    assert out['links'][0]['text'] == 'Первая'


def test_js_respects_the_link_limit(tmp_path):
    out = _run_js(tmp_path, ['body', 20000, True, 1, BROWSER_READ_LINK_TEXT_LIMIT])

    assert [link['href'] for link in out['links']] == ['/one']


def test_js_stops_at_the_sign_limit_and_says_so(tmp_path):
    whole = _run_js(tmp_path, ['body', 20000, False, 200, 120])['text']

    out = _run_js(tmp_path, ['body', 8, False, 200, 120])

    assert out['truncated'] is True
    assert 0 < len(out['text']) < len(whole)


def test_js_reads_only_the_requested_part(tmp_path):
    out = _run_js(tmp_path, ['h2', 20000, False, 200, 120])

    assert out['text'].strip() == '## Профиль'


def test_js_of_unknown_selector_falls_back_to_body(tmp_path):
    out = _run_js(tmp_path, ['.нет-такого-класса', 20000, False, 200, 120])

    assert '# Отчёт за квартал' in out['text']
