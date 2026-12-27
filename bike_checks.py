"""Read-only checks on the live fleet before submitting operations to Sheets."""
import re
import secrets
import time
from contextlib import nullcontext
from flask import abort, render_template, request, session, redirect, url_for
from itsdangerous import URLSafeTimedSerializer, BadData

TYPES = ('Изменить IOT', 'Снять IOT', 'Изменить ГОС', 'Изменить IOT и ГОС')
KIND = 'bike-correction'
FINAL = ('ОБРАБОТАНО', 'ИЗМЕНЕНИЙ НЕТ')


class Refused(ValueError):
    pass


def warehouse(dark, address):
    return (dark.strip() or address.strip()).casefold() == 'склад'


def frame(value):
    return ''.join(value.upper().split())


def fields(row, n):
    return [str(x or '').strip() for x in row[:n]] + [''] * max(0, n-len(row))


def describe(b):
    return ' · '.join(x or '—' for x in b)


class Fleet:
    def __init__(self, site, history_only=False):
        self.site = site
        book = site.get_gspread_client().open_by_key(site.IOT_VEHICLES_SHEET_ID)
        self.sheet = book.worksheet('КОРРЕКТИРОВКИ ВЕЛО')
        self.rows = self.sheet.get('A:M')
        self.markers = {r[12] for r in self.rows[1:] if len(r)>12 and r[12]}
        if history_only:
            return
        moves = book.worksheet('ПОСТАВКА/ВЫВОЗ вело').get('A:O')
        rent = book.get_worksheet_by_id(235148345).get('A:E')
        if (not self.rows or self.rows[0][1:5] != ['Тип корректировки','S/N','Новый IOT','Новый ГОС']
                or self.rows[0][9:10] != ['ПРОВЕРКА'] or not moves or moves[0][4:5] != ['S/N']
                or moves[0][8:9] != ['ПРОВЕРКА'] or not rent or rent[0][:5] != ['Номер рамы','Гос номер','IoT','Адрес','Дарк']):
            raise Refused('Изменились столбцы учёта. Нужна проверка таблицы.')
        self.pending = []
        for row in self.rows[1:]:
            r = fields(row,13)
            if r[2] and r[9].upper() not in FINAL:
                self.pending.append((self.bike(r[2],r[4],r[3]), 'Корректировка', r[12]))
        for row in moves[1:]:
            r = fields(row,15)
            if r[4] and r[1] in ('Поставка','Вывоз') and r[8].upper() not in FINAL:
                self.pending.append((self.bike(*r[4:7]), r[1], r[14]))
        for key, body, _ in site.operation_journal.pending(KIND, due=False):
            if key+':1' not in self.markers:
                self.pending.append((body['after'], 'Корректировка в очереди', key+':1'))
        for key, body, _ in site.operation_journal.pending('document-log', due=False):
            for i, r in enumerate(body['rows'],1):
                if r[1] == 'Поставка':
                    self.pending.append((self.bike(*r[4:7]), 'Поставка в очереди', f'{key}:{i}'))
        self.base = [self.bike(b['serial'],b['gos'],b['iot'],b['address'],b['dark'])
                     for b in site.replacement_inventory(force=True)[0].values()]
        self.rent = [self.bike(*fields(r,5)) for r in rent[1:]]
        if not any(b[0] for b in self.base) or not any(b[0] for b in self.rent):
            raise Refused('Пустой источник данных. Проверка остановлена.')
        self.sources = [('База данных вело',self.base), ('Учет вело ВВ',self.rent)]

    def registry(self):
        rows = self.site.get_gspread_client().open_by_key(self.site.IOT_SOURCE_SHEET_ID).worksheet('Общее').get('A:F')
        if len(rows)<2 or rows[0][:3] != ['S/N','IoT','Гос']:
            raise Refused('Не удалось проверить лист «Общее».')
        self.sources.append(('Общее',[self.bike(r[0],r[2],r[1],r[5]) for r in (fields(x,6) for x in rows[1:])]))

    def bike(self, serial, gos, iot, address='', dark=''):
        return [frame(serial), self.site.replacement_plate(gos),
                self.site.ensure_iot_prefix(self.site.normalize_iot(iot)), address, dark]

    def find(self, query):
        keys = self.bike(query,query,query)
        matches = [b for b in self.base if any(k and k==v for k,v in zip(keys,b))]
        if len(matches)!=1 or not matches[0][0]:
            raise Refused('Нужен один велосипед. Уточните номер рамы.')
        return matches[0]

    def check(self, bike, key='', supply=False):
        sn, plate, module = bike[:3]
        if not sn.strip('0'):
            raise Refused('Укажите раму.')
        for name, rows in self.sources:
            same = [b for b in rows if b[0]==sn]
            if len(same)>1 or (not same and (supply or name!='Учет вело ВВ')):
                raise Refused(f'{name} · рама {sn} отсутствует или повторяется.')
            if supply and same:
                available = (same[0][3].casefold() in ('свободен','склад') if name=='Общее'
                             else warehouse(same[0][4],same[0][3]))
                if not available:
                    raise Refused(f'{name} · нужен склад. Сейчас {describe(same[0])}')
                if same[0][2]!=module:
                    raise Refused(f'{name} · другой IoT у рамы {sn}. {describe(same[0])}')
            for b in rows:
                if b[0] != sn:
                    if plate and plate==b[1]:
                        raise Refused(f'{name} · госномер занят. {describe(b)}')
                    if module and module==b[2]:
                        raise Refused(f'{name} · IoT занят. {describe(b)}')
        for other, label, marker in self.pending:
            if key and marker.startswith(key+':') and marker.rsplit(':',1)[0]==key:
                continue
            if any(x and x==y for x,y in zip(bike[:3],other)):
                raise Refused(f'{label} ещё не завершена. {describe(other)}')

    def correction(self, old, action, iot, gos, reason, key):
        self.registry()
        if not reason.strip() or len(reason)>500 or action not in TYPES:
            raise Refused('Выберите действие и укажите причину до 500 символов.')
        for name, rows in self.sources[1:]:
            for b in rows:
                if b[0]==old[0] and b[1:3]!=old[1:3]:
                    raise Refused(f'{name} · исходные номера расходятся. {describe(b)}')
        after = old.copy()
        if action in (TYPES[0], TYPES[1], TYPES[3]):
            if (not warehouse(old[4],old[3])
                    or any(b[0]==old[0] and not warehouse(b[4],b[3]) for b in self.rent)
                    or any(b[0]==old[0] and b[3].casefold()=='в аренде' for b in self.sources[-1][1])):
                raise Refused('Снимать или менять IoT можно только на складе.')
            after[2] = '' if action==TYPES[1] else self.bike('','',iot)[2]
            if action!=TYPES[1] and not valid_iot(after[2]):
                raise Refused('Укажите новый IoT, например 25-0123.')
            if after[2]==old[2]:
                raise Refused('IoT не изменился.')
        if action in TYPES[2:]:
            after[1] = self.site.replacement_plate(gos)
            if not valid_plate(after[1]) or after[1]==old[1]:
                raise Refused('Укажите другой госномер в формате РЕ123Р.')
        self.check(after,key)
        return after


