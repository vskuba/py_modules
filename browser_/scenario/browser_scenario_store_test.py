"""Тесты хранилища сценариев `browser_scenario_store` — офлайн, базы нет.

MySQL подменён фиктивной асинхронной связью, которая запоминает запросы и отвечает
заранее заданными строками: проверяется текст запроса, порядок параметров, слои
значений при прогоне и работа с файлами плёнок в `tmp_path`. Живая база не нужна:
вся логика — в разборе ответов и сборке запросов.
"""
import asyncio
import json

import pytest

import browser_.scenario.browser_scenario_store as store


class _Db:
    """Фиктивная асинхронная база: пишет запросы, отвечает строками по порядку.

    `answers` — список ответов на каждый `execute`; `fetchone` берёт первую строку
    последнего ответа, `fetchall` — все. Один объект можно открывать несколько раз.
    """

    def __init__(self, answers=(), lastrowid=7):
        self.queries = []
        self._answers = list(answers)
        self._pending = []
        self.lastrowid = lastrowid

    async def execute(self, query, params=()):
        self.queries.append((query, tuple(params) if not isinstance(params, tuple) else params))
        self._pending = self._answers.pop(0) if self._answers else []

    async def fetchone(self):
        return self._pending[0] if self._pending else None

    async def fetchall(self):
        return list(self._pending)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _wire(monkeypatch, db):
    monkeypatch.setattr(store, 'mysql_get_db_async', lambda: db)
    return db


@pytest.fixture(autouse=True)
def _clean_cache():
    store.browser_scenario_forget()
    yield
    store.browser_scenario_forget()


def _call(coro):
    return asyncio.run(coro)


# ————— темп: пределы пауз —————

def test_pace_defaults_when_both_sides_unset():
    """Ни пределов не задано — умолчания слоя, а не нули: ноль значит «без пауз»."""
    assert store._pace_values(None, None) == (store.BROWSER_SCENARIO_PACE_MIN_MS,
                                              store.BROWSER_SCENARIO_PACE_MAX_MS)


def test_pace_reversed_bounds_are_fixed_silently():
    """Перевёрнутые пределы — опечатка в форме: их выпрямляют, а не отказывают."""
    assert store._pace_values(900, 300) == (300, 900)


def test_pace_is_clamped_into_the_column():
    """Записи, каких бы чисел ни принесли, укладываются в границы колонки."""
    assert store._pace_values(-5, 10) == (0, 10)
    assert store._pace_values(70000, 80000) == (60000, 60000)
    assert store._pace_values(None, 500) == (0, 500)


# ————— слои значений —————

def test_empty_passed_value_does_not_erase_a_saved_one():
    """Пустое переданное значение — незаполненное поле формы, а не намерение стереть."""
    assert store._filled({'a': 'явное', 'b': '', 'c': None, 'd': ' x '}) == {
        'a': 'явное', 'd': ' x '}


def test_scenario_defaults_come_out_as_strings():
    """Значения по умолчанию из JSON — строками: контейнер подставляет в текст."""
    assert store._variables_default({'variables': '{"a": 1, "b": null}'}) == {'a': '1', 'b': 'None'}
    assert store._variables_default({'variables': 'мусор'}) == {}
    assert store._variables_default({'variables': '[1, 2]'}) == {}


def test_json_column_arrives_either_way():
    """JSON-столбец бывает то строкой, то структурой — разбор принимает оба вида."""
    assert store._json_load('[1, 2]', []) == [1, 2]
    assert store._json_load({'a': 1}, {}) == {'a': 1}
    assert store._json_load(None, []) == []
    assert store._json_load('не json', {'fallback': 1}) == {'fallback': 1}


# ————— проверка и разбор сценария —————

def test_save_rejects_a_scenario_failing_the_schema():
    """Схему контейнера проходят только правильные шаги: ошибку видно при сохранении."""
    with pytest.raises(ValueError, match='не проходит проверку'):
        store._scenario_check('имя', '', [{'action': 'телепорт'}])
    with pytest.raises(ValueError, match='не проходит проверку'):
        store._scenario_check('имя', '', [{'action': 'goto', 'url': 'x'}], device='tv')


