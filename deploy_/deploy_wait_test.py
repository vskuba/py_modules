"""Тесты `deploy_wait`: цикл ожидания, «доехал ли коммит», разбор ответов gh — офлайн.

`gh` и `ssh` не зовутся: оболочка `_shell` подставная, часы поддельные. Живьём
выполняются только пара безобидных shell-команд (`printf`, `exit`) — чтобы проверить,
что обёртка честно смотрит на код возврата, а не на сеть.
"""
import json
import types

import pytest

import deploy_.deploy_wait as wait_mod
from deploy_.deploy_wait import (deploy_wait_format, deploy_wait_landed,
                                 deploy_wait_run)


# ————— доехал ли коммит —————

def test_landed_full_commit_matches_probe_output(monkeypatch):
    """Проб печатает тот же полный коммит, что ждём, — `landed` истина, хвосты новостроек съедены."""
    monkeypatch.setattr(wait_mod, '_shell', lambda command, cwd=None: 'a1b2c3d4e5f6\n')
    got = deploy_wait_landed('a1b2c3d4e5f6', 'ssh host cat .commit')
    assert got == {'want': 'a1b2c3d4e5f6', 'got': 'a1b2c3d4e5f6', 'landed': True}


def test_landed_compares_seven_first_chars_either_side(monkeypatch):
    """С обеих сторон хватает семи знаков: короткий хеш против полного совпадает."""
    monkeypatch.setattr(wait_mod, '_shell', lambda command, cwd=None: 'a1b2c3d4e5f6')
    assert deploy_wait_landed('a1b2c3d', 'probe')['landed'] is True
    monkeypatch.setattr(wait_mod, '_shell', lambda command, cwd=None: 'a1b2c3d')
    assert deploy_wait_landed('a1b2c3d4e5f6', 'probe')['landed'] is True


def test_landed_old_commit_is_false_with_what_is_running(monkeypatch):
    """Прод крутит другой коммит: `landed` ложь, а `got` — что именно крутится."""
    monkeypatch.setattr(wait_mod, '_shell', lambda command, cwd=None: 'deadbeef12')
    got = deploy_wait_landed('a1b2c3d4', 'probe')
    assert got['landed'] is False and got['got'] == 'deadbeef12'


def test_landed_empty_probe_output_means_not_landed(monkeypatch):
    """Проб молчит (нет `.git`, нет файла метки) — это «не доехал», а не падение."""
    monkeypatch.setattr(wait_mod, '_shell', lambda command, cwd=None: '')
    got = deploy_wait_landed('a1b2c3d', 'cat missing')
    assert got['landed'] is False and got['got'] == ''


def test_landed_needs_commit_and_passes_probe_verbatim(monkeypatch):
    """Без коммита сравнивать не с чем — RuntimeError; проб уходит дословно, со своими кавычками."""
    with pytest.raises(RuntimeError):
        deploy_wait_landed('   ', 'probe')

    seen = []
    monkeypatch.setattr(wait_mod, '_shell',
                        lambda command, cwd=None: seen.append(command) or 'a1b2c3d')
    deploy_wait_landed(' a1b2c3d ', "ssh host 'git rev-parse HEAD'")   # пробелы want срезаются
    assert seen == ["ssh host 'git rev-parse HEAD'"]


# ————— цикл ожидания —————

def test_run_returns_completed_run_without_waiting(monkeypatch):
    """Прогон уже завершён — ответ сразу, спать нечего, «последний» не ищем."""
    monkeypatch.setattr(wait_mod, '_run_view',
                        lambda run_id, repo_dir: {'status': 'completed',
                                                  'conclusion': 'success', 'title': 'deploy'})
    monkeypatch.setattr(wait_mod, '_last_run', lambda *a: pytest.fail('искать нечего'))
    clock = _Clock()
    monkeypatch.setattr(wait_mod, 'time', _fake_time(clock))

    run = deploy_wait_run('42')
    assert run['id'] == '42' and run['conclusion'] == 'success'
    assert clock.slept == []