def valid_iot(value):
    return bool(re.fullmatch(r'25-[0-9]{4}',value) and value!='25-0000')


def valid_plate(value):
    return bool(re.fullmatch(r'[А-ЯA-Z]{2}[0-9]{3}[А-ЯA-Z]',value))


def validate_supply(site, rows, key):
    fleet = Fleet(site)
    fleet.registry()
    seen = [set(),set(),set()]
    for row in rows:
        bike = fleet.bike(*row[4:7])
        if not valid_plate(bike[1]) or not valid_iot(bike[2]):
            raise Refused(f'{bike[0]} · проверьте госномер и IoT.')
        for values, value in zip(seen,bike):
            if value in values:
                raise Refused(f'Повтор в поставке · {value}')
            values.add(value)
        fleet.check(bike,key,supply=True)


def install(site):
    app = site.app

    @app.context_processor
    def correction_alert():
        if session.get('role')!='admin':
            return {}
        waiting = site.operation_journal.pending(KIND, due=False)
        return {'late_changes': sum(time.time()-p['ts']>=900 for _,p,_ in waiting)}

    @app.route('/admin/corrections', methods=['GET','POST'])
    @site.login_required
    def corrections():
        actor = session.get('master_login')
        if session.get('role')!='admin' or not actor:
            abort(403)
        form = request.form
        csrf = site.csrf_token()
        if request.method=='POST' and not secrets.compare_digest(csrf.encode(),form.get('csrf','').encode()):
            abort(403)
        signer = URLSafeTimedSerializer(app.secret_key, salt=KIND)
        journal = site.operation_journal
        history, error, old, preview, token = [], '', None, None, ''
        try:
            step = form.get('step')
            lock = site.data_file_lock('document-log') if step in ('send','retry') else nullcontext()
            with lock:
                fleet = Fleet(site, history_only=not step)
                for row in reversed(fleet.rows[1:]):
                    r = fields(row,13)
                    if not r[2]:
                        continue
                    key = r[12].removesuffix(':1')
                    local, state = journal.get(KIND,key) if key.startswith('corr-') else (None,None)
                    final = r[9].upper() in FINAL
                    if local and final and state!='done':
                        journal.mark(KIND,key,'done')
                    if not final or len(history)<30:
                        history.append(dict(row=r, local=local, final=final,
                            late=local and not final and time.time()-local['ts']>=900))
                for key, body, _ in journal.pending(KIND,due=False):
                    if key+':1' not in fleet.markers:
                        history.insert(0,dict(local=body, retry=key))
                if step=='search':
                    old = fleet.find(form.get('q','').strip())
                elif step in ('preview','send','retry'):
                    if step=='preview':
                        old = fleet.find(form['sn'])
                        key = 'corr-'+secrets.token_hex(16)
                        action, reason = form['action'],form['reason'].strip()
                        after = fleet.correction(old,action,form.get('iot',''),form.get('gos',''),reason,key)
                        preview = dict(key=key,actor=actor,old=old,after=after,action=action,reason=reason)
                        token = signer.dumps(preview)
                    else:
                        if step=='retry':
                            key = form['key']
                            p, state = journal.get(KIND,key)
                            if not p or state=='done':
                                raise Refused('Обновите историю.')
                        else:
                            p = signer.loads(form['token'],max_age=900)
                            key = p['key']
                            p.update(ts=time.time(),date=site.get_msk_now().strftime('%d.%m.%Y %H:%M'))
                        if p['actor']!=actor:
                            abort(403)
                        if key+':1' not in fleet.markers:
                            old = fleet.find(p['old'][0])
                            a = p['after']
                            if old!=p['old'] or fleet.correction(old,p['action'],a[2],a[1],p['reason'],key)!=a:
                                raise Refused('Данные изменились. Проверьте велосипед заново.')
                            if journal.register(KIND,key,p)=='conflict':
                                raise Refused('Операция уже зарегистрирована. Проверьте историю.')
                            row = [p['date'][:5],p['action'],a[0],a[2] if a[2]!=old[2] else '',
                                   a[1] if a[1]!=old[1] else '',p['reason']]
                            site.append_identified_rows(fleet.sheet,[row],key,13)
                        return redirect(url_for('corrections',sent=key))
        except Refused as exc:
            error = str(exc)
        except BadData:
            error = 'Подтверждение устарело. Повторите проверку.'
        except Exception:
            site.logger.exception('Сверка корректировок')
            error = 'Нет подтверждения от таблицы. Обновите историю перед повтором.'
        return render_template('corrections.html', **dict(history=history, error=error, old=old,
            preview=preview, token=token, types=TYPES, csrf=csrf, actor=actor, management_section='changes'))
