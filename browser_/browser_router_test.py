"""Тесты сборки роутеров контейнера-браузера — офлайн: сервер не поднимается.

Проверяется единственное, что делает этот модуль, — что в aggregate вошли все семь
ответственных роутеров и что пути их не пересекаются. До первого же живого запроса
это видно по схеме: `include_router` в текущем FastAPI ленивый, поэтому маршрут
отдаётся обёрткой `_IncludedRouter` и `route.path` у неё нет — перечислять надо
через `effective_route_contexts()`, иначе тест ровно на этом и спотыкается.
"""
from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute, APIWebSocketRoute

import browser_.browser_api as api
import browser_.browser_api_page as api_page
import browser_.browser_record as record
import browser_.browser_router as browser_router
import browser_.browser_snapshot as snapshot
import browser_.browser_view as view
import browser_.browser_ws as ws
from browser_.scenario.browser_scenario_run import router as scenario_run_router

# Всё, что контейнер обещает наружу: 25 путей, 26 пар «метод + путь». Список
# держится здесь целиком и нарочно: молча потерянный маршрут — единственная поломка,
# которую этот файл собирает, и заметить её надо по отсутствующей строке.
EXPECTED = [
    ('DELETE', '/browser/session/{session_id}'),
    ('GET', '/browser/cookie'),
    ('GET', '/browser/health'),
    ('GET', '/browser/session'),
    ('GET', '/browser/session/{session_id}/console'),
    ('GET', '/browser/session/{session_id}/cookie'),
    ('GET', '/browser/session/{session_id}/record'),
    ('GET', '/browser/session/{session_id}/storage_state'),
    ('GET', '/browser/session/{session_id}/thumb'),
    ('GET', '/browser/session/{session_id}/watch'),
    ('POST', '/browser/scenario/run'),
    ('POST', '/browser/session'),
    ('POST', '/browser/session/{session_id}/capture'),
    ('POST', '/browser/session/{session_id}/console/start'),
    ('POST', '/browser/session/{session_id}/console/stop'),
    ('POST', '/browser/session/{session_id}/cookie/save'),
    ('POST', '/browser/session/{session_id}/goto'),
    ('POST', '/browser/session/{session_id}/pdf'),
    ('POST', '/browser/session/{session_id}/read'),
    ('POST', '/browser/session/{session_id}/record/start'),
    ('POST', '/browser/session/{session_id}/record/stop'),
    ('POST', '/browser/session/{session_id}/watch/start'),
    ('POST', '/browser/session/{session_id}/watch/stop'),
    ('POST', '/browser/snapshot'),
    ('POST', '/browser/ws/capture'),
    ('WS', '/browser/view/{session_id}'),
]

PARTS = {
    'sessions': api.router,
    'page': api_page.router,
    'view': view.router,
    'socket': ws.router,
    'scenario': scenario_run_router,
    'snapshot': snapshot.router,
    'record': record.router,
}


def _methods_of(route) -> list:
    """У сокетного маршрута `methods` нет вовсе — он и есть «другой протокол»."""
    return sorted(getattr(route, 'methods', None) or ['WS'])


def _flatten(routes: list) -> list:
    """Пары «метод + путь» списка маршрутов — с учётом ленивого `include_router`."""
    out = []
    for route in routes:
        if isinstance(route, (APIRoute, APIWebSocketRoute)):
            out += [(method, route.path) for method in _methods_of(route)]
            continue

        contexts = getattr(route, 'effective_route_contexts', None)
        if contexts is not None:
            out += [(method, (context.frontend_prefix or '') + context.original_route.path)
                    for context in contexts()
                    for method in _methods_of(context.original_route)]
            continue

        out += _flatten(getattr(route, 'routes', []))

    return out


def _walk(routes: list) -> list:
    """Сами объекты маршрутов: у обёртки включения их видно только через контексты."""
    out = []
    for route in routes:
        contexts = getattr(route, 'effective_route_contexts', None)
        if contexts is not None:
            out += [context.original_route for context in contexts()]
            continue

        if isinstance(route, (APIRoute, APIWebSocketRoute)):
            out.append(route)
            continue

        out += _walk(getattr(route, 'routes', []))

    return out


