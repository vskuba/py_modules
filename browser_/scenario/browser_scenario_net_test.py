"""Тесты перехвата сети — офлайн: страница подставная, слушателей зовём сами.

Важно не то, что `page.on` был вызван, а что в запись попадает годный для повтора
запрос и не попадает то, от чего потом болит: чужая сессия в заголовках, ответ,
приписанный не своему запросу, мегабайты тела ради журнала. Слушатель живёт внутри
движка, поэтому часть проверок — «не осыпался ли прогон».
"""
import asyncio

import pytest

import browser_.scenario.browser_scenario_net as net_mod
from browser_.scenario.browser_scenario_net import (BROWSER_SCENARIO_NET_BODY_LIMIT,
                                                   browser_scenario_net_dump,
                                                   browser_scenario_net_new,
                                                   browser_scenario_net_start,
                                                   browser_scenario_net_stop)


# ————— запись о запросе —————

def test_new_state_is_empty_and_listeners_free():
    assert browser_scenario_net_new() == {'rows': [], 'filter': '', 'handler': None,
                                          'answer': None}


def test_row_carries_what_a_replay_needs():
    """Смысл перехвата — заменить прогон одним HTTP-запросом: адрес, метод, тип и тело."""
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url='https://site/api/chat', method='POST',
                                  post_data='{"text":"привет"}', resource_type='xhr',
                                  headers={'content-type': 'application/json'}))

    [row] = net['rows']

    assert row['method'] == 'POST' and row['url'] == 'https://site/api/chat'
    assert row['kind'] == 'xhr' and row['body'] == '{"text":"привет"}'
    assert row['headers'] == {'content-type': 'application/json'}
    # «ответа ещё не было» — это None, а не пустой ответ: различают оборванный запрос.
    assert row['status'] is None and row['answer'] == ''


def test_session_headers_are_never_recorded():
    """⚠ Проверяет безопасность, а не объём: `cookie` и `authorization` — сама сессия,
    уйди они в `extract`, чужой вход лежит в нашей базе открытым текстом."""
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(headers={
        'cookie': 'session=abc123', 'authorization': 'Bearer t0ken',
        'referer': 'https://site/chat', 'content-type': 'text/plain;charset=UTF-8',
        'x-extra': 'which must not travel'}))

    [row] = net['rows']

    assert 'cookie' not in row['headers'] and 'authorization' not in row['headers']
    assert 'x-extra' not in row['headers'], 'список закрытый: чего в нём нет, то не пишется'
    assert row['headers']['referer'] == 'https://site/chat'
    assert row['headers']['content-type'] == 'text/plain;charset=UTF-8'


def test_header_value_is_capped():
    """Значение заголовка в журнале обрезается: в `accept` иногда километры, а адрес
    запроса нужен целиком — он ниже."""
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(headers={'accept': 'x' * 5000}))

    assert len(net['rows'][0]['headers']['accept']) == 200


def test_body_is_capped_and_get_has_no_body():
    """Тело загрузки — мегабайт; в журнал он не едет целиком. У GET тела нет вовсе,
    и это не ошибка слушателя."""
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(post_data='a' * 100_000))
    page.fire('request', _Request(post_data=None))

    assert len(net['rows'][0]['body']) == BROWSER_SCENARIO_NET_BODY_LIMIT
    assert net['rows'][1]['body'] == ''


def test_long_url_is_capped_in_the_row():
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url='https://site/' + 'p' * 5000 + '?q=1'))

    assert len(net['rows'][0]['url']) == 1000


@pytest.mark.parametrize(('url', 'needle', 'kept'), [
    ('https://site/api/chat', 'api/chat', True),
    ('https://site/api/chat', 'API', True),          # регистр не важен
    ('https://site/api/chat', 'image', False),
])
def test_filter_keeps_only_matching_urls(url, needle, kept):
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net, needle)
    page.fire('request', _Request(url=url))

    assert len(net['rows']) == (1 if kept else 0)


def test_rows_are_capped():
    """Лента шлёт десятки запросов; без предела трасса распухла бы до бесполезной."""
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    for i in range(net_mod.BROWSER_SCENARIO_NET_LIMIT + 60):
        page.fire('request', _Request(url=f'https://site/{i}'))

    assert len(net['rows']) == net_mod.BROWSER_SCENARIO_NET_LIMIT


