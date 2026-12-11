import copy
import unittest
from unittest.mock import Mock, patch

import realm_settings


class RealmSettingsTests(unittest.TestCase):
    def setUp(self):
        self.realm = {"realm": "velotime", "displayName": "VeloTime Realm", "loginTheme": None,
                      "internationalizationEnabled": False, "supportedLocales": [], "registrationAllowed": True}
        self.themes = ["keycloak", "keycloak.v2", "velotime"]
        self.writes = []
        self.api = Mock()
        self.api.request.side_effect = self.request
        self.authentication = patch("realm_settings.authenticate", return_value="operator-token")
        self.authentication.start()
        self.addCleanup(self.authentication.stop)

    def request(self, method, path, token=None, payload=None):
        if path == "/admin/serverinfo":
            return {"themes": {"login": [{"name": name} for name in self.themes]}}
        if method == "GET":
            return copy.deepcopy(self.realm)
        self.writes.append(copy.deepcopy(payload))
        self.realm.update(payload)

    def test_selects_the_theme_and_languages_without_touching_other_settings(self):
        self.assertTrue(realm_settings.reconcile(self.api, {"client-id": "operator"}))

        self.assertEqual([realm_settings.SETTINGS], self.writes)
        self.assertEqual("velotime", self.realm["loginTheme"])
        self.assertEqual(["en", "nb"], self.realm["supportedLocales"])
        self.assertNotIn("registrationAllowed", self.writes[0])

    def test_writes_nothing_when_the_realm_already_matches(self):
        self.realm.update(copy.deepcopy(realm_settings.SETTINGS))
        self.realm["supportedLocales"] = ["nb", "en"]

        self.assertTrue(realm_settings.reconcile(self.api, {"client-id": "operator"}))

        self.assertEqual([], self.writes)

    def test_leaves_the_realm_alone_while_keycloak_lacks_the_theme(self):
        self.themes = ["keycloak", "keycloak.v2"]

        self.assertFalse(realm_settings.reconcile(self.api, {"client-id": "operator"}))

        self.assertEqual([], self.writes)

    def test_fails_when_the_update_does_not_stick(self):
        self.request_original = self.request

        def ignore_writes(method, path, token=None, payload=None):
            if method == "PUT":
                self.writes.append(payload)
                return None
            return self.request_original(method, path, token, payload)

        self.api.request.side_effect = ignore_writes

        with self.assertRaises(RuntimeError):
            realm_settings.reconcile(self.api, {"client-id": "operator"})

    def test_fails_without_operator_access(self):
        with patch("realm_settings.authenticate", return_value=None):
            with self.assertRaises(RuntimeError):
                realm_settings.reconcile(self.api, {"client-id": "operator"})


if __name__ == "__main__":
    unittest.main()
