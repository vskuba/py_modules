"""Тесты `tool_find_affinity`: импорты и журнал на поддельном дереве, без настоящего журнала."""
import textwrap
from pathlib import Path

from tool_.tool_find_affinity import (TOOL_FIND_AFFINITY_MAX, TOOL_FIND_AFFINITY_WINDOW_S, _imports,
                                      _wraps, tool_find_affinity, tool_find_affinity_namespace,
                                      tool_find_affinity_pair, tool_find_wraps)


def test_imports_link_namespaces(tmp_path):
    table = tool_find_affinity([_tree(tmp_path)], journal=[])
    assert table['imports'][frozenset(('adb_', 'image_'))] == 2
    assert tool_find_affinity_pair('adb_', 'image_', table) > 0
    assert tool_find_affinity_pair('adb_', 'jira_', table) == 0      # стандартная библиотека не связь


def test_own_namespace_is_max(tmp_path):
    table = tool_find_affinity([_tree(tmp_path)], journal=[])
    assert tool_find_affinity_pair('jira_', 'jira_', table) == TOOL_FIND_AFFINITY_MAX


def test_journal_moves_within_window_and_session(tmp_path):
    run = lambda t, name, s='s1': {'kind': 'run', 't': t, 'name': name, 'session': s}
    events = [run(0, 'jira_.jira_x'), run(10, 'http_.http_y'),          # переход jira_→http_
              run(10 + TOOL_FIND_AFFINITY_WINDOW_S + 1, 'jira_.jira_x'),  # за окном — не в счёт
              run(5, 'adb_.adb_shot', 's2'),                             # другая сессия — не сосед
              run(20, 'src.deploy', 's1'), {'kind': 'find', 't': 30}]    # не область и не запуск
    table = tool_find_affinity([_tree(tmp_path)], journal=events)
    assert table['journal'] == {frozenset(('jira_', 'http_')): 1}
    assert tool_find_affinity_pair('jira_', 'http_', table) > 0


def test_saturation_caps_at_max(tmp_path):
    events = [{'kind': 'run', 't': i, 'name': ('jira_.a' if i % 2 else 'http_.b'), 'session': 's'}
              for i in range(40)]
    table = tool_find_affinity([_tree(tmp_path)], journal=events)
    assert tool_find_affinity_pair('jira_', 'http_', table) == TOOL_FIND_AFFINITY_MAX


def test_namespace_of_record_and_module():
    assert tool_find_affinity_namespace({'where': 'adb_/adb_input.py'}) == 'adb_'
    assert tool_find_affinity_namespace('logs_.logs_x') == 'logs_'


def test_wraps_maps_project_imports_to_wrapper_modules(tmp_path):
    """Обёртка — импорт из-за корня; импорт своего namespace обёрткой не считается."""
    src = tmp_path / 'proj' / 'src'
    _write(src / 'logs_/logs_.py', 'from opensearch_.opensearch_ import opensearch_count\n'
                                   'from opensearch_ import opensearch_\n')
    _write(src / 'logs_/logs_auth.py', 'from logs_.logs_ import logs_login\nimport os.path\n')
    _wraps.cache_clear()

    found = tool_find_wraps([src])

    assert found[('opensearch_/opensearch_.py', 'opensearch_count')] == 'logs_/logs_.py'
    assert found[('opensearch_/opensearch_.py', '*')] == 'logs_/logs_.py'    # модуль целиком
    assert ('logs_/logs_.py', 'logs_login') not in found                     # своё — не наружу


# ————— подставные —————


def _write(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body), encoding='utf-8')


def _tree(tmp_path):
    base = tmp_path / 'layer'
    _write(base / 'adb_/adb_shot.py', 'from image_.image_diff import image_diff\nimport image_.image_x\n')
    _write(base / 'image_/image_diff.py', 'def image_diff(): pass\n')
    _write(base / 'jira_/jira_x.py', 'import json\n')
    _imports.cache_clear()
    return base
