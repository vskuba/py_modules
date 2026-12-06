"""`symfony__test`: сыск корня, сборка docker-команд и разбор compose-файла — офлайн.

Стратегия офлайн: docker — это `subprocess.run` и `shutil.which` самого модуля, оба
подставлены (`_docker`); на диске только `tmp_path` с `bin/console` и `docker-compose.yml`.
Ни один тест не зовёт docker, сеть и живой контейнер. Проверяем то, что вживую видно
только по удачному запуску: как собирается командная строка, где модуль обязан
остановиться, не запустив процесса, и каким текстом объяснить отказ.
"""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import symfony_.symfony_ as mod

REPO = Path(__file__).resolve().parents[1]

COMPOSE_PLAIN = """services:
    php-fpm:
        image: registry.example/php:8.4-fpm
        working_dir: /usr/src/app
    nginx:
        image: nginx:1.2
"""

COMPOSE_BUILT_PHP = """services:
    php-fpm:
        build:
            context: .
    mysql:
        image: mysql:8
"""


# ————— сыск корня проекта —————


def test_project_root_found_from_nested_dir(tmp_path):
    """Корень — тот, где `bin/console`, а не тот, откуда стартовали."""
    root = _project(tmp_path)
    start = root / 'src' / 'Payment'
    start.mkdir(parents=True)

    assert mod.symfony_project_root(str(start)) == (str(root), None)


def test_project_root_defaults_to_current_dir(tmp_path, monkeypatch):
    """Без `cwd` точка старта — текущий каталог процесса."""
    root = _project(tmp_path)
    monkeypatch.chdir(root)

    assert mod.symfony_project_root() == (str(root), None)


def test_project_root_needs_console_file_not_a_directory(tmp_path):
    """Каталог `bin/console` корнем не считается: смотрят на файл, а не на имя."""
    bin_dir = tmp_path / 'shop' / 'bin'
    (bin_dir / 'console').mkdir(parents=True)

    found, err = mod.symfony_project_root(str(bin_dir), max_up=2)
    assert found is None and 'bin/console' in err


def test_project_root_error_names_start_dir_and_depth(tmp_path):
    """Отказ обязан называть, откуда и как далеко лазили, иначе правка вслепую."""
    start = tmp_path / 'a' / 'b'
    start.mkdir(parents=True)

    found, err = mod.symfony_project_root(str(start), max_up=3)
    assert found is None
    assert 'не сыскан' in err and 'up на 3' in err and str(start) in err


def test_project_root_stops_at_max_up(tmp_path):
    """`max_up` — потолок подъёма: на шаг короче корень уже не виден."""
    root = _project(tmp_path)
    start = root / 'a' / 'b' / 'c'
    start.mkdir(parents=True)

    assert mod.symfony_project_root(str(start), max_up=3)[0] is None
    assert mod.symfony_project_root(str(start), max_up=4) == (str(root), None)


def test_project_root_scan_stops_at_filesystem_top():
    """На вершине дерева цикл обрывается, а не крутится до конца жизни."""
    found, err = mod.symfony_project_root('/')
    assert found is None and 'не сыскан' in err


# ————— console внутри живого контейнера —————


def test_console_run_composes_into_php_container(tmp_path, monkeypatch):
    """argv ровно прежний: v2-плагин, `-T`, сервис php-fpm, путь console внутри контейнера."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch, stdout='[OK] Cache cleared.\n')

    assert mod.symfony_console_run('cache:clear -e=test', cwd=str(root)) == (0, '[OK] Cache cleared.\n', None)
    assert calls[-1][0] == (f'docker compose exec -T {mod.SYMFONY_PHP_CONTAINER} php '
                            f'{mod.SYMFONY_CONSOLE_BIN} cache:clear -e=test')


def test_console_run_falls_back_to_v1_when_plugin_probe_fails(tmp_path, monkeypatch):
    """`docker` есть, а плагина `compose` нет — v1, иначе пересоздание контейнера падает на ContainerConfig."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch, v2=False)

    mod.symfony_console_run('list', cwd=str(root))
    assert calls[-1][0].startswith('docker-compose exec -T ')


