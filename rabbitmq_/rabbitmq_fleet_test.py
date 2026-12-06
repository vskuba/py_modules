"""Тесты rabbitmq_fleet: конфиг сред, PCRE-паттерны, обход envs×vhosts, коды выхода CLI — офлайн.

Management-API подменён на уровне `rabbitmq_mgmt_get`; конфиг читается только из
tmp_path. Живых консолей prod/stage/dev тесты не касаются.
"""
import json
import re
import runpy
import sys
import urllib.request

import pytest

import rabbitmq_.rabbitmq_fleet as fleet

CONF = {'prod': {'host': 'rb.example.com', 'user': 'u', 'password': 'p', 'port': 443}}


def _conf_file(tmp_path, text):
    path = tmp_path / 'rabbitmq_mgmt.json'
    path.write_text(text, encoding='utf-8')
    return str(path)


# ————— конфиг —————


def test_conf_missing_file_names_path(tmp_path):
    with pytest.raises(RuntimeError, match='нет конфига'):
        fleet.rabbitmq_fleet_conf(str(tmp_path / 'nope.json'))


def test_conf_broken_json_is_named(tmp_path):
    path = _conf_file(tmp_path, '{после докстринга это json, а не python')

    with pytest.raises(RuntimeError, match='не читается как json'):
        fleet.rabbitmq_fleet_conf(path)


def test_conf_env_without_host_rejected(tmp_path):
    path = _conf_file(tmp_path, json.dumps({'prod': {'user': 'u'}}))

    with pytest.raises(RuntimeError, match='не хватает host'):
        fleet.rabbitmq_fleet_conf(path)


def test_conf_defaults_and_port_coercion(tmp_path):
    """Порт по умолчанию 443 (консоли, не 15672), строковый порт — в int, кредов нет — ''. """
    path = _conf_file(tmp_path, json.dumps(
        {'prod': {'host': 'h1'}, 'dev': {'host': 'h2', 'port': '8443'}}))

    conf = fleet.rabbitmq_fleet_conf(path)

    assert conf['prod'] == {'host': 'h1', 'user': '', 'password': '', 'port': 443}
    assert conf['dev']['port'] == 8443


# ————— vhosts / queues —————


def test_vhosts_unknown_env_lists_known():
    with pytest.raises(RuntimeError, match=r"среды 'stage' нет в конфиге; есть: prod"):
        fleet.rabbitmq_fleet_vhosts('stage', conf=CONF)


def test_vhosts_maps_names_and_goes_over_https(monkeypatch):
    """Список vhost — только имена; консоли требуют https и порт из конфига."""
    seen = _capture_mgmt(monkeypatch, results=[([{'name': '/'}, {'name': 'cashier'}], None)])

    assert fleet.rabbitmq_fleet_vhosts('prod', conf=CONF) == ['/', 'cashier']

    assert seen[0]['path'] == 'vhosts' and seen[0]['scheme'] == 'https'
    assert seen[0]['host'] == 'rb.example.com' and seen[0]['port'] == 443


def test_vhosts_error_becomes_runtime_error(monkeypatch):
    _capture_mgmt(monkeypatch, results=[(None, 'HTTP 401')])

    with pytest.raises(RuntimeError, match='HTTP 401'):
        fleet.rabbitmq_fleet_vhosts('prod', conf=CONF)


def test_queues_maps_fields_with_defaults(monkeypatch):
    """Недостающие поля очереди — нули/пустые: распечатка не осыпается на экономном ответе API."""
    _capture_mgmt(monkeypatch, results=[([{'name': 'q1', 'messages_ready': 7,
                                           'messages_unacknowledged': 1, 'consumers': 2,
                                           'state': 'running'},
                                         {'messages_ready': 0}], None)])

    rows = fleet.rabbitmq_fleet_queues('prod', 'cashier', conf=CONF)

    assert rows[0] == {'name': 'q1', 'ready': 7, 'unacked': 1,
                       'consumers': 2, 'state': 'running'}
    assert rows[1] == {'name': '', 'ready': 0, 'unacked': 0, 'consumers': 0, 'state': ''}


@pytest.mark.xfail(strict=True, reason='BUG: rabbitmq_fleet_queues не экранирует vhost — '
                                       'дефолтный / из /api/vhosts даёт битый путь queues//')
def test_queues_default_vhost_must_be_url_quoted(monkeypatch):
    """Дефолтный vhost '/' из /api/vhosts обязан уехать %2F — иначе путь /api/queues// битый.

    Остальные функции модуля rabbitmq_ экранируют vhost, здесь — конкатенацией.
    """
    seen = _capture_mgmt(monkeypatch)

    fleet.rabbitmq_fleet_queues('prod', '/', conf=CONF)

    assert seen[0]['path'] == 'queues/%2F'