def test_loaded_row_is_parsed_with_variables_listed():
    """Разобранная строка: номер числом, шаги и значения — структурами, подстановки — списком."""
    row = {'id': '12', 'name': 'поиск', 'goal': '',
           'steps': '[{"action": "fill", "selector": ".u", "value": "{{login}}"}]',
           'variables': '{"login": "ivan"}'}
    got = store._scenario_loaded(row)

    assert got['id'] == 12 and got['steps'][0]['action'] == 'fill'
    assert got['variables'] == {'login': 'ivan'} and got['variables_used'] == ['login']


def test_loaded_row_with_broken_steps_is_not_a_crash():
    """Битые шаги в строке — пустой список подстановок, а не падение карточки."""
    got = store._scenario_loaded({'id': 1, 'name': 'x', 'steps': 'не json'})
    assert got['steps'] == [] and got['variables_used'] == []


def test_loaded_absent_row_is_not_found():
    with pytest.raises(KeyError):
        store._scenario_loaded(None)


# ————— поиск по имени и кэш —————

def _scenario_row(name='поиск', site_id=5):
    return {'id': '12', 'name': name, 'site_id': site_id, 'goal': '',
            'steps': '[{"action": "goto", "url": "https://x"}]', 'variables': '{}',
            'status': 'active'}


def test_found_scenario_is_cached_and_second_ask_skips_the_base(monkeypatch):
    """Карточка зовёт сценарий на каждый чих: второй поход за тем же именем — без базы."""
    db = _wire(monkeypatch, _Db([[ _scenario_row() ]]))
    first = _call(store.browser_scenario_find(5, 'поиск'))
    second = _call(store.browser_scenario_find(5, 'поиск'))

    assert first['id'] == 12 and second['id'] == 12
    assert len(db.queries) == 1, 'второй раз сходил в базу'


def test_cache_expires_and_the_base_is_asked_again(monkeypatch):
    """TTL истёк — строку перечитывают: правка мимо модуля не зависнет в памяти."""
    db = _wire(monkeypatch, _Db([[{'id': 1, 'name': 'поиск', 'site_id': 5, 'steps': '[]'}],
                                [{'id': 1, 'name': 'поиск', 'site_id': 5, 'steps': '[]'}]]))
    _call(store.browser_scenario_find(5, 'поиск'))
    monkeypatch.setattr(store, 'BROWSER_SCENARIO_CACHE_TTL_SEC', 0.0)
    _call(store.browser_scenario_find(5, 'поиск'))

    assert len(db.queries) == 2


def test_scenario_of_another_site_is_as_absent(monkeypatch):
    """Чужой сайт — всё равно что нет такого: карточка не должна чужим сценарием заговорить."""
    _wire(monkeypatch, _Db([[{'id': 1, 'name': 'чужой', 'site_id': 9, 'steps': '[]'}]]))
    with pytest.raises(KeyError, match='другому сайту'):
        _call(store.browser_scenario_find(5, 'чужой'))


def test_missing_name_raises_and_negative_result_is_cached(monkeypatch):
    """Нет сценария — KeyError; повторный поиск в пределах TTL базу не дёргает."""
    db = _wire(monkeypatch, _Db([[]]))
    with pytest.raises(KeyError):
        _call(store.browser_scenario_find(5, 'пусто'))
    with pytest.raises(KeyError):
        _call(store.browser_scenario_find(5, 'пусто'))

    assert len(db.queries) == 1


def test_forget_drops_one_name_or_the_whole_cache(monkeypatch):
    db = _wire(monkeypatch, _Db([[{'id': 1, 'name': 'а', 'site_id': 5, 'steps': '[]'}],
                                 [{'id': 2, 'name': 'б', 'site_id': 5, 'steps': '[]'}],
                                 [{'id': 1, 'name': 'а', 'site_id': 5, 'steps': '[]'}]]))
    _call(store.browser_scenario_find(5, 'а'))
    _call(store.browser_scenario_find(5, 'б'))
    store.browser_scenario_forget('а')
    _call(store.browser_scenario_find(5, 'а'))
    _call(store.browser_scenario_find(5, 'б'))

    assert len(db.queries) == 3, '«б» перечитали, хотя не просили'


# ————— сохранение —————

def test_save_new_scenario_checks_the_name_and_inserts(monkeypatch):
    db = _wire(monkeypatch, _Db([[], []], lastrowid=7))
    got = _call(store.browser_scenario_save('новое', [{'action': 'goto', 'url': 'https://x'}]))

    assert got == 7
    assert 'INSERT INTO browser_scenario' in db.queries[1][0]
    assert json.loads(db.queries[1][1][4])[0]['action'] == 'goto'


