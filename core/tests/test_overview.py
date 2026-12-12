import unittest
from unittest.mock import patch

from core import overview
from core.settings_catalogue import SearchEntry


class OverviewTests(unittest.TestCase):
    def test_readiness_requires_capture_and_launch_grants(self):
        for grants, launch, capture in ((False, True, True), (True, False, True), (True, True, False)):
            self.assertEqual(overview.readiness_status(grants, launch, capture), 'Needs attention')
        self.assertEqual(overview.readiness_status(True, True, True), 'Ready')

    def summaries(self, settings=None, response=('Desktop', None, False)):
        return overview.summaries(settings or {}, response=response, link='Offline',
                                  readiness='Needs attention', audio='Unavailable')

    def test_stale_response_is_not_presented_as_live(self):
        self.assertIn('Not measured', self.summaries(response=('Desktop', 17, False))['advanced'])
        self.assertIn('17 ms', self.summaries(response=('Desktop', 17, True))['advanced'])

    def test_clipboard_directions_and_mobile_count_remain_independent(self):
        settings = {'clipboard_send_enabled': False, 'clipboard_receive_enabled': True,
                    'peers': [{'port': 24820}, {'port': 0, 'platform': 'ios'}, None]}
        rows = self.summaries(settings)
        self.assertEqual(rows['transfers'], 'Send: Off · Receive: On')
        self.assertEqual(rows['computers'], '1 paired')
        self.assertEqual(rows['mobile'], '1 paired')
        self.assertEqual(settings['clipboard_send_enabled'], False)

    def test_destination_prefers_the_actual_setting_over_a_page_heading(self):
        heading = SearchEntry('app', 'label:0', 'App', '', ())
        setting = SearchEntry('app', 'appearance', 'Appearance', '', ())
        other = SearchEntry('design', 'appearance', 'Appearance', '', ())
        self.assertEqual(overview.target([heading, other, setting], 'app'), setting)
        self.assertIsNone(overview.target([heading], 'audio'))

    def test_saved_shuffle_state_comes_from_crossing(self):
        self.assertEqual(self.summaries({'crossing': {'surprise_style': True}})['design'], 'Shuffle styles')
        self.assertEqual(self.summaries({'crossing': {'surprise_style': False}})['design'], 'Fixed style')


class OverviewTelemetryTests(unittest.TestCase):
    def test_settings_columns_leave_room_for_a_full_device_menu(self):
        self.assertEqual([overview.section_columns(width) for width in (572, 946, 1426)], [1, 2, 3])

    def test_last_settings_card_fills_the_rest_of_its_band(self):
        for columns, count in ((2, 7), (3, 5), (3, 6), (3, 7)):
            spans = [overview.section_span(index, count, columns) for index in range(count)]
            for start in range(0, count, columns):
                self.assertEqual(sum(spans[start:start + columns]), columns, (columns, count, spans))

    def test_tall_dashboard_fits_complete_fact_rows_beside_a_readable_chart(self):
        self.assertEqual(overview.dashboard_space(946, 261, 218, 8, True), (4, 8, 145))
        self.assertEqual(overview.dashboard_space(946, 154, 218, 8, True), (4, 4, 96))
        self.assertEqual(overview.dashboard_space(946, 153, 218, 8, True), (4, 0, 153))
        self.assertEqual(overview.dashboard_space(946, 60, 218, 8, True), (4, 0, 64))
        self.assertEqual(overview.dashboard_space(946, 261, 310, 8, False), (3, 6, 96))

    def test_profile_chips_reserve_an_overflow_button_only_when_needed(self):
        self.assertEqual(overview.profile_chip_count([90, 100, 120], 322, 55), 3)
        self.assertEqual(overview.profile_chip_count([90, 100, 120], 270, 55), 2)
        self.assertEqual(overview.profile_chip_count([90, 100, 120], 120, 55), 0)

    def test_chart_fits_usual_measurements_and_keeps_an_outlier(self):
        samples = [6] * 18 + [9, 46]
        ticks, bands, spikes, events, average = overview.chart_data(samples, list(reversed(range(20))), 180, 600)
        self.assertEqual(ticks, (0, 4, 8, 12))
        self.assertEqual(spikes, [(0, 46)])
        self.assertEqual(events, [(0, 'spike')])
        self.assertEqual(len(bands), 4)
        self.assertEqual(bands[-1][1:], (6, 6, 46))
        self.assertEqual(average, '8.2')

    def test_long_range_includes_reconnect_and_crossing_events(self):
        log = overview.LatencyLog()
        log.observe('desk', True, 'local', at=200)
        log.append(6, at=201)
        log.observe('desk', True, 'remote', at=300)
        log.observe(None, False, 'remote', at=400)
        log.observe('desk', True, 'remote', at=500)
        log.append(9, at=501)
        with patch.object(overview, 'monotonic', return_value=560):
            self.assertEqual(log.recent(), ([9], [59]))
            self.assertEqual(log.recent(1800), ([6, 9], [359, 59]))
            self.assertEqual(log.events(1800), [(260, 'crossing'), (60, 'reconnect')])
        log.observe('another desk', True, 'remote', at=561)
        with patch.object(overview, 'monotonic', return_value=562):
            self.assertEqual(log.events(1800), [])
            self.assertEqual(log.recent(1800), ([], []))

    def test_latency_preserves_real_time_between_measurements_and_expires(self):
        log = overview.LatencyLog()
        log.append(6, at=18)
        log.append(12, at=20)
        log.append(24, at=140)
        log.append(18, at=200)
        with patch.object(overview, 'monotonic', return_value=200):
            self.assertEqual(log.recent(), ([12, 24, 18], [180, 60, 0]))
        with patch.object(overview, 'monotonic', return_value=381):
            self.assertEqual(log.recent(), ([], []))

    def test_scale_contains_every_measured_value(self):
        ticks = overview.latency_scale([3, 7, 11, 238])
        self.assertEqual(ticks[0], 0)
        self.assertGreaterEqual(ticks[-1], 238)
        self.assertEqual(len({right - left for left, right in zip(ticks, ticks[1:])}), 1)

    def test_live_fields_preserve_address_privacy_and_report_real_activity(self):
        settings = dict(hide_addresses=True, peers=[
            dict(id='paired', name='Synthetic computer', platform='windows', host='192.0.2.10', port=24820),
            dict(id='phone', name='Synthetic phone', platform='ios', port=0),
        ])
        card = overview.connection(settings, ('Synthetic computer', 12, True), 'paired', 'Connected',
                                   [8, 12], endpoint=('192.0.2.11', 24820))
        self.assertEqual(card['identity'], 'Computer 2 · Connected')
        with patch.object(overview.feature_flags, 'PHONE_FEATURES', True):
            fields = list(overview.live_fields(settings, card, input_status='Input on this PC',
                          transfers=[dict(state='transferring'), dict(state='complete')]))
        self.assertEqual(fields[0], ('input', 'Input owner', 'Input on this PC'))
        values = {key: value for key, _, value in fields}
        self.assertEqual(values['address'], 'Addresses hidden')
        self.assertEqual(values['phones'], '1 paired phone')
        self.assertEqual(values['transfers'], '1 active transfer')
        self.assertNotIn('192.0.2.11', repr(fields))
