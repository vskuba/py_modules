"""Тесты `adb_burst`: метки серии, распознавание тёмных кадров, таймлайн — офлайн, на PNG из PIL.

Устройства нет: `_screencap_png` отдаёт кадры, собранные на месте, а `adb_run` — подменный
шпион порядка вызовов. Настоящие здесь — арифметика `dark`, полоса `band`, порог `min_px`,
детектор `shift` и печать таблицы.
"""
import io
import json
import os
import time

import pytest
from PIL import Image

import adb_.adb_app as app_mod
import adb_.adb_burst as burst_mod
from adb_.adb_burst import (adb_burst_capture, adb_burst_launch,
                            adb_burst_timeline, adb_burst_timeline_text)


def _png_bytes(size=(16, 16), colour=0):
    """Байты целого PNG-кадра: однотонного либо из `_pattern_png`."""
    buf = io.BytesIO()
    Image.new('RGB', size, colour).save(buf, format='PNG')
    return buf.getvalue()


def _speckled_png(size=(32, 32), base=8, mark=60, stride=5):
    """Тёмная тема: средний тон меньше порога, но пиксели различаются — это не сон экрана."""
    img = Image.new('RGB', size, base)
    px = img.load()
    for y in range(0, size[1], stride):
        for x in range(0, size[0], stride):
            px[x, y] = (mark, mark, mark)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _square_png(size=(200, 200), box=(10, 10, 70, 70)):
    """Светлый кадр с тёмным прямоугольником (y0, x0, y1, x1) — объект таймлайна."""
    img = Image.new('RGB', size, (200, 200, 200))
    img.paste(Image.new('RGB', (box[2] - box[0], box[3] - box[1]), 0), (box[1], box[0]))
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _write_frames(tmp_path, blobs):
    paths = []
    for i, blob in enumerate(blobs):
        path = tmp_path / f'f{i}.png'
        path.write_bytes(blob)
        paths.append(str(path))
    return paths


class _Clock:
    """Часы: sleep двигает monotonic и wall-time; реальных секунд тесты не ждут."""

    def __init__(self, step=0.0):
        self.now = 1000.0
        self.step = step

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def patch(self, monkeypatch):
        monkeypatch.setattr(time, 'monotonic', self.monotonic)
        monkeypatch.setattr(time, 'time', self.time)
        monkeypatch.setattr(time, 'sleep', self.sleep)


# ————— серия capture —————

def test_capture_needs_at_least_two_frames(tmp_path):
    with pytest.raises(ValueError, match='минимум два'):
        adb_burst_capture(n=1, outdir=str(tmp_path))


def test_capture_writes_frames_manifest_and_times(tmp_path, monkeypatch):
    """Кадры на месте, manifest.json совпадает с ответом, `t` — из времени получения байтов."""
    clock = _Clock()
    clock.patch(monkeypatch)
    shots = [_png_bytes(colour=0), _png_bytes(colour=128), _png_bytes(colour=255)]
    monkeypatch.setattr(burst_mod, '_screencap_png', lambda serial='': shots.pop(0))
    result = adb_burst_capture(n=3, interval=2.0, outdir=str(tmp_path))

    assert [f['t'] for f in result['frames']] == [1000.0, 1002.0, 1004.0]
    assert [os.path.basename(f['file']) for f in result['frames']] == \
        ['frame_000.png', 'frame_001.png', 'frame_002.png']
    assert all(os.path.exists(f['file']) for f in result['frames'])
    with open(tmp_path / 'manifest.json', encoding='utf-8') as fh:
        assert json.load(fh) == result


def test_capture_dark_only_when_black_and_flat(tmp_path, monkeypatch):
    """`dark` — только тёмный И однотонный: тёмная тема с пикселями живая, сон экрана — мёртвый."""
    clock = _Clock()
    clock.patch(monkeypatch)
    shots = [_png_bytes(colour=0), _speckled_png(), _png_bytes(colour=200)]
    monkeypatch.setattr(burst_mod, '_screencap_png', lambda serial='': shots.pop(0))
    result = adb_burst_capture(n=3, interval=0.1, outdir=str(tmp_path))
    assert result['dark'] == [0]
    assert [f['dark'] for f in result['frames']] == [True, False, False]


def test_capture_during_runs_once_after_first_frame(tmp_path, monkeypatch):
    """`during` — одна команда ровно после «до»-кадра; ритм серии от неё не зависит."""
    clock = _Clock()
    clock.patch(monkeypatch)
    order = []
    monkeypatch.setattr(burst_mod, '_screencap_png',
                        lambda serial='': order.append('shot') or _png_bytes(colour=128))
    monkeypatch.setattr(burst_mod, 'adb_run',
                        lambda *a, **k: order.append(('cmd', a)))
    result = adb_burst_capture(n=2, interval=0.1, outdir=str(tmp_path), during='input tap 5 5')
    assert order == ['shot', ('cmd', ('shell', 'input tap 5 5')), 'shot']
    assert result['during'] == 'input tap 5 5'


def test_launch_without_activity_uses_monkey(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, 'adb_app_stop', lambda package, **k: None)
    seen = {}

    def fake_capture(**kw):
        seen.update(kw)
        return {'frames': [], 'dark': []}
    monkeypatch.setattr(burst_mod, 'adb_burst_capture', fake_capture)
    result = adb_burst_launch('com.x.app', n=4, outdir=str(tmp_path))
    assert seen['during'] == 'monkey -p com.x.app -c android.intent.category.LAUNCHER 1'
    assert result['package'] == 'com.x.app' and result['start'] == seen['during']