def test_broken_request_does_not_break_the_run():
    """⚠ Слушатель живёт внутри Playwright: исключение в нём уронило бы не шаг,
    а весь прогон."""
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Boom())

    assert net['rows'] == []


def test_restart_watches_again_not_twice():
    """⚠ Второй `net_watch` — «смотри заново»: иначе записи первого съёма попали бы
    во второй и разобрать, что чему принадлежит, было бы нечем."""
    page = _Page()
    net = browser_scenario_net_new()
    browser_scenario_net_start(page, net, 'first')
    page.fire('request', _Request(url='https://site/first/1'))
    assert len(net['rows']) == 1

    track = browser_scenario_net_start(page, net, 'second')

    assert page.listeners('request') == 1 and page.listeners('response') == 1
    page.fire('request', _Request(url='https://site/first/1'))   # из прошлого съёма
    page.fire('request', _Request(url='https://site/second/1'))

    assert [row['url'] for row in net['rows']] == ['https://site/second/1']
    assert track == 'слежу за «second»'


def test_track_line_names_the_filter():
    page, net = _Page(), browser_scenario_net_new()

    assert browser_scenario_net_start(page, net) == 'слежу за всем'
    assert browser_scenario_net_start(page, net, 'api/chat') == 'слежу за «api/chat»'


# ————— ответ на запрос —————

def test_response_fills_the_last_unanswered_request_with_that_url():
    """⚠ Поиск с конца: один адрес дёргают по многу раз (опросы статуса, повторы),
    поиск с начала приписал бы ответ первому из них."""
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url='https://site/status'))
    page.fire('request', _Request(url='https://site/status'))

    page.fire('response', _Response(url='https://site/status', status=204))

    assert [row['status'] for row in net['rows']] == [None, 204]

    page.fire('response', _Response(url='https://site/status', status=200))

    assert [row['status'] for row in net['rows']] == [200, 204]


def test_response_after_an_answered_row_changes_nothing():
    """Третий ответ на те же два запроса — не новый запрос и не порча прежнего."""
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url='https://site/x'))
    page.fire('response', _Response(url='https://site/x', status=200))

    page.fire('response', _Response(url='https://site/x', status=500))

    assert [row['status'] for row in net['rows']] == [200]


def test_response_to_a_request_we_never_recorded_is_dropped():
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net, '/api/')
    page.fire('response', _Response(url='https://site/static/app.js', status=200))

    assert net['rows'] == []


def test_response_of_truncated_url_still_finds_its_row():
    """Обрезка адреса в записи и в слушателе ответа обязана быть одинаковой: разойдутся —
    и длинный POST чата дожил бы до журнала без статуса."""
    url = 'https://site/api/chat?thread=' + 't' * 2000
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url=url))

    page.fire('response', _Response(url=url, status=201))

    assert net['rows'][0]['status'] == 201


def test_missing_status_becomes_zero_not_a_crash():
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url='https://site/x'))
    page.fire('response', _Response(url='https://site/x', status=None))

    assert net['rows'][0]['status'] == 0


def test_json_answer_is_read_into_the_row():
    """⚠ 200 — это «сервер нас услышал». Отказ приложения живёт ВНУТРИ тела: кнопка
    нажата, ответ 200, заказа нет — без тела такой случай не разобрать."""
    page, net = _Page(), browser_scenario_net_new()

    async def drive():
        browser_scenario_net_start(page, net)
        page.fire('request', _Request(url='https://site/order', method='POST'))
        page.fire('response', _Response(url='https://site/order', status=200,
                                        content_type='application/json; charset=utf-8',
                                        body='{"error":"нет склада"}'))
        await asyncio.sleep(0.05)

    asyncio.run(drive())

    assert net['rows'][0]['answer'] == '{"error":"нет склада"}'


def test_answer_body_is_capped():
    page, net = _Page(), browser_scenario_net_new()

    async def drive():
        browser_scenario_net_start(page, net)
        page.fire('request', _Request(url='https://site/log'))
        page.fire('response', _Response(url='https://site/log', content_type='text/plain',
                                        body='x' * 40_000))
        await asyncio.sleep(0.05)

    asyncio.run(drive())

    assert len(net['rows'][0]['answer']) == BROWSER_SCENARIO_NET_BODY_LIMIT


