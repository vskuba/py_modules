"""Тесты `video_`: нарезка кадров, геометрия кропов, дубли поворотов, выдача — офлайн.

ffmpeg/ffprobe подставлены (`subprocess.run`, `shutil.which`), модель YuNet — файл в
`tmp_path`, детектор — двойник: проверяется своя логика (тайминги кадров, строка
фильтра, отсечение дублей, сортировка по качеству, paths/лист, разбор CLI), а не
живое видео. Реальным cv2 рисуем только синтетические кадры и считаем кропы — CPU,
без диска кроме `tmp_path`.
"""
import subprocess
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip('cv2')

import video_.video_ as video
from video_.video_ import (_drop_same_turns, _face_crop, _iou, _yunet_faces,
                           video_duration, video_faces, video_frames, video_main)


# ————— ffprobe: длительность —————

def test_duration_parses_probe_seconds(monkeypatch):
    """Секунды из stdout ffprobe; запрос строится по файлу."""
    seen = {}

    def run(cmd, **kw):
        seen['cmd'] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout='123.456\n', stderr='')

    monkeypatch.setattr(video.subprocess, 'run', run)
    assert video_duration('a/b.mp4') == 123.456
    assert seen['cmd'][0] == 'ffprobe' and str(seen['cmd'][-1]) == 'a/b.mp4'


def test_duration_unreadable_is_zero(monkeypatch):
    """Пустой вывод и `N/A` — ffmpeg файл не видит: 0.0, а не исключение."""
    for stdout in ('', 'N/A'):
        monkeypatch.setattr(video.subprocess, 'run',
                            lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout=stdout, stderr=''))
        assert video_duration('broken.mp4') == 0.0, stdout


# ————— ffmpeg: нарезка кадров —————

