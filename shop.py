import json
import shop_rehearsal as rehearsal
import logging
import os
import fcntl
import secrets
from contextlib import contextmanager
from shop_cycles import classify, statistics
from shop_sheets import BOOK, publish, backup_rows
import re, threading, time
from datetime import datetime, timedelta, timezone
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for

SHOP_BOOK_ID = '1g_TmLwaSeEDjYEp_fAzxhbEbsHxup79LcmQ2M7kB00g'
MSK = timezone(timedelta(hours=3))
REVIEWERS = {'shop_admin', 'admin'}
REPAIRERS = {'shop', 'shop_admin','admin'}
AVAILABLE = ('ОЖИДАЕТ РЕМОНТА', 'НА ДОРАБОТКУ')
NON_STOCK_PARTS = {'Мотор-колесо', 'Контроллер', 'IoT'}

STATUSES = (
    'ОЖИДАЕТ РЕМОНТА',
    'РЕМОНТ',
    'НА ДОРАБОТКУ',
    'ОЖИДАЕТ ЗАПЧАСТИ',
    'НА ПРОВЕРКУ',
    'СВОБОДЕН',
)

PARTS = [
    'Камера',
    'Покрышка',
    'Колодки',
    'Ручка газа',
    'Ручка тормоза',
    'Подножка',
    'Фара',
    'Крыло',
    'Мотор-колесо', 'Контроллер', 'IoT',
]

HEADERS = {
    'Велосипеды': ['S/N', 'IoT', 'Гос', 'Тип', 'Статус', 'Причина вывоза', 'Комментарий', 'Мастер', 'Приёмщик', 'Обновлено'],
    'История': ['Время', 'S/N', 'Было', 'Стало', 'Кто', 'Комментарий', 'Запчасти', 'ID ремонта', 'Попытка', 'Мастер', 'ID сотрудника', 'ID мастера'],
    'Запчасти': ['Название', 'Цена'],
    'Списание': ['Время', 'S/N', 'Кто', 'Запчасть', 'Количество', 'ID ремонта', 'Попытка'],
}

shop_bp = Blueprint('shop', __name__)


def now_text():
    return datetime.now(MSK).strftime('%d.%m.%Y %H:%M')


def shop_file(pilot=None):
    folder = os.environ.get('ROUTE_CACHE_DIR') or ('/data/cache' if os.path.isdir('/data') else os.path.join(os.path.dirname(__file__), 'cache'))
    if pilot is None:
        pilot = current_app.config.get('SHOP_PILOT')
    os.makedirs(folder, exist_ok=True)
    if pilot and rehearsal.enabled():
        return os.path.join(folder, 'shop_rehearsal.json')
    return os.path.join(folder, 'shop_pilot_standalone.json' if pilot else 'shop.json')


def empty_state():
    if current_app.config.get('SHOP_PILOT'):
        return {'bikes': [
            {'sn': 'TEST-001', 'gos': 'ТЕ101Т', 'kind': 'Монстр', 'status': 'ОЖИДАЕТ РЕМОНТА',
             'reason': 'Тест: не работает задний тормоз'},
            {'sn': 'TEST-002', 'gos': 'ТЕ102Т', 'kind': 'Аймико', 'status': 'НА ПРОВЕРКУ',
             'info': 'Тест: заменена камера', 'master': 'Тестовый мастер', 'attempt': 1},
        ], 'history': [], 'uses': []}
    seed_path = os.path.join(os.path.dirname(__file__), 'shop_seed.json')
    bikes = []
    if os.path.exists(seed_path):
        with open(seed_path, encoding='utf-8') as handle:
            bikes = json.load(handle)
    return {'bikes': bikes, 'history': [], 'uses': []}


def standalone_pilot_state(folder):
    former_path = os.path.join(folder, 'shop_pilot.json')
    try:
        with open(former_path, encoding='utf-8') as handle:
            state = json.load(handle)
        visited = set()
        while 'registry' in state:
            import_id = state.get('import_id') or ''
            if not import_id or import_id != os.path.basename(import_id) or import_id in visited:
                raise ValueError('Некорректный архив тестового импорта')
            visited.add(import_id)
            path = os.path.join(folder, 'pilot_import_backups', import_id + '.json')
            with open(path, encoding='utf-8') as handle:
                state = json.load(handle)['previous']
        return state
    except FileNotFoundError as exc:
        if exc.filename != former_path:
            current_app.logger.warning('Архив исходной мастерской недоступен. Использую демонстрационные карточки.')
    except (ValueError, KeyError, TypeError):
        current_app.logger.warning('Архив исходной мастерской повреждён. Использую демонстрационные карточки.')
    return empty_state()


def load_state():
    path = shop_file()
    if not os.path.exists(path):
        if rehearsal.enabled():
            try:
                state = rehearsal.initialize()
            except Exception:
                current_app.logger.exception('Не удалось создать снимок реестра')
                abort(503, 'Снимок реестра недоступен. Проверьте лист «Велосипеды».')
            save_state(state, sync=False)
            return state
        state = standalone_pilot_state(os.path.dirname(path)) if current_app.config.get('SHOP_PILOT') else empty_state()
        save_state(state, sync=False)
        return state
    with open(path, encoding='utf-8') as handle:
        return json.load(handle)


@contextmanager
def shop_lock():
    with open(shop_file() + '.lock', 'a', encoding='utf-8') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save_state(state, sync=True):
    path = shop_file()
    if rehearsal.enabled():
        rehearsal.project(state)
    temp = path + '.tmp'
    with open(temp, 'w', encoding='utf-8') as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    if sync and not current_app.config.get('SHOP_PILOT'):
        try:
            mirror_to_sheet(state)
        except Exception as exc:
            logging.getLogger(__name__).warning('Цех не записал таблицу: %s', exc)


def find_bike(state, sn):
    for bike in state.get('bikes') or []:
        if bike.get('sn') == sn:
            return bike
    return None


def shop_status(bike):
    return 'НА ДОРАБОТКУ' if bike.get('rework_pending') else bike.get('status') or ''


