"""Тесты `tool_find` на корнях проекта: метки, строка запуска, ранг, карта (без сети).

Фикстуры — временные деревья: `proj/src/` (проектный корень, чьи подкаталоги —
namespace-ы) и `pym/` (поддельный общий слой). Настоящий py_modules в этих тестах
не сканируется, кроме одной проверки контрактного вызова из CLI.
"""
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tool_.tool_find import TOOL_FIND_ROOTS_ENV, tool_find, tool_find_map

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path):
    """Проектный корень `proj/src` с namespace-ами `ci_` и `db_` и `bin/cai` рядом."""
    base = tmp_path / 'proj'
    _write(base / 'src/ci_/cashier_ci_which.py', '''
        def cashier_ci_which(repo):
            """Показать, какой CI собирает этот репозиторий."""
    ''')
    _write(base / 'src/db_/db_query.py', '''
        def db_query(sql):
            """Разовый запрос к базе."""
    ''')
    _write(base / 'bin/cai', '#!/bin/sh\n')
    return base / 'src'


@pytest.fixture
def layer(tmp_path):
    """Поддельный общий слой `shared/pym` с одним namespace."""
    base = tmp_path / 'shared' / 'pym'
    _write(base / 'ns_/ns_thing.py', '''
        def ns_thing(x):
            """Ровно ничего полезного."""
    ''')
    return base


@pytest.fixture(autouse=True)
def _no_env_roots(monkeypatch):
    """Переменная окружения чужой машины не должна подмешивать свои корни в тесты."""
    monkeypatch.delenv(TOOL_FIND_ROOTS_ENV, raising=False)


def _write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body), encoding='utf-8')


def test_project_hit_found_with_tag_and_run(project, layer):
    """Находка своего корня помечена корнем и строкой запуска через `bin/cai`."""
    hits = tool_find('какой репозиторий', root=layer, roots=[project])
    hit = next(h for h in hits if h['name'] == 'cashier_ci_which')
    assert hit['root'] == 'proj/src'
    assert hit['run'] == 'bin/cai ci_.cashier_ci_which'


def test_run_line_is_python_m_without_bin_cai(project, layer):
    """Без `bin/cai` рядом с корнем модуль зовут как обычный пакет."""
    (project.parent / 'bin/cai').unlink()
    hits = tool_find('какой репозиторий', root=layer, roots=[project])
    hit = next(h for h in hits if h['name'] == 'cashier_ci_which')
    assert hit['run'] == 'python -m ci_.cashier_ci_which'


def test_env_roots_reach_tool_find_without_code_changes(project, layer, monkeypatch):
    """`TOOL_FIND_ROOTS` читается самой функцией: хукам правок не нужно."""
    monkeypatch.setenv(TOOL_FIND_ROOTS_ENV, str(project))
    hits = tool_find('какой репозиторий', root=layer)
    assert any(h['name'] == 'cashier_ci_which' for h in hits)


def test_same_root_from_cli_and_env_counted_once(project, layer, monkeypatch):
    """Один путь из `--root` и из переменной — один корень, а не дубль описи."""
    monkeypatch.setenv(TOOL_FIND_ROOTS_ENV, str(project))
    chart = tool_find_map(root=layer, roots=[project])
    assert [part['tag'] for part in chart['roots']].count('proj/src') == 1


def test_tie_prefers_project_root(tmp_path):
    """При равном весе находка проектного корня идёт выше такой же из общего слоя."""
    same = '''
        def db_query(sql):
            """Разовый запрос к базе."""
    '''
    project = tmp_path / 'proj/src'
    layer = tmp_path / 'shared/pym'
    _write(project / 'db_/db_query.py', same)
    _write(layer / 'db_/db_query.py', same)

    hits = tool_find('разовый запрос к базе', root=layer, roots=[project])
    assert hits[0]['root'] == 'proj/src'
    assert hits[0]['score'] == hits[1]['score']
    assert hits[1]['root'].endswith('/pym')


