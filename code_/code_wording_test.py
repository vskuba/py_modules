"""Тесты `code_wording`: где про имя ещё сказано словами — офлайн, на фикстурах.

git подставной: имена из уезжающего диффа собираются из заранее заготовленных
diff-ов, живой репозиторий не трогается. Проверяется разбор прозы (докстринг,
комментарий, `.md`) и то, что код строки в выдачу не попадает.
"""
import textwrap

import code_.code_wording as wording_mod
from code_.code_wording import _prose, _python_prose, _short, code_wording

# ————— разбор прозы по местам —————

def test_code_wording_kinds_by_place(tmp_path):
    """Одно имя живёт в доке, докстринге и комментарии; код строки в выдаче нет."""
    _tree(tmp_path)
    got = code_wording(('send_every',), tmp_path)
    assert sorted((row['kind'], row['where'].split(':')[0]) for row in got) == [
        ('док', 'docs.md'),
        ('докстринг', 'pkg/mod.py'),
        ('докстринг', 'pkg/mod.py'),
        ('комментарий', 'pkg/mod.py'),
    ]
    # строка `send_every = 60` — код, им занимается code_impact, сюда она не попадает.
    assert not any('send_every = 60' in row['text'] for row in got)


def test_code_wording_where_carries_line_of_prose(tmp_path):
    """`where` — файл от корня и строка самой прозы, а не первого упоминания имени."""
    _tree(tmp_path)
    [row] = [one for one in code_wording(('pool_share',), tmp_path)
             if one['kind'] == 'комментарий']
    assert row['where'] == 'pkg/mod.py:6'
    assert 'pool_share' in row['text']


def test_code_wording_comment_after_code_counts(tmp_path):
    """Хвост строки после `#` — комментарий: имя в нём находим, даже если код цел."""
    (tmp_path / 'pkg').mkdir()
    (tmp_path / 'pkg' / 'mod.py').write_text('send_every = 60  # был send_every часовой\n',
                                             encoding='utf-8')
    got = code_wording(('send_every',), tmp_path)
    assert [(row['kind'], row['where']) for row in got] == [('комментарий', 'pkg/mod.py:1')]


def test_code_wording_skips_foreign_dirs_and_other_ext(tmp_path):
    """.venv не обходим, `.txt` — не проза проекта: имя оттуда не приезжает."""
    (tmp_path / '.venv' / 'lib').mkdir(parents=True)
    (tmp_path / '.venv' / 'lib' / 'x.py').write_text('# про send_every\n', encoding='utf-8')
    (tmp_path / 'note.txt').write_text('send_every\n', encoding='utf-8')
    assert code_wording(('send_every',), tmp_path) == []


def test_code_wording_text_is_whole_stripped_line(tmp_path):
    """`text` — вся строка прозы, обрезанная по краям; пустых имён — пустой ответ."""
    (tmp_path / 'doc.md').write_text('   про pool_share и срок pool_share_ttl   \n',
                                     encoding='utf-8')
    [row] = code_wording(('pool_share',), tmp_path)
    assert row['text'] == 'про pool_share и срок pool_share_ttl'
    assert code_wording(('nothing_here',), tmp_path) == []


def test_code_wording_long_line_cut_at_140(tmp_path):
    """Длинная строка прозы режется до 140 символов — выдача не раздувается."""
    (tmp_path / 'doc.md').write_text('pool_share ' + 'y' * 300 + '\n', encoding='utf-8')
    [row] = code_wording(('pool_share',), tmp_path)
    assert len(row['text']) == 140


# ————— имена из уезжающего диффа (git подставной) —————

def test_code_wording_names_from_diff_when_not_named(tmp_path, monkeypatch):
    """Имена не назвали — берём из диффа: прозу ищем по ним, а git зовём не мы."""
    monkeypatch.setattr(wording_mod, 'code_wording_changed',
                        lambda root, base: {'send_every'})
    (tmp_path / 'doc.md').write_text('про send_every\n', encoding='utf-8')
    assert [row['name'] for row in code_wording(root=tmp_path)] == ['send_every']
    monkeypatch.setattr(wording_mod, 'code_wording_changed', lambda root, base: set())
    assert code_wording(root=tmp_path) == []


