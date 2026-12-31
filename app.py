import csv
import hashlib


def secure_operation_key(value):
    return hashlib.sha256(str(value).encode()).hexdigest()

import io
import os
import re
import json
import random
import time
import threading
import fcntl
from contextlib import contextmanager
from operation_journal import OperationJournal
import requests
from flask import Response, Flask, abort, flash, has_request_context, render_template, request, redirect, url_for, jsonify, session, send_from_directory, send_file
from datetime import datetime, timedelta
import gspread
from oauth2client.service_account import ServiceAccountCredentials
import urllib.parse
import ozon_links
import pytz
import html
import logging
import secrets
from functools import wraps
from werkzeug.security import check_password_hash
from parts_usage import part_usage
from field_stats import TERMINAL, event_kind, normalized_events, performance, report_time, team_closing_average
from field_schedule import field_calendar, schedule_activity, schedule_month_title, schedule_reports
from route_plan import track_routes
from field_parts import (FIELD_PARTS, FIELD_PART_DEFAULT_QUANTITIES, FIELD_PART_STOCK_NAMES,
                         LEGACY_FIELD_BEARINGS, field_writeoff_names)
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FutureTimeout

app = Flask(__name__)
from shop import shop_bp, needs as shop_needs
from management import accounts, csrf_token, management_bp, session_key
from curator_survey import QUESTIONS, get_campaign, survey_progress, survey_report
app.register_blueprint(shop_bp)
app.register_blueprint(management_bp)

# ============================================================
# НАСТРОЙКА
# ============================================================
CREDENTIALS_FILE = "/data/credentials.json"
SHEET_NAME = "Система ремонта ВВ"
START_COORDS = "55.775267, 37.745690"
PARTS = [
    ('Покрышка', 1200),
    ('Камера', 300),
    ('Обод', 1200),
    ('Ось', 180),
    ('Крыло', 400),
    ('Ручка тормоза с бачком', 550),
    ('Ручка тормоза', 140),
    ('Колодки', 200),
    ('Концевик', 220),
    ('Суппорт', 550),
    ('Подшипник', 50),
    ('Вилка', 2500),
    ('Зеркала для электровелосипеда (2 шт.)', 500),
    ('Хомут для зеркал комплект', 200),
    ('Подножка', 850),
    ('Пружина', 50),
    ('Багажник задний для Monster', 1000),
    ('Багажник передний 39х32см для электровелосипедов', 800),
    ('Сиденье', 700),
    ('Подседельный штырь', 450),
    ('Сигналка', 350),
    ('Ручка газа', 1000),
    ('Блок переключения скоростей /фар/сигнал/поворотники', 450),
    ('Треугольник', 300),
    ('Стойка под руль', 550),
    ('Руль', 550),
    ('Фара', 750),
]
SEED_PARTS = list(PARTS)
app.config['WORKSHOP_PARTS'] = [name for name, _ in SEED_PARTS]
seed_names = {name for name, _ in SEED_PARTS}
PARTS.extend((name, 0) for name in FIELD_PARTS + LEGACY_FIELD_BEARINGS if name not in seed_names)
PARTS_PRICE = dict(PARTS)
PARTS_SET = set(PARTS_PRICE)
CACHE_TTL = 300
CACHE_DIR = os.environ.get("ROUTE_CACHE_DIR") or "/data/cache"
app.secret_key = session_key(CACHE_DIR)
operation_journal = OperationJournal(CACHE_DIR)

app.config['MANAGEMENT_DATA_DIR'] = CACHE_DIR
app.config['SHOP_PILOT'] = True
app.config['SHOP_REHEARSAL'] = os.environ.get('ROUTE_WORKSHOP_REHEARSAL') == '1'
app.config['SHOP_RECORD_ONLY'] = True


def field_masters():
    return list(dict.fromkeys(
        entry.get('work_name') or entry['name'] for entry in active_accounts().values()
        if entry.get('role', 'master') == 'master'
    ))

BOT_API_URL = "https://route-bot-dzufear.waw0.amvera.tech"
BOT_HOOK_KEY = os.environ.get("BOT_HOOK_KEY", "velobot-route")
XDEVICE_URL = "https://app.xdevice.ru/api/v1/objects"
XDEVICE_TTL = 3600

# IOT настройки
IOT_SOURCE_SHEET_ID = "1BoZ7GFmL2q56bjqt1CFVV_PeqnKVaeb3anTJkf0s6xA"
IOT_VEHICLES_SHEET_ID = "1s_hXPSWueMAo3W1pgLCG0eHhYKoW0uoIZ6CGWFf55VU"
IOT_REPORT_SHEET_ID = "1s_hXPSWueMAo3W1pgLCG0eHhYKoW0uoIZ6CGWFf55VU"

IOT_BAG_FILE = "iot_bag.json"
IOT_SOURCE_FILE = "iot_source.json"
IOT_VEHICLES_FILE = "iot_vehicles.json"
IOT_HISTORY_FILE = "iot_history.json"
IOT_CURATORS_SHEET_ID = "17lzP6e2-8a9AfxuBEA98h-FcsOljeDW_gjOw5JK7Drg"
IOT_CURATORS_FILE = "iot_curators.json"
# Эти версии в маршрут не попадают. 156, 158 и 159 показываем.
IOT_DONE_VERSIONS = {'3.0.5', '3.0.6', '160'}
IOT_FLASHED_VERSION = '3.0.5'

os.makedirs(CACHE_DIR, exist_ok=True)

MSK = pytz.timezone('Europe/Moscow')
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
import db
db.configure(PARTS)
db.start()

MASTER_CREDENTIALS = {
    'admin': {'password': 'admin123', 'name': 'Админ', 'role': 'admin'},
    'alexey': {'password': 'alexey0304', 'name': 'Алексей', 'role': 'master'},
    'sergey': {'password': 'sergey1992', 'name': 'Сергей', 'role': 'master'},
    'transit': {'password': 'transit2024', 'name': 'Транзит', 'role': 'master'},
    'ivan': {'password': 'ivan1994', 'name': 'Иван', 'role': 'master'},
    'iot': {'password': 'iot2026', 'name': 'IOT-Мастер', 'role': 'iot'},
    'andrey': {'password': 'adnrey123', 'name': 'Андрей', 'role': 'shop_admin'},
    'seva': {'password': 'seva123', 'name': 'Сева', 'role': 'shop'},
}

# ============================================================
# ГЛОБАЛЬНЫЕ ПЕРЕМЕННЫЕ
# ============================================================
uid_index = {}
darks_ref = {}
_darks_loaded_at = 0
flush_lock = threading.Lock()

# Кэш в памяти для IOT (мгновенный доступ)
_iot_source_memory = None
_iot_vehicles_memory = None
_iot_curators_memory = None

# Глобальный gspread-клиент (переиспользование)
_gspread_client = None
_gspread_client_lock = threading.Lock()
_workbook = None
_tickets_mem = []
_tickets_mem_at = 0
_sheet_backoff_until = 0
_sheet_read_lock = threading.Lock()
_app_started_at = time.time()

# ============================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ============================================================
def get_msk_now():
    return datetime.now(MSK)

def is_active_status(status):
    return status in ['pending', 'todo', 'processed', 'fail', 'evacuation', 'supply', 'pickup', 'gai']

def is_evacuation_ticket(ticket):
    return (ticket or {}).get('status') == 'evacuation'

def is_supply(ticket):
    text = ' '.join([
        str((ticket or {}).get('type') or ''),
        str((ticket or {}).get('bike_type') or ''),
    ]).lower()
    return 'аккумулятор' in text or 'зарядн' in text

def apply_transit_meta(ticket):
    if not ticket:
        return ticket
    note = (ticket or {}).get('note') or ''
    company = (ticket or {}).get('company') or ''
    akb = (ticket or {}).get('akb_mode') or ''
    taken = (ticket or {}).get('taken_gos') or ''
    plan = str((ticket or {}).get('plan_qty') or '')
    taken_frame = (ticket or {}).get('taken_frame') or ''
    taken_iot = (ticket or {}).get('taken_iot') or ''
    for line in str(note).splitlines():
        if line.startswith('КОМПАНИЯ:') and not company:
            company = line.split(':', 1)[1].strip()
        elif line.startswith('АКБ:') and not akb:
            akb = line.split(':', 1)[1].strip()
        elif line.startswith('ЗАБРАН:') and not taken:
            taken = line.split(':', 1)[1].strip()
        elif line.startswith('ЗАБРАН_РАМА:') and not taken_frame:
            taken_frame = line.split(':', 1)[1].strip()
        elif line.startswith('ЗАБРАН_IOT:') and not taken_iot:
            taken_iot = line.split(':', 1)[1].strip()
        elif line.startswith('КОЛИЧЕСТВО:') and not plan:
            plan = line.split(':', 1)[1].strip()
    ticket['company'] = company
    ticket['akb_mode'] = akb
    ticket['taken_gos'] = taken
    ticket['taken_frame'] = taken_frame
    ticket['taken_iot'] = taken_iot
    ticket['plan_qty'] = plan
    return ticket

def ticket_hours(ticket):
    if not ticket:
        return 0
    return get_hours_since(ticket.get('timer_from') or ticket.get('created') or '')

def extract_numbers(s):
    if not s:
        return ''
    return ''.join(re.findall(r'\d', str(s)))

# ============================================================
# РАБОТА С КЭШЕМ
# ============================================================
def get_cache_path(filename):
    return os.path.join(CACHE_DIR, filename)

def read_cache(filename):
    try:
        path = get_cache_path(filename)
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except:
        pass
    return None

def write_cache(filename, data):
    try:
        path = get_cache_path(filename)
        data['updated_at'] = get_msk_now().strftime('%Y-%m-%d %H:%M:%S')
        temporary = path + '.' + secrets.token_hex(8) + '.tmp'
        _write_json(temporary, data)
        os.replace(temporary, path)
        return True
    except:
        return False

def get_master_cache(name):
    return read_cache(f"master_{name}.json")

def save_master_cache(name, tickets, sent_date=''):
    active_tickets = [t for t in tickets if is_active_status(t.get('status'))]
    return write_cache(f"master_{name}.json", {
        'master': name,
        'sent_date': sent_date,
        'tickets': active_tickets
    })

def get_admin_cache():
    return read_cache("admin_cache.json")

def save_admin_cache(tickets):
    directions_data = {}
    for t in tickets:
        if not is_active_status(t.get('status')):
            continue
        dir_name = t.get('direction') or 'Без направления'
        if dir_name not in directions_data:
            directions_data[dir_name] = {'tickets': [], 'active_count': 0}
        directions_data[dir_name]['tickets'].append(t)
        directions_data[dir_name]['active_count'] += 1
    
    order = ['Напр 1', 'Напр 2', 'Напр 3', 'Напр 4', 'Без направления']
    sorted_directions = {}
    for key in order:
        if key in directions_data:
            sorted_directions[key] = directions_data[key]
    for key, value in directions_data.items():
        if key not in sorted_directions:
            sorted_directions[key] = value
    
    return write_cache("admin_cache.json", {'directions': sorted_directions})

def rebucket_admin(directions):
    """Вкладка берётся из актуального листа «Дарксторы», а не из старого столбца заявки."""
    tickets = []
    for bucket in (directions or {}).values():
        tickets.extend(bucket.get('tickets') or [])
    if darks_ref:
        for ticket in tickets:
            current = ((darks_ref.get(str(ticket.get('darks') or '').strip()) or {}).get('direction') or '').strip()
            if current:
                ticket['direction'] = current
    grouped = {}
    for ticket in tickets:
        name = ticket.get('direction') or 'Без направления'
        if name not in grouped:
            grouped[name] = {'tickets': [], 'active_count': 0}
        grouped[name]['tickets'].append(ticket)
        grouped[name]['active_count'] += 1
    order = ['Напр 1', 'Напр 2', 'Напр 3', 'Напр 4', 'Без направления']
    sorted_directions = {}
    for key in order:
        if key in grouped:
            sorted_directions[key] = grouped[key]
    for key, value in grouped.items():
        if key not in sorted_directions:
            sorted_directions[key] = value
    return sorted_directions

def build_uid_index(tickets):
    index = {}
    for t in tickets:
        uid = t.get('uid')
        if uid:
            index[uid] = {
                'source': t.get('source'),
                'row_index': t.get('row_index'),
                'ticket': t
            }
    return index

def get_ticket_row_by_uid(uid):
    if uid in uid_index:
        return uid_index[uid]['row_index']
    return None

def update_ticket_in_admin_cache(uid, new_status, note='', display_desc='', extra=None):
    try:
        admin_cache = get_admin_cache() or {}
        updated = False
        mirrored = False
        stamp = time.time()
        for dir_name, dir_data in admin_cache.get('directions', {}).items():
            for t in dir_data.get('tickets', []):
                if t.get('uid') == uid:
                    t['status'] = new_status
                    t['is_done'] = new_status == 'done'
                    t['is_active'] = is_active_status(new_status)
                    t['_local_ts'] = stamp
                    if note:
                        t['note'] = note
                    if display_desc:
                        t['display_desc'] = display_desc
                    if extra:
                        t.update(extra)
                    t['hours_since'] = ticket_hours(t)
                    updated = True
                    break
            if updated:
                break
        for ticket in _tickets_mem:
            if ticket.get('uid') != uid:
                continue
            ticket['status'] = new_status
            ticket['is_done'] = new_status == 'done'
            ticket['is_active'] = is_active_status(new_status)
            ticket['_local_ts'] = stamp
            if note:
                ticket['note'] = note
            if display_desc:
                ticket['display_desc'] = display_desc
            if extra:
                ticket.update(extra)
            ticket['hours_since'] = ticket_hours(ticket)
            db.mirror_ticket(ticket)
            mirrored = True
        if updated and not mirrored:
            for dir_data in admin_cache.get('directions', {}).values():
                for ticket in dir_data.get('tickets', []):
                    if ticket.get('uid') == uid:
                        db.mirror_ticket(ticket)
                        mirrored = True
                        break
                if mirrored:
                    break
        if _tickets_mem:
            store_ticket_memory(_tickets_mem, fresh=False)
        if updated:
            all_tickets = []
            for dir_name, dir_data in admin_cache.get('directions', {}).items():
                all_tickets.extend(dir_data.get('tickets', []))
            save_admin_cache(all_tickets)
            return True
        return False
    except Exception as e:
        logger.error(f"Ошибка обновления admin_cache для {uid}: {e}")
        return False

LOCAL_FIELDS = ('status', 'master', 'note', 'is_done', 'is_active', 'evac_reason', 'timer_from', 'hours_since', 'display_desc')

def apply_pending_queue(tickets):
    """Пока отметка мастера не дошла до таблицы, не возвращаем заявку ему на экран."""
    try:
        tasks = read_queue().get('tasks') or []
    except Exception:
        return tickets
    by_uid = {}
    for task in tasks:
        by_uid.setdefault(task.get('uid'), []).append(task)
    for ticket in tickets or []:
        for task in by_uid.get(ticket.get('uid'), []):
            kind = task.get('type')
            data = task.get('data') or {}
            if kind == 'assign':
                ticket['master'] = data.get('master') or ''
            elif kind == 'fail':
                ticket['status'] = 'processed'
                ticket['master'] = ''
                ticket['is_done'] = False
                ticket['is_active'] = True
                if data.get('note'):
                    ticket['note'] = data.get('note')
            elif kind == 'status_update':
                if data.get('note_only'):
                    if data.get('note'):
                        ticket['note'] = data.get('note')
                    continue
                new_status = data.get('new_status') or 'pending'
                ticket['status'] = new_status
                ticket['is_done'] = new_status == 'done'
                ticket['is_active'] = is_active_status(new_status)
                if new_status != 'evacuation':
                    ticket['evac_reason'] = ''
                if new_status == 'processed':
                    ticket['master'] = ''
                if data.get('write_master'):
                    ticket['master'] = data.get('master') or ''
                if data.get('note'):
                    ticket['note'] = data.get('note')
            elif kind == 'evacuation':
                ticket['status'] = 'evacuation'
                ticket['master'] = ''
                ticket['is_done'] = False
                ticket['is_active'] = True
                if data.get('reason'):
                    ticket['evac_reason'] = data.get('reason')
            elif kind in ('redo', 'taken_no_replace', 'replace_no'):
                ticket['status'] = 'todo'
                if kind == 'redo':
                    ticket['master'] = ''
                ticket['is_done'] = False
                ticket['is_active'] = True
                if kind == 'taken_no_replace':
                    ticket['note'] = f"ЗАБРАЛИ: {data.get('parts', '')} АКБ"
                elif data.get('note') or data.get('reason'):
                    ticket['note'] = data.get('note') or data.get('reason')
            elif kind in ('done', 'replace_yes', 'evacuation_and_replace', 'transit_replace', 'transit_bulk_close'):
                ticket['status'] = 'done'
                ticket['is_done'] = True
                ticket['is_active'] = False
    return tickets

def merge_local_tickets(previous, fresh):
    """Свежая таблица не должна возвращать заявку, которую мастер только что закрыл."""
    prev = {}
    now = time.time()
    for ticket in previous or []:
        uid = ticket.get('uid')
        stamp = ticket.get('_local_ts') or 0
        if uid and stamp and now - stamp < 900:
            prev[uid] = ticket
    for ticket in fresh or []:
        old = prev.get(ticket.get('uid'))
        if not old:
            continue
        same = all(ticket.get(key) == old.get(key) for key in ('status', 'master'))
        if same:
            continue
        for key in LOCAL_FIELDS:
            if key in old:
                ticket[key] = old[key]
        ticket['_local_ts'] = old.get('_local_ts')
    return fresh

# ============================================================
# GOOGLE SHEETS
# ============================================================
def get_gspread_client():
    """Возвращает переиспользуемый gspread-клиент"""
    global _gspread_client
    with _gspread_client_lock:
        if _gspread_client is None:
            scope = ['https://spreadsheets.google.com/feeds', 'https://www.googleapis.com/auth/drive']
            creds = ServiceAccountCredentials.from_json_keyfile_name(CREDENTIALS_FILE, scope)
            _gspread_client = gspread.authorize(creds)
        return _gspread_client

def get_sheet_client():
    global _workbook
    if _workbook is None:
        _workbook = get_gspread_client().open(SHEET_NAME)
    return _workbook

def get_iot_sheet_by_id(sheet_id, sheet_name=None):
    client = get_gspread_client()
    spreadsheet = client.open_by_key(sheet_id)
    if sheet_name:
        return spreadsheet.worksheet(sheet_name)
    return spreadsheet

def clean_name(value):
    return ' '.join(str(value or '').replace('\xa0', ' ').split()).lower()

def is_transit_master(name):
    return clean_name(name) in ('транзит', 'сергей транзит')

def is_power_ticket(ticket):
    return (ticket or {}).get('type') in ('Аккумуляторная батарея', 'Зарядное устройство')

def ensure_iot_prefix(value):
    text = re.sub(r'\s+', '', str(value or ''))
    if not text:
        return ''
    if text.lower().startswith('25-'):
        return '25-' + text[3:]
    if re.fullmatch(r'\d{3,6}', text):
        return '25-' + text
    return text

def same_master(left, right):
    if clean_name(left) == clean_name(right):
        return True
    return is_transit_master(left) and is_transit_master(right)

RETIRED_MASTERS = {'антон', 'руслан'}

def pending_assignment(uid, tasks):
    for task in reversed(tasks):
        if task.get('uid') != uid:
            continue
        kind = task.get('type')
        data = task.get('data') or {}
        if kind in ('fail', 'evacuation', 'redo'):
            return ''
        if kind == 'assign' or (kind == 'status_update' and data.get('write_master')):
            return (data.get('master') or '').strip()
    return None


def queue_clears_master(uid):
    return pending_assignment(uid, read_queue().get('tasks') or []) == ''

def forget_retired_caches():
    for name in ('Антон', 'Руслан'):
        path = os.path.join(CACHE_DIR, f'master_{name}.json')
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception as exc:
                logger.warning(f'Не удалился кэш {name}: {exc}')

def cleared_master_uids():
    data = read_cache('masters_cleared.json') or {}
    return {key for key in data if key and key != 'updated_at'}

def remember_master_cleared(uid):
    uid = str(uid or '').strip()
    if not uid:
        return
    data = read_cache('masters_cleared.json') or {}
    data.pop('updated_at', None)
    data[uid] = int(time.time())
    write_cache('masters_cleared.json', data)

def forget_master_cleared(uid):
    uid = str(uid or '').strip()
    if not uid:
        return
    data = read_cache('masters_cleared.json') or {}
    if uid not in data:
        return
    data.pop(uid, None)
    data.pop('updated_at', None)
    write_cache('masters_cleared.json', data)

def strip_cleared_masters(tickets):
    blocked = cleared_master_uids()
    if not blocked:
        return tickets
    for ticket in tickets or []:
        if str(ticket.get('uid') or '') in blocked:
            ticket['master'] = ''
    return tickets

def drop_retired_masters():
    forget_retired_caches()
    flag = os.path.join(CACHE_DIR, 'retired_masters_done.json')
    if os.path.exists(flag):
        return
    tickets = list(_tickets_mem)
    if not tickets:
        return
    changed = 0
    for ticket in tickets:
        if clean_name(ticket.get('master')) not in RETIRED_MASTERS:
            continue
        ticket['master'] = ''
        ticket['_local_ts'] = time.time()
        remember_master_cleared(ticket.get('uid'))
        try:
            db.mirror_ticket(ticket)
        except Exception as exc:
            logger.warning(f'База не сняла старого мастера: {exc}')
        add_to_queue({
            'uid': ticket.get('uid'),
            'source': ticket.get('source') or 'Заявки',
            'type': 'assign',
            'data': {'master': ''},
        })
        changed += 1
    if changed:
        publish_caches(tickets)
        logger.info(f'Сняты старые мастера Антон и Руслан: {changed}')
    try:
        with open(flag, 'w', encoding='utf-8') as handle:
            handle.write(str(changed))
    except Exception as exc:
        logger.warning(f'Отметка о старых мастерах не сохранилась: {exc}')

def column_index(header, needles, default):
    for index, title in enumerate(header or []):
        text = str(title or '').strip().lower().replace('\xa0', ' ')
        if all(needle in text for needle in needles):
            return index
    return default

def is_quota_error(exc):
    text = str(exc)
    return '429' in text or 'Quota exceeded' in text or 'RATE_LIMIT' in text

def load_darks_reference(force=False):
    global darks_ref, _darks_loaded_at
    if darks_ref and not force and time.time() - _darks_loaded_at < 30:
        return darks_ref
    try:
        sheet_client = get_sheet_client()
        worksheet = sheet_client.worksheet("Дарксторы")
        rows = worksheet.get_all_values()
        fresh = {}
        if len(rows) > 1:
            header = rows[0]
            i_address = column_index(header, ['адрес'], 1)
            i_name = column_index(header, ['название'], column_index(header, ['наименование'], -1))
            i_direction = column_index(header, ['направ'], 2)
            i_coords = column_index(header, ['коорд'], 3)
            i_master = column_index(header, ['мастер'], 7)
            i_tg = column_index(header, ['тг', 'id'], 8)
            for row in rows[1:]:
                if not row or not str(row[0]).strip():
                    continue
                darks_num = str(row[0]).strip()
                def cell(index):
                    return row[index].strip() if 0 <= index < len(row) and row[index] else ''
                fresh[darks_num] = {
                    'address': cell(i_address),
                    'name': cell(i_name),
                    'direction': cell(i_direction),
                    'coords': cell(i_coords),
                    'curators': cell(4),
                    'curator_ids': cell(6),
                    'master': cell(i_master),
                    'master_tg': cell(i_tg),
                }
                ids_text = fresh[darks_num]['curator_ids']
                for token in re.findall(r'\d{6,}', cell(4) + ' ' + cell(6)):
                    if token not in ids_text:
                        ids_text = (ids_text + ', ' + token).strip(', ')
                fresh[darks_num]['curator_ids'] = ids_text
        if fresh:
            darks_ref = fresh
            _darks_loaded_at = time.time()
            db.mirror_darks(darks_ref)
    except Exception as e:
        logger.error(f"Ошибка загрузки Дарксторов: {e}")
        if is_quota_error(e):
            raise
    return darks_ref

def enrich_tickets(tickets):
    if not darks_ref:
        load_darks_reference()
    for ticket in tickets or []:
        info = darks_ref.get(str(ticket.get('darks') or '').strip()) or {}
        if info.get('address'):
            ticket['address'] = info['address']
        if info.get('coords'):
            ticket['coords'] = info['coords']
        current = (info.get('direction') or '').strip()
        if current:
            ticket['direction'] = current
    try:
        attach_iot(tickets)
    except Exception as exc:
        logger.warning(f'IoT к заявкам не подставился: {exc}')
    return tickets

def parse_created_date(date_str):
    if not date_str:
        return None
    date_str = str(date_str).strip()
    try:
        match = re.match(r'(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})', date_str)
        if match:
            return MSK.localize(datetime(*map(int, match.groups())))
        match = re.match(r'(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})(?::(\d{2}))?', date_str)
        if match:
            return MSK.localize(datetime(int(match[3]), int(match[2]), int(match[1]), int(match[4]), int(match[5]), int(match[6] or 0)))
    except ValueError:
        return None
    return None

def get_hours_since(created_str):
    if not created_str:
        return 0
    created = parse_created_date(created_str)
    if not created:
        return 0
    delta = get_msk_now() - created
    return max(0, round(delta.total_seconds() / 3600, 1))

def generate_ticket_id(date_str):
    if not date_str:
        return None
    try:
        date_obj = parse_created_date(date_str)
        if not date_obj:
            return None
        date_part = date_obj.strftime('%d%m%y')
        random_part = str(secrets.randbelow(10**14)).zfill(14)
        return f"{date_part}-{random_part}"
    except:
        return None

_xdevice_lock = threading.Lock()
_xdevice_points = {}
_xdevice_loaded_at = 0
_xdevice_error = ""
_xdevice_started = False

def xdevice_token():
    token = (os.environ.get("XDEVICE_TOKEN") or "").strip()
    if token:
        return token
    path = "/data/xdevice_token.txt"
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    return ""

def normalize_iot(value):
    text = str(value or '').strip().lower().replace('ё', 'е')
    text = text.replace('–', '-').replace('—', '-').replace('\xa0', ' ')
    return re.sub(r'^iot[\s\-_]*', '', text).strip()

def iot_tokens(value):
    raw = str(value or '').strip().lower().replace('ё', 'е')
    raw = raw.replace('–', '-').replace('—', '-').replace('\xa0', ' ')
    tokens = []
    if raw:
        tokens.append(raw)
    stripped = re.sub(r'^iot[\s\-_]*', '', raw).strip()
    if stripped and stripped not in tokens:
        tokens.append(stripped)
    for match in re.findall(r'\d{2}\s*-\s*\d{3,6}', stripped or raw):
        token = re.sub(r'\s+', '', match)
        if token not in tokens:
            tokens.append(token)
    compact = re.sub(r'[^0-9a-zа-я]', '', stripped or raw)
    if compact and compact not in tokens:
        tokens.append(compact)
    digits = re.sub(r'\D', '', stripped or raw)
    if 4 <= len(digits) <= 12 and digits not in tokens:
        tokens.append(digits)
    return tokens

def load_xdevice_objects(token):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    items = []
    seen = set()
    offset = 0
    total = None
    deadline = time.monotonic() + 40
    for _ in range(50):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Не успели прочитать список модулей IoT")
        params = {"limit": 5000}
        if offset:
            params["offset"] = offset
        response = requests.get(XDEVICE_URL, params=params, headers=headers, timeout=min(remaining, 15))
        if offset and total is None and response.status_code in (400, 422):
            return items
        response.raise_for_status()
        payload = response.json()
        page = payload
        if isinstance(payload, dict):
            page = next((payload[key] for key in ('items', 'data', 'objects', 'result', 'rows')
                         if isinstance(payload.get(key), list)), None)
        if not isinstance(page, list):
            raise RuntimeError("Ответ IoT не список")
        if not page:
            return items
        added = 0
        for obj in page:
            if not isinstance(obj, dict):
                continue
            key = str(obj.get('id') or obj.get('_id') or obj.get('objectId') or '') or json.dumps(obj, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            items.append(obj)
            added += 1
        declared_total = payload.get('total') if isinstance(payload, dict) else None
        if str(declared_total).isdigit():
            total = int(declared_total)
        if total is not None and len(items) >= total:
            return items
        if not added:
            if total is not None and len(items) < total:
                raise RuntimeError("Поставщик вернул повторную страницу списка IoT")
            return items
        offset += len(page)
    raise RuntimeError("Достигнут предел страниц списка модулей IoT")


def refresh_xdevice_points(force=False):
    global _xdevice_points, _xdevice_loaded_at, _xdevice_error
    now_ts = time.time()
    if not force and _xdevice_points and now_ts - _xdevice_loaded_at < XDEVICE_TTL:
        return
    token = xdevice_token()
    if not token:
        _xdevice_error = "В настройках сервера нет ключа XDEVICE_TOKEN"
        return
    if not _xdevice_lock.acquire(timeout=50):
        return
    try:
        if not force and _xdevice_points and time.time() - _xdevice_loaded_at < XDEVICE_TTL:
            return
        items = load_xdevice_objects(token)
        points = {}
        for obj in items:
            if not isinstance(obj, dict):
                continue
            state = obj.get("state") or {}
            lat, lon = find_coords(obj)
            point = {
                "lat": lat,
                "lon": lon,
                "online": bool(state.get("online")) if isinstance(state, dict) else False,
                "name": str(obj.get("name") or ""),
                "at": (state.get("time") if isinstance(state, dict) else 0) or 0,
                "object_id": str(obj.get("id") or obj.get("_id") or obj.get("objectId") or ""),
                "lock": bool(state.get("lock")) if isinstance(state, dict) else False,
            }
            if not point["object_id"] and lat is None:
                continue
            keys = set()
            for field in (obj.get("name"), obj.get("title"), obj.get("label"), obj.get("id"), obj.get("_id"), obj.get("description")):
                keys.update(iot_tokens(field))
            tags = obj.get("tags")
            if isinstance(tags, list):
                for tag in tags:
                    if isinstance(tag, str):
                        keys.update(iot_tokens(tag))
            for key in keys:
                if key:
                    points[key] = point
        _xdevice_points = points
        _xdevice_loaded_at = time.time()
        _xdevice_error = ""
        remember_points_bulk(points)
        logger.info(f"Точки IoT обновлены: {len(items)} модулей, с координатами {len(set(id(p) for p in points.values()))}")
    except Exception as exc:
        _xdevice_error = "Точки IoT не обновились"
        logger.warning(f"Точки IoT не обновились: {exc}")
    finally:
        _xdevice_lock.release()

def xdevice_loop():
    while True:
        refresh_xdevice_points(force=True)
        time.sleep(XDEVICE_TTL)

def ensure_xdevice_loop():
    global _xdevice_started
    if _xdevice_started:
        return
    _xdevice_started = True
    threading.Thread(target=xdevice_loop, daemon=True).start()

def coord_number(value):
    try:
        if value is None or value == '':
            return None
        if isinstance(value, str):
            value = value.replace(',', '.').strip()
        number = float(value)
    except (TypeError, ValueError):
        return None
    if abs(number) >= 1000:
        scaled = number / 1000000.0
        if abs(scaled) <= 180:
            number = scaled
    if abs(number) < 1 or abs(number) > 180:
        return None
    return number

_LAT_KEYS = {
    'lat', 'latitude', 'gps-latitude', 'coord-latitude', 'last_valid_lat',
    'last_lat', 'lastlat', 'last_latitude', 'prev_lat', 'gps_lat', 'gpslat',
}
_LON_KEYS = {
    'lon', 'lng', 'longitude', 'gps-longitude', 'coord-longitude', 'last_valid_lon',
    'last_lon', 'lastlon', 'last_longitude', 'prev_lon', 'gps_lon', 'gps_lng', 'gpslng',
}

def coord_pair(text):
    parts = re.findall(r'-?\d+(?:[.,]\d+)?', str(text or ''))
    if len(parts) < 2:
        return None
    first = coord_number(parts[0])
    second = coord_number(parts[1])
    if first is None or second is None:
        return None
    if 40 <= abs(first) <= 80 and 20 <= abs(second) <= 180:
        return first, second
    if 40 <= abs(second) <= 80 and 20 <= abs(first) <= 180:
        return second, first
    return first, second

def find_coords(node, depth=0):
    if depth > 6 or node is None:
        return None, None
    if isinstance(node, dict):
        lat = lon = None
        named = str(node.get('name') or node.get('key') or '').strip().lower()
        if named in _LAT_KEYS or named in _LON_KEYS:
            parsed = coord_number(node.get('value'))
            if parsed is None:
                parsed = coord_number(node.get('val'))
            if named in _LAT_KEYS and parsed is not None:
                lat = parsed
            elif named in _LON_KEYS and parsed is not None:
                lon = parsed
        for key, value in node.items():
            name = str(key).lower()
            if name in _LAT_KEYS or name in _LON_KEYS:
                parsed = coord_number(value)
                if name in _LAT_KEYS and parsed is not None:
                    lat = parsed
                elif name in _LON_KEYS and parsed is not None:
                    lon = parsed
            elif isinstance(value, str) and name in ('pos', 'position', 'location', 'coords', 'coordinates', 'gps'):
                pair = coord_pair(value)
                if pair:
                    lat, lon = pair
        if lat is not None and lon is not None:
            return lat, lon
        coords = node.get('coordinates')
        if isinstance(coords, (list, tuple)) and len(coords) >= 2 and not isinstance(coords[0], (list, dict)):
            first = coord_number(coords[0])
            second = coord_number(coords[1])
            if first is not None and second is not None:
                return second, first
        for value in node.values():
            found_lat, found_lon = find_coords(value, depth + 1)
            if found_lat is not None and found_lon is not None:
                return found_lat, found_lon
    elif isinstance(node, list):
        ordered = list(node[-80:])
        if len(node) > 80:
            ordered = list(node[:10]) + ordered
        best = None
        best_time = -1
        for value in ordered:
            found_lat, found_lon = find_coords(value, depth + 1)
            if found_lat is None or found_lon is None:
                continue
            stamp = 0
            if isinstance(value, dict):
                raw = value.get('time') or value.get('t') or value.get('ts') or value.get('timestamp') or 0
                try:
                    stamp = float(raw)
                except (TypeError, ValueError):
                    stamp = 0
            if best is None or stamp >= best_time:
                best = (found_lat, found_lon)
                best_time = stamp
        if best:
            return best
    return None, None

def fetch_object_coords(object_id):
    token = xdevice_token()
    if not token or not object_id:
        return None, None
    try:
        response = requests.get(
            XDEVICE_URL.rstrip('/') + '/' + str(object_id),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=6,
        )
        response.raise_for_status()
        return find_coords(response.json())
    except Exception as exc:
        logger.warning(f"Карточка IoT {object_id} не открылась: {exc}")
        return None, None

def fetch_packet_coords(object_id):
    """Последняя точка из истории, если модуль давно не в сети и в карточке координат нет."""
    token = xdevice_token()
    if not token or not object_id:
        return None, None
    now_ms = int(time.time() * 1000)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    for days in (30,):
        try:
            response = requests.get(
                XDEVICE_URL.rstrip('/') + '/' + str(object_id) + '/packets',
                params={'from': now_ms - days * 86400000, 'to': now_ms, 'limit': 40},
                headers=headers,
                timeout=8,
            )
            if response.status_code != 200 or len(response.content) > 2000000:
                continue
            lat, lon = find_coords(response.json())
            if lat is not None and lon is not None:
                return lat, lon
        except Exception as exc:
            logger.warning(f"История IoT {object_id} не открылась: {exc}")
            return None, None
    return None, None

def lookup_bike_point(iot):
    ensure_xdevice_loop()
    refresh_xdevice_points(force=False)
    key = normalize_iot(iot)
    if not key and not iot_tokens(iot):
        return None
    point = None
    for token in iot_tokens(iot):
        point = _xdevice_points.get(token)
        if point:
            break
    if point is None:
        return None
    if point.get('lat') is None or point.get('lon') is None:
        lat, lon = fetch_object_coords(point.get('object_id'))
        if lat is not None and lon is not None:
            point['lat'] = lat
            point['lon'] = lon
    if point.get('lat') is None or point.get('lon') is None:
        lat, lon = fetch_packet_coords(point.get('object_id'))
        if lat is not None and lon is not None:
            point['lat'] = lat
            point['lon'] = lon
            point['from_history'] = True
    if point.get('lat') is not None and point.get('lon') is not None:
        remember_point(iot, point['lat'], point['lon'], 0 if point.get('from_history') else point.get('at'))
    return point

IOT_POINTS_FILE = 'iot_points.json'
_iot_points_cache_lock = threading.Lock()

def remember_points_bulk(points):
    with _iot_points_cache_lock:
        saved = read_cache(IOT_POINTS_FILE) or {}
        if not isinstance(saved, dict):
            saved = {}
        changed = False
        for key, point in (points or {}).items():
            if not key or not isinstance(point, dict):
                continue
            if point.get('lat') is None or point.get('lon') is None:
                continue
            row = {'lat': point['lat'], 'lon': point['lon'], 'at': point.get('at') or 0}
            if saved.get(key) != row:
                saved[key] = row
                changed = True
        if changed:
            path = get_cache_path(IOT_POINTS_FILE)
            temporary = path + '.tmp'
            try:
                with open(temporary, 'w', encoding='utf-8') as handle:
                    json.dump(saved, handle, ensure_ascii=False)
                os.replace(temporary, path)
            except OSError as exc:
                logger.warning('Не удалось сохранить точки IoT: %s', exc)

def remember_point(iot, lat, lon, at=0):
    if lat is None or lon is None:
        return
    row = {'lat': lat, 'lon': lon, 'at': at or 0}
    remember_points_bulk({token: row for token in iot_tokens(iot)})

def remembered_point(iot):
    saved = read_cache(IOT_POINTS_FILE) or {}
    if not isinstance(saved, dict):
        return None
    for token in iot_tokens(iot):
        row = saved.get(token)
        if isinstance(row, dict) and row.get('lat') is not None and row.get('lon') is not None:
            return row
    return None

def yandex_map_url(lat, lon):
    return f'https://yandex.ru/maps/?ll={lon},{lat}&pt={lon},{lat}&z=16&l=map'

def resolve_ticket_iot(iot, darks, gos):
    if normalize_iot(iot):
        return iot
    key = normalize_gos(gos)
    if not key:
        return ''
    try:
        mapping = bike_lookup()
    except Exception as exc:
        logger.warning(f'База вело для карты: {exc}')
        return ''
    direct = mapping.get((str(darks or '').strip(), key))
    if direct and direct.get('iot'):
        return direct['iot']
    for plate_key, item in mapping.items():
        if plate_key[1] == key and item.get('iot'):
            return item['iot']
    return ''

def normalize_gos(value):
    return re.sub(r'[^0-9A-Za-zА-Яа-я]', '', str(value or '')).upper()

_bike_lookup_cache = {'ts': 0, 'by_dark_gos': {}}
_bike_type_cache = {'ts': 0, 'by_gos': {}, 'supplier': {}}
_bike_rows_cache = {'ts': 0, 'rows': []}

def sheet_col(header, titles, fallback):
    wanted = {title.lower() for title in titles}
    for index, cell in enumerate(header or []):
        if str(cell).strip().lower() in wanted:
            return index
    return fallback

_fleet_read_lock=threading.Lock()
_fleet_source=None

def load_bike_rows(max_age=5):
    global _fleet_source
    with _fleet_read_lock:
        if _bike_rows_cache['rows'] and time.time()-_bike_rows_cache['ts']<min(5,max_age):
            return _bike_rows_cache['rows']
        if _fleet_source is None:
            _fleet_source=get_gspread_client().open_by_key(IOT_VEHICLES_SHEET_ID)
        raw=_fleet_source.values_get("'Учет вело ВВ'!A:H").get('values',[])
        if len(raw)<2 or raw[0][:5]!=['Номер рамы','Гос номер','IoT','Адрес','Дарк']:
            raise ValueError('Проверьте структуру учёта ВВ')
        rows=[raw[0][:5]+['Тип вело','Направление','Прошивка','Компания']]
        for r in raw[1:]:
            v=(r+['']*8)[:8]
            sn=v[0].strip().upper()
            kind=('Красный' if sn.startswith('275') else 'Аймико' if sn.startswith('201220251') else
                  'Джетсон' if sn.startswith('IKI') else 'Монстр' if sn else '')
            rows.append(v[:5]+[kind,darks_ref.get(v[4].strip(),{}).get('direction',''),'',v[7]])
        _bike_rows_cache.update(rows=rows,ts=time.time())
        return rows

def bike_lookup():
    now_ts = time.time()
    if _bike_lookup_cache['by_dark_gos'] and now_ts - _bike_lookup_cache['ts'] < 5:
        return _bike_lookup_cache['by_dark_gos']
    mapping = {}
    try:
        rows = load_bike_rows()
        for row in rows[1:]:
            gos = normalize_gos(row[1] if len(row) > 1 else '')
            darks = row[4].strip() if len(row) > 4 else ''
            if not gos or not darks:
                continue
            mapping[(darks, gos)] = {
                'serial': row[0].strip() if row else '',
                'gos': (row[1] if len(row) > 1 else '').strip(),
                'iot': (row[2] if len(row) > 2 else '').strip(),
                'bike_type': (row[5] if len(row) > 5 else '').strip(),
            }
        _bike_lookup_cache['by_dark_gos'] = mapping
        _bike_lookup_cache['ts'] = now_ts
    except Exception as e:
        logger.error(f'Ошибка чтения базы вело: {e}')
        if is_quota_error(e):
            raise
    return _bike_lookup_cache['by_dark_gos']

def fill_old_bike(tickets):
    mapping = bike_lookup()
    for ticket in tickets or []:
        bike = mapping.get((str(ticket.get('darks') or ''), normalize_gos(ticket.get('gos'))))
        if not bike:
            continue
        ticket['old_serial'] = bike['serial']
        ticket['old_gos'] = bike['gos']
        ticket['old_iot'] = bike['iot']
        ticket['old_bike_type'] = bike.get('bike_type') or ''

def ticket_label(ticket):
    gos = ((ticket or {}).get('gos') or '').strip()
    if gos:
        return gos
    return (ticket or {}).get('type') or 'Заявка'

def evacuation_reason(ticket):
    note = ((ticket or {}).get('note') or '').strip()
    for line in reversed(note.splitlines()):
        if 'ЭВАКУАЦИЯ' in line.upper():
            text = line.split(':', 1)[-1].strip()
            if text:
                return text
    return ((ticket or {}).get('desc') or '').strip()

def notify_dark_event(darks, text, uid='', event=''):
    if not darks or not text:
        return
    body = {'darks': str(darks), 'text': text, 'uid': uid, 'event': event}
    generation = ''
    if event != 'replaced':
        generation = (request.headers.get('X-Operation-ID') if has_request_context() else '') or read_queue().get('event_generation', {}).get(uid, '')
    body['event_id'] = secure_operation_key(json.dumps([body, generation], sort_keys=True))
    key = body['event_id']
    if operation_journal.register('notification', key, body) != 'done':
        threading.Thread(target=retry_notifications, daemon=True).start()


def retry_notifications():
    with data_file_lock('curator-notifications', blocking=False) as acquired:
        if not acquired:
            return
        for key, body, _ in operation_journal.pending('notification'):
            try:
                result = requests.post(f'{BOT_API_URL}/notify_event', json=body, timeout=12).json()
                if result.get('uncertain'):
                    raise ValueError('Telegram не подтвердил получение. Проверьте доставку куратору.')
                if result.get('recipients') == 0:
                    raise ValueError('У даркстора нет получателей. Проверьте привязку куратора.')
                if not result.get('success') or not (result.get('confirmed') or result.get('count')):
                    raise ValueError('Нет подтверждения доставки от Telegram')
                operation_journal.mark('notification', key, 'done')
            except (requests.RequestException, ValueError) as exc:
                operation_journal.mark('notification', key, 'pending', str(exc))


RATINGS_FILE = os.path.join(CACHE_DIR, "ratings.json")
_rating_lock = threading.Lock()

def load_ratings():
    data = _read_json(RATINGS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get('asked'), dict):
        data['asked'] = {}
    if not isinstance(data.get('items'), list):
        data['items'] = []
    if not isinstance(data.get('sheet'), list):
        data['sheet'] = []
    return data

def save_ratings(data):
    _write_json(RATINGS_FILE, data)

def master_open_at(master, darks):
    left = []
    admin = get_admin_cache() or {}
    for direction in (admin.get('directions') or {}).values():
        for ticket in direction.get('tickets') or []:
            if str(ticket.get('darks')) != str(darks):
                continue
            if not same_master(ticket.get('master'), master):
                continue
            if ticket.get('status') in ('supply', 'pickup', 'gai'):
                continue
            if is_active_status(ticket.get('status')):
                left.append(ticket.get('uid'))
    return left

def maybe_ask_rating(darks, master):
    if not darks or not master:
        return
    if clean_name(master) in ('iot-мастер', 'iot'):
        return
    left = master_open_at(master, darks)
    if left:
        logger.info(f'Оценка ждёт: у {master} на дарксторе {darks} ещё {len(left)} заявок')
        return
    day = get_msk_now().strftime('%Y-%m-%d')
    key = f'{day}|{darks}|{clean_name(master)}'
    info = (darks_ref or {}).get(str(darks)) or {}
    with _rating_lock:
        data = load_ratings()
        asked = data.get('asked') or {}
        if key in asked:
            return
        token = secrets.token_hex(4)
        asked[token] = {
            'key': key,
            'darks': str(darks),
            'master': master,
            'day': day,
            'address': info.get('address') or '',
        }
        asked[key] = token
        data['asked'] = asked
        save_ratings(data)
    def run():
        ok = False
        for _attempt in range(2):
            try:
                response = requests.post(
                    f'{BOT_API_URL}/ask_rating',
                    json={
                        'token': token,
                        'darks': str(darks),
                        'master': master,
                        'address': info.get('address') or '',
                    },
                    timeout=12,
                )
                body = {}
                try:
                    body = response.json() if response.content else {}
                except Exception:
                    body = {}
                ok = response.status_code == 200 and int(body.get('count') or 0) > 0
                if ok:
                    logger.info(f'Оценка ушла куратору {darks}, мастер {master}, получателей {body.get("count")}')
                    break
                logger.warning(f'Оценка не ушла: {response.status_code} {str(body)[:180]}')
            except Exception as exc:
                logger.warning(f'Оценка не ушла: {exc}')
            time.sleep(2)
        if ok:
            return
        with _rating_lock:
            stored = load_ratings()
            asked_now = stored.get('asked') or {}
            asked_now.pop(key, None)
            asked_now.pop(token, None)
            stored['asked'] = asked_now
            save_ratings(stored)
    threading.Thread(target=run, daemon=True).start()

def flush_rating_sheet():
    with _rating_lock:
        stored = load_ratings()
        pending = list(stored.get('sheet') or [])
    if not pending:
        return
    try:
        book = get_sheet_client()
        try:
            sheet = book.worksheet('Оценки кураторов')
        except Exception:
            sheet = book.add_worksheet('Оценки кураторов', rows=2000, cols=8)
            sheet.update(
                values=[['Дата', 'Время', 'Даркстор', 'Адрес', 'Мастер', 'Оценка', 'Комментарий', 'Куратор']],
                range_name='A1:H1',
            )
        rows = []
        for item in pending:
            day = item.get('day') or ''
            try:
                day = datetime.strptime(day, '%Y-%m-%d').strftime('%d.%m.%Y')
            except ValueError:
                pass
            rows.append([
                day,
                item.get('time') or '',
                item.get('darks') or '',
                item.get('address') or '',
                item.get('master') or '',
                item.get('score') or '',
                item.get('comment') or '',
                item.get('curator') or '',
            ])
        sheet.append_rows(rows, value_input_option='RAW')
    except Exception as exc:
        logger.warning(f'Оценки не записались в таблицу: {exc}')
        return
    with _rating_lock:
        stored = load_ratings()
        left = stored.get('sheet') or []
        stored['sheet'] = left[len(pending):] if len(left) >= len(pending) else []
        save_ratings(stored)

def rating_on_day(item):
    text = str((item or {}).get('day') or (item or {}).get('date_ru') or '')[:10]
    for pattern in ('%Y-%m-%d', '%d.%m.%Y'):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None

def master_rating_value(name, start=None, end=None):
    latest = {}
    fallback = {}
    for item in load_ratings().get('items') or []:
        if not same_master(item.get('master'), name):
            continue
        try:
            score = int(item.get('score'))
        except (TypeError, ValueError):
            continue
        key = (item.get('day'), str(item.get('darks')), item.get('chat_id') or item.get('curator'))
        fallback[key] = score
        day = rating_on_day(item)
        if start and end and day and not (start <= day <= end):
            continue
        if start and end and day:
            latest[key] = score
    chosen = latest or fallback
    if not chosen:
        return None
    return round(sum(chosen.values()) / len(chosen), 1)

def rating_same_person(row, token, chat_id, day, darks, master):
    if (row.get('chat_id') or '') != chat_id:
        return False
    if row.get('token') == token:
        return True
    return (
        row.get('day') == day
        and str(row.get('darks')) == str(darks)
        and row.get('master') == master
    )

@app.route('/api/service_rating', methods=['POST'])
def api_service_rating():
    if not bot_hook_ok():
        return jsonify({'success': False, 'error': 'Нет доступа'}), 403
    body = request.json or {}
    token = (body.get('token') or '').strip()
    comment = (body.get('comment') or '').strip()
    comment_only = bool(body.get('comment_only'))
    curator = (body.get('curator') or '').strip()
    chat_id = str(body.get('chat_id') or '').strip()
    try:
        score = int(body.get('score') or 0)
    except (TypeError, ValueError):
        score = 0
    if not token:
        return jsonify({'success': False, 'error': 'Нет оценки'})
    with _rating_lock:
        stored = load_ratings()
        ask = (stored.get('asked') or {}).get(token)
        if not isinstance(ask, dict):
            return jsonify({'success': False, 'error': 'Запрос устарел'})
        now = get_msk_now()
        day = ask.get('day') or now.strftime('%Y-%m-%d')
        darks = ask.get('darks') or ''
        master = ask.get('master') or ''
        items = list(stored.get('items') or [])
        existing = None
        for row in items:
            if rating_same_person(row, token, chat_id, day, darks, master):
                existing = row
                break
        if comment_only:
            if not existing:
                return jsonify({'success': False, 'error': 'Сначала поставьте оценку'})
            if existing.get('comment'):
                return jsonify({'success': False, 'error': 'Комментарий уже записан', 'already': True})
            if len(comment) < 3:
                return jsonify({'success': False, 'error': 'Напишите комментарий'})
            existing['comment'] = comment
            existing['curator'] = curator or existing.get('curator') or chat_id
            stored.setdefault('sheet', []).append(dict(existing))
            stored['sheet'] = stored['sheet'][-200:]
            save_ratings(stored)
            need_comment = False
            score = existing.get('score') or score
        else:
            if score < 1 or score > 5:
                return jsonify({'success': False, 'error': 'Нет оценки'})
            if existing:
                return jsonify({'success': False, 'error': 'Оценка уже принята', 'already': True})
            item = {
                'token': token,
                'day': day,
                'time': now.strftime('%H:%M'),
                'darks': darks,
                'address': ask.get('address') or '',
                'master': master,
                'score': score,
                'comment': comment,
                'curator': curator or chat_id,
                'chat_id': chat_id,
                'date_ru': now.strftime('%d.%m.%Y'),
            }
            items.append(item)
            stored['items'] = items[-500:]
            need_comment = score < 5
            if not need_comment:
                stored.setdefault('sheet', []).append(item)
                stored['sheet'] = stored['sheet'][-200:]
            save_ratings(stored)
    if not need_comment:
        threading.Thread(target=flush_rating_sheet, daemon=True).start()
    return jsonify({'success': True, 'score': score, 'need_comment': need_comment})

def supplier_of(gos_value):
    return (_bike_type_cache.get('supplier') or {}).get(normalize_gos(gos_value), '')

def get_bike_type_by_gos_map():
    now_ts = time.time()
    if _bike_type_cache['by_gos'] and now_ts - _bike_type_cache['ts'] < 5:
        return _bike_type_cache['by_gos']
    mapping = {}
    suppliers = {}
    try:
        rows = load_bike_rows()
        header = rows[0] if rows else []
        gos_i = sheet_col(header, ['гос номер', 'госномер'], 1)
        kind_i = sheet_col(header, ['тип вело'], 5)
        company_i = sheet_col(header, ['компания', 'поставщик'], 8)
        for row in rows[1:]:
            gos = normalize_gos(row[gos_i] if len(row) > gos_i else '')
            kind = row[kind_i].strip() if len(row) > kind_i else ''
            company = row[company_i].strip() if len(row) > company_i else ''
            if gos and kind:
                mapping[gos] = kind
            if gos and company:
                suppliers[gos] = company
        _bike_type_cache['by_gos'] = mapping
        _bike_type_cache['supplier'] = suppliers
        _bike_type_cache['ts'] = now_ts
    except Exception as e:
        logger.error(f"Ошибка чтения типов вело: {e}")
        if is_quota_error(e):
            raise
    return _bike_type_cache['by_gos']

def _read_tickets_from_google(strict=True, duplicates=None):
    with data_file_lock('ticket-import'):
        return read_ticket_sheets(strict, duplicates)


def ticket_header_rows(rows, source, column, strict=True):
    if source == 'Заявки бот' and rows and _sheet_cell(rows[0], 0).isdigit() and _sheet_cell(rows[0], 1):
        uid = _sheet_cell(rows[0], column)
        if re.fullmatch(r'[0-9]{6}-[0-9]+', uid) or (not uid and parse_created_date(_sheet_cell(rows[0], 5))):
            return 0
    header = _sheet_cell(rows[0], column).lower() if rows else ''
    if strict and not any(term in header for term in ('номер', 'id', 'идентификатор', '№', 'заявк', 'обращен')):
        raise ValueError(f'В листе «{source}» не подтверждён столбец номера заявки. Сверка остановлена.')
    return 1


def read_ticket_sheets(strict, duplicates=None):
    global darks_ref
    sheet_client = get_sheet_client()
    tickets = []
    darks_ref = load_darks_reference()
    bike_types = get_bike_type_by_gos_map()
    
    for sheet_name in ('Заявки', 'Заявки бот'):
        try:
            worksheet = sheet_client.worksheet(sheet_name)
            rows = worksheet.get_all_values()
            offset = ticket_header_rows(rows, sheet_name, 10, strict)
            if len(rows) > offset:
                for idx, row in enumerate(rows[offset:], start=offset + 1):
                    if len(row) < 6 or not row[0].strip():
                        continue
                    if row[0].strip() in ('Номер дарка', 'Номер_дарка'):
                        continue
                    darks_num = row[0].strip()
                    status_raw = row[7].strip() if len(row) > 7 else ''
                    note = row[9].strip() if len(row) > 9 else ''
                    if status_raw == 'Вело отсутствует' and 'вело отсутствует' not in note.casefold():
                        note = '\n'.join(filter(None, (note, 'Вело отсутствует')))
                
                    if status_raw in ['Выполнено', '✅ Выполнено', 'done']:
                        status = 'done'
                    elif status_raw in ['🔵 Доделать', 'Доделать']:
                        status = 'todo'
                    elif status_raw in ['⏹️ Обработано', 'Обработано', 'Вело отсутствует']:
                        status = 'processed'
                    elif status_raw in ['🔧 Эвакуация', 'Эвакуация']:
                        status = 'evacuation'
                    elif status_raw in ['Поставка', 'supply']:
                        status = 'supply'
                    elif status_raw in ['Вывоз', 'pickup']:
                        status = 'pickup'
                    elif status_raw in ['Замена ГАИ', 'gai']:
                        status = 'gai'
                    else:
                        status = 'pending'
                
                    is_done = status == 'done'
                    created_str = row[5].strip() if len(row) > 5 else ''
                    timer_from = row[14].strip() if len(row) > 14 else ''
                    hours_since = get_hours_since(timer_from or created_str)
                    bike_type = row[1].strip() if len(row) > 1 else ''
                    bike_subtype = row[8].strip() if len(row) > 8 else ''
                    gos_value = row[3].strip() if len(row) > 3 else ''
                    if bike_type == 'Электровелосипед':
                        display_type = bike_types.get(normalize_gos(gos_value)) or 'Неопределен тип вело, ошибка в гос номере'
                    elif bike_subtype:
                        display_type = bike_subtype
                    else:
                        display_type = bike_type or 'Не указан'
                    supplier = supplier_of(gos_value)
                    uid = row[10].strip() if len(row) > 10 else ''
                    if not uid and created_str:
                        uid = generate_ticket_id(created_str)
                        if uid:
                            try:
                                worksheet.update_cell(idx, 11, uid)
                                if worksheet.cell(idx, 11).value != uid:
                                    raise ValueError('Google не подтвердил номер заявки')
                            except Exception:
                                raise RuntimeError(f'Не подтверждён номер заявки в {sheet_name}, строка {idx}')
                    written = row[11].strip() if len(row) > 11 else ''
                    direction = (darks_ref.get(darks_num) or {}).get('direction') or written
                    display_desc = row[2].strip() if len(row) > 2 else ''
                    if status == 'todo' and note and 'ЗАБРАЛИ:' in note:
                        match = re.search(r'ЗАБРАЛИ:\s*(\d+)', note)
                        if match:
                            count = match.group(1)
                            display_desc = f'Вернуть {count} АКБ (забирали на ремонт)'
                
                    evac_reason = ''
                    if status == 'evacuation':
                        if note and not note.startswith('ЭВАКУАЦИЯ:'):
                            note = f'ЭВАКУАЦИЯ: {note}'
                        evac_reason = evacuation_reason({'note': note, 'desc': display_desc})
                
                    tickets.append({
                        'source': sheet_name,
                        'darks': darks_num,
                        'type': bike_type,
                        'bike_type': display_type,
                        'bike_subtype': bike_subtype,
                        'supplier': supplier,
                        'desc': display_desc,
                        'gos': gos_value,
                        'contact': row[4].strip() if len(row) > 4 else '',
                        'created': created_str,
                        'timer_from': timer_from,
                        'hours_since': hours_since,
                        'master': row[6].strip() if len(row) > 6 else '',
                        'status': status,
                        'note': note,
                        'evac_reason': evac_reason,
                        'uid': uid,
                        'row_index': idx,
                        'address': darks_ref.get(darks_num, {}).get('address', ''),
                        'direction': direction,
                        'coords': darks_ref.get(darks_num, {}).get('coords', ''),
                        'sent_date': '',
                        'is_done': is_done,
                        'is_active': not is_done,
                        'parts': row[9].strip() if len(row) > 9 else '',
                        'display_desc': display_desc
                    })
                    apply_transit_meta(tickets[-1])
        except Exception as e:
            logger.error(f"Ошибка чтения '{sheet_name}': {e}")
            raise

    try:
        worksheet = sheet_client.worksheet("Импорт М4")
        rows = worksheet.get_all_values()
        if strict:
            ticket_header_rows(rows, "Импорт М4", 1)
        if len(rows) > 1:
            for idx, row in enumerate(rows[1:], start=2):
                if len(row) < 2 or not str(row[1]).strip():
                    continue
                obj = row[4].strip() if len(row) > 4 else ''
                darks_match = re.search(r'^(\d{4})', obj)
                darks_num = darks_match.group(1) if darks_match else ''
                model = row[8].strip() if len(row) > 8 else ''
                bike_type = 'Не указан'
                if 'Электровелосипед' in model or 'электро' in model:
                    bike_type = 'Электровелосипед'
                elif 'Аккумуляторная батарея' in model or 'аккумуляторная' in model or '🔋' in model:
                    bike_type = 'Аккумуляторная батарея'
                elif 'Зарядное устройство' in model or 'зарядное' in model:
                    bike_type = 'Зарядное устройство'
                elif 'Багажник' in model:
                    bike_type = 'Багажник'
                elif 'Номерной знак' in model:
                    bike_type = 'Номерной знак'
                elif 'IoT' in model:
                    bike_type = 'IoT'
                gos = row[9].strip() if len(row) > 9 else ''
                display_type = bike_type
                if bike_type == 'Электровелосипед':
                    display_type = bike_types.get(normalize_gos(gos)) or 'Неопределен тип вело, ошибка в гос номере'
                uid = row[1].strip() if len(row) > 1 else ''
                status_raw = row[3].strip() if len(row) > 3 else ''
                status_l = row[11].strip() if len(row) > 11 else ''
                note = row[12].strip() if len(row) > 12 else ''
                if status_l == 'Вело отсутствует' and 'вело отсутствует' not in note.casefold():
                    note = '\n'.join(filter(None, (note, 'Вело отсутствует')))
                
                if status_raw == 'Решено' or status_l in ('Выполнено', '✅ Выполнено'):
                    status = 'done'
                    is_done = True
                elif status_l in ('Эвакуация', '🔧 Эвакуация'):
                    status = 'evacuation'
                    is_done = False
                    if note and not note.startswith('ЭВАКУАЦИЯ:'):
                        note = f'ЭВАКУАЦИЯ: {note}'
                elif status_l in ('Доделать', '🔵 Доделать'):
                    status = 'todo'
                    is_done = False
                elif status_l in ('Обработано', '⏹️ Обработано', 'Вело отсутствует'):
                    status = 'processed'
                    is_done = False
                else:
                    status = 'pending'
                    is_done = False
                created_str = row[6].strip() if len(row) > 6 else ''
                hours_since = get_hours_since(created_str)
                sent_date = row[13].strip() if len(row) > 13 else ''
                tickets.append({
                    'source': 'Импорт М4',
                    'darks': darks_num,
                    'type': bike_type,
                    'bike_type': display_type,
                    'supplier': supplier_of(gos),
                    'desc': row[7].strip() if len(row) > 7 else '',
                    'gos': gos,
                    'created': created_str,
                    'hours_since': hours_since,
                    'master': row[13].strip() if len(row) > 13 else '',
                    'status': status,
                    'note': note,
                    'uid': uid,
                    'row_index': idx,
                    'address': darks_ref.get(darks_num, {}).get('address', ''),
                    'direction': darks_ref.get(darks_num, {}).get('direction', ''),
                    'coords': darks_ref.get(darks_num, {}).get('coords', ''),
                    'sent_date': sent_date,
                    'is_done': is_done,
                    'is_active': not is_done,
                    'parts': row[12].strip() if len(row) > 12 else ''
                })
    except Exception as e:
        logger.error(f"Ошибка чтения 'Импорт М4': {e}")
        raise
    
    by_id = {}
    for ticket in tickets:
        if ticket.get('uid'):
            by_id.setdefault(ticket['uid'], []).append(ticket)
    conflicts = {
        uid: [{'source': t['source'], 'row': t['row_index'], 'status': t['status'], 'darks': t.get('darks', '')}
              for t in group]
        for uid, group in by_id.items() if len(group) > 1
    }
    if duplicates is not None:
        duplicates.update(conflicts)
    if conflicts != (read_cache('ticket_conflicts.json') or {}).get('conflicts', {}):
        if not write_cache('ticket_conflicts.json', {'conflicts': conflicts}):
            raise OSError('Не удалось сохранить список повторяющихся номеров заявок')
    tickets = [t for t in tickets if t.get('uid') not in conflicts]
    attach_iot(tickets)
    return tickets

def attach_iot(tickets):
    try:
        mapping = bike_lookup()
    except Exception as e:
        if is_quota_error(e):
            raise
        logger.error(f'Не удалось подставить IoT: {e}')
        return
    for ticket in tickets or []:
        bike = mapping.get((str(ticket.get('darks') or ''), normalize_gos(ticket.get('gos'))))
        if bike and bike.get('iot'):
            ticket['iot'] = bike['iot']

def store_ticket_memory(tickets, fresh=False):
    global _tickets_mem, _tickets_mem_at, uid_index
    _tickets_mem = list(tickets or [])
    uid_index = build_uid_index(_tickets_mem)
    if fresh:
        _tickets_mem_at = time.time()
    return _tickets_mem

def publish_caches(tickets):
    strip_cleared_masters(tickets)
    apply_pending_queue(tickets)
    enrich_tickets(tickets)
    save_admin_cache(tickets)
    for master in field_masters():
        master_tickets = [t for t in tickets if same_master(t.get('master'), master) and is_active_status(t.get('status'))]
        save_master_cache(master, master_tickets, '')

_last_google_import = 0

def _tickets_from_db(previous):
    rows = db.load_tickets()
    if not rows:
        return None
    for ticket in rows:
        ticket['hours_since'] = ticket_hours(ticket)
        ticket['is_done'] = ticket.get('status') == 'done'
        ticket['is_active'] = is_active_status(ticket.get('status'))
    merge_local_tickets(previous, rows)
    apply_pending_queue(rows)
    strip_cleared_masters(rows)
    enrich_tickets(rows)
    return rows

def get_tickets_from_sheets(force=False):
    """Рабочий список заявок. Сначала база, таблицу открываем только если базы нет."""
    global _sheet_backoff_until
    now = time.time()
    if _tickets_mem and not force and now - _tickets_mem_at < 120:
        return _tickets_mem
    if not _sheet_read_lock.acquire(blocking=False):
        return _tickets_mem
    try:
        now = time.time()
        if _tickets_mem and not force and now - _tickets_mem_at < 120:
            return _tickets_mem
        previous = list(_tickets_mem)
        rows = _tickets_from_db(previous)
        if rows:
            store_ticket_memory(rows, fresh=True)
            logger.info(f'Заявки взяты из базы: {len(rows)}')
            return _tickets_mem
        if now < _sheet_backoff_until:
            logger.info('Google ограничил чтение, берём прошлую копию')
            return _tickets_mem
        duplicates = {}
        tickets = _read_tickets_from_google(duplicates=duplicates)
        merge_local_tickets(previous, tickets)
        apply_pending_queue(tickets)
        strip_cleared_masters(tickets)
        db.mirror_tickets(tickets)
        tickets.extend(t for t in previous if t.get('uid') in duplicates)
        store_ticket_memory(tickets, fresh=True)
        logger.info(f'База недоступна, таблица прочитана: {len(tickets)} заявок')
        return _tickets_mem
    except Exception as e:
        if is_quota_error(e):
            _sheet_backoff_until = time.time() + 75
            logger.warning('Лимит Google. Пауза 75 секунд, работаем на прошлой копии.')
        else:
            logger.error(f'Ошибка чтения заявок: {e}')
        return _tickets_mem
    finally:
        _sheet_read_lock.release()

def import_new_tickets_from_google():
    """Забрать с таблицы только новые заявки. Старые статусы из таблицы не затирают базу."""
    global _last_google_import, _sheet_backoff_until
    now = time.time()
    if now < _sheet_backoff_until or now - _last_google_import < 60:
        return 0
    if not _tickets_mem:
        return 0
    if not _sheet_read_lock.acquire(blocking=False):
        return 0
    try:
        _last_google_import = time.time()
        fresh = _read_tickets_from_google()
        fresh_by_uid = {t.get('uid'): t for t in fresh if t.get('uid')}
        filled = 0
        for ticket in _tickets_mem:
            src = fresh_by_uid.get(ticket.get('uid'))
            if not src:
                continue
            sheet_master = (src.get('master') or '').strip()
            if sheet_master and not (ticket.get('master') or '').strip():
                if str(ticket.get('uid') or '') in cleared_master_uids():
                    continue
                if ticket.get('status') in ('processed', 'fail', 'evacuation'):
                    continue
                note_low = (ticket.get('note') or '').lower()
                if 'оспорено куратором' in note_low or 'вело отсутствует' in note_low:
                    continue
                stamp = ticket.get('_local_ts') or 0
                if stamp and time.time() - stamp < 900:
                    continue
                if queue_clears_master(ticket.get('uid')):
                    continue
                if clean_name(sheet_master) in RETIRED_MASTERS:
                    continue
                ticket['master'] = sheet_master
                ticket['_local_ts'] = time.time()
                db.mirror_ticket(ticket)
                filled += 1
        known = {t.get('uid') for t in _tickets_mem if t.get('uid')}
        new_ones = [t for t in fresh if t.get('uid') and t.get('uid') not in known]
        for ticket in new_ones:
            db.mirror_ticket(ticket)
        if not new_ones and not filled:
            logger.info('Новых заявок в таблице нет')
            return 0
        merged = list(_tickets_mem) + new_ones
        apply_pending_queue(merged)
        store_ticket_memory(merged, fresh=True)
        publish_caches(merged)
        logger.info(f'Из таблицы добавлены новые заявки: {len(new_ones)}, мастеров дописано: {filled}')
        return len(new_ones)
    except Exception as e:
        if is_quota_error(e):
            _sheet_backoff_until = time.time() + 75
            logger.warning('Лимит Google при заборе новых заявок. Пауза 75 секунд.')
        else:
            logger.error(f'Не удалось забрать новые заявки из таблицы: {e}')
        return 0
    finally:
        _sheet_read_lock.release()

def restore_statuses_from_sheet():
    """Вернуть в базу статус и мастера из таблицы. Запись сразу, не через очередь."""
    global _last_google_import
    fresh = _read_tickets_from_google()
    counts = {}
    for src in fresh:
        key = src.get('status') or 'пусто'
        counts[key] = counts.get(key, 0) + 1
    if not _tickets_mem:
        store_ticket_memory(fresh, fresh=True)
    else:
        by_uid = {t.get('uid'): t for t in fresh if t.get('uid')}
        known = set()
        for ticket in _tickets_mem:
            src = by_uid.get(ticket.get('uid'))
            if not src:
                continue
            known.add(ticket.get('uid'))
            ticket['status'] = src.get('status') or 'pending'
            ticket['master'] = src.get('master') or ''
            ticket['note'] = src.get('note') or ''
            ticket['evac_reason'] = src.get('evac_reason') or ''
            ticket['timer_from'] = src.get('timer_from') or ''
            ticket['is_done'] = ticket['status'] == 'done'
            ticket['is_active'] = is_active_status(ticket['status'])
            ticket['hours_since'] = ticket_hours(ticket)
            ticket['_local_ts'] = time.time()
        for src in fresh:
            if src.get('uid') and src.get('uid') not in known:
                _tickets_mem.append(src)
        store_ticket_memory(_tickets_mem, fresh=True)
    changed = db.write_statuses_now(fresh)
    publish_caches(_tickets_mem)
    _last_google_import = time.time()
    logger.info(f'Статусы возвращены из таблицы, записано {changed}, по статусам {counts}')
    return {'count': changed, 'from_sheet': counts}

def reconcile_from_google(confirmed=None):
    """Кнопка руководителя: сайт и база становятся как Google Таблица.
    Свои несохранённые записи сначала отправляются в таблицу, они важнее."""
    try:
        flush_queue()
    except Exception as exc:
        logger.warning(f'Очередь перед сверкой не ушла: {exc}')
    duplicates = {}
    fresh = _read_tickets_from_google(strict=True, duplicates=duplicates)
    if any(task.get('uid') not in duplicates for task in read_queue().get('tasks', [])):
        raise RuntimeError('Сначала дождитесь отправки сохранённых изменений. Заявки не изменены.')
    fresh = [ticket for ticket in fresh if ticket.get('uid')]
    if not fresh:
        raise RuntimeError('Таблица не открылась или в ней нет заявок. Базу не менял.')
    apply_pending_queue(fresh)
    for ticket in fresh:
        ticket['is_done'] = ticket.get('status') == 'done'
        ticket['is_active'] = is_active_status(ticket.get('status'))
        ticket['hours_since'] = ticket_hours(ticket)
    missing = db.reconcile_from_sheet(fresh, confirmed or [], protected=duplicates)
    if isinstance(missing, list):
        return {'preview': missing}
    closed = missing
    visible = fresh + [t for t in _tickets_mem if t.get('uid') in duplicates]
    store_ticket_memory(visible, fresh=True)
    publish_caches(visible)
    open_count = len([ticket for ticket in fresh if ticket.get('status') != 'done'])
    logger.info(f'Сверка с таблицей: строк {len(fresh)}, открытых {open_count}, закрыто лишних {closed}')
    return {'sheet': len(fresh), 'open': open_count, 'closed': closed, 'duplicates': len(duplicates)}


def refresh_admin_cache():
    try:
        flush_queue()
        tickets = get_tickets_from_sheets()
        save_admin_cache(tickets)
        logger.info(f"✅ Админ кэш обновлен: {len(tickets)} заявок")
    except Exception as e:
        logger.error(f"Ошибка обновления админ кэша: {e}")

def refresh_master_cache(master_name):
    try:
        tickets = get_tickets_from_sheets()
        master_tickets = [t for t in tickets if same_master(t.get('master'), master_name) and is_active_status(t.get('status'))]
        enrich_tickets(master_tickets)
        save_master_cache(master_name, master_tickets, '')
        logger.info(f"✅ Кэш для {master_name} обновлен: {len(master_tickets)} заявок")
        return len(master_tickets)
    except Exception as e:
        logger.error(f"Ошибка обновления кэша {master_name}: {e}")
        return 0

def refresh_all_master_caches():
    try:
        tickets = get_tickets_from_sheets()
        publish_caches(tickets)
        logger.info("✅ Кэши всех мастеров обновлены из копии")
    except Exception as e:
        logger.error(f"Ошибка обновления кэшей мастеров: {e}")

def batch_update_masters(changes):
    with data_file_lock('curator-ticket-edit'):
        return save_master_assignments(changes)


def save_master_assignments(changes):
    """Сразу в базу. В таблицу уходит очередью, страница больше не ждёт Google."""
    updated_count = 0
    update_route_tracking()
    assignments = []
    for change in changes or []:
        uid = (change or {}).get('uid')
        if not uid:
            continue
        master = change.get('master') or ''
        if str(master).strip():
            forget_master_cleared(uid)
        else:
            remember_master_cleared(uid)
        source = change.get('source') or source_of(uid)
        found = False
        for ticket in _tickets_mem:
            if ticket.get('uid') != uid:
                continue
            ticket['master'] = master
            ticket['_local_ts'] = time.time()
            db.mirror_ticket(ticket)
            source = ticket.get('source') or source
            found = True
        if not found:
            cache = get_admin_cache() or {}
            for dir_data in cache.get('directions', {}).values():
                for ticket in dir_data.get('tickets', []):
                    if ticket.get('uid') != uid:
                        continue
                    ticket['master'] = master
                    ticket['_local_ts'] = time.time()
                    db.mirror_ticket(ticket)
                    source = ticket.get('source') or source
                    found = True
                    break
                if found:
                    break
        add_to_queue({
            'uid': uid,
            'source': source,
            'type': 'assign',
            'data': {'master': master, 'skip_report': True},
        })
        updated_count += 1
        ticket = find_cached_ticket(uid)
        if ticket:
            assignments.append((uid, master, route_ticket(ticket)))
    if assignments:
        update_route_tracking(assignments)
    if _tickets_mem:
        store_ticket_memory(_tickets_mem, fresh=False)
        publish_caches(_tickets_mem)
    return updated_count

def clear_masters(master_name=None):
    wanted = clean_name(master_name)
    return batch_update_masters([
        {'uid': ticket['uid'], 'source': ticket.get('source'), 'master': ''}
        for ticket in (_tickets_mem or get_tickets_from_sheets())
        if ticket.get('uid') and ticket.get('master') and is_active_status(ticket.get('status'))
        and (not wanted or clean_name(ticket.get('master')) == wanted)
    ])

def clear_all_masters():
    try:
        return clear_masters()
    except Exception as e:
        logger.error(f"Ошибка снятия всех мастеров: {e}")
        return 0

def clear_one_master(master_name):
    if not clean_name(master_name):
        return 0
    try:
        return clear_masters(master_name)
    except Exception as e:
        logger.error(f"Ошибка снятия мастера {master_name}: {e}")
        return 0

def update_status_in_google_sheets(uid, status, note=''):
    try:
        sheet_client = get_sheet_client()
        
        found = live_ticket_rows({uid}).get(uid)
        if found is None:
            logger.error(f"UID {uid} не найден в Google Sheets")
            return False
        
        source, row_idx = found
        
        if source in ('Заявки', 'Заявки бот'):
            worksheet = sheet_client.worksheet(source)
            worksheet.update_cell(row_idx, 8, status)
            if note:
                worksheet.update_cell(row_idx, 10, note)
            logger.info(f"✅ Обновлён статус заявки {uid} в '{source}': {status}")
            
        elif source == 'Импорт М4':
            worksheet = sheet_client.worksheet("Импорт М4")
            status_map = {
                '🟡 В работе': 'В работе',
                '✅ Выполнено': 'Выполнено',
                '🔵 Доделать': 'Доделать',
                '🔧 Эвакуация': 'Эвакуация'
            }
            new_status = status_map.get(status, 'В работе')
            worksheet.update_cell(row_idx, 12, new_status)
            if note:
                worksheet.update_cell(row_idx, 13, note)
            logger.info(f"✅ Обновлён статус заявки {uid} в 'Импорт М4': {new_status}")
        
        return True
    except Exception as e:
        logger.error(f"Ошибка обновления статуса в Google Sheets: {e}")
        return False

def find_uid_in_sheets(uid):
    if not uid:
        return None
    item = uid_index.get(uid)
    if item and item.get('row_index'):
        ticket = item.get('ticket') or {}
        return {'source': ticket.get('source') or item.get('source') or 'Заявки', 'row_index': item.get('row_index')}
    for ticket in list(_tickets_mem or []):
        if ticket.get('uid') == uid and ticket.get('row_index'):
            return {'source': ticket.get('source') or 'Заявки', 'row_index': ticket.get('row_index')}
    cached = find_cached_ticket(uid)
    if cached and cached.get('row_index'):
        return {'source': cached.get('source') or 'Заявки', 'row_index': cached.get('row_index')}
    return None

# ============================================================
# ОЧЕРЕДЬ ЗАДАЧ
# ============================================================
@contextmanager
def data_file_lock(name, blocking=True):
    with open(get_cache_path(name + '.lock'), 'a', encoding='utf-8') as lock:
        operation = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(lock, operation)
        except BlockingIOError:
            yield False
        else:
            yield True


def get_queue_path():
    return os.path.join(CACHE_DIR, "queue.json")

def read_queue():
    with data_file_lock('queue'):
        return _load_queue()

def _load_queue():
    data = read_json_if_present(get_queue_path(), {'tasks': [], 'last_sync': None})
    if not isinstance(data, dict) or not isinstance(data.get('tasks'), list):
        raise ValueError('Повреждён файл очереди. Сохранённые данные оставлены для восстановления.')
    if data.get('journal_version') != 1 and data['tasks']:
        for index, task in enumerate(data['tasks']):
            if not (task.get('data') or {}).get('evacuation_delivery'):
                key = task.get('qid') or 'legacy-' + secure_operation_key(json.dumps([index, task], sort_keys=True))
                task['qid'] = key
                operation_journal.register('queue', key, task)
        _save_queue(data)
    present = {task.get('qid') for task in data['tasks']}
    for key, task, _ in operation_journal.pending('queue', due=False):
        if key not in present:
            data['tasks'].append(task)
            if task.get('type') not in ('assign', 'status_update'):
                data.setdefault('event_generation', {})[task['uid']] = task.get('operation_id') or key
    return data


def _save_queue(queue_data):
    queue_data['journal_version'] = 1
    path = get_queue_path()
    temporary = path + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as f:
        json.dump(queue_data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def add_to_queue(task):
    if has_request_context() and request.path.startswith('/master/') and request.headers.get('X-Operation-ID'):
        task.setdefault('operation_id', secure_operation_key(json.dumps(
            [task.get('uid'), task.get('type'), request.headers['X-Operation-ID']])))
    with data_file_lock('queue'):
        if task.get('uid') and not task.get('row_index'):
            found = find_uid_in_sheets(task.get('uid'))
            if found:
                task['row_index'] = found.get('row_index')
                if not task.get('source'):
                    task['source'] = found.get('source')
        queue_data = _load_queue()
        uid = task.get('uid')
        if task.get('operation_id') and any(t.get('operation_id') == task['operation_id'] for t in queue_data['tasks']):
            return
        if task.get('operation_id'):
            task['qid'] = 'op-' + secure_operation_key(json.dumps([uid, task.get('type'), task['operation_id']]))
            if operation_journal.get('queue', task['qid'])[1] == 'done':
                return
        else:
            task['qid'] = f"{time.time_ns()}-{uid}-{secrets.token_hex(4)}"
        accepted = get_msk_now()
        task.setdefault('data', {}).setdefault('accepted_at', accepted.strftime('%Y-%m-%d %H:%M:%S'))
        task['data'].setdefault('accepted_at_iso', accepted.isoformat())
        if (task.get('data') or {}).get('evacuation_delivery'):
            task = db.evacuation_journal_save(task, create=True)
            if task is None:
                return
            if any(row.get('qid') == task['qid'] for row in queue_data['tasks']):
                return
        else:
            operation_journal.register('queue', task['qid'], task)
        queue_data['tasks'].append(task)
        if task.get('type') not in ('assign','status_update'):
            queue_data.setdefault('event_generation', {})[uid] = task.get('operation_id') or task['qid']
        _save_queue(queue_data)
    db.mirror_event(task)
    logger.info(f"✅ Задача добавлена в очередь: {uid}")


def restore_evacuation_queue(queue_data):
    pending = {task['uid']: task for task in db.evacuation_journal_pending()}
    ordered = []
    for task in queue_data['tasks']:
        if not (task.get('data') or {}).get('evacuation_delivery'):
            ordered.append(task)
            continue
        uid = task['uid']
        saved = pending.pop(uid, None) or db.evacuation_journal_save(task, create=True)
        if saved:
            ordered.append(saved)
    queue_data['tasks'] = ordered + list(pending.values())
def remove_ticket_from_master_cache(master_name, uid):
    if not master_name or not uid:
        return
    cache_data = get_master_cache(master_name)
    if not cache_data:
        return
    tickets = [t for t in cache_data.get('tickets', []) if t.get('uid') != uid]
    save_master_cache(master_name, tickets, cache_data.get('sent_date', ''))

def find_cached_ticket(uid):
    admin_cache = get_admin_cache() or {}
    for dir_data in admin_cache.get('directions', {}).values():
        for t in dir_data.get('tickets', []):
            if t.get('uid') == uid:
                return t
    if uid in uid_index:
        return uid_index[uid].get('ticket')
    return None

def source_of(uid):
    ticket = find_cached_ticket(uid) or {}
    source = ticket.get('source')
    if source in ('Заявки', 'Заявки бот', 'Импорт М4'):
        return source
    if uid in uid_index:
        return uid_index[uid].get('source') or 'Заявки'
    return 'Заявки'

def mark_bike_missing(uid, actor_name):
    now = get_msk_now()
    timer_from = now.strftime('%Y-%m-%d %H:%M:%S')
    line = f"Вело отсутствует {now.strftime('%d.%m %H:%M')}, {actor_name}"
    ticket = find_cached_ticket(uid)
    previous = ''
    master_name = ''
    if ticket:
        previous = (ticket.get('note') or '').strip()
        master_name = ticket.get('master') or ''
    note = f'{previous}\n{line}'.strip() if previous else line
    update_ticket_in_admin_cache(uid, 'processed', note, extra={
        'master': '',
        'timer_from': timer_from,
        'hours_since': 0,
        'is_done': False,
        'is_active': True
    })
    remember_master_cleared(uid)
    remove_ticket_from_master_cache(master_name, uid)
    if actor_name and actor_name != master_name:
        remove_ticket_from_master_cache(actor_name, uid)
    refresh_master_caches_from_admin()
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': 'fail',
        'data': {
            'master': actor_name,
            'note': note,
            'detail': line,
            'parts': line,
            'timer_from': timer_from,
            'darks_number': (ticket or {}).get('darks', ''),
            'gos': (ticket or {}).get('gos', ''),
            'desc': (ticket or {}).get('desc', ''),
            'skip_report': False
        }
    })
    notify_dark_event((ticket or {}).get('darks', ''), f'⏹️ {ticket_label(ticket)} нет вело на дарксторе, заявка перенесена', uid, 'missing')
    return note

def live_ticket_rows(uids):
    supported = {'Заявки': 'K', 'Заявки бот': 'K', 'Импорт М4': 'B'}
    live = {}
    if not uids:
        return live
    ranges = [f"'{src}'!{col}:{col}" for src, col in supported.items()]
    response = get_sheet_client().values_batch_get(ranges)['valueRanges']
    if len(response) != len(ranges):
        raise ValueError('Не все листы ответили при проверке номеров заявок')
    for source, values in zip(supported, response):
        for i, cells in enumerate(values.get('values', []), 1):
            uid = _sheet_cell(cells, 0)
            if uid not in uids:
                continue
            if i == 1 and (source != 'Заявки бот' or not re.fullmatch(r'[0-9]{6}-[0-9]+', uid)):
                continue
            live[uid] = None if uid in live else (source, i)
    return live


def apply_queue_to_sheets(tasks):
    located = live_ticket_rows({task['uid'] for task in tasks if task.get('uid')})
    live = {(where[0], uid): where[1] for uid, where in located.items() if where is not None}
    skipped = set()
    buckets = {'Заявки': [], 'Заявки бот': []}
    for task in tasks:
        source = task.get('source')
        if source == 'Импорт М4':
            continue
        if source not in buckets:
            skipped.add(task['qid'])
            logger.warning('Неизвестный лист заявки %s: %s', task.get('uid'), source)
            continue
        updates = buckets[source]
        uid = task.get('uid')
        row_idx = live.get((source, uid))
        if not row_idx:
            skipped.add(task['qid'])
            continue
        data = task.get('data') or {}
        task_type = task.get('type')
        if task_type == 'assign':
            updates.append({'range': f'G{row_idx}', 'values': [[data.get('master') or '']]})
        elif task_type == 'fail':
            updates.append({'range': f'G{row_idx}', 'values': [['']]})
            updates.append({'range': f'H{row_idx}', 'values': [['⏹️ Обработано']]})
            updates.append({'range': f'J{row_idx}', 'values': [[data.get('note', '')]]})
            updates.append({'range': f'O{row_idx}', 'values': [[data.get('timer_from', '')]]})
        elif task_type in ('done', 'replace_yes', 'transit_replace', 'evacuation_and_replace', 'transit_bulk_close'):
            updates.append({'range': f'H{row_idx}', 'values': [['✅ Выполнено']]})
            parts = data.get('parts') or data.get('extra') or ''
            if task_type == 'done':
                parts = data.get('parts') or ''
            elif task_type == 'evacuation_and_replace':
                parts = 'Заменен'
            if parts:
                updates.append({'range': f'J{row_idx}', 'values': [[parts]]})
        elif task_type == 'evacuation':
            updates.append({'range': f'G{row_idx}', 'values': [['']]})
            updates.append({'range': f'H{row_idx}', 'values': [['🔧 Эвакуация']]})
            updates.append({'range': f'J{row_idx}', 'values': [[data.get('reason') or 'Эвакуация']]})
        elif task_type == 'taken_no_replace':
            updates.append({'range': f'H{row_idx}', 'values': [['🔵 Доделать']]})
            updates.append({'range': f'J{row_idx}', 'values': [[f"ЗАБРАЛИ: {data.get('parts', '')} АКБ"]]})
        elif task_type == 'replace_no':
            updates.append({'range': f'H{row_idx}', 'values': [['🔵 Доделать']]})
            updates.append({'range': f'J{row_idx}', 'values': [[data.get('reason') or 'Куратор не предоставил']]})
        elif task_type == 'redo':
            updates.append({'range': f'G{row_idx}', 'values': [['']]})
            updates.append({'range': f'H{row_idx}', 'values': [['🔵 Доделать']]})
            updates.append({'range': f'J{row_idx}', 'values': [[data.get('note') or data.get('reason') or 'Доделать']]})
        elif task_type == 'status_update':
            if not data.get('note_only'):
                updates.append({'range': f'H{row_idx}', 'values': [[data.get('status') or '🟡 В работе']]})
            if data.get('note'):
                updates.append({'range': f'J{row_idx}', 'values': [[data.get('note')]]})
            if data.get('write_master'):
                updates.append({'range': f'G{row_idx}', 'values': [[data.get('master') or '']]})
    import_updates = []
    for task in tasks:
        if task.get('source') != 'Импорт М4':
            continue
        uid = task.get('uid')
        row_idx = live.get(('Импорт М4', uid))
        if not row_idx:
            skipped.add(task['qid'])
            continue
        data = task.get('data') or {}
        task_type = task.get('type')
        status_map_import = {
            '🟡 В работе': 'В работе',
            '✅ Выполнено': 'Выполнено',
            '🔵 Доделать': 'Доделать',
            '⏹️ Обработано': 'Обработано',
            '🔧 Эвакуация': 'Эвакуация'
        }
        clear_master = False
        if task_type == 'assign':
            import_updates.append({'range': f'N{row_idx}', 'values': [[data.get('master') or '']]})
            continue
        if task_type == 'fail':
            sheet_status, sheet_note = 'Обработано', data.get('note') or ''
            clear_master = True
        elif task_type in ('done', 'replace_yes', 'transit_replace', 'evacuation_and_replace', 'transit_bulk_close'):
            sheet_status = 'Выполнено'
            sheet_note = 'Заменен' if task_type == 'evacuation_and_replace' else (data.get('parts') or data.get('extra') or '')
        elif task_type == 'evacuation':
            sheet_status, sheet_note = 'Эвакуация', data.get('reason') or 'Эвакуация'
            clear_master = True
        elif task_type == 'taken_no_replace':
            sheet_status, sheet_note = 'Доделать', f"ЗАБРАЛИ: {data.get('parts', '')} АКБ"
        elif task_type == 'replace_no':
            sheet_status, sheet_note = 'Доделать', data.get('reason') or 'Куратор не предоставил'
        elif task_type == 'redo':
            sheet_status, sheet_note = 'Доделать', data.get('note') or data.get('reason') or 'Доделать'
            clear_master = True
        elif task_type == 'status_update':
            sheet_note = data.get('note') or ''
            if data.get('note_only'):
                if sheet_note:
                    import_updates.append({'range': f'M{row_idx}', 'values': [[sheet_note]]})
                continue
            sheet_status = status_map_import.get(data.get('status'), 'В работе')
            clear_master = data.get('status') == '⏹️ Обработано' or (data.get('write_master') and not (data.get('master') or '').strip())
        else:
            continue
        import_updates.append({'range': f'L{row_idx}', 'values': [[sheet_status]]})
        if sheet_note:
            import_updates.append({'range': f'M{row_idx}', 'values': [[sheet_note]]})
        if clear_master:
            import_updates.append({'range': f'N{row_idx}', 'values': [['']]})
    buckets['Импорт М4'] = import_updates
    ranges = [
        {'range': f"'{sheet_name}'!{update['range']}", 'values': update['values']}
        for sheet_name, updates in buckets.items()
        for update in updates
    ]
    if ranges:
        get_sheet_client().values_batch_update(body={'valueInputOption': 'RAW', 'data': ranges})
        logger.info('Очередь записана в Google: %s диапазонов', len(ranges))
    return skipped

def task_acceptance_time(task):
    return (task.get('data') or {}).get('accepted_at') or swap_accepted_at(task).strftime('%Y-%m-%d %H:%M:%S')


def append_master_history(master, action, data):
    if not master:
        return
    labels = {
        'done': 'Выполнено',
        'fail': 'Велосипеда не было',
        'evacuation': 'Эвакуация',
        'evacuation_and_replace': 'Замена велосипеда',
        'transit_replace': 'Замена велосипеда',
        'replace_yes': 'Замена',
        'replace_no': 'Куратор не дал',
        'taken_no_replace': 'Забрали без замены',
        'redo': 'Не сделан',
    }
    raw = read_json_if_present(get_cache_path(f"history_{master}.json"), {})
    if isinstance(raw, dict):
        items = raw.get('items') or raw.get('history') or []
    elif isinstance(raw, list):
        items = raw
    else:
        items = []
    data = data or {}
    event_id = data.get('report_key')
    already_saved = event_id and any(item.get('event_id') == event_id for item in items)
    detail = data.get('detail') or data.get('parts') or data.get('reason') or ''
    if detail == 'Отказ от эвакуации':
        labels['done'] = 'Отказ от эвакуации'
    hours = None
    ticket = find_cached_ticket(data.get('uid')) if data.get('uid') else None
    if ticket:
        try:
            start = report_time(ticket.get('created'))
            end = report_time(data.get('accepted_at'))
            if start and end and end >= start:
                hours = round((end-start).total_seconds()/3600, 1)
        except Exception:
            hours = None
    items.append({
        'event_id': event_id,
        'timestamp': data.get('accepted_at') or get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
        'uid': data.get('uid'),
        'hours': hours,
        'action': {
            'action': action,
            'label': 'Отказ от эвакуации' if detail == 'Отказ от эвакуации' else labels.get(action, 'Отметка'),
            'parts': '' if detail == 'Отказ от эвакуации' else detail,
            'detail': detail,
            'darks_number': data.get('darks_number', ''),
            'gos': data.get('gos') or ((data.get('old_data') or {}).get('gos') or ''),
        }
    })
    if not already_saved and not write_cache(f"history_{master}.json", {'items': items[-300:]}):
        raise OSError('Не удалось сохранить историю мастера')
    remember_work({
        'event_id': event_id,
        'timestamp': items[-1]['timestamp'],
        'master': master,
        'gos': items[-1]['action'].get('gos') or '',
        'uid': data.get('uid') or '',
        'darks': data.get('darks_number') or '',
        'label': items[-1]['action'].get('label') or '',
        'detail': detail,
        'hours': hours,
        'desc': (ticket or {}).get('desc') or data.get('desc') or '',
        'code': action,
        'equipment': (ticket or {}).get('type') or '',
        'created': (ticket or {}).get('created') or '',
    })

WORK_HISTORY_FILE = 'masters_work.json'

def work_history_items():
    raw = read_cache(WORK_HISTORY_FILE) or {}
    items = raw.get('items') if isinstance(raw, dict) else []
    return items if isinstance(items, list) else []

def remember_work(row):
    items = read_list_file(WORK_HISTORY_FILE, 'items')['items']
    if row.get('event_id') and any(item.get('event_id') == row['event_id'] for item in items):
        return
    items.append(row)
    if not write_cache(WORK_HISTORY_FILE, {'items': items[-5000:]}):
        raise OSError('Не удалось сохранить общую историю мастеров')

def load_work_history():
    items = work_history_items()
    if items:
        return items
    merged = []
    for name in master_name_list():
        for row in history_rows(name):
            action = row.get('action') if isinstance(row.get('action'), dict) else {}
            merged.append({
                'timestamp': row.get('timestamp') or '',
                'master': name,
                'gos': action.get('gos') or '',
                'uid': '',
                'darks': action.get('darks_number') or '',
                'label': action.get('label') or '',
                'detail': action.get('detail') or action.get('parts') or '',
                'hours': row.get('hours'),
                'desc': '',
            })
    merged.sort(key=lambda row: row.get('timestamp') or '')
    if merged:
        write_cache(WORK_HISTORY_FILE, {'items': merged[-5000:]})
    return merged[-5000:]

SHIFT_REPORTS_FILE = 'shift_reports.json'
SHIFT_SEEN_FILE = 'shift_seen.json'
SHIFT_STATUSES = {
    'done': '✅ Все запланированные выезды выполнены',
    'partial': '⚠ Выполнено частично (см. комментарий)',
    'failed': '❌ Не выполнен (см. комментарий)',
}

def shift_report_items():
    raw = read_json_if_present(get_cache_path(SHIFT_REPORTS_FILE), {'items': []})
    items = raw.get('items') if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError('Не удалось прочитать отчёты смен')
    return items

def save_shift_report_item(item):
    items = [row for row in shift_report_items() if not (row.get('master') == item.get('master') and row.get('date') == item.get('date'))]
    items.append(item)
    if not write_cache(SHIFT_REPORTS_FILE, {'items': items[-1000:]}):
        raise OSError('Не удалось сохранить отчёт смены')

def shift_seen_map():
    raw = read_cache(SHIFT_SEEN_FILE) or {}
    return raw if isinstance(raw, dict) else {}

def mark_shift_seen(name):
    data = shift_seen_map()
    days = [day for day in (data.get(name) or []) if isinstance(day, str)]
    today = get_msk_now().date().isoformat()
    if today not in days:
        days.append(today)
    data[name] = days[-90:]
    write_cache(SHIFT_SEEN_FILE, data)

def missing_shift_day(name):
    today = get_msk_now().date()
    reported = {row.get('date') for row in shift_report_items() if row.get('master') == name}
    worked = set()
    for row in work_history_items():
        if (row.get('master') or '') != name:
            continue
        stamp = history_stamp(row)
        if stamp:
            worked.add(stamp.date())
    for row in history_rows(name):
        stamp = history_stamp(row)
        if stamp:
            worked.add(stamp.date())
    missing = [day for day in worked if day < today and day.isoformat() not in reported]
    return min(missing) if missing else None

def history_rows(master):
    raw = read_cache(f'history_{master}.json') or {}
    if isinstance(raw, dict):
        raw = raw.get('items') or raw.get('history') or []
    return raw if isinstance(raw, list) else []

def history_stamp(item):
    text = str((item or {}).get('timestamp') or '')[:19]
    try:
        return datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return None

def shift_outcome_counts(master, day):
    when = datetime.strptime(day, '%Y-%m-%d').date()
    events, _ = field_stat_events(when, when, [master])
    rows = [row for row in normalized_events(events) if row.get('uid') and row['at'].date() == when
            and same_master(row['master'], master)]
    return {key: len({row['uid'] for row in rows if row['kind'] in kinds})
            for key, kinds in [('closed_count', TERMINAL), ('missing_count', {'missing'}), ('followup_count', {'followup'})]}


def master_name_list():
    names = field_masters()
    for item in MASTER_CREDENTIALS.values():
        if item.get('role') == 'master' and item.get('name') not in names:
            names.append(item['name'])
    return names

def history_kind(item):
    action = (item or {}).get('action') or {}
    if isinstance(action, dict):
        code = str(action.get('action') or '')
        label = str(action.get('label') or '').lower()
    else:
        code = ''
        label = str(action).lower()
    if code == 'fail' or 'не было' in label or 'отсутств' in label:
        return 'missing'
    if code == 'evacuation' or 'эвакуа' in label:
        return 'evac'
    if code in ('evacuation_and_replace', 'transit_replace', 'replace_yes') or 'замен' in label:
        return 'replace'
    if code == 'done' or 'выполн' in label:
        return 'done'
    return 'other'

_stats_report_lock = threading.Lock()
_stats_report_cache = (0, [])


def stats_sheet_rows():
    global _stats_report_cache
    with _stats_report_lock:
        stamp, rows = _stats_report_cache
        if stamp and time.monotonic() - stamp < 300:
            return rows, 'current'
        try:
            rows = get_sheet_client().worksheet('Отчет мастера').get('A:N')
            _stats_report_cache = (time.monotonic(), rows)
            return rows, 'current'
        except Exception as exc:
            logger.warning('Отчёт мастеров для статистики: %s', type(exc).__name__)
            return rows, 'cached' if stamp else 'unavailable'


def stats_master_key(name):
    return 'транзит' if is_transit_master(name) else clean_name(name)


def field_stat_events(start, end, names):
    aliases = {stats_master_key(name): name for name in names}
    events = []
    references = {}

    def add(uid, master, at, priority, code='', status='', detail='', equipment='', plate='', darks='', created='', quantity='', event_id=''):
        if not at or not master or clean_name(master) in ('админ', 'бот', 'система'):
            return
        master = aliases.setdefault(stats_master_key(master), master)
        ref = references.get(uid, {})
        equipment, plate, created = (value or ref.get(key, '') for key, value in
                                     (('equipment', equipment), ('plate', plate), ('created', created)))
        kind = event_kind(code, status, detail, equipment, plate)
        if not kind:
            return
        opened = report_time(created)
        hours = (at - opened).total_seconds() / 3600 if opened else None
        units = str(quantity or ref.get('quantity') or detail or '').strip()
        events.append({'uid': uid, 'master': master, 'at': at, 'kind': kind, 'priority': priority, 'event_id': event_id,
                       'quantity': int(units) if re.fullmatch(r'[1-9]\d{0,3}', units) else 1,
                       'plate': plate, 'darks': darks, 'hours': hours if hours is not None and hours >= 0 else None})

    rows, archive = stats_sheet_rows()
    for row in rows[1:]:
        stamp, master, uid, plate, _, equipment, quantity, status, detail, comment, darks, created = (
            _sheet_cell(row, index) for index in range(12))
        if uid:
            references[uid] = {'equipment': equipment, 'plate': plate, 'created': created, 'quantity': quantity}
        add(uid, master, report_time(stamp), 1, status=status, detail=f'{detail} {comment}',
            equipment=equipment, plate=plate, darks=darks, created=created, quantity=quantity, event_id=_sheet_cell(row,13))

    work = work_history_items()
    if not work and not rows[1:]:
        for name in names:
            for row in history_rows(name):
                action = row.get('action') or {}
                if isinstance(action, dict):
                    add(row.get('uid') or '', name, history_stamp(row), 2, code=action.get('action'), status=action.get('label'),
                        detail=action.get('detail'), plate=action.get('gos'), darks=action.get('darks_number'))
    for row in work:
        if not row.get('uid') and rows[1:]:
            continue
        add(row.get('uid'), row.get('master'), history_stamp(row), 2, code=row.get('code'), status=row.get('label'),
            detail=row.get('detail'), plate=row.get('gos'), darks=row.get('darks'), equipment=row.get('equipment'),
            created=row.get('created'), event_id=row.get('event_id'))

    try:
        for uid, code, name, darks, plate, detail, at, equipment, saved_plate, created in db.field_work_events(start, end):
            add(uid, name, at, 3, code=code, detail=detail, plate=plate or saved_plate, darks=darks,
                equipment=equipment, created=created)
    except Exception as exc:
        logger.warning('Журнал операций для статистики: %s', type(exc).__name__)

    for task in report_tasks_of(read_queue().get('tasks') or []):
        data = task.get('data') or {}
        accepted = queued_at(task)
        if accepted is None:
            continue
        at = accepted.replace(tzinfo=None)
        ticket = find_cached_ticket(task.get('uid')) or {}
        add(task.get('uid'), data.get('master'), at, 4, code=task.get('type'),
            detail=data.get('parts') or data.get('detail') or data.get('reason'),
            plate=data.get('gos') or ticket.get('gos'), darks=data.get('darks_number') or ticket.get('darks'),
            equipment=ticket.get('type'), created=ticket.get('created'), event_id=report_task_key(task))
    return events, archive


def stats_bundle(start, end):
    today = get_msk_now().date()
    names = list({stats_master_key(name): name for name in reversed(master_name_list())}.values())
    events, archive = field_stat_events(min(start, today - timedelta(days=29)), max(end, today), names)
    active = {name: sum(is_active_status(ticket.get('status')) for ticket in (get_master_cache(name) or {}).get('tickets', []))
              for name in names}
    aliases = {stats_master_key(name): name for name in names}
    ratings = {}
    rating_rows = {}
    for item in load_ratings().get('items') or []:
        day = rating_on_day(item)
        name = aliases.get(stats_master_key(item.get('master')))
        try:
            score = int(item.get('score'))
        except (TypeError, ValueError):
            continue
        if name and day and start <= day <= end and 1 <= score <= 5:
            key = (name, day, item.get('darks'), item.get('chat_id') or item.get('curator'))
            rating_rows[key] = item
    for key, item in rating_rows.items():
        ratings.setdefault(key[0], []).append(int(item['score']))
    people, overall = performance(events, names, start, end, today, active, ratings)
    reports = []
    for row in shift_report_items():
        try:
            day = datetime.strptime(row.get('date') or '', '%Y-%m-%d').date()
        except ValueError:
            continue
        if start <= day <= end:
            reports.append(row)
    return {'people': people, 'overall_hours': overall, 'reports': reports,
            'ratings': list(reversed(list(rating_rows.values()))), 'archive': archive,
            'team_closing': team_closing_average(events, today)}


def append_shift_sheet(item):
    book = get_sheet_client()
    title = 'Ежедневный отчет'
    try:
        sheet = book.worksheet(title)
    except gspread.exceptions.WorksheetNotFound:
        sheet = book.add_worksheet(title, rows=2000, cols=10)
        sheet.update(
            values=[['Дата', 'Мастер', 'Начало', 'Конец', 'Пробег', 'Доп. расходы', 'Статус', 'Комментарий', 'Закрыто заявок', 'Записано']],
            range_name='A1:J1',
        )
    row = [[
        item.get('date_ru') or item.get('date') or '',
        item.get('master') or '',
        item.get('start') or '',
        item.get('end') or '',
        item.get('mileage') or '',
        item.get('expenses') or '',
        item.get('status_label') or '',
        item.get('comment') or '',
        item.get('closed_count') or 0,
        item.get('saved_at') or '',
    ]]
    if not shift_sheet_match(sheet, item):
        sheet.append_rows(row, table_range='A:J', value_input_option='USER_ENTERED', insert_data_option='INSERT_ROWS')
        if not shift_sheet_match(sheet, item):
            raise ValueError('Не найдена запись в ежедневном отчёте после отправки.')


def shift_sheet_match(sheet, item, debrief=False):
    rows = sheet.get('A2:F', value_render_option='UNFORMATTED_VALUE')
    target = datetime.strptime(item['date'], '%Y-%m-%d')
    dates = {item['date'], target.strftime('%d.%m.%Y'), (target - datetime(1899, 12, 30)).days}
    matches = []
    for index, row in enumerate(rows, 2):
        if len(row) < (3 if debrief else 2) or str(row[1]).strip() != item['master']:
            continue
        if row[2 if debrief else 0] in dates:
            matches.append((index, row))
    if not matches:
        return False
    if len(matches) > 1:
        raise ValueError(f'{sheet.title}: несколько отчётов за смену, строки {[i for i, _ in matches]}')

    def clock(value):
        if isinstance(value, (float, int)):
            minutes = round(value * 1440)
            return f'{minutes // 60:02d}:{minutes % 60:02d}'
        match = re.fullmatch(r'(\d{1,2}):(\d{2})(?::00)?', str(value).strip())
        return f'{int(match[1]):02d}:{match[2]}' if match else '—'

    def distance(value):
        text = str(value).strip().casefold()
        if text in ('', 'нет'):
            return 'нет'
        return re.sub(r'^0+(?=[0-9])', '', text.replace(',', '.')).removesuffix('.0')

    index, row = matches[0]
    offset = 3 if debrief else 2
    start, end, km = (row + ['', '', ''])[offset:offset+3]
    actual = (clock(start), clock(end), distance(km))
    expected = (item['start'], item['end'], distance(item.get('mileage', '')))
    if actual != expected:
        raise ValueError(f'{sheet.title}, строка {index}. В таблице {actual[0]}–{actual[1]}, пробег {actual[2]}. '
                         f'В отчёте мастера {expected[0]}–{expected[1]}, пробег {expected[2]}.')
    return True


DEBRIEF_BOOK_ID = '1vjaKs_0hE5A2N2fqaYJ2fbh89ASTsyXPioQSd8hOmKY'

def debrief_status(item):
    code = (item or {}).get('status') or ''
    if code == 'partial':
        return '⚠ Выполнено частично (см. комментарий)'
    if code == 'failed':
        return '❌ Не выполнен (см. комментарий)'
    return '✅ Все запланированные выезды выполнены'

def append_shift_debrief(item):
    """Копия ежедневного отчёта в книгу «Выездные мастера», лист «Дебрифы мастеров»."""
    book = get_gspread_client().open_by_key(DEBRIEF_BOOK_ID)
    sheet = None
    for ws in book.worksheets():
        title = (ws.title or '').strip().lower()
        try:
            gid = int(ws.id)
        except Exception:
            gid = ws.id
        if title == 'дебрифы мастеров' or gid == 1490061717:
            sheet = ws
            break
    if sheet is None:
        raise RuntimeError('Лист «Дебрифы мастеров» не найден')
    mileage = str(item.get('mileage') or '').strip()
    if mileage.lower() == 'нет':
        mileage = ''
    stamp = item.get('saved_at') or ''
    try:
        stamp = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S').strftime('%d.%m.%Y %H:%M:%S')
    except ValueError:
        stamp = get_msk_now().strftime('%d.%m.%Y %H:%M:%S')
    status_text = (item.get('status_label') or '').strip() or debrief_status(item)
    row = [
        stamp,
        item.get('master') or '',
        item.get('date_ru') or '',
        item.get('start') or '',
        item.get('end') or '',
        mileage,
        item.get('expenses') or '',
        status_text,
        item.get('comment') or '',
    ]
    if shift_sheet_match(sheet, item, debrief=True):
        return
    existing = sheet.get('A2:I')
    start = next((i for i, cells in enumerate(existing, 2) if not any(cells)), len(existing) + 2)
    if start > sheet.row_count:
        sheet.add_rows(start - sheet.row_count)
    sheet.update(values=[row], range_name=f'A{start}:I{start}', value_input_option='USER_ENTERED')
    if not shift_sheet_match(sheet, item, debrief=True):
        raise ValueError('Не найдена запись в дебрифах после отправки.')
    try:
        current = sheet.get(f'J{start}:J{start}', value_render_option='FORMULA')
        if current and current[0] and str(current[0][0]).startswith('='):
            return
        source = sheet.get('J2:P2', value_render_option='FORMULA')
        cells = source[0] if source else []
        copied = []
        for formula in cells:
            text = str(formula or '')
            if text.startswith('='):
                copied.append(re.sub(r'([A-Z])2\b', lambda match: match.group(1) + str(start), text))
            else:
                copied.append('')
        if any(copied):
            try:
                sheet.update(values=[copied], range_name=f'J{start}:P{start}', value_input_option='USER_ENTERED')
            except TypeError:
                sheet.update(f'J{start}:P{start}', [copied], value_input_option='USER_ENTERED')
    except Exception as exc:
        logger.warning(f'Формулы дебрифа не скопировались: {exc}')

def guard_shift(name):
    missing = missing_shift_day(name)
    if missing:
        return redirect(url_for('master_report', name=name, day=missing.isoformat()))
    mark_shift_seen(name)
    return None

TRUNK_FILE = os.path.join(CACHE_DIR, "trunks.json")
PARTS_QUEUE_FILE = os.path.join(CACHE_DIR, "parts_queue.json")
ZEL_FILE = os.path.join(CACHE_DIR, "zelenograd.json")
_trunk_lock = threading.Lock()
_parts_cache = {'ts': 0}

def use_parts(rows):
    global PARTS, PARTS_PRICE, PARTS_SET
    clean = []
    seen = set()
    for name, price in rows or []:
        title = str(name or '').strip()
        if not title or title.lower() in ('запчасть', 'название') or title in seen:
            continue
        try:
            cost = int(float(str(price or '0').replace(' ', '').replace(',', '.')))
        except Exception:
            cost = 0
        seen.add(title)
        clean.append((title, cost))
    if not clean:
        return PARTS
    if 'Подшипник' not in seen:
        clean.append(('Подшипник', dict(SEED_PARTS)['Подшипник']))
    clean.extend((title, 0) for title in FIELD_PARTS + LEGACY_FIELD_BEARINGS if title not in seen)
    PARTS = clean
    PARTS_PRICE = {title: cost for title, cost in clean}
    PARTS_SET = set(PARTS_PRICE)
    try:
        db.configure(PARTS)
    except Exception:
        pass
    return PARTS

def read_parts_sheet():
    book = get_sheet_client()
    try:
        ws = book.worksheet('Запчасти')
    except Exception:
        ws = book.add_worksheet('Запчасти', 300, 2)
        ws.update('A1', [['Запчасть', 'Цена']] + [[name, price] for name, price in SEED_PARTS], value_input_option='RAW')
        try:
            ws.hide()
        except Exception as exc:
            logger.warning(f'Лист «Запчасти» не скрылся: {exc}')
        return list(SEED_PARTS)
    rows = []
    for row in ws.get_all_values()[1:]:
        title = str(row[0] if row else '').strip()
        if not title:
            continue
        cost = row[1] if len(row) > 1 else 0
        rows.append((title, cost))
    return rows

def parts_now():
    now_ts = time.time()
    if PARTS and now_ts - _parts_cache['ts'] < 600 and _parts_cache['ts']:
        return PARTS
    try:
        rows = read_parts_sheet()
        if rows:
            use_parts(rows)
            _parts_cache['ts'] = now_ts
    except Exception as exc:
        logger.warning(f'Список запчастей не прочитался, оставлен прошлый: {exc}')
    return PARTS

def initial_zelenograd():
    old = read_json_if_present(ZEL_FILE, {})
    if old.get('_loaded'):
        return old
    sheet = get_sheet_client().worksheet('Склад Зеленоград')
    rows = sheet.get_all_values()
    if not rows or len(rows[0]) < 2:
        raise ValueError('Не удалось прочитать остатки Зеленограда')
    stock = {'_loaded': 1}
    for row in rows[1:]:
        if row and row[0].strip():
            stock[row[0].strip()] = int(float(_sheet_cell(row, 1).replace(' ', '').replace(',', '.') or 0))
    return stock


def warehouse_in(data):
    if '_zelenograd' not in data:
        data['_zelenograd'] = initial_zelenograd()
    return data['_zelenograd']


def load_zelenograd():
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        if '_zelenograd' not in data:
            warehouse_in(data)
            save_trunks(data)
        return data['_zelenograd']


def change_zelenograd(name, delta, absolute=False):
    parts_now()
    if name not in PARTS_SET:
        return False, 0
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        stock = warehouse_in(data)
        old = int(stock.get(name) or 0)
        qty = int(delta) if absolute else old + int(delta)
        if qty < 0:
            return False, old
        stock[name] = qty
        data.setdefault('_zel_dirty', {})[name] = qty
        save_trunks(data)
        return True, qty


def set_zelenograd_qty(name, qty):
    return change_zelenograd(name, max(0, int(qty)), absolute=True)


def write_zelenograd_sheet():
    with data_file_lock('zelenograd-export'):
        dirty = load_trunks().get('_zel_dirty', {})
        if not dirty:
            return
        ws = get_sheet_client().worksheet('Склад Зеленоград')
        titles = ws.col_values(1)
        updates, new = [], []
        for name, qty in dirty.items():
            if titles.count(name) > 1:
                raise ValueError(f'На складе несколько строк «{name}»')
            if name in titles:
                updates.append({'range': f'B{titles.index(name)+1}', 'values': [[qty]]})
            else:
                new.append([name, qty, PARTS_PRICE.get(name, 0)])
        if updates:
            ws.batch_update(updates, value_input_option='RAW')
        if new:
            ws.append_rows(new, table_range='A:C', value_input_option='RAW')
        with data_file_lock('trunks'), _trunk_lock:
            data = load_trunks()
            for name, qty in dirty.items():
                if data.get('_zel_dirty', {}).get(name) == qty:
                    data['_zel_dirty'].pop(name)
            save_trunks(data)


def read_json_if_present(path, fallback):
    try:
        with open(path, encoding='utf-8') as stream:
            return json.load(stream)
    except FileNotFoundError:
        return fallback


def _read_json(path, fallback):
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data
    except Exception:
        pass
    return fallback

def _write_json(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())

def load_trunks():
    data = read_json_if_present(TRUNK_FILE, {})
    if not isinstance(data, dict):
        raise ValueError('Не удалось прочитать данные багажников')
    return data

def save_trunks(data):
    temporary = TRUNK_FILE + '.tmp'
    _write_json(temporary, data)
    os.replace(temporary, TRUNK_FILE)
    db.mirror_trunks({master: data.get(master, {}) for master in field_masters()})

def trunk_rows(master):
    parts_now()
    bag = load_trunks().get(master) or {}
    rows = []
    total_qty = 0
    for name, price in PARTS:
        qty = int(bag.get(name) or 0)
        rows.append({'name': name, 'qty': qty, 'price': price})
        total_qty += qty
    return rows, total_qty

def trunk_qty(master, name):
    return int((load_trunks().get(master) or {}).get(name) or 0)

def change_trunk(master, name, delta):
    parts_now()
    if name not in PARTS_SET:
        return False, 0
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        bag = data.get(master) or {}
        current = int(bag.get(name) or 0)
        new_qty = current + int(delta)
        bag[name] = new_qty
        data[master] = bag
        save_trunks(data)
    if int(delta) < 0 and new_qty < 0:
        notify_trunk_minus(master, name, new_qty)
    return True, new_qty

def save_parts_queue(data):
    temporary = PARTS_QUEUE_FILE + '.tmp'
    _write_json(temporary, data)
    os.replace(temporary, PARTS_QUEUE_FILE)


def queue_part_move(master, action, name, qty, uid='', gos='', darks='', move_id=None):
    move_id = move_id or secrets.token_hex(16)
    price = PARTS_PRICE.get(name, 0)
    move = {
        'move_id': move_id,
        'time': get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
        'master': master,
        'action': action,
        'name': name,
        'qty': int(qty),
        'price': price,
        'sum': price * int(qty),
        'uid': uid or '',
        'gos': gos or '',
        'darks': str(darks or ''),
    }
    with data_file_lock('parts-queue'), _trunk_lock:
        data = read_json_if_present(PARTS_QUEUE_FILE, {'moves': []})
        if move_id in data.get('recorded', {}):
            return
        data.setdefault('recorded', {})[move_id] = 1
        if not isinstance(data, dict):
            data = {'moves': []}
        data.setdefault('moves', []).append(move)
        data['log'] = (data.get('log') or [])[-1000:]
        data['log'].append(move)
        save_parts_queue(data)
    db.mirror_move(move)

def parts_log():
    data = _read_json(PARTS_QUEUE_FILE, {})
    log = data.get('log') if isinstance(data, dict) else []
    return log if isinstance(log, list) else []

def flush_parts_queue():
    with data_file_lock('parts-export', blocking=False) as acquired:
        if not acquired:
            return 0
        drain_trunk_moves()
        return export_parts_queue()


def export_parts_queue():
    with data_file_lock('parts-queue'), _trunk_lock:
        data = read_json_if_present(PARTS_QUEUE_FILE, {'moves': [], 'log': []})
        if any(not m.get('move_id') for m in data.get('moves', [])):
            for m in data['moves']:
                m.setdefault('move_id', secrets.token_hex(16))
            save_parts_queue(data)
        moves = list(data.get('moves') or []) if isinstance(data, dict) else []
    if not moves:
        return 0
    sheet = get_sheet_client()
    try:
        ws = sheet.worksheet('Движение запчастей 2')
    except gspread.exceptions.WorksheetNotFound:
        ws = sheet.add_worksheet('Движение запчастей 2', 2000, 10)
        ws.update('A1:J1', [['Дата', 'Мастер', 'Действие', 'Запчасть', 'Количество', 'Цена', 'Сумма', 'Заявка', 'Госномер', 'Даркстор']], value_input_option='RAW')
    values = [[m['time'], m['master'], m['action'], m['name'], m['qty'], m.get('price', 0), m.get('sum', 0), m.get('uid', ''), m.get('gos', ''), m.get('darks', '')] for m in moves]
    if ws.col_count < 11:
        ws.add_cols(11 - ws.col_count)
    recorded = set(ws.col_values(11))
    missing = [row + [m['move_id']] for m, row in zip(moves, values) if m['move_id'] not in recorded]
    if missing:
        ws.append_rows(missing, value_input_option='RAW', table_range='A:K')
    recorded = ws.col_values(11)
    if any(recorded.count(m['move_id']) != 1 for m in moves):
        raise ValueError('Не все движения запчастей подтверждены в таблице')
    write_trunk_sheet(sheet)
    with data_file_lock('parts-queue'), _trunk_lock:
        data = read_json_if_present(PARTS_QUEUE_FILE, {'moves': [], 'log': []})
        left = data.get('moves') or []
        data['moves'] = left[len(moves):] if len(left) >= len(moves) else []
        save_parts_queue(data)
    logger.info(f"✅ Движение запчастей записано: {len(moves)}")
    return len(moves)

def write_trunk_sheet(sheet):
    parts_now()
    try:
        ws = sheet.worksheet('Багажник')
    except Exception:
        ws = sheet.add_worksheet('Багажник', 400, 5)
    rows = [['Мастер', 'Запчасть', 'Количество', 'Цена', 'Сумма']]
    stored = load_trunks()
    for master in field_masters():
        bag = stored.get(master) or {}
        for name, price in PARTS:
            qty = int(bag.get(name) or 0)
            if qty == 0:
                continue
            rows.append([master, name, qty, price, qty * price])
    ws.clear()
    ws.update('A1', rows, value_input_option='RAW')

def drain_trunk_moves():
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        pending = data.get('_pending_moves', {})
        if not pending:
            return
        snapshot = dict(pending)
    for key, args in snapshot.items():
        queue_part_move(*args, move_id=key)
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        for key in snapshot:
            data.get('_pending_moves', {}).pop(key, None)
        save_trunks(data)


def record_stock_move(data, key, master, action, name, qty, uid='', gos='', darks=''):
    data.setdefault('_pending_moves', {})[key] = [master, action, name, qty, uid, gos, darks]


def spend_parts(master, items, uid='', gos='', darks='', operation_id=''):
    parts_now()
    clean = {}
    for item in items:
        name = FIELD_PART_STOCK_NAMES.get(item.get('name'), item.get('name'))
        qty = int(item.get('qty') or 0)
        if qty <= 0 or name not in PARTS_SET:
            return False, 'Проверьте запчасти и количество'
        clean[name] = clean.get(name, 0) + qty
    if not clean:
        return True, ''
    token = operation_id or uid
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        receipts = data.setdefault('_repairs', {})
        if token in receipts and receipts[token] != clean:
            return False, 'Ранее для этого ремонта сохранены другие запчасти'
        if token not in receipts:
            bag = data.setdefault(master, {})
            for name, qty in clean.items():
                bag[name] = int(bag.get(name) or 0) - qty
                record_stock_move(data, f'repair:{token}:{name}', master, 'Поставил', name, qty, uid, gos, darks)
            receipts[token] = clean
            save_trunks(data)
            negative = [(name,bag[name]) for name in clean if bag[name] < 0]
        else:
            negative = []
    drain_trunk_moves()
    for name, qty in negative:
        notify_trunk_minus(master, name, qty)
    return True, ', '.join(f'{name} x{qty}' for name, qty in clean.items())


def duplicate_marks():
    raw = read_cache('duplicates.json') or {}
    items = raw.get('uids') if isinstance(raw, dict) else []
    return set(items or [])

def save_duplicate_marks(uids):
    write_cache('duplicates.json', {'uids': list(uids)[-4000:]})

def return_duplicate_parts(uid):
    uid = str(uid or '').strip()
    if not uid:
        return False, 'Нет заявки'
    marks = duplicate_marks()
    if uid in marks:
        return False, 'Этот дубль уже отмечен, запчасти уже вернули'
    moves = [move for move in parts_log() if str(move.get('uid') or '') == uid and move.get('action') == 'Поставил']
    if not moves:
        return False, 'На этой заявке запчастей не было'
    returned = []
    for move in moves:
        master = (move.get('master') or '').strip()
        name = (move.get('name') or '').strip()
        qty = int(move.get('qty') or 0)
        if not master or not name or qty <= 0:
            continue
        change_trunk(master, name, qty)
        queue_part_move(master, 'Возврат дубля', name, qty, uid, move.get('gos') or '', move.get('darks') or '')
        returned.append(f'{name} x{qty}')
    if not returned:
        return False, 'Запчасти этой заявки не разобрал'
    marks.add(uid)
    save_duplicate_marks(marks)
    ticket = find_cached_ticket(uid) or {}
    previous = (ticket.get('note') or '').strip()
    line = 'ДУБЛЬ: запчасти возвращены в багажник (' + ', '.join(returned) + ')'
    note = f'{previous}\n{line}'.strip() if previous else line
    if ticket:
        update_ticket_in_admin_cache(uid, ticket.get('status') or 'done', note)
    try:
        write_trunk_sheet(get_sheet_client())
    except Exception as exc:
        logger.warning(f'Возврат дубля в таблицу не записался: {exc}')
    return True, ', '.join(returned)

REPORT_STATUS = {
    'done': '✅ Выполнено',
    'fail': '⏹️ Обработано',
    'evacuation': '🔧 Эвакуация',
    'replace_yes': '✅ Выполнено',
    'taken_no_replace': '🔵 Доделать',
    'replace_no': '🔵 Доделать',
    'redo': '🔵 Доделать',
    'transit_replace': '✅ Выполнено',
    'evacuation_and_replace': '✅ Выполнено',
    'transit_bulk_close': '✅ Выполнено',
}

def report_label(task):
    return REPORT_STATUS.get((task or {}).get('type'), '✅ Выполнено')

def report_task_key(task):
    if task.get('data', {}).get('accepted_at'):
        return 'event:' + str(task.get('operation_id') or task['qid'])
    return str((task or {}).get('uid') or '').strip() + '|' + report_label(task)

def load_report_ledger():
    data = read_cache('report_keys.json') or {}
    keys = data.get('keys') if isinstance(data, dict) else []
    return set(keys or [])

def save_report_ledger(keys):
    write_cache('report_keys.json', {'keys': list(keys)[-20000:]})

def sheet_report_keys():
    try:
        sheet = get_sheet_client().worksheet('Отчет мастера')
    except gspread.exceptions.WorksheetNotFound:
        return set()
    rows = sheet.get_all_values()
    keys = set()
    for row in rows[1:]:
        uid = row[2].strip() if len(row) > 2 else ''
        status = row[7].strip() if len(row) > 7 else ''
        if uid:
            keys.add(uid + '|' + status)
            if len(row) > 13 and str(row[13]).startswith('event:'):
                keys.add(str(row[13]))
    return keys

def set_queue_note(error):
    with data_file_lock('queue'):
        data = _load_queue()
        data['last_error'] = str(error or '')
        if is_quota_error(error):
            attempts = min(int(data.get('quota_attempts') or 0) + 1, 4)
            data['quota_attempts'] = attempts
            data['retry_at'] = time.time() + min(60 * 2 ** (attempts - 1), 300) + random.random()
        data['last_error_at'] = get_msk_now().strftime('%d.%m.%Y %H:%M') if error else ''
        _save_queue(data)

def report_tasks_of(tasks):
    rows = []
    for task in tasks or []:
        data = task.get('data') or {}
        if data.get('skip_report') or task.get('type') in ('assign', 'status_update'):
            continue
        rows.append(task)
    return rows

def flush_queue():
    with data_file_lock('queue-flush', blocking=False) as acquired:
        if not acquired:
            return 0
        return flush_queue_locked()


def update_delivery_task(qid, **updates):
    with data_file_lock('queue'):
        queue_data = _load_queue()
        for task in queue_data['tasks']:
            if task.get('qid') == qid:
                task.update(updates)
                if (task.get('data') or {}).get('evacuation_delivery'):
                    db.evacuation_journal_save(task)
                _save_queue(queue_data)
                break


def deliver_queued_evacuations(tasks, journal_ready=True):
    blocked = set()
    attempted = 0
    for task in tasks:
        uid = task.get('uid')
        data = task.get('data') or {}
        if uid in blocked or not data.get('evacuation_delivery'):
            continue
        if not journal_ready:
            blocked.add(uid)
            continue
        if attempted >= 2 or time.time() < (task.get('delivery_retry_at') or 0):
            blocked.add(uid)
            continue
        attempted += 1
        try:
            with data_file_lock('transit-report'):
                mark_swap_done(uid)
                write_evacuation_to_sheet(task)
        except Exception as exc:
            update_delivery_task(task['qid'], delivery_error=str(exc)[:240],
                                 delivery_retry_at=time.time() + 60)
            if is_quota_error(exc):
                raise
            blocked.add(uid)
    return blocked


def flush_queue_locked():
    if not flush_lock.acquire(blocking=False):
        return 0
    try:
        try:
            with data_file_lock('queue'):
                queue_data = _load_queue()
                try:
                    restore_evacuation_queue(queue_data)
                    journal_ready = True
                except Exception as exc:
                    logger.warning('Журнал замен недоступен: %s', type(exc).__name__)
                    journal_ready = False
                tasks = list(queue_data.get('tasks') or [])
                if not tasks or time.time() < (queue_data.get('retry_at') or 0):
                    return 0
                for i, task in enumerate(tasks):
                    if not task.get('qid'):
                        task['qid'] = f"legacy-{i}-{task.get('uid')}"
                _save_queue(queue_data)
                taken = [dict(task) for task in tasks]
                taken_ids = {task['qid'] for task in taken}
            blocked = deliver_queued_evacuations(taken, journal_ready)
            ready = [task for task in taken if task.get('uid') not in blocked]
            skipped = {task['qid'] for task in taken if task.get('uid') in blocked}
            skipped.update(apply_queue_to_sheets(ready))
            report_tasks = []
            for task in taken:
                if task.get('qid') in skipped:
                    continue
                report_tasks.extend(report_tasks_of([task]))
            ledger = load_report_ledger()
            need_sheet = [task for task in report_tasks if report_task_key(task) not in ledger]
            if need_sheet:
                ledger |= sheet_report_keys()
            fresh = []
            for task in report_tasks:
                if report_task_key(task) in ledger:
                    continue
                fresh.append(task)
            if fresh:
                write_to_report(fresh)
                for task in fresh:
                    ledger.add(report_task_key(task))
            for task in report_tasks:
                data = dict(task.get('data') or {})
                if data.get('accepted_at') or task in fresh:
                    data.update(uid=task['uid'], accepted_at=task_acceptance_time(task), report_key=report_task_key(task))
                    append_master_history(data.get('master'), task.get('type'), data)
            if report_tasks or fresh:
                save_report_ledger(ledger)
            delivered_evacuations = [task for task in taken if task['qid'] not in skipped
                                     and (task.get('data') or {}).get('evacuation_delivery')]
            for task in delivered_evacuations:
                if task['type'] == 'evacuation_and_replace':
                    data = task['data']
                    label = data.get('old_data', {}).get('gos') or task['uid']
                    notify_dark_event(data['darks_number'], f'✅ {label} заменен и готов к эксплуатации', task['uid'], 'replaced')
            db.evacuation_journal_complete([task['uid'] for task in delivered_evacuations])
            with data_file_lock('queue'):
                queue_data = _load_queue()
                queue_data['tasks'] = [task for task in (queue_data.get('tasks') or []) if task.get('qid') not in taken_ids or task.get('qid') in skipped]
                queue_data['last_sync'] = get_msk_now().strftime('%Y-%m-%d %H:%M:%S')
                queue_data['last_error'] = ''
                queue_data['last_error_at'] = ''
                queue_data.pop('retry_at', None)
                queue_data.pop('quota_attempts', None)
                _save_queue(queue_data)
                operation_journal.complete_many('queue', taken_ids - skipped)
            for task in delivered_evacuations:
                data = task['data']
                if task.get('type') == 'evacuation_and_replace':
                    threading.Thread(target=maybe_ask_rating, args=(data['darks_number'], data['master']), daemon=True).start()
            logger.info('Очередь: подтверждено %s, осталось на сверку %s, новых строк отчёта %s',
                        len(taken_ids - skipped), len(skipped), len(fresh))
            return len(fresh)
        except Exception as exc:
            try:
                set_queue_note(exc)
            except Exception:
                logger.error(f'Не записал ошибку очереди: {exc}')
            raise
    finally:
        try:
            flush_parts_queue()
        except Exception as e:
            logger.error(f"Ошибка записи запчастей: {e}")
        flush_lock.release()


# ============================================================
# ЗАПИСЬ В "ОТЧЕТ МАСТЕРА"
# ============================================================
def write_to_report(tasks, recovery=None):
    try:
        sheet_client = get_sheet_client()
        try:
            report_sheet = sheet_client.worksheet("Отчет мастера")
        except gspread.exceptions.WorksheetNotFound:
            if recovery is not None:
                raise
            report_sheet = sheet_client.add_worksheet("Отчет мастера", 100, 20)
        if not report_sheet.row_values(1):
            if recovery is not None:
                raise ValueError('Нет заголовка отчёта')
            headers = ['Дата выполнения', 'Мастер', 'ID заявки', 'Госномер', 'Описание',
                       'Тип техники', 'Количество', 'Статус', 'Запчасти', 'Комментарий',
                       'Номер даркстора', 'Время создания заявки', 'Статус обработки', 'ID результата']
            if report_sheet.col_count < len(headers):
                report_sheet.add_cols(len(headers) - report_sheet.col_count)
            report_sheet.update(values=[headers], range_name='A1:N1')
        current_rows = report_sheet.get_all_values()
        if recovery is not None:
            if not current_rows or _sheet_cell(current_rows[0],13) != 'ID результата':
                raise ValueError('Проверь заголовок отчёта')
            if any(_sheet_cell(row,13) in recovery or _sheet_cell(row,2)==tasks[0]['uid']
                   and _sheet_cell(row,1)==t['data']['master'] and _sheet_cell(row,7)==report_label(t)
                   for row in current_rows[1:] for t in tasks):
                raise ValueError('Отчёт изменился')
        if current_rows and len(current_rows[0]) > 13 and current_rows[0][13] not in ('','ID результата'):
            raise ValueError('В «Отчет мастера» столбец N занят. Нужна сверка.')
        if report_sheet.col_count < 14:
            report_sheet.add_cols(14 - report_sheet.col_count)
        if current_rows and (len(current_rows[0]) <= 13 or not current_rows[0][13]):
            if any(len(row) > 13 and row[13] for row in current_rows[1:]):
                raise ValueError('В столбце N есть данные. Нужна сверка.')
            report_sheet.update_cell(1,14,'ID результата')
        rows = []
        for task in tasks:
            now = task_acceptance_time(task)
            uid = task.get('uid')
            task_type = task.get('type')
            data = task.get('data', {})
            master = data.get('master', '')
            darks_number = data.get('darks_number', '')
            parts = data.get('parts', '')
            reason = data.get('reason', '')
            extra = data.get('extra', '')
            
            ticket = None
            if uid in uid_index:
                ticket = uid_index[uid]['ticket']
            if not ticket:
                ticket = find_cached_ticket(uid) or {}
            if recovery is not None:
                ticket = recovery[report_task_key(task)]
            if not ticket:
                logger.warning(f"Заявка {uid} не найдена в кэше, в отчёт пишем то, что пришло от мастера")
            
            status_map = {
                'done': '✅ Выполнено',
                'fail': '⏹️ Обработано',
                'evacuation': '🔧 Эвакуация',
                'replace_yes': '✅ Выполнено',
                'taken_no_replace': '🔵 Доделать',
                'replace_no': '🔵 Доделать',
                'redo': '🔵 Доделать',
                'transit_replace': '✅ Выполнено'
            }
            status = status_map.get(task_type, '✅ Выполнено')
            
            if ticket.get('type') in ['Аккумуляторная батарея', 'Зарядное устройство']:
                quantity = parts or extra or '1'
            else:
                quantity = '-'
            
            rows.append([now, master, uid, ticket.get('gos', ''), ticket.get('desc', ''), ticket.get('type', ''),
                         quantity, status, parts or extra or '-', reason or '-', darks_number or ticket.get('darks', ''),
                         ticket.get('created', ''), 'Новый', report_task_key(task)])

        if rows:
            report_sheet.append_rows(rows, table_range='A:N', value_input_option='RAW', insert_data_option='INSERT_ROWS')
            saved = report_sheet.col_values(14)
            if any(saved.count(row[-1]) != 1 for row in rows):
                raise ValueError('Не все строки отчёта мастера подтверждены')
            logger.info('Записано строк в отчёт мастера: %s', len(rows))

    except Exception as e:
        logger.error(f"❌ Ошибка записи в Отчет мастера: {e}")
        raise

# ============================================================
# ФОНОВЫЙ ПРОЦЕСС ОБРАБОТКИ ОЧЕРЕДИ
# ============================================================
def retry_pending_deliveries():
    for retry in (retry_purchase_sync, retry_pending_shifts, retry_notifications, retry_iot_operations,
                  retry_transit_results, retry_document_logs, retry_admin_tickets, write_zelenograd_sheet):
        try:
            retry()
        except Exception as exc:
            logger.warning('Повтор %s отложен: %s', retry.__name__, exc)


def process_queue_background():
    while True:
        try:
            time.sleep(10)
            try:
                flush_queue()
            finally:
                retry_pending_deliveries()
            drop_retired_masters()
            update_route_tracking()
            if time.time() - _app_started_at < 30:
                continue
            if time.time() - _last_google_import >= 180:
                import_new_tickets_from_google()
        except Exception as e:
            logger.error(f"❌ Ошибка в фоновом процессе: {e}")

_queue_thread_started = False

def ensure_queue_thread():
    global _queue_thread_started
    if _queue_thread_started:
        return
    _queue_thread_started = True
    threading.Thread(target=process_queue_background, daemon=True).start()

# ============================================================
# ОТПРАВКА УВЕДОМЛЕНИЙ
# ============================================================
def tg_plain(value):
    return html.escape(str(value or ''), quote=False)

def ticket_mark(ticket):
    kind = str((ticket or {}).get('type') or '').lower()
    if 'аккумулятор' in kind:
        return '🔋'
    if 'заряд' in kind:
        return '⚡'
    return '🚲'

def curator_ticket_line(ticket):
    if ticket.get('type') in ('Аккумуляторная батарея', 'Зарядное устройство'):
        name = ticket.get('type')
    else:
        name = ticket.get('gos') or 'Без номера'
    return f'{ticket_mark(ticket)} {tg_plain(name)} | {tg_plain(ticket.get("desc") or "-")}'

def curator_notice_groups():
    tickets = []
    cache = get_admin_cache() or {}
    for dir_data in cache.get('directions', {}).values():
        tickets.extend(dir_data.get('tickets') or [])
    if not tickets:
        tickets = get_tickets_from_sheets()
    groups = {}
    for ticket in tickets:
        if not ticket.get('master') or not is_active_status(ticket.get('status')):
            continue
        groups.setdefault(str(ticket.get('darks') or ''), []).append(ticket)
    payload = []
    for dark, items in groups.items():
        if not dark:
            continue
        address = (items[0].get('address') or '').strip()
        names = []
        for ticket in items:
            master = (ticket.get('master') or '').strip()
            if master and master not in names:
                names.append(master)
        master_title = 'Вам назначен мастер' if len(names) < 2 else 'Вам назначены мастера'
        transit = [ticket for ticket in items if is_transit_master(ticket.get('master')) and not is_power_ticket(ticket)]
        power = [ticket for ticket in items if is_power_ticket(ticket)]
        repair = [ticket for ticket in items if not is_power_ticket(ticket) and not is_transit_master(ticket.get('master'))]
        lines = [
            'Привет!',
            f'{master_title}: {", ".join(names)}',
            '',
            f'<b>{tg_plain(address)} (даркстор {tg_plain(dark)})</b>',
        ]
        if transit:
            lines.append('')
            lines.append('<b>ЭВАКУАЦИЯ ВЕЛОСИПЕДА</b>')
            lines.append(f'Заявки ({len(transit)}):')
            for ticket in transit:
                lines.append(curator_ticket_line(ticket))
        if power:
            lines.append('')
            lines.append(f'Заявки ({len(power)}):')
            for ticket in power:
                lines.append(curator_ticket_line(ticket))
        if repair:
            lines.append('')
            lines.append(f'Заявки ({len(repair)}):')
            for ticket in repair:
                lines.append(curator_ticket_line(ticket))
        lines.append('')
        if repair:
            lines.append('Подготовьте, пожалуйста, технику к ремонту')
        if transit:
            lines.append('Подготовьте, пожалуйста, велосипед к эвакуации')
        lines.append('Хорошего дня!')
        payload.append({'darks': dark, 'text': '\n'.join(lines), 'count': len(items)})
    return payload

def curator_sent_map():
    data = read_cache('curator_sent.json') or {}
    data.pop('updated_at', None)
    return data

def remember_curator_sent(rows):
    current = curator_sent_map()
    now = get_msk_now().strftime('%d.%m %H:%M')
    for row in rows:
        current[str(row.get('darks') or '')] = {
            'at': now,
            'sent': int(row.get('sent') or 0),
            'tickets': int(row.get('tickets') or 0),
        }
    write_cache('curator_sent.json', current)
    return curator_sent_map()

def notify_curators(message):
    try:
        groups = curator_notice_groups()
        if not groups:
            return {'success': False, 'error': 'Нет назначенных заявок'}
        response = requests.post(
            f"{BOT_API_URL}/send_notification",
            json={"groups": groups},
            timeout=20,
        )
        if response.status_code != 200:
            return {'success': False, 'error': 'Бот не принял сообщение'}
        body = {}
        try:
            body = response.json() or {}
        except Exception:
            body = {}
        by_dark = {str(item.get('darks') or ''): int(item.get('sent') or 0) for item in (body.get('results') or [])}
        rows = []
        for group in groups:
            dark = str(group.get('darks') or '')
            sent = by_dark.get(dark, 1 if not body.get('results') else 0)
            rows.append({'darks': dark, 'sent': sent, 'tickets': int(group.get('count') or 0)})
        marks = remember_curator_sent(rows)
        return {'success': True, 'marks': marks, 'count': body.get('count', 0)}
    except Exception as e:
        logger.warning(f'Не отправились сообщения кураторам: {e}')
        return {'success': False, 'error': 'Не отправилось'}

def login_required(f):
    # проверка входа объявлена до маршрутов, иначе сайт не запускается
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('authenticated'):
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'error': 'Сессия истекла. Обновите страницу и войдите снова.'}), 401
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated_function

def curator_chat_ids():
    found = []
    seen = set()
    for info in (load_darks_reference() or {}).values():
        raw = info.get('curator_ids') or ''
        for part in re.split(r'[,;\s]+', str(raw)):
            token = part.strip()
            if token.isdigit() and token not in seen:
                seen.add(token)
                found.append(token)
    return found

def send_via_master_notify(chat_id, text):
    response = requests.post(
        f'{BOT_API_URL}/notify_master',
        json={'chat_id': chat_id, 'text': text},
        timeout=20,
    )
    if response.status_code != 200:
        return False
    try:
        body = response.json()
    except Exception:
        return False
    return bool(body.get('success'))

@app.route('/api/broadcast_curators', methods=['POST'])
@login_required
def api_broadcast_curators():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    text = ((request.json or {}).get('text') or '').strip()
    if not text:
        return jsonify({'success': False, 'error': 'Напишите текст'})
    try:
        response = requests.post(
            f'{BOT_API_URL}/broadcast',
            json={'text': text},
            timeout=40,
        )
        body = {}
        try:
            body = response.json() if response.content else {}
        except Exception:
            body = {}
        if response.status_code == 200 and body.get('success'):
            return jsonify({'success': True, 'count': body.get('count', 0)})
    except Exception as exc:
        logger.warning(f'Общая рассылка бота не ответила: {exc}')
    ids = curator_chat_ids()
    if not ids:
        return jsonify({'success': False, 'error': 'В столбце G листа Дарксторы нет Telegram ID кураторов'})
    sent = 0
    for chat_id in ids:
        try:
            if send_via_master_notify(chat_id, text):
                sent += 1
        except Exception as exc:
            logger.warning(f'Не ушло куратору {chat_id}: {exc}')
    if not sent:
        return jsonify({'success': False, 'error': 'Сообщение никому не ушло'})
    return jsonify({'success': True, 'count': sent})

def generate_curator_message(tickets_data):
    now = get_msk_now().strftime('%d.%m.%Y %H:%M')
    message = f"📢 Привет, на связи Vanta Bikes! ({now})\n\n"
    groups = {}
    for t in tickets_data:
        darks = t.get('darks', 'без номера')
        if darks not in groups:
            groups[darks] = {
                'address': t.get('address', 'Адрес не указан'),
                'tickets': []
            }
        groups[darks]['tickets'].append(t)

    for darks, group in groups.items():
        message += f"📍 {group['address']} (даркстор {darks})\n"
        message += f"📋 Заявки ({len(group['tickets'])}):\n"
        for t in group['tickets']:
            if t.get('type') in ['Аккумуляторная батарея', 'Зарядное устройство']:
                identifier = t.get('type', 'Без номера')
            else:
                identifier = t.get('gos', 'Без номера')
            message += f"   {identifier} | {t.get('desc', '-')}\n"
        message += "\n"

    message += "Подготовьте, пожалуйста, технику к ремонту\n"
    message += "Хорошего дня! 🙌"
    return message

# ============================================================
# АВТОРИЗАЦИЯ
# ============================================================
@app.route('/api/bike_location')
@login_required
def api_bike_location():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    iot = resolve_ticket_iot(request.args.get('iot', ''), request.args.get('darks', ''), request.args.get('gos', ''))
    if not normalize_iot(iot):
        return jsonify({'success': False, 'error': 'У этого номера нет IoT в базе велосипедов'})
    point = lookup_bike_point(iot)
    if not point or point.get('lat') is None or point.get('lon') is None:
        return jsonify({'success': False, 'error': _xdevice_error or 'Точки для этого IoT нет'})
    lat = point['lat']
    lon = point['lon']
    when = ""
    if point.get('at'):
        try:
            when = datetime.fromtimestamp(point['at'] / 1000, MSK).strftime('%d.%m %H:%M')
        except Exception:
            when = ""
    return jsonify({
        'success': True,
        'lat': lat,
        'lon': lon,
        'online': point['online'],
        'at': when,
        'url': f'https://yandex.ru/maps/?ll={lon},{lat}&pt={lon},{lat}&z=16&l=map',
    })

def bot_hook_ok():
    return request.headers.get('X-Bot-Key') == BOT_HOOK_KEY


@app.route('/api/curator_survey', methods=['GET', 'POST'])
def api_curator_survey():
    if not bot_hook_ok():
        abort(403)
    if request.method == 'GET':
        return jsonify(get_campaign(CACHE_DIR))
    data = request.get_json(silent=True) or {}
    chat_id = str(data.get('chat_id') or '').strip()
    if not chat_id.isdigit() or len(chat_id) > 24 or data.get('action') not in ('status', 'answer'):
        return jsonify({'error': 'Данные куратора не получены.'}), 400
    actor = {key: str(data.get(key) or '').strip()[:160] for key in ('name', 'username', 'darks')}
    try:
        return jsonify(survey_progress(CACHE_DIR, {**actor, 'chat_id': chat_id}, data))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400


@app.route('/admin/curator-survey', methods=['GET', 'POST'])
@login_required
def admin_curator_survey():
    if session.get('role') != 'admin':
        abort(403)
    if request.method == 'POST':
        if not secrets.compare_digest(csrf_token().encode(), request.form.get('csrf', '').encode()):
            abort(403)
        get_campaign(CACHE_DIR, launch=True)
        return redirect(url_for('admin_curator_survey'))
    state, rows, counts = survey_report(CACHE_DIR)
    def format_time(value):
        return datetime.fromtimestamp(value, MSK).strftime('%d.%m.%Y %H:%M') if value else ''
    return render_template('admin_curator_survey.html', state=state, rows=rows, counts=counts, questions=QUESTIONS,
                           format_time=format_time, csrf=csrf_token())


@app.post('/api/curator_ticket_edit')
def api_curator_ticket_edit():
    if not bot_hook_ok():
        abort(403)
    data = request.get_json(silent=True) or {}
    uid = str(data.get('uid') or '').strip()
    darks = str(data.get('darks') or '').strip()
    usernames = {str(data.get(key) or '').strip().lstrip('@').casefold() for key in ('username', 'account_username')}
    usernames.discard('')
    if not uid or not darks or not usernames or data.get('action') not in ('check', 'append'):
        return jsonify({'state': 'unavailable'}), 400
    with data_file_lock('curator-ticket-edit'):
        try:
            sheet = get_sheet_client().worksheet('Заявки бот')
            cached = find_cached_ticket(uid) or {}
            entries = sheet.get('A:K')
            offset = ticket_header_rows(entries, 'Заявки бот', 10)
            matches = [(index, row) for index, row in enumerate(entries[offset:], offset + 1) if _sheet_cell(row, 10) == uid]
            if len(matches) != 1:
                return jsonify({'state': 'missing'})
            number, row = matches[0]
            author = _sheet_cell(row, 4).lstrip('@').casefold()
            if _sheet_cell(row, 0) != darks or author not in usernames or not _sheet_cell(row, 3):
                return jsonify({'state': 'missing'})
            if live_ticket_rows({uid}).get(uid) != ('Заявки бот', number):
                return jsonify({'state': 'unavailable'}), 409
            description = _sheet_cell(row, 2)
            addition = str(data.get('addition') or '').strip()
            previous = data.get('previous')
            updated = '\n'.join(filter(None, (previous, addition))) if isinstance(previous, str) else ''
            if data['action'] == 'append' and updated == description and 3 <= len(addition) <= 500:
                return jsonify({'state': 'saved', 'description': description})
            pending_master = pending_assignment(uid, read_queue().get('tasks', []))
            assigned = (_sheet_cell(row, 6) or cached.get('master')) if pending_master is None else pending_master
            if assigned:
                return jsonify({'state': 'assigned'})
            if 'выполнено' in _sheet_cell(row, 7).lower() or cached.get('status') == 'done':
                return jsonify({'state': 'closed'})
            if data['action'] == 'check':
                return jsonify({'state': 'editable', 'description': description})
            if not 3 <= len(addition) <= 500:
                return jsonify({'state': 'invalid'}), 400
            if previous != description:
                return jsonify({'state': 'changed', 'description': description})
            sheet.update(values=[[updated]], range_name=f'C{number}', value_input_option='RAW')
            event = {'uid': uid, 'darks': darks, 'author': author, 'chat_id': str(data.get('chat_id') or ''),
                     'before': description, 'after': updated, 'time': get_msk_now().isoformat()}
            try:
                with open(get_cache_path('curator_ticket_edits.jsonl'), 'a', encoding='utf-8') as history:
                    history.write(json.dumps(event, ensure_ascii=False) + '\n')
                    history.flush()
                    os.fsync(history.fileno())
            except OSError as exc:
                logger.error('Не записана история дополнения %s: %s', uid, exc)
            if cached:
                update_ticket_in_admin_cache(uid, cached.get('status') or 'pending',
                                             display_desc=updated, extra={'desc': updated})
            return jsonify({'state': 'saved', 'description': updated})
        except Exception as exc:
            logger.warning('Дополнение заявки %s: %s', uid, type(exc).__name__)
            return jsonify({'state': 'unavailable'}), 503

def dispute_actor(note):
    for line in reversed((note or '').splitlines()):
        if ',' not in line:
            continue
        name = line.rsplit(',', 1)[-1].strip()
        if name in field_masters():
            return name
    return ''

def resolve_bot_bike(rows, item):
    frame = str(item.get('serial') or '').strip().upper()
    letters = str.maketrans('АВЕКМНОРСТУХ', 'ABEKMHOPCTYX')
    gos = normalize_gos(item.get('gos')).translate(letters)
    darks = str(item.get('darks') or '').strip()
    iot = ensure_iot_prefix(normalize_iot(item.get('iot')))
    matches = []
    for row in rows[1:]:
        if darks and _sheet_cell(row, 4) != darks:
            continue
        candidate_iot = ensure_iot_prefix(normalize_iot(_sheet_cell(row, 2)))
        if frame:
            matched = _sheet_cell(row, 0).upper() == frame
        elif gos:
            matched = normalize_gos(_sheet_cell(row, 1)).translate(letters) == gos
        else:
            matched = bool(iot and iot == candidate_iot)
        if matched:
            matches.append(candidate_iot)
    return matches[0] if len(matches) == 1 else ''


def bot_bike_map(rows, item):
    result = {'gos': item.get('gos') or '', 'url': '', 'at': '', 'saved': False}
    iot = resolve_bot_bike(rows, item)
    if not iot:
        return {**result, 'error': 'В действующем учёте не найден однозначный IoT для велосипеда'}
    point = lookup_bike_point(iot)
    saved = not point or point.get('lat') is None or point.get('lon') is None
    if saved:
        point = remembered_point(iot)
    if not point:
        return {**result, 'error': 'Нет точки'}
    from_history = bool(point.get('from_history'))
    when = ''
    try:
        stamp = float(0 if from_history else point.get('at') or 0)
        if stamp > 1e11:
            stamp /= 1000
        if stamp > 0:
            when = datetime.fromtimestamp(stamp, MSK).strftime('%d.%m.%Y %H:%M')
    except (ValueError, TypeError, OSError, OverflowError):
        pass
    return {**result, 'url': yandex_map_url(point['lat'], point['lon']), 'at': when,
            'saved': bool(saved or from_history or point.get('online') is False)}


@app.route('/api/bot_map')
def api_bot_map():
    if not bot_hook_ok():
        return jsonify({'success': False, 'error': 'Нет доступа'}), 403
    result = bot_bike_map(load_bike_rows(max_age=60), request.args)
    return jsonify({'success': bool(result['url']), **result})


@app.route('/api/bot_maps', methods=['POST'])
def api_bot_maps():
    if not bot_hook_ok():
        return jsonify({'success': False, 'error': 'Нет доступа'}), 403
    bikes = (request.json or {}).get('bikes') or []
    items = [item for item in bikes[:40] if isinstance(item, dict)]
    if not items:
        return jsonify({'success': True, 'maps': []})
    rows = load_bike_rows(max_age=60)
    pool = ThreadPoolExecutor(max_workers=6)
    futures = {pool.submit(bot_bike_map, rows, item): index for index, item in enumerate(items)}
    results = [{'gos': item.get('gos') or '', 'url': '', 'error': 'Геопозиция временно недоступна'} for item in items]
    try:
        for future in as_completed(futures, timeout=16):
            results[futures[future]] = future.result()
    except FutureTimeout:
        logger.warning('Часть точек парка не успела прийти')
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return jsonify({'success': True, 'maps': results})


@app.route('/api/curator_dispute', methods=['POST'])
def api_curator_dispute():
    if not bot_hook_ok():
        return jsonify({'success': False, 'error': 'Нет доступа'}), 403
    data = request.json or {}
    uid = (data.get('uid') or '').strip()
    text = (data.get('text') or '').strip()
    event = (data.get('event') or '').strip()
    darks = str(data.get('darks') or '').strip()
    if not uid or len(text) < 3:
        return jsonify({'success': False, 'error': 'Нет текста'})
    ticket = find_cached_ticket(uid)
    if not ticket:
        return jsonify({'success': False, 'error': 'Заявка не найдена'}), 404
    if darks and str(ticket.get('darks') or '') != darks:
        return jsonify({'success': False, 'error': 'Чужая точка'}), 403
    previous = (ticket.get('note') or '').strip()
    if any(line.startswith(('Оспорено куратором ', 'Повторный спор ')) and line.partition(': ')[2] == text
           for line in previous.splitlines()):
        return jsonify(success=True, reopened=ticket.get('status') == 'pending')
    moment = get_msk_now().strftime('%d.%m %H:%M')
    repeat = 'Оспорено куратором' in previous or 'Повторный спор' in previous
    replaced = event == 'replaced'
    label = ticket_label(ticket)
    source = ticket.get('source') or source_of(uid)
    if source not in ('Заявки', 'Заявки бот', 'Импорт М4'):
        source = 'Заявки'
    row_index = ticket.get('row_index')
    if repeat or replaced:
        line = f"Повторный спор {moment}: {text}" if repeat else f"Оспорено куратором {moment}: {text}"
        note = f'{previous}\n{line}'.strip() if previous else line
        kept = {
            'done': '✅ Выполнено',
            'processed': '⏹️ Обработано',
            'evacuation': '🔧 Эвакуация',
            'todo': '🔵 Доделать',
            'pending': '🟡 В работе',
        }.get(ticket.get('status'), ticket.get('status') or '🟡 В работе')
        update_ticket_in_admin_cache(uid, ticket.get('status') or 'done', note)
        add_to_queue({
            'uid': uid,
            'source': source,
            'row_index': row_index,
            'type': 'status_update',
            'data': {
                'status': kept,
                'new_status': ticket.get('status') or 'done',
                'note': note,
                'skip_report': True,
            },
        })
        remember_dispute(ticket, darks, text)
        return jsonify({'success': True, 'reopened': False})
    line = f"Оспорено куратором {moment}: {text}"
    note = f'{previous}\n{line}'.strip() if previous else line
    master = (ticket.get('master') or '').strip() or dispute_actor(previous)
    update_ticket_in_admin_cache(uid, 'pending', note, extra={
        'master': '',
        'evac_reason': '',
        'is_done': False,
        'is_active': True,
    })
    remember_master_cleared(uid)
    if master:
        remove_ticket_from_master_cache(master, uid)
    refresh_master_caches_from_admin()
    add_to_queue({
        'uid': uid,
        'source': source,
        'row_index': row_index,
        'type': 'status_update',
        'data': {
            'status': '🟡 В работе',
            'new_status': 'pending',
            'note': note,
            'skip_report': True,
            'master': '',
            'write_master': True,
        },
    })
    if master:
        for chat_id in master_chat_ids(master):
            try:
                send_via_master_notify(chat_id, f'Куратор не принял {label}. Заявка снята с вас: {text}')
            except Exception as exc:
                logger.warning(f'Не ушло мастеру о споре: {exc}')
    remember_dispute(ticket, darks, text)
    return jsonify({'success': True, 'reopened': True})

def send_bike_command(object_id, command):
    token = xdevice_token()
    if not token:
        return False, "В настройках сервера нет ключа XDEVICE_TOKEN"
    url = "https://app.xdevice.ru/api/v1/objects/" + str(object_id) + "/commands/" + command
    try:
        response = requests.post(
            url,
            json={},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=25,
        )
    except Exception as exc:
        logger.warning(f"Команда вело не ушла: {exc}")
        return False, "Сервер IoT не ответил"
    if response.status_code == 400 and "error_offline" in response.text:
        return False, "Велосипед не на связи. Команда не дошла."
    if response.status_code >= 400:
        logger.warning(f"Команда вело {command} для {object_id}: {response.status_code} {response.text[:180]}")
        return False, "Команда не принята"
    return True, ""

@app.route('/api/bike_power', methods=['POST'])
@login_required
def api_bike_power():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    action = (data.get('action') or '').strip()
    if action not in ('on', 'off'):
        return jsonify({'success': False, 'error': 'Нужно включить или выключить'})
    iot = resolve_ticket_iot(data.get('iot', ''), data.get('darks', ''), data.get('gos', ''))
    if not normalize_iot(iot):
        return jsonify({'success': False, 'error': 'У этого номера нет IoT в базе велосипедов'})
    point = lookup_bike_point(iot)
    object_id = (point or {}).get('object_id') or ''
    if not object_id:
        refresh_xdevice_points(force=True)
        point = lookup_bike_point(iot)
        object_id = (point or {}).get('object_id') or ''
    if not object_id:
        return jsonify({'success': False, 'error': 'Модуль в списке IoT не сопоставился'})
    command = 'unlock' if action == 'on' else 'lock'
    ok, error = send_bike_command(object_id, command)
    if not ok:
        return jsonify({'success': False, 'error': error})
    if point is not None:
        point['lock'] = action == 'off'
    return jsonify({'success': True, 'lock': action == 'off', 'message': 'Велосипед включён' if action == 'on' else 'Велосипед выключен'})

def publish_new_ticket(ticket):
    cache = get_admin_cache() or {}
    directions = cache.get('directions') or {}
    direction = ticket.get('direction') or 'Без направления'
    bucket = directions.get(direction) or {'tickets': [], 'active_count': 0}
    bucket.setdefault('tickets', []).append(ticket)
    bucket['active_count'] = sum(1 for item in bucket['tickets'] if is_active_status(item.get('status')))
    directions[direction] = bucket
    order = ['Напр 1', 'Напр 2', 'Напр 3', 'Напр 4', 'Без направления']
    sorted_directions = {}
    for key in order:
        if key in directions:
            sorted_directions[key] = directions[key]
    for key, value in directions.items():
        if key not in sorted_directions:
            sorted_directions[key] = value
    write_cache('admin_cache.json', {'directions': sorted_directions})
    if ticket.get('uid'):
        uid_index[ticket['uid']] = {
            'source': ticket.get('source'),
            'row_index': ticket.get('row_index'),
            'ticket': ticket,
        }
    _tickets_mem.append(ticket)
    try:
        db.mirror_ticket(ticket)
    except Exception as exc:
        logger.warning(f'Заявка в базу не ушла: {exc}')

def append_admin_ticket_row(row):
    worksheet = get_sheet_client().worksheet('Заявки бот')
    first = worksheet.acell('A1', value_render_option='FORMULA').value or ''
    if str(first).lstrip().startswith('='):
        raise RuntimeError('Лист Заявки бот начинается с формулы')
    padded = (list(row) + [''] * 15)[:15]
    existing = worksheet.col_values(11)
    if not padded[10] or existing.count(padded[10]) > 1:
        raise ValueError('Номер новой заявки пуст или повторяется.')
    already_saved = padded[10] in existing
    if already_saved:
        number = existing.index(padded[10]) + 1
        previous = worksheet.row_values(number)
        if any(_sheet_cell(previous, i) != str(padded[i]).strip() for i in (0, 1, 3, 4, 5, 10)):
            raise ValueError('Номер занят другой заявкой. Создание остановлено.')
    else:
        worksheet.append_rows([padded], table_range='A:O', value_input_option='RAW', insert_data_option='INSERT_ROWS')
        existing = worksheet.col_values(11)
    if existing.count(padded[10]) != 1:
        raise ValueError('Не удалось однозначно подтвердить запись заявки.')
    return existing.index(padded[10]) + 1, already_saved


def deliver_admin_ticket(key, entry):
    try:
        row_index, already_saved = append_admin_ticket_row(entry['row'])
        if already_saved:
            # An assignment or repair may have happened since the first delivery.
            # Import will pick up the current values when this row is not yet cached.
            ticket = find_cached_ticket(entry['uid'])
        else:
            ticket = dict(entry['ticket'], row_index=row_index)
            attach_iot([ticket])
            publish_new_ticket(ticket)
            if ticket.get('master'):
                refresh_master_caches_from_admin()
        operation_journal.mark('admin-ticket', key, 'done')
        return True, ticket
    except Exception as exc:
        operation_journal.mark('admin-ticket', key, 'pending', str(exc))
        return False, None


def retry_admin_tickets():
    with data_file_lock('admin-ticket-create', blocking=False) as acquired:
        if acquired:
            for key, entry, _ in operation_journal.pending('admin-ticket'):
                deliver_admin_ticket(key, entry)

@app.route('/api/bike_search')
@login_required
def api_bike_search():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    query = (request.args.get('q') or '').strip()
    if len(query) < 2:
        return jsonify({'success': False, 'error': 'Введите хотя бы 2 символа'})
    plate_letters = str.maketrans('АВЕКМНОРСТУХ', 'ABEKMHOPCTYX')
    needle_gos = normalize_gos(query).translate(plate_letters)
    needle_iot = normalize_gos(normalize_iot(query))
    needle_text = re.sub(r'\s+', '', query).lower()
    try:
        rows = load_bike_rows()
    except Exception:
        return jsonify({'success': False, 'error': 'База велосипедов сейчас не открылась'})
    if not darks_ref:
        try:
            load_darks_reference()
        except Exception:
            pass
    header = rows[0] if rows else []
    kind_i = sheet_col(header, ['тип вело'], 5)
    company_i = sheet_col(header, ['компания', 'поставщик'], 8)
    hits = []
    for row in rows[1:]:
        serial = (row[0] if row else '').strip()
        gos = (row[1] if len(row) > 1 else '').strip()
        iot = (row[2] if len(row) > 2 else '').strip()
        darks = (row[4] if len(row) > 4 else '').strip()
        serial_key = re.sub(r'\s+', '', serial).lower()
        gos_key = normalize_gos(gos)
        iot_key = re.sub(r'\s+', '', normalize_iot(iot)).lower()
        if not (
            (needle_gos and needle_gos in gos_key.translate(plate_letters))
            or (needle_iot and needle_iot in normalize_gos(iot_key))
            or (needle_text and needle_text in serial_key)
        ):
            continue
        kind = row[kind_i].strip() if len(row) > kind_i else ''
        company = row[company_i].strip() if len(row) > company_i else ''
        point = lookup_bike_point(iot) if normalize_iot(iot) else None
        if not point and gos:
            point = lookup_bike_point(gos)
        if not point and serial:
            point = lookup_bike_point(serial)
        url = ''
        online = bool((point or {}).get('online'))
        saved_point = False
        map_error = ''
        if point and point.get('lat') is not None and point.get('lon') is not None:
            url = yandex_map_url(point['lat'], point['lon'])
        else:
            saved = remembered_point(iot) if normalize_iot(iot) else None
            if saved:
                url = yandex_map_url(saved['lat'], saved['lon'])
                saved_point = True
            elif not normalize_iot(iot):
                map_error = 'В базе велосипеда нет номера IoT.'
            elif point:
                map_error = ('Модуль на связи, но API поставщика не вернул координаты.'
                             if online else 'Модуль найден, но координат в ответе API нет.')
            elif _xdevice_error:
                map_error = _xdevice_error
            else:
                map_error = 'Модуль с этим номером IoT не найден в данных поставщика.'
        info = (darks_ref or {}).get(str(darks)) or {}
        hits.append({
            'serial': serial,
            'gos': gos,
            'iot': iot,
            'darks': darks,
            'address': info.get('address') or '',
            'kind': kind,
            'supplier': company,
            'url': url,
            'online': online,
            'saved_point': saved_point,
            'map_error': map_error,
        })
        if len(hits) >= 20:
            break
    return jsonify({'success': True, 'items': hits})

@app.route('/api/darks_options')
@login_required
def api_darks_options():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    try:
        ref = load_darks_reference(force=request.args.get('refresh')=='1') or {}
    except Exception:
        return jsonify({'success': False, 'error': 'Список дарксторов не открылся'})
    items = []
    for number, info in ref.items():
        number = str(number or '').strip()
        if not number:
            continue
        items.append({
            'number': number,
            'address': (info.get('address') or '').strip(),
        })
    items.sort(key=lambda item: (item['address'] or item['number']))
    return jsonify({'success': True, 'items': items})

@app.route('/api/darks_bikes')
@login_required
def api_darks_bikes():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    darks = str(request.args.get('darks') or '').strip()
    if not darks:
        return jsonify({'success': False, 'error': 'Сначала укажите номер даркстора'})
    try:
        rows = load_bike_rows()
    except Exception:
        return jsonify({'success': False, 'error': 'База велосипедов не открылась'})
    bikes = []
    seen = set()
    for row in rows[1:]:
        home = row[4].strip() if len(row) > 4 else ''
        gos = row[1].strip() if len(row) > 1 else ''
        if home != darks or not gos:
            continue
        key = normalize_gos(gos)
        if key in seen:
            continue
        seen.add(key)
        bikes.append({
            'frame': (row[0] if row else '').strip(),
            'gos': gos,
            'iot': (row[2] if len(row) > 2 else '').strip(),
        })
    bikes.sort(key=lambda item: item['gos'])
    return jsonify({'success': True, 'bikes': bikes})

@app.route('/api/admin_ticket', methods=['POST'])
@login_required
def api_admin_ticket():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    darks = str(data.get('darks') or '').strip()
    bike_type = str(data.get('type') or '').strip()
    custom = str(data.get('custom_type') or '').strip()
    desc = str(data.get('desc') or '').strip()
    gos = str(data.get('gos') or '').strip().upper()
    qty = str(data.get('qty') or '').strip()
    company = str(data.get('company') or '').strip()
    akb_choice = str(data.get('akb') or '').strip()
    taken_frame = str(data.get('frame') or '').strip()
    taken_iot = str(data.get('iot') or '').strip()
    if bike_type == 'Свой вариант':
        bike_type = custom
    task_status = {'Поставка': 'supply', 'Вывоз': 'pickup', 'Замена ГАИ': 'gai'}.get(bike_type)
    if not darks:
        return jsonify({'success': False, 'error': 'Укажите номер даркстора'})
    if not bike_type:
        return jsonify({'success': False, 'error': 'Укажите тип техники'})
    supply = bike_type in ('Аккумуляторная батарея', 'Зарядное устройство')
    warning = ''
    plan_qty = ''
    if task_status:
        if company not in ('Vanta', 'ВелоСтеп'):
            return jsonify({'success': False, 'error': 'Выберите компанию'})
        if task_status in ('supply', 'pickup'):
            if not qty.isdigit() or int(qty) < 1 or int(qty) > 200:
                return jsonify({'success': False, 'error': 'Укажите, сколько велосипедов'})
            plan_qty = str(int(qty))
            title = 'Поставка' if task_status == 'supply' else 'Вывоз'
            desc = f'{title} {plan_qty} вело, {int(plan_qty) * 2} акб, {plan_qty} з.у.'
            gos = ''
        elif task_status == 'gai':
            if not gos:
                return jsonify({'success': False, 'error': 'Выберите госномер из списка велосипедов даркстора'})
            if akb_choice not in ('с', 'без'):
                return jsonify({'success': False, 'error': 'Отметьте, замена с АКБ или без'})
            desc = 'Замена ГАИ ' + ('с АКБ' if akb_choice == 'с' else 'без АКБ')
            try:
                rows = load_bike_rows()
            except Exception:
                rows = []
            homes = []
            for row in rows[1:]:
                plate = row[1].strip() if len(row) > 1 else ''
                home = row[4].strip() if len(row) > 4 else ''
                if plate and normalize_gos(plate) == normalize_gos(gos):
                    homes.append(home)
                    if not taken_frame and row:
                        taken_frame = row[0].strip()
                    if not taken_iot and len(row) > 2:
                        taken_iot = row[2].strip()
            if not homes:
                warning = 'Этого госномера нет в базе. Заявка всё равно создана.'
            elif darks not in homes:
                warning = 'Госномер числится не на этом дарксторе (' + ', '.join(homes[:4]) + '). Заявка создана.'
        else:
            gos = ''
    elif not desc:
        return jsonify({'success': False, 'error': 'Опишите проблему'})
    elif supply:
        if not qty.isdigit() or int(qty) < 1:
            return jsonify({'success': False, 'error': 'Укажите количество'})
        gos = ''
        desc = f'{int(qty)} шт. {desc}'.strip()
    elif bike_type == 'Электровелосипед' and not gos:
        return jsonify({'success': False, 'error': 'Укажите госномер'})
    if not darks_ref:
        try:
            load_darks_reference()
        except Exception:
            pass
    info = (darks_ref or {}).get(darks) or {}
    if darks_ref and not info:
        return jsonify({'success': False, 'error': 'Такого даркстора нет в списке'})
    created = get_msk_now().strftime('%Y-%m-%d %H:%M:%S')
    uid = generate_ticket_id(created)
    direction = info.get('direction') or 'Без направления'
    subtype = ''
    if bike_type == 'Электровелосипед' and gos:
        subtype = (get_bike_type_by_gos_map() or {}).get(normalize_gos(gos)) or ''
    note_lines = []
    if task_status:
        note_lines.append('КОМПАНИЯ: ' + company)
        if plan_qty:
            note_lines.append('КОЛИЧЕСТВО: ' + plan_qty)
        if task_status == 'gai':
            note_lines.append('АКБ: ' + akb_choice)
            note_lines.append('ЗАБРАН: ' + gos)
            if taken_frame:
                note_lines.append('ЗАБРАН_РАМА: ' + taken_frame)
            if taken_iot:
                note_lines.append('ЗАБРАН_IOT: ' + taken_iot)
    note = '\n'.join(note_lines)
    sheet_status = {'supply': 'Поставка', 'pickup': 'Вывоз', 'gai': 'Замена ГАИ'}.get(task_status, '🟡 В работе')
    master_name = 'Транзит' if task_status in ('supply', 'pickup') else ''
    row = [''] * 15
    row[0] = darks
    row[1] = bike_type
    row[2] = desc
    row[3] = gos
    row[4] = 'Админ'
    row[5] = created
    row[6] = master_name
    row[7] = sheet_status
    row[8] = subtype
    row[9] = note
    row[10] = uid
    row[11] = direction
    ticket = {
        'source': 'Заявки бот',
        'darks': darks,
        'type': bike_type,
        'bike_type': subtype or bike_type,
        'bike_subtype': subtype,
        'supplier': company if task_status else (supplier_of(gos) if gos else ''),
        'desc': desc,
        'display_desc': desc,
        'gos': gos,
        'contact': 'Админ',
        'created': created,
        'timer_from': '',
        'hours_since': 0,
        'master': master_name,
        'status': task_status or 'pending',
        'note': note,
        'company': company if task_status else '',
        'akb_mode': akb_choice if task_status == 'gai' else '',
        'taken_gos': gos if task_status == 'gai' else '',
        'taken_frame': taken_frame if task_status == 'gai' else '',
        'taken_iot': taken_iot if task_status == 'gai' else '',
        'plan_qty': plan_qty,
        'evac_reason': '',
        'uid': uid,
        'address': info.get('address') or '',
        'direction': direction,
        'coords': info.get('coords') or '',
        'sent_date': '',
        'is_done': False,
        'is_active': True,
        'parts': '',
        'iot': '',
    }
    key = str(data.get('operation_id') or secrets.token_hex(16))
    payload = {k:v for k,v in data.items() if k!='confirmed_duplicates'}
    signature = secure_operation_key(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    with data_file_lock('admin-ticket-create'):
        entry, state = operation_journal.get('admin-ticket', key)
        if entry is None:
            if bike_type=='Электровелосипед' and gos:
                challenge=fleet_audit.check_creation(sys.modules[__name__],data,darks,gos)
                if challenge:
                    return jsonify(challenge)
            entry = {'uid': uid, 'row': row, 'ticket': ticket, 'signature': signature, 'warning': warning,
                     'text': f'ДС {darks} · {bike_type}'}
            operation_journal.register('admin-ticket', key, entry)
        elif entry['signature'] != signature:
            return jsonify(success=False, error='С этим номером отправки уже сохранена другая задача.'), 409
        if state == 'done':
            return jsonify(success=True, uid=entry['uid'], ticket=find_cached_ticket(entry['uid']), warning=entry['warning'])
        delivered, current = deliver_admin_ticket(key, entry)
    return jsonify(success=True, queued=not delivered, uid=entry['uid'], ticket=current, warning=entry['warning'])

DOC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates', 'docs')
DOC_KINDS = {
    'postavka': ('postavka_template.docx', 'ПОСТАВКА'),
    'vyvoz': ('vyvoz_template.docx', 'ВЫВОЗ'),
    'sverka': ('sverka_template.docx', 'СВЕРКА'),
    'zamena': ('zamena_template.docx', 'ЗАМЕНА'),
}

def fill_doc_text(doc, mapping):
    def apply(paragraph):
        text = paragraph.text
        updated = text
        for key, value in mapping.items():
            updated = updated.replace(key, '' if value is None else str(value))
        if updated != text and paragraph.runs:
            paragraph.runs[0].text = updated
            for run in paragraph.runs[1:]:
                run.text = ''
    for paragraph in doc.paragraphs:
        apply(paragraph)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    apply(paragraph)

def act_bike_records(rows):
    company_col = sheet_col(rows[0] if rows else [], ['компания', 'поставщик'], None)
    records = []
    for index, row in enumerate(rows[1:], start=2):
        frame, gos, iot, address, darks = (_sheet_cell(row, position) for position in range(5))
        if not (gos or iot):
            continue
        records.append(dict(row=index, frame=frame, gos=gos, iot=iot, address=address,
                            darks=darks, company=_sheet_cell(row, company_col) if company_col is not None else ''))
    return records, company_col


def act_bike_key(value):
    return normalize_gos(value).translate(str.maketrans('АВЕКМНОРСТУХ', 'ABEKMHOPCTYX'))


def act_company_key(value):
    key = re.sub(r'[^a-zа-я]', '', value.lower())
    if 'велостеп' in key or 'velostep' in key or key.startswith('ипстепанов'):
        return 'ВелоСтеп'
    if 'vanta' in key or 'ванта' in key:
        return 'Vanta'
    return ''


@app.route('/api/act_bikes')
@login_required
def api_act_bikes():
    if session.get('role') != 'admin':
        return jsonify(success=False, error='Только для руководителя'), 403
    kind = request.args.get('kind')
    company = request.args.get('company', '')
    darks = request.args.get('darks', '').strip()
    if kind not in ('postavka', 'vyvoz') or (kind == 'vyvoz' and (not darks or company not in LEASE_COMPANIES)):
        return jsonify(success=False, error='Выберите тип акта, компанию и даркстор'), 400
    try:
        records, _ = act_bike_records(load_bike_rows())
    except Exception:
        logger.exception('Не удалось загрузить список велосипедов для акта')
        return jsonify(success=False, error='База велосипедов недоступна'), 503
    if kind == 'postavka':
        records = [bike for bike in records if bike_checks.warehouse(bike['darks'], bike['address'])]
    else:
        records = [bike for bike in records if bike['darks'] == darks and act_company_key(bike['company']) == company]
    return jsonify(success=True, bikes=[{key: bike[key] for key in ('frame', 'gos', 'iot', 'company')} for bike in records])


def bike_catalog():
    rows = load_bike_rows()
    items = []
    for row in rows[1:]:
        frame = (row[0] if row else '').strip()
        gos = (row[1] if len(row) > 1 else '').strip()
        iot = (row[2] if len(row) > 2 else '').strip()
        if frame or gos or iot:
            items.append({'frame': frame, 'gos': gos, 'iot': iot})
    return items

def iot_tail(value):
    text = normalize_iot(value).lower().replace(' ', '')
    if '-' in text:
        text = text.split('-', 1)[1]
    text = re.sub(r'\D', '', text).lstrip('0')
    return text or '0'

def classify_bike_token(token):
    compact = re.sub(r'\s+', '', token or '')
    if re.fullmatch(r'\d{2}-\d{3,6}', compact):
        return 'iot', compact
    if re.fullmatch(r'\d{10,20}', compact):
        return 'frame', compact
    if re.fullmatch(r'\d{3,5}', compact):
        return 'iot_short', compact
    if re.search(r'[A-Za-zА-Яа-я]', compact) and re.search(r'\d', compact) and len(compact) <= 12:
        return 'gos', compact
    return '', ''

def parse_line_fields(line):
    fields = {'frame': '', 'gos': '', 'iot': '', 'short': False}
    for part in re.split(r'[\s,;]+', (line or '').strip()):
        if not part:
            continue
        kind, value = classify_bike_token(part)
        if kind == 'frame' and not fields['frame']:
            fields['frame'] = value
        elif kind == 'gos' and not fields['gos']:
            fields['gos'] = value
        elif kind == 'iot' and not fields['iot']:
            fields['iot'] = value
            fields['short'] = False
        elif kind == 'iot_short' and not fields['iot']:
            fields['iot'] = '25-' + value
            fields['short'] = True
    return fields

def catalog_by_iot(items, iot):
    tail = iot_tail(iot)
    exact = []
    hits = []
    wanted = normalize_iot(iot).lower()
    for item in items:
        if not item.get('iot'):
            continue
        if normalize_iot(item['iot']).lower() == wanted:
            exact.append(item)
        elif iot_tail(item['iot']) == tail:
            hits.append(item)
    return exact or hits

def catalog_by_field(items, field, token):
    if field == 'gos':
        key = normalize_gos(token)
        return [item for item in items if key and normalize_gos(item.get('gos')) == key]
    key = re.sub(r'\s+', '', token or '').lower()
    return [item for item in items if key and re.sub(r'\s+', '', item.get('frame') or '').lower() == key]

def resolve_bike_line(line, items):
    fields = parse_line_fields(line)
    if not fields['frame'] and not fields['gos'] and not fields['iot']:
        return None, line
    match = None
    if fields['iot']:
        hits = catalog_by_iot(items, fields['iot'])
        if len(hits) > 1:
            return None, line + ' — несколько велосипедов с таким IoT'
        if len(hits) == 1:
            match = hits[0]
    if not match and fields['gos']:
        hits = catalog_by_field(items, 'gos', fields['gos'])
        if len(hits) == 1:
            match = hits[0]
    if not match and fields['frame']:
        hits = catalog_by_field(items, 'frame', fields['frame'])
        if len(hits) == 1:
            match = hits[0]
    if fields['short'] and not match and not fields['frame'] and not fields['gos']:
        return None, line + ' — такого IoT нет в базе'
    bike = {
        'frame': fields['frame'] or ((match or {}).get('frame') or ''),
        'gos': fields['gos'] or ((match or {}).get('gos') or ''),
        'iot': (match or {}).get('iot') if fields['short'] and match else (fields['iot'] or ((match or {}).get('iot') or '')),
    }
    if not bike['frame'] and not bike['gos'] and not bike['iot']:
        return None, line
    return bike, None

def parse_bike_lines(text, items):
    found = []
    missing = []
    seen = set()
    for raw in (text or '').splitlines():
        line = raw.strip()
        if not line:
            continue
        bike, error = resolve_bike_line(line, items)
        if error:
            missing.append(error)
            continue
        key = '|'.join([
            (bike.get('frame') or '').strip().lower(),
            normalize_gos(bike.get('gos')),
            (bike.get('iot') or '').strip().lower(),
        ])
        if key in seen:
            continue
        seen.add(key)
        found.append(bike)
    return found, missing

def bikes_from_request(data, list_key, lines_key, catalog):
    raw = data.get(list_key)
    if isinstance(raw, list) and raw:
        bikes = []
        seen = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            bike = {
                'frame': str(item.get('frame') or '').strip(),
                'gos': str(item.get('gos') or '').strip(),
                'iot': str(item.get('iot') or '').strip(),
            }
            if not bike['frame'] and not bike['gos'] and not bike['iot']:
                continue
            key = '|'.join([bike['frame'].lower(), normalize_gos(bike['gos']), bike['iot'].lower()])
            if key in seen:
                continue
            seen.add(key)
            bikes.append(bike)
        if bikes:
            return bikes, []
    return parse_bike_lines(data.get(lines_key) or '', catalog)

def equipment_names(company):
    if company == 'ВелоСтеп':
        return 'Электровелосипед\nВелоСтеп', 'АКБ ВелоСтеп'
    return 'Электровелосипед\nVanta Bike Monster', 'АКБ Vanta'

def find_catalog_bike(items, token):
    token = (token or '').strip()
    if len(token) < 3:
        return None
    key_gos = normalize_gos(token)
    key_iot = normalize_iot(token).lower()
    key_frame = re.sub(r'\s+', '', token).lower()
    for item in items:
        if key_gos and normalize_gos(item['gos']) == key_gos:
            return item
        if key_iot and normalize_iot(item['iot']).lower() == key_iot:
            return item
        if key_frame and re.sub(r'\s+', '', item['frame']).lower() == key_frame:
            return item
    return None

def write_bike_row(table, values):
    row = table.add_row()
    for index, value in enumerate(values):
        if index < len(row.cells):
            row.cells[index].text = '' if value is None else str(value)

def add_bike_table(table, bikes, with_state, akb_count, company):
    bike_name, akb_name = equipment_names(company)
    narrow = len(table.columns) <= 4
    number = 1
    for bike in bikes:
        if narrow:
            values = [number, bike.get('frame') or '-', bike.get('gos') or '-', bike.get('iot') or '-']
        else:
            values = [number, bike_name, bike.get('frame') or '-', bike.get('gos') or '-', bike.get('iot') or '-']
            if with_state:
                values.append('БУ')
        write_bike_row(table, values)
        number += 1
    for _ in range(max(0, akb_count)):
        if narrow:
            values = [number, akb_name, '-', '-']
        else:
            values = [number, akb_name, '-', '-', '-']
            if with_state:
                values.append('БУ')
        write_bike_row(table, values)
        number += 1

def append_identified_rows(sheet, rows, key, column):
    if not rows:
        return
    if not key:
        raise ValueError('Не указан номер операции')
    if sheet.col_count < column:
        sheet.add_cols(column - sheet.col_count)
    if any(len(row) >= column for row in rows):
        raise ValueError('Столбец идентификаторов пересекается с данными операции')
    marker_col = gspread.utils.rowcol_to_a1(1, column)[:-1]
    markers = sheet.col_values(column, value_render_option='FORMULA')
    if any(markers) and markers[0] != 'ID операции':
        raise ValueError(f'В листе «{sheet.title}» столбец {marker_col} занят. Нужна сверка.')
    if not markers or not markers[0]:
        sheet.update_cell(1, column, 'ID операции')
    ids = [f'{key}:{i+1}' for i in range(len(rows))]
    # Sheets skips JSON null values between the input columns and the operation ID.
    pending = [list(row) + [None] * (column - len(row) - 1) + [ident]
               for row, ident in zip(rows, ids) if ident not in markers]
    if pending:
        sheet.append_rows(pending, table_range=f'A:{marker_col}', value_input_option='RAW', insert_data_option='INSERT_ROWS')
    saved = sheet.col_values(column)
    if any(saved.count(ident) != 1 for ident in ids):
        raise ValueError('Не все строки операции подтверждены')


def append_supply_log(rows, operation_id):
    book = get_gspread_client().open_by_key(IOT_VEHICLES_SHEET_ID)
    sheet = book.worksheet('ПОСТАВКА/ВЫВОЗ вело')
    append_identified_rows(sheet, rows, operation_id, 15)


def deliver_document_log(key, payload, checked=False):
    try:
        if payload.get('supply_check') and not checked:
            target = get_gspread_client().open_by_key(IOT_VEHICLES_SHEET_ID).worksheet('ПОСТАВКА/ВЫВОЗ вело')
            ids = target.col_values(15)
            if not all(f'{key}:{i+1}' in ids for i in range(len(payload['rows']))):
                bike_checks.validate_supply(sys.modules[__name__], payload['rows'], key)
        append_supply_log(payload['rows'], key)
    except Exception as exc:
        operation_journal.mark('document-log', key, 'pending', str(exc))
        return False
    operation_journal.mark('document-log', key, 'done')
    return True


def retry_document_logs():
    with data_file_lock('document-log', blocking=False) as acquired:
        if acquired:
            for key, payload, _ in operation_journal.pending('document-log'):
                deliver_document_log(key, payload)

OPS_FILE = 'transit_ops.json'
ACTS_DIR = '/data/acts'
GAI_SHEET_GID = 235148345
_ops_lock = threading.Lock()

def load_ops():
    return read_list_file(OPS_FILE, 'items')['items']

def save_ops(items):
    items = list(items or [])
    retained = [item for item in items[:-400] if item.get('pending_google')] + items[-400:]
    path = get_cache_path(OPS_FILE)
    temporary = path + '.tmp'
    with open(temporary, 'w', encoding='utf-8') as file:
        json.dump({'items': retained, 'updated_at': get_msk_now().isoformat()}, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)

def ops_alert_count(items=None):
    rows = load_ops() if items is None else items
    count = 0
    for item in rows:
        if item.get('remind') and not item.get('remind_done'):
            count += 1
        elif not item.get('seen'):
            count += 1
    return count

def append_operation_summary(date, operation, company, darks, bikes, akb, link, operation_id):
    book = get_gspread_client().open_by_key(IOT_VEHICLES_SHEET_ID)
    try:
        sheet = book.worksheet('Итоги операций')
    except gspread.exceptions.WorksheetNotFound:
        sheet = book.add_worksheet('Итоги операций', rows=2000, cols=8)
        sheet.update(values=[['Дата', 'Операция', 'Компания', 'Даркстор', 'Вело, шт', 'АКБ, шт', 'Документ']], range_name='A1:G1', value_input_option='RAW')
    append_identified_rows(sheet, [[date, operation, company, str(darks), bikes, akb, link or '']], operation_id, 8)

def append_repair_operation(date, operation, company, darks, bikes, akb, link, comment, operation_id):
    """Отдельный лист в «Система ремонта ВВ»: одна строка на всю задачу."""
    book = get_sheet_client()
    try:
        sheet = book.worksheet('Поставки и вывозы')
    except gspread.exceptions.WorksheetNotFound:
        sheet = book.add_worksheet('Поставки и вывозы', rows=2000, cols=8)
        sheet.update(
            values=[['Дата', 'Операция', 'Компания', 'Даркстор', 'Вело, шт', 'АКБ, шт', 'Документ', 'Комментарий']],
            range_name='A1:H1',
            value_input_option='RAW',
        )
    append_identified_rows(sheet, [[date, operation, company, str(darks), bikes, akb, link or '', comment or '']], operation_id, 9)

def plate_iot_map():
    rows = load_bike_rows()
    header = rows[0] if rows else []
    gos_i = sheet_col(header, ['гос номер', 'госномер'], 1)
    iot_i = sheet_col(header, ['iot', 'айот', 'иот', 'номер iot'], 2)
    mapping = {}
    for row in rows[1:]:
        gos = normalize_gos(row[gos_i] if len(row) > gos_i else '')
        iot = str(row[iot_i] if len(row) > iot_i else '').strip()
        if gos and iot and iot.lower() not in ('—', '-', 'нет'):
            mapping[gos] = iot
    return mapping

def show_iot(value):
    text = str(value or '').strip()
    if not text or text.isdigit():
        return text
    try:
        mapping = plate_iot_map()
    except Exception as exc:
        logger.warning(f'IoT для уведомления не подставился: {exc}')
        return text
    def swap(match):
        token = match.group(0)
        return mapping.get(normalize_gos(token)) or token
    return re.sub(r'[0-9A-Za-zА-Яа-яЁё]+', swap, text)

def remember_dispute(ticket, darks, text):
    gos = ((ticket or {}).get('gos') or '').strip()
    iot = ((ticket or {}).get('iot') or '').strip()
    if not iot and gos:
        try:
            iot = plate_iot_map().get(normalize_gos(gos), '')
        except Exception:
            iot = ''
    remember_operation({
        'id': 'dispute-' + str((ticket or {}).get('uid') or '') + '-' + get_msk_now().strftime('%Y%m%d%H%M%S'),
        'date': get_msk_now().strftime('%d.%m.%Y %H:%M'),
        'operation': 'Спор',
        'kind': 'dispute',
        'company': '',
        'darks': str((ticket or {}).get('darks') or darks or ''),
        'bikes': iot or gos,
        'akb': '',
        'doc': '',
        'doc_url': '',
        'remind': False,
        'remind_done': False,
        'seen': False,
        'text': text,
    })

def dispute_details(item):
    uid = dispute_uid_of(item)
    ticket = find_cached_ticket(uid) if uid else None
    gos = ((ticket or {}).get('gos') or '').strip()
    desc = ((ticket or {}).get('display_desc') or (ticket or {}).get('desc') or '').strip()
    master = ''
    parts = ''
    if uid:
        for row in reversed(work_history_items()):
            if str(row.get('uid') or '') != uid:
                continue
            master = row.get('master') or master
            parts = row.get('detail') or parts
            gos = gos or (row.get('gos') or '')
            desc = desc or (row.get('desc') or '')
            break
        if not parts:
            bits = []
            for move in parts_log():
                if str(move.get('uid') or '') != uid or move.get('action') != 'Поставил':
                    continue
                bits.append(f"{move.get('name')} x{move.get('qty')}")
                master = master or (move.get('master') or '')
            parts = ', '.join(bits)
    if not gos:
        gos = str((item or {}).get('bikes') or '')
    return {
        'gos_view': gos or '—',
        'ticket_text': desc or 'Текст заявки не сохранился',
        'closer': master or '—',
        'parts_view': parts or 'запчасти не записаны',
    }

def remember_operation(item):
    with _ops_lock:
        items = load_ops()
        items.append(item)
        save_ops(items)

def notify_trunk_minus(master, name, qty):
    try:
        remember_operation({
            'id': 'trunk-' + get_msk_now().strftime('%Y%m%d%H%M%S') + '-' + str(master) + '-' + str(name),
            'date': get_msk_now().strftime('%d.%m.%Y %H:%M'),
            'operation': 'Багажник в минусе',
            'kind': 'trunk',
            'company': '',
            'darks': '',
            'bikes': '',
            'akb': '',
            'doc': '',
            'doc_url': '',
            'remind': False,
            'remind_done': False,
            'seen': False,
            'text': f'{master}: «{name}» стало {qty}. Приход в багажник не записан.',
        })
    except Exception as exc:
        logger.warning(f'Уведомление о минусе в багажнике не сохранилось: {exc}')

def build_act_bytes(kind, company, date, darks, address, bikes, akb_count):
    template_name, operation = DOC_KINDS[kind]
    if company == 'ВелоСтеп':
        template_name = template_name.replace('_template.docx', '_velostep.docx')
    path = os.path.join(DOC_DIR, template_name)
    if not os.path.exists(path):
        raise RuntimeError('Шаблон документа не найден')
    from docx import Document
    from io import BytesIO
    doc = Document(path)
    if kind == 'zamena':
        take = bikes.get('take') or []
        give = bikes.get('give') or []
        akb_total = akb_count
        bike_count = len(give) or len(take)
    else:
        take = bikes if isinstance(bikes, list) else []
        give = []
        akb_total = akb_count
        bike_count = len(take)
    fill_doc_text(doc, {
        '{ДАТА}': date,
        '{ДС}': str(darks),
        '{АДРЕС}': address or '',
        '{ЗАБОР}': len(take) if kind == 'zamena' else bike_count,
        '{ПОСТАВКА}': len(give),
        '{ВЕЛО_ИТОГО}': bike_count,
        '{АКБ_ИТОГО}': akb_total,
        '{ВСЕГО}': bike_count + akb_total,
        '{таблица}': '',
        '{КОМПАНИЯ}': company,
    })
    if kind == 'zamena':
        add_bike_table(doc.tables[0], take, False, 0, company)
        add_bike_table(doc.tables[1], give, False, akb_total, company)
    else:
        add_bike_table(doc.tables[0], take, kind != 'sverka', akb_total, company)
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue(), operation

def drive_access_token():
    creds = ServiceAccountCredentials.from_json_keyfile_name(
        CREDENTIALS_FILE,
        ['https://www.googleapis.com/auth/drive'],
    )
    return creds.get_access_token().access_token

DRIVE_ACTS_FOLDER = '1w0QbWh_zwkQEF_Q8dkvFPSbWm80tmnSi'
YANDEX_DISK_TOKEN = 'y0__wgBELLdxZkEGNeyTSCMsM2_GTCIr8vnByDQ44mvVfLYxF-X-91xCao0g_N4'
YANDEX_DISK_FOLDER = 'Поставки вывозы замены'

def drive_folder_id(token):
    return DRIVE_ACTS_FOLDER

def yandex_upload(filename, payload):
    headers = {'Authorization': 'OAuth ' + YANDEX_DISK_TOKEN}
    folder = requests.put(
        'https://cloud-api.yandex.net/v1/disk/resources',
        params={'path': YANDEX_DISK_FOLDER},
        headers=headers,
        timeout=20,
    )
    if folder.status_code not in (201, 409):
        folder.raise_for_status()
    path = YANDEX_DISK_FOLDER + '/' + filename
    slot = requests.get(
        'https://cloud-api.yandex.net/v1/disk/resources/upload',
        params={'path': path, 'overwrite': 'true'},
        headers=headers,
        timeout=20,
    )
    slot.raise_for_status()
    href = (slot.json() or {}).get('href')
    if not href:
        raise RuntimeError('Яндекс не дал адрес загрузки')
    sent = requests.put(href, data=payload, timeout=60)
    if sent.status_code not in (201, 202):
        sent.raise_for_status()
    link = ''
    try:
        published = requests.put(
            'https://cloud-api.yandex.net/v1/disk/resources/publish',
            params={'path': path},
            headers=headers,
            timeout=20,
        )
        if published.status_code not in (200, 201):
            published.raise_for_status()
        info = requests.get(
            'https://cloud-api.yandex.net/v1/disk/resources',
            params={'path': path},
            headers=headers,
            timeout=20,
        )
        info.raise_for_status()
        link = (info.json() or {}).get('public_url') or ''
    except Exception as exc:
        logger.warning(f'Файл на Яндекс Диске есть, ссылка не открылась: {exc}')
    return link

def upload_act(filename, payload):
    os.makedirs(ACTS_DIR, exist_ok=True)
    local_name = re.sub(r'[^0-9A-Za-zА-Яа-я._-]+', '_', filename)
    local_path = os.path.join(ACTS_DIR, local_name)
    temporary = local_path + '.' + secrets.token_hex(8) + '.tmp'
    with open(temporary, 'wb') as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, local_path)
    return local_name, ''

def _sheet_cell(row, index):
    if not row or index >= len(row) or row[index] is None:
        return ''
    return str(row[index]).strip()

def _join_comment(old, line):
    old = (old or '').strip()
    line = (line or '').strip()
    if not line or line in old:
        return old
    return (old + '\n' + line).strip() if old else line

def append_gai_sheet(address, darks, new_data, taken_gos):
    """Лист «Учет вело ВВ»: у забранного в столбце «Дарк» пишем ГАИ и дописываем комментарий.
    Столбец P не трогаем: там даты возврата, не пометка ГАИ."""
    book = get_gspread_client().open_by_key(IOT_VEHICLES_SHEET_ID)
    sheet = None
    for item in book.worksheets():
        title = (item.title or '').strip().lower()
        try:
            gid = int(item.id)
        except Exception:
            gid = item.id
        if gid == GAI_SHEET_GID or title == 'учет вело вв':
            sheet = item
            break
    if sheet is None:
        raise RuntimeError('Лист «Учет вело ВВ» не найден')
    rows = sheet.get('A:F')
    taken_key = normalize_gos(taken_gos)
    give_frame = re.sub(r'\s+', '', str((new_data or {}).get('serial') or '')).lower()
    give_gos = normalize_gos((new_data or {}).get('gos'))
    give_iot = normalize_iot((new_data or {}).get('iot')).lower()
    give_tail = iot_tail((new_data or {}).get('iot')) if give_iot else ''
    taken_rows = []
    given_row = None
    for index, row in enumerate(rows[1:], start=2):
        gos = normalize_gos(_sheet_cell(row, 1))
        if taken_key and gos == taken_key:
            taken_rows.append(index)
            continue
        if given_row is not None:
            continue
        frame = re.sub(r'\s+', '', _sheet_cell(row, 0)).lower()
        iot = normalize_iot(_sheet_cell(row, 2)).lower()
        if give_frame and frame == give_frame:
            given_row = index
        elif give_gos and gos == give_gos:
            given_row = index
        elif give_iot and (iot == give_iot or (give_tail and len(give_tail) >= 3 and iot_tail(_sheet_cell(row, 2)) == give_tail)):
            given_row = index
    date = get_msk_now().strftime('%d.%m.%Y')
    comment = f'{date} Забрали в ГАИ {taken_gos or ""}'.strip()
    updates = []
    for index in taken_rows:
        row = rows[index - 1] if index - 1 < len(rows) else []
        updates.append({'range': f'E{index}', 'values': [['ГАИ']]})
        updates.append({'range': f'F{index}', 'values': [[_join_comment(_sheet_cell(row, 5), comment)]]})
    if given_row:
        updates.append({'range': f'E{given_row}', 'values': [[str(darks or '')]]})
        if address:
            updates.append({'range': f'D{given_row}', 'values': [[address]]})
    try:
        if updates:
            sheet.batch_update(updates, value_input_option='USER_ENTERED')
        elif (new_data or {}).get('serial') or (new_data or {}).get('gos') or (new_data or {}).get('iot'):
            sheet.append_row(
                [
                    (new_data or {}).get('serial') or '',
                    (new_data or {}).get('gos') or '',
                    (new_data or {}).get('iot') or '',
                    address or '',
                    str(darks or ''),
                    '',
                ],
                value_input_option='USER_ENTERED',
            )
        if not taken_rows:
            logger.warning(f'Забранный госномер {taken_gos or "-"} в «Учет вело ВВ» не найден, комментарий некуда дописать')
    except Exception as exc:
        text = str(exc).lower()
        if 'protected' in text or 'защищ' in text:
            raise RuntimeError(
                'Лист «Учет вело ВВ» закрыт защитой. Откройте защиту этого листа и добавьте '
                'route-cache@telegramsenderbot.iam.gserviceaccount.com'
            ) from exc
        raise

def lookup_catalog_bike(token):
    text = (token or '').strip()
    if len(text) < 3:
        return None, 'Введите госномер или IoT'
    try:
        rows = load_bike_rows()
    except Exception:
        return None, 'База велосипедов не открылась'
    fields = parse_line_fields(text)
    items = []
    for row in rows[1:]:
        item = {
            'frame': (row[0] if row else '').strip(),
            'gos': (row[1] if len(row) > 1 else '').strip(),
            'iot': (row[2] if len(row) > 2 else '').strip(),
            'darks': (row[4] if len(row) > 4 else '').strip(),
        }
        if item['frame'] or item['gos'] or item['iot']:
            items.append(item)
    match = None
    if fields.get('iot'):
        hits = catalog_by_iot(items, fields['iot'])
        if len(hits) > 1:
            return None, 'Несколько велосипедов с таким IoT'
        if len(hits) == 1:
            match = hits[0]
    if not match and fields.get('gos'):
        hits = catalog_by_field(items, 'gos', fields['gos'])
        if len(hits) == 1:
            match = hits[0]
        elif len(hits) > 1:
            return None, 'Несколько велосипедов с таким госномером'
    if not match:
        return None, 'В базе нет такого номера'
    return match, ''

def finish_transit_ticket(ticket, master, note):
    uid = ticket.get('uid')
    add_to_queue({
        'uid': uid, 'operation_id': 'transit-close:' + uid,
        'source': ticket.get('source') or source_of(uid),
        'row_index': ticket.get('row_index'),
        'type': 'done',
        'data': {
            'parts': note,
            'note': note,
            'master': master,
            'darks_number': ticket.get('darks') or '',
            'gos': ticket.get('gos') or '',
        },
    })
    update_ticket_in_admin_cache(uid, 'done', note, extra={'is_done': True, 'is_active': False})
    remove_ticket_from_master_cache(master, uid)
    refresh_master_caches_from_admin()


def transit_result_lock(view):
    @wraps(view)
    def handle(name, uid):
        if session.get('master_name') != name:
            return jsonify({'success': False, 'error': 'Доступ запрещён'}), 403
        with data_file_lock('transit-result', blocking=False) as acquired:
            if not acquired:
                return jsonify(success=False, error='Сервер принимает другую операцию Транзита. Отправка повторится.'), 503
            return view(name, uid)
    return handle

@app.route('/api/transit_bike')
@login_required
def api_transit_bike():
    token = (request.args.get('q') or '').strip()
    darks = str(request.args.get('darks') or '').strip()
    bike, error = lookup_catalog_bike(token)
    if error:
        return jsonify({'success': False, 'error': error})
    warning = ''
    if darks and str(bike.get('darks') or '') != darks:
        warning = 'Числится на дарксторе ' + str(bike.get('darks') or 'без номера')
    return jsonify({'success': True, 'bike': bike, 'warning': warning})

@app.route('/master/<name>/supply/<uid>', methods=['POST'])
@login_required
@transit_result_lock
def master_supply_done(name, uid):
    ticket = find_cached_ticket(uid) or {}
    apply_transit_meta(ticket)
    body = request.get_json(silent=True) or {}
    receipt = transit_result_receipt(uid, ticket, 'Поставка', 'supply', body, name)
    if receipt is not None:
        return receipt
    try:
        qty = int(body.get('qty') or 0)
    except (TypeError, ValueError):
        qty = 0
    if qty < 1 or qty > 200:
        return jsonify({'success': False, 'error': 'Укажите количество велосипедов'})
    akb = qty * 2
    return accept_transit_result(name, ticket, body, 'Поставка', qty, akb)


def accept_transit_result(master, ticket, body, operation, qty, akb, **details):
    uid = ticket['uid']
    data = {'uid': uid, 'ticket': ticket, 'master': master, 'body': body, 'operation': operation,
            'qty': qty, 'akb': akb, 'date': get_msk_now().strftime('%d.%m.%Y'), **details}
    if operation_journal.register('transit', uid, data) == 'conflict':
        return jsonify(success=False, needs_review=True, error='Сохранён другой результат перевозки.'), 409
    close_transit_result(data)
    return jsonify(success=True, message='Перевозка сохранена на сервере')


def close_transit_result(data):
    uid, ticket = data['uid'], data['ticket']
    if operation_journal.register('transit-close', uid, {}) != 'done':
        note = f"{data['operation']}: {data['qty']} вело, {data['akb']} АКБ"
        if 'old' in data:
            note += f". Забрали {data['old']['gos']}. Отдали {data['new']['gos']}"
            db.evacuation_journal_save({'uid': uid, 'qid': uid, 'data': {
                'kind':'ГАИ', 'master':data['master'], 'darks_number':ticket.get('darks'), 'address':ticket.get('address'),
                'date':data['date'], 'old_data':data['old'], 'new_data':data['new'], 'reason':'Замена ГАИ'}},
                create=True, review_only=True)
        finish_transit_ticket(ticket, data['master'], note)
        operation_journal.mark('transit-close', uid, 'done')


def retry_transit_results():
    with data_file_lock('transit-result', blocking=False) as acquired:
        if not acquired:
            return
        for uid, data, _ in operation_journal.pending('transit'):
            try:
                close_transit_result(data)
                export_transit_result(uid, data)
                operation_journal.mark('transit', uid, 'done')
            except Exception as exc:
                operation_journal.mark('transit', uid, 'pending', str(exc))


def export_transit_result(uid, data):
    ticket, operation = data['ticket'], data['operation']
    date, qty, akb = data['date'], data['qty'], data['akb']
    dark = str(ticket.get('darks') or '')
    company = ticket.get('company') or ('' if operation == 'Поставка' else 'Vanta')
    comment = f'{qty} вело, {akb} акб'
    name, link, reminder = '', '', ''
    lines = data.get('bikes', [])
    if operation == 'Вывоз':
        transit_export_step(uid, 'bikes', append_supply_log,
                            [[date, operation, company, b['darks'], b['frame'], b['gos'], b['iot']] for b in lines], uid)
        comment = ', '.join(b['gos'] for b in lines if b['gos'])
    if operation == 'Замена ГАИ':
        old, new = data['old'], data['new']
        lines = {k:[{'frame': b['serial'], 'gos': b['gos'], 'iot': b['iot']}] for k,b in [('take',old),('give',new)]}
        comment = f"Забрали {old['gos']}. Отдали {new['gos']}"
        reminder = f"Госномер {old['gos']} надо переместить в ГАИ."
    if operation != 'Поставка':
        kind = 'vyvoz' if operation == 'Вывоз' else 'zamena'
        filename = f'{dark}_{operation}_{date}_{secure_operation_key(uid)[:24]}.docx'
        act, _ = operation_journal.get('transit-act', uid)
        if act and os.path.isfile(os.path.join(ACTS_DIR, act['name'])):
            name, link = act['name'], act['link']
        else:
            payload, _ = build_act_bytes(kind, company, date, dark, ticket.get('address') or '', lines, akb)
            name, link = upload_act(filename, payload)
            operation_journal.register('transit-act', uid, {'name': name, 'link': link})
            operation_journal.mark('transit-act', uid, 'done')
    transit_export_step(uid, 'summary', append_operation_summary, date, operation, company, dark, qty, akb, link, uid)
    transit_export_step(uid, 'repair', append_repair_operation, date, operation, company, dark, qty, akb, link, comment, uid)
    if not any(row.get('id') == uid and row.get('operation') == operation for row in load_ops()):
        remember_operation({'id':uid, 'date':date, 'operation':operation, 'master_result':data['body'],
                            'master':data['master'], 'company':company, 'darks':dark, 'bikes':qty,
                            'akb':akb, 'doc':name, 'doc_url':link, 'remind':bool(reminder),
                            'remind_done':False, 'text':reminder})


def transit_export_step(uid, step, write, *args):
    key = uid + ':' + step
    if operation_journal.register('transit-step', key, {}) != 'done':
        write(*args)
        operation_journal.mark('transit-step', key, 'done')


def transit_result_receipt(uid, ticket, operation, active_status, body, master):
    stored, _ = operation_journal.get('transit', uid)
    if stored:
        if stored['body'] != body or stored['master'] != master or stored['operation'] != operation:
            return jsonify(success=False, needs_review=True, error='Сохранён другой результат перевозки.'), 409
        close_transit_result(stored)
        return jsonify(success=True, message='Сервер уже принял результат')
    existing = next((item for item in reversed(load_ops())
                     if str(item.get('id')) == uid and item.get('operation') == operation), None)
    if existing is not None and 'master_result' in existing:
        if existing['master_result'] != body:
            return jsonify(success=False, needs_review=True,
                           error='По заявке уже сохранён другой результат.'), 409
        if ticket.get('status') == active_status:
            finish_transit_ticket(ticket, master, f"{operation}: {existing['bikes']} вело, {existing['akb']} АКБ")
        result = {'success': True, 'message': 'Этот результат уже принят сервером'}
        if active_status == 'pickup':
            result['doc'] = bool(existing.get('doc'))
        return jsonify(result)
    if ticket.get('status') == active_status:
        return None
    if not ticket:
        return jsonify(success=False, error='Сервер пока не нашёл заявку. Отправка повторится.'), 503
    return jsonify(success=False, needs_review=True,
                   error='Статус заявки уже изменился. Сохранённые данные нужно сверить.'), 409


@app.route('/master/<name>/pickup/<uid>', methods=['POST'])
@login_required
@transit_result_lock
def master_pickup_done(name, uid):
    ticket = find_cached_ticket(uid) or {}
    apply_transit_meta(ticket)
    body = request.get_json(silent=True) or {}
    receipt = transit_result_receipt(uid, ticket, 'Вывоз', 'pickup', body, name)
    if receipt is not None:
        return receipt
    bikes = body.get('bikes') or []
    try:
        akb = int(body.get('akb') if body.get('akb') is not None else -1)
    except (TypeError, ValueError):
        akb = -1
    if not isinstance(bikes, list) or not bikes:
        return jsonify({'success': False, 'error': 'Добавьте велосипеды'})
    if akb < 0 or akb > 500:
        return jsonify({'success': False, 'error': 'Укажите количество АКБ'})
    clean = []
    seen = set()
    for item in bikes:
        if not isinstance(item, dict):
            continue
        gos_key = normalize_gos(item.get('gos'))
        if gos_key and gos_key in seen:
            return jsonify({'success': False, 'error': 'Госномер ' + str(item.get('gos')) + ' указан дважды'})
        if gos_key:
            seen.add(gos_key)
        if not item.get('frame') and not item.get('gos') and not item.get('iot'):
            return jsonify({'success': False, 'error': 'Не все велосипеды сверены'})
        clean.append({
            'frame': str(item.get('frame') or '').strip(),
            'gos': str(item.get('gos') or '').strip(),
            'iot': str(item.get('iot') or '').strip(),
            'darks': str(item.get('darks') or ticket.get('darks') or '').strip(),
        })
    if not clean:
        return jsonify({'success': False, 'error': 'Нет сверенных велосипедов'})
    return accept_transit_result(name, ticket, body, 'Вывоз', len(clean), akb, bikes=clean)

@app.route('/master/<name>/gai/<uid>', methods=['POST'])
@login_required
@transit_result_lock
def master_gai_done(name, uid):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    ticket = find_cached_ticket(uid) or {}
    apply_transit_meta(ticket)
    body = request.get_json(silent=True) or {}
    receipt = transit_result_receipt(uid, ticket, 'Замена ГАИ', 'gai', body, name)
    if receipt is not None:
        return receipt
    new_data = {
        'serial': str(body.get('serial') or '').strip(),
        'gos': str(body.get('gos') or '').strip(),
        'iot': str(body.get('iot') or '').strip(),
    }
    if not new_data['serial'] or not new_data['gos'] or not new_data['iot']:
        return jsonify({'success': False, 'error': 'Введите номер рамы, госномер и IoT'})
    taken = ticket.get('taken_gos') or ticket.get('gos') or ''
    old_data = {
        'serial': ticket.get('taken_frame') or '',
        'gos': taken,
        'iot': ticket.get('taken_iot') or '',
    }
    if taken and (not old_data['serial'] or not old_data['iot']):
        try:
            for row in load_bike_rows()[1:]:
                plate = row[1].strip() if len(row) > 1 else ''
                if plate and normalize_gos(plate) == normalize_gos(taken):
                    if not old_data['serial'] and row:
                        old_data['serial'] = row[0].strip()
                    if not old_data['iot'] and len(row) > 2:
                        old_data['iot'] = row[2].strip()
                    break
        except Exception as exc:
            logger.warning(f'Старый велосипед ГАИ в базе не нашёлся: {exc}')
    return accept_transit_result(name, ticket, body, 'Замена ГАИ', 1, int(ticket.get('akb_mode') == 'с'),
                                 old=old_data, new=new_data)


@app.route('/admin/ops')
@login_required
def admin_ops():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    with _ops_lock:
        items = load_ops()
        changed = False
        for item in items:
            if item.get('kind') == 'dispute':
                continue
            if item.get('remind') and not item.get('remind_done'):
                continue
            if not item.get('seen'):
                item['seen'] = True
                changed = True
        if changed:
            save_ops(items)
    shown = []
    for item in reversed(items):
        row = dict(item)
        row['bikes_view'] = show_iot(row.get('bikes'))
        if row.get('kind') == 'dispute':
            row.update(dispute_details(row))
        shown.append(row)
    return render_template('admin_ops.html', items=shown, csrf=csrf_token())

@app.route('/admin/ops/<uid>/file')
@login_required
def admin_ops_file(uid):
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    item = next((row for row in load_ops() if str(row.get('id')) == str(uid)), None)
    if not item or not item.get('doc'):
        return 'Файла нет', 404
    path = os.path.join(ACTS_DIR, item['doc'])
    if not os.path.isfile(path):
        return 'Файла нет', 404
    return send_file(path, as_attachment=True, download_name=item['doc'])

@app.route('/admin/ops/<uid>/ack', methods=['POST'])
@login_required
def admin_ops_ack(uid):
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    with _ops_lock:
        items = load_ops()
        found = False
        for item in items:
            if str(item.get('id')) == str(uid):
                item['remind_done'] = True
                found = True
        if found:
            save_ops(items)
    if not found:
        return jsonify({'success': False, 'error': 'Напоминание не найдено'})
    return jsonify({'success': True})

@app.route('/admin/ops/read', methods=['POST'])
@login_required
def admin_ops_read_form():
    if session.get('role') != 'admin' or not secrets.compare_digest(
            csrf_token().encode(), request.form.get('csrf', '').encode()):
        return jsonify(success=False, error='Обнови страницу и войди как администратор'), 403
    uid = request.form.get('uid')
    if not uid:
        return jsonify(success=False, error='Нет номера уведомления'), 400
    return admin_ops_read(uid)

@app.route('/admin/ops/<uid>/read', methods=['POST'])
@login_required
def admin_ops_read(uid):
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    with _ops_lock:
        items = load_ops()
        found = False
        for item in items:
            if str(item.get('id')) == str(uid) and item.get('kind') in ('dispute', 'trunk'):
                item['read'] = True
                item['seen'] = True
                found = True
        if found:
            save_ops(items)
    if not found:
        return jsonify({'success': False, 'error': 'Уведомление не найдено'})
    return jsonify({'success': True})

@app.route('/admin/ops/read_disputes', methods=['POST'])
@login_required
def admin_ops_read_disputes():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    with _ops_lock:
        items = load_ops()
        for item in items:
            if item.get('kind') == 'dispute':
                item['read'] = True
                item['seen'] = True
        save_ops(items)
    return jsonify({'success': True})

@app.route('/api/darks_priority', methods=['GET', 'POST'])
@login_required
def api_darks_priority():
    if request.method == 'GET':
        return jsonify({'success': True, 'items': load_priorities()})
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    number = str(data.get('darks') or '').strip()
    if not number:
        return jsonify({'success': False, 'error': 'Нет даркстора'})
    items = load_priorities()
    if data.get('level') == 'high':
        items[number] = 'high'
    else:
        items.pop(number, None)
    save_priorities(items)
    return jsonify({'success': True, 'level': items.get(number) or 'normal'})

@app.route('/api/resolve_bikes', methods=['POST'])
@login_required
def api_resolve_bikes():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    try:
        catalog = bike_catalog()
    except Exception:
        return jsonify({'success': False, 'error': 'База велосипедов сейчас не открылась'})
    bikes, missing = parse_bike_lines(data.get('lines') or '', catalog)
    if not bikes and missing:
        return jsonify({'success': False, 'error': 'Не разобрал: ' + ', '.join(missing[:8])})
    return jsonify({'success': True, 'bikes': bikes, 'missing': missing})

LEASE_COMPANIES = {
    'Vanta': ('ООО «ВАНТА БАЙКС»', '011 VB-VV', '21 февраля 2026 г.'),
    'ВелоСтеп': ('ИП Степанов Павел Андреевич', 'АХО-01-10/2026', '1 октября 2026 г.'),
}


def format_lease_act(doc, tables):
    from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    section = doc.sections[0]
    section.left_margin = section.right_margin = Pt(48)
    width = section.page_width - section.left_margin - section.right_margin
    for paragraph in doc.paragraphs:
        if paragraph.text.startswith('г. Москва\t'):
            layout = paragraph.paragraph_format
            paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
            layout.left_indent = layout.right_indent = layout.first_line_indent = Pt(0)
            layout.tab_stops.clear_all()
            layout.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT)
            break

    for table in tables:
        shares = (5, 25, 22, 13, 16, 19) if len(table.columns) == 6 else (5, 22, 19, 11, 13, 17, 13)
        table.autofit = False
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        borders = OxmlElement('w:tblBorders')
        for edge in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
            border = OxmlElement('w:' + edge)
            for key, value in (('val', 'single'), ('sz', '6'), ('color', '000000')):
                border.set(qn('w:' + key), value)
            borders.append(border)
        properties = table._tbl.tblPr
        table_width = properties.find(qn('w:tblW'))
        if table_width is not None:
            table_width.set(qn('w:type'), 'dxa')
            table_width.set(qn('w:w'), str(round(width / 635)))
        for old in properties.findall(qn('w:tblBorders')):
            properties.remove(old)
        properties.insert_element_before(borders, 'w:shd', 'w:tblLayout', 'w:tblCellMar', 'w:tblLook')
        for column, share in zip(table.columns, shares):
            column.width = int(width * share / 100)
        for index, row in enumerate(table.rows):
            row_props = row._tr.get_or_add_trPr()
            row_props.append(OxmlElement('w:cantSplit'))
            if index == 0:
                row_props.append(OxmlElement('w:tblHeader'))
            for number, (cell, column) in enumerate(zip(row.cells, table.columns)):
                cell.width = column.width
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                cell_props = cell._tc.get_or_add_tcPr()
                old_borders = cell_props.find(qn('w:tcBorders'))
                if old_borders is not None:
                    cell_props.remove(old_borders)
                if index and number in (0, 2, 3, 4):
                    cell_props.append(OxmlElement('w:noWrap'))
                for paragraph in cell.paragraphs:
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT if index and number == 1 else WD_ALIGN_PARAGRAPH.CENTER
                    layout = paragraph.paragraph_format
                    layout.space_before = layout.space_after = Pt(2)
                    layout.line_spacing = 1
                    wrap = OxmlElement('w:wordWrap')
                    wrap.set(qn('w:val'), '0')
                    props = paragraph._p.get_or_add_pPr()
                    for old_wrap in props.findall(qn('w:wordWrap')):
                        props.remove(old_wrap)
                    props.insert_element_before(wrap, 'w:spacing', 'w:ind', 'w:jc')
                    for run in paragraph.runs:
                        run.font.name = 'Arial'
                        run.font.size = Pt(9 if index == 0 or number == 2 else 10)
                        if index == 0:
                            run.bold = True


def build_lease_act(kind, company, date, address, take, give, akb_count):
    from docx import Document
    from io import BytesIO

    doc = Document(os.path.join(DOC_DIR, f'{kind}_lease_2026.docx'))
    landlord, contract, contract_date = LEASE_COMPANIES[company]
    fill_doc_text(doc, {
        '{АРЕНДОДАТЕЛЬ}': landlord,
        '{НОМЕР_ДОГОВОРА}': contract,
        '{ДАТА_ДОГОВОРА}': contract_date,
        '{ДАТА}': date,
        '{АДРЕС}': address or '________________',
    })
    bike_name, akb_name = equipment_names(company)
    for table, bikes in zip(doc.tables, (take, give) if kind == 'zamena' else (take,)):
        heading = table.rows[0].cells
        heading[3].text = 'Номер\nГРЗ ТС'
        heading[4].text = 'Номер\nIoT-модуля'
        if kind == 'zamena':
            heading[6].text = 'Состояние\nпри возврате' if bikes is take else 'Состояние\nпри передаче'
        else:
            heading[5].text = 'Описание\nсостояния'
        for number, bike in enumerate(bikes, start=1):
            write_bike_row(table, [
                number, bike_name, bike.get('frame') or '—',
                bike.get('gos') or '—', bike.get('iot') or '—',
                *([''] if kind == 'zamena' else []), 'БУ',
            ])
        if kind != 'zamena':
            for number in range(len(bikes) + 1, len(bikes) + akb_count + 1):
                write_bike_row(table, [number, akb_name, '—', '—', '—', 'БУ'])
    if kind in ('postavka', 'vyvoz'):
        for paragraph in doc.paragraphs:
            if re.match(r'^2[.)]\s*Подписывая', paragraph.text.strip()):
                paragraph.paragraph_format.page_break_before = True
                break
    format_lease_act(doc, doc.tables[:2 if kind == 'zamena' else 1])
    buffer = BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer


@app.route('/api/make_document', methods=['POST'])
@login_required
def api_make_document():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    kind = (data.get('kind') or '').strip()
    if kind not in DOC_KINDS:
        return jsonify({'success': False, 'error': 'Выберите тип документа'})
    date = (data.get('date') or '').strip()
    darks = str(data.get('darks') or '').strip()
    company = (data.get('company') or '').strip()
    if company not in ('Vanta', 'ВелоСтеп'):
        return jsonify({'success': False, 'error': 'Выберите компанию'})
    if not date:
        return jsonify({'success': False, 'error': 'Укажите дату'})
    if not darks:
        return jsonify({'success': False, 'error': 'Укажите номер даркстора'})
    if not darks_ref:
        try:
            load_darks_reference()
        except Exception:
            pass
    info = (darks_ref or {}).get(darks) or {}
    if darks_ref and not info:
        return jsonify({'success': False, 'error': 'Такого даркстора нет в списке'})
    address = info.get('address') or ''
    try:
        catalog = bike_catalog()
    except Exception:
        return jsonify({'success': False, 'error': 'База велосипедов сейчас не открылась'})
    full_kit = bool(data.get('full_kit', True))
    try:
        akb_count = int(data.get('akb_count') or 0)
    except (TypeError, ValueError):
        akb_count = 0
    if akb_count < 0 or akb_count > 500:
        return jsonify({'success': False, 'error': 'Количество АКБ указано неверно'})
    if kind == 'zamena':
        take, missing_take = bikes_from_request(data, 'take_bikes', 'take_lines', catalog)
        give, missing_give = bikes_from_request(data, 'give_bikes', 'give_lines', catalog)
    else:
        take, missing_take = bikes_from_request(data, 'bikes', 'lines', catalog)
        give, missing_give = [], []
    missing = missing_take + missing_give
    if missing:
        return jsonify({'success': False, 'error': 'Не разобрал: ' + ', '.join(missing[:8])})
    if kind == 'zamena':
        if not take or not give:
            return jsonify({'success': False, 'error': 'Для замены нужны оба списка: что забрали и что поставили'})
        bikes = take
        extra_akb = 0
    else:
        if not take:
            return jsonify({'success': False, 'error': 'Добавьте хотя бы один велосипед'})
        bikes = take
        extra_akb = len(bikes) * 2 if kind == 'postavka' or (kind == 'vyvoz' and full_kit) else (akb_count if kind == 'vyvoz' else 0)
    if kind == 'postavka':
        for bike in bikes:
            bike['gos'] = replacement_plate(bike['gos'])
            bike['iot'] = ensure_iot_prefix(normalize_iot(bike['iot']))
    _, operation = DOC_KINDS[kind]
    try:
        if kind == 'sverka':
            payload, _ = build_act_bytes(kind, company, date, darks, address, bikes, 0)
            from io import BytesIO
            buffer = BytesIO(payload)
        else:
            buffer = build_lease_act(kind, company, date, address, take, give, extra_akb)
    except Exception as exc:
        logger.warning(f'Документ не собрался: {exc}')
        return jsonify({'success': False, 'error': 'Не удалось собрать документ'})
    log_note = 'ok'
    log_rows = []
    if kind == 'zamena':
        for bike in take:
            log_rows.append([date, 'Вывоз', company, darks, bike.get('frame') or '', bike.get('gos') or '', bike.get('iot') or ''])
        for bike in give:
            log_rows.append([date, 'Поставка', company, darks, bike.get('frame') or '', bike.get('gos') or '', bike.get('iot') or ''])
    else:
        title = {'postavka': 'Поставка', 'vyvoz': 'Вывоз', 'sverka': 'Сверка'}.get(kind, operation)
        for bike in bikes:
            log_rows.append([date, title, company, darks, bike.get('frame') or '', bike.get('gos') or '', bike.get('iot') or ''])
    document_id = str(data.get('operation_id') or secure_operation_key(json.dumps(log_rows, sort_keys=True)))
    journal_entry = {'rows': log_rows, 'text': f'{operation} · ДС {darks} · {date}'}
    with data_file_lock('document-log'):
        if kind == 'postavka':
            journal_entry['supply_check'] = True
            previous, _ = operation_journal.get('document-log', document_id)
            if not previous:
                try:
                    bike_checks.validate_supply(sys.modules[__name__], log_rows, document_id)
                except bike_checks.Refused as exc:
                    return jsonify(success=False, error=str(exc)), 409
                except Exception:
                    logger.exception('Проверка поставки недоступна')
                    return jsonify(success=False, error='Не удалось проверить склад и номера. Поставка не записана.'), 503
        state = operation_journal.register('document-log', document_id, journal_entry)
        if state == 'conflict':
            return jsonify(success=False, error='С этим номером документа уже сохранены другие данные.'), 409
        if state != 'done' and not deliver_document_log(document_id, journal_entry, checked=kind=='postavka' and not previous):
            log_note = 'queued'
    filename = f'{darks}_{operation}_{date.replace(".", "")}_{secure_operation_key(document_id)[:16]}.docx'
    try:
        upload_act(filename, buffer.getvalue())
    except Exception as exc:
        logger.warning(f'Локальная копия акта не сохранилась: {exc}')
    buffer.seek(0)
    response = send_file(
        buffer,
        as_attachment=True,
        download_name=filename,
        mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    response.headers['X-Log-Note'] = log_note
    return response

# ============================================================
# МАРШРУТЫ
# ============================================================
@app.route('/')
def index():
    return redirect(url_for('login_page')), 302, {'X-Route-Bot-Domain': 'tech'}

@app.route('/api/db_status')
@login_required
def api_db_status():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    info = db.status()
    if info.get('connected'):
        try:
            info['evacuation_sync_replica'] = db.evacuation_sync_replica()
        except Exception:
            info['evacuation_sync_replica'] = None
    info['success'] = True
    return jsonify(info)

@app.route('/login')
def login_page():
    return render_template('login.html')

def configured_accounts():
    configured = dict(MASTER_CREDENTIALS)
    try:
        extra = json.loads(os.environ.get('SHOP_ACCOUNTS_JSON', '{}'))
    except ValueError:
        logger.error('Не удалось прочитать SHOP_ACCOUNTS_JSON')
        return configured
    if isinstance(extra, dict):
        for login, entry in extra.items():
            if (isinstance(entry, dict) and entry.get('role') in ('shop', 'shop_admin', 'admin')
                    and all(isinstance(entry.get(key), str) and entry[key].strip()
                            for key in ('name', 'password_hash'))):
                configured[login] = entry
    return configured


def active_accounts():
    combined = {**configured_accounts(), **accounts(CACHE_DIR)}
    return {login: entry for login, entry in combined.items() if not entry.get('disabled')}


_management_registry_cache = (0, [])


def management_registry_values():
    global _management_registry_cache
    cached_at, cached_rows = _management_registry_cache
    if cached_rows and time.monotonic() - cached_at < 90:
        return cached_rows
    try:
        book = get_gspread_client().open_by_key('18K6wPDYezCJkFYSn70_GZuWjgm8P6x485rdD50PNoBI')
        rows = book.get_worksheet_by_id(0).get('A1:L')
    except Exception:
        if cached_rows:
            return cached_rows
        raise
    _management_registry_cache = (time.monotonic(), rows)
    return rows


app.config['MANAGEMENT_REGISTRY_ROWS'] = management_registry_values
def registry_comparison_sources():
    from shop_sheets import BOOK
    client = get_gspread_client()
    target = client.open_by_key(BOOK).get_worksheet_by_id(0)
    if target.title != 'Велосипеды':
        raise ValueError('Изменилось название листа реестра')
    return target.get('A1:L'), client.open_by_key(IOT_SOURCE_SHEET_ID).worksheet('Общее').get('A1:H')

app.config['REGISTRY_COMPARISON'] = registry_comparison_sources
app.config['SHOP_CLIENT'] = get_gspread_client
app.config['SHOP_REGISTRY'] = lambda: get_gspread_client().open_by_key('18K6wPDYezCJkFYSn70_GZuWjgm8P6x485rdD50PNoBI').get_worksheet_by_id(1777563928).get('A1:P')


app.config['MANAGEMENT_CONFIGURED_ACCOUNTS'] = configured_accounts


def login_destination(role, name):
    if role == 'admin':
        return url_for('admin_panel')
    if role == 'iot':
        return url_for('iot_main')
    if role in ('shop', 'shop_admin'):
        return url_for('shop.home')
    return url_for('master_overview', name=name)


@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Введите логин и пароль'}), 400
    login = str(data.get('login') or '').strip().lower()
    password = str(data.get('password') or '').strip()
    account = active_accounts().get(login)
    valid = False
    if account:
        if account.get('password_hash'):
            valid = check_password_hash(account['password_hash'], password)
        elif account.get('password') is not None:
            valid = secrets.compare_digest(account['password'].encode(), password.encode())
    if not valid:
        return jsonify({'success': False, 'error': 'Неверный логин или пароль'})
    name = account['name']
    work_name = account.get('work_name') or name
    role = account.get('role', 'master')
    session.clear()
    session.permanent = True
    session.update(master_login=login, master_name=work_name, authenticated=True, role=role,
                   account_version=account.get('version', ''), account_id=account.get('account_id') or login,
                   display_name=name)
    return jsonify({'success': True, 'master': name, 'login': login, 'role': role,
                    'redirect': login_destination(role, work_name)})


@app.route('/auto_login/<login>')
def auto_login(login):
    if session.get('authenticated') and session.get('master_login') == login:
        return redirect(login_destination(session['role'], session['master_name']))
    return redirect(url_for('login_page'))


@app.route('/logout')
def logout():
    session.clear()
    return (
        '<!DOCTYPE html><meta charset="utf-8"><title>Выход</title><script>'
        'try{localStorage.removeItem("master_login");localStorage.removeItem("master_name");}catch(e){}'
        'location.replace("/login?out=1");'
        '</script>'
    )

@app.before_request
def refresh_account_access():
    if not session.get('authenticated') or request.endpoint in {'static', 'static_files', 'logout'}:
        return None
    account = active_accounts().get(session.get('master_login'))
    if (not account or account.get('version', '') != session.get('account_version', '')
            or account.get('role', 'master') != session.get('role')):
        session.clear()
    elif not session.permanent:
        session.permanent = True
    return None


@app.before_request
def restrict_workshop_accounts():
    if session.get('role') not in ('shop', 'shop_admin'):
        return None
    endpoint = request.endpoint or ''
    public = {'login_page', 'api_login', 'auto_login', 'logout', 'static', 'static_files', 'service_worker',
              'battery_nfc_demo'}
    approvals = {'management.disposal_reviews', 'management.disposal_photo', 'management.decide_disposal','workshop_board'}
    if session.get('role') == 'shop_admin' and endpoint in approvals:
        return None
    if endpoint and not endpoint.startswith('shop.') and endpoint not in public:
        if request.path.startswith('/api/'):
            return jsonify({'success': False, 'error': 'Доступ только к мастерской'}), 403
        return redirect(url_for('shop.home'))


@app.after_request
def no_store_master_pages(response):
    response.headers['X-Route-Domain'] = 'dev'
    if request.endpoint in ('static','static_files') and request.args.get('v') and request.path.endswith(('.css','.js')) and response.status_code==200:
        response.headers['Cache-Control']='private, max-age=3600'
    if request.path.startswith(('/master', '/shop', '/admin/accounts', '/admin/registry', '/admin/field-schedule', '/login')):
        response.headers['Cache-Control'] = 'no-store'
    return response

# ============================================================
# СТАТИКА
# ============================================================
@app.route('/manifest.json')
def web_manifest():
    response = send_from_directory('static', 'manifest.json')
    response.headers['Content-Type'] = 'application/manifest+json'
    return response

@app.route('/.well-known/assetlinks.json')
def assetlinks():
    return send_from_directory('static/.well-known', 'assetlinks.json')

@app.route('/static/<path:filename>')
def static_files(filename):
    return send_from_directory('static', filename)

@app.route('/sw.js')
def service_worker():
    response = send_from_directory('static', 'sw.js')
    response.headers['Cache-Control'] = 'no-cache'
    return response

# ============================================================
# АДМИН-ПАНЕЛЬ
# ============================================================
@app.route('/admin')
@login_required
def admin_panel():
    if session.get('role') != 'admin':
        return redirect(url_for('master_overview', name=session.get('master_name')))
    cache_data = get_admin_cache()
    if not (cache_data and 'directions' in cache_data):
        tickets = get_tickets_from_sheets()
        save_admin_cache(tickets)
        cache_data = get_admin_cache()
    try:
        load_darks_reference()
    except Exception:
        if not darks_ref:
            raise
    directions = rebucket_admin(cache_data.get('directions') or {})
    for group in directions.values():
        for ticket in group['tickets']:
            dark = darks_ref.get(str(ticket.get('darks') or '').strip(), {})
            ticket['darks_name'] = dark.get('name') or ''
            ticket['address'] = dark.get('address') or ticket.get('address') or ''
            if is_power_ticket(ticket):
                ticket['route_qty'] = ticket_piece_count(ticket)
    darks_people = {}
    for number, info in (darks_ref or {}).items():
        names = ((info or {}).get('curators') or '').strip()
        ids = ((info or {}).get('curator_ids') or '').strip()
        shown = names
        if ids and ids not in names:
            shown = (names + ', ' + ids).strip(', ')
        darks_people[str(number)] = {
            'curators': shown,
            'address': (info or {}).get('address') or '',
        }
    if request.args.get('snapshot')=='1':
        return jsonify(directions=directions,darksPeople=darks_people,curatorSent=curator_sent_map()),200,{'Cache-Control':'no-store'}
    state = db.status()
    active = admin_inbox.active_count(db) if state.get('configured') else None
    state = db.status()
    if not state.get('configured'):
        db_line = 'База не настроена. Сайт работает через таблицу.'
    elif state.get('last_error'):
        db_line = 'База не отвечает: ' + str(state.get('last_error'))[:180]
    elif state.get('connected'):
        if active is None:
            active_text = 'считаем активные заявки'
        else:
            active_text = f'Активных заявок: {active} (все, кроме «Выполнено»)'
        db_line = f"База на связи. {active_text}. Последняя запись: {state.get('last_sync') or 'ещё не было'}."
    else:
        db_line = 'База ещё не ответила. Если так и останется, на Amvera проверьте, что база запущена.'
    return render_template('admin.html',
                          directions=directions,
                          masters=field_masters(),
                          darks_people=darks_people,
                          curator_sent=curator_sent_map(),
                          db_line=db_line,
                          now=get_msk_now().strftime('%H:%M:%S'))

# ============================================================
# API ДЛЯ АДМИНКИ
# ============================================================
@app.route('/api/sync')
@login_required
def api_sync():
    try:
        flush_queue()
        added = import_new_tickets_from_google()
        tickets = get_tickets_from_sheets(force=False) or []
        if tickets:
            publish_caches(tickets)
        logger.info(f"Синхронизация: в работе {len(tickets)}, новых из таблицы {added}")
        return jsonify({
            'success': True,
            'cached': added == 0,
            'count': len(tickets),
            'new': added,
            'message': f'Новых заявок с сайта: {added}. Остальное читается из базы.',
        })
    except Exception as e:
        logger.error(f"Ошибка синхронизации: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/restore_from_sheet')
@login_required
def api_restore_from_sheet():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    try:
        result = restore_statuses_from_sheet()
        return jsonify({
            'success': True,
            'count': result.get('count'),
            'from_sheet': result.get('from_sheet'),
            'message': 'Статусы записаны в базу сразу. Обновите таблицу tickets в DBeaver.',
        })
    except Exception as e:
        logger.error(f'Не удалось вернуть статусы: {e}')
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/reconcile_sheet', methods=['POST'])
@login_required
def api_reconcile_sheet():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    try:
        result = reconcile_from_google((request.get_json(silent=True) or {}).get('confirmed'))
        if 'preview' in result:
            return jsonify(success=False, preview=result['preview'])
        return jsonify({
            'success': True,
            'sheet': result['sheet'],
            'open': result['open'],
            'closed': result['closed'],
            'message': (f"Сверено заявок — {result['sheet']}, открытых — {result['open']}, закрыто — {result['closed']}."
                        + (f" Повторяющихся номеров — {result['duplicates']}. Строки указаны в разделе «Не дошло»." if result['duplicates'] else '')),
        })
    except Exception as e:
        logger.error(f'Сверка с таблицей не удалась: {e}')
        return jsonify({'success': False, 'error': str(e)})


def replacement_waiting_count():
    if not db.status().get('configured'):
        return None
    try:
        return db.replacement_waiting_count(REPLACEMENT_REVIEW_SOURCE)
    except Exception as exc:
        logger.warning('Счётчик сверки замен: %s', type(exc).__name__)
        return None


@app.route('/api/queue_status')
@login_required
def api_queue_status():
    tasks = read_queue().get('tasks') or []
    uids = []
    for task in tasks:
        uid = task.get('uid')
        if uid and uid not in uids:
            uids.append(uid)
    result = {'success': True, 'count': len(tasks), 'uids': uids}
    if session.get('role') == 'admin' and request.args.get('inbox')!='1':
        result['replacement_waiting'] = replacement_waiting_count()
    return jsonify(result)

@app.route('/api/flush_now', methods=['POST'])
@login_required
def api_flush_now():
    try:
        flushed = flush_queue()
        return jsonify({'success': True, 'flushed': flushed})
    except Exception as e:
        logger.error(f"Ошибка записи очереди: {e}")
        return jsonify({'success': False, 'error': str(e)})

def master_chat_ids(master_name):
    load_darks_reference()
    wanted = clean_name(master_name)
    found = []
    for info in darks_ref.values():
        if clean_name(info.get('master')) != wanted:
            continue
        digits = ''.join(ch for ch in str(info.get('master_tg') or '') if ch.isdigit())
        if digits and digits not in found:
            found.append(digits)
    logger.info(f'ТГ мастера {master_name}: {found or "не найден"}')
    return found

def master_route_text(master_name):
    cache = get_master_cache(master_name) or {}
    tickets = [t for t in cache.get('tickets') or [] if is_active_status(t.get('status'))]
    enrich_tickets(tickets)
    lines = [
        tg_plain(master_name),
        get_msk_now().strftime('%d.%m.%Y'),
        '',
        f'Вам назначены заявки: {len(tickets)}',
    ]
    if not tickets:
        return 'На вас сейчас нет открытых заявок.'
    by_dark = {}
    for ticket in tickets:
        by_dark.setdefault(str(ticket.get('darks') or '—'), []).append(ticket)
    for dark, group in by_dark.items():
        address = (group[0].get('address') or '').strip()
        lines.append('')
        lines.append(f'<b>{tg_plain(address)} (даркстор {tg_plain(dark)})</b>')
        for ticket in group[:20]:
            label = ticket_label(ticket)
            desc = (ticket.get('desc') or '').replace('\n', ' ').strip()
            prefix = 'ЗАМЕНА. ' if is_evacuation_ticket(ticket) else ''
            lines.append(f'• {tg_plain(label)} — {tg_plain(prefix + desc[:90])}')
        extra = len(group) - 20
        if extra > 0:
            lines.append(f'и ещё {extra}')
    return '\n'.join(lines)

def notify_master_route(master_name):
    chat_ids = master_chat_ids(master_name)
    if not chat_ids:
        logger.info(f'У мастера {master_name} нет ТГ ID в столбце I листа Дарксторы')
        return {'sent': 0, 'reason': 'no_id'}
    text = master_route_text(master_name)
    sent = 0
    last_error = ''
    for chat_id in chat_ids:
        try:
            response = requests.post(
                f'{BOT_API_URL}/notify_master',
                json={'chat_id': chat_id, 'text': text},
                timeout=25,
            )
            if response.status_code == 200 and (response.json() or {}).get('success'):
                sent += 1
            else:
                last_error = response.text[:200]
                logger.warning(f'Бот не принял сообщение мастеру {master_name}: {last_error}')
        except Exception as e:
            last_error = str(e)
            logger.warning(f'Не отправилось сообщение мастеру {master_name}: {e}')
    if sent:
        return {'sent': sent, 'reason': 'ok'}
    return {'sent': 0, 'reason': 'bot', 'error': last_error}

@app.route('/api/batch_update', methods=['POST'])
@login_required
def api_batch_update():
    if session.get('role') != 'admin':
        abort(403)
    data = request.json
    changes = data.get('changes', [])
    if not changes:
        return jsonify({'success': False, 'error': 'Нет изменений'})
    updated = batch_update_masters(changes)
    if updated:
        names = []
        for change in changes:
            master = (change.get('master') or '').strip()
            if master and master not in names:
                names.append(master)
        for master in names:
            refresh_master_cache(master)
    return jsonify({'success': True, 'updated': updated})

def route_ticket(ticket):
    return {key: str(ticket.get(key) or '') for key in ('uid', 'gos', 'type', 'desc', 'darks', 'status')}


def update_route_tracking(changes=None):
    try:
        day = get_msk_now().date().isoformat()
        with data_file_lock('route-tracking'):
            store = read_cache('route_tracking.json') or {}
            seeded = day in store.get('days', {})
            assigned = {}
            if not seeded:
                for bucket in (get_admin_cache() or {}).get('directions', {}).values():
                    for ticket in bucket.get('tickets', []):
                        uid, master = ticket.get('uid'), ticket.get('master')
                        if uid and master and is_active_status(ticket.get('status')):
                            assigned.setdefault(master, {})[uid] = route_ticket(ticket)
            if not store.get('days') and not assigned and not changes:
                return
            plans = track_routes(store, day, time.time(), assigned, changes)
            if not (plans or changes or not seeded):
                return
            old = store.get('plans', [])
            keys = {(plan['master'], plan['date']) for plan in plans}
            store['plans'] = ([plan for plan in old if (plan['master'], plan['date']) not in keys] + plans)[-800:]
            path = get_cache_path('route_tracking.json')
            with open(path + '.tmp', 'w', encoding='utf-8') as handle:
                json.dump(store, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(path + '.tmp', path)
    except Exception as exc:
        logger.warning('Автоматический маршрут не сохранился: %s', type(exc).__name__)


@app.route('/api/send_route', methods=['POST'])
@login_required
def api_send_route():
    data = request.json
    master = data.get('master')
    if not master:
        return jsonify({'success': False, 'error': 'Не указан мастер'})
    count = refresh_master_cache(master)
    info = notify_master_route(master)
    return jsonify({
        'success': True,
        'message': f'Кэш мастера {master} обновлен',
        'notified': info.get('sent', 0),
        'notify_reason': info.get('reason', ''),
        'tickets': count,
    })

@app.route('/api/send_route_all', methods=['POST'])
@login_required
def api_send_route_all():
    refresh_all_master_caches()
    for master in field_masters():
        notify_master_route(master)
    return jsonify({'success': True, 'message': 'Кэши всех мастеров обновляются'})

@app.route('/api/clear_dates', methods=['POST'])
@login_required
def api_clear_dates():
    cleared = clear_all_masters()
    return jsonify({'success': True, 'cleared': cleared})

@app.route('/api/clear_master', methods=['POST'])
@login_required
def api_clear_master():
    data = request.json or {}
    master = (data.get('master') or '').strip()
    if not master:
        return jsonify({'success': False, 'error': 'Не указан мастер'})
    cleared = clear_one_master(master)
    return jsonify({'success': True, 'cleared': cleared})

@app.route('/api/notify_curators', methods=['POST'])
@login_required
def api_notify_curators():
    data = request.json
    message = data.get('message', '')
    if not message:
        return jsonify({'success': False, 'error': 'Нет сообщения'})
    result = notify_curators(message)
    return jsonify(result)

def refresh_master_caches_from_admin():
    admin_cache = get_admin_cache() or {}
    all_tickets = []
    for dir_data in admin_cache.get('directions', {}).values():
        all_tickets.extend(dir_data.get('tickets', []))
    apply_pending_queue(all_tickets)
    for master in field_masters():
        master_tickets = [t for t in all_tickets if same_master(t.get('master'), master) and is_active_status(t.get('status'))]
        save_master_cache(master, master_tickets, '')

def queue_admin_status(uid, status_display, note='', skip_report=True, actor='Админ'):
    now = get_msk_now().strftime('%d.%m %H:%M')
    actor = actor or 'Админ'
    if status_display == '⏹️ Обработано':
        moment = get_msk_now()
        timer_from = moment.strftime('%Y-%m-%d %H:%M:%S')
        line = f"Вело отсутствует {moment.strftime('%d.%m %H:%M')}, {actor}"
        ticket = find_cached_ticket(uid)
        previous = (ticket.get('note') or '').strip() if ticket else ''
        note_text = f'{previous}\n{line}'.strip() if previous else line
        update_ticket_in_admin_cache(uid, 'processed', note_text, extra={
            'master': '',
            'timer_from': timer_from,
            'hours_since': 0,
            'evac_reason': '',
            'is_done': False,
            'is_active': True,
        })
        remember_master_cleared(uid)
        remove_ticket_from_master_cache((ticket or {}).get('master') or '', uid)
        add_to_queue({
            'uid': uid,
            'source': source_of(uid),
            'type': 'status_update',
            'data': {
                'status': '⏹️ Обработано',
                'new_status': 'processed',
                'note': note_text,
                'skip_report': True,
                'master': '',
                'write_master': True,
                'timer_from': timer_from,
            }
        })
        return
    ticket = find_cached_ticket(uid) or {}
    previous = (ticket.get('note') or '').strip()
    extra = None
    if status_display == '🔧 Эвакуация':
        if is_supply(ticket):
            logger.info(f'Эвакуация запрещена для {uid}: это аккумулятор или зарядка')
            return
        new_status = 'evacuation'
        plain = (note or 'Эвакуация').replace('ЭВАКУАЦИЯ: ', '').strip() or 'Эвакуация'
        line = 'ЭВАКУАЦИЯ: ' + plain
        sheet_note = f'{previous}\n{line}'.strip() if previous else line
        cache_note = sheet_note
        extra = {'evac_reason': plain, 'master': ''}
    elif status_display == '🔵 Доделать':
        new_status = 'todo'
        text = (note or '').strip() or 'Доделать'
        line = f'{now}, {actor}. Доделать: {text}'
        sheet_note = f'{previous}\n{line}'.strip() if previous else line
        cache_note = sheet_note
    else:
        status_map = {
            '🟡 В работе': 'pending',
            '✅ Выполнено': 'done',
            '🔵 Доделать': 'todo'
        }
        new_status = status_map.get(status_display, 'pending')
        cache_note = note
        sheet_note = note
        extra = {'evac_reason': ''}
    source = 'Заявки'
    if uid in uid_index:
        source = (uid_index[uid].get('ticket') or {}).get('source') or 'Заявки'
    update_ticket_in_admin_cache(uid, new_status, cache_note, extra=extra)
    data = {
        'status': status_display,
        'new_status': new_status,
        'note': sheet_note,
        'skip_report': skip_report,
    }
    if new_status == 'evacuation':
        data['master'] = ''
        data['write_master'] = True
        remember_master_cleared(uid)
        remove_ticket_from_master_cache(ticket.get('master') or '', uid)
    add_to_queue({
        'uid': uid,
        'source': source,
        'type': 'status_update',
        'data': data,
    })

@app.route('/api/update_status', methods=['POST'])
@login_required
def api_update_status():
    data = request.json
    uid = data.get('uid')
    status_display = data.get('status')
    note = data.get('note', '')
    skip_report = data.get('skip_report', True)
    if not uid or not status_display:
        return jsonify({'success': False, 'error': 'Недостаточно данных'})
    ticket = find_cached_ticket(uid) or {}
    if status_display == '🔧 Эвакуация' and is_supply(ticket):
        return jsonify({'success': False, 'error': 'Для аккумулятора и зарядки эвакуацию ставить нельзя'})
    try:
        queue_admin_status(uid, status_display, note, skip_report, 'Админ' if session.get('role') == 'admin' else (session.get('master_name') or 'Админ'))
        refresh_master_caches_from_admin()
        return jsonify({'success': True})
    except Exception as e:
        logger.error(f"Ошибка обновления статуса: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/bulk_update_status', methods=['POST'])
@login_required
def api_bulk_update_status():
    try:
        data = request.json
        uids = data.get('uids', [])
        status_display = data.get('status', '')
        comment = data.get('comment', '')
        skip_report = data.get('skip_report', True)
        if not uids or not status_display:
            return jsonify({'success': False, 'error': 'Не указаны UID или статус'}), 400
        actor = 'Админ' if session.get('role') == 'admin' else (session.get('master_name') or 'Админ')
        for uid in uids:
            queue_admin_status(uid, status_display, comment, skip_report, actor)
        refresh_master_caches_from_admin()
        return jsonify({'success': True, 'updated': len(uids), 'message': f'Обновлено {len(uids)} заявок'})
    except Exception as e:
        logger.error(f'Ошибка при массовом обновлении статусов: {e}')
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/admin_action', methods=['POST'])
@login_required
def api_admin_action():
    data = request.json
    uid = data.get('uid')
    action = data.get('action')
    extra = data.get('extra', '')
    skip_report = data.get('skip_report', True)
    if not uid or not action:
        return jsonify({'success': False, 'error': 'Недостаточно данных'})
    try:
        actor = session.get('master_name') or 'Админ'
        if action == 'done':
            queue_admin_status(uid, '✅ Выполнено', extra or 'Выполнено админом', True, actor)
        elif action == 'evacuation':
            queue_admin_status(uid, '🔧 Эвакуация', extra or 'Эвакуация', True, actor)
        elif action == 'fail':
            mark_bike_missing(uid, actor)
        elif action == 'todo':
            queue_admin_status(uid, '🔵 Доделать', extra or 'Доделать', True, actor)
        elif action == 'taken':
            note = f'ЗАБРАЛИ: {extra} АКБ'
            update_ticket_in_admin_cache(uid, 'todo', note)
            add_to_queue({
                'uid': uid,
                'source': source_of(uid),
                'type': 'taken_no_replace',
                'data': {'parts': extra, 'note': note, 'master': actor}
            })
        else:
            return jsonify({'success': False, 'error': 'Неизвестное действие'})
        refresh_master_caches_from_admin()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/build_route_for_master')
@login_required
def api_build_route_for_master():
    master = request.args.get('master', '')
    if not master:
        return 'Нет мастера', 400
    if session.get('role') != 'admin' and session.get('master_name') == master:
        blocked = guard_shift(master)
        if blocked:
            return blocked
    
    darks_ref = load_darks_reference()
    
    cache_data = get_master_cache(master)
    if cache_data:
        master_tickets = list(cache_data.get('tickets', []))
    else:
        tickets = get_tickets_from_sheets()
        master_tickets = [t for t in tickets if t.get('master') == master and is_active_status(t.get('status'))]
    priorities = load_priorities()
    master_tickets = [pair[1] for pair in sorted(
        enumerate(master_tickets),
        key=lambda pair: (0 if priorities.get(str(pair[1].get('darks') or '')) == 'high' else 1, pair[0]),
    )]
    
    ordered = []
    seen = set()
    for ticket in master_tickets:
        darks_num = str(ticket.get('darks') or '')
        if not darks_num or darks_num in seen or darks_num not in darks_ref:
            continue
        coords = (darks_ref[darks_num].get('coords') or '').strip()
        if coords:
            seen.add(darks_num)
            ordered.append(coords)
    coords_list = ordered
    if not coords_list:
        return 'Нет координат', 400

    def lat_lon(value):
        parts = [part.strip() for part in str(value).replace(';', ',').split(',') if part.strip()]
        if len(parts) < 2:
            return None
        try:
            first = float(parts[0])
            second = float(parts[1])
        except ValueError:
            return None
        if abs(first) > 50 and abs(second) < 50:
            return first, second
        if abs(second) > 50 and abs(first) < 50:
            return second, first
        return first, second

    points = []
    for value in [START_COORDS] + coords_list:
        point = lat_lon(value)
        if point and point not in points:
            points.append(point)
    if len(points) < 2:
        return 'Не хватает координат для маршрута', 400
    user_agent = request.headers.get('User-Agent', '').lower()
    is_android = 'android' in user_agent
    if is_android:
        start = points[0]
        finish = points[-1]
        vias = points[1:-1][:20]
        query = [
            f'lat_from={start[0]}',
            f'lon_from={start[1]}',
            f'lat_to={finish[0]}',
            f'lon_to={finish[1]}',
        ]
        for index, point in enumerate(vias):
            query.append(f'lat_via_{index}={point[0]}')
            query.append(f'lon_via_{index}={point[1]}')
        url = 'yandexnavi://build_route_on_map?' + '&'.join(query)
    else:
        url = 'https://yandex.ru/maps/?rtext=' + '~'.join(f'{lat},{lon}' for lat, lon in points) + '&rtt=auto'
    return redirect(url)

# ============================================================
# МАРШРУТЫ МАСТЕРОВ
# ============================================================
def master_groups(name):
    cache_data = get_master_cache(name) or {}
    master_tickets = list(cache_data.get('tickets') or [])
    if not master_tickets and not cache_data:
        tickets = get_tickets_from_sheets()
        master_tickets = [t for t in tickets if same_master(t.get('master'), name) and is_active_status(t.get('status'))]
        enrich_tickets(master_tickets)
        save_master_cache(name, master_tickets, '')
    else:
        enrich_tickets(master_tickets)
    groups = []
    priority_map = load_priorities()
    if master_tickets:
        groups_dict = {}
        for t in master_tickets:
            darks_num = str(t.get('darks') or 'без номера')
            if darks_num not in groups_dict:
                groups_dict[darks_num] = {
                    'darks_number': darks_num,
                    'address': t.get('address') or 'Адрес не указан',
                    'contact': t.get('contact', ''),
                    'tickets': [],
                    'pending': 0,
                    'done': 0
                }
            groups_dict[darks_num]['tickets'].append(t)
            if t.get('status') in ['pending', 'todo', 'processed', 'fail', 'evacuation', 'supply', 'pickup', 'gai']:
                groups_dict[darks_num]['pending'] += 1
            else:
                groups_dict[darks_num]['done'] += 1
        def group_sort(darks_num):
            number = int(darks_num) if str(darks_num).isdigit() else 999999
            high = 0 if priority_map.get(str(darks_num)) == 'high' else 1
            return (high, number)
        for darks_num in sorted(groups_dict.keys(), key=group_sort):
            item = groups_dict[darks_num]
            groups.append({
                'darks_number': item['darks_number'],
                'address': item['address'],
                'contact': item['contact'],
                'pending': item['pending'],
                'done': item['done'],
                'priority': 'high' if priority_map.get(str(item['darks_number'])) == 'high' else 'normal',
                'tickets': item['tickets'],
            })
    return groups, master_tickets, cache_data.get('updated_at', '')

PRIORITY_FILE = 'darks_priority.json'

def load_priorities():
    raw = read_cache(PRIORITY_FILE) or {}
    return raw if isinstance(raw, dict) else {}

def save_priorities(items):
    write_cache(PRIORITY_FILE, items if isinstance(items, dict) else {})

@app.route('/admin/history')
@login_required
def admin_history():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    query = (request.args.get('q') or '').strip()
    master = (request.args.get('master') or '').strip()
    day = (request.args.get('day') or '').strip()
    items = []
    cutoff = (get_msk_now().date() - timedelta(days=30)).isoformat()
    needle = normalize_gos(query)
    folded = query.casefold()
    for row in reversed(load_work_history()):
        timestamp = str(row.get('timestamp') or '')
        who = str(row.get('master') or '')
        if timestamp[:10] < cutoff or (master and who != master) or (day and timestamp[:10] != day):
            continue
        gos = normalize_gos(row.get('gos'))
        if not query or (needle and needle in gos) or any(
            folded in str(row.get(key) or '').casefold() for key in ('master', 'uid', 'desc', 'detail', 'darks')
        ):
            items.append(row)
    today = get_msk_now().date()
    events, _ = field_stat_events(today - timedelta(days=30), today, master_name_list())
    outcomes = route_outcomes(events)
    routes = month_routes(master, query, outcomes)
    detail = master_route_detail(master, day, outcomes) if master and day else None
    return render_template(
        'admin_history.html',
        items=items[:300],
        query=query,
        masters=field_masters(),
        master=master,
        day=day,
        routes=routes,
        detail=detail,
        now=get_msk_now().strftime('%d.%m.%Y %H:%M'),
    )

def route_snapshots():
    raw = read_cache('route_days.json') or {}
    items = raw.get('items') if isinstance(raw, dict) else []
    saved = {(row['master'], row['date']): row for row in items or []}
    automatic = read_cache('route_tracking.json') or {}
    for row in automatic.get('plans', []):
        saved[row['master'], row['date']] = row
    today = get_msk_now().date().isoformat()
    for master, candidate in automatic.get('days', {}).get(today, {}).get('masters', {}).items():
        if not candidate.get('frozen') and candidate.get('tickets'):
            saved[master, today] = {'master': master, 'date': today, 'source': 'draft',
                                    'tickets': list(candidate['tickets'].values())}
    return list(saved.values())


def route_outcomes(events):
    results = {}
    groups = {}
    for row in events:
        if row.get('uid') and row.get('at') and row.get('kind') and row.get('master'):
            key = (stats_master_key(row['master']), row['uid'], row['kind'])
            groups.setdefault(key, {}).setdefault(row['priority'], set()).add((row['at'], row.get('event_id') or ''))
    for (master, uid, kind), sources in groups.items():
        # Independent timestamps in one source can represent genuine repeat repairs.
        # Pair delayed copies from the other sources with the closest existing event.
        occurrences = []
        for priority in sorted(sources, reverse=True):
            unmatched = set(range(len(occurrences)))
            for stamp, raw_id in sorted(sources[priority]):
                event_id = raw_id if raw_id.startswith('event:') else ''
                match = next((i for i in unmatched if event_id and occurrences[i][1] == event_id), None)
                if match is None:
                    candidates = [i for i in unmatched if not (event_id and occurrences[i][1])
                                  and abs(stamp - occurrences[i][0]) <= timedelta(days=1)]
                    match = min(candidates, key=lambda i: abs(stamp - occurrences[i][0]), default=None)
                if match is not None:
                    unmatched.remove(match)
                    if event_id:
                        occurrences[match] = (occurrences[match][0], event_id)
                else:
                    occurrences.append((stamp, event_id))
        for stamp, _ in occurrences:
            results.setdefault((master, stamp.date().isoformat(), uid), []).append(kind)
    return results


def route_result(kinds):
    labels = {'repair': 'Выполнен ремонт', 'replacement': 'Заменён велосипед', 'battery': 'Заменено АКБ',
              'charger': 'Заменено З.У.', 'evacuation': 'Поставлена эвакуация', 'missing': 'Вело отсутствовал',
              'followup': 'Нужно доделать', 'refusal': 'Отказ от эвакуации', 'other_closed': 'Закрыто'}
    return [labels[kind] for kind in kinds], any(kind in ('repair', 'replacement', 'battery', 'charger') for kind in kinds)

def month_routes(master='', query='', outcomes=None):
    start = (get_msk_now().date() - timedelta(days=30)).isoformat()
    if outcomes is None:
        today = get_msk_now().date()
        events, _ = field_stat_events(today - timedelta(days=30), today, master_name_list())
        outcomes = route_outcomes(events)
    needle = normalize_gos(query)
    rows = []
    for snap in route_snapshots():
        day = snap.get('date') or ''
        who = snap.get('master') or ''
        if not day or day < start or (master and who != master):
            continue
        tickets = snap.get('tickets') or []
        shown = []
        done = 0
        for ticket in tickets:
            uid = str(ticket.get('uid') or '')
            labels, closed = route_result(outcomes.get((stats_master_key(who), day, uid), ()))
            if closed:
                done += 1
            if needle and needle not in normalize_gos(ticket.get('gos')):
                continue
            shown.append({
                'uid': uid,
                'gos': ticket.get('gos') or ticket.get('type') or '—',
                'desc': ticket.get('desc') or '',
                'darks': ticket.get('darks') or '',
                'done': closed,
                'results': labels,
            })
        if needle and not shown:
            continue
        try:
            title = datetime.strptime(day, '%Y-%m-%d').strftime('%d.%m.%Y')
        except ValueError:
            title = day
        reported = any(item.get('master') == who and item.get('date') == day for item in shift_report_items())
        rows.append({
            'date': day,
            'title': title,
            'master': who,
            'source': snap.get('source') or 'legacy',
            'assigned': len(tickets),
            'done': done,
            'tickets': shown,
            'report': reported,
            'report_late': (not reported) and day < get_msk_now().date().isoformat(),
        })
    rows.sort(key=lambda item: (item['date'], item['master']), reverse=True)
    return rows

def master_route_days(master):
    return month_routes(master)

def dispute_uid_of(item):
    text = str((item or {}).get('id') or '')
    if not text.startswith('dispute-'):
        return ''
    body = text[len('dispute-'):]
    match = re.match(r'(.+)-\d{14}$', body)
    return match.group(1) if match else ''

def master_route_detail(master, day, outcomes):
    assigned = []
    source = ''
    for snap in route_snapshots():
        if snap.get('master') == master and snap.get('date') == day:
            assigned = list(snap.get('tickets') or [])
            source = snap.get('source') or 'legacy'
    done_rows = []
    for row in work_history_items():
        if row.get('master') != master or str(row.get('timestamp') or '')[:10] != day:
            continue
        done_rows.append(row)
    saved = bool(assigned)
    tickets = []
    for ticket in assigned:
        uid = str(ticket.get('uid') or '')
        labels, done = route_result(outcomes.get((stats_master_key(master), day, uid), ()))
        tickets.append({
            'uid': uid,
            'gos': ticket.get('gos') or ticket.get('type') or '—',
            'desc': ticket.get('desc') or '',
            'darks': ticket.get('darks') or '',
            'done': done,
            'results': labels,
        })
    disputes = []
    blob_sources = [str(ticket.get('gos') or '') for ticket in tickets]
    for item in load_ops():
        if item.get('kind') != 'dispute' or item.get('read'):
            continue
        raw_date = str(item.get('date') or '')[:10]
        try:
            item_day = datetime.strptime(raw_date, '%d.%m.%Y').date().isoformat()
        except ValueError:
            continue
        if item_day != day:
            continue
        blob = (item.get('bikes') or '') + ' ' + (item.get('text') or '')
        if not any(source and source in blob for source in blob_sources):
            continue
        uid = dispute_uid_of(item)
        ticket = find_cached_ticket(uid) if uid else None
        closed = True
        if ticket and ticket.get('status') not in ('done', 'processed', 'fail') and not ticket.get('is_done'):
            closed = False
        disputes.append({'id': item.get('id'), 'text': item.get('text') or '', 'bikes': item.get('bikes') or '', 'closed': closed})
    reported = any(item.get('master') == master and item.get('date') == day for item in shift_report_items())
    try:
        title = datetime.strptime(day, '%Y-%m-%d').strftime('%d.%m.%Y')
    except ValueError:
        title = day
    return {
        'title': title,
        'tickets': tickets,
        'done_rows': done_rows,
        'disputes': disputes,
        'report': reported,
        'saved_assignment': saved,
        'source': source,
    }

@app.route('/admin/history/dispute/<uid>/hide', methods=['POST'])
@login_required
def admin_history_hide_dispute(uid):
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    with _ops_lock:
        items = load_ops()
        for item in items:
            if str(item.get('id')) == str(uid) and item.get('kind') == 'dispute':
                item['read'] = True
                item['seen'] = True
        save_ops(items)
    return jsonify({'success': True})

def pending_delivery_rows():
    queue_data = read_queue()
    try:
        restore_evacuation_queue(queue_data)
    except Exception as exc:
        logger.warning('Журнал замен для админки: %s', type(exc).__name__)
        queue_data['last_error'] = 'Журнал замен сейчас недоступен. Список может быть неполным.'
    rows = []
    for task in queue_data.get('tasks') or []:
        data = task.get('data') or {}
        delivery_steps = task.get('delivery_steps') or []
        is_evacuation = bool(data.get('evacuation_delivery'))
        if is_evacuation:
            what = ('Ждёт записи статуса или отчёта' if 'report' in delivery_steps
                    else 'Ждёт записи в журнал Транзита')
        else:
            what = {'status_update':'Ждёт записи статуса', 'assign':'Ждёт записи назначения'}.get(task.get('type'), report_label(task))
        rows.append({
            'in_queue': True, 'source': task.get('source',''),
            'kind': 'Эвакуация' if is_evacuation else 'Заявка',
            'master': data.get('master') or '',
            'uid': task.get('uid') or '',
            'what': what,
            'note': task.get('delivery_error') or data.get('parts') or data.get('reason') or data.get('detail') or '',
            'bikes': [
                ' / '.join(str(data[key].get(field) or '—') for field in ('serial', 'gos', 'iot'))
                for key in ('old_data', 'new_data') if data.get('evacuation_delivery')
            ],
        })
    for row in pending_shift_items():
        item = row.get('item') or {}
        where = []
        if row.get('sheet'):
            where.append('ежедневный отчёт')
        if row.get('debrief'):
            where.append('дебриф')
        rows.append({
            'kind': 'Смена',
            'master': item.get('master') or '',
            'uid': item.get('date_ru') or item.get('date') or '',
            'what': ', '.join(where) or 'отчёт смены',
            'note': row.get('error') or item.get('status_label') or '',
        })
    for item in load_ops():
        if not item.get('pending_google'):
            continue
        rows.append({
            'kind': item['operation'],
            'master': item.get('master') or '',
            'uid': item.get('id') or '',
            'what': 'Нужна сверка записи: ' + ', '.join(item['pending_google']),
            'note': f"ДС {item.get('darks') or '—'} · Вело {item.get('bikes', '—')} · АКБ {item.get('akb', '—')}",
            'manual_google_review': True,
        })
    for kind, title in [('admin-ticket', 'Задача администратора'), ('transit','Перевозка'), ('document-log','Документ'), ('notification', 'Уведомление куратору'), ('iot', 'Замена IoT'), ('repair-conflict', 'Расхождение ремонта')]:
        for key, body, error in operation_journal.pending(kind, due=False):
            rows.append({'kind': title, 'master': body.get('master', ''), 'uid': body.get('uid') or body.get('frame_number', ''),
                         'what': error or 'Ожидает проверки', 'conflict_id':key if kind == 'repair-conflict' else '',
                         'note': body.get('text') or str(body.get('fields') or body.get('body') or body)})
    return rows, queue_data.get('last_error') or '', queue_data.get('last_error_at') or ''

@app.get('/admin/pending/evidence')
@login_required
def pending_evidence():
    if session.get('role') != 'admin':
        abort(403)
    uid = request.args.get('uid', '').strip()
    if not uid or len(uid) > 128:
        abort(400)
    try:
        ticket = live_ticket_rows({uid})
        response = get_sheet_client().values_batch_get(
            ["'Отчет мастера'!C:C", "'Эвакуация Транзит'!A:L"])['valueRanges']
        reports, transit = [part['values'] for part in response]
        if reports[0][0] != 'ID заявки' or transit[0][2] != 'ID заявки':
            raise ValueError
        hits = [i for i, r in enumerate(reports, 1) if r and str(r[0]).strip() == uid]
        moves = [(i, r) for i, r in enumerate(transit, 1) if len(r)>2 and str(r[2]).strip()==uid]
        details = []
        if moves:
            fleet = get_gspread_client().open_by_key(IOT_VEHICLES_SHEET_ID).values_get(
                "'Учет вело ВВ'!A:E")['values']
            if not fleet:
                raise ValueError
            for i,r in moves:
                details.append(f'Транзит · строка {i} · {r[0]} · ДС {_sheet_cell(r,4)}')
                for label,col in [('Забрали',5),('Отдали',8)]:
                    frame = str(_sheet_cell(r,col)).strip()
                    matches = [(j,b) for j,b in enumerate(fleet,1)
                               if frame and b and str(b[0]).strip().casefold()==frame.casefold()]
                    if len(matches)!=1:
                        details.append(f'{label} · {frame} · проверь раму, совпадений {len(matches)}')
                        continue
                    j,b = matches[0]
                    details.append(f'{label} · {frame} · ВВ аренда, строка {j} · сейчас {_sheet_cell(b,4) or "место неизвестно"} · гос {_sheet_cell(b,1) or "—"} · IoT {_sheet_cell(b,2) or "—"}')
        source = 'не найден' if uid not in ticket else 'повторяется' if not ticket[uid] else 'найден'
        return jsonify(lines=[f'ID в заявках · {source}', f'Отчётов мастера по ID · {len(hits)}',
                              f'Записей Транзита · {len(moves)}', *details,
                              'Проверка только для чтения. Перемещение само по себе не подтверждает запись отчёта.']), 200, {'Cache-Control':'no-store'}
    except Exception:
        return jsonify(error='Не удалось сверить все источники. Повтори проверку позже.'),503


@app.route('/admin/pending', methods=['GET', 'POST'])
@login_required
def admin_pending():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    notice = ''
    error = ''
    if request.method == 'POST':
        if request.form.get('reviewed_result'):
            if not secrets.compare_digest(csrf_token().encode(), request.form.get('csrf', '').encode()):
                abort(403)
            key = request.form['reviewed_result']
            original, state = operation_journal.get('repair-conflict', key)
            if original and state != 'done':
                operation_journal.register('conflict-review',key,{'by':session.get('master_login'),'at':get_msk_now().isoformat()})
                operation_journal.mark('repair-conflict',key,'done')
            return redirect(url_for('admin_pending'), code=303)
        if request.form.get('confirmed_uid'):
            if not secrets.compare_digest(csrf_token().encode(), request.form.get('csrf', '').encode()):
                abort(403)
            uid = request.form['confirmed_uid']
            with _ops_lock:
                items = load_ops()
                for item in items:
                    if str(item.get('id')) == uid and item.get('pending_google'):
                        item['google_review'] = {'sheets': item.pop('pending_google'),
                                                 'at': get_msk_now().isoformat(),
                                                 'by': session.get('master_login')}
                save_ops(items)
            flash('Сверка записи в Google отмечена.')
            return redirect(url_for('admin_pending'), code=303)
        try:
            try:
                flush_queue()
            finally:
                retry_pending_deliveries()
            notice = 'Оставшиеся операции показаны ниже. Сайт продолжит отправку автоматически.'
        except Exception as exc:
            error = 'Google не принял: ' + str(exc)[:240]
    rows, last_error, last_at = pending_delivery_rows()
    queue_only=request.args.get('queue')=='1'
    rows=[r for r in rows if r.get('in_queue')] if queue_only else [r for r in rows if r['kind']!='Уведомление куратору']
    if queue_only and rows:
        try:
            found=live_ticket_rows({r['uid'] for r in rows})
            for r in rows:
                uid=r['uid']
                r['reason']=('ID отсутствует в исходных листах' if uid not in found else 'ID повторяется в таблице' if not found[uid] else 'Изменился лист заявки' if found[uid][0]!=r['source'] else 'Проверяется запись')
        except Exception:
            error='Не удалось проверить исходные листы'
    if not error and last_error and rows:
        error = last_error
    duplicates = (read_cache('ticket_conflicts.json') or {}).get('conflicts', {})
    duplicates = sorted(duplicates.items(), key=lambda item: all(row['status'] == 'done' for row in item[1]))
    return render_template('admin_pending.html', rows=rows, notice=notice, error=error, last_at=last_at,
                           duplicates=[] if queue_only else duplicates, queue_only=queue_only, csrf=csrf_token())


@app.post('/admin/pending/evacuation')
@login_required
def correct_pending_evacuation():
    if session.get('role') != 'admin':
        abort(403)
    return redirect(url_for('admin_replacements'), code=303)


def split_part_names(text):
    raw = str(text or '').strip()
    if not raw or raw.lower() in ('нет', '-', '—'):
        return []
    names = []
    for chunk in re.split(r'[,;\n]+', raw):
        name = re.sub(r'\s*[xх×]\s*\d+\s*$', '', chunk.strip(), flags=re.I).strip()
        if name and name.lower() not in ('нет', '-', '—'):
            names.append(name)
    return names

def report_event_time(value):
    text = str(value or '')[:19]
    for pattern in ('%Y-%m-%d %H:%M:%S', '%d.%m.%Y %H:%M:%S', '%d.%m.%Y %H:%M'):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None

def suspicious_events():
    cached = read_cache('suspicious_cache_v3.json') or {}
    if isinstance(cached, dict) and cached.get('ts') and time.time() - float(cached.get('ts') or 0) < 600 and cached.get('rows'):
        return cached.get('rows') or []
    rows = []
    try:
        sheet_rows = get_sheet_client().worksheet('Отчет мастера').get_all_values()
        for row in sheet_rows[1:]:
            if len(row) < 4:
                continue
            rows.append({
                'time': row[0],
                'master': row[1] if len(row) > 1 else '',
                'uid': row[2] if len(row) > 2 else '',
                'gos': row[3] if len(row) > 3 else '',
                'desc': row[4] if len(row) > 4 else '',
                'status': row[7] if len(row) > 7 else '',
                'parts': row[8] if len(row) > 8 else '',
                'comment': row[9] if len(row) > 9 else '',
            })
    except Exception as exc:
        logger.warning(f'Подозрительные читаю из истории, таблица не открылась: {exc}')
        for row in work_history_items():
            rows.append({
                'time': row.get('timestamp') or '',
                'master': row.get('master') or '',
                'uid': row.get('uid') or '',
                'gos': row.get('gos') or '',
                'desc': row.get('desc') or '',
                'status': row.get('label') or '',
                'parts': row.get('detail') or '',
                'comment': row.get('detail') or '',
            })
    write_cache('suspicious_cache_v3.json', {'ts': time.time(), 'rows': rows[-8000:]})
    return rows[-8000:]

def catalog_part_name(text):
    folded = clean_name(text)
    if not folded:
        return ''
    for name in PARTS_SET:
        if clean_name(name) == folded:
            return name
    return ''

def visit_parts(text):
    found = []
    for chunk in split_part_names(text):
        name = catalog_part_name(chunk)
        if name and name not in found:
            found.append(name)
    return found

def is_evacuation_report(row):
    status = str(row.get('status') or '').lower()
    parts = str(row.get('parts') or '').strip().lower()
    comment = str(row.get('comment') or '').lower()
    if 'эвак' in status or 'эвак' in comment or 'эвак' in parts:
        return True
    return parts in ('заменен', 'заменено', 'заменен при эвакуации')

def evacuation_reason_text(row):
    comment = str(row.get('comment') or '').strip()
    parts = str(row.get('parts') or '').strip()
    if comment and comment not in ('-', '—'):
        return comment
    if parts and parts.lower() not in ('заменен', 'заменено', '-', '—'):
        return parts
    desc = str(row.get('desc') or '').strip()
    return desc or 'Причина не записана'

def suspicious_flags():
    part_events = {}
    evac_events = {}
    cutoff = get_msk_now().replace(tzinfo=None) - timedelta(days=37)
    fresh = get_msk_now().replace(tzinfo=None) - timedelta(days=30)
    seen_deliveries = set()
    duplicates = {str(uid) for uid in duplicate_marks()}
    for row in suspicious_events():
        stamp = report_event_time(row.get('time'))
        gos_key = normalize_gos(row.get('gos'))
        if not stamp or not gos_key or stamp < cutoff:
            continue
        uid = str(row.get('uid') or '')
        if uid and uid in duplicates:
            continue
        evacuation = is_evacuation_report(row)
        parts = visit_parts(row.get('parts'))
        event_key = (uid, gos_key, evacuation, tuple(sorted(parts)))
        if uid and event_key in seen_deliveries:
            continue
        if uid:
            seen_deliveries.add(event_key)
        if evacuation:
            evac_events.setdefault(gos_key, []).append({
                'time': stamp,
                'master': row.get('master') or '',
                'gos': row.get('gos') or gos_key,
                'reason': evacuation_reason_text(row),
                'uid': uid,
            })
        for part in parts:
            part_events.setdefault((gos_key, part), []).append({
                'time': stamp,
                'master': row.get('master') or '',
                'gos': row.get('gos') or gos_key,
                'uid': row.get('uid') or '',
                'desc': row.get('desc') or '',
            })
    repeats = []
    for (gos_key, part), events in part_events.items():
        events.sort(key=lambda item: item['time'])
        unique = []
        for event in events:
            if unique and unique[-1]['time'] == event['time'] and unique[-1]['master'] == event['master'] and unique[-1].get('uid') == event.get('uid'):
                continue
            unique.append(event)
        chain = []
        for event in unique:
            if chain and event['time'] - chain[-1]['time'] > timedelta(days=7):
                if len(chain) >= 2 and chain[-1]['time'] >= fresh:
                    repeats.append(part_repeat_card(part, chain))
                chain = []
            chain.append(event)
        if len(chain) >= 2 and chain[-1]['time'] >= fresh:
            repeats.append(part_repeat_card(part, chain))
    evacuations = []
    for events in evac_events.values():
        events.sort(key=lambda item: item['time'])
        by_day = {}
        for event in events:
            key = event['uid'] or event['time'].date()
            previous = by_day.get(key)
            if previous is None or len(event['reason']) > len(previous['reason']):
                by_day[key] = event
        unique = sorted(by_day.values(), key=lambda event: event['time'])
        chain = []
        for event in unique:
            if chain and event['time'] - chain[-1]['time'] > timedelta(days=7):
                if len(chain) >= 2 and chain[-1]['time'] >= fresh:
                    evacuations.append(evac_repeat_card(chain))
                chain = []
            chain.append(event)
        if len(chain) >= 2 and chain[-1]['time'] >= fresh:
            evacuations.append(evac_repeat_card(chain))
    repeats.sort(key=lambda item: item['sort'], reverse=True)
    evacuations.sort(key=lambda item: item['sort'], reverse=True)
    return {'repeats': repeats[:40], 'evacuations': evacuations[:40]}

def part_repeat_card(part, chain):
    bits = []
    visits = []
    for item in chain:
        bits.append(f"{item['time'].strftime('%d.%m')} {item['master'] or 'мастер не указан'}")
        visits.append({
            'when': item['time'].strftime('%d.%m'),
            'master': item['master'] or 'мастер не указан',
            'uid': item.get('uid') or '',
            'desc': item.get('desc') or '',
        })
    times = 'раза' if 2 <= len(chain) <= 4 else 'раз'
    return {
        'gos': chain[0]['gos'],
        'part': part,
        'count': len(chain),
        'visits': visits,
        'when': bits[0].split()[0] + ' – ' + bits[-1].split()[0],
        'text': f'{chain[0]["gos"]}: {part} ставили {len(chain)} {times}, ' + ' и '.join(bits),
        'sort': chain[-1]['time'].strftime('%Y-%m-%d %H:%M:%S'),
    }

def evac_repeat_card(chain):
    steps = []
    for index, item in enumerate(chain, start=1):
        steps.append({
            'n': index,
            'when': item['time'].strftime('%d.%m.%Y'),
            'master': item['master'] or 'мастер не указан',
            'reason': item['reason'],
        })
    return {
        'gos': chain[0]['gos'],
        'count': len(chain),
        'steps': steps,
        'sort': chain[-1]['time'].strftime('%Y-%m-%d %H:%M:%S'),
    }

@app.route('/admin/suspicious')
@login_required
def admin_suspicious():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    pack = suspicious_flags()
    return render_template('admin_suspicious.html', repeats=pack['repeats'], evacuations=pack['evacuations'], now=get_msk_now().strftime('%d.%m.%Y %H:%M'))

@app.route('/admin/stats')
@login_required
def admin_stats():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    start, end = stats_period(request.args)
    bundle = stats_bundle(start=start, end=end)
    reports = sorted(bundle['reports'], key=lambda row: (row.get('date') or '', row.get('master') or ''), reverse=True)
    expenses = [row for row in reports if (row.get('expenses') or '').strip()]
    return render_template(
        'admin_stats.html',
        people=bundle['people'],
        overall=bundle['overall_hours'],
        reports=reports[:80],
        expenses=expenses[:80],
        ratings=bundle['ratings'][:40],
        archive=bundle['archive'],
        team_closing=bundle['team_closing'],
        now=get_msk_now().strftime('%d.%m.%Y %H:%M'),
        start=start.isoformat(),
        end=end.isoformat(),
    )


def stats_period(args):
    today = get_msk_now().date()
    days = 7 if args.get('period') == '7' else 30

    def day(key, fallback):
        try:
            return datetime.strptime(args.get(key, ''), '%Y-%m-%d').date()
        except ValueError:
            return fallback

    end = day('end', today)
    return sorted((day('start', end - timedelta(days=days - 1)), end))

_roster_rows = {}
_roster_activity = {}
_roster_reports = {}
_roster_book = None
_roster_cache_lock = threading.Lock()


def cached_schedule_data(cache, key, ttl, load):
    stamp, saved = cache.get(key, (0, None))
    if stamp and time.monotonic() - stamp < ttl:
        return saved, True
    try:
        data = load()
    except Exception as exc:
        logger.warning('График смен (%s): %s', key, type(exc).__name__)
        return saved, False
    with _roster_cache_lock:
        cache[key] = (time.monotonic(), data)
        if len(cache) > 12:
            del cache[min(cache, key=lambda item: cache[item][0])]
    return data, True


def schedule_roster(title):
    global _roster_book
    if _roster_book is None:
        _roster_book = get_gspread_client().open_by_key('1HiUNr3UgILMCWaiqDIzoFyU7zYAXoUh90OIwpRPMwIc')
    return shift_editor.snapshot(_roster_book,title)


def payroll_source(month):
    from payroll import expenses
    users = active_accounts()
    roster = schedule_roster(schedule_month_title(month))
    reports = get_sheet_client().values_get("'Ежедневный отчет'!A2:D").get('values', [])
    _, people = field_calendar(roster, (tuple(_sheet_cell(r,i) for i in range(4)) for r in reports),
                               shift_report_items(), month, get_msk_now().date(), accounts=users)
    sheet = get_gspread_client().open_by_key(DEBRIEF_BOOK_ID).get_worksheet_by_id(1490061717)
    records, unknown = expenses(sheet.get('A:P'), month, users)
    return people, records, unknown


app.config['PAYROLL_SOURCE'] = payroll_source


def shop_shifts():
    today=get_msk_now().date()
    month=today.replace(day=1)
    title=schedule_month_title(month)
    rows,_=cached_schedule_data(_roster_rows,title,180,lambda:schedule_roster(title))
    _,people=field_calendar(rows or [],[],[],month,today,accounts=active_accounts())
    return {p['key']:sum((d['mark']=='Ц' if p['field'] else d['working']) and d['day']<=today for d in p['days']) for p in people if not p['field'] or any(d['mark']=='Ц' for d in p['days'])}


app.config['SHOP_SHIFTS']=shop_shifts


def schedule_date():
    today = get_msk_now().date()
    try:
        selected = datetime.strptime(request.args.get('day', ''), '%Y-%m-%d').date()
    except ValueError:
        selected = today
    return today, selected if 2000 <= selected.year <= 2099 else today


@app.get('/admin/field-schedule')
@login_required
def admin_field_schedule():
    if session.get('role') != 'admin':
        abort(403)
    today, selected = schedule_date()
    team = request.args.get('team', 'all')
    if team not in ('field', 'shop', 'all'):
        team = 'all'
    embedded = request.args.get('embed') == '1'
    month = selected.replace(day=1)
    previous = (month - timedelta(days=1)).replace(day=1)
    following = (month + timedelta(days=32)).replace(day=1)
    title = schedule_month_title(month)
    rows, fresh = cached_schedule_data(_roster_rows, title, 180, lambda: schedule_roster(title))
    warning = '' if fresh else 'Показан последний загруженный график. Google Таблицы сейчас недоступны.'
    try:
        dates, people = field_calendar(rows or [], [], shift_report_items(), month, today, accounts=active_accounts())
        if not people:
            warning = 'В листе не найдены сотрудники выбранной команды.'
    except Exception as exc:
        logger.warning('Расписание выездной команды: %s', type(exc).__name__)
        warning = f'Не удалось открыть расписание «{title}». Проверьте, что лист существует и доступен.'
        dates, people = [], []
    return render_template('admin_field_schedule.html', title=title, selected=selected, today=today,
                           previous=previous, following=following, dates=dates, people=people,
                           warning=warning, team=team, embedded=embedded, edit_csrf=csrf_token(), editable=fresh)


@app.get('/api/admin/field-schedule/reports')
@login_required
def field_schedule_reports():
    if session.get('role') != 'admin':
        abort(403)
    _, day = schedule_date()
    rows, fresh = cached_schedule_data(_roster_reports, 'reports', 90, lambda:
        get_sheet_client().values_get("'Ежедневный отчет'!A2:D").get('values', []))
    reports = schedule_reports((tuple(_sheet_cell(row, i) for i in range(4)) for row in rows or []),
                               shift_report_items(), day.replace(day=1), active_accounts())
    return jsonify({'verified': fresh, 'reports': [
        {'person': name, 'day': date.day, 'start': report.get('start'), 'end': report.get('end')}
        for (name, date), report in reports.items()
    ]})


@app.get('/api/admin/field-schedule/activity')
@login_required
def field_schedule_activity():
    if session.get('role') != 'admin':
        abort(403)
    _, day = schedule_date()
    month = day.replace(day=1)
    end = (month + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    data, _ = cached_schedule_data(_roster_activity, month, 45, lambda:
        field_stat_events(month, end, master_name_list()))
    events, archive = data or ([], 'unavailable')
    return jsonify({'partial': archive != 'current', 'activity': [
        {'person': name, 'day': date.day, 'repairs': counts[0], 'replacements': counts[1]}
        for (name, date), counts in schedule_activity(events, month, active_accounts()).items()
    ]})


@app.route('/admin/stats/parts')
@login_required
def admin_parts_usage():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    today = get_msk_now().date()

    def period_day(name, fallback):
        try:
            return datetime.strptime(request.args.get(name, ''), '%Y-%m-%d').date()
        except ValueError:
            return fallback

    start, end = sorted((period_day('start', today.replace(day=1)), period_day('end', today)))
    master = request.args.get('master', '').strip()
    try:
        rows = get_sheet_client().worksheet('Отчет мастера').get_all_values()
        report = part_usage(rows, start, end, master, PARTS_SET, report_event_time)
    except Exception:
        logger.exception('Не удалось прочитать расход запчастей из отчёта мастера')
        return render_template('admin_parts_usage.html', start=start, end=end, master=master,
                               error='Не удалось прочитать «Отчет мастера». Проверьте доступ к листу и его заголовки.'), 503

    if request.args.get('format') == 'csv':
        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        writer.writerow(['Запчасть', 'Потрачено', 'Заявок'])
        for item in report['summary']:
            name = item['name']
            if name.lstrip().startswith(('=', '+', '-', '@')):
                name = "'" + name
            writer.writerow([name, item['qty'], item['count']])
        writer.writerow(['Итого', report['total'], ''])
        return Response('\ufeff' + output.getvalue(), content_type='text/csv; charset=utf-8',
                        headers={'Content-Disposition': f'attachment; filename="parts-{start}_{end}.csv"'})

    return render_template('admin_parts_usage.html', start=start, end=end, master=master, report=report)


@app.route('/master/<name>/stats')
@login_required
def master_stats(name):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    blocked = guard_shift(name)
    if blocked:
        return blocked
    start, end = stats_period(request.args)
    bundle = stats_bundle(start, end)
    person = next((person for person in bundle['people'] if same_master(person['name'], name)), None)
    if person is None:
        person = performance([], [name], start, end, get_msk_now().date(), {}, {})[0][0]
    return render_template('master_stats.html', name=name, person=person, overall=bundle['overall_hours'],
                           start=start, end=end, archive=bundle['archive'], team_closing=bundle['team_closing'])

@app.route('/master/<name>/report')
@login_required
def master_report(name):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    day_text = (request.args.get('day') or '').strip()
    missing = missing_shift_day(name)
    if missing and day_text != missing.isoformat():
        return redirect(url_for('master_report', name=name, day=missing.isoformat()))
    if day_text:
        try:
            day = datetime.strptime(day_text, '%Y-%m-%d').date()
        except ValueError:
            day = get_msk_now().date()
    else:
        day = get_msk_now().date()
    forced = bool(missing and missing.isoformat() == day.isoformat())
    return render_template(
        'master_report.html',
        name=name,
        day=day.isoformat(),
        day_ru=day.strftime('%d.%m.%Y'),
        forced=forced,
        **shift_outcome_counts(name, day.isoformat()),
    )

@app.route('/master/<name>/report', methods=['POST'])
@login_required
def master_report_save(name):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'}), 403
    data = request.json or {}
    day_text = (data.get('date') or '').strip()
    try:
        day = datetime.strptime(day_text, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'success': False, 'error': 'Не понял дату смены'})
    missing = missing_shift_day(name)
    if missing and day != missing:
        return jsonify({'success': False, 'error': 'Сначала закройте отчёт за ' + missing.strftime('%d.%m.%Y')})
    start = (data.get('start') or '').strip()
    end = (data.get('end') or '').strip()
    status = (data.get('status') or '').strip()
    comment = (data.get('comment') or '').strip()
    mileage = (data.get('mileage') or '').strip()
    expenses = (data.get('expenses') or '').strip()
    if not re.fullmatch(r'\d{2}:\d{2}', start) or not re.fullmatch(r'\d{2}:\d{2}', end):
        return jsonify({'success': False, 'error': 'Укажите время начала и конца смены'})
    if status not in SHIFT_STATUSES:
        return jsonify({'success': False, 'error': 'Выберите статус смены'})
    if status != 'done' and not comment:
        return jsonify({'success': False, 'error': 'Напишите комментарий, почему смена закрыта не полностью'})
    if not mileage or mileage.lower() == 'нет':
        mileage = 'Нет'
    item = {
        'date': day.isoformat(),
        'date_ru': day.strftime('%d.%m.%Y'),
        'master': name,
        'start': start,
        'end': end,
        'mileage': mileage,
        'expenses': expenses,
        'status': status,
        'status_label': SHIFT_STATUSES[status],
        'comment': comment,
        **shift_outcome_counts(name, day.isoformat()),
        'saved_at': get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    return finish_shift_report(name, item)

def finish_shift_report(name, item):
    with data_file_lock('shift-delivery'):
        prior = next((r for r in shift_report_items() if r.get('master') == name and r.get('date') == item.get('date')), None)
        if prior:
            if any(prior.get(k) != item.get(k) for k in ('start', 'end', 'status', 'comment', 'mileage', 'expenses')):
                return jsonify(success=False, error='За эту смену уже сохранён отчёт с другими данными.'), 409
            return jsonify(success=True, message='Этот отчёт уже сохранён.', next=url_for('master_overview', name=name))
        remember_pending_shift(item, False, False)
        return deliver_shift_report(name, item)


def deliver_shift_report(name, item):
    save_shift_report_item(item)
    db_ok = False
    try:
        db_ok = db.save_shift_report(item)
    except Exception as exc:
        logger.warning(f'Отчёт в базу: {exc}')
    sheet_error = ''
    sheet_ok = True
    try:
        append_shift_sheet(item)
    except Exception as exc:
        sheet_ok = False
        sheet_error = str(exc)
        logger.warning(f'Отчёт в таблицу: {exc}')
    debrief_ok = True
    debrief_error = ''
    try:
        append_shift_debrief(item)
    except Exception as exc:
        debrief_ok = False
        debrief_error = str(exc)
        logger.warning(f'Отчёт в «Дебрифы мастеров»: {exc}')
    note = ''
    if not sheet_ok and not debrief_ok:
        note = 'Отчёт принят. В таблицы сейчас не записался, копия в базе сайта есть.'
    elif not debrief_ok:
        low = debrief_error.lower()
        if '403' in low or 'permission' in low or 'forbidden' in low or 'доступ' in low:
            note = 'Отчёт принят. Лист «Дебрифы мастеров» не пускает запись. Откройте эту таблицу и дайте редактирование адресу route-cache@telegramsenderbot.iam.gserviceaccount.com'
        else:
            note = 'Отчёт принят. В «Дебрифы мастеров» не записался: ' + debrief_error.replace('\n', ' ')[:180]
    elif not sheet_ok:
        note = 'Отчёт принят. В таблицу Excel сейчас не записался, в «Дебрифы мастеров» строка есть.'
    elif not db_ok:
        note = 'Отчёт принят и записан в таблицу.'
    if not sheet_ok or not debrief_ok:
        remember_pending_shift(item, sheet_ok, debrief_ok, debrief_error or sheet_error)
    else:
        drop_pending_shift(item)
    return jsonify({'success': True, 'message': note or 'Отчёт сохранён', 'next': url_for('master_overview', name=name)})

def pending_shift_items():
    return read_list_file('pending_shifts.json', 'items')['items']


def save_pending_shifts(rows):
    if not write_cache('pending_shifts.json', {'items': rows}):
        raise OSError('Не удалось сохранить очередь отчётов смены')

def remember_pending_shift(item, sheet_ok, debrief_ok, error=''):
    rows = [row for row in pending_shift_items() if not (row.get('item', {}).get('master') == item.get('master') and row.get('item', {}).get('date') == item.get('date'))]
    rows.append({
        'item': item,
        'sheet': not sheet_ok,
        'debrief': not debrief_ok,
        'error': str(error or '')[:300],
        'at': get_msk_now().strftime('%d.%m.%Y %H:%M'),
    })
    save_pending_shifts(rows)

def drop_pending_shift(item):
    rows = [row for row in pending_shift_items() if not (row.get('item', {}).get('master') == item.get('master') and row.get('item', {}).get('date') == item.get('date'))]
    save_pending_shifts(rows)

def retry_pending_shifts():
    with data_file_lock('shift-delivery', blocking=False) as acquired:
        return send_pending_shifts() if acquired else 0


def send_pending_shifts():
    if not pending_shift_items():
        return 0
    left = []
    sent = 0
    for row in pending_shift_items():
        item = row.get('item') or {}
        save_shift_report_item(item)
        need_sheet = bool(row.get('sheet'))
        need_debrief = bool(row.get('debrief'))
        error = ''
        if need_sheet:
            try:
                append_shift_sheet(item)
                need_sheet = False
            except Exception as exc:
                error = str(exc)
        if need_debrief:
            try:
                append_shift_debrief(item)
                need_debrief = False
            except Exception as exc:
                error = str(exc)
        if need_sheet or need_debrief:
            row['sheet'] = need_sheet
            row['debrief'] = need_debrief
            row['error'] = error[:300]
            left.append(row)
        else:
            sent += 1
    save_pending_shifts(left)
    return sent, left

@app.route('/master/<name>')
@login_required
def master_overview(name):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    blocked = guard_shift(name)
    if blocked:
        return blocked
    groups, master_tickets, updated_at = master_groups(name)
    for t in master_tickets:
        t['hours_since'] = ticket_hours(t)
        t['is_today_done'] = t.get('status') == 'done'
    route_url = f'/api/build_route_for_master?master={name}'
    return render_template('master_home.html',
                          name=name,
                          groups=groups,
                          total_tickets=len(master_tickets),
                          route_url=route_url,
                          updated_at=updated_at,
                          now=get_msk_now().strftime('%H:%M:%S'))

@app.route('/api/master/<name>/home')
@login_required
def api_master_home(name):
    if session.get('master_name') != name and session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Доступ запрещён'}), 403
    groups, master_tickets, updated_at = master_groups(name)
    return jsonify({
        'success': True,
        'total': len(master_tickets),
        'updated_at': updated_at,
        'groups': [{
            'darks_number': g['darks_number'],
            'address': g['address'],
            'pending': g['pending'],
            'priority': g.get('priority') or 'normal',
        } for g in groups],
    })

@app.route('/master/<name>/darks/<darks_number>')
@login_required
def master_darks(name, darks_number):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    blocked = guard_shift(name)
    if blocked:
        return blocked
    cache_data = get_master_cache(name)
    if cache_data:
        all_tickets = cache_data.get('tickets', [])
        filtered = [t for t in all_tickets if str(t.get('darks')) == str(darks_number)]
    else:
        tickets = get_tickets_from_sheets()
        filtered = [t for t in tickets if same_master(t.get('master'), name) and str(t.get('darks')) == str(darks_number) and is_active_status(t.get('status'))]
        enrich_tickets(filtered)
        save_master_cache(name, filtered, '')
    completed_swaps = set((read_cache(SWAP_DONE_FILE) or {}).get('uids') or [])
    filtered = [t for t in filtered if str(t.get('uid')) not in completed_swaps]
    enrich_tickets(filtered)
    
    for t in filtered:
        apply_transit_meta(t)
        t['hours_since'] = ticket_hours(t)
    fill_old_bike(filtered)
    for t in filtered:
        if is_evacuation_ticket(t):
            t['evacuation_bike_type'] = evacuation_bike_type(t.get('old_bike_type') or t.get('bike_type'))
    
    if is_transit_master(name):
        gos_counts = {}
        for t in filtered:
            gos = t.get('gos')
            if gos:
                if gos not in gos_counts:
                    gos_counts[gos] = 0
                gos_counts[gos] += 1
        for t in filtered:
            gos = t.get('gos')
            if gos and gos in gos_counts:
                t['duplicate_count'] = gos_counts[gos]
    
    address = filtered[0].get('address', 'Адрес не указан') if filtered else ''
    contact = filtered[0].get('contact', '') if filtered else ''
    return render_template('master_darks.html',
                          name=name,
                          darks_number=darks_number,
                          address=address,
                          contact=contact,
                          tickets=filtered,
                          power_counts={t['uid']: ticket_piece_count(t) for t in filtered if is_power_ticket(t)},
                          priority='high' if load_priorities().get(str(darks_number)) == 'high' else 'normal',
                          now=get_msk_now().strftime('%H:%M:%S'))

@app.route('/master/<name>/text_plan')
@login_required
def master_text_plan(name):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    blocked = guard_shift(name)
    if blocked:
        return blocked
    cache_data = get_master_cache(name)
    if cache_data:
        master_tickets = cache_data.get('tickets', [])
    else:
        tickets = get_tickets_from_sheets()
        master_tickets = [t for t in tickets if t.get('master') == name and is_active_status(t.get('status'))]
    for t in master_tickets:
        t['hours_since'] = ticket_hours(t)
    if is_transit_master(name):
        fill_old_bike(master_tickets)
    pending_count = len([t for t in master_tickets if t.get('status') in ('pending', 'processed', 'fail')])
    todo_count = len([t for t in master_tickets if t.get('status') == 'todo'])
    return render_template('text_plan.html',
                          name=name,
                          tickets=master_tickets,
                          pending_count=pending_count,
                          todo_count=todo_count,
                          plan_bikes=plan_bike_lines(name, master_tickets),
                          plan_akb=plan_power_count(master_tickets, 'Аккумуляторная батарея'),
                          plan_chargers=plan_power_count(master_tickets, 'Зарядное устройство'),
                          now=get_msk_now().strftime('%H:%M:%S'))

def ticket_piece_count(ticket):
    planned = str((ticket or {}).get('plan_qty') or '').strip()
    if re.fullmatch(r'[0-9]{1,6}', planned) and int(planned) > 0:
        return int(planned)
    desc = str((ticket or {}).get('desc') or '')
    explicit = re.findall(r'количество\s*:\s*([0-9]{1,6})\b', desc, re.I)
    if explicit and int(explicit[-1]) > 0:
        return int(explicit[-1])
    match = re.search(r'(?<!\d)([0-9]{1,6})\s*(?:шт\b|акб\b|зарядн\w*\s+устройств\w*)', desc, re.I)
    if match and int(match.group(1)) > 0:
        return int(match.group(1))
    return 1

def plan_power_count(tickets, kind):
    total = 0
    for ticket in tickets or []:
        if not is_active_status(ticket.get('status')):
            continue
        if ticket.get('type') == kind:
            total += ticket_piece_count(ticket)
    return total

def plan_bike_lines(name, tickets):
    if not is_transit_master(name):
        return []
    counts = {}
    seen = set()
    for ticket in tickets or []:
        if not is_active_status(ticket.get('status')) or not is_evacuation_ticket(ticket) or is_power_ticket(ticket):
            continue
        identifier = (act_bike_key(ticket.get('gos')) or ticket.get('old_serial')
                      or ticket.get('iot') or ticket.get('uid'))
        key = (str(ticket.get('darks') or ''), identifier)
        if key in seen:
            continue
        seen.add(key)
        bike = evacuation_bike_type(ticket.get('old_bike_type') or ticket.get('bike_type'))
        company = (ticket.get('supplier') or ticket.get('company') or 'без компании').strip()
        key = (bike, company)
        counts[key] = counts.get(key, 0) + 1
    lines = []
    for (bike, company), qty in sorted(counts.items(), key=lambda item: (-item[1], item[0][0])):
        lines.append(f'{qty} {bike} ({company})')
    return lines


def evacuation_bike_type(value):
    value = clean_name(value)
    if 'красн' in value:
        return 'Красный'
    if any(token in value for token in ('монстр', 'monster', 'аймико', 'джетсон', 'jetson')):
        return 'Монстр'
    return 'Тип не указан'

@app.route('/master/<name>/history')
@login_required
def master_history(name):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    blocked = guard_shift(name)
    if blocked:
        return blocked
    return render_template('master_history.html', name=name, now=get_msk_now().strftime('%H:%M:%S'))

@app.route('/api/master_history/<name>')
@login_required
def api_master_history(name):
    if session.get('master_name') != name and session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    history = read_cache(f"history_{name}.json") or []
    if isinstance(history, dict):
        history = history.get('items') or history.get('history') or []
    if not isinstance(history, list):
        history = []
    return jsonify({'success': True, 'history': history})

@app.route('/api/master/<name>/trunk')
@login_required
def api_master_trunk(name):
    if session.get('master_name') != name and session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    rows, total_qty = trunk_rows(name)
    return jsonify({'success': True, 'parts': rows, 'total_qty': total_qty})

@app.route('/master/<name>/trunk', methods=['GET', 'POST'])
@login_required
def master_trunk(name):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    blocked = guard_shift(name)
    if blocked:
        return blocked
    notice = ''
    error = ''
    parts_now()
    if request.method == 'POST' and request.form.get('action') == 'transfer':
        other = (request.form.get('to') or '').strip()
        part_name = (request.form.get('part') or '').strip()
        token = request.form.get('transfer_id') or ''
        try:
            qty = int(request.form.get('qty') or 0)
        except ValueError:
            qty = 0
        if other not in field_masters() or other == name:
            error = 'Выберите другого мастера'
        elif qty <= 0 or part_name not in PARTS_SET or not re.fullmatch(r'[0-9a-f]{32}', token):
            error = 'Выберите запчасть и количество'
        else:
            with data_file_lock('trunks'), _trunk_lock:
                data = load_trunks()
                receipts = data.get('_transfers') or []
                if token in receipts:
                    return redirect(url_for('master_trunk', name=name, transferred=1))
                sender = data.setdefault(name, {})
                balance = int(sender.get(part_name) or 0)
                if balance < qty:
                    error = f'В багажнике только {balance} шт. «{part_name}»'
                else:
                    receiver = data.setdefault(other, {})
                    sender[part_name] = balance - qty
                    receiver[part_name] = int(receiver.get(part_name) or 0) + qty
                    record_stock_move(data, token + ':out', name, 'Отдал ' + other, part_name, qty, token)
                    record_stock_move(data, token + ':in', other, 'Получил от ' + name, part_name, qty, token)
                    data['_transfers'] = receipts + [token]
                    save_trunks(data)
            if not error:
                drain_trunk_moves()
                return redirect(url_for('master_trunk', name=name, transferred=1))
    elif request.method == 'POST':
        names = request.form.getlist('part')
        qtys = request.form.getlist('qty')
        chosen = set(request.form.getlist('take'))
        source = (request.form.get('source') or '').strip()
        plan = []
        if len(names) != len(qtys):
            error = 'Проверьте количество запчастей'
        for part_name, qty_raw in zip(names, qtys):
            if part_name not in chosen or part_name not in PARTS_SET:
                error = 'Список изменился. Проверьте выбранные запчасти.'
                break
            try:
                qty = int(qty_raw or 0)
            except Exception:
                qty = 0
            if qty <= 0:
                error = 'Количество должно быть больше нуля'
                break
            plan.append((part_name, qty))
        if source not in ('ceh', 'zelenograd'):
            error = 'Выберите склад'
            plan = []
        token = request.form.get('load_id', '')
        if not re.fullmatch(r'[0-9a-f]{32}', token):
            error = 'Обновите страницу для получения номера выдачи.'
        if not plan and not error:
            error = 'Отметьте запчасти и укажите количество'
        if plan and not error:
            with data_file_lock('trunks'), _trunk_lock:
                data = load_trunks()
                counts = {}
                for part_name, qty in plan:
                    counts[part_name] = counts.get(part_name, 0) + qty
                receipt = [name, source, counts]
                receipts = data.setdefault('_loads', {})
                if token in receipts and receipts[token] != receipt:
                    error = 'Эта выдача уже сохранена с другими позициями.'
                elif token not in receipts:
                    stock = warehouse_in(data) if source == 'zelenograd' else {}
                    if source == 'zelenograd':
                        for part_name, qty in counts.items():
                            if int(stock.get(part_name) or 0) < qty:
                                error = f'В Зеленограде недостаточно детали «{part_name}»'
                                break
                    else:
                        issue_workshop_parts(data, name, counts, token)
                    if not error:
                        bag = data.setdefault(name, {})
                        for part_name, qty in counts.items():
                            if source == 'zelenograd':
                                stock[part_name] -= qty
                                data.setdefault('_zel_dirty', {})[part_name] = stock[part_name]
                            bag[part_name] = int(bag.get(part_name) or 0) + qty
                            action = 'Взял со склада Зеленоград' if source == 'zelenograd' else 'Взял'
                            record_stock_move(data, token + ':' + part_name, name, action, part_name, qty, token)
                        receipts[token] = receipt
                        data.setdefault('_load_dates', {})[token] = get_msk_now().strftime('%d.%m.%Y %H:%M')
                        save_trunks(data)
            if not error:
                drain_trunk_moves()
                return redirect(url_for('master_trunk', name=name, loaded=1), code=303)
    data = load_trunks()
    history = []
    frequency = {}
    for key, (owner, warehouse, items) in reversed(data.get('_loads', {}).items()):
        if owner != name:
            continue
        history.append(dict(date=data.get('_load_dates', {}).get(key), warehouse=warehouse, parts=items))
        for part in items:
            frequency[part] = frequency.get(part, 0) + 1
    rows, total_qty = trunk_rows(name)
    rows.sort(key=lambda row: row['name'].casefold())
    frequent = sorted((row['name'] for row in rows if row['name'] in frequency),
                      key=frequency.get, reverse=True)[:5]
    rows.sort(key=lambda row: frequent.index(row['name']) if row['name'] in frequent else len(frequent))
    stock = [row for row in rows if row['qty'] > 0]
    try:
        zel = load_zelenograd()
    except Exception as exc:
        logger.warning('Склад Зеленоград недоступен: %s', type(exc).__name__)
        zel = {}
        error = error or 'Остатки Зеленограда сейчас недоступны.'
    zelenograd = []
    for part_name, price in PARTS:
        qty = int(zel.get(part_name) or 0)
        if qty > 0:
            zelenograd.append({'name': part_name, 'qty': qty})
    return render_template(
        'trunk.html',
        history=history, frequent=frequent, defaults=FIELD_PART_DEFAULT_QUANTITIES,
        saved_loads=[key for key, receipt in data.get('_loads', {}).items() if receipt[0] == name],
        name=name,
        parts=rows,
        stock=stock,
        masters=[master for master in field_masters() if master != name],
        zelenograd=zelenograd,
        total_qty=total_qty,
        error=error,
        notice=notice or ('Багажник пополнен' if request.args.get('loaded') else '') or ('Запчасть передана' if request.args.get('transferred') == '1' else ''),
        transfer_id=secrets.token_hex(16), load_id=secrets.token_hex(16),
        now=get_msk_now().strftime('%H:%M:%S'),
    )

@app.route('/api/trunk_set', methods=['POST'])
@login_required
def api_trunk_set():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    master = (data.get('master') or '').strip()
    part_name = (data.get('part') or '').strip()
    try:
        qty = int(data.get('qty'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Нужно число'})
    if master not in field_masters() or part_name not in PARTS_SET:
        return jsonify({'success': False, 'error': 'Нет такой запчасти'})
    sheet_error = set_trunk_qty(master, part_name, qty)
    return jsonify({'success': True, 'qty': qty, 'warning': sheet_error})

@app.route('/api/zelenograd_set', methods=['POST'])
@login_required
def api_zelenograd_set():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    parts_now()
    data = request.json or {}
    part_name = (data.get('part') or '').strip()
    try:
        qty = int(data.get('qty'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Нужно число'})
    ok, left = set_zelenograd_qty(part_name, qty)
    if not ok:
        return jsonify({'success': False, 'error': 'Нет такой запчасти'})
    warning = ''
    try:
        write_zelenograd_sheet()
    except Exception as exc:
        logger.warning(f'Склад Зеленоград в таблицу не записался: {exc}')
        warning = 'На сайте изменено. В таблицу сейчас не записалось.'
    return jsonify({'success': True, 'qty': left, 'warning': warning})

@app.route('/api/mark_duplicate', methods=['POST'])
@login_required
def api_mark_duplicate():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    uid = str((request.json or {}).get('uid') or '').strip()
    ok, text = return_duplicate_parts(uid)
    if not ok:
        return jsonify({'success': False, 'error': text})
    return jsonify({'success': True, 'text': 'Вернул в багажник: ' + text})

def reconcile_trunk(master, names, expected, actual):
    if master not in field_masters() or not names or not (len(names) == len(expected) == len(actual)):
        return 'Проверьте список запчастей'
    try:
        counts = [(part, int(old), int(new)) for part, old, new in zip(names, expected, actual) if new.strip()]
    except ValueError:
        return 'Фактические остатки должны быть целыми числами'
    if len(set(names)) != len(names) or any(part not in PARTS_SET or new < 0 for part, _, new in counts):
        return 'Проверьте названия и фактические остатки'
    changes = []
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        bag = data.setdefault(master, {})
        for part, expected_qty, new in counts:
            old = int(bag.get(part) or 0)
            if expected_qty == new or old == new:
                continue
            if old != expected_qty:
                return f'Остаток «{part}» изменился. Обновите страницу и повторите сверку.'
            changes.append((part, old, new))
        for part, old, new in changes:
            bag[part] = new
        if changes:
            save_trunks(data)
    for part, old, new in changes:
        queue_part_move(master, f'Сверка: {old} → {new}', part, abs(new - old))
    return ''


@app.route('/admin/trunks', methods=['GET', 'POST'])
@login_required
def admin_trunks():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    notice = ''
    error = ''
    if request.method == 'POST' and request.form.get('action') == 'reconcile':
        parts_now()
        error = reconcile_trunk(request.form.get('master'), request.form.getlist('part'),
                                request.form.getlist('expected'), request.form.getlist('actual'))
        if not error:
            notice = 'Сверка сохранена'
    elif request.method == 'POST':
        master = (request.form.get('master') or '').strip()
        part_name = (request.form.get('part') or '').strip()
        if request.form.get('save') == '1':
            try:
                qty = int(request.form.get('qty_typed'))
            except (TypeError, ValueError):
                qty = None
        else:
            try:
                qty = int(request.form.get('qty'))
            except (TypeError, ValueError):
                qty = None
        if master not in field_masters() or part_name not in PARTS_SET or qty is None:
            error = 'Выберите мастера, запчасть и число'
        else:
            sheet_error = set_trunk_qty(master, part_name, qty)
            notice = f'{master}: {part_name} теперь {qty}'
            if sheet_error:
                error = sheet_error
    masters = []
    for master in field_masters():
        rows, total_qty = trunk_rows(master)
        stock = [row for row in rows if row['qty'] != 0]
        masters.append({'name': master, 'rows': stock, 'total_qty': total_qty})
    today = get_msk_now().date()
    month_start = today.replace(day=1)
    week_start = today - timedelta(days=6)
    def period_day(value, fallback):
        try:
            return datetime.strptime(value or '', '%Y-%m-%d').date()
        except ValueError:
            return fallback
    start = period_day(request.args.get('start'), month_start)
    end = period_day(request.args.get('end'), today)
    if end < start:
        start, end = end, start
    by_master = {name: {} for name in field_masters()}
    total = {}
    for move in parts_log():
        if move.get('action') != 'Поставил':
            continue
        try:
            day = datetime.strptime(str(move.get('time') or '')[:10], '%Y-%m-%d').date()
        except ValueError:
            continue
        if day < start or day > end:
            continue
        part_name = move.get('name') or ''
        qty = int(move.get('qty') or 0)
        bucket = None
        for known in field_masters():
            if same_master(known, move.get('master')):
                bucket = by_master[known]
                break
        if bucket is None:
            continue
        row = bucket.setdefault(part_name, {'name': part_name, 'qty': 0})
        row['qty'] += qty
        total_row = total.setdefault(part_name, {'name': part_name, 'qty': 0})
        total_row['qty'] += qty
    spent_masters = []
    for master in field_masters():
        rows = sorted(by_master[master].values(), key=lambda item: item['qty'], reverse=True)
        spent_masters.append({'name': master, 'rows': rows, 'qty': sum(item['qty'] for item in rows)})
    spent_rows = sorted(total.values(), key=lambda item: item['qty'], reverse=True)
    return render_template(
        'admin_trunks.html',
        masters=masters,
        spent=spent_rows,
        spent_masters=spent_masters,
        start=start.isoformat(),
        end=end.isoformat(),
        week_start=week_start.isoformat(),
        month_start=month_start.isoformat(),
        today=today.isoformat(),
        catalog=[name for name, price in PARTS],
        corrections=[move for move in reversed(parts_log()) if (move.get('action') or '').startswith('Сверка:')][:50],
        notice=notice,
        error=error,
        now=get_msk_now().strftime('%H:%M:%S'),
    )

def set_trunk_qty(master, name, qty):
    parts_now()
    with data_file_lock('trunks'), _trunk_lock:
        data = load_trunks()
        bag = dict(data.get(master) or {})
        old = int(bag.get(name) or 0)
        bag[name] = int(qty)
        data[master] = bag
        save_trunks(data)
    if int(qty) != old:
        queue_part_move(master, 'Правка админа', name, abs(int(qty) - old))
    if int(qty) < 0:
        notify_trunk_minus(master, name, int(qty))
    try:
        write_trunk_sheet(get_sheet_client())
    except Exception as exc:
        logger.warning(f'Багажник в таблицу не записался: {exc}')
        return 'Количество на сайте изменено. В лист «Багажник» сейчас не записалось.'
    return ''

# ============================================================
# API ДЛЯ МАСТЕРОВ
# ============================================================
@app.route('/api/parts_catalog')
@login_required
def api_parts_catalog():
    parts_now()
    return jsonify({'parts': field_writeoff_names(PARTS), 'stock_names': FIELD_PART_STOCK_NAMES,
                    'default_quantities': FIELD_PART_DEFAULT_QUANTITIES})


@app.get('/battery-test')
def battery_nfc_demo():
    return render_template('battery_nfc_demo.html')


@app.route('/admin/zelenograd', methods=['GET', 'POST'])
@login_required
def admin_zelenograd():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    if request.args.get('warehouse') == 'ceh':
        error = ''
        with data_file_lock('trunks'), _trunk_lock:
            data = load_trunks()
            rows = workshop_stock(data)
            pending = data.get('_unmatched_issues', {})
            if request.method == 'POST':
                if not secrets.compare_digest(csrf_token().encode(), request.form.get('csrf', '').encode()):
                    return 'Обновите страницу', 403
                issue_id = request.form.get('issue')
                issue = pending.get(issue_id)
                key = request.form.get('article')
                if issue and any(row['key'] == key and row['qty'] >= issue['qty'] for row in rows):
                    used = data.setdefault('_workshop_issued', {})
                    used[key] = used.get(key, 0) + issue['qty']
                    del pending[issue_id]
                    save_trunks(data)
                    return redirect(url_for('admin_zelenograd', warehouse='ceh'), code=303)
                error = 'Выдача уже учтена или остатка по этому артикулу недостаточно.'
        return render_template('admin_zelenograd.html', warehouse='ceh', rows=rows,
                               pending=pending, csrf=csrf_token(), error=error)
    parts_now()
    notice = ''
    error = ''
    if request.method == 'POST':
        part_name = (request.form.get('part') or '').strip()
        try:
            qty = int(request.form.get('qty') or 0)
        except Exception:
            qty = 0
        if part_name not in PARTS_SET or qty <= 0:
            error = 'Выберите запчасть и количество'
        else:
            change_zelenograd(part_name, qty)
            queue_part_move('Админ', 'Пополнил склад Зеленоград', part_name, qty)
            try:
                write_zelenograd_sheet()
            except Exception as exc:
                logger.warning(f'Склад Зеленоград в таблицу не записался: {exc}')
                error = 'На сайте лежит, в таблицу сейчас не записалось. Повторите позже.'
            else:
                notice = f'На склад Зеленоград: {part_name} × {qty}'
    stock = load_zelenograd()
    rows = [{'name': name, 'qty': int(stock.get(name) or 0), 'price': price} for name, price in PARTS]
    return render_template('admin_zelenograd.html', warehouse='zelenograd', rows=rows, parts=PARTS, notice=notice, error=error)

PURCHASE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'purchase', 'catalog.json')
PURCHASE_CART = os.path.join(CACHE_DIR, 'purchase_cart.json')
PURCHASE_ORDERS = os.path.join(CACHE_DIR, 'purchase_orders.json')
PURCHASE_TITLES = {'yuanhao': 'VIRUS', 'courier': 'JESTON'}
PURCHASE_NOTES = {
    'yuanhao': 'Поставщик VIRUS. В его таблицу ничего не пишется.',
    'courier': 'Поставщик JESTON. В его таблицу ничего не пишется.',
}
SUPPLY_SHEET = 'Поставка запчастей'
SUPPLY_HEADER = ['Номер', 'Дата', 'Поставщик', 'Статус', 'Артикул', 'Название', 'Количество', 'Цена', 'Сумма']
SUPPLY_STATUSES = ('Заказано', 'Пришло', 'Отменён')
PURCHASE_SOURCES = {
    'yuanhao': {
        'url': 'https://docs.google.com/spreadsheets/d/1gEAZNNPVQz2-ulr3dXNdGwNr7KbgQmzaZ4XU0lNBfBk/export?format=csv&gid=95439607',
        'header_at': 2,
        'price_cols': (7, 5, 3),
        'cash_col': 10,
        'stock_col': 8,
        'extra_col': 9,
    },
    'courier': {
        'url': 'https://docs.google.com/spreadsheets/d/1B2MemXla8OYcS_edoBPZ1jZHgRfE1TpWhNEPLS_UFZ0/export?format=csv&gid=2067705846',
        'header_at': 0,
        'price_cols': (6, 5, 4),
        'cash_col': 8,
        'stock_col': 7,
        'extra_col': None,
    },
}

def purchase_money(text):
    raw = str(text or '').replace('\xa0', '').replace(' ', '').replace('₽', '').replace('р.', '')
    raw = raw.replace(',', '.')
    match = re.search(r'\d+(?:\.\d+)?', raw)
    if not match:
        return None
    value = float(match.group())
    return value if value > 0 else None

def purchase_price_text(value):
    if value is None:
        return ''
    if abs(value - round(value)) < 0.05:
        return f'{int(round(value))} ₽'
    return f'{value:.2f}'.replace('.', ',') + ' ₽'

def purchase_stock_kind(text):
    low = str(text or '').lower()
    if 'нет' in low:
        return 'out'
    if 'заканч' in low or 'ожид' in low or 'запрос' in low:
        return 'wait'
    if 'налич' in low:
        return 'ok'
    return ''

def load_purchase_catalog():
    data = _read_json(PURCHASE_FILE, {})
    catalogs = data.get('catalogs') if isinstance(data, dict) else []
    return catalogs if isinstance(catalogs, list) else []

def save_purchase_catalog(catalogs):
    os.makedirs(os.path.dirname(PURCHASE_FILE), exist_ok=True)
    _write_json(PURCHASE_FILE, {'catalogs': catalogs})

def load_purchase_cart():
    data = read_json_if_present(PURCHASE_CART, {})
    if not isinstance(data, dict):
        raise ValueError('Не удалось прочитать корзину')
    return data

def save_purchase_cart(data):
    temporary = PURCHASE_CART + '.tmp'
    _write_json(temporary, data)
    os.replace(temporary, PURCHASE_CART)

def purchase_rows_from_csv(text, source):
    import csv
    import io
    rows = list(csv.reader(io.StringIO(text)))
    items = []
    section = 'Без раздела'
    for index, row in enumerate(rows):
        if index <= source['header_at']:
            continue
        name = re.sub(r'\s+', ' ', (row[0] if row else '').replace('\n', ' ')).strip()
        article = (row[1] if len(row) > 1 else '').strip()
        priced = any(purchase_money(row[i]) for i in source['price_cols'] if i < len(row))
        cash = purchase_money(row[source['cash_col']]) if source['cash_col'] < len(row) else None
        if name and not article and not priced and cash is None:
            section = name
            continue
        if not article:
            continue
        prices = [purchase_money(row[i]) for i in source['price_cols'] if i < len(row)]
        prices = [price for price in prices if price]
        price = cash if cash is not None else (prices[-1] if prices else None)
        stock = (row[source['stock_col']] if source['stock_col'] < len(row) else '').strip()
        extra_col = source.get('extra_col')
        extra = (row[extra_col] if extra_col is not None and extra_col < len(row) else '').strip()
        if extra and extra.lower() not in stock.lower():
            stock = (stock + ', ' + extra).strip(', ')
        items.append({
            'article': article,
            'name': name or article,
            'section': section,
            'price': price,
            'price_text': purchase_price_text(price) or 'цена не указана',
            'cash': cash is not None,
            'stock': stock or 'не указано',
            'stock_kind': purchase_stock_kind(stock or extra),
        })
    return items

def refresh_purchase_catalog():
    catalogs = load_purchase_catalog()
    by_id = {item.get('id'): item for item in catalogs}
    updated = []
    for code, source in PURCHASE_SOURCES.items():
        response = requests.get(source['url'], timeout=40)
        response.raise_for_status()
        response.encoding = 'utf-8'
        fresh = purchase_rows_from_csv(response.text, source)
        old = {row.get('article'): row for row in (by_id.get(code) or {}).get('items') or []}
        for row in fresh:
            previous = old.get(row['article']) or {}
            row['photo'] = previous.get('photo') or ''
        sections = []
        for row in fresh:
            if row['section'] not in sections:
                sections.append(row['section'])
        current = by_id.get(code) or {'id': code, 'title': code, 'note': ''}
        current['title'] = PURCHASE_TITLES.get(code, code)
        current['note'] = PURCHASE_NOTES.get(code, '')
        current['sections'] = sections
        current['items'] = fresh
        updated.append(current)
    save_purchase_catalog(updated)
    return updated

@app.route('/admin/purchase')
@login_required
def admin_purchase():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    return render_template(
        'admin_purchase.html',
        shop_needs=shop_needs(),
        catalogs=load_purchase_catalog(),
        cart=load_purchase_cart(),
        notice=request.args.get('notice') or '',
        error=request.args.get('error') or '',
    )

@app.route('/admin/purchase/ozon', methods=['GET', 'POST'])
@login_required
def admin_purchase_ozon():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    path = get_cache_path('ozon-links.sqlite3')
    error = ''
    if request.method == 'POST':
        if not secrets.compare_digest(csrf_token().encode(), request.form.get('csrf', '').encode()):
            return 'Обновите страницу и повторите действие.', 403
        try:
            if request.form.get('action') == 'preview':
                try:
                    return jsonify(ozon_links.preview(request.form.get('url', '').strip()))
                except (requests.RequestException, ValueError):
                    return jsonify({})
            ozon_links.catalog(path, request.form, session.get('master_name') or 'Админ',
                               get_msk_now().strftime('%d.%m.%Y %H:%M'))
        except ValueError as exc:
            error = str(exc)
        else:
            return redirect(url_for('admin_purchase_ozon', view=request.form.get('view', 'all')), code=303)
    categories, orders = ozon_links.catalog(path)
    products = [item for category in categories for item in category['products']]
    products.sort(key=lambda item: not item['favorite'])
    return render_template('admin_purchase_ozon.html', categories=categories, products=products, orders=orders,
                           count=len(orders) + sum(bool(item['entry']) for item in products),
                           csrf=csrf_token(), error=error), 400 if error else 200


@app.route('/master/<name>/supplies', methods=['GET', 'POST'])
@login_required
def master_supplies(name):
    if session.get('role') != 'master' or session.get('master_name') != name:
        abort(403)
    path = get_cache_path('ozon-links.sqlite3')
    error = ''
    if request.method == 'POST':
        if not secrets.compare_digest(csrf_token().encode(), request.form.get('csrf', '').encode()):
            abort(403)
        try:
            ozon_links.catalog(path, request.form, name, get_msk_now().strftime('%d.%m.%Y %H:%M'), master=True)
        except ValueError as exc:
            error = str(exc)
        else:
            return redirect(url_for('master_supplies', name=name, sent=1), code=303)
    return render_template('master_supplies.html', name=name, error=error, csrf=csrf_token(),
                           token=secrets.token_hex(16), orders=ozon_links.catalog(path, actor=name, master=True))


@app.route('/admin/purchase/refresh', methods=['POST'])
@login_required
def admin_purchase_refresh():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    try:
        refresh_purchase_catalog()
    except Exception as exc:
        logger.warning(f'Каталог закупки не обновился: {exc}')
        return redirect(url_for('admin_purchase', error='Таблица сейчас не открылась. Каталог остался прежним.'))
    return redirect(url_for('admin_purchase', notice='Цены и наличие обновлены. Фото остаются с прошлого каталога.'))

@app.route('/api/purchase_cart', methods=['POST'])
@login_required
def api_purchase_cart():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    code = str(data.get('catalog') or '').strip()
    article = str(data.get('article') or '').strip()
    try:
        qty = int(data.get('qty') or 0)
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Нужно число'})
    if code not in PURCHASE_SOURCES or not article:
        return jsonify({'success': False, 'error': 'Нет такой позиции'})
    with data_file_lock('purchase-cart'):
        cart = load_purchase_cart()
        bag = cart.get(code) if isinstance(cart.get(code), dict) else {}
        if qty <= 0:
            bag.pop(article, None)
        else:
            bag[article] = qty
        cart[code] = bag
        cart.setdefault('_order_keys', {})[code] = secrets.token_hex(16)
        save_purchase_cart(cart)
    return jsonify({'success': True, 'cart': cart})

def load_purchase_orders():
    data = read_json_if_present(PURCHASE_ORDERS, {'orders': []})
    if not isinstance(data, dict) or not isinstance(data.get('orders'), list):
        raise ValueError('Историю закупок не удалось прочитать. Создание заказа остановлено.')
    return data['orders']

app.config['SHOP_ORDERS'] = load_purchase_orders
app.config['SHOP_RETURNS'] = db.workshop_returns

def save_purchase_orders(orders):
    temporary = PURCHASE_ORDERS + '.tmp'
    _write_json(temporary, {'orders': orders})
    with open(PURCHASE_ORDERS + '.pending', 'a', encoding='utf-8'):
        pass
    os.replace(temporary, PURCHASE_ORDERS)


def issue_workshop_parts(data, master, counts, token):
    available = {}
    for row in workshop_stock(data):
        if row['qty'] > 0:
            available.setdefault(row['name'].strip().casefold(), []).append(row)
    issued = data.setdefault('_workshop_issued', {})
    for part, qty in counts.items():
        matches = available.get(part.strip().casefold(), [])
        if len(matches) == 1 and matches[0]['qty'] >= qty:
            row = matches[0]
            row['qty'] -= qty
            issued[row['key']] = issued.get(row['key'], 0) + qty
        else:
            data.setdefault('_unmatched_issues', {})[token + ':' + part] = {
                'master': master, 'part': part, 'qty': qty,
                'date': get_msk_now().strftime('%d.%m.%Y %H:%M'),
            }


def workshop_stock(trunks=None):
    stock = {}
    for order in load_purchase_orders():
        for item in order.get('workshop_receipt') or []:
            key = (order.get('supplier_id'), item['article'])
            entry = stock.setdefault(key, {
                'supplier': order.get('supplier') or '', 'article': item['article'],
                'name': item['name'], 'qty': 0,
            })
            entry['qty'] += item['qty']
    used = (load_trunks() if trunks is None else trunks).get('_workshop_issued', {})
    used = dict(used)
    for move in workshop_consumption():
        if move.get('article_key'):
            key = move['article_key']
            used[key] = used.get(key, 0) + move['qty']
    for (supplier, article), entry in stock.items():
        key = json.dumps([supplier, article], ensure_ascii=False)
        entry['key'] = key
        entry['qty'] -= used.get(key, 0)
    return sorted(stock.values(), key=lambda row: (row['name'].casefold(), row['article']))

def workshop_consumption(pilot=False):
    from shop import shop_file
    path = shop_file(pilot=pilot)
    return read_json_if_present(path, {}).get('uses', [])


def workshop_options(pilot):
    rows = workshop_stock()
    if pilot:
        demo_usage = {}
        for use in workshop_consumption(True):
            key = use.get('article_key')
            demo_usage[key] = demo_usage.get(key, 0) + use['qty']
        for row in rows:
            row['qty'] -= demo_usage.get(row['key'], 0)
    return rows


app.config['WORKSHOP_STOCK'] = workshop_options
app.config['WORKSHOP_STOCK_LOCK'] = lambda: data_file_lock('trunks')


def purchase_catalog_by_id(code):
    for catalog in load_purchase_catalog():
        if catalog.get('id') == code:
            return catalog
    return {'id': code, 'title': PURCHASE_TITLES.get(code, code), 'items': []}

def order_total(order):
    total = 0
    for item in order.get('items') or []:
        price = item.get('price')
        if price is None:
            continue
        total += float(price) * int(item.get('qty') or 0)
    return round(total)

def next_purchase_number(supplier, date_ru, orders):
    prefix = f'{supplier}-{date_ru}-'
    taken = []
    for order in orders:
        number = str(order.get('id') or '')
        if number.startswith(prefix) and number[len(prefix):].isdigit():
            taken.append(int(number[len(prefix):]))
    return prefix + str(max(taken or [0]) + 1)

def purchase_order_text(order):
    lines = []
    for item in order.get('items') or []:
        qty = int(item.get('qty') or 0)
        if qty <= 0:
            continue
        lines.append(f"{item.get('article')} - {qty} шт")
    if not lines:
        return ''
    return 'Добрый день! Планируем заказ:\n\n' + '\n'.join(lines)

def write_supply_sheet(orders):
    book = get_sheet_client()
    try:
        sheet = book.worksheet(SUPPLY_SHEET)
    except gspread.exceptions.WorksheetNotFound:
        sheet = book.add_worksheet(SUPPLY_SHEET, rows=3000, cols=9)
    header = sheet.row_values(1)
    if header[:9] != SUPPLY_HEADER:
        sheet.update(values=[SUPPLY_HEADER], range_name='A1:I1')
    rows = []
    for order in orders:
        for item in order.get('items') or []:
            qty = int(item.get('qty') or 0)
            if qty <= 0:
                continue
            price = item.get('price')
            amount = '' if price is None else round(float(price) * qty)
            rows.append([
                order.get('id') or '',
                order.get('date') or '',
                order.get('supplier') or '',
                order.get('status') or '',
                item.get('article') or '',
                item.get('name') or '',
                qty,
                '' if price is None else price,
                amount,
            ])
    existing = sheet.get('A:I')
    owned = {o['id'] for o in orders}
    positions = {}
    for number, row in enumerate(existing[1:], 2):
        if row and row[0] in owned:
            positions.setdefault(row[0], []).append(number)
    ranges, new = [], []
    for row in rows:
        available = positions.get(row[0])
        if available:
            pos = available.pop(0)
            if list(existing[pos-1]) != [str(v) for v in row]:
                ranges.append({'range': f'A{pos}:I{pos}', 'values': [row]})
        else:
            new.append(row)
    for remaining in positions.values():
        for pos in remaining:
            ranges.append({'range': f'A{pos}:I{pos}', 'values': [[''] * 9]})
    if ranges:
        sheet.batch_update(ranges, value_input_option='RAW')
    if new:
        sheet.append_rows(new, table_range='A:I', value_input_option='RAW', insert_data_option='INSERT_ROWS')


def retry_purchase_sync():
    pending = PURCHASE_ORDERS + '.pending'
    if not os.path.exists(pending):
        return ''
    with data_file_lock('purchase-sync', blocking=False) as acquired:
        if not acquired:
            return 'Google Таблица обновляется в фоне.'
        try:
            if os.stat(pending).st_mtime > time.time():
                return 'Сайт повторит запись в Google Таблицу после паузы.'
        except FileNotFoundError:
            return ''
        try:
            with data_file_lock('purchase-cart'):
                orders = load_purchase_orders()
            write_supply_sheet(orders)
            with data_file_lock('purchase-cart'):
                if load_purchase_orders() == orders:
                    os.remove(pending)
        except Exception as exc:
            logger.warning(f'Поставка в таблицу не записалась: {exc}')
            if is_quota_error(exc):
                retry_at = time.time() + 60
                os.utime(pending, (retry_at, retry_at))
            return 'Заказ сохранён. Сайт повторит запись в Google Таблицу.'
    return ''

def items_for_order(order, payload):
    catalog = {item.get('article'): item for item in purchase_catalog_by_id(order.get('supplier_id')).get('items') or []}
    previous = {item.get('article'): item for item in order.get('items') or []}
    cleaned = []
    seen = set()
    for raw in payload or []:
        article = str((raw or {}).get('article') or '').strip()
        if not article or article in seen:
            continue
        try:
            qty = int((raw or {}).get('qty') or 0)
        except (TypeError, ValueError):
            qty = 0
        if qty <= 0:
            continue
        known = previous.get(article) or catalog.get(article)
        if not known:
            continue
        price = previous.get(article, {}).get('price')
        if price is None:
            price = known.get('price')
        cleaned.append({
            'article': article,
            'name': known.get('name') or article,
            'qty': qty,
            'price': price,
        })
        seen.add(article)
    return cleaned

@app.route('/api/purchase_order', methods=['POST'])
@login_required
def api_purchase_order():
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.json or {}
    code = str(data.get('catalog') or '').strip()
    if code not in PURCHASE_TITLES:
        return jsonify({'success': False, 'error': 'Нет такого поставщика'})
    with data_file_lock('purchase-cart'):
        cart = load_purchase_cart()
        bag = cart.get(code) if isinstance(cart.get(code), dict) else {}
        orders = load_purchase_orders()
        keys = cart.setdefault('_order_keys', {})
        key = keys.get(code)
        attempt = str(data.get('attempt') or '')
        previous = next((o for o in orders if (key and o.get('cart_key') == key) or
                         (attempt and attempt == o.get('attempt') and o.get('supplier_id') == code)), None)
        if previous:
            if key and previous.get('cart_key') == key:
                cart[code] = {}
                keys.pop(code)
                save_purchase_cart(cart)
            return jsonify(success=True, order=previous, text=purchase_order_text(previous), cart=cart)
        if 'expected' in data and data['expected'] != bag:
            return jsonify(success=False, error='Корзина изменилась в другой вкладке. Обновите страницу.'), 409
        if not key:
            key = keys[code] = secrets.token_hex(16)
            save_purchase_cart(cart)
        catalog = {item.get('article'): item for item in purchase_catalog_by_id(code).get('items') or []}
        items = []
        for article, qty in bag.items():
            try:
                count = int(qty or 0)
            except (TypeError, ValueError):
                count = 0
            if count <= 0:
                continue
            found = catalog.get(article) or {}
            items.append({
                'article': article,
                'name': found.get('name') or article,
                'qty': count,
                'price': found.get('price'),
            })
        if not items:
            return jsonify({'success': False, 'error': 'Корзина пустая'})
        now = get_msk_now()
        supplier = PURCHASE_TITLES[code]
        order = {
            'cart_key': key, 'attempt': attempt,
            'id': next_purchase_number(supplier, now.strftime('%d.%m.%Y'), orders),
            'date': now.strftime('%d.%m.%Y'),
            'supplier_id': code,
            'supplier': supplier,
            'status': 'Заказано',
            'items': items, 'ordered_items': items,
        }
        orders.insert(0, order)
        save_purchase_orders(orders)
        cart[code] = {}
        keys.pop(code, None)
        save_purchase_cart(cart)
    warning = retry_purchase_sync()
    return jsonify({
        'success': True,
        'order': order,
        'text': purchase_order_text(order),
        'cart': cart,
        'warning': warning,
    })

@app.route('/admin/purchase/orders')
@login_required
def admin_purchase_orders():
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    orders = []
    for order in load_purchase_orders():
        row = dict(order)
        row['total'] = order_total(order)
        row['count'] = len(order.get('items') or [])
        orders.append(row)
    return render_template(
        'admin_purchase_orders.html',
        orders=orders,
        notice=request.args.get('notice') or '',
        error=request.args.get('error') or '',
    )

@app.route('/admin/purchase/orders/<order_id>')
@login_required
def admin_purchase_order(order_id):
    if session.get('role') != 'admin':
        return redirect(url_for('login_page'))
    order = next((item for item in load_purchase_orders() if item.get('id') == order_id), None)
    if not order:
        return redirect(url_for('admin_purchase_orders', error='Такого заказа нет'))
    catalog = purchase_catalog_by_id(order.get('supplier_id'))
    choices = [{'article': item.get('article'), 'name': item.get('name'), 'price': item.get('price')} for item in catalog.get('items') or []]
    return render_template(
        'admin_purchase_order.html',
        order=order,
        total=order_total(order),
        choices=choices,
        check_required=get_msk_now().date().isoformat()>='2027-01-01',
        statuses=SUPPLY_STATUSES,
        notice=request.args.get('notice') or '',
        error=request.args.get('error') or '',
    )

@app.route('/api/purchase_order/<order_id>', methods=['POST'])
@login_required
def api_purchase_order_update(order_id):
    if session.get('role') != 'admin':
        return jsonify({'success': False, 'error': 'Только для руководителя'}), 403
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Проверьте данные заказа'}), 400
    with data_file_lock('purchase-cart'):
        orders = load_purchase_orders()
        order = next((item for item in orders if item.get('id') == order_id), None)
        if not order:
            return jsonify({'success': False, 'error': 'Такого заказа нет'}), 404
        if data.get('revision') != order.get('revision', 0):
            return jsonify({'success': False, 'error': 'Заказ уже изменился. Обновите страницу.'}), 409
        order.setdefault('ordered_items',order['items'])
        if data.get('action') == 'reopen':
            if order.get('status') != 'Пришло':
                return jsonify({'success': False, 'error': 'Заказ уже открыт для правок'}), 409
            order['status'] = 'Заказано'
        else:
            if order.get('status') == 'Пришло':
                return jsonify({'success': False, 'error': 'Сначала нажмите «Исправить»'}), 409
            status = data.get('status')
            payload = data.get('items')
            if status not in SUPPLY_STATUSES or not isinstance(payload, list) or not all(isinstance(item, dict) for item in payload):
                return jsonify({'success': False, 'error': 'Проверьте статус и позиции заказа'}), 400
            items = items_for_order(order, payload)
            if not items:
                return jsonify({'success': False, 'error': 'Оставьте хотя бы одну позицию'}), 400
            if status == 'Пришло':
                error = workshop_admin.verify(order,items,payload,data,get_msk_now(),session.get('master_login') or session.get('master_name') or 'admin')
                if error:
                    return jsonify(success=False,error=error),400
            order['status'] = status
            order['items'] = items
            if status == 'Пришло':
                order['workshop_receipt'] = items
                order['received_at'] = get_msk_now().isoformat()
            elif status == 'Отменён':
                order.pop('workshop_receipt', None)
        order['revision'] = order.get('revision', 0) + 1
        save_purchase_orders(orders)
    warning = retry_purchase_sync()
    return jsonify({'success': True, 'warning': warning, 'total': order_total(order), 'text': purchase_order_text(order)})

@app.route('/master/<name>/darks/<darks_number>/done/<uid>', methods=['POST'])
@login_required
def master_done(name, darks_number, uid):
    logger.info(f"📝 master_done вызван: name={name}, uid={uid}")
    if session.get('master_name') != name:
        logger.warning(f"❌ Сессия не совпадает: {session.get('master_name')} != {name}")
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    with data_file_lock('repair-close'):
        ticket = find_cached_ticket(uid) or {}
        body = {'uid': uid, 'master': name, 'darks': darks_number, 'fields': request.form.to_dict()}
        key = secure_operation_key(uid + ':' + (request.headers.get('X-Operation-ID') or json.dumps(body, sort_keys=True)))
        stored, state = operation_journal.get('repair', key)
        pending = [row for row in read_queue()['tasks'] if row.get('uid') == uid and row.get('type') == 'done']
        if stored != body and (stored or ticket.get('status') == 'done' or pending):
            operation_journal.register('repair-conflict', secure_operation_key(json.dumps(body,sort_keys=True)), body)
            return jsonify(success=False, needs_review=True, error='Сервер сохранил результат для сверки с ранее принятым ремонтом.'), 409
        if state == 'done':
            return jsonify(success=True)
        if not ticket:
            return jsonify(success=False, error='Заявка временно недоступна.'), 503
        return finish_master_repair(name, darks_number, uid, ticket, key, body)


def finish_master_repair(name, darks_number, uid, ticket, key, body):
    parts_raw = request.form.get('parts_json', '').strip()
    comment = request.form.get('comment', '').strip()
    legacy = request.form.get('parts', '').strip()
    selected = []
    if parts_raw:
        try:
            selected = json.loads(parts_raw)
        except Exception:
            return jsonify({'success': False, 'error': 'Не понял список запчастей'})
        if not isinstance(selected, list):
            selected = []
    if not all(isinstance(item, dict) for item in selected):
        return jsonify(success=False, error='Проверьте список запчастей'), 400
    raw = (legacy or comment or '').strip()
    if not selected and raw.lower() != 'нет' and raw != 'Отказ от эвакуации':
        return jsonify(success=False, error='Укажите запчасти или напишите «нет»'), 400
    operation_journal.register('repair', key, body)
    if raw.lower() == 'нет' and not selected:
        parts = 'нет'
    elif raw == 'Отказ от эвакуации' and not selected:
        parts = raw
    else:
        ok, parts_text = spend_parts(
            name,
            selected,
            uid,
            ticket.get('gos', ''),
            darks_number,
            operation_id=key,
        )
        if not ok:
            return jsonify({'success': False, 'error': parts_text})
        if not parts_text:
            return jsonify({'success': False, 'error': 'Выберите запчасть или напишите «нет»'})
        parts = parts_text
    event = parts
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': 'done', 'operation_id': key,
        'data': {'parts': event, 'detail': event, 'note': event, 'master': name, 'darks_number': darks_number, 'gos': ticket.get('gos', '')}
    })
    update_ticket_in_admin_cache(uid, 'done', event)
    refresh_master_caches_from_admin()
    label = ticket_label(ticket)
    if parts == 'Отказ от эвакуации':
        notify_dark_event(darks_number, f'{label} отказ от эвакуации', uid, 'refuse')
    else:
        notify_dark_event(darks_number, f'✅ {label} заявка выполнена', uid, 'done')
    maybe_ask_rating(darks_number, name)
    operation_journal.mark('repair', key, 'done')
    return jsonify({'success': True})

@app.route('/master/<name>/darks/<darks_number>/fail/<uid>')
@login_required
def master_fail(name, darks_number, uid):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    mark_bike_missing(uid, name)
    maybe_ask_rating(darks_number, name)
    return jsonify({'success': True})

@app.route('/master/<name>/darks/<darks_number>/evacuation/<uid>', methods=['POST'])
@login_required
def master_evacuation(name, darks_number, uid):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    reason = request.form.get('reason', '')
    if not reason.strip():
        return jsonify({'success': False, 'error': 'Не указана причина'})
    ticket = find_cached_ticket(uid) or {}
    if is_supply(ticket):
        return jsonify({'success': False, 'error': 'Для аккумулятора и зарядки эвакуацию ставить нельзя'})
    reason = reason.strip()
    previous = (ticket.get('note') or '').strip()
    line = 'ЭВАКУАЦИЯ: ' + reason
    note = f'{previous}\n{line}'.strip() if previous else line
    update_ticket_in_admin_cache(uid, 'evacuation', note, extra={'evac_reason': reason, 'master': ''})
    remember_master_cleared(uid)
    remove_ticket_from_master_cache(name, uid)
    refresh_master_caches_from_admin()
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': 'evacuation',
        'data': {'reason': reason, 'note': note, 'master': name, 'darks_number': darks_number, 'gos': ticket.get('gos', '')}
    })
    label = ticket_label(find_cached_ticket(uid) or {'gos': request.form.get('gos', '')})
    notify_dark_event(darks_number, f'🔧 {label} нужно эвакуировать: {reason.strip()}', uid, 'evacuation')
    maybe_ask_rating(darks_number, name)
    return jsonify({'success': True})

@app.route('/master/<name>/darks/<darks_number>/taken_no_replace/<uid>', methods=['POST'])
@login_required
def master_taken_no_replace(name, darks_number, uid):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    parts = request.form.get('parts', '')
    if not parts or int(parts) <= 0:
        return jsonify({'success': False, 'error': 'Укажите количество'})
    note = f'ЗАБРАЛИ: {parts} АКБ'
    update_ticket_in_admin_cache(uid, 'todo', note)
    refresh_master_caches_from_admin()
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': 'taken_no_replace',
        'data': {'parts': parts, 'note': note, 'master': name, 'darks_number': darks_number}
    })
    return jsonify({'success': True})

@app.route('/master/<name>/darks/<darks_number>/reset/<uid>')
@login_required
def master_reset(name, darks_number, uid):
    if session.get('master_name') != name:
        return redirect(url_for('login_page'))
    return redirect(url_for('master_darks', name=name, darks_number=darks_number))

@app.route('/master/<name>/darks/<darks_number>/replace_yes/<uid>', methods=['POST'])
@login_required
def master_replace_yes(name, darks_number, uid):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    parts = request.form.get('parts', '')
    if not parts or int(parts) <= 0:
        return jsonify({'success': False, 'error': 'Укажите количество'})
    ticket = find_cached_ticket(uid) or {}
    update_ticket_in_admin_cache(uid, 'done', parts)
    refresh_master_caches_from_admin()
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': 'replace_yes',
        'data': {'parts': parts, 'master': name, 'darks_number': darks_number, 'gos': ticket.get('gos', ''), 'desc': ticket.get('desc', '')}
    })
    kind = (ticket.get('type') or 'Заявка').strip()
    notify_dark_event(darks_number, f'✅ {kind}: отдано {parts}. Заявка выполнена.', uid, 'done')
    maybe_ask_rating(darks_number, name)
    return jsonify({'success': True})

@app.route('/master/<name>/darks/<darks_number>/redo/<uid>', methods=['POST'])
@login_required
def master_redo(name, darks_number, uid):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    reason = (request.form.get('reason') or '').strip()
    if not reason:
        return jsonify({'success': False, 'error': 'Напишите, почему не сделано'})
    ticket = find_cached_ticket(uid) or {}
    if is_supply(ticket):
        return jsonify({'success': False, 'error': 'Для аккумулятора и зарядки эта кнопка не нужна'})
    if ticket.get('status') != 'pending':
        return jsonify({'success': False, 'error': 'Так можно отметить только заявку в работе'})
    previous = (ticket.get('note') or '').strip()
    line = 'Доделать: ' + reason
    note = f'{previous}\n{line}'.strip() if previous else line
    update_ticket_in_admin_cache(uid, 'todo', note, extra={'master': ''})
    remember_master_cleared(uid)
    remove_ticket_from_master_cache(name, uid)
    refresh_master_caches_from_admin()
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': 'redo',
        'data': {
            'reason': reason,
            'note': note,
            'detail': line,
            'master': name,
            'darks_number': darks_number,
            'gos': ticket.get('gos', ''),
            'desc': ticket.get('desc', ''),
        }
    })
    label = ticket_label(ticket)
    notify_dark_event(
        darks_number,
        f'🔵 {label} не сделан: {reason}. Заявка снята с мастера {name}.',
        uid,
        'redo',
    )
    return jsonify({'success': True})

@app.route('/master/<name>/darks/<darks_number>/replace_no/<uid>', methods=['POST'])
@login_required
def master_replace_no(name, darks_number, uid):
    if session.get('master_name') != name:
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    reason = (request.form.get('reason') or '').strip() or 'Куратор не предоставил'
    update_ticket_in_admin_cache(uid, 'todo', reason)
    refresh_master_caches_from_admin()
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': 'replace_no',
        'data': {'reason': reason, 'master': name, 'darks_number': darks_number}
    })
    return jsonify({'success': True})

# ============================================================
# ТРАНЗИТ - ЗАМЕНА ВЕЛОСИПЕДА
# ============================================================
REPLACEMENT_BOOK_ID = "1s_hXPSWueMAo3W1pgLCG0eHhYKoW0uoIZ6CGWFf55VU"
REPLACEMENT_GID = 1296698244
SWAP_DONE_FILE = 'swap_done.json'
def swap_already_done(uid):
    data = read_cache(SWAP_DONE_FILE) or {}
    return str(uid) in (data.get('uids') or [])


def mark_swap_done(uid):
    with data_file_lock('swap-receipt'):
        data = read_cache(SWAP_DONE_FILE) or {}
        done = list(data.get('uids') or [])
        key = str(uid)
        if key in done:
            return
        done.append(key)
        temporary = SWAP_DONE_FILE + '.tmp'
        if not write_cache(temporary, {'uids': done[-2000:]}):
            raise OSError('Не удалось сохранить подтверждение замены')
        os.replace(get_cache_path(temporary), get_cache_path(SWAP_DONE_FILE))


def existing_swap_row(sheet, uid, column):
    if not uid:
        return None
    for index, value in enumerate(sheet.col_values(column), start=1):
        if str(value).strip() == str(uid):
            return index
    return None


def last_swap_row(sheet, columns):
    rows = sheet.get(columns)
    return max((index for index, row in enumerate(rows, start=1)
                if any(str(cell).strip() for cell in row)), default=1)


def queued_at(task):
    data = task.get('data') or {}
    if data.get('accepted_at_iso'):
        return datetime.fromisoformat(data['accepted_at_iso']).astimezone(MSK)
    if data.get('accepted_at'):
        return parse_created_date(data['accepted_at'])
    try:
        return datetime.fromtimestamp(float(task['qid'].split('-', 1)[0]), MSK)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def swap_accepted_at(task):
    return queued_at(task) or get_msk_now()


def swap_sheet():
    return get_gspread_client().open_by_key(REPLACEMENT_BOOK_ID).get_worksheet_by_id(REPLACEMENT_GID)


def swap_sheet_values(old_data, new_data):
    return [bike[field] for bike in (old_data, new_data) for field in ('serial', 'gos', 'iot')]


def verified_swap_values(row, task, bikes, target):
    def identity(fields):
        serial, gos, iot = fields
        return re.sub(r'\s+', '', serial).upper(), act_bike_key(gos), ensure_iot_prefix(normalize_iot(iot))
    if (_sheet_cell(row, 2) != str(task['data']['darks_number'])
            or identity([_sheet_cell(row, index) for index in range(3, 6)]) != identity(swap_sheet_values(*bikes)[:3])
            or identity([_sheet_cell(row, index) for index in range(6, 9)]) != identity(swap_sheet_values(*bikes)[3:])):
        raise ValueError(f'В «Замены вело», строка {target}, уже есть запись с этим ID и другими данными. Сверьте её перед повтором.')
    done = (_sheet_cell(row, 9).casefold() == 'обработано'
            or _sheet_cell(row, 16).casefold() == 'обработано скриптом')
    ready = _sheet_cell(row, 16).casefold() == 'применить' and all(
        _sheet_cell(row, i) == bike['serial'] for i, bike in zip((10, 11), bikes))
    return _sheet_cell(row, 18) == str(task['uid']) and (done or ready)


def swap_write_ranges(task, bikes, target, notes, new_row):
    uid, data = task['uid'], task['data']
    ranges = []
    if new_row:
        ranges.append({'range': f'A{target}:I{target}', 'values': [[
            swap_accepted_at(task).strftime('%d.%m.%Y %H:%M:%S'),
            data.get('address') or '', str(data['darks_number']), *swap_sheet_values(*bikes),
        ]]})
    reason = '\n'.join(filter(None, (data.get('reason'), notes)))
    kind = data.get('kind') or 'Эвакуация'
    ranges.extend([
        {'range': f'K{target}:L{target}', 'values': [[bike['serial'] for bike in bikes]]},
        {'range': f'P{target}:T{target}', 'values': [[reason, 'Применить', data['master'], uid, kind]]},
    ])
    return ranges


def mirror_exported_swap(task, bikes):
    data = task['data']
    db.mirror_replacement({'uid': task['uid'], 'master': data['master'], 'darks': data['darks_number'],
                           'address': data.get('address'), 'kind': data.get('kind') or 'Эвакуация',
                           'old': bikes[0], 'new': bikes[1]})


def write_swap_report(uid, master, darks, address, old_data, new_data, kind, accepted_at=None):
    sheet_client = get_sheet_client()
    try:
        sheet = sheet_client.worksheet('Эвакуация Транзит')
    except gspread.exceptions.WorksheetNotFound:
        sheet = sheet_client.add_worksheet('Эвакуация Транзит', 100, 20)
        headers = ['Отметка времени', 'Мастер', 'ID заявки', 'Адрес даркстора', 'Номер даркстора',
                   'ЗАБРАЛ - Серийный номер', 'ЗАБРАЛ - Гос номер', 'ЗАБРАЛ - Номер айот',
                   'ОТДАЛ - Серийный номер', 'ОТДАЛ - Гос номер', 'ОТДАЛ - Номер айот', 'Тип']
        sheet.update('A1:L1', [headers], value_input_option='RAW')
    if kind == 'Эвакуация' and existing_swap_row(sheet, uid, 3):
        # Existing evacuation reports already carry the request ID in C.
        return
    if sheet.col_count < 20:
        sheet.add_cols(20 - sheet.col_count)
    if existing_swap_row(sheet, uid, 20):
        return
    target = last_swap_row(sheet, 'A:L') + 1
    if target > sheet.row_count:
        sheet.add_rows(target - sheet.row_count)
    bikes = [bike.get(field, '') for bike in (old_data, new_data) for field in ('serial', 'gos', 'iot')]
    now = (accepted_at or get_msk_now()).strftime('%Y-%m-%d %H:%M:%S')
    if kind == 'Эвакуация':
        values = [now, master, uid, address, darks, *bikes, kind]
    else:
        values = [now, address, darks, *bikes]
    end = 'L' if kind == 'Эвакуация' else 'I'
    sheet.batch_update([
        {'range': f'A{target}:{end}{target}', 'values': [values]},
        {'range': f'T{target}', 'values': [[uid]]},
    ], value_input_option='RAW')


@app.route('/master/transit/replace', methods=['POST'])
@login_required
def transit_replace():
    data = request.json or {}
    uid, master, darks = (data.get(key) for key in ('uid', 'master', 'darks_number'))
    if not uid or not master or not darks:
        return jsonify({'success': False, 'error': 'Недостаточно данных'}), 400
    if session.get('master_name') != master:
        return jsonify({'success': False, 'error': 'Доступ запрещён'}), 403
    try:
        with data_file_lock('evacuation-accept'):
            if not swap_already_done(uid):
                ticket = find_cached_ticket(uid) or {}
                close_replacement(uid, master, darks, 'transit_replace', 'Заменен', {
                    'evacuation_delivery': True, 'kind': 'Замена',
                    'address': ticket.get('address') or data.get('address', ''),
                    'old_data': data.get('old_data') or {}, 'new_data': data.get('new_data') or {},
                    'reason': evacuation_reason(ticket or {'desc': 'Замена'}),
                    'date': get_msk_now().strftime('%d.%m.%Y'),
                })
        return jsonify({'success': True, 'message': 'Замена принята'})
    except Exception as exc:
        logger.warning('Замена Транзита не сохранена: %s', type(exc).__name__)
        return jsonify({'success': False, 'error': 'Сервер пока не сохранил замену. Повторите отправку.'}), 503


# ============================================================
# ФУНКЦИИ ДЛЯ ЭВАКУАЦИИ
# ============================================================
def find_bike_in_database(gos_number, darks_number):
    try:
        rows = load_bike_rows(max_age=0)
        
        if len(rows) <= 1:
            return None
        
        gos_clean = re.sub(r'[^0-9A-Za-zА-Яа-я]', '', gos_number).upper() if gos_number else ''
        
        for row in rows[1:]:
            if len(row) >= 7:
                gos = row[1].strip() if len(row) > 1 else ''
                darks = row[4].strip() if len(row) > 4 else ''
                gos_digits = re.sub(r'[^0-9A-Za-zА-Яа-я]', '', gos).upper()
                
                if gos and darks:
                    if (gos == gos_number or (gos_clean and gos_digits == gos_clean)) and darks == darks_number:
                        return {
                            'serial': row[0].strip() if len(row) > 0 else '',
                            'gos': gos,
                            'iot': row[2].strip() if len(row) > 2 else '',
                            'address': row[3].strip() if len(row) > 3 else '',
                            'darks': darks,
                            'bike_type': row[5].strip() if len(row) > 5 else '',
                            'direction': row[6].strip() if len(row) > 6 else ''
                        }
        return None
    except Exception as e:
        logger.error(f"Ошибка поиска велосипеда в БД: {e}")
        return None

@app.route('/api/get_bike_data')
@login_required
def api_get_bike_data():
    try:
        gos = request.args.get('gos', '')
        darks = request.args.get('darks', '')
        
        if not gos:
            return jsonify({'success': False, 'error': 'Не указан госномер'})
        
        bike_data = find_bike_in_database(gos, darks)
        if bike_data:
            return jsonify({'success': True, 'data': bike_data})
        return jsonify({'success': False, 'error': 'Велосипед не найден'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

REPLACEMENT_REVIEW_SOURCE = 'bike-database-v2'
_replacement_inventory_cache = (0, None)


def replacement_plate(value):
    return act_bike_key(value).translate(str.maketrans('ABEKMHOPCTYX', 'АВЕКМНОРСТУХ'))


def replacement_inventory(force=False):
    global _replacement_inventory_cache
    cached_at, cached = _replacement_inventory_cache
    if not force and cached is not None and time.monotonic() - cached_at < 5:
        return cached
    rows=load_bike_rows(max_age=0 if force else 5)
    columns=range(5)
    bikes, frames, modules, plates = {}, {}, {}, {}
    for position, row in enumerate(rows[1:], 2):
        serial, gos, iot, address, dark = (_sheet_cell(row, index) for index in columns)
        iot = ensure_iot_prefix(normalize_iot(iot))
        frame = re.sub(r'\s+', '', serial).upper()
        plate = replacement_plate(gos)
        bikes[position] = {'serial': serial, 'gos': plate, 'iot': iot, 'address': address, 'dark': dark}
        if frame.strip('0'):
            frames.setdefault(frame, []).append(position)
        if iot.removeprefix('25-').strip('0'):
            modules.setdefault(iot, []).append(position)
        if plate.strip('0'):
            plates.setdefault(plate, []).append(position)
    inventory = (bikes, frames, modules, plates)
    _replacement_inventory_cache = (time.monotonic(), inventory)
    return inventory


import sys
import bike_checks
bike_checks.install(sys.modules[__name__])


def replacement_number_comparison(entered, actual):
    entered, actual = (re.sub(r'\s+', '', str(value or '')).upper() for value in (entered, actual))
    if not entered or not actual or not entered.strip('0'):
        return ''
    total = max(len(entered), len(actual))
    different = [str(i + 1) for i in range(total) if entered[i:i + 1] != actual[i:i + 1]]
    units = 'цифр' if entered.isdigit() and actual.isdigit() else 'символов'
    comparison = f'Совпало {total - len(different)} из {total} {units}.'
    if different:
        comparison += f' Отличаются позиции: {", ".join(different)}.'
    return comparison


def check_replacement_bikes(inventory, bikes):
    inventory_bikes, frames, modules, plates = inventory
    issues, suggestions, matches, checked = [], [], [], []
    for label, bike in zip(('Забрали', 'Отдали'), bikes):
        frame = re.sub(r'\s+', '', str(bike.get('serial') or '')).upper()
        iot = ensure_iot_prefix(normalize_iot(bike.get('iot')))
        by_frame = frames.get(frame, [])
        by_module = modules.get(iot, [])
        position = by_module[0] if len(by_module) == 1 else (
            by_frame[0] if not by_module and len(by_frame) == 1 else None)
        actual = inventory_bikes.get(position, {})
        candidate_frame = re.sub(r'\s+', '', actual.get('serial', '')).upper()
        unique_frame = position is not None and frames.get(candidate_frame) == [position]
        unique_iot = position is not None and modules.get(actual['iot']) == [position]
        suggestions.append({**actual, 'match_by': 'iot' if by_module else 'frame',
                            'unique_frame': unique_frame, 'unique_iot': unique_iot} if actual else {})
        matches.append(position)
        checked.append({field: actual.get(field, '') for field in ('serial', 'gos', 'iot')})
        if not by_module:
            issues.append(f'{label}: IoT {bike.get("iot") or "—"} не найден в «База данных вело».')
        elif len(by_module) != 1:
            issues.append(f'{label}: IoT {iot} записан за несколькими велосипедами в «База данных вело».')
        elif not unique_frame:
            issues.append(f'{label}: рама по IoT {iot} отсутствует или записана несколько раз в «База данных вело».')
        elif len(by_frame) != 1 or by_frame != by_module:
            issues.append(f'{label}: введённая рама не совпадает с рамой по IoT {iot} в «База данных вело».')
        supplied_plate = replacement_plate(bike.get('gos'))
        if label == 'Отдали':
            checked[-1]['gos'] = supplied_plate
            owners = [owner for owner in plates.get(supplied_plate, []) if owner not in matches]
            if not supplied_plate.strip('0'):
                issues.append('Отдали: укажите госномер, который будет на выданном велосипеде.')
            elif owners:
                details = ', '.join(
                    f'{inventory_bikes[owner]["serial"] or "рама не указана"} / {inventory_bikes[owner]["iot"] or "IoT не указан"}'
                    for owner in owners)
                issues.append(f'Отдали: госномер {supplied_plate} уже закреплён за другим велосипедом: {details}.')
        elif actual and (not supplied_plate.strip('0') or supplied_plate != actual['gos']):
            issues.append(f'{label}: в «База данных вело» госномер {actual["gos"] or "не указан"}, введено {bike.get("gos") or "—"}.')
    if matches[0] is not None and matches[0] == matches[1]:
        issues.append('«Забрали» и «Отдали» должны быть двумя разными велосипедами.')
    return checked, issues, suggestions


def checked_replacement(task, review, bikes, notes, inventory, darks_number):
    bikes = [{**bike, 'gos': replacement_plate(bike.get('gos'))} for bike in bikes]
    checked, issues, suggestions = check_replacement_bikes(inventory, bikes)
    original = task['data']
    old, new = suggestions
    registered_dark = (old.get('dark') or '').strip()
    if not re.fullmatch(r'[0-9]+', darks_number):
        issues.append('Укажите номер даркстора цифрами.')
    if old and not re.fullmatch(r'[0-9]+', registered_dark):
        issues.append(f'Забрали: в рабочей базе у велосипеда указан «{registered_dark or "—"}», нужен номер даркстора.')
    elif registered_dark and darks_number != registered_dark:
        issues.append(f'Даркстор: в заявке {darks_number or "—"}, в рабочей базе {registered_dark}.')
    if new and clean_name(new.get('dark')) != 'склад':
        issues.append(f'Отдали: в рабочей базе указан «{new.get("dark") or "—"}». Для замены велосипед должен быть на складе.')
    address = old.get('address') or (darks_ref.get(darks_number) or {}).get('address')
    if not address and str(original.get('darks_number') or '').strip() == darks_number:
        address = original.get('address')
    if not issues and not address:
        issues.append(f'В рабочей базе не найден адрес даркстора {darks_number}.')
    result = {
        'source': REPLACEMENT_REVIEW_SOURCE, 'bikes': bikes, 'notes': notes, 'issues': issues,
        'darks_number': darks_number, 'address': address or '', 'suggestions': suggestions,
        'comparison': [replacement_number_comparison(bike.get('serial'), found.get('serial'))
                       for bike, found in zip(bikes, suggestions)],
        'iot_comparison': [replacement_number_comparison(
            ensure_iot_prefix(normalize_iot(bike.get('iot'))).replace('-', ''),
            (found.get('iot') or '').replace('-', '')) for bike, found in zip(bikes, suggestions)],
        'checked': checked if not issues else [],
        'state': 'issues' if issues else 'checked',
    }
    if all(review.get(key) == value for key, value in result.items()):
        return review
    audit = {'actor': session.get('master_login'), 'at': get_msk_now().isoformat(),
             'bikes': bikes, 'darks_number': darks_number, 'notes': notes, 'issues': issues}
    return {**review, **result, 'version': secrets.token_urlsafe(16),
            'history': review.get('history', []) + [audit]}


def replacement_darks_number(task, review):
    return str(review.get('darks_number', task['data'].get('darks_number')) or '').strip()


def replacement_export_task(task, review):
    data = task['data']
    return {**task, 'data': {**data, 'darks_number': replacement_darks_number(task, review),
                             'address': review.get('address') or data.get('address') or ''}}


def replacement_can_send(review):
    return review.get('state') == 'sending' or (
        review.get('state') == 'checked' and review.get('source') == REPLACEMENT_REVIEW_SOURCE)


@app.get('/admin/replacements')
@login_required
def admin_replacements():
    if session.get('role') != 'admin':
        abort(403)
    uid = request.args.get('uid', '')
    sent = request.args.get('sent') == '1'
    archived = request.args.get('archived') == '1' and not sent
    try:
        records = db.replacement_reviews(uid or None, sent=sent, archived=archived)
    except Exception as exc:
        logger.warning('Журнал сверки замен: %s', type(exc).__name__)
        return render_template('admin_replacements.html', records=[], unavailable=True), 503
    if uid and not records:
        abort(404)
    for record in records:
        review = record['review']
        record['selectable'] = not record['sent'] and replacement_can_send(review)
        if not record['sent'] and review.get('source') != REPLACEMENT_REVIEW_SOURCE and review.get('state') not in ('sending', 'archived'):
            record['review'] = {**review, 'state': 'recheck' if review else '', 'suggestions': [], 'comparison': [],
                                'issues': []}
    if not sent and not uid:
        records.sort(key=lambda record: record['review'].get('state') != 'issues')
    waiting = sum(record['review'].get('state') in ('', 'recheck') for record in records)
    problem = sum(record['review'].get('state') == 'issues' for record in records)
    ready = sum(record['review'].get('state') == 'checked' for record in records)
    return render_template('admin_replacements.html', records=records, detail=bool(uid), csrf=csrf_token(), sent=sent,
                           archived=archived,
                           waiting=waiting, problem=problem, ready=ready,
                           sheet_url=f'https://docs.google.com/spreadsheets/d/{REPLACEMENT_BOOK_ID}/edit#gid={REPLACEMENT_GID}')


@app.post('/admin/replacements/batch-check')
@login_required
def batch_check_replacements():
    if session.get('role') != 'admin' or not secrets.compare_digest(
            csrf_token().encode(), request.form.get('csrf', '').encode()):
        abort(403)
    back = url_for('admin_replacements')
    try:
        with data_file_lock('replacement', blocking=False) as acquired:
            if not acquired:
                flash('Другая сверка или отправка ещё выполняется. Повторите через несколько секунд.')
                return redirect(back, code=303)
            records = [record for record in db.replacement_reviews()
                       if record['review'].get('state') != 'sending']
            if not records:
                flash('Замен для массовой сверки сейчас нет.')
                return redirect(back, code=303)
            inventory = replacement_inventory(force=True)
            checks = []
            problem = 0
            for record in records:
                task, review = record['task'], record['review']
                data = task['data']
                bikes = review.get('bikes') or [data.get(key) or {} for key in ('old_data', 'new_data')]
                result = checked_replacement(task, review, bikes, review.get('notes', ''), inventory,
                                             replacement_darks_number(task, review))
                problem += result['state'] == 'issues'
                if result is not review:
                    checks.append((task['uid'], result))
            db.save_replacement_checks(checks)
        flash(f'Проверено {len(records)}. Готово к отправке {len(records) - problem}. С расхождениями {problem}.')
    except ValueError as exc:
        flash(str(exc))
    except Exception as exc:
        logger.warning('Массовая сверка замен: %s', type(exc).__name__)
        flash('Массовую сверку не удалось завершить. Повторите её через несколько секунд.')
    return redirect(back, code=303)


def batch_export_replacements(records):
    sheet = swap_sheet()
    rows = sheet.get(f'A:{chr(64 + min(20, sheet.col_count))}')
    existing = {}
    pending_iot, pending_plates = {}, {}
    next_row = 2
    for number, row in enumerate(rows[1:], 2):
        uid = _sheet_cell(row, 18)
        if uid:
            existing.setdefault(uid, []).append((number, row))
        if uid or any(str(cell).strip() for cell in row[:9]):
            next_row = number + 1
        if _sheet_cell(row, 16).casefold() == 'применить' and _sheet_cell(row, 9).casefold() != 'обработано':
            for column in (5, 8):
                iot = ensure_iot_prefix(normalize_iot(_sheet_cell(row, column)))
                if iot:
                    pending_iot.setdefault(iot, []).append((uid, number))
            plate = replacement_plate(_sheet_cell(row, 7))
            if plate.strip('0'):
                pending_plates.setdefault(plate, []).append((uid, number))

    inventory = None
    writes, changes, confirmed = [], [], []
    sent_fields = {'state': 'sent', 'sent_by': session.get('master_login'),
                   'sent_at': get_msk_now().isoformat()}
    for record in records:
        task, review = record['task'], record['review']
        uid = task['uid']
        bikes = review['checked']
        export_task = replacement_export_task(task, review)
        found = existing.get(uid, [])
        target = None
        try:
            if len(found) > 1:
                raise ValueError(f'В «Замены вело» несколько строк с ID {uid}.')
            if found:
                target, row = found[0]
                if verified_swap_values(row, export_task, bikes, target):
                    confirmed.append((uid, {**review, **sent_fields, 'row': target}))
                    continue
        except ValueError as exc:
            changes.append((uid, {**review, 'state': 'issues', 'issues': [str(exc)]}))
            continue
        if inventory is None:
            inventory = replacement_inventory(force=True)
        current = checked_replacement(task, review, review.get('bikes') or bikes, review.get('notes', ''),
                                      inventory, replacement_darks_number(task, review))
        if current['issues']:
            changes.append((uid, current))
            continue
        export_task = replacement_export_task(task, current)
        writes.append((export_task, current, target))

    # Two pending swaps cannot both use the same physical bike in the same batch.
    by_iot, by_plate = {}, {}
    for task, review, _ in writes:
        for bike in review['checked']:
            by_iot.setdefault(bike['iot'], set()).add(task['uid'])
        by_plate.setdefault(review['checked'][1]['gos'], set()).add(task['uid'])
    ranges, verify = [], []
    blocked = len(changes)
    for task, review, target in writes:
        uid = task['uid']
        plate = review['checked'][1]['gos']
        iot_overlaps = sorted(set().union(*(by_iot[bike['iot']] for bike in review['checked'])) - {uid})
        plate_overlaps = sorted(by_plate[plate] - {uid})
        pending = [entry for bike in review['checked'] for entry in pending_iot.get(bike['iot'], [])]
        pending.extend(pending_plates.get(plate, []))
        pending_rows = sorted({number for other, number in pending if other != uid})
        issues = []
        if iot_overlaps:
            issues.append('Тот же велосипед указан в выбранных заменах: ' + ', '.join(iot_overlaps) + '.')
        if plate_overlaps:
            issues.append(f'Госномер {plate} указан для выдачи в выбранных заменах: ' + ', '.join(plate_overlaps) + '.')
        if pending_rows:
            numbers = ', '.join(str(number) for number in pending_rows)
            issues.append(f'Тот же велосипед или госномер уже ждёт применения в «Замены вело», строки {numbers}.')
        if issues:
            changes.append((uid, {**review, 'state': 'issues', 'issues': issues}))
            blocked += 1
            continue
        new_row = target is None
        if new_row:
            target = next_row
            next_row += 1
        review = {**review, 'state': 'sending'}
        changes.append((uid, review))
        ranges.extend(swap_write_ranges(task, review['checked'], target, review.get('notes', ''), new_row))
        verify.append((task, review, target))

    db.save_replacement_checks(confirmed, sent=True)
    db.save_replacement_checks(changes)
    if not ranges:
        return len(confirmed), blocked, 0
    if sheet.col_count < 20:
        sheet.add_cols(20 - sheet.col_count)
    if not rows or not _sheet_cell(rows[0], 17):
        ranges.append({'range': 'R1:T1', 'values': [['Мастер', 'ID заявки', 'Тип']]})
    last_target = max(target for _, _, target in verify)
    if last_target > sheet.row_count:
        sheet.add_rows(last_target - sheet.row_count)
    sheet.batch_update(ranges, value_input_option='RAW')

    first_target = min(target for _, _, target in verify)
    returned = sheet.get(f'A{first_target}:T{last_target}')
    accepted = []
    for task, review, target in verify:
        index = target - first_target
        try:
            if index < len(returned) and verified_swap_values(returned[index], task, review['checked'], target):
                accepted.append((task['uid'], {**review, **sent_fields, 'row': target}))
                mirror_exported_swap(task, review['checked'])
        except ValueError:
            continue
    db.save_replacement_checks(accepted, sent=True)
    return len(confirmed) + len(accepted), blocked, len(verify) - len(accepted)


@app.post('/admin/replacements/batch-send')
@login_required
def batch_send_replacements():
    if session.get('role') != 'admin' or not secrets.compare_digest(
            csrf_token().encode(), request.form.get('csrf', '').encode()):
        abort(403)
    back = url_for('admin_replacements')
    selected = {tuple(value.rsplit(':', 1)) for value in request.form.getlist('selection')}
    if not selected:
        flash('Отметьте заявки, которые хотите отправить.')
        return redirect(back, code=303)
    try:
        with data_file_lock('replacement', blocking=False) as acquired:
            if not acquired:
                flash('Другая сверка или отправка ещё выполняется. Повторите через несколько секунд.')
                return redirect(back, code=303)
            records = [record for record in reversed(db.replacement_reviews())
                       if replacement_can_send(record['review'])
                       and (record['task']['uid'], record['review'].get('version')) in selected]
            if not records:
                flash('Выбранные заявки изменились. Сверьте их и отметьте снова.')
                return redirect(back, code=303)
            sent, blocked, unconfirmed = batch_export_replacements(records)
        flash(f'Отправлено в «Замены вело»: {sent}. С расхождениями: {blocked}.'
              + (f' Нужно подтвердить отправку: {unconfirmed}.' if unconfirmed else '')
              + (f' Пропущено заявок с изменившимся статусом: {len(selected) - len(records)}.'
                 if len(selected) != len(records) else ''))
    except Exception as exc:
        logger.warning('Массовая отправка замен: %s', type(exc).__name__)
        flash('Google пока не подтвердил массовую отправку. Повторите её: сервер сверит уже записанные строки по ID.')
    return redirect(back, code=303)


@app.post('/admin/replacements/<uid>')
@login_required
def review_replacement(uid):
    if session.get('role') != 'admin' or not secrets.compare_digest(
            csrf_token().encode(), request.form.get('csrf', '').encode()):
        abort(403)
    back = url_for('admin_replacements', uid=uid)
    action = request.form.get('action')
    if action not in ('check', 'send', 'archive'):
        abort(400)
    try:
        with data_file_lock('replacement'):
            records = db.replacement_reviews(uid)
            if not records:
                abort(404)
            record = records[0]
            task, review = record['task'], record['review']
            if record['sent']:
                flash('Эта замена уже отправлена в Google.')
                return redirect(back, code=303)
            if review.get('state') == 'archived':
                flash('Эта замена уже снята со сверки.')
                return redirect(back, code=303)
            if (request.form.get('version') or '') != (review.get('version') or ''):
                flash('Карточку изменили. Проверьте обновлённые данные.')
                return redirect(back, code=303)
            if action == 'archive':
                if review.get('state') == 'sending':
                    flash('Сначала подтвердите результат предыдущей отправки в Google.')
                    return redirect(back, code=303)
                db.save_replacement_review(uid, {**review, 'state': 'archived',
                                                 'archived_at': get_msk_now().isoformat(),
                                                 'archived_by': session.get('master_login')})
                flash('Замена снята со сверки. Отчёт мастера сохранён.')
                return redirect(url_for('admin_replacements'), code=303)
            if action == 'check':
                if review.get('state') == 'sending':
                    flash('Сначала повторите отправку, чтобы проверить, принял ли Google предыдущую запись.')
                    return redirect(back, code=303)
                bikes = [{field: request.form.get(prefix + '_' + field, '').strip()
                          for field in ('serial', 'gos', 'iot')} for prefix in ('old', 'new')]
                notes = request.form.get('notes', '').strip()
                darks_number = request.form.get('darks_number', replacement_darks_number(task, review)).strip()
                if any(len(value) > 80 for bike in bikes for value in bike.values()) or len(notes) > 500 or len(darks_number) > 20:
                    flash('Проверьте длину номеров и комментария.')
                    return redirect(back, code=303)
                retry = review.get('state') == 'issues'
                result = checked_replacement(task, review, bikes, notes, replacement_inventory(force=retry), darks_number)
                if result is not review:
                    db.save_replacement_review(uid, result)
                flash('Найдены расхождения. Исправьте данные и повторите проверку.' if result['issues'] else
                      'Проверка пройдена. Теперь можно отправить замену в Google.')
            elif not replacement_can_send(review) or request.form.get('version') != review.get('version'):
                flash('Откройте актуальную сверку и проверьте данные перед отправкой.')
            else:
                sent, blocked, _ = batch_export_replacements([record])
                if sent:
                    flash('Запись в «Замены вело» подтверждена.')
                elif blocked:
                    flash('Найдены расхождения. Проверьте данные в карточке.')
                else:
                    flash('Google пока не подтвердил запись. Повторите отправку из этой карточки.')
    except ValueError as exc:
        flash(str(exc))
    except Exception as exc:
        if getattr(exc, 'code', None) == 404:
            raise
        logger.warning('Сверка замены %s: %s', uid, type(exc).__name__)
        flash('Операция пока не подтверждена. Если отправляли в Google, повторите отправку из этой карточки.')
    return redirect(back, code=303)


def write_evacuation_to_sheet(task):
    if 'report' in (task.get('delivery_steps') or []):
        return
    data = task['data']
    write_swap_report(task['uid'], data['master'], data['darks_number'], data['address'],
                      data['old_data'], data['new_data'], data.get('kind') or 'Эвакуация',
                      accepted_at=swap_accepted_at(task))
    update_delivery_task(task['qid'], delivery_steps=sorted(set(task.get('delivery_steps', [])) | {'report'}),
                         delivery_error='', delivery_retry_at=0, needs_review=False)


def close_replacement(uid, master, darks, event, note, details=None):
    # Persist the status/report retry before telling the phone the request is closed.
    add_to_queue({
        'uid': uid,
        'source': source_of(uid),
        'type': event,
        'data': {'master': master, 'darks_number': darks, **(details or {})},
    })
    update_ticket_in_admin_cache(uid, 'done', note, '✅ Выполнено')
    remove_ticket_from_master_cache(master, uid)
    mark_swap_done(uid)


@app.route('/master/evacuation/replace', methods=['POST'])
@login_required
def master_evacuation_replace():
    uid = ''
    try:
        data = request.json or {}
        uid = data.get('uid')
        master_name = data.get('master')
        darks_number = data.get('darks_number')
        address = data.get('address', '')
        old_data = data.get('old_data', {})
        new_data = data.get('new_data', {})
        
        if not uid or not master_name or not darks_number:
            return jsonify({'success': False, 'error': 'Недостаточно данных'}), 400
        if session.get('master_name') != master_name:
            return jsonify({'success': False, 'error': 'Доступ запрещён'}), 403
        
        if not old_data.get('serial') or not old_data.get('gos') or not old_data.get('iot'):
            return jsonify({'success': False, 'error': 'Заполните все поля СТАРОГО велосипеда'}), 400
        
        if not new_data.get('serial') or not new_data.get('gos') or not new_data.get('iot'):
            return jsonify({'success': False, 'error': 'Заполните все поля НОВОГО велосипеда'}), 400
        with data_file_lock('evacuation-accept'):
            original = db.evacuation_original(uid)
            if original:
                saved = original.get('data') or {}
                if (not same_master(saved.get('master'), master_name)
                        or str(saved.get('darks_number')) != str(darks_number)
                        or saved.get('old_data') != old_data or saved.get('new_data') != new_data):
                    return jsonify(success=False, needs_review=True,
                                   error='В журнале уже есть другой результат по этой заявке.'), 409
                if swap_already_done(uid):
                    return jsonify(success=True, message='Этот результат уже принят сервером')
            elif swap_already_done(uid):
                return jsonify(success=False, needs_review=True,
                               error='Заявка уже закрыта. Сервер не смог сверить сохранённые номера.'), 409
            ticket = find_cached_ticket(uid) or {}
            queued = any(
                task.get('uid') == uid and (task.get('data') or {}).get('evacuation_delivery')
                for task in read_queue().get('tasks', [])
            )
            if not queued:
                add_to_queue({
                    'uid': uid,
                    'source': ticket.get('source') or source_of(uid),
                    'type': 'evacuation_and_replace',
                    'data': {
                        'evacuation_delivery': True,
                        'master': master_name,
                        'darks_number': darks_number,
                        'address': ticket.get('address') or address,
                        'old_data': old_data,
                        'new_data': new_data,
                        'reason': evacuation_reason(ticket),
                        'date': get_msk_now().strftime('%d.%m.%Y'),
                    },
                })
            update_ticket_in_admin_cache(uid, 'done', 'Заменен при эвакуации', '✅ Выполнено')
            remove_ticket_from_master_cache(master_name, uid)
            mark_swap_done(uid)

        try:
            remember_operation({
                'id': uid,
                'date': get_msk_now().strftime('%d.%m.%Y'),
                'operation': 'Замена',
                'company': '',
                'darks': str(darks_number or ''),
                'bikes': 'забрали ' + (old_data.get('iot') or old_data.get('gos') or '—') + ', отдали ' + (new_data.get('iot') or new_data.get('gos') or '—'),
                'akb': '',
                'doc': '',
                'doc_url': '',
                'remind': False,
                'remind_done': False,
                'seen': False,
                'text': f"Замена. Забрали {old_data.get('gos') or ''}, отдали {new_data.get('gos') or ''}.",
            })
        except Exception as exc:
            logger.warning(f'Уведомление о замене не сохранилось: {exc}')
        
        return jsonify({'success': True, 'message': 'Эвакуация принята в очередь'})

    except Exception as e:
        logger.error('Не принята эвакуация %s: %s', uid, type(e).__name__)
        return jsonify({'success': False, 'error': 'Сервер пока не подтвердил сохранение. Отправка повторится.'}), 503

# ============================================================
# ФУНКЦИИ ДЛЯ ТРАНЗИТА (ОБЪЕДИНЕНИЕ ЗАЯВОК)
# ============================================================
def get_transit_tickets_by_gos(master_name, gos_number):
    try:
        tickets = get_tickets_from_sheets()
        result = []
        for t in tickets:
            if (same_master(t.get('master'), master_name) and t.get('gos') == gos_number and is_active_status(t.get('status'))):
                result.append(t)
        return result
    except Exception as e:
        logger.error(f"Ошибка получения заявок Транзита: {e}")
        return []

def close_all_transit_tickets(uid, master_name, gos_number, parts=''):
    try:
        tickets = get_transit_tickets_by_gos(master_name, gos_number)
        
        if not tickets:
            return 0
        
        closed_count = 0
        
        for t in tickets:
            ticket_uid = t.get('uid')
            if not ticket_uid:
                continue
            
            update_ticket_in_admin_cache(ticket_uid, 'done', parts or 'Заменено Транзитом', '✅ Выполнено')
            # The queued write resolves the current row by ticket ID.
            
            add_to_queue({
                'uid': ticket_uid,
                'source': t.get('source') or 'Заявки',
                'type': 'transit_bulk_close',
                'data': {
                    'master': master_name,
                    'gos': gos_number,
                    'parts': parts,
                    'closed_with': uid
                }
            })
            closed_count += 1
        
        refresh_master_cache(master_name)
        return closed_count
        
    except Exception as e:
        logger.error(f"Ошибка закрытия заявок Транзита: {e}")
        return 0

@app.route('/master/transit/done/<uid>', methods=['POST'])
@login_required
def transit_done(uid):
    try:
        master_name = session.get('master_name')
        if not is_transit_master(master_name):
            return jsonify({'success': False, 'error': 'Только для Транзита'}), 403
        
        parts = request.form.get('parts', '')
        if not parts.strip():
            return jsonify({'success': False, 'error': 'Укажите запчасти'}), 400
        
        tickets = get_tickets_from_sheets()
        target_ticket = None
        for t in tickets:
            if t.get('uid') == uid:
                target_ticket = t
                break
        
        if not target_ticket:
            return jsonify({'success': False, 'error': 'Заявка не найдена'}), 404
        
        gos_number = target_ticket.get('gos')
        if not gos_number:
            return jsonify({'success': False, 'error': 'У заявки нет госномера'}), 400
        
        closed_count = close_all_transit_tickets(uid, master_name, gos_number, parts)
        
        if closed_count == 0:
            return jsonify({'success': False, 'error': 'Не найдено заявок для закрытия'}), 404
        maybe_ask_rating(target_ticket.get('darks'), master_name)
        return jsonify({
            'success': True, 
            'message': f'Закрыто {closed_count} заявок на велосипед {gos_number}',
            'closed_count': closed_count
        })
        
    except Exception as e:
        logger.error(f"Ошибка закрытия заявок Транзита: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

# ============================================================
# IOT-СИСТЕМА (ЗАМЕНА IOT-МОДУЛЕЙ)
# ============================================================

def load_iot_source(force_reload=False):
    """Загружает список IOT из листа 'Все IoT' (кэш в памяти + JSON)"""
    global _iot_source_memory
    
    # Если не force_reload и есть кэш в памяти — вернуть
    if not force_reload and _iot_source_memory is not None:
        return _iot_source_memory
    
    # Если не force_reload и есть JSON — прочитать
    if not force_reload:
        cache = read_cache(IOT_SOURCE_FILE)
        if cache and 'iot_list' in cache:
            _iot_source_memory = cache['iot_list']
            logger.info(f"✅ IOT Source загружен из кэша: {len(_iot_source_memory)} записей")
            return _iot_source_memory
    
    # Иначе — тянем из Google Sheets
    try:
        sheet = get_iot_sheet_by_id(IOT_SOURCE_SHEET_ID, "Все IoT")
        rows = sheet.get_all_values()
        
        iot_data = {}
        if len(rows) > 1:
            for row in rows[1:]:
                if len(row) >= 9:
                    iot = row[0].strip()
                    if not iot:
                        continue
                    status_velo = row[7].strip() if len(row) > 7 else ''
                    status_iot = row[8].strip() if len(row) > 8 else ''
                    replaced_text = row[9].strip() if len(row) > 9 else ''
                    firmware = row[5].strip() if len(row) > 5 else ''
                    iot_data[iot] = {
                        'status_velo': status_velo,
                        'status_iot': status_iot,
                        'replaced_text': replaced_text,
                        'firmware': firmware,
                    }
        
        cache_data = {
            'updated_at': get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
            'iot_list': iot_data
        }
        write_cache(IOT_SOURCE_FILE, cache_data)
        _iot_source_memory = iot_data
        logger.info(f"✅ IOT Source загружен из Google Sheets: {len(iot_data)} записей")
        return iot_data
    except Exception as e:
        logger.error(f"Ошибка загрузки IOT Source: {e}")
        return {}


def iot_needs_work(info):
    """В аренде, столбец J пустой, версия не 3.0.5 / 3.0.6 / 160."""
    if info.get('status_velo') != 'В аренде':
        return False
    if (info.get('replaced_text') or '').strip():
        return False
    version = (info.get('firmware') or '').strip()
    if version in IOT_DONE_VERSIONS:
        return False
    return True


def get_iot_source():
    """Возвращает кэш IOT Source (из памяти)"""
    return load_iot_source(force_reload=False)


def load_iot_vehicles(force_reload=False):
    """Загружает данные велосипедов из листа 'Учет вело ВВ' (кэш в памяти + JSON)"""
    global _iot_vehicles_memory
    
    # Если не force_reload и есть кэш в памяти — вернуть
    if not force_reload and _iot_vehicles_memory is not None:
        return _iot_vehicles_memory
    
    # Если не force_reload и есть JSON — прочитать
    if not force_reload:
        cache = read_cache(IOT_VEHICLES_FILE)
        if cache and 'vehicles' in cache:
            _iot_vehicles_memory = cache['vehicles']
            logger.info(f"✅ IOT Vehicles загружен из кэша: {len(_iot_vehicles_memory)} записей")
            return _iot_vehicles_memory
    
    # Иначе — тянем из Google Sheets
    try:
        sheet = get_iot_sheet_by_id(IOT_VEHICLES_SHEET_ID, "Учет вело ВВ")
        rows = sheet.get_all_values()
        
        vehicles = {}
        if len(rows) > 1:
            for row in rows[1:]:
                if len(row) >= 5:
                    frame_number = row[0].strip()
                    gos = row[1].strip()
                    iot = row[2].strip()
                    address = row[3].strip()
                    darks = row[4].strip()
                    
                    if iot:
                        vehicles[iot] = {
                            'frame_number': frame_number,
                            'gos': gos,
                            'iot': iot,
                            'address': address,
                            'darks': darks
                        }
        
        cache_data = {
            'updated_at': get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
            'vehicles': vehicles
        }
        write_cache(IOT_VEHICLES_FILE, cache_data)
        _iot_vehicles_memory = vehicles
        logger.info(f"✅ IOT Vehicles загружен из Google Sheets: {len(vehicles)} записей")
        return vehicles
    except Exception as e:
        logger.error(f"Ошибка загрузки IOT Vehicles: {e}")
        return {}


def get_iot_vehicles():
    """Возвращает кэш IOT Vehicles (из памяти)"""
    return load_iot_vehicles(force_reload=False)


def reset_iot_memory():
    """Сбрасывает кэш в памяти (при обновлении данных)"""
    global _iot_source_memory, _iot_vehicles_memory, _iot_curators_memory
    _iot_source_memory = None
    _iot_vehicles_memory = None
    _iot_curators_memory = None


def parse_curator_contacts(cell):
    found = []
    for part in re.split(r'[,;\s]+', cell or ''):
        token = part.strip()
        if token.startswith('@') and len(token) > 1 and token not in found:
            found.append(token)
    return found


def load_iot_curator_contacts(force_reload=False):
    """Контакты кураторов из листа Дарксторы, столбец G. Кэш в памяти и в файле."""
    global _iot_curators_memory
    if not force_reload and _iot_curators_memory is not None:
        return _iot_curators_memory
    if not force_reload:
        cache = read_cache(IOT_CURATORS_FILE)
        if cache and isinstance(cache.get('curators'), dict):
            _iot_curators_memory = cache['curators']
            logger.info(f"✅ Контакты кураторов из кэша: {len(_iot_curators_memory)} точек")
            return _iot_curators_memory
    try:
        sheet = get_iot_sheet_by_id(IOT_CURATORS_SHEET_ID, "Дарксторы")
        rows = sheet.get_all_values()
        curators = {}
        for row in rows[1:]:
            number = row[0].strip() if row else ''
            if not number:
                continue
            curators[number] = parse_curator_contacts(row[6] if len(row) > 6 else '')
        write_cache(IOT_CURATORS_FILE, {
            'updated_at': get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
            'curators': curators,
        })
        _iot_curators_memory = curators
        logger.info(f"✅ Контакты кураторов загружены: {len(curators)} точек")
        return curators
    except Exception as e:
        logger.error(f"Ошибка загрузки контактов кураторов: {e}")
        return _iot_curators_memory or {}


def get_iot_curator_contacts():
    return load_iot_curator_contacts(force_reload=False)


def get_iot_bag():
    return read_list_file(IOT_BAG_FILE, 'bag')


def read_list_file(filename, key):
    data = read_json_if_present(get_cache_path(filename), {key: []})
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise ValueError(f'Некорректный файл {filename}')
    return data


def save_iot_bag(bag_data):
    if not write_cache(IOT_BAG_FILE, bag_data):
        raise OSError('Не удалось сохранить остаток IoT')
    return True


def get_iot_history():
    return read_list_file(IOT_HISTORY_FILE, 'history')


def save_iot_history(history_data):
    if not write_cache(IOT_HISTORY_FILE, history_data):
        raise OSError('Не удалось сохранить историю IoT')
    return True


def iot_stock_lock(view):
    @wraps(view)
    def handle(*args, **kwargs):
        with data_file_lock('iot-replacements'):
            return view(*args, **kwargs)
    return handle


def update_iot_source_column_j(old_iot, new_iot):
    """Записывает в столбец J листа 'Все IoT' информацию о замене (в строку СТАРОГО IOT)"""
    try:
        sheet = get_iot_sheet_by_id(IOT_SOURCE_SHEET_ID, "Все IoT")
        rows = sheet.get_all_values()
        
        for idx, row in enumerate(rows, start=1):
            if len(row) > 0 and row[0].strip() == old_iot:
                now = get_msk_now()
                date_str = now.strftime('%d.%m')
                text = f"{date_str} поменяли на прошитый (новый IOT: {new_iot})"
                sheet.update_cell(idx, 10, text)
                logger.info(f"✅ Запись в J для {old_iot}: {text}")
                return True
        
        logger.warning(f"⚠️ IOT {old_iot} не найден в листе 'Все IoT'")
        return False
    except Exception as e:
        logger.error(f"Ошибка записи в столбец J: {e}")
        return False


def write_iot_report(frame_number, new_iot, old_iot='', operation_id=''):
    """Записывает отчёт в лист 'КОРРЕКТИРОВКИ ВЕЛО'"""
    try:
        sheet = get_iot_sheet_by_id(IOT_REPORT_SHEET_ID, "КОРРЕКТИРОВКИ ВЕЛО")
        
        now = get_msk_now()
        date_str = now.strftime('%d.%m')
        
        append_identified_rows(sheet, [[date_str, 'Изменить IOT', frame_number, new_iot, '', 'IOT с прошивкой']], operation_id, 13)
        
        logger.info(f"✅ Отчёт записан: {frame_number} → {new_iot}")
        return True
    except Exception as e:
        logger.error(f"Ошибка записи отчёта IOT: {e}")
        return False


@app.route('/iot')
@login_required
def iot_main():
    """Главная страница IOT-мастера (МГНОВЕННО из кэша)"""
    if session.get('role') != 'iot':
        return redirect(url_for('login_page'))
    
    bag_data = get_iot_bag()
    bag_items = [item.get('iot') for item in bag_data.get('bag', [])]
    
    history_data = get_iot_history()
    today = get_msk_now().strftime('%d.%m')
    replaced_today = 0
    for h in history_data.get('history', []):
        if h.get('date') == today:
            replaced_today += 1
    
    if not bag_items:
        return render_template('iot_empty.html', now=get_msk_now().strftime('%H:%M:%S'))
    
    # Читаем из кэша (мгновенно)
    vehicles_data = get_iot_vehicles()
    source_data = get_iot_source()
    
    darks_groups = {}
    for iot, info in source_data.items():
        if iot_needs_work(info):
            if iot in vehicles_data:
                v = vehicles_data[iot]
                darks = v.get('darks', 'без номера')
                if darks not in darks_groups:
                    darks_groups[darks] = {
                        'darks_number': darks,
                        'address': v.get('address', 'Адрес не указан'),
                        'vehicles_count': 0,
                        'preview': []
                    }
                darks_groups[darks]['vehicles_count'] += 1
                if len(darks_groups[darks]['preview']) < 3:
                    darks_groups[darks]['preview'].append({
                        'gos': v.get('gos', ''),
                        'old_iot': iot
                    })
    
    darks_list = list(darks_groups.values())
    darks_list.sort(key=lambda x: int(x['darks_number']) if x['darks_number'].isdigit() else 999999)
    curators = get_iot_curator_contacts()
    for group in darks_list:
        group['curators'] = curators.get(str(group['darks_number']), [])
    
    return render_template('iot_main.html',
                          bag_items=bag_items,
                          bag_count=len(bag_items),
                          replaced_today=replaced_today,
                          darks_groups=darks_list,
                          now=get_msk_now().strftime('%H:%M:%S'))


@app.route('/iot/darks/<darks_number>')
@login_required
def iot_darks(darks_number):
    """Страница даркстора для IOT-мастера (МГНОВЕННО из кэша)"""
    if session.get('role') != 'iot':
        return redirect(url_for('login_page'))
    
    bag_data = get_iot_bag()
    bag_items = [item.get('iot') for item in bag_data.get('bag', [])]
    
    # Читаем из кэша (мгновенно)
    vehicles_data = get_iot_vehicles()
    source_data = get_iot_source()
    
    vehicles = []
    address = ''
    for iot, info in source_data.items():
        if iot_needs_work(info):
            if iot in vehicles_data:
                v = vehicles_data[iot]
                if v.get('darks') == darks_number:
                    if not address:
                        address = v.get('address', '')
                    vehicles.append({
                        'old_iot': iot,
                        'frame_number': v.get('frame_number', ''),
                        'gos': v.get('gos', ''),
                        'address': v.get('address', ''),
                        'darks': v.get('darks', ''),
                        'firmware': info.get('firmware') or '',
                    })
    
    return render_template('iot_darks.html',
                          darks_number=darks_number,
                          address=address or 'Адрес не указан',
                          vehicles=vehicles,
                          bag_items=bag_items,
                          bag_count=len(bag_items),
                          curators=get_iot_curator_contacts().get(str(darks_number), []),
                          now=get_msk_now().strftime('%H:%M:%S'))


@app.route('/iot/history')
@login_required
def iot_history_page():
    """Страница истории замен"""
    if session.get('role') != 'iot':
        return redirect(url_for('login_page'))
    
    history_data = get_iot_history()
    history = history_data.get('history', [])
    
    history_by_darks = {}
    for h in reversed(history):
        darks = h.get('darks', 'без номера')
        if darks not in history_by_darks:
            history_by_darks[darks] = []
        history_by_darks[darks].append(h)
    
    return render_template('iot_history.html',
                          history_by_darks=history_by_darks,
                          now=get_msk_now().strftime('%H:%M:%S'))


@app.route('/api/iot/load_bag', methods=['POST'])
@login_required
@iot_stock_lock
def api_iot_load_bag():
    """Загружает IOT в багажник БЕЗ проверок"""
    if session.get('role') != 'iot':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    
    try:
        data = request.json
        iots = data.get('iots', [])
        
        if not iots:
            return jsonify({'success': False, 'error': 'Пустой список'})
        
        bag_data = get_iot_bag()
        current_bag = [item.get('iot') for item in bag_data.get('bag', [])]
        
        added = []
        duplicates = []
        seen_in_input = set()
        
        for iot in iots:
            iot = iot.strip()
            if not iot:
                continue
            
            if iot in seen_in_input:
                continue
            seen_in_input.add(iot)
            
            if iot in current_bag:
                duplicates.append(iot)
                continue
            
            added.append(iot)
        
        for iot in added:
            bag_data['bag'].append({
                'iot': iot,
                'added': get_msk_now().strftime('%Y-%m-%d %H:%M:%S')
            })
        save_iot_bag(bag_data)
        
        return jsonify({
            'success': True,
            'added': added,
            'errors': [],
            'duplicates': duplicates,
            'total_input': len(seen_in_input)
        })
        
    except Exception as e:
        logger.error(f"Ошибка загрузки багажника: {e}")
        return jsonify({'success': False, 'error': str(e)})


@app.route('/api/iot/remove_from_bag', methods=['POST'])
@login_required
@iot_stock_lock
def api_iot_remove_from_bag():
    """Удаляет один IOT из багажника"""
    if session.get('role') != 'iot':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    
    try:
        data = request.json
        iot = data.get('iot', '').strip()
        
        if not iot:
            return jsonify({'success': False, 'error': 'Не указан IOT'})
        
        bag_data = get_iot_bag()
        current_bag = bag_data.get('bag', [])
        
        if not any(item.get('iot') == iot for item in current_bag):
            return jsonify({'success': False, 'error': f'IOT {iot} не найден в багажнике'})
        
        bag_data['bag'] = [item for item in current_bag if item.get('iot') != iot]
        save_iot_bag(bag_data)
        
        logger.info(f"✅ IOT {iot} удалён из багажника")
        
        return jsonify({
            'success': True,
            'message': f'IOT {iot} удалён из багажника'
        })
        
    except Exception as e:
        logger.error(f"Ошибка удаления IOT из багажника: {e}")
        return jsonify({'success': False, 'error': str(e)})


@app.route('/api/iot/clear_bag', methods=['POST'])
@login_required
@iot_stock_lock
def api_iot_clear_bag():
    """Полностью очищает багажник"""
    if session.get('role') != 'iot':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    
    try:
        bag_data = get_iot_bag()
        count = len(bag_data.get('bag', []))
        
        bag_data['bag'] = []
        save_iot_bag(bag_data)
        
        logger.info(f"✅ Багажник очищен ({count} IOT удалено)")
        
        return jsonify({
            'success': True,
            'message': f'Багажник очищен ({count} IOT удалено)',
            'count': count
        })
        
    except Exception as e:
        logger.error(f"Ошибка очистки багажника: {e}")
        return jsonify({'success': False, 'error': str(e)})


@app.route('/api/iot/sync_source', methods=['POST'])
@login_required
def api_iot_sync_source():
    """Обновляет ОБА кэша: iot_source и iot_vehicles"""
    if session.get('role') != 'iot':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    
    try:
        # Сбрасываем кэш в памяти
        reset_iot_memory()
        
        # Принудительно тянем из Google Sheets
        source_data = load_iot_source(force_reload=True)
        vehicles_data = load_iot_vehicles(force_reload=True)
        try:
            curators = load_iot_curator_contacts(force_reload=True)
        except Exception as cur_error:
            logger.error(f"Контакты кураторов не обновились: {cur_error}")
            curators = get_iot_curator_contacts()
        
        logger.info(f"✅ Обновлено: IOT Source = {len(source_data)}, IOT Vehicles = {len(vehicles_data)}, кураторы = {len(curators)}")
        
        return jsonify({
            'success': True,
            'count': len(source_data),
            'source_count': len(source_data),
            'vehicles_count': len(vehicles_data),
            'curators_count': len(curators),
        })
    except Exception as e:
        logger.error(f"Ошибка синхронизации IOT: {e}")
        return jsonify({'success': False, 'error': str(e)})


@app.route('/api/iot/bag')
@login_required
def api_iot_bag():
    if session.get('role') != 'iot':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    
    bag_data = get_iot_bag()
    return jsonify({'success': True, 'bag': bag_data})


@app.route('/api/iot/replace', methods=['POST'])
@login_required
def api_iot_replace():
    """Заменяет IOT: пишет в 'Все IoT' столбец J и в 'КОРРЕКТИРОВКИ ВЕЛО'"""
    if session.get('role') != 'iot':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    
    try:
        data = request.json
        old_iot = data.get('old_iot', '').strip()
        new_iot = data.get('new_iot', '').strip()
        frame_number = data.get('frame_number', '').strip()
        gos = data.get('gos', '').strip()
        darks = data.get('darks', '').strip()
        address = data.get('address', '').strip()
        
        if not old_iot or not new_iot or not frame_number:
            return jsonify({'success': False, 'error': 'Недостаточно данных'})
        
        key = secure_operation_key(json.dumps([frame_number, old_iot, new_iot, data.get('operation_id', '')]))
        with data_file_lock('iot-replacements'):
            previous, state = operation_journal.get('iot', key)
            if previous is not None:
                if state != 'done':
                    deliver_iot_operation(key, previous)
                return jsonify(success=True, message='Замена уже подтверждена')
            return accept_iot_operation(key, data, new_iot)
    except Exception as exc:
        logger.warning('Замена IoT: %s', type(exc).__name__)
        return jsonify(success=False, error='Запись не подтверждена. Проверьте раздел «Не дошло».'), 503


def accept_iot_operation(key, data, new_iot):
    bag_data = get_iot_bag()
    current_bag = [item.get('iot') for item in bag_data.get('bag', [])]

    if new_iot not in current_bag:
        return jsonify({'success': False, 'error': f'IOT {new_iot} не в багажнике'})

    for _, waiting, _ in operation_journal.pending('iot', due=False):
        if (str(waiting.get('new_iot', '')).strip() == new_iot or
                str(waiting.get('frame_number', '')).strip() == str(data['frame_number']).strip()):
            return jsonify(success=False, needs_review=True,
                           error='По этому модулю или раме уже есть неподтверждённая замена IoT.'), 409

    vehicles_data = load_iot_vehicles()
    if new_iot in vehicles_data:
        return jsonify({
            'success': False,
            'error': f'IOT {new_iot} уже установлен на велосипеде {vehicles_data[new_iot].get("frame_number", "")}! Верните его в цех.'
        })

    operation_journal.register('iot', key, data)
    deliver_iot_operation(key, data)
    return jsonify(success=True, message='Замена IoT подтверждена')


def retry_iot_operations():
    with data_file_lock('iot-replacements', blocking=False) as acquired:
        if acquired:
            for key, data, _ in operation_journal.pending('iot'):
                try:
                    deliver_iot_operation(key, data)
                except Exception as exc:
                    operation_journal.mark('iot', key, 'pending', str(exc))


def deliver_iot_operation(key, data):
    old_iot, new_iot, frame_number = (str(data[field]).strip() for field in ('old_iot','new_iot','frame_number'))
    gos, darks, address = (data.get(field, '') for field in ('gos','darks','address'))
    for step, write, args in [('report', write_iot_report, (frame_number,new_iot,old_iot,key)),
                              ('source', update_iot_source_column_j, (old_iot,new_iot))]:
        if operation_journal.register('iot-step', key+step, {}) != 'done':
            if not write(*args):
                raise ValueError('Нет подтверждения записи ' + ('корректировки' if step == 'report' else 'в лист «Все IoT»'))
            operation_journal.mark('iot-step', key+step, 'done')
    bag_data = get_iot_bag()
    # 3. Обновляем кэш в памяти: помечаем старый IOT как заменённый
    global _iot_source_memory
    if _iot_source_memory and old_iot in _iot_source_memory:
        now_str = get_msk_now().strftime('%d.%m')
        _iot_source_memory[old_iot]['replaced_text'] = f"{now_str} поменяли на прошитый (новый IOT: {new_iot})"
        # Сохраняем в JSON
        cache_data = {
            'updated_at': get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
            'iot_list': _iot_source_memory
        }
        write_cache(IOT_SOURCE_FILE, cache_data)
        logger.info(f"✅ Кэш в памяти обновлён: {old_iot} помечен как заменённый")

    # 4. Убираем новый IOT из багажника
    bag_data['bag'] = [item for item in bag_data.get('bag', []) if item.get('iot') != new_iot]
    save_iot_bag(bag_data)

    # 5. Сохраняем в локальную историю
    now = get_msk_now()
    history_data = get_iot_history()
    history_data['history'] = [item for item in history_data['history'] if item.get('operation_id') != key]
    history_data['history'].append({
        'operation_id': key,
        'type': 'replace',
        'date': now.strftime('%d.%m'),
        'time': now.strftime('%H:%M'),
        'old_iot': old_iot,
        'new_iot': new_iot,
        'frame_number': frame_number,
        'gos': gos,
        'darks': darks,
        'address': address,
        'timestamp': now.strftime('%Y-%m-%d %H:%M:%S')
    })
    save_iot_history(history_data)
    operation_journal.mark('iot', key, 'done')


def mark_iot_flashed(old_iot):
    """F → 3.0.5, I → ОК, J → дата прошивки. Багажник и корректировки не трогает."""
    sheet = get_iot_sheet_by_id(IOT_SOURCE_SHEET_ID, "Все IoT")
    rows = sheet.get_all_values()
    now = get_msk_now()
    text = f"{now.strftime('%d.%m')} прошит (IOT остался: {old_iot})"
    for idx, row in enumerate(rows, start=1):
        if not row or row[0].strip() != old_iot:
            continue
        sheet.batch_update([
            {'range': f'F{idx}', 'values': [[IOT_FLASHED_VERSION]]},
            {'range': f'I{idx}', 'values': [['ОК']]},
            {'range': f'J{idx}', 'values': [[text]]},
        ])
        logger.info(f"✅ Прошивка записана для {old_iot}: {IOT_FLASHED_VERSION}, {text}")
        return text
    logger.warning(f"⚠️ IOT {old_iot} не найден в листе 'Все IoT'")
    return ''


@app.route('/api/iot/flash', methods=['POST'])
@login_required
@iot_stock_lock
def api_iot_flash():
    """Прошивка IOT на велосипеде: модуль не снимается."""
    if session.get('role') != 'iot':
        return jsonify({'success': False, 'error': 'Доступ запрещён'})
    try:
        data = request.json or {}
        old_iot = (data.get('old_iot') or '').strip()
        frame_number = (data.get('frame_number') or '').strip()
        gos = (data.get('gos') or '').strip()
        darks = (data.get('darks') or '').strip()
        address = (data.get('address') or '').strip()
        if not old_iot:
            return jsonify({'success': False, 'error': 'Не указан IOT'})
        text = mark_iot_flashed(old_iot)
        if not text:
            return jsonify({'success': False, 'error': f'IOT {old_iot} не найден в таблице'})
        global _iot_source_memory
        if _iot_source_memory is None:
            load_iot_source(force_reload=False)
        if _iot_source_memory is not None:
            current = _iot_source_memory.get(old_iot) or {}
            current['firmware'] = IOT_FLASHED_VERSION
            current['status_iot'] = 'ОК'
            current['replaced_text'] = text
            _iot_source_memory[old_iot] = current
            write_cache(IOT_SOURCE_FILE, {
                'updated_at': get_msk_now().strftime('%Y-%m-%d %H:%M:%S'),
                'iot_list': _iot_source_memory,
            })
        now = get_msk_now()
        history_data = get_iot_history()
        history_data['history'].append({
            'type': 'flash',
            'date': now.strftime('%d.%m'),
            'time': now.strftime('%H:%M'),
            'old_iot': old_iot,
            'new_iot': None,
            'frame_number': frame_number,
            'gos': gos,
            'darks': darks,
            'address': address,
            'timestamp': now.strftime('%Y-%m-%d %H:%M:%S'),
        })
        save_iot_history(history_data)
        logger.info(f"✅ IOT прошит: {old_iot} (рама {frame_number})")
        return jsonify({'success': True, 'message': 'IOT успешно прошит'})
    except Exception as e:
        logger.error(f"Ошибка прошивки IOT: {e}")
        return jsonify({'success': False, 'error': str(e)})


# ============================================================
# ЗАПУСК
# ============================================================
import park_analytics
park_analytics.install(sys.modules[__name__])
import control
import removal_reasons
control.install(sys.modules[__name__])
removal_reasons.start(sys.modules[__name__])


@app.get('/admin/removal-reasons')
@login_required
def reason_status():
    if session.get('role') != 'admin':
        abort(403)
    result = control.public_status(operation_journal)
    if result['checked'] and time.time() - result['checked'] > 360:
        result = {**result, 'warnings':['Сверка причин задерживается'] + result['warnings']}
    return jsonify(result), 200, {'Cache-Control':'no-store'}


from shop import start_sync
start_sync(app)
ensure_queue_thread()

import phone_sync
phone_sync.install(sys.modules[__name__])
import fleet_audit
fleet_audit.install(sys.modules[__name__])
import queue_review
queue_review.install(sys.modules[__name__])
import shift_editor
shift_editor.install(sys.modules[__name__])
import admin_inbox
admin_inbox.install(sys.modules[__name__])
import workshop_admin
workshop_admin.install(sys.modules[__name__])
import bike_passport
bike_passport.install(sys.modules[__name__])

if __name__ == "__main__":
    logger.info("🚀 Запуск приложения...")
    ensure_queue_thread()
    ensure_xdevice_loop()
    logger.info("🚀 Фоновый процесс обработки очереди запущен")
    
    try:
        logger.info("📂 Загрузка данных из Google Sheets...")
        tickets = get_tickets_from_sheets(force=True)
        publish_caches(tickets)
        logger.info(f"✅ Кэши созданы: {len(tickets)} заявок")
        
        # Создаём кэш IOT при старте
        logger.info("📂 Создание IOT кэшей...")
        try:
            load_iot_source(force_reload=True)
            load_iot_vehicles(force_reload=True)
            load_iot_curator_contacts(force_reload=True)
            logger.info("   ✅ IOT кэши созданы")
        except Exception as e:
            logger.error(f"   ❌ Ошибка создания IOT кэшей: {e}")
        
        logger.info("✅ ВСЕ КЭШИ УСПЕШНО СОЗДАНЫ!")
        
    except Exception as e:
        logger.error(f"❌ КРИТИЧЕСКАЯ ОШИБКА ПРИ СОЗДАНИИ КЭШЕЙ: {e}")
        import traceback
        traceback.print_exc()
    
    port = int(os.environ.get("PORT", 5000))
    try:
        import bridge_client
        bridge_client.ensure_started()
    except Exception as bridge_error:
        logger.error(f"Мост не запустился: {bridge_error}")
    
    ssl_context = None
    try:
        if os.path.exists('/etc/ssl/certs/amvera.crt') and os.path.exists('/etc/ssl/private/amvera.key'):
            ssl_context = ('/etc/ssl/certs/amvera.crt', '/etc/ssl/private/amvera.key')
            logger.info("✅ SSL сертификаты найдены, запуск с HTTPS")
    except:
        pass
    
    if ssl_context:
        app.run(host="0.0.0.0", port=port, ssl_context=ssl_context)
    else:
        app.run(host="0.0.0.0", port=port)
