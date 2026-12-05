"""Тесты замера памяти — офлайн: файлы cgroup подменены, обход процессов подменён.

Проверяются два решения: где читать предел (v2 или v1, «максимум» вместо числа)
и какие процессы считать браузером. Живых процессов и /sys никто не трогает.
"""
import psutil

import browser_.browser_memory as memory
from browser_.browser_memory import _chromium_memory, _cgroup_memory, _mb


def _files(**content):
    """Подмена чтения файлов: путь → содержимое; недоступный путь — пустая строка, как в оригинале."""
    def read(path):
        return content.get(path, '')

    return read


def _patch_files(monkeypatch, **content):
    monkeypatch.setattr(memory, '_file_str', _files(**content))


class _Process:
    """Один процесс: имя и замер памяти; `boom` имитирует смерть между обходом и замером."""

    def __init__(self, name, rss=0, pss=None, boom=None):
        self.info = {'name': name}
        self._values = {'rss': rss} if pss is None else {'rss': rss, 'pss': pss}
        self._boom = boom

    def memory_full_info(self):
        if self._boom:
            raise self._boom
        return type('_Info', (), self._values)()


def _patch_processes(monkeypatch, processes):
    fake = type('_Ps', (), {'process_iter': staticmethod(lambda attrs=None: iter(processes)),
                            'NoSuchProcess': psutil.NoSuchProcess,
                            'AccessDenied': psutil.AccessDenied})()
    monkeypatch.setattr(memory, 'psutil', fake)


# ── байты в мегабайты ───────────────────────────────────────────────────────


def test_mb_rounds_to_one_decimal():
    assert _mb(0) == 0.0
    assert _mb(1024 * 1024) == 1.0
    assert _mb(512 * 1024 * 1024) == 512.0
    assert _mb(1024 * 1024 + 1024 * 100) == 1.1


def test_file_reads_number_and_ignores_garbage(tmp_path):
    good = tmp_path / 'current'
    good.write_text('  12345678\n', encoding='utf-8')
    junk = tmp_path / 'max'
    junk.write_text('max\n', encoding='utf-8')

    assert memory._file_str(str(good)) == '12345678'
    assert memory._file_int(str(good)) == 12345678
    assert memory._file_int(str(junk)) == 0
    assert memory._file_str(str(tmp_path / 'нет')) == ''
    assert memory._file_int(str(tmp_path / 'нет')) == 0


def test_file_int_survives_being_a_directory(tmp_path):
    # Чтение каталога — это IsADirectoryError, тоже OSError: наружу молча пустота.
    assert memory._file_str(str(tmp_path)) == ''


# ── cgroup ──────────────────────────────────────────────────────────────────


def test_cgroup_v2_uses_both_numbers(monkeypatch):
    _patch_files(monkeypatch,
                 **{memory.BROWSER_MEMORY_CGROUP_V2_USAGE: '700000000',
                    memory.BROWSER_MEMORY_CGROUP_V2_LIMIT: '1000000000'})

    assert _cgroup_memory() == (700000000, 1000000000)


def test_cgroup_v2_max_means_no_limit(monkeypatch):
    _patch_files(monkeypatch,
                 **{memory.BROWSER_MEMORY_CGROUP_V2_USAGE: '700000000',
                    memory.BROWSER_MEMORY_CGROUP_V2_LIMIT: 'max'})

    assert _cgroup_memory() == (700000000, 0)


def test_cgroup_falls_back_to_v1_when_v2_absent(monkeypatch):
    _patch_files(monkeypatch,
                 **{memory.BROWSER_MEMORY_CGROUP_V1_USAGE: '300000000',
                    memory.BROWSER_MEMORY_CGROUP_V1_LIMIT: '800000000'})

    assert _cgroup_memory() == (300000000, 800000000)


def test_cgroup_v1_without_limit_becomes_zero(monkeypatch):
    # v1 без предела пишет «почти вся память машины» — отдавать её как предел нельзя.
    _patch_files(monkeypatch,
                 **{memory.BROWSER_MEMORY_CGROUP_V1_USAGE: '300000000',
                    memory.BROWSER_MEMORY_CGROUP_V1_LIMIT: str(9_223_372_036_854_771_712)})

    assert _cgroup_memory() == (300000000, 0)


def test_cgroup_v1_limit_just_under_the_cut_is_kept(monkeypatch):
    _patch_files(monkeypatch,
                 **{memory.BROWSER_MEMORY_CGROUP_V1_USAGE: '1',
                    memory.BROWSER_MEMORY_CGROUP_V1_LIMIT: str(1 << 50)})

    assert _cgroup_memory()[1] == (1 << 50)


def test_cgroup_nothing_readable_is_zeros(monkeypatch):
    _patch_files(monkeypatch)

    assert _cgroup_memory() == (0, 0)


def test_cgroup_v2_zero_usage_falls_through_to_v1(monkeypatch):
    # Нулевой учёт в v2 — это не «ноль байтов», а «мы не в v2»: идём смотреть v1.
    _patch_files(monkeypatch,
                 **{memory.BROWSER_MEMORY_CGROUP_V2_USAGE: '0',
                    memory.BROWSER_MEMORY_CGROUP_V1_USAGE: '400000000',
                    memory.BROWSER_MEMORY_CGROUP_V1_LIMIT: str(1 << 40)})

    assert _cgroup_memory() == (400000000, 1 << 40)


# ── процессы Chromium ───────────────────────────────────────────────────────


def test_processes_sum_pss_and_rss_of_browser_only(monkeypatch):
    _patch_processes(monkeypatch, [
        _Process('chrome', rss=100, pss=40),
        _Process('node', rss=900, pss=900),
        _Process('chrome', rss=200, pss=60),
    ])

    assert _chromium_memory() == (100, 300, 2)


def test_processes_count_headless_shell_and_ignore_case(monkeypatch):
    _patch_processes(monkeypatch, [_Process('headless_shell', rss=10, pss=5),
                                   _Process('Chrome', rss=10, pss=5)])

    assert _chromium_memory()[2] == 2


def test_processes_fall_back_to_rss_without_pss(monkeypatch):
    # PSS есть только на Linux; без него честнее показать RSS, чем ноль.
    _patch_processes(monkeypatch, [_Process('chrome', rss=77)])

    assert _chromium_memory() == (77, 77, 1)


def test_processes_skip_those_that_died_mid_measurement(monkeypatch):
    _patch_processes(monkeypatch, [
        _Process('chrome', rss=100, pss=50),
        _Process('chrome', boom=psutil.NoSuchProcess(42)),
        _Process('chrome', boom=psutil.AccessDenied(43)),
    ])

    assert _chromium_memory() == (50, 100, 1)


def test_processes_ignore_nameless_process(monkeypatch):
    _patch_processes(monkeypatch, [_Process(None, rss=10, pss=1)])

    assert _chromium_memory() == (0, 0, 0)


# ── общий отчёт ─────────────────────────────────────────────────────────────


def test_stat_reports_every_number_in_megabytes(monkeypatch):
    _patch_files(monkeypatch,
                 **{memory.BROWSER_MEMORY_CGROUP_V2_USAGE: str(512 * 1024 * 1024),
                    memory.BROWSER_MEMORY_CGROUP_V2_LIMIT: 'max'})
    _patch_processes(monkeypatch, [_Process('chrome', rss=64 * 1024 * 1024, pss=32 * 1024 * 1024)])

    assert memory.browser_memory_stat() == {
        'container_mb': 512.0,
        'container_limit_mb': 0.0,
        'chromium_pss_mb': 32.0,
        'chromium_rss_mb': 64.0,
        'chromium_processes': 1,
    }