def test_save_refuses_to_steal_an_existing_name(monkeypatch):
    db = _wire(monkeypatch, _Db([[{'1': 1}]]))
    with pytest.raises(ValueError, match='уже есть'):
        _call(store.browser_scenario_save('занято', [{'action': 'goto', 'url': 'x'}]))
    assert len(db.queries) == 1, 'после занятого имени писать нельзя'


def test_save_update_requires_the_row_and_forgets_the_name(monkeypatch):
    db = _wire(monkeypatch, _Db([[{'id': 5}]]))
    store._CACHE['правим'] = ({'x': 1}, 0.0)
    got = _call(store.browser_scenario_save('правим', [{'action': 'goto', 'url': 'x'}],
                                           scenario_id=5))

    assert got == 5 and 'UPDATE browser_scenario' in db.queries[1][0]
    assert 'правим' not in store._CACHE


def test_save_update_of_absent_scenario_is_not_found(monkeypatch):
    _wire(monkeypatch, _Db([[]]))
    with pytest.raises(KeyError):
        _call(store.browser_scenario_save('нет', [{'action': 'goto', 'url': 'x'}],
                                         scenario_id=99))


def test_list_returns_parsed_columns(monkeypatch):
    db = _wire(monkeypatch, _Db([[{'id': 2, 'name': 'б', 'steps': '[{"action":"goto","url":"x"}]',
                                   'variables': 'битый'},
                                  {'id': 1, 'name': 'а', 'steps': None, 'variables': None}]]))
    got = _call(store.browser_scenario_list(site_id=3))

    assert 'WHERE site_id = %s' in db.queries[0][0] and db.queries[0][1] == (3,)
    assert got[0]['steps'] == [{'action': 'goto', 'url': 'x'}] and got[0]['variables'] == {}
    assert got[1]['steps'] == [] and got[1]['variables'] == {}


def test_runs_filters_are_built_into_the_query(monkeypatch):
    """Фильтры журнала — в запросе, параметры — в том же порядке, свежие сверху."""
    db = _wire(monkeypatch, _Db([[{'id': 9}]]))
    got = _call(store.browser_scenario_runs(scenario_id=3, limit=10, offset=20,
                                           site_id=2, with_film=True))

    query, params = db.queries[0]
    assert 'r.scenario_id = %s' in query and 's.site_id = %s' in query
    assert "r.film <> ''" in query and 'ORDER BY r.id DESC' in query
    assert params == (3, 2, 20, 10) and got == [{'id': 9}]


def test_runs_without_filters_has_no_where_at_all(monkeypatch):
    db = _wire(monkeypatch, _Db([[]]))
    _call(store.browser_scenario_runs())

    assert 'WHERE' not in db.queries[0][0] and db.queries[0][1] == (0, 50)


# ————— плёнка —————

def test_film_label_names_the_step_it_answers_for():
    """Подпись кадра — номер шага, а не порядки кадров: третий кадр — обычно седьмой шаг."""
    assert store._film_label([1, 3, 7], 1) == 'Шаг 3'
    assert store._film_label([], 0) == ''
    assert store._film_label([1], 5) == ''


def test_film_path_accepts_only_our_own_name_shape(monkeypatch, tmp_path):
    """По строке из базы отдают файл: имя не нашей формы — пустой путь, чужой файл цел."""
    monkeypatch.setattr(store, 'project_root', lambda: str(tmp_path))
    films = tmp_path / store.BROWSER_SCENARIO_FILM_DIR
    films.mkdir(parents=True)
    (films / '42.gif').write_bytes(b'gif')

    db = _wire(monkeypatch, _Db([[{'film': '42.gif'}]]))
    assert _call(store.browser_scenario_film_path(1)) == str(films / '42.gif')

    _wire(monkeypatch, _Db([[{'film': '../../etc/passwd'}]]))
    assert _call(store.browser_scenario_film_path(2)) == ''

    _wire(monkeypatch, _Db([[{'film': '43.gif'}]]))
    assert _call(store.browser_scenario_film_path(3)) == '', 'нет файла — нет плёнки'

    _wire(monkeypatch, _Db([[]]))
    assert _call(store.browser_scenario_film_path(4)) == ''


