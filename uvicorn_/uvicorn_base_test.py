"""Тесты `uvicorn_base`: базовый путь для шаблонов — ведущий слэш, без хвостового (офлайн).

Константа считается на импорте из `BASE_PATH`, поэтому каждый тест пересобирает
модуль через `importlib.reload` с подставной переменной окружения и возвращает
импортное состояние обратно — другие тесты видят исходный снимок.
"""
import importlib

import uvicorn_.uvicorn_base as base_mod


def _path_with(monkeypatch, value) -> str:
    """Пересчитать `UVICORN_BASE_PATH` под заданный BASE_PATH; состояние — вернуть."""
    monkeypatch.setenv('BASE_PATH', value)
    try:
        importlib.reload(base_mod)
        return base_mod.uvicorn_base_path()
    finally:
        monkeypatch.undo()
        importlib.reload(base_mod)


def test_uvicorn_base_empty_means_root(monkeypatch):
    """Пустой BASE_PATH — панель в корне домена: пустая строка, не '/'."""
    assert _path_with(monkeypatch, '') == ''


def test_uvicorn_base_adds_leading_slash(monkeypatch):
    """Голый «dating» получает ведущий слэш: в шаблонах пишется `{{ base }}/static`."""
    assert _path_with(monkeypatch, 'dating') == '/dating'


def test_uvicorn_base_keeps_explicit_slash(monkeypatch):
    """Уже ведущий слэш не удваивается."""
    assert _path_with(monkeypatch, '/dating') == '/dating'


def test_uvicorn_base_strips_trailing_slash(monkeypatch):
    """Хвостовой слэш срезается: `{{ base }}/static` дал бы `//static` — чужой хост."""
    assert _path_with(monkeypatch, '/dating/') == '/dating'
    assert _path_with(monkeypatch, '//dating//') == '/dating'


def test_uvicorn_base_ignores_surrounding_spaces(monkeypatch):
    """Пробелы вокруг значения (следы .env) не попадают в путь."""
    assert _path_with(monkeypatch, '  /dating/  ') == '/dating'


def test_uvicorn_base_bare_slash_is_root(monkeypatch):
    """Один слэш после нормализации — пусто: путь в корень, а не '/'+''."""
    assert _path_with(monkeypatch, '/') == ''


def test_uvicorn_base_keeps_inner_slashes(monkeypatch):
    """Внутренние слэши — часть пути (многоуровневый префикс), их не трогать."""
    assert _path_with(monkeypatch, '/a/b') == '/a/b'


def test_uvicorn_base_accessors_agree(monkeypatch):
    """Функция и константа — одно значение: шаблоны и код не разъедутся."""
    monkeypatch.setenv('BASE_PATH', '/dating/')
    importlib.reload(base_mod)
    try:
        assert base_mod.UVICORN_BASE_PATH == base_mod.uvicorn_base_path() == '/dating'
    finally:
        monkeypatch.undo()
        importlib.reload(base_mod)
