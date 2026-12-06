"""Тесты `claude_session_transcript`: поиск транскрипта и слаг-сличение — офлайн, в tmp_path.

Корень транскриптов и список домашних папок подменены на tmp-деревья: настоящий
`~/.claude/projects` и диск пользователя не читаются вовсе. Проверяется разметка пути —
слаг cwd, обход остальных проектов, сличение слага папки транскрипта со слагами папок.
"""
import re

from claude_.session import claude_session_transcript as tr


def _slug(path: str) -> str:
    """Слаг пути: всё, кроме латиницы и цифр, — `-`. Правило зафиксировано здесь же."""
    return re.sub(r'[^A-Za-z0-9]', '-', str(path))


def _projects(tmp_path, monkeypatch):
    """Поддельный `~/.claude/projects`: константа указывает в tmp, HOME не трогается."""
    root = tmp_path / 'projects'
    root.mkdir()
    monkeypatch.setattr(tr, 'CLAUDE_SESSION_TRANSCRIPT_ROOT', str(root))
    return root


def _transcript(root, folder_name, session_id='s-1'):
    """Папка транскрипта `<folder_name>/<session_id>.jsonl` внутри корня."""
    folder = root / folder_name
    folder.mkdir(parents=True)
    path = folder / f'{session_id}.jsonl'
    path.write_text('{}\n')
    return path


def _homes(tmp_path, monkeypatch, *patterns):
    """Поддельные корни проектов вместо `~/PycharmProjects/*` и прочих."""
    monkeypatch.setattr(tr, 'CLAUDE_SESSION_TRANSCRIPT_HOMES', patterns)
    homes = tmp_path / 'homes'
    homes.mkdir()
    return homes


# ————— путь к транскрипту —————

def test_path_guesses_by_cwd_slug(tmp_path, monkeypatch):
    """cwd задан — транскрипт берётся из папки-слага этого пути, без обхода всех проектов."""
    root = _projects(tmp_path, monkeypatch)
    path = _transcript(root, '-w-My-proj-v2')
    assert tr.claude_session_transcript_path('s-1', cwd='/w/My_proj.v2') == str(path)


def test_path_falls_back_to_scan_when_guess_misses(tmp_path, monkeypatch):
    """cwd не угадал папку — обход всех проектов находит транскрипт по одному sessionId."""
    root = _projects(tmp_path, monkeypatch)
    path = _transcript(root, '-other-place')
    assert tr.claude_session_transcript_path('s-1', cwd='/w/elsewhere') == str(path)


def test_path_without_cwd_scans_projects(tmp_path, monkeypatch):
    """Без cwd — единственный вход это glob по всем проектам; найден — его путь."""
    root = _projects(tmp_path, monkeypatch)
    path = _transcript(root, '-home-user-repo')
    assert tr.claude_session_transcript_path('s-1') == str(path)


def test_path_empty_when_session_absent(tmp_path, monkeypatch):
    """Ни угадать, ни найти нечего — пусто, а не выдуманный путь."""
    _projects(tmp_path, monkeypatch)
    assert tr.claude_session_transcript_path('s-1', cwd='/w/repo') == ''
    assert tr.claude_session_transcript_path('s-1') == ''


def test_path_does_not_match_other_session(tmp_path, monkeypatch):
    """В верной папке лежит чужая сессия — своей нет, и чужой путь не отдаём."""
    root = _projects(tmp_path, monkeypatch)
    _transcript(root, '-w-repo', session_id='other')
    assert tr.claude_session_transcript_path('s-1', cwd='/w/repo') == ''
    assert tr.claude_session_transcript_path('s-1') == ''


# ————— папка проекта по транскрипту —————

def test_cwd_found_by_folder_slug(tmp_path, monkeypatch):
    """Слаг папки транскрипта равен слагу реальной папки проекта — её и возвращаем."""
    root = _projects(tmp_path, monkeypatch)
    homes = _homes(tmp_path, monkeypatch, str(tmp_path / 'homes' / '*'))
    project = homes / 'my.proj'
    project.mkdir()
    _transcript(root, _slug(project))
    assert tr.claude_session_transcript_cwd('s-1') == str(project)


def test_cwd_scans_every_home_pattern(tmp_path, monkeypatch):
    """Проект под вторым шаблоном поиска — обход доходит и до него."""
    root = _projects(tmp_path, monkeypatch)
    homes = _homes(tmp_path, monkeypatch,
                   str(tmp_path / 'nowhere' / '*'), str(tmp_path / 'homes' / '*'))
    (tmp_path / 'nowhere').mkdir()
    project = homes / 'repo'
    project.mkdir()
    _transcript(root, _slug(project))
    assert tr.claude_session_transcript_cwd('s-1') == str(project)


def test_cwd_empty_when_no_folder_matches_slug(tmp_path, monkeypatch):
    """Транскрипт есть, настоящей папки с таким слагом нет — пусто: слаг обратно не разворачивается."""
    root = _projects(tmp_path, monkeypatch)
    _homes(tmp_path, monkeypatch, str(tmp_path / 'homes' / '*'))
    _transcript(root, '-some-deleted-folder')
    assert tr.claude_session_transcript_cwd('s-1') == ''


def test_cwd_skips_non_folder_candidates(tmp_path, monkeypatch):
    """Под слаг подходит файл, а не папка проекта — он не ответ, ищем дальше."""
    root = _projects(tmp_path, monkeypatch)
    homes = _homes(tmp_path, monkeypatch, str(tmp_path / 'homes' / '*'))
    impostor = homes / 'proj'
    impostor.write_text('')  # файл с тем же слагом, что у папки транскрипта
    _transcript(root, _slug(impostor))
    assert tr.claude_session_transcript_cwd('s-1') == ''


def test_cwd_empty_without_transcript(tmp_path, monkeypatch):
    """Транскрипта нет вовсе — спрашивать некого, папки нет."""
    _projects(tmp_path, monkeypatch)
    _homes(tmp_path, monkeypatch, str(tmp_path / 'homes' / '*'))
    assert tr.claude_session_transcript_cwd('s-1') == ''
