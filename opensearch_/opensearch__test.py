"""`opensearch__test`: конфиг доступа, ротация cookie, сборка запроса, разбор хитов — офлайн.

Кластер мёртв для теста: `urllib.request.urlopen` и `opensearch_search` подменены, env-файл —
только в tmp_path. Проверяем то, что на живой установке видно только руками: отказ назван по
причине, а не «HTTP 500», ротация пишется именно туда, где читалось, `--sort -поле` argparse
не съедает как флаг, а пустой запрос не оборачивается в лишний bool.
"""
import argparse
import io
import json
import sys
import urllib.error
import urllib.request
from email.message import Message

import pytest

import opensearch_.opensearch_ as mod
from opensearch_.opensearch_ import (
    _build_body, _iso, _join_sort, _parse_set_cookie, _persist_cookies, _query_clause,
    main, opensearch_count, opensearch_env, opensearch_filters, opensearch_hits,
    opensearch_search,
)


def _env_file(tmp_path, url='https://os.example.com/', strategy='opensearch-with-long-numerals',
              cookie='AAA', saml='BBB', drop=()):
    """env-файл в tmp_path; drop — какие ключи не писать вовсе."""
    lines = []
    for key, val in (('OPENSEARCH_URL', url), ('OPENSEARCH_STRATEGY', strategy),
                     ('OPENSEARCH_COOKIE', cookie), ('OPENSEARCH_COOKIE_SAML', saml)):
        if key not in drop:
            lines.append(f'{key}={val}')
    p = tmp_path / '.env.local'
    p.write_text('\n'.join(lines) + '\n')
    return str(p)


def _env(tmp_path, **kw):
    return {'file': _env_file(tmp_path, **kw),
            'url': 'https://os.example.com', 'strategy': 'strat',
            'cookies': {'security_authentication': 'AAA', 'security_authentication_saml1': 'BBB'}}


# ————— конфиг доступа —————

def test_env_reads_file_and_strips_trailing_slash(tmp_path):
    """URL без хвостового `/` — иначе склейка `/internal/search/...` даёт двойной слэш."""
    env = opensearch_env(_env_file(tmp_path))
    assert env['url'] == 'https://os.example.com'
    assert env['strategy'] == 'opensearch-with-long-numerals'
    assert env['cookies'] == {'security_authentication': 'AAA',
                              'security_authentication_saml1': 'BBB'}


def test_env_ignores_comments_and_lowercase_keys(tmp_path):
    """Регексп ключа — `[A-Z_][A-Z0-9_]*`: комментарии и lowercase-строки не конфиг."""
    p = tmp_path / 'e.env'
    p.write_text('# comment\nlower=1\nOPENSEARCH_URL=https://a.b\nOPENSEARCH_STRATEGY=s\n'
                 'OPENSEARCH_COOKIE=c\n')
    env = opensearch_env(str(p))
    assert env['url'] == 'https://a.b'
    assert 'lower' not in env


def test_env_without_file_uses_process_env(tmp_path, monkeypatch):
    """Файла нет — только окружение процесса: путь к missing-файлу легален."""
    monkeypatch.setenv('OPENSEARCH_URL', 'https://from.env')
    monkeypatch.setenv('OPENSEARCH_STRATEGY', 'strat')
    monkeypatch.setenv('OPENSEARCH_COOKIE', 'ck')
    env = opensearch_env(str(tmp_path / 'missing.env'))
    assert env['url'] == 'https://from.env'
    assert env['cookies']['security_authentication'] == 'ck'


def test_env_explicit_file_beats_process_env(tmp_path, monkeypatch):
    """Явный env_file существует — значения из него, процесс не подмешивается."""
    monkeypatch.setenv('OPENSEARCH_URL', 'https://from.env')
    env = opensearch_env(_env_file(tmp_path))
    assert env['url'] == 'https://os.example.com'


