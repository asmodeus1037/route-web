import fcntl
import hmac
import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import generate_password_hash

management_bp = Blueprint('management', __name__)
MSK = timezone(timedelta(hours=3))
ROLES = {'master': 'Выездной мастер', 'shop': 'Мастер цеха', 'shop_admin': 'Администратор', 'admin': 'Менеджмент'}
REGISTRY_HEADERS = ('Номер рамы', 'Госномер', 'IoT', 'Тип велосипеда', 'Компания', 'Статус учёта',
                    'Местонахождение', 'Даркстор', 'Технический статус', 'Тип аренды', 'Проверка', 'Комментарий')
PHOTO_LIMIT = 5 * 1024 * 1024


@contextmanager
def locked(folder, name):
    path = Path(folder)
    path.mkdir(parents=True, exist_ok=True)
    with (path / (name + '.lock')).open('a', encoding='utf-8') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def load_object(path):
    try:
        with path.open(encoding='utf-8') as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}


def save_object(path, data):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def accounts(folder):
    return load_object(Path(folder) / 'managed_accounts.json')


def session_key(folder):
    path = Path(folder) / 'flask_session.key'
    try:
        return path.read_bytes()
    except FileNotFoundError:
        with locked(folder, 'flask-session'):
            if not path.exists():
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, 'wb') as handle:
                    handle.write(secrets.token_bytes(32))
                    handle.flush()
                    os.fsync(handle.fileno())
            return path.read_bytes()


def directory():
    return Path(current_app.config['MANAGEMENT_DATA_DIR'])


@management_bp.before_request
def require_management():
    if not session.get('authenticated'):
        return redirect(url_for('login_page'))
    review_routes = {'management.disposal_reviews', 'management.disposal_photo', 'management.decide_disposal'}
    role = session.get('role')
    if role != 'admin' and not (role == 'shop_admin' and request.endpoint in review_routes):
        abort(403)
    if request.endpoint == 'management.submit_disposal' and (request.content_length or 0) > PHOTO_LIMIT + 65536:
        abort(413)
    if request.method == 'POST':
        token = session.get('management_csrf') or ''
        if not token or not hmac.compare_digest(token.encode(), request.form.get('csrf', '').encode()):
            abort(403)


def csrf_token():
    if 'management_csrf' not in session:
        session['management_csrf'] = secrets.token_urlsafe(32)
    return session['management_csrf']


def account_validation(name, login, password, role, allowed_roles, password_required):
    if (not 2 <= len(name) <= 70 or not re.fullmatch(r"[\w .’'-]+", name)
            or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,39}', login)):
        return 'Введите имя и логин: 3–40 символов, латиница, цифры, точка, дефис или подчёркивание.'
    if (password_required or password) and (not 8 <= len(password) <= 128 or password != password.strip()):
        return 'Пароль должен содержать 8–128 символов без пробелов по краям.'
    if role not in allowed_roles:
        return 'Выберите роль сотрудника.'
    return ''


def field_name_in_use(entries, name, identity):
    return any(
        entry.get('role', 'master') == 'master'
        and (entry.get('work_name') or entry.get('name') or '').casefold() == name.casefold()
        and (entry.get('account_id') or login) != identity
        for login, entry in entries.items()
    )


@management_bp.route('/admin/accounts', methods=['GET', 'POST'])
def account_page():
    folder = directory()
    configured = current_app.config['MANAGEMENT_CONFIGURED_ACCOUNTS']()
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        login = request.form.get('login', '').strip().lower()
        password = request.form.get('password', '')
        role = request.form.get('role', '')
        error = account_validation(name, login, password, role, ROLES, password_required=True)
        if error:
            flash(error)
        else:
            password_hash = generate_password_hash(password)
            with locked(folder, 'managed-accounts'):
                stored = accounts(folder)
                combined = {**configured, **stored}
                if login in combined:
                    flash('Этот логин уже используется или был удалён.')
                elif role == 'master' and field_name_in_use(combined, name, login):
                    flash('У выездного мастера уже есть запись с таким именем. Укажите отличающееся имя.')
                else:
                    stored[login] = {'name': name, 'password_hash': password_hash, 'role': role,
                                     'account_id': login, 'version': secrets.token_hex(16)}
                    save_object(folder / 'managed_accounts.json', stored)
                    flash('Учётная запись создана.')
            return redirect(url_for('management.account_page'))
    combined = {**configured, **accounts(folder)}
    entries = [
        {'login': login, 'name': entry['name'], 'role': entry.get('role', 'master'),
         'version': entry.get('version', ''), 'protected': login in {'admin', session.get('master_login')}}
        for login, entry in sorted(combined.items()) if not entry.get('disabled')
    ]
    return render_template('management_accounts.html', roles=ROLES, entries=entries, csrf=csrf_token())


