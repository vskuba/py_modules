"""Тесты наблюдателя DOM — офлайн: страницы и контексты — подмены, JS проверяется текстом.

Стоит за наблюдением страница или нет — решают функции-разборщики на живых
структурах Python: сборщик пачек, лимит записей со счётчиком потерянных, команды
start/stop/info/take и подстановка констант в страничный скрипт.
"""
import asyncio
import time

import browser_.browser_watch as watch


class _Page:
    def __init__(self, closed=False):
        self.closed = closed
        self.evals = []

    def is_closed(self):
        return self.closed

    async def evaluate(self, js, arg=None):
        self.evals.append(js)

    async def wait_for_load_state(self, state):
        self.evals.append(('load', state))


class _Context:
    def __init__(self):
        self.binds = []
        self.scripts = []
        self.events = []

    async def expose_binding(self, name=None, addBinding=None, world=None):
        self.binds.append(name)

    async def add_init_script(self, script):
        self.scripts.append(script)

    def on(self, event, handler):
        self.events.append(event)


def _entry(pages=(), context=None, watch_state=None):
    context = context or _Context()
    entry = {'context': context, 'session_id': 's1'}
    entry['pages'] = list(pages)
    context.pages = entry['pages']
    if watch_state is not None:
        entry['watch'] = watch_state
    return entry


def _state(limit=3, rows=None, dropped=0, **kwargs):
    state = {'rows': rows if rows is not None else [], 'dropped': dropped,
             'limit': limit, 'live': True, 'selector': 'body'}
    state.update(kwargs)
    return state


def _patch_pages(monkeypatch, pages):
    monkeypatch.setattr(watch, 'browser_pool_pages', lambda entry: pages)


# ————— страничный скрипт —————

def test_page_js_has_no_unsubstituted_placeholders():
    js = watch.BROWSER_WATCH_JS
    for token in ('__KEY__', '__FLUSH__', '__TEXT_LIMIT__', '__BATCH_LIMIT__', '__SELECTOR_ONE__'):
        assert token not in js
    assert watch.BROWSER_WATCH_KEY in js
    assert str(watch.BROWSER_WATCH_FLUSH_MS) in js
    assert str(watch.BROWSER_WATCH_BATCH_LIMIT) in js
    assert 'const selectorOf = ' in js and '(el) => {' in js, 'селектор подставлен, а не вырезан'


# ————— пачки с страницы —————

def test_batch_put_appends_rows_with_timestamp():
    entry = _entry()
    entry['watch'] = _state()
    watch._batch_put(entry, {'rows': [{'kind': 'added', 'selector': 'ul.chat',
                                       'text': 'привет'}], 'dropped': 0})
    assert len(entry['watch']['rows']) == 1
    row = entry['watch']['rows'][0]
    assert row['kind'] == 'added' and row['text'] == 'привет' and row['at']


def test_batch_put_evicts_oldest_and_counts_lost():
    entry = _entry(watch_state=_state(limit=2,
                                      rows=[{'kind': 'old', 'selector': '', 'text': '', 'at': 'x'}]))
    for i in range(3):
        watch._batch_put(entry, {'rows': [{'kind': 'n', 'selector': '', 'text': str(i)}]})

    assert [r['text'] for r in entry['watch']['rows']] == ['1', '2']
    assert entry['watch']['dropped'] == 2, 'выброшенное не должно теряться молча'


def test_batch_put_truncates_fields_and_skips_garbage():
    entry = _entry(watch_state=_state(limit=10))
    watch._batch_put(entry, {'rows': [
        {'kind': 'k' * 50, 'selector': 's' * 900, 'text': 't' * 900},
        'не словарь',
        {'kind': 'childList'},
    ], 'dropped': 4})

    assert len(entry['watch']['rows']) == 2
    assert len(entry['watch']['rows'][0]['kind']) == 20
    assert len(entry['watch']['rows'][0]['selector']) == 500
    assert len(entry['watch']['rows'][0]['text']) == watch.BROWSER_WATCH_TEXT_LIMIT
    assert entry['watch']['rows'][1]['text'] == ''
    assert entry['watch']['dropped'] == 4


def test_batch_put_survives_broken_payload_and_missing_state():
    watch._batch_put({}, {'rows': []})                    # наблюдателя нет — молча

    entry = _entry(watch_state=_state())
    watch._batch_put(entry, 'не словарь')                 # мусор из окна — молча
    watch._batch_put(entry, {'rows': 'не список'})
    watch._batch_put(entry, {'dropped': 3})               # без строк — только счётчик
    assert entry['watch']['rows'] == [] and entry['watch']['dropped'] == 3


# ————— команды —————

