"""Тесты сессии X11: разбор DISPLAY, сыск Xauthority, снаряжение env и argv — офлайн.

Сокет, файлы, окружение и домашний каталог подставные: ни одного настоящего TCP-коннекта
и похода в реальный `~/.cache`. Проверяется арифметика портов, порядок обхода кандидатов,
решение «X-сервера нет», права временного профиля и сборка argv — а не то, что моки
вызваны.
"""
import os
import runpy
import socket
import sys
import types

import pytest

import x11_.x11_ as x11
from x11_.x11_ import (X11_XAUTH_CANDIDATES, x11_display_env, x11_display_find,
                       x11_display_is_open, x11_display_num, x11_firefox_binary_find,
                       x11_fingerprint_eval, x11_launch_args, x11_xauthority_find)


# ————— разбор DISPLAY —————


def test_x11_display_num_plain_and_hosted_forms():
    """':1' → 1, 'host:1' → 1, 'unix:0' → 0: номер берётся из хвоста после последнего «:»."""
    assert x11_display_num(':1') == (1, None)
    assert x11_display_num('host:1') == (1, None)
    assert x11_display_num('unix:0') == (0, None)
    assert x11_display_num('lighthouse:12') == (12, None)


def test_x11_display_num_screen_after_slash_dropped():
    """Хвост после косой — не номер: ':12/1' остаётся экраном 12."""
    assert x11_display_num(':12/1') == (12, None)


@pytest.mark.parametrize('raw', ['', None, 'abc', ':x', ':'])
def test_x11_display_num_without_number_is_error(raw):
    """Без номера экрана — внятный отказ, а не 0: иначе коннект пойдёт на :6000 всегда."""
    num, err = x11_display_num(raw)
    assert num is None and 'DISPLAY' in err and ':N' in err


@pytest.mark.xfail(strict=True,
                   reason='BUG: DISPLAY с экраном через точку (":0.0") не разбирается: живая '
                          'сессия считается отсутствующей, x11_display_find молча переходит '
                          'к обходным :1/:0')
def test_x11_display_num_accepts_screen_after_dot():
    """X11-синтаксис допускает `hostname:display.screen`; ':0.0' — это экран 0."""
    assert x11_display_num(':0.0') == (0, None)


# ————— открыт ли X-сервер —————


def test_x11_display_is_open_connects_to_6000_plus_number(tmp_path, monkeypatch):
    """':2' → коннект на 127.0.0.1:6002; сокет закрыт, таймаут задан — висячего коннекта нет."""
    log, socks = _sockets(monkeypatch, open_ports=(6002,))
    assert x11_display_is_open('host:2') == (True, None)
    assert log == [('127.0.0.1', 6002)]
    assert len(socks) == 1 and socks[0].closed and socks[0].timeout == 1.0


def test_x11_display_is_open_refused_is_false_not_error(monkeypatch):
    """ECONNREFUSED — «слушателя нет» (False), а не ошибка: по этому решению выбирают headless."""
    _sockets(monkeypatch, open_ports=())
    assert x11_display_is_open(':1') == (False, None)


def test_x11_display_is_open_socket_error_names_port(monkeypatch):
    """OSError при коннекте назван вместе с портом — по тексту видно, куда не достали."""
    _sockets(monkeypatch, raise_oserror=True)
    result, err = x11_display_is_open(':1')
    assert result is None and '6001' in err


def test_x11_display_is_open_bad_display_propagates_reason(monkeypatch):
    """DISPLAY без номера — отказ разбора, сокет не открывается вовсе."""
    log, _ = _sockets(monkeypatch, open_ports=(6001,))
    result, err = x11_display_is_open('bogus')
    assert result is None and ':N' in err
    assert log == []


# ————— сыск DISPLAY —————


def test_x11_display_find_keeps_env_value_when_listening(monkeypatch):
    """DISPLAY из env и на нём слушатель — брать его, обходы не трогать."""
    log, _ = _sockets(monkeypatch, open_ports=(6004,))
    assert x11_display_find({'DISPLAY': ':4'}) == (':4', None)
    assert log == [('127.0.0.1', 6004)]


