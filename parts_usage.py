"""Aggregate installed parts from the master report sheet."""

import re
from collections import Counter, defaultdict
from datetime import datetime


def normalize(value):
    return ' '.join(value.casefold().replace('ё', 'е').split())


def part_usage(rows, start, end, master, catalog, parse_time):
    required = ('Дата выполнения', 'Мастер', 'ID заявки', 'Запчасти')
    headers = {normalize(cell): index for index, cell in enumerate(rows[0] if rows else [])}
    missing = [name for name in required if normalize(name) not in headers]
    if missing:
        raise ValueError('В отчёте отсутствуют колонки: ' + ', '.join(missing))

    names = {normalize(name): name for name in catalog}
    grouped = defaultdict(list)
    masters = set()
    issues = []
    for number, row in enumerate(rows[1:], start=2):
        def cell(name):
            index = headers.get(normalize(name), len(row))
            return row[index].strip() if index < len(row) else ''

        raw = cell('Запчасти')
        if normalize(raw) in ('', 'нет', '-', '—', 'отказ от эвакуации', 'заменен', 'заменено', 'заменен при эвакуации'):
            continue
        if normalize(cell('Статус')) not in ('', 'выполнено', '✅ выполнено'):
            continue
        date = cell('Дата выполнения')
        stamp = parse_time(date)
        if stamp is None:
            for pattern in ('%d.%m.%Y', '%Y-%m-%d'):
                try:
                    stamp = datetime.strptime(date, pattern)
                    break
                except ValueError:
                    continue
        who = cell('Мастер')
        uid = cell('ID заявки')
        detail = dict(row=number, date=date, master=who, uid=uid, raw=raw)
        if stamp is None:
            issues.append(dict(detail, reason='Не распознана дата'))
            continue
        if not start <= stamp.date() <= end:
            continue
        if who:
            masters.add(who)

        parts = Counter()
        unknown = []
        for fragment in re.split(r'[,;\n]+', raw):
            fragment = fragment.strip()
            if normalize(fragment) in ('', 'нет', '-', '—'):
                continue
            match = re.fullmatch(r'(.+?)\s*[xх×]\s*(\d+)', fragment, re.I)
            label, quantity = (match[1].strip(), int(match[2])) if match else (fragment, 1)
            name = names.get(normalize(label))
            # Explicit quantities also support parts added to the live catalog.
            if not name and match and not label.isdecimal():
                name = label
            if not name or quantity <= 0:
                unknown.append(fragment)
            else:
                parts[name] += quantity
        if unknown:
            issues.append(dict(detail, reason='Не распознано: ' + ', '.join(unknown)))
        signature = (tuple(sorted(parts.items())), tuple(sorted(unknown)))
        grouped[('uid', uid) if uid else ('row', number)].append((stamp, signature, detail))

    items = defaultdict(list)
    duplicates = 0
    for entries in grouped.values():
        selected = [entry for entry in entries if not master or entry[2]['master'] == master]
        if not selected:
            continue
        if len({entry[1] for entry in entries}) > 1 or len({entry[2]['master'] for entry in entries}) > 1:
            issues.extend(dict(detail, reason='Разные записи с одним ID заявки') for _, _, detail in entries)
            continue
        duplicates += len(selected) - 1
        stamp, (parts, _), detail = min(selected, key=lambda entry: entry[0])
        for name, quantity in parts:
            items[name].append(dict(detail, qty=quantity, stamp=stamp))

    summary = [
        dict(name=name, qty=sum(row['qty'] for row in details), count=len(details),
             details=sorted(details, key=lambda row: row['stamp'], reverse=True))
        for name, details in items.items()
    ]
    summary.sort(key=lambda item: (-item['qty'], item['name'].casefold()))
    return dict(summary=summary, total=sum(item['qty'] for item in summary), masters=sorted(masters),
                issues=[issue for issue in issues if not master or issue['master'] == master],
                duplicates=duplicates)
