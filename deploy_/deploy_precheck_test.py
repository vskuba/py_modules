"""Тесты `deploy_precheck`: отбор уезжающего, разбор dict-реестров, отчёт — офлайн.

Живой `git` прогоняется только на временном репозитории в `tmp_path` (без сети и
прода); проверки чужих модулей подставлены. Разбор реестров и слов из диффа — на
настоящих текстах, не на моках.
"""
import subprocess
import sys
import types
from pathlib import Path

import deploy_.deploy_precheck as pc
from deploy_.deploy_precheck import (DEPLOY_PRECHECK_LOOK, DEPLOY_PRECHECK_STOP,
                                     deploy_precheck, deploy_precheck_format,
                                     deploy_precheck_stopped, main)



# ————— строгость и счёт —————

def test_stopped_counts_only_stop_findings():
    """Держат выкладку только записи `стоп`; «взгляд» и сообщения о проверке — мимо счёта."""
    assert deploy_precheck_stopped([
        {'check': 'js', 'level': DEPLOY_PRECHECK_STOP},
        {'check': 'dead', 'level': DEPLOY_PRECHECK_LOOK},
        {'check': 'migrations', 'level': ''},          # сообщение «каталога нет»
    ]) == 1
    assert deploy_precheck_stopped([]) == 0


# ————— отчёт словами —————

def test_format_empty_means_checks_passed():
    """Ни находок, ни сообщений — отчёт обязан быть, а не пустой вывод."""
    assert deploy_precheck_format([]) == 'Проверки перед выкладкой прошли.'


def test_format_notes_are_printed_as_notes_of_the_check():
    """Сообщение о самой проверке (`level` пуст) — одна строка `имя: текст`, без галочек."""
    out = deploy_precheck_format([{'check': 'migrations', 'level': '', 'where': '',
                                   'what': 'migrations/ нет — пропущено'}])
    assert '  migrations: migrations/ нет — пропущено' in out
    assert 'Выкладку держит' not in out and 'Держащих находок нет' in out


def test_format_groups_follow_the_declared_order():
    """Секции идут по `DEPLOY_PRECHECK_ORDER`, а не по порядку находок: отчёт стабилен."""
    found = [{'check': 'keys', 'level': DEPLOY_PRECHECK_LOOK, 'where': 'c.py:1',
              'what': 'ключи b исчезли'},
             {'check': 'js', 'level': DEPLOY_PRECHECK_STOP, 'where': 'a.js:2',
              'what': 'не разбирается'}]
    out = deploy_precheck_format(found)
    assert out.index('js —') < out.index('keys —')          # js раньше keys по договору
    assert '✗ js' in out and 'стоп 1' in out
    assert '✗ Выкладку держит: стоп-находок 1' in out


def test_format_caps_findings_and_reports_the_rest():
    """Больше `show` находок не вылезает — остаток назван числом, первая объясняет остальные."""
    found = [{'check': 'dead', 'level': DEPLOY_PRECHECK_LOOK, 'where': f'{i}.py',
              'what': 'мёртв'} for i in range(3)]
    out = deploy_precheck_format(found, show=2)
    assert out.count('мёртв') == 2 and '… и ещё 1' in out


def test_format_look_only_findings_do_not_hold_deploy():
    """Только `взгляд` — точка, а не крест: догадки выкладку не держат (иначе их отключат)."""
    out = deploy_precheck_format([{'check': 'collate', 'level': DEPLOY_PRECHECK_LOOK,
                                   'where': '1.sql:2', 'what': ' USING utf8mb4 — ...'}])
    assert '· collate' in out and '· Держащих находок нет: стоп-находок 0' in out


# ————— отбор уезжающего —————

def test_going_distinguishes_whole_project_from_empty_changes(tmp_path):
    """`None` — весь проект, `[]` — не уезжает ничего; свести их — сломать `--whole`."""
    base = tmp_path.resolve()
    assert pc._going(base, base / 'a.py', None) is True
    assert pc._going(base, base / 'a.py', []) is False
    assert pc._going(base, base / 'a.py', ['a.py']) is True
    assert pc._going(base, base / 'b.py', ['a.py']) is False


