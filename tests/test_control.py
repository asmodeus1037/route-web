import re
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask

import control
import phone_sync
import removal_reasons
from operation_journal import OperationJournal


class ControlTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'templates'))
        app.config.update(TESTING=True, SECRET_KEY='offline')
        self.journal = OperationJournal(folder.name)
        self.book = Mock()
        self.rows = [{'values': [['header']]} for _ in range(6)]
        self.rows[0]['values'] = [['9000', 'Вывоз'] + ['']*8 + ['one']]
        self.book.values_batch_get.return_value = {'valueRanges': self.rows}
        self.site = SimpleNamespace(app=app, csrf_token=lambda: 'token', login_required=lambda view: view,
                                    get_sheet_client=lambda: self.book, operation_journal=self.journal,
                                    get_msk_now=datetime.now, get_iot_sheet_by_id=Mock(),
                                    IOT_VEHICLES_SHEET_ID='rent', IOT_SOURCE_SHEET_ID='registry')
        control.install(self.site)
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session.update(role='admin', master_login='reviewer', management_csrf='token')
        self.snapshot = dict(warnings=[], checked=time.time(), details={})
        snapshot = patch.object(removal_reasons, 'status', self.snapshot)
        snapshot.start()
        self.addCleanup(snapshot.stop)
        self.journal.register('phone-issue', 'op', dict(uid='one', master='Транзит', at='12:30'))
        self.journal.mark('phone-issue', 'op', 'conflict', 'Сверить')

    def form(self, index=0):
        key = control.outstanding(self.journal)[index]['key']
        html = self.client.get('/admin/control?key='+key).get_data(as_text=True)
        version = re.search('name="version" value="([^"]+)"', html)[1]
        return dict(version=version, key=key, csrf='token', note='Сверено вручную')

    def test_archive_preserves_receipts_and_retries(self):
        self.assertEqual(self.client.get('/admin/phone-sync').status_code, 302)
        form = self.form()
        for _ in range(2):
            self.assertEqual(self.client.post('/admin/control', data=form).status_code, 303)
        self.assertFalse(control.outstanding(self.journal))
        self.assertEqual(self.journal.get('phone-receipt', 'op'), (None, None))
        page = self.client.get('/admin/control?view=archive').get_data(as_text=True)
        self.assertIn('reviewer', page)
        self.assertIn('9000', page)
        self.journal.mark('phone-issue', 'op', 'conflict', 'Другие данные')
        self.assertEqual(len(control.outstanding(self.journal)), 1)

    def test_changed_evidence(self):
        form = self.form()
        self.rows[0]['values'][0][0] = '9001'
        self.assertEqual(self.client.post('/admin/control', data=form).status_code, 409)
        self.assertFalse(control.closed_keys(self.journal))

    def test_role_csrf_and_hold(self):
        form = self.form()
        self.assertEqual(self.client.post('/admin/control', data=dict(form, csrf='bad')).status_code, 403)
        self.journal.register('phone-issue', 'held', dict(uid=phone_sync.HOLD, master='Транзит'))
        held = control.outstanding(self.journal)[1]
        self.assertEqual(self.client.post('/admin/control', data=dict(form, key=held['key'])).status_code, 409)
        with self.client.session_transaction() as session:
            session['role'] = 'master'
        self.assertEqual(self.client.get('/admin/control').status_code, 403)
        self.assertEqual(self.client.post('/admin/control', data=form).status_code, 403)

    def test_removal_repeat_and_changed_source(self):
        self.snapshot.update(warnings=['frame · date — нет причины'], details={'frame · date': {'frame':'frame'}})

        def fetch(rental, registry, apply, details):
            self.assertFalse(apply)
            details.update(self.snapshot['details'])
            return {}, self.snapshot['warnings']

        with patch.object(removal_reasons, 'sync', fetch):
            form = self.form(1)
            self.assertEqual(self.client.post('/admin/control', data=form).status_code, 303)
            self.assertEqual(control.public_status(self.journal)['warnings'], [])
            self.snapshot['details']['frame · date']['iot'] = 'new'
            self.assertEqual(len(control.public_status(self.journal)['warnings']), 1)
