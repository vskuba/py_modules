"""Тесты хука `PostToolUse` на Bash: запуски инструментов из команды — в журнал, ход не держим.

Разбор команды настоящий, сам журнал подставной: файлов статистики не пишем, `PATH`
и живой слой для проверки имени проекта не нужны — проект задаётся временным каталогом.
"""
import io
import json
import sys

from claude_.hook import claude_hook_tool_usage as gate
from tool_ import tool_usage_bash


def _journal(monkeypatch):
    """Журнал — список в тесте: видно, что именно и в каком порядке записано."""
    events = []

    def log(kind, project, path='', **fields):
        events.append((kind, project, fields))
        return True

    monkeypatch.setattr(tool_usage_bash, 'tool_usage_log', log)
    return events


def test_module_cli_from_the_command_reaches_the_journal(monkeypatch, tmp_path):
    project = tmp_path / 'proj'
    (project / 'ns_').mkdir(parents=True)
    (project / 'ns_' / 'ns_mod.py').write_text('')
    events = _journal(monkeypatch)
    data = {'session_id': 's-9', 'cwd': str(project), 'tool_name': 'Bash',
            'tool_input': {'command': 'PYTHONPATH=. python3 -m ns_.ns_mod --flag'}}

    assert gate.claude_hook_tool_usage_check(data) == ''          # хук ход не держит никогда
    assert events == [('run', 'proj', {'name': 'ns_.ns_mod', 'via': 'cli', 'src': 'bash', 'session': 's-9'})]


def test_plain_shell_and_stdlib_write_nothing(monkeypatch):
    events = _journal(monkeypatch)
    command = 'ls -la | wc -l && python3 -m json.tool x.json && python -m pytest -q'

    assert gate.claude_hook_tool_usage_check({'tool_input': {'command': command}}) == ''
    assert gate.claude_hook_tool_usage_check({'tool_input': {}}) == ''    # команды нет — писать нечего
    assert events == []


def test_self_logging_modules_are_not_double_counted(monkeypatch):
    """`tool_find` пишет журнал сам; хук, посчитавший его второй раз, портит статистику."""
    events = _journal(monkeypatch)
    gate.claude_hook_tool_usage_check({'tool_input': {'command': 'python -m tool_.tool_find "снять экран"'}})
    assert events == []


def test_check_passes_the_data_through_and_returns_no_notes(monkeypatch):
    seen = []
    monkeypatch.setattr(gate, 'tool_usage_bash_log', lambda data: seen.append(data))
    data = {'session_id': 's', 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}

    assert gate.claude_hook_tool_usage_check(data) == ''
    assert seen == [data]


def test_broken_journal_never_holds_the_call(monkeypatch, capsys):
    """Своя поломка по договору — пропуск с текстом в stderr, а не отмена вызова."""
    def boom(data):
        raise OSError('диск кончился')

    monkeypatch.setattr(gate, 'tool_usage_bash_log', boom)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'ls'}})))

    assert gate.claude_hook_run(('Bash', 'bash'), gate.claude_hook_tool_usage_check) == 0
    assert 'сорвалась' in capsys.readouterr().err


def test_hook_fires_on_both_harness_spellings_of_the_tool(monkeypatch):
    """DSH зовёт инструмент строчными: `bash` — тоже наш вызов."""
    seen = []
    monkeypatch.setattr(gate, 'tool_usage_bash_log', lambda data: seen.append(data['tool_input']['command']))
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'tool_name': 'bash', 'tool_input': {'command': 'ls'}})))

    assert gate.claude_hook_run(('Bash', 'bash'), gate.claude_hook_tool_usage_check) == 0
    assert seen == ['ls']


def test_other_tools_are_skipped_without_touching_the_journal(monkeypatch):
    seen = []
    monkeypatch.setattr(gate, 'tool_usage_bash_log', lambda data: seen.append(data))
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'tool_name': 'Write', 'tool_input': {'command': 'ls'}})))

    assert gate.claude_hook_run(('Bash', 'bash'), gate.claude_hook_tool_usage_check) == 0
    assert seen == []
