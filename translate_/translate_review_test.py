"""Тесты `translate_review`: разбор ответа, куски, охрана кандидата, сырой запрос, CLI — офлайн.

Модель не зовётся: `_ask` подменён функцией-ответом, а сам `_ask` проверяется с подставным
реестром (`ai.provider.ai_provider_registry` в sys.modules, `pydantic_ai` не грузится) и
подставным httpx. Проверяется то, что решает исход вычитки: кандидат взят из текста или выдуман,
какой строки он место, что легло в JSON и что напечатано, когда кусок не прочитан."""
import json
import sys
import types

import pytest

import translate_.translate_review as review
from translate_.translate_review import _chunks, _parse, main, translate_review_chunk, translate_review_file


# ————— разбор ответа модели —————

def test_parse_reads_array_wrapped_in_prose():
    """Модель добавила пояснение до и после массива — кандидаты читаются, `why` необязательно."""
    assert _parse('Вот находки: [{"from": "а", "to": "б", "why": "у"}, {"from": "в", "to": "г"}]') == \
        [{'from': 'а', 'to': 'б', 'why': 'у'}, {'from': 'в', 'to': 'г'}]


def test_parse_ignores_junk_and_candidates_without_replacement():
    """Строки вместо объектов и кандидат без `to` — не правка, в список они не попадут."""
    assert _parse('[{"from": "а", "to": "б"}, "текст", 7, {"from": "в"}]') == [{'from': 'а', 'to': 'б'}]


def test_parse_returns_empty_when_answer_is_not_an_array():
    """Ни массива, ни пустого `[]` в ответе — пусто, а не половина строки, ставшая правкой."""
    assert _parse('Ошибок нет, текст хороший') == []
    assert _parse('') == []
    assert _parse('{"from": "а", "to": "б"}') == []
    assert _parse('мусор [] хвост') == []


# ————— нарезка на куски —————

def test_chunks_prefix_every_block_with_its_line():
    """Каждый блок в куске начинается с `[строка]` — по этим меткам кандидат получает строку."""
    [chunk] = _chunks([{'line': 3, 'text': ' перший блок '}, {'line': 7, 'text': 'другий блок'}], 2500)
    assert chunk == {'line': 3, 'text': '[3] перший блок\n[7] другий блок'}


def test_chunks_cut_at_block_boundary_before_size():
    """Кусок режется по границе блоков до превышения `size`, а не посреди фразы."""
    blocks = [{'line': 1, 'text': 'а' * 100}, {'line': 5, 'text': 'б' * 100}, {'line': 9, 'text': 'в' * 100}]
    chunks = _chunks(blocks, 250)
    assert [c['line'] for c in chunks] == [1, 9]
    assert '[5]' in chunks[0]['text'] and '[9]' not in chunks[0]['text']
    assert chunks[1]['text'].startswith('[9] ')


# ————— один кусок: охрана кандидата —————

def test_chunk_accepts_candidate_and_marks_line_of_its_block(monkeypatch):
    """Кандидат дословно стоит в куске — принят, строка — метка того блока, где он найден."""
    _answer(monkeypatch, [{'from': 'Зібрані одним канатом', 'to': 'Зібрані в один канат', 'why': 'калька'}])
    chunk = {'line': 7, 'text': '[7] Студію названо ім’ям господині.\n[12] Зібрані одним канатом тим.'}
    ok, bad = translate_review_chunk(chunk)
    assert ok == [{'from': 'Зібрані одним канатом', 'to': 'Зібрані в один канат', 'why': 'калька', 'line': 12}]
    assert bad == []


def test_chunk_drops_candidate_model_invented(monkeypatch):
    """`from` нет в тексте куска — это выдумка модели, отброшена названной причиной."""
    _answer(monkeypatch, [{'from': 'видуманий рядок', 'to': 'інший', 'why': 'x'}])
    ok, bad = translate_review_chunk({'line': 4, 'text': '[4] Тут узагалі інший текст.'})
    assert ok == []
    assert bad == [{'from': 'видуманий рядок', 'to': 'інший', 'why': 'x', 'reason': 'нет в тексте (выдумка модели)'}]


def test_chunk_drops_candidate_touching_numbers(monkeypatch):
    """Кандидата, меняющего цифру, снимает охрана `translate_fixes`: текст его, но факт он правит."""
    _answer(monkeypatch, [{'from': 'Версія 2.0 вийшла', 'to': 'Версія 2 вийшла', 'why': 'стиль'}])
    ok, bad = translate_review_chunk({'line': 2, 'text': '[2] Версія 2.0 вийшла виходом.'})
    assert ok == [] and [b['reason'] for b in bad] == ['меняет цифры/латиницу']


