"""Тесты `body_`: задание модели, разбор ответа, сведение кадров — офлайн, vision подставной."""
import asyncio
import json
import sys
from types import SimpleNamespace

import pytest

from image_.body_.body_ import (BODY_CORE_FIELDS, BODY_FRAME_FIELDS, BODY_NOT_VISIBLE,
                                _body_json, _body_merge, _body_prompt,
                                body_passport, body_passport_wait)


async def _no_sleep(_delay):
    """Мгновенный сон: второй заход кадра не должен стоить тесту двух секунд."""


def _vision(monkeypatch, answer):
    """Подмена ленивого `ai_vision_describe`: answer(bytes, n) -> str, может бросить.

    Возвращает журнал вызовов [{image, prompt, model}] — по нему видно, какой кадр
    чем читался и доходит ли имя модели до визии.
    """
    calls = []

    async def describe(image_bytes, prompt, model_name=''):
        calls.append({'image': image_bytes, 'prompt': prompt, 'model': model_name})
        return answer(image_bytes, len(calls))

    # сам `ai_vision` тянет реестр провайдеров и httpx — в подмену кладём только нужное
    monkeypatch.setitem(sys.modules, 'ai.vision.ai_vision',
                        SimpleNamespace(ai_vision_describe=describe))
    monkeypatch.setattr(asyncio, 'sleep', _no_sleep)
    return calls


# ————— задание модели —————

def test_prompt_offers_every_field_with_closed_dictionary():
    """Каждое поле паспорта назван в задании вместе со своим словарём и «не видно»."""
    p = _body_prompt()
    fields = {**BODY_CORE_FIELDS, **BODY_FRAME_FIELDS}
    for field, vals in fields.items():
        assert f'{field}: ' in p
        assert ' | '.join(vals + [BODY_NOT_VISIBLE]) in p
    # плюс «не видно» в поясняющей фразе — если счёт разойдётся, поле потеряло вариант
    assert p.count(BODY_NOT_VISIBLE) == len(fields) + 1


def test_prompt_never_offers_height():
    """Роста в паспорте нет никогда: задание не должно подсовывать его моделью."""
    p = _body_prompt()
    assert 'рост:' not in p and 'height:' not in p


# ————— разбор ответа —————

def test_json_fenced_answer_is_cleaned_and_filtered():
    """Огранка ```json и ключи вне словарей не проходят в паспорт."""
    raw = ('Вот оценка:\n```json\n' + json.dumps(
        {'silhouette': 'песочные часы', 'framing': 'весь силуэт',
         'height_cm': 170, 'comment': 'догадка модели'}, ensure_ascii=False)
        + '\n```')
    assert _body_json(raw) == {'silhouette': 'песочные часы',
                               'framing': 'весь силуэт'}


def test_json_plain_object_without_fences():
    """Голый объект без пояснений читается как есть."""
    assert _body_json('{"volume": "стройное"}') == {'volume': 'стройное'}


def test_json_without_object_names_the_failure():
    """Ответ не-JSON — ValueError с началом ответа, а не молчаливый пустой паспорт."""
    with pytest.raises(ValueError, match='не ответила JSON'):
        _body_json('На фото не видно фигуру целиком')


def test_json_broken_object_names_the_failure():
    """Обрезанный JSON — ValueError с причиной разбора."""
    with pytest.raises(ValueError, match='не разобрался'):
        _body_json('{"volume": стройное}')


# ————— сведение кадров —————

def test_merge_all_frames_agree():
    """Совпавшие кадры — те же значения, конфликтов нет."""
    merged, conflicts = _body_merge(
        [{'volume': 'стройное', 'framing': 'весь силуэт'},
         {'volume': 'стройное', 'framing': 'весь силуэт'}])
    assert merged == {'volume': 'стройное', 'framing': 'весь силуэт'}
    assert conflicts == {}


def test_merge_core_majority_wins_but_conflict_is_logged():
    """Большинство кадров core-поля берётся, а спор кадрируется в conflicts."""
    merged, conflicts = _body_merge(
        [{'volume': 'стройное'}, {'volume': 'стройное'}, {'volume': 'среднее'}])
    assert merged['volume'] == 'стройное'
    assert conflicts['volume'] == sorted(['стройное', 'среднее'])


def test_merge_core_tie_becomes_not_visible():
    """Ничья в core-поле — «не видно», а не правдоподобная выдумка."""
    merged, conflicts = _body_merge([{'build': 'хрупкое'}, {'build': 'крупное'}])
    assert merged['build'] == BODY_NOT_VISIBLE
    assert conflicts['build'] == sorted(['хрупкое', 'крупное'])


