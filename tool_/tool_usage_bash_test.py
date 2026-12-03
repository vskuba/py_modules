import json
from pathlib import Path

from tool_ import tool_usage_bash
from tool_.tool_usage_bash import tool_usage_bash_log, tool_usage_bash_runs

ROOT = Path(tool_usage_bash.__file__).resolve().parent.parent


def test_module_cli_of_shared_layer_is_a_run():
    runs = tool_usage_bash_runs('cd x && PYTHONPATH=py_modules python3 -m code_.code_import a.py', [ROOT])
    assert _keys(runs) == [('code_.code_import', '', 'cli')]
    assert runs[0]['project'] == 'py_modules'


def test_imports_in_heredoc_give_module_and_functions():
    command = ("cd /p && .venv/bin/python - <<EOF\n"
               "from web_.web_shot import web_shot_capture, web_shot_serve as serve\n"
               "import json\nfrom PIL import Image\nEOF")
    assert _keys(tool_usage_bash_runs(command, [ROOT])) == [
        ('web_.web_shot', 'web_shot_capture', 'import'), ('web_.web_shot', 'web_shot_serve', 'import')]


def test_stdlib_pytest_and_unknown_modules_are_not_tools():
    command = 'python -m pytest -q && python -m json.tool x && python -m no_such_.thing'
    assert tool_usage_bash_runs(command, [ROOT]) == []


def test_bin_cai_and_find_are_skipped_they_log_themselves():
    command = 'bin/cai db_query prod x "SELECT 1"; python -m tool_.tool_find "что-то"'
    assert tool_usage_bash_runs(command, [ROOT]) == []


def test_project_src_module_gets_project_name(tmp_path):
    (tmp_path / 'proj' / 'src' / 'db_').mkdir(parents=True)
    (tmp_path / 'proj' / 'src' / 'db_' / 'db_query.py').write_text('')
    runs = tool_usage_bash_runs(f'cd {tmp_path}/proj && PYTHONPATH=src python -m db_.db_query', [ROOT])
    assert [(run['name'], run['project']) for run in runs] == [('db_.db_query', 'proj')]


def test_console_script_from_a_venv_names_its_project(tmp_path, monkeypatch):
    venv_bin = tmp_path / 'claude-shell' / '.venv' / 'bin'
    venv_bin.mkdir(parents=True)
    script = venv_bin / 'dsh-board'
    script.write_text(f'#!{venv_bin}/python3\nfrom src.dsh.dsh_board import main\n')
    monkeypatch.setattr(tool_usage_bash.shutil, 'which', lambda word: str(script) if word == 'dsh-board' else None)
    runs = tool_usage_bash_runs('dsh-board new /tmp "x" --ask "y" --wait | tail -3', [ROOT])
    assert [(run['name'], run['project'], run['via']) for run in runs] == [('dsh-board', 'claude-shell', 'script')]


def test_heredoc_written_to_a_file_is_not_a_run():
    """`cat > x.py <<EOF … from code_.code_import import …` — запись файла, а не запуск."""
    command = "cat > t_test.py <<'EOF'\nfrom code_.code_import import code_import\nEOF\npython -m pytest -q"
    assert tool_usage_bash_runs(command, [ROOT]) == []


def test_from_package_import_module_names_the_module():
    command = "python3 - <<EOF\nfrom claude_.session import claude_session_switch as switch\nEOF"
    assert _keys(tool_usage_bash_runs(command, [ROOT])) == [
        ('claude_.session.claude_session_switch', '', 'import')]


def test_same_tool_twice_in_one_command_counts_once():
    command = 'python -m code_.code_import a.py; python -m code_.code_import b.py'
    assert len(tool_usage_bash_runs(command, [ROOT])) == 1


def test_log_writes_runs_with_session_of_the_hook(tmp_path):
    journal = tmp_path / 'usage.jsonl'
    data = {'session_id': 's-1', 'cwd': str(tmp_path), 'tool_name': 'Bash',
            'tool_input': {'command': 'python -m code_.code_import a.py'}}
    assert tool_usage_bash_log(data, path=str(journal)) == 1
    event = json.loads(journal.read_text())
    assert (event['kind'], event['name'], event['session'], event['via']) == ('run', 'code_.code_import', 's-1', 'cli')
    assert 'command' not in event and 'a.py' not in journal.read_text()   # аргументов в журнале нет


def _keys(runs):
    return sorted((run['name'], run.get('func', ''), run['via']) for run in runs)


def test_worktree_runs_count_for_its_project(tmp_path):
    """Запуск из `<проект>/.claude/worktrees/<копия>` — проект владельца, а не имя копии."""
    from tool_.tool_usage_bash import tool_usage_bash_owner
    copy = tmp_path / 'cashier-service-ai' / '.claude' / 'worktrees' / 'retro-integration'
    assert tool_usage_bash_owner(copy) == 'cashier-service-ai'
    assert tool_usage_bash_owner(copy / 'src') == 'cashier-service-ai'
    assert tool_usage_bash_owner(tmp_path / 'cashier-service-ai') == 'cashier-service-ai'
