import ast
from datetime import date
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest

from flask import Flask, request, session, jsonify
if sys.platform == 'win32':
    sys.modules.setdefault('fcntl', SimpleNamespace(flock=lambda *args: None, LOCK_EX=2, LOCK_NB=4))
from management import management_bp, csrf_token
from payroll import estimate, expenses


class PaymentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = Flask(__name__,template_folder=str(Path('templates').resolve()))
        self.app.secret_key = 'isolated'
        self.app.register_blueprint(management_bp)
        self.worker = dict(key='демин алексей', name='Алексей',field=True,group='Выездные',
                           days=[dict(mark='1', working=True, state='report',day=date(2026,12,1),
                                      report=dict(start='10:00',end='16:00'))])
        header = ['','Укажите Имя','Дата смены','','','Пробег за день','Дополнительные расходы']+['']*5+[
            'Сумма ГСМ','Компенсация топлива','Компенсация амортизация','Компенсация ТО']
        row = ['','Алексей','01.12.2026','','','120','парковка 300']+['']*5+['1716','1116','480','120']
        self.records, _ = expenses([header,row],date(2026,12,1),{})
        self.app.config.update(MANAGEMENT_DATA_DIR=self.tmp.name,
            PAYROLL_SOURCE=lambda m: ([self.worker],self.records,[]))
        self.client = self.app.test_client()
        self.url = '/admin/accounts/payroll/month?month=2026-12'

    def login(self,role):
        with self.client.session_transaction() as s:
            s.update(authenticated=True,role=role,management_csrf='token')

    def test_private(self):
        for role in ('shop_admin','shop','master','iot'):
            self.login(role)
            for method in (self.client.get,self.client.post):
                self.assertEqual(method(self.url).status_code,403)
        self.login('admin')
        self.assertEqual(self.client.post(self.url).status_code,403)
        data=dict(key=self.worker['key'],duration='480',rate='500',extra='300',note='парковка',csrf='token',version='')
        self.assertEqual(self.client.post(self.url,data=data).status_code,302)
        self.assertEqual(self.client.post(self.url,data=data).status_code,409)
        response=self.client.get(self.url)
        self.assertIn('no-store',response.headers['Cache-Control'])
        self.assertIn('5016.00',response.get_data(as_text=True))
        self.worker['field']=False
        self.assertEqual(self.client.post(self.url,data=data).status_code,403)
        self.assertNotIn('1716',self.client.get(self.url).get_data(as_text=True))

    def test_duplicate(self):
        result=estimate(self.worker,{'rate':'100'},self.records[self.worker['key']]*2)
        self.assertEqual(result['total'],600)
        self.assertTrue(result['warnings'])

    def test_read_parts(self):
        uid='trunk-Данил-фары/сигнал/поворотники'
        items=[dict(id=uid,kind='trunk')]
        env=dict(app=self.app,login_required=lambda f:f,request=request,session=session,
                 secrets=secrets,jsonify=jsonify,csrf_token=csrf_token,_ops_lock=Lock(),
                 load_ops=lambda:items,save_ops=lambda x:None)
        tree=ast.parse(Path('app.py').read_text(encoding='utf8'))
        tree.body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('admin_ops_read_form','admin_ops_read')]
        exec(compile(tree,'handlers','exec'),env)
        self.login('admin')
        self.assertTrue(self.client.post('/admin/ops/read',data=dict(uid=uid,csrf='token')).json['success'])
        self.assertTrue(items[0]['read'])

    def test_evidence(self):
        from flask import abort
        uid = 'TEST-1'
        source = SimpleNamespace(values_batch_get=lambda ranges:dict(valueRanges=[
            dict(values=[['ID заявки']]),
            dict(values=[['','','ID заявки'],['date','team',uid,'','8317','OLD','','','NEW']])]))
        fleet = SimpleNamespace(values_get=lambda name:dict(values=[
            ['OLD','','a','','Склад'],['NEW','plate','b','','8317']]))
        env=dict(app=self.app,login_required=lambda f:f,request=request,session=session,
                 jsonify=jsonify,abort=abort,live_ticket_rows=lambda ids:{},get_sheet_client=lambda:source,
                 get_gspread_client=lambda:SimpleNamespace(open_by_key=lambda key:fleet),IOT_VEHICLES_SHEET_ID='test')
        tree=ast.parse(Path('app.py').read_text(encoding='utf8'))
        tree.body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('pending_evidence','_sheet_cell')]
        exec(compile(tree,'handlers','exec'),env)
        url='/admin/pending/evidence?uid='+uid
        self.login('shop_admin')
        self.assertEqual(self.client.get(url).status_code,403)
        self.login('admin')
        lines=self.client.get(url).json['lines']
        self.assertIn('не найден',lines[0])
        self.assertIn('Склад',lines[4])
        self.assertIn('8317',lines[5])