def test_chunk_prompt_names_languages_and_carries_block_text(monkeypatch):
    """Подсказка: пара языков подставлена, текст куска внутри, ответ просят только массивом JSON."""
    calls = _answer(monkeypatch, [])
    translate_review_chunk({'line': 1, 'text': '[1] Кожна працює без будь-якої теми'}, src='Russian', dst='Ukrainian')
    prompt = calls[0]['prompt']
    assert 'Russian words' in prompt and 'native Ukrainian copy editor' in prompt
    assert '[1] Кожна працює без будь-якої теми' in prompt
    assert 'Return ONLY a JSON array' in prompt


# ————— файл целиком —————

def test_file_asks_per_chunk_and_returns_candidates(tmp_path, monkeypatch):
    """Файл: блоки идут в куски, кандидаты собираются с номером строки из файла."""
    page = _page(tmp_path, '<html>\n<body>\n<div>Кожна працює без будь-якої теми</div>\n'
                          '<p>Студія названа ім’ям господині</p>\n</body>\n</html>\n')
    calls = _answer(monkeypatch, [{'from': 'Студія названа', 'to': 'Студію названо', 'why': 'рід'}])
    ok, bad = translate_review_file(str(page), workers=1)
    assert ok == [{'from': 'Студія названа', 'to': 'Студію названо', 'why': 'рід', 'line': 4}]
    assert bad == [] and len(calls) == 1
    assert 'Кожна працює' in calls[0]['prompt']


def test_file_lines_filter_asks_only_that_range(tmp_path, monkeypatch):
    """`--lines 3-3`: модель видит только блоки этого диапазона строк, лишние куски не шлются."""
    page = _page(tmp_path, '<html>\n<body>\n<div>Перший блок сторінки</div>\n'
                          '<p>Другий блок сторінки</p>\n</body>\n</html>\n')
    calls = _answer(monkeypatch, [])
    translate_review_file(str(page), lines=(3, 3), workers=1)
    assert len(calls) == 1
    assert 'Перший блок' in calls[0]['prompt'] and 'Другий блок' not in calls[0]['prompt']


def test_file_skips_blocks_shorter_than_a_word(tmp_path, monkeypatch):
    """Абзац короче трёх знаков модель не гоняет: лишний запрос — лишние деньги."""
    page = tmp_path / 'notes.txt'
    page.write_text('абв гд еж\n\nйк\n', encoding='utf-8')
    calls = _answer(monkeypatch, [])
    translate_review_file(str(page), workers=1)
    assert len(calls) == 1 and 'абв' in calls[0]['prompt']


def test_file_reports_dead_chunk_instead_of_clean_zero(tmp_path, monkeypatch):
    """Кусок упал — это не «ошибок нет»: отброшенный назван причиной падения и номером строки."""
    page = _page(tmp_path, '<html>\n<body>\n<div>Трохи тексту для одного куска</div>\n</body>\n</html>\n')
    _answer(monkeypatch, RuntimeError('мертва модель'))
    ok, bad = translate_review_file(str(page), workers=2)
    assert ok == []
    assert [b['reason'] for b in bad] == ['кусок со строки 3: мертва модель']


def test_file_progress_counts_chunks(tmp_path, monkeypatch):
    """Прогресс вызывается на каждый кусок с итоговым числом кандидатов — по нему CLI и молчит, и печатает."""
    page = _page(tmp_path, '<html>\n<body>\n<div>' + 'а' * 3000 + ' абвг</div>\n<div>' + 'б' * 3000 +
                          ' абвг</div>\n</body>\n</html>\n')
    _answer(monkeypatch, [{'from': 'абвг', 'to': 'гдежз', 'why': 'w'}])
    seen = []
    translate_review_file(str(page), size=3050, workers=1, progress=lambda i, n, k: seen.append((i, n, k)))
    assert seen == [(1, 2, 1), (2, 2, 2)]


# ————— сырой запрос к модели —————

def test_ask_builds_chat_request_from_provider_strategy(monkeypatch):
    """Запрос: адрес из стратегии, имя модели от `raw_model` (не хвост реестра), ключ в Bearer, timeout как просили."""
    sent = _provider(monkeypatch, ('https://gx.internal/v1/', 'sekret'), 'QwenLocal',
                     {'chat_template_kwargs': {'enable_thinking': False}}, answer='[]')
    assert review._ask('gx10/qwen-large', 'PROMPT', 30) == '[]'
    assert sent['url'] == 'https://gx.internal/v1/chat/completions'
    assert sent['headers'] == {'Authorization': 'Bearer sekret'} and sent['timeout'] == 30
    assert sent['json']['model'] == 'QwenLocal'
    assert sent['json']['messages'] == [{'role': 'user', 'content': 'PROMPT'}]
    assert sent['json']['chat_template_kwargs'] == {'enable_thinking': False}, 'размышления надо заглушить'


def test_ask_says_so_when_model_is_not_in_registry(monkeypatch):
    """Незнакомое имя модели — отказ с именем, а не запрос в пустоту."""
    _provider(monkeypatch, ('https://gx.internal/v1/', 'sekret'), 'QwenLocal', {}, provider=None)
    with pytest.raises(ValueError, match='не найдена в реестре'):
        review._ask('vx/yx', 'PROMPT', 1)


