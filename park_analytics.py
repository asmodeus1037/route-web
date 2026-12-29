"""Read-only management dashboard for November and December 2026."""
from collections import Counter
from datetime import datetime
from decimal import Decimal
import re
from threading import Lock
import time

from flask import abort, jsonify, render_template, session

from field_stats import report_time


RANGES = ["'Заявки бот'!A:K", "'Заявки'!A:K", "'Импорт М4'!A:N",
          "'Отчет мастера'!A:N", "'Движение запчастей 2'!A:K"]
START = datetime(2026, 11, 1)
END = datetime(2027, 1, 1)


def records(rows, column, now):
    for raw in rows:
        row = [str(x).strip() for x in raw] + [''] * 15
        date = report_time(row[column])
        if date and START <= date < END and date <= now:
            yield row, date


def number(value):
    return Decimal(''.join(value.split()).replace(',', '.').replace('₽', ''))


def summarize(tables, movements, now, transit):
    bot, site, m4, reports, parts = tables
    if (site[0][10], m4[0][1], reports[0][2], parts[0][6], movements[0][4]) != (
            'ID заявки', 'Номер REQ', 'ID заявки', 'Сумма', 'S/N'):
        raise ValueError('Изменились заголовки таблиц')
    events = []
    ids = Counter()
    def add(date, store, **data):
        events.append(dict(day=(date-START).days + 1, ds=store or '—', **data))

    for source, table in enumerate((bot, site, m4)):
        for row, date in records(table, 6 if source == 2 else 5, now):
            uid = row[1] if source == 2 else row[10]
            if uid:
                ids[uid] += 1
            store = row[0]
            if source == 2:
                match = re.search(r'\d{3,5}', row[4])
                store = match[0] if match else ''
            origin = source
            if source == 0 and row[4].casefold() == 'админ':
                origin = 3
            add(date, store, source=origin, author=(row[4] or 'Без автора') if origin == 0 else '')

    # A single ticket can appear in different stores. Keep those identities separate.
    closed = {}
    for row, date in records(reports, 0, now):
        if 'выполнено' not in row[7].casefold():
            continue
        identity = (row[2] or row[13] or (row[0], row[1]), row[10], row[3].upper())
        if identity not in closed or (date, bool(row[11])) > (closed[identity][1], bool(closed[identity][0][11])):
            closed[identity] = row, date
    for row, date in closed.values():
        created = report_time(row[11])
        hours = (date-created).total_seconds()/3600 if created and created <= date else None
        move = re.search(r'(Поставка|Вывоз)\s*:\s*(\d+)\s*вело.*?(\d+)\s*АКБ', row[8], re.I)
        data = {}
        if move:
            data = dict(move=move[1].lower(), bikes=int(move[2]), batteries=int(move[3]),
                        transit=transit(row[1]), master=row[1], uid=row[2])
        add(date, row[10], closed=1, measured=int(hours is not None),
            late=int(hours is not None and hours > 24), **data)

    seen = set()
    for row, date in records(parts, 0, now):
        if row[2] not in ('Поставил', 'Возврат дубля'):
            continue
        if row[10] and (row[2], row[10]) in seen:
            continue
        seen.add((row[2], row[10]))
        qty = number(row[4])
        amount = number(row[6]) if row[6] else qty * number(row[5] or '0')
        sign = -1 if row[2] == 'Возврат дубля' else 1
        add(date, row[9], part=row[3] or 'Без названия', qty=float(sign*qty),
            cost=float(sign*amount), unpriced=int(not amount))

    seen.clear()
    for row, date in records(movements, 0, now):
        if row[1] not in ('Поставка','Вывоз') or row[8].upper() != 'ОБРАБОТАНО' or not row[4]:
            continue
        if row[14] and row[14] in seen:
            continue
        seen.add(row[14])
        add(date, row[3], act=row[1].lower())
    return dict(events=events, updated=now.strftime('%d.%m.%Y %H:%M'),
                last=min(61, (now-START).days+1), repeated=sum(n>1 for n in ids.values()))


def load(site):
    data = site.get_sheet_client().values_batch_get(RANGES)['valueRanges']
    rental = site.get_gspread_client().open_by_key(site.IOT_VEHICLES_SHEET_ID)
    moves = rental.values_get("'ПОСТАВКА/ВЫВОЗ вело'!A:O")['values']
    return summarize([item['values'] for item in data], moves,
                     site.get_msk_now().replace(tzinfo=None), site.is_transit_master)


def install(site):
    lock = Lock()
    snapshot = None
    expires = 0

    @site.app.get('/admin/analytics')
    @site.login_required
    def park_dashboard():
        if session.get('role') != 'admin':
            abort(403)
        return render_template('park_dashboard.html')

    @site.app.get('/api/admin/analytics')
    @site.login_required
    def park_data():
        nonlocal snapshot, expires
        if session.get('role') != 'admin':
            abort(403)
        with lock:
            if time.monotonic() >= expires:
                try:
                    snapshot = load(site)
                    expires = time.monotonic() + 180
                except Exception:
                    site.logger.exception('Сверка аналитики недоступна')
                    if snapshot is None:
                        return jsonify(error='Не удалось прочитать таблицы'), 503
        return jsonify(**snapshot, stale=time.monotonic() >= expires), 200, {'Cache-Control':'no-store'}