@management_bp.post('/admin/accounts/<login>')
def edit_account(login):
    folder = directory()
    back = url_for('management.account_page')
    configured = current_app.config['MANAGEMENT_CONFIGURED_ACCOUNTS']()
    with locked(folder, 'managed-accounts'):
        stored = accounts(folder)
        combined = {**configured, **stored}
        old = combined.get(login)
        if not old or old.get('disabled'):
            abort(404)
        if old.get('version', '') != request.form.get('version', ''):
            flash('Учётная запись уже изменилась. Откройте её заново.')
            return redirect(back)
        protected = login in {'admin', session.get('master_login')}
        old_role = old.get('role', 'master')
        identity = old.get('account_id') or login
        work_name = old.get('work_name') or old['name']
        if request.form.get('action') == 'delete':
            if protected:
                abort(403)
            stored[login] = {'disabled': True, 'account_id': identity, 'work_name': work_name, 'role': old_role}
            save_object(folder / 'managed_accounts.json', stored)
            flash('Учётная запись удалена. История работ сохранена.')
            return redirect(back)
        if request.form.get('action') != 'edit':
            abort(400)
        name = request.form.get('name', '').strip()
        new_login = login if protected else request.form.get('login', '').strip().lower()
        role = old_role if protected else request.form.get('role', '')
        password = request.form.get('password', '')
        error = account_validation(name, new_login, password, role, ROLES.keys() | {old_role}, password_required=False)
        if error:
            flash(error)
            return redirect(back)
        if new_login != login and new_login in combined:
            flash('Этот логин уже используется или был удалён.')
            return redirect(back)
        if role == 'master' and field_name_in_use(combined, work_name, identity):
            flash('Это имя уже используется для маршрутов другого мастера.')
            return redirect(back)
        if (name, new_login, role) == (old['name'], login, old_role) and not password:
            flash('Изменений нет.')
            return redirect(back)
        previous_hash = old.get('password_hash')
        password_hash = generate_password_hash(password or old['password']) if password or not previous_hash else previous_hash
        updated = {'name': name, 'password_hash': password_hash, 'role': role, 'work_name': work_name,
                   'account_id': identity, 'version': secrets.token_hex(16)}
        if new_login != login:
            stored[login] = {'disabled': True, 'account_id': identity, 'work_name': work_name, 'role': old_role}
        stored[new_login] = updated
        save_object(folder / 'managed_accounts.json', stored)
    if login == session.get('master_login'):
        session.clear()
        return redirect(url_for('login_page', changed=1))
    flash('Учётная запись обновлена. Сотруднику нужно войти заново.')
    return redirect(back)


import shop_rehearsal as rehearsal

def disposal_path():
    if rehearsal.enabled():
        return directory() / 'rehearsal_disposals.json'
    return directory() / 'pilot_disposals.json'


def registry_rows():
    if rehearsal.enabled():
        return [dict(zip(REGISTRY_HEADERS, r)) for r in rehearsal.snapshot()['register'].values()]
    rows = current_app.config['MANAGEMENT_REGISTRY_ROWS']()
    if not rows or tuple(rows[0][:len(REGISTRY_HEADERS)]) != REGISTRY_HEADERS:
        raise ValueError('Не совпали заголовки реестра')
    return [dict(zip(REGISTRY_HEADERS, row)) for row in rows[1:] if row and row[0]]


def compare_registry(target, source):
    from collections import defaultdict
    fields = ('Рама', 'Госномер', 'IoT', 'Учёт', 'Место', 'Ремонт')
    if not target or tuple(target[0][:12]) != REGISTRY_HEADERS or not source or source[0][:8] != [
            'S/N','IoT','Гос','Тип велосипеда','Статус учёта','Статус локации','Тех.статус (импорт)','Статус ремонта']:
        raise ValueError('Изменились заголовки')
    issues = []
    def index(rows, columns, label):
        result = defaultdict(list)
        used = defaultdict(list)
        for n, row in enumerate(rows[1:], 2):
            if not any(row):
                continue
            values = [str(row[i]).strip().upper() if i < len(row) else '' for i in columns]
            sn = values[0]
            if not sn or sn.startswith('TEST-'):
                issues.append((sn or '—', label + ' · строка ' + str(n), 'Проверить раму', ''))
                continue
            result[sn].append(values)
            if values[3] == 'АКТИВНЫЙ':
                for i in (1, 2):
                    if values[i]:
                        used[i, values[i]].append(sn)
        for (i, value), frames in used.items():
            if len(set(frames)) > 1:
                issues.append((' / '.join(frames), label + ' · повтор ' + fields[i], value, ''))
        if not result:
            raise ValueError('Пустой реестр')
        return result
    old = index(source, [0,2,1,4,5,7], 'Общее')
    new = index(target, [0,1,2,5,6,8], 'Велосипеды')
    for sn in sorted(old.keys() | new.keys()):
        a, b = old.get(sn, []), new.get(sn, [])
        if len(a) != 1 or len(b) != 1:
            issues.append((sn, 'Количество строк', len(a), len(b)))
            continue
        for i, field in enumerate(fields):
            if a[0][i] != b[0][i]:
                issues.append((sn, field, a[0][i] or '—', b[0][i] or '—'))
    return len(old), len(new), issues


