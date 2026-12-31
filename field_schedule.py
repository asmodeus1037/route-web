import re
from calendar import monthrange
from datetime import date

from field_stats import report_time


MONTHS = ('Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь', 'Июль', 'Август',
          'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь')
FIELD_TEAM = {
    'кочемазов даниил': ('Кочемазов Данил', ('даниил', 'данил', 'даниил кочемазов','данил кочемазов','кочемазов данил')),
    'демин алексей': ('Демин Алексей', ('алексей',)),
    'червяков иван': ('Червяков Иван', ('иван',)),
    'чебан сергей': ('Чебан Сергей', ('сергей',)),
    'коновалов евгений': ('Коновалов Евгений', ('евгений', 'транзит', 'сергей транзит')),
}
MANAGEMENT = {'степанов павел', 'улановский илья'}


def person_key(value):
    return ' '.join(str(value or '').casefold().replace('ё', 'е').split())


def schedule_month_title(month):
    return f'{MONTHS[month.month - 1]} {month.year % 100:02d}'


def field_team(accounts):
    team = dict(FIELD_TEAM)
    for login, entry in (accounts or {}).items():
        if entry.get('role', 'master') != 'master':
            continue
        name = entry.get('name') or ''
        work = person_key(entry.get('work_name') or name)
        known = next((key for key, (_, aliases) in FIELD_TEAM.items() if work == key or work in aliases), None)
        key = known or person_key(name)
        if key and key not in MANAGEMENT:
            display, aliases = team.get(key, (name, ()))
            team[key] = (display, tuple(dict.fromkeys((*aliases, work, person_key(login), person_key(name)))))
    return team


def schedule_reports(reports, local_reports, month, accounts=None):
    aliases = {alias: key for key, (_, names) in field_team(accounts).items() for alias in (key, *names)}
    confirmed = {}
    for day, person, start, end in reports:
        stamp = report_time(day)
        key = aliases.get(person_key(person))
        if stamp and stamp.date().replace(day=1) == month and key:
            confirmed[(key, stamp.date())] = {'start': start, 'end': end, 'saved': True}
    for report in local_reports:
        stamp = report_time(report.get('date'))
        key = aliases.get(person_key(report.get('master')))
        if stamp and stamp.date().replace(day=1) == month and key:
            confirmed.setdefault((key, stamp.date()), report)
    return confirmed


def field_calendar(schedule, reports, local_reports, month, today, team='all', activity=None, accounts=None):
    total_days = monthrange(month.year, month.month)[1]
    dates = [date(month.year, month.month, number) for number in range(1, total_days + 1)]
    header = next((row for row in schedule if any(person_key(value) == 'фио' for value in row)), [])
    if not header:
        raise ValueError('В расписании не найден заголовок ФИО')
    name_index = next(i for i, value in enumerate(header) if person_key(value) == 'фио')
    columns = {}
    for index, value in enumerate(header):
        match = re.fullmatch(r'(\d{1,2})[/\.](\d{1,2})(?:[/\.]\d{2,4})?', str(value).strip())
        if match and int(match[2]) == month.month and 1 <= int(match[1]) <= total_days:
            columns[int(match[1])] = index
    if len(columns) != total_days:
        raise ValueError('В расписании не найдены все дни месяца')

    confirmed = schedule_reports(reports, local_reports, month, accounts)
    roster = field_team(accounts)

    people = []
    activity = activity or {}
    for row in schedule:
        name = person_key(row[name_index]) if len(row) > name_index else ''
        if not name or name in MANAGEMENT or name.startswith(('всего', 'фио', 'итого')):
            continue
        if name=='кочемазов данил':name='кочемазов даниил'
        is_field = name in roster
        if (team == 'field' and not is_field) or (team == 'shop' and is_field):
            continue
        if not is_field and not any(str(row[col]).strip() for col in columns.values() if col < len(row)):
            continue
        days = []
        for day in dates:
            col = columns[day.day]
            cell=row[col] if len(row)>col else ''
            mark=str(cell or '').strip()
            works = (mark=='Ц' and not is_field) or bool(re.fullmatch(r'[1-9]\d*(?:[.,]\d+)?', mark))
            report = confirmed.get((name, day)) if is_field else None
            state = ('report' if report and works else 'conflict' if report else 'off' if not works else
                     'planned' if not is_field else
                     'missing' if day < today else 'today' if day == today else 'planned')
            repairs, replacements = activity.get((name, day), (0, 0))
            days.append({'cell':cell,'note':getattr(cell,'note',''),'revision':getattr(cell,'rev',''),'day': day, 'mark': mark, 'working': works, 'state': state, 'report': report,
                         'repairs': repairs, 'replacements': replacements})
        people.append({'key': name, 'name': roster[name][0] if is_field else str(row[name_index]).strip(),
                       'days': days, 'group': 'Выездные' if is_field else 'Мастерская', 'field': is_field})
    people.sort(key=lambda person: not person['field'])
    return dates, people


def schedule_activity(events, month=None, accounts=None):
    from field_stats import normalized_events

    aliases = {alias: key for key, (_, names) in field_team(accounts).items() for alias in (key, *names)}
    result = {}
    if month:
        events = [row for row in events if row['at'].date().replace(day=1) == month]
    for row in normalized_events(events):
        key = aliases.get(person_key(row['master']))
        if key and row['kind'] in ('repair', 'replacement'):
            counts = result.setdefault((key, row['at'].date()), [0, 0])
            counts[row['kind'] == 'replacement'] += 1
    return result
