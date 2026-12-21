import os, sys, tempfile, types, unittest
from unittest.mock import patch, Mock
from contextlib import ExitStack

class Workshop(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        tmp=stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ,ROUTE_CACHE_DIR=tmp))
        if os.name=='nt':
            stack.enter_context(patch.dict(sys.modules,fcntl=types.SimpleNamespace(flock=lambda *a:None,LOCK_EX=2,LOCK_NB=4)))
        stack.enter_context(patch('threading.Thread.start'))
        stack.enter_context(patch('requests.sessions.Session.request',side_effect=AssertionError('network')))
        import app, shop
        self.shop=shop
        stack.enter_context(patch.dict(app.app.config,TESTING=True,SHOP_REGISTRY=lambda:[list(__import__('management').REGISTRY_HEADERS),['FRAME','ре111р','25-0001','Монстр','Vanta','Активный']],WORKSHOP_STOCK=lambda pilot:[]))
        stack.enter_context(patch.object(app,'active_accounts',return_value={k:{'role':k} for k in ('shop','shop_admin','admin')}))
        stack.enter_context(app.app.app_context())
        self.c=app.app.test_client()
        self.login('admin')

    def login(self,k):
        with self.c.session_transaction() as s:
            s.update(role=k,authenticated=True,master_name=k,master_login=k,account_id=k,shop_csrf='ok')

    def post(self,path='manage',**kw):
        return self.c.post('/shop/'+path,data=dict(csrf='ok',sn='FRAME',**kw))

    def bike(self):
        return self.shop.find_bike(self.shop.load_state(),'FRAME')

    def cycle(self):
        self.login('admin')
        self.post(action='intake',value='25-0001',note='Тормоз',reopen=(self.bike() or {}).get('revision',0))
        n=self.bike()['revision']
        self.login('shop_admin')
        self.post('take',revision=n)
        self.post('finish',revision=n+1,part_Камера=2,comment='Камера')
        self.post('finish',revision=n+1,part_Камера=2,comment='Камера')
        self.post('approve',revision=n+2,grade='1')
        self.assertEqual(self.bike()['status'],'НА ПРОВЕРКУ')
        self.login('admin')
        self.post('approve',revision=n+2,grade='1')
        self.assertEqual(self.bike()['status'],'СВОБОДЕН')

    def test_return(self):
        self.cycle()
        self.assertEqual(len(self.shop.load_state()['uses']),1)
        self.post(action='dispatch',revision=self.bike()['revision'],value='9096')
        self.cycle()
        state=self.shop.load_state()
        case=state['cases'][self.bike()['repair_id']]
        self.assertEqual(case['reason'],'Ранний возврат')
        for view in ('mine','review','parts','history','movement','cases','queue'):
            self.assertEqual(self.c.get('/shop?view='+view).status_code,200)
        self.post(action='decide',id=case['id'],version=0,value='Некачественный ремонт',note='Возврат')
        people=self.shop.statistics(self.shop.load_state(),case['previous']['timestamp'][:7])
        self.assertEqual((people['shop_admin']['approved'],people['shop_admin']['reworks']),(1,1))
        self.login('shop')
        self.assertEqual(self.post(action='plan',value='100').status_code,403)

    def test_missing_movement(self):
        self.cycle()
        self.cycle()
        case=self.shop.load_state()['cases'][self.bike()['repair_id']]
        self.assertFalse(case['decision'])
        self.assertIn('Нет подтверждённого',case['reason'])

    def test_sync(self):
        self.cycle()
        with patch.object(self.shop,'publish',side_effect=TimeoutError),patch.dict(self.shop.current_app.config,SHOP_CLIENT=Mock()):
            self.shop.sync_once()
        self.assertTrue(self.shop.pending_events(self.shop.load_state()))
        with patch.object(self.shop,'publish'),patch.dict(self.shop.current_app.config,SHOP_CLIENT=Mock()):
            self.shop.sync_once()
        self.assertFalse(self.shop.pending_events(self.shop.load_state()))


    def test_backup(self):
        from shop_sheets import backup_rows,project,restore_snapshot
        self.cycle()
        state=self.shop.load_state()
        state['sample']=os.urandom(60000).hex()
        data=project(backup_rows(state,'2026-12-17'))
        self.assertEqual(list(data),['Копии'])
        self.assertEqual(restore_snapshot(data['Копии']),state)
        with self.assertRaises(ValueError):restore_snapshot(data['Копии'][1:])

    def test_receipt_and_rework(self):
        self.post(action='intake',value='FRAME',note='Тормоз')
        self.login('shop')
        self.post('take',revision=1)
        self.post('wait-parts',revision=2,needed_parts='камера',receipt='abc')
        self.assertTrue(self.c.get('/shop/receipt/abc').json['received'])
        self.post('finish',revision=3,part_Контроллер=1,comment='Контроллер')
        self.login('admin')
        self.assertFalse(self.c.get('/shop/receipt/abc').json['received'])
        self.post('rework',revision=4,comment='Проверить тормоз')
        self.assertFalse(self.bike()['master'])
        self.assertFalse(self.shop.load_state()['uses'])
        self.assertTrue(self.bike()['rework_pending'])

    def test_iot(self):
        self.post(action='intake',value='FRAME',note='IoT')
        self.login('shop')
        self.post('take',revision=1)
        self.post(action='iot',revision=2,note='Нет сигнала',value='25-0001')
        self.assertNotIn('iot_request',self.bike())
        self.post(action='iot',revision=2,note='Нет сигнала',value='25-0022')
        self.assertEqual(self.bike()['iot'],'25-0001')
        self.login('admin')
        self.post(action='accept',revision=3)
        self.assertEqual(self.bike()['iot'],'25-0022')

    def test_lost_reply(self):
        from shop_sheets import publish,TABS,PREFIX,HEADER,BOOK
        self.cycle()
        events=self.shop.pending_events(self.shop.load_state())
        book=Mock(id=BOOK)
        book.worksheets.return_value=[Mock(title=PREFIX+t,id=712600+i) for i,t in enumerate(TABS)]
        storage={t:[HEADER] for t in TABS}
        def read(keys):
            return {'valueRanges':[{'values':storage[k.split("'")[1][len(PREFIX):]]} for k in keys]}
        def append(payload):
            for req in payload['requests']:
                block=req['appendCells']
                storage[TABS[block['sheetId']-712600]].extend([[v['userEnteredValue']['stringValue'] for v in row['values']] for row in block['rows']])
            raise TimeoutError()
        book.values_batch_get.side_effect=read
        book.batch_update.side_effect=append
        with self.assertRaises(TimeoutError):publish(book,events)
        publish(book,events)
        self.assertEqual(book.batch_update.call_count,1)
        self.assertEqual(len(storage['Журнал']),len(events)+1)

    def test_arrival(self):
        client=Mock()
        log=client.return_value.open_by_key.return_value.get_worksheet_by_id.return_value
        log.get.return_value=[['17.12.2026','','17.12.2026','Замены вело','','FRAME','Дарк','9096','Склад']]
        with patch.dict(self.shop.current_app.config,SHOP_CLIENT=client):
            self.assertIn(b'FRAME',self.c.get('/shop/arrivals').data)
            self.post(action='intake',value='FRAME',note='камера',source='1')
            self.assertNotIn(b'FRAME',self.c.get('/shop/arrivals').data)
            self.post(action='intake',value='FRAME',note='камера',source='1')
            self.assertEqual(len(self.shop.load_state()['history']),1)
            self.assertEqual(self.c.get('/shop/source?sn=FRAME').status_code,200)

    def test_mobile_snapshot(self):
        from management import REGISTRY_HEADERS
        rows=[list(REGISTRY_HEADERS)+['Причина вывоза','Мастер ремонта','Выполненные работы','Дата изменения']]
        for sn,account,status in [('A','Активный','ОЖИДАЕТ РЕМОНТА'),('B','ГАИ','ОЖИДАЕТ РЕМОНТА'),
                                  ('C','Активный','НА ПРОВЕРКУ'),('D','Активный','УТИЛИЗАЦИЯ')]:
            rows.append([sn,'','25-0001','Монстр','Vanta',account,'Свободен','',status])
        with patch.dict(self.shop.current_app.config,SHOP_REGISTRY=lambda:rows):
            self.shop.seed_pilot()
            self.assertEqual([b['sn'] for b in self.shop.load_state()['bikes']],['A','C'])
            self.login('shop')
            self.assertIn(b'phone-nav',self.c.get('/shop').data)
            self.c.post('/shop/take',data=dict(sn='A',revision=0,csrf='ok'))
            self.shop.seed_pilot()
            self.assertIn(b'/shop/finish',self.c.get('/shop?view=mine').data)
            self.assertEqual(len(self.shop.load_state()['history']),1)

    def start_repair(self):
        self.post(action='intake',value='FRAME',note='Тормоз')
        self.login('shop')
        self.post('take',revision=1)

    def test_only_one_active(self):
        self.start_repair()
        self.c.post('/shop/take',data=dict(sn='TEST-001',csrf='ok',revision=0))
        self.assertEqual(self.shop.find_bike(self.shop.load_state(),'TEST-001')['status'],'ОЖИДАЕТ РЕМОНТА')
        self.post('wait-parts',revision=2,needed_parts='камера')
        self.c.post('/shop/take',data=dict(sn='TEST-001',csrf='ok',revision=0))
        self.assertEqual(self.shop.find_bike(self.shop.load_state(),'TEST-001')['status'],'РЕМОНТ')

    def test_request_from_parts_and_alert(self):
        self.start_repair()
        self.post(action='iot',revision=2,value='25-0123',note=' ')
        self.assertNotIn('iot_request',self.bike())
        fields=dict(revision=2,part_IoT=1,comment='Модуль',iot='0123',receipt='req')
        self.assertEqual(self.post('finish',**fields).status_code,422)
        self.post('finish',**fields,iot_reason='Обрыв контакта')
        self.assertEqual(self.bike()['iot_request'],'25-0123')
        self.login('admin')
        self.assertEqual(self.c.get('/shop/alerts').json['iot'],1)
        self.assertIn('Обрыв контакта',self.c.get('/shop?view=iot').get_data(as_text=True))
        self.post(action='accept',revision=3)
        self.assertEqual(self.c.get('/shop/alerts').json['iot'],0)
        self.assertEqual(self.bike()['iot'],'25-0123')

    def test_disposal_from_phone(self):
        from io import BytesIO
        self.start_repair()
        self.post('disposal',revision=2,reason='Трещина')
        self.assertEqual(self.bike()['status'],'РЕМОНТ')
        self.post('disposal',revision=2,reason='Трещина',photo=(BytesIO(bytes.fromhex('ffd8ff00ffd9')),'a.jpg'))
        key=self.bike()['disposal_id']
        self.login('admin')
        self.assertEqual(self.c.get('/shop/alerts').json['disposal'],1)
        with self.c.session_transaction() as s:s['management_csrf']='d'
        self.c.post('/admin/registry/disposal/'+key+'/decision',data=dict(csrf='d',decision='approved'))
        self.assertEqual(self.bike()['status'],'УТИЛИЗАЦИЯ')

    def test_supply_order(self):
        self.login('shop')
        for _ in range(2):self.post('supplies',id='a'*32,note='Стяжки')
        self.assertEqual(len(self.shop.needs()),1)
        self.login('admin')
        self.assertEqual(self.c.get('/shop/alerts').json['supplies'],1)
        self.post('supplies',id='a'*32,status='Получено',old='Новая')
        self.assertFalse(self.shop.needs())

    def test_month_phone(self):
        self.login('shop')
        with self.c.session_transaction() as s:s['display_name']='Сева'
        with patch.dict(self.shop.current_app.config,SHOP_SHIFTS=lambda:{'орищенко всеволод':8}):
            body=self.c.get('/shop?view=history').get_data(as_text=True)
            self.assertIn('из 60',body)
            self.assertIn('30%',body)
            self.assertIn('<b>8</b>Смен',body)

    def test_registry_rehearsal(self):
        import management
        client=Mock()
        sheet=client.open_by_key.return_value.get_worksheet_by_id.return_value
        sheet.title='Велосипеды'
        sheet.get.return_value=[list(management.REGISTRY_HEADERS),
            ['FRAME','ре111р','25-0001','Монстр','Vanta','Активный','На ДС','9096','СВОБОДЕН'],
            ['OTHER','','25-0123','','','Активный','На ДС','9999',''],
            ['BUSY','','25-0124','','','Активный','Свободен','','РЕМОНТ']]
        pilot=self.shop.shop_file()
        with patch.dict(self.shop.current_app.config,SHOP_REHEARSAL=True,SHOP_CLIENT=lambda:client):
            self.cycle()
            self.post(action='dispatch',revision=self.bike()['revision'],value='9096')
            self.cycle()
            self.shop.sync_once()
            self.shop.seed_pilot()
            sheet.get.assert_called_once_with('A1:L')
            self.assertEqual(len(client.mock_calls),3)
            self.assertFalse(os.path.exists(pilot))
            state=self.shop.load_state()
            self.assertEqual(state['register']['FRAME'][6:9],['Свободен','','СВОБОДЕН'])
            self.assertEqual(len(state['changes']),len(state['history']))
            self.assertEqual(state['changes'][0]['actor'],'admin')
            self.assertIn('BUSY',state['blocked'])
            self.assertIn('используется',self.shop.ask_iot(state,{},'0123','замена'))
            self.assertIn('СВОБОДЕН',self.c.get('/admin/registry/changes?q=FRAME').get_data(as_text=True))
            self.assertIn('Журнал изменений',self.c.get('/admin/registry').get_data(as_text=True))
            self.login('shop')
            self.assertEqual(self.c.get('/admin/registry/changes').location,'/shop')
        self.assertEqual(self.shop.shop_file(),pilot)

    def test_registry_iot_approval(self):
        import management
        client=Mock()
        sheet=client.open_by_key.return_value.get_worksheet_by_id.return_value
        sheet.title='Велосипеды'
        sheet.get.return_value=[list(management.REGISTRY_HEADERS),
            ['FRAME','','25-0001','','','Активный','Свободен','','ОЖИДАЕТ РЕМОНТА']]
        with patch.dict(self.shop.current_app.config,SHOP_REHEARSAL=True,SHOP_CLIENT=lambda:client):
            self.login('shop')
            self.post('take',revision=0)
            self.post(action='iot',revision=1,note='Нет сигнала',value='25-0022')
            self.assertEqual(management.registry_rows()[0]['IoT'],'25-0001')
            self.login('admin')
            self.post(action='accept',revision=2)
            self.assertEqual(management.registry_rows()[0]['IoT'],'25-0022')
            event=self.shop.load_state()['changes'][-1]
            self.assertEqual(event['fields'],[['IoT','25-0001','25-0022']])
            self.assertEqual(event['actor'],'admin')

    def test_supervisor_today(self):
        self.cycle()
        self.login('shop_admin')
        body=self.c.get('/shop').get_data(as_text=True)
        self.assertIn('Зачтено сегодня <b>1</b>',body)
        self.assertIn('1 / 240',body)
        self.assertNotIn('/shop/arrivals',body)
        self.assertEqual(self.c.get('/shop/arrivals').status_code,403)
        self.assertEqual(self.c.get('/shop?view=movement').status_code,403)
        self.assertEqual(self.post(action='intake',source='1',value='FRAME',note='ремонт').status_code,403)
        self.post('supplies',id='b'*32,note='Краска')
        update=dict(id='b'*32,status='Заказано',old='Новая')
        self.assertEqual(self.post('supplies',**update).status_code,403)
        self.assertNotIn('Изменить статус',self.c.get('/shop?view=supplies').get_data(as_text=True))
        self.login('admin')
        self.assertEqual(self.c.get('/shop/alerts').json['supplies'],1)
        self.assertIn('Краска',self.c.get('/shop?view=supplies').get_data(as_text=True))
        self.post('supplies',**update)
        self.assertEqual(self.c.get('/shop/alerts').json['supplies'],0)
        self.login('shop_admin')
        self.assertIn('Заказано',self.c.get('/shop?view=supplies').get_data(as_text=True))

    def test_delivery_ready(self):
        self.start_repair()
        self.post('wait-parts',revision=2,needed_parts='камера')
        order=dict(received_at=self.shop.datetime.now(self.shop.MSK).isoformat(),
                   status='Пришло',workshop_receipt=[dict(name='Камера',qty=1,article='A')])
        with patch.dict(self.shop.current_app.config,SHOP_ORDERS=lambda:[order]):
            state=self.shop.load_state()
            state['bikes'].append(dict(sn='AB',status='ОЖИДАЕТ ЗАПЧАСТИ',wait_id='next'))
            state['history'].append(dict(state['history'][-1],uid='next',sn='AB'))
            self.assertEqual(self.shop.ready_parts(state),{'FRAME'})
            self.assertIn('Продолжить ремонт',self.c.get('/shop?view=parts').get_data(as_text=True))
            self.login('shop_admin')
            self.assertIn('Запчасти приехали',self.c.get('/shop?view=parts').get_data(as_text=True))
            self.post('parts-ready',revision=3,ready='0')
            self.assertFalse(self.shop.ready_parts(self.shop.load_state()))
            self.post('parts-ready',revision=4,ready='1')
            self.login('shop')
            self.post('take',revision=5)
            self.assertEqual(self.bike()['status'],'РЕМОНТ')

    def test_return_feed(self):
        import shop_rehearsal
        self.shop.load_state()
        row=('u1',self.shop.datetime.now(self.shop.MSK),dict(serial='FRAME',iot='25-0001'),'Руль','admin','9000')
        with patch.dict(self.shop.current_app.config,SHOP_RETURNS=lambda since:[row]):
            shop_rehearsal.sync_returns()
            shop_rehearsal.sync_returns()
        self.assertEqual(self.bike()['status'],'ОЖИДАЕТ РЕМОНТА')
        self.assertEqual(self.bike()['reason'],'Руль')
        self.assertEqual(len(self.shop.load_state()['history']),1)

    def test_mobile_month_and_wait_note(self):
        self.start_repair()
        self.post('wait-parts',revision=2,needed_parts='Камера')
        self.login('shop_admin')
        self.assertEqual(self.c.get('/shop?view=parts').get_data(as_text=True).count('Камера</p>'),1)
        body=self.c.get('/shop?view=history').get_data(as_text=True)
        for label in ('month-board','Выполнение плана','По мастерам','Расход запчастей'):
            self.assertIn(label,body)
        self.assertNotIn('Изменить план',body)