def test_launch_stops_app_first_and_names_activity(tmp_path, monkeypatch):
    stops = []
    monkeypatch.setattr(app_mod, 'adb_app_stop',
                        lambda package, **k: stops.append(package))
    seen = {}

    def fake_capture(**kw):
        seen.update(kw)
        return {'frames': [], 'dark': []}
    monkeypatch.setattr(burst_mod, 'adb_burst_capture', fake_capture)
    adb_burst_launch('com.x.app', n=2, interval=0.5, activity='.Main', outdir=str(tmp_path))
    assert stops == ['com.x.app']
    assert seen['during'] == 'am start -n com.x.app/.Main' and seen['interval'] == 0.5


# ————— таймлайн —————

def test_timeline_box_moves_mark_shift(tmp_path):
    """Кадр с объектом — смена от «пусто»; прыжок bbox на десятки пикселей — смена; стойка — нет."""
    paths = _write_frames(tmp_path, [_square_png(box=(10, 10, 70, 70)),
                                     _square_png(box=(10, 100, 70, 160)),
                                     _square_png(box=(10, 100, 70, 160))])
    rows = adb_burst_timeline(paths)
    # сдвиг отсчитывается от «до первого кадра объекта не было»: появление в нулевом — тоже смена
    assert rows[0]['shift'] is True
    assert rows[0]['box'] == {'w': 60, 'h': 60, 'cx': 39, 'cy': 39}
    assert rows[1]['shift'] is True and rows[1]['box']['cx'] == 129
    assert rows[2]['shift'] is False, 'объект стоит на месте — это не смена кадра'


def test_timeline_object_disappearance_is_shift(tmp_path):
    paths = _write_frames(tmp_path, [_square_png(), _png_bytes((200, 200), colour=200),
                                     _png_bytes((200, 200), colour=200)])
    rows = adb_burst_timeline(paths)
    assert rows[0]['box'] is not None
    assert rows[1]['box'] is None and rows[1]['shift'] is True
    assert rows[2]['shift'] is False, 'пустые кадры подряд не помечаются сменой'


def test_timeline_band_limits_the_search(tmp_path):
    """Полоса ниже кадра: объект над ней не виден; под ней — координаты абсолютные."""
    above = _write_frames(tmp_path, [_square_png(box=(10, 10, 70, 70))])
    assert adb_burst_timeline(above, band=(100, 200, 0, 200))[0]['box'] is None
    below = _write_frames(tmp_path, [_square_png(box=(120, 20, 180, 80))])
    box = adb_burst_timeline(below, band=(100, 200, 0, 200))[0]['box']
    assert box == {'w': 60, 'h': 60, 'cx': 49, 'cy': 149}


def test_timeline_band_wider_than_frame_is_clipped(tmp_path):
    paths = _write_frames(tmp_path, [_square_png()])
    assert adb_burst_timeline(paths, band=(0, 99999, 0, 99999))[0]['box'] is not None


def test_timeline_min_px_threshold(tmp_path):
    """Объект меньше `min_px` — не объект: кадр получает box=None."""
    paths = _write_frames(tmp_path, [_square_png(box=(20, 20, 60, 60))])   # 40x40 = 1600 px
    assert adb_burst_timeline(paths)[0]['box'] is None
    assert adb_burst_timeline(paths, min_px=1000)[0]['box'] is not None


def test_timeline_colors_from_probes(tmp_path):
    paths = _write_frames(tmp_path, [_square_png()])
    row = adb_burst_timeline(paths, probes=((20, 20), (5, 5)))[0]
    assert row['colors'] == [(0, 0, 0), (200, 200, 200)]   # в объекте и на фоне


def test_timeline_dict_frames_keep_time(tmp_path):
    paths = _write_frames(tmp_path, [_square_png(), _square_png()])
    rows = adb_burst_timeline([{'file': paths[0], 't': 11.5}, {'file': paths[1], 't': 11.8}])
    assert [r['t'] for r in rows] == [11.5, 11.8]
    assert rows[0]['file'] == os.path.basename(paths[0])


# ————— печать таблицы —————

def _row(**kw):
    base = {'file': 'frame.png', 't': 1.0, 'box': {'w': 60, 'h': 60, 'cx': 40, 'cy': 40},
            'colors': [], 'shift': False}
    base.update(kw)
    return base


def test_text_relative_time_box_and_colors():
    rows = [_row(t=10.0), _row(t=10.5, file='next.png', colors=[(1, 2, 3)], shift=True),
            _row(t=None, box=None)]
    lines = adb_burst_timeline_text(rows).splitlines()
    assert lines[0].startswith(' +0.00s') and '60x60@(40,40)' in lines[0]
    assert '+0.50s' in lines[1] and '(1,2,3)' in lines[1] and lines[1].endswith('SHIFT')
    assert '   ?   ' in lines[2] and '—' in lines[2] and 'SHIFT' not in lines[2]


def test_text_without_times_at_all():
    assert all('   ?   ' in line for line in
               adb_burst_timeline_text([_row(t=None), _row(t=None)]).splitlines())