@pytest.mark.parametrize('drop,needle', [
    ('OPENSEARCH_URL', 'OPENSEARCH_URL пуст'),
    ('OPENSEARCH_STRATEGY', 'OPENSEARCH_STRATEGY пуст'),
    ('OPENSEARCH_COOKIE', 'OPENSEARCH_COOKIE пуст'),
])
def test_env_names_the_missing_setting(tmp_path, drop, needle):
    """Каждый отсутствующий ключ — отказ с именем ключа, а не молчаливый 401 потом."""
    with pytest.raises(SystemExit, match=needle):
        opensearch_env(_env_file(tmp_path, drop=(drop,)))


def test_env_url_empty_string_is_still_missing(tmp_path, monkeypatch):
    """`OPENSEARCH_URL=` (пустое значение) — это «пусто», а не «хост-пустота»."""
    monkeypatch.delenv('OPENSEARCH_URL', raising=False)
    p = tmp_path / 'e.env'
    p.write_text('OPENSEARCH_URL=\nOPENSEARCH_STRATEGY=s\nOPENSEARCH_COOKIE=c\n')
    with pytest.raises(SystemExit, match='OPENSEARCH_URL пуст'):
        opensearch_env(str(p))


# ————— Set-Cookie и его запись в файл —————

def test_parse_set_cookie_takes_only_the_pair():
    """Из россыпи Set-Cookie — только две `security_authentication*`, значение до `;`."""
    fresh = _parse_set_cookie([
        'security_authentication=NEW; Path=/; HttpOnly; Secure',
        'security_authentication_saml1=NEWS; Max-Age=3600',
        'other_cookie=zzz; Path=/',
    ])
    assert fresh == {'security_authentication': 'NEW', 'security_authentication_saml1': 'NEWS'}


def test_parse_set_cookie_skips_empty_values():
    """Пустое значение — затирание (Max-Age=0), а не ротация: записывать нечего."""
    assert _parse_set_cookie(['security_authentication=; Max-Age=0']) == {}


def test_persist_cookies_rewrites_only_rotated(tmp_path):
    """Протировавшийся cookie меняется в файле, живой — не трогается, env-словарь обновлён."""
    path = _env_file(tmp_path)
    env = {'file': path, 'cookies': {'security_authentication': 'AAA',
                                     'security_authentication_saml1': 'BBB'}}
    _persist_cookies(env, {'security_authentication': 'NEW'})
    text = (tmp_path / '.env.local').read_text()
    assert 'OPENSEARCH_COOKIE=NEW' in text and 'OPENSEARCH_COOKIE_SAML=BBB' in text
    assert env['cookies']['security_authentication'] == 'NEW'


def test_persist_cookies_same_value_keeps_file_untouched(tmp_path):
    """Значение совпало — файл не перезаписывается вообще (mtime не скачет зря)."""
    path = _env_file(tmp_path)
    before = (tmp_path / '.env.local').read_bytes()
    env = {'file': path, 'cookies': {'security_authentication': 'AAA',
                                     'security_authentication_saml1': 'BBB'}}
    _persist_cookies(env, {'security_authentication': 'AAA'})
    assert (tmp_path / '.env.local').read_bytes() == before


def test_persist_cookies_without_file_is_silent(tmp_path):
    """Окружение процесса вместо файла — писать некуда: тихо, без падения."""
    env = {'file': str(tmp_path / 'missing.env'), 'cookies': {'security_authentication': 'AAA'}}
    assert _persist_cookies(env, {'security_authentication': 'NEW'}) is None


# ————— epoch-ms -> ISO —————

def test_iso_from_epoch_milliseconds():
    assert _iso(1700000000000) == '2023-11-14T22:13:20+00:00'


def test_iso_passes_through_non_numbers():
    """bool — technically int, но это не дата: как есть; строка — как есть; None — None."""
    assert _iso(True) is True
    assert _iso('2026-11-07T17:00:00Z') == '2026-11-07T17:00:00Z'
    assert _iso(None) is None


# ————— запрос: clause / фильтры / тело —————

@pytest.mark.parametrize('query', ['all', '*', '', '  all  '])
def test_query_clause_all_is_match_all(query):
    assert _query_clause(query) == {'match_all': {}}


