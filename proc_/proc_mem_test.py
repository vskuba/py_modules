"""Тесты `proc_mem`: разбор `/proc/meminfo` — байты, `mem_used`, пути-исключения — офлайн.

Настоящий `/proc/meminfo` подменяется файлом в `tmp_path` через `builtins.open`:
проверяется реальный парсинг, а не вызов мока. Дымовой CLI-тест читает живой
`/proc/meminfo` только на Linux — чтение, никаких записей и сети.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from proc_.proc_mem import proc_mem_stat

REPO = Path(__file__).resolve().parents[1]


def _stub_meminfo(monkeypatch, tmp_path, text=None, missing=False):
    """Файл-подделка вместо `/proc/meminfo`: текст, либо `missing` — файла нет (не Linux)."""
    path = tmp_path / 'meminfo'
    if not missing:
        path.write_text(text, encoding='utf-8')
    real_open = open

    def fake_open(file, *args, **kwargs):
        if str(file) == '/proc/meminfo':
            if missing:
                raise FileNotFoundError(2, 'No such file or directory', '/proc/meminfo')
            file = str(path)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr('builtins.open', fake_open)
    return path


MEMINFO = (
    'MemTotal:        1000000 kB\n'
    'MemFree:            5000 kB\n'
    'MemAvailable:     400000 kB\n'
    'Buffers:            1000 kB\n'
    'Cached:           200000 kB\n'
    'SwapTotal:         512000 kB\n'
    'SwapFree:          256000 kB\n'
)


def test_stat_reads_wanted_fields_as_bytes_and_counts_used(monkeypatch, tmp_path):
    """Поля из meminfo — в байты (kB×1024), а `mem_used` — total минус available."""
    _stub_meminfo(monkeypatch, tmp_path, MEMINFO)
    assert proc_mem_stat() == {
        'mem_total': 1000000 * 1024,
        'mem_available': 400000 * 1024,
        'mem_used': (1000000 - 400000) * 1024,
        'swap_total': 512000 * 1024,
        'swap_free': 256000 * 1024,
    }


def test_stat_ignores_fields_that_were_not_asked(monkeypatch, tmp_path):
    """`MemFree`, `Buffers`, `Cached` в ответ не попадают: мерило — `MemAvailable`."""
    _stub_meminfo(monkeypatch, tmp_path, MEMINFO)
    assert set(proc_mem_stat()) == {'mem_total', 'mem_available', 'mem_used',
                                    'swap_total', 'swap_free'}


def test_stat_without_available_counts_everything_as_used(monkeypatch, tmp_path):
    """Ядро без `MemAvailable` (старое): занято — вся total, ключа available нет."""
    _stub_meminfo(monkeypatch, tmp_path, 'MemTotal: 1000 kB\nSwapTotal: 0 kB\n')
    out = proc_mem_stat()
    assert out['mem_used'] == 1000 * 1024 and 'mem_available' not in out


def test_stat_without_total_carries_no_used_key(monkeypatch, tmp_path):
    """`mem_used` считается только при известной total; своп сам по себе — без занятого."""
    _stub_meminfo(monkeypatch, tmp_path, 'SwapTotal: 10 kB\nSwapFree: 4 kB\n')
    assert proc_mem_stat() == {'swap_total': 10240, 'swap_free': 4096}


def test_stat_empty_file_is_empty_dict(monkeypatch, tmp_path):
    """Файл есть, но пустой — пустой словарь, а не `{'mem_used': 0}` на пустом месте."""
    _stub_meminfo(monkeypatch, tmp_path, '')
    assert proc_mem_stat() == {}


def test_stat_missing_file_is_empty_dict(monkeypatch, tmp_path):
    """Не Linux (macOS): файла нет — пустой ответ вместо падения, как обещано докстрингом."""
    _stub_meminfo(monkeypatch, tmp_path, missing=True)
    assert proc_mem_stat() == {}


def test_stat_non_numeric_value_is_empty_dict(monkeypatch, tmp_path):
    """Не-число в kB (`ValueError`) — весь ответ пуст, а не половина разобранной сводки."""
    _stub_meminfo(monkeypatch, tmp_path, 'MemTotal: 1000 kB\nSwapFree: nan kB\n')
    assert proc_mem_stat() == {}


def test_stat_line_without_value_is_empty_dict(monkeypatch, tmp_path):
    """Строка «SwapFree:» без числа (`IndexError`) — тоже пустой ответ, не traceback."""
    _stub_meminfo(monkeypatch, tmp_path, 'MemAvailable: 1 kB\nSwapFree:\n')
    assert proc_mem_stat() == {}


def test_stat_is_all_or_nothing_when_a_line_breaks_midway(monkeypatch, tmp_path):
    """Разбор атомарный: битая строка после валидной — пустой ответ целиком."""
    _stub_meminfo(monkeypatch, tmp_path, 'MemTotal: 1024 kB\nSwapFree: broken kB\n')
    assert proc_mem_stat() == {}


@pytest.mark.skipif(sys.platform != 'linux', reason='живой /proc/meminfo только на Linux')
def test_cli_prints_json_summary_and_exits_zero():
    """Дым: `python -m proc_.proc_mem` на живой машине — JSON с той же арифметикой, код 0."""
    proc = subprocess.run([sys.executable, '-m', 'proc_.proc_mem'],
                          cwd=REPO, env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out['mem_used'] == out['mem_total'] - out['mem_available'] > 0
