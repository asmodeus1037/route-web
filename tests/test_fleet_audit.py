import unittest
from unittest.mock import patch, Mock
from datetime import datetime
import test_shop
import fleet_audit as f


def tables():
    return [
       [['S/N','','','','','','','','Дарк'],['AB123','25-0001','PE001P','','Активный','В аренде','','Вкусвилл','1200']],
       [['Номер рамы','','','','Дарк'],['ab123','РЕ001Р','0001','','1200']],
       [['','','','','S/N']],[['']*9+['ПРОВЕРКА']],[['','','S/N']],[['','','ID заявки']],
       [['']*10+['ID заявки']], [['1200','Электровелосипед','цепь','PE001P','','','','','','','A']],
       [['','Номер REQ']],[['S/N'],['AB123']]]


class Audit(unittest.TestCase):
    def setUp(self):
        self.rows=tables()
        self.now=datetime(2026,12,31,12)

    def audit(self):
        return f.summarize(self.rows,self.now)

    def test_formats_and_first_bot_row(self):
        self.assertEqual(self.audit()['issues'],[])
        self.rows[6].append(['1200','Электровелосипед','цепь','РЕ001Р','','','','','','','B'])
        self.assertEqual(self.audit()['counts'],{f.OPEN:1})
        self.rows[6][1][7]='✅ Выполнено'
        self.assertEqual(self.audit()['issues'],[])

    def test_duplicates_and_missing(self):
        self.rows[1].append(['','РЕ888Р','','','1200'])
        self.rows[1].append(['AB124','РЕ001Р','25-0001','','Склад'])
        out=self.audit()
        self.assertEqual(out['counts']['Нет рамы'],1)
        self.assertEqual(out['counts']['Состав парка'],1)
        self.assertEqual(out['counts']['Повторы номеров'],2)
        self.rows[0][0][0]='changed'
        with self.assertRaises(ValueError):
            self.audit()

    def test_journal_and_delay(self):
        self.rows[5].append(['2026-12-31 11:58:05','Master','U','','1200','OLD','','','AB123'])
        self.assertEqual(self.audit()['counts'],{f.WAIT:1})
        self.now=datetime(2026,12,31,13)
        self.assertEqual(self.audit()['counts'],{f.TRANS:1})
        self.rows[3].append(['31.12.2026 11:58:05','','1200','OLD','','','AB123','','','ОБРАБОТАНО'])
        self.assertEqual(self.audit()['counts'],{})
        self.rows[3][1][2]='1300'
        self.assertIn('Разные ДС в журналах',self.audit()['counts'])
        self.rows[2].append(['11.12.2029','Вывоз','','1200','AB123','','','','ОБРАБОТАНО'])
        self.assertIn('Будущие даты',self.audit()['counts'])

    def test_failed_scan_keeps_last(self):
        from contextlib import nullcontext
        site=Mock()
        site.data_file_lock.return_value=nullcontext(True)
        site.read_cache.return_value={'ts':1,'issues':['kept']}
        with patch.object(f,'load',side_effect=ValueError()):
            f.refresh(site)
        self.assertEqual(site.write_cache.call_args.args[1]['issues'],['kept'])
        self.assertIn('error',site.write_cache.call_args.args[1])


class AuditRoutes(unittest.TestCase):
    setUp=test_shop.Workshop.setUp
    login=test_shop.Workshop.login

    def test_roles(self):
        import app
        with patch.object(app,'read_cache',return_value=f.summarize(tables(),datetime.now())):
            self.assertIn('Парк и дубли',self.c.get(f.PATH).get_data(as_text=True))
            self.assertEqual(self.c.post(f.PATH).status_code,403)
            self.login('shop_admin')
            self.assertIn(self.c.get(f.PATH).status_code,(403,302))

    def test_warning_and_replay(self):
        import app
        entry=dict(darks='1200',gos='РЕ001Р',type='Электровелосипед',desc='тормоз',operation_id='audit-test')
        snapshot=f.summarize(tables(),datetime.now())
        with patch.object(app,'read_cache',side_effect=lambda name:snapshot if name==f.CACHE else {}),patch.object(app,'darks_ref',{'1200':{'direction':'Напр 1'}}),patch.object(app,'append_admin_ticket_row',return_value=(10,False)) as append,patch.object(app,'publish_new_ticket'),patch.object(app,'load_bike_rows',return_value=[]):
            result=self.c.post('/api/admin_ticket',json=entry).get_json()
            self.assertIn('duplicate_token',result)
            append.assert_not_called()
            entry['confirmed_duplicates']=result['duplicate_token']
            result=self.c.post('/api/admin_ticket',json=entry).get_json()
            self.assertTrue(result['success'])
            del entry['confirmed_duplicates']
            replay=self.c.post('/api/admin_ticket',json=entry).get_json()
            self.assertEqual(replay['uid'],result['uid'])
            append.assert_called_once()
