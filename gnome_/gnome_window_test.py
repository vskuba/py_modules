"""Тесты `gnome_window`: сборка команды gdbus, вердикт, парсинг списка окон и CLI — офлайн.

Живого GNOME здесь нет: подставлен `subprocess.run`, бинарь `gdbus` не запускается.
Проверяется то, что модуль решает сам, — аргументы команды (адрес, путь, интерфейс,
метод), чтение вердикта `(true,)` и JSON-строк с двойным экранированием, мягкая
деградация, когда gdbus отсутствует или висит, и коды выхода CLI.
"""
import json
import runpy
import subprocess
import sys

import pytest

import gnome_.gnome_window as gw


# ————— сборка команды —————

def test_activate_passes_full_address_and_both_arguments(monkeypatch):
    """`Activate` — адрес, путь, интерфейс и оба аргумента как есть; пустой класс тоже передаётся."""
    fake = _fake_run('(false,)')
    monkeypatch.setattr(subprocess, 'run', fake)

    assert gw.gnome_window_activate('Term', 'gnome-terminal') is False

    [(argv, capture_output, text, timeout)] = fake.calls
    assert argv == ['gdbus', 'call', '--session', '--dest', gw.GNOME_WINDOW_DEST,
                    '--object-path', gw.GNOME_WINDOW_PATH, '--method',
                    gw.GNOME_WINDOW_IFACE + '.Activate', 'Term', 'gnome-terminal']
    assert capture_output and text and timeout == 5


def test_activate_passes_empty_wmclass_when_class_omitted(monkeypatch):
    """Класс не назван — на шину уходит пустая строка, а не недостающий аргумент: иначе не сойдётся сигнатура."""
    fake = _fake_run('(true,)')
    monkeypatch.setattr(subprocess, 'run', fake)

    assert gw.gnome_window_activate('Term') is True

    [(argv, *_)] = fake.calls
    assert argv[-2:] == ['Term', '']


def test_list_calls_method_without_arguments(monkeypatch):
    """`List` зовётся по полному имени интерфейса и без своих аргументов после метода."""
    fake = _fake_run(_gdbus_json([]))
    monkeypatch.setattr(subprocess, 'run', fake)

    assert gw.gnome_window_list() == []

    [(argv, *_)] = fake.calls
    assert argv == ['gdbus', 'call', '--session', '--dest', gw.GNOME_WINDOW_DEST,
                    '--object-path', gw.GNOME_WINDOW_PATH, '--method',
                    gw.GNOME_WINDOW_IFACE + '.List']


# ————— вердикт activate —————

@pytest.mark.parametrize('canned, expected', [
    ('(true,)', True),
    ('(true,)\n', True),       # gdbus печатает ответ с переводом строки
    ('(false,)', False),
    ('', False),               # нет расширения — пустой ответ
    ('(true)', False),         # не обещанный формат вердикта
    ('()', False),
])
def test_activate_reads_gdbus_verdict(monkeypatch, canned, expected):
    """Поднят — только ровно `(true,)`; всё прочее, включая мусор и пустоту, — False."""
    monkeypatch.setattr(subprocess, 'run', _fake_run(canned))
    assert gw.gnome_window_activate('anything') is expected


# ————— gdbus не ответил —————

def test_missing_gdbus_binary_degrades_quietly(monkeypatch):
    """Нет бинаря `gdbus` в PATH (OSError) — без исключения: False и пустой список."""
    def fail(*args, **kwargs):
        raise OSError(2, 'No such file or directory')

    monkeypatch.setattr(subprocess, 'run', fail)
    assert gw.gnome_window_activate('Term') is False
    assert gw.gnome_window_list() == []


def test_gdbus_timeout_degrades_quietly(monkeypatch):
    """Пятисекундная защита от зависания шины: TimeoutExpired — снова просто пустой ответ."""
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 5)

    monkeypatch.setattr(subprocess, 'run', fail)
    assert gw.gnome_window_activate('Term') is False
    assert gw.gnome_window_list() == []


# ————— парсинг списка окон —————

def test_list_parses_window_rows(monkeypatch):
    """Ответ `List` — JSON-строка: строки становятся списком dict, порядок сохранён."""
    windows = [{'title': 'Terminal', 'wmclass': 'gnome-terminal'},
               {'title': 'Firefox', 'wmclass': 'firefox'}]
    monkeypatch.setattr(subprocess, 'run', _fake_run(_gdbus_json(windows)))
    assert gw.gnome_window_list() == windows


