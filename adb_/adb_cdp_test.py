"""Тесты WebView-оболочки приложения: транспорт, выбор цели, ожидания, навигация,
геометрия и файлы кадров — офлайн.

Живое здесь — разбор ответов `Runtime.evaluate`, правила навигации по итоговому
адресу, двойное сериализование localStorage, перевод CSS-пикселей в экранные и
именование файлов. HTTP и внешние команды — подменные; время — подменные часы.
"""
import base64
import contextlib
import io
import json
import re
import time
from types import SimpleNamespace

import pytest
from PIL import Image

import adb_.adb_cdp as cdp
from adb_.adb_cdp import (_eval_value, _pick_target, _shot_path, _storage_js, _cli_out)


# ————— подставные —————

def _sock(url='ws://fake'):
    """Сокет-подстава: помнит отправленные кадры и завершение."""
    s = SimpleNamespace(url=url, sent=[], closed=False, settimeout=lambda sec=None: None)
    s.close = lambda: setattr(s, 'closed', True)
    return s


def _clock(monkeypatch, now=None):
    """Часы: sleep двигает monotonic — ожидания проходят без реальных секунд."""
    now = now if now is not None else [0.0]
    monkeypatch.setattr(time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(time, 'sleep', lambda s: now.__setitem__(0, now[0] + s))
    return now


def _patch_answers(monkeypatch, replies):
    """Ответы транспорта по методу: одно значение или очередь (последнее повторяется)."""
    calls = []
    monkeypatch.setattr(cdp, '_cdp_call', lambda s, i, m, p, t: (
        calls.append((m, i, p)),
        (v := replies.get(m, {})),
        (v := v.pop(0) if isinstance(v, list) and v[1:] else (v[0] if isinstance(v, list) else v)),
        (v if not isinstance(v, BaseException) else (_ for _ in ()).throw(v)))[-1])
    return calls


def _pages(*urls):
    return [{'title': '', 'url': u, 'ws': f'ws://target/{i}'} for i, u in enumerate(urls)]


def _patch_transport(monkeypatch):
    """Сокет-подстава + список целей: лишний HTTP не нужен."""
    sock = _sock()
    monkeypatch.setattr(cdp, 'adb_ws_open', lambda url, timeout=5.0: sock)
    monkeypatch.setattr(cdp, 'adb_cdp_pages', lambda port=9222: _pages('https://localhost/menu.html'))
    return sock


# ————— один вызов через транспорт —————

def test_call_skips_events_and_maps_errors(monkeypatch):
    """События по дороге пропускаются; error-кадр и таймаут приёма становятся именованными ошибками."""
    got = ['{"method": "Page.loadEventFired", "params": {}}', '{"id": 7, "result": {"ok": 1}}']
    sock = _sock()
    monkeypatch.setattr(cdp, 'adb_ws_send', lambda s, payload: s.sent.append(json.loads(payload)))
    monkeypatch.setattr(cdp, 'adb_ws_recv', lambda s: got.pop(0))
    assert cdp._cdp_call(sock, 7, 'Page.enable', {'a': 1}, 5) == {'ok': 1}
    assert sock.sent == [{'id': 7, 'method': 'Page.enable', 'params': {'a': 1}}]

    monkeypatch.setattr(cdp, 'adb_ws_recv',
                        lambda s: '{"id": 1, "error": {"code": -32000, "message": "Not found"}}')
    with pytest.raises(RuntimeError, match='Runtime.evaluate: Not found'):
        cdp._cdp_call(_sock(), 1, 'Runtime.evaluate', {}, 5)

    monkeypatch.setattr(cdp, 'adb_ws_recv',
                        lambda s: (_ for _ in ()).throw(TimeoutError('timed out')))
    with pytest.raises(TimeoutError, match='Page.navigate: DevTools не ответил за 3 c'):
        cdp._cdp_call(_sock(), 2, 'Page.navigate', {}, 3)


# ————— eval: значение, исключения, выбор цели —————

def test_eval_returns_value_and_ends_the_socket(monkeypatch):
    """Значение доходит, сокет завершается; исключение скрипта — RuntimeError; адрес цели задаётся подстрокой."""
    sock = _patch_transport(monkeypatch)
    calls = []
    monkeypatch.setattr(cdp, '_cdp_call', lambda s, i, m, p, t: (
        calls.append((m, p)), {'result': {'value': {'a': 1}}})[1])
    assert cdp.adb_cdp_eval('document.title') == {'a': 1}
    assert calls[0][0] == 'Runtime.evaluate'
    assert calls[0][1]['returnByValue'] and calls[0][1]['awaitPromise']
    assert sock.closed, 'сокет завершается даже при успехе'

    sock2 = _patch_transport(monkeypatch)
    monkeypatch.setattr(cdp, '_cdp_call', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('нет')))
    with pytest.raises(RuntimeError):
        cdp.adb_cdp_eval('1')
    assert sock2.closed

    with pytest.raises(RuntimeError, match='TypeError: nope'):
        _eval_value({'exceptionDetails': {'exception': {'description': 'TypeError: nope'}}})
    assert _eval_value({'result': {'value': 42}}) == 42
    assert _eval_value({}) is None

    monkeypatch.setattr(cdp, 'adb_cdp_pages', lambda port=9222: _pages(
        'https://localhost/evod_pdf.html', 'https://localhost/reserve.html'))
    opened = []
    monkeypatch.setattr(cdp, 'adb_ws_open', lambda url, timeout=5.0: opened.append(url) or _sock(url))
    monkeypatch.setattr(cdp, '_cdp_call', lambda *a, **k: {'result': {'value': 'ok'}})
    assert cdp.adb_cdp_eval('1', url_part='reserve') == 'ok'
    assert opened == ['ws://target/1']


