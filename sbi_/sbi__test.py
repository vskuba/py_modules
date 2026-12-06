"""`sbi__test`: реверс-поиск по картинке без аккаунтов — офлайн.

Контейнер-браузер и файлодержатель — двойники: проверяется та логика, что
видно по результату, а не по сети. Это адреса трёх движков (с экранированием
`url=`), разные вердикты `blocked` и `nothing`, заголовок-узнавание `## `,
фильтр соцсетей с ограничением, multipart-выкладка и разбор CLI.
Ничего не выходит за пределы процесса.
"""
import sys
import urllib.parse
import urllib.request
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import sbi_` спотыкается
# о соседний `sbi_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import sbi_.sbi_ as mod

_DEFAULT = object()  # «страница не задавалась» — в отличие от переданного None


# ————— адреса движков —————


def test_bing_sends_picture_through_query(monkeypatch):
    """Bing принимает ссылку как `q=imgurl:` и без экранирования — так устроен его ящик ввода."""
    calls = _wire(monkeypatch)
    mod._engine('bing', 'http://h/a.png?x=1', '')
    (_, addr), = calls['goto']
    assert addr.startswith('https://www.bing.com/images/search?')
    assert 'q=imgurl:http://h/a.png?x=1' in addr


@pytest.mark.parametrize('engine,base', [
    ('yandex', 'https://yandex.com/images/search?rpt=imageview&url='),
    ('lens', 'https://lens.google.com/uploadbyurl?url='),
])
def test_yandex_and_lens_pass_url_only_quoted(monkeypatch, engine, base):
    """Параметры самой картинки не должны растекаться по запросу движка: `url=` — целиком в процентах."""
    calls = _wire(monkeypatch)
    mod._engine(engine, 'https://catbox.moe/a.png?x=1&y=2', '')
    (_, addr), = calls['goto']
    assert addr == base + 'https%3A%2F%2Fcatbox.moe%2Fa.png%3Fx%3D1%26y%3D2'


def test_session_named_by_engine_and_goes_to_given_container(monkeypatch):
    """Имя сессии говорит, какой движок в ней сидит; адрес контейнера — из аргумента."""
    calls = _wire(monkeypatch)
    mod._engine('lens', 'http://x/a.png', 'http://browser:9222')
    (name, base), = calls['open']
    assert name.startswith('sbi-lens-')
    assert base == 'http://browser:9222'
    assert calls['sid'][-1].endswith(name)  # goto/close идут в ту же сессию


def test_sessions_of_repeated_checks_do_not_collide(monkeypatch):
    """В имени токен: без него два прогона сели бы в одну вкладку и смешали выдачу."""
    calls = _wire(monkeypatch)
    mod._engine('bing', 'http://x/a.png', '')
    mod._engine('bing', 'http://x/a.png', '')
    assert len(set(calls['names'])) == 2


# ————— вердикт по выдаче —————


@pytest.mark.parametrize('signal,marker', [
    ('CAPTCHA required', 'captcha'),
    ('https://www.google.com/sorry/index', '/sorry'),
    ('our systems detected unusual traffic', 'unusual traffic'),
])
def test_captcha_words_are_blocked(monkeypatch, signal, marker):
    """Капчу не путаем с пустой выдачей: направление живое, менять надо адрес выхода."""
    got = _verdict(monkeypatch, signal + ' — но ничего не найдено')  # и пустота в тексте тоже есть
    assert got['status'] == 'blocked' and got['note'] == marker
    assert got['links'] == []  # ссылки с непройденной страницы — не ответ


@pytest.mark.xfail(strict=True, reason='BUG: метка яндекс-капчи «Подтвердите, что запросы» '
                                       'с заглавной, а текст страницы сравнивается в lower() — '
                                       'капча Яндекса никогда не даёт status blocked')
def test_yandex_captcha_marker_survives_lowering(monkeypatch):
    got = _verdict(monkeypatch, 'Подтвердите, что запросы отправляли вы, а не робот.')
    assert got['status'] == 'blocked' and got['note'].lower() == 'подтвердите, что запросы'


@pytest.mark.parametrize('phrase', ['No results found', 'Find an image: пусто',
                                    'не удалось найти', 'did not match any files'])
