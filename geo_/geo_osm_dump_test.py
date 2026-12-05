"""Тесты `geo_osm_dump`: разбор выгрузки и скачивание — офлайн, с подделками osmium и httpx.

`osmium` в окружении может не быть — он подменяется через `sys.modules` в обоих
направлениях: и когда разбирать надо, и когда надо проверить вежливый отказ.
Geofabrik — поддельный стриминговый клиент, файлы только в `tmp_path`.
"""
import asyncio
import os
import sys
import time
import types

import httpx
import pytest

import geo_.geo_osm_dump as mod
from geo_.geo_osm_address import GEO_OSM_ADDRESS_LIVING
from geo_.geo_osm_dump import geo_osm_dump_addresses, geo_osm_dump_fetch


# ————— подделки разбора osmium —————

class _Loc:
    def __init__(self, lat=None, lon=None, valid=True):
        self.lat, self.lon, self._valid = lat, lon, valid

    def valid(self):
        return self._valid


class _Nd:
    """Ссылка на узел контура (osmium `NodeRef`): годность — `nd.location.valid()`,
    координаты — `nd.lat`/`nd.lon` (проверялось на исходнике pyosmium 4.0)."""

    def __init__(self, lat=None, lon=None, valid=True):
        self.location = _Loc(lat, lon, valid)

    @property
    def lat(self):
        return self.location.lat if self.location.valid() else None

    @property
    def lon(self):
        return self.location.lon if self.location.valid() else None


class _Obj:
    """Объект выгрузки: узел (`is_node`) или контур дома со списком узлов."""

    def __init__(self, tags, node=None, nodes=None):
        self.tags, self._node, self.nodes = tags, node, nodes or []

    def is_node(self):
        return self._node is not None

    @property
    def location(self):
        return self._node


class _Processor:
    """Поток-подделка: помнит вызовы — `with_locations` без него контуры оставляют без центров."""

    def __init__(self, objects, box):
        self._objects, self.box = objects, box

    def __call__(self, path, options):
        self.box.append(('path', path, options))
        return self

    def with_locations(self):
        self.box.append(('locations',))
        return self

    def with_filter(self, flt):
        self.box.append(('filter', flt))
        return self

    def __iter__(self):
        return iter(self._objects)


def _fake_osmium(objects, box):
    """Минимум пакета: FileProcessor-цепочка, флаги osm, KeyFilter."""
    return types.SimpleNamespace(
        osm=types.SimpleNamespace(NODE=1, WAY=2),
        filter=types.SimpleNamespace(KeyFilter=lambda key: ('keyfilter', key)),
        FileProcessor=_Processor(objects, box))


def _objects():
    """Узел-дом, адресная точка, «other»-контур, и три бракованных объекта."""
    return [
        _Obj({'addr:street': 'Теремська вулиця', 'addr:housenumber': '12',
              'addr:city': 'Київ', 'addr:postcode': '01001',
              'building': 'residential'}, node=_Loc(50.45, 30.52)),
        _Obj({'addr:street': 'вулиця Кармелюка', 'addr:housenumber': '7'},
             node=_Loc(50.46, 30.53)),                                  # без building — point
        _Obj({'addr:street': 'Шкільна вулиця', 'addr:housenumber': '7',
              'building': 'yes'}, nodes=[_Nd(50.0, 30.0), _Nd(50.0010, 30.0010)]),
        _Obj({'addr:street': 'вулиця БезНомера'}, node=_Loc(50.4, 30.5)),
        _Obj({'addr:housenumber': '9'}, node=_Loc(50.4, 30.5)),
        _Obj({'addr:street': 'вулиця Садова', 'addr:housenumber': '3'},
             nodes=[_Nd(valid=False)]),                                # контур без годных узлов
    ]


def _run_addresses(monkeypatch, objects, kinds=()):
    box = []
    monkeypatch.setitem(sys.modules, 'osmium', _fake_osmium(objects, box))
    rows = list(geo_osm_dump_addresses('/tmp/fake.osm.pbf', kinds))
    return rows, box


# ————— разбор адресов —————