def _fake_ffmpeg(monkeypatch, files, rc=0):
    """Двойник ffmpeg: пишет файлы по шаблону `f_%04d.jpg` из аргументов команды."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        for i in range(1, len(files) + 1):
            files[i - 1](Path(cmd[-1] % i))
        return subprocess.CompletedProcess(cmd, rc, stdout='', stderr='')

    monkeypatch.setattr(video.subprocess, 'run', run)
    monkeypatch.setattr(video.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    return calls


def _touch(p):
    p.write_bytes(b'x')


def test_frames_without_ffmpeg_returns_empty(monkeypatch):
    """Нет бинарника ffmpeg — пустой список, ничего не запускаем."""
    monkeypatch.setattr(video.shutil, 'which', lambda name: None)
    monkeypatch.setattr(video.subprocess, 'run',
                        lambda *a, **k: pytest.fail('ffmpeg called but absent'))
    assert video_frames('v.mp4') == []


def test_frames_ffmpeg_error_returns_empty(monkeypatch, tmp_path):
    """ffmpeg вернул ненулевой код — кадров нет, пустой список."""
    video_file = tmp_path / 'v.mp4'
    video_file.write_bytes(b'')
    _fake_ffmpeg(monkeypatch, [_touch], rc=1)
    assert video_frames(video_file) == []


def test_frames_sec_maps_frame_number_to_time(monkeypatch, tmp_path):
    """Кадр N лежит на секунде (N-1)·every; список отсортирован по имени (он же по времени)."""
    video_file = tmp_path / 'v.mp4'
    video_file.write_bytes(b'')
    _fake_ffmpeg(monkeypatch, [_touch, _touch, _touch])
    got = video_frames(video_file, every_sec=2.0, out=str(tmp_path / 'f'))
    assert [r['sec'] for r in got] == [0.0, 2.0, 4.0]
    assert [Path(r['path']).name for r in got] == ['f_0001.jpg', 'f_0002.jpg', 'f_0003.jpg']
    assert all(Path(r['path']).is_file() for r in got)


def test_frames_every_builds_fps_filter(monkeypatch, tmp_path):
    """Шаг нарезки живёт в фильтре `fps=1/every`: 0.5 c → 2 кадра/с, 4 c → 0.25."""
    video_file = tmp_path / 'v.mp4'
    video_file.write_bytes(b'')
    for every, fps in ((0.5, 'fps=2.0'), (4.0, 'fps=0.25')):
        calls = _fake_ffmpeg(monkeypatch, [_touch])
        video_frames(video_file, every_sec=every, out=str(tmp_path / f'f{every}'))
        assert calls[-1][calls[-1].index('-vf') + 1] == fps


def test_frames_width_scales_render(monkeypatch, tmp_path):
    """`width` добавляет `scale=W:-1`, без него фильтр чище."""
    video_file = tmp_path / 'v.mp4'
    video_file.write_bytes(b'')
    calls = _fake_ffmpeg(monkeypatch, [_touch])
    video_frames(video_file, out=str(tmp_path / 'a'), width=640)
    assert calls[-1][calls[-1].index('-vf') + 1] == 'fps=0.5,scale=640:-1'
    video_frames(video_file, out=str(tmp_path / 'b'))
    assert calls[-1][calls[-1].index('-vf') + 1] == 'fps=0.5'


def test_frames_default_dir_named_after_video(monkeypatch, tmp_path):
    """Без `out` кадры уходят в `<видео>.frames/` рядом с файлом, каталог создаётся сам."""
    video_file = tmp_path / 'movie.mp4'
    video_file.write_bytes(b'')
    _fake_ffmpeg(monkeypatch, [_touch])
    got = video_frames(video_file)
    assert len(got) == 1
    assert Path(got[0]['path']).parent == tmp_path / 'movie.mp4.frames'
    assert (tmp_path / 'movie.mp4.frames').is_dir()


def test_frames_stale_renders_removed(monkeypatch, tmp_path):
    """Прошлый нарез не смешивается с новым: старые `f_*.jpg` стираются до запуска."""
    video_file = tmp_path / 'v.mp4'
    video_file.write_bytes(b'')
    out = tmp_path / 'f'
    (out).mkdir(parents=True)
    (out / 'f_9999.jpg').write_bytes(b'stale')
    _fake_ffmpeg(monkeypatch, [_touch, _touch])
    got = video_frames(video_file, out=str(out))
    assert not (out / 'f_9999.jpg').exists()
    assert len(got) == 2 and 'f_9999' not in repr(got)


# ————— геометрия: IoU и кропы —————

def test_iou_identical_disjoint_and_partial():
    """Одинаковые боксы — 1, непересекающиеся — 0, половина наложения — треть."""
    assert _iou((10, 10, 50), (10, 10, 50)) == 1.0
    assert _iou((0, 0, 10), (10, 0, 10)) == 0.0        # касание краями — не пересечение
    assert _iou((0, 0, 10), (100, 100, 10)) == 0.0
    assert _iou((0, 0, 10), (5, 0, 10)) == pytest.approx(50 / 150)


def test_iou_degenerate_boxes_no_crash():
    """Нулевая сторона бокса — 0.0, а не деление на ноль."""
    assert _iou((0, 0, 0), (0, 0, 0)) == 0.0
    assert _iou((0, 0, 0), (5, 5, 10)) == 0.0


def _found(sec, box, score):
    return {'sec': sec, 'box': box, 'score': score}


def test_same_turn_dup_keeps_higher_score():
    """Тот же поворот в соседнем кадре — остаётся только кадр с лучшим качеством."""
    a, b = _found(0.0, (10, 10, 90), 50), _found(2.0, (10, 10, 90), 80)
    assert _drop_same_turns([a, b]) == [b]


def test_same_turn_lower_duplicate_after_best_dropped():
    """Худший дубль после лучшего — тише воды: лучший не подменяется."""
    a, b = _found(0.0, (10, 10, 90), 80), _found(2.0, (10, 10, 90), 50)
    assert _drop_same_turns([a, b]) == [a]


def test_same_turn_equal_score_keeps_first():
    """Равный score — без замены: остаётся первый (строгое сравнение)."""
    a, b = _found(0.0, (10, 10, 90), 70), _found(2.0, (10, 10, 90), 70)
    assert _drop_same_turns([a, b]) == [a]


def test_other_turn_or_far_frame_kept_whole():
    """Другой поворот (IoU низкий) или далёкий кадр — не дубль, оба остаются."""
    near_turn = _found(0.0, (0, 0, 100), 50)
    other_place = _found(2.0, (60, 0, 100), 50)       # IoU = 4000/16000 < 0.6
    far_same_place = _found(4.0, (0, 0, 100), 50)     # за окном 2.5 с
    kept = _drop_same_turns([near_turn, other_place, far_same_place])
    assert kept == [near_turn, other_place, far_same_place]


def _textured(size=200):
    """Кадр с фактурой (косые полосы): Лапласian даёт ненулевую резкость."""
    g = (np.indices((size, size)).sum(axis=0) * 3 % 200).astype('uint8')
    return np.dstack([g] * 3)


def test_crop_centered_square_shifted_up():
    """Кроп — квадрат вокруг лица, центр сдвинут вверх на 10% стороны (лоб+подбородок)."""
    img = _textured()
    crop, sharp = _face_crop(cv2, img, (100, 100, 20, 20), 44)
    # cx=110, cy=int(110-4.4)=105 ⇒ окно y 83..127, x 88..132
    assert crop is not None and crop.shape == (44, 44, 3)
    assert np.array_equal(crop, img[83:127, 88:132])
    assert sharp > 0


def test_crop_clipped_at_frame_edge(monkeypatch, tmp_path):
    """Лицо у угла кадра — то, что есть, без отказа: кроп срезан по краю."""
    img = _textured()
    crop, sharp = _face_crop(cv2, img, (0, 0, 20, 20), 44)
    # cx=10, cy=5 ⇒ y 0..27, x 0..32 — квадрат не вышел, но обрезан
    assert crop is not None and crop.shape == (27, 32, 3)


def test_crop_outside_frame_is_none():
    """За кадром или заноза уже 16 px — None и нулевая резкость."""
    img = _textured()
    assert _face_crop(cv2, img, (5000, 5000, 20, 20), 44) == (None, 0.0)
    assert _face_crop(cv2, img, (197, 197, 20, 20), 44) == (None, 0.0)  # полоса 15 px


# ————— детектор YuNet: модель и разбор строк —————

class _FakeDet:
    def __init__(self, rows):
        self.rows = rows
        self.sizes = []

    def setInputSize(self, size):
        self.sizes.append(size)

    def detect(self, img):
        return 0, self.rows


class _FakeCv2:
    """Только фабрика детектора; остальной cv2 в `_yunet_faces` не зовётся."""

    def __init__(self, rows):
        self.dets = []
        self._rows = rows

    def FaceDetectorYN_create(self, *a, **k):
        det = _FakeDet(self._rows)
        self.dets.append(det)
        return det


def _model_at(monkeypatch, tmp_path, name='yunet2023.onnx', exists=True):
    p = tmp_path / 'models' / name
    if exists:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'onnx')
    monkeypatch.setattr(video, 'YUNET_PATH', p)
    return p


def test_yunet_reuses_cached_model(monkeypatch, tmp_path):
    """Модель на диске — скачивания нет, строки детектора возвращаются как есть."""
    p = _model_at(monkeypatch, tmp_path)
    monkeypatch.setattr(video.urllib.request, 'urlretrieve',
                        lambda *a, **k: pytest.fail('model re-downloaded'))
    cv2f = _FakeCv2([[1.0, 2.0, 30.0, 30.0, 0.9]])
    rows = _yunet_faces(cv2f, _textured(60))
    assert rows == [[1.0, 2.0, 30.0, 30.0, 0.9]]
    assert cv2f.dets[0].sizes == [(60, 60)]  # размер кадра передан детектору


def test_yunet_downloads_model_when_absent(monkeypatch, tmp_path):
    """Модели нет — один качаем в ~/.dsh/models (здесь — в tmp), каталог создаём."""
    got = {}
    p = _model_at(monkeypatch, tmp_path, name='fresh.onnx', exists=False)

    def fake_retrieve(url, dst):
        got['url'] = url
        Path(dst).write_bytes(b'onnx')

    monkeypatch.setattr(video.urllib.request, 'urlretrieve', fake_retrieve)
    _yunet_faces(_FakeCv2([]), _textured(60))
    assert got['url'] == video.YUNET_URL and p.is_file()


def test_yunet_no_faces_is_empty(monkeypatch, tmp_path):
    """Детектор вернул None вместо строк — пустой список, а не TypeError."""
    _model_at(monkeypatch, tmp_path)
    monkeypatch.setattr(video.urllib.request, 'urlretrieve', lambda *a: pytest.fail('download'))
    assert _yunet_faces(_FakeCv2(None), _textured(60)) == []


# ————— video_faces: весь путь на синтетике —————

def _img(patches=(), shape=(360, 640)):
    """Кадр-заготовка: линейный градиент + опциональные шахматные пятна (лицо «в фокусе»)."""
    h, w = shape
    yy = np.tile(np.linspace(0, 255, h).astype('uint8')[:, None], (1, w))
    img = np.dstack([yy[..., None]] * 3).copy()
    for x, y, s in patches:
        tile = (np.indices((s, s)).sum(axis=0) // 10 % 2 * 200).astype('uint8')
        img[y:y + s, x:x + s] = tile[..., None]
    return img


def _faces_env(monkeypatch, tmp_path, patches_per_frame, rows_per_frame):
    """Видео-подделка: кадры пишет двойник ffmpeg, лица возвращает двойник YuNet'а."""
    video_file = tmp_path / 'v.mp4'
    video_file.write_bytes(b'')
    frames = [_img(p) for p in patches_per_frame]
    _fake_ffmpeg(monkeypatch, [lambda p, im=fr: cv2.imwrite(str(p), im) for fr in frames])
    _model_at(monkeypatch, tmp_path)
    monkeypatch.setattr(video.urllib.request, 'urlretrieve', lambda *a: pytest.fail('download'))
    it = iter(rows_per_frame)
    monkeypatch.setattr(cv2, 'FaceDetectorYN_create', lambda *a, **k: _FakeDet(next(it)))
    return video_file


