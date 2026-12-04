"""Тесты режима запуска пула — офлайн, Chromium не поднимается."""
import pytest

import browser_.browser_pool as pool


def test_headless_by_default(monkeypatch):
    """Переменной нет вовсе — headless: текущие вызывающие не замечают правки."""
    monkeypatch.delenv('BROWSER_POOL_HEADLESS', raising=False)
    assert pool._pool_headless() is True


def test_headless_on_one(monkeypatch):
    monkeypatch.setenv('BROWSER_POOL_HEADLESS', '1')
    assert pool._pool_headless() is True


def test_headful_on_zero(monkeypatch):
    monkeypatch.setenv('BROWSER_POOL_HEADLESS', '0')
    assert pool._pool_headless() is False


@pytest.mark.parametrize('raw', [' false ', 'NO', 'Off'])
def test_headful_other_spellings(monkeypatch, raw):
    """Регистр и пробелы не важны, выключение есть выключение."""
    monkeypatch.setenv('BROWSER_POOL_HEADLESS', raw)
    assert pool._pool_headless() is False


def test_mush_stays_headless(monkeypatch):
    """Опечатка в настройке не должна поднимать окно на X-дисплей, которого нет."""
    monkeypatch.setenv('BROWSER_POOL_HEADLESS', 'нет')
    assert pool._pool_headless() is True


def test_headful_args_size_window_and_fake_media():
    """Аргументы режима с окном — вьюпорт окном и подставные медиа без запроса прав."""
    assert f'--window-size={pool.BROWSER_POOL_VIEWPORT_WIDTH},{pool.BROWSER_POOL_VIEWPORT_HEIGHT}' \
        in pool.BROWSER_POOL_HEADFUL_ARGS
    assert '--use-fake-device-for-media-stream' in pool.BROWSER_POOL_HEADFUL_ARGS
    assert '--use-fake-ui-for-media-stream' in pool.BROWSER_POOL_HEADFUL_ARGS


def test_headless_launch_args_untouched():
    """Базовый набор не изменился: headless-запуск прошлых вызывающих — дословно прежний."""
    assert '--no-sandbox' in pool.BROWSER_POOL_LAUNCH_ARGS
    assert not any('window-size' in arg for arg in pool.BROWSER_POOL_LAUNCH_ARGS)
    assert not any('fake' in arg for arg in pool.BROWSER_POOL_LAUNCH_ARGS)