def test_film_save_glues_valid_frames_and_marks_the_run(monkeypatch, tmp_path):
    """Кадры склеиваются, имя файла — номер прогона, подпись — номер шага, журнал помечен."""
    monkeypatch.setattr(store, 'project_root', lambda: str(tmp_path))
    monkeypatch.setattr(store, 'image_uri_bytes',
                        lambda one: b'\x00shot' if one == 'good' else b'')
    seen = {}

    def fake_gif(shots, out, labels=None):
        seen.update(shots=shots, out=out, labels=labels)

        return {'frames': len(shots)}

    monkeypatch.setattr(store, 'image_film_gif', fake_gif)
    db = _wire(monkeypatch, _Db([[]]))

    got = _call(store.browser_scenario_film_save(42, ['good', 'good'], steps=[3, 7]))

    assert got == {'film': '42.gif', 'frames': 2}
    assert seen['out'].endswith('42.gif') and seen['labels'] == ['Шаг 3', 'Шаг 7']
    assert db.queries[0][1] == ('42.gif', 2, 42)


def test_film_save_needs_two_valid_frames_and_drops_broken_with_its_label(monkeypatch):
    """Один годный кадр — плёнки нет; битый кадр снят вместе со своей подписью."""
    monkeypatch.setattr(store, 'image_uri_bytes',
                        lambda one: b'\x00shot' if one == 'good' else b'')
    called = []
    monkeypatch.setattr(store, 'image_film_gif',
                        lambda *a, **kw: called.append(1) or {'frames': 0})
    db = _wire(monkeypatch, _Db())

    assert _call(store.browser_scenario_film_save(1, ['good', 'bad'])) == {'film': '', 'frames': 0}
    assert called == [] and db.queries == []


def test_film_failure_never_breaks_the_run_record(monkeypatch):
    """GIF не собрался (нет PIL, кривой кадр) — нули вместо отказа: плёнка не сама работа."""

    def boom(*a, **kw):
        raise RuntimeError('нет PIL')

    monkeypatch.setattr(store, 'image_uri_bytes', lambda one: b'\x00')
    monkeypatch.setattr(store, 'image_film_gif', boom)
    db = _wire(monkeypatch, _Db())

    assert _call(store._film_save(5, ['a', 'b'])) == {'film': '', 'frames': 0}

    monkeypatch.setattr(store, 'image_film_gif', lambda *a, **kw: {'error': 'нет PIL'})
    assert _call(store._film_save(5, ['a', 'b'])) == {'film': '', 'frames': 0}
    assert db.queries == []


# ————— журнал и история —————

def test_run_save_stores_the_trace_and_returns_the_row_number(monkeypatch):
    """Номер строки нужен плёнке как имя; сессия — в границах колонки, статус — наш."""
    db = _wire(monkeypatch, _Db([[], [{'id': 4}]], lastrowid=4))
    got = _call(store._run_save(3, {
        'session_id': 'S' * 50, 'status': 'всё', 'step_no': 2, 'error': 'нет x',
        'steps': [{'index': 1}], 'extract': {'a': 1}, 'duration_ms': 900}))

    params = db.queries[0][1]
    assert got == 4
    assert params[0] == 3 and len(params[1]) == 32 and params[2] == 'ok'
    assert params[3] == 2 and json.loads(params[5]) == [{'index': 1}]
    assert json.loads(params[6]) == {'a': 1} and params[7] == 900


def test_total_only_ever_grows_and_asks_the_base_once(monkeypatch):
    """Итог работы ставится положительный и по делу; при нуле запроса нет."""
    db = _wire(monkeypatch, _Db())
    _call(store.browser_scenario_total(0, 5000))
    _call(store.browser_scenario_total(9, 0))
    assert db.queries == []

    _call(store.browser_scenario_total(9, 5000))
    assert db.queries[0][1] == (5000, 9) and 'total_ms' in db.queries[0][0]


def test_history_clear_removes_files_before_the_rows(monkeypatch, tmp_path):
    """История — это прогоны с плёнкой: файлы уходят раньше записей, форма имени — та же."""
    monkeypatch.setattr(store, 'project_root', lambda: str(tmp_path))
    films = tmp_path / store.BROWSER_SCENARIO_FILM_DIR
    films.mkdir(parents=True)
    (films / '7.gif').write_bytes(b'gif')

    db = _wire(monkeypatch, _Db([[{'id': 7, 'film': '7.gif'},
                                 {'id': 8, 'film': 'совершенно секретно.gif'},
                                 {'id': 9, 'film': '9.gif'}],
                                []]))
    got = _call(store.browser_scenario_history_clear(site_id=4))

    assert got == {'runs': 3, 'films': 1}, 'файл 9 не нашёлся, чужое имя не тронуто'
    assert not (films / '7.gif').exists()
    assert 'DELETE FROM `browser_scenario_run`' in db.queries[1][0]
    assert db.queries[1][1] == (7, 8, 9)


