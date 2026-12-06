"""Тесты `web_shot`: argv/headless-флаги, поиск браузера и врезка скриптов — офлайн.

Chrome не запускаем (`_render` подменён), сервер не поднимаем (`web_shot_serve`
подменён); проверяем решение об argv, разбор дампа variant-файла и кадр по PIL.
"""
import contextlib
import os
import pathlib
import subprocess

import pytest
from PIL import Image

import web_.web_shot as shot
from web_.web_shot import (WEB_SHOT_FLAGS, web_shot_argv, web_shot_browser,
                           web_shot_capture, _write_variant)


def _png(path, w=6, h=4):
    Image.new('RGB', (w, h), 'white').save(str(path))


# ————— argv headless-раннера —————

def test_argv_has_browser_first_and_head_flags(monkeypatch):
    """Бинарь первым, общие флаги на месте, окно — последней парой пикселей."""
    monkeypatch.setattr(shot.os, 'geteuid', lambda: 1000)
    args = web_shot_argv('/opt/chrome', (1080, 2400))
    assert args[0] == '/opt/chrome'
    assert all(f in args for f in WEB_SHOT_FLAGS)
    assert '--window-size=1080,2400' in args
    assert '--no-sandbox' not in args                 # не root — флаг снимал бы защиту зря


def test_argv_adds_size_only_given_and_root_flag(monkeypatch):
    """size=None — флаг окна не ставится; root (euid=0) обязан получить `--no-sandbox`."""
    monkeypatch.setattr(shot.os, 'geteuid', lambda: 1000)
    assert not any(a.startswith('--window-size') for a in web_shot_argv('/c', None))
    monkeypatch.setattr(shot.os, 'geteuid', lambda: 0)
    assert '--no-sandbox' in web_shot_argv('/c', None)


# ————— поиск браузера (PATH и playwright-кэш) —————

def test_browser_prefers_path(monkeypatch, tmp_path):
    """Бинарь в PATH важнее кэша: что система отдаёт по имени, то и берём."""
    monkeypatch.setattr(shot.shutil, 'which',
                        lambda name: '/usr/bin/google-chrome' if name == 'google-chrome' else None)
    assert web_shot_browser() == '/usr/bin/google-chrome'


def test_browser_from_playwright_cache_by_number(monkeypatch, tmp_path):
    """В кэше versions-каталоги: старшая версия по ЧИСЛУ, строковая сортировка тут врёт."""
    for version, bin_name in (('999', 'chrome'), ('1234', 'chrome')):
        bindir = tmp_path / f'chromium-{version}' / 'chrome-linux'
        bindir.mkdir(parents=True)
        binary = bindir / bin_name
        binary.write_bytes(b'#!/bin/sh\n')
        binary.chmod(0o755)
    monkeypatch.setattr(shot.shutil, 'which', lambda name: None)
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', str(tmp_path))
    assert web_shot_browser().endswith(os.path.join('chromium-1234', 'chrome-linux', 'chrome'))


def test_browser_absent_everywhere_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(shot.shutil, 'which', lambda name: None)
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', str(tmp_path))
    with pytest.raises(FileNotFoundError, match='не найден'):
        web_shot_browser()


# ————— врезка скриптов в копию страницы —————

def _variant(tmp_path, html, inject_js='', head_js=''):
    src, dst = tmp_path / 'p.html', tmp_path / 'p-var.html'
    src.write_text(html, encoding='utf-8')
    _write_variant(str(src), str(dst), inject_js, head_js)
    return dst.read_text(encoding='utf-8'), src.read_text(encoding='utf-8')


def test_inject_goes_before_the_last_body(tmp_path):
    """Скрипт состояния — перед ПОСЛЕДНИМ `</body>`: раньше вложенного srcdoc нечего врезать."""
    page, original = _variant(tmp_path, '<html><body>каркас</body><!--</body>--></body></html>',
                              inject_js='open()')
    assert page.index('<script>open()</script>') > page.rindex('каркас')
    assert page.count('</body>') == 3 and '<script>open()</script></body></html>' in page
    assert original == '<html><body>каркас</body><!--</body>--></body></html>'  # оригинал нетронут


