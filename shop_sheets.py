"""Only additive writes to dedicated pilot tabs. No Apps Script or live stock."""
BOOK = '18K6wPDYezCJkFYSn70_GZuWjgm8P6x485rdD50PNoBI'
PREFIX = 'Цех · тест · '
TABS = ['Ремонты','Работы','Запчасти','Проверки','Доработки','Ожидание деталей',
        'Повторы','Перемещения','Замены IoT','Утилизация','План','Журнал','Синхронизация','Копии']
HEADER = ['Дата и время МСК','Рама','Событие','Сотрудник','Мастер','Подробности','Детали / количество',
          'Предыдущий статус','Ремонт','Попытка','ID сотрудника','ID мастера','ID записи']

def setup(book):
    assert book.id == BOOK
    existing = {w.title for w in book.worksheets()}
    requests = []
    for i,tab in enumerate(TABS):
        title = PREFIX+tab
        if title in existing:
            continue
        sid = 712600+i
        area = {'sheetId':sid,'startRowIndex':0,'endRowIndex':1,'startColumnIndex':0,'endColumnIndex':len(HEADER)}
        requests.append({'addSheet':{'properties':{'sheetId':sid,'title':title,
            'gridProperties':{'rowCount':1000,'columnCount':len(HEADER),'frozenRowCount':1,'frozenColumnCount':2},
            'tabColor':{'red':.08,'green':.48,'blue':.65}}}})
        requests.append({'updateCells':{'range':area,'fields':'userEnteredValue',
            'rows':[{'values':[{'userEnteredValue':{'stringValue':v}} for v in HEADER]}]}})
        requests.append({'repeatCell':{'range':area,'fields':'userEnteredFormat','cell':{'userEnteredFormat':{
            'backgroundColor':{'red':.07,'green':.19,'blue':.31},'textFormat':{'bold':True,'foregroundColor':{'red':1,'green':1,'blue':1}},
            'verticalAlignment':'MIDDLE'}}}})
        for axis,a,b,size in [('COLUMNS',0,13,185),('COLUMNS',5,7,360),('COLUMNS',12,13,285),('ROWS',0,1,38)]:
            requests.append({'updateDimensionProperties':{'range':{'sheetId':sid,'dimension':axis,'startIndex':a,'endIndex':b},
                'properties':{'pixelSize':size},'fields':'pixelSize'}})
        requests.append({'setBasicFilter':{'filter':{'range':{'sheetId':sid,'startRowIndex':0,'startColumnIndex':0,'endColumnIndex':13}}}})
    if requests:
        book.batch_update({'requests':requests})

def project(events):
    result={}
    for e in events:
        row=[str(e.get(k) or '') for k in ('time','sn','new','who','master','comment','parts','old',
                                               'repair_id','attempt','actor_id','master_id','uid')]
        for title in (['Копии'] if e['tabs']==['Копии'] else set(['Журнал']+e['tabs'])):
            if title not in TABS or not row[-1]:
                raise ValueError('Некорректная запись')
            result.setdefault(title,[]).append(row)
    return result

def publish(book,events):
    if book.id!=BOOK:
        raise ValueError('Неверный реестр')
    data=project(events)
    sheets={w.title:w.id for w in book.worksheets()}
    if any(sheets.get(PREFIX+t)!=712600+TABS.index(t) for t in data):
        raise ValueError('Не совпали листы мастерской')
    def read():
        areas=["'"+PREFIX+t+"'!A:M" for t in data]
        groups=book.values_batch_get(areas)['valueRanges']
        if len(groups)!=len(data):
            raise ValueError('Нет листа')
        result={}
        for t,group in zip(data,groups):
            rows=group.get('values',[])
            if not rows or rows[0]!=HEADER:
                raise ValueError('Изменились заголовки')
            index={r[-1]:r for r in rows[1:] if len(r)==13}
            if len(index)!=len(rows)-1:
                raise ValueError('Проверьте журнал')
            result[t]=index
        return result
    old=read()
    requests=[]
    for t,rows in data.items():
        missing=[r for r in rows if r[-1] not in old[t]]
        if missing:
            requests.append({'appendCells':{'sheetId':712600+TABS.index(t),'fields':'userEnteredValue',
                'rows':[{'values':[{'userEnteredValue':{'stringValue':v}} for v in row]} for row in missing]}})
    if requests:
        book.batch_update({'requests':requests})
    actual=read()
    if any(actual[t].get(r[-1])!=r for t,rows in data.items() for r in rows):
        raise ValueError('Запись не подтверждена')


def backup_rows(state,day):
    import base64,hashlib,gzip,json
    raw=json.dumps(state,ensure_ascii=False,sort_keys=True).encode()
    digest=hashlib.sha256(raw).hexdigest()
    data=base64.b64encode(gzip.compress(raw,mtime=0)).decode()
    pieces=[data[i:i+32000] for i in range(0,len(data),32000)]
    return [dict(uid=f'backup-{day}-{digest}-{i}',time=day,tabs=['Копии'],new='Снимок мастерской',
                 who='Система',comment=digest,parts=part,attempt=f'{i}/{len(pieces)}') for i,part in enumerate(pieces,1)]


def restore_snapshot(rows):
    import base64,hashlib,gzip,json
    parts=sorted(rows,key=lambda r:int(r[9].split('/')[0]))
    if not parts or any(r[9]!=f'{i}/{len(parts)}' or r[5]!=parts[0][5] for i,r in enumerate(parts,1)):
        raise ValueError('Неполная копия')
    raw=gzip.decompress(base64.b64decode(''.join(r[6] for r in parts)))
    if hashlib.sha256(raw).hexdigest()!=parts[0][5]:
        raise ValueError('Повреждение копии')
    return json.loads(raw)
