import os
import unittest
from datetime import date
from unittest.mock import patch, Mock
from contextlib import ExitStack
from operation_journal import OperationJournal
import test_shop


class Recovery(unittest.TestCase):
    setUp=test_shop.Workshop.setUp
    login=test_shop.Workshop.login

    def test_payroll_access(self):
        import app
        url='/admin/accounts/payroll/month?month=2026-12'
        people=[dict(key='example',name='Example',days=[],field=True,group='Выездные')]
        source=Mock(return_value=(people,{},[]))
        with patch.dict(app.app.config,PAYROLL_SOURCE=source,MANAGEMENT_DATA_DIR=os.environ['ROUTE_CACHE_DIR']),patch.object(app,'active_accounts',return_value={k:{'role':k} for k in ('master','shop','shop_admin','iot','admin')}):
            self.assertIn('/admin/accounts/payroll/month',self.c.get('/admin/accounts').get_data(as_text=True))
            self.c.get(url)
            with self.c.session_transaction() as s:csrf=s['management_csrf']
            self.assertEqual(self.c.post(url,data=dict(key='example',duration=540,rate='4567.89',version='',csrf=csrf)).status_code,302)
            result=self.c.get(url)
            self.assertIn('4567.89',result.get_data(as_text=True))
            self.assertIn('no-store',result.headers['Cache-Control'])
            source.reset_mock()
            for role in ('shop_admin','master','shop','iot'):
                self.login(role)
                for call in (self.c.get,self.c.post):
                    response=call(url)
                    self.assertIn(response.status_code,(403,302))
                    self.assertNotIn(b'4567.89',response.data)
            source.assert_not_called()

    def test_cycle(self):
        import app
        folder=os.environ['ROUTE_CACHE_DIR']
        uid='TEST-123'
        task=dict(qid='abc',uid=uid,type='evacuation_and_replace',source='Заявки',delivery_steps=['report'],
                  data=dict(evacuation_delivery=True,master='Transit',accepted_at='2026-12-25 12:30:00',darks_number='1234',
                            old_data=dict(serial='OLD',gos='G',iot='I'),new_data=dict(serial='NEW',gos='G',iot='J')))
        other=dict(uid='OTHER',qid='keep',type='assign',data={})
        assign=dict(uid=uid,qid='asg',type='assign',data=dict(master='Transit'))
        journal=OperationJournal(folder)
        journal.register('queue','asg',assign)
        moves=[['','','ID заявки'],['','Transit',uid,'','1234','OLD','G','I','NEW','G','J']]
        rows=[['','','ID заявки']+['']*10+['ID результата']]
        book=Mock()
        book.values_batch_get.return_value=dict(valueRanges=[dict(values=rows),dict(values=moves)])
        sheet=book.worksheet.return_value
        sheet.get_all_values.return_value=rows
        sheet.row_values.return_value=rows[0]
        sheet.col_count=14
        sheet.append_rows.side_effect=lambda batch,**kw:rows.extend(batch)
        sheet.col_values.side_effect=lambda i:[r[i-1] for r in rows]
        fleet=Mock()
        fleet.open_by_key.return_value.values_get.return_value=dict(values=[['OLD'],['NEW']])
        pending=[task]
        url='/admin/pending/decision'
        with ExitStack() as stack:
            for key,val in dict(CACHE_DIR=folder,operation_journal=journal,get_sheet_client=lambda:book,get_gspread_client=lambda:fleet,
                                live_ticket_rows=lambda uids:{},find_cached_ticket=lambda uid:None,uid_index={}).items():
                stack.enter_context(patch.object(app,key,val))
            stack.enter_context(patch.object(app.db,'evacuation_journal_pending',side_effect=lambda:pending))
            complete=stack.enter_context(patch.object(app.db,'evacuation_journal_complete',side_effect=lambda ids:pending.clear()))
            app._save_queue(dict(tasks=[task,assign,other]))
            with self.c.session_transaction() as s:s['management_csrf']='ok'
            args=dict(uid=uid,note='manual reconciliation',checked='yes',csrf='ok')
            preview=self.c.get(url+'?uid='+uid).json
            self.assertEqual(preview['action'],'restore')
            args.update(action='restore',version=preview['version'])
            self.assertEqual(self.c.post(url,data={**args,'csrf':'bad'}).status_code,403)
            self.assertEqual(self.c.post(url,data={**args,'version':'old'}).status_code,409)
            self.assertEqual(self.c.post(url,data=args).status_code,200)
            self.assertEqual(self.c.post(url,data=args).status_code,409)
            self.assertEqual(len(rows),2)
            self.assertEqual(rows[-1][3],'G')
            complete.assert_not_called()
            preview=self.c.get(url+'?uid='+uid).json
            self.assertEqual(preview['action'],'close')
            args.update(action='close',version=preview['version'])
            self.assertEqual(self.c.post(url,data=args).status_code,200)
            self.assertEqual(app._load_queue()['tasks'],[other])
            self.assertEqual(self.c.post(url,data=args).status_code,409)
            complete.assert_called_once_with([uid])
            self.assertIn('manual reconciliation',self.c.get('/admin/pending/archive').get_data(as_text=True))
            self.login('shop_admin')
            for endpoint in [url,'/admin/pending/archive']:
                self.assertIn(self.c.get(endpoint).status_code,(302,403))
