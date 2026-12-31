"""Private monthly estimates. Keep accounting data outside account/session payloads."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal as D, InvalidOperation, ROUND_HALF_UP
import re

from field_schedule import field_team, person_key
from field_stats import report_time


def amount(value):
    raw = str(value).strip().replace('\xa0', '').replace(' ', '').replace(',', '.')
    if not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?', raw):
        raise ValueError('Проверь сумму')
    return D(raw)


def minutes(value):
    t = datetime.strptime(str(value)[:5] if len(str(value).split(':')[0]) == 2 else str(value)[:4], '%H:%M')
    return t.hour * 60 + t.minute


def expenses(rows, month, accounts):
    expected = {1:'укажите имя',2:'дата смены',5:'пробег за день',6:'дополнительные расходы',
                12:'сумма гсм',13:'компенсация топлива',14:'компенсация амортизация',15:'компенсация то'}
    if not rows or len(rows[0]) < 16 or any(not rows[0][k].strip().lower().startswith(v) for k,v in expected.items()):
        raise ValueError('Изменились колонки дебрифов')
    aliases = defaultdict(set)
    for key, (_, names) in field_team(accounts).items():
        for name in (key, *names):
            aliases[person_key(name)].add(key)
    result = defaultdict(list)
    unknown = []
    for line, cells in enumerate(rows[1:], 2):
        r = list(cells) + [''] * 16
        stamp = report_time(r[2])
        if not stamp or stamp.date().replace(day=1) != month:
            continue
        keys = aliases[person_key(r[1])]
        if len(keys) != 1:
            unknown.append(line)
            continue
        result[next(iter(keys))].append((line, stamp.day, r))
    return result, unknown


def estimate(person, settings, records):
    duration = int(settings.get('duration', 600))
    rate = settings.get('rate', '')
    plan = D(0)
    actual = count = 0
    warnings = []
    for cell in person['days']:
        if cell['mark'] == 'Ц':
            plan += duration
        elif cell['working']:
            plan += D(cell['mark'].replace(',', '.')) * duration
        report = cell.get('report')
        if report:
            try:
                diff = (minutes(report['end']) - minutes(report['start'])) % 1440
                if not diff or diff > 1200:
                    raise ValueError
                actual += diff
                count += 1
            except (KeyError, ValueError, TypeError):
                warnings.append(f"{cell['day'].day} · проверить время")
        elif cell['state'] == 'missing' or cell['mark'] == 'Ц' or (not person['field'] and cell['working']):
            warnings.append(f"{cell['day'].day} · без факта")
    pay = (amount(rate) * actual / 60).quantize(D('.01'), rounding=ROUND_HALF_UP) if rate and count else None
    totals = [D(0)] * 5
    notes = []
    extra = D(0)
    if person['field']:
        extra = amount(settings.get('extra') or '0')
        days = defaultdict(list)
        for line, day, row in records:
            days[day].append((line, row))
        for day, items in sorted(days.items()):
            for line, r in items:
                if r[6].strip().lower() not in ('', '0', 'нет', '-'):
                    notes.append(f'{day} · строка {line} · {r[6]}')
            if len(items) > 1:
                warnings.append(f'{day} · повтор дебрифа, ГСМ исключены')
                continue
            line, r = items[0]
            try:
                mileage = amount(r[5] or '0')
                totals[0] += mileage
                values = [mileage] + [amount(v) for v in r[12:16]]
                if abs(values[1] - sum(values[2:])) > D('.02'):
                    raise ValueError
                if mileage and not values[1]:
                    warnings.append(f'{day} · {mileage} км, компенсация 0 ₽, строка {line}')
                totals[1:] = [a+b for a,b in zip(totals[1:], values[1:])]
            except (ValueError, InvalidOperation):
                warnings.append(f'{day} · проверить ГСМ, строка {line} исключена')
    return dict(person=person, cfg=settings, duration=duration, plan=round(plan/60, 2),
                actual=round(actual/60, 2) if count else None, pay=pay, costs=totals,
                notes=notes, warnings=warnings, total=pay+totals[1]+extra if pay is not None else None)