def test_run_polls_until_complete_and_counts_sleeps(monkeypatch):
    """Круг ожидания: два «ещё идёт» с паузами, потом завершение; `waited` — по часам."""
    views = iter(['in_progress', 'in_progress', 'completed'])
    monkeypatch.setattr(wait_mod, '_run_view',
                        lambda run_id, repo_dir: {'status': next(views),
                                                  'conclusion': None, 'title': ''})
    clock = _Clock(step=10)
    monkeypatch.setattr(wait_mod, 'time', _fake_time(clock))

    run = deploy_wait_run('7', every=20, limit=1800)
    assert run['status'] == 'completed' and run['waited'] == 30
    assert clock.slept == [20, 20]


def test_run_timeout_says_so_instead_of_hanging(monkeypatch):
    """Лимит исчерпан — исход «таймаут ожидания», а не вечное ожидание и не лишняя пауза."""
    monkeypatch.setattr(wait_mod, '_run_view',
                        lambda run_id, repo_dir: {'status': 'in_progress',
                                                  'conclusion': None, 'title': ''})
    clock = _Clock(step=10)
    monkeypatch.setattr(wait_mod, 'time', _fake_time(clock))

    run = deploy_wait_run('7', every=5, limit=0)
    assert run['conclusion'] == 'таймаут ожидания'
    assert clock.slept == []


def test_run_zero_every_sleeps_at_least_a_second(monkeypatch):
    """`every=0` не превращает ожидание в busy-loop: пауза округляется до секунды."""
    views = iter(['in_progress', 'completed'])
    monkeypatch.setattr(wait_mod, '_run_view',
                        lambda run_id, repo_dir: {'status': next(views),
                                                  'conclusion': None, 'title': ''})
    clock = _Clock(step=1)
    monkeypatch.setattr(wait_mod, 'time', _fake_time(clock))

    deploy_wait_run('7', every=0, limit=1800)
    assert clock.slept == [1]


def test_run_without_id_adopts_last_matching_run(monkeypatch):
    """Пустой `run_id` — берётся номер из «последнего подходящего», дальше ждём по нему."""
    monkeypatch.setattr(wait_mod, '_last_run', lambda repo_dir, workflow='': '77')
    monkeypatch.setattr(wait_mod, '_run_view',
                        lambda run_id, repo_dir: {'status': 'completed',
                                                  'conclusion': 'success', 'title': ''})
    monkeypatch.setattr(wait_mod, 'time', _fake_time(_Clock()))

    run = deploy_wait_run('', workflow='oracle')
    assert run['id'] == '77'


# ————— исход словами —————

def test_format_names_deploy_outcome(monkeypatch):
    """Каждый итог CI назван знакомым знаком, номер и ожидание — в строке."""
    ok = deploy_wait_format({'id': 5, 'conclusion': 'success', 'waited': 61, 'title': 't'})
    assert '#5' in ok and '✓ удалась' in ok and '61 с' in ok
    assert '✗ УПАЛА' in deploy_wait_format({'conclusion': 'failure'})
    assert '⊘ отменена' in deploy_wait_format({'conclusion': 'cancelled'})
    assert 'timed_out' in deploy_wait_format({'conclusion': 'timed_out'})   # неизвестный — как есть


def test_format_warns_when_old_code_still_running():
    """Зелёная выкладка, но прод на старом — обязана прозвучать вторая строка-предостережение."""
    text = deploy_wait_format({'id': 9, 'conclusion': 'success', 'waited': 0, 'title': ''},
                              {'landed': False, 'got': 'abc1234'})
    assert 'ЕЩЁ СТАРЫЙ (abc1234)' in text and 'Проверять поведение рано' in text
    assert 'тот самый коммит' not in text


