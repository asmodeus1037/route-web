from datetime import datetime
import unittest

from park_analytics import summarize


class DashboardTests(unittest.TestCase):
    def test_first_bot_row_and_repeated_report(self):
        ticket = ['9000','','','','@demo','2026-11-01 10:00','','','','','id']
        reports = [['','','ID заявки'],
                   ['2026-11-02 10:00','Транзит','id','','','Поставка','','Выполнено',
                    'Поставка: 3 вело, 6 АКБ','','9000','2026-11-01 10:00']]
        reports.append(reports[1][:11])
        parts = [['']*6+['Сумма'],
                 ['2026-12-01','','Поставил','Камера','3','100','300','','','9000'],
                 ['2026-12-02','','Возврат дубля','Камера','1','100','100','','','9000']]
        tables = [[ticket], [['']*10+['ID заявки']], [['','Номер REQ']], reports, parts]
        data = summarize(tables,[['']*4+['S/N']], datetime(2026,12,29), lambda s:s=='Транзит')
        events = data['events']
        self.assertEqual(events[0]['author'], '@demo')
        self.assertEqual(sum(e.get('bikes',0) for e in events), 3)
        self.assertEqual(events[1]['late'], 0)
        self.assertEqual(events[1]['measured'], 1)
        self.assertEqual(sum(e.get('cost',0) for e in events), 200)