def test_binary_answer_is_not_downloaded():
    """Картинки и скрипты: мегабайты в памяти ради строки журнала, которую никто
    не прочтёт. Тело читают только у разбираемых типов."""
    page, net = _Page(), browser_scenario_net_new()
    response = _Response(url='https://site/pic.png', content_type='image/png', body='x' * 100)

    async def drive():
        browser_scenario_net_start(page, net)
        page.fire('request', _Request(url='https://site/pic.png'))
        page.fire('response', response)
        await asyncio.sleep(0.05)

    asyncio.run(drive())

    assert net['rows'][0]['answer'] == '' and response.reads == 0


def test_unreadable_body_leaves_the_row_and_the_run_alone():
    page, net = _Page(), browser_scenario_net_new()

    async def drive():
        browser_scenario_net_start(page, net)
        page.fire('request', _Request(url='https://site/x'))
        page.fire('response', _Response(url='https://site/x', content_type='application/json',
                                        body='boom', explode=True))
        await asyncio.sleep(0.05)

    asyncio.run(drive())

    assert net['rows'][0]['answer'] == '' and net['rows'][0]['status'] == 200


def test_body_reader_without_a_loop_is_quiet():
    """Слушатель синхронный: вне цикла задач нет, и это не повод ронять шаг."""
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url='https://site/x'))
    page.fire('response', _Response(url='https://site/x', content_type='application/json'))

    assert net['rows'][0]['status'] == 200 and net['rows'][0]['answer'] == ''


# ————— снятие и выдача —————

def test_stop_removes_listeners_and_is_silent_about_nothing():
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    browser_scenario_net_stop(page, net)

    page.fire('request', _Request(url='https://site/x'))
    assert net['rows'] == [] and page.listeners('request') == 0

    browser_scenario_net_stop(page, net)          # повторный — молча
    browser_scenario_net_stop(page, None)          # прогон без перехвата
    browser_scenario_net_stop(page, browser_scenario_net_new())


def test_dump_returns_rows_and_filters_over_them():
    """Следить широко, разбирать узко: один прогон отвечает и «что вообще уходит»,
    и «а вот это куда»."""
    page, net = _Page(), browser_scenario_net_new()
    browser_scenario_net_start(page, net)
    page.fire('request', _Request(url='https://site/api/chat'))
    page.fire('request', _Request(url='https://site/static/app.js'))
    browser_scenario_net_stop(page, net)

    assert [row['url'] for row in browser_scenario_net_dump(net)] == \
        ['https://site/api/chat', 'https://site/static/app.js']
    assert [row['url'] for row in browser_scenario_net_dump(net, 'API/CHAT')] == \
        ['https://site/api/chat']
    assert browser_scenario_net_dump(net, 'промаха нет') == []


def test_dump_of_nothing_is_an_empty_list():
    assert browser_scenario_net_dump(None) == []
    assert browser_scenario_net_dump({}) == []


# ————— подставное —————


class _Page:
    """Страница-подделка: слушатели складывает в список и зовёт их по `fire`."""

    def __init__(self):
        self._handlers = {}

    def on(self, event, handler):
        self._handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        held = self._handlers.get(event, [])
        if handler in held:
            held.remove(handler)

    def listeners(self, event):
        return len(self._handlers.get(event, []))

    def fire(self, event, subject):
        for handler in list(self._handlers.get(event, [])):
            handler(subject)


class _Request:
    def __init__(self, url='https://site/x', method='GET', post_data='', headers=None,
                 resource_type='document'):
        self.url, self.method, self.post_data = url, method, post_data
        self.headers = headers if headers is not None else {'content-type': 'text/plain'}
        self.resource_type = resource_type


class _Response:
    def __init__(self, url='https://site/x', status=200, content_type='application/json',
                 body='', explode=False):
        self.url, self.status, self.body = url, status, body
        self.headers = {'content-type': content_type}
        self.explode, self.reads = explode, 0

    async def text(self):
        self.reads += 1
        if self.explode:
            raise RuntimeError('тело недоступно: страница уже ушла')
        return self.body


class _Boom:
    """Запрос, у которого отвалилось всё, что слушатель пытается прочитать."""

    @property
    def headers(self):
        raise RuntimeError('нет соединения')

    @property
    def post_data(self):
        raise RuntimeError('нет соединения')

    @property
    def resource_type(self):
        raise RuntimeError('нет соединения')

    @property
    def method(self):
        raise RuntimeError('нет соединения')

    @property
    def url(self):
        raise RuntimeError('нет соединения')
