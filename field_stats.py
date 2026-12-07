from collections import defaultdict
from datetime import datetime
from statistics import fmean, median


TERMINAL = {'repair', 'replacement', 'battery', 'charger', 'refusal', 'other_closed'}
KINDS = TERMINAL | {'evacuation', 'missing', 'followup'}


def event_kind(code, status='', detail='', equipment='', plate=''):
    detail, status, equipment = (str(value or '').casefold().replace('ё', 'е')
                                 for value in (detail, status, equipment))
    if 'отказ от эвакуации' in detail or 'отказ от эвакуации' in status:
        return 'refusal'
    if code == 'transit_bulk_close':
        return 'other_closed'
    if code in ('replace_yes', 'transit_replace', 'evacuation_and_replace') or 'замен' in status:
        return 'replacement'
    if code == 'fail' or any(mark in status for mark in ('не было', 'отсутств', 'обработан')):
        return 'missing'
    if code == 'evacuation' or 'эвакуа' in status:
        return 'evacuation'
    if code in ('redo', 'taken_no_replace', 'replace_no') or any(mark in status for mark in ('доделать', 'не сделан', 'без замены', 'не дал')):
        return 'followup'
    if code == 'done' or 'выполн' in status:
        if 'заряд' in equipment:
            return 'charger'
        if 'аккумулятор' in equipment or 'акб' in equipment:
            return 'battery'
        if 'заменен' in detail:
            return 'other_closed'
        return 'repair' if plate or 'вело' in equipment else 'other_closed'
    return ''


def report_time(value):
    for pattern in ('%Y-%m-%d %H:%M:%S', '%d.%m.%Y %H:%M:%S', '%d.%m.%Y %H:%M',
                    '%Y-%m-%d %H:%M', '%d.%m.%Y'):
        try:
            return datetime.strptime(str(value or '').strip(), pattern)
        except ValueError:
            continue
    return None


def normalized_events(rows):
    result = {}
    for row in rows:
        if row.get('kind') not in KINDS or not row.get('at') or not row.get('master'):
            continue
        group = 'closed' if row['kind'] in TERMINAL else row['kind']
        uid = row.get('uid')
        key = (uid, group) if uid else (row['master'], row['at'], row.get('plate'), row['kind'], row.get('darks'))
        previous = result.get(key)
        if previous is None or (row['priority'], row['at']) > (previous['priority'], previous['at']):
            result[key] = row
    return list(result.values())


def performance(events, names, start, end, today, active, ratings):
    by_name = defaultdict(list)
    for row in normalized_events(events):
        by_name[row['master']].append(row)
    people = []
    all_times = []
    for name in names:
        events = by_name[name]
        period = [row for row in events if start <= row['at'].date() <= end]
        counts = {kind: sum(row['kind'] == kind for row in period) for kind in KINDS}
        current_month = [row for row in events
                         if today.replace(day=1) <= row['at'].date() <= today and row['kind'] in TERMINAL]
        month_times = [row['hours'] for row in current_month if row.get('hours') is not None]
        month_average = fmean(month_times) if month_times else None
        times = sorted(row['hours'] for row in period if row['kind'] == 'repair' and row.get('hours') is not None)
        all_times.extend(times)
        scores = ratings.get(name, [])
        daily = defaultdict(int)
        for row in period:
            if row['kind'] == 'repair':
                daily[row['at'].date()] += 1
        people.append({
            'name': name, 'open': active.get(name, 0), 'repairs': counts['repair'],
            'replace': counts['replacement'], 'evac': counts['evacuation'], 'missing': counts['missing'],
            'battery': sum(row.get('quantity', 1) for row in period if row['kind'] == 'battery'),
            'charger': sum(row.get('quantity', 1) for row in period if row['kind'] == 'charger'),
            'followup': counts['followup'], 'refusal': counts['refusal'],
            'other': counts['other_closed'], 'repair_days': sorted(daily.items(), reverse=True),
            'month_average': round(month_average, 2) if month_average is not None else None,
            'month_over_limit': month_average is not None and month_average > 40,
            'month_record_count': len(current_month), 'month_duration_count': len(month_times),
            'median_hours': round(median(times), 1) if times else None, 'duration_count': len(times),
            'rating': round(sum(scores) / len(scores), 1) if scores else None, 'rating_count': len(scores),
            'week': sum(row['kind'] == 'repair' and 0 <= (today - row['at'].date()).days < 7 for row in events),
            'month': sum(row['kind'] == 'repair' and 0 <= (today - row['at'].date()).days < 30 for row in events),
        })
    people.sort(key=lambda item: (-item['repairs'], -item['replace'], item['name']))
    return people, round(median(all_times), 1) if all_times else None