def test_faces_dedupes_and_ranks_best(monkeypatch, tmp_path):
    """Поворот-дубль из соседнего кадра схлопнут в лучший, сортировка по качеству, лист у первой."""
    out = tmp_path / 'faces'
    vfile = _faces_env(
        monkeypatch, tmp_path,
        patches_per_frame=[[(100, 100, 60)], [], [(400, 90, 70)], [(300, 200, 20)]],
        rows_per_frame=[[(100, 100, 60, 60, 0.9)], [(100, 100, 60, 60, 0.9)],
                        [(400, 90, 70, 70, 0.9)], [(300, 200, 20, 20, 0.9)]])
    rows = video_faces(vfile, str(out), 2.0)

    # кадр 1 — тот же бокс, но размыто: дубль, остаётся резкий кадр 0; мелкое лицо (20 px) — мимо
    assert {r['sec'] for r in rows} == {0.0, 4.0}
    assert all(r['score'] > 0 for r in rows)
    assert [r['score'] for r in rows] == sorted([r['score'] for r in rows], reverse=True)
    for i, r in enumerate(rows):
        assert Path(r['path']) == out / f'crop_{i:03d}.jpg' and Path(r['path']).is_file()
        assert cv2.imread(r['path']).shape == (video.VIDEO_FACES_SIZE, video.VIDEO_FACES_SIZE, 3)
    assert rows[0]['sheet'] == str(out / 'faces_sheet.jpg')
    assert rows[1]['sheet'] == '' and (out / 'faces_sheet.jpg').is_file()


