"""Read-only checks against working workbooks. Never import or repair tickets here."""
from collections import defaultdict, Counter
from datetime import datetime, timedelta
import re
import threading
import time

from flask import abort, request, session, render_template, redirect
from bike_passport import serial, plate
from control import fingerprint

REGISTRY='1fd3t69e9aaQn-FwNxh_KvsGYN7eeVZxarI-32as-O7U'
CACHE='fleet-audit-v1.json'
PATH='/admin/fleet-audit'
SHEETS=['РЕЕСТР ВЕЛОСИПЕДОВ','Учет вело ВВ','ПОСТАВКА/ВЫВОЗ вело','Замены вело',
        'КОРРЕКТИРОВКИ ВЕЛО','Эвакуация Транзит','Заявки','Заявки бот','Импорт М4','Общее']
OPEN='Повторные заявки'
TRANS='Транзит без точной пары'
ISSUE='Местонахождение'
WAIT='Ожидают синхронизации'


def get(row,i):
    return str(row[i] or '').strip() if i<len(row) else ''


def module(s):
    raw=re.sub(r'[\s–—-]','',s.upper())
    return '25'+raw if re.fullmatch(r'\d{4}',raw) else raw


def stamp(text):
    for fmt in ('%d.%m.%Y %H:%M:%S','%Y-%m-%d %H:%M:%S','%d.%m.%Y %H:%M','%d.%m.%Y'):
        try:
            return datetime.strptime(text,fmt)
        except ValueError:
            continue


def open_tickets(tables):
    for offset, rows in enumerate(tables,6):
        for i,r in enumerate(rows,1):
            if offset==8:
                if i==1 or get(r,3)=='Решено' or get(r,11) in ('Выполнено','✅ Выполнено'):
                    continue
                dark=re.match(r'\d+',get(r,4))
                store=dark[0] if dark else ''
                gos,uid,desc,created,master,kind=[get(r,j) for j in (9,1,7,6,13,8)]
            else:
                if get(r,7) in ('Выполнено','✅ Выполнено','done'):
                    continue
                store,gos,uid,desc,created,master,kind=[get(r,j) for j in (0,3,10,2,5,6,1)]
            if not store.isdigit() or not uid:
                continue
            bike=plate(gos)
            if not bike or any(word in kind.lower() for word in ('аккум','заряд','поставка','вывоз')):
                bike=''
            yield dict(uid=uid,store=store,bike=bike,desc=desc[:180],created=created,
                       master=master,source=f'{SHEETS[offset]} · {i}')


