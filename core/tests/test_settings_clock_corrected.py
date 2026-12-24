import base64
import copy
import unittest

from core import settings_sync as sync

A, B, C = [base64.urlsafe_b64encode(bytes([n]) * 16).decode().rstrip('=') for n in (1, 2, 3)]
NOW = 1_800_000_000
AHEAD = NOW + 400 * sync.DAY


class Computer:
    def __init__(self, ident, clock=NOW):
        self.ident, self.clock = ident, clock
        self.values = {'resistance_px': 50, 'glow_style': 'glow'}
        self.settings = {'same_set_at': NOW - 1000, 'same_by': C, 'same_stamps': {},
                         'machine_id': ident, 'name': ident[:3], 'name_set_at': NOW - 900, 'name_by': ident,
                         'peers': [], 'design_set_at': NOW - 900, 'design_by': ident}

    def change(self, **values):
        after = dict(self.values, **values)
        held = sync.held_stamps(self.settings['same_stamps'], self.settings['same_set_at'], self.settings['same_by'])
        held, stamp = sync.stamp_changes(held, self.values, after, self.ident,
                                         floor=self.settings['same_set_at'], now=self.clock)
        self.settings.update(same_stamps=sync.stored_stamps(held), same_set_at=stamp, same_by=self.ident)
        self.values = after

    def message(self):
        s = self.settings
        return copy.deepcopy(sync.message_data(True, s['same_set_at'], self.values, by=s['same_by'],
            names=sync.names_from_settings(s), groups=sync.ALL_GROUPS,
            stamps=sync.held_stamps(s['same_stamps'], s['same_set_at'], s['same_by'])))

    def receive(self, data, settle=True):
        settled = settle and sync.settle_clock(self.settings, data, self.ident, now=self.clock)
        s = self.settings
        merged = sync.merge(data, s['same_stamps'], s['same_set_at'], {'f13'}, by_here=s['same_by'], on_here=True,
                            now=self.clock, current_groups=sync.ALL_GROUPS, own_id=self.ident)
        if merged is None:
            return settled
        self.values.update(merged['values'])
        held = sync.held_stamps(s['same_stamps'], s['same_set_at'], s['same_by'])
        held.update(merged['stamps'])
        s['same_stamps'] = sync.stored_stamps(held)
        if merged['policy'] is not None:
            s.update(same_set_at=merged['policy'][1], same_by=data['by'])
        return settled


def link(one, other, settle=True):
    for _ in range(3):
        other.receive(one.message(), settle)
        one.receive(other.message(), settle)


class CorrectedClockTests(unittest.TestCase):
    def corrected(self):
        a, b = Computer(A), Computer(B)
        a.clock = AHEAD
        a.change(glow_style='beam')
        a.settings['name_set_at'] = AHEAD
        link(a, b)
        a.clock = NOW
        return a, b

    def test_a_corrected_clock_shares_again_both_ways(self):
        a, b = self.corrected()
        link(a, b)
        self.assertEqual('beam', b.values['glow_style'])
        a.clock = b.clock = NOW + 10
        a.change(resistance_px=90)
        link(a, b)
        self.assertEqual(90, b.values['resistance_px'])
        a.clock = b.clock = NOW + 20
        b.change(resistance_px=20)
        link(a, b)
        self.assertEqual(20, a.values['resistance_px'])
        self.assertLessEqual(a.settings['name_set_at'], NOW)

    def test_a_clock_far_behind_still_works(self):
        for years, settled in ((1, False), (10, False)):
            for author in 'ab':
                with self.subTest(years=years, author=author):
                    a, b = Computer(A), Computer(B)
                    (a if author == 'a' else b).change(glow_style='beam')
                    link(a, b)
                    before = copy.deepcopy(a.settings)
                    a.clock = NOW - years * 365 * sync.DAY
                    self.assertFalse(a.receive(b.message()))
                    self.assertEqual(before, a.settings)
                    a.change(resistance_px=90)
                    link(a, b)
                    self.assertEqual(90, b.values['resistance_px'])
                    self.assertEqual('beam', b.values['glow_style'])

    def test_stamps_from_another_computer_mean_this_clock_is_behind(self):
        a, b, c = Computer(A), Computer(B), Computer(C)
        c.change(glow_style='beam')
        link(a, c)
        a.clock = NOW - 100 * sync.DAY
        a.change(resistance_px=90)
        stale = b.message()
        for holder, key, _by in sync._stamps_in(stale):
            holder[key] = NOW - 300 * sync.DAY
        self.assertFalse(a.receive(stale))
        link(a, c)
        self.assertEqual(90, c.values['resistance_px'])

    def test_within_a_day_nothing_moves(self):
        a, b = Computer(A), Computer(B)
        a.clock = NOW + sync.DAY
        a.change(glow_style='beam')
        a.clock = NOW
        self.assertFalse(sync.settle_clock(a.settings, b.message(), A, now=NOW))

    def test_messages_without_shared_values_prove_nothing(self):
        a, b = self.corrected()
        before = copy.deepcopy(a.settings)
        for data in (None, {}, {'on': True}, dict(b.message(), on=False), sync.desk_message_data(b.message(), {}),
                     dict(b.message(), set_at=NOW + 2 * sync.DAY)):
            self.assertFalse(sync.settle_clock(a.settings, data, A, now=NOW))
        self.assertEqual(before, a.settings)

    def test_every_saved_kind_of_stamp_is_lowered(self):
        a, b = self.corrected()
        a.settings.update(layout_set_at=AHEAD, layout_by=A, crossing_desk={
            'active': {'value': 'desk', 'set_at': AHEAD, 'by': A}, 'status': {A: {'value': {'mode': [AHEAD, A]}}}})
        a.settings['peers'] = [{'id': B, 'label': 'x', 'label_set_at': AHEAD, 'label_by': A,
                                'side_set_at': AHEAD, 'side_by': A, 'paired_at': NOW}]
        self.assertTrue(sync.settle_clock(a.settings, b.message(), A, now=NOW))
        self.assertFalse([1 for holder, key, _by in sync._stamps_in(a.settings) if holder[key] > NOW])


if __name__ == '__main__':
    unittest.main()
