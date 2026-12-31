"""Read-only management passport. Working sources only, keyed by frame."""
import re
import threading
import time
from datetime import datetime
from flask import abort, request, session, render_template, jsonify

MOVES = ['Замены вело','ПОСТАВКА/ВЫВОЗ вело','КОРРЕКТИРОВКИ ВЕЛО']
BASE = ['Общее','История_статусов']


def norm(value):
    return ''.join(str(value).upper().split())


def plate(value):
    return norm(value).replace('-','').translate(str.maketrans('ABEKMHOPCTYX','АВЕКМНОРСТУХ'))


def serial(value):
    return norm(value.split(' (')[0])


def read(book, names, bounds):
    response = book.values_batch_get(["'"+n+"'!A:"+end for n,end in zip(names,bounds)])
    tables = {}
    for name,item in zip(names,response['valueRanges']):
        rows = item.get('values',[])
        if not rows or len(rows[0])<3:
            raise ValueError(name)
        headers = {'Учет вело ВВ':(0,'Номер рамы'),'Общее':(0,'S/N'),'История_статусов':(1,'ID/Серийный'),
                   MOVES[0]:(9,'ПРОВЕРКА'),MOVES[1]:(4,'S/N'),MOVES[2]:(2,'S/N')}
        index,expected = headers[name]
        if rows[0][index]!=expected:
            raise ValueError(name)
        tables[name] = [(n,[str(v).strip() for v in row]+['']*16)
                        for n,row in enumerate(rows[1:],2) if row]
    return tables


def related(tables):
    for i,r in tables[MOVES[0]]:
        if r[9].upper()!='ОБРАБОТАНО':
            continue
        for offset,label in [(0,'Забрали с ДС'),(1,'Выдали на ДС')]:
            sn = serial(r[10+offset] or r[13+offset] or r[3+3*offset])
            yield sn,r[0],label,r[2],r[4+3*offset],r[5+3*offset],MOVES[0],i,r[1]
    for i,r in tables[MOVES[1]]:
        if r[8].upper()=='ОБРАБОТАНО' and r[1] in ('Поставка','Вывоз'):
            yield serial(r[4]),r[0],r[1],r[3],r[5],r[6],MOVES[1],i,r[2]


def stamp(text):
    for fmt in ('%d.%m.%Y %H:%M:%S','%d.%m.%Y %H:%M','%d.%m.%Y','%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(text,fmt).strftime('%Y-%m-%d %H:%M')
        except ValueError:
            pass
    return ''


def build(tables,query,site):
    def module(value):
        return site.ensure_iot_prefix(site.normalize_iot(value))
    def match(gos,iot):
        return bool(gos and plate(gos)==plate(query) or iot and module(iot)==module(query))
    records = [(norm(r[0]),r) for _,r in tables['Общее'] if norm(r[0]).strip('0')]
    exact = {s for s,r in records if s==norm(query)}
    current = exact or {s for s,r in records if match(r[2],r[1])}
    moves = list(related(tables))
    past = {x[0] for x in moves if match(x[4],x[5])}
    choices = [dict(sn=s,gos=r[2],iot=r[1],status=r[5],current=s in current)
               for s,r in records if s in current or (not exact and s in past)]
    if not choices:
        return dict(error='В текущей базе нет совпадений. Проверьте номер рамы.')
    if len(choices)!=1 or not current:
        if len({c['sn'] for c in choices})!=len(choices):
            return dict(error='Рама повторяется в базе. Нужна сверка.')
        return dict(choices=choices)
    bike = choices[0]
    sn = bike['sn']
    r = next(r for s,r in records if s==sn)
    bike.update(model=r[3],account=r[4],address='',dark='',company='',events=[],parts=[])
    locations = [row for _,row in tables['Учет вело ВВ'] if norm(row[0])==sn]
    if len(locations)==1:
        loc=locations[0]
        bike.update(address=loc[3],dark=loc[4],company=loc[7])
        if plate(loc[1])!=plate(r[2]) or module(loc[2])!=module(r[1]):
            bike['warning']='Госномер или IoT в аренде отличается от «Общее». Сверьте данные.'
    else:
        bike['warning']='Нет однозначного местоположения в учёте аренды.'
    def event(date,kind,title,detail,source,num,**extra):
        bike['events'].append(dict(date=date,sort=stamp(date),kind=kind,title=title,
                                   detail=detail,source=source,row=num,**extra))
    for s,date,label,ds,gos,iot,source,num,description in moves:
        if s==sn:
            event(date,'move',label+' '+ds,' · '.join(filter(None,[description,plate(gos),module(iot)])),
                  source,num,gos=plate(gos),iot=module(iot))
    for num,row in tables[MOVES[2]]:
        if norm(row[2])==sn and row[9].upper()=='ОБРАБОТАНО':
            event(row[0],'change',row[1],' · '.join(filter(None,row[3:6])),MOVES[2],num,
                  gos=plate(row[4]),iot=module(row[3]))
    for num,row in tables['История_статусов']:
        if norm(row[1])!=sn:
            continue
        done=row[3].upper()=='СВОБОДЕН' and row[2].upper() in ('НА ПРОВЕРКУ','РЕМОНТ','В РЕМОНТЕ')
        detail=' · '.join(filter(None,[row[5],'Проверил: '+row[9] if row[9] else '',
                                      row[10]+' класс' if row[10].isdigit() and int(row[10]) else '']))
        event(row[0],'repair' if done else 'status','Ремонт завершён' if done else row[3],
              detail,BASE[1],num,work=row[6])
        if row[7]:
            bike['parts'].append(dict(date=row[0],text=row[7],row=num))
    bike['parts'].reverse()
    bike['events'].sort(key=lambda e:(e['sort'],e['row']),reverse=True)
    return bike


def install(site):
    cache={}
    lock=threading.Lock()
    app=site.app

    @app.route('/admin/bike-passport')
    @site.login_required
    def passport():
        if session.get('role')!='admin':
            abort(403)
        if request.args.get('format')!='json':
            return render_template('bike_passport.html'),200,{'Cache-Control':'no-store'}
        query=request.args.get('q','').strip()
        if not query or len(query)>80 or not norm(query).strip('0-') or query=='25-0000':
            return jsonify(error='Проверьте номер.'),400
        try:
            with lock:
                if cache.get('until',0)<=time.monotonic():
                    client=site.get_gspread_client()
                    if 'books' not in cache:
                        cache['books']=(client.open_by_key(site.IOT_VEHICLES_SHEET_ID),
                                        client.open_by_key(site.IOT_SOURCE_SHEET_ID))
                    rental,registry=cache['books']
                    tables=read(rental,MOVES+['Учет вело ВВ'],['O','I','J','H'])
                    tables.update(read(registry,BASE,['F','K']))
                    cache.update(tables=tables,until=time.monotonic()+60)
                snapshot=cache['tables']
            result=build(snapshot,query,site)
            if result.get('sn'):
                try:
                    result['cost']=site.workshop_admin.cost(site,result['sn'],result.get('parts',[]))
                except Exception:
                    site.logger.exception('Не удалось оценить детали')
            return jsonify(result),200,{'Cache-Control':'private, no-store'}
        except Exception:
            site.logger.exception('Паспорт велосипеда')
            return jsonify(error='Не удалось сверить данные. Повторите через минуту.'),503