# ————— список целей и HTTP вокруг него —————

def test_targets_are_filtered_and_picked_unambiguously(monkeypatch):
    """Список целей фильтруется по типу; цель — только однозначное вхождение с ws; HTTP-ответ разбирается, отказ объясняет forward."""
    seen = []
    real_http = cdp._http_json   # пригодится, когда проверяем уже его тело
    monkeypatch.setattr(cdp, '_http_json', lambda port, path: (
        seen.append(path),
        [{'type': 'page', 'title': 'Резерв', 'url': 'https://localhost/reserve.html',
          'webSocketDebuggerUrl': 'ws://x/1'},
         {'type': 'other', 'url': 'ws://service'}])[-1])
    assert cdp.adb_cdp_pages() == [{'title': 'Резерв', 'url': 'https://localhost/reserve.html',
                                    'ws': 'ws://x/1'}]
    assert seen == ['/json']

    pages = [{'url': 'https://localhost/reserve.html', 'ws': 'ws://1'},
             {'url': 'https://localhost/reserve_pdf.html', 'ws': 'ws://2'},
             {'url': 'https://localhost/menu.html', 'ws': ''}]
    assert _pick_target(pages, 'reserve_pdf')['ws'] == 'ws://2'
    with pytest.raises(RuntimeError, match='неоднозначно'):
        _pick_target(pages, 'reserve')
    with pytest.raises(RuntimeError, match=r'reserve\.html'):   # доступные перечислены
        _pick_target(pages, 'absent')
    with pytest.raises(RuntimeError):   # цель без ws быть не может
        _pick_target(pages, 'menu')

    monkeypatch.setattr(cdp, 'adb_cdp_pages', lambda port=9222: [{'url': 'u', 'ws': ''}])
    with pytest.raises(RuntimeError, match='мертво'):
        cdp._socket_target(9222)

    monkeypatch.setattr(cdp, '_http_json', real_http)   # дальше честный разбор тела и отказа
    monkeypatch.setattr(cdp.urllib.request, 'urlopen',
                        lambda request, timeout=None: contextlib.closing(
                            io.BytesIO(b'[{"type": "page"}]')))
    assert cdp._http_json(9222, '/json') == [{'type': 'page'}]

    monkeypatch.setattr(cdp.urllib.request, 'urlopen',
                        lambda request, timeout=None: (_ for _ in ()).throw(
                            OSError(111, 'Connection refused')))
    with pytest.raises(RuntimeError, match='9222 не отвечает'):
        cdp._http_json(9222, '/json')


# ————— forward и жизненный цикл приложения —————

