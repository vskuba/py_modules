"""`claude_plugin_hooks_test`: hooks.json живёт от общей таблицы, запускатель молчит где надо.

Три вещи, за которые здесь держатся: файл `hooks/hooks.json` в репозитории обязан
оставаться перегенерированным от `PROJECT_SETUP_HOOKS` байт в байт (иначе «plugin» и
«submodule» установки разойдутся наборами застав); группы запускателя — те же файлы,
что у таблицы; и маршрут хука — молчание в чужом проекте и при уже записанном в
settings.json хуке, один запуск на группу и проход настоящего block.

Домашний каталог подменный, `subprocess.run` подменный: тесты не ставят venv-ов, не
бегают git-ов и не трогают настоящую `~/.claude`.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_.plugin import claude_plugin_hook, claude_plugin_hooks, claude_plugin_launcher
from project_.project_setup import PROJECT_SETUP_HOOKS

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    """Подменная home и никаких машинных переменных: расклад одинаков везде."""
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.delenv('CLAUDE_PLUGIN_DATA', raising=False)
    monkeypatch.delenv('CLACOTO_PYTHON', raising=False)
    monkeypatch.delenv('PROJECT_AI_PYTHON', raising=False)
    monkeypatch.delenv('CLACOTO_PLUGIN_EVERYWHERE', raising=False)
    monkeypatch.delenv('CLACOTO_PLUGIN_PYTHON', raising=False)
    monkeypatch.delenv('CLAUDE_PLUGIN_OPTION_EVERYWHERE', raising=False)
    monkeypatch.delenv('CLAUDE_PLUGIN_OPTION_PYTHON', raising=False)
    monkeypatch.delenv('CLAUDE_PLUGIN_OPTION_DESIGN_REVIEW', raising=False)


def _project(tmp_path, name='acme'):
    """Проект Clacoto: каталог с `.clacoto/` (git для опознавания не нужен — cwd сам)."""
    root = tmp_path / name
    (root / '.clacoto').mkdir(parents=True)
    return root


def _payload(root, tool='Write'):
    """Ввод хука с cwd проекта — тот JSON, что Claude Code пишет в stdin."""
    return json.dumps({'cwd': str(root), 'tool_name': tool,
                       'tool_input': {'file_path': str(root / 'a.py')}}).encode()


def _spawner(monkeypatch, code=0):
    """Подмена запуска дочернего процесса: список вызовов и заранее заданный код."""
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=code, stdout='', stderr='')

    monkeypatch.setattr(claude_plugin_hook, 'subprocess',
                        SimpleNamespace(run=fake, DEVNULL=None, PIPE=None, STDOUT=None))
    return calls


# ------------------------------------------------------------------ таблица — один источник

def test_hooks_json_is_the_table():
    """Закоммиченный hooks.json — перегенерированный от таблицы байт в байт."""
    committed = (REPO / claude_plugin_hooks.CLAUDE_PLUGIN_HOOKS_FILE).read_text(encoding='utf-8')
    assert committed == claude_plugin_hooks.claude_plugin_hooks_text()


def test_launcher_groups_match_the_table():
    """Группы запускатера — те же проверки, что у групп таблицы setup-а."""
    derived: dict = {}
    for spec in PROJECT_SETUP_HOOKS:
        if spec['group']:
            files = derived.setdefault(spec['group'], [])
            if spec['file'] not in files:
                files.append(spec['file'])
    assert derived == {k: list(v) for k, v
                       in claude_plugin_launcher.CLAUDE_PLUGIN_LAUNCHER_GROUPS.items()}


# ------------------------------------------------------------------ маршрут хука

def test_hook_silent_in_foreign_project(tmp_path, monkeypatch):
    """Проект без признаков слоя — молча 0, дочерний процесс не зовётся никогда."""
    calls = _spawner(monkeypatch, code=2)
    assert claude_plugin_hook.claude_plugin_hook_main('pre-write', stdin=_payload(tmp_path)) == 0
    assert calls == []


def test_hook_everywhere_by_env(tmp_path, monkeypatch):
    """`CLACOTO_PLUGIN_EVERYWHERE=1`: застава работает и без слоя, питоном из CLACOTO_PLUGIN_PYTHON."""
    calls = _spawner(monkeypatch)
    monkeypatch.setenv('CLACOTO_PLUGIN_EVERYWHERE', '1')
    monkeypatch.setenv('CLACOTO_PLUGIN_PYTHON', sys.executable)
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    claude_plugin_hook.claude_plugin_hook_main('pre-write', _payload(foreign))
    assert any(str(c[0]) == sys.executable and c[-1] == 'pre-write' for c in calls)


def test_hook_everywhere_by_option(tmp_path, monkeypatch):
    """Ответ userConfig `everywhere` (`CLAUDE_PLUGIN_OPTION_EVERYWHERE=true`) — то же везде."""
    calls = _spawner(monkeypatch)
    monkeypatch.setenv('CLAUDE_PLUGIN_OPTION_EVERYWHERE', 'true')
    monkeypatch.setenv('CLAUDE_PLUGIN_OPTION_PYTHON', sys.executable)
    foreign = tmp_path / 'foreign-option'
    foreign.mkdir()
    claude_plugin_hook.claude_plugin_hook_main('pre-write', _payload(foreign))
    assert any(str(c[0]) == sys.executable and c[-1] == 'pre-write' for c in calls)


def test_hook_silent_when_registered_in_settings(tmp_path, monkeypatch):
    """Такой же хук уже в settings.local.json проекта — плагин молчит (дедупа нет)."""
    root = _project(tmp_path)
    (root / '.claude').mkdir()
    (root / '.claude' / 'settings.local.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'matcher': 'Write|Edit|MultiEdit|NotebookEdit',
                                   'hooks': [{'type': 'command',
                                              'command': f'/proj/.venv/bin/python '
                                                         f'/proj/clacoto/claude_/hook/'
                                                         f'claude_hook_dispatch.py pre-write'}]}]}}),
        encoding='utf-8')
    calls = _spawner(monkeypatch, code=2)
    assert claude_plugin_hook.claude_plugin_hook_main('pre-write', stdin=_payload(root)) == 0
    assert calls == []


def test_hook_silent_on_legacy_direct_call(tmp_path, monkeypatch):
    """Прежняя запись — прямой вызов файла заставы вместо диспетчера — тоже узнаётся."""
    root = _project(tmp_path)
    (root / '.claude').mkdir()
    (root / '.claude' / 'settings.json').write_text(json.dumps(
        {'hooks': {'PreToolUse': [{'hooks': [{'type': 'command',
                                              'command': 'python3 /x/claude_/hook/'
                                                         'claude_gate_find_first.py'}]}]}}),
        encoding='utf-8')
    calls = _spawner(monkeypatch, code=2)
    assert claude_plugin_hook.claude_plugin_hook_main('pre-write', stdin=_payload(root)) == 0
    assert calls == []


def test_hook_calls_dispatch_once_and_passes_block(tmp_path, monkeypatch):
    """Свежий проект слоя: группа — один запуск диспетчера, его 2 проходит как block."""
    root = _project(tmp_path)
    monkeypatch.setenv('CLACOTO_PYTHON', sys.executable)   # группе нужен python с зависимостями
    calls = _spawner(monkeypatch, code=2)
    assert claude_plugin_hook.claude_plugin_hook_main('pre-bash', stdin=_payload(root, 'Bash')) == 2
    assert len(calls) == 1 and calls[0][1].endswith('claude_hook_dispatch.py') and calls[0][2:] == ['pre-bash']


def test_hook_standalone_error_is_not_a_block(tmp_path, monkeypatch):
    """Хук упал не на block (код 1) — пропуск с строкой, а не отказ инструмента."""
    root = _project(tmp_path)
    _spawner(monkeypatch, code=1)
    assert claude_plugin_hook.claude_plugin_hook_main(
        'claude_/hook/claude_hook_session_goal.py', stdin=_payload(root)) == 0


def test_hook_broken_input_is_silent(tmp_path, monkeypatch):
    """Неразобранный stdin — 0: сессию хук плагина не ломает."""
    calls = _spawner(monkeypatch)
    assert claude_plugin_hook.claude_plugin_hook_main('pre-write', stdin=b'{deficit') == 0
    assert calls == []


# ------------------------------------------------------------------ хуки одного плагина

def _files(root):
    """Записи `hooks/hooks.json` корня — события в множества конкретных файлов (группы раскрыты)."""
    data = json.loads((root / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))
    groups = claude_plugin_launcher.CLAUDE_PLUGIN_LAUNCHER_GROUPS
    out = {}
    for event, rows in (data.get('hooks') or {}).items():
        for row in rows:
            for hook in row.get('hooks') or []:
                arg = (hook.get('args') or [''])[0] or hook.get('command', '')
                files = groups.get(arg) or ([arg] if '/' in arg else [])
                out.setdefault(event, set()).update(files)
    return out


def test_plugin_hooks_targets_exist():
    """Цели hooks.json существуют: каждый хук плагина ведёт к реальному файлу слоя."""
    rows = _files(REPO)
    assert rows, 'hooks.json пуст — хукам некуда звонить'
    for event, files in rows.items():
        for one in files:
            assert (REPO / one).is_file(), f'{REPO.name}/{event}: нет {one}'


# ------------------------------------------------------------------ запускатель

def test_data_dir_from_env_and_glob(tmp_path, monkeypatch):
    """Data-каталог: переменная точнее, без неё — поиск по имени каталога в home."""
    env_dir = tmp_path / 'data-env'
    monkeypatch.setenv('CLAUDE_PLUGIN_DATA', str(env_dir))
    assert claude_plugin_launcher.claude_plugin_launcher_data_dir() == env_dir
    monkeypatch.delenv('CLAUDE_PLUGIN_DATA')
    canon = Path.home() / '.claude' / 'plugins' / 'data' / 'clacoto-clacoto'
    canon.mkdir(parents=True)
    assert claude_plugin_launcher.claude_plugin_launcher_data_dir() == canon


def test_python_order(monkeypatch, tmp_path):
    """Интерпретатор: env → .venv проекта → venv плагина; пусто — '' или этот процесс."""
    monkeypatch.setenv('CLACOTO_PYTHON', sys.executable)
    assert claude_plugin_launcher.claude_plugin_launcher_python(tmp_path) == sys.executable
    monkeypatch.delenv('CLACOTO_PYTHON')
    assert claude_plugin_launcher.claude_plugin_launcher_python(tmp_path) == ''
    assert claude_plugin_launcher.claude_plugin_launcher_python(tmp_path, need_deps=False) == \
        sys.executable


def test_python_order_option_wins(monkeypatch, tmp_path):
    """Ответ userConfig `python` важнее устаревших env — первое исполняемое значение."""
    monkeypatch.setenv('CLAUDE_PLUGIN_OPTION_PYTHON', sys.executable)
    monkeypatch.setenv('CLACOTO_PLUGIN_PYTHON', '/no/such/python')
    monkeypatch.setenv('CLACOTO_PYTHON', '/no/such/python-either')
    assert claude_plugin_launcher.claude_plugin_launcher_python(tmp_path) == sys.executable


def test_plugin_enabled_reads_enabled_plugins(tmp_path):
    """enabledPlugins: clacoto@… true — включён; false и чужие плагины — нет."""
    settings = Path.home() / '.claude'
    settings.mkdir(parents=True)
    (settings / 'settings.json').write_text(json.dumps(
        {'enabledPlugins': {'other@m': True, 'clacoto@clacoto': False}}), encoding='utf-8')
    assert not claude_plugin_launcher.claude_plugin_launcher_plugin_enabled(tmp_path)
    (settings / 'settings.json').write_text(json.dumps(
        {'enabledPlugins': {'clacoto@clacoto@x': True}}), encoding='utf-8')
    assert claude_plugin_launcher.claude_plugin_launcher_plugin_enabled(tmp_path)
