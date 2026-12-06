"""Тесты `file_walk`: обход дерева без служебных веток — всё в tmp_path.

Дерево строится руками: свои файлы, `node_modules` на двух уровнях, `.venv`,
`.hidden`, `build`, симлинк на чужую папку. Проверяется именно обрезка веток
на входе в каталог, а не фильтр после обхода, и обещания из докстринга:
точки режутся всегда, корень с точкой — не в счёт, симлинки не разворачиваются.
"""
import os
import subprocess
import sys
from pathlib import Path

from file_.file_walk import file_walk

REPO = Path(__file__).resolve().parents[1]


def _tree(tmp_path):
    """Дерево вида: a.py, notes.md, pkg/{b.py, sub/c.py} плюс служебные ветки."""
    tree = tmp_path / 'tree'
    files = {'a.py': 'x', 'notes.md': 'x', 'pkg/b.py': 'x', 'pkg/sub/c.py': 'x',
             'txts/d.txt': 'x', 'node_modules/x.py': 'x', 'pkg/node_modules/y.py': 'x',
             '.venv/lib/z.py': 'x', '.git/hooks/h.py': 'x', '.hidden/p.py': 'x',
             'build/out.py': 'x', 'venv/lib/r.py': 'x', '__pycache__/q.pyc': 'x',
             '.env': 'SECRET=1'}
    for name in files:
        p = tree / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(files[name], encoding='utf-8')
    return tree


def test_file_walk_skips_service_dirs_at_every_depth(tmp_path):
    """`node_modules` не обойдется ни в корне, ни внутри пакета; как и `.venv`, `.git`, `build`."""
    tree = _tree(tmp_path)
    assert file_walk(tree, ('.py',)) == [tree / 'a.py', tree / 'pkg/b.py',
                                         tree / 'pkg/sub/c.py']


def test_file_walk_no_suffixes_returns_only_regular_files(tmp_path):
    """Без фильтра по расширению — все файлы кроме служебных веток: и .md, и .txt."""
    tree = _tree(tmp_path)
    found = set(file_walk(tree))
    assert {tree / 'a.py', tree / 'notes.md', tree / 'txts/d.txt'} <= found
    assert not [p for p in found if 'node_modules' in p.parts or '.venv' in p.parts
                or '.hidden' in p.parts or 'build' in p.parts
                or '__pycache__' in p.parts or '.git' in p.parts]


def test_file_walk_hidden_dirs_pruned_even_with_custom_skip(tmp_path):
    """Каталоги с точки не обходятся никогда — даже когда свой skip пустой."""
    tree = _tree(tmp_path)
    found = set(file_walk(tree, ('.py',), skip=()))
    assert tree / 'node_modules/x.py' in found      # список заменен — ветка обошлась
    assert tree / '.hidden/p.py' not in found        # а точка режется и без списка


def test_file_walk_custom_skip_replaces_defaults(tmp_path):
    """Свой skip — свой список: `build` срезан, а `venv` и `__pycache__` обошлись."""
    tree = _tree(tmp_path)
    found = set(file_walk(tree, ('.py', '.pyc'), skip=('build',)))
    assert tree / 'venv/lib/r.py' in found and tree / '__pycache__/q.pyc' in found
    assert tree / 'build/out.py' not in found


def test_file_walk_hidden_files_are_included(tmp_path):
    """Точка отсекает каталоги, а не файлы: `.env` в выдаче есть."""
    tree = _tree(tmp_path)
    assert tree / '.env' in set(file_walk(tree))


def test_file_walk_file_on_input_returns_itself(tmp_path):
    """Файл на входе — [он сам]; несовпадение расширения — пустой список."""
    tree = _tree(tmp_path)
    assert file_walk(tree / 'a.py', ('.py',)) == [tree / 'a.py']
    assert file_walk(tree / 'a.py', ('.md',)) == []
    assert file_walk(tree / 'notes.md') == [tree / 'notes.md']


def test_file_walk_missing_root_is_empty(tmp_path):
    """Корня нет — пустой список, без исключения: обход чужого пути молчит."""
    assert file_walk(tmp_path / 'nowhere') == []


def test_file_walk_dot_named_root_is_walked(tmp_path):
    """Сам корень с точкой — не служебная ветка: его содержимое находится."""
    root = tmp_path / '.repo'
    (root / 'x.py').parent.mkdir(parents=True)
    (root / 'x.py').write_text('x', encoding='utf-8')
    assert file_walk(root, ('.py',)) == [root / 'x.py']


def test_file_walk_symlinked_dir_not_followed(tmp_path):
    """Симлинк на каталог не разворачивается: иначе общее дерево обошлось бы дважды."""
    tree = _tree(tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'e.py').write_text('x', encoding='utf-8')
    os.symlink(str(outside), str(tree / 'link'))
    found = set(file_walk(tree, ('.py',)))
    assert outside / 'e.py' not in found
    assert len(found) == 3


def test_file_walk_result_is_sorted(tmp_path):
    """Порядок устойчив между запусками: выдача отсортирована, совпадение точное."""
    tree = _tree(tmp_path)
    found = file_walk(tree, ('.md', '.txt'))
    assert found == sorted(found) == [tree / 'notes.md', tree / 'txts/d.txt']


def test_file_walk_cli_counts_without_service_dirs(tmp_path):
    """Дым CLI: `--count` считает только свои файлы, выходит нулем."""
    tree = _tree(tmp_path)
    proc = subprocess.run(
        [sys.executable, '-m', 'file_.file_walk', str(tree), '--suffix', '.py', '--count'],
        cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == '3'
