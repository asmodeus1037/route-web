import unittest
from removal_reasons import plan

class Reasons(unittest.TestCase):
    def setUp(self):
        self.m=['26.12.2026 10:00:00','','','123','','25-1111','','','','ОБРАБОТАНО','123','234','','','','вилка','','','id']
        self.a=['123','25-1111','','','Активный','Свободен','','ОЖИДАЕТ РЕМОНТА','','']
        self.h=[['','','','Куда']]
        self.args=([['']*15+['Комментарий / решение','','','ID заявки'],self.m],
                   [['Номер рамы'],['123','','25-1111','','Склад']],
                   [['','','','','S/N']],[['S/N']+['']*8+['Причина вывоза'],self.a],self.h)

    def test_delivery_retry(self):
        self.a[9]='06.11.2026 дтп'
        result=plan(*self.args)[0][2][1]
        self.assertEqual(result,'06.11.2026 дтп\n26.12.2026 вилка')
        self.a[9]=result
        self.assertEqual(plan(*self.args),({},[]))

    def test_manual_gate(self):
        self.m[9]=''
        self.assertEqual(plan(*self.args),({},[]))

    def test_closed(self):
        self.h.append(['27.12.2026','123','','СВОБОДЕН'])
        self.assertEqual(plan(*self.args),({},[]))

    def test_conflicts(self):
        for row,i,value in [(self.a,9,'текст'),(self.m,18,''),(self.m,15,''),(self.a,1,'25-0001'),(self.a,5,'В аренде')]:
            old=row[i]
            row[i]=value
            edits,errors=plan(*self.args)
            self.assertTrue(errors)
            self.assertFalse(edits)
            row[i]=old

    def test_api_contract(self):
        from unittest.mock import Mock, patch
        from removal_reasons import sync
        book=Mock()
        book.values_get.return_value={}
        m,f,p,a,h=self.args
        with patch('removal_reasons.rows',side_effect=[[m,f,p],[a,h],[a],[a]]):
            changes,alerts=sync(None,book,apply=True)
        book.values_batch_update.assert_called_once_with(body={'valueInputOption':'RAW','data':[{'range':"'Общее'!J2",'values':[['26.12.2026 вилка']]}]})
        self.assertIn('не подтверждена',alerts[0])
