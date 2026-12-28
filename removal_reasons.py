"""Reconcile applied swaps against open workshop jobs, independently of dispatch."""
from collections import Counter, defaultdict
from datetime import datetime
import logging
import threading
import time

OPEN = {'ОЖИДАЕТ РЕМОНТА', 'НА ПРОВЕРКУ', 'РЕМОНТ', 'В РЕМОНТЕ', 'ЖДЕТ ЗАПЧАСТЬ', 'ЖДЁТ ЗАПЧАСТЬ'}
status = {'warnings':['Проверка причин ещё не завершена'], 'checked':0}


def stamp(value):
    for fmt in ('%d.%m.%Y %H:%M:%S','%d.%m.%Y %H:%M','%d.%m.%Y'):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    return datetime.min


def rows(book, ranges):
    data = book.values_batch_get(ranges)['valueRanges']
    return [[[str(x).strip() for x in r]+['']*20 for r in d['values']] for d in data]


def plan(moves, fleet, supplies, registry, history, details=None):
    if (moves[0][18],moves[0][15],registry[0][9],registry[0][0],fleet[0][0],
        supplies[0][4],history[0][3]) != ('ID заявки','Комментарий / решение','Причина вывоза',
        'S/N','Номер рамы','S/N','Куда'):
        raise ValueError('Заголовки изменились')
    homes = defaultdict(list)
    bikes = defaultdict(list)
    for r in fleet[1:]:
        homes[r[0]].append(r)
    for i,r in enumerate(registry[1:],2):
        bikes[r[0]].append((i,r))
    latest = {}
    ids = Counter(r[18] for r in moves[1:])
    warnings, changes = [], {}
    for r in supplies[1:]:
        if r[8]=='ОБРАБОТАНО' and r[1]=='Поставка':
            latest[r[4]]=max(latest.get(r[4],datetime.min),stamp(r[0]))
    for r in history[1:]:
        if r[3].upper() in ('СВОБОДЕН','УТИЛИЗАЦИЯ'):
            latest[r[1]]=max(latest.get(r[1],datetime.min),stamp(r[0]))
    for r in moves[1:]:
        if r[9]=='ОБРАБОТАНО':
            sn=r[11].split(' (')[0] or r[6]
            latest[sn]=max(latest.get(sn,datetime.min),stamp(r[0]))
    seen=set()
    for r in sorted(moves[1:],key=lambda v:stamp(v[0]),reverse=True):
        when=stamp(r[0])
        if when<datetime(2026,12,7) or r[9]!='ОБРАБОТАНО':
            continue
        sn=r[10].split(' (')[0]
        if sn and sn in seen:
            continue
        seen.add(sn)
        if latest.get(sn,datetime.min)>=when:
            continue
        label=f'{sn or r[3]} · {r[18] or r[0]}'
        if not sn or len(bikes[sn])!=1 or len(homes[sn])!=1:
            warnings.append(label+' — проверьте раму')
            continue
        i,b=bikes[sn][0]
        h=homes[sn][0]
        if b[4]!='Активный' or b[5] in ('Утилизация','ГАИ','Кража'):
            continue
        if details is not None:
            details[label] = dict(frame=sn, date=r[0], dark=r[2], plate=r[4], iot=r[5],
                                  issued=r[6], uid=r[18], reason=r[15], location=h[4], repair=b[7],
                                  matches=ids[r[18]] if r[18] else 0)
        reason=r[15]
        line=f'{when:%d.%m.%Y} {reason}'
        if ('\n'+line+'\n') in ('\n'+b[9]+'\n') and reason:
            continue
        if not r[18] or ids[r[18]]!=1 or reason in ('','-','—'):
            warnings.append(label+' — нет причины или уникального ID')
        elif h[4].upper()!='СКЛАД' or b[5]!='Свободен' or b[7].upper() not in OPEN:
            warnings.append(label+' — ожидается склад и открытый ремонт')
        elif not b[1] or b[1]!=h[2] or r[5] not in (b[1],b[1].removeprefix('25-')) or sn!=r[3]:
            warnings.append(label+' — проверьте раму и IoT')
        elif b[9] and not all(datetime.min < stamp(v[:10]) < when.replace(hour=0,minute=0,second=0) for v in b[9].splitlines()):
            warnings.append(label+' — в реестре уже есть другой текст')
        else:
            changes[i]=(b[:10], (b[9]+'\n' if b[9] else '')+line)
    return changes,warnings


def sync(rental,book,apply=False,details=None):
    m,f,p=rows(rental,["'Замены вело'!A:S","'Учет вело ВВ'!A:E","'ПОСТАВКА/ВЫВОЗ вело'!A:I"])
    a,h=rows(book,["'Общее'!A:J","'История_статусов'!A:D"])
    changes,warnings=plan(m,f,p,a,h,details)
    if not apply or not changes:
        return changes,warnings
    check=rows(book,["'Общее'!A:J"])[0]
    formulas=book.values_get("'Общее'!J:J",params={'valueRenderOption':'FORMULA'}).get('values',[])
    updates=[]
    for i,(before,line) in changes.items():
        if check[i-1][:10]!=before or (len(formulas)>=i and formulas[i-1] and formulas[i-1][0]!=before[9]):
            warnings.append(before[0]+' — строка изменилась или содержит формулу')
            continue
        updates.append({'range':f"'Общее'!J{i}",'values':[[line]]})
    if updates:
        book.values_batch_update(body={'valueInputOption':'RAW','data':updates})
        after=rows(book,["'Общее'!A:J"])[0]
        for i,(before,line) in changes.items():
            if after[i-1][0]!=before[0] or after[i-1][9]!=line:
                warnings.append(before[0]+' — запись не подтверждена')
    return changes,warnings


def start(site):
    def run():
        global status
        books=None
        while True:
            try:
                if not books:
                    import gspread
                    client=gspread.service_account(filename=site.CREDENTIALS_FILE,
                        scopes=['https://www.googleapis.com/auth/spreadsheets'])
                    books=[client.open_by_key(k) for k in (site.IOT_VEHICLES_SHEET_ID,site.IOT_SOURCE_SHEET_ID)]
                details = {}
                changes,warnings=sync(*books,apply=True,details=details)
                if changes:
                    logging.info('Removal reasons attempted J rows %s',list(changes))
            except Exception as exc:
                import traceback
                location=next((x.lineno for x in reversed(traceback.extract_tb(exc.__traceback__)) if x.filename==__file__),0)
                code=getattr(getattr(exc,'response',None),'status_code','')
                info=f'{type(exc).__name__} {code} · {location}'
                logging.error('Removal reasons check: %s',info)
                books=None
                warnings=['Нет подтверждения записи причин в реестр. Повтор через 2 минуты. '+info]
            status={'warnings':warnings,'checked':time.time(),'details':details}
            time.sleep(120)
    threading.Thread(target=run,daemon=True,name='removal-reasons').start()