def test_x11_display_find_trims_spaces_of_env_value(monkeypatch):
    """Пробелы по краям DISPLAY — мусор окружения, а не часть имени."""
    _sockets(monkeypatch, open_ports=(6004,))
    assert x11_display_find({'DISPLAY': ' :4 '}) == (':4', None)


def test_x11_display_find_falls_back_to_gdm_one(monkeypatch):
    """DISPLAY пуст — gdm-сессия сидит на :1, её и назвать."""
    log, _ = _sockets(monkeypatch, open_ports=(6001,))
    assert x11_display_find({'DISPLAY': ''}) == (':1', None)
    assert log == [('127.0.0.1', 6001)]


def test_x11_display_find_walks_fallbacks_in_order(monkeypatch):
    """На :1 слушателя нет — обход идёт дальше до :0, порядок кандидатов важен."""
    log, _ = _sockets(monkeypatch, open_ports=(6000,))
    assert x11_display_find({}) == (':0', None)
    assert log == [('127.0.0.1', 6001), ('127.0.0.1', 6000)]


def test_x11_display_find_ignores_dead_env_display(monkeypatch):
    """DISPLAY указан, но сервера на нём нет — брать живой обходной, а не мёртвый из env."""
    _sockets(monkeypatch, open_ports=(6001,))
    assert x11_display_find({'DISPLAY': ':7'}) == (':1', None)


def test_x11_display_find_without_listener_says_work_headless(monkeypatch):
    """Ни env, ни обходы — отказ с обоими номерами и прямым советом идти в headless."""
    _sockets(monkeypatch, open_ports=())
    display, err = x11_display_find({})
    assert display is None
    assert ':1' in err and ':0' in err and 'headless' in err


def test_x11_display_find_default_env_is_process_environment(monkeypatch):
    """Без аргумента env берётся os.environ, а не пустой мап."""
    _sockets(monkeypatch, open_ports=(6004,))
    _fs(monkeypatch, environ={'DISPLAY': ':4'})
    assert x11_display_find() == (':4', None)


# ————— сыск Xauthority —————


def test_x11_xauthority_env_value_wins(monkeypatch):
    """Xauthority из env и файл есть — брать его, кандидатов не трогать."""
    _fs(monkeypatch, files={'/run/user/1000/custom/Xauth'},
        environ={'XAUTHORITY': '/run/user/1000/custom/Xauth'})
    assert x11_xauthority_find(':1') == ('/run/user/1000/custom/Xauth', None)


def test_x11_xauthority_stale_env_value_falls_to_candidates(monkeypatch):
    """Xauthority демона указывает в несуществующий файл — идти к кандидатам по uid."""
    _fs(monkeypatch, files={'/run/user/1000/gdm/Xauthority'},
        environ={'XAUTHORITY': '/run/user/9999/gdm/Xauthority'})
    assert x11_xauthority_find()[0] == '/run/user/1000/gdm/Xauthority'


def test_x11_xauthority_lightdm_candidate_used(monkeypatch):
    """lightdm-система: файл лежит у своего пути — он и называется."""
    _fs(monkeypatch, files={'/run/lightdm/Xauthority'})
    assert x11_xauthority_find()[0] == '/run/lightdm/Xauthority'


def test_x11_xauthority_missing_lists_tried_paths(monkeypatch):
    """Ничего не сыскано — в отказе перечислены все перепробованные пути с подставленным uid."""
    _fs(monkeypatch, files=set(), environ={'USER': 'alice'})
    path, err = x11_xauthority_find()
    assert path is None
    assert 'Xauthority' in err
    for cand in X11_XAUTH_CANDIDATES:
        assert cand.format(uid=1000, user='alice') in err


@pytest.mark.xfail(strict=True,
                   reason='BUG: кандидат /home/{uid}/.Xauthority подставляется числовым uid — '
                          'получается /home/1000/.Xauthority вместо /home/alice/.Xauthority, '
                          'и домашний Xauthority не сыскать никогда')