def add_event(state, bike, new_status, who, comment='', parts=''):
    if not bike.get('repair_id'):
        bike['repair_id'] = secrets.token_hex(12)
    bike['revision'] = bike.get('revision', 0) + 1
    state.setdefault('history', []).append({
        'timestamp': datetime.now(MSK).isoformat(),
        'repair_id': bike['repair_id'],
        'attempt': bike.get('attempt', 0),
        'master': bike.get('master') or '',
        'master_id': bike.get('master_id') or '',
        'actor_id': session.get('account_id') or session.get('master_login') or '',
        'time': now_text(),
        'sn': bike.get('sn') or '',
        'old': shop_status(bike),
        'new': new_status,
        'who': who,
        'comment': comment,
        'parts': parts,
    })
    item=state['history'][-1]
    item['uid']=secrets.token_hex(16)
    if request.endpoint in ('shop.finish','shop.wait_parts'):
        item['receipt']=request.form.get('receipt','')[:64]
    item['tabs']=['Ремонты']+{'НА ПРОВЕРКУ':['Работы','Запчасти'],'ОЖИДАЕТ ЗАПЧАСТИ':['Ожидание деталей'],
        'НА ДОРАБОТКУ':['Проверки','Доработки'],'СВОБОДЕН':['Проверки']}.get(new_status,[])
    bike['status'] = new_status
    bike['updated'] = now_text()
    if comment:
        bike['info'] = comment


def mirror_to_sheet(state):
    from app import get_gspread_client
    book = get_gspread_client().open_by_key(SHOP_BOOK_ID)
    existing = {item.title: item for item in book.worksheets()}
    for title, header in HEADERS.items():
        sheet = existing.get(title)
        if sheet is None:
            sheet = book.add_worksheet(title, rows=200, cols=len(header) + 2)
        if title == 'Велосипеды':
            rows = [header]
            for bike in state.get('bikes') or []:
                rows.append([
                    bike.get('sn') or '', bike.get('iot') or '', bike.get('gos') or '',
                    bike.get('kind') or '', bike.get('status') or '', bike.get('reason') or '',
                    bike.get('info') or '', bike.get('master') or '', bike.get('checker') or '',
                    bike.get('updated') or '',
                ])
        elif title == 'История':
            rows = [header]
            for item in state.get('history') or []:
                rows.append([
                    item.get('time') or '', item.get('sn') or '', item.get('old') or '',
                    item.get('new') or '', item.get('who') or '', item.get('comment') or '',
                    item.get('parts') or '', item.get('repair_id') or '', item.get('attempt') or '',
                    item.get('master') or '', item.get('actor_id') or '', item.get('master_id') or '',
                ])
        elif title == 'Запчасти':
            rows = [header] + [[name, ''] for name in workshop_parts() if name not in NON_STOCK_PARTS]
        else:
            rows = [header]
            for item in state.get('uses') or []:
                rows.append([
                    item.get('time') or '', item.get('sn') or '', item.get('who') or '',
                    item.get('part') or '', item.get('qty') or '1',
                    item.get('repair_id') or '', item.get('attempt') or '',
                ])
        sheet.clear()
        sheet.update(values=rows, range_name='A1', value_input_option='USER_ENTERED')


def owns_bike(bike):
    if bike.get('master_id'):
        return bike['master_id'] == (session.get('account_id') or session.get('master_login'))
    return bike.get('master') == session.get('master_name')


@shop_bp.before_request
def check_access():
    role = session.get('role')
    if not session.get('authenticated') or role not in REVIEWERS | {'shop'}:
        return redirect(url_for('login_page'))
    if request.endpoint=='shop.disposal' and (request.content_length or 0)>5*1024*1024+65536:abort(413)
    if request.method == 'POST':
        token = session.get('shop_csrf') or ''
        if not token or not secrets.compare_digest(token.encode(), request.form.get('csrf', '').encode()):
            abort(403)


def workshop_parts():
    return list(dict.fromkeys(current_app.config.get('WORKSHOP_PARTS', []) + PARTS))


def consumption(state, month):
    from collections import Counter
    counts = Counter()
    for row in state.get('uses', []):
        if row.get('part') in NON_STOCK_PARTS:
            continue
        stamp = str(row.get('time', ''))
        if stamp[3:10] == month[5:] + '.' + month[:4] or stamp.startswith(month + '-'):
            counts[row['part']] += row['qty']
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))


def record_only():
    return current_app.config.get('SHOP_PILOT') or current_app.config.get('SHOP_RECORD_ONLY', True)


def monthly_stats(state):
    month=datetime.now(MSK).strftime('%Y-%m')
    people=statistics(state,month)
    login=session.get('account_id') or session['master_login']
    keys=('approved','reworks','accepted','pending','excluded')
    totals={k:sum(p[k] for p in people.values()) for k in keys}
    totals['plan']=state.get('plans',{}).get(month,240)
    personal=people.get(login,{k:0 for k in keys})
    if session['role'] in REPAIRERS and login not in people:
        personal=people[login]
        personal['name']=session.get('display_name') or session['master_name']
    if people:
        try:shifts=current_app.config['SHOP_SHIFTS']()
        except Exception:shifts={}
        for key,p in people.items():
            name=p['name'].strip().casefold().replace('ё','е')
            aliases={'сева':'орищенко всеволод','дмитрий т.':'толстых дмитрий','андрей с.':'соловьев андрей','андрей б.':'бурдаков андрей','егор':'шестаков егор'}
            p['shifts']=shifts.get(name,shifts.get(aliases.get(name)))
            p['returns']={d:0 for d in (7,14,30)}
            p['departures']=0
            latest={}
            for e in state['history']:
                sn=e.get('sn')
                if e['new']=='СВОБОДЕН':latest[sn]=e
                if e['new']=='НА ДС':
                    prev=latest.get(sn)
                    if prev and (prev.get('master_id') or prev.get('master'))==key and e['timestamp'].startswith(month):
                        p['departures']+=1
                        latest[sn]=dict(e,returned_from=True)
                    else:latest.pop(sn,None)
                if e['new']=='ВОЗВРАТ':
                    prev=latest.pop(sn,None)
                    if prev and prev.get('returned_from'):
                        elapsed=datetime.fromisoformat(e['timestamp'])-datetime.fromisoformat(prev['timestamp'])
                        for d in p['returns']:
                            if timedelta(0)<=elapsed<=timedelta(days=d):p['returns'][d]+=1
    return totals,personal,list(people.values())


