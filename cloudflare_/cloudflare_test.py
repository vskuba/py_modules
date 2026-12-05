"""Тесты `cloudflare_`: разбор диагноза, сбор сети, классификация виджета, ожидание токена — офлайн.

Страницы, фреймы и ответы Playwright подставные: проверяются решения модуля
(какой вердикт, куда бить мышью, что считать токеном), а не живой вызов.
"""
import asyncio

import cloudflare_.cloudflare as cf
from cloudflare_.cloudflare import (
    CLOUDFLARE_TOKEN_INPUT, CLOUDFLARE_TOKEN_MIN_LEN, CLOUDFLARE_WIDGET_HOST,
    cloudflare_challenge_diagnose, cloudflare_token_read, cloudflare_token_wait,
    cloudflare_watch, cloudflare_widget_box, cloudflare_widget_click,
    cloudflare_widget_state)

# Токен «длинный»: ровно порог и за порогом.
TOKEN_OK = 'T' * (CLOUDFLARE_TOKEN_MIN_LEN + 20)


# ————— диагноз по собранным ответам —————

def test_nonempty_token_beats_every_event_rule():
    """Непустой токен перекрывает всё: даже 401 на /pat/ за прошедший раунд."""
    events = [_ev('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/pat/', 401)]
    assert cloudflare_challenge_diagnose(events, TOKEN_OK)['verdict'] == 'passed'


def test_token_shorter_than_min_len_is_not_passed():
    """Поле короче порога — то не токен: пустое/обрубленное поле не успех."""
    short = 'T' * (CLOUDFLARE_TOKEN_MIN_LEN - 1)
    assert cloudflare_challenge_diagnose([], short)['verdict'] == 'silent'


def test_no_events_at_all_is_silent():
    """Ни одного ответа вызова — вердикт `silent`, а не `unknown`."""
    d = cloudflare_challenge_diagnose([])
    assert d['verdict'] == 'silent' and 'ни одного' in d['why']


def test_pat_401_is_missing_private_state_token():
    """401 на redemption-вызове `/pat/` — браузеру нечем платить PST."""
    events = [_ev('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/pat/', 401)]
    d = cloudflare_challenge_diagnose(events)
    assert d['verdict'] == 'pat-missing' and 'Private State Token' in d['why']


def test_401_off_the_pat_path_is_not_pat_rule():
    """401 не на `/pat/` — не признак PST: вердикт остаётся `unknown`."""
    events = [_ev('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/i/123', 401)]
    assert cloudflare_challenge_diagnose(events)['verdict'] == 'unknown'


def test_fo_4xx_names_address_reputation():
    """`/fo/` с 4xx — страница вызова отклонена по очкам, вопрос к адресу выхода."""
    events = [_ev('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/fo/123', 403)]
    d = cloudflare_challenge_diagnose(events)
    assert d['verdict'] == 'scored' and 'репутация' in d['why']


def test_fo_2xx_is_not_scored():
    """`/fo/` с 2xx — норма, репутацию не поминаем."""
    events = [_ev('https://example.com/cdn-cgi/challenge-platform/h/b/fo/123', 200)]
    assert cloudflare_challenge_diagnose(events)['verdict'] == 'unknown'


def test_pat_rule_wins_over_scored_rule():
    """Оба признака в одном сборе: PAT стоит раньше очков по списку правил."""
    events = [_ev('https://example.com/cdn-cgi/challenge-platform/h/b/fo/', 403),
              _ev('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/pat/', 401)]
    assert cloudflare_challenge_diagnose(events)['verdict'] == 'pat-missing'


def test_telemetry_204_is_norm_not_verdict():
    """204 на `/i/` — телеметрия дошла, это норма и не отдельное правило."""
    events = [_ev('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/i/xyz', 204)]
    assert cloudflare_challenge_diagnose(events)['verdict'] == 'unknown'


def test_unknown_verdict_counts_events():
    """В `unknown` число собранных ответов названо в пояснении."""
    events = [_ev('https://challenges.cloudflare.com/a', 200),
              _ev('https://challenges.cloudflare.com/b', 500)]
    d = cloudflare_challenge_diagnose(events)
    assert d['verdict'] == 'unknown' and '2 ответов' in d['why']


# ————— сбор сетевых ответов —————

def test_watch_records_widget_and_platform_skips_others():
    """Слушатель кладёт виджет и challenge-platform, чужие адреса — мимо."""
    page = _WatchPage()
    state = cloudflare_watch(page)
    page.emit('https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/fo/1', 403)
    page.emit('https://site.example/form.js', 200)
    page.emit('https://other.example/cdn-cgi/challenge-platform/i/2', 204)

    assert [e['url'] for e in state['events']] == [
        'https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/fo/1',
        'https://other.example/cdn-cgi/challenge-platform/i/2']
    assert [e['status'] for e in state['events']] == [403, 204]