def test_forward_and_restart_run_app_lifecycle(monkeypatch):
    """pidof → forward → список целей; мёртвое приложение названо, молчание объяснено флагом; restart не бесконечен."""
    seen = []
    monkeypatch.setattr(cdp, 'adb_run', lambda *a, **k: (
        seen.append(a), '31337 31338\n' if 'pidof' in a else '')[1])
    monkeypatch.setattr(cdp, 'adb_cdp_pages', lambda port=9222: [])
    got = cdp.adb_cdp_connect('com.x.app')
    assert got['pid'] == 31337
    assert ('forward', 'tcp:9222', 'localabstract:webview_devtools_remote_31337') in seen

    monkeypatch.setattr(cdp, 'adb_run', lambda *a, **k: '\n')
    with pytest.raises(RuntimeError, match='не запущено'):
        cdp.adb_cdp_connect('com.x.app')

    monkeypatch.setattr(cdp, 'adb_run', lambda *a, **k: '111\n')
    monkeypatch.setattr(cdp, 'adb_cdp_pages', lambda port=9222: (_ for _ in ()).throw(
        RuntimeError('DevTools на порту 9222 не отвечает: refused')))
    with pytest.raises(RuntimeError, match='debuggable.*refused'):
        cdp.adb_cdp_connect('com.x.app')

    order = []
    monkeypatch.setattr(cdp, 'adb_app_stop', lambda p, **k: order.append('stop'))
    monkeypatch.setattr(cdp, 'adb_app_start', lambda p, **k: order.append('start'))
    monkeypatch.setattr(cdp, 'adb_app_wait', lambda p, **k: order.append('wait'))
    tries = []
    monkeypatch.setattr(cdp, 'adb_cdp_connect', lambda package, **k: (
        tries.append(1), {'pid': 7, 'port': 9222, 'pages': []} if len(tries) >= 3
        else (_ for _ in ()).throw(RuntimeError('не отвечает')))[1])
    _clock(monkeypatch)
    assert cdp.adb_cdp_restart('com.x')['pid'] == 7
    assert order == ['stop', 'start', 'wait'] and len(tries) == 3

    monkeypatch.setattr(cdp, 'adb_cdp_connect',
                        lambda package, **k: (_ for _ in ()).throw(RuntimeError('мёртв')))
    _clock(monkeypatch)
    with pytest.raises(RuntimeError, match='не отозвался за 3 с'):
        cdp.adb_cdp_restart('com.x', timeout=3)


# ————— storage: двойное сериализование —————

def test_storage_js_double_encodes_and_seeds_back(monkeypatch):
    """Значения сериализуются дважды, подозрительные строки отбиты до первого запроса; reload идёт после снимка значений."""
    js = _storage_js({'diaData': {'name': 'СКУБА'}})
    key, value = re.findall(r'localStorage\.setItem\(("(?:[^"\\]|\\.)*"), '
                            r'"((?:[^"\\]|\\.)*)"\)', js)[0]
    assert json.loads(key) == 'diaData'
    assert json.loads(json.loads('"' + value + '"')) == {'name': 'СКУБА'}

    touched = []
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda *a, **k: touched.append(a))
    for bad in ('{"a": 1}', ' [1, 2]'):
        with pytest.raises(ValueError, match='похожа на готовый JSON'):
            cdp.adb_cdp_storage({'key': bad})
    assert touched == []

    store = {}
    # подстава хранит ровно те строки, что передал setItem — двойного декодирования нет
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda expr, **k: (
        [store.__setitem__(json.loads(k1), json.loads('"' + v1 + '"'))
         for k1, v1 in re.findall(r'localStorage\.setItem\(("(?:[^"\\]|\\.)*"), '
                                  r'"((?:[^"\\]|\\.)*)"\)', expr)],
        json.dumps({k2: store.get(k2) for k2 in json.loads(
            expr[expr.index('([') + 1:expr.index('.map')])})
        if expr.startswith('JSON.stringify(Object.fromEntries(') else None)[-1])
    got = cdp.adb_cdp_storage({'diaData': {'name': 'СКУБА'}, 'flag': True})
    assert got['seeded'] == ['diaData', 'flag']
    assert got['values'] == {'diaData': '{"name": "СКУБА"}', 'flag': 'true'}
    assert json.loads(store['diaData']) == {'name': 'СКУБА'}

    exprs = []
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda expr, **k: (
        exprs.append(expr), expr.startswith('JSON') and '{}' or None)[-1])
    now = _clock(monkeypatch)
    got = cdp.adb_cdp_storage({'k': 1}, reload=True)
    assert exprs[-1] == 'location.reload()' and now[0] > 0
    assert got['seeded'] == ['k']


# ————— waitfor —————

