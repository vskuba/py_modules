"""Тесты `web_menu`: отсечение навигации от разметки — офлайн, HTML фикстурой.

Качалка подменена: ссылки режутся по правилам разметки, а не по живой странице.
"""
import asyncio

import pytest

import web_.web_peek as peek_mod
from web_.web_menu import _text_of, web_menu_fetch, web_menu_links

# Меню свёрстано стандартно: `header`>`nav`>`ul.menu`, плюс мобильное `ul#mobile-nav`
# с теми же подписями. В `main` и `footer` — ссылки-не-разделы.
PAGE = """
<html><body>
<header id="top">
  <nav><ul class="main-menu">
    <li><a href="/catalog"> Catalog&amp;&nbsp;more </a></li>
    <li><a href="/sale?utm=1&amp;lang=ru">Sale</a></li>
    <li><a href="#"><svg viewBox="0 0 1 1"></svg></a></li>
    <li><a href="mailto:hi@site.test">hi@site.test</a></li>
    <li><a href="/promo"><b>Ноутбуки</b> без зайвої націнки — перевір добірку і економ щодня, бо це довгий баннер у меню</a></li>
  </ul></nav>
</header>
<main>
  <a href="/product/1">Product 1</a>
  <a href="#reviews">Reviews</a>
</main>
<footer><a href="/about">About</a></footer>
<ul id="mobile-nav"><li><a href="/catalog-dup">Catalog&nbsp;MORE</a></li></ul>
</body></html>
"""


# ————— разбор разметки —————

def test_only_navigation_blocks_are_read():
    """Разделы — только из nav/ul.menu/header; товары и подвал — мимо."""
    texts = [row['text'] for row in web_menu_links(PAGE)]
    assert 'Product 1' not in texts and 'About' not in texts
    assert texts[0] == 'Catalog& more'


def test_text_collapses_and_unescapes():
    """Подпись — видимый текст: вложенные теги съедены, сущности разобраны, пробелы схлопнуты."""
    assert _text_of(' <b>Главная</b>\n page &amp;\u00a0go ') == 'Главная page & go'


def test_href_entities_resolved():
    """`&amp;` в href разбирается до urljoin, иначе адрес-сущность никуда не ведёт."""
    rows = {r['text']: r['url'] for r in web_menu_links(PAGE)}
    assert rows['Sale'] == '/sale?utm=1&lang=ru'


def test_empty_and_service_links_skipped():
    """Иконка без текста, `#`, `mailto:` — не разделы."""
    urls = [r['url'] for r in web_menu_links(PAGE)]
    assert '' not in urls and not any(u.startswith(('mailto:', '#')) for u in urls)
    assert all(r['text'] for r in web_menu_links(PAGE))


def test_long_label_is_a_banner_not_a_section():
    """Подпись длиннее text_max — баннер внутри меню, его выбрасываем."""
    texts = [r['text'] for r in web_menu_links(PAGE)]
    assert not any('Ноутбуки' in t for t in texts)
    # тем же текстом, но с поросшим лимитом, баннер возвращается
    assert any('Ноутбуки' in r['text'] for r in web_menu_links(PAGE, text_max=120))


def test_dedup_by_label_first_wins():
    """Мобильное меню повторяет десктопное (регистр не важен) — одна запись, первая по разметке."""
    rows = [r for r in web_menu_links(PAGE) if r['text'].casefold() == 'catalog& more']
    assert len(rows) == 1 and rows[0]['url'] == '/catalog'


def test_order_follows_markup():
    """Порядок меню — порядок в разметке, алфавита тут нет."""
    assert [r['text'] for r in web_menu_links(PAGE)][:2] == ['Catalog& more', 'Sale']


def test_relative_urls_resolved_with_base_and_without():
    """С base — абсолютные адреса, без него — как в разметке."""
    with_base = web_menu_links('<nav><a href="/catalog">C</a></nav>',
                               'https://shop.test/deep/page')
    assert with_base[0]['url'] == 'https://shop.test/catalog'
    assert web_menu_links('<nav><a href="/catalog">C</a></nav>')[0]['url'] == '/catalog'


def test_empty_html_gives_nothing():
    assert web_menu_links('') == [] and web_menu_links(None) == []


# ————— качалка (подменённая) —————

def test_fetch_parses_page_under_the_base_url(monkeypatch):
    """Одним вызовом: страница скачана, адреса достроены от её же URL."""
    async def fake_peek(url, timeout=15, headers=None, proxy=''):
        return {'status': 200, 'text': PAGE}
    monkeypatch.setattr(peek_mod, 'web_peek', fake_peek)

    rows = asyncio.run(web_menu_fetch('https://shop.test/'))
    assert rows[0]['url'] == 'https://shop.test/catalog'


def test_fetch_refuses_bad_answer(monkeypatch):
    """Не-2xx или пустое тело — RuntimeError, а не пустой список «разделов нет»."""
    async def fake_peek(url, timeout=15, headers=None, proxy=''):
        return {'status': code, 'text': body}

    for code, body in ((404, ''), (200, '')):
        monkeypatch.setattr(peek_mod, 'web_peek', fake_peek)
        with pytest.raises(RuntimeError, match='ответил'):
            asyncio.run(web_menu_fetch('https://shop.test/'))
