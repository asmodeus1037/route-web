"""One-cell roster edits. Keep the numeric shift for the spreadsheet totals."""
import secrets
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
        obj.rev=fingerprint([sheet,row,col,data])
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

def update(book,cell,mark,note):
    if 'formulaValue' in cell.raw or (not cell.raw and str(cell)):raise ValueError('В ячейке формула. Изменение запрещено.')
    value={'note':(PREFIX+' '+note).strip() if mark=='Ц' else note}
    if mark in ('1','Ц'):value['userEnteredValue']={'numberValue':1}
    elif mark:value['userEnteredValue']={'stringValue':'Н/Н' if mark=='НН' else mark}
    book.batch_update({'requests':[{'updateCells':{
        'start':{'sheetId':cell.sheet,'rowIndex':cell.row,'columnIndex':cell.col},
        'rows':[{'values':[value]}],'fields':'userEnteredValue,note'}}]})

def install(site):
    @site.app.post('/api/admin/field-schedule/edit')
    @site.login_required
    def edit_schedule():
        if session.get('role')!='admin':abort(403)
        if not secrets.compare_digest(site.csrf_token().encode(),request.headers.get('X-CSRF','').encode()):abort(403)
        body=request.get_json()
        if not isinstance(body,dict):abort(400)
        try:day=date.fromisoformat(str(body.get('date')))
        except ValueError:abort(400)
        note=body.get('note','')
        mark=body.get('mark')
        if not isinstance(note,str) or len(note)>500 or note.startswith(PREFIX) or not isinstance(mark,str) or mark not in MARKS or not 2000<=day.year<=2099:abort(400)
        title=schedule_month_title(day)
        with site.data_file_lock('schedule-edit'):
            try:
                rows=site.schedule_roster(title)
                _,people=field_calendar(rows,[],[],day.replace(day=1),site.get_msk_now().date(),accounts=site.active_accounts())
                matches=[p for p in people if p['key']==body.get('person')]
                if len(matches)!=1:return jsonify(error='Не удалось однозначно найти сотрудника.'),409
                cell=matches[0]['days'][day.day-1]['cell']
                if not isinstance(cell,Cell) or cell.rev!=body.get('revision'):
                    return jsonify(error='График уже изменён. Обнови страницу и проверь смену.'),409
                update(site._roster_book,cell,mark,note.strip())
                site.logger.info('График %s %s %s → %s, автор %s',body['person'],day,cell,mark,session.get('master_login'))
                return jsonify(ok=True)
            except ValueError as e:
                return jsonify(error=str(e)),400
            except Exception:
                site.logger.exception('Изменение графика')
                return jsonify(error='Нет подтверждения Google. Обнови график перед повтором.'),503
            finally:
                with site._roster_cache_lock:site._roster_rows.pop(title,None)
