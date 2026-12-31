"""Management-only recovery for a single immutable queue snapshot."""
import json
import secrets
from flask import request, session, abort, jsonify, render_template, make_response


def group(site, uid):
    queue = site._load_queue()
    site.restore_evacuation_queue(queue)
    tasks = [t for t in queue['tasks'] if t.get('uid') == uid]
    ids = {t.get('qid') for t in tasks}
    if not tasks or not all(ids) or len(ids) != len(tasks):
        raise ValueError('Состав очереди изменился или нет уникальных номеров операций.')
    return queue, tasks


def signature(site, obj):
    return site.secure_operation_key(json.dumps(obj, sort_keys=True, ensure_ascii=False))


def review(site, uid, tasks):
    cell = site._sheet_cell
    located = site.live_ticket_rows({uid})
    book = site.get_sheet_client()
    raw = book.values_batch_get(["'Отчет мастера'!A:N", "'Эвакуация Транзит'!A:L"])['valueRanges']
    report, transit = [v['values'] for v in raw]
    if (cell(report[0],2),cell(report[0],13),cell(transit[0],2)) != ('ID заявки','ID результата','ID заявки'):
        raise ValueError('Изменились заголовки таблиц.')
    moves = [r for r in transit[1:] if cell(r,2)==uid]
    errors = []
    if uid in located and not located[uid]:
        errors.append('Повтор ID в исходных заявках.')
    if len(moves)>1:
        errors.append('Несколько движений Транзита по одному ID.')
    for task in tasks:
        d = task['data']
        if d.get('evacuation_delivery'):
            if len(moves)!=1 or 'report' not in task.get('delivery_steps',[]):
                errors.append('Сначала нужна подтверждённая запись Транзита.')
            else:
                for field, col in [('old_data',5),('new_data',8)]:
                    for offset,k in enumerate(('serial','gos','iot')):
                        val = str((d.get(field) or {}).get(k) or '').strip()
                        if val.casefold()!=cell(moves[0],col+offset).casefold():
                            errors.append('Данные велосипедов расходятся с журналом Транзита.')
                if str(d.get('darks_number') or '').strip()!=cell(moves[0],4):
                    errors.append('ДС расходится с журналом Транзита.')
    expected = site.report_tasks_of(tasks)
    keys = {site.report_task_key(t) for t in expected}
    if len(keys)!=len(expected):
        errors.append('Повтор идентификатора результата.')
    related = [r for r in report[1:] if cell(r,2)==uid or cell(r,13) in keys]
    missing, lines = [], []
    for t in expected:
        key = site.report_task_key(t)
        master = str(t['data'].get('master') or '').strip()
        status = site.report_label(t)
        exact = [r for r in related if cell(r,13)==key]
        same = [r for r in related if cell(r,2)==uid and cell(r,7)==status and cell(r,1)==master]
        if exact:
            if len(exact)!=1 or exact[0] not in same or len(same)!=1:
                errors.append('Несовпадение ID результата с отчётом мастера.')
            else:
                lines.append(f'{master} · {status} · подтверждено')
        elif same or any(cell(r,2)==uid and not cell(r,13) for r in related):
            errors.append(f'{master} · возможен старый отчёт без совпадения ID результата.')
        elif not master or not t['data'].get('accepted_at') or t['type'] not in site.REPORT_STATUS:
            errors.append('Недостаточно данных для восстановления отчёта.')
        else:
            missing.append(t)
            lines.append(f"{master} · {status} · добавить за {t['data']['accepted_at']}")
    fleet_snapshot = []
    if moves:
        fleet = site.get_gspread_client().open_by_key(site.IOT_VEHICLES_SHEET_ID).values_get(
            "'Учет вело ВВ'!A:E")['values']
        for move in moves:
            for col in (5,8):
                frame = cell(move,col).casefold()
                matches = [row[:5] for row in fleet if frame and cell(row,0).casefold()==frame]
                fleet_snapshot.append(matches)
                if frame and len(matches)!=1:
                    errors.append('Требуется сверка номера рамы в ВВ аренда.')
    recovery = {}
    for t in missing:
        data=t['data']
        move=moves[0] if moves else []
        gos=cell(move,6) or str(data.get('gos') or '')
        dark=str(data.get('darks_number') or cell(move,4))
        if not dark or not gos or (moves and dark!=cell(move,4)):
            errors.append('Нужно уточнить ДС или госномер исходной заявки.')
        recovery[site.report_task_key(t)] = dict(gos=gos,darks=dark,type='Велосипед')
        lines.append(f'ДС {dark} · {gos} · без изменения остатков и назначений')
    action = 'restore' if missing else 'close'
    if errors:
        action = ''
    snapshot = [tasks,located,moves,related,action,fleet_snapshot]
    return dict(action=action, version=signature(site,snapshot), lines=lines+list(dict.fromkeys(errors)),
                missing=missing, recovery=recovery, source=located.get(uid), moves=moves)


