"""Тесты слияния субтитров Meet — офлайн, браузера нет."""
from browser_.browser_meet import browser_meet_format, browser_meet_merge


def test_растущая_фраза_заменяет_а_не_дублирует():
    t = []
    browser_meet_merge(t, [['Анна', 'Привет, давайте']])
    browser_meet_merge(t, [['Анна', 'Привет, давайте начнём встречу']])
    assert t == [['Анна', 'Привет, давайте начнём встречу']]


def test_другой_говорящий_добавляется():
    t = []
    browser_meet_merge(t, [['Анна', 'Привет']])
    browser_meet_merge(t, [['Анна', 'Привет'], ['Иван', 'Здравствуйте']])
    assert t == [['Анна', 'Привет'], ['Иван', 'Здравствуйте']]


def test_тот_же_снимок_без_изменений_пуст():
    t = []
    browser_meet_merge(t, [['Анна', 'Привет всем']])
    assert browser_meet_merge(t, [['Анна', 'Привет всем']]) == []


def test_правка_конца_фразы_не_дублирует():
    t = []
    browser_meet_merge(t, [['Анна', 'We need to review the contract terms today']])
    browser_meet_merge(t, [['Анна', 'We need to review the contract terms today, okay?']])
    assert len(t) == 1 and t[0][1].endswith('okay?')


def test_пустой_текст_пропускается():
    t = []
    assert browser_meet_merge(t, [['Анна', '  ']]) == [] and t == []


def test_формат_имя_двоеточие_текст():
    assert browser_meet_format([['Анна', 'Привет'], ['', 'эхо']]) == 'Анна: Привет\n?: эхо\n'
