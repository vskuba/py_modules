"""Тесты `proc_top`: обход `/proc/<pid>/statm` — порядок, байты, пропуск мёртвых — офлайн.

Листинг `/proc` и чтение `statm`/`comm` подменяются деревом в `tmp_path`: сортировка
и арифметика страниц настоящие, мок отвечает только за источник файлов. Живой
`/proc` трогает лишь дымовой CLI на Linux.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from proc_ import proc_top
from proc_.proc_top import proc_top_mem

REPO = Path(__file__).resolve().parents[1]


def _stub_proc(monkeypatch, tmp_path, procs, page=4096, fail_listdir=False):
    """Фейк `/proc`: `procs` = {pid: (comm|None, строка statm|None)}.

    `comm=None` — нет файла comm, `statm=None` — нет файла statm: процесс должен
    быть пропущен, а не уронить обход. `fail_listdir` — имитация не-Linux.
    """
    root = tmp_path / 'proc'
    root.mkdir(parents=True, exist_ok=True)
    for pid, (comm, statm) in procs.items():
        d = root / str(pid)
        d.mkdir(parents=True)
        if statm is not None:
            (d / 'statm').write_text(statm, encoding='utf-8')
        if comm is not None:
            (d / 'comm').write_text(comm + '\n', encoding='utf-8')
    for junk in ('self', 'net'):      # не-цифровые записи listdir обязан резать
        (root / junk).mkdir(exist_ok=True)
    monkeypatch.setattr(proc_top, '_PROC_PAGE', page)
    real_listdir, real_open = os.listdir, open

    def fake_listdir(path):
        if str(path) == '/proc':
            if fail_listdir:
                raise OSError(2, 'No such file or directory', '/proc')
            return real_listdir(root)
        return real_listdir(path)

    def fake_open(file, *args, **kwargs):
        name = str(file)
        if name.startswith('/proc/'):
            file = str(root / name[len('/proc/'):])
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(os, 'listdir', fake_listdir)
    monkeypatch.setattr('builtins.open', fake_open)


def test_top_sorts_by_rss_descending_and_reports_bytes(monkeypatch, tmp_path):
    """Тяжёлые первыми; `rss` — страницы × размер страницы; имя срезано с перевода строки."""
    _stub_proc(monkeypatch, tmp_path, {
        1: ('light', '1 10 3 4 5 6 7'),
        2: ('heavy', '1 100 3 4 5 6 7'),
        3: ('mid', '1 50 3 4 5 6 7'),
    })
    assert proc_top_mem(limit=10) == [
        {'pid': 2, 'name': 'heavy', 'rss': 100 * 4096},
        {'pid': 3, 'name': 'mid', 'rss': 50 * 4096},
        {'pid': 1, 'name': 'light', 'rss': 10 * 4096},
    ]


def test_top_page_size_multiplies_statm_pages(monkeypatch, tmp_path):
    """Размер страницы берётся из `_page_size`, а не приписан числом: 16 KiB — другие байты."""
    _stub_proc(monkeypatch, tmp_path, {7: ('one', '1 2 3 4 5 6 7')}, page=16384)
    assert proc_top_mem(limit=5) == [{'pid': 7, 'name': 'one', 'rss': 2 * 16384}]


def test_top_limit_cuts_after_sorting_not_before(monkeypatch, tmp_path):
    """`limit` режет уже отсортированный список: в топ-2 попадают тяжёлые, а не первые pid."""
    _stub_proc(monkeypatch, tmp_path, {
        1: ('first', '1 1 0 0 0 0 0'),
        2: ('second', '1 900 0 0 0 0 0'),
        3: ('third', '1 500 0 0 0 0 0'),
    })
    assert [row['name'] for row in proc_top_mem(limit=2)] == ['second', 'third']


def test_top_zero_limit_yields_single_row(monkeypatch, tmp_path):
    """`limit=0` — не пустой список: `max(1, limit)` оставляет одну строку (контракт кода)."""
    _stub_proc(monkeypatch, tmp_path, {4: ('solo', '1 5 0 0 0 0 0')})
    assert len(proc_top_mem(limit=0)) == 1


def test_top_skips_processes_without_statm_or_comm(monkeypatch, tmp_path):
    """Процесс сдох между listdir и чтением — строки нет, остальные приходят."""
    _stub_proc(monkeypatch, tmp_path, {
        10: ('alive', '1 20 0 0 0 0 0'),
        11: (None, '1 99 0 0 0 0 0'),      # нет comm
        12: ('nostatm', None),             # нет statm
    })
    assert proc_top_mem() == [{'pid': 10, 'name': 'alive', 'rss': 20 * 4096}]


def test_top_skips_malformed_statm_lines(monkeypatch, tmp_path):
    """Одна страница или мусор вместо второй колонки — процесс пропущен, не уронен."""
    _stub_proc(monkeypatch, tmp_path, {
        13: ('short', '1\n'),
        14: ('garbage', '1 не-число 3 4 5 6 7'),
        15: ('ok', '1 7 0 0 0 0 0'),
    })
    assert proc_top_mem() == [{'pid': 15, 'name': 'ok', 'rss': 7 * 4096}]


def test_top_ignores_non_digit_proc_entries(monkeypatch, tmp_path):
    """`self`, `net` и прочая не-цифровая листва в `/proc` в выдачу не лезут."""
    _stub_proc(monkeypatch, tmp_path, {})
    assert proc_top_mem() == []


def test_top_unreadable_proc_is_empty_list(monkeypatch, tmp_path):
    """Не Linux: сам `/proc` не листится — пустой список вместо traceback."""
    _stub_proc(monkeypatch, tmp_path, {}, fail_listdir=True)
    assert proc_top_mem() == []


def test_page_size_asks_kernel_once_and_caches(monkeypatch):
    """`_page_size` спрашивает `sysconf` один раз и запоминает в `_PROC_PAGE`."""
    calls = []

    def fake_sysconf(name):
        calls.append(name)
        return 16384

    monkeypatch.setattr(proc_top, '_PROC_PAGE', None)
    monkeypatch.setattr(os, 'sysconf', fake_sysconf)
    assert proc_top._page_size() == 16384 and proc_top._page_size() == 16384
    assert calls == ['SC_PAGE_SIZE']


def test_page_size_falls_back_to_4096_when_sysconf_fails(monkeypatch):
    """`sysconf` бросает — подстраховка 4096, иначе весь топ был бы нулями."""
    def boom(name):
        raise ValueError('no sysconf here')

    monkeypatch.setattr(proc_top, '_PROC_PAGE', None)
    monkeypatch.setattr(os, 'sysconf', boom)
    assert proc_top._page_size() == 4096


@pytest.mark.skipif(sys.platform != 'linux', reason='живой /proc только на Linux')
def test_cli_prints_json_sorted_and_exits_zero():
    """Дым: `python -m proc_.proc_top -n 3` — JSON-лист не больше трёх, тяжёлые первыми."""
    proc = subprocess.run([sys.executable, '-m', 'proc_.proc_top', '-n', '3'],
                          cwd=REPO, env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    rows = json.loads(proc.stdout)
    assert 0 < len(rows) <= 3
    assert all(a['rss'] >= b['rss'] for a, b in zip(rows, rows[1:]))