def summarize(tables,now):
    reg,vv,ops,sw,corr,trans,z,bot,m4,shop=tables
    for sheet,col,heading in [(0,0,'S/N'),(0,8,'Дарк'),(1,0,'Номер рамы'),(1,4,'Дарк'),
                              (2,4,'S/N'),(3,9,'ПРОВЕРКА'),(4,2,'S/N'),(5,2,'ID заявки'),
                              (6,10,'ID заявки'),(8,1,'Номер REQ'),(9,0,'S/N')]:
        if not tables[sheet] or get(tables[sheet][0],col)!=heading:
            raise ValueError('Проверь лист '+SHEETS[sheet])
    if not bot or not (get(bot[0],0).isdigit() or get(bot[0],10)=='ID заявки'):
        raise ValueError('Проверь заголовок Заявки бот')
    issues=[]
    def add(category,frame,topic,a,b='',level=1):
        issues.append(dict(category=category,frame=frame,topic=topic,a=a,b=b,level=level))

    def index(rows,name):
        result=defaultdict(list)
        for i,row in enumerate(rows[1:],2):
            sn=serial(get(row,0))
            if sn:
                result[sn].append((i,row))
            elif any(get(row,k) for k in range(1,5)):
                add('Нет рамы','',name,f'Строка {i}',f'{get(row,1)} · {get(row,4)}',2)
        if not result:
            raise ValueError(name)
        return result

    R,V,W=[index(tables[i],SHEETS[i]) for i in (0,1,9)]
    location={}
    active=set()
    for sn in sorted(R.keys()|V.keys()):
        if len(R.get(sn,[]))!=1 or len(V.get(sn,[]))!=1:
            add('Состав парка',sn,'Рама отсутствует или повторяется',
                'Реестр · '+str([i for i,_ in R.get(sn,[])]),'ВВ · '+str([i for i,_ in V.get(sn,[])]),2)
            continue
        (ri,r),(vi,v)=R[sn][0],V[sn][0]
        state,place,lease,ds=[get(r,i) for i in (4,5,7,8)]
        actual=get(v,4).upper()
        location[sn]=actual
        if state=='Активный':
            active.add(sn)
        expected={'Свободен':'СКЛАД','Утилизация':'УТИЛИЗАЦИЯ','Кража':'КРАЖА','ГАИ':'ГАИ'}.get(place)
        if place=='В аренде':
            expected=ds if lease=='Вкусвилл' else lease.upper()
        if not expected or not actual or expected!=actual:
            add(ISSUE,sn,get(v,1) or state,f'Реестр {ri} · {state} · {expected or place or "нет места"}',
                f'ВВ {vi} · {actual or "нет места"} '+get(v,5)[:180],2 if actual.isdigit() or state in ('Активный','Украден') else 1)
        for title,x,y,fmt in [('IoT',1,2,module),('Госномер',2,1,plate)]:
            left,right=get(r,x),get(v,y)
            if fmt(left)!=fmt(right) or (place=='В аренде' and not left):
                add('Идентификаторы',sn,title,f'Реестр {ri} · {left or "нет"}',f'ВВ {vi} · {right or "нет"}',2 if sn in active else 1)
        if len(W.get(sn,[]))!=1:
            add('Мастерская',sn,'Строк в «Общее»',str(len(W.get(sn,[]))))
        else:
            wi,w=W[sn][0]
            if get(w,7) in ('ОЖИДАЕТ РЕМОНТА','В РЕМОНТЕ','НА ПРОВЕРКУ') and actual.isdigit():
                add('Мастерская',sn,'Одновременно в цеху и в аренде',f'Общее {wi} · {get(w,7)}',f'ВВ {vi} · ДС {actual}',2)
    for sn in sorted(W.keys()-R.keys()):
        add('Мастерская',sn,'В «Общее» без рамы в реестре',str([i for i,_ in W[sn]]))
    for data,label,cols in [(R,'Реестр',(1,2)),(V,'ВВ',(2,1))]:
        for col,title,fmt in zip(cols,['IoT','Госномер'],[module,plate]):
            values=defaultdict(set)
            for sn,items in data.items():
                for _,r in items:
                    val=fmt(get(r,col))
                    if val and val not in ('0','250000','НЕТ'):
                        values[val].add(sn)
            for val,sns in values.items():
                if len(sns)>1:
                    add('Повторы номеров','',label+' · '+title+' '+(val[:2]+'-'+val[2:] if title=='IoT' and len(val)==6 else val),' / '.join(sorted(sns)),
                        f'Активных рам · {len(sns & active)}',2 if len(sns & active)>1 else 1)

    matched=defaultdict(list)
    movements=defaultdict(list)
    recent=defaultdict(list)
    for i,r in enumerate(ops[1:],2):
        dt=stamp(get(r,0))
        if dt and dt>now:
            add('Будущие даты',serial(get(r,4)),get(r,1),f'Поставка/вывоз · {i}',get(r,0))
            continue
        if dt and get(r,8)=='ОБРАБОТАНО' and get(r,1) in ('Поставка','Вывоз'):
            dest=get(r,3) if get(r,1)=='Поставка' else 'СКЛАД'
            movements[serial(get(r,4))].append((dt,dest,f'Поставка/вывоз · {i}'))
    def check_time(dt):
        return WAIT if dt and now-timedelta(minutes=15)<=dt<=now else TRANS
    for i,r in enumerate(sw[1:],2):
        dt=stamp(get(r,0))
        if not dt:
            continue
        if dt>now:
            add('Будущие даты',get(r,3),'Замена',f'Замены · {i}',get(r,0))
            continue
        old=serial(get(r,13) or get(r,10) or get(r,3))
        new=serial(get(r,14) or get(r,11) or get(r,6))
        if get(r,9).upper()=='ОБРАБОТАНО':
            store=get(r,2)
            matched[store,old,new].append(dt)
            recent[store].append((dt,old,new,i))
            movements[old].append((dt,'СКЛАД',f'Замены · {i}'))
            movements[new].append((dt,store,f'Замены · {i}'))
        elif dt>=now-timedelta(days=30):
            add(WAIT if check_time(dt)==WAIT else 'Движения',old,'Замена · '+str(i),get(r,0),get(r,9) or 'Нет отметки')
    for i,r in enumerate(trans[1:],2):
        dt=stamp(get(r,0))
        if not dt or dt<now-timedelta(days=30):
            continue
        store,old,new=get(r,4),serial(get(r,5)),serial(get(r,8))
        if any(abs(t-dt)<=timedelta(days=1) for t in matched[store,old,new]):
            continue
        elsewhere=[(ds,j) for ds,items in recent.items() for t,a,b,j in items
                   if ds!=store and a==old and b==new and abs(t-dt)<=timedelta(minutes=2)]
        if len(elsewhere)==1:
            ds,j=elsewhere[0]
            add('Разные ДС в журналах' if check_time(dt)!=WAIT else WAIT,old,get(r,2),
                f'Транзит {i} · ДС {store}',f'Замены {j} · ДС {ds}',2)
            continue
        near=[(a,b,j) for t,a,b,j in recent[store] if abs(t-dt)<=timedelta(minutes=15)
              and (old==a or new==b)]
        if not near:
            different=[(ds,a,b,j) for ds,items in recent.items() for t,a,b,j in items
                       if t==dt and ds!=store and (a==old or b==new)]
            if len(different)==1:
                ds,a,b,j=different[0]
                add('Разные ДС в журналах' if check_time(dt)!=WAIT else WAIT,old,get(r,2),
                    f'Транзит {i} · ДС {store} · {old} → {new}',f'Замены {j} · ДС {ds} · {a} → {b}',2)
                continue
            near=[(a,b,j) for t,a,b,j in recent[store] if t==dt]
        if len(near)==1:
            a,b,j=near[0]
            add('Разные рамы в журналах' if check_time(dt)!=WAIT else WAIT,old,'ДС '+store+' · '+get(r,2),
                f'Транзит {i} · {old} → {new}',f'Замены {j} · {a} → {b}')
        else:
            add(check_time(dt),old,'ДС '+store+' · '+get(r,2),f'Транзит {i} · {get(r,0)}',
                'Отдали '+new+' · нет однозначного совпадения за ±24 ч')
    for sn,history in movements.items():
        if sn not in active or not location.get(sn):
            continue
        dt,dest,label=max(history)
        if not dest or dest==location[sn] or dt<now-timedelta(days=30):
            continue
        if any(t.date()==dt.date() and place==location[sn] and (not t.hour or not dt.hour) for t,place,_ in history):
            continue
        add(WAIT if check_time(dt)==WAIT else 'Последнее движение',sn,label,
            f'{dt:%d.%m.%Y} · ожидалось {dest}',f'ВВ · {location[sn]} '+get(V[sn][0][1],5)[:180])
    for data,col,key,status,label in [(ops,4,1,8,'Поставка/вывоз'),(corr,2,1,9,'Корректировки')]:
        for i,r in enumerate(data[1:],2):
            if get(r,col) and get(r,status).upper() not in ('ОБРАБОТАНО','ИЗМЕНЕНИЙ НЕТ'):
                add('Движения',serial(get(r,col)),get(r,key),f'{label} {i} · {get(r,0)}',get(r,status) or 'Нет отметки обработки')

    opened=list(open_tickets([z,bot,m4]))
    by_bike=defaultdict(list)
    by_id=defaultdict(list)
    for t in opened:
        if t['bike']:
            by_bike[t['store'],t['bike']].append(t)
        by_id[t['uid']].append(t)
    for uid,items in by_id.items():
        if len(items)>1:
            add('Повторы ID','',uid,' / '.join(t['source'] for t in items),level=2)
    for (store,bike),items in by_bike.items():
        if len({t['uid'] for t in items})<2:
            continue
        same=len({re.sub(r'\W+','',t['desc'].casefold()) for t in items})==1
        add(OPEN,'',f'{bike} · ДС {store}', 'Совпадает текст' if same else 'Проверить состав работ',
            '\n'.join(f"{t['uid']} · {t['source']} · {t['created']} · {t['master'] or 'без мастера'} · {t['desc']}" for t in items),2 if same else 1)
    issues.sort(key=lambda x:(-x['level'],x['category'],x['frame']))
    return dict(reg=len(R),vv=len(V),active=len(active),rent=sum(loc.isdigit() for loc in location.values()),
                issues=issues,counts=dict(Counter(x['category'] for x in issues)),opened=opened,
                checked=now.strftime('%d.%m.%Y %H:%M'),ts=time.time())


