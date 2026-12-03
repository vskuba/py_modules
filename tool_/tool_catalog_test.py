"""Тесты `tool_catalog`: метка `[CLI]` считается по функции, а не по модулю.

Фикстуры — временные деревья; живой репозиторий затрагивается одним контрактным
тестом: он держит формулировку дефекта, из-за которого метка и переделана.
"""
import textwrap
from pathlib import Path

import pytest

from tool_.tool_catalog import (TOOL_CATALOG_SUBS_SHOWN, tool_catalog,
                                tool_catalog_cli_mark, tool_catalog_subcommand)

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def layer(tmp_path):
    """Поддельный общий слой: модуль с CLI, модуль с пустым main-блоком, модуль без CLI."""
    base = tmp_path / 'pym'
    _write(base / 'ns_/ns_cli.py', '''
        """Модуль с CLI: команда `work` доезжает до функции, `dispatched` — только именем."""
        import argparse
        import sys

        def ns_cli_doing(x):
            """Что-то делает — до неё доезжает команда `work`."""
            return _ns_helper(x)

        def ns_cli_dispatched(x):
            """Команда названа как функция — диспетчер собран на лету, обход вызова не видит."""
            return x

        def ns_cli_skipped(x):
            """CLI-команды её не зовут вовсе."""
            return x

        def _ns_helper(x):
            return x

        def _ns_main(argv):
            commands = {'work': ns_cli_doing, 'dispatched': globals()['ns_cli_' + argv[0]]}
            return commands[argv[0]](1)

        if __name__ == '__main__':
            parser = argparse.ArgumentParser()
            sub = parser.add_subparsers(dest='cmd')
            sub.add_parser('work')
            sub.add_parser('dispatched')
            args = parser.parse_args()
            print(_ns_main([args.cmd]))
    ''')
    _write(base / 'ns_/ns_plain.py', '''
        """Модуль с main-блоком, который функций не вызывает."""

        def ns_plain_run():
            """Из main-блока не вызывается."""

        if __name__ == '__main__':
            print('привет')
    ''')
    _write(base / 'other_/other_doc.py', '''
        """Модуль, где `__main__` встречается только в тексте документации.

        Старая метка реагировала на подстроку `__main__` в исходнике и помечала
        всё в файле — здесь она обязана остаться пустой.
        """

        def other_doc_check():
            """Проверка."""
    ''')
    _write(base / 'odd_/odd_flipped.py', '''
        def odd_flipped_go():
            """Доезжается через сторож с обратным порядком операндов."""

        if '__main__' == __name__:
            odd_flipped_go()
    ''')
    return base


def _by_name(root):
    return {r['name']: r for r in tool_catalog(root) if r['kind'] == 'func'}


def test_cli_mark_only_for_reachable_or_named(layer):
    """`__main__` в модуле больше не метит все его функции: только доезжаемые и названные."""
    got = _by_name(layer)
    assert got['ns_cli_doing']['cli'] is True          # граф вызовов из main-блока
    assert got['ns_cli_dispatched']['cli'] is True     # имя совпало с подкомандой
    assert got['ns_cli_skipped']['cli'] is False       # мёртвая для CLI функция
    assert got['ns_plain_run']['cli'] is False         # main-блок есть, вызовов нет
    assert got['other_doc_check']['cli'] is False      # `__main__` только в докстринге


def test_guard_recognised_in_either_operand_order(layer):
    """`if '__main__' == __name__:` — тот же сторож, что и наоборот."""
    assert _by_name(layer)['odd_flipped_go']['cli'] is True


def test_subs_are_declared_vocabulary(layer):
    """`subs` — литералы `add_parser` модуля, отсортированные; у чужих модулей — пусто."""
    got = _by_name(layer)
    assert got['ns_cli_doing']['subs'] == ('dispatched', 'work')
    assert got['ns_plain_run']['subs'] == ()


def test_repo_cli_marker_is_per_function():
    """Живой репозиторий, тот самый дефект: `issue-create` в CLI нет, `issue-text` — есть."""
    got = {r['name']: r for r in tool_catalog(REPO)
           if r['kind'] == 'func' and r['where'] == 'jira_/jira_api.py'}
    assert got['jira_api_issue_create']['cli'] is False
    assert got['jira_api_issue_describe']['cli'] is False
    assert got['jira_api_issue_text']['cli'] is True
    assert 'issue-text' in got['jira_api_issue_text']['subs']


def test_subcommand_maps_function_name_to_command():
    """Имя функции → команда: с префиксом модуля, без него, с дефисом и подчёркиванием."""
    subs = ('issue', 'issue-text')
    assert tool_catalog_subcommand('jira_/jira_api.py', 'jira_api_issue_text', subs) == 'issue-text'
    assert tool_catalog_subcommand('jira_/jira_api.py', 'jira_api_issue_text', ('issue_text',)) == 'issue_text'
    assert tool_catalog_subcommand('code_/code_check.py', 'check', ('check',)) == 'check'
    assert tool_catalog_subcommand('font_/font_.py', 'font_info', ('fit', 'info')) == 'info'
    assert tool_catalog_subcommand('jira_/jira_api.py', 'jira_api_issue_branches', ('branches',)) == ''


def test_cli_mark_names_own_command_else_vocabulary():
    """Печать метки: своё имя команды, просто `[CLI]`, либо словарь модуля с усечением."""
    subs = ('comment', 'issue', 'issue-text', 'prod-pushed')
    off = {'cli': False, 'subs': subs, 'where': 'jira_/jira_api.py', 'name': 'jira_api_issue_move'}
    assert tool_catalog_cli_mark(off) == ''

    plain = {'cli': True, 'subs': (), 'where': 'x_/x_run.py', 'name': 'x_run'}
    assert tool_catalog_cli_mark(plain) == '  [CLI]'

    own = {'cli': True, 'subs': subs, 'where': 'jira_/jira_api.py', 'name': 'jira_api_issue_text'}
    assert tool_catalog_cli_mark(own) == '  [CLI: issue-text]'

    wide = tuple(f's{i}' for i in range(TOOL_CATALOG_SUBS_SHOWN + 2))
    helper = {'cli': True, 'subs': wide, 'where': 'p_/p_mod.py', 'name': 'p_mod_go'}
    assert tool_catalog_cli_mark(helper) == \
        '  [CLI: ' + ', '.join(wide[:TOOL_CATALOG_SUBS_SHOWN]) + f' +2]'


def _write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body).lstrip(), encoding='utf-8')