def test_query_clause_lucene_goes_to_query_string():
    assert _query_clause('jsonPayload.message:*nack* AND NOT severity:INFO') == \
        {'query_string': {'query': 'jsonPayload.message:*nack* AND NOT severity:INFO'}}


def test_query_clause_json_brace_is_parsed_not_lucene():
    assert _query_clause('{"term": {"a.keyword": "b"}}') == {'term': {'a.keyword': 'b'}}


def test_query_clause_broken_json_exits_loudly():
    """Сказано «JSON — битый падает, а не тихо уходит в Lucene»."""
    with pytest.raises(SystemExit, match='похож на JSON'):
        _query_clause('{"term": broken')


def test_filters_phrase_and_both_time_bounds():
    fs = opensearch_filters('all', ['jsonPayload.traceId=abc'], '2026-11-01T00:00:00Z',
                            '2026-11-02T00:00:00Z')
    assert fs[1] == {'match_phrase': {'jsonPayload.traceId': 'abc'}}
    assert fs[2] == {'range': {'timestamp': {'gte': '2026-11-01T00:00:00Z',
                                            'lte': '2026-11-02T00:00:00Z',
                                            'format': 'strict_date_optional_time'}}}


def test_filters_time_from_only_and_custom_field():
    fs = opensearch_filters('x', time_from='2026-11-01T00:00:00Z', time_field='@timestamp')
    assert fs[1] == {'range': {'@timestamp': {'gte': '2026-11-01T00:00:00Z',
                                              'format': 'strict_date_optional_time'}}}


def test_filters_value_may_contain_equals():
    """`FIELD=a=b` — ключ до первого `=`, остальное значение."""
    assert opensearch_filters('all', ['k=a=b'])[1] == {'match_phrase': {'k': 'a=b'}}


def _ns(**kw):
    base = dict(filter=None, sort=None, size=100, fields=None, time_field='timestamp',
                time_from=None, time_to=None)
    return argparse.Namespace(**{**base, **kw})


def test_build_body_single_clause_is_not_wrapped_in_bool():
    body = _build_body('idx-*', 'all', _ns())
    assert body['params']['index'] == 'idx-*'
    assert body['params']['body']['query'] == {'match_all': {}}
    assert body['params']['body']['size'] == 100
    assert body['params']['body']['version'] is True


def test_build_body_several_parts_go_under_bool_filter():
    q = _build_body('i', 'all', _ns(filter=['a=b']))['params']['body']['query']
    assert set(q) == {'bool'} and len(q['bool']['filter']) == 2


def test_build_body_sort_minus_is_desc_and_fields_are_includes():
    body = _build_body('i', 'all', _ns(sort='-timestamp', fields='a,b'))['params']['body']
    assert body['sort'] == [{'timestamp': {'order': 'desc', 'unmapped_type': 'boolean'}}]
    assert body['_source'] == {'includes': ['a', 'b']}
    body = _build_body('i', 'all', _ns(sort='timestamp'))['params']['body']
    assert body['sort'][0]['timestamp']['order'] == 'asc'


# ————— count / hits поверх подменённого search —————

def test_count_reads_dict_and_bare_int_total(monkeypatch):
    seen = {}

    def fake(body, env=None, timeout=90):
        seen['size'] = body['params']['body']['size']
        return {'hits': {'total': {'value': 42, 'relation': 'eq'}, 'hits': []}}
    monkeypatch.setattr(mod, 'opensearch_search', fake)
    assert opensearch_count('i') == 42
    assert seen['size'] == 0          # счётчик не тянет сами документы
    monkeypatch.setattr(mod, 'opensearch_search',
                        lambda body, env=None, timeout=90: {'hits': {'total': 7, 'hits': []}})
    assert opensearch_count('i') == 7