def test_missing_and_empty_roots_warn_once_not_raise(tmp_path, layer, capsys):
    """Нет корня или он пуст — одна строка предупреждения, выдача из остального цела."""
    empty = tmp_path / 'empty'
    empty.mkdir()
    hits = tool_find('полезного', root=layer, roots=[tmp_path / 'ghost', empty])

    err = capsys.readouterr().err
    assert err.count('Корни пропущены') == 1
    assert 'ghost' in err and str(empty) in err
    assert any(h['name'] == 'ns_thing' for h in hits)


def test_map_lists_namespaces_per_root(project, layer):
    """`--map` раскладывает namespace-ы по корням, а не сваливает в одну кучу."""
    chart = tool_find_map(root=layer, roots=[project])
    by_tag = {part['tag']: part['namespaces'] for part in chart['roots']}
    assert by_tag['proj/src'] == [('ci_', 1, 0), ('db_', 1, 0)]
    assert by_tag['shared/pym'] == [('ns_', 1, 0)]


def test_without_roots_records_keep_old_shape(layer):
    """Без дополнительных корней записи ровно прежние: ни `root`, ни `run`."""
    hits = tool_find('полезного', root=layer)
    assert hits
    assert all('root' not in h and 'run' not in h for h in hits)
    chart = tool_find_map(root=layer)
    assert chart['namespaces'] == [('ns_', 1, 0)]


def test_contract_cli_from_project_dir(project, tmp_path):
    """Контракт: `cd <project> && PYTHONPATH=src:py_modules python3 -m tool_.tool_find --root src`."""
    proc = subprocess.run(
        [sys.executable, '-m', 'tool_.tool_find', '--root', 'src', 'какой репозиторий'],
        cwd=project.parent, env={'PYTHONPATH': f'src:{REPO}'},
        capture_output=True, text=True, timeout=120)

    assert proc.returncode == 0, proc.stderr
    assert 'ci_/cashier_ci_which.py' in proc.stdout
    assert '[proj/src]' in proc.stdout
    assert 'bin/cai ci_.cashier_ci_which' in proc.stdout


@pytest.mark.skipif(sys.platform == 'win32', reason='нет /dev/zero')
def test_device_symlink_in_root_is_not_read(project, layer):
    """Ссылка на устройство внутри корня не выкачивает память: опись читает обычные файлы."""
    (project / 'ghost_').mkdir()
    (project / 'ghost_/zero.py').symlink_to('/dev/zero')
    hits = tool_find('какой репозиторий', root=layer, roots=[project])
    assert any(h['name'] == 'cashier_ci_which' for h in hits)


def test_roots_single_string_is_not_split(project, layer):
    """Один корень, переданный строкой, — путь, а не список букв пути."""
    hits = tool_find('какой репозиторий', root=layer, roots=str(project))
    assert any(h['name'] == 'cashier_ci_which' for h in hits)


def test_namespace_named_like_a_py_modules_one_is_not_swallowed(tmp_path):
    """Namespace с именем, которое есть и в общем слое (`deploy_`), не тонет в дубле.

    Так индексировался корень проекта в проверке со стороны `bin/cai`: `ci_` пропадал,
    когда корень терялся до обхода (строка `roots` перебиралась посимвольно). Проверка
    держит и это: путь `where` в двух корнях одинаков — но в выдаче обе копии.
    """
    same = '''
        def deploy_query(sql):
            """Разовый запрос к базе проекта."""
    '''
    project = tmp_path / 'proj/src'
    layer = tmp_path / 'shared/pym'
    _write(project / 'deploy_/deploy_query.py', same)  # имя namespace есть и в py_modules
    _write(layer / 'deploy_/deploy_query.py', same)

    hits = tool_find('разовый запрос к базе', root=layer, roots=[project])
    copies = [h for h in hits if h['name'] == 'deploy_query']
    assert len(copies) == 2
    assert copies[0]['root'] == 'proj/src'
    assert copies[1]['root'].endswith('/pym')
    assert copies[0]['where'] == copies[1]['where'] == 'deploy_/deploy_query.py'

    hits = tool_find('разовый запрос к базе', root=layer, roots=str(project))
    assert len([h for h in hits if h['name'] == 'deploy_query']) == 2