def test_engines_silence_is_named_nothing(monkeypatch, phrase):
    """Свои слова движка про пустоту — вердикт `nothing`, регистр не важен."""
    got = _verdict(monkeypatch, phrase.upper())
    assert got['status'] == 'nothing' and got['note'] in mod.SBI_EMPTY


def test_empty_word_with_links_is_still_ok(monkeypatch):
    """Ссылки соцсетей перевешивают слово «пусто»: выдача есть, раз есть что показать."""
    got = _verdict(monkeypatch, 'no results', links=[{'href': 'https://x.com/user'}])
    assert got['status'] == 'ok' and got['links'] == ['https://x.com/user']


def test_recognition_heading_outranks_empty_words(monkeypatch):
    """Заголовок-узнавание и есть ответ у анонимной выдачи — он важнее формальной пустоты ссылок."""
    got = _verdict(monkeypatch, 'no results\n## Фильм «Зеркало», 1979')
    assert got['status'] == 'ok' and got['note'] == 'Фильм «Зеркало», 1979'


def test_image_appears_heading_is_not_topic(monkeypatch):
    """Описание внешности — не опознание: с пустым вердиктом остаётся пустым вердиктом."""
    got = _verdict(monkeypatch, 'no results\n## Image appears to contain: cat')
    assert got['status'] == 'nothing'


def test_plain_results_are_ok_without_notes(monkeypatch):
    """Ни пустоты, ни опознания, ни соцссылок — обычная выдача, `ok` без примечаний."""
    got = _verdict(monkeypatch, 'похожие картинки с 12 сайтов')
    assert got['status'] == 'ok' and got['note'] == 'выдача есть' and got['links'] == []


def test_note_never_exceeds_hundred_chars(monkeypatch):
    """Заметка — в прокрустово ложе: печать таблицы не разъезжается длиннотами."""
    got = _verdict(monkeypatch, '## ' + 'д' * 300)
    assert got['status'] == 'ok' and len(got['note']) == 100


def test_only_social_links_reach_answer(monkeypatch):
    """Из выдачи берутся только соцсети — мусор агрегаторов решению не помогает."""
    links = [{'href': 'https://vk.com/id1'},
             {'href': 'https://agg0.aggregator.ru/probnoe'},
             {'href': 'https://twitter.com/i/photo'},
             {'href': 'https://x.com/user'},
             {'href': 'https://example.com/page'}]
    got = _verdict(monkeypatch, 'выдача', links=links)
    assert got['links'] == ['https://vk.com/id1', 'https://twitter.com/i/photo',
                            'https://x.com/user']


def test_links_capped_at_twenty(monkeypatch):
    """Двадцать — потолок: таблица не превращается в простыню."""
    links = [{'href': f'https://ok.ru/{i}'} for i in range(25)]
    got = _verdict(monkeypatch, 'выдача', links=links)
    assert len(got['links']) == 20


def test_page_without_text_is_error_not_empty(monkeypatch):
    """Пустой ответ контейнера — сломанный прочит, а не «движок сказал пусто»."""
    _wire(monkeypatch, page={})
    got = mod._engine('bing', 'http://x/a.png', '')
    assert got['status'] == 'error' and got['note'] == 'страница не прочиталась'


def test_crash_inside_engine_is_error_and_session_extinguished(monkeypatch):
    """Срыв посреди прогона — `error` с обрезанной заметкой; сессию гасим в любом случае."""
    calls = _wire(monkeypatch, fail_on='goto', fail_text='E' * 300)
    got = mod._engine('bing', 'http://x/a.png', '')
    assert got == {'status': 'error', 'note': 'E' * 120, 'links': []}
    assert len(calls['close']) == 1


def test_engine_without_page_is_error(monkeypatch):
    """Двойник вернул None вместо страницы — это тоже `error`, а не traceback наружу."""
    _wire(monkeypatch, page=None)
    got = mod._engine('bing', 'http://x/a.png', '')
    assert got['status'] == 'error' and len(got['note']) <= 120


@pytest.mark.xfail(strict=True, reason='BUG: срыв browser_http_open (контейнера нет) '
                                       'случается до try — вместо status error по движку '
                                       'сбоящим traceback падает весь sbi_search')
