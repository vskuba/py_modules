"""`qdrant__test`: слой Qdrant офлайн — клиент и энкодеры подставлены, правила наши.

Стратегия: живой Qdrant и fastembed-веса недоступны, поэтому подменяем
`AsyncQdrantClient` (в модуле — fastembed в `sys.modules` до импорта) двойником с
записью вызовов. Проверяем то, что в живую видно только по тихой порче данных:
детерминированные UUID точек, разнос фильтров на `must`/`should`, защита от
полной очистки коллекции, расщепление `tags`, имена векторов из схемы коллекции.
"""
import asyncio
import os
import sys
import types
import uuid
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import qdrant_` спотыкается
# о соседний `qdrant_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

# fastembed может быть не установлен (веса тянуть всё равно нельзя); заглушка
# ставится до импорта модуля, а её конструкторы падают — чтобы ни один тест
# случайно не инициализировал настоящий энкодер.
if 'fastembed' not in sys.modules:
    _stub = types.ModuleType('fastembed')

    class _NoModel:
        def __init__(self, *args, **kwargs):
            raise AssertionError('энкодеры в тестах инициализирует только monkeypatch')

    _stub.TextEmbedding = _NoModel
    _stub.SparseTextEmbedding = _NoModel
    sys.modules['fastembed'] = _stub

import qdrant_.qdrant_ as mod
from qdrant_client.http import models


# ————— двойники —————


class _Arr:
    """Мини-`numpy.array`: только `.tolist()`, как у реальных выходов fastembed."""

    def __init__(self, items):
        self._items = list(items)

    def tolist(self):
        return list(self._items)


class _SparseOut:
    def __init__(self, indices, values):
        self.indices = _Arr(indices)
        self.values = _Arr(values)


class _Encoder:
    def __init__(self, out):
        self._out = out

    def embed(self, texts):
        yield self._out


class _NamedVectors:
    """Как `VectorsConfig` у именованных векторов: есть атрибут `.map`."""

    def __init__(self, mapping):
        self.map = mapping


class _Params:
    def __init__(self, vectors, sparse):
        self.vectors = vectors
        self.sparse_vectors = sparse


class _ColInfo:
    def __init__(self, vectors, sparse):
        self.config = types.SimpleNamespace(params=_Params(vectors, sparse))


class FakeClient:
    """Клиент Qdrant с записью вызовов: `self.calls` — имена, `self.kwargs` — по имени."""

    def __init__(self, exists=True, col_info=None, points=(), add_error=None):
        self.calls = []
        self.kwargs = {}
        self.exists = exists
        self.col_info = col_info or _ColInfo(
            _NamedVectors({'fast-dense-multilingual': {}}),
            {'fast-sparse-bm25-ILg2yS': {}},
        )
        self.points = list(points)
        self.add_error = add_error

    # fastembed-обвязка высокого уровня зовётся синхронно
    def set_model(self, model):
        self.kwargs.setdefault('set_model', []).append(model)

    def set_sparse_model(self, model):
        self.kwargs.setdefault('set_sparse_model', []).append(model)

    async def add(self, **kwargs):
        self.calls.append('add')
        self.kwargs['add'] = kwargs
        if self.add_error:
            raise self.add_error

    async def collection_exists(self, name):
        self.calls.append('collection_exists')
        return self.exists

    async def get_collection(self, name):
        self.calls.append('get_collection')
        return self.col_info

    async def query_points(self, **kwargs):
        self.calls.append('query_points')
        self.kwargs['query_points'] = kwargs
        return types.SimpleNamespace(points=list(self.points))

    async def delete(self, **kwargs):
        self.calls.append('delete')
        self.kwargs['delete'] = kwargs
        return {'status': 'ok'}


METADATA = {
    'id': {'table_name': 'fact'},
    'document_id': {'table_name': 'fact'},
    'owner_id': {'table_name': 'fact'},
    'tags': {'table_name': 'fact'},
    'score': {'table_name': 'fact'},       # fact, но не `_id`/`id`/`document_id`/`tags`
    'category': {'table_name': 'girl'},    # чужая таблица
}


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """Журнал модуля глушим: проверка идёт по структурированным данным, не по логам."""
    monkeypatch.setattr(mod, 'logger_info', lambda msg, **kw: None)


@pytest.fixture
def client(monkeypatch):
    """Модуль думает, что клиент уже создан синглтоном; на деле — подделка."""
    fake = FakeClient()
    monkeypatch.setattr(mod, '_qdrant_db_get_client', lambda: fake)
    return fake


def _patch_encoders(monkeypatch):
    monkeypatch.setattr(mod, '_init_encoders', lambda: None)
    monkeypatch.setattr(mod, 'dense_encoder', _Encoder(_Arr([0.1, 0.2, 0.3])))
    monkeypatch.setattr(mod, 'sparse_encoder', _Encoder(_SparseOut([1, 2], [0.5, 0.25])))