def test_hits_prefers_source_timestamp_then_sort(monkeypatch):
    """ts: `timestamp` из _source, нет — `@timestamp`, нет — epoch ms из sort."""
    def fake(body, env=None, timeout=90):
        return {'hits': {'hits': [
            {'_index': 'i1', '_id': 'a', '_source': {'timestamp': '2026-01-01T00:00:00Z'}},
            {'_index': 'i1', '_id': 'b', '_source': {'@timestamp': 'X'}},
            {'_index': 'i2', '_id': 'c', '_source': {'message': 'm'},
             'sort': [1700000000000]},
        ]}}
    monkeypatch.setattr(mod, 'opensearch_search', fake)
    out = opensearch_hits('i')
    assert [h['ts'] for h in out] == ['2026-01-01T00:00:00Z', 'X',
                                      '2023-11-14T22:13:20+00:00']
    assert out[0]['index'] == 'i1' and out[2]['id'] == 'c'
    assert out[2]['_source'] == {'message': 'm'}


def test_hits_defaults_sort_by_timestamp_size_100(monkeypatch):
    """По умолчанию лента: sort=timestamp asc, size=100 — иначе pipe берёт не то окно."""
    seen = {}

    def fake(body, env=None, timeout=90):
        seen.update(body['params']['body'])
        return {'hits': {'hits': [], 'total': {'value': 0}}}
    monkeypatch.setattr(mod, 'opensearch_search', fake)
    assert opensearch_hits('i', 'all') == []
    assert seen['sort'] == [{'timestamp': {'order': 'asc', 'unmapped_type': 'boolean'}}]
    assert seen['size'] == 100


# ————— argv: argparse и `-поле` —————

def test_join_sort_glues_negative_field():
    assert _join_sort(['x', '--sort', '-ts', 'y']) == ['x', '--sort=-ts', 'y']


def test_join_sort_leaves_others_alone():
    assert _join_sort(['--sort=ts', '--sort']) == ['--sort=ts', '--sort']
    assert _join_sort(['--size', '5']) == ['--size', '5']


# ————— opensearch_search: HTTP-механика —————

class _Resp:
    def __init__(self, payload, set_cookies=()):
        self._payload = payload
        self.headers = Message()
        for c in set_cookies:
            self.headers.add_header('Set-Cookie', c)

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_search_posts_url_headers_and_returns_raw_response(tmp_path, monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=None, context=None):
        seen['url'] = req.full_url
        seen['method'] = req.get_method()
        seen['cookie'] = req.get_header('Cookie')
        # urllib раскладывает имена заголовков по-своему (capitalize), читаем как есть:
        seen['xsrf'] = {k.lower(): v for k, v in req.header_items()}['osd-xsrf']
        seen['data'] = json.loads(req.data)
        return _Resp(json.dumps({'rawResponse': {'hits': {'total': 0}}}),
                     set_cookies=['security_authentication=ROT; Path=/; Secure'])

    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    env = _env(tmp_path)
    raw = opensearch_search({'params': {'index': 'i', 'body': {}}}, env=env)
    assert raw == {'hits': {'total': 0}}
    assert seen['url'] == 'https://os.example.com/internal/search/strat'
    assert seen['method'] == 'POST' and seen['xsrf'] == 'osd-fetch'
    assert 'security_authentication=AAA' in seen['cookie']
    assert seen['data']['params']['index'] == 'i'
    # ротация доехала до того же файла, из которого читали:
    assert 'OPENSEARCH_COOKIE=ROT' in (tmp_path / '.env.local').read_text()


def test_search_http_401_calls_dead_session_and_still_saves_rotation(tmp_path, monkeypatch):
    """401 от прокладки: названа причина «сессия мертва», а свежий Set-Cookie сохранён."""
    def fake_urlopen(req, timeout=None, context=None):
        hdrs = Message()
        hdrs.add_header('Set-Cookie', 'security_authentication_saml1=NEWSAML; Path=/')
        raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', hdrs,
                                     io.BytesIO(b'{"statusCode":401}'))
    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    env = _env(tmp_path)
    with pytest.raises(SystemExit, match=r'HTTP 401.*сессия мертва'):
        opensearch_search({'params': {}}, env=env)
    assert 'OPENSEARCH_COOKIE_SAML=NEWSAML' in (tmp_path / '.env.local').read_text()