def test_inject_without_body_appends_and_head_is_first(tmp_path):
    """Нет `</body>` — в конец файла; head_js — сразу после `<head>`, до скриптов страницы."""
    page, _ = _variant(tmp_path, '<html><p>фрагмент', inject_js='stop()')
    assert page == '<html><p>фрагмент<script>stop()</script>'

    page, _ = _variant(tmp_path, '<HTML><HEAD><script src=a.js></script><body></body></HTML>',
                       head_js='seed()')
    assert page.index('<script>seed()</script>') < page.index('src=a.js')

    page, _ = _variant(tmp_path, '<p>обрывок', head_js='seed()')
    assert page == '<script>seed()</script><p>обрывок'


def test_served_page_variant_keeps_assets(tmp_path, monkeypatch):
    """Вариант живёт в каталоге симлинков: ассеты рядом, оригинал не тронут, tmp убран."""
    base = tmp_path / 'public'
    (base / 'sub').mkdir(parents=True)
    (base / 'sub' / 'app.css').write_text('body{}', encoding='utf-8')
    (base / 'index.html').write_text('<html><body>ok</body></html>', encoding='utf-8')
    served = {}

    @contextlib.contextmanager
    def fake_serve(directory, port=0):
        served['dir'] = str(directory)
        yield 'http://127.0.0.1:1'
    monkeypatch.setattr(shot, 'web_shot_serve', fake_serve)

    with shot._served_page(str(base / 'index.html'), inject_js='go()') as url:
        assert url == 'http://127.0.0.1:1/index.html'
        variant_dir = pathlib.Path(served['dir'])
        assert 'go()' in (variant_dir / 'index.html').read_text(encoding='utf-8')
        assert os.path.realpath(variant_dir / 'sub') == os.path.realpath(base / 'sub')
    assert not variant_dir.exists()                   # временный каталог убран
    assert 'go()' not in (base / 'index.html').read_text(encoding='utf-8')


# ————— capture: отказы до всякого Chrome и кадр по факту файла —————

def test_capture_refuses_inject_with_url():
    """Инъекция с адресом — ValueError, а не тихий снимок «как есть»: грабли задокументированы."""
    with pytest.raises(ValueError, match='inject_js работает только'):
        web_shot_capture('https://site.test/', 'x.png', inject_js='open()', chrome='/c')


def test_capture_refuses_absent_local_file():
    with pytest.raises(FileNotFoundError, match='страница не найдена'):
        web_shot_capture('/no/such/page.html', 'x.png', chrome='/c')


def test_capture_reports_real_png_and_crop(tmp_path, monkeypatch):
    """Ширина/высота — из записанного PNG (Chrome мог дать +1 px), crop режет по-настоящему."""
    out = tmp_path / 'shot.png'
    _png(out, 6, 4)

    def fake_render(browser, url, out, size, budget):
        pass                                     # «рендер» уже положил файл
    monkeypatch.setattr(shot, '_render', fake_render)

    res = web_shot_capture('http://h/p.html', str(out), chrome='/c')
    assert res == {'file': str(out), 'url': 'http://h/p.html', 'width': 6, 'height': 4}

    web_shot_capture('http://h/p.html', str(out), chrome='/c', crop=(1, 1, 4, 3))
    with Image.open(str(out)) as img:
        assert img.size == (3, 2)


def test_render_errors_are_named(monkeypatch, tmp_path):
    """Таймаут, ненулевой код и пустой файл — три разных словами; хвост stderr в тексте."""
    monkeypatch.setattr(shot.os, 'geteuid', lambda: 1000)
    out = tmp_path / 's.png'

    def run_timeout(args, **kw):
        raise subprocess.TimeoutExpired(args, 1)
    monkeypatch.setattr(shot.subprocess, 'run', run_timeout)
    with pytest.raises(RuntimeError, match='не завершился'):
        shot._render('/c', 'http://h', str(out), None, 0)

    monkeypatch.setattr(shot.subprocess, 'run', lambda args, **kw:
                        subprocess.CompletedProcess(args, 1, stdout='', stderr='x' * 500 + 'OOM'))
    with pytest.raises(RuntimeError, match='кодом 1'):
        shot._render('/c', 'http://h', str(out), None, 0)

    monkeypatch.setattr(shot.subprocess, 'run', lambda args, **kw:
                        subprocess.CompletedProcess(args, 0, stdout='', stderr=''))
    with pytest.raises(FileNotFoundError, match='не записал'):
        shot._render('/c', 'http://h', str(out), None, 0)