def test_merge_frame_field_takes_worst_reading():
    """Оговорка кадра мотается худшим (сильнее всего мешающим сверке) чтением кадров."""
    merged, conflicts = _body_merge(
        [{'coverage': 'облегающая'}, {'coverage': 'скрывающая'}])
    assert merged['coverage'] == 'скрывающая'
    assert 'coverage' in conflicts


def test_merge_frame_invisible_beats_any_reading():
    """Один «невидимый» кадр обесценивает показания соседних по оговорке."""
    merged, _ = _body_merge([{'framing': 'весь силуэт'}, {'framing': BODY_NOT_VISIBLE}])
    assert merged['framing'] == BODY_NOT_VISIBLE


def test_merge_ignores_empty_values():
    """Пустое значение поля — это «кадр не сказал», а не чтение и не спор."""
    merged, conflicts = _body_merge([{'volume': 'стройное'}, {'volume': ''}])
    assert merged == {'volume': 'стройное'} and conflicts == {}


def test_merge_drops_field_absent_in_every_frame():
    """Поле, которого нет ни в одном кадре, не появляется в паспорте."""
    merged, conflicts = _body_merge([{}, {}])
    assert merged == {} and conflicts == {}


# ————— passport по файлам (vision подставной) —————

def test_passport_merges_frames_and_passes_model(tmp_path, monkeypatch):
    """Два кадра прочитаны и сведены; путь, байты, задание и имя модели доходят до визии."""
    (tmp_path / 'a.jpg').write_bytes(b'AAA')
    (tmp_path / 'b.jpg').write_bytes(b'BBB')
    answer = json.dumps({'silhouette': 'груша', 'framing': 'по пояс'},
                        ensure_ascii=False)
    calls = _vision(monkeypatch, lambda data, n: answer)

    res = asyncio.run(body_passport([str(tmp_path / 'a.jpg'), str(tmp_path / 'b.jpg')],
                                    model_name='gx10/test'))

    assert res['success'] is True
    assert res['passport']['silhouette'] == 'груша'
    assert res['conflicts'] == {}
    assert [f['path'] for f in res['frames']] == [str(tmp_path / 'a.jpg'),
                                                  str(tmp_path / 'b.jpg')]
    assert [c['image'] for c in calls] == [b'AAA', b'BBB']
    assert all(c['model'] == 'gx10/test' for c in calls)
    assert calls[0]['prompt'] == _body_prompt()


def test_passport_flaky_frame_gets_a_second_try(tmp_path, monkeypatch):
    """Сетевой сбой кадра — один повтор; прогон из-за него не тонет."""
    (tmp_path / 'a.jpg').write_bytes(b'A')
    (tmp_path / 'b.jpg').write_bytes(b'B')
    tries = {}

    def answer(data, n):
        tries[data] = tries.get(data, 0) + 1
        if data == b'A' and tries[data] == 1:
            raise TimeoutError('сетевой сбой')
        return json.dumps({'volume': 'среднее'}, ensure_ascii=False)

    calls = _vision(monkeypatch, answer)
    res = asyncio.run(body_passport([str(tmp_path / 'a.jpg'), str(tmp_path / 'b.jpg')]))

    assert res['success'] is True
    assert len(calls) == 3  # a, a (повтор), b
    assert 'error' not in res['frames'][0]


def test_passport_all_frames_failed_lists_every_path(tmp_path, monkeypatch):
    """Ни один кадр не прочитан — success=false с путём и причиной каждого."""
    (tmp_path / 'a.jpg').write_bytes(b'A')

    def answer(data, n):
        raise RuntimeError('boom')

    _vision(monkeypatch, answer)
    res = asyncio.run(body_passport([str(tmp_path / 'a.jpg')]))

    assert res['success'] is False and 'passport' not in res
    assert 'RuntimeError: boom' in res['error']
    assert str(tmp_path / 'a.jpg') in res['error']


def test_passport_wait_sync_wrapper(tmp_path, monkeypatch):
    """Синхронный вход для CLI: тот же результат без своего цикла событий."""
    (tmp_path / 'a.jpg').write_bytes(b'A')
    _vision(monkeypatch, lambda data, n: json.dumps({'waist': 'выражен'}))
    res = body_passport_wait([str(tmp_path / 'a.jpg')])
    assert res['success'] is True and res['passport'] == {'waist': 'выражен'}