def test_session_open_failure_becomes_error_status(monkeypatch):
    _wire(monkeypatch, fail_on='open')
    got = mod._engine('bing', 'http://x/a.png', '')
    assert got['status'] == 'error'


# ————— распределение по движкам —————


def test_ready_link_not_reuploaded(monkeypatch):
    """Ссылка на входе — спрашиваем движки сразу, держателю делать нечего."""
    seen = _ask(monkeypatch)
    res = mod.sbi_search('https://host/a.png')
    assert seen['host'] == []
    assert list(res) == list(mod.SBI_ENGINES)  # порядок вывода — порядок движков по умолчанию
    assert [u for _, u, _ in seen['engine']] == ['https://host/a.png'] * 3


def test_file_goes_to_host_once(monkeypatch):
    """Файл выкладывается ровно один раз, все движки смотрят на одну и ту же ссылку."""
    seen = _ask(monkeypatch)
    mod.sbi_search('/tmp/pic.png', engines=('bing', 'lens'))
    assert seen['host'] == ['/tmp/pic.png']
    assert [u for _, u, _ in seen['engine']] == ['http://upload/a.png'] * 2


def test_silent_host_means_error_everywhere(monkeypatch):
    """Держатель молчит — спрашивать нечего: всем движкам `error`, браузер не открыт."""
    seen = _ask(monkeypatch, host='')
    res = mod.sbi_search('/tmp/pic.png')
    assert seen['engine'] == []
    assert all(r['status'] == 'error' and 'выложить' in r['note'] for r in res.values())


@pytest.mark.xfail(strict=True, reason='BUG: результат держатель-ошибки без ключа links, '
                                       'хотя обещан `{status, note, links}`; sbi_main печатает '
                                       'r["links"] — молчаливый держатель роняет CLI с KeyError')
def test_silent_host_result_keeps_links_key(monkeypatch):
    seen = _ask(monkeypatch, host='')
    res = mod.sbi_search('/tmp/pic.png')
    assert all(r['links'] == [] for r in res.values())


def test_engine_subset_and_browser_forwarded(monkeypatch):
    """Список движков и адрес контейнера доезжают до запроса без потерь."""
    seen = _ask(monkeypatch)
    res = mod.sbi_search('http://h/a.png', engines=('lens',), browser='http://b:1')
    assert list(res) == ['lens']
    assert seen['engine'] == [('lens', 'http://h/a.png', 'http://b:1')]


# ————— выкладка на держатель —————


def test_host_sends_multipart_and_returns_bare_link(monkeypatch, tmp_path):
    """Кошка принимает form-data без ключей: тело, имя файла, голая ссылка в ответе."""
    seen = {}

    def fake(req, timeout=0):
        seen.update(url=req.full_url, body=req.data, timeout=timeout,
                    ctype=req.get_header('Content-type'), ua=req.get_header('User-agent'))
        return _Resp(b'\n https://files.catbox.moe/k9x.png \n')

    monkeypatch.setattr(urllib.request, 'urlopen', fake)
    pic = tmp_path / 'a.png'
    pic.write_bytes(b'\x89PNG fake bytes')

    assert mod.sbi_host(pic) == 'https://files.catbox.moe/k9x.png'
    assert seen['url'] == mod.SBI_HOST_URL and seen['timeout'] == 60
    body = seen['body']
    assert b'name="reqtype"' in body and b'fileupload' in body
    assert b'name="fileToUpload"; filename="a.png"' in body
    assert b'\x89PNG fake bytes' in body
    assert str(tmp_path).encode() not in body  # имя, а не путь вместе с домашним каталогом
    assert seen['ctype'] == 'multipart/form-data; boundary=x' and seen['ua'] == 'Mozilla/5.0'


def test_host_failure_answers_empty_string(monkeypatch, tmp_path):
    """Держатель лег — ответом пустая строка: по ней sbi_search и ставит всем `error`."""

    def fake(req, timeout=0):
        raise OSError('держатель лег')

    monkeypatch.setattr(urllib.request, 'urlopen', fake)
    pic = tmp_path / 'a.png'
    pic.write_bytes(b'x')
    assert mod.sbi_host(pic) == ''


