from unittest.mock import patch
from datetime import datetime
import os
import unittest
import test_shop


class Dashboard(unittest.TestCase):
    setUp=test_shop.Workshop.setUp
    login=test_shop.Workshop.login

    def test_board(self):
        for role in ['admin','shop_admin','shop']:
            self.login(role)
            r=self.c.get('/shop/board')
            self.assertEqual(r.status_code,302 if role=='shop' else 200)
            self.assertEqual(self.c.get('/admin/receipts').status_code,200 if role=='admin' else 302)

    def test_link(self):
        import app,workshop_admin as wa
        item=dict(article='123',name='Камера 16',price=150,qty=2)
        order=dict(id='O1',supplier_id='yuanhao',supplier='Virus',items=[item],workshop_receipt=[item],status='Пришло')
        with patch.object(app,'load_purchase_orders',return_value=[order]),patch.object(app,'parts_now',return_value=[]),patch.object(app,'CACHE_DIR',os.environ['ROUTE_CACHE_DIR']):
            self.assertEqual(self.c.get('/admin/part-links').status_code,200)
            with app.app.test_request_context():
                token=app.csrf_token()
                from flask import session
                with self.c.session_transaction() as s:s.update(session)
            form=dict(key=wa.key('yuanhao','123'),csrf=token,label='Камера',revision='0')
            self.assertEqual(self.c.post('/admin/part-links',data=form).status_code,303)
            self.assertEqual(self.c.post('/admin/part-links',data=form).status_code,409)
            self.assertEqual(wa.history_cost(app,[dict(date='now',text='Камера (x2)')])['total'],300)
            self.assertEqual(self.c.get('/admin/receipts').status_code,200)
            self.assertEqual(self.c.get('/admin/purchase/orders/O1').status_code,200)

    def test_receipt_api(self):
        import app
        item=dict(article='123',name='Камера 16',price=150,qty=2)
        order=dict(id='O1',supplier_id='yuanhao',supplier='Virus',items=[item],status='Заказано')
        with patch.object(app,'load_purchase_orders',return_value=[order]),patch.object(app,'save_purchase_orders') as save,patch.object(app,'retry_purchase_sync',return_value=''),patch.object(app,'get_msk_now',return_value=datetime(2027,1,1)):
            data=dict(status='Пришло',items=[item],revision=0)
            self.assertEqual(self.c.post('/api/purchase_order/O1',json=data).status_code,400)
            save.assert_not_called()
            data.update(checked=True,doc='42')
            self.assertEqual(self.c.post('/api/purchase_order/O1',json=data).status_code,200)
            save.assert_called_once()

    def test_verify(self):
        import workshop_admin as wa
        o={'ordered_items':[dict(article='A',qty=2)]}
        r=[dict(article='A',qty=1)]
        def check(**kw):return wa.verify(o,r,r,kw,datetime(2027,1,1),'admin')
        self.assertTrue(check())
        self.assertTrue(check(checked=True,doc='10'))
        self.assertFalse(check(checked=True,doc='10',note='Недопоставка'))
        self.assertEqual(o['checks'][0]['delta'],{'A':-1})
