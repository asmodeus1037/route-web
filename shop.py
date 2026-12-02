import json
import logging
import os
import fcntl
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from workshop_import import frame_key, iot_key

SHOP_BOOK_ID = '1g_TmLwaSeEDjYEp_fAzxhbEbsHxup79LcmQ2M7kB00g'
MSK = timezone(timedelta(hours=3))
REVIEWERS = {'shop_admin', 'admin'}
REPAIRERS = {'shop', 'shop_admin'}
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


def shop_file():
    folder = '/data/cache' if os.path.isdir('/data') else os.path.join(os.path.dirname(__file__), 'cache')
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, 'shop_pilot.json' if current_app.config.get('SHOP_PILOT') else 'shop.json')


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


def load_state():
    path = shop_file()
    if not os.path.exists(path):
        state = empty_state()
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
        if frame_key(bike.get('sn', '')) == frame_key(sn):
            return bike
    return None


def shop_status(bike):
    return 'НА ДОРАБОТКУ' if bike.get('rework_pending') else bike.get('status') or ''


def linked_registry(state):
    rows = {key: dict(row) for key, row in state.get('registry', {}).items()}
    for bike in state.get('bikes', []):
        row = rows.get(frame_key(bike['sn']))
        if row is not None:
            row['Технический статус'] = 'РЕМОНТ' if bike.get('rework_pending') else bike['status']
    return list(rows.values())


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
    if request.method == 'POST':
        token = session.get('shop_csrf') or ''
        if not token or not secrets.compare_digest(token.encode(), request.form.get('csrf', '').encode()):
            abort(403)


def workshop_parts():
    return list(dict.fromkeys(current_app.config.get('WORKSHOP_PARTS', []) + PARTS))


def monthly_stats(state):
    month = datetime.now(MSK).strftime('%Y-%m')
    reworks = {}
    totals = {'approved': 0, 'reworks': 0}
    personal = dict(totals)
    login = session.get('account_id') or session.get('master_login')
    for item in state.get('history') or []:
        if not item.get('timestamp', '').startswith(month):
            continue
        master = item.get('master') or 'Не указан'
        key = item.get('master_id') or master
        if item.get('new') == 'НА ДОРАБОТКУ':
            reworks.setdefault(key, {'name': master, 'cases': []})['cases'].append(item)
            counter = 'reworks'
        elif item.get('new') == 'СВОБОДЕН':
            counter = 'approved'
        else:
            continue
        totals[counter] += 1
        if key == login or (not item.get('master_id') and
                            master.casefold() == (session.get('display_name') or session.get('master_name', '')).casefold()):
            personal[counter] += 1
    try:
        plans = json.loads(os.environ.get('SHOP_MONTHLY_PLANS_JSON', '{}')).get(month, {})
    except (ValueError, AttributeError):
        plans = {}
    if not isinstance(plans, dict):
        plans = {}
    for scope, key in ((totals, 'workshop'), (personal, login)):
        target = plans.get(key)
        scope['plan'] = target if type(target) is int and target > 0 else None
    return totals, personal, sorted(reworks.values(), key=lambda row: (-len(row['cases']), row['name']))