def test_console_run_skips_probe_without_docker_binary(tmp_path, monkeypatch):
    """Бинарника `docker` нет — зонд `docker compose version` не запускаем вовсе."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch, docker=False)

    mod.symfony_console_run('list', cwd=str(root))
    assert calls[-1][0].startswith('docker-compose exec -T ')
    assert not any('compose version' in command for command, _ in calls)


def test_console_run_uses_custom_container_and_console_path(tmp_path, monkeypatch):
    """Сервис и путь бинаря — из аргументов: модуль не привязан к payment-gateway-стеку."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch)

    mod.symfony_console_run('doctrine:migrations:diff', cwd=str(root),
                            container='php-cli', console_bin='/app/bin/console')
    assert 'exec -T php-cli php /app/bin/console doctrine:migrations:diff' in calls[-1][0]


def test_console_run_forwards_timeout_and_merges_env(tmp_path, monkeypatch):
    """Окружение дочернего процесса — os.environ плюс перекрытия; таймаут уходит процессу."""
    root = _project(tmp_path)
    monkeypatch.setenv('SYMFONY_TEST_VAR', 'из процесса')
    calls = _docker(monkeypatch)

    mod.symfony_console_run('list', cwd=str(root), timeout=7, env={'SYMFONY_TEST_VAR': 'перекрыто'})
    kw = calls[-1][1]
    assert kw['timeout'] == 7 and kw['shell'] is True and kw['capture_output'] is True
    assert kw['env']['SYMFONY_TEST_VAR'] == 'перекрыто'
    assert kw['env']['PATH'] == os.environ['PATH']


def test_console_run_without_root_starts_no_process(tmp_path, monkeypatch):
    """Нет `bin/console` — ни одного процесса: отказ до docker, а не после."""
    calls = _docker(monkeypatch)

    rc, out, err = mod.symfony_console_run('cache:clear', cwd=str(tmp_path))
    assert (rc, out) == (None, None) and 'bin/console' in err
    assert calls == []


def test_console_run_error_names_rc_and_stderr(tmp_path, monkeypatch):
    """Ненулевой код — ошибка с кодом и хвостом stderr; stdout при этом остаётся целым."""
    root = _project(tmp_path)
    _docker(monkeypatch, returncode=1, stdout='part', stderr='There are no commands defined in the "zz" namespace.')

    rc, out, err = mod.symfony_console_run('zz', cwd=str(root))
    assert (rc, out) == (1, 'part')
    assert 'вернул 1' in err and 'no commands defined' in err


def test_console_run_falls_back_to_stdout_when_stderr_empty(tmp_path, monkeypatch):
    """symfony пишет фатал в stdout — текст отказа обязан прийти оттуда, а не пустотой."""
    root = _project(tmp_path)
    _docker(monkeypatch, returncode=255, stdout='PHP Fatal error: Allowed memory size exhausted')

    _, _, err = mod.symfony_console_run('list', cwd=str(root))
    assert 'Allowed memory size exhausted' in err


def test_console_run_error_text_capped_at_300_chars(tmp_path, monkeypatch):
    """stderr на килобайты в ошибку не тащим: срез 300 символов — и он же хвост полезного."""
    root = _project(tmp_path)
    _docker(monkeypatch, returncode=1, stderr='E' * 5000)

    _, _, err = mod.symfony_console_run('list', cwd=str(root))
    assert 'E' * 300 in err and 'E' * 301 not in err


@pytest.mark.xfail(strict=True, reason='BUG: symfony_console_run не переходит в найденный корень — '
                                       'docker compose стартует из текущего каталога процесса '
                                       '(у symfony_compose_run и symfony_console_php84_run есть `cd root &&`)')