def test_x11_xauthority_home_candidate_uses_user_name(monkeypatch):
    """Домашний Xauthority лежит в /home/<имя пользователя>, а не в /home/<uid>."""
    _fs(monkeypatch, files={'/home/alice/.Xauthority'}, environ={'USER': 'alice'}, getuid=1000)
    assert x11_xauthority_find() == ('/home/alice/.Xauthority', None)


# ————— снаряжение env headed-запуска —————


def test_x11_display_env_fills_display_xauth_and_profile(tmp_path, monkeypatch):
    """Готовый env: DISPLAY+XAUTHORITY+MOZ_HEADLESS в мапе, профиль назван, чужие переменны целы."""
    _sockets(monkeypatch, open_ports=(6001,))
    _fs(monkeypatch, files={'/run/user/1000/gdm/Xauthority'})
    profile = tmp_path / 'prof'
    res, err = x11_display_env(profile_dir=str(profile), env={'PATH': '/bin'})
    assert err is None
    assert res['display'] == ':1' and res['xauthority'] == '/run/user/1000/gdm/Xauthority'
    assert res['profile_dir'] == str(profile)
    assert res['env']['DISPLAY'] == ':1'
    assert res['env']['XAUTHORITY'] == '/run/user/1000/gdm/Xauthority'
    assert res['env']['MOZ_HEADLESS'] == '0' and res['env']['DISPLAY_DIR'] == str(profile)
    assert res['env']['PATH'] == '/bin'


def test_x11_display_env_creates_tmp_profile_private(tmp_path, monkeypatch):
    """Профиля нет — он создаётся под tmp_profile_root и доступен только владельцу (0700)."""
    _sockets(monkeypatch, open_ports=(6001,))
    _fs(monkeypatch, files={'/run/user/1000/gdm/Xauthority'})
    res, err = x11_display_env(tmp_profile_root=str(tmp_path / 'root'))
    assert err is None
    profile = tmp_path / 'root' / 'firefox'
    assert res['profile_dir'] == str(profile) and profile.is_dir()
    assert profile.stat().st_mode & 0o777 == 0o700


def test_x11_display_env_existing_profile_left_alone(tmp_path, monkeypatch):
    """Профиль уже есть — его не пересоздавать и не трогать права живого профиля."""
    _sockets(monkeypatch, open_ports=(6001,))
    _fs(monkeypatch, files={'/run/user/1000/gdm/Xauthority'})
    profile = tmp_path / 'live'
    profile.mkdir()
    profile.chmod(0o755)
    res, err = x11_display_env(profile_dir=str(profile))
    assert err is None and profile.stat().st_mode & 0o777 == 0o755


def test_x11_display_env_refuses_without_x_server(tmp_path, monkeypatch):
    """DISPLAY назван, слушателя нет — запуск не снаряжается, причина названа."""
    _sockets(monkeypatch, open_ports=())
    res, err = x11_display_env(display=':3', profile_dir=str(tmp_path))
    assert res is None and ':3' in err and 'X-сервера' in err


def test_x11_display_env_refuses_without_xauthority(tmp_path, monkeypatch):
    """X-сервер есть, Xauthority не сыскан — отказа достаточно, браузер пустил бы Access denied."""
    _sockets(monkeypatch, open_ports=(6001,))
    _fs(monkeypatch, files=set())
    res, err = x11_display_env(profile_dir=str(tmp_path))
    assert res is None and 'Xauthority' in err


def test_x11_display_env_names_profile_failure(tmp_path, monkeypatch):
    """Временный профиль не собрался — путь и причина в отказе, а не голое исключение."""
    _sockets(monkeypatch, open_ports=(6001,))
    _fs(monkeypatch, files={'/run/user/1000/gdm/Xauthority'})
    blocker = tmp_path / 'file'
    blocker.write_text('')
    res, err = x11_display_env(tmp_profile_root=str(blocker))
    assert res is None and 'профиль' in err and str(blocker) in err


# ————— бинарь Firefox и argv запуска —————


