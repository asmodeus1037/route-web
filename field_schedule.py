import re
from calendar import monthrange
from datetime import date

from field_stats import report_time


MONTHS = ('Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь', 'Июль', 'Август',
          'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь')
FIELD_TEAM = {
    'демин алексей': ('Демин Алексей', ('алексей',)),
    'червяков иван': ('Червяков Иван', ('иван',)),
    'чебан сергей': ('Чебан Сергей', ('сергей',)),
    'коновалов евгений': ('Коновалов Евгений', ('евгений', 'транзит', 'сергей транзит')),
}


def person_key(value):
    return ' '.join(str(value or '').casefold().replace('ё', 'е').split())


def schedule_month_title(month):
    return f'{MONTHS[month.month - 1]} {month.year % 100:02d}'


def field_calendar(schedule, reports, local_reports, month, today):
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

    aliases = {alias: key for key, (_, names) in FIELD_TEAM.items() for alias in (key, *names)}
    confirmed = {}
    for day, person, start, end in reports:
        stamp = report_time(day)
        key = aliases.get(person_key(person))
        if stamp and key:
            confirmed[(key, stamp.date())] = {'start': start, 'end': end, 'saved': True}
    for report in local_reports:
        stamp = report_time(report.get('date'))
        key = aliases.get(person_key(report.get('master')))
        if stamp and key:
            confirmed[(key, stamp.date())] = report

    people = []
    for row in schedule:
        name = person_key(row[name_index]) if len(row) > name_index else ''
        if name not in FIELD_TEAM:
            continue
        days = []
        for day in dates:
            col = columns[day.day]
            mark = str(row[col] or '').strip() if len(row) > col else ''
            works = bool(re.fullmatch(r'[1-9]\d*(?:[.,]\d+)?', mark))
            report = confirmed.get((name, day))
            state = ('report' if report else 'off' if not works else
                     'missing' if day < today else 'today' if day == today else 'planned')
            days.append({'day': day, 'mark': mark, 'working': works, 'state': state, 'report': report})
        people.append({'name': FIELD_TEAM[name][0], 'days': days})
    return dates, people
