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


def test_html_goes_by_sections_with_tag_check():
    html = '<html><body><h2>A</h2><p>Стоит отметить, что да</p></body></html>'
    got = text_humanize(html, call=lambda t, s: t.replace('Стоит отметить, что ', ''))
    assert got['fmt'] == 'html' and 'Стоит' not in got['text']
    with pytest.raises(RuntimeError):
        text_humanize(html, call=lambda t, s: t.replace('</p>', ''))