# ————— импорт и синглтон клиента —————


def test_import_forces_huggingface_offline():
    """Модуль при импорте запрещает скачивание весов: HF_HUB_OFFLINE=1, иначе первый
    вызов на машине без кэша уйдёт в сеть."""
    assert os.environ.get('HF_HUB_OFFLINE') == '1'
    assert os.environ.get('HF_HUB_DISABLE_SYMLINKS_WARNING') == '1'


def test_client_is_singleton_built_once(monkeypatch):
    """`_qdrant_db_get_client` создаёт клиента ровно один раз и переиспользует его."""
    built = []

    class CountingClient:
        def __init__(self, *args, **kwargs):
            built.append((args, kwargs))

    monkeypatch.setattr(mod, 'AsyncQdrantClient', CountingClient)
    monkeypatch.setattr(mod, 'qdrant_client', None)
    try:
        first = mod._qdrant_db_get_client()
        second = mod._qdrant_db_get_client()
        assert first is second
        assert len(built) == 1
        assert built[0] == ((), {'host': 'qdrant', 'port': 6333})
    finally:
        mod.qdrant_client = None


# ————— qdrant_save: payloads и детерминированные id —————


def test_save_deterministic_ids_and_payloads(client):
    """id точки = uuid5 от `fact_id_<mysql id>` — повторная отдача того же факта
    перезаписывает свою точку, а не плодит дубли; `document` идёт в docs, а не в payload."""
    data = [
        {'id': 42, 'document': 'текст один', 'tags': 'a, b ,,', 'category': 'x'},
        {'id': 43, 'document': 'текст два', 'tags': ['p', 'q'], 'category': 'y'},
    ]
    count = asyncio.run(mod.qdrant_save('facts', {'tags': {}, 'category': {}}, data))

    assert count == 2
    added = client.kwargs['add']
    assert added['ids'] == [
        str(uuid.uuid5(uuid.NAMESPACE_DNS, 'fact_id_42')),
        str(uuid.uuid5(uuid.NAMESPACE_DNS, 'fact_id_43')),
    ]
    assert added['documents'] == ['текст один', 'текст два']
    # строка tags режется по запятой с пробелами и пустотами, список — как есть
    assert added['metadata'][0]['tags'] == ['a', 'b']
    assert added['metadata'][1]['tags'] == ['p', 'q']
    # document в payload не дублируется, остальные поля проходят
    assert 'document' not in added['metadata'][0]
    assert added['metadata'][0]['category'] == 'x'
    # высокий API клиента сам кодирует тексты — модели обязаны быть названы
    assert client.kwargs['set_model'] == [mod.EMBEDDING_MODEL]
    assert client.kwargs['set_sparse_model'] == [mod.SPARSE_MODEL]


def test_save_without_mysql_id_falls_back_to_doc_hash(client):
    """Без `id` точка всё равно детерминированная: uuid5 от текста документа."""
    data = [{'document': 'просто текст без айди'}]
    asyncio.run(mod.qdrant_save('facts', {}, data))

    assert client.kwargs['add']['ids'] == [
        str(uuid.uuid5(uuid.NAMESPACE_DNS, 'fact_doc_hash_просто текст без айди'))
    ]


def test_save_id_zero_uses_doc_hash_fallback(client):
    """id=0 — не mysql-идентификатор, иначе нулевые точки всех таблиц слились бы в одну."""
    data = [{'id': 0, 'document': 'текст'}]
    asyncio.run(mod.qdrant_save('facts', {}, data))

    assert client.kwargs['add']['ids'] == [
        str(uuid.uuid5(uuid.NAMESPACE_DNS, 'fact_doc_hash_текст'))
    ]


def test_save_missing_document_names_index(client):
    """Нет обязательного `document` — KeyError с индексом объекта, а не тихий пропуск."""
    data = [{'id': 1, 'document': 'есть'}, {'id': 2, 'tags': 'a'}]
    with pytest.raises(KeyError, match='под индексом 1'):
        asyncio.run(mod.qdrant_save('facts', {}, data))
    assert client.calls == []  # до вставки дело не дошло


def test_save_missing_metadata_field_names_field_and_index(client):
    """Поле заявлено в метаданных, но отсутствует в объекте — явная ошибка синхронизации."""
    data = [{'document': 'т', 'category': 'x'}, {'document': 'т2'}]
    with pytest.raises(KeyError, match="'category'"):
        asyncio.run(mod.qdrant_save('facts', {'category': {}}, data))
    assert client.calls == []


def test_save_add_failure_becomes_runtime_error(client):
    """Сбой вставки не проглатывается и не голый traceback: RuntimeError с причиной."""
    client.add_error = ValueError('collection is read-only')
    with pytest.raises(RuntimeError, match='Qdrant заблокировал пакетную вставку'):
        asyncio.run(mod.qdrant_save('facts', {}, [{'document': 'т'}]))