def test_dump_rows_split_kinds_and_normalize_street(monkeypatch):
    """`live`/`point`/`other` различимы по тегам, улица — в заказе как в Overpass."""
    rows, _ = _run_addresses(monkeypatch, _objects())
    assert [one['kind'] for one in rows] == ['live', 'point', 'other'], rows
    assert rows[0]['street'] == 'вул. Теремська' and rows[0]['house'] == '12'
    assert rows[0]['city'] == 'Київ' and rows[0]['postcode'] == '01001'
    assert rows[1]['street'] == 'вул. Кармелюка'
    assert rows[2]['street'] == 'вул. Шкільна', 'школа помечена other, а не потеряна'


def test_dump_requires_locations_and_housenumber_filter(monkeypatch):
    """`with_locations` обязателен для центров контуров, фильтр — по номеру дома."""
    _, box = _run_addresses(monkeypatch, _objects())
    assert box[0][:2] == ('path', '/tmp/fake.osm.pbf')
    assert box[0][2] == 3, 'заявлены NODE|WAY — без узлов контур не посчитать'
    assert ('locations',) in box, 'без with_locations у контура нет координат узлов'
    assert ('filter', ('keyfilter', 'addr:housenumber')) in box


def test_dump_skips_rows_without_street_or_house_or_spot(monkeypatch):
    """Ни номера, ни улицы, ни годных узлов — объекта нет в выдаче."""
    rows, _ = _run_addresses(monkeypatch, _objects())
    assert len(rows) == 3
    assert all(one['house'] and one['street'] for one in rows)


def test_dump_way_center_is_nodes_average(monkeypatch):
    """Центр контура — среднее по узлам, а не первый угол: длинный дом не съедет."""
    rows, _ = _run_addresses(monkeypatch, _objects())
    other = [one for one in rows if one['kind'] == 'other'][0]
    assert other['lat'] == pytest.approx(50.0005)
    assert other['lon'] == pytest.approx(30.0005)


def test_dump_kind_filter_selects_family(monkeypatch):
    """kinds=('live',) — только жильё: школу-«other» и точку без здания не подмешать."""
    rows, _ = _run_addresses(monkeypatch, _objects(), kinds=('live',))
    assert [one['kind'] for one in rows] == ['live']
    rows, _ = _run_addresses(monkeypatch, _objects(), kinds=('live', 'point'))
    assert [one['kind'] for one in rows] == ['live', 'point']


def test_dump_every_living_type_counts_as_live(monkeypatch):
    """Каждый тип из перечня жилья — `live`; рядом `building=yes` — нет."""
    objects = [_Obj({'addr:street': 'вулиця Х', 'addr:housenumber': '1',
                     'building': kind}, node=_Loc(50.0, 30.0))
               for kind in GEO_OSM_ADDRESS_LIVING]
    rows, _ = _run_addresses(monkeypatch, objects)
    assert all(one['kind'] == 'live' for one in rows) and len(rows) == len(GEO_OSM_ADDRESS_LIVING)


def test_dump_says_which_package_is_missing(monkeypatch):
    """Без `osmium` — не ImportError наружу, а «pip install osmium» словами."""
    monkeypatch.setitem(sys.modules, 'osmium', None)   # import osmium → ImportError
    with pytest.raises(RuntimeError, match='osmium'):
        list(geo_osm_dump_addresses('/tmp/any.osm.pbf'))


# ————— скачивание с Geofabrik (httpx подменён) —————

class _Answer:
    """Ответ стрима: код, куски; `fault` обрывает передачу после кусков."""

    def __init__(self, status=200, chunks=(), fault=None):
        self.status_code, self._chunks, self._fault = status, list(chunks), fault

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aiter_bytes(self, size):
        for chunk in self._chunks:
            yield chunk
        if self._fault:
            raise self._fault


def _fake_http(replies, calls, forbid=False):
    left = list(replies)

    class _Client:
        def __init__(self, *args, **kwargs):
            if forbid:
                raise AssertionError('свежий файл не должен качаться')
            calls.append(('init', kwargs))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def stream(self, method, url):
            calls.append((method, url))
            reply = left.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply

    return _Client


def _patch_fetch(monkeypatch, replies, forbid=False):
    calls = []
    monkeypatch.setattr(mod, 'httpx', types.SimpleNamespace(
        AsyncClient=_fake_http(replies, calls, forbid), HTTPError=httpx.HTTPError))
    return calls