def _pairs_of(router) -> list:
    return sorted(set(_flatten(router.routes)))


def _paths(router) -> list:
    return sorted({path for _, path in _pairs_of(router)})


def _endpoints(routes: list) -> list:
    """Обработчики списка маршрутов, разобрав ленивые включения."""
    return [route.endpoint for route in _walk(routes)
            if getattr(route, 'endpoint', None) is not None]


# ————— состав —————

def test_router_listing_sees_routes_behind_the_lazy_include():
    """Пустой список маршрутов дал бы зелёный прогон в любой проверке ниже — поэтому
    сначала проверка, что перечислитель видит маршруты за обёрткой ленивого включения."""
    for name, part in PARTS.items():
        assert _pairs_of(part), f'в роутере {name} не увидели ни одного маршрута'


def test_router_exposes_the_whole_browsing_api():
    """Весь договор контейнера наружу: потерянный маршрут виден как отсутствующая строка."""
    assert _pairs_of(browser_router.router) == sorted(EXPECTED)


def test_router_includes_every_responsible_module():
    """Точка входа поднимает один роутер: умение, не включённое сюда, в проектах не появится."""
    union = sorted({pair for one in PARTS.values() for pair in _pairs_of(one)})

    assert _pairs_of(browser_router.router) == union


def test_router_invents_no_routes_of_its_own():
    """Сам модуль ничего не объявляет — только складывает чужое: иначе список бы врнул."""
    declared = [route for route in browser_router.router.routes
                if isinstance(route, (APIRoute, APIWebSocketRoute))]

    assert declared == []


def test_router_holds_one_socket_only():
    """Живое окно одно: второй сокет значил бы, что картинку льют в два места разом."""
    sockets = [path for method, path in _pairs_of(browser_router.router) if method == 'WS']

    assert sockets == ['/browser/view/{session_id}']


# ————— пересечения —————

def test_router_paths_do_not_overlap_between_the_parts():
    """«Порядок включения значения не имеет» держится ровно на этом: общий путь у двух
    модулей — это маршрут, который до второго владельца уже не доходит."""
    claimed: dict = {}
    overlapped = []
    for name, part in PARTS.items():
        for path in _paths(part):
            if path in claimed:
                overlapped.append((path, claimed[path], name))
            claimed[path] = name

    assert overlapped == []


def test_router_keeps_method_and_path_pair_unique():
    """Повтор парой — тихая подмена: FastAPI оставит обработчик, вставший первым."""
    flat = _flatten(browser_router.router.routes)

    assert len(flat) == len(set(flat)) == len(EXPECTED)


def test_router_parts_share_no_endpoint():
    """Один и тот же обработчик в двух роутерах — знак, что ответственность разъехалась."""
    endpoints = [id(one) for part in PARTS.values() for one in _endpoints(part.routes)]

    assert len(endpoints) == len(set(endpoints))


# ————— то, что видит точка входа —————

def test_router_describes_itself_to_the_openapi_schema():
    """Схему читают и люди, и генераторы клиентов: она собирается уже после ленивых включений."""
    app = FastAPI()
    app.include_router(browser_router.router)

    schema = get_openapi(title='browser', version='1', routes=app.routes)

    http = {path for path, item in schema['paths'].items()
            if any(method in item for method in ('get', 'post', 'delete'))}

    assert http == {path for method, path in EXPECTED if method != 'WS'}


def test_router_keeps_the_socket_out_of_the_http_schema():
    """Сокет в схеме не описывается — но обязан остаться в маршрутах, иначе живое окно пусто."""
    app = FastAPI()
    app.include_router(browser_router.router)

    schema = get_openapi(title='browser', version='1', routes=app.routes)

    assert '/browser/view/{session_id}' not in schema['paths']
    assert ('WS', '/browser/view/{session_id}') in _pairs_of(browser_router.router)


def test_router_shares_one_path_between_two_methods():
    """`/browser/session` — и список, и создание: подмена одного другим осталась бы незамеченной."""
    app = FastAPI()
    app.include_router(browser_router.router)

    item = get_openapi(title='browser', version='1', routes=app.routes)['paths']['/browser/session']

    assert sorted(method for method in ('get', 'post', 'delete') if method in item) == ['get', 'post']
