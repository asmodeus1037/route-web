"""Admin reconciliation. Acknowledgements never complete a business operation."""
import hashlib
import json
import secrets
import time

from flask import abort, jsonify, redirect, render_template, request, session, url_for

import phone_sync
import removal_reasons


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def removal_items(snapshot):
    for message in snapshot['warnings']:
        label, _, error = message.partition(' — ')
        detail = snapshot.get('details', {}).get(label)
        yield dict(key=fingerprint([message, detail]), title=label, error=error,
                   category='removal', detail=detail, closable=bool(detail))


def closed_keys(journal):
    with journal.connection() as db:
        return {row[0] for row in db.execute("SELECT id FROM operations WHERE kind='control-review'")}


def public_status(journal):
    snapshot = removal_reasons.status
    closed = closed_keys(journal)
    warnings = [message for message, item in zip(snapshot['warnings'], removal_items(snapshot))
                if item['key'] not in closed]
    return dict(checked=snapshot['checked'], warnings=warnings)


def outstanding(journal):
    with journal.connection() as db:
        return read_items(db)


def read_items(db):
    closed = {row[0] for row in db.execute("SELECT id FROM operations WHERE kind='control-review'")}
    items = []
    rows = db.execute("""SELECT id,body,error,state FROM operations
                             WHERE kind='phone-issue' AND state!='done' ORDER BY rowid""").fetchall()
    for op, body, error, state in rows:
        data = json.loads(body)
        uid = data['uid']
        key = fingerprint([op, data['master'], uid, data.get('digest'), state, error])
        if key not in closed:
            items.append(dict(key=key, title=data['master']+' · '+uid, error=error,
                              category='phone', detail=data, state=state,
                              closable=uid != phone_sync.HOLD and error != 'Идёт отправка'))
    snapshot = removal_reasons.status
    items.extend(item for item in removal_items(snapshot) if item['key'] not in closed)
    if snapshot['checked'] and time.time()-snapshot['checked'] > 360:
        items.append(dict(category='system', title='Сверка причин задерживается', error='Проверьте связь с Google'))
    return items


def compare(site, item):
    if item['category'] == 'removal':
        details = {}
        rental = site.get_iot_sheet_by_id(site.IOT_VEHICLES_SHEET_ID)
        registry = site.get_iot_sheet_by_id(site.IOT_SOURCE_SHEET_ID)
        _, warnings = removal_reasons.sync(rental, registry, apply=False, details=details)
        fresh = removal_items(dict(warnings=warnings, details=details))
        return next(row['detail'] for row in fresh if row['key'] == item['key'])
    data = item['detail']
    uid = data['uid']
    result = []
    for _, conflict, _ in site.operation_journal.pending('repair-conflict', due=False):
        if conflict.get('uid') == uid and conflict.get('master') == data['master']:
            fields = conflict.get('fields') or {}
            try:
                parts = json.loads(fields.get('parts_json') or '[]')
                text = ', '.join(f"{p['name']} × {p['qty']}" for p in parts)
            except (ValueError, KeyError, TypeError):
                text = fields.get('parts_json')
            result.append(f"Телефон · ДС {conflict.get('darks')} · запчасти {text or fields.get('parts') or 'не указаны'}")
            extra = {k:v for k,v in fields.items() if k not in ('parts_json','parts')}
            if extra:
                result.append(json.dumps(extra, ensure_ascii=False))
    sources = [
        ('Заявки бот', 'A:K', 10, (0, 1, 3, 6, 7)),
        ('Заявки', 'A:K', 10, (0, 1, 3, 6, 7)),
        ('Импорт М4', 'A:N', 1, (2, 3, 4, 13)),
        ('Отчет мастера', 'A:N', 2, (0, 1, 10, 3, 5, 7, 8, 13)),
        ('Движение запчастей 2', 'A:K', 7, (0, 1, 9, 8, 2, 3, 4, 10)),
        ('Эвакуация Транзит', 'A:L', 2, (0, 1, 4, 5, 6, 7, 8, 9, 10, 11)),
    ]
    ranges = ["'"+name+"'!"+cols for name, cols, _, _ in sources]
    tables = site.get_sheet_client().values_batch_get(ranges)['valueRanges']
    if len(tables) != len(sources):
        raise ValueError('Неполный ответ Google')
    for (name, _, column, fields), table in zip(sources, tables):
        matches = []
        for number, row in enumerate(table['values'], 1):
            values = [str(x).strip() for x in row] + ['']*14
            if values[column] == uid and uid:
                matches.append(f'{name} · строка {number} · ' + ' · '.join(values[i] for i in fields if values[i]))
        result.extend(matches or [name + ' · совпадений по ID нет'])
    return result


