"""Тесты `adb_file`: разбор toybox `ls -l`, выбор свежего файла, push/pull — без устройства.

`adb` не зовётся: вывод `ls` и результат `push`/`pull` подставные, локальные файлы
— из `tmp_path`. Проверяется то, что в этом модуле и есть логика: регулярка разбора
строки каталога, отличие файла от каталога и «свежий» от «старого».
"""
import subprocess
import sys
from pathlib import Path

import pytest

import adb_.adb_file as file_mod
from adb_.adb_file import adb_file_latest, adb_file_ls, adb_file_pull, adb_file_push

REPO = Path(__file__).resolve().parents[1]

# Реальный вывод toybox `ls -l`: права, ссылки, владелец, группа, размер,
# дата [время], имя — у старых файлов времени нет.
LISTING = """total 1024
-rw-rw---- 1 u0_a152 media_rw 15234 2026-12-05 11:22 eVOD_20261205.pdf
drwxrwx--x 2 u0_a152 media_rw 4096 2026-11-01 Download
-rw-rw---- 1 shell ext_data_rw 12 2024-05-05 old name with spaces.txt
lrwxrwxrwx 1 root root 12 2026-12-01 09:00 latest -> /sdcard/Download/eVOD_20261205.pdf
""".strip()


# ————— разбор каталога —————

def test_adb_file_ls_parses_toybox_listing(monkeypatch):
    """Строка `ls -l` становится словарём; `total` и прочий мусор — не файл."""
    _fake_ls(monkeypatch, LISTING)
    assert adb_file_ls('/sdcard/Download') == [
        {'name': 'eVOD_20261205.pdf', 'size': 15234, 'mtime': '2026-12-05 11:22', 'dir': False},
        {'name': 'Download', 'size': 4096, 'mtime': '2026-11-01', 'dir': True},
        {'name': 'old name with spaces.txt', 'size': 12, 'mtime': '2024-05-05', 'dir': False},
        {'name': 'latest -> /sdcard/Download/eVOD_20261205.pdf', 'size': 12,
         'mtime': '2026-12-01 09:00', 'dir': False},
    ]


def test_adb_file_ls_pattern_filters_by_name(monkeypatch):
    """Фильтр — shell-маска по имени, и он не влияет на разбор остальных строк."""
    _fake_ls(monkeypatch, LISTING)
    assert [r['name'] for r in adb_file_ls('/sdcard/Download', '*.pdf')] == \
        ['eVOD_20261205.pdf', 'latest -> /sdcard/Download/eVOD_20261205.pdf']


def test_adb_file_ls_names_missing_dir(monkeypatch):
    """Каталога нет — `RuntimeError` с путём, а не пустой список «всё чисто»."""
    _fake_ls(monkeypatch, "ls: '/sdcard/Nope': No such file or directory")
    with pytest.raises(RuntimeError, match='/sdcard/Nope'):
        adb_file_ls('/sdcard/Nope')


def test_adb_file_ls_unparsable_listing_is_empty(monkeypatch):
    """Непонятный вывод — пустой список: молча выдумывать файлы regex не заставляют."""
    _fake_ls(monkeypatch, '')
    assert adb_file_ls('/sdcard/Download') == []


# ————— свежий файл —————

def test_adb_file_latest_ignores_directories(monkeypatch):
    """Каталог свежее всех файлов — это не файл: скачивание в него не считают."""
    _fake_ls(monkeypatch, LISTING)
    assert adb_file_latest('/sdcard/Download')['name'] == 'eVOD_20261205.pdf'


def test_adb_file_latest_sorts_by_time_not_by_listing_order(monkeypatch):
    """`ls -l` не отсортирован по времени — берут самое свежее, а не последнее."""
    _fake_ls(monkeypatch, """-rw-rw---- 1 u0_a152 media_rw 10 2026-12-05 09:00 a.pdf
-rw-rw---- 1 u0_a152 media_rw 10 2026-12-05 11:22 c.pdf
-rw-rw---- 1 u0_a152 media_rw 10 2026-01-02 23:59 b.pdf""")
    assert adb_file_latest('/sdcard/Download')['name'] == 'c.pdf'


