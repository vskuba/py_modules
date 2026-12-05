"""Тесты `compose_x`: сборка argv, подстановка учёток, шум и таймаут — офлайн, docker подменён.

Стратегия: `subprocess.run` — единственная дверь наружу, её подменяет monkeypatch.
Проверяется своя логика: порядок флагов и команды, `$ПЕРЕМЕННАЯ` из окружения,
голые флаги, фильтрация шума, ветки таймаута и «docker нет в PATH», код возврата.
"""
import json
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

import docker_.compose_x as cx

NOISE = '[Warning] Using a password on the command line interface can be insecure.'


def _fake_run(*, returncode=0, stdout='', stderr=''):
    """Подмена `subprocess.run`: помнит вызовы, отвечает заготовкой."""
    calls = []

    def fake(command, **kw):
        calls.append((command, kw))
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
    return fake, calls


# ————— сборка argv —————


def test_compose_x_flags_come_before_command(monkeypatch):
    """Флаги из `args` вставляются до команды контейнеру; строка cmd — один элемент."""
    monkeypatch.setenv('PERSONA_TEST_PWD_X', 's3cret')
    fake, calls = _fake_run()
    monkeypatch.setattr(cx.subprocess, 'run', fake)
    cx.compose_x('persona_mysql', 'mysql',
                 args={'-p': '$PERSONA_TEST_PWD_X', '--db': True, '-e': 'SELECT 1'})
    [argv, kw] = [calls[0][0], calls[0][1]]
    assert argv == ['docker', 'compose', 'exec', '-T', 'persona_mysql',
                    '-p', 's3cret', '--db', '-e', 'SELECT 1', 'mysql']
    assert kw['capture_output'] is True and kw['text'] is True


def test_compose_x_cmd_list_expands_in_order(monkeypatch):
    """Список cmd раскладывается по элементам и в своём порядке, без склейки."""
    fake, calls = _fake_run()
    monkeypatch.setattr(cx.subprocess, 'run', fake)
    cx.compose_x('svc', ['mysql', '-uroot', '--default-character-set=utf8mb4'])
    assert calls[0][0][-3:] == ['mysql', '-uroot', '--default-character-set=utf8mb4']


def test_compose_x_env_missing_becomes_empty(monkeypatch):
    """`$ИМЯ`, которого в окружении нет, — пустая строка, а не буквальный `$ИМЯ`."""
    monkeypatch.delenv('PERSONA_TEST_ABSENT_X', raising=False)
    fake, calls = _fake_run()
    monkeypatch.setattr(cx.subprocess, 'run', fake)
    cx.compose_x('svc', 'cmd', args={'-p': '$PERSONA_TEST_ABSENT_X'})
    assert calls[0][0][-3:] == ['-p', '', 'cmd']


def test_compose_x_plain_value_passes_untouched(monkeypatch):
    """Значение без `$` идёт как есть, даже если содержит `$` не на первом месте."""
    fake, calls = _fake_run()
    monkeypatch.setattr(cx.subprocess, 'run', fake)
    cx.compose_x('svc', 'cmd', args={'-e': "WHERE a='$b'"})
    assert calls[0][0][-2] == "WHERE a='$b'"


def test_compose_x_returncode_and_streams_pass_through(monkeypatch):
    """rc и оба потока — наружу как есть, шум из каждого вычищен."""
    fake, _ = _fake_run(returncode=7, stdout=f'{NOISE}\nrow\n', stderr='warn me\n')
    monkeypatch.setattr(cx.subprocess, 'run', fake)
    got = cx.compose_x('svc', 'cmd')
    assert got == {'code': 7, 'output': 'row', 'error': 'warn me'}


# ————— шум и его отключение —————


def test_quiet_drops_mark_lines_keeps_the_rest():
    """Шумовая подстрока где угодно в строке — строка выбрасывается, остальные целы."""
    assert cx._quiet(f'a\n{NOISE}\nb', ('[Warning]',)) == 'a\nb'
    assert cx._quiet('a\nb', ()) == 'a\nb'


def test_compose_x_quiet_off_keeps_everything(monkeypatch):
    """quiet=() — вывод отдаётся дословно, ни одной строки не потеряно."""
    fake, _ = _fake_run(stdout=f'{NOISE}\nvalue=1\n')
    monkeypatch.setattr(cx.subprocess, 'run', fake)
    got = cx.compose_x('svc', 'cmd', quiet=())
    assert got['output'] == f'{NOISE}\nvalue=1'


# ————— таймаут и отсутствие docker: ответ, а не авария —————


def test_compose_x_timeout_is_answer_not_exception(monkeypatch):
    """Сервис не ответил за потолок: code=-1 и слово про сервис в error, без исключения."""
    def boom(command, **kw):
        raise subprocess.TimeoutExpired(command, 5)
    monkeypatch.setattr(cx.subprocess, 'run', boom)
    got = cx.compose_x('persona_mysql', 'mysql', timeout=5.0)
    assert got['code'] == -1 and got['output'] == ''
    assert 'не ответил за 5 c' in got['error'] and 'persona_mysql' in got['error']


def test_compose_x_docker_missing_reports_path(monkeypatch):
    """Демона нет в PATH — тот же формат ответа, `-1` и внятное слово."""
    def boom(command, **kw):
        raise FileNotFoundError('docker')
    monkeypatch.setattr(cx.subprocess, 'run', boom)
    got = cx.compose_x('svc', 'cmd')
    assert got['code'] == -1 and 'docker не найден' in got['error']


# ————— CLI —————


def _cli(monkeypatch, capsys, argv, fake):
    """Прогон модуля как `__main__` (runpy), docker подменён глобально."""
    sys.modules.pop('docker_.compose_x', None)
    monkeypatch.setattr(subprocess, 'run', fake)
    monkeypatch.setattr(sys, 'argv', argv)
    with pytest.raises(SystemExit) as ex:
        runpy.run_module('docker_.compose_x', run_name='__main__')
    return ex.value.code, capsys.readouterr().out


def test_cli_flags_and_no_quiet_reach_argv(monkeypatch, capsys):
    """`--arg=флаг=значение` разбирается на флаг и значение; `--no-quiet` не глушит шум."""
    monkeypatch.setenv('PERSONA_TEST_PWD_X', 's3cret')
    fake, calls = _fake_run(stdout=f'{NOISE}\n{{"n": 1}}\n')
    code, out = _cli(monkeypatch, capsys,
                     ['compose_x', 'persona_mysql', '--arg=--db',
                      '--arg=-p=$PERSONA_TEST_PWD_X', 'mysql', '--no-quiet'], fake)
    assert code == 0
    assert calls[0][0] == ['docker', 'compose', 'exec', '-T', 'persona_mysql',
                           '--db', '-p', 's3cret', 'mysql']
    assert NOISE in out  # шум цел при --no-quiet
    assert json.loads(out)['code'] == 0


def test_cli_quiet_by_default_and_fail_exits_one(monkeypatch, capsys):
    """Без `--no-quiet` шум выбрит; ненулевой rc контейнера — код выхода 1."""
    fake, _ = _fake_run(returncode=5, stdout=f'{NOISE}\nvalue=1\n')
    code, out = _cli(monkeypatch, capsys,
                     ['compose_x', 'svc', 'mysql'], fake)
    assert code == 1
    assert json.loads(out)['output'] == 'value=1'
