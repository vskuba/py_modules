"""Тесты `web_probe`: обёртка зонда, выемка JSON из дампа и сборка команды — офлайн.

Chrome не зовём: `_dump_dom` и `_served_page` подменены, проверяется разбор
дампа (сущности Chrome!), отказ совать зонд в чужой адрес и argv запуска.
"""
import contextlib
import subprocess

import pytest

import web_.web_probe as probe_mod
from web_.web_probe import WEB_PROBE_NODE, _probe_script, web_probe, web_probe_rects


def _page(monkeypatch, dom):
    """Страница-подделка: дампа DOM нет — возвращаем заготовленный текст, argv не трогаем."""
    seen = {}

    @contextlib.contextmanager
    def served(src, probe_js, seed_js=''):
        seen['probe_js'] = probe_js
        seen['seed_js'] = seed_js
        yield 'http://127.0.0.1:9/page.html'
    monkeypatch.setattr(probe_mod, '_served_page', served)
    monkeypatch.setattr(probe_mod, '_dump_dom',
                        lambda browser, url, size, budget: dom)
    return seen


# ————— обёртка зонда —————

def test_probe_script_wraps_await_and_catch():
    """Тело зонда живёт в async-IIFE: `await` внутри, ошибка — в `__probe_error__`."""
    js = _probe_script('return await page();')
    assert 'async function' in js and 'await' in js and '__probe_error__' in js
    assert 'return await page();' in js and WEB_PROBE_NODE in js


def test_url_source_refused_before_anything():
    """Адрес в сети — ValueError со словами про подмену, а не «страница не дописала зонд»."""
    with pytest.raises(ValueError, match='не подменить'):
        web_probe('https://site.test/', 'return 1;', chrome='/opt/chrome')


# ————— выемка значения из дампа —————

def test_payload_unescapes_before_json(monkeypatch):
    """Chrome экранирует дампом кавычки: без `html.unescape` `json.loads` бы упал."""
    _page(monkeypatch, '<html><pre id="__probe__">{&quot;cards&quot;: 3}</pre></html>')
    assert web_probe('page.html', 'return 1;', chrome='/opt/chrome') == {'cards': 3}


def test_probe_error_payload_becomes_runtime_error(monkeypatch):
    """Упавший внутри страницы зонд приезжает RuntimeError с текстом самой ошибки."""
    _page(monkeypatch, f'<pre id="{WEB_PROBE_NODE}">'
          f'{{&quot;__probe_error__&quot;: &quot;boom: x is undefined&quot;}}</pre>')
    with pytest.raises(RuntimeError, match='зонд упал.*x is undefined'):
        web_probe('page.html', 'return boom;', chrome='/opt/chrome')


def test_missing_probe_node_names_the_real_fault(monkeypatch):
    """Нет узла — страница не дошла до конца `<body>`: это RuntimeError, а не KeyError."""
    _page(monkeypatch, '<html><body><p>страница умерла рано</p></body></html>')
    with pytest.raises(RuntimeError, match='не дописала зонд'):
        web_probe('page.html', 'return 1;', chrome='/opt/chrome')


def test_seed_and_probe_travel_apart(monkeypatch):
    """Посев едет отдельным доводом (после `<head>`), зонд — в конец; не смешиваются."""
    seen = _page(monkeypatch, '<pre id="__probe__">null</pre>')
    web_probe('page.html', 'return 2;', seed_js='localStorage.k=1', chrome='/c')
    assert 'localStorage.k=1' in seen['seed_js']
    assert 'return 2;' in seen['probe_js'] and 'localStorage' not in seen['probe_js']


def test_rects_build_selector_survey_js(monkeypatch):
    """`web_probe_rects` — тот же зонд: селекторы в JSON-массив, ответ — как пришёл."""
    seen = {}

    def fake_probe(src, probe_js, **kw):
        seen['js'] = probe_js
        return {'#hero': {'x': 0.0, 'y': 88.5}}
    monkeypatch.setattr(probe_mod, 'web_probe', fake_probe)

    out = web_probe_rects('page.html', ['#hero', '.btn'], budget=999)
    assert out == {'#hero': {'x': 0.0, 'y': 88.5}}
    assert '["#hero", ".btn"]' in seen['js'] and 'getBoundingClientRect' in seen['js']
    assert 'null' in seen['js']                        # ненайденный — null, не падение


# ————— запуск Chrome (argv и коды возврата) —————

def test_dump_dom_argv(monkeypatch):
    """Команда: флаги `web_shot`, бюджет виртуального времени, `--dump-dom`, адрес последним."""
    seen = {}

    def fake_run(args, **kw):
        seen['args'] = args
        seen['encoding'] = kw.get('encoding')
        return subprocess.CompletedProcess(args, 0, stdout='<html></html>', stderr='')
    monkeypatch.setattr(probe_mod.subprocess, 'run', fake_run)

    assert probe_mod._dump_dom('/opt/chrome', 'http://h/p', (800, 600), 2000) == '<html></html>'
    assert seen['args'][0] == '/opt/chrome' and seen['args'][-1] == 'http://h/p'
    assert '--dump-dom' in seen['args'] and '--virtual-time-budget=2000' in seen['args']
    assert '--window-size=800,600' in seen['args']
    assert seen['encoding'] == 'utf-8'                 # значения зонда не зависят от локали


def test_dump_dom_failures_are_named(monkeypatch):
    """Не нуля — код и хвост stderr; завис — таймаут словами. Пустого ответа не бывает."""
    monkeypatch.setattr(probe_mod.subprocess, 'run',
                        lambda args, **kw: subprocess.CompletedProcess(
                            args, 3, stdout='', stderr='oops ' * 400))
    with pytest.raises(RuntimeError, match='кодом 3'):
        probe_mod._dump_dom('/c', 'http://h', (1, 1), 0)

    def hang(args, **kw):
        raise subprocess.TimeoutExpired(args, 90)
    monkeypatch.setattr(probe_mod.subprocess, 'run', hang)
    with pytest.raises(RuntimeError, match='не завершился'):
        probe_mod._dump_dom('/c', 'http://h', (1, 1), 0)