def test_console_run_executes_inside_the_project_it_found(tmp_path, monkeypatch):
    """Корень найден в `cwd`, а команда идёт из другого каталога: compose возьмёт чужой стек или откажет."""
    root = _project(tmp_path)
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    calls = _docker(monkeypatch)

    mod.symfony_console_run('list', cwd=str(root))
    assert calls[-1][0].startswith(f'cd {root} && docker')


# ————— разовый запуск console вне контейнера —————


def test_php84_run_takes_image_from_compose_file(tmp_path, monkeypatch):
    """Без явного образа берётся `image:` сервиса php-fpm, монтирование и имя — как у `docker run`."""
    root = _project(tmp_path, compose=COMPOSE_PLAIN)
    calls = _docker(monkeypatch)

    assert mod.symfony_console_php84_run('doctrine:migrations:migrate -n', cwd=str(root)) == (0, '', None)
    command = calls[-1][0]
    assert command.startswith(f'cd {root} && docker run --rm -i registry.example/php:8.4-fpm php ')
    assert command.endswith(f'{mod.SYMFONY_CONSOLE_BIN} doctrine:migrations:migrate -n')


def test_php84_run_skips_compose_lookup_when_image_named(tmp_path, monkeypatch):
    """Образ назван — compose-файл не читаем: годится и на чистом чек-ауте без docker-compose.yml."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch)

    assert mod.symfony_console_php84_run('list', cwd=str(root), image='php:8.4-cli') == (0, '', None)
    assert 'docker run --rm -i php:8.4-cli php ' in calls[-1][0]


def test_php84_run_without_image_source_starts_no_process(tmp_path, monkeypatch):
    """Образа нет ни в аргументе, ни в compose — отказ до всякого процесса."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch)

    rc, out, err = mod.symfony_console_php84_run('list', cwd=str(root))
    assert (rc, out) == (None, None) and 'docker-compose.yml' in err
    assert calls == []


def test_php84_run_passes_every_ini_flag_with_d(tmp_path, monkeypatch):
    """Каждый php84-флаг — отдельным `-d`: без memory_limit/xdebug разовый запуск даёт фатал."""
    root = _project(tmp_path, compose=COMPOSE_PLAIN)
    calls = _docker(monkeypatch)

    mod.symfony_console_php84_run('list', cwd=str(root), memory_limit='',
                                  ini=('opcache.enable=0', 'display_errors=1'))
    assert '-d opcache.enable=0 -d display_errors=1' in calls[-1][0]


@pytest.mark.xfail(strict=True, reason='BUG: memory_limit у symfony_console_php84_run уезжает в `-d 4096M` '
                                       'без ключа директивы: php ругается на неверный формат, '
                                       'а лимит из `ini` перекрывает запрошенный')
def test_php84_run_memory_limit_lands_as_ini_directive(tmp_path, monkeypatch):
    """`memory_limit='4096M'` обязан приехать как `-d memory_limit=4096M` и отменить значение из `ini`."""
    root = _project(tmp_path, compose=COMPOSE_PLAIN)
    calls = _docker(monkeypatch)

    mod.symfony_console_php84_run('bin/console', cwd=str(root), memory_limit='4096M')
    command = calls[-1][0]
    assert '-d memory_limit=4096M' in command
    assert '-d memory_limit=2048M' not in command and '-d 4096M ' not in command


def test_php84_run_nonzero_reports_once_run(tmp_path, monkeypatch):
    """Код и хвост stderr — в отказе, и пометка «разовый»: иначе непонятно, каким путём запускались."""
    root = _project(tmp_path, compose=COMPOSE_PLAIN)
    _docker(monkeypatch, returncode=2, stderr='PHP Startup: xdebug.mode')

    rc, _, err = mod.symfony_console_php84_run('list', cwd=str(root))
    assert rc == 2 and 'разовый' in err and 'вернул 2' in err and 'xdebug.mode' in err


