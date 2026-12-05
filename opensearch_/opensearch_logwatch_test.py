"""Тесты logwatch: среда в подписи при нескольких средах, раздельные счётчики (без сети)."""
import runpy
import sys
from collections import Counter

import pytest

import opensearch_.opensearch_ as generic
import opensearch_.opensearch_logwatch as lw


def _hit(svc, msg='Exception happen in queue N'):
    return {'_source': {'jsonPayload': {'serviceName': svc, 'message': msg,
                                        'logLevel': 'ERROR'}}}


def _hits_by_index(mapping):
    """Хиты по индексу: index_fmt уже развёрнут в имена сред."""
    def fake(index, query, env=None, **kw):
        return mapping.get(index, [])
    return fake


def test_logwatch_new_by_env_counts_per_env(monkeypatch):
    """Одна подпись в двух средах — в new общий счётчик, в new_by_env — раздельные."""
    monkeypatch.setattr(lw, 'KNOWN_FILE', '')
    gw = 'cashier-api-gateway'
    monkeypatch.setattr(lw, 'opensearch_hits', _hits_by_index({
        'cashier-prod-fpm-*': [_hit(gw)],
        'cashier-stage-fpm-*': [_hit(gw), _hit(gw), _hit('cashier-notification')],
    }))
    got = lw.opensearch_logwatch('2h', ('prod', 'stage'), 'cashier-{env}-fpm-*')
    (svc, sig), n = got['new'].most_common(1)[0]
    assert svc == gw and n == 3
    assert got['new_by_env'][('stage', gw, sig)] == 2
    assert got['new_by_env'][('prod', gw, sig)] == 1
    assert got['samples'] == {'cashier-prod-fpm-*': 1, 'cashier-stage-fpm-*': 3}


def test_lines_multi_env_put_env_in_brackets():
    """Строка сводки при двух средах: `[stage svc]` — «где» читается из вывода."""
    got = {'new': Counter({('svc', 'sig'): 3}),
           'new_by_env': Counter({('stage', 'svc', 'sig'): 2, ('prod', 'svc', 'sig'): 1})}
    lines = lw.opensearch_logwatch_lines(got, ('prod', 'stage'))
    assert lines[0].startswith('     2') and '[stage svc]' in lines[0]
    assert any('[prod svc]' in l for l in lines)


def test_lines_single_env_keeps_compact():
    """Одна среда — прежний формат `[svc]`, без префикса среды."""
    got = {'new': Counter({('svc', 'sig'): 3}), 'new_by_env': Counter()}
    [line] = lw.opensearch_logwatch_lines(got, ('prod',))
    assert line == '     3  [svc]  sig'


def _cli(monkeypatch, capsys, envs, mapping):
    """CLI-прогон модуля (как обёртка проекта через runpy), хиты — подделка по индексам."""
    monkeypatch.delenv('OPENSEARCH_LOGWATCH_KNOWN', raising=False)
    monkeypatch.delenv('OPENSEARCH_INDEX_FMT', raising=False)
    # как обёртка проекта: модуль исполняется заново с run_name='__main__';
    # запись из sys.modules убрать, чтобы runpy не предупреждал о втором заходе
    sys.modules.pop('opensearch_.opensearch_logwatch', None)
    monkeypatch.setattr(generic, 'opensearch_hits', _hits_by_index(mapping))
    monkeypatch.setattr(sys, 'argv', ['opensearch_logwatch', '--index-fmt',
                                      'cashier-{env}-fpm-*', '--envs', envs])
    with pytest.raises(SystemExit) as ex:
        runpy.run_module('opensearch_.opensearch_logwatch', run_name='__main__')
    return ex.value.code, capsys.readouterr().out


def test_cli_multi_env_marks_env(monkeypatch, capsys):
    """`watch --envs dev,stage`: stage-only подпись помечена средой, rc 3."""
    gw = 'cashier-api-gateway'
    code, out = _cli(monkeypatch, capsys, 'dev,stage',
                     {'cashier-stage-fpm-*': [_hit(gw)] * 560})
    assert code == 3
    assert '[stage cashier-api-gateway]' in out
    assert 'dev cashier-api-gateway' not in out  # пустая среда строк не добавляет


def test_cli_single_env_stays_clean(monkeypatch, capsys):
    """`watch --envs stage`: без префикса среды — одна среда и так известна."""
    code, out = _cli(monkeypatch, capsys, 'stage',
                     {'cashier-stage-fpm-*': [_hit('cashier-notification')]})
    assert code == 3
    assert '[cashier-notification]' in out
    assert 'stage cashier' not in out


def test_cli_clean_output_unchanged(monkeypatch, capsys):
    """Чисто — прежняя сводка и rc 0, среда тут ни при чём."""
    code, out = _cli(monkeypatch, capsys, 'dev,stage', {})
    assert code == 0
    assert 'чисто' in out