# ————— паттерн —————


def test_pcre_delimiters_stripped_plain_kept():
    """"/^dod/" — как для queue:remove: обрамляющие слэши снимаются, «просто regex» не трогается."""
    assert fleet._compile('/^dod/').pattern == '^dod'
    assert fleet._compile('replenishment[.]').pattern == 'replenishment[.]'
    assert fleet._compile('/').pattern == '/'  # одиночный слэш — regex, а не обрамление


def test_broken_pattern_raises_before_any_request(monkeypatch):
    monkeypatch.setattr(fleet, 'rabbitmq_fleet_queues',
                        lambda *a, **kw: pytest.fail('до сети доходить не должно'))

    with pytest.raises(RuntimeError, match='паттерн не компилируется'):
        fleet.rabbitmq_fleet_scan('prod', 'v', '[z', False, CONF)


# ————— scan —————


def _wire_scan(monkeypatch, by_vhost, vhosts_lookup=None):
    """Подмена обхода очередей: tables['vhost'] → rows; lookup — чем отвечать на список vhost."""
    seen = {'queues': [], 'vhosts': []}

    def queues(env, vhost, conf=None):
        seen['queues'].append((env, vhost))
        return by_vhost.get(vhost, [])

    def vhosts(env, conf=None):
        seen['vhosts'].append(env)
        return vhosts_lookup if vhosts_lookup is not None else pytest.fail('lookup не ждали')

    monkeypatch.setattr(fleet, 'rabbitmq_fleet_queues', queues)
    monkeypatch.setattr(fleet, 'rabbitmq_fleet_vhosts', vhosts)
    return seen


def test_scan_pattern_filters_and_marks_match(monkeypatch):
    rows = {'v': [{'name': 'dod_order', 'ready': 5, 'consumers': 1},
                  {'name': 'other', 'ready': 2, 'consumers': 0}]}
    _wire_scan(monkeypatch, rows)

    found = fleet.rabbitmq_fleet_scan('prod', 'v', '/^dod/', False, CONF)

    assert [(r['env'], r['vhost'], r['name'], r['match']) for r in found] == \
        [('prod', 'v', 'dod_order', True)]


def test_scan_without_pattern_keeps_all_unmarked(monkeypatch):
    rows = {'v': [{'name': 'a', 'ready': 0, 'consumers': 0},
                  {'name': 'dod', 'ready': 1, 'consumers': 2}]}
    _wire_scan(monkeypatch, rows)

    found = fleet.rabbitmq_fleet_scan('prod', 'v', '', False, CONF)

    assert [r['name'] for r in found] == ['a', 'dod']
    assert not any(r['match'] for r in found)


def test_scan_zombies_only_no_consumer_with_backlog(monkeypatch):
    """Зомби — консьюмеров ноль И ready>0; пустая без консьюмеров — не зомби."""
    rows = {'v': [{'name': 'zombie', 'ready': 4, 'consumers': 0},
                  {'name': 'alive', 'ready': 4, 'consumers': 2},
                  {'name': 'idle', 'ready': 0, 'consumers': 0}]}
    _wire_scan(monkeypatch, rows)

    found = fleet.rabbitmq_fleet_scan('prod', 'v', '', True, CONF)

    assert [r['name'] for r in found] == ['zombie']


def test_scan_zombies_and_pattern_combine(monkeypatch):
    rows = {'v': [{'name': 'dod_ok', 'ready': 4, 'consumers': 0},
                  {'name': 'dod_alive', 'ready': 4, 'consumers': 1},
                  {'name': 'other_zombie', 'ready': 4, 'consumers': 0}]}
    _wire_scan(monkeypatch, rows)

    found = fleet.rabbitmq_fleet_scan('prod', 'v', '^dod', True, CONF)

    assert [r['name'] for r in found] == ['dod_ok']


def test_scan_explicit_vhosts_skip_lookup(monkeypatch):
    """--vhost назван — список vhost не запрашивается вовсе; пробелы в --envs не помеха."""
    rows = {'v': [{'name': 'q', 'ready': 1, 'consumers': 0}]}
    seen = _wire_scan(monkeypatch, rows)

    found = fleet.rabbitmq_fleet_scan(' prod , stage ', ' v ', '', False, CONF)

    assert seen['vhosts'] == []
    assert seen['queues'] == [('prod', 'v'), ('stage', 'v')]
    assert [(r['env'], r['name']) for r in found] == [('prod', 'q'), ('stage', 'q')]