# ————— произвольная команда в php-fpm —————


def test_compose_run_wraps_command_in_php_fpm_exec(tmp_path, monkeypatch):
    """Команда уходит в тот же контейнер и из корня проекта: `cd root && compose exec -T php-fpm …`."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch)

    assert mod.symfony_compose_run('vendor/bin/phpunit --filter=x', cwd=str(root)) == (0, '', None)
    assert calls[-1][0] == (f'cd {root} && docker compose exec -T {mod.SYMFONY_PHP_CONTAINER} '
                            'vendor/bin/phpunit --filter=x')


def test_compose_run_prefers_v1_without_v2_plugin(tmp_path, monkeypatch):
    """И здесь v1, когда плагина нет: одна и та же пара команд не должна разъезжаться по версиям."""
    root = _project(tmp_path)
    calls = _docker(monkeypatch, v2=False)

    mod.symfony_compose_run('composer dump-autoload', cwd=str(root))
    assert calls[-1][0] == f'cd {root} && docker-compose exec -T php-fpm composer dump-autoload'


def test_compose_run_error_names_executable(tmp_path, monkeypatch):
    """В отказе — имя запущенного бинаря, а не первое слово всей строки аргументов."""
    root = _project(tmp_path)
    _docker(monkeypatch, returncode=1, stderr='There were 2 failures')

    rc, _, err = mod.symfony_compose_run('vendor/bin/phpunit -d --filter=x', cwd=str(root))
    assert rc == 1 and 'vendor/bin/phpunit вернул 1' in err and 'There were 2 failures' in err


def test_compose_run_without_root_starts_no_process(tmp_path, monkeypatch):
    """Тот же отказ до docker: вне Symfony-корня ничего не запускаем."""
    calls = _docker(monkeypatch)

    rc, out, err = mod.symfony_compose_run('php -v', cwd=str(tmp_path))
    assert (rc, out) == (None, None) and calls == []


# ————— образ php из docker-compose.yml —————


def test_php_image_reads_service_image(tmp_path):
    """Образ берётся от сервиса php-fpm, а не от первого `image:` в файле."""
    _compose(tmp_path, COMPOSE_PLAIN)
    assert mod._symfony_php_image(str(tmp_path)) == ('registry.example/php:8.4-fpm', None)


def test_php_image_skips_comments_before_image(tmp_path):
    """Комментарии между именем сервиса и `image:` — обычное дело в боевом compose."""
    _compose(tmp_path, 'services:\n    php-fpm:\n        # образ для php84\n'
                       '        # собран из Dockerfile\n        image: php:8.4-fpm\n')
    assert mod._symfony_php_image(str(tmp_path)) == ('php:8.4-fpm', None)


def test_php_image_reads_file_with_windows_line_ends(tmp_path):
    """CRLF из-под Windows или после `git config core.autocrlf` — разбор не рассыпается."""
    _compose(tmp_path, 'services:\r\n    php-fpm:\r\n        image: php:8.4-fpm\r\n', binary=True)
    assert mod._symfony_php_image(str(tmp_path)) == ('php:8.4-fpm', None)


def test_php_image_service_without_image_asks_to_add_it(tmp_path):
    """У php-fpm только `build:` — просим добавить `image`, а не молча берём чужой (mysql)."""
    _compose(tmp_path, COMPOSE_BUILT_PHP)

    image, err = mod._symfony_php_image(str(tmp_path))
    assert image is None and 'image' in err and 'php-fpm' in err


def test_php_image_prefers_main_file_over_override(tmp_path):
    """Override не перебивает основной файл: побеждает первый, где образ сыскался."""
    _compose(tmp_path, COMPOSE_PLAIN, name='docker-compose.yml')
    _compose(tmp_path, 'services:\n    php-fpm:\n        image: php:local\n', name='docker-compose.override.yml')

    assert mod._symfony_php_image(str(tmp_path)) == ('registry.example/php:8.4-fpm', None)


def test_php_image_falls_through_to_override_file(tmp_path):
    """В основном файле образ не объявлен — ищем в override: так стек правят локально."""
    _compose(tmp_path, COMPOSE_BUILT_PHP, name='docker-compose.yml')
    _compose(tmp_path, 'services:\n    php-fpm:\n        image: php:local\n', name='docker-compose.override.yml')

    assert mod._symfony_php_image(str(tmp_path)) == ('php:local', None)


def test_php_image_reads_yaml_variant(tmp_path):
    """`docker-compose.yaml` — тот же разбор, что и `.yml`."""
    _compose(tmp_path, COMPOSE_PLAIN, name='docker-compose.yaml')
    assert mod._symfony_php_image(str(tmp_path)) == ('registry.example/php:8.4-fpm', None)


def test_php_image_error_lists_compose_and_service(tmp_path):
    """Отказ называет файл и сервис — правка очевидна без чтения модуля."""
    _compose(tmp_path, 'services:\n    php-fpm:\n        build: .\n')

    image, err = mod._symfony_php_image(str(tmp_path))
    assert image is None and 'docker-compose.yml' in err and 'php-fpm' in err


# ————— CLI —————


def test_cli_root_prints_project_root(tmp_path):
    """Дым: `root --cwd` печатает найденный корень и выходит нулём."""
    root = _project(tmp_path)
    (root / 'web').mkdir()

    proc = _cli('root', '--cwd', str(root / 'web'))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == str(root)


def test_cli_run_without_project_explains_and_fails(tmp_path):
    """`run` вне проекта — «ошибка: …» в stderr и код 1; до docker дело не доходит."""
    proc = _cli('run', '--cwd', str(tmp_path), '--args', 'list')
    assert proc.returncode == 1
    assert 'ошибка' in proc.stderr and 'bin/console' in proc.stderr


# ————— подставные —————


def _project(tmp_path, compose=None):
    """Выкладка Symfony-проекта: `bin/console`, опционально docker-compose.yml рядом."""
    root = tmp_path / 'shop'
    (root / 'bin').mkdir(parents=True)
    (root / 'bin' / 'console').write_text('#!/usr/bin/env php\n', encoding='utf-8')
    if compose is not None:
        _compose(root, compose)
    return root


def _compose(where, text, name='docker-compose.yml', binary=False):
    """Compose-файл с заданным текстом; `binary=True` — байтами, чтобы CRLF дожил до разбора."""
    where.mkdir(parents=True, exist_ok=True)
    path = where / name
    if binary:
        path.write_bytes(text.encode('utf-8'))
    else:
        path.write_text(text, encoding='utf-8')
    return path


def _docker(monkeypatch, *, docker=True, v2=True, returncode=0, stdout='', stderr=''):
    """docker вместо процесса: список вызовов + заготовленный ответ.

    `docker=False` — бинарника нет, `v2=False` — плагина `docker compose` нет. Зонд версии
    идёт тем же `subprocess.run`, поэтому роутится по подстроке `compose version`.
    """
    calls = []

    def fake_run(command, **kw):
        calls.append((str(command), kw))
        if 'compose version' in calls[-1][0]:
            return SimpleNamespace(returncode=0 if v2 else 1, stdout='', stderr='')
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(mod, 'subprocess', SimpleNamespace(run=fake_run))
    monkeypatch.setattr(mod, 'shutil',
                        SimpleNamespace(which=lambda name: '/usr/bin/docker' if docker else None))
    return calls


def _cli(*args):
    """Тот же CLI, что и руками: `-m symfony_.symfony_` в изолированном каталоге, без docker."""
    return subprocess.run([sys.executable, '-m', 'symfony_.symfony_', *args],
                          cwd=str(REPO), env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=60)