def test_format_landed_true_and_empty_got():
    """Доехал — «тот самый коммит» без предупреждения; молчание пробa — «?», а не пусто."""
    assert 'тот самый коммит' in deploy_wait_format(
        {'conclusion': 'success'}, {'landed': True, 'got': 'a1b2c3d'})
    assert 'ЕЩЁ СТАРЫЙ (?)' in deploy_wait_format(
        {'conclusion': 'success'}, {'landed': False, 'got': ''})


def test_format_title_is_cut_to_48_chars():
    """Длинный заголовок режется до 48 знаков — строка отчёта не разъезжается."""
    text = deploy_wait_format({'conclusion': 'success', 'title': 'T' * 60})
    assert 'T' * 48 + '»' in text and 'T' * 49 not in text


# ————— разбор ответов gh —————

def test_last_run_prefers_row_matching_workflow(monkeypatch):
    """«Последний» — часто уведомление о статусе; фильтр по имени процесса берёт выкладку."""
    rows = [{'databaseId': 11, 'workflowName': 'On Deploy Status', 'name': 'ping'},
            {'databaseId': 12, 'workflowName': 'Deploy to Oracle Cloud', 'name': 'push'}]
    monkeypatch.setattr(wait_mod, '_shell',
                        lambda command, cwd=None: json.dumps(rows))
    from deploy_.deploy_wait import _last_run
    assert _last_run('.', workflow='oracle') == '12'
    assert _last_run('.') == '11'                       # без фильтра — самый свежий


def test_last_run_missing_or_junk_raises(monkeypatch):
    """Ни подходящего, ни JSON от gh — внятная ошибка, а не `KeyError` наружу."""
    monkeypatch.setattr(wait_mod, '_shell',
                        lambda command, cwd=None: json.dumps([{'databaseId': 1,
                                                               'workflowName': 'x', 'name': 'y'}]))
    from deploy_.deploy_wait import _last_run
    with pytest.raises(RuntimeError, match='прогон не найден'):
        _last_run('.', workflow='nope')

    monkeypatch.setattr(wait_mod, '_shell', lambda command, cwd=None: 'not json at all')
    with pytest.raises(RuntimeError, match='не JSON'):
        _last_run('.')


def test_run_view_maps_gh_fields(monkeypatch):
    """`gh run view` → `{status, conclusion, title}`; нечисловой id не уходит в команду."""
    monkeypatch.setattr(wait_mod, '_shell', lambda command, cwd=None:
                        json.dumps({'status': 'completed', 'conclusion': 'success',
                                    'displayTitle': 'deploy'}))
    from deploy_.deploy_wait import _run_view
    assert _run_view('42', '.') == {'status': 'completed', 'conclusion': 'success',
                                    'title': 'deploy'}
    with pytest.raises(ValueError):
        _run_view('rm -rf', '.')                        # id из ответа gh обязан быть числом


# ————— живая оболочка: только коды возврата, без сети —————

def test_shell_returns_stdout_even_when_exit_nonzero():
    """stdout есть — им и отвечаем, код возврата не перечит вывод."""
    from deploy_.deploy_wait import _shell
    assert _shell('printf abc') == 'abc'
    assert _shell('echo out; exit 5').strip() == 'out'


def test_shell_silent_failure_becomes_runtime_error():
    """Молчаливый провал (пустой stdout, ненулевой код) — RuntimeError со stderr внутри."""
    from deploy_.deploy_wait import _shell
    with pytest.raises(RuntimeError, match='boom'):
        _shell('echo boom >&2; exit 4')


# ————— подставные —————

class _Clock:
    """Поддельные часы: каждый вызов `monotonic` — на `step` вперёд; паузы записываются."""

    def __init__(self, step=1):
        self.now = 0.0
        self.step = step
        self.slept = []

    def monotonic(self):
        value = self.now
        self.now += self.step
        return value

    def sleep(self, seconds):
        self.slept.append(seconds)


def _fake_time(clock):
    """Модуль `time` на замену: только то, что зовёт `deploy_wait`."""
    return types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep)