# ————— CLI —————


def test_main_host_only_prints_link(monkeypatch, capsys):
    monkeypatch.setattr(mod, 'sbi_host', lambda src: 'https://h/a.png')
    assert mod.sbi_main(['a.png', '--host-only']) == 0
    assert capsys.readouterr().out.strip() == 'https://h/a.png'


def test_main_host_only_names_silence(monkeypatch, capsys):
    monkeypatch.setattr(mod, 'sbi_host', lambda src: '')
    assert mod.sbi_main(['a.png', '--host-only']) == 0
    assert 'держатель молчит' in capsys.readouterr().out


def test_main_forwards_engines_and_browser(monkeypatch):
    seen = []
    monkeypatch.setattr(mod, 'sbi_search',
                        lambda src, engines=(), browser='': seen.append((src, engines, browser)) or {})
    assert mod.sbi_main(['a.png', '--engines', 'lens,yandex', '--browser', 'http://b:9']) == 0
    assert seen == [('a.png', ('lens', 'yandex'), 'http://b:9')]


def test_main_prints_table_with_indented_links(monkeypatch, capsys):
    monkeypatch.setattr(mod, 'sbi_search', lambda *a: {
        'bing': {'status': 'ok', 'note': 'выдача есть', 'links': ['https://vk.com/id1']},
        'lens': {'status': 'blocked', 'note': 'captcha', 'links': []}})
    assert mod.sbi_main(['http://h/a.png']) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ['bing', 'ok', 'выдача', 'есть']
    assert lines[1] != lines[1].lstrip() and lines[1].strip() == 'https://vk.com/id1'
    assert lines[2].split() == ['lens', 'blocked', 'captcha']


def test_main_demands_picture_without_default():
    with pytest.raises(SystemExit) as e:
        mod.sbi_main([])
    assert e.value.code == 2


# ————— помощники —————


def _wire(monkeypatch, page=_DEFAULT, fail_on='', fail_text='контейнер лёг'):
    """Подменяет четыре browser_http_*; `fail_on` — какой шаг падает и чем."""
    calls = {'open': [], 'names': [], 'sid': [], 'goto': [], 'close': []}
    resolved = {'text': 'выдача есть', 'links': []} if page is _DEFAULT else page

    def fake_open(name, proxy='', base=''):
        if fail_on == 'open':
            raise RuntimeError(fail_text)
        calls['open'].append((name, base))
        calls['names'].append(name)
        calls['sid'].append('sid-' + name)
        return calls['sid'][-1]

    def fake_goto(sid, url, wait_until='', timeout_ms=0):
        calls['goto'].append((sid, url))
        if fail_on == 'goto':
            raise RuntimeError(fail_text)

    def fake_wait(sid, contains, tries=0, delay=0):
        if fail_on == 'wait':
            raise RuntimeError(fail_text)
        return resolved

    def fake_close(sid):
        calls['close'].append(sid)

    monkeypatch.setattr(mod, 'browser_http_open', fake_open)
    monkeypatch.setattr(mod, 'browser_http_goto', fake_goto)
    monkeypatch.setattr(mod, 'browser_http_wait', fake_wait)
    monkeypatch.setattr(mod, 'browser_http_close', fake_close)

    return calls


def _verdict(monkeypatch, text, links=None):
    """Один проход `_engine` над страницей с текстом `text` и ссылками `links`."""
    _wire(monkeypatch, page={'text': text, 'links': [] if links is None else links})

    return mod._engine('bing', 'http://x/a.png', '')


def _ask(monkeypatch, host='http://upload/a.png'):
    """Двойники sbi_host и _engine, записывающие, к кому и с чем ходили."""
    seen = {'host': [], 'engine': []}

    def fake_host(src):
        seen['host'].append(str(src))
        return host

    def fake_engine(engine, url, browser):
        seen['engine'].append((engine, url, browser))
        return {'status': 'ok', 'note': '', 'links': []}

    monkeypatch.setattr(mod, 'sbi_host', fake_host)
    monkeypatch.setattr(mod, '_engine', fake_engine)

    return seen


class _Resp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body