def ready_parts(state):
    waiting = [b for b in state['bikes'] if shop_status(b)=='ОЖИДАЕТ ЗАПЧАСТИ']
    if not waiting:
        return set()
    def key(name):
        return ' '.join(name.casefold().replace('ё','е').split())
    # Allocate each received unit once, including earlier requests already completed.
    requests = [e for e in state['history'] if e.get('needed') and e.get('uid')]
    covered = set()
    try:
        aliases=current_app.config.get('SHOP_ALIASES',dict)()
        orders = sorted((o for o in current_app.config['SHOP_ORDERS']()
                         if o.get('status')=='Пришло' and o.get('received_at')),
                        key=lambda o:o['received_at'])
        for order in orders:
            for item in order['workshop_receipt']:
                alias=aliases.get(json.dumps([order.get('supplier_id'),item['article']],ensure_ascii=False),'')
                qty = int(item['qty'])
                for event in requests:
                    if qty<=0:break
                    if (event['uid'] not in covered and event['timestamp']<=order['received_at']
                            and key(event['needed']) in (key(item['name']), key(item['article']),key(alias))):
                        covered.add(event['uid'])
                        qty -= 1
    except (OSError,ValueError,TypeError,KeyError):
        current_app.logger.warning('Цех: не удалось сверить приход деталей')
        covered.clear()
    return {b['sn'] for b in waiting if b.get('parts_override',b.get('wait_id') in covered)}


@shop_bp.post('/shop/parts-ready')
def parts_ready():
    if session['role'] not in REVIEWERS:abort(403)
    with shop_lock():
        state=load_state()
        bike=submitted_bike(state,('ОЖИДАЕТ ЗАПЧАСТИ',))
        if bike:
            ready=request.form.get('ready')
            if ready not in ('0','1'):abort(400)
            bike['parts_override']=ready=='1'
            bike['revision']=bike.get('revision',0)+1
            audit(state,bike,'Ожидание деталей','Запчасти получены' if ready=='1' else 'Ещё ждём детали')
            save_state(state)
    return redirect('/shop?view=parts')


