"""Тесты `whatsapp_inbox` — на журнале-образце, без сети."""
import json

from whatsapp_ import whatsapp_inbox as m


def _log(tmp_path, monkeypatch, rows):
    path = tmp_path / 'inbox.jsonl'
    path.write_text('\n'.join(json.dumps(r) for r in rows) + '\nмусор\n', encoding='utf-8')
    monkeypatch.setattr(m, 'WHATSAPP_INBOX_FILE', path)


ROWS = [
    {'id': '1', 'ts': 100, 'chat': '380960587717@s.whatsapp.net', 'alt': '', 'name': 'Ира', 'fromMe': False, 'text': 'Привет', 'media': None},
    {'id': '2', 'ts': 200, 'chat': '380960587717@s.whatsapp.net', 'alt': '', 'name': '', 'fromMe': True, 'text': 'Здравствуйте', 'media': None},
    {'id': '3', 'ts': 300, 'chat': '9999@lid', 'alt': '380501112233@s.whatsapp.net', 'name': 'Олег', 'fromMe': False, 'text': 'Счёт', 'media': {'type': 'documentMessage', 'file': 'a.pdf'}},
]


def test_filter_by_number_and_lid_alt(tmp_path, monkeypatch):
    _log(tmp_path, monkeypatch, ROWS)
    assert [r['text'] for r in m.whatsapp_inbox_read('+380 96 058 77 17')] == ['Привет', 'Здравствуйте']
    got = m.whatsapp_inbox_read('380501112233')
    assert len(got) == 1 and got[0]['chat'] == '380501112233' and got[0]['media']['type'] == 'documentMessage'


def test_own_since_limit_and_missing_file(tmp_path, monkeypatch):
    _log(tmp_path, monkeypatch, ROWS)
    assert [r['dir'] for r in m.whatsapp_inbox_read(own=False)] == ['они', 'они']
    assert [r['text'] for r in m.whatsapp_inbox_read(since=150)] == ['Здравствуйте', 'Счёт']
    assert len(m.whatsapp_inbox_read(limit=1)) == 1
    monkeypatch.setattr(m, 'WHATSAPP_INBOX_FILE', tmp_path / 'нет.jsonl')
    assert m.whatsapp_inbox_read() == []
