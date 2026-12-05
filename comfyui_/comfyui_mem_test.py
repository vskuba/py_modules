"""Тесты замера пика памяти — офлайн: `/system_stats` подменён, фермы нет.

Прогон `comfyui_mem_probe` детерминирован: опрос отдаёт заранее заданную лесенку
значений, а `run()` ждёт нужного числа опросов — реальных пауз и гонок нет.
`comfyui_mem_fits` — чистая арифметика лесенки: граница `stop` строгая.
"""
import time

import httpx
import pytest

import comfyui_.comfyui_mem as mem_mod
from comfyui_.comfyui_mem import comfyui_mem_fits, comfyui_mem_probe


def _script(monkeypatch, values):
    """Подмена `_mem_stats`: лесенка ответов в ГиБ, после конца — повторяется последний.

    Счётчик обращений доступен вызывающему: им `run()` понимает, что наопрашивалось.
    """
    state = {'n': 0}

    def fake(base=''):
        i = state['n']
        state['n'] = i + 1
        v = values[min(i, len(values) - 1)]
        if isinstance(v, Exception):
            raise v
        return v

    monkeypatch.setattr(mem_mod, '_mem_stats', fake)
    return state


def _wait_for(state, n, timeout=2.0):
    """Ждать ровно n обращений к статистике — без живых пауз на всё время замера."""
    deadline = time.monotonic() + timeout
    while state['n'] < n and time.monotonic() < deadline:
        time.sleep(0.002)
    assert state['n'] >= n, 'фоновый опрос не пошёл'


def test_probe_peak_is_worst_moment(monkeypatch):
    """100 → 92.5 → 95: peak 7.5 ГиБ, free_min 92.5, результат run проброшен."""
    state = _script(monkeypatch, [(120.0, 100.0), (120.0, 92.5), (120.0, 95.0)])

    def run():
        _wait_for(state, 3)
        return 'ok'

    got = comfyui_mem_probe(run, 'http://farm:8188', poll=0.01)
    assert got['total'] == 120.0 and got['free_before'] == 100.0
    assert got['free_min'] == 92.5 and got['peak'] == 7.5
    assert got['result'] == 'ok' and got['polls'] >= 3


def test_probe_survives_dropped_poll(monkeypatch):
    """Один опрос бросил HTTPError — поток его глотает, пик считается по живым."""
    state = _script(monkeypatch, [(120.0, 100.0), httpx.ConnectError('busy'),
                                  (120.0, 90.0), (120.0, 91.0)])

    def run():
        _wait_for(state, 4)

    got = comfyui_mem_probe(run, 'http://farm:8188', poll=0.01)
    assert got['peak'] == 10.0 and got['free_min'] == 90.0


def test_probe_releases_run_exception(monkeypatch):
    """run() бросил — исключение уходит наружу, наблюдатель остановлен, не завис."""
    state = _script(monkeypatch, [(120.0, 100.0)])

    def run():
        raise RuntimeError('граф упал')

    with pytest.raises(RuntimeError, match='граф упал'):
        comfyui_mem_probe(run, 'http://farm:8188', poll=0.01)


def test_mem_stats_converts_bytes_to_gib(monkeypatch):
    """`_mem_stats` — ГиБ из байтов system_stats, адрес ровно base + /system_stats."""
    seen = []

    class _R:
        def json(self):
            return {'system': {'ram_total': 128 * 2 ** 30,
                               'ram_free': 40 * 2 ** 30}}

    def fake_get(url, timeout=None):
        seen.append(url)
        return _R()

    monkeypatch.setattr(mem_mod.httpx, 'get', fake_get)
    assert mem_mod._mem_stats('http://10.0.0.9:8188') == (128.0, 40.0)
    assert seen == ['http://10.0.0.9:8188/system_stats']


# ————— comfyui_mem_fits —————

def test_fits_below_limit_with_headroom():
    """Пик заведомо ниже 90% общей памяти — пускать, запас назван."""
    assert comfyui_mem_fits(50.0, 100.0) == {'fits': True, 'headroom': 40.0,
                                             'limit': 90.0}


def test_fits_refuses_above_limit_with_negative_headroom():
    """Пик выше границы — лесенку останавливают, запас отрицательный."""
    assert comfyui_mem_fits(95.0, 100.0) == {'fits': False, 'headroom': -5.0,
                                            'limit': 90.0}


def test_fits_boundary_is_strict():
    """Ровно на границе — уже не пускаем («не доходя до предела»)."""
    assert comfyui_mem_fits(90.0, 100.0)['fits'] is False


def test_fits_custom_stop_moves_the_ceiling():
    """Свой stop — потолок и вердикт пересчитываются от него."""
    assert comfyui_mem_fits(80.0, 100.0, stop=0.7) == {'fits': False,
                                                      'headroom': -10.0,
                                                      'limit': 70.0}