def test_faces_top_limits_crops(monkeypatch, tmp_path):
    """`top` — потолок числа кропов; лишние лица в лист не попадают."""
    out = tmp_path / 'faces'
    vfile = _faces_env(
        monkeypatch, tmp_path,
        patches_per_frame=[[(100, 100, 60)], [], [(400, 90, 70)]],
        rows_per_frame=[[(100, 100, 60, 60, 0.9)], [(100, 100, 60, 60, 0.9)],
                        [(400, 90, 70, 70, 0.9)]])
    rows = video_faces(vfile, str(out), 2.0, top=1)
    assert len(rows) == 1 and (out / 'crop_000.jpg').is_file()
    assert not (out / 'crop_001.jpg').exists()


def test_faces_none_found_no_sheet(monkeypatch, tmp_path):
    """Ни одного лица — пустой список и никаких листов."""
    out = tmp_path / 'faces'
    vfile = _faces_env(monkeypatch, tmp_path,
                       patches_per_frame=[[], []], rows_per_frame=[None, None])
    assert video_faces(vfile, str(out), 2.0) == []
    assert not (out / 'faces_sheet.jpg').exists()


def test_faces_default_dir_next_to_video(monkeypatch, tmp_path):
    """Без `out` кропы и лист живут в `<видео>.faces/` рядом с видео."""
    vfile = _faces_env(monkeypatch, tmp_path,
                       patches_per_frame=[[(100, 100, 60)]],
                       rows_per_frame=[[(100, 100, 60, 60, 0.9)]])
    [row] = video_faces(vfile, '', 2.0)
    out = tmp_path / 'v.mp4.faces'
    assert Path(row['path']).parent == out and out.is_dir()
    assert row['sheet'] == str(out / 'faces_sheet.jpg')


