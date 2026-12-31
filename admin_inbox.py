"""Read-only inbox projections. Acknowledgements are private to each administrator."""
import os, secrets, sqlite3, time, threading
from contextlib import closing
from pathlib import Path
from flask import session,request,abort,jsonify
import control, shop
from management import disposal_path,load_object

def collect(site):
    rows={}
    errors=[]
    def add(path,kind,identity,title):
        key=control.fingerprint([path,kind,identity])
        rows[key]=dict(id=key,path=path,kind=kind,title=str(title)[:220].replace('Даниил','Данил'))
    def ozon():
        path=Path(site.get_cache_path('ozon-links.sqlite3'))
        if not path.exists():return
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            for uid,author,stamp,note in db.execute('SELECT id,author,created,note FROM shopping WHERE done=0 AND token IS NOT NULL ORDER BY id DESC'):
                add('/admin/purchase/ozon','Озон',[uid,stamp],f'{author} · {stamp} · {note}')
    def workshop():
        state=site.read_json_if_present(shop.shop_file(),{})
        for uid,r in state.get('supplies',{}).items():
            if r['status']=='Новая':add('/shop?view=supplies','Расходники',uid,r['master']+' · '+r['note'])
        for b in state.get('bikes',[]):
            sn=b['sn']
            if b.get('iot_request'):add('/shop?view=iot','Замена IoT',[sn,b.get('iot_time'),b['iot_request']],sn)
            if b.get('status')=='НА ПРОВЕРКУ':add('/shop?view=review','Проверка ремонта',[sn,b.get('repair_id'),b.get('attempt')],sn)
            if b.get('status')=='ОЖИДАЕТ ЗАПЧАСТИ':add('/admin/purchase','Нужны детали',[sn,b.get('wait_id')],sn+' · '+b.get('needed_parts',''))
        for uid,r in state.get('cases',{}).items():
            if not r.get('decision'):add('/shop?view=cases','Повтор',uid,r.get('sn',uid))
    def disposal():
        for k,r in load_object(disposal_path()).items():
            if r['state']=='pending':add('/shop/disposal-reviews','Утилизация',k,r.get('sn',k))
    def issues():
        for r in control.outstanding(site.operation_journal):
            path={'phone':'?view=phone','removal':'?view=removal'}.get(r['category'],'')
            add('/admin/control'+path,'Контроль',r.get('key',r['title']),r['title']+' · '+r['error'])
    def corrections():
        for uid,p,_ in site.operation_journal.pending('bike-correction',due=False):
            if time.time()-p['ts']>=900:add('/admin/corrections','Корректировка',uid,uid)
    def ops():
        for r in reversed(site.load_ops()):
            if site.ops_alert_count([r]):
                add('/admin/ops','Операции',[r.get('id') or r.get('uid') or str(r),r.get('remind')],r.get('title') or r.get('text') or r.get('kind') or 'Новое событие')
    def pending():
        for r in site.pending_delivery_rows()[0]:
            if r['kind']=='Уведомление куратору':continue
            add('/admin/pending','Не дошло',[r['uid'],r['master'],r['what']],r['uid']+' · '+r['master']+' · '+r['what'])
    def replacements():
        if site.db.status().get('configured'):
            for uid,state,version in site.db.inbox_replacements():
                add('/admin/replacements','Сверка замен',[uid,state,version],uid)
    def orders():
        for r in site.load_purchase_orders():
            if r['status']=='Заказано':add('/admin/receipts','Ожидает приёмки',[r['id'],r.get('revision',0)],r['id'])
    def tickets():
        for group in (site.get_admin_cache() or {}).get('directions',{}).values():
            for r in group.get('tickets',[]):
                if r.get('uid') and r.get('status') in ('pending','todo','supply','pickup','evacuation','gai') and not r.get('master') and not r.get('assigned_to'):
                    add('/admin','Без мастера',[r['uid'],r.get('darks'),r.get('gos')],str(r['uid'])+' · ДС '+str(r.get('darks','')))
    def fleet():
        import fleet_audit
        fleet_audit.notices(site,add)
    for func in (ozon,workshop,disposal,issues,corrections,ops,orders,tickets,pending,replacements,fleet):
        try:func()
        except Exception:
            site.logger.exception('Ошибка счётчика %s',func.__name__)
            errors.append(func.__name__)
    return rows,errors

_active=(0,None)
_guard=threading.Lock()

def active_count(db):
    global _active
    if time.monotonic()>=_active[0] and _guard.acquire(False):
        def refresh():
            global _active
            try:
                _active=(time.monotonic()+60,db.count_active_tickets())
            except Exception:
                _active=(time.monotonic()+15,None)
            finally:
                _guard.release()
        threading.Thread(target=refresh,daemon=True).start()
    return _active[1]

def install(site):
    recent={}
    lock=threading.Lock()

    @site.app.context_processor
    def inbox_csrf():
        return {'inbox_csrf':site.csrf_token()} if session.get('role')=='admin' else {}

    @site.app.route('/api/admin/inbox',methods=['GET','POST'])
    @site.login_required
    def admin_inbox():
        if session.get('role')!='admin' or not session.get('master_login'):abort(403)
        user=session['master_login']
        path=site.get_cache_path('admin_inbox.json')
        token=site.csrf_token()
        if request.method=='POST':
            if not secrets.compare_digest(request.headers.get('X-CSRF','').encode(),token.encode()):abort(403)
            body=request.get_json()
            if not isinstance(body,dict):abort(400)
            ids=body.get('ids')
            if not isinstance(ids,list) or len(ids)>10000 or not all(isinstance(i,str) and len(i)==64 for i in ids):abort(400)
            with site.data_file_lock('admin-inbox'):
                data=site.read_json_if_present(path,{})
                data[user]=list(dict.fromkeys(data.get(user,[])+ids))[-20000:]
                site._write_json(path+'.tmp',data)
                os.replace(path+'.tmp',path)
        with lock:
            if time.monotonic()>=recent.get('until',0):
                recent.update(snapshot=collect(site),until=time.monotonic()+10)
            rows,errors=recent['snapshot']
        seen=set(site.read_json_if_present(path,{}).get(user,[]))
        return jsonify(items=[v for k,v in rows.items() if k not in seen],errors=errors,csrf=token),200,{'Cache-Control':'private,no-store'}