def test_search_http_500_does_not_claim_dead_session(tmp_path, monkeypatch):
    """500 — это не умершая сессия (например, неверная стратегия): ложная подсказка вредит."""
    def fake_urlopen(req, timeout=None, context=None):
        raise urllib.error.HTTPError(req.full_url, 500, 'Server Error', Message(),
                                     io.BytesIO(b'Search strategy not found'))
    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    with pytest.raises(SystemExit) as ei:
        opensearch_search({'params': {}}, env=_env(tmp_path))
    msg = str(ei.value)
    assert 'HTTP 500' in msg and 'strategy' in msg and 'мертва' not in msg


def test_search_without_raw_response_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(urllib.request, 'urlopen',
                        lambda req, timeout=None, context=None: _Resp('{"ok": true}'))
    with pytest.raises(SystemExit, match='rawResponse'):
        opensearch_search({'params': {}}, env=_env(tmp_path))


# ————— CLI —————

def test_cli_search_prints_ndjson(monkeypatch, capsys):
    monkeypatch.setattr(mod, 'opensearch_env', lambda env_file: {'url': 'x'})
    monkeypatch.setattr(mod, 'opensearch_search', lambda body, env=None, timeout=90:
                        {'hits': {'hits': [{'_index': 'i', '_id': '7',
                                           '_source': {'timestamp': 'T'}}]}})
    monkeypatch.setattr(sys, 'argv', ['opensearch_', 'search', 'idx-*', 'all'])
    main()
    line = json.loads(capsys.readouterr().out)
    assert line['id'] == '7' and line['ts'] == 'T'


def test_cli_count_prints_plain_number(monkeypatch, capsys):
    monkeypatch.setattr(mod, 'opensearch_env', lambda env_file: {'url': 'x'})
    monkeypatch.setattr(mod, 'opensearch_search', lambda body, env=None, timeout=90:
                        {'hits': {'total': {'value': 3}, 'hits': []}})
    monkeypatch.setattr(sys, 'argv', ['opensearch_', 'count', 'idx-*', 'all'])
    main()
    assert capsys.readouterr().out == '3\n'


def test_cli_sort_minus_reaches_body_as_desc(monkeypatch, capsys):
    """`--sort -timestamp`: склейка _join_sort доходит до тела как desc, а не «нет такого флага»."""
    seen = {}

    def fake(body, env=None, timeout=90):
        seen.update(body['params']['body'])
        return {'hits': {'hits': []}}
    monkeypatch.setattr(mod, 'opensearch_env', lambda env_file: {'url': 'x'})
    monkeypatch.setattr(mod, 'opensearch_search', fake)
    monkeypatch.setattr(sys, 'argv', ['opensearch_', 'search', 'i', 'all', '--sort', '-ts'])
    main()
    assert seen['sort'] == [{'ts': {'order': 'desc', 'unmapped_type': 'boolean'}}]


def test_cli_search_raw_prints_json(monkeypatch, capsys):
    monkeypatch.setattr(mod, 'opensearch_env', lambda env_file: {'url': 'x'})
    monkeypatch.setattr(mod, 'opensearch_search', lambda body, env=None, timeout=90:
                        {'hits': {'total': 0}})
    monkeypatch.setattr(sys, 'argv', ['opensearch_', 'search', 'i', 'all', '--raw'])
    main()
    assert json.loads(capsys.readouterr().out) == {'hits': {'total': 0}}


def test_cli_agg_without_group_or_hist_errors(monkeypatch):
    """agg без уровня разбивки — argparse-ошибка, а не пустой запрос к кластеру."""
    monkeypatch.setattr(mod, 'opensearch_env', lambda env_file: {'url': 'x'})
    monkeypatch.setattr(sys, 'argv', ['opensearch_', 'agg', 'i', 'all'])
    with pytest.raises(SystemExit):
        main()
