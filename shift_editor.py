"""Batch roster edits. Keep the numeric shift for the spreadsheet totals."""
import secrets, json, os
from datetime import date
from flask import request, session, jsonify, abort
from field_schedule import schedule_month_title, field_calendar
from control import fingerprint

MARKS={'1','Ц','НН','Б','В','ОТ',''}
PREFIX='[VB · Цех]'

class Cell(str):
    def __new__(cls,data,row,col,sheet):
        value=data.get('formattedValue','')
        note=data.get('note','')
        shop=note.startswith(PREFIX) and value in ('1','1,0','1.0')
        obj=super().__new__(cls,'Ц' if shop else value)
        obj.note=note[len(PREFIX):].lstrip() if shop else note
        obj.sheet,obj.row,obj.col=sheet,row,col
        obj.raw=data.get('userEnteredValue',{})
        clean={k:v for k,v in data.items() if v}
        if obj.raw.get('numberValue')==1:clean['userEnteredValue']={'numberValue':1}
        obj.rev=fingerprint([sheet,row,col,clean])
        return obj

def snapshot(book,title):
    meta=book.fetch_sheet_metadata(params={'ranges':f"'{title}'!A1:AJ80",'includeGridData':'true',
        'fields':'sheets(properties(sheetId,title),data(rowData(values(formattedValue,note,userEnteredValue))))'})
    sheet=next(s for s in meta['sheets'] if s['properties']['title']==title)
    rows=[]
    for i,r in enumerate(sheet['data'][0]['rowData']):
        cells=r.get('values',[])
        rows.append([Cell(cells[j] if j<len(cells) else {},i,j,sheet['properties']['sheetId']) for j in range(36)])
    return rows

COLORS={'НН':'f9cb9c','Б':'f9cb9c','ОТ':'f9cb9c','В':'d9ead3','Ц':'83bbff','1':'ffffff','':'ffffff'}

def make_edit(cell,mark,note):
    if 'formulaValue' in cell.raw or (not cell.raw and str(cell)):
        raise ValueError('В ячейке формула. Изменение запрещено.')
    color=dict(zip(('red','green','blue'),[v/255 for v in bytes.fromhex(COLORS[mark])]))
    value={'note':(PREFIX+' '+note).strip() if mark=='Ц' else note,
           'userEnteredFormat':{'backgroundColorStyle':{'rgbColor':color}}}
    if mark in ('1','Ц'):value['userEnteredValue']={'numberValue':1}
    elif mark:value['userEnteredValue']={'stringValue':'Н/Н' if mark=='НН' else mark}
    return {'updateCells':{
        'start':{'sheetId':cell.sheet,'rowIndex':cell.row,'columnIndex':cell.col},
        'rows':[{'values':[value]}],'fields':'userEnteredValue,note,userEnteredFormat.backgroundColorStyle'}}

def update(book,cell,mark,note):
    book.batch_update({'requests':[make_edit(cell,mark,note)]})

def install(site):
    def path():
        return site.get_cache_path('shift_history.jsonl')

    @site.app.get('/api/admin/field-schedule/history')
    @site.login_required
    def shift_history():
        if session.get('role')!='admin':abort(403)
        rows=[]
        with site.data_file_lock('schedule-edit'):
            if os.path.exists(path()):
                with open(path(),encoding='utf8') as f:
                    for line in f:
                        r=json.loads(line)
                        if r['person']==request.args.get('person') and r['date'].startswith(request.args.get('month','')):
                            rows.append(r)
        return jsonify(rows=rows[::-1]),200,{'Cache-Control':'no-store'}

    @site.app.post('/api/admin/field-schedule/edit')
    @site.login_required
    def edit_schedule():
        if session.get('role')!='admin':abort(403)
        if not secrets.compare_digest(site.csrf_token().encode(),request.headers.get('X-CSRF','').encode()):abort(403)
        body=request.get_json()
        if not isinstance(body,dict):abort(400)
        changes=body.get('changes',[body])
        if not isinstance(changes,list) or not 1<=len(changes)<=31:abort(400)
        days=[]
        for change in changes:
            if not isinstance(change,dict):abort(400)
            try:day=date.fromisoformat(str(change.get('date')))
            except ValueError:abort(400)
            note=change.get('note','')
            mark=change.get('mark')
            if not isinstance(note,str) or len(note)>500 or note.strip().startswith(PREFIX) or not isinstance(mark,str) or mark not in MARKS or not 2000<=day.year<=2099:abort(400)
            if day in days or (days and day.replace(day=1)!=days[0].replace(day=1)):abort(400)
            days.append(day)
        title=schedule_month_title(day)
        with site.data_file_lock('schedule-edit'):
            try:
                rows=site.schedule_roster(title)
                _,people=field_calendar(rows,[],[],day.replace(day=1),site.get_msk_now().date(),accounts=site.active_accounts())
                matches=[p for p in people if p['key']==body.get('person')]
                if len(matches)!=1:return jsonify(error='Не удалось однозначно найти сотрудника.'),409
                edits,log=[],[]
                for day,change in zip(days,changes):
                    cell=matches[0]['days'][day.day-1]['cell']
                    if not isinstance(cell,Cell) or cell.rev!=change.get('revision'):
                        return jsonify(error=f'{day:%d.%m} уже изменено. Обнови страницу и проверь смены.'),409
                    note=change.get('note','').strip()
                    edits.append(make_edit(cell,change['mark'],note))
                    log.append(dict(date=day.isoformat(),person=body['person'],before=str(cell),after=change['mark'],note=note,
                                    old_note=cell.note,actor=session.get('master_login'),at=site.get_msk_now().strftime('%d.%m.%Y %H:%M')))
                with open(path(),'a',encoding='utf8') as journal:
                    site._roster_book.batch_update({'requests':edits})
                    journal.write(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in log))
                    journal.flush()
                    os.fsync(journal.fileno())
                result=[]
                for item,edit in zip(log,edits):
                    start=edit['updateCells']['start']
                    data=edit['updateCells']['rows'][0]['values'][0]
                    raw=data.get('userEnteredValue',{})
                    formatted=str(next(iter(raw.values()),''))
                    entered={k:v for k,v in data.items() if k!='userEnteredFormat' and v}
                    if formatted:entered['formattedValue']=formatted
                    result.append(dict(date=item['date'],revision=fingerprint([start['sheetId'],start['rowIndex'],start['columnIndex'],entered])))
                return jsonify(ok=True,rows=result)
            except ValueError as e:
                return jsonify(error=str(e)),400
            except Exception:
                site.logger.exception('Изменение графика')
                return jsonify(error='Сохранение не подтверждено. Обнови график перед повтором.'),503
            finally:
                with site._roster_cache_lock:site._roster_rows.pop(title,None)
