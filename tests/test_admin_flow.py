import os,sqlite3,unittest
from unittest.mock import Mock,patch
from contextlib import closing
from datetime import date
import test_shop


class AdminFlow(unittest.TestCase):
    setUp=test_shop.Workshop.setUp
    login=test_shop.Workshop.login

    def test_inbox(self):
        import app,admin_inbox
        with patch.object(app,'CACHE_DIR',os.environ['ROUTE_CACHE_DIR']),patch.object(app,'pending_delivery_rows',return_value=([],None)),patch.object(app.db,'status',return_value={}),patch.object(admin_inbox.control,'outstanding',return_value=[]),patch.object(app.operation_journal,'pending',return_value=[]),patch.object(app,'load_ops',return_value=[]),patch.object(app,'load_purchase_orders',return_value=[]),patch.object(app,'get_admin_cache',return_value={}):
            with closing(sqlite3.connect(app.get_cache_path('ozon-links.sqlite3'))) as conn:
                conn.execute('create table shopping(id integer,created text,author text,note text,done integer,token text)')
                conn.execute("insert into shopping values (1,'now','Даниил','насос',0,'abc')")
                conn.commit()
                url='/api/admin/inbox'
                data=self.c.get(url).get_json()
                self.assertEqual(data['errors'],[])
                self.assertIn('Данил',data['items'][0]['title'])
                body={'ids':[data['items'][0]['id']]}
                self.assertEqual(self.c.post(url,json=body).status_code,403)
                self.assertEqual(self.c.post(url,json=body,headers={'X-CSRF':data['csrf']}).get_json()['items'],[])
                self.assertEqual(conn.execute('select done from shopping').fetchone(),(0,))
                self.login('shop')
                self.assertEqual(self.c.get(url).status_code,403)

    def test_dispatch_no_synchronous_counts(self):
        import app,control
        with patch.object(app,'get_admin_cache',return_value={'directions':{}}),patch.object(app,'load_darks_reference') as darks,patch.object(app,'curator_sent_map',return_value={}),patch.object(app.db,'status',return_value={'configured':False}),patch.object(app,'pending_delivery_rows') as pending,patch.object(control,'outstanding') as issues:
            page=self.c.get('/admin')
            self.assertEqual(page.status_code,200)
            self.assertIn(b'vb-bell',page.data)
            darks.assert_called_once_with()
            pending.assert_not_called()
            issues.assert_not_called()

    def test_fleet_primary(self):
        import app
        book=Mock()
        book.values_get.return_value={'values':[['Номер рамы','Гос номер','IoT','Адрес','Дарк','Комментарий','Проверка','Компания'],['275123','РЕ111Р','25-0101','Адрес','8317','не показывать','x','Test']]}
        with patch.object(app,'_fleet_source',book),patch.object(app,'_bike_rows_cache',{'ts':0,'rows':[]}):
            row=app.load_bike_rows()[1]
            self.assertEqual(row[1],'РЕ111Р')
            self.assertEqual(row[8],'Test')
            self.assertNotIn('не показывать',row)
            book.values_get.return_value['values'][1][1]='РЕ222Р'
            self.assertEqual(app.load_bike_rows(0)[1][1],'РЕ222Р')
            book.values_get.return_value={'values':[]}
            with self.assertRaises(ValueError):app.load_bike_rows(0)

    def test_edit(self):
        import app,shift_editor
        book=Mock()
        grid=[['ФИО']+[str(i)+'/1' for i in range(1,32)],['Кочемазов Даниил']+['1']*31]
        book.fetch_sheet_metadata.return_value={'sheets':[dict(properties=dict(title='Январь 27',sheetId=7),data=[dict(rowData=[dict(values=[dict(formattedValue=v,userEnteredValue={'stringValue':v}) for v in row]) for row in grid])])]}
        rows=shift_editor.snapshot(book,'Январь 27')
        with patch.object(app,'CACHE_DIR',os.environ['ROUTE_CACHE_DIR']),patch.object(app,'_roster_book',book),patch.object(app,'_roster_rows',{}),patch.object(app,'shift_report_items',return_value=[]):
            res=self.c.get('/admin/field-schedule?day=2027-01-01')
            self.assertIn('Кочемазов Данил',res.get_data(as_text=True))
            with self.c.session_transaction() as s:token=s['management_csrf']
            url='/api/admin/field-schedule/edit'
            body=dict(date='2027-01-02',person='кочемазов даниил',mark='Ц',note='тест',revision='old')
            h={'X-CSRF':token}
            self.assertEqual(self.c.post(url,json=body,headers=h).status_code,409)
            book.batch_update.assert_not_called()
            body['revision']=rows[1][2].rev
            self.assertEqual(self.c.post(url,json=body,headers=h).status_code,200)
            update=book.batch_update.call_args[0][0]['requests'][0]['updateCells']
            self.assertEqual(update['start'],dict(sheetId=7,rowIndex=1,columnIndex=2))
            self.assertEqual(update['rows'][0]['values'][0]['userEnteredValue'],dict(numberValue=1))
            self.assertIn('тест',update['rows'][0]['values'][0]['note'])
            self.assertIn('backgroundColorStyle',update['fields'])
            batch=dict(person=body['person'],changes=[dict(body),dict(body,date='2027-01-03',revision='wrong',mark='НН')])
            self.assertEqual(self.c.post(url,json=batch,headers=h).status_code,409)
            book.batch_update.assert_called_once()
            batch['changes'][1]['revision']=rows[1][3].rev
            self.assertEqual(self.c.post(url,json=batch,headers=h).status_code,200)
            edits=book.batch_update.call_args[0][0]['requests']
            self.assertEqual(len(edits),2)
            self.assertEqual(edits[1]['updateCells']['rows'][0]['values'][0]['userEnteredValue']['stringValue'],'Н/Н')
            history=self.c.get('/api/admin/field-schedule/history',query_string={'person':body['person'],'month':'2027-01'})
            self.assertEqual(len(history.get_json()['rows']),3)
            with self.assertRaises(ValueError):
                shift_editor.update(book,shift_editor.Cell({'userEnteredValue':{'formulaValue':'=1'}},1,2,7),'В','')
