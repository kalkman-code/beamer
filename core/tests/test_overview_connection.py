import unittest
from core import overview


class OverviewConnectionTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(peers=[dict(id='a', name='Same name', host='192.0.2.1', port=24820),
                                   dict(id='b', name='Same name', host='192.0.2.2', port=24821)])

    def test_same_name_peers_resolve_endpoint_by_id(self):
        result = overview.connection(self.settings, ('Same name', 17, True), 'b', 'Connected', [11, 17])
        self.assertEqual(result['endpoint'], '192.0.2.2:24821')
        self.assertEqual(result['samples'], [11, 17])

    def test_unknown_live_peer_never_uses_first_endpoint(self):
        result = overview.connection(self.settings, ('Same name', 17, True), 'gone', 'Connected', [17])
        self.assertEqual(result['endpoint'], '')

    def test_hidden_address_never_enters_presentation(self):
        self.settings['hide_addresses'] = True
        result = overview.connection(self.settings, ('Same name', 17, True), 'b', 'Connected', [17])
        self.assertEqual(result['endpoint'], 'Addresses hidden')
        self.assertNotIn('192.0.2', str(result))

    def test_offline_and_missing_samples_clear_history(self):
        for response in (('Same name', None, True), ('—', None, False)):
            with self.subTest(response=response):
                result = overview.connection(self.settings, response, 'b', 'Connected', [17])
                self.assertEqual(result['samples'], [])
                self.assertEqual(result['timing'], 'Not measured')
                self.assertEqual(result['fields'], {})

    def test_metrics_use_only_the_bounded_round_trip_history(self):
        window = [10] + [8, 12, 10] * ((overview.LATENCY_SAMPLES - 1) // 3)
        self.assertEqual(len(window), overview.LATENCY_SAMPLES)
        result = overview.connection(self.settings, ('Same name', 10, True), 'b', 'Connected', [500] + window)
        self.assertEqual(result['samples'], window)
        self.assertEqual(result['fields'], {
            'average': 'Average 10.0 ms',
            'range': 'Range 8–12 ms',
            'jitter': 'Jitter 2.7 ms',
        })

    def test_first_measured_value_populates_one_bar(self):
        result = overview.connection(self.settings, ('Same name', 9, True), 'b', 'Connected')
        self.assertEqual(result['samples'], [9])
        self.assertEqual(result['fields'], {'average': 'Average 9.0 ms'})

    def test_unpaired_has_no_stale_identity(self):
        result = overview.connection({}, ('Old name', 17, False), 'a', 'Offline', [17])
        self.assertEqual(result['identity'], 'No computer paired')
        self.assertEqual(result['endpoint'], '')
        self.assertEqual(result['samples'], [])