def test_scan_vhosts_enumerated_per_env(monkeypatch):
    """Без --vhosts — обход по всем vhost каждой среды, порядок envs → vhosts → очереди."""
    rows = {'a': [{'name': 'qa', 'ready': 0, 'consumers': 0}]}
    seen = _wire_scan(monkeypatch, rows, vhosts_lookup=['a', 'b'])

    found = fleet.rabbitmq_fleet_scan('prod,dev', '', '', False, CONF)

    assert seen['vhosts'] == ['prod', 'dev']
    assert seen['queues'] == [('prod', 'a'), ('prod', 'b'), ('dev', 'a'), ('dev', 'b')]
    assert [(r['env'], r['vhost']) for r in found] == [('prod', 'a'), ('dev', 'a')]


def test_scan_skips_blank_env_entries(monkeypatch):
    rows = {'v': []}
    seen = _wire_scan(monkeypatch, rows)

    assert fleet.rabbitmq_fleet_scan('prod,,', 'v', '', False, CONF) == []
    assert seen['queues'] == [('prod', 'v')]


# ————— CLI —————


def test_cli_found_exits_10_and_marks_pattern(tmp_path, monkeypatch, capsys):
    """Код 10 — находки есть; находка помечена, лишняя очередь не в списке; ход по https:443."""
    cfg = _conf_file(tmp_path, json.dumps({'prod': CONF['prod']}))
    queues = [{'name': 'dod_order', 'messages_ready': 5, 'messages_unacknowledged': 0,
               'consumers': 1, 'state': 'running'},
              {'name': 'other_q', 'messages_ready': 2, 'messages_unacknowledged': 0,
               'consumers': 0, 'state': 'running'}]
    seen = _urlopen(monkeypatch, queues)
    monkeypatch.setattr(sys, 'argv', ['rabbitmq_fleet', '--envs', 'prod',
                                      '--vhosts', 'cashier_accounts', '--pattern', '/^dod/',
                                      '--config', cfg])

    sys.modules.pop('rabbitmq_.rabbitmq_fleet', None)  # runpy иначе шумит о втором заходе
    with pytest.raises(SystemExit) as exc:
        runpy.run_module('rabbitmq_.rabbitmq_fleet', run_name='__main__')

    assert exc.value.code == 10
    out = capsys.readouterr().out
    assert 'dod_order' in out and '<== паттерн' in out and 'находок: 1' in out
    assert 'other_q' not in out
    assert seen[0].full_url == 'https://rb.example.com:443/api/queues/cashier_accounts'


def test_cli_nothing_found_exits_zero(tmp_path, monkeypatch, capsys):
    cfg = _conf_file(tmp_path, json.dumps({'prod': CONF['prod']}))
    _urlopen(monkeypatch, [])
    monkeypatch.setattr(sys, 'argv', ['rabbitmq_fleet', '--envs', 'prod', '--vhosts', 'v',
                                      '--config', cfg])

    sys.modules.pop('rabbitmq_.rabbitmq_fleet', None)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module('rabbitmq_.rabbitmq_fleet', run_name='__main__')

    assert exc.value.code == 0
    assert 'находок: 0' in capsys.readouterr().out


def test_cli_missing_config_reports_and_exits_1(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['rabbitmq_fleet', '--config', str(tmp_path / 'nope.json')])

    sys.modules.pop('rabbitmq_.rabbitmq_fleet', None)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module('rabbitmq_.rabbitmq_fleet', run_name='__main__')

    assert 'нет конфига' in str(exc.value.args[0])


# ————— подставные —————


def _capture_mgmt(monkeypatch, results=((None, None),)):
    """Подмена rabbitmq_mgmt_get внутри модуля флота: копит вызовы, ответы — по списку."""
    calls = []

    def fake(host, path, user, password, port, scheme='http'):
        calls.append({'host': host, 'path': path, 'user': user, 'password': password,
                      'port': port, 'scheme': scheme})
        return results[min(len(calls) - 1, len(results) - 1)]

    monkeypatch.setattr(fleet, 'rabbitmq_mgmt_get', fake)
    return calls


class _Resp:
    def __init__(self, raw):
        self._raw = raw

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _urlopen(monkeypatch, payload):
    """Настоящий HTTP-слой до двойника urlopen: для прогонов через runpy (там код модуля свежий)."""
    seen = []

    def fake(request, timeout=None, context=None):
        seen.append(request)
        return _Resp(json.dumps(payload).encode('utf-8'))

    monkeypatch.setattr(urllib.request, 'urlopen', fake)
    return seen