def load(site):
    client=site.get_gspread_client()
    def batch(book,cols):
        names=[f"'{SHEETS[i]}'!A:{last}" for i,last in cols]
        values=book.values_batch_get(names)['valueRanges']
        if len(values)!=len(names):
            raise ValueError('Incomplete response')
        return [v['values'] for v in values]
    tables=batch(client.open_by_key(REGISTRY),[(0,'I')])
    tables+=batch(client.open_by_key(site.IOT_VEHICLES_SHEET_ID),[(1,'H'),(2,'O'),(3,'Q'),(4,'L')])
    tables+=batch(site.get_sheet_client(),[(5,'L'),(6,'K'),(7,'K'),(8,'L')])
    tables+=batch(client.open_by_key(site.IOT_SOURCE_SHEET_ID),[(9,'H')])
    return summarize(tables,site.get_msk_now().replace(tzinfo=None))


def check_creation(site,data,darks,gos):
    candidates={}
    snapshot=site.read_cache(CACHE) or {}
    def include(uid,store,number,desc):
        if uid and str(store)==darks and plate(number or '')==plate(gos):
            candidates[uid]=str(desc or '')[:120]
    if time.time()-snapshot.get('ts',0)<900:
        for t in snapshot.get('opened',[]):
            include(t['uid'],t['store'],t['bike'],t['desc'])
    for group in (site.get_admin_cache() or {}).get('directions',{}).values():
        for t in group.get('tickets',[]):
            if not t.get('is_done') and t.get('status') not in ('done','supply','pickup'):
                include(t.get('uid'),t.get('darks'),t.get('gos'),t.get('desc'))
    for _,entry,_ in site.operation_journal.pending('admin-ticket',due=False):
        t=entry.get('ticket',{})
        include(t.get('uid'),t.get('darks'),t.get('gos'),t.get('desc'))
    token=fingerprint([darks,plate(gos),sorted(candidates.items())])
    if candidates and data.get('confirmed_duplicates')!=token:
        return dict(success=False,duplicate_token=token,error='Есть открытые заявки на этот велосипед.\n'+
                    '\n'.join(f'{uid} · {desc}' for uid,desc in candidates.items())+'\nСоздать отдельную заявку?')


