"""Тесты загрузки и скачивания файлов: проверка путей, два пути к полю, чистка имени.

Страница Playwright подставная: видно порядок вызовов (ожидание, клик, окно выбора).
Проверяется решение, а не механика: файла нет — падать до обращения к странице;
окно выбора ловить до клика; имя с сайта не должно уметь лезть в чужие каталоги.
"""
import asyncio
import re

import pytest

import browser_.browser_file as fl


def _run(coro):
    return asyncio.run(coro)


class _Info:
    """То, что отдаёт `async with expect_*() as info`; `.value` — awaitable."""

    def __init__(self, value):
        self._value = value

    @property
    def value(self):
        async def _read():
            return self._value
        return _read()


class _Locator:
    def __init__(self, page):
        self.page = page

    @property
    def first(self):
        return self

    async def wait_for(self, state='', timeout=0):
        self.page.order.append('wait')

    async def evaluate(self, js):
        if self.page.kind_raises:
            raise RuntimeError('элемента нет')
        return self.page.kind

    async def set_input_files(self, files, timeout=0):
        self.page.order.append('assign')
        self.page.assigned = files

    async def click(self, timeout=0):
        self.page.order.append('click')
        if self.page.click_raises:
            raise self.page.click_raises


class _Chooser:
    def __init__(self, page):
        self.page = page

    async def set_files(self, files):
        self.page.order.append('chooser-files')
        self.page.assigned = files


class _CM:
    """Async context manager `expect_file_chooser`/`expect_download`."""

    def __init__(self, page, tag, value):
        self.page = page
        self.tag = tag
        self.value = value

    async def __aenter__(self):
        self.page.order.append(f'{self.tag}-enter')
        return _Info(self.value)

    async def __aexit__(self, *exc):
        self.page.order.append(f'{self.tag}-exit')
        return False


class _Download:
    def __init__(self, suggested='report.csv', url='https://a/x', payload=b'CSVDATA'):
        self.suggested_filename = suggested
        self.url = url
        self.payload = payload

    async def save_as(self, path):
        with open(path, 'wb') as f:
            f.write(self.payload)


class _Page:
    def __init__(self, kind='file-input', kind_raises=False, click_raises=None,
                 download=None, chooser=None):
        self.kind = kind
        self.kind_raises = kind_raises
        self.click_raises = click_raises
        self.download = download
        self.chooser = chooser or _Chooser(self)
        self.order = []
        self.assigned = None

    def locator(self, selector):
        self.order.append(f'locator:{selector}')
        return _Locator(self)

    def expect_file_chooser(self, timeout=0):
        return _CM(self, 'chooser', self.chooser)

    def expect_download(self, timeout=0):
        self.download_timeout = timeout
        return _CM(self, 'download', self.download)


@pytest.fixture
def files(tmp_path):
    first = tmp_path / 'фото.png'
    first.write_bytes(b'x')
    second = tmp_path / 'doc.pdf'
    second.write_bytes(b'y')
    return str(first), str(second)


# ————— разбор и проверка путей —————

def test_paths_split_on_comma_and_strip(files):
    assert fl._paths_check(f'  {files[0]} , {files[1]}') == [files[0], files[1]]


@pytest.mark.parametrize('raw', ['', '   ', ',,', None])
def test_paths_without_a_single_file_are_rejected(raw):
    with pytest.raises(ValueError):
        fl._paths_check(raw)


def test_paths_over_limit_rejected_before_touching_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, 'BROWSER_FILE_UPLOAD_LIMIT', 2)

    with pytest.raises(ValueError):
        fl._paths_check(f'{tmp_path}/a,{tmp_path}/b,{tmp_path}/c')


def test_missing_files_are_named_before_touching_target(tmp_path, files):
    page = _Page()

    with pytest.raises(FileNotFoundError) as boom:
        _run(fl.browser_file_upload(page, 'input', f'{files[0]}, {tmp_path}/нет1, {tmp_path}/нет2'))

    assert f'{tmp_path}/нет1' in str(boom.value)
    assert page.order == [], 'проверка диска обязана предшествовать обращению к странице'


# ————— загрузка: настоящее поле —————

def test_upload_to_file_input_assigns_without_clicking(files):
    page = _Page(kind='file-input')

    answer = _run(fl.browser_file_upload(page, 'input#f', files[0]))

    assert answer == {'files': ['фото.png'], 'count': 1, 'chooser': False}
    assert page.assigned == [files[0]]
    assert 'click' not in page.order and not any('chooser' in step for step in page.order)


def test_upload_waits_for_element_before_deciding(files):
    page = _Page()

    _run(fl.browser_file_upload(page, 'label.up', files[0]))

    assert page.order[0] == 'locator:label.up'
    assert page.order[1] == 'wait'


