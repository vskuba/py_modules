"""
Тесты заставы выкладки (`claude_gate_deploy`): приметы выкладки и разбор корня — без
сети, без git и без настоящих проверок: `subprocess` и `deploy_precheck` подменены,
репозиторий — фиктивный путь в `tmp_path`.

Проверяется то, на чём застава спотыкалась: позиция приметы в команде (эхо с
`git push` внутри довода — не выкладка) и репозиторий, который вправду проверяется
(`cd`/`-C` из самой команды, а не каталог сессии).
"""
import subprocess
import sys

import pytest

from claude_.hook.gate import claude_gate_deploy as gate
from claude_.hook.gate.claude_gate_deploy import (CLAUDE_GATE_DEPLOY_MARKS,
                                                  claude_gate_deploy,
                                                  claude_gate_deploy_format,
                                                  claude_gate_deploy_marks)

PASS = 'CLAUDE_GATE_DEPLOY_PASS'


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """Клапана из окружения нет; вместо живого git — подмена, уезжающая в каталог команды."""
    monkeypatch.delenv(PASS, raising=False)
    monkeypatch.setattr(gate.subprocess, 'run', _git_root(''))


def test_marks_recognize_deploy_forms():
    """Каждая штатная форма выкладки опознана: скрипт, make, push, compose, ssh-прод."""
    for command in ('./deploy.sh', './deploy.sh --yes', 'make deploy', 'git push',
                    'git push origin master', 'git -C py_modules push', 'docker compose up -d',
                    'docker compose -f docker/ci.yml up -d', 'ssh user@prod docker compose up -d',
                    'ls && ./deploy.sh', 'git add -A; git push', 'FOO=1 git push'):
        assert claude_gate_deploy_marks(command), command


def test_marks_stay_quiet_on_everything_else():
    """Не выкладка — пусто: застава стоит на каждом `Bash` и не имеет права шуметь на `ls`."""
    for command in ('ls', 'git status', 'git commit -m push', 'git pushy', 'digit push',
                    'docker compose up', 'npm run build', 'cat deploy.sh', 'make coffee'):
        assert claude_gate_deploy_marks(command) == '', command


def test_mark_inside_argument_is_not_deploy():
    """⚠ Историческая самоблокировка: `echo` с `git push` внутри довода — не выкладка."""
    assert claude_gate_deploy_marks('echo "git push" | tee log') == ''
    assert claude_gate_deploy_marks('python -m x --cmd "./deploy.sh"') == ''


def test_mark_after_separator_and_in_case_insensitive():
    """Примета ищет команду после разделителей и без учёта регистра — как оболочка."""
    assert claude_gate_deploy_marks('git push')
    assert claude_gate_deploy_marks('git status\ngit push')
    assert claude_gate_deploy_marks('a || git push')
    assert claude_gate_deploy_marks('GIT PUSH')


def test_not_deploy_never_runs_prechecks(monkeypatch):
    """Нет приметы — проверок нет вовсе: две секунды precheck на каждый `ls` — не застава, а тормоз."""
    monkeypatch.setattr(gate, 'deploy_precheck', _boom)

    verdict = claude_gate_deploy('pytest -q', root='.')

    assert verdict == {'deploy': False, 'stopped': 0, 'found': [], 'why': '', 'root': ''}


def test_valve_releases_without_prechecks(monkeypatch):
    """Клапан одной команды: выкладка опознана, проверок нет, в `why` названа переменная."""
    monkeypatch.setenv(PASS, '1')
    monkeypatch.setattr(gate, 'deploy_precheck', _boom)

    verdict = claude_gate_deploy('git push', root='.')

    assert verdict['deploy'] is True and verdict['stopped'] == 0
    assert PASS in verdict['why']


def test_clean_deploy_passes(monkeypatch):
    """Выкладка без державших находок проходит; в `why` — примета и проверенный корень."""
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [])

    verdict = claude_gate_deploy('./deploy.sh', root='.')

    assert verdict['deploy'] is True and verdict['stopped'] == 0
    assert 'примета выкладки' in verdict['why']


def test_stop_findings_counted_on_verdict(monkeypatch):
    """Держащих — строго уровень «стоп»; предупреждения счёт не раздувают."""
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [
        {'check': 'cyrillic', 'level': 'стоп', 'where': 'a.py:3', 'what': 'имя кириллицей'},
        {'check': 'order', 'level': 'стоп', 'where': 'b.py', 'what': 'публичная после частной'},
        {'check': 'js', 'level': 'взгляд', 'where': 'c.js', 'what': 'глянь'},
    ])

    verdict = claude_gate_deploy('git push', root='.')

    assert verdict['stopped'] == 2