def install(site):
    app = site.app

    @app.route('/admin/pending/decision', methods=['GET','POST'])
    @site.login_required
    def queue_decision():
        if session.get('role')!='admin':
            abort(403)
        save = request.method=='POST'
        params = request.form if save else request.args
        if save and not secrets.compare_digest(site.csrf_token().encode(),params.get('csrf','').encode()):
            abort(403)
        uid = params.get('uid','').strip()
        note = params.get('note','').strip()
        if not uid or len(uid)>128 or (save and (not 5<=len(note)<=500 or params.get('checked')!='yes')):
            abort(400)
        try:
            with site.data_file_lock('queue-flush', blocking=False) as acquired:
                if not acquired:
                    return jsonify(error='Идёт синхронизация. Повтори сверку через несколько секунд.'),409
                with site.data_file_lock('queue'):
                    _, tasks = group(site,uid)
                plan = review(site,uid,tasks)
                if not save:
                    return jsonify({k:plan[k] for k in ('action','version','lines')}),200,{'Cache-Control':'no-store'}
                action = plan['action']
                if not action or params.get('action')!=action or plan['version']!=params.get('version'):
                    return jsonify(error='Данные изменились. Повтори сверку.'),409
                journal = site.operation_journal
                token = secrets.token_hex(16)
                record = dict(by=session.get('master_login'), at=site.get_msk_now().isoformat(),
                              uid=uid, action=action, note=note, tasks=tasks, version=plan['version'],
                              lines=plan['lines'],source=plan['source'],moves=plan['moves'])
                with site.data_file_lock('queue'):
                    queue, current = group(site,uid)
                    if current!=tasks:
                        return jsonify(error='Очередь изменилась. Повтори сверку.'),409
                    journal.register('queue-review',token,record)
                    if action=='close':
                        ids = {t['qid'] for t in tasks}
                        queue['tasks'] = [t for t in queue['tasks'] if t.get('qid') not in ids]
                        if any(t['data'].get('evacuation_delivery') for t in tasks):
                            site.db.evacuation_journal_complete([uid])
                        journal.complete_many('queue',ids)
                        site._save_queue(queue)
                if action=='restore':
                    site.write_to_report(plan['missing'], recovery=plan['recovery'])
                    if review(site,uid,tasks)['action']!='close':
                        return jsonify(error='Запись требует повторной сверки. Проверь отчёт.'),409
                journal.mark('queue-review',token,'done')
                return jsonify(message='Отчёты восстановлены. Повтори сверку перед закрытием.' if action=='restore'
                               else 'Операции сняты с очереди. Решение записано в журнал.')
        except Exception as exc:
            site.logger.warning('Queue review: %s',type(exc).__name__)
            return jsonify(error='Нет подтверждения. Проверь очередь и журнал перед повтором.'),409

    @app.get('/admin/pending/archive')
    @site.login_required
    def queue_archive():
        if session.get('role')!='admin':
            abort(403)
        with site.operation_journal.connection() as db:
            rows=db.execute("SELECT body,state FROM operations WHERE kind='queue-review' ORDER BY rowid DESC LIMIT 200").fetchall()
        response=make_response(render_template('queue_archive.html',records=[(json.loads(body),state) for body,state in rows]))
        response.headers['Cache-Control']='private, no-store'
        return response