@management_bp.get('/admin/registry/check')
def registry_check():
    if session.get('role') != 'admin':
        abort(403)
    try:
        result = compare_registry(*current_app.config['REGISTRY_COMPARISON']())
    except Exception as exc:
        current_app.logger.warning('Сверка реестра: %s', type(exc).__name__)
        return render_template('registry_check.html', result=None), 503
    return render_template('registry_check.html', result=result)


@management_bp.get('/admin/registry/changes')
def registry_changes():
    if not rehearsal.enabled():
        abort(404)
    state = rehearsal.snapshot()
    q = request.args.get('q', '').strip()
    matches = [e for e in reversed(state['changes']) if not q or
               any(q.casefold() in str(e[k]).casefold() for k in ('sn','who','actor','action','repair','fields','comment'))]
    page = max(1, min((len(matches)+49)//50, request.args.get('page',1,type=int)))
    return render_template('registry_changes.html', events=matches[(page-1)*50:page*50],
                           page=page, total=len(matches), q=q, blocked=state['blocked'], date=state['registry_snapshot'])


@management_bp.get('/admin/registry')
def registry():
    q = request.args.get('q', '').strip()
    query = q.casefold()
    photo_requests = load_object(disposal_path())
    error = ''
    try:
        rows = registry_rows()
    except Exception as exc:
        current_app.logger.warning('Реестр не прочитан: %s', exc)
        rows = []
        error = 'Не удалось прочитать реестр. Попробуйте позже.'
    matches = [
        row for row in rows if not query or any(query in row.get(key, '').casefold() for key in REGISTRY_HEADERS[:3])
    ]
    page = max(1, min((len(matches) + 99) // 100, request.args.get('page', 1, type=int)))
    latest = sorted(photo_requests.values(), key=lambda item: item['created'], reverse=True)
    return render_template('management_registry.html', rows=matches[(page-1)*100:page*100],
                           found=len(matches), total=len(rows), page=page,
                           q=q, errors=error, disposals=latest, csrf=csrf_token())


@management_bp.get('/shop/disposal-reviews')
def disposal_reviews():
    items = sorted(load_object(disposal_path()).values(), key=lambda item: item['created'], reverse=True)
    return render_template('management_registry.html', disposals=items, review_only=True, csrf=csrf_token())


def photo_mime(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9'):
        return 'image/jpeg'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    return ''


@management_bp.post('/admin/registry/disposal')
def submit_disposal():
    sn = request.form.get('sn', '').strip()
    back = url_for('management.registry', q=sn)
    try:
        bike = next((row for row in registry_rows() if row['Номер рамы'] == sn), None)
    except Exception:
        bike = None
    if not bike or bike.get('Статус учёта', '').casefold() == 'списан':
        flash('Рама не найдена в активном учёте или велосипед уже списан.')
        return redirect(back)
    result=store_disposal(sn,back)
    if not isinstance(result,str):return result
    flash('Тестовая заявка отправлена на подтверждение.')
    return redirect(back)


def store_disposal(sn,back,repair_id=None):
    reason = request.form.get('reason', '').strip()
    photo = request.files.get('photo')
    if not sn or not reason or len(reason) > 1000 or photo is None:
        flash('Укажите раму, причину и приложите фото.')
        return redirect(back)
    data = photo.stream.read(PHOTO_LIMIT + 1)
    mime = photo_mime(data)
    if not mime or len(data) > PHOTO_LIMIT:
        flash('Фото должно быть в формате JPG, PNG или WebP, до 5 МБ.')
        return redirect(back)
    folder = directory()
    with locked(folder, 'pilot-disposals'):
        items = load_object(disposal_path())
        if any(item['sn'] == sn and item['state'] != 'rejected' for item in items.values()):
            flash('Заявка на эту раму уже есть.')
            return redirect(back)
        key = secrets.token_hex(16)
        photos = folder / ('rehearsal_photos' if rehearsal.enabled() else 'pilot_disposal_photos')
        photos.mkdir(exist_ok=True)
        with (photos / key).open('xb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        items[key] = {'repair_id':repair_id,'id': key, 'sn': sn, 'reason': reason, 'mime': mime, 'state': 'pending',
                      'created': datetime.now(MSK).isoformat(timespec='minutes'),
                      'author': session['master_name'], 'author_login': session['master_login']}
        save_object(disposal_path(), items)
    return key


@management_bp.post('/admin/registry/disposal/<key>/decision')
def decide_disposal(key):
    decision = request.form.get('decision')
    comment = request.form.get('comment', '').strip()
    if decision not in ('approved', 'rejected') or len(comment) > 1000:
        abort(400)
    with locked(directory(), 'pilot-disposals'):
        items = load_object(disposal_path())
        item = items.get(key)
        if not item:
            abort(404)
        if item.get('repair_id') and item['author_login']==session['master_login']:abort(403)
        if item['state'] == 'pending':
            item.update(state=decision, reviewer=session['master_name'], reviewer_login=session['master_login'],
                        decided=datetime.now(MSK).isoformat(timespec='minutes'), decision_comment=comment)
            save_object(disposal_path(), items)
    if item.get('repair_id'):
        from shop import shop_lock,load_state,reconcile_disposals,save_state
        with shop_lock():
            state=load_state()
            reconcile_disposals(state)
            save_state(state)
        return redirect(url_for('management.disposal_reviews'))
    if session.get('role') == 'shop_admin':
        return redirect(url_for('management.disposal_reviews'))
    return redirect(url_for('management.registry', q=item['sn']))


@management_bp.get('/admin/registry/disposal/<key>/photo')
def disposal_photo(key):
    item = load_object(disposal_path()).get(key)
    if not item:
        abort(404)
    folder = 'rehearsal_photos' if rehearsal.enabled() else 'pilot_disposal_photos'
    return send_file(directory() / folder / item['id'], mimetype=item['mime'], max_age=0)

@management_bp.route('/admin/accounts/payroll/month', methods=['GET','POST'])
def payroll_page():
    from payroll import amount, estimate
    now = datetime.now(MSK)
    period = request.args.get('month', now.strftime('%Y-%m'))
    if not re.fullmatch(r'20\d\d-(0[1-9]|1[0-2])', period):
        abort(400)
    month = datetime.strptime(period, '%Y-%m').date()
    try:
        people, records, unknown = current_app.config['PAYROLL_SOURCE'](month)
    except Exception:
        return 'Не удалось проверить график, отчёты или дебрифы за выбранный месяц. Расчёт недоступен.', 503
    keys = [p['key'] for p in people]
    if not keys or len(keys) != len(set(keys)):
        return 'Проверь состав и повторы ФИО в расписании', 409
    folder = directory() / 'private_payroll'
    path = folder / (period + '.json')
    with locked(folder, 'payroll'):
        data = load_object(path)
        if request.method == 'POST':
            form = request.form
            key = form.get('key')
            if key not in keys:
                abort(400)
            field = people[keys.index(key)]['field']
            if not field and ('extra' in form or 'note' in form):
                abort(403)
            if form.get('version') != data.get(key, {}).get('version',''):
                return 'Расчёт уже изменили. Обнови страницу.',409
            try:
                duration = int(form['duration'])
                if not 1 <= duration <= 1440:
                    raise ValueError
                cfg = dict(duration=duration, rate=str(amount(form['rate'])) if form['rate'] else '',
                           version=secrets.token_hex(12))
                if field:
                    cfg.update(extra=str(amount(form.get('extra') or '0')),note=form.get('note','').strip())
                    if len(cfg['note']) > 500:
                        raise ValueError
            except ValueError:
                return 'Проверь длительность смены и суммы',400
            data[key] = cfg
            save_object(path,data)
            return redirect(url_for('management.payroll_page', month=period, _anchor='person-'+str(keys.index(key))))
    cards = [estimate(p,data.get(p['key'],{}),records.get(p['key'],[])) for p in people]
    return render_template('payroll.html',cards=cards,month=period,csrf=csrf_token(),unknown=unknown)


@management_bp.after_request
def payroll_no_cache(response):
    if request.endpoint == 'management.payroll_page':
        response.headers['Cache-Control'] = 'private, no-store'
    return response