def test_fetch_uses_fresh_local_file_without_network(tmp_path, monkeypatch):
    """Свежая выгрузка лежит рядом — 880 МБ не гоняются повторно, коннекта нет."""
    path = tmp_path / 'ukraine-latest.osm.pbf'
    path.write_bytes(b'x' * 10)
    _patch_fetch(monkeypatch, [], forbid=True)
    got = asyncio.run(geo_osm_dump_fetch('europe/ukraine', to=str(path)))
    assert got == str(path) and path.read_bytes() == b'x' * 10


def test_fetch_redownloads_stale_file_and_builds_url(tmp_path, monkeypatch):
    """Файл старше `fresh_days` — закачка заново, имя региона в URL и в пути."""
    path = tmp_path / 'ukraine-latest.osm.pbf'
    path.write_bytes(b'old')
    week_ago = time.time() - (mod.GEO_OSM_DUMP_FRESH_DAYS + 1) * 86400
    os.utime(path, (week_ago, week_ago))

    calls = _patch_fetch(monkeypatch, [_Answer(200, [b'new-', b'body'])])
    got = asyncio.run(geo_osm_dump_fetch('europe/ukraine', to=str(path)))
    assert got == str(path) and path.read_bytes() == b'new-body'
    assert ('GET', f'{mod.GEO_OSM_DUMP_BASE}/europe/ukraine-latest.osm.pbf') in calls
    assert calls[0][1]['follow_redirects'] is True        # Geofabrik кидает 301
    assert not path.with_suffix(path.suffix + '.part').exists(), 'огрызок .part убран'


def test_fetch_default_path_follows_region_name(tmp_path, monkeypatch):
    """Без `to` — имя последнего сегмента региона рядом с cwd; слэши не важны."""
    monkeypatch.chdir(tmp_path)
    _patch_fetch(monkeypatch, [_Answer(200, [b'data'])])
    got = asyncio.run(geo_osm_dump_fetch('europe/andorra/'))
    assert got == 'andorra-latest.osm.pbf'
    assert (tmp_path / 'andorra-latest.osm.pbf').read_bytes() == b'data'


def test_fetch_zero_size_file_is_not_fresh(tmp_path, monkeypatch):
    """Обрыв прошлой закачки оставляет нулевой файл — он не «свежий», качаем снова."""
    path = tmp_path / 'poland-latest.osm.pbf'
    path.write_bytes(b'')
    _patch_fetch(monkeypatch, [_Answer(200, [b'full'])])
    asyncio.run(geo_osm_dump_fetch('europe/poland', to=str(path), fresh_days=7))
    assert path.read_bytes() == b'full'


def test_fetch_names_source_answer_on_wrong_code(tmp_path, monkeypatch):
    """Не-200 от Geofabrik — RuntimeError с кодом и файла не остаётся."""
    path = tmp_path / 'nowhere-latest.osm.pbf'
    _patch_fetch(monkeypatch, [_Answer(404)])
    with pytest.raises(RuntimeError, match='404'):
        asyncio.run(geo_osm_dump_fetch('europe/nowhere', to=str(path)))
    assert not path.exists()
    assert not path.with_suffix(path.suffix + '.part').exists()


def test_fetch_broken_stream_leaves_no_half_file(tmp_path, monkeypatch):
    """Обрыв до первого куска: ни огрызка .pt, ни готового файла — не обманка."""
    path = tmp_path / 'ua-latest.osm.pbf'
    dead = httpx.ReadError('cut', request=httpx.Request('GET', 'http://x/'))
    _patch_fetch(monkeypatch, [dead])
    with pytest.raises(RuntimeError, match='не скачалась'):
        asyncio.run(geo_osm_dump_fetch('europe/ukraine', to=str(path)))
    assert not path.exists()
    assert not path.with_suffix(path.suffix + '.part').exists()


def test_fetch_cut_mid_stream_removes_written_draft(tmp_path, monkeypatch):
    """Обрыв посреди тела: половина страны на диске опаснее пустоты — черновик стирается."""
    path = tmp_path / 'ua-latest.osm.pbf'
    cut = httpx.ReadError('mid', request=httpx.Request('GET', 'http://x/'))
    _patch_fetch(monkeypatch, [_Answer(200, [b'half of the country'], fault=cut)])
    with pytest.raises(RuntimeError, match='не скачалась'):
        asyncio.run(geo_osm_dump_fetch('europe/ukraine', to=str(path)))
    assert not path.exists() and not path.with_suffix(path.suffix + '.part').exists()
