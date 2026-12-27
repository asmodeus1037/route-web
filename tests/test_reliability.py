"""Offline regression tests. No production credentials, tables or notifications are used."""
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from flask import session


class ReliabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        setup = ExitStack()
        cls.addClassCleanup(setup.close)
        tmp = setup.enter_context(tempfile.TemporaryDirectory())
        setup.enter_context(patch.dict(os.environ, {'ROUTE_CACHE_DIR': tmp}))
        setup.enter_context(patch('threading.Thread.start'))
        setup.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('unexpected network request')))
        if os.name == 'nt':
            setup.enter_context(patch.dict(sys.modules, {'fcntl': types.SimpleNamespace(
                flock=lambda *args: None, LOCK_EX=2, LOCK_UN=8, LOCK_NB=4)}))
        import app
        cls.site = app

    def setUp(self):
        a = self.site
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        tmp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.folder = Path(tmp)
        self.stack.enter_context(patch.dict(os.environ, {'ROUTE_CACHE_DIR': tmp}))
        self.stack.enter_context(patch.multiple(a, CACHE_DIR=tmp, operation_journal=a.OperationJournal(tmp),
            ACTS_DIR=tmp, TRUNK_FILE=tmp+'/trunks.json', ZEL_FILE=tmp+'/zel.json',
            PARTS_QUEUE_FILE=tmp+'/parts.json', PURCHASE_CART=tmp+'/cart.json', PURCHASE_ORDERS=tmp+'/orders.json'))
        for name in ('mirror_trunks', 'mirror_event', 'mirror_move'):
            self.stack.enter_context(patch.object(a.db, name))
        self.stack.enter_context(patch.object(a, 'parts_now'))
        self.stack.enter_context(patch.object(a, 'field_masters', return_value=['Иван', 'Сергей']))
        self.stack.enter_context(patch.object(a, 'PARTS_SET', {'Камера'}))

    def fleet_fixture(self):
        a = self.site
        book = Mock()
        sheets = {name:Mock() for name in ('Общее','ПОСТАВКА/ВЫВОЗ вело','КОРРЕКТИРОВКИ ВЕЛО')}
        book.worksheet.side_effect = sheets.__getitem__
        book.get_worksheet_by_id.return_value.get.return_value = [
            ['Номер рамы','Гос номер','IoT','Адрес','Дарк'],['123','РЕ123Р','25-0123','','Склад']]
        changes = [['','Тип корректировки','S/N','Новый IOT','Новый ГОС','','','','','ПРОВЕРКА']]
        sheets['КОРРЕКТИРОВКИ ВЕЛО'].get.return_value = changes
        sheets['ПОСТАВКА/ВЫВОЗ вело'].get.return_value = [['','','','','S/N','','','','ПРОВЕРКА']]
        sheets['Общее'].get.return_value = [['S/N','IoT','Гос'],['123','25-0123','РЕ123Р','','','Свободен']]
        self.stack.enter_context(patch.object(a,'get_gspread_client')).return_value.open_by_key.return_value = book
        base = {1:dict(serial='123',gos='РЕ123Р',iot='25-0123',dark='Склад',address=''),
                2:dict(serial='456',gos='РЕ456Р',iot='25-0456',dark='Склад',address='')}
        self.stack.enter_context(patch.object(a,'replacement_inventory',return_value=(base,)))
        return base, changes

    def test_phone_retry(self):
        a = self.site
        self.stack.enter_context(patch.object(a,'active_accounts',return_value={'t':{'role':'master'}}))
        client = a.app.test_client()
        with client.session_transaction() as s:
            s.update(authenticated=True,master_login='t',master_name='Транзит',role='master')
        path = '/master/Транзит/darks/6859/fail/abc'
        headers = {'X-Operation-ID':'foo'}
        mark = self.stack.enter_context(patch.object(a,'mark_bike_missing'))
        self.stack.enter_context(patch.object(a,'maybe_ask_rating'))
        self.assertTrue(client.get(path,headers=headers).json['success'])
        self.assertTrue(client.get(path,headers=headers).json['confirmed'])
        mark.assert_called_once()
        self.assertEqual(client.get(path+'?edited=1',headers=headers).status_code,409)
        self.assertEqual(len(a.operation_journal.pending('phone-issue',due=False)),1)
        self.assertEqual(client.get('/admin/phone-sync').status_code,403)

    def test_phone_legacy(self):
        a = self.site
        self.stack.enter_context(patch.object(a,'active_accounts',return_value={'t':{'role':'master'}}))
        client = a.app.test_client()
        with client.session_transaction() as s:
            s.update(authenticated=True,master_login='t',master_name='Транзит',role='master')
        sheet = self.stack.enter_context(patch.object(a,'get_sheet_client'))
        sheet.return_value.worksheet.return_value.get.return_value = [
            ['','','ID заявки'],['','Транзит','test','','6859','1','АА111А','25-0111','2','АА111А','25-0222','Эвакуация']]
        def send(uid,op,serial):
            return client.post('/master/evacuation/replace',headers={'X-Operation-ID':op,'X-Phone-Legacy':'1'},
                json=dict(uid=uid,master='Транзит',darks_number='6859',
                old_data=dict(serial='1',gos='АА111А',iot='25-0111'),
                new_data=dict(serial=serial,gos='Аа111а',iot='25-0222')))
        self.assertTrue(send('test','a','2').json['confirmed'])
        self.assertEqual(send('test','b','3').status_code,409)
        self.assertEqual(send('211226-32815355','c','2').status_code,409)
        self.assertEqual(sheet.call_count,2)

    def test_supply_conflicts(self):
        a = self.site
        base, changes = self.fleet_fixture()
        row = ['','','','','123','pe123p','25-0123']
        check = a.bike_checks.validate_supply
        check(a,[row],'k')
        with self.assertRaisesRegex(ValueError,'занят'):
            check(a,[row[:5]+['pe456p',row[6]]],'k')
        with self.assertRaisesRegex(ValueError,'Повтор'):
            check(a,[row,row],'k')
        base[1].update(address='Склад',dark='9000')
        with self.assertRaisesRegex(ValueError,'9000'):
            check(a,[row],'k')
        base[1].update(dark='Склад')
        changes.append(['','Изменить ГОС','456','','РЕ123Р'])
        with self.assertRaisesRegex(ValueError,'не завершена'):
            check(a,[row],'k')

    def test_correction_search_old_plate(self):
        a = self.site
        base,_ = self.fleet_fixture()
        client = a.app.test_client()
        self.stack.enter_context(patch.object(a,'active_accounts',return_value={'owner':{'role':'admin'}}))
        with client.session_transaction() as s:
            s.update(authenticated=True,master_login='owner',role='admin',management_csrf='abc')
        path='/admin/corrections'
        book=a.get_gspread_client.return_value.open_by_key.return_value
        book.values_get.return_value={'values':[
            ['','','','','S/N','ГОС после поставки'],['10.06.2026','Вывоз','','','123','РЕ371Р','','','ОБРАБОТАНО']]}
        def find(q):
            return client.post(path,data=dict(step='search',csrf='abc',q=q)).get_data(as_text=True)
        self.assertIn('Найти',client.get(path).get_data(as_text=True))
        self.assertIn('Сейчас',find('ре123р'))
        book.values_get.assert_not_called()
        self.assertIn('Открыть по раме',find('ре371р'))
        self.assertIn('не найден',find('ре999р'))
        base[2]['gos']='РЕ123Р'
        self.assertIn('Найдено велосипедов: 2',find('ре123р'))
        book.worksheet.assert_not_called()
        self.assertEqual(client.get(path+'?history=1').status_code,200)

    def test_correction_flow(self):
        import re
        a = self.site
        base, changes = self.fleet_fixture()
        client = a.app.test_client()
        path = '/admin/corrections'
        self.stack.enter_context(patch.object(a,'active_accounts',return_value={'owner':{'role':'admin'}}))
        with client.session_transaction() as s:
            s.update(authenticated=True,master_login='owner',role='admin',management_csrf='abc')
        def post(**fields):
            return client.post(path,data=dict(csrf='abc',**fields))
        def preview(iot):
            return post(step='preview',sn='123',action='Изменить IOT',iot=iot,reason='Замена').get_data(as_text=True)
        self.assertIn('IoT занят',preview('0456'))
        token = re.search('name="token" value="([^"]+)"',preview('0457')).group(1)
        write = self.stack.enter_context(patch.object(a,'append_identified_rows'))
        base[1]['dark']='9000'
        self.assertIn('изменились',post(step='send',token=token).get_data(as_text=True))
        write.assert_not_called()
        base[1]['dark']='Склад'
        self.assertEqual(post(step='send',token=token).status_code,302)
        _, rows, key, col = write.call_args.args
        self.assertEqual(rows[0][1:],['Изменить IOT','123','25-0457','','Замена'])
        self.assertEqual(col,13)
        changes.append(rows[0]+['']*6+[key+':1'])
        self.assertEqual(post(step='send',token=token).status_code,302)
        write.assert_called_once()

    def test_ozon_catalog_from_admin(self):
        a = self.site
        client = a.app.test_client()
        path = '/admin/purchase/ozon'
        self.stack.enter_context(patch.object(a, 'active_accounts', return_value={'owner': {'role': 'admin'}}))
        with client.session_transaction() as state:
            state.update(authenticated=True, master_login='owner', role='admin')
        page = client.get(path)
        self.assertEqual(page.status_code, 200)
        from html.parser import HTMLParser

        class TokenParser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                fields = dict(attrs)
                if tag == 'input' and fields.get('name') == 'csrf':
                    self.token = fields['value']

        parser = TokenParser()
        parser.feed(page.get_data(as_text=True))

        def post(action, **fields):
            return client.post(path, data=dict(action=action, csrf=parser.token, **fields))

        self.assertEqual(post('category', name='Краска').status_code, 303)
        self.assertEqual(post('category', name='Расходники').status_code, 303)
        self.assertEqual(post('product', name='Матовая', category=1, url='https://ozon.ru/t/abc').status_code, 303)
        self.assertEqual(post('delete_category', id=1).status_code, 400)
        self.assertEqual(post('product', id=1, category=2, name='Эмаль', url='https://www.ozon.ru/product/42/').status_code, 303)
        self.assertIn('href="https://www.ozon.ru/product/42/" target="_blank"', client.get(path).get_data(as_text=True))
        self.assertEqual(post('delete_category', id=1).status_code, 303)
        self.assertEqual(post('delete_product', id=1).status_code, 303)
        self.assertNotIn('Эмаль', client.get(path).get_data(as_text=True))

    def test_shared_shopping_list(self):
        a = self.site
        path = str(self.folder / 'ozon-links.sqlite3')
        catalog = a.ozon_links.catalog
        catalog(path, dict(action='category', name='Краски'))
        catalog(path, dict(action='product', category='1', name='Матовая', url='https://ozon.ru/t/a',
                           links='https://ozon.ru/t/b'))
        catalog(path, dict(action='favorite', id='1', value='1'))
        catalog(path, dict(action='buy', id='1', qty='3'))
        for _ in range(2):
            catalog(path, dict(token='a'*32, note='Стяжки 200 мм'), 'Иван', '17.12.2026 10:00', master=True)
        cats, orders = catalog(path)
        item = cats[0]['products'][0]
        self.assertEqual((item['favorite'], item['qty'], item['links']), (1, 3, ['https://ozon.ru/t/b']))
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['author'], 'Иван')
        self.assertFalse(catalog(path, actor='Сергей', master=True))
        with a.app.test_request_context('/admin/purchase/ozon?view=buy'):
            session.update(authenticated=True, role='admin')
            self.assertIn('Стяжки 200 мм', a.admin_purchase_ozon()[0])
        catalog(path, dict(action='done', id=orders[0]['id']))
        catalog(path, dict(action='done', id=item['entry']))
        self.assertTrue(catalog(path, actor='Иван', master=True)[0]['done'])
        self.assertFalse(catalog(path)[1])
        self.assertIsNone(catalog(path)[0][0]['products'][0]['entry'])

    def test_queue_recovers_after_file_loss_preserving_order_and_time(self):
        a = self.site
        for kind in ('assign', 'done'):
            a.add_to_queue({'type':kind, 'uid':'A', 'operation_id':kind, 'row_index':9, 'source':'Заявки',
                            'data':{'master':'Иван'}})
        tasks = a.read_queue()['tasks']
        self.assertEqual([row['type'] for row in tasks], ['assign', 'done'])
        Path(a.get_queue_path()).unlink()
        self.assertEqual(a.read_queue()['tasks'], tasks)
        self.assertEqual(a.task_acceptance_time(tasks[1]), tasks[1]['data']['accepted_at'])
        a.operation_journal.complete_many('queue', [task['qid'] for task in tasks])
        a.add_to_queue(dict(tasks[1]))
        self.assertEqual(a.read_queue()['tasks'], [])

    def test_unreadable_queue_does_not_replace_previous_results(self):
        a = self.site
        f = Path(a.get_queue_path())
        f.write_text('broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            a.add_to_queue({'uid':'A', 'row_index':2, 'type':'done'})
        self.assertEqual(f.read_text(), 'broken')

    def test_write_targets_live_uid_and_skips_duplicate_uid(self):
        a = self.site
        book = Mock()
        book.values_batch_get.return_value = {'valueRanges':[{'values':[['ID'], ['other'], ['A'], ['B'], ['B']]},{},{}]}
        with patch.object(a, 'get_sheet_client', return_value=book):
            skipped = a.apply_queue_to_sheets([{'qid':uid,'uid':uid,'row_index':2,'source':'Заявки','type':'done'} for uid in 'AB'])
        self.assertEqual(skipped, {'B'})
        updates = book.values_batch_update.call_args.kwargs['body']['data']
        self.assertEqual([row['range'] for row in updates], ["'Заявки'!H3"])

    def test_incomplete_sheet_read_aborts_reconciliation(self):
        a = self.site
        book = Mock()
        book.worksheet.side_effect = [Mock(get_all_values=lambda:[['']*10+['ID']]), ConnectionError('offline')]
        with patch.object(a, 'flush_queue'), patch.object(a, 'get_sheet_client', return_value=book), \
                patch.object(a,'load_darks_reference',return_value={}), patch.object(a,'get_bike_type_by_gos_map',return_value={}), \
                patch.object(a.db,'reconcile_from_sheet') as reconcile:
            with self.assertRaises(ConnectionError):
                a.reconcile_from_google()
            reconcile.assert_not_called()

    def test_curator_cannot_edit_number_shared_with_another_sheet(self):
        a = self.site
        uid = '011226-1234'
        row = ['9000', 'Электровелосипед', 'Тормоз', 'РЕ100Р', 'Куратор', '01.12.2026 10:00', '', '', '', '', uid]
        book = Mock()
        sheet = book.worksheet.return_value
        sheet.get.return_value = [row]
        form = {'uid': uid, 'darks': '9000', 'username': 'Куратор', 'action': 'append', 'previous': 'Тормоз', 'addition': 'Камера'}
        with a.app.test_request_context(method='POST', json=form), patch.object(a, 'bot_hook_ok', return_value=True), \
                patch.object(a, 'get_sheet_client', return_value=book), patch.object(a, 'find_cached_ticket', return_value=None):
            book.values_batch_get.return_value = {'valueRanges': [{'values': [['ID'], [uid]]}, {'values': [[uid]]}, {}]}
            self.assertEqual(a.app.make_response(a.api_curator_ticket_edit()).status_code, 409)
            sheet.update.assert_not_called()
            book.values_batch_get.return_value = {'valueRanges': [{}, {'values': [[uid]]}, {}]}
            self.assertEqual(a.api_curator_ticket_edit().get_json()['state'], 'saved')
            self.assertEqual(sheet.update.call_args.kwargs['range_name'], 'C1')

    def test_admin_sees_duplicate_rows_with_open_tickets_first(self):
        a = self.site
        record = {'source': 'Заявки бот', 'row': 1, 'status': 'done', 'darks': '9000'}
        a.write_cache('ticket_conflicts.json', {'conflicts': {
            'closed-number': [record, dict(record, row=2)],
            'open-number': [record, dict(record, row=3, status='pending')],
        }})
        with a.app.test_request_context('/admin/pending'), patch.object(a, 'pending_delivery_rows', return_value=([], '', '')):
            session.update(authenticated=True, role='admin')
            page = a.admin_pending()
        self.assertLess(page.index('open-number'), page.index('closed-number'))
        self.assertIn('строка 3', page)

    def test_headerless_bot_and_duplicate_numbers_across_sources(self):
        a = self.site
        header = [''] * 10 + ['ID заявки']
        uid = '011226-1234'
        repeated = '011226-5678'
        def make_row(number, status):
            return ['9000', 'Багажник', 'Поломка', '', '', '01.12.2026 10:00', '', status, '', '', number]
        sheets = [
            [header, make_row(repeated, 'Выполнено')],
            [make_row(uid, 'В работе'), make_row(repeated, 'В работе')],
            [['', 'Номер REQ']],
        ]
        book = Mock()
        book.worksheet.side_effect = [Mock(get_all_values=Mock(return_value=rows)) for rows in sheets]
        book.values_batch_get.return_value = {'valueRanges': [
            {'values': [['ID заявки'], [repeated]]}, {'values': [[uid], [repeated]]}, {'values': [['Номер REQ']]}]}
        duplicates = {}
        with patch.object(a, 'get_sheet_client', return_value=book), patch.object(a, 'attach_iot'), \
                patch.object(a, 'load_darks_reference', return_value={}), patch.object(a, 'get_bike_type_by_gos_map', return_value={}):
            tickets = a.read_ticket_sheets(strict=True, duplicates=duplicates)
            skipped = a.apply_queue_to_sheets([
                {'uid': number, 'qid': number, 'type': 'done', 'source': 'Заявки бот', 'row_index': 99}
                for number in (uid, repeated)])
        self.assertEqual([(t['uid'], t['row_index']) for t in tickets], [(uid, 1)])
        self.assertEqual([(t['source'], t['row'], t['status']) for t in duplicates[repeated]],
                         [('Заявки', 2, 'done'), ('Заявки бот', 2, 'pending')])
        self.assertEqual(a.read_cache('ticket_conflicts.json')['conflicts'], duplicates)
        self.assertEqual(skipped, {repeated})
        updates = book.values_batch_update.call_args.kwargs['body']['data']
        self.assertEqual([update['range'] for update in updates], ["'Заявки бот'!H1"])

    def test_stock_charge_and_both_transfer_legs_survive_retry(self):
        a = self.site
        a.save_trunks({'Иван':{'Камера':4}})
        args = ('Иван', [{'name':'Камера','qty':1}], 'A')
        with patch.object(a, 'drain_trunk_moves', side_effect=OSError):
            with self.assertRaises(OSError):
                a.spend_parts(*args, operation_id='repair-a')
        self.assertTrue(a.spend_parts(*args, operation_id='repair-a')[0])
        self.assertEqual(a.trunk_qty('Иван','Камера'),3)
        form = {'action':'transfer','part':'Камера','qty':'2','to':'Сергей','transfer_id':'a'*32}
        with a.app.test_request_context(method='POST',data=form), patch.object(a,'guard_shift',return_value=None):
            session.update(authenticated=True, master_name='Иван')
            for _ in range(2):
                self.assertEqual(a.master_trunk('Иван').status_code,302)
        self.assertEqual(a.trunk_qty('Иван','Камера'),1)
        self.assertEqual(a.trunk_qty('Сергей','Камера'),2)
        self.assertEqual(len({m['move_id'] for m in a.parts_log()}),3)

    def test_warehouse_unavailable_and_refill_repeat(self):
        a = self.site
        with patch.object(a,'get_sheet_client',side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                a.change_zelenograd('Камера',3)
        self.assertFalse(Path(a.TRUNK_FILE).exists())
        a.save_trunks({'_zelenograd':{'Камера':7,'Обод':4,'_loaded':1}})
        with a.app.test_request_context(method='POST', data={'part':'Камера','qty':'2','take':'Камера',
                'source':'zelenograd','load_id':'b'*32}), patch.object(a,'guard_shift',return_value=None):
            session.update(authenticated=True, master_name='Иван')
            for _ in range(2):
                self.assertEqual(a.master_trunk('Иван').status_code,303)
        self.assertEqual(a.trunk_qty('Иван','Камера'),2)
        self.assertEqual(a.load_trunks()['_zel_dirty'],{'Камера':5})
        self.assertEqual(a.load_zelenograd()['Обод'],4)

    def test_daniil_is_field_master_with_verified_report(self):
        from field_schedule import field_calendar
        day = datetime(2026, 12, 16).date()
        schedule = [['ФИО'] + [f'{n}.12' for n in range(1, 32)], ['Кочемазов Даниил'] + ['1'] * 31]
        reports = [('16.12.2026', 'Даниил', '10:00', '20:00')]
        _, people = field_calendar(schedule, reports, [], day.replace(day=1), day, team='field')
        self.assertEqual(people[0]['days'][15]['state'], 'report')
        sheet = Mock(title='Дебрифы мастеров')
        item = dict(date='2026-12-16', master='Даниил', start='10:00', end='20:00', mileage='112')
        sheet.get.return_value = [['', 'Иван', 46372, 10/24, 20/24, 82],
                                  ['', 'Даниил', 46372, 11/24, 21/24, 120]]
        with self.assertRaisesRegex(ValueError, 'строка 3'):
            self.site.shift_sheet_match(sheet, item, debrief=True)
        sheet.get.return_value[1][3:] = [10/24, 20/24, 112]
        self.assertTrue(self.site.shift_sheet_match(sheet, item, debrief=True))

    def test_load_without_supplier_selection(self):
        a = self.site
        self.stack.enter_context(patch.object(a, 'guard_shift', return_value=None))
        self.stack.enter_context(patch.object(a, 'drain_trunk_moves'))
        self.stack.enter_context(patch.object(a, 'workshop_consumption', return_value=[]))
        a.save_purchase_orders([{'supplier_id':'s','workshop_receipt':[{'article':'X','name':'Камера','qty':3}]}])
        for token in ['a', 'a', 'b']:
            form = dict(part='Камера', take='Камера', qty='2', source='ceh', load_id=token*32)
            with a.app.test_request_context(method='POST', data=form):
                session.update(authenticated=True, master_name='Иван')
                self.assertEqual(a.master_trunk('Иван').status_code, 303)
        data = a.load_trunks()
        self.assertEqual(data['Иван']['Камера'], 4)
        self.assertEqual(a.workshop_stock()[0]['qty'], 1)
        self.assertEqual(len(data['_unmatched_issues']), 1)
        with a.app.test_request_context('/admin/zelenograd?warehouse=ceh'):
            session.update(authenticated=True, role='admin')
            self.assertIn('ожидает списания', a.admin_zelenograd())

    def test_workshop_counts_article_issues_and_service_consumption(self):
        a = self.site
        a.save_purchase_orders([{'supplier_id':'s','workshop_receipt':[{'article':'X','name':'Камера','qty':9}]}])
        key = json.dumps(['s','X'])
        with patch.object(a,'workshop_consumption',return_value=[{'article_key':key,'qty':3}]):
            self.assertEqual(a.workshop_stock({'_workshop_issued':{key:2}})[0]['qty'],4)

    def test_purchase_replay_after_failure_to_clear_cart(self):
        a = self.site
        a.save_purchase_cart({'yuanhao':{'X':2},'_order_keys':{'yuanhao':'key'}})
        with a.app.test_request_context(method='POST',json={'catalog':'yuanhao','attempt':'once','expected':{'X':2}}), \
                patch.object(a,'purchase_catalog_by_id',return_value={'items':[{'article':'X','price':5}]}):
            session.update(authenticated=True, role='admin')
            with patch.object(a,'save_purchase_cart',side_effect=OSError):
                with self.assertRaises(OSError):
                    a.api_purchase_order()
            identifier = a.load_purchase_orders()[0]['id']
            self.assertEqual(a.api_purchase_order().json['order']['id'],identifier)
            self.assertEqual(len(a.load_purchase_orders()),1)
            self.assertEqual(a.load_purchase_cart()['yuanhao'],{})

    def test_iot_resumes_only_failed_sheet(self):
        a = self.site
        item = {'old_iot':'25-0001','new_iot':'25-0002','frame_number':'frame'}
        a.save_iot_bag({'bag':[{'iot':'25-0002'}]})
        a.operation_journal.register('iot','r',item)
        with patch.object(a,'write_iot_report',return_value=True) as report, \
                patch.object(a,'update_iot_source_column_j',side_effect=[False,True]):
            with self.assertRaises(ValueError):
                a.deliver_iot_operation('r',item)
            self.assertEqual(len(a.get_iot_bag()['bag']),1)
            a.retry_iot_operations()
            report.assert_called_once()
        self.assertEqual(a.operation_journal.get('iot','r')[1],'done')
        self.assertEqual(a.get_iot_bag()['bag'],[])
        self.assertEqual(len(a.get_iot_history()['history']),1)

    def test_transport_failure_resume_and_conflicting_replay(self):
        a = self.site
        body = {'qty':2}
        with a.app.test_request_context(), patch.object(a,'finish_transit_ticket') as close, \
                patch.object(a,'append_operation_summary') as summary, \
                patch.object(a,'append_repair_operation',side_effect=[ConnectionError('offline'),None]) as repair:
            self.assertTrue(a.accept_transit_result('Транзит',{'uid':'A','darks':'1234'},body,'Поставка',2,4).json['success'])
            a.retry_transit_results()
            self.assertEqual(a.operation_journal.get('transit','A')[1], 'pending')
            a.operation_journal.mark('transit','A','pending')
            a.retry_transit_results()
            self.assertTrue(a.transit_result_receipt('A',{},'Поставка','supply',body,'Транзит').json['success'])
            self.assertEqual(a.transit_result_receipt('A',{},'Поставка','supply',{'qty':1},'Транзит')[1],409)
            self.assertEqual(a.transit_result_receipt('B',{},'Поставка','supply',body,'Транзит')[1],503)
            close.assert_called_once()
            summary.assert_called_once()
            self.assertEqual(repair.call_count,2)
            self.assertEqual(a.operation_journal.get('transit','A')[1],'done')

    def test_shift_resumes_missing_destination(self):
        a = self.site
        item = {'master':'Иван','date':'2026-12-13'}
        with a.app.test_request_context(), patch.object(a,'save_shift_report_item'), patch.object(a.db,'save_shift_report'), \
                patch.object(a,'append_shift_sheet') as sheet, patch.object(a,'append_shift_debrief',side_effect=[OSError,None]) as debrief:
            a.finish_shift_report('Иван',item)
            self.assertEqual(len(a.pending_shift_items()),1)
            a.retry_pending_shifts()
            self.assertEqual(a.pending_shift_items(),[])
            sheet.assert_called_once()
            self.assertEqual(debrief.call_count,2)

    def test_clock_and_midnight_route(self):
        a = self.site
        self.assertEqual(a.parse_created_date('13.12.2026 23:55').utcoffset(), timedelta(hours=3))
        self.assertIsNone(a.parse_created_date('31.11.2026 23:55'))
        with patch.object(a, 'get_msk_now', return_value=a.parse_created_date('13.12.2026 12:00:19')):
            self.assertEqual(a.get_hours_since('13.12.2026 12:00:19'), 0)
            self.assertEqual(a.get_hours_since('13.12.2026 12:15:00'), 0)
        at = datetime(2026,12,13,23,55)
        events = [dict(uid='A', master='Иван', kind='repair', priority=p, at=t) for p,t in
                  [(3,at),(1,at+timedelta(minutes=10)),(3,at+timedelta(days=3))]]
        self.assertEqual(sorted(day for _,day,_ in a.route_outcomes(events)),['2026-12-13','2026-12-16'])

    def test_assignment_handler_takes_one_nonrecursive_lock(self):
        a = self.site
        held = set()
        @contextmanager
        def lock(name):
            self.assertNotIn(name, held)
            held.add(name)
            try:
                yield True
            finally:
                held.remove(name)
        with a.app.test_request_context(method='POST',json={'changes':[{'uid':'A','master':'Иван'}]}), \
                patch.object(a,'data_file_lock',lock), patch.object(a,'save_master_assignments',return_value=1) as save, \
                patch.object(a,'refresh_master_cache'):
            session.update(authenticated=True, role='admin')
            self.assertEqual(a.api_batch_update().json['updated'],1)
            save.assert_called_once()

    def test_report_time_and_repair_count_exclude_assignment(self):
        a = self.site
        tasks = [dict(uid='A',qid='op-a',type=k,data={'accepted_at_iso':'2026-12-13T23:59:00+03:00'})
                 for k in ('assign','done')]
        self.assertEqual(a.report_tasks_of(tasks),[tasks[1]])
        self.assertEqual(a.swap_accepted_at(tasks[1]).strftime('%d %H:%M'),'13 23:59')
        at = datetime(2026,12,13,16,30)
        events = [dict(uid=uid, kind=kind, at=at, master='Иван', priority=3)
                  for uid,kind in [('A','repair'),('A','repair'),('B','missing'),('C','replacement'),('D','followup')]]
        with patch.object(a,'field_stat_events',return_value=(events,None)):
            self.assertEqual(a.shift_outcome_counts('Иван','2026-12-13'),
                             {'closed_count':2, 'missing_count':1, 'followup_count':1})

    def test_partial_report_history_is_repaired_on_repeat(self):
        a = self.site
        row = dict(uid='A',parts='нет',accepted_at='2026-12-13 13:15:03',report_key='event:A')
        with patch.object(a,'find_cached_ticket',return_value={'created':'13.12.2026 12:15'}):
            with patch.object(a,'remember_work',side_effect=OSError):
                with self.assertRaises(OSError):
                    a.append_master_history('Иван','done',row)
            for _ in range(2):
                a.append_master_history('Иван','done',row)
        self.assertEqual(len(a.read_cache('history_Иван.json')['items']),1)
        self.assertEqual(len(a.work_history_items()),1)
        self.assertEqual(a.work_history_items()[0]['hours'],1)

    def test_m4_accepts_fourteen_columns_and_requires_known_header(self):
        a = self.site
        main = Mock(get_all_values=lambda:[['']*10+['ID заявки']])
        m4 = Mock(get_all_values=lambda:[['','Номер заявки'],['','A','','','9000 store','','','','','','','В работе','','Иван']])
        book = Mock()
        book.worksheet.side_effect = [main,main,m4]
        with patch.object(a,'get_sheet_client',return_value=book), patch.object(a,'attach_iot'), \
                patch.object(a,'load_darks_reference',return_value={}),patch.object(a,'get_bike_type_by_gos_map',return_value={}):
            result = a.read_ticket_sheets(strict=True)
        self.assertEqual([(t['uid'],t['master']) for t in result],[('A','Иван')])
        with self.assertRaises(ValueError):
            a.ticket_header_rows([['','Описание']],'Импорт М4',1)

    def test_stale_replacement_tab_cannot_archive_or_change_numbers(self):
        a = self.site
        record = {'task':{'uid':'A'}, 'review':{'version':'latest'}, 'sent':False}
        for action in ['archive','check','send']:
            with self.subTest(action=action), a.app.test_request_context(method='POST',
                    data={'csrf':'csrf','action':action,'version':'old'}), patch.object(a,'csrf_token',return_value='csrf'), \
                    patch.object(a.db,'replacement_reviews',return_value=[record]),patch.object(a.db,'save_replacement_review') as save:
                session.update(authenticated=True,role='admin')
                self.assertEqual(a.review_replacement('A').status_code,303)
                save.assert_not_called()

    def test_supplier_rows_confirmed_after_connection_break(self):
        a = self.site
        markers = ['ID операции']
        sheet = Mock(col_count=8)
        sheet.col_values.side_effect = lambda _, **kw: list(markers)
        def append(rows, **kwargs):
            markers.extend(row[-1] for row in rows)
            raise ConnectionError
        sheet.append_rows.side_effect = append
        rows = [['x']*7, ['y']*7]
        with self.assertRaises(ConnectionError):
            a.append_identified_rows(sheet,rows,'op1',8)
        a.append_identified_rows(sheet,rows,'op1',8)
        sheet.append_rows.assert_called_once()
        self.assertEqual(markers,['ID операции','op1:1','op1:2'])

    def test_operation_ids_leave_existing_business_columns_untouched(self):
        a = self.site
        for width, column in [(7, 15), (6, 13)]:
            with self.subTest(width=width):
                sheet = Mock(col_count=column)
                sheet.col_values.side_effect = [[], ['ID операции', 'job:1'], ['ID операции', 'job:1'], ['ID операции', 'job:1']]
                row = ['данные'] * width
                a.append_identified_rows(sheet, [row], 'job', column)
                a.append_identified_rows(sheet, [row], 'job', column)
                sheet.update_cell.assert_called_once_with(1, column, 'ID операции')
                sheet.append_rows.assert_called_once()
                self.assertEqual(sheet.append_rows.call_args.args[0], [row + [None] * (column - width - 1) + ['job:1']])
                self.assertEqual(sheet.col_values.call_args_list[0].kwargs, {'value_render_option': 'FORMULA'})

    def test_operation_id_column_with_formula_aborts_before_writing(self):
        a = self.site
        sheet = Mock(col_count=15)
        sheet.col_values.return_value = ['', '=ARRAYFORMULA(A2:A)']
        with self.assertRaisesRegex(ValueError, 'столбец O занят'):
            a.append_identified_rows(sheet, [['данные'] * 7], 'job', 15)
        sheet.update_cell.assert_not_called()
        sheet.append_rows.assert_not_called()

    def test_conflicting_done_form_retained_for_review(self):
        a = self.site
        with a.app.test_request_context(method='POST',data={'parts':'нет'}),patch.object(a,'find_cached_ticket',return_value={'status':'done'}):
            session.update(authenticated=True,master_name='Иван')
            self.assertEqual(a.master_done('Иван','1234','A')[1],409)
            conflicts = a.operation_journal.pending('repair-conflict')
            self.assertEqual(conflicts[0][1]['fields'],{'parts':'нет'})

    def test_notification_with_zero_recipients_stays_in_queue(self):
        a = self.site
        a.notify_dark_event('1234','Текст','A','done')
        response = Mock()
        response.json.side_effect = [{'success':False,'count':0},{'success':True,'confirmed':1,'count':0}]
        with patch.object(a.requests,'post',return_value=response):
            a.retry_notifications()
            [(key, _, error)] = a.operation_journal.pending('notification', due=False)
            self.assertTrue(error)
            a.operation_journal.mark('notification',key,'pending')
            a.retry_notifications()
            self.assertEqual(a.operation_journal.pending('notification', due=False),[])

    def test_document_log_recovers_after_restart(self):
        a = self.site
        payload = {'rows':[['date','Поставка','Vanta','1234','frame','plate','iot']], 'text':'Документ'}
        a.operation_journal.register('document-log','d1',payload)
        with patch.object(a,'append_supply_log',side_effect=[ConnectionError('offline'),None]) as write:
            self.assertFalse(a.deliver_document_log('d1',payload))
            with patch.object(a,'operation_journal',a.OperationJournal(str(self.folder))):
                a.operation_journal.mark('document-log','d1','pending')
                a.retry_document_logs()
                a.retry_document_logs()
                self.assertEqual(a.operation_journal.get('document-log','d1')[1],'done')
            self.assertEqual(write.call_count,2)

    def test_create_admin_ticket_survives_lost_google_reply_and_restart(self):
        a = self.site
        form = {'darks': '9000', 'type': 'Багажник', 'desc': 'Треснул', 'operation_id': 'retry-create'}
        sheet = Mock()
        sheet.acell.return_value.value = '9000'
        rows = []
        sheet.col_values.side_effect = lambda _: [row[10] for row in rows]
        sheet.row_values.side_effect = lambda i: rows[i - 1]
        def append(batch, **kwargs):
            rows.extend(batch)
            raise ConnectionError('Google записал строку, соединение прервалось')
        sheet.append_rows.side_effect = append
        book = Mock()
        book.worksheet.return_value = sheet
        def submit(data):
            with a.app.test_request_context('/api/admin_ticket', method='POST', json=data):
                session.update(authenticated=True, role='admin')
                return a.app.make_response(a.api_admin_ticket())
        with patch.object(a, 'darks_ref', {'9000': {'direction': 'Напр 1'}}), \
                patch.object(a, 'get_sheet_client', return_value=book), \
                patch.object(a, 'find_cached_ticket', return_value=None), patch.object(a, 'publish_new_ticket') as publish:
            response = submit(form).get_json()
            self.assertTrue(response['queued'])
            self.assertEqual(len(rows), 1)
            uid = rows[0][10]
            self.assertEqual(response['uid'], uid)
            rows[0][6] = 'Иван'
            with patch.object(a, 'operation_journal', a.OperationJournal(str(self.folder))):
                a.operation_journal.mark('admin-ticket', 'retry-create', 'pending')
                a.retry_admin_tickets()
                self.assertEqual(a.operation_journal.get('admin-ticket', 'retry-create')[1], 'done')
                self.assertEqual(submit(form).get_json()['uid'], uid)
                self.assertEqual(submit(dict(form, desc='Другая задача')).status_code, 409)
            publish.assert_not_called()
            sheet.append_rows.assert_called_once()
            self.assertEqual(rows[0][6], 'Иван')

    def test_create_admin_ticket_publishes_once_on_double_submit(self):
        a = self.site
        form = {'darks': '9000', 'type': 'Багажник', 'desc': 'Треснул', 'operation_id': 'one'}
        with patch.object(a, 'darks_ref', {'9000': {'direction': 'Напр 1'}}), \
                patch.object(a, 'append_admin_ticket_row', return_value=(32, False)) as append, \
                patch.object(a, 'find_cached_ticket', return_value=None), patch.object(a, 'attach_iot'), \
                patch.object(a, 'publish_new_ticket') as publish:
            answers = []
            for _ in range(2):
                with a.app.test_request_context('/api/admin_ticket', method='POST', json=form):
                    session.update(authenticated=True, role='admin')
                    answers.append(a.api_admin_ticket().get_json())
            self.assertEqual(answers[0]['uid'], answers[1]['uid'])
            self.assertEqual(answers[0]['ticket']['row_index'], 32)
            append.assert_called_once()
            publish.assert_called_once()

    def test_assignment_removal_and_reassignment_in_order(self):
        a = self.site
        rows = [dict(uid='A',type='assign',data={'master':m}) for m in ['Иван','','Сергей']]
        self.assertEqual(a.pending_assignment('A',rows[:2]),'')
        self.assertEqual(a.pending_assignment('A',rows),'Сергей')
        self.assertIsNone(a.pending_assignment('B',rows))

    def test_reconciliation_previews_changed_set_without_writing(self):
        db = self.site.db
        from unittest.mock import MagicMock
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [('B',),('C',)]
        cursor.rowcount = 2
        with patch.dict(db._state,{'configured':True}), patch.object(db,'psycopg2',Mock()), \
                patch.object(db,'_connect',return_value=conn), patch.object(db,'_upsert_tickets') as upsert:
            self.assertEqual(db.reconcile_from_sheet([{'uid':'A'}],['B'], protected=['duplicate']),['B','C'])
            self.assertEqual(cursor.execute.call_args.args[1], (['A', 'duplicate'],))
            conn.rollback.assert_called_once()
            upsert.assert_not_called()
            self.assertEqual(db.reconcile_from_sheet([{'uid':'A'}],['C','B']),2)
            self.assertEqual(cursor.execute.call_args.args[1],(['B','C'],))
            conn.commit.assert_called_once()

    def test_gai_two_acts_and_one_export_per_application(self):
        a = self.site
        bike = {'gos':'РЕ100Р','serial':'frame','iot':'25-0001'}
        with a.app.test_request_context(), patch.object(a,'finish_transit_ticket'), \
                patch.object(a.db,'evacuation_journal_save') as journal,patch.object(a,'build_act_bytes',side_effect=[(b'one',''),(b'two','')]), \
                patch.object(a,'append_operation_summary'),patch.object(a,'append_repair_operation') as write:
            for uid in ('A','B'):
                a.accept_transit_result('Транзит',{'uid':uid,'darks':'1234'},bike,'Замена ГАИ',1,0,
                                        old=bike,new={**bike,'serial':'new'})
                a.retry_transit_results()
            a.retry_transit_results()
            self.assertEqual(journal.call_count,2)
            self.assertEqual(write.call_count,2)
            self.assertEqual({f.read_bytes() for f in self.folder.glob('*.docx')},{b'one',b'two'})

    def test_legacy_queue_is_journaled_without_changing_acceptance_key(self):
        a = self.site
        path = Path(a.get_queue_path())
        path.write_text(json.dumps({'tasks':[{'type':'done','uid':'old','data':{}}]}),encoding='utf-8')
        migrated = a.read_queue()['tasks']
        path.unlink()
        self.assertEqual(a.read_queue()['tasks'],migrated)
        self.assertEqual(a.report_task_key(migrated[0]),'old|✅ Выполнено')

    def test_flush_after_lost_google_response_writes_one_report(self):
        a = self.site
        a.add_to_queue({'type':'done','uid':'A','source':'Заявки','row_index':2,'operation_id':'test',
                        'data':{'master':'Иван','parts':'нет'}})
        task = a.read_queue()['tasks'][0]
        header = [''] * 13 + ['ID результата']
        sheet_rows = [header]
        ws = Mock(col_count=14)
        ws.get_all_values.side_effect = lambda:list(sheet_rows)
        ws.row_values.return_value = header
        def append(rows,**options):
            sheet_rows.extend(rows)
            raise ConnectionError('response lost after append')
        ws.append_rows.side_effect = append
        book = Mock()
        book.worksheet.return_value = ws
        book.values_batch_get.return_value = {'valueRanges':[{'values':[['ID'],['A']]},{},{}]}
        with patch.object(a,'get_sheet_client',return_value=book), \
                patch.object(a.db,'evacuation_journal_pending',return_value=[]), \
                patch.object(a,'find_cached_ticket',return_value={'created':'12.12.2026 10:00'}):
            with self.assertRaises(ConnectionError):
                a.flush_queue()
            self.assertEqual(len(a.read_queue()['tasks']),1)
            a.flush_queue()
            self.assertEqual(a.read_queue()['tasks'],[])
            ws.append_rows.assert_called_once()
            self.assertEqual(len(a.work_history_items()),1)
            self.assertEqual(sheet_rows[1][0],task['data']['accepted_at'])


if __name__ == '__main__':
    unittest.main()
