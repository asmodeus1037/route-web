import fcntl
import hashlib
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
from shop import add_event, find_bike, linked_registry, load_state, save_state, shop_lock, shop_csrf
from workshop_import import REGISTRY_HEADERS, frame_key, import_logs, prepare_import

management_bp = Blueprint('management', __name__)
MSK = timezone(timedelta(hours=3))
ROLES = {'master': 'Выездной мастер', 'shop': 'Мастер цеха', 'shop_admin': 'Администратор', 'admin': 'Менеджмент'}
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


def disposal_path():
    return directory() / 'pilot_disposals.json'


def registry_snapshot():
    if current_app.config.get('SHOP_PILOT'):
        with shop_lock():
            state = load_state()
        if 'registry' in state:
            return linked_registry(state), True
    rows = current_app.config['MANAGEMENT_REGISTRY_ROWS']()
    if not rows or tuple(rows[0][:len(REGISTRY_HEADERS)]) != REGISTRY_HEADERS:
        raise ValueError('Не совпали заголовки реестра')
    return [dict(zip(REGISTRY_HEADERS, row)) for row in rows[1:] if row and row[0]], False


@management_bp.post('/admin/registry/workshop')
def send_to_workshop():
    if not current_app.config.get('SHOP_PILOT'):
        abort(404)
    sn = frame_key(request.form.get('sn', ''))
    reason = request.form.get('reason', '').strip()
    back = url_for('management.registry', q=sn)
    if not 1 <= len(reason) <= 500:
        flash('Опишите, что нужно проверить или отремонтировать.')
        return redirect(back)
    with shop_lock():
        state = load_state()
        row = state.get('registry', {}).get(sn)
        if not row or row.get('Статус учёта', '').casefold() not in ('', 'активный', 'активен'):
            flash('Велосипед должен быть в активном учёте тестового реестра.')
            return redirect(back)
        bike = find_bike(state, sn)
        if bike and bike['status'] != 'СВОБОДЕН':
            flash('Этот велосипед уже есть в очереди мастерской.')
            return redirect(back)
        if bike is None:
            bike = {'sn': row['Номер рамы'], 'iot': row['IoT'], 'gos': row['Госномер'], 'kind': row['Тип велосипеда']}
            state['bikes'].append(bike)
        for key in ('repair_id', 'attempt', 'master', 'master_id', 'checker', 'info', 'needed_parts'):
            bike.pop(key, None)
        bike['reason'] = reason
        add_event(state, bike, 'ОЖИДАЕТ РЕМОНТА', session['master_name'], reason)
        save_state(state)
    flash('Велосипед добавлен в тестовую очередь мастерской.')
    return redirect(back)


def import_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@management_bp.route('/admin/registry/import', methods=['GET', 'POST'])
def import_workshop():
    if not current_app.config.get('SHOP_PILOT'):
        abort(404)
    mode = request.form.get('source', 'test')
    if mode not in ('test', 'legacy'):
        abort(400)
    report = None
    error = ''
    if request.method == 'POST':
        try:
            raw = current_app.config['WORKSHOP_IMPORT_ROWS'](mode)
            rows, repairs, errors, warnings = prepare_import(raw['registry'], raw['repairs'], legacy=mode == 'legacy')
            history, uses = import_logs(raw, rows)
            legacy_parts = [row for row in raw.get('source_tables', {}).get('Учет_запчастей', []) if any(row)]
            with shop_lock():
                state = load_state()
                fingerprint = import_digest([mode, raw, state])
                can_apply = not errors or (mode == 'test' and not any(item.startswith('Реестр,') for item in errors))
                if request.form.get('action') == 'apply':
                    if not can_apply or not hmac.compare_digest(fingerprint, request.form.get('fingerprint', '')):
                        flash('Данные изменились или есть ошибки. Проверьте обновлённую сверку.')
                    else:
                        folder = directory() / 'pilot_import_backups'
                        folder.mkdir(exist_ok=True)
                        key = datetime.now(MSK).strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(4)
                        save_object(folder / (key + '.json'), {'previous': state, 'sources': raw, 'mode': mode})
                        for bike in repairs.values():
                            bike['revision'] = secrets.randbits(48)
                        save_state({'registry': rows, 'bikes': list(repairs.values()), 'history': history, 'uses': uses,
                                    'legacy_parts': legacy_parts,
                                    'imported_at': datetime.now(MSK).isoformat(timespec='seconds'),
                                    'import_id': key})
                        message = 'Тестовый реестр и очередь загружены. Предыдущий тест сохранён в резервной копии.'
                        if errors:
                            message += f' Пропущено спорных строк мастерской: {len(errors)}.'
                        flash(message)
                        return redirect(url_for('management.registry'))
            report = {'rows': len(rows), 'repairs': len(repairs), 'errors': errors, 'warnings': warnings,
                      'history': len(history), 'uses': len(uses), 'legacy_parts': max(0, len(legacy_parts) - 1),
                      'fingerprint': fingerprint, 'can_apply': can_apply}
        except ValueError as exc:
            error = str(exc)
        except Exception as exc:
            current_app.logger.warning('Импорт мастерской: %s', type(exc).__name__)
            error = 'Не удалось прочитать исходные таблицы или сохранить тест. Проверьте доступ и повторите.'
    return render_template('workshop_import.html', csrf=csrf_token(), report=report, error=error, mode=mode)