def install(site):
    app = site.app

    @app.context_processor
    def page_counts():
        return counts() if request.endpoint=='admin_control' else {}

    def counts():
        if session.get('role') != 'admin':
            return {}
        items = outstanding(site.operation_journal)
        phones = sum(i['category'] == 'phone' for i in items)
        return dict(sync_count=phones, control_count=len(items), removal_count=len(items)-phones)

    @app.get('/admin/control/counts')
    @site.login_required
    def control_counts():
        if session.get('role') != 'admin':
            abort(403)
        return jsonify(counts()), 200, {'Cache-Control': 'no-store'}

    @app.get('/admin/phone-sync')
    @site.login_required
    def sync_list():
        if session.get('role') != 'admin':
            abort(403)
        return redirect(url_for('admin_control', view='phone'))

    @app.route('/admin/control', methods=['GET', 'POST'])
    @site.login_required
    def admin_control():
        if session.get('role') != 'admin':
            abort(403)
        journal = site.operation_journal
        view = request.args.get('view', 'all')
        selected = request.form.get('key') if request.method == 'POST' else request.args.get('key')
        items = outstanding(journal)
        current = next((i for i in items if i.get('key') and i['key'] == selected), None)
        notice = ''
        evidence = None
        version = ''
        archive = []
        if request.method == 'POST':
            if not secrets.compare_digest(site.csrf_token().encode(), request.form.get('csrf', '').encode()):
                abort(403)
            if not current:
                if selected in closed_keys(journal):
                    return redirect(url_for('admin_control', view='archive'), 303)
                abort(409, 'Предупреждение изменилось. Обновите список.')
            if not current['closable']:
                abort(409)
        if selected and not current:
            notice = 'Предупреждение уже закрыто или изменилось.'
        if current and current.get('detail'):
            try:
                evidence = compare(site, current)
                version = fingerprint(evidence)
            except Exception:
                app.logger.warning('Control comparison unavailable for %s', selected)
                notice = 'Запись изменилась или источник недоступен. Обновите список и повторите сверку.'
        if request.method == 'POST':
            note = request.form.get('note', '').strip()
            if not 3 <= len(note) <= 500:
                abort(400, 'Укажите итог сверки.')
            if not version or request.form.get('version') != version:
                abort(409, 'Данные изменились или недоступны. Повторите сверку.')
            record = dict(title=current['title'], error=current['error'], note=note,
                          author=session['master_login'], at=site.get_msk_now().strftime('%d.%m.%Y %H:%M'),
                          evidence=evidence, category=current['category'])
            with journal.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                if not any(i.get('key') == selected for i in read_items(db)):
                    abort(409, 'Список изменился. Обновите страницу.')
                db.execute("""INSERT INTO operations(kind,id,body,state)
                              VALUES('control-review',?,?,'done')""",
                           (selected, json.dumps(record, ensure_ascii=False)))
            return redirect(url_for('admin_control', view='archive'), 303)
        if view == 'archive':
            with journal.connection() as db:
                archive = [json.loads(row[0]) for row in db.execute(
                    "SELECT body FROM operations WHERE kind='control-review' ORDER BY rowid DESC")]
        if view == 'phone':
            items = [i for i in items if i['category'] == 'phone']
        if view == 'removal':
            items = [i for i in items if i['category'] != 'phone']
        return render_template('phone_sync.html', items=items, archive=archive, view=view,
                               selected=selected, evidence=evidence, version=version,
                               notice=notice, csrf=site.csrf_token()), 200, {'Cache-Control':'no-store'}