def test_waitfor_returns_first_truthy_and_rides_out_blip(monkeypatch):
    """Первое истинное значение возвращено; мигнувшая цель пережидается, а не провал."""
    values = ['', '', 'ok']
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda expr, **k: values.pop(0))
    _clock(monkeypatch)
    assert cdp.adb_cdp_waitfor('window.ready') == 'ok'

    outcomes = [RuntimeError('цель не найдена'), 5]
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda expr, **k: (
        outcomes.pop(0) if not isinstance(outcomes[0], BaseException)
        else (_ for _ in ()).throw(outcomes.pop(0))))
    _clock(monkeypatch)
    assert cdp.adb_cdp_waitfor('x', timeout=5) == 5


def test_waitfor_timeout_names_last_state(monkeypatch):
    """По таймауту цитируется последнее значение; диагноз eval сохраняется."""
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda expr, **k: '')
    _clock(monkeypatch)
    with pytest.raises(TimeoutError, match="последнее значение ''"):
        cdp.adb_cdp_waitfor('window.ready', timeout=1)

    monkeypatch.setattr(cdp, 'adb_cdp_eval',
                        lambda expr, **k: (_ for _ in ()).throw(RuntimeError('нет цели')))
    _clock(monkeypatch)
    with pytest.raises(TimeoutError, match='ошибка eval'):
        cdp.adb_cdp_waitfor('x', timeout=1)


# ————— navigate: игла по итоговому адресу —————

def test_navigate_waits_for_final_url(monkeypatch):
    """Навигация ждёт итоговый адрес; игла сверяется уже после редиректа."""
    _clock(monkeypatch)
    sock = _patch_transport(monkeypatch)
    calls = _patch_answers(monkeypatch, {'Runtime.evaluate': [
        {'result': {'value': 'https://localhost/loading.html'}},
        {'result': {'value': 'https://localhost/menu.html'}}]})
    url = 'https://localhost/menu.html'
    assert cdp.adb_cdp_navigate(url) == url
    assert [c[0] for c in calls][:2] == ['Page.enable', 'Page.navigate']
    assert calls[1][2] == {'url': url}
    assert sock.closed

    _clock(monkeypatch)
    _patch_transport(monkeypatch)
    _patch_answers(monkeypatch, {'Runtime.evaluate':
                                 [{'result': {'value': 'https://localhost/menu.html'}},
                                  {'result': {'value': 'https://localhost/reserve.html'}}]})
    assert cdp.adb_cdp_navigate('https://localhost/auth.html', url_part='reserve') == \
        'https://localhost/reserve.html'


def test_navigate_short_circuits_timeout_and_condition(monkeypatch):
    """Тот же адрес — успех сразу; таймаут рассказывает про редиректы; условие ждёт на прибытии."""
    _clock(monkeypatch)
    _patch_transport(monkeypatch)
    _patch_answers(monkeypatch, {'Runtime.evaluate':
                                 {'result': {'value': 'https://localhost/menu.html'}}})
    assert cdp.adb_cdp_navigate('https://localhost/menu.html',
                                url_part='несовпадущая-игла') == 'https://localhost/menu.html'

    _clock(monkeypatch)
    _patch_transport(monkeypatch)
    _patch_answers(monkeypatch, {'Runtime.evaluate':
                                 {'result': {'value': 'https://localhost/login.html'}}})
    with pytest.raises(TimeoutError, match='reserve'):
        cdp.adb_cdp_navigate('https://localhost/reserve.html', timeout=1)

    _clock(monkeypatch)
    _patch_transport(monkeypatch)
    _patch_answers(monkeypatch, {'Runtime.evaluate':
                                 {'result': {'value': 'https://localhost/menu.html'}}})
    seen = []
    monkeypatch.setattr(cdp, 'adb_cdp_waitfor',
                        lambda expr, **k: seen.append((expr, k.get('url_part'))))
    cdp.adb_cdp_navigate('https://localhost/menu.html', waitfor='window.ready')
    assert seen == [('window.ready', 'https://localhost/menu.html')]


# ————— геометрия —————