def test_faces_min_side_cuts_small_faces(monkeypatch, tmp_path):
    """`min_side` отсекает и пристойные было лица: 80 px требует — 60/70 px мимо."""
    out = tmp_path / 'faces'
    vfile = _faces_env(
        monkeypatch, tmp_path,
        patches_per_frame=[[(100, 100, 60)], [(400, 90, 70)]],
        rows_per_frame=[[(100, 100, 60, 60, 0.9)], [(400, 90, 70, 70, 0.9)]])
    assert video_faces(vfile, str(out), 2.0, min_side=80) == []


# ————— CLI —————

def test_cli_duration_prints_seconds(monkeypatch, capsys):
    monkeypatch.setattr(video, 'video_duration', lambda v: 42.5)
    assert video_main(['duration', 'x.mp4']) == 0
    assert capsys.readouterr().out.strip() == '42.5'


def test_cli_frames_maps_flags_and_lists_rows(monkeypatch, capsys):
    seen = {}

    def fake(video_, every, out, width):
        seen['args'] = (video_, every, out, width)
        return [{'path': 'p1.jpg', 'sec': 0.0}, {'path': 'p2.jpg', 'sec': 2.0}]

    monkeypatch.setattr(video, 'video_frames', fake)
    video_main(['frames', 'v.mp4', '--every', '1.5', '--out', 'o', '--width', '640'])
    assert seen['args'] == ('v.mp4', 1.5, 'o', 640)
    out = capsys.readouterr().out
    assert out.splitlines() == ['    0.0 p1.jpg', '    2.0 p2.jpg']


def test_cli_frames_without_frames_says_so(monkeypatch, capsys):
    monkeypatch.setattr(video, 'video_frames', lambda *a: [])
    video_main(['frames', 'v.mp4'])
    assert capsys.readouterr().out.strip() == 'кадров нет'


def test_cli_faces_prints_rows_and_sheet_once(monkeypatch, capsys):
    rows = [{'path': 'c0.jpg', 'sec': 2.0, 'score': 940, 'box': (1, 2, 93), 'sheet': 'sheet.jpg'},
            {'path': 'c1.jpg', 'sec': 4.0, 'score': 500, 'box': (3, 4, 99), 'sheet': ''}]
    monkeypatch.setattr(video, 'video_faces', lambda *a: rows)
    video_main(['faces', 'v.mp4', '--top', '2', '--min', '50'])
    out = capsys.readouterr().out
    assert 'score    940  c0.jpg' in out and 'score    500  c1.jpg' in out
    assert out.count('лист:') == 1 and 'лист: sheet.jpg' in out


def test_cli_faces_no_faces(monkeypatch, capsys):
    monkeypatch.setattr(video, 'video_faces', lambda *a: [])
    video_main(['faces', 'v.mp4'])
    out = capsys.readouterr().out
    assert out.strip() == 'лиц не найдено' and 'лист:' not in out


def test_cli_defaults_passed_through(monkeypatch):
    """Дефолты argparse — те же, что у функций: every 2.0, top 12, min 40."""
    seen = {}

    def record(key):
        def fake(*a):
            seen[key] = a
            return []
        return fake

    monkeypatch.setattr(video, 'video_frames', record('f'))
    monkeypatch.setattr(video, 'video_faces', record('g'))
    video_main(['frames', 'v.mp4'])
    video_main(['faces', 'v.mp4'])
    assert seen['f'] == ('v.mp4', 2.0, '', 0)
    assert seen['g'] == ('v.mp4', '', 2.0, 12, 40)


def test_cli_without_subcommand_exits():
    with pytest.raises(SystemExit):
        video_main([])
