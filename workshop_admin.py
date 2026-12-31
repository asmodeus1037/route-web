import re
import os, secrets, json
from collections import Counter
from flask import session, request, abort, redirect, render_template
import shop
from shop_cycles import statistics
from field_parts import FIELD_PARTS, LEGACY_FIELD_BEARINGS


def verify(order, items, payload, data, now, actor):
    if now.date().isoformat() < '2027-01-01' and not data.get('checked'):
        return
    if data.get('checked') is not True:
        return 'Подтвердите сверку с накладной'
    if len(items)!=len(payload) or any(type(r.get('qty')) is not int or r['qty']<=0 for r in payload):
        return 'Проверьте артикулы и целые количества'
    plan={r['article']:r['qty'] for r in order['ordered_items']}
    fact={r['article']:r['qty'] for r in items}
    delta={k:fact.get(k,0)-plan.get(k,0) for k in sorted(set(plan)|set(fact)) if plan.get(k)!=fact.get(k)}
    note=str(data.get('note') or '').strip()
    doc=str(data.get('doc') or '').strip()
    if not doc or len(doc)>120 or len(note)>600 or (delta and not note):
        return 'Нужен номер накладной и причина каждого расхождения'
    order.setdefault('checks',[]).append(dict(time=now.isoformat(),actor=actor,doc=doc,note=note,delta=delta,fact=fact))
    return None


def links(site):
    virus={'ПП620110':'Подшипник 6201','АС00012':'Сиденье','УУ000005':'Руль',
           'УУ000007':'Вилка','ХХ000201':'Хомут для зеркал комплект',
           'ЕД000006':'Ось','МК000004':'Крышка мотор-колеса (правая)',
           'МД000003':'Плата датчиков Холла','ТГ000022':'Ручка тормоза с бачком (левая)',
           'СЗ000018':'Фара','ОА00004':'Сигналка'}
    defaults={key('yuanhao',a):v for a,v in virus.items()}
    return site.read_json_if_present(os.path.join(site.CACHE_DIR,'part_links.json'),{'revision':0,'map':defaults})


def key(code,article):
    return json.dumps([code,article],ensure_ascii=False)


def rates(site):
    mapping=links(site)['map']
    buckets={}
    for order in site.load_purchase_orders():
        if order['status']!='Пришло':
            continue
        for item in order.get('workshop_receipt') or []:
            label=mapping.get(key(order['supplier_id'],item['article']))
            if label and (item.get('price') or 0)>0:
                qty,amount=buckets.get(label,(0,0))
                buckets[label]=(qty+item['qty'],amount+item['qty']*item['price'])
    return {label:round(a/q,2) for label,(q,a) in buckets.items() if q>0}


def history_cost(site,entries):
    normalize=lambda x:' '.join(x.casefold().split())
    prices={normalize(n):v for n,v in site.parts_now() if v>0}
    prices.update({normalize(n):v for n,v in rates(site).items()})
    received={}
    for o in site.load_purchase_orders():
        if o['status']=='Пришло':
            for r in o.get('workshop_receipt') or []:
                if (r.get('price') or 0)>0:
                    name=normalize(r['name'])
                    qty,amount=received.get(name,(0,0))
                    received[name]=(qty+r['qty'],amount+r['qty']*r['price'])
    prices.update({k:a/q for k,(q,a) in received.items() if q})
    lines=[]
    for e in entries:
        if normalize(e['text']) in ('без запчастей','нет','-'):continue
        for text in re.split(r'\s*[;\n]+\s*|(?<=\))\s*,\s*',e['text']):
            if not text.strip():continue
            match=re.fullmatch(r'(.+?)\s*(?:\([xх×]\s*(\d+)\)|[×хx]\s*(\d+))',text.strip(),re.I)
            name=match[1].strip() if match else text.strip()
            qty=int(match[2] or match[3]) if match else None
            price=prices.get(normalize(name))
            lines.append(dict(time=e['date'],part=name,qty=qty,amount=round(price*qty,2) if price and qty else None))
    return dict(lines=lines,total=round(sum(r['amount'] or 0 for r in lines),2),missing=sum(r['amount'] is None for r in lines))