def test_x11_firefox_binary_found_in_nested_dir(tmp_path, monkeypatch):
    """Обход ms-playwright находит бинарь в глубине (`collect-*/firefox/firefox`)."""
    leaf = tmp_path / 'firefox-107' / 'firefox'
    leaf.mkdir(parents=True)
    binary = leaf / 'firefox'
    binary.write_text('#!/bin/sh\n')
    binary.chmod(0o755)
    _fs(monkeypatch, environ={})
    assert x11_firefox_binary_find(root=str(tmp_path)) == (str(binary), None)


def test_x11_firefox_binary_needs_exec_bit(tmp_path, monkeypatch):
    """Файл `firefox` без бита исполнения — не бинарь: запуск Popen упал бы позже, молча."""
    dead = tmp_path / 'firefox'
    dead.write_text('')
    dead.chmod(0o644)
    _fs(monkeypatch, environ={})
    path, err = x11_firefox_binary_find(root=str(tmp_path))
    assert path is None and 'Firefox' in err


def test_x11_firefox_binary_env_root_used(tmp_path, monkeypatch):
    """PLAYWRIGHT_BROWSERS_PATH без явного root — тот же поиск по нему."""
    binary = tmp_path / 'firefox'
    binary.write_text('#!/bin/sh\n')
    binary.chmod(0o755)
    _fs(monkeypatch, environ={'PLAYWRIGHT_BROWSERS_PATH': str(tmp_path)})
    assert x11_firefox_binary_find() == (str(binary), None)


def test_x11_firefox_binary_missing_lists_roots(tmp_path, monkeypatch):
    """Ничего не сыскано — в отказе названы корни поиска, включая домашний кэш."""
    home_cache = tmp_path / 'empty-cache'
    _fs(monkeypatch, environ={}, expanduser=lambda p: str(home_cache))
    path, err = x11_firefox_binary_find(root=str(tmp_path))
    assert path is None and str(tmp_path) in err and str(home_cache) in err


def test_x11_launch_args_shape_with_extra_tail(tmp_path, monkeypatch):
    """argv headed-Firefox: бинарь, `-no-remote -profile DIR`, `-display`, хвост, about:blank."""
    _sockets(monkeypatch, open_ports=())
    argv, err = x11_launch_args(str(tmp_path / 'prof'), env={'DISPLAY': ':4'},
                                firefox_binary='/opt/firefox/firefox', extra_args=('-foreground',))
    assert err is None
    assert argv == ['/opt/firefox/firefox', '-no-remote', '-profile', str(tmp_path / 'prof'),
                    '-display', ':4', '-foreground', 'about:blank']


def test_x11_launch_args_finds_display_when_env_silent(tmp_path, monkeypatch):
    """DISPLAY не передан — argv берёт его из сыска, а не запускает Firefox без дисплея."""
    _sockets(monkeypatch, open_ports=(6001,))
    argv, err = x11_launch_args(str(tmp_path / 'prof'), env={},
                                firefox_binary='/opt/firefox/firefox')
    assert err is None and argv[argv.index('-display') + 1] == ':1'


def test_x11_launch_args_without_binary_fails_before_sockets(tmp_path, monkeypatch):
    """Без бинаря argv не собирается вовсе — и сокеты не трогать (порядок проверок важен)."""
    log, _ = _sockets(monkeypatch, open_ports=(6001,))
    _fs(monkeypatch, environ={}, expanduser=lambda p: str(tmp_path / 'none'))
    argv, err = x11_launch_args(str(tmp_path / 'prof'), env={})
    assert argv is None and 'Firefox' in err
    assert log == []


# ————— JS-зонд отпечатка —————


def test_x11_fingerprint_eval_reads_all_three_signals():
    """Зонд — самовызывающееся выражение с webdriver, chrome и plugins: по нему видна подмена."""
    js = x11_fingerprint_eval()
    assert js.startswith('(() =>') and js.rstrip().endswith('}))()')
    for signal in ('navigator.webdriver', 'window.chrome', 'navigator.plugins.length'):
        assert signal in js


# ————— CLI —————


