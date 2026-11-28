"""Тесты `whatsapp_` — офлайн: мост подменён, в WhatsApp ничего не уходит."""
import pytest

from whatsapp_ import whatsapp_ as m


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setattr(m, 'WHATSAPP_DATA', tmp_path / 'drafts')
    calls = []
    monkeypatch.setattr(m, '_bridge', lambda argv: calls.append(argv) or {'ok': True, 'to': 'x', 'ids': ['A1']})
    return calls


def test_send_refused_until_approved(_data):
    draft = m.whatsapp_draft('+380 50 123-45-67', text='Добрый день')
    assert draft['to'] == '380501234567' and draft['approved'] is False
    assert 'не одобрен' in m.whatsapp_send(draft['id'])['error'] and _data == []
    m.whatsapp_approve(draft['id'])
    assert m.whatsapp_send(draft['id'])['ok'] and len(_data) == 1


def test_second_send_of_same_draft_is_refused(_data):
    draft = m.whatsapp_draft('380501234567', text='Отчёт готов')
    m.whatsapp_approve(draft['id'])
    m.whatsapp_send(draft['id'])
    assert 'уже отправлен' in m.whatsapp_send(draft['id'])['error'] and len(_data) == 1


def test_failed_send_not_marked_sent(monkeypatch):
    draft = m.whatsapp_draft('380501234567', text='Привет')
    m.whatsapp_approve(draft['id'])
    monkeypatch.setattr(m, '_bridge', lambda argv: {'ok': False, 'error': 'обрыв'})
    assert not m.whatsapp_send(draft['id'])['ok'] and m.whatsapp_show(draft['id'])['sent'] is None


def test_bad_input_refused_early(tmp_path):
    with pytest.raises(ValueError, match='номер'):
        m.whatsapp_draft('123', text='x')
    with pytest.raises(ValueError, match='пустое'):
        m.whatsapp_draft('380501234567')
    empty = tmp_path / 'r.pdf'
    empty.write_bytes(b'')
    with pytest.raises(ValueError, match='пуст'):
        m.whatsapp_draft('380501234567', files=[str(empty)])


def test_files_and_caption_reach_bridge(tmp_path, _data):
    pdf = tmp_path / 'report.pdf'
    pdf.write_bytes(b'%PDF-1.4 x')
    draft = m.whatsapp_draft('380501234567', text='Отчёт', files=[str(pdf)], caption='Итоги')
    m.whatsapp_approve(draft['id'])
    m.whatsapp_send(draft['id'])
    argv = _data[0]
    assert argv[:3] == ['send', '--to', '380501234567'] and '--file' in argv and '--caption' in argv


def test_bad_draft_id_refused():
    with pytest.raises(ValueError):
        m.whatsapp_show('../../etc/passwd')
