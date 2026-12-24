
import unittest

from core import protocol
from core.tests.responder_harness import B, C, TOKENS
import secure_settings
from secure_settings import Status, rule_addresses, still_approved

ONE, TWO = protocol.id_text(bytes(range(16))), protocol.id_text(bytes(range(16, 32)))
TOKEN, NEW_TOKEN = TOKENS[B], TOKENS[C]


def rule(*addresses, active="TRUE", name=secure_settings.RULE_NAME):
    remote = "".join(f"RA6={item}|" if ":" in item else f"RA4={item}|" for item in addresses)
    return f"v2.33|Action=Allow|Active={active}|Dir=In|Protocol=6|LPort=24822|{remote}App=C:\\x.exe|Name={name}|"


class StillApprovedTests(unittest.TestCase):
    def status(self, token=TOKEN, **fields):
        values = dict(installed=True, running=True, approved=(ONE,), addresses=("192.0.2.1",),
                      pairings=((ONE, protocol.key_id(token).hex()),))
        values.update(fields)
        return Status(**values)

    def peer(self, **fields):
        return dict({"id": ONE, "token": TOKEN, "host": "192.0.2.1"}, **fields)

    def test_the_same_pairing_at_the_approved_address_stays_approved(self):
        self.assertTrue(still_approved(self.status(), ONE, self.peer()))
        self.assertTrue(still_approved(self.status(), ONE, self.peer(host="::ffff:192.0.2.1")))
        self.assertFalse(still_approved(self.status(), TWO, self.peer(id=TWO)))

    def test_pairing_again_ends_the_approval(self):
        self.assertFalse(still_approved(self.status(), ONE, self.peer(token=NEW_TOKEN)))
        self.assertFalse(still_approved(self.status(running=False, addresses=None), ONE, self.peer(token=NEW_TOKEN)))

    def test_a_new_address_ends_the_approval(self):
        self.assertFalse(still_approved(self.status(), ONE, self.peer(host="192.0.2.9")))
        self.assertFalse(still_approved(self.status(addresses=()), ONE, self.peer()))
        self.assertFalse(still_approved(self.status(), ONE, self.peer(host="2001:db8::1")))

    def test_what_cannot_be_read_counts_as_approved(self):
        self.assertTrue(still_approved(self.status(pairings=(), addresses=None), ONE, self.peer(host="192.0.2.9")))
        self.assertTrue(still_approved(self.status(), ONE, self.peer(host="office-mac.local")))
        self.assertTrue(still_approved(self.status(running=False, addresses=None), ONE, self.peer(host="192.0.2.9")))

    def test_every_way_windows_writes_an_address(self):
        for allowed in ("192.0.2.0/255.255.255.0", "192.0.2.1/32", "192.0.2.1-192.0.2.4"):
            self.assertTrue(still_approved(self.status(addresses=(allowed,)), ONE, self.peer()), allowed)
        for allowed in ("192.0.3.0/24", "192.0.2.2-192.0.2.4", "LocalSubnet", ""):
            self.assertFalse(still_approved(self.status(addresses=(allowed,)), ONE, self.peer()), allowed)
        self.assertTrue(still_approved(self.status(addresses=("2001:db8::1",)), ONE, self.peer(host="2001:db8::1%7")))


class RuleTests(unittest.TestCase):
    def test_only_the_service_s_own_open_rule_counts(self):
        other = rule("192.0.2.7", name="Beamer Secure Desktop (TCP-In) copy")
        self.assertEqual(rule_addresses([other, rule("192.0.2.1", "2001:db8::1")]), ("192.0.2.1", "2001:db8::1"))
        self.assertEqual(rule_addresses([rule("192.0.2.1", active="FALSE")]), ())
        self.assertIsNone(rule_addresses([other]))


if __name__ == "__main__":
    unittest.main()