def test_watch_strips_query_with_request_tokens():
    """Запросные токены не попадают в сбор: после `?` ничего не хранится."""
    page = _WatchPage()
    state = cloudflare_watch(page)
    page.emit('https://challenges.cloudflare.com/script?secret=TOKEN-VALUE', 200)

    assert state['events'][0]['url'] == 'https://challenges.cloudflare.com/script'
    assert 'TOKEN-VALUE' not in state['events'][0]['url']


def test_watch_truncates_long_url_to_tail():
    """Длинный адрес хранится хвостом в 120 символов — признак пути сохраняется."""
    page = _WatchPage()
    state = cloudflare_watch(page)
    url = 'https://challenges.cloudflare.com/' + 'x' * 300 + '/pat/'
    page.emit(url, 401)

    assert state['events'][0]['url'] == url[-120:]
    assert state['events'][0]['url'].endswith('/pat/')


def test_watch_stop_detaches_listener():
    """Без `stop()` слушатель переживёт сессию; после него ответы не пишутся."""
    page = _WatchPage()
    state = cloudflare_watch(page)
    state['stop']()
    page.emit('https://challenges.cloudflare.com/fo', 200)

    assert state['events'] == [] and page.listeners == []


# ————— состояние видимого виджета —————

def test_state_checkbox_text_is_checkbox_case_insensitive():
    """«Verify you are human» любым регистром — исходный чекбокс."""
    for text in ('Verify you are human', 'VERIFY YOU ARE HUMAN'):
        assert _state([_frame_widget(text)]) == 'checkbox', text


def test_state_ok_and_error_marks():
    """Галочка и провал узнаются по своим английским подписям движка."""
    assert _state([_frame_widget('Success! Verified')]) == 'ok'
    assert _state([_frame_widget('Verification failed')]) == 'error'


def test_state_error_mark_wins_over_ok_in_same_text():
    """Обе подписи в одном тексте: `error` в списке раньше — он и отвечает."""
    assert _state([_frame_widget('success, but error happened')]) == 'error'


def test_state_spinner_empty_text_is_pending():
    """Пустой текст (спиннер, галочка-картинка) не классифицируется — `pending`."""
    assert _state([_frame_widget('')]) == 'pending'
    assert _state([_frame_widget(None)]) == 'pending'


def test_state_no_widget_frame_is_empty_string():
    """Фрейма вызова нет вовсе — пустая строка, а не `pending`."""
    assert _state([_Frame('https://site.example/', text='Verify you are human')]) == ''


def test_state_unclassifiable_frame_falls_to_next_frame():
    """Первый фрейм вызова молчит — смотрим следующий, а не сдаёмся на нём."""
    state = _state([_frame_widget(''), _frame_widget('Verified')])
    assert state == 'ok'


def test_state_detached_frame_does_not_break_scan():
    """Отвалившийся фрейм (исключение) не роняет разбор: берём живой."""
    dead = _Frame(cf.CLOUDFLARE_WIDGET_HOST + '/a', fail=True)
    assert _state([dead, _frame_widget('Success')]) == 'ok'
    assert _state([dead]) == 'pending'  # один мёртвый — всё ещё `pending`


def test_state_text_beyond_200_chars_is_not_read():
    """За окном в 200 символов подписи не видно — остаётся `pending`."""
    assert _state([_frame_widget('a' * 250 + ' error')]) == 'pending'


# ————— поиск виджета и клик —————

def test_widget_box_returns_rect_and_searches_through_shadow():
    """Обход передаёт хост вызова и идёт сквозь теневые корни; rect — как есть."""
    box = {'x': 10.0, 'y': 20.0, 'w': 300.0, 'h': 60.0, 'src': 'x'}
    page = _EvalPage(result=box)
    assert asyncio.run(cloudflare_widget_box(page)) == box
    assert page.arg == CLOUDFLARE_WIDGET_HOST
    assert 'shadowRoot' in page.script and 'iframe' in page.script


def test_widget_box_no_widget_is_none():
    """Виджета нет — None, а не пустой dict."""
    assert asyncio.run(cloudflare_widget_box(_EvalPage(result=None))) is None


def test_widget_click_hits_center_of_the_box():
    """Мышь бьёт в центр rect: `mouse.click`, а не синтетический клик по элементу."""
    page = _EvalPage(result={'x': 100.0, 'y': 50.0, 'w': 300.0, 'h': 60.0, 'src': ''})
    assert asyncio.run(cloudflare_widget_click(page)) is True
    assert page.mouse.clicks == [(250.0, 80.0)]


def test_widget_click_without_widget_is_false():
    """Ни box, ни клика: False и мышь не тронута."""
    page = _EvalPage(result=None)
    assert asyncio.run(cloudflare_widget_click(page)) is False
    assert page.mouse.clicks == []


def test_widget_click_thin_or_missing_box_is_false():
    """Ширину меньше 2 px кликать некуда — False без клика; ровно 2 px — уже бьём."""
    for w, clicked in ((0, False), (1.5, False), (2, True)):
        page = _EvalPage(result={'x': 10.0, 'y': 20.0, 'w': w, 'h': 10.0, 'src': ''})
        assert asyncio.run(cloudflare_widget_click(page)) is clicked, w
        assert (page.mouse.clicks != []) is clicked, w


