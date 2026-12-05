"""Тесты вердикта коллекции: журнал манифеста -> «закрыто / добить / нет кадров» — офлайн.

Оба файла персоны пишутся в tmp_path: `scenes.dataset.json` (что должно) и
`collection/manifest.json` (что нагенерено). Живой фермы нет — проверяется только
состояние, которое собирает `comfyui_collection_status`.
"""
import json

from comfyui_.comfyui_collection import comfyui_collection_status


def _persona(tmp_path, scenes, rows):
    """Каталог персоны: датасет сцен плюс манифест-журнал рядом."""
    (tmp_path / 'collection').mkdir()
    (tmp_path / 'scenes.dataset.json').write_text(json.dumps(scenes), encoding='utf-8')
    (tmp_path / 'collection' / 'manifest.json').write_text(json.dumps(rows), encoding='utf-8')
    return tmp_path


def test_all_passed_scenes_closed_without_warnings(tmp_path):
    """Каждая сцена с pass-строкой — закрыта; хвостов «добить» и «нет» нет вовсе."""
    d = _persona(tmp_path, [{'id': 'a'}, {'id': 'b'}],
                 [{'scene': 'a', 'score': 0.71, 'pass': True},
                  {'scene': 'b', 'score': 0.55, 'pass': True}])
    assert comfyui_collection_status(d) == 'коллекция закрыла 2/2'


def test_failed_scene_shown_as_weak_with_best_score(tmp_path):
    """Проваленная сцена — в «добить seed+1000» с лучшим скором, не с первым."""
    d = _persona(tmp_path, [{'id': 'a'}, {'id': 'b'}],
                 [{'scene': 'a', 'score': 0.80, 'pass': True},
                  {'scene': 'b', 'score': 0.31, 'pass': False},
                  {'scene': 'b', 'score': 0.44, 'pass': False}])
    got = comfyui_collection_status(d)
    assert got == 'коллекция закрыла 1/2; добить seed+1000: b (лучший 0.44)'


def test_scene_without_rows_is_missing_not_weak(tmp_path):
    """Ни одной строки в манифесте — «кадров нет вовсе», а не «слабо»."""
    d = _persona(tmp_path, [{'id': 'a'}, {'id': 'gone'}],
                 [{'scene': 'a', 'score': 0.6, 'pass': True}])
    got = comfyui_collection_status(d)
    assert got == 'коллекция закрыла 1/2; кадров нет вовсе: gone'


def test_faceless_scene_closed_by_any_row_without_score(tmp_path):
    """Безлицую сцену (строк без скора) закрывает любая строка; скор не печатается."""
    d = _persona(tmp_path, [{'id': 'a'}], [{'scene': 'a', 'score': None}])
    assert comfyui_collection_status(d) == 'коллекция закрыла 1/1'


def test_passed_scene_reports_best_score_including_failed_attempts(tmp_path):
    """Среди попыток есть проваленная — закрытая сцена всё равно показывает максимум."""
    d = _persona(tmp_path, [{'id': 'a'}],
                 [{'scene': 'a', 'score': 0.40, 'pass': False},
                  {'scene': 'a', 'score': 0.66, 'pass': True}])
    assert comfyui_collection_status(d) == 'коллекция закрыла 1/1'


def test_empty_collection_counts_zero_of_all(tmp_path):
    """Ни одной строки при нескольких сценах — 0/N и все сцены в «нет вовсе»."""
    d = _persona(tmp_path, [{'id': 'a'}, {'id': 'b'}], [])
    got = comfyui_collection_status(d)
    assert got == 'коллекция закрыла 0/2; кадров нет вовсе: a, b'


def test_both_tails_listed_in_fixed_order(tmp_path):
    """Слабые и пропавшие — в порядке датасета, обе ветки в одной строке."""
    d = _persona(tmp_path, [{'id': 'weak'}, {'id': 'ok'}, {'id': 'gone'}],
                 [{'scene': 'weak', 'score': 0.2, 'pass': False},
                  {'scene': 'ok', 'score': 0.9, 'pass': True}])
    got = comfyui_collection_status(d)
    assert got == ('коллекция закрыла 1/3; добить seed+1000: weak (лучший 0.20); '
                   'кадров нет вовсе: gone')
