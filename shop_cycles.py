from datetime import datetime, timedelta
from collections import defaultdict

def classify(history, sn, taken):
    records=[e for e in history if e.get('sn')==sn]
    previous=next((e for e in reversed(records) if e['new']=='СВОБОДЕН'),None)
    if not previous:
        return None
    sent=next((e for e in reversed(records) if e['new']=='НА ПРОВЕРКУ' and
               e.get('repair_id')==previous.get('repair_id')),previous)
    start=datetime.fromisoformat(sent['timestamp'])
    out=None
    for e in records:
        if e['new'] not in ('НА ДС','ВОЗВРАТ'):continue
        when=datetime.fromisoformat(e['timestamp'])
        if not start<when<=taken:continue
        if e['new']=='НА ДС':
            out=e
        elif out and e['ds']==out['ds']:
            elapsed=when-datetime.fromisoformat(out['timestamp'])
            return previous, ('Ранний возврат' if elapsed<=timedelta(days=7) else 'Новый цикл'),out,e
    return previous,'Нет подтверждённого выезда и возврата',out,None

def statistics(state,month):
    people=defaultdict(lambda:dict(approved=0,reworks=0,pending=0,excluded=0,accepted=0,cases=[],days=set(),minutes=[]))
    seen=set()
    starts={}
    for e in state['history']:
        rid=e.get('repair_id') or e['timestamp']
        if e['new']=='РЕМОНТ':starts[rid]=e['timestamp']
        if not e['timestamp'].startswith(month):continue
        if e['new'] not in ('СВОБОДЕН','НА ДОРАБОТКУ'):continue
        key=e.get('master_id') or e.get('master') or '—'
        p=people[key]
        p['name']=e.get('master') or key
        if e['new']=='НА ДОРАБОТКУ':
            p['reworks']+=1
            p['cases'].append(e)
            continue
        if rid in seen:continue
        seen.add(rid)
        p['accepted']+=1
        case=state.get('cases',{}).get(rid,{})
        verdict=case.get('decision','Новая поломка')
        if verdict=='Новая поломка':
            p['approved']+=1
            p['days'].add(e['timestamp'][:10])
            if rid in starts:
                p['minutes'].append((datetime.fromisoformat(e['timestamp'])-datetime.fromisoformat(starts[rid])).total_seconds()/60)
        elif not verdict:p['pending']+=1
        else:
            p['excluded']+=1
            if verdict=='Некачественный ремонт':
                prev=case['previous']
                q=people[prev.get('master_id') or prev['master']]
                q['name']=prev['master']
                q['reworks']+=1
                q['cases'].append(dict(e,comment=case['note'],who=case['reviewer']))
    return people