@shop_bp.route('/shop')
def home():
    with shop_lock():
        state = load_state()
    can_review = session.get('role') in REVIEWERS
    can_repair = session.get('role') in REPAIRERS
    supervisor = session['role'] == 'shop_admin'
    ready = ready_parts(state)
    view = request.args.get('view') or ('today' if supervisor else 'review' if can_review else 'queue')
    if view in ('movement','cases') and session['role'] != 'admin':
        abort(403)
    if view == 'today' and not can_review:
        abort(403)
    csrf = session.get('shop_csrf')
    if not csrf:
        csrf = secrets.token_urlsafe(32)
        session['shop_csrf'] = csrf
    query = (request.args.get('q') or '').strip()
    bikes = []
    counts = {}
    mine=0
    for bike in state.get('bikes') or []:
        status = shop_status(bike)
        owned = status not in AVAILABLE and owns_bike(bike)
        if owned and status=='РЕМОНТ':mine+=1
        shared = view=='parts' and status=='ОЖИДАЕТ ЗАПЧАСТИ'
        if not can_review and not shared and status not in AVAILABLE and (not owned or status in ('СВОБОДЕН','НА ДС')):
            continue
        counts[status] = counts.get(status, 0) + 1
        if view == 'today' or (view == 'waiting' and status != 'ОЖИДАЕТ РЕМОНТА'):
            continue
        if not can_review and view=='queue' and not query and status not in AVAILABLE:continue
        if not can_review and view=='mine' and status not in ('РЕМОНТ','НА УТИЛИЗАЦИЮ','НА ПРОВЕРКУ'):continue
        if view=='iot' and (not can_review or not bike.get('iot_request')):continue
        if can_review and view == 'review' and status != 'НА ПРОВЕРКУ':
            continue
        if view in ('mine','parts','redo','active') and not {
            'mine':owned, 'parts':status=='ОЖИДАЕТ ЗАПЧАСТИ','redo':status=='НА ДОРАБОТКУ',
            'active':status=='РЕМОНТ'}[view]:continue
        if view=='movement' and status not in ('СВОБОДЕН','НА ДС'):continue
        if status in ('СВОБОДЕН','НА ДС','УТИЛИЗАЦИЯ') and not query and view!='movement':
            continue
        blob = ' '.join(str(bike.get(key) or '') for key in ('sn', 'gos', 'iot', 'kind'))
        if query.casefold() in blob.casefold():
            bikes.append({**bike, 'status': status, 'owned': owned, 'ready':bike['sn'] in ready})
    order = {status: index for index, status in enumerate(STATUSES)}
    if view=='mine':order['РЕМОНТ']=-1
    bikes.sort(key=lambda bike: (not bike['ready'],order.get(bike.get('status'), 9), bike.get('sn') or ''))
    history = {}
    for item in state.get('history') or []:
        history.setdefault(item.get('sn') or '', []).append(item)
    totals, personal, reworks = monthly_stats(state) if view == 'history' else ({}, {}, [])
    cases=list(state.get('cases',{}).values()) if session['role']=='admin' else []
    now=datetime.now(MSK)
    daily = None
    if view == 'today':
        day = now.date().isoformat()
        month = day[:7]
        today = statistics(state, day)
        daily = dict(date=now.strftime('%d.%m.%Y'),
            approved=sum(p['approved'] for p in today.values()),
            pending=sum(p['pending'] for p in today.values()),
            returned=sum(e['new']=='НА ДОРАБОТКУ' and e['timestamp'].startswith(day)
                         for e in state['history']),
            month=sum(p['approved'] for p in statistics(state, month).values()),
            plan=state.get('plans',{}).get(month,240))
    for b in bikes:
        if b.get('intake') and b['status'] not in ('СВОБОДЕН','НА ДС'):
            b['hours']=int((now-datetime.fromisoformat(b['intake'])).total_seconds()//3600)
    if totals:
        import calendar
        totals['forecast']=round(totals['approved']*calendar.monthrange(now.year,now.month)[1]/now.day)
    actor=session.get('account_id') or session['master_login']
    orders=[o for o in state.get('supplies',{}).values() if session['role']=='admin' or o['actor']==actor]
    return render_template('shop.html',daily=daily,orders=orders,order_id=secrets.token_hex(16),
                           ready_count=len(ready),conflicts=state.get('return_conflicts',{}),
                           iot_count=sum(bool(b.get('iot_request')) for b in state['bikes']),mine=mine,snapshot=state.get('registry_snapshot'),cases=cases, pending=sum(not c.get('decision') for c in cases),
                           backup_day=state.get('backup_day'),sync_error=state.get('sync_error'),unsynced=len(pending_events(state)),
                           account=session.get('account_id') or session['master_login'],
                           month=datetime.now(MSK).strftime('%Y-%m'), bikes=bikes, counts=counts, history=history, parts=workshop_parts(),
                           role=session['role'], name=session.get('display_name') or session['master_name'], query=query, view=view,
                           csrf=csrf, can_review=can_review, can_repair=can_repair,
                           totals=totals, personal=personal, reworks=reworks if can_review else [],
                           pilot=current_app.config.get('SHOP_PILOT'),
                           usage=consumption(state, now.strftime('%Y-%m')) if can_review and view=='history' else [],
                           record_only=record_only(),
                           articles=current_app.config['WORKSHOP_STOCK'](False) if can_repair and not record_only() else [],
                           non_stock=sorted(NON_STOCK_PARTS))


def submitted_bike(state, statuses):
    bike = find_bike(state, (request.form.get('sn') or '').strip())
    if not bike or str(bike.get('revision', 0)) != request.form.get('revision') or shop_status(bike) not in statuses:
        flash('Карточка уже изменилась. Показаны актуальные данные.')
        return None
    return bike


@shop_bp.route('/shop/take', methods=['POST'])
def take():
    if session.get('role') not in REPAIRERS:
        abort(403)
    name = session.get('display_name') or session['master_name']
    with shop_lock():
        state = load_state()
        bike = submitted_bike(state, AVAILABLE+('ОЖИДАЕТ ЗАПЧАСТИ',))
        if bike:
            if shop_status(bike)=='ОЖИДАЕТ ЗАПЧАСТИ':
                if bike['sn'] not in ready_parts(state) or not owns_bike(bike):abort(409)
            if busy_bike(state):
                flash('Сначала завершите текущий ремонт или отметьте ожидание запчастей.')
                return redirect('/shop?view=mine')
            bike['taken_from']=shop_status(bike)
            bike.setdefault('intake',datetime.now(MSK).isoformat())
            bike['master'] = name
            bike['master_id'] = session.get('account_id') or session['master_login']
            add_event(state, bike, 'РЕМОНТ', name)
            bike.pop('rework_pending', None)
            save_state(state)
    return redirect(url_for('shop.home', view='mine') if bike else url_for('shop.home',view='queue'))


@shop_bp.route('/shop/finish', methods=['POST'])
def finish():
    if session.get('role') not in REPAIRERS:
        abort(403)
    name = session.get('display_name') or session['master_name']
    comment = (request.form.get('comment') or '').strip()
    try:
        quantities = {part: int(request.form.get('part_' + part) or 0) for part in workshop_parts()}
    except ValueError:
        quantities = {}
    chosen = {part: qty for part, qty in quantities.items() if qty}
    no_parts = request.form.get('no_parts') == '1'
    if (not quantities or not comment or len(comment)>4000 or any(not 0 <= qty <= 1000 for qty in quantities.values())
            or bool(chosen) == no_parts):
        flash('Укажите результат ремонта и количество деталей либо отметьте «Без запчастей».')
        return redirect(url_for('shop.home', view='queue'))
    from contextlib import nullcontext
    with shop_lock(), (nullcontext() if record_only() else current_app.config['WORKSHOP_STOCK_LOCK']()):
        state = load_state()
        bike = submitted_bike(state, ('РЕМОНТ', 'ОЖИДАЕТ ЗАПЧАСТИ'))
        if bike:
            if not owns_bike(bike):
                abort(403)
            with_iot=any(normalize(part) in ('IOT','ИОТ') for part in chosen)
            if not with_iot and not bike.get('iot_request'):
                bike.pop('iot_rejected_for',None)
            if with_iot and not bike.get('iot_request') and bike.get('iot_approved_for')!=bike['repair_id']:
                error=ask_iot(state,bike,request.form.get('iot',''),request.form.get('iot_reason',''))
                if error:
                    if request.form.get('receipt'):return {'error':error},422
                    flash(error)
                    return redirect('/shop?view=mine')
            chosen_articles = {}
            totals = {}
            available = {} if record_only() else {row['key']: row['qty'] for row in current_app.config['WORKSHOP_STOCK'](False)}
            for part, qty in chosen.items():
                if part in NON_STOCK_PARTS:
                    continue
                key = request.form.get('article_' + part)
                if record_only():
                    continue
                totals[key] = totals.get(key, 0) + qty
                if key not in available or totals[key] > available[key]:
                    flash('Выберите артикул с достаточным остатком для «' + part + '».')
                    return redirect(url_for('shop.home', view='queue'))
                chosen_articles[part] = key
            bike['master_id'] = session.get('account_id') or session['master_login']
            bike['attempt'] = bike.get('attempt', 0) + 1
            parts_text = ', '.join(
                f'{part} × {qty}' + (' (без списания)' if part in NON_STOCK_PARTS else '')
                for part, qty in chosen.items()
            ) or 'Без запчастей'
            try:
                estimates=current_app.config.get('SHOP_ESTIMATES',dict)()
                aliases=current_app.config.get('SHOP_ALIASES',dict)()
            except Exception:
                current_app.logger.warning('Оценка деталей недоступна')
                estimates={}
                aliases={}
            bike.pop('needed_parts', None)
            add_event(state, bike, 'НА ПРОВЕРКУ', name, comment, parts_text)
            for part, qty in chosen.items():
                if part in NON_STOCK_PARTS:
                    continue
                matches=[k for k,v in aliases.items() if v==part]
                state.setdefault('uses', []).append({
                    'reference_article': matches[0] if len(matches)==1 else None,
                    'time': now_text(), 'sn': bike['sn'], 'who': name, 'part': part, 'qty': qty, 'article_key': chosen_articles.get(part),
                    'repair_id': bike['repair_id'], 'attempt': bike['attempt'],
                    'estimate_price': estimates.get(part), 'record_only': bool(record_only()), 'master_id': bike['master_id'],
                })
            save_state(state)
    return redirect(url_for('shop.home', view='queue'))


@shop_bp.route('/shop/wait-parts', methods=['POST'])
def wait_parts():
    if session.get('role') not in REPAIRERS:
        abort(403)
    needed = (request.form.get('needed_parts') or '').strip()
    if not needed or len(needed) > 500:
        flash('Укажите нужные запчасти, до 500 символов.')
        return redirect(url_for('shop.home', view='queue'))
    with shop_lock():
        state = load_state()
        bike = submitted_bike(state, ('РЕМОНТ',))
        if bike:
            if not owns_bike(bike):
                abort(403)
            bike['needed_parts'] = needed
            add_event(state, bike, 'ОЖИДАЕТ ЗАПЧАСТИ', session['master_name'],
                      'Ждёт запчасть: ' + needed)
            bike.pop('parts_override',None)
            bike['wait_id']=state['history'][-1]['uid']
            state['history'][-1]['needed']=needed
            save_state(state)
    return redirect(url_for('shop.home', view='queue'))


def review(new_status, comment):
    if session.get('role') not in REVIEWERS:
        abort(403)
    if not comment or len(comment)>1000:
        flash('Укажите, что нужно исправить.')
        return redirect(url_for('shop.home'))
    name = session.get('display_name') or session['master_name']
    with shop_lock():
        state = load_state()
        bike = submitted_bike(state, ('НА ПРОВЕРКУ',))
        if bike:
            if owns_bike(bike):
                flash('Свой ремонт должен проверить другой сотрудник.')
                return redirect(url_for('shop.home'))
            if bike.get('iot_request'):
                flash('Сначала решите вопрос с IoT.')
                return redirect(url_for('shop.home'))
            if new_status=='СВОБОДЕН' and bike.get('iot_rejected_for')==bike.get('repair_id') and bike.get('repair_id'):
                flash('Запрос IoT отклонён. Нужен исправленный запрос или доработка.')
                return redirect(url_for('shop.home'))
            if new_status=='СВОБОДЕН':
                grade=request.form.get('grade')
                if grade not in ('1','2','3'):abort(400)
                comment='Принято · класс '+grade
                bike['grade']=grade
                cycle=classify(state['history'],bike['sn'],datetime.fromisoformat(bike.get('intake') or datetime.now(MSK).isoformat()))
                if cycle:
                    previous,reason,out,back=cycle
                    rid=bike['repair_id']
                    state.setdefault('cases',{})[rid]=dict(id=rid,sn=bike['sn'],master=bike.get('master'),
                        previous=previous,reason=reason,out=out,back=back,work=bike.get('info'),
                        decision='Новая поломка' if reason=='Новый цикл' else '')
                    audit(state,bike,'Повторы',reason)
            bike['checker'] = name
            add_event(state, bike, new_status, name, comment)
            if new_status == 'НА ДОРАБОТКУ':
                bike['status'] = 'РЕМОНТ'
                bike['rework_pending'] = True
                bike['master'] = ''
                bike.pop('master_id', None)
            save_state(state)
    return redirect(url_for('shop.home'))


@shop_bp.route('/shop/approve', methods=['POST'])
def approve():
    return review('СВОБОДЕН', 'Принято')


@shop_bp.route('/shop/rework', methods=['POST'])
def rework():
    return review('НА ДОРАБОТКУ', (request.form.get('comment') or '').strip())

def audit(state,bike,tab,comment,action=None,**extra):
    item=dict(uid=secrets.token_hex(16),tabs=[tab],timestamp=datetime.now(MSK).isoformat(),
        time=now_text(),sn=bike.get('sn',''),repair_id=bike.get('repair_id',''),new=action or tab,
        who=session.get('display_name') or session['master_name'],actor_id=session.get('account_id') or session['master_login'],
        master=bike.get('master',''),master_id=bike.get('master_id',''),comment=comment,**extra)
    state['history'].append(item)
    return item


def pending_events(state):
    return [e for e in state['history'] if e.get('uid') and not e.get('sent')]


def sync_once():
    if rehearsal.enabled():return
    path=shop_file()
    from management import disposal_path
    if not current_app.config.get('SHOP_PILOT'):return
    if not os.path.exists(path) and not disposal_path().exists():return
    with open(path+'.sync','a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        with shop_lock():
            state=load_state()
            n=len(state['history'])
            collect_disposals(state)
            if n!=len(state['history']):save_state(state,sync=False)
            batch=pending_events(state)[:80]
            day=datetime.now(MSK).date().isoformat()
            backup=bool(state['history'] and state.get('backup_day')!=day and not batch)
            if backup:batch=backup_rows(state,day)
        if not batch:return
        failure=''
        try:
            publish(current_app.config['SHOP_CLIENT']().open_by_key(BOOK),batch)
        except Exception as exc:
            failure=type(exc).__name__
            current_app.logger.warning('Цех: отложена запись %s',failure)
        with shop_lock():
            state=load_state()
            if not failure:
                if backup:state['backup_day']=day
                ids={e['uid'] for e in batch}
                for e in pending_events(state):
                    if e['uid'] in ids:e['sent']=True
            elif not state.get('sync_error'):
                state['history'].append(dict(uid=secrets.token_hex(16),tabs=['Синхронизация'],new='Ошибка',
                    timestamp=datetime.now(MSK).isoformat(),time=now_text(),who='Система',comment=failure))
            state['sync_error']=failure
            save_state(state,sync=False)


_worker_lock=threading.Lock()

def start_sync(app):
    if not _worker_lock.acquire(False):return
    def run():
        with app.app_context():
            seeded=False
            while True:
                if rehearsal.enabled():
                    try:rehearsal.sync_returns()
                    except Exception:app.logger.exception('Цех: приём проведённых замен')
                    time.sleep(30)
                    continue
                if not seeded:
                    try:
                        seed_pilot()
                        seeded=True
                    except Exception:app.logger.exception('Цех: загрузка тестового реестра')
                try:rehearsal.sync_returns()
                except Exception:app.logger.exception('Цех: приём проведённых замен')
                try:sync_once()
                except Exception:app.logger.exception('Цех: очередь')
                time.sleep(30)
    threading.Thread(target=run,daemon=True).start()


def normalize(value):
    return value.strip().upper().replace(' ','').replace('-','')


@shop_bp.post('/shop/manage')
def manage():
    action=request.form.get('action')
    role=session['role']
    allowed={'admin':{'plan','decide','dispatch','intake','iot','accept','reject'},
             'shop_admin':{'intake','iot','accept','reject'},'shop':{'iot'}}
    if action not in allowed.get(role,set()) or not current_app.config.get('SHOP_PILOT'):abort(403)
    value=request.form.get('value','').strip()
    note=request.form.get('note','').strip()
    if len(note)>1000 or len(value)>80:abort(400)
    view='cases' if action=='decide' else 'history' if action=='plan' else 'queue'
    go=redirect(url_for('shop.home',view=view))
    rows=[]
    source=request.form.get('source','') if action=='intake' else ''
    if source and role!='admin':abort(403)
    if action in ('intake','accept'):
        try:
            from management import REGISTRY_HEADERS
            registry=[REGISTRY_HEADERS] if rehearsal.enabled() else current_app.config['SHOP_REGISTRY']()
            if tuple(registry[0][:12])!=REGISTRY_HEADERS:raise ValueError()
            rows=[list(r) for r in registry[1:]]
            if source:
                log=current_app.config['SHOP_CLIENT']().open_by_key('1s_hXPSWueMAo3W1pgLCG0eHhYKoW0uoIZ6CGWFf55VU').get_worksheet_by_id(1675856370).get('A:I')
                n,entry=next((i,r) for i,r in reversed(list(enumerate(log,1))) if len(r)>8 and r[6]=='Дарк' and normalize(r[5])==normalize(value))
                if str(n)!=source or entry[8].strip().lower()!='склад' or not entry[7].strip().isdigit():
                    flash('Возврат изменился. Обновите список.')
                    return go
                note='ДС '+entry[7]+' · '+entry[2]+' · '+note
        except Exception:
            flash('Реестр недоступен. Изменения не внесены.')
            return go
    with shop_lock():
        state=load_state()
        if rehearsal.enabled() and action in ('intake','accept'):
            rows=list(state['register'].values())
        if action=='plan':
            if not re.fullmatch('[1-9][0-9]{0,4}',value):abort(400)
            month=datetime.now(MSK).strftime('%Y-%m')
            if request.form.get('month')!=month:abort(409)
            plans=state.setdefault('plans',{})
            audit(state,{},'План',f'{month} · {plans.get(month,240)} → {value}')
            plans[month]=int(value)
        elif action=='decide':
            case=state.get('cases',{}).get(request.form.get('id'))
            if not case or not note or value not in ('Новая поломка','Дубль','Некачественный ремонт'):abort(400)
            if str(case.get('version',0))!=request.form.get('version'):abort(409)
            event=audit(state,dict(sn=case['sn'],repair_id=case['id'],master=case['master']),'Повторы',
                        (case.get('decision') or 'На сверке')+' → '+value+' · '+note)
            if value=='Некачественный ремонт':
                event['tabs'].append('Доработки')
                event['master']=case['previous']['master']
                event['master_id']=case['previous'].get('master_id')
            case.update(decision=value,note=note,reviewer=event['who'],version=case.get('version',0)+1)
        elif action=='intake':
            if source and any(e.get('source')==source for e in state['history']):
                flash('Этот возврат уже принят.')
                return go
            for b in state['bikes']:
                if b.get('iot_confirmed'):
                    for r in rows:
                        if len(r)>=3 and r[0]==b['sn']:r[2]=b['iot']
            found=[r for r in rows if len(r)>=6 and normalize(value) and normalize(value) in (normalize(r[0]),normalize(r[2]))]
            if len(found)!=1 or found[0][5].strip().lower()!='активный' or (len(found[0])>8 and found[0][8]=='УТИЛИЗАЦИЯ') or not note:
                flash('Нужны одна активная рама или IoT и причина поступления.')
                return go
            sn,gos,iot,kind,company=found[0][:5]
            if rehearsal.enabled() and sn in state['blocked']:
                flash('Сначала сверьте исходный статус ремонта в реестре.')
                return go
            from management import disposal_path,load_object
            if any(d['sn']==sn and d['state']!='rejected' for d in load_object(disposal_path()).values()):
                flash('Утилизация на рассмотрении или уже подтверждена.')
                return go
            bike=find_bike(state,sn)
            if bike and shop_status(bike) not in ('СВОБОДЕН','НА ДС'):
                flash('Ремонт уже открыт.')
                return go
            if not bike:
                bike={'sn':sn,'gos':gos.upper(),'iot':iot,'kind':kind,'company':company}
                state['bikes'].append(bike)
            if source and bike.get('ds') and entry[7]!=bike['ds']:
                flash('ДС возврата не совпадает с тестовым выездом. Нужна сверка.')
                return go
            if bike.get('ds'):
                audit(state,bike,'Перемещения','ДС '+bike['ds']+' → склад','ВОЗВРАТ',ds=bike.pop('ds'))
            if bike.get('status')=='СВОБОДЕН' and str(bike.get('revision'))!=request.form.get('reopen'):
                flash('Велосипед свободен. Для повторного ремонта откройте «Перемещения» и подтвердите приём без выезда.')
                return go
            bike.update(repair_id=secrets.token_hex(12),attempt=0,master='',master_id='',checker='',
                        intake=datetime.now(MSK).isoformat(),reason=note)
            add_event(state,bike,'ОЖИДАЕТ РЕМОНТА',session['master_name'],note)
            if source:
                state['history'][-1]['source']=source
                state['history'][-1]['tabs'].append('Перемещения')
        else:
            bike=submitted_bike(state,('СВОБОДЕН',) if action=='dispatch' else ('РЕМОНТ','ОЖИДАЕТ ЗАПЧАСТИ','НА ПРОВЕРКУ'))
            if not bike:return go
            if action=='dispatch':
                if not re.fullmatch('[1-9][0-9]{2,6}',value):abort(400)
                bike.update(ds=value,status='НА ДС')
                audit(state,bike,'Перемещения','Склад → ДС '+value,'НА ДС',ds=value)
            else:
                if action=='iot' and (not owns_bike(bike) or bike.get('iot_request') or
                                      (bike['status']=='НА ПРОВЕРКУ' and not bike.get('iot_rejected_for'))):abort(403)
                if action!='iot' and not bike.get('iot_request'):abort(409)
                if action!='iot' and bike.get('iot_author')==session['master_login']:abort(403)
                if action=='iot':
                    error=ask_iot(state,bike,value,note)
                    if error:flash(error)
                    else:
                        bike['revision']=bike.get('revision',0)+1
                        save_state(state)
                        flash('Запрос на замену IoT отправлен администрации.')
                    return redirect(url_for('shop.home',view='mine',q=bike['sn']))
                proposed=bike['iot_request']
                if action!='reject' and (not re.fullmatch('[0-9]{2}-[0-9]{4}',proposed) or
                    any(len(r)>2 and normalize(r[2])==normalize(proposed) for r in rows) or
                    any(proposed in (b.get('iot'),b.get('iot_request')) for b in state['bikes'] if b is not bike)):
                    flash('IoT занят или имеет неверный формат. Пример 25-0123.')
                    return go
                label={'iot':'Запрос','accept':'Подтверждено','reject':'Отклонено'}[action]
                audit(state,bike,'Замены IoT',f"{label} · {bike.get('iot','—')} → {proposed}")
                if action=='accept':
                    bike.update(iot=proposed,iot_confirmed=True,iot_approved_for=bike['repair_id'])
                    bike.pop('iot_rejected_for',None)
                else:
                    bike['iot_rejected_for']=bike['repair_id']
                bike.pop('iot_request')
            bike['revision']=bike.get('revision',0)+1
        save_state(state)
        flash('Сохранено в тестовой мастерской.')
    return go

def needs():
    # Purchases must remain available even if the pilot snapshot is unavailable.
    # save_state replaces the snapshot atomically, so this reader need not wait.
    try:
        with open(shop_file(pilot=True), encoding='utf-8') as stream:
            state=json.load(stream)
            return [b for b in state['bikes'] if shop_status(b)=='ОЖИДАЕТ ЗАПЧАСТИ']+[
                dict(master=o['master'],sn='Расходники',needed_parts=o['note']) for o in state.get('supplies',{}).values()
                if o['status'] in ('Новая','Заказано')]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        current_app.logger.warning('Цех: тестовые заявки на детали недоступны')
        return []


def collect_disposals(state):
    from management import disposal_path,load_object
    known={e.get('uid') for e in state['history']}
    for item in load_object(disposal_path()).values():
        for key,label,actor in [('created','Заявка на утилизацию','author'),('decided',item['state'],'reviewer')]:
            uid='disposal-'+item['id']+'-'+key
            if uid in known or not item.get(key):continue
            state['history'].append(dict(uid=uid,tabs=['Утилизация'],sn=item['sn'],new=label,
                timestamp=item[key],time=datetime.fromisoformat(item[key]).strftime('%d.%m.%Y %H:%M'),
                who=item[actor],actor_id=item[actor+'_login'],comment=item['reason']+' '+(item.get('decision_comment','') if key=='decided' else '')))


@shop_bp.get('/shop/source')
def source():
    if session.get('role')!='admin':abort(403)
    sn=request.args.get('sn','').strip().upper()
    if not sn:abort(400)
    events=[]
    try:
        g=current_app.config['SHOP_CLIENT']()
        jobs=g.open_by_key('1BoZ7GFmL2q56bjqt1CFVV_PeqnKVaeb3anTJkf0s6xA').get_worksheet_by_id(1699256337).get('A:I')
        moves=g.open_by_key('1s_hXPSWueMAo3W1pgLCG0eHhYKoW0uoIZ6CGWFf55VU').get_worksheet_by_id(1675856370).get('A:I')
        for n,r in enumerate(jobs,1):
            if len(r)>8 and r[1].strip().upper()==sn:
                events.append((r[0],r[8],r[5],r[6],n))
        for n,r in enumerate(moves,1):
            if len(r)>8 and r[5].strip().upper()==sn and r[6]=='Дарк':
                date=r[2].strip()
                if re.fullmatch(r'\d{1,2}\.\d{1,2}',date):date+='.'+r[0][-4:]
                events.append((date,'Перемещение',r[3],r[7]+' → '+r[8],n))
    except Exception:
        flash('Не удалось загрузить оба рабочих журнала. Повторите позже.')
        return redirect(url_for('shop.home',view='queue',q=sn))
    def order(row):
        for fmt in ('%d.%m.%Y %H:%M:%S','%d.%m.%Y %H:%M','%d.%m.%Y'):
            try:return datetime.strptime(row[0],fmt)
            except ValueError:pass
        return datetime.min
    return render_template('shop_source.html',sn=sn,events=sorted(events,key=order,reverse=True))

@shop_bp.get('/shop/receipt/<key>')
def receipt(key):
    actor=session.get('account_id') or session['master_login']
    with shop_lock():
        return {'received':any(e.get('receipt')==key and e.get('actor_id')==actor
                               for e in load_state()['history'])}

@shop_bp.get('/shop/arrivals')
def arrivals():
    if session.get('role')!='admin':abort(403)
    session.setdefault('shop_csrf',secrets.token_urlsafe(32))
    try:
        moves=current_app.config['SHOP_CLIENT']().open_by_key('1s_hXPSWueMAo3W1pgLCG0eHhYKoW0uoIZ6CGWFf55VU').get_worksheet_by_id(1675856370).get('A:I')
        latest={}
        for i,row in enumerate(moves,1):
            if len(row)>8 and row[6]=='Дарк' and row[5].strip():
                latest[normalize(row[5])]=(i,row)
        with shop_lock():state=load_state()
        existing={normalize(b['sn']) for b in state['bikes'] if shop_status(b)!='НА ДС'}
        seen={e.get('source') for e in state['history']}
        matches=[(i,r) for k,(i,r) in latest.items() if k not in existing and r[8].strip().lower()=='склад'
                 and r[7].strip().isdigit() and str(i) not in seen]
    except Exception:
        flash('Не удалось получить журнал перемещений.')
        return redirect(url_for('shop.home',view='queue'))
    return render_template('shop_arrivals.html',rows=sorted(matches,reverse=True)[:50],csrf=session['shop_csrf'])

def import_snapshot(state,rows):
    if state.get('registry_snapshot'):return
    if not rows or rows[0][12:16]!=['Причина вывоза','Мастер ремонта','Выполненные работы','Дата изменения']:
        raise ValueError('Не найдены поля тестового реестра')
    seen=set()
    additions=[]
    for row in rows[1:]:
        if not row or not row[0]:continue
        sn,gos,iot,kind,company,account,location,ds,status,_,_,_,reason,master,work,changed=(row+['']*16)[:16]
        key=sn.strip().upper()
        if key in seen:raise ValueError('Повтор номера рамы')
        seen.add(key)
        if account!='Активный' or location!='Свободен' or status not in STATUSES:continue
        if find_bike(state,sn):continue
        additions.append(dict(sn=sn,gos=gos,iot=iot,kind=kind,company=company,status=status,reason=reason,
            master=master,info=work,updated=changed,attempt=int(status=='НА ПРОВЕРКУ'),
            repair_id=secrets.token_hex(12),snapshot=True))
    if not additions:raise ValueError('Пустой снимок')
    state['bikes']=[b for b in state['bikes'] if b['sn'] not in ('TEST-001','TEST-002') or b.get('revision')]
    state['bikes'].extend(additions)
    state['registry_snapshot']=now_text()


def seed_pilot():
    if rehearsal.enabled():return
    if not current_app.config.get('SHOP_PILOT'):return
    with shop_lock():
        if load_state().get('registry_snapshot'):return
    rows=current_app.config['SHOP_REGISTRY']()
    with shop_lock():
        state=load_state()
        if state.get('registry_snapshot'):return
        import_snapshot(state,rows)
        save_state(state,sync=False)

def busy_bike(state,exclude=None):
    return next((b for b in state['bikes'] if b is not exclude and shop_status(b)=='РЕМОНТ' and owns_bike(b)),None)


def ask_iot(state,bike,value,reason):
    value=value.strip()
    if re.fullmatch('[0-9]{4}',value):value='25-'+value
    if not reason.strip() or len(reason)>1000 or not re.fullmatch('[0-9]{2}-[0-9]{4}',value):
        return 'Введите новый IoT (25-1234) и причину замены.'
    if (any(value in (b.get('iot'),b.get('iot_request')) for b in state['bikes']) or
        any(normalize(value)==normalize(row[2]) for row in state.get('register',{}).values())):
        return 'Этот IoT уже используется или ожидает подтверждения.'
    bike.update(iot_request=value,iot_author=session['master_login'],iot_reason=reason.strip(),iot_time=now_text())
    audit(state,bike,'Замены IoT',f"Запрос · {bike.get('iot','—')} → {value} · {reason.strip()}")
    return None


@shop_bp.get('/shop/alerts')
def alerts():
    if session['role'] not in REVIEWERS:abort(403)
    from management import disposal_path,load_object
    with shop_lock():state=load_state()
    return dict(iot=sum(bool(b.get('iot_request')) for b in state['bikes']),
                disposal=sum(v['state']=='pending' for v in load_object(disposal_path()).values()),
                supplies=sum(o['status']=='Новая' for o in state.get('supplies',{}).values())
                         if session.get('role')=='admin' else 0)


@shop_bp.post('/shop/supplies')
def supplies():
    key=request.form.get('id','')
    note=request.form.get('note','').strip()
    if not re.fullmatch('[a-f0-9]{32}',key):abort(400)
    with shop_lock():
        state=load_state()
        orders=state.setdefault('supplies',{})
        status=request.form.get('status')
        if status:
            if session['role']!='admin':abort(403)
            if key not in orders or status not in ('Заказано','Получено','Отменено'):abort(400)
            if orders[key]['status']!=request.form.get('old'):abort(409)
            orders[key]['status']=status
        else:
            if not note or len(note)>1000:abort(400)
            if key in orders:return redirect('/shop?view=supplies')
            orders[key]=dict(id=key,actor=session.get('account_id') or session['master_login'],
                 master=session.get('display_name') or session['master_name'],note=note,time=now_text(),status='Новая')
        order=orders[key]
        audit(state,dict(master=order['master'],master_id=order['actor']),'Ожидание деталей',
              'Расходники · '+order['status']+' · '+order['note']+' · '+key)
        save_state(state)
        flash('Статус обновлён.' if status else 'Заявка на расходники отправлена в закупки.')
    return redirect('/shop?view=supplies')


@shop_bp.post('/shop/release')
def release():
    with shop_lock():
        state=load_state()
        b=submitted_bike(state,('РЕМОНТ',))
        if b:
            if not owns_bike(b) or b.get('iot_request') or not busy_bike(state,b):
                flash('Возврат доступен только для лишнего активного ремонта.')
                return redirect('/shop?view=mine')
            add_event(state,b,b.get('taken_from','ОЖИДАЕТ РЕМОНТА'),session['master_name'])
            b.update(master='',master_id='')
            save_state(state)
    return redirect('/shop?view=mine')


@shop_bp.post('/shop/disposal')
def disposal():
    from management import store_disposal
    with shop_lock():
        state=load_state()
        b=submitted_bike(state,('РЕМОНТ','ОЖИДАЕТ ЗАПЧАСТИ'))
        if b:
            if not owns_bike(b) or b.get('iot_request'):abort(403)
            result=store_disposal(b['sn'],url_for('shop.home',view='mine'),b['repair_id'])
            if isinstance(result,str):
                b['disposal_id']=result
                add_event(state,b,'НА УТИЛИЗАЦИЮ',session['master_name'],request.form['reason'].strip())
                save_state(state)
                flash('Фото и причина отправлены. До подтверждения утилизировать нельзя.')
            else:return result
    return redirect('/shop?view=mine')


def reconcile_disposals(state):
    from management import load_object,disposal_path
    waiting=[b for b in state['bikes'] if b.get('disposal_id') and b['status']=='НА УТИЛИЗАЦИЮ']
    if not waiting:return
    items=load_object(disposal_path())
    for b in waiting:
        d=items.get(b['disposal_id'])
        if not d or d['state']=='pending':continue
        status='УТИЛИЗАЦИЯ' if d['state']=='approved' else 'ОЖИДАЕТ РЕМОНТА'
        add_event(state,b,status,d['reviewer'],d.get('decision_comment') or ('Утилизация подтверждена' if status=='УТИЛИЗАЦИЯ' else 'Утилизация отклонена'))
        state['history'][-1]['actor_id']=d['reviewer_login']
        b.update(master='',master_id='')
        b.pop('disposal_id')