@management_bp.post('/admin/registry/export-test')
def export_test():
    if not current_app.config.get('SHOP_PILOT'):
        abort(404)
    try:
        if sync_test_workbooks(force=True):
            flash('Тестовые листы реестра и мастерской обновлены.')
        else:
            flash('Сначала загрузите тестовый реестр.')
    except Exception as exc:
        current_app.logger.warning('Выгрузка тестовых листов: %s', type(exc).__name__)
        flash('Выгрузка в Google не завершилась. Данные в сервисе сохранены, выгрузку можно повторить.')
    return redirect(url_for('management.registry'))


def sync_test_workbooks(force=False):
    with locked(directory(), 'workshop-test-export'):
        with shop_lock():
            state = load_state()
        if 'registry' not in state:
            return False
        marker = directory() / 'pilot_export_state.json'
        digest = import_digest(state)
        if not force and load_object(marker).get('digest') == digest:
            return True
        current_app.config['WORKSHOP_TEST_EXPORT'](state)
        save_object(marker, {'digest': digest})
        return True


@management_bp.get('/admin/registry')
def registry():
    q = request.args.get('q', '').strip()
    query = q.casefold()
    photo_requests = load_object(disposal_path())
    error = ''
    linked = False
    try:
        rows, linked = registry_snapshot()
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
                           q=q, errors=error, disposals=latest, csrf=csrf_token(),
                           pilot=current_app.config.get('SHOP_PILOT'), linked=linked, iot_csrf=shop_csrf())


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
    reason = request.form.get('reason', '').strip()
    photo = request.files.get('photo')
    back = url_for('management.registry', q=sn)
    if not sn or not reason or len(reason) > 1000 or photo is None:
        flash('Укажите раму, причину и приложите фото.')
        return redirect(back)
    data = photo.stream.read(PHOTO_LIMIT + 1)
    mime = photo_mime(data)
    if not mime or len(data) > PHOTO_LIMIT:
        flash('Фото должно быть в формате JPG, PNG или WebP, до 5 МБ.')
        return redirect(back)
    try:
        bike = next((row for row in registry_snapshot()[0] if row['Номер рамы'] == sn), None)
    except Exception:
        bike = None
    if not bike or bike.get('Статус учёта', '').casefold() == 'списан':
        flash('Рама не найдена в активном учёте или велосипед уже списан.')
        return redirect(back)
    folder = directory()
    with locked(folder, 'pilot-disposals'):
        items = load_object(disposal_path())
        if any(item['sn'] == sn and item['state'] != 'rejected' for item in items.values()):
            flash('Заявка на эту раму уже есть.')
            return redirect(back)
        key = secrets.token_hex(16)
        photos = folder / 'pilot_disposal_photos'
        photos.mkdir(exist_ok=True)
        with (photos / key).open('xb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        items[key] = {'id': key, 'sn': sn, 'reason': reason, 'mime': mime, 'state': 'pending',
                      'created': datetime.now(MSK).isoformat(timespec='minutes'),
                      'author': session['master_name'], 'author_login': session['master_login']}
        save_object(disposal_path(), items)
    flash('Тестовая заявка отправлена на подтверждение.')
    return redirect(back)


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
        if item['state'] == 'pending':
            item.update(state=decision, reviewer=session['master_name'], reviewer_login=session['master_login'],
                        decided=datetime.now(MSK).isoformat(timespec='minutes'), decision_comment=comment)
            save_object(disposal_path(), items)
    if session.get('role') == 'shop_admin':
        return redirect(url_for('management.disposal_reviews'))
    return redirect(url_for('management.registry', q=item['sn']))


@management_bp.get('/admin/registry/disposal/<key>/photo')
def disposal_photo(key):
    item = load_object(disposal_path()).get(key)
    if not item:
        abort(404)
    return send_file(directory() / 'pilot_disposal_photos' / item['id'], mimetype=item['mime'], max_age=0)