def test_root_is_repo_of_command_not_of_session(monkeypatch):
    """⚠ `cd` в подмодуль перед push: проверять надо его — git зовётся с этим каталогом."""
    calls = []
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [])
    monkeypatch.setattr(gate.subprocess, 'run', _git_root('/real/sub', calls))

    verdict = claude_gate_deploy('cd sub && git push', root='/session')

    assert verdict['root'] == '/real/sub'
    assert calls and calls[-1][1:3] == ['-C', '/session/sub']


def test_root_last_change_of_directory_wins(monkeypatch):
    """Цепочка cd: берётся последняя смена — команда выполнится там, где остановилась оболочка."""
    calls = []
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [])
    monkeypatch.setattr(gate.subprocess, 'run', _git_root('/real/deep', calls))

    verdict = claude_gate_deploy('cd a && cd deeper && git push', root='.')

    assert verdict['root'] == '/real/deep'
    assert calls[-1][1:3] == ['-C', 'a/deeper']


def test_root_explicit_dash_capital_c(monkeypatch):
    """Явный `git -C <каталог>` — тот же разбор, что у `cd`."""
    calls = []
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [])
    monkeypatch.setattr(gate.subprocess, 'run', _git_root('/real/py', calls))

    verdict = claude_gate_deploy('git -C py_modules push', root='.')

    assert verdict['root'] == '/real/py'
    assert calls[-1][1:3] == ['-C', 'py_modules']


def test_root_quotes_stripped(monkeypatch):
    """Кавычки пути разбираются: в git путь уходит без них."""
    calls = []
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [])
    monkeypatch.setattr(gate.subprocess, 'run', _git_root('/real/sub', calls))

    verdict = claude_gate_deploy("cd 'sub' && git push", root='.')

    assert calls[-1][1:3] == ['-C', 'sub']


def test_root_falls_back_when_git_says_no(monkeypatch):
    """Вне git-дерева (или git не запустился) — проверяется каталог самой команды."""
    monkeypatch.setattr(gate.subprocess, 'run', _git_root('', returncode=1))
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [])

    verdict = claude_gate_deploy('cd sub && ./deploy.sh', root='/session')

    assert verdict['root'] == '/session/sub'


def test_format_empty_when_nothing_stops():
    """Не держим — не говорим: пустая строка и при чистой выкладке, и не при выкладке."""
    assert claude_gate_deploy_format({'deploy': False, 'stopped': 0, 'found': [],
                                      'why': '', 'root': ''}) == ''
    assert claude_gate_deploy_format({'deploy': True, 'stopped': 0, 'found': [],
                                      'why': 'чисто', 'root': 'r'}) == ''


def test_format_names_count_valve_and_why(monkeypatch):
    """Держим — в замечании число стоп-находок, причина и клапан с вызовом по имени."""
    monkeypatch.setattr(gate, 'deploy_precheck', lambda root, skip=(): [
        {'check': 'cyrillic', 'level': 'стоп', 'where': 'a.py:3', 'what': 'кириллица'}])

    verdict = claude_gate_deploy('git push', root='.')
    text = claude_gate_deploy_format(verdict)

    assert 'находок «стоп» — 1' in text and PASS in text
    assert 'кириллица' in text


def test_main_marks_lists_the_patterns(monkeypatch, capsys):
    """`--marks` печатает список примет — самопроверка заставы идёт по нему, а не копипастой."""
    monkeypatch.setattr(sys, 'argv', ['claude_gate_deploy.py', '--marks'])

    assert gate.main() == 0
    assert capsys.readouterr().out.splitlines() == list(CLAUDE_GATE_DEPLOY_MARKS)


def test_look_passes_harmless_command():
    """Вид для обвязки: обычная команда — пустое замечание, git не дёргается."""
    assert gate._look({'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'cwd': '.'}) == ''


# --- Приватные: ниже всех публичных (code_rules.md, §3) -----------------------

def _boom(*args, **kwargs):
    raise AssertionError('проверки позваны там, где заставе надо молчать')


def _git_root(stdout, calls=None, returncode=0):
    """Подмена `subprocess.run(['git','-C',here,'rev-parse',…])`: корень `stdout`, вызовы — в `calls`."""
    def fake(cmd, **kwargs):
        if calls is not None:
            calls.append(list(cmd))

        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr='')

    return fake