def test_ask_says_so_when_provider_has_no_address(monkeypatch):
    """Реестр есть, адреса нет — отказ называет причину и переменную окружения."""
    _provider(monkeypatch, ('', ''), 'QwenLocal', {})
    with pytest.raises(ValueError, match='нет адреса'):
        review._ask('gx10/qwen-large', 'PROMPT', 1)


def test_ask_returns_empty_answer_when_payload_has_no_choices(monkeypatch):
    """Ответ без `choices` (шлюз вернул ошибку телом) — пустая строка, `_parse` из неё даст пустой список."""
    _provider(monkeypatch, ('https://gx.internal/v1/', 'k'), 'QwenLocal', {}, payload={'detail': 'bad'})
    assert review._ask('gx10/qwen-large', 'PROMPT', 1) == ''
    assert _parse(review._ask('gx10/qwen-large', 'PROMPT', 1)) == []


def test_ask_propagates_http_error(monkeypatch):
    """HTTP 5xx — исключение наружу: упавший кусок увидит охрана куска, а не молчаливый ноль."""
    _provider(monkeypatch, ('https://gx.internal/v1/', 'k'), 'QwenLocal', {}, status=503)
    with pytest.raises(RuntimeError, match='503'):
        review._ask('gx10/qwen-large', 'PROMPT', 1)


# ————— CLI —————

def test_main_writes_candidates_and_prints_them(tmp_path, monkeypatch, capsys):
    """CLI: кандидаты в `--out` и в stdout адресом `файл:строка`, счётчик внизу."""
    page = _page(tmp_path, '<html>\n<body>\n<div>Студія названа ім’ям господині</div>\n</body>\n</html>\n')
    out = tmp_path / 'review.json'
    _answer(monkeypatch, [{'from': 'Студія названа', 'to': 'Студію названо', 'why': 'рід'}])
    rc = main([str(page), '--out', str(out), '--model', 'gx10/other'])
    printed = capsys.readouterr().out
    assert rc == 0
    assert json.loads(out.read_text(encoding='utf-8')) == [
        {'from': 'Студія названа', 'to': 'Студію названо', 'why': 'рід', 'line': 3}]
    assert f'{page}:3: Студія названа → Студію названо' in printed
    assert 'кандидатов 1, отброшено охраной 0' in printed


def test_main_flags_unread_chunks_and_exits_one(tmp_path, monkeypatch, capsys):
    """Непрочитанный кусок — код 1 и warning в stderr: молчаливый список выглядел бы как чистый текст."""
    page = _page(tmp_path, '<html>\n<body>\n<div>Текст, который модель не прочитала</div>\n</body>\n</html>\n')
    out = tmp_path / 'review.json'
    _answer(monkeypatch, RuntimeError('мертва модель'))
    rc = main([str(page), '--out', str(out)])
    captured = capsys.readouterr()
    assert rc == 1 and '⚠ кусков не прочитано: 1' in captured.err
    assert 'кандидатов 0, отброшено охраной 1' in captured.out
    assert json.loads(out.read_text(encoding='utf-8')) == []


# ————— подставные —————


def _answer(monkeypatch, payload):
    """`_ask`-подделка: на любой промпт отдаёт `payload` — список кандидатов либо готовое исключение."""
    calls = []

    def ask(model, prompt, timeout):
        calls.append({'model': model, 'prompt': prompt, 'timeout': timeout})
        if isinstance(payload, Exception):
            raise payload
        return payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(review, '_ask', ask)
    return calls


class _Resp:
    """Ответ шлюза: `payload` — тело ответа, `status` — код, которым шлюза отвечает вместо ответа."""

    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    def raise_for_status(self):
        if self.status != 200:
            raise RuntimeError(f'HTTP {self.status}')

    def json(self):
        return self.payload


def _provider(monkeypatch, endpoint, body_model, no_thinking, provider='self', payload=None, answer='[]', status=200):
    """Реестр и httpx под подставкой: `_ask` собирается без `pydantic_ai` и без сети."""
    stub = types.SimpleNamespace(raw_endpoint=lambda name: endpoint, raw_model=lambda name: body_model,
                                 raw_body_no_thinking=lambda: no_thinking)
    registry = types.ModuleType('ai.provider.ai_provider_registry')
    registry.ai_provider_registry_get = lambda name: stub if provider else None
    monkeypatch.setitem(sys.modules, 'ai.provider.ai_provider_registry', registry)
    sent = {}

    def post(url, json=None, headers=None, timeout=None):
        sent.update(url=url, json=json, headers=headers, timeout=timeout)
        return _Resp(payload if payload is not None else {'choices': [{'message': {'content': answer}}]}, status)

    monkeypatch.setattr(review, 'httpx', types.SimpleNamespace(post=post))
    return sent


def _page(tmp_path, html):
    page = tmp_path / 'index.html'
    page.write_text(html, encoding='utf-8')
    return page