def test_adb_file_latest_minutes_beat_date_only(monkeypatch):
    """У старых файлов даты без времени — сравнение строк не путает их местами."""
    _fake_ls(monkeypatch, """-rw-rw---- 1 u0_a152 media_rw 10 2026-12-05 00:01 today.pdf
-rw-rw---- 1 u0_a152 media_rw 10 2026-12-04 old.pdf""")
    assert adb_file_latest('/sdcard/Download')['name'] == 'today.pdf'


def test_adb_file_latest_of_only_dirs_is_no_download(monkeypatch):
    """В каталоге одни каталоги — это «ничего не скачалось», а не свежий файл."""
    _fake_ls(monkeypatch, 'drwxrwx--x 2 u0_a152 media_rw 4096 2026-11-01 Download')
    with pytest.raises(RuntimeError, match="нет файлов под '\\*'"):
        adb_file_latest('/sdcard/Download')


def test_adb_file_latest_reports_pattern_it_found_nothing_for(monkeypatch):
    """Ни один файл под маску не попал — в ошибке видна сама маска."""
    _fake_ls(monkeypatch, LISTING)
    with pytest.raises(RuntimeError, match='\\.docx'):
        adb_file_latest('/sdcard/Download', '*.docx')


# ————— push и pull —————

def test_adb_file_push_sends_local_file_to_remote_path(monkeypatch, tmp_path):
    """Push кладёт локальный файл по указанному пути и возвращает его для цепочки."""
    local = tmp_path / 'print.pdf'
    local.write_bytes(b'%PDF-1.4')
    calls = _fake_run(monkeypatch)
    assert adb_file_push(str(local), '/sdcard/Download/print.pdf', serial='S1') == \
        '/sdcard/Download/print.pdf'
    assert calls == [(('push', str(local), '/sdcard/Download/print.pdf'), 'S1')]


def test_adb_file_push_without_local_file_says_so(monkeypatch, tmp_path):
    """Локального файла нет — `ValueError` до всякого adb: нечего передавать."""
    calls = _fake_run(monkeypatch)
    with pytest.raises(ValueError, match='на машине нет'):
        adb_file_push(str(tmp_path / 'none.pdf'), '/sdcard/x.pdf')
    assert calls == []


def test_adb_file_pull_creates_missing_dir_and_returns_landed_file(monkeypatch, tmp_path):
    """Pull создаёт каталог на хосте и называет приехавший файл, а не каталог в него."""
    target = tmp_path / 'out' / 'nested' / 'eVOD_1.pdf'

    def pull(*args, **kwargs):
        remote_path, local_dir = args[1], args[2]
        (Path(local_dir) / Path(remote_path).name).write_bytes(b'%PDF-1.4')

    monkeypatch.setattr(file_mod, 'adb_run', pull)
    assert adb_file_pull('/sdcard/Download/eVOD_1.pdf', str(target.parent)) == str(target)
    assert target.is_file()


def test_adb_file_pull_reports_file_that_never_landed(monkeypatch, tmp_path):
    """`adb pull` отчитался нулевым кодом, файла нет — ошибка с путём на хосте."""
    monkeypatch.setattr(file_mod, 'adb_run', lambda *args, **kwargs: '')
    with pytest.raises(RuntimeError, match='report.pdf не появился'):
        adb_file_pull('/sdcard/report.pdf', str(tmp_path))


# ————— CLI —————

def test_adb_file_cli_push_without_local_file_exits_cleanly():
    """Push несуществующего файла — код 1 и «ошибка:», без стека и без обращения к adb."""
    proc = subprocess.run([sys.executable, '-m', 'adb_.adb_file', 'push', '/nonexistent/x.pdf',
                           '/sdcard/x.pdf'], cwd=str(REPO), env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and 'ошибка:' in proc.stderr and 'на машине нет' in proc.stderr


# ————— подставные —————


def _fake_run(monkeypatch) -> list:
    """Журнал вызовов adb: `((args, serial), ...)`; adb-ответ — пустой."""
    calls: list = []

    def run(*args, serial: str = '', **kwargs):
        calls.append((args, serial))
        return ''

    monkeypatch.setattr(file_mod, 'adb_run', run)
    return calls


def _fake_ls(monkeypatch, out: str):
    """Вывод `ls -l` на устройстве — заранее написанные строки."""
    monkeypatch.setattr(file_mod, 'adb_run', lambda *args, **kwargs: out)