def test_geometry_from_window_dump(monkeypatch):
    """Высота статус-бара из дампа окон; начало WebView — по самому большому его окну."""
    monkeypatch.setattr(cdp, 'adb_run', lambda *a, **k:
                        '    mAttrs={(0,0)(fillx91) gr=TOP ds=NONE appop=NONE ty=STATUS_BAR '
                        'fmt=IMMERSIVE_STICKY}')
    assert cdp._status_bar_height('') == 91
    monkeypatch.setattr(cdp, 'adb_run', lambda *a, **k: '')
    assert cdp._status_bar_height('') == 0

    monkeypatch.setattr(cdp, 'adb_ui_nodes', lambda **k: [
        {'class': 'android.webkit.WebView', 'bounds': (0, 100, 540, 700)},
        {'class': 'android.webkit.WebView', 'bounds': (0, 90, 1080, 2310)},
        {'class': 'android.widget.FrameLayout', 'bounds': (0, 0, 1080, 2400)},
    ])
    assert cdp._webview_origin('') == (0, 90)

    monkeypatch.setattr(cdp, 'adb_ui_nodes',
                        lambda **k: [{'class': 'android.widget.Button', 'bounds': (0, 0, 1, 1)}])
    with pytest.raises(RuntimeError, match='WebView'):
        cdp._webview_origin('')


def test_viewport_and_tap_map_css_to_screen(monkeypatch):
    """Вьюпорт складывает css и экран; событие уходит по CSS-координатам, ответ — экранные пиксели."""
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda js, **k: {'dpr': 3, 'w': 360, 'h': 780})
    monkeypatch.setattr(cdp, 'adb_screen_size', lambda serial='': (1080, 2400))
    monkeypatch.setattr(cdp, '_webview_origin', lambda serial: (0, 90))
    assert cdp.adb_cdp_viewport() == {'dpr': 3.0, 'css_w': 360.0, 'css_h': 780.0,
                                      'screen_w': 1080, 'screen_h': 2400, 'x0': 0, 'y0': 90}

    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda js, **k: None)
    with pytest.raises(RuntimeError, match='геометрию'):
        cdp.adb_cdp_viewport()

    seen = []
    monkeypatch.setattr(cdp, 'adb_cdp_eval',
                        lambda js, **k: {'x': 100.0, 'y': 20.0, 'w': 50.0, 'h': 10.0})
    monkeypatch.setattr(cdp, 'adb_cdp_viewport', lambda **k: {'x0': 0, 'y0': 66, 'dpr': 3.0})
    monkeypatch.setattr(cdp, '_cdp_touch', lambda port, url_part, x, y: seen.append((x, y)))
    assert cdp.adb_cdp_tap('#go') == (300, 126)
    assert seen == [(100.0, 20.0)]

    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda js, **k: None)
    with pytest.raises(RuntimeError, match='не найден'):
        cdp.adb_cdp_tap('#ghost')

    monkeypatch.setattr(cdp, 'adb_cdp_eval',
                        lambda js, **k: {'x': 0.0, 'y': 0.0, 'w': 0.0, 'h': 0.0})
    with pytest.raises(RuntimeError, match='невидим'):
        cdp.adb_cdp_tap('#hidden')


def test_element_rect_maps_items_to_screen_pixels(monkeypatch):
    """dpr=0 считается единицей; экранное смещение — по статус-бару."""
    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda js, **k: {
        'count': 1, 'dpr': 2,
        'items': [{'tag': 'div', 'cls': 'cover', 'text': 'x',
                   'css': {'x': 10.0, 'y': 20.0, 'w': 30.0, 'h': 40.0}}]})
    monkeypatch.setattr(cdp, '_status_bar_height', lambda serial: 66)
    got = cdp.adb_cdp_element_rect('.cover')
    assert got['items'][0]['screen'] == {'x': 20, 'y': 106, 'w': 60, 'h': 80}
    assert got['selector'] == '.cover' and got['origin'] == {'x': 0, 'y': 66}

    monkeypatch.setattr(cdp, 'adb_cdp_eval', lambda js, **k: {
        'count': 1, 'dpr': 0,
        'items': [{'tag': 'i', 'cls': '', 'text': '',
                   'css': {'x': 10.0, 'y': 20.5, 'w': 30.0, 'h': 40.0}}]})
    monkeypatch.setattr(cdp, '_status_bar_height', lambda serial: 0)
    assert cdp.adb_cdp_element_rect('i')['items'][0]['screen'] == {'x': 10, 'y': 20, 'w': 30, 'h': 40}


# ————— снимок элемента и пачка кадров —————