def test_unidentifiable_element_goes_by_chooser_path(files):
    """Элемент не опознан — идём дорожкой с окном выбора."""
    page = _Page(kind_raises=True)

    answer = _run(fl.browser_file_upload(page, '#кнопка', files[0]))

    assert answer['chooser'] is True
    assert page.assigned == [files[0]]


# ————— загрузка: окно выбора —————

def test_upload_via_chooser_listens_before_clicking(files):
    page = _Page(kind='other')

    answer = _run(fl.browser_file_upload(page, '#кнопка', f'{files[0]}, {files[1]}'))

    assert answer['chooser'] is True and answer['count'] == 2
    assert answer['files'] == ['фото.png', 'doc.pdf']
    assert page.order == ['locator:#кнопка', 'wait', 'chooser-enter', 'click',
                          'chooser-exit', 'chooser-files']


# ————— скачивание —————

@pytest.fixture
def download_dir(tmp_path, monkeypatch):
    directory = tmp_path / 'dl'
    monkeypatch.setattr(fl, 'BROWSER_FILE_DIR', str(directory))
    return directory


def test_download_clicks_and_saves_under_clean_name(download_dir):
    page = _Page(download=_Download(suggested='отчёт июль.csv'))

    answer = _run(fl.browser_file_download(page, '#export'))

    assert answer['name'] == 'отчёт_июль.csv'
    assert answer['size'] == len(b'CSVDATA') and answer['url'] == 'https://a/x'
    assert answer['suggested'] == 'отчёт июль.csv'
    assert 'click' in page.order
    assert re.fullmatch(rf'{download_dir}/\d+_отчёт_июль\.csv', answer['path'])
    assert open(answer['path'], 'rb').read() == b'CSVDATA'


def test_download_directory_default_is_the_module_one(download_dir):
    page = _Page(download=_Download())

    answer = _run(fl.browser_file_download(page, '#x'))

    assert answer['path'].startswith(str(download_dir)), 'своя папка, а не системный /tmp'


def test_download_without_selector_just_waits(download_dir):
    page = _Page(download=_Download(suggested='уже-летит.bin'))

    answer = _run(fl.browser_file_download(page))

    assert answer['name'] == 'уже-летит.bin'
    assert page.order == ['download-enter', 'download-exit']


def test_download_timeout_reports_first_line(download_dir):
    page = _Page(click_raises=TimeoutError(
        'Timeout 60000ms exceeded.\n=========================== logs ===='))

    with pytest.raises(TimeoutError) as boom:
        _run(fl.browser_file_download(page, '#export'))

    assert str(boom.value) == 'скачивание не началось: Timeout 60000ms exceeded.'


def test_download_any_failure_becomes_timeout(download_dir):
    """Не важно, почему файл не начался, — снаружи это всегда «не начался»."""
    page = _Page(click_raises=RuntimeError('элемента нет'))

    with pytest.raises(TimeoutError) as boom:
        _run(fl.browser_file_download(page, '#нет'))

    assert 'элемента нет' in str(boom.value)


def test_download_nameless_falls_back_to_download(download_dir):
    page = _Page(download=_Download(suggested=''))

    answer = _run(fl.browser_file_download(page))

    assert answer['name'] == 'download' and answer['suggested'] == 'download'
    assert answer['path'].endswith('_download')


def test_download_suggested_field_capped(download_dir):
    page = _Page(download=_Download(suggested='x' * 300))

    answer = _run(fl.browser_file_download(page))

    assert len(answer['suggested']) == fl.BROWSER_FILE_NAME_LIMIT


# ————— чистка имени с сайта —————

@pytest.mark.parametrize('raw, expected', [
    ('report-2024.csv', 'report-2024.csv'),
    ('../../app/main.py', 'main.py'),
    ('/etc/passwd', 'passwd'),
    ('C:\\dir\\file.pdf', 'C_dir_file.pdf'),
    ('отчёт.pdf', 'отчёт.pdf'),
    ('my file (1).png', 'my_file_1_.png'),
    ('...___', 'download'),
    ('   ', 'download'),
    (None, 'download'),
    ('x' * 300, 'x' * fl.BROWSER_FILE_NAME_LIMIT),
])
def test_safe_name(raw, expected):
    assert fl._safe_name(raw) == expected


def test_safe_name_never_leaves_a_path():
    """Главное свойство: каким бы ни было имя, в нём не остаётся ни одного `/`."""
    for nasty in ('../' * 30 + 'evil', 'a/../../b', '%2e%2e/x', '..\\..\\windows'):
        cleaned = fl._safe_name(nasty)

        assert '/' not in cleaned and '\\' not in cleaned
        assert cleaned != ''
