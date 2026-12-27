import unittest
from types import SimpleNamespace
from flask import Flask
import bike_passport as bp


class PassportTest(unittest.TestCase):
    def setUp(self):
        self.site = SimpleNamespace(normalize_iot=str,ensure_iot_prefix=str)
        self.tables = {k:[] for k in bp.BASE+bp.MOVES+['Учет вело ВВ']}
        self.tables['Общее'] = [(2,['111','25-1111','РЕ123Р','Монстр','Активный','В аренде']),
                                (3,['222','25-2222','РЕ222Р','Монстр','Активный','Свободен'])]
        self.tables[bp.MOVES[0]]=[(5,['01.12.2026','Адрес','1111','222','РЕ123Р','25-2222',
                                    '111','РЕ123Р','25-1111','ОБРАБОТАНО','222','111']+['']*6)]
        self.tables[bp.BASE[1]]=[(10,['03.09.2026','111','РЕМОНТ','НА ПРОВЕРКУ','','Мастер','работа','фара']+['']*9),
                                 (11,['03.09.2026','111','НА ПРОВЕРКУ','СВОБОДЕН','','Мастер','работа','','','Женя','3']+['']*6)]

    def test_transferred_plate(self):
        result=bp.build(self.tables,'pe123p',self.site)
        self.assertEqual([x['current'] for x in result['choices']],[True,False])

    def test_frame_and_iot(self):
        data=bp.build(self.tables,'111',self.site)
        self.assertEqual(data,bp.build(self.tables,'25-1111',self.site))
        self.assertEqual(len([e for e in data['events'] if e['kind']=='repair']),1)
        self.assertEqual(data['parts'][0]['text'],'фара')
        self.assertEqual(data['events'][0]['title'],'Выдали на ДС 1111')
        self.assertFalse(bp.build(self.tables,'222',self.site)['parts'])

    def test_access(self):
        self.site.app=Flask(__name__)
        self.site.app.secret_key='test-only'
        self.site.login_required=lambda f:f
        bp.install(self.site)
        c=self.site.app.test_client()
        for role in ['master','shop','shop_admin']:
            with c.session_transaction() as s:s['role']=role
            self.assertEqual(c.get('/admin/bike-passport?format=json&q=111').status_code,403)
