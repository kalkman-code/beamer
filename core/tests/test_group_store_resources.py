"""Secret Service connections are scoped to one identity lookup."""
from types import SimpleNamespace
import unittest
from unittest import mock

from core import group_store


class ConnectionLifetimeTests(unittest.TestCase):
    def test_connection_closes_for_lookup_creation_and_failure(self):
        for mode in ("found", "new", "locked", "unavailable", "search_error"):
            with self.subTest(mode=mode):
                connection, collection, item = mock.Mock(), mock.Mock(), mock.Mock()
                collection.is_locked.return_value = mode == "locked"
                collection.search_items.return_value = [item] if mode == "found" else []
                item.is_locked.return_value = False
                item.get_secret.return_value = b"x" * 32
                service = SimpleNamespace(dbus_init=mock.Mock(return_value=connection),
                                          Collection=mock.Mock(return_value=collection),
                                          ItemNotFoundException=type("ItemNotFoundException", (Exception,), {}))
                if mode == "unavailable":
                    service.Collection.side_effect = OSError("no service")
                if mode == "search_error":
                    collection.search_items.side_effect = OSError("disconnected")
                with mock.patch.dict("sys.modules", {"secretstorage": service}):
                    if mode in ("locked", "unavailable", "search_error"):
                        with self.assertRaises(OSError):
                            group_store._linux_seed("synthetic")
                    else:
                        self.assertEqual(len(group_store._linux_seed("synthetic")), 32)
                connection.close.assert_called_once()

    def test_missing_default_keyring_is_refused_without_creating_one(self):
        # get_default_collection and create_collection make a new keyring, which opens a desktop
        # password prompt and blocks start-up until someone answers it.
        connection = mock.Mock()
        missing = type("ItemNotFoundException", (Exception,), {})
        service = SimpleNamespace(dbus_init=mock.Mock(return_value=connection),
                                  Collection=mock.Mock(side_effect=missing("no default alias")),
                                  ItemNotFoundException=missing,
                                  get_default_collection=mock.Mock(),
                                  create_collection=mock.Mock())
        with mock.patch.dict("sys.modules", {"secretstorage": service}):
            with self.assertRaises(OSError):
                group_store._linux_seed("synthetic")
        # Only the default alias: the session collection would lose the identity at logout.
        service.Collection.assert_called_once_with(connection)
        service.get_default_collection.assert_not_called()
        service.create_collection.assert_not_called()
        connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
