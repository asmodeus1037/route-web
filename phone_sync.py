"""Receipts for the phone outbox. Never replay a disputed delivery."""
import json
from functools import wraps
from flask import abort, jsonify, render_template, request, session

ISSUES = 'phone-issue'
RECEIPTS = 'phone-receipt'
HOLD = '211226-32815355'  # Do not release until management confirms the physical plate.


def historical(site, endpoint, uid, master, dark, payload):
    """True for an exact match, False for a conflict, None if no previous result."""
    swap = endpoint == 'master_evacuation_replace'
    if not swap and endpoint not in ('master_evacuation','master_fail'):
        return None
    sheet = 'Эвакуация Транзит' if swap else 'Отчет мастера'
    rows = site.get_sheet_client().worksheet(sheet).get('A:L')
    if not rows or rows[0][2:3] != ['ID заявки']:
        raise ValueError('Нет данных журнала')
    found = []
    for row in rows[1:]:
        r = [str(x).strip() for x in row] + ['']*12
        if r[2]!=uid:
            continue
        if swap:
            values = [str(payload[side][field]).strip() for side in ('old_data','new_data')
                      for field in ('serial','gos','iot')]
            found.append(r[1]==master and r[4]==dark and r[11]=='Эвакуация'
                         and all(x and x.upper()==y.upper() for x,y in zip(values,r[5:11])))
        elif r[1]==master and r[10]==dark:
            if endpoint=='master_evacuation' and 'Эвакуация' in r[7]:
                found.append(bool(r[9]) and r[9]==request.form.get('reason','').strip())
            if endpoint=='master_fail' and 'Вело отсутствует' in r[8]:
                found.append(not request.form)
    return all(found) if found else None


def install(site):
    app = site.app

    def issue(key, master, uid, message, conflict):
        journal = site.operation_journal
        journal.register(ISSUES,key,dict(master=master,uid=uid,at=site.get_msk_now().strftime('%d.%m %H:%M')))
        journal.mark(ISSUES,key,'conflict' if conflict else 'waiting',message)

    @app.context_processor
    def sync_count():
        if session.get('role')=='admin':
            return dict(sync_count=len(site.operation_journal.pending(ISSUES,due=False)))
        return {}

    @app.route('/admin/phone-sync')
    @site.login_required
    def sync_list():
        if session.get('role')!='admin':
            abort(403)
        items = []
        for key,p,error in site.operation_journal.pending(ISSUES,due=False):
            items.append((p,error,site.operation_journal.get(ISSUES,key)[1]=='conflict'))
        return render_template('phone_sync.html',items=items)

    def wrap(endpoint, view):
        @wraps(view)
        def handle(*args, **kwargs):
            op = request.headers.get('X-Operation-ID','')
            master = session.get('master_name')
            if not session.get('authenticated') or not master or request.method not in ('POST','GET'):
                return view(*args,**kwargs)
            data = request.get_json(silent=True) if request.is_json else {}
            data = data if isinstance(data,dict) else {}
            uid = str(kwargs.get('uid') or data.get('uid') or '')
            if not op and uid!=HOLD:
                return view(*args,**kwargs)
            if master!=(kwargs.get('name') or data.get('master')) or not uid:
                return view(*args,**kwargs)
            dark = str(kwargs.get('darks_number') or data.get('darks_number') or '')
            key = site.secure_operation_key(json.dumps([master,op or uid]))
            journal = site.operation_journal
            digest = site.secure_operation_key(json.dumps([request.path,request.args.to_dict(flat=False),
                data if request.is_json else request.form.to_dict(flat=False)],sort_keys=True))
            def reject(message):
                issue(key,master,uid,message,True)
                return jsonify(success=False,error=message,needs_review=True),409
            with site.data_file_lock('phone-'+key[:2]):
                if uid==HOLD and endpoint=='master_evacuation_replace':
                    return reject('РЕ145Р · замена на сверке у руководителя. Повторная отправка остановлена.')
                receipt,state = journal.get(RECEIPTS,key)
                if receipt and receipt['digest']!=digest:
                    return reject('Данные операции отличаются от сохранённых.')
                if state=='done':
                    journal.mark(ISSUES,key,'done')
                    return jsonify(success=True,confirmed=True)
                if request.headers.get('X-Phone-Error'):
                    issue(key,master,uid,request.headers['X-Phone-Error'][:80],False)
                try:
                    matched = None
                    if request.headers.get('X-Phone-Legacy')=='1' or receipt:
                        matched = historical(site,endpoint,uid,master,dark,data)
                        if matched is False:
                            return reject('В журнале другой результат. Требуется сверка.')
                        if matched is None and (request.headers.get('X-Phone-Review')=='1'
                                or (receipt and endpoint not in ('master_done','master_evacuation_replace'))):
                            return reject('Предыдущая попытка не подтверждена. Требуется сверка.')
                        if matched is None and endpoint in ('master_evacuation','master_fail'):
                            ticket = site.find_cached_ticket(uid) or {}
                            if ticket.get('master')!=master or str(ticket.get('darks'))!=dark:
                                return reject('Назначение изменилось. Требуется сверка.')
                    journal.register(RECEIPTS,key,dict(digest=digest,uid=uid,master=master))
                    issue(key,master,uid,'Идёт отправка',False)
                    response = jsonify(success=True,confirmed=True) if matched else app.make_response(view(*args,**kwargs))
                    result = response.get_json(silent=True) or {}
                    if result.get('success') is True and response.status_code<300:
                        journal.mark(RECEIPTS,key,'done')
                        journal.mark(ISSUES,key,'done')
                    else:
                        issue(key,master,uid,result.get('error') or 'HTTP '+str(response.status_code),True)
                    return response
                except Exception:
                    issue(key,master,uid,'Сервер не подтвердил результат',False)
                    site.logger.exception('Сбой сверки телефона %s',uid)
                    return jsonify(success=False,error='Сервер не подтвердил результат. Данные на телефоне.'),503
        return handle

    for name in ('master_evacuation_replace','master_fail','master_evacuation','master_done',
                 'master_redo','master_replace_yes','master_replace_no','master_taken_no_replace',
                 'master_supply_done','master_pickup_done','master_gai_done','master_reset'):
        app.view_functions[name] = wrap(name,app.view_functions[name])