# ————— чтение и ожидание токена —————

def test_token_read_uses_contract_selector_and_passes_value():
    """Поле ответа ищется по договору `cf-turnstile-response`; значение — как есть."""
    page = _EvalPage(result='tok-123')
    assert asyncio.run(cloudflare_token_read(page)) == 'tok-123'
    assert CLOUDFLARE_TOKEN_INPUT in page.script or page.arg == CLOUDFLARE_TOKEN_INPUT
    assert 'cf-turnstile-response' in CLOUDFLARE_TOKEN_INPUT


def test_token_wait_returns_token_once_it_is_long_enough(monkeypatch):
    """Поле наполняется после клика — ждём ровно до этого момента и отдаём токен."""
    reads = ['', '', TOKEN_OK]
    naps = _patch_polling(monkeypatch, reads)

    assert asyncio.run(cloudflare_token_wait(_NullPage(), timeout_ms=10000)) == TOKEN_OK
    assert naps.calls == 2


def test_token_wait_short_token_is_never_a_result(monkeypatch):
    """Короткое поле — не токен: крутимся до таймаута и возвращаем пустую строку."""
    naps = _patch_polling(monkeypatch, ['short'] * 10)
    got = asyncio.run(cloudflare_token_wait(_NullPage(), timeout_ms=3000, poll_ms=1000))

    assert got == '' and naps.calls == 3


def test_token_wait_min_len_boundary_is_accepted(monkeypatch):
    """Ровно `CLOUDFLARE_TOKEN_MIN_LEN` символов — уже токен, ждём один опрос меньше."""
    reads = ['', 'T' * CLOUDFLARE_TOKEN_MIN_LEN]
    _patch_polling(monkeypatch, reads)

    assert asyncio.run(cloudflare_token_wait(
        _NullPage(), timeout_ms=3000, poll_ms=1000)) == 'T' * CLOUDFLARE_TOKEN_MIN_LEN


def test_token_wait_zero_timeout_gives_up_immediately(monkeypatch):
    """Нулевой бюджет — ни одного опроса, пустая строка: не виснет."""
    naps = _patch_polling(monkeypatch, [''])
    assert asyncio.run(cloudflare_token_wait(_NullPage(), timeout_ms=0)) == ''
    assert naps.calls == 0


# ————— подставные —————


def _ev(url, status):
    """Строка сбора в формате `cloudflare_watch`."""
    return {'url': url, 'status': status}


class _WatchPage:
    """Подмена страницы для `cloudflare_watch`: слушатели и ручной вызов ответов."""

    def __init__(self):
        self.listeners = []

    def on(self, event, fn):
        assert event == 'response'
        self.listeners.append(fn)

    def remove_listener(self, event, fn):
        self.listeners.remove(fn)

    def emit(self, url, status):
        for fn in list(self.listeners):
            fn(_Response(url, status))


class _Response:
    def __init__(self, url, status):
        self.url = url
        self.status = status


class _Frame:
    """Фрейм iframe вызова: текст на `body` или падение (отвал фрейма)."""

    def __init__(self, url, text='', fail=False):
        self.url = url
        self._text = text
        self._fail = fail

    async def text_content(self, selector):
        assert selector == 'body'
        if self._fail:
            raise RuntimeError('frame detached')
        return self._text


def _frame_widget(text, fail=False):
    return _Frame('https://' + CLOUDFLARE_WIDGET_HOST + '/cdn-cgi/challenge-platform/h/b/f',
                  text=text, fail=fail)


def _state(frames):
    """Один шаг `cloudflare_widget_state` на подставных фреймах."""
    page = _StatePage(frames)
    return asyncio.run(cloudflare_widget_state(page))


class _StatePage:
    def __init__(self, frames):
        self.frames = frames


class _EvalPage:
    """Подмена страницы для `evaluate`: запись аргументов, scripted результат."""

    def __init__(self, result=None):
        self.result = result
        self.script = ''
        self.arg = None
        self.mouse = _Mouse()

    async def evaluate(self, script, arg=None):
        self.script, self.arg = script, arg
        return self.result


class _Mouse:
    def __init__(self):
        self.clicks = []

    async def click(self, x, y):
        self.clicks.append((x, y))


class _NullPage:
    """Страница-пустышка: `cloudflare_token_read` подменён, страница не читается."""


class _NoSleep:
    """Замена `asyncio.sleep` модуля: опрос без реального времени, но по такту."""

    def __init__(self):
        self.calls = 0

    async def sleep(self, seconds):
        self.calls += 1


def _patch_polling(monkeypatch, reads):
    """Опросы токена по списку `reads` (после конца — пусто) без сна; возврат — счётчик."""
    state = {'i': 0}

    async def fake_read(page):
        token = reads[state['i']] if state['i'] < len(reads) else ''
        state['i'] += 1
        return token

    naps = _NoSleep()
    monkeypatch.setattr(cf, 'cloudflare_token_read', fake_read)
    monkeypatch.setattr(cf, 'asyncio', naps)
    return naps
