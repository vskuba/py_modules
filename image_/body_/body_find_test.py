"""Тесты `body_find`: ранг, усреднение кадров поста, скип, лента без исходников — офлайн (инста и паспорта подставные)."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import image_.body_.body_find as bf
from image_.body_.body_find import body_find

SRC = {'silhouette': 'песочные часы', 'volume': 'стройное', 'build': 'среднее',
       'waist': 'выражен', 'shoulders_vs_hips': 'равны', 'legs_vs_torso': 'равны',
       'muscle': 'гладко'}
NEAR = dict(SRC, volume='среднее')      # сосед шкалы полноты: оценка 0.9
FAR = dict(SRC, silhouette='яблоко')    # спор силуэта: оценка 0.7


def _insta(monkeypatch, batches):
    """Подмена `web_.web_insta`: лента по URL, батчи скачивания по порядку вызова; сети нет."""
    seen = {'urls': [], 'concurrency': []}
    queue = list(batches)

    async def posts(url):
        seen['urls'].append(url)
        return [{'pk': 'post'}]

    async def download(_posts, out, concurrency=6):
        seen['concurrency'].append(concurrency)
        return queue.pop(0)

    monkeypatch.setitem(sys.modules, 'web_.web_insta',
                        SimpleNamespace(web_insta_posts=posts,
                                        web_insta_download=download))
    return seen


def _passport(monkeypatch, candidates, src_ok=True):
    """Подмена `body_passport`: исходники -> SRC, файл кадра -> паспорт из candidates.

    Значение candidates: dict — что кадр «прочитался» в этот паспорт,
    str — кадр не прочитан, вот текст ошибки.
    """
    calls = {'source': [], 'frame': []}

    async def fake(paths, model_name=''):
        name = Path(paths[0]).name if paths else ''
        if name in candidates:
            calls['frame'].append((paths[0], model_name))
            p = candidates[name]
            return ({'success': True, 'passport': p, 'conflicts': {}}
                    if isinstance(p, dict) else {'success': False, 'error': p})
        calls['source'].append((list(paths), model_name))
        return ({'success': True, 'passport': SRC, 'conflicts': {}} if src_ok
                else {'success': False, 'error': 'ни один кадр не прочитан'})

    monkeypatch.setattr(bf, 'body_passport', fake)
    return calls


def _row(name, pk):
    return {'file': name, 'pk': pk, 'taken_at': 1000 + ord(name[0])}


# ————— ранг по исходникам —————

def test_rank_sorted_by_score_and_truncated(monkeypatch):
    """Кандидаты отсортированы по сходству и обрезаны по limit; у вердикта есть пояснение."""
    _insta(monkeypatch, [[_row('a.jpg', 'p1'), _row('b.jpg', 'p2'), _row('c.jpg', 'p3')]])
    calls = _passport(monkeypatch, {'a.jpg': FAR, 'b.jpg': SRC, 'c.jpg': NEAR})

    res = asyncio.run(body_find(['src.jpg'], ['https://insta/prof'], limit=2))

    assert res['success'] is True
    assert res['passport'] == SRC and res['skipped'] == []
    assert [i['score'] for i in res['items']] == [1.0, 0.9]
    assert res['items'][0]['pk'] == 'p2'
    assert res['items'][0]['fields']  # полевое пояснение к вердикту приложено
    assert calls['source'] == [(['src.jpg'], '')]


def test_multi_frame_post_averages_its_frames(monkeypatch):
    """Пост с кадрами в ранге один — средний по своим кадрам, файлы все."""
    _insta(monkeypatch, [[_row('a.jpg', 'p1'), _row('b.jpg', 'p1'),
                          _row('c.jpg', 'p2')]])
    _passport(monkeypatch, {'a.jpg': FAR, 'b.jpg': SRC, 'c.jpg': NEAR})

    res = asyncio.run(body_find(['src.jpg'], ['u']))
    by_pk = {i['pk']: i for i in res['items']}

    assert by_pk['p1']['score'] == pytest.approx((0.7 + 1.0) / 2)
    assert len(by_pk['p1']['files']) == 2 and by_pk['p1']['files'][0].endswith('a.jpg')
    # p2 (0.9) выше усреднённого p1 (0.85)
    assert res['items'][0]['pk'] == 'p2'


def test_unreadable_frame_lands_in_skipped(tmp_path, monkeypatch):
    """Нечитаемый кадр кандидата не роняет прогон: он в skipped с путём и причиной."""
    _insta(monkeypatch, [[_row('good.jpg', 'p1'), _row('bad.jpg', 'p2')]])
    _passport(monkeypatch, {'good.jpg': SRC, 'bad.jpg': ' boom-причина'.strip()})

    res = asyncio.run(body_find(['src.jpg'], ['u'], out=str(tmp_path)))

    assert res['success'] is True
    assert [i['pk'] for i in res['items']] == ['p1']
    assert res['skipped'] == [f'{tmp_path / "bad.jpg"}: boom-причина']


def test_download_failures_filtered_from_rows(monkeypatch):
    """Строки с err — сбой скачивания, в сверку они не идут, но не мешают остальным."""
    _insta(monkeypatch, [[_row('a.jpg', 'p1'), {'err': 'HTTP 404', 'pk': 'p9'}]])
    _passport(monkeypatch, {'a.jpg': SRC})

    res = asyncio.run(body_find(['src.jpg'], ['u']))
    assert res['success'] is True and [i['pk'] for i in res['items']] == ['p1']


def test_sources_without_a_single_frame_fail(monkeypatch):
    """Ни одного скачанного кадра — прогон неудачен и это названо."""
    _insta(monkeypatch, [[{'err': 'HTTP 500', 'pk': 'x'}]])
    _passport(monkeypatch, {})

    res = asyncio.run(body_find(['src.jpg'], ['u']))
    assert res['success'] is False and 'ни одного кадра' in res['error']


def test_unreadable_sources_stop_the_run(monkeypatch):
    """Исходники не прочитаны — сверять нечем, ранг не считается вовсе."""
    _insta(monkeypatch, [])
    _passport(monkeypatch, {}, src_ok=False)

    res = asyncio.run(body_find(['src.jpg'], ['u']))
    assert res == {'success': False,
                   'error': 'исходники не прочитаны: ни один кадр не прочитан'}


# ————— лента без исходников —————

def test_without_photos_feed_listed_unscored(tmp_path, monkeypatch):
    """Без исходников — лента как есть: порядок ленты, score=None, полей нет."""
    _insta(monkeypatch, [[_row('a.jpg', 'p1'), _row('b.jpg', 'p2')]])
    calls = _passport(monkeypatch, {})

    res = asyncio.run(body_find([], ['u'], out=str(tmp_path)))

    assert res['success'] is True
    assert res['passport'] == {} and res['skipped'] == []
    assert [i['score'] for i in res['items']] == [None, None]
    assert res['items'][0]['files'] == [str(tmp_path / 'a.jpg')]
    assert res['items'][0]['fields'] == []
    assert calls['source'] == [] and calls['frame'] == []  # vision не звали вовсе


def test_empty_pk_falls_back_to_filename_stem(monkeypatch):
    """У строки скачивания без pk имя — хвост имени файла, а не пустая строка."""
    _insta(monkeypatch, [[{'file': 'ab12cd.jpg', 'pk': '', 'taken_at': 7}]])
    _passport(monkeypatch, {})

    res = asyncio.run(body_find([], ['u']))
    assert res['items'][0]['pk'] == 'ab12cd'


# ————— связка параметров —————

def test_several_sources_read_in_order_and_accumulate(monkeypatch):
    """Каждый URL читан один раз, кадры источников не теряются."""
    seen = _insta(monkeypatch, [[_row('a.jpg', 'p1')], [_row('b.jpg', 'p2')]])
    _passport(monkeypatch, {'a.jpg': SRC, 'b.jpg': NEAR})

    res = asyncio.run(body_find(['src.jpg'], ['u1', 'u2']))

    assert seen['urls'] == ['u1', 'u2']
    assert sorted(i['pk'] for i in res['items']) == ['p1', 'p2']


def test_model_and_concurrency_reach_the_workers(monkeypatch):
    """Имя модели доходит до паспортов, parallelity — до скачивания."""
    seen = _insta(monkeypatch, [[_row('a.jpg', 'p1')]])
    calls = _passport(monkeypatch, {'a.jpg': SRC})

    asyncio.run(body_find(['src.jpg'], ['u'], model_name='gx10/m', concurrency=3))

    assert seen['concurrency'] == [3]
    assert [m for _, m in calls['source']] == ['gx10/m']
    assert [m for _, m in calls['frame']] == ['gx10/m']