def refresh(site,force=False):
    with site.data_file_lock('fleet-audit',blocking=False) as locked:
        if not locked:
            return
        old=site.read_cache(CACHE) or {}
        if time.time()-old.get('attempt',0)<(30 if force else 300):
            return
        try:
            data=load(site)
            if old.get('reg') and (data['reg']<old['reg']*.8 or data['vv']<old['vv']*.8):
                raise ValueError('Incomplete fleet')
        except Exception as exc:
            site.logger.warning('Fleet audit unavailable: %s',type(exc).__name__)
            data=dict(old,error='Не удалось сверить все источники. Показан последний успешный результат.')
        data['attempt']=time.time()
        if not site.write_cache(CACHE,data):
            raise IOError('Cannot save fleet audit')


def notices(site,add):
    data=site.read_cache(CACHE) or {}
    if not data:
        return
    if data.get('error') or time.time()-data.get('ts',0)>900:
        add(PATH,'Сверка парка','stale','Сведения о парке устарели')
        return
    for category,count in data['counts'].items():
        if category==WAIT:
            continue
        batch=[(i['frame'],i['topic'],i['a'],i['b']) for i in data['issues'] if i['category']==category]
        add(PATH,'Сверка парка',[category,batch],f'{category} · {count}')


def install(site):
    @site.app.route(PATH,methods=['GET','POST'])
    @site.login_required
    def fleet_audit():
        if session.get('role')!='admin':
            abort(403)
        if request.method=='POST':
            import secrets
            if not secrets.compare_digest(site.csrf_token().encode(),request.form.get('csrf','').encode()):
                abort(403)
            refresh(site,True)
            return redirect(PATH,code=303)
        data=site.read_cache(CACHE) or {}
        return render_template('fleet_audit.html',audit=data,csrf=site.csrf_token(),
                               stale=time.time()-data.get('ts',0)>900),200,{'Cache-Control':'private,no-store'}

    def worker():
        while True:
            try:
                refresh(site)
            except Exception as exc:
                site.logger.warning('Fleet audit: %s',type(exc).__name__)
            time.sleep(60)
    threading.Thread(target=worker,daemon=True,name='fleet-audit').start()