def test_list_keeps_non_ascii_titles(monkeypatch):
    """gdbus печатает не-ASCII сырым UTF-8: обход unicode_escape→latin-1 обязан вернуть заголовок как был."""
    windows = [{'title': 'Café — Münster ☃', 'wmclass': 'firefox'}]
    monkeypatch.setattr(subprocess, 'run', _fake_run(_gdbus_json(windows)))
    assert gw.gnome_window_list() == windows


def test_list_unescapes_quotes_and_backslashes(monkeypatch):
    """Экранирование двуслойное (gdbus-строка поверх JSON): слэши и кавычки в заголовке не должны искажаться."""
    title = "C:\\dev\\src it's \"ok\""
    monkeypatch.setattr(subprocess, 'run', _fake_run(_gdbus_json([{'title': title, 'wmclass': 'x'}])))
    assert gw.gnome_window_list() == [{'title': title, 'wmclass': 'x'}]


@pytest.mark.parametrize('canned', [
    '',                                # нет расширения
    'Error: GDBus.Error: no such interface',
    "([('Firefox', 'firefox')],)",      # не строка, а кортеж пар — не обещанный формат
    "('',)",                            # пустая строка вместо JSON
])
def test_list_empty_on_unexpected_answer(monkeypatch, canned):
    """Всё, что не начинается на JSON-строку в кавычках, — пустой список, без исключения."""
    monkeypatch.setattr(subprocess, 'run', _fake_run(canned))
    assert gw.gnome_window_list() == []


def test_list_empty_on_broken_json(monkeypatch):
    """Формально строка, но внутри битый JSON — пусто, а не трейсбек."""
    monkeypatch.setattr(subprocess, 'run', _fake_run("('[{\"title\": broken',)"))
    assert gw.gnome_window_list() == []


# ————— CLI —————

def test_cli_without_arguments_prints_manual_and_exits_2(monkeypatch, capsys):
    """Без аргументов CLI печатает докстринг-мануал и выходит с кодом 2."""
    monkeypatch.setattr(sys, 'argv', ['gnome_window'])
    with pytest.raises(SystemExit) as raised:
        _run_cli()
    assert raised.value.code == 2
    assert 'gnome_.gnome_window activate' in capsys.readouterr().out


def test_cli_list_prints_aligned_columns(monkeypatch, capsys):
    """`list` печатает класс колонкой фиксированной ширины, затем заголовок."""
    monkeypatch.setattr(subprocess, 'run',
                        _fake_run(_gdbus_json([{'title': 'Firefox', 'wmclass': 'firefox'}])))
    monkeypatch.setattr(sys, 'argv', ['gnome_window', 'list'])
    _run_cli()
    assert 'firefox'.ljust(28) + ' Firefox' in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize('canned, code', [('(true,)', 0), ('(false,)', 1)])
def test_cli_activate_exits_by_verdict(monkeypatch, canned, code):
    """`activate`: окно поднято — код 0, не нашлось — код 1."""
    monkeypatch.setattr(subprocess, 'run', _fake_run(canned))
    monkeypatch.setattr(sys, 'argv', ['gnome_window', 'activate', 'Term', 'gnome-terminal'])
    with pytest.raises(SystemExit) as raised:
        _run_cli()
    assert raised.value.code == code


# ————— подставные —————


def _run_cli():
    """Прогнать модуль как `__main__` свежей копией: временно снять кэш-запись из sys.modules."""
    saved = sys.modules.pop('gnome_.gnome_window', None)
    try:
        return runpy.run_module('gnome_.gnome_window', run_name='__main__', alter_sys=True)
    finally:
        sys.modules.pop('gnome_.gnome_window', None)
        if saved is not None:
            sys.modules['gnome_.gnome_window'] = saved


def _fake_run(canned=''):
    """Подмена `subprocess.run`: пишет вызовы в `calls` и отдаёт `canned` как stdout."""
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs.get('capture_output'), kwargs.get('text'), kwargs.get('timeout')))
        return subprocess.CompletedProcess(args, 0, stdout=canned, stderr='')

    run.calls = calls
    return run


def _gdbus_json(value) -> str:
    """Как `gdbus call` печатает строку из метода `(s)`: JSON в кавычках, `\\` и `'` экранированы, перевод в конце."""
    body = json.dumps(value, ensure_ascii=False)
    body = body.replace('\\', '\\\\').replace("'", "\\'")
    return f"('{body}',)\n"