# ————— qdrant_search: распределение must/should —————


def _run_search(monkeypatch, client, metadata_filter, limit=5):
    _patch_encoders(monkeypatch)
    result = asyncio.run(mod.qdrant_search('запрос', 'facts', METADATA, metadata_filter,
                                          limit=limit))
    return client.kwargs['query_points'], result


def test_search_missing_collection_returns_empty(client, monkeypatch):
    """Нет коллекции — пустой список и ни одного запроса дальше проверки наличия."""
    client.exists = False
    _patch_encoders(monkeypatch)
    assert asyncio.run(mod.qdrant_search('q', 'facts', METADATA, {'id': 1})) == []
    assert client.calls == ['collection_exists']


def test_search_system_fields_must_others_should(monkeypatch, client):
    """Системные поля таблицы fact (`_id`, `id`, `document_id`, `tags`) сужают выдачу
    через must; всё остальное — только should, то есть порядок, а не фильтр."""
    kwargs, result = _run_search(monkeypatch, client, {
        'id': 7, 'owner_id': [1, 2], 'tags': ['a'],   # must
        'score': 5, 'category': 'cute',               # should
        'unknown_field': 9,                           # нет в метаданных — пропускается
        'document_id': None,                          # None — пропускается
    }, limit=3)

    filt = kwargs['prefetch'][0].filter
    assert {c.key for c in filt.must} == {'id', 'owner_id', 'tags'}
    assert {c.key for c in filt.should} == {'score', 'category'}
    by_key = {c.key: c.match for c in filt.must}
    assert isinstance(by_key['id'], models.MatchValue) and by_key['id'].value == 7
    assert isinstance(by_key['owner_id'], models.MatchAny) and by_key['owner_id'].any == [1, 2]
    # пустых секций в фильтре не бывает
    assert _run_search(monkeypatch, client, {'score': 1})[0]['prefetch'][0].filter.must is None


def test_search_prefetch_hybrid_rrf(monkeypatch, client):
    """Гибрид: два префетча (плотный + BM25) с удвоенным лимитом, склейка RRF,
    на выходе — точки ответа как есть."""
    client.points = ['p1', 'p2']
    kwargs, result = _run_search(monkeypatch, client, {'id': 7}, limit=4)

    assert result == ['p1', 'p2']
    dense, sparse = kwargs['prefetch']
    assert kwargs['query'].fusion == models.Fusion.RRF
    assert kwargs['limit'] == 4
    assert dense.limit == sparse.limit == 8
    assert dense.query == [0.1, 0.2, 0.3]
    assert dense.using == 'fast-dense-multilingual'
    assert sparse.using == 'fast-sparse-bm25-ILg2yS'
    assert sparse.query.indices == [1, 2] and sparse.query.values == [0.5, 0.25]
    assert dense.filter == sparse.filter  # один и тот же фильтр на оба префетча


def test_search_vector_names_from_collection_scheme(monkeypatch, client):
    """Имена векторов берутся из схемы коллекции: dict у dense — тоже работает,
    у sparse без схемы — прежнее имя по умолчанию."""
    client.col_info = _ColInfo({'vec-a': {}, 'vec-b': {}}, None)
    kwargs, _ = _run_search(monkeypatch, client, {'id': 1})
    assert kwargs['prefetch'][0].using == 'vec-a'
    assert kwargs['prefetch'][1].using == 'fast-sparse-bm25'


# ————— qdrant_remove_by: защита от полной очистки —————


def test_remove_missing_collection_no_delete(client):
    """Нет коллекции — None и ни одного вызова delete."""
    client.exists = False
    assert asyncio.run(mod.qdrant_remove_by('facts', METADATA, {'id': 1})) is None
    assert client.calls == ['collection_exists']


def test_remove_empty_filter_blocks_wipe(client):
    """Фильтр из None/неизвестных полей — это пустой фильтр; удаление без него
    стёрло бы коллекцию целиком."""
    assert asyncio.run(mod.qdrant_remove_by('facts', METADATA, {'id': None,
                                                                'ghost': 1})) is None
    assert 'delete' not in client.kwargs


def test_remove_all_conditions_are_must_and(client):
    """Все фильтры удаителя — must (логическое «И»); список разворачивается в
    несколько условий, значения одиночные — MatchValue."""
    out = asyncio.run(mod.qdrant_remove_by('facts', METADATA,
                                          {'id': 5, 'tags': ['a', 'b'], 'category': 'x'}))
    assert out == {'status': 'ok'}
    must = client.kwargs['delete']['points_selector'].filter.must
    assert [(c.key, c.match.value) for c in must] == [
        ('id', 5), ('tags', 'a'), ('tags', 'b'), ('category', 'x'),
    ]
