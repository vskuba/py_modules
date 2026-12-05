"""Проверки `code_twin`: одно дело в нескольких местах, норма имён, порог размера."""
import textwrap

import pytest

from code_.code_twin import code_twin, code_twin_format


def test_renamed_and_retexted_bodies_group(tmp_path):
    _file(tmp_path, 't.py', '''
        def send_one(client):
            ready = check(client)
            flag = ready.ok
            log('one')
            store(client, flag)
            return post(client, flag)


        def send_two(agent):
            done = check(agent)
            mark = done.ok
            log('two')
            store(agent, mark)
            return post(agent, mark)
    ''')

    groups = code_twin(tmp_path)

    assert [[one['name'] for one in group] for group in groups] == [['send_one', 'send_two']]


def test_async_and_sync_same_body_group(tmp_path):
    _file(tmp_path, 't.py', '''
        def pull_one(client):
            ready = check(client)
            flag = ready.ok
            log('one')
            store(client, flag)
            return post(client, flag)


        async def pull_two(agent):
            done = check(agent)
            mark = done.ok
            log('two')
            store(agent, mark)
            return post(agent, mark)
    ''')

    groups = code_twin(tmp_path)

    # отпечаток — только тело: обёртка `async` дела не меняет.
    assert [[one['name'] for one in group] for group in groups] == [['pull_one', 'pull_two']]


def test_structural_difference_not_grouped(tmp_path):
    _file(tmp_path, 't.py', '''
        def like_one(client):
            ready = check(client)
            flag = ready.ok
            log('one')
            store(client, flag)
            return post(client, flag)


        def unlike_two(client):
            ready = check(client)
            flag = ready.ok
            log('one')
            store(flag, client)
            return post(client, flag)
    ''')

    assert code_twin(tmp_path) == []


def test_docstrings_do_not_split_twins(tmp_path):
    _file(tmp_path, 't.py', '''
        def doc_one(client):
            """Про первое."""
            ready = check(client)
            flag = ready.ok
            note = log('x')
            draft = post(client, flag, note)
            return draft


        def doc_two(agent):
            """Про второе, совсем другими словами."""
            done = check(agent)
            mark = done.ok
            note = log('x')
            draft = post(agent, mark, note)
            return draft
    ''')

    groups = code_twin(tmp_path)

    assert [[one['name'] for one in group] for group in groups] == [['doc_one', 'doc_two']]


def test_min_nodes_threshold_gates_size(tmp_path):
    _file(tmp_path, 't.py', '''
        def tiny_one(a):
            return a + 1


        def tiny_two(b):
            return b + 2
    ''')

    assert code_twin(tmp_path) == []
    # разные числа — тоже константы: таблица одна, имена нормализуются, тела совпадают.
    assert [[one['name'] for one in group] for group in code_twin(tmp_path, min_nodes=1)] == \
        [['tiny_one', 'tiny_two']]


def test_group_lists_files_and_lines(tmp_path):
    _file(tmp_path, 'one.py', '''
        def same_here(client):
            ready = check(client)
            flag = ready.ok
            log('x')
            store(client, flag)
            return post(client, flag)
    ''')
    _file(tmp_path, 'two.py', '''
        def same_there(agent):
            done = check(agent)
            mark = done.ok
            log('x')
            store(agent, mark)
            return post(agent, mark)
    ''')

    groups = code_twin(tmp_path)

    assert groups == [[
        {'file': str(tmp_path / 'one.py'), 'line': 1, 'name': 'same_here'},
        {'file': str(tmp_path / 'two.py'), 'line': 1, 'name': 'same_there'}]]


def test_broken_file_skipped_others_still_grouped(tmp_path):
    (tmp_path / 'broken.py').write_text('def (:\n', encoding='utf-8')
    _file(tmp_path, 'good.py', '''
        def twin_a(client):
            ready = check(client)
            flag = ready.ok
            log('x')
            store(client, flag)
            return post(client, flag)


        def twin_b(agent):
            done = check(agent)
            mark = done.ok
            log('x')
            store(agent, mark)
            return post(agent, mark)
    ''')

    groups = code_twin(tmp_path)

    assert [[one['name'] for one in group] for group in groups] == [['twin_a', 'twin_b']]


def test_missing_path_raises(tmp_path):
    with pytest.raises(RuntimeError, match='нет такого пути'):
        code_twin(tmp_path / 'nope')


def test_format_names_candidates_and_counts_them():
    assert code_twin_format([]) == 'тел, совпавших деревом, нет'

    report = code_twin_format([[{'file': '/x/a.py', 'line': 4, 'name': 'dup'}]])

    assert 'кандидат 1' in report
    assert 'dup (стр. 4) — /x/a.py' in report
    assert 'групп: 1' in report


# ── детали реализации ──

def _file(root, name: str, code: str) -> None:
    (root / name).write_text(textwrap.dedent(code).lstrip(), encoding='utf-8')
