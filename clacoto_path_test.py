"""`clacoto_path_test`: раскладка слоя работает из чистого шелла во всех трёх режимах.

Слой в тестах — игрушечный (копии `clacoto_path.py` и `sitecustomize.py` + пара
пакетов на обоих этажах): проверка адресов, а не живого репозитория. Каждую сцену
поднимает отдельный `python` с пустым окружением — как у человека в шелле.

Три обещания, за которые здесь держатся:
    (a) `PYTHONPATH=<слой>`       — одной переменной хватает, правок в код нет;
    (b) `sys.path.insert` + импорт — одним импортом хватает в файле-хуке;
    (c) `pythonpath` в pytest-ini — одной строкой (плюс строка импорта в conftest).
Тень проекта священна: пакет проекта перекрывает слой, темы лежат сразу за корнем
слоя, stdlib — ниже всех. Старая плоская раскладка обязана переживать и импорт,
и `expand` — проекты держат pinned submodule.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent

CLEAN = {'PATH': '/usr/bin:/bin', 'HOME': '/tmp'}
# ^ окружение «как в шелле»: без PYTHONPATH и машинных переменных.


def _layer(base: Path) -> Path:
    """Игрушечный слой новой раскладки: копии обвязки + пакет на каждом этаже."""
    core = base / 'layer'
    (core / 'harness' / 'pkg_a').mkdir(parents=True)
    (core / 'harness' / 'pkg_a' / '__init__.py').write_text('MARK = "a"\n', encoding='utf-8')
    (core / 'tools' / 't1' / 'pkg_b').mkdir(parents=True)
    (core / 'tools' / 't1' / 'pkg_b' / '__init__.py').write_text('', encoding='utf-8')
    (core / 'tools' / 't1' / 'pkg_b' / 'mod.py').write_text('MARK = "b"\n', encoding='utf-8')
    shutil.copyfile(REPO / 'clacoto_path.py', core / 'clacoto_path.py')
    shutil.copyfile(REPO / 'sitecustomize.py', core / 'sitecustomize.py')
    return core


def _run(code: str, env: dict, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, '-c', code], env=env, cwd=cwd,
                          capture_output=True, text=True, timeout=60)


def _py_code(snippet: str, code: str) -> str:
    return 'import sys\n' + snippet + code


# ————— (a) PYTHONPATH —————


def test_pythonpath_mode_imports_both_floors(tmp_path):
    """ PYTHONPATH=слой — и `harness/`, и тема из `tools/` импортируются без правок."""
    core = _layer(tmp_path)
    env = {**CLEAN, 'PYTHONPATH': str(core)}
    done = _run('import pkg_a, pkg_b.mod; print(pkg_a.MARK, pkg_b.mod.MARK)', env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ['a', 'b']


def test_plugin_floor_needs_enable_and_clacoto_dependency(tmp_path, monkeypatch):
    """Этаж плагина — `<installPath>/harness` из реестра установок: только для включённого плагина с зависимостью от clacoto.

    Плагины живут вне слоя (каждый в своём маркетплейсе): реестр
    `~/.claude/plugins/installed_plugins.json` хранит `installPath` (список записей по
    объёмам или одна запись), а этаж считается этажом, только если манифест `.claude-plugin/plugin.json`
    перечисляет зависимость от clacoto. Выключенный плагин этажа на путь не кладёт, но адрес
    его пакета складывается и так; плагин без зависимости этажа не даёт вовсе.
    """
    import clacoto_path
    from clacoto_path import (clacoto_path_module_name, clacoto_path_module_path,
                              clacoto_path_plugin_floors, clacoto_path_topic_dirs)

    core = _layer(tmp_path)
    home = tmp_path / 'home'
    plug = tmp_path / 'plugins-cache'
    # p1: список записей по объёмам, зависимость от clacoto — этаж есть
    (plug / 'p1' / 'harness').mkdir(parents=True)
    (plug / 'p1' / 'harness' / 'pkg_c.py').write_text('MARK = "c"\n', encoding='utf-8')
    (plug / 'p1' / '.claude-plugin').mkdir(parents=True)
    (plug / 'p1' / '.claude-plugin' / 'plugin.json').write_text(
        json.dumps({'name': 'p1', 'dependencies': ['clacoto']}), encoding='utf-8')
    # p2: одна запись-словарь, без зависимости от clacoto — этажа нет
    (plug / 'p2' / 'harness').mkdir(parents=True)
    (plug / 'p2' / 'harness' / 'pkg_d.py').write_text('MARK = "d"\n', encoding='utf-8')
    (plug / 'p2' / '.claude-plugin').mkdir(parents=True)
    (plug / 'p2' / '.claude-plugin' / 'plugin.json').write_text(
        json.dumps({'name': 'p2', 'dependencies': [{'name': 'other'}]}), encoding='utf-8')
    # p3: включён, но без `harness/` — этажа нет
    (plug / 'p3').mkdir(parents=True)
    (home / '.claude' / 'plugins').mkdir(parents=True)
    (home / '.claude' / 'plugins' / 'installed_plugins.json').write_text(json.dumps({
        'version': 2,
        'plugins': {
            'p1@mp': [{'scope': 'user', 'installPath': str(plug / 'p1')}],   # список записей
            'p2@mp': {'scope': 'user', 'installPath': str(plug / 'p2')},     # одна запись
            'p3@mp': [{'scope': 'user', 'installPath': str(plug / 'p3')}],
        }}), encoding='utf-8')
    (home / '.claude' / 'settings.json').write_text(json.dumps({'enabledPlugins': {
        'p1@mp': True, 'p2@mp': True, 'p3@mp': False}}), encoding='utf-8')
    monkeypatch.setenv('HOME', str(home))
    clacoto_path._PLUGIN_FLOORS.clear()

    floors = dict(clacoto_path_plugin_floors())
    assert floors.get('p1') == str(plug / 'p1' / 'harness')   # зависимость есть, этаж найден
    assert 'p2' not in floors and 'p3' not in floors          # без зависимости и без этажа — нет
    # включённый p1: этаж на пути; адрес с этажа складывается независимо от включения
    assert str(plug / 'p1' / 'harness') in clacoto_path_topic_dirs(str(core))
    assert clacoto_path_module_name(str(plug / 'p1' / 'harness' / 'pkg_c.py')) == 'pkg_c'
    assert clacoto_path_module_path('pkg_c', core=str(core)) == plug / 'p1' / 'harness' / 'pkg_c.py'

    env = {**CLEAN, 'HOME': str(home), 'PYTHONPATH': str(core)}
    done = _run('import pkg_c; print(pkg_c.MARK)', env)       # включённый — пакет виден
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == 'c'
    done = _run('import importlib.util; print(importlib.util.find_spec("pkg_d") is None)', env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == 'True'                      # p2 без зависимости — этажа нет

    off = tmp_path / 'home-off'                               # выключенный — этажа на пути нет
    shutil.copytree(home, off)
    (off / '.claude' / 'settings.json').write_text(
        json.dumps({'enabledPlugins': {'p1@mp': False, 'p2@mp': True}}), encoding='utf-8')
    done = _run('import importlib.util; print(importlib.util.find_spec("pkg_c") is None)',
                {**CLEAN, 'HOME': str(off), 'PYTHONPATH': str(core)})
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == 'True'

    flat = tmp_path / 'home-flat'                             # плоский реестр тоже принимается
    (flat / '.claude' / 'plugins').mkdir(parents=True)
    (flat / '.claude' / 'plugins' / 'installed_plugins.json').write_text(
        json.dumps({'p1@mp': {'installPath': str(plug / 'p1')}}), encoding='utf-8')
    monkeypatch.setenv('HOME', str(flat))
    assert dict(clacoto_path_plugin_floors()).get('p1') == str(plug / 'p1' / 'harness')

    bad = tmp_path / 'home-bad'                               # битый реестр — пусто, но не падение
    (bad / '.claude' / 'plugins').mkdir(parents=True)
    (bad / '.claude' / 'plugins' / 'installed_plugins.json').write_text('{битый', encoding='utf-8')
    monkeypatch.setenv('HOME', str(bad))
    assert clacoto_path_plugin_floors() == []
    done = _run('import pkg_a; print(pkg_a.MARK)', {**CLEAN, 'HOME': str(bad), 'PYTHONPATH': str(core)})
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == 'a'                         # слой живёт и без реестра


def test_plugin_enabled_settings_rule(tmp_path):
    """Правило включения: пользователь, проект поверх, `local` поверх проекта, явный false — false."""
    from clacoto_path import clacoto_path_plugin_enabled

    home = tmp_path / 'home'
    (home / '.claude').mkdir(parents=True)
    (home / '.claude' / 'settings.json').write_text(json.dumps({'enabledPlugins': {
        'p1@mp': True, 'p2@mp': True, 'p3@mp': True, 'p4@mp': True}}), encoding='utf-8')
    proj = tmp_path / 'proj'
    (proj / '.claude').mkdir(parents=True)
    (proj / '.claude' / 'settings.json').write_text(json.dumps({'enabledPlugins': {
        'p2@mp': False, 'p3@mp': True, 'p4@mp': True, 'p5@mp': 'true', 'p7@mp': 'false',
        'p6@mp': 'false'}}), encoding='utf-8')
    (proj / '.claude' / 'settings.local.json').write_text(json.dumps({'enabledPlugins': {
        'p3@mp': False, 'p6@mp': True}}), encoding='utf-8')
    enabled = lambda name: clacoto_path_plugin_enabled(name, cwd=proj, home=home)
    assert enabled('p1')                              # пользовательская истина живёт
    assert not enabled('p2')                          # проект выключает своего пользователя
    assert not enabled('p3')                          # local перекрывает проект
    assert enabled('p4')                              # просто включённый
    assert enabled('p5') and not enabled('p7')        # строковые значения — как строки
    assert enabled('p6')                              # local перекрывает проектную false
    assert not enabled('p8')                          # ключа нет нигде — выключен
    # каталог проекта исчез — решение остаётся домашним
    assert clacoto_path_plugin_enabled('p1', cwd=tmp_path / 'void', home=home)
    assert not clacoto_path_plugin_enabled('nope', cwd=proj, home=tmp_path / 'nohome')


def test_plugin_enabled_survives_broken_settings(tmp_path):
    """Битый или чужой `settings.json` — не включён, но и не падение: хук живёт без настроек."""
    from clacoto_path import clacoto_path_plugin_enabled

    home = tmp_path / 'home'
    (home / '.claude').mkdir(parents=True)
    (home / '.claude' / 'settings.json').write_text('{битый', encoding='utf-8')
    assert not clacoto_path_plugin_enabled('p1', cwd=tmp_path, home=home)
    (home / '.claude' / 'settings.json').write_text('{"enabledPlugins": "не словарь"}',
                                                    encoding='utf-8')
    assert not clacoto_path_plugin_enabled('p1', cwd=tmp_path, home=home)
    assert not clacoto_path_plugin_enabled('p1', cwd=tmp_path, home=tmp_path / 'нет-дома')


def test_pythonpath_mode_project_shadows_layer(tmp_path):
    """Пакет проекта перекрывает слой: порядок — проект, корень слоя, темы слоя."""
    core = _layer(tmp_path)
    proj = tmp_path / 'proj'
    (proj / 'config').mkdir(parents=True)
    (proj / 'config' / '__init__.py').write_text('MARK = "own"\n', encoding='utf-8')
    (core / 'tools' / 't1' / 'config').mkdir(parents=True)
    (core / 'tools' / 't1' / 'config' / '__init__.py').write_text('MARK = "layer"\n',
                                                                  encoding='utf-8')
    env = {**CLEAN, 'PYTHONPATH': f'{proj}{os.pathsep}{core}'}
    code = ('import sys\n'
            'from pathlib import Path\n'
            'import config\n'
            'import clacoto_path as cp\n'
            'print(config.MARK,\n'
            '      sys.path.index(str(Path(config.__file__).parent.parent))'
            ' < sys.path.index(str(cp.CLACOTO_PATH_CORE)))\n')
    done = _run(code, env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ['own', 'True']


def test_pythonpath_mode_topics_stay_after_core(tmp_path):
    """Темы вставляются сразу за корнем слоя, а не в начало: тень проекта живёт слева."""
    core = _layer(tmp_path)
    env = {**CLEAN, 'PYTHONPATH': str(core)}
    done = _run(_py_code(
        'import clacoto_path as cp, sys\n'
        'i = sys.path.index(str(cp.CLACOTO_PATH_CORE))\n'
        't = sys.path.index(cp.clacoto_path_topic_dirs()[1])\n'
        'p = sys.path.index(cp.clacoto_path_topic_dirs()[0])\n'
        'print(i < p, i < t, cp.clacoto_path_expand() == [])\n', ''), env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ['True', 'True', 'True']


def test_sitecustomize_does_not_break_startup_without_layer(tmp_path):
    """Слой без `clacoto_path.py`, но с `sitecustomize.py`: интерпретатор стартует чисто."""
    core = _layer(tmp_path)
    (core / 'clacoto_path.py').unlink()
    env = {**CLEAN, 'PYTHONPATH': str(core)}
    done = _run('print("alive")', env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == 'alive'


def test_sitecustomize_chains_to_shadowed_one(tmp_path):
    """Чужой `sitecustomize` за нашим не пропадает: вызывается следующий по пути."""
    core = _layer(tmp_path)
    other = tmp_path / 'system'
    other.mkdir()
    (other / 'sitecustomize.py').write_text("open(r'{}', 'w').close()\n"
                                            .format(tmp_path / 'chained'),
                                            encoding='utf-8')
    env = {**CLEAN, 'PYTHONPATH': f'{core}{os.pathsep}{other}'}
    done = _run('print("ok")', env)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / 'chained').is_file()


# ————— (b) sys.path.insert —————


def test_bootstrap_mode_imports_layer(tmp_path):
    """Файл-хук: `sys.path.insert` корня слоя + `import clacoto_path` — этажи раскрыты."""
    core = _layer(tmp_path)
    hook = tmp_path / 'hook.py'
    hook.write_text('import sys\n'
                    'from pathlib import Path\n'
                    f'sys.path.insert(0, {str(core)!r})\n'
                    'import clacoto_path  # noqa: F401\n'
                    'import pkg_b.mod\n'
                    'print(pkg_b.mod.MARK)\n', encoding='utf-8')
    done = subprocess.run([sys.executable, str(hook)], env=dict(CLEAN),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == 'b'


def test_bootstrap_is_noop_for_old_flat_layer(tmp_path):
    """Старый плоский checkout: expand ничего не добавляет, пакеты и так в корне."""
    flat = tmp_path / 'flat'
    (flat / 'pkg_f').mkdir(parents=True)
    (flat / 'pkg_f' / '__init__.py').write_text('MARK = "f"\n', encoding='utf-8')
    shutil.copyfile(REPO / 'clacoto_path.py', flat / 'clacoto_path.py')
    env = {**CLEAN, 'PYTHONPATH': str(flat)}
    done = _run('import pkg_f\n'
                f'flat_core = {str(flat)!r}\n'
                'import clacoto_path as cp\n'
                'print(pkg_f.MARK, cp.clacoto_path_topic_dirs(flat_core) == [],\n'
                '      cp.clacoto_path_expand(flat_core) == [])\n', env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ['f', 'True', 'True']


# ————— (c) pytest-ini pythonpath —————


def test_pytest_ini_mode(tmp_path):
    """Режим (c): `pythonpath = .core` в ini + строка импорта в conftest — тест видит слой."""
    core = _layer(tmp_path)
    proj = tmp_path / 'proj'
    proj.mkdir()
    (proj / '.core').symlink_to(core)
    (proj / 'pytest.ini').write_text('[pytest]\npythonpath = .core\n', encoding='utf-8')
    (proj / 'conftest.py').write_text('import clacoto_path  # noqa: F401\n', encoding='utf-8')
    (proj / 'test_use.py').write_text('import pkg_b.mod\n\n\ndef test_layer_visible():\n'
                                      '    assert pkg_b.mod.MARK == "b"\n', encoding='utf-8')
    env = dict(CLEAN)
    env.pop('PYTHONPATH', None)
    done = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                           'test_use.py'],
                          env=env, cwd=proj, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


# ————— чистые помощники —————


@pytest.mark.parametrize('where, want', [
    ('tools/dev/tool_/tool_find.py', 'tool_.tool_find'),
    ('harness/claude_/hook/claude_hook.py', 'claude_.hook.claude_hook'),
    ('harness/claude_/hook/gate/claude_gate.py', 'claude_.hook.gate.claude_gate'),
    ('plugin/claude_/hook/claude_hook.py', 'claude_.hook.claude_hook'),   # прежний этаж: строки статистики старых лет
    ('tools/data/mysql_/mysql_query.py', 'mysql_.mysql_query'),
    ('browser_/browser_tab.py', 'browser_.browser_tab'),      # старая плоская раскладка
    ('tools/dev/ai/ai_llm.py', 'ai.ai_llm'),
    ('tools/web/web_/__init__.py', 'web_'),
    ('plugins/p1/harness/pkg/mod.py', 'pkg.mod'),                # этаж плагина — не адрес
])
def test_module_name_both_layouts(where, want):
    """Имя на печати — всегда `pkg.module`, с любого этажа и в старой раскладке тоже."""
    from clacoto_path import clacoto_path_module_name
    assert clacoto_path_module_name(where) == want


def test_module_path_round_trip_on_real_repo():
    """Путь → имя → путь: адрес модуля возвращается на ту же раскладку."""
    from clacoto_path import clacoto_path_module_name, clacoto_path_module_path
    found = clacoto_path_module_path('tool_.tool_find', core=REPO)
    assert found == REPO / 'tools' / 'dev' / 'tool_' / 'tool_find.py'
    assert clacoto_path_module_name(str(found.relative_to(REPO)), core=REPO) == 'tool_.tool_find'
    # пакет с этажа `harness/` находится тем же шагом (внешние этажи плагинов — см. отдельный тест)
    assert clacoto_path_module_path('claude_.hook.claude_hook', core=REPO) is not None


@pytest.mark.parametrize('rel, want', [
    ('tools/dev/tool_/tool_find.py', 'tool_'),
    ('tools/data/mysql_/mysql_query.py', 'mysql_'),
    ('harness/claude_/hook/claude_hook.py', 'claude_'),
    ('docs/tool_typo.md', 'docs'),
    ('browser_/browser_tab.py', 'browser_'),                  # старая плоская раскладка
    ('plugins/p1/harness/pkg/mod.py', 'pkg'),                 # этаж плагина — не область
])
def test_owner_by_relative_path(rel, want):
    """Область-владелец — по сегменту пути, этаж в неё не входит."""
    from clacoto_path import clacoto_path_owner
    assert clacoto_path_owner(REPO, REPO / rel) == want


def test_layer_root_finds_new_and_old(tmp_path):
    """Корень слоя узнаётся в новой раскладке (по файлу) и в старой (по паре признаков)."""
    from clacoto_path import clacoto_path_layer_root
    core = _layer(tmp_path)
    inside = core / 'tools' / 't1' / 'pkg_b' / 'mod.py'
    assert clacoto_path_layer_root(inside) == core
    flat = tmp_path / 'flat'
    (flat / 'project_').mkdir(parents=True)
    (flat / 'requirements.txt').write_text('', encoding='utf-8')
    (flat / 'project_' / 'project_.py').write_text('', encoding='utf-8')
    deep = flat / 'project_' / 'bin'
    deep.mkdir()
    assert clacoto_path_layer_root(deep / 'x.py') == flat
    # каталог темы сам по себе корнем не считается: признаков нет
    assert clacoto_path_layer_root(core / 'tools' / 't1') != core / 'tools' / 't1'


def test_layer_dirs_lists_packages_of_both_floors(tmp_path):
    """Витрина пакетов слоя: с обоих этажей, этажей раскладки в списке нет."""
    core = _layer(tmp_path)
    from clacoto_path import clacoto_path_layer_dirs
    names = [p.name for p in clacoto_path_layer_dirs(core)]
    assert 'pkg_a' in names and 'pkg_b' in names
    assert 'tools' not in names and 'harness' not in names