def cost(site,sn,entries):
    prices=rates(site)
    result=dict(total=0,missing=0,lines=[],history=history_cost(site,entries))
    for m in site.workshop_consumption(bool(site.app.config['SHOP_PILOT'])):
        if str(m.get('sn','')).strip().upper()!=sn.strip().upper():
            continue
        price=m.get('estimate_price') or prices.get(m['part'])
        amount=round(price*m['qty'],2) if price else None
        result['lines'].append(dict(part=m['part'],qty=m['qty'],amount=amount,time=m['time']))
        if amount is None:
            result['missing']+=m['qty']
        else:
            result['total']+=amount
    result['total']=round(result['total'],2)
    return result


def install(site):
    app=site.app
    app.config['SHOP_ALIASES']=lambda:links(site)['map']
    app.config['SHOP_ESTIMATES']=lambda:rates(site)

    @app.route('/shop/board')
    @site.login_required
    def workshop_board():
        if session.get('role') not in shop.REVIEWERS:
            abort(403)
        state=shop.load_state()
        now=site.get_msk_now()
        month=now.strftime('%Y-%m')
        people=statistics(state,month)
        rows=[(shop.shop_status(b),b) for b in state['bikes'] if shop.shop_status(b) in shop.STATUSES]
        counts=Counter(s for s,b in rows)
        today=sum(e['new']=='СВОБОДЕН' and e['timestamp'].startswith(now.date().isoformat()) for e in state['history'])
        return render_template('workshop_overview.html',mode='board',rows=rows,counts=counts,states=shop.STATUSES,
            people=people.values(),today=today,now=now,plan=state.get('plans',{}).get(month,240),
            done=sum(p['approved'] for p in people.values()))

    @app.route('/admin/receipts')
    @site.login_required
    def receipt_board():
        if session.get('role')!='admin':abort(403)
        return render_template('workshop_overview.html',mode='checks',orders=site.load_purchase_orders()),200,{'Cache-Control':'no-store'}

    @app.route('/admin/part-links',methods=['GET','POST'])
    @site.login_required
    def part_links():
        if session.get('role')!='admin':abort(403)
        labels=sorted(set(shop.workshop_parts())|set(FIELD_PARTS)|set(LEGACY_FIELD_BEARINGS)|{n for n,_ in site.parts_now()},key=str.casefold)
        goods={}
        for c in site.load_purchase_catalog():
            for r in c['items']:
                goods[key(c['id'],r['article'])]=(c.get('title',c['id']),r)
        for o in site.load_purchase_orders():
            for r in o['items']:
                goods[key(o['supplier_id'],r['article'])]=(o['supplier'],r)
        if request.method=='POST':
            if not secrets.compare_digest(site.csrf_token().encode(),request.form.get('csrf','').encode()):abort(403)
            k=request.form['key']
            label=request.form['label'].strip()
            if k not in goods or (label and label not in labels):return 'Выбери короткое название из списка',400
            with site.data_file_lock('part-links'):
                d=links(site)
                if str(d['revision'])!=request.form['revision']:return 'Справочник изменился. Обнови страницу.',409
                d.setdefault('history',[]).append(dict(key=k,old=d['map'].get(k),new=label,at=site.get_msk_now().isoformat(),actor=session.get('master_login')))
                if label:d['map'][k]=label
                else:d['map'].pop(k,None)
                d['revision']+=1
                path=os.path.join(site.CACHE_DIR,'part_links.json')
                site._write_json(path+'.tmp',d)
                os.replace(path+'.tmp',path)
            return redirect('/admin/part-links?saved=1',303)
        d=links(site)
        return render_template('workshop_overview.html',mode='links',goods=dict(sorted(goods.items(),key=lambda x:x[0] not in d['map'])),labels=labels,d=d,csrf=site.csrf_token()),200,{'Cache-Control':'no-store'}