def test_x11_cli_probe_prints_search_result(monkeypatch, capsys):
    """`probe` при мёртвых сокетах печатает и сыск DISPLAY, и отказ Xauthority — без tracebacks."""
    _patch_real_io(monkeypatch, open_ports=())
    monkeypatch.setattr(sys, 'argv', ['x11_.x11_', 'probe'])
    monkeypatch.delitem(sys.modules, 'x11_.x11_', raising=False)
    with pytest.raises(SystemExit) as got:      # хук `__main__` всегда выходит явно
        runpy.run_module('x11_.x11_', run_name='__main__')
    assert got.value.code == 0
    out = capsys.readouterr().out
    assert 'сессии X11 нет' in out and 'Xauthority' in out


def test_x11_cli_env_without_session_exits_with_reason(monkeypatch, capsys):
    """`env` без X-сессии — код 1 и внятная причина в stderr, а не печать пустого DISPLAY=."""
    _patch_real_io(monkeypatch, open_ports=())
    monkeypatch.setattr(sys, 'argv', ['x11_.x11_', 'env'])
    monkeypatch.delitem(sys.modules, 'x11_.x11_', raising=False)
    with pytest.raises(SystemExit) as got:
        runpy.run_module('x11_.x11_', run_name='__main__')
    assert got.value.code == 1
    assert 'DISPLAY пуст' in capsys.readouterr().err


# ————— подставные —————


X11_TEST_NO_HOME_CACHE = '/nonexistent/ms-playwright-home-cache'  # живой домашний кэш не трогать


class _Delegate:
    """Обёртка поверх модуля: переопределены лишь названные атрибуты, прочее — как в оригинале."""

    def __init__(self, real, **overrides):
        self.__dict__['_real'] = real
        self.__dict__['_over'] = overrides

    def __getattr__(self, name):
        over = self.__dict__['_over']
        if name in over:
            return over[name]
        return getattr(self.__dict__['_real'], name)


def _fs(monkeypatch, files=None, environ=None, getuid=1000, expanduser=None):
    """Файлы и окружение модуля — подставные: `files` — какие пути считаются существующими.

    Домашний кэш Playwright (`~/.cache/ms-playwright`) всегда указывает в несуществующий
    путь: живой кэш пользователя в тестах не обходится.
    """
    existing = set(files or ())
    path = _Delegate(os.path, isfile=lambda p: str(p) in existing,
                     expanduser=expanduser or (lambda p: X11_TEST_NO_HOME_CACHE))
    env = {} if environ is None else dict(environ)
    monkeypatch.setattr(x11, 'os',
                        _Delegate(x11.os, path=path, environ=env, getuid=lambda: getuid))


def _sockets(monkeypatch, open_ports=(), raise_oserror=False):
    """socket в модуле — подставной: открыты лишь порты из `open_ports`. Отдаёт (адреса, сокеты)."""
    log, socks = [], []

    class _Sock:
        def __init__(self):
            self.closed = False
            self.timeout = None

        def settimeout(self, seconds):
            self.timeout = seconds

        def connect_ex(self, addr):
            log.append(addr)
            if raise_oserror:
                raise OSError(101, 'Network is unreachable')
            return 0 if addr[1] in open_ports else 111

        def close(self):
            self.closed = True

    monkeypatch.setattr(x11, 'socket', types.SimpleNamespace(
        socket=lambda *args: socks.append(_Sock()) or socks[-1],
        AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM))
    return log, socks


def _patch_real_io(monkeypatch, open_ports=()):
    """То же, но на настоящих модулях — для запуска модуля через runpy (`__main__`)."""
    log = []

    class _Sock:
        def settimeout(self, seconds):
            pass

        def connect_ex(self, addr):
            log.append(addr)
            return 0 if addr[1] in open_ports else 111

        def close(self):
            pass

    monkeypatch.setattr(socket, 'socket', lambda *args: _Sock())
    monkeypatch.setattr(os.path, 'isfile', lambda p: False)
    monkeypatch.delenv('DISPLAY', raising=False)
    monkeypatch.delenv('XAUTHORITY', raising=False)
    return log
