"""Exercise the test controller with an independent wire client before phone runs."""

import json
import os
import unittest
from urllib.request import Request, urlopen

from core.pairing import read_qr
from core.tests.responder_harness import ident, wait_for
from core.tests.spec_phone import Phone


def control(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = Request(os.environ.get('E2E_CONTROL_URL', 'http://127.0.0.1:47861') + path, data=data,
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


class DesktopHarnessTests(unittest.TestCase):
    def test_pair_input_disconnect_reconnect_and_no_credentials_in_state(self):
        for index, method in enumerate(("code", "qr")):
            with self.subTest(method=method):
                offer = control("/pair?method=" + method)
                phone = Phone(ident(100 + index), "E2E wire probe", "ios")
                secret = read_qr(offer["qr"])["secret"] if method == "qr" else None
                phone.pair(offer["port"], offer["code"], qr_secret=secret)
                link = phone.connect(offer["desktop_id"])
                self.addCleanup(link.close)
                phone.take(offer["desktop_id"])
                self.assertIsNotNone(link.expect("accept"))
                control("/reset", {})
                link.input("text", text="E2E café 日本語 한글")
                self.assertTrue(wait_for(lambda: ["text", "E2E café 日本語 한글"] in control("/state")["events"]))
                state = control("/state")
                self.assertEqual(len(state["peers"]), 1)
                self.assertNotIn("token", state["peers"][0])
                control("/disconnect", {})
                self.assertTrue(link.closed.wait(3))
                link.close()
                link = phone.connect(offer["desktop_id"])
                self.addCleanup(link.close)
                phone.take(offer["desktop_id"])
                self.assertIsNotNone(link.expect("accept"))
                link.input("mousemove", dx=13, dy=7)
                self.assertTrue(wait_for(lambda: ["move", 13, 7] in control("/state")["events"]))
                link.close()

    def test_mobile_tab_qr_untrust_repair_and_stale_code(self):
        offer = control("/pair?method=qr")
        if offer["legacy"]:
            self.skipTest("1.5.5 has no Mobile tab QR or untrust hook")
        self.assertEqual(sorted(offer["pocket_qr"]), ["android", "ios"])
        for platform, text in offer["pocket_qr"].items():
            self.assertTrue(text.startswith(f"https://beamerapp.co.uk/pocket/{platform}#pair="))
            self.assertEqual(read_qr(text), read_qr(offer["qr"]))
        phone = Phone(ident(120), "E2E trust probe", "android")
        phone.pair(offer["port"], offer["code"], qr_secret=read_qr(offer["pocket_qr"]["android"])["secret"])
        link = phone.connect(offer["desktop_id"])
        self.addCleanup(link.close)
        phone.take(offer["desktop_id"])
        self.assertIsNotNone(link.expect("accept"))
        phone_id = control("/state")["peers"][0]["id"]

        control("/untrust", {"id": phone_id})
        self.assertTrue(link.closed.wait(3))
        self.assertEqual(control("/state")["peers"], [])
        with self.assertRaises((ValueError, OSError, EOFError)):
            phone.connect(offer["desktop_id"]).close()

        stale = control("/pair?method=qr&keep=1")
        control("/pair/cancel", {})
        phone.peers.clear()
        with self.assertRaises((ValueError, OSError, EOFError)):
            phone.pair(stale["port"], stale["code"], qr_secret=read_qr(stale["qr"])["secret"])
        self.assertEqual(control("/state")["peers"], [])

        fresh = control("/pair?method=qr&keep=1")
        phone.pair(fresh["port"], fresh["code"], qr_secret=read_qr(fresh["pocket_qr"]["ios"])["secret"])
        link = phone.connect(fresh["desktop_id"])
        self.addCleanup(link.close)
        phone.take(fresh["desktop_id"])
        self.assertIsNotNone(link.expect("accept"))
        control("/reset", {})
        link.input("mousemove", dx=3, dy=4)
        self.assertTrue(wait_for(lambda: ["move", 3, 4] in control("/state")["events"]))
        self.assertEqual([p["id"] for p in control("/state")["peers"]], [phone_id])


if __name__ == "__main__":
    unittest.main()