def test_history_clear_without_films_touches_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(store, 'project_root', lambda: str(tmp_path))
    db = _wire(monkeypatch, _Db([[]]))
    assert _call(store.browser_scenario_history_clear()) == {'runs': 0, 'films': 0}
    assert len(db.queries) == 1, 'DELETE по пустому списку — лишний запрос'


# ————— прогон с сохранением —————

def _saved_row(**kw):
    row = {'id': 5, 'name': 'заказ', 'goal': '', 'site_id': 3, 'status': 'active',
           'steps': '[{"action": "goto", "url": "https://x"}]',
           'variables': '{"a": "сц", "c": "сц"}'}
    row.update(kw)

    return row


def _execute(monkeypatch, db=None, result=None, site=({'a': 'сайт', 'b': 'сайт'}, {'p': 'секрет'}),
             **kw):
    sent = {}

    async def upstream(method, path, body, timeout=0, base=''):
        sent.update(method=method, path=path, body=body, base=base)

        return dict(result or {'status': 'ok', 'steps': [], 'extract': {},
                               'session_id': 'S' * 40, 'duration_ms': 10})

    async def site_values(site_id):
        return site

    monkeypatch.setattr(store, 'browser_upstream_request', upstream)
    monkeypatch.setattr(store, 'browser_site_variable_values', site_values)
    db = _wire(monkeypatch, db or _Db([[], [{'id': 9}]]))

    return sent, _call(store.browser_scenario_execute(_saved_row(), **kw)), db


def test_execute_merges_variables_from_three_layers(monkeypatch):
    """Слои — от общего к частному: сайт, значения сценария, переданное; пустое не стирает."""
    sent, got, db = _execute(monkeypatch, variables={'a': 'старт', 'c': '', 'd': None})

    assert sent['method'] == 'POST' and sent['path'] == '/browser/scenario/run'
    assert sent['body']['variables'] == {'a': 'старт', 'b': 'сайт', 'c': 'сц'}
    assert sent['body']['secrets'] == {'p': 'секрет'}
    assert sent['body']['scenario']['name'] == 'заказ'
    assert got['run_id'] == 9 and db.queries[0][1][1] == 'S' * 32


def test_execute_marks_a_failing_scenario_broken_and_forgets_it(monkeypatch):
    """Шаг встал — сценарий помечен сломанным сразу: метку видно без чтения журнала."""
    store._CACHE['заказ'] = ({'x': 1}, 0.0)
    sent, got, db = _execute(
        monkeypatch, db=_Db([[], [{'id': 9}], []]),
        result={'status': 'error', 'step_no': 3, 'error': 'нет x',
                'steps': [], 'extract': {}, 'session_id': '', 'duration_ms': 5})

    assert got['status'] == 'error' and got['run_id'] == 9
    assert db.queries[2][0].startswith('UPDATE browser_scenario SET status')
    assert db.queries[2][1] == ('broken', 5)
    assert 'заказ' not in store._CACHE


def test_execute_glues_film_only_for_whole_runs(monkeypatch, tmp_path):
    """Плёнка кладётся после записи прогона и только когда кадры принесли целиком."""
    monkeypatch.setattr(store, 'project_root', lambda: str(tmp_path))
    monkeypatch.setattr(store, 'image_uri_bytes', lambda one: b'\x00')
    monkeypatch.setattr(store, 'image_film_gif', lambda *a, **kw: {'frames': 2})

    async def upstream(method, path, body, timeout=0, base=''):
        return {'status': 'ok', 'steps': [], 'extract': {}, 'session_id': '',
                'duration_ms': 1, 'frames': ['f', 'f'], 'frame_steps': [1, 2]}

    async def site_values(site_id):
        return {}, {}

    monkeypatch.setattr(store, 'browser_upstream_request', upstream)
    monkeypatch.setattr(store, 'browser_site_variable_values', site_values)
    db = _wire(monkeypatch, _Db([[], [{'id': 9}], []]))

    _call(store.browser_scenario_execute(_saved_row(), film=True))

    film_update = [q for q in db.queries if 'SET `film`' in q[0]]
    assert film_update and film_update[0][1] == ('9.gif', 2, 9), \
        'кадры прогона целиком обязаны лечь в плёнку'