def test_short_reports_paths_from_project_root(tmp_path):
    """В отчёте пути от корня; чужой путь остаётся как есть, а не трескается."""
    base = tmp_path.resolve()
    assert pc._short(base, base / 'src' / 'x.py') == 'src/x.py'
    assert pc._short(base, Path('/elsewhere/z.py')) == '/elsewhere/z.py'


def test_changed_lists_only_tracked_code_changes(tmp_path):
    """Уезжает изменённый код: `.txt` и неотслеживаемый файл — мимо, изменённый `.py` — в списке."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init', '-q')
    (repo / 'a.py').write_text('x = 1\n', encoding='utf-8')
    (repo / 'b.txt').write_text('note\n', encoding='utf-8')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-qm', 'init')
    (repo / 'a.py').write_text('x = 2\n', encoding='utf-8')
    (repo / 'b.txt').write_text('note2\n', encoding='utf-8')
    (repo / 'new.py').write_text('y = 1\n', encoding='utf-8')       # untracked — не уезжает

    assert pc._changed(repo) == ['a.py']


def test_dropped_words_exclude_moved_and_added(tmp_path, monkeypatch):
    """Слова убранных строк минус слова добавленных: перенос строки не считается прощанием."""
    diff = '\n'.join(['--- a/f.py', '+++ b/f.py', '@@',
                      '-legacy_call(x)', '-moved_line = 1', '+moved_line = 1'])
    monkeypatch.setattr(pc, 'subprocess', types.SimpleNamespace(
        run=lambda args, **kw: types.SimpleNamespace(stdout=diff, stderr='', returncode=0)))

    assert pc._dropped(Path('.')) == {'legacy_call', 'x'}


# ————— разбор dict-реестров —————

def test_dicts_collects_module_level_string_keys():
    """Реестр верхнего уровня — имя, строка и его константные строковые ключи."""
    got = pc._dicts('SETTINGS = {\n "a": 1,\n "b": 2,\n}\n')
    assert got == {'SETTINGS': (1, ['a', 'b'])}


def test_dicts_handles_annotated_registry_and_junk_keys():
    """`X: dict = {...}` — тоже реестр; числа и f-строки ключами не выдумываются."""
    assert pc._dicts('C: dict = {"k": 1}') == {'C': (1, ['k'])}
    assert pc._dicts('D = {1: "v", "ok": 2, f"{q}": 3}')['D'][1] == ['ok']
    assert pc._dicts('E = {1: 2}') == {}                    # только нестроковые — не реестр


def test_dicts_skips_nested_and_broken_files():
    """Словарь внутри функции — не реестр настроек; битый файл — пусто, а не исключение."""
    assert pc._dicts('def f():\n    E = {"a": 1}\n') == {}
    assert pc._dicts('def broken(') == {}


def test_check_keys_names_the_key_that_disappeared(tmp_path, monkeypatch):
    """Исчезнувший ключ реестра — находка с именем, файлом и строкой: молча откат к умолчанию."""
    base = tmp_path / 'proj'
    (base / 'src').mkdir(parents=True)
    (base / 'src' / 'conf.py').write_text('REG = {"a": 1, "b": 2}\n', encoding='utf-8')
    monkeypatch.setattr(pc, '_show', lambda base_, rel: 'REG = {"a": 1, "b": 2, "gone_key": 3}\n')

    [entry] = pc._check_keys(base, going=['src/conf.py'])
    assert entry['check'] == 'keys' and entry['level'] == DEPLOY_PRECHECK_LOOK
    assert 'gone_key' in entry['what'] and 'исчезли' in entry['what']
    assert entry['where'].startswith('src/conf.py:')


def test_check_keys_spots_rename_partner(tmp_path, monkeypatch):
    """Рядом с исчезнувшим ключом появился новый — подсказка про переименование обязательна."""
    base = tmp_path / 'proj'
    base.mkdir()
    (base / 'conf.py').write_text('REG = {"keep": 1, "new_key": 2}\n', encoding='utf-8')
    monkeypatch.setattr(pc, '_show', lambda base_, rel: 'REG = {"keep": 1, "old_key": 2}\n')

    [entry] = pc._check_keys(base, going=['conf.py'])
    assert 'переименованы?' in entry['what'] and 'new_key' in entry['what']


def test_check_keys_new_file_cannot_lose_keys(tmp_path, monkeypatch):
    """Новый файл (в базе его нет) терять ключи не мог — находок ноль, и это не ошибка."""
    base = tmp_path / 'proj'
    base.mkdir()
    (base / 'fresh.py').write_text('REG = {"a": 1}\n', encoding='utf-8')
    monkeypatch.setattr(pc, '_show', lambda base_, rel: '')

    assert pc._check_keys(base, going=['fresh.py']) == []


def test_check_keys_without_python_changes_is_a_note(tmp_path):
    """Не уезжает ни одного python-файла — не пустота, а сообщение о пропуске."""
    [note] = pc._check_keys(tmp_path, going=[])
    assert note['level'] == '' and note['check'] == 'keys'


def test_check_keys_unreadable_file_is_skipped(tmp_path, monkeypatch):
    """Уезжающий файл недоступен для чтения — проверка его пропускает, а не падает."""
    monkeypatch.setattr(pc, '_show', lambda base_, rel: 'REG = {"a": 1, "gone": 2}\n')
    assert pc._check_keys(tmp_path, going=['src/deleted.py']) == []


# ————— диспетчер проверок и CLI —————

def test_precheck_runs_only_wanted_checks(tmp_path, monkeypatch):
    """`only`/`skip` по коротким именам: чужие проверки не дёргаются, порядок — по договору."""
    called = []
    monkeypatch.setitem(pc._CHECKS, 'js', lambda base, going: (called.append('js'), [])[-1])
    monkeypatch.setitem(pc._CHECKS, 'keys',
                        lambda base, going: (called.append('keys'),
                                             [{'check': 'keys', 'level': DEPLOY_PRECHECK_LOOK,
                                               'where': '', 'what': 'x'}])[-1])
    out = deploy_precheck(str(tmp_path), only=('keys',), whole=True)
    assert called == ['keys'] and len(out) == 1


def test_precheck_check_crash_becomes_a_note_not_a_cancel(tmp_path, monkeypatch):
    """Своя ошибка проверки — запись `взгляд` с текстом исключения; остальные идут дальше."""
    def boom(base, going):
        raise RuntimeError('нет node')
    monkeypatch.setitem(pc._CHECKS, 'js', boom)
    monkeypatch.setitem(pc._CHECKS, 'keys',
                        lambda base, going: [{'check': 'keys', 'level': DEPLOY_PRECHECK_LOOK,
                                              'where': '', 'what': 'ok'}])

    out = deploy_precheck(str(tmp_path), only=('js', 'keys'), whole=True)
    assert [one['check'] for one in out] == ['js', 'keys']
    assert out[0]['level'] == DEPLOY_PRECHECK_LOOK
    assert out[0]['what'].startswith('проверка сорвалась: нет node')


def test_precheck_unknown_check_name_selects_nothing(tmp_path):
    """Имени нет в `DEPLOY_PRECHECK_ORDER` — ни одна проверка не идёт и не падает."""
    assert deploy_precheck(str(tmp_path), only=('nope',), whole=True) == []


def test_cli_exit_code_follows_stop_findings(tmp_path, monkeypatch, capsys):
    """CLI: код 1 ровно при `стоп`-находках; пустой ответ — 0 и «проверки прошли»."""
    monkeypatch.setattr(pc, 'deploy_precheck', lambda *a, **kw: [
        {'check': 'js', 'level': DEPLOY_PRECHECK_STOP, 'where': 'a.js', 'what': 'битый'}])
    monkeypatch.setattr(sys, 'argv', ['deploy_precheck', str(tmp_path), '--skip', 'dead'])

    assert main() == 1
    out = capsys.readouterr().out
    assert '✗ Выкладку держит' in out and 'битый' in out

    monkeypatch.setattr(pc, 'deploy_precheck', lambda *a, **kw: [])
    assert main() == 0
    assert 'Проверки перед выкладкой прошли' in capsys.readouterr().out


# ————— подставные —————

def _git(cwd, *args):
    """Локальный git без глобальных хуков и подписей; сети не трогает."""
    proc = subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t',
                           '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null',
                           '-c', 'init.defaultBranch=main', *args],
                          cwd=cwd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