@shop_bp.route('/shop')
def home():
    with shop_lock():
        state = load_state()
    can_review = session.get('role') in REVIEWERS
    can_repair = session.get('role') in REPAIRERS
    view = request.args.get('view') or ('review' if can_review else 'queue')
    csrf = shop_csrf()
    query = (request.args.get('q') or '').strip()
    bikes = []
    counts = {}
    for bike in state.get('bikes') or []:
        status = shop_status(bike)
        owned = status not in AVAILABLE and owns_bike(bike)
        if not can_review and status not in AVAILABLE and (not owned or status == 'СВОБОДЕН'):
            continue
        counts[status] = counts.get(status, 0) + 1
        if can_review and view == 'review' and status != 'НА ПРОВЕРКУ':
            continue
        if status == 'СВОБОДЕН' and not query:
            continue
        blob = ' '.join(str(bike.get(key) or '') for key in ('sn', 'gos', 'iot', 'kind'))
        if query.casefold() in blob.casefold():
            bikes.append({**bike, 'status': status, 'owned': owned})
    order = {status: index for index, status in enumerate(STATUSES)}
    bikes.sort(key=lambda bike: (order.get(bike.get('status'), 9), bike.get('sn') or ''))
    history = {}
    for item in state.get('history') or []:
        history.setdefault(item.get('sn') or '', []).append(item)
    totals, personal, reworks = monthly_stats(state) if view == 'history' else ({}, {}, [])
    return render_template('shop.html', bikes=bikes, counts=counts, history=history, parts=workshop_parts(),
                           role=session['role'], name=session.get('display_name') or session['master_name'], query=query, view=view,
                           csrf=csrf, can_review=can_review, can_repair=can_repair,
                           totals=totals, personal=personal, reworks=reworks if can_review else [],
                           pilot=current_app.config.get('SHOP_PILOT'),
                           pending_iot={item['sn'] for item in state.get('iot_requests', {}).values()
                                        if item['decision'] == 'pending'})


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
        bike = submitted_bike(state, AVAILABLE)
        if bike:
            bike['master'] = name
            bike['master_id'] = session.get('account_id') or session['master_login']
            add_event(state, bike, 'РЕМОНТ', name)
            bike.pop('rework_pending', None)
            save_state(state)
    return redirect(url_for('shop.home', view='queue'))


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
    if (not quantities or not comment or any(not 0 <= qty <= 1000 for qty in quantities.values())
            or bool(chosen) == no_parts):
        flash('Укажите результат ремонта и количество деталей либо отметьте «Без запчастей».')
        return redirect(url_for('shop.home', view='queue'))
    with shop_lock():
        state = load_state()
        bike = submitted_bike(state, ('РЕМОНТ', 'ОЖИДАЕТ ЗАПЧАСТИ'))
        if bike:
            if not owns_bike(bike):
                abort(403)
            bike['master_id'] = session.get('account_id') or session['master_login']
            bike['attempt'] = bike.get('attempt', 0) + 1
            parts_text = ', '.join(
                f'{part} × {qty}' + (' (без списания)' if part in NON_STOCK_PARTS else '')
                for part, qty in chosen.items()
            ) or 'Без запчастей'
            bike.pop('needed_parts', None)
            add_event(state, bike, 'НА ПРОВЕРКУ', name, comment, parts_text)
            for part, qty in chosen.items():
                if part in NON_STOCK_PARTS:
                    continue
                state.setdefault('uses', []).append({
                    'time': now_text(), 'sn': bike['sn'], 'who': name, 'part': part, 'qty': qty,
                    'repair_id': bike['repair_id'], 'attempt': bike['attempt'],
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
            save_state(state)
    return redirect(url_for('shop.home', view='queue'))


def review(new_status, comment):
    if session.get('role') not in REVIEWERS:
        abort(403)
    if not comment:
        flash('Укажите, что нужно исправить.')
        return redirect(url_for('shop.home'))
    name = session.get('display_name') or session['master_name']
    with shop_lock():
        state = load_state()
        bike = submitted_bike(state, ('НА ПРОВЕРКУ',))
        if bike:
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


@shop_bp.post('/shop/iot')
def request_iot():
    if not current_app.config.get('SHOP_PILOT') or session.get('role') not in REVIEWERS | REPAIRERS:
        abort(403)
    sn = request.form.get('sn', '').strip()
    if session.get('role') == 'admin' and request.form.get('back') == 'registry':
        back = url_for('management.registry', q=sn)
    else:
        back = url_for('shop.home', view='queue', q=sn)
    new = request.form.get('iot', '').strip().upper()
    reason = request.form.get('reason', '').strip()
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9-]{1,39}', new) or not 1 <= len(reason) <= 500:
        flash('Укажите номер IoT и причину замены.')
        return redirect(back)
    with shop_lock():
        state = load_state()
        bike = find_bike(state, sn)
        row = state.get('registry', {}).get(frame_key(sn))
        if row is None and bike is None:
            abort(404)
        if session.get('role') not in REVIEWERS and (not bike or not owns_bike(bike) or
                                                   shop_status(bike) not in ('РЕМОНТ', 'ОЖИДАЕТ ЗАПЧАСТИ')):
            abort(403)
        if row and row.get('Статус учёта', '').casefold() not in ('', 'активный', 'активен'):
            abort(409)
        sn = row['Номер рамы'] if row else bike['sn']
        old = row['IoT'] if row else bike.get('iot', '')
        items = state.setdefault('iot_requests', {})
        if iot_key(old) == iot_key(new):
            flash('Этот номер уже указан у велосипеда.')
        elif any(item['sn'] == sn and item['decision'] == 'pending' for item in items.values()):
            flash('По этой раме уже есть заявка на замену IoT.')
        else:
            key = secrets.token_hex(16)
            items[key] = {'id': key, 'sn': sn, 'old': old, 'new': new, 'reason': reason,
                          'author': session['master_name'], 'author_id': session.get('account_id') or session['master_login'],
                          'created': now_text(), 'decision': 'pending'}
            save_state(state)
            flash('Замена IoT отправлена на подтверждение.')
    return redirect(back)


@shop_bp.route('/shop/iot-reviews', methods=['GET', 'POST'])
def iot_reviews():
    if not current_app.config.get('SHOP_PILOT') or session.get('role') not in REVIEWERS:
        abort(403)
    back = url_for('shop.iot_reviews')
    with shop_lock():
        state = load_state()
        items = state.setdefault('iot_requests', {})
        if request.method == 'POST':
            decision = request.form.get('decision')
            item = items.get(request.form.get('id'))
            if not item or decision not in ('approved', 'rejected'):
                abort(400)
            if item['decision'] != 'pending':
                flash('Эта заявка уже рассмотрена.')
                return redirect(back)
            reviewer_id = session.get('account_id') or session['master_login']
            if decision == 'approved':
                if reviewer_id == item['author_id']:
                    flash('Замену должен подтвердить другой администратор или менеджер.')
                    return redirect(back)
                sn = frame_key(item['sn'])
                registry = state.get('registry', {})
                row = registry.get(sn)
                bike = find_bike(state, sn)
                current = row['IoT'] if row else (bike or {}).get('iot', '')
                if (not row and not bike) or iot_key(current) != iot_key(item['old']):
                    flash('Текущая привязка изменилась. Отклоните заявку и создайте новую.')
                    return redirect(back)
                new_key = iot_key(item['new'])
                occupied = any(key != sn and iot_key(other['IoT']) == new_key for key, other in registry.items())
                if occupied or any(frame_key(other['sn']) != sn and iot_key(other.get('iot', '')) == new_key
                                   for other in state.get('bikes', [])):
                    flash('Этот IoT уже привязан к другой раме.')
                    return redirect(back)
                if row is not None:
                    row['IoT'] = item['new']
                if bike is not None:
                    bike['iot'] = item['new']
            item.update(decision=decision, reviewer=session['master_name'], reviewer_id=reviewer_id, decided=now_text())
            save_state(state)
            flash('Решение по замене IoT сохранено.')
            return redirect(back)
    return render_template('shop_iot_reviews.html', items=list(reversed(list(items.values()))), csrf=shop_csrf())


def shop_csrf():
    if 'shop_csrf' not in session:
        session['shop_csrf'] = secrets.token_urlsafe(32)
    return session['shop_csrf']
