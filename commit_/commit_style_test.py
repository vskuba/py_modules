"""Тесты `commit_style`: сообщения коммитов против стиля `<модуль>: что и почему`.

Решения о находках — на подставном выводе `git log`/`git ls-files`; последний тест
прогоняет то же через живой локальный git в tmp_path — против настоящих выводов.
"""
import subprocess
from collections import namedtuple

import pytest

from commit_ import commit_style as m

Done = namedtuple('Done', 'returncode stdout stderr')


def _git_out(monkeypatch, subjects, files):
    """Подмена run: log отдаёт первые n subject-ов, ls-files — список путей."""
    def run(argv, capture_output=False, text=False):
        argv = list(argv)
        if 'ls-files' in argv:
            return Done(0, ''.join(p + '\n' for p in files), '')
        assert 'log' in argv, argv
        # модуль зовёт `git log -N`: число берём из аргумента, минус отдельно.
        n = int(next(a[1:] for a in argv if a[1:].isdigit()))
        return Done(0, ''.join(s + '\n' for s in subjects[:n]), '')
    monkeypatch.setattr(m, 'run', run)


def test_good_subject_is_clean(monkeypatch):
    """Модуль-файл в репо, текст длиннее 12 символов — находок нет."""
    _git_out(monkeypatch, ['abc1234 commit_: добавить сверку ветки с мастером'],
             ['commit_/commit_pr.py', 'docs/pr.md'])
    assert m.commit_style_lint(1, 'HEAD', '.') == []


def test_module_can_be_directory_or_file_stem(monkeypatch):
    """Модулем считается и каталог (`docs`), и stem файла (`commit_pr`)."""
    files = ['commit_/commit_pr.py', 'docs/pr.md']
    _git_out(monkeypatch, ['abc1234 docs: дописать раздел про выкладку',
                           'def5678 commit_pr: собрать сверку файлов'], files)
    assert m.commit_style_lint(2, 'HEAD', '.') == []


def test_subject_without_format(monkeypatch):
    """Нет `<модуль>: ` — находка «нет формата», subject обрезан до 70 символов."""
    subject = 'merge branch main ' + 'x' * 80
    _git_out(monkeypatch, [f'dead111 {subject}'], [])
    assert m.commit_style_lint(1, 'HEAD', '.') == [
        {'ref': 'dead111', 'subject': subject[:70],
         'why': 'нет формата `<модуль>: <что и почему>`'}]


def test_unknown_module_flagged(monkeypatch):
    """Префикс есть, такого модуля в репозитории нет — «модуля нет в репозитории»."""
    _git_out(monkeypatch, ['aa1122 ghost_: текстовая часть достаточная'],
             ['commit_/commit_pr.py'])
    found = m.commit_style_lint(1, 'HEAD', '.')
    assert [f['why'] for f in found] == ['модуля `ghost_` нет в репозитории']


def test_stop_word_and_thin_body(monkeypatch):
    """«fix» — пустой stop-лист, коротыш ниже 12 символов — обе находки про «без что и почему»."""
    _git_out(monkeypatch, ['bb2233 commit_: Fix', 'cc3344 commit_: коротко'],
             ['commit_/commit_pr.py'])
    found = m.commit_style_lint(2, 'HEAD', '.')
    assert [f['ref'] for f in found] == ['bb2233', 'cc3344']
    assert {f['why'] for f in found} == {'subject без «что и почему»'}


def test_two_flags_on_one_commit(monkeypatch):
    """Модуля нет и subject пустой — две независимые находки на один коммит."""
    _git_out(monkeypatch, ['dd4455 ghost_: fix'], ['commit_/commit_pr.py'])
    found = m.commit_style_lint(1, 'HEAD', '.')
    assert [f['why'] for f in found] == ['модуля `ghost_` нет в репозитории',
                                         'subject без «что и почему»']


def test_only_n_last_subjects_checked(monkeypatch):
    """n ограничивает окно истории: плохой старый коммит мимо n не всплывает."""
    _git_out(monkeypatch, ['ee5566 commit_: свежая правка по стилю',
                           'ff6677 wip'], ['commit_/commit_pr.py'])
    assert [f['ref'] for f in m.commit_style_lint(1, 'HEAD', '.')] == []
    assert [f['ref'] for f in m.commit_style_lint(2, 'HEAD', '.')] == ['ff6677']


def test_real_repo_history(tmp_path):
    """Живой git: Good по стилю чист, «wip» — находка «нет формата»."""
    repo = tmp_path / 'r'
    repo.mkdir()

    def git(*argv):
        got = subprocess.run(['git', '-C', str(repo), *argv],
                             capture_output=True, text=True)
        assert got.returncode == 0, got.stderr
    git('init', '-q', '-b', 'main')
    git('config', 'user.email', 't@t')
    git('config', 'user.name', 't')
    (repo / 'tool_x.py').write_text('x = 1\n')
    git('add', '-A')
    git('commit', '-qm', 'tool_x: добавить кэш разбора значений')
    (repo / 'tool_y.py').write_text('y = 2\n')
    git('add', '-A')
    git('commit', '-qm', 'wip')

    # log newest-first: свежий «wip» виден и при n=1, при n=2 он одна находка,
    # чистый «tool_x: ...» ничего не добавляет.
    assert [f['subject'] for f in m.commit_style_lint(1, 'HEAD', str(repo))] == ['wip']
    found = m.commit_style_lint(2, 'HEAD', str(repo))
    assert [(f['subject'], f['why']) for f in found] == \
        [('wip', 'нет формата `<модуль>: <что и почему>`')]
