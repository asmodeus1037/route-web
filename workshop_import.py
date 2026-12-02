import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone


REGISTRY_HEADERS = ('Номер рамы', 'Госномер', 'IoT', 'Тип велосипеда', 'Компания', 'Статус учёта',
                    'Местонахождение', 'Даркстор', 'Технический статус', 'Тип аренды', 'Проверка', 'Комментарий')
LEGACY_COLUMNS = ('S/N', 'ГОС текущий', 'IOT текущий', 'Тип велосипеда', 'Компания', 'Статус учета',
                  'Статус локации', 'Дарк', 'Тех статус', 'Тип аренды', 'Ошибка / проверка', 'Комментарий')
WORKSHOP_COLUMNS = dict(zip(
    ('S/N', 'IoT', 'Гос', 'Тип', 'Статус', 'Причина вывоза', 'Комментарий', 'Мастер', 'Приёмщик', 'Обновлено'),
    ('sn', 'iot', 'gos', 'kind', 'status', 'reason', 'info', 'master', 'checker', 'updated'),
))
STATUS_ALIASES = {
    'В РЕМОНТЕ': 'РЕМОНТ', 'НА ПРОВЕРКЕ': 'НА ПРОВЕРКУ', 'НА ДОРАБОТКЕ': 'НА ДОРАБОТКУ',
    'ЖДЕТ ЗАПЧАСТЬ': 'ОЖИДАЕТ ЗАПЧАСТИ', 'ЖДЕТ ЗАПЧАСТИ': 'ОЖИДАЕТ ЗАПЧАСТИ',
}
OPEN_STATUSES = {'ОЖИДАЕТ РЕМОНТА', 'РЕМОНТ', 'НА ДОРАБОТКУ', 'ОЖИДАЕТ ЗАПЧАСТИ', 'НА ПРОВЕРКУ'}
HISTORY_COLUMNS = {'Время': 'time', 'S/N': 'sn', 'Было': 'old', 'Стало': 'new', 'Кто': 'who',
                   'Комментарий': 'comment', 'Запчасти': 'parts', 'ID ремонта': 'repair_id',
                   'Попытка': 'attempt', 'Мастер': 'master', 'ID сотрудника': 'actor_id', 'ID мастера': 'master_id'}
USE_COLUMNS = {'Время': 'time', 'S/N': 'sn', 'Кто': 'who', 'Запчасть': 'part', 'Количество': 'qty',
               'ID ремонта': 'repair_id', 'Попытка': 'attempt'}
LEGACY_CLOSED = {'', 'СВОБОДЕН', 'УТИЛИЗАЦИЯ', 'КРАЖА', 'ГАИ'}


def frame_key(value):
    return ''.join(value.split()).upper()


def iot_key(value):
    return re.sub(r'[\s\-‐‑–—]+', '', value).upper()


def status_key(value):
    text = ' '.join(value.upper().replace('Ё', 'Е').split())
    return STATUS_ALIASES.get(text, text)


def records(values, required, title):
    if not values or not set(required).issubset(values[0]):
        raise ValueError(f'В листе «{title}» отсутствуют обязательные столбцы')
    return [(number, {key: str(value or '').strip() for key, value in zip(values[0], row)})
            for number, row in enumerate(values[1:], 2) if any(row)]