def test_start_installs_once_and_resets_rows(monkeypatch):
    entry = _entry()
    _patch_pages(monkeypatch, [])

    info = asyncio.run(watch.browser_watch_start(entry, selector='ul.chat', attributes=False))
    assert info['live'] is True and info['selector'] == 'ul.chat'
    assert entry['context'].binds == [watch.BROWSER_WATCH_BINDING]
    assert len(entry['context'].scripts) == 1, 'init-скрипт ставится однажды'
    assert 'page' in entry['context'].events, 'всплывшее окно должно попасть под наблюдение'

    entry['watch']['rows'] = [{'kind': 'old', 'selector': '', 'text': '', 'at': 'x'}]
    asyncio.run(watch.browser_watch_start(entry))
    assert entry['watch']['rows'] == [], 'повторный старт начинает историю с чистого листа'
    assert len(entry['context'].scripts) == 1


def test_start_defaults_and_string_limit(monkeypatch):
    entry = _entry()
    _patch_pages(monkeypatch, [])
    info = asyncio.run(watch.browser_watch_start(entry, limit='120'))
    assert info['selector'] == 'body'
    assert entry['watch']['limit'] == 120, 'лимит приезжает и строкой из формы'


def test_start_wakes_live_pages_with_options(monkeypatch):
    page = _Page()
    entry = _entry(pages=[page])
    _patch_pages(monkeypatch, [page])
    asyncio.run(watch.browser_watch_start(entry, selector='ul.chat', attributes=True))
    assert len(page.evals) == 2, 'скрипт, ожидание загрузки, запуск с настройкой'
    assert 'w.start' in page.evals[-1]


def test_stop_drops_state_and_stops_pages(monkeypatch):
    page = _Page()
    rows = [{'kind': 'r', 'selector': '', 'text': 'x', 'at': 't'}]
    entry = _entry(pages=[page], watch_state=_state(rows=rows))
    _patch_pages(monkeypatch, [page])

    assert asyncio.run(watch.browser_watch_stop(entry)) == rows
    assert 'watch' not in entry, 'последний наблюдатель убирает и скрипт, и состояние'
    assert any('w.stop' in js for js in page.evals)
    assert page.evals.count(watch.BROWSER_WATCH_JS) <= 1


def test_stop_without_watch_is_empty(monkeypatch):
    _patch_pages(monkeypatch, [])
    assert asyncio.run(watch.browser_watch_stop(_entry())) == []


def test_info_shape_with_and_without_watcher():
    assert watch.browser_watch_info(None) == {'live': False, 'rows': 0, 'dropped': 0,
                                             'selector': '', 'uptime_sec': 0}

    state = _state(rows=[{'kind': 'r', 'selector': '', 'text': 'x', 'at': 't'}],
                   dropped=5, started_at=time.time() - 10)
    info = watch.browser_watch_info(state)
    assert info['live'] is True and info['rows'] == 1 and info['dropped'] == 5
    assert info['selector'] == 'body' and info['uptime_sec'] >= 10


def test_take_clears_by_default_and_keeps_on_demand():
    rows = [{'kind': 'r', 'selector': '', 'text': 'x', 'at': 't'}]
    entry = _entry(watch_state=_state(rows=rows))

    assert watch.browser_watch_take(entry, clear=False) == rows
    assert entry['watch']['rows'] == rows
    assert watch.browser_watch_take(entry) == rows
    assert entry['watch']['rows'] == [] and entry['watch']['dropped'] == 0

    entry.pop('watch')
    assert watch.browser_watch_take(entry) == []


# ————— обвес страницы —————

def test_install_puts_binding_script_and_listener_once():
    entry = _entry()
    asyncio.run(watch._install(entry))
    assert entry['watch_installed'] is True
    assert entry['context'].binds == [watch.BROWSER_WATCH_BINDING]
    assert entry['context'].scripts == [watch.BROWSER_WATCH_JS]

    asyncio.run(watch._install(entry))
    assert len(entry['context'].binds) == 1


def test_page_start_scripts_page_and_starts_with_options():
    page = _Page()
    asyncio.run(watch._page_start(page, {'selector': 'ul.chat', 'attributes': True}))
    assert page.evals[0] == watch.BROWSER_WATCH_JS, 'уже открытым окнам скрипт ставится здесь'
    assert 'w.start(opts)' in page.evals[-1]


def test_page_start_skips_dead_page():
    page = _Page(closed=True)
    asyncio.run(watch._page_start(page, {'selector': 'body'}))
    assert page.evals == []


def test_page_arm_arms_without_wait_then_starts():
    """Догон всплывшего окна: дождаться документ и включить наблюдение по настройке."""
    page = _Page()
    asyncio.run(watch._page_arm(page, _state(selector='ul.chat')))
    assert page.evals == [('load', 'domcontentloaded'), watch.BROWSER_WATCH_JS, page.evals[2]]
    assert 'w.start(opts)' in page.evals[-1]


def test_page_stop_silent_for_dead_page():
    page = _Page(closed=True)
    asyncio.run(watch._page_stop(page))
    assert page.evals == []
