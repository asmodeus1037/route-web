"""Локальная репетиция на снимке нового реестра. Доступ к Sheets только на чтение."""
import secrets
from flask import current_app


def enabled():
    return current_app.config.get('SHOP_REHEARSAL', False) and current_app.config.get('SHOP_PILOT', False)


def initialize():
    from datetime import datetime
    from shop import MSK
    started = datetime.now(MSK).isoformat()
    from management import REGISTRY_HEADERS
    from shop import normalize, now_text, AVAILABLE
    from shop_sheets import BOOK
    sheet = current_app.config['SHOP_CLIENT']().open_by_key(BOOK).get_worksheet_by_id(0)
    if sheet.title != 'Велосипеды':
        raise ValueError('Проверьте название листа реестра')
    rows = sheet.get('A1:L')
    if not rows or tuple(rows[0][:12]) != REGISTRY_HEADERS:
        raise ValueError('Изменилась структура реестра')
    state = dict(bikes=[], history=[], uses=[], register={}, registry_snapshot=now_text(),
                 changes=[], blocked={}, cursor=0, returns_since=started)
    seen = set()
    for raw in rows[1:]:
        if not any(raw):
            continue
        row = (list(raw) + ['']*12)[:12]
        sn, gos, iot, kind, company, account, place, ds, status = row[:9]
        key = normalize(sn)
        if not key or key in seen:
            raise ValueError('Пустая или повторная рама в реестре')
        seen.add(key)
        state['register'][sn] = row
        if account.strip().lower() != 'активный':
            continue
        status = status.strip().upper()
        if status in ('', 'СВОБОДЕН', 'НА ДС'):
            continue
        if status not in AVAILABLE or ds.strip() or place.strip().lower() != 'свободен':
            state['blocked'][sn] = status
            continue
        state['bikes'].append(dict(sn=sn, gos=gos, iot=iot, kind=kind, company=company,
            status=status, repair_id=secrets.token_hex(12), revision=0, snapshot=True,
            reason=row[11], master='', attempt=0))
    if not seen:
        raise ValueError('Пустой реестр')
    return state


def project(state):
    from management import REGISTRY_HEADERS
    from shop import shop_status
    bikes = {b['sn']: b for b in state['bikes']}
    events = state['history'][state['cursor']:]
    last = {e['sn']: e for e in events if e.get('sn') in bikes}
    for event in events:
        sn = event.get('sn', '')
        delta = []
        if last.get(sn) is event:
            bike = bikes[sn]
            row = state['register'][sn]
            status = shop_status(bike)
            values = {2: bike.get('iot', ''), 8: status}
            if status == 'НА ДС':
                values.update({6:'На ДС', 7:bike['ds']})
            elif status == 'ОЖИДАЕТ РЕМОНТА':
                values.update({6:'Свободен', 7:''})
            for index, value in values.items():
                if row[index] != value:
                    delta.append([REGISTRY_HEADERS[index], row[index], value])
                    row[index] = value
        state['changes'].append(dict(uid=event['uid'], time=event['timestamp'], sn=sn,
            who=event['who'], actor=event.get('actor_id'), action=event['new'],
            comment=event.get('comment'), parts=event.get('parts'),
            repair=event.get('repair_id'), fields=delta))
    state['cursor'] = len(state['history'])


def snapshot():
    from shop import shop_file, shop_lock, load_state
    import json
    # При оформлении утилизации вызывающий код уже держит блокировку.
    try:
        with open(shop_file(), encoding='utf-8') as stream:
            return json.load(stream)
    except FileNotFoundError:
        with shop_lock():
            return load_state()

def import_returns(state, records, rows=None):
    from shop import normalize, find_bike, shop_status, MSK
    seen = state.setdefault('imported_returns', {})
    conflicts = state.setdefault('return_conflicts', {})
    index = {}
    for row in (rows if rows is not None else state['register'].values()):
        if row and row[0]:
            key=normalize(row[0])
            index[key]=None if key in index else (list(row)+['']*12)[:12]
    for uid, sent, checked, reason, actor, ds in records:
        if uid in seen or uid in conflicts:
            continue
        checked = checked or {}
        row = index.get(normalize(checked.get('serial') or ''))
        bike = find_bike(state,row[0]) if row else None
        if (not row or row[5].strip().lower()!='активный' or row[0] in state.get('blocked',{})
                or row[8] in ('УТИЛИЗАЦИЯ','НА УТИЛИЗАЦИЮ')
                or (bike and bike.get('iot') and normalize(bike['iot'])!=normalize(row[2]))
                or not normalize(row[2]) or normalize(row[2])!=normalize(checked.get('iot') or '')
                or (bike and shop_status(bike) not in ('НА ДС','СВОБОДЕН'))
                or (row[7] and ds and str(ds)!=row[7].strip())):
            conflicts[uid] = checked.get('serial') or 'Нет рамы'
            continue
        if not bike:
            bike = dict(sn=row[0], gos=row[1], iot=row[2], kind=row[3], company=row[4])
            state['bikes'].append(bike)
        ts = sent.astimezone(MSK)
        rid = secrets.token_hex(12)
        def record(action, old, **extra):
            state['history'].append(dict(uid=secrets.token_hex(16), repair_id=rid, sn=row[0],
                timestamp=ts.isoformat(),time=ts.strftime('%d.%m.%Y %H:%M'),who=actor or 'Система',
                actor_id=actor or 'system',new=action,old=old,comment=reason or 'Эвакуация',
                tabs=['Перемещения'],return_uid=uid,**extra))
        old = shop_status(bike) or row[8]
        if bike.get('ds') or row[7]:
            record('ВОЗВРАТ','НА ДС',ds=bike.pop('ds',None) or row[7])
        record('ОЖИДАЕТ РЕМОНТА',old)
        bike.update(status='ОЖИДАЕТ РЕМОНТА',repair_id=rid,attempt=0,master='',master_id='',
                    checker='',reason=reason or 'Эвакуация',info='',intake=ts.isoformat(),
                    revision=bike.get('revision',0)+1)
        seen[uid]=rid


def sync_returns():
    from shop import shop_lock, load_state, save_state, shop_file
    import os
    if not current_app.config.get('SHOP_PILOT') or not os.path.exists(shop_file()):
        return
    snap=snapshot()
    since = snap.get('returns_since')
    if not since:
        from datetime import datetime
        from shop import MSK
        with shop_lock():
            state=load_state()
            since=state.setdefault('returns_since',datetime.now(MSK).isoformat())
            save_state(state,sync=False)
    records = [r for r in current_app.config['SHOP_RETURNS'](since)
               if r[0] not in snap.get('imported_returns',{}) and r[0] not in snap.get('return_conflicts',{})]
    if not records:
        return
    rows=None
    if not enabled():
        from management import REGISTRY_HEADERS
        source=current_app.config['SHOP_REGISTRY']()
        if len(source)<2 or tuple(source[0][:12])!=REGISTRY_HEADERS:
            raise ValueError('Недоступен снимок реестра')
        rows=source[1:]
    with shop_lock():
        state = load_state()
        if state.get('returns_since') != since:
            return
        before = len(state['history']),len(state.get('return_conflicts',{}))
        import_returns(state, records,rows)
        if before != (len(state['history']),len(state['return_conflicts'])):
            save_state(state)