def test_code_wording_changed_parses_three_diff_views(monkeypatch):
    """Собираем snake_case из трёх диффов; заголовки файлов и хунок — не строки кода."""
    calls = _fake_git(monkeypatch, {
        'origin/master...HEAD': '+++ b/pkg/mod.py\n--- a/pkg/mod.py\n@@ -1,4 +1,5 @@\n'
                                '+send_every = 60\n-cache_key = 1\n ab_cd = 2\n',
    })
    assert wording_mod.code_wording_changed(root='x', base='origin/master') == \
        {'send_every', 'cache_key', 'ab_cd'}
    assert [call[-1] for call in calls] == ['origin/master...HEAD', 'HEAD', '--cached']


def test_code_wording_changed_filters_short_and_plain(monkeypatch):
    """Короче пяти букв и слова без подчёркивания — не предмет: их в прозе не ищем."""
    _fake_git(monkeypatch, {'--cached': '+a_b = 1\n+x_cd = 2\n+cache = 3\n+pool_ttl = 4\n'})
    assert wording_mod.code_wording_changed() == {'pool_ttl'}


def test_code_wording_changed_survives_failing_git(monkeypatch):
    """Нет базы (бортовая ветка) — команда падает: пропускаем её, пустой ответ, не исключение."""
    _fake_git(monkeypatch, {})
    assert wording_mod.code_wording_changed() == set()


# ————— детали разбора —————

def test_prose_kind_by_input():
    """`.md` — проза вся строка; строка докстринга — докстринг; хвост после `#` — комментарий."""
    assert _prose('любой текст строки', None, 1) == ('любой текст строки', 'док')
    assert _prose('тело докстринга', {7: 'докстринг'}, 7) == ('тело докстринга', 'докстринг')
    assert _prose('x = 1  # note pool_share', {}, 3) == (' note pool_share', 'комментарий')
    assert _prose('x = send_every', {}, 3) == ('', '')


def test_python_prose_marks_docstring_lines(tmp_path):
    """Каждая строка докстринга (модуля, класса, функции) помечена; сломанный файл — пусто."""
    path = tmp_path / 'mod.py'
    path.write_text(textwrap.dedent('''
        """Модуль.

        Продолжение.
        """

        class C:
            """Класс."""

        def f():
            """Функция."""
            return 1
    '''), encoding='utf-8')
    spans = _python_prose(path)
    assert all(value == 'докстринг' for value in spans.values())
    assert spans.get(2) and spans.get(4) and spans.get(8) and spans.get(11)
    assert 1 not in spans and 6 not in spans and 12 not in spans
    assert spans.get(5, 'докстринг') == 'докстринг'   # закрытие кавычек тоже проза

    broken = tmp_path / 'bad.py'
    broken.write_text('def (:\n', encoding='utf-8')
    assert _python_prose(broken) == {}


def test_short_stays_whole_outside_root(tmp_path):
    """Файл вне корня не выразить коротко: путь остаётся как есть, без срыва в исключение."""
    assert _short(tmp_path, tmp_path / 'a' / 'b.md') == 'a/b.md'
    far = tmp_path.parent.parent / 'elsewhere' / 'x.md'
    assert _short(tmp_path, far) == str(far)


# ————— детали —————

def _tree(tmp_path):
    """Проект-образец: py с докстрингами, комментарием и кодом + док; имена в прозе и в коде."""
    (tmp_path / 'pkg').mkdir()
    (tmp_path / 'pkg' / 'mod.py').write_text(textwrap.dedent('''
        """Модуль про send_every и pool_share."""

        def task_run():
            """Зовёт send_every по таймеру."""
            # общий замок на три пула: send_every и pool_share
            send_every = 60
            return send_every
    '''), encoding='utf-8')
    (tmp_path / 'docs.md').write_text('Про send_every сказано тут, про pool_share тоже.\n',
                                      encoding='utf-8')


def _fake_git(monkeypatch, outputs):
    """git-подделка: `outputs` по ключу сравнения; всё остальное — команда падает (rc 128)."""
    calls = []

    class FakeSubprocess:
        @staticmethod
        def run(args, **kw):
            calls.append(args)
            out = outputs.get(args[-1])
            result = type('R', (), {'returncode': 0 if out is not None else 128,
                                    'stdout': out or ''})()
            return result

    monkeypatch.setattr(wording_mod, 'subprocess', FakeSubprocess)
    return calls
