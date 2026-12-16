import json
import unittest
from unittest.mock import patch
import vg_equipment as sensor


class EquipmentTests(unittest.TestCase):
    def test_isolated_failures_and_no_raw_results(self):
        with patch.object(sensor, 'app_status', side_effect=OSError('private config')), \
                patch.object(sensor, 'ssh_status', return_value='online'), \
                patch.object(sensor, 'peripherals', side_effect=ValueError('bad response')):
            data = sensor.collect()
        self.assertEqual('offline', data['app'])
        self.assertEqual('online', data['ssh'])
        self.assertEqual('unknown', data['reader'])
        self.assertNotIn('private', json.dumps(data))

    def test_posts_only_to_the_central_endpoint_and_refuses_redirects(self):
        with patch('vg_equipment.Path.read_text', return_value='a' * 64), \
                patch('vg_equipment.urllib.request.build_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"accepted":true}'
            self.assertTrue(sensor.send({'app': 'online'}))
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(sensor.URL, req.full_url)
            self.assertEqual({'app': 'online'}, json.loads(req.data))
            self.assertIsNone(opener.call_args.args[0].redirect_request(None, None, 307, '', {}, 'https://other.invalid/'))