def prepare_import(registry_values, workshop_values, legacy=False):
    columns = LEGACY_COLUMNS if legacy else REGISTRY_HEADERS
    registry = {}
    modules = defaultdict(list)
    errors = []
    warnings = []
    for number, row in records(registry_values, columns, 'Реестр'):
        values = {output: row.get(source, '') for output, source in zip(REGISTRY_HEADERS, columns)}
        sn = frame_key(values['Номер рамы'])
        if not sn or sn in registry or sn.startswith('#'):
            errors.append(f'Реестр, строка {number} · пустая, ошибочная или повторная рама {sn}')
            continue
        registry[sn] = values
        if key := iot_key(values['IoT']):
            modules[key].append(sn)
    if not registry:
        raise ValueError('В реестре нет велосипедов')
    for frames in modules.values():
        if len(frames) > 1:
            warnings.append(f'Дублируется IoT {registry[frames[0]]["IoT"]} · {", ".join(frames)}')

    repairs = {}
    seen = set()
    for number, row in records(workshop_values, ('S/N', 'Статус'), 'Мастерская'):
        bike = {key: row.get(header, '') for header, key in WORKSHOP_COLUMNS.items()}
        sn = frame_key(bike['sn'])
        status = status_key(bike['status'])
        if status == 'СВОБОДЕН':
            continue
        if not sn or sn not in registry or sn in seen or status not in OPEN_STATUSES:
            errors.append(f'Мастерская, строка {number} · проверьте раму {sn or "—"} и статус {status or "—"}')
            continue
        if registry[sn]['Статус учёта'].casefold() not in ('', 'активный', 'активен'):
            errors.append(f'{sn} · открытый ремонт у велосипеда со статусом учёта «{registry[sn]["Статус учёта"]}»')
            continue
        seen.add(sn)
        expected = status_key(registry[sn]['Технический статус'])
        if expected and expected != status and {expected, status} != {'РЕМОНТ', 'НА ДОРАБОТКУ'}:
            warnings.append(f'{sn} · реестр «{expected}», очередь «{status}». Используется очередь.')
        if bike['iot'] and iot_key(bike['iot']) != iot_key(registry[sn]['IoT']):
            warnings.append(f'{sn} · IoT отличается. Используется номер из реестра.')
        bike.update(sn=registry[sn]['Номер рамы'], iot=registry[sn]['IoT'], gos=registry[sn]['Госномер'],
                    kind=registry[sn]['Тип велосипеда'], status=status)
        if status == 'НА ДОРАБОТКУ':
            bike.update(status='РЕМОНТ', rework_pending=True, master='')
        if status in ('РЕМОНТ', 'ОЖИДАЕТ ЗАПЧАСТИ') and not bike['master']:
            errors.append(f'{sn} · для статуса «{status}» нужен назначенный мастер')
            continue
        repairs[sn] = bike
    for sn, row in registry.items():
        status = status_key(row['Технический статус'])
        if sn not in repairs and status in OPEN_STATUSES:
            warnings.append(f'{sn} · реестр «{status}», в источнике мастерской нет открытого ремонта.')
    return registry, repairs, errors, warnings


def import_logs(raw, registry):
    history = []
    uses = []
    history_rows = records(raw['history'], ('Время', 'S/N', 'Было', 'Стало', 'Кто'), 'История') if raw['history'] else []
    for _, row in history_rows:
        event = {key: row.get(header, '') for header, key in HISTORY_COLUMNS.items()}
        event['new'] = status_key(event['new'])
        event['old'] = status_key(event['old'])
        frame = registry.get(frame_key(event['sn']))
        if frame:
            event['sn'] = frame['Номер рамы']
        for date_format in ('%d.%m.%Y %H:%M:%S', '%d.%m.%Y %H:%M', '%d.%m.%Y'):
            try:
                date = datetime.strptime(event['time'], date_format)
            except ValueError:
                continue
            event['timestamp'] = date.replace(tzinfo=timezone(timedelta(hours=3))).isoformat()
            break
        history.append(event)
    use_rows = records(raw['uses'], ('Время', 'S/N', 'Кто', 'Запчасть', 'Количество'), 'Списание') if raw['uses'] else []
    for number, row in use_rows:
        item = {key: row.get(header, '') for header, key in USE_COLUMNS.items()}
        if not item['qty'].isdigit() or int(item['qty']) <= 0:
            raise ValueError(f'В листе «Списание», строка {number}, проверьте количество')
        item['qty'] = int(item['qty'])
        frame = registry.get(frame_key(item['sn']))
        if frame:
            item['sn'] = frame['Номер рамы']
        uses.append(item)
    return history, uses


def legacy_workshop_tables(workshop_values, history_values):
    queue_columns = ('S/N', 'IoT', 'Гос', 'Тип велосипеда', 'Статус ремонта', 'Причина вывоза',
                     'Инфо ремонта', 'Мастер', 'Менеджер (проверка)', 'Время изменения')
    queue_header = [str(column).strip() for column in workshop_values[0]] if workshop_values else []
    repair_rows = records([queue_header, *workshop_values[1:]], queue_columns, 'Общее')
    repairs = [list(WORKSHOP_COLUMNS)]
    for _, row in repair_rows:
        if status_key(row.get('Статус ремонта', '')) in LEGACY_CLOSED:
            repairs.append([])
            continue
        repairs.append([row.get(column, '') for column in queue_columns])

    log_columns = ('А5', 'ID/Серийный', 'Откуда', 'Куда', 'Кто', 'Комментарий', 'Запчасти',
                   'Менеджер (проверил)')
    log_rows = records(history_values, log_columns, 'История_статусов')
    history = [list(HISTORY_COLUMNS)]
    for _, row in log_rows:
        reviewer = row.get('Менеджер (проверил)', '')
        person = row.get('Кто', '')
        history.append([row.get(column, '') for column in log_columns[:4]] +
                       [reviewer or person, row.get('Комментарий', ''), row.get('Запчасти', ''),
                        '', '', person, '', ''])
    return repairs, history
