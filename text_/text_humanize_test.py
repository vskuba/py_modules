"""Тесты `text_humanize` — офлайн: модель подменена, бинарь gx10 не зовём."""
import pytest

from text_.text_humanize import text_humanize

SRC = ('# Итоги\n\nСтоит отметить, что 12 из 14 сценариев (PASS) прошли, см. https://a.io/x. '
       'Код `payCurrency` цел.\n\n- пункт один\n- пункт два\n')


def _ok(text, system):
    return text.replace('Стоит отметить, что ', '')


def test_placeholders_restored_and_url_period_kept():
    got = text_humanize(SRC, call=_ok)
    assert 'https://a.io/x. ' in got['text'] and '`payCurrency`' in got['text']
    assert 'Стоит отметить' not in got['text'] and got['retried'] == []


def test_changed_number_retried_then_fails():
    with pytest.raises(RuntimeError, match='числа'):
        text_humanize(SRC, call=lambda t, s: t.replace('12', '13'))


def test_lost_list_item_retried_once_then_ok():
    calls = []

    def flaky(text, system):
        calls.append(1)
        return text.replace('- пункт два', '') if len(calls) == 1 else text

    got = text_humanize(SRC, call=flaky)
    assert got['retried'] == [1] and '- пункт два' in got['text']


LONG = 'Стоит отметить, что система осуществляет мониторинг платежей и 12 сценариев'
HTML = ('<html><body><nav><a href="#a">Оглавление</a></nav><h2>Заголовок</h2>'
        f'<p>{LONG} <b>важно</b> <code>payCurrency</code>.</p><ul><li>{LONG} (PASS)</li></ul></body></html>')


def _strip(text, system):
    return text.replace('Стоит отметить, что ', '').replace('система осуществляет мониторинг', 'мы следим за')


def test_html_only_text_of_leaf_blocks_changes():
    got = text_humanize(HTML, call=_strip)
    assert got['fmt'] == 'html' and got['changed'] == 2 and got['kept'] == 0
    assert 'Стоит' not in got['text'] and '<nav><a href="#a">Оглавление</a></nav>' in got['text']
    assert '<b>важно</b> <code>payCurrency</code>' in got['text']


def test_html_broken_item_kept_as_is_not_fatal():
    got = text_humanize(HTML, call=lambda t, s: t.replace('</b>', '').replace('12', '13'))
    assert got['kept'] == 2 and got['text'] == HTML


def test_html_missing_marker_retried_alone():
    calls = []

    def flaky(text, system):
        calls.append(text)
        return '' if len(calls) == 1 else _strip(text, system)

    got = text_humanize(HTML, call=flaky)
    assert got['changed'] == 2 and len(got['retried']) == 2
