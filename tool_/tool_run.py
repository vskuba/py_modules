"""
Запустить модуль как `python -m`, но падение отличить от отказа: необработанное исключение — код 70.

Python выходит кодом 1 и на `SystemExit(1)`, и на необработанное исключение, поэтому по коду
нельзя понять, ответил ли инструмент «нет» (транзакция не найдена, отчёт публиковать нельзя) или
упал с трейсбеком. Журнал статистики (`tool_usage`) считает их по-разному: отказ — рабочий ответ,
падение — дефект. Здесь модуль идёт через `runpy` как `__main__`; `SystemExit` проходит как есть
(любой код), необработанное исключение печатает обычный трейсбек и выходит `TOOL_RUN_CRASH`
(`EX_SOFTWARE` из `sysexits.h`). Ctrl-C — 130, как у шелла.

    python -m tool_.tool_run dashboard_.dashboard_tx <uuid> --env stage
"""
import runpy
import sys
import traceback

TOOL_RUN_CRASH = 70        # EX_SOFTWARE: внутренняя ошибка программы
TOOL_RUN_INTERRUPT = 130   # 128 + SIGINT, как у шелла


def tool_run(module: str, argv: list) -> int:
    """
    Выполнить модуль как `python -m module argv…`; вернуть код выхода, падение — `TOOL_RUN_CRASH`.

    Args:
        module: дот-имя (`db_.db_query`).
        argv: аргументы модуля без его имени.
    """
    sys.argv = [module, *argv]
    try:
        runpy.run_module(module, run_name='__main__', alter_sys=True)
    except SystemExit as stop:
        code = stop.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)  # `SystemExit('ошибка: …')` — так же, как печатает Python
        return 1
    except KeyboardInterrupt:
        return TOOL_RUN_INTERRUPT
    except Exception:  # noqa: BLE001 — цель модуля: любое необработанное исключение = падение
        traceback.print_exc()
        return TOOL_RUN_CRASH
    return 0


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('usage: python -m tool_.tool_run <module> [args…]', file=sys.stderr)
        sys.exit(2)
    sys.exit(tool_run(sys.argv[1], sys.argv[2:]))
