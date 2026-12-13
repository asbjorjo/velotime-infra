import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import social_logins
from bootstrap import APIError


class SocialLoginTests(unittest.TestCase):
    def setUp(self):
        self.providers = {}
        self.writes = []
        self.accounts = {
            alias: {"client-id": f"{alias}-id", "client-secret": f"{alias}-secret"}
            for alias in social_logins.PROVIDERS
        }
        self.api = Mock()
        self.api.request.side_effect = self.request
        self.authentication = patch("social_logins.authenticate", return_value="operator-token")
        self.authentication.start()
        self.addCleanup(self.authentication.stop)

    def request(self, method, path, token=None, payload=None):
        alias = path.rsplit("/", 1)[-1]
        if method == "GET":
            if alias not in self.providers:
                raise APIError(404)
            result = copy.deepcopy(self.providers[alias])
            result["config"]["clientSecret"] = "**********"
            return result
        self.writes.append((method, path, copy.deepcopy(payload)))
        self.providers[payload["alias"]] = copy.deepcopy(payload)

    def reconcile(self):
        social_logins.reconcile(self.api, {"client-id": "operator"}, self.accounts)

    def test_creates_only_managed_providers_with_safe_defaults(self):
        self.reconcile()
        self.assertEqual(set(self.providers), {"google", "facebook", "strava"})
        self.assertEqual([method for method, _, _ in self.writes], ["POST", "POST", "POST"])
        for alias, provider in self.providers.items():
            self.assertEqual(provider["providerId"], social_logins.PROVIDERS[alias][0])
            self.assertTrue(provider["enabled"])
            self.assertFalse(provider["hideOnLogin"])
            self.assertFalse(provider["trustEmail"])
            self.assertFalse(provider["storeToken"])
            self.assertFalse(provider["linkOnly"])
            self.assertEqual(provider["firstBrokerLoginFlowAlias"], "first broker login")
            self.assertEqual(provider["config"]["clientId"], self.accounts[alias]["client-id"])
            self.assertEqual(provider["config"]["clientSecret"], self.accounts[alias]["client-secret"])

    def test_repeat_runs_update_same_aliases_preserve_settings_and_rotate_secrets(self):
        self.reconcile()
        self.providers["google"]["config"]["hostedDomain"] = "example.invalid"
        self.providers["google"]["internalId"] = "original-id"
        self.providers["unrelated"] = {"config": {"clientSecret": "unmanaged"}}
        self.writes.clear()
        self.accounts["google"]["client-secret"] = "rotated-secret"
        self.reconcile()
        self.assertEqual([method for method, _, _ in self.writes], ["PUT", "PUT", "PUT"])
        self.assertEqual(self.providers["google"]["internalId"], "original-id")
        self.assertEqual(self.providers["google"]["config"]["hostedDomain"], "example.invalid")
        self.assertEqual(self.providers["google"]["config"]["clientSecret"], "rotated-secret")
        self.assertEqual(self.providers["unrelated"], {"config": {"clientSecret": "unmanaged"}})

    def test_strava_uses_generic_oauth2_broker_with_athlete_claims(self):
        self.reconcile()
        strava = self.providers["strava"]
        self.assertEqual(strava["providerId"], "oauth2")
        self.assertEqual(strava["displayName"], "Strava")
        config = strava["config"]
        self.assertEqual(config["authorizationUrl"], "https://www.strava.com/oauth/authorize")
        self.assertEqual(config["tokenUrl"], "https://www.strava.com/oauth/token")
        self.assertEqual(config["userInfoUrl"], "https://www.strava.com/api/v3/athlete")
        self.assertEqual(config["clientAuthMethod"], "client_secret_post")
        self.assertEqual(config["defaultScope"], "read")
        self.assertEqual(config["userIDClaim"], "id")
        self.assertEqual(config["userNameClaim"], "username")
        self.assertEqual(config["emailClaim"], "email")
        self.assertEqual(config["givenNameClaim"], "firstname")
        self.assertEqual(config["familyNameClaim"], "lastname")
        self.assertEqual(config["syncMode"], "IMPORT")

    def test_existing_hand_configured_strava_is_adopted_and_keeps_extra_settings(self):
        self.providers["strava"] = {
            "alias": "strava",
            "providerId": "oauth2",
            "internalId": "hand-made",
            "storeToken": True,
            "config": {"clientSecret": "old", "pkceEnabled": "true", "fullNameClaim": "name"},
        }
        self.reconcile()
        strava = self.providers["strava"]
        self.assertIn(("PUT", f"{social_logins.BASE_PATH}/strava"), [(m, p) for m, p, _ in self.writes])
        self.assertEqual(strava["internalId"], "hand-made")
        self.assertFalse(strava["storeToken"])
        self.assertEqual(strava["config"]["pkceEnabled"], "true")
        self.assertEqual(strava["config"]["fullNameClaim"], "name")
        self.assertEqual(strava["config"]["clientSecret"], "strava-secret")

    def test_strava_alias_of_another_provider_type_fails_without_overwriting(self):
        self.providers["strava"] = {"providerId": "oidc", "config": {}}
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.assertNotIn("strava", [p.rsplit("/", 1)[-1] for _, p, _ in self.writes])

    def test_non_404_errors_do_not_create_providers(self):
        for status in (401, 403, 429, 500, 503):
            with self.subTest(status=status):
                self.api.request.side_effect = APIError(status)
                with self.assertRaises(APIError):
                    self.reconcile()
        self.assertEqual(self.writes, [])

    def test_alias_collision_fails_without_overwriting(self):
        self.providers["google"] = {"providerId": "oidc", "config": {}}
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.assertEqual(self.writes, [])

    @patch("social_logins.authenticate", return_value=None)
    def test_authentication_failure_does_not_modify_providers(self, authenticate):
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.api.request.assert_not_called()

    def test_readback_mismatch_is_reported(self):
        original = self.request

        def incorrect(method, path, token=None, payload=None):
            result = original(method, path, token, payload)
            if method == "GET":
                result["enabled"] = False
            return result

        self.api.request.side_effect = incorrect
        with self.assertRaises(RuntimeError):
            self.reconcile()

    def test_empty_or_missing_credentials_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for alias in social_logins.PROVIDERS:
                for field in ("client-id", "client-secret"):
                    (Path(directory) / f"{alias}-{field}").write_text("value")
            (Path(directory) / "facebook-client-secret").write_text("  \n")
            with self.assertRaises(RuntimeError):
                social_logins.provider_credentials(directory)
            (Path(directory) / "facebook-client-secret").unlink()
            with self.assertRaises(OSError):
                social_logins.provider_credentials(directory)

    @patch("social_logins.credentials", side_effect=RuntimeError("sensitive-value"))
    @patch("builtins.print")
    def test_errors_do_not_log_sensitive_details(self, output, credentials):
        self.assertEqual(social_logins.main(), 1)
        self.assertNotIn("sensitive-value", str(output.call_args_list))


if __name__ == "__main__":
    unittest.main()