def test_element_shot_writes_clip_and_names_it(tmp_path, monkeypatch):
    """Клип по css-размерам, файл именован по селектору, прямоугольник взят из IHDR кадра."""
    buf = io.BytesIO()
    Image.new('RGB', (37, 23), 0).save(buf, format='PNG')
    b64, png = base64.b64encode(buf.getvalue()).decode(), buf.getvalue()
    monkeypatch.setattr(cdp, 'adb_cdp_element_rect', lambda selector, **k: {
        'count': 1, 'dpr': 3,
        'items': [{'css': {'x': 8.5, 'y': 12.0, 'w': 12.3, 'h': 7.6},
                   'screen': {'x': 26, 'y': 102, 'w': 37, 'h': 23}}]})
    sock = _sock()
    monkeypatch.setattr(cdp, 'adb_ws_open', lambda url, timeout=5.0: sock)
    monkeypatch.setattr(cdp, 'adb_cdp_pages', lambda port=9222: _pages('https://localhost/menu.html'))
    calls = _patch_answers(monkeypatch, {'Page.captureScreenshot': {'data': b64}})
    out = tmp_path / 'shots'
    got = cdp.adb_cdp_element_shot('.card-cover', str(out) + '/')
    assert (out / 'card-cover.png').read_bytes() == png
    assert got['rect'] == {'x': 26, 'y': 102, 'w': 37, 'h': 23}, \
        'прямоугольник описывает записанный кадр (IHDR), а не теорию css×dpr'
    assert calls[0][2]['clip'] == {'x': 8.5, 'y': 12.0, 'width': 12.3, 'height': 7.6, 'scale': 1.0}
    assert sock.closed

    monkeypatch.setattr(cdp, 'adb_cdp_element_rect', lambda selector, **k: {
        'count': 1, 'dpr': 3,
        'items': [{'css': {'x': 0, 'y': 0, 'w': 1, 'h': 1},
                   'screen': {'x': 0, 'y': 0, 'w': 3, 'h': 3}}]})
    monkeypatch.setattr(cdp, 'adb_ws_open', lambda url, timeout=5.0: _sock())
    _patch_answers(monkeypatch, {'Page.captureScreenshot': {'data': ''}})
    with pytest.raises(RuntimeError, match='пустой кадр'):
        cdp.adb_cdp_element_shot('.x', str(tmp_path / 'a.png'))

    monkeypatch.setattr(cdp, 'adb_cdp_element_rect',
                        lambda selector, **k: {'count': 0, 'dpr': 1, 'items': []})
    with pytest.raises(RuntimeError, match='не нашёл ничего'):
        cdp.adb_cdp_element_shot('.ghost', str(tmp_path / 'a.png'))


def test_capture_all_survives_one_bad_url(tmp_path, monkeypatch):
    """Одна битая ссылка не роняет пачку; обращение к приложению однократное."""
    calls = []
    monkeypatch.setattr(cdp, 'adb_cdp_connect', lambda *a, **k: calls.append('connect') or {'pages': []})
    monkeypatch.setattr(cdp, 'adb_cdp_navigate', lambda url, **k: (
        calls.append(url), None if 'bad' not in url
        else (_ for _ in ()).throw(TimeoutError('навигация: href не сменился')))[1])
    monkeypatch.setattr(cdp, '_screencap_png_raw', lambda serial: b'\x89PNG-raw')
    _clock(monkeypatch)
    out = tmp_path / 'shots'
    rows = cdp.adb_cdp_capture_all('com.x', ['https://localhost/menu.html',
                                             'https://localhost/bad.html'], str(out))
    assert (out / 'menu.png').read_bytes() == b'\x89PNG-raw'
    assert rows[0]['file'].endswith('menu.png') and 'error' not in rows[0]
    assert rows[1]['error'].startswith('навигация')
    assert calls.count('connect') == 1


def test_shot_path_names_file_and_output_form(tmp_path):
    """Имя файла по пути ссылки, коллизии нумеруются; выдача CLI — в формате JSON."""
    got = _shot_path(tmp_path, 'https://localhost/menu.html')
    assert got == tmp_path / 'menu.png'
    got.touch()
    assert _shot_path(tmp_path, 'https://localhost/menu.html') == tmp_path / 'menu-1.png'
    assert _shot_path(tmp_path, 'https://localhost/a b.html') == tmp_path / 'a-b.png'
    assert _shot_path(tmp_path, 'https://localhost/') == tmp_path / 'page.png'

    assert _cli_out(True, as_json=True) == 'true'
    assert _cli_out(None, as_json=True) == 'null'
    assert _cli_out('привет', as_json=True) == '"привет"'
    assert _cli_out(True, as_json=False) == 'True'
