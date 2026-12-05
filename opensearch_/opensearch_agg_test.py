"""Тесты agg-распечатки: пустой результат обязан быть назван, данные — как прежде (без сети)."""
import sys

import opensearch_.opensearch_ as generic
import opensearch_.opensearch_agg as agg_mod
from opensearch_.opensearch_ import main
from opensearch_.opensearch_agg import opensearch_agg_report


def _search(total, buckets=None, agg_key='_g0'):
    """Кластер-подделка: total хитов, бакеты `buckets`; agg_key=None — вообще без agg-узла."""
    def fake(body, env=None, timeout=90):
        res = {'hits': {'total': {'value': total, 'relation': 'eq'}, 'hits': []}}
        if agg_key:
            res['aggregations'] = {agg_key: {'buckets': buckets if buckets is not None else []}}
        return res
    return fake


def test_report_zero_hits_names_index_and_window(monkeypatch):
    """Ноль хитов — явная строка, а не молчание: «нет документов» ≠ «сломанный запрос»."""
    monkeypatch.setattr(agg_mod, 'opensearch_search', _search(0))
    [line] = opensearch_agg_report('cashier-stage-fpm-*', groups=['severity'],
                                   query='resource.labels.namespace_name:"nonexistent-ns"')
    assert line.startswith('# 0 документов по запросу')
    assert 'cashier-stage-fpm-*' in line and 'окно не задано' in line


def test_report_zero_hits_shows_time_window(monkeypatch):
    """Окно в пояснении: границы запроса видны в той же строке."""
    monkeypatch.setattr(agg_mod, 'opensearch_search', _search(0))
    [line] = opensearch_agg_report('idx', groups=['severity'],
                                   time_from='2026-12-05T00:00:00Z', time_to='2026-12-05T12:00:00Z')
    assert '2026-12-05T00:00:00Z…2026-12-05T12:00:00Z' in line


def test_report_hits_but_empty_field_says_so(monkeypatch):
    """Хиты есть, бакетов нет — это мёртвое поле группировки, строка прямо об этом."""
    monkeypatch.setattr(agg_mod, 'opensearch_search', _search(145))
    [line] = opensearch_agg_report('idx', groups=['severity'])
    assert line == '# 145 документов, но поле severity пустое — не то поле?'


def test_report_several_empty_fields_listed(monkeypatch):
    """Несколько полей — перечислены все."""
    monkeypatch.setattr(agg_mod, 'opensearch_search', _search(10))
    [line] = opensearch_agg_report('idx', groups=['a', 'b.keyword'])
    assert 'поля a, b.keyword пустые' in line


def test_report_total_bare_int_supported(monkeypatch):
    """Старый кластер кладёт total голым числом — счётчик в пояснении не должен осыпаться."""
    def fake(body, env=None, timeout=90):
        return {'hits': {'total': 7, 'hits': []}, 'aggregations': {'_g0': {'buckets': []}}}
    monkeypatch.setattr(agg_mod, 'opensearch_search', fake)
    [line] = opensearch_agg_report('idx', groups=['f'])
    assert line.startswith('# 7 документов')


def test_report_rows_shape_unchanged(monkeypatch):
    """Непустой результат — прежние `count\\tпуть` строки (лист вложенной цепи), без `#`-пояснений."""
    buckets = [{'key': 'stage', 'doc_count': 5,
                '_g1': {'buckets': [{'key': 'ERROR', 'doc_count': 3}]}}]
    monkeypatch.setattr(agg_mod, 'opensearch_search', _search(5, buckets))
    out = opensearch_agg_report('idx', groups=['env', 'severity'])
    assert out == ['3\tstage\tERROR']


def test_cli_agg_zero_hits_prints_note(monkeypatch, capsys):
    """Связка CLI: `agg … --group …` при нуле печатает пояснение и выходит с кодом 0, а не молчит."""
    monkeypatch.setattr(generic, 'opensearch_env', lambda env_file: {'url': 'x'})
    monkeypatch.setattr(agg_mod, 'opensearch_search', _search(0))
    monkeypatch.setattr(sys, 'argv', ['opensearch_', 'agg', 'cashier-stage-fpm-*',
                                      'resource.labels.namespace_name:"nonexistent-ns"',
                                      '--group', 'severity'])
    main()
    out = capsys.readouterr().out
    assert '# 0 документов по запросу' in out and 'cashier-stage-fpm-*' in out


def test_cli_agg_hist_empty_field_says_so(monkeypatch, capsys):
    """CLI с --hist: хиты есть, бакетов по дате нет — названо поле даты."""
    monkeypatch.setattr(generic, 'opensearch_env', lambda env_file: {'url': 'x'})
    monkeypatch.setattr(agg_mod, 'opensearch_search', _search(42, agg_key='_hist'))
    monkeypatch.setattr(sys, 'argv', ['opensearch_', 'agg', 'idx', 'all', '--hist', 'ts'])
    main()
    assert '# 42 документов, но поле ts пустое — не то поле?' in capsys.readouterr().out
