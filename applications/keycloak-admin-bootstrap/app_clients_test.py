import copy
import unittest
from unittest.mock import Mock, patch

import app_clients
from bootstrap import APIError


class AppClientTests(unittest.TestCase):
    def setUp(self):
        self.clients = {}
        self.scopes = {name: f"scope-{name}" for name in (*app_clients.DEFAULT_SCOPES, *app_clients.OPTIONAL_SCOPES, "microprofile-jwt")}
        self.assigned = {}
        self.writes = []
        self.api = Mock()
        self.api.request.side_effect = self.request
        self.authentication = patch("app_clients.authenticate", return_value="operator-token")
        self.authentication.start()
        self.addCleanup(self.authentication.stop)

    def request(self, method, path, token=None, payload=None):
        base = app_clients.CLIENTS_PATH
        if path.endswith("/service-account-user"):
            return {"id": "account-" + path.split("/")[-2]}
        if "/role-mappings/realm" in path:
            # The service accounts hold their roles (service_clients_test covers assigning them).
            return [{"name": name} for roles in app_clients.service_clients.SERVICE_ACCOUNT_ROLES.values() for name in roles]
        if path.startswith(f"/admin/realms/{app_clients.REALM}/roles/") and method == "GET":
            # The service realm roles exist (service_clients_test covers creating them).
            return {"name": path.rsplit("/", 1)[1]}
        if path == f"/admin/realms/{app_clients.REALM}/client-scopes":
            return [{"id": scope_id, "name": name} for name, scope_id in self.scopes.items()]
        if method == "GET" and path.startswith(base + "?"):
            return [copy.deepcopy(client) for client in self.clients.values()]
        if method == "POST" and path == base:
            self.writes.append((method, path, copy.deepcopy(payload)))
            client = copy.deepcopy(payload)
            client["id"] = "internal-1"
            self.assigned["internal-1"] = {
                "default-client-scopes": set(client.pop("defaultClientScopes")),
                "optional-client-scopes": set(client.pop("optionalClientScopes")),
            }
            self.clients["internal-1"] = client
            return None
        rest = path[len(base) + 1:].split("/")
        client_id = rest[0]
        if len(rest) == 1:
            if method == "GET":
                return copy.deepcopy(self.clients[client_id])
            self.writes.append((method, path, copy.deepcopy(payload)))
            self.clients[client_id] = copy.deepcopy(payload)
            return None
        kind = rest[1]
        if method == "GET":
            return [{"name": name, "id": self.scopes[name]} for name in sorted(self.assigned[client_id][kind])]
        self.writes.append((method, path, None))
        name = next(name for name, scope_id in self.scopes.items() if scope_id == rest[2])
        self.assigned[client_id][kind].add(name)
        return None

    def reconcile(self, uris=None):
        return app_clients.reconcile(self.api, {"client-id": "operator"}, uris or app_clients.redirect_uris(None))

    def test_mcp_clients_exist_before_the_service_accounts_are_bound(self):
        order = []
        with patch("app_clients.mcp_clients.reconcile", side_effect=lambda api, token, urls: order.append(("mcp", urls))), \
                patch("app_clients.service_clients.ensure_service_accounts", side_effect=lambda api, token, accounts: order.append(("bind", accounts)) or []):
            app_clients.reconcile(self.api, {"client-id": "operator"}, app_clients.redirect_uris(None),
                                  accounts=[("velotime.mcp.server", "velotime:velotime-mcp")], mcp_resources=["https://mcp.example.net/"])
        self.assertEqual([("mcp", ["https://mcp.example.net/"]), ("bind", [("velotime.mcp.server", "velotime:velotime-mcp")])], order)

    def test_creates_a_public_pkce_client_with_consent_and_the_api_audience_scope(self):
        self.reconcile()
        client = self.clients["internal-1"]
        self.assertEqual(client["clientId"], "velotime-apps")
        self.assertTrue(client["publicClient"])
        self.assertTrue(client["consentRequired"])
        self.assertTrue(client["standardFlowEnabled"])
        self.assertFalse(client["implicitFlowEnabled"])
        self.assertFalse(client["directAccessGrantsEnabled"])
        self.assertFalse(client["serviceAccountsEnabled"])
        self.assertEqual(client["attributes"]["pkce.code.challenge.method"], "S256")
        self.assertEqual(client["redirectUris"], ["http://127.0.0.1/*"])
        self.assertIn("velotime", self.assigned["internal-1"]["default-client-scopes"])
        self.assertEqual(self.assigned["internal-1"]["optional-client-scopes"], {"offline_access"})

    def test_repeat_runs_restore_settings_keep_unmanaged_fields_and_add_missing_scopes(self):
        self.reconcile()
        client = self.clients["internal-1"]
        client["consentRequired"] = False
        client["directAccessGrantsEnabled"] = True
        client["attributes"]["client.secret.creation.time"] = "1"
        client["rootUrl"] = "https://apps.example.invalid"
        self.assigned["internal-1"]["default-client-scopes"].discard("velotime")
        self.writes.clear()

        self.reconcile(app_clients.redirect_uris("me.veloti.example:/callback"))

        self.assertEqual([method for method, _, _ in self.writes], ["PUT", "PUT"])
        client = self.clients["internal-1"]
        self.assertTrue(client["consentRequired"])
        self.assertFalse(client["directAccessGrantsEnabled"])
        self.assertEqual(client["attributes"]["client.secret.creation.time"], "1")
        self.assertEqual(client["rootUrl"], "https://apps.example.invalid")
        self.assertEqual(client["redirectUris"], ["http://127.0.0.1/*", "me.veloti.example:/callback"])
        self.assertIn("velotime", self.assigned["internal-1"]["default-client-scopes"])

    def test_service_clients_get_full_scope_and_keep_their_settings(self):
        self.clients["svc-1"] = {"id": "svc-1", "clientId": "velotime.webui.directory", "fullScopeAllowed": False,
                                 "serviceAccountsEnabled": True, "attributes": {"keep": "me"}}
        self.clients["svc-2"] = {"id": "svc-2", "clientId": "velotime.statistics.processor", "fullScopeAllowed": True}
        self.clients["svc-3"] = {"id": "svc-3", "clientId": "velotime.export.api", "fullScopeAllowed": True}
        self.clients["svc-4"] = {"id": "svc-4", "clientId": "velotime.challenges.api", "fullScopeAllowed": True}
        pending = self.reconcile()
        self.assertTrue(self.clients["svc-1"]["fullScopeAllowed"])
        self.assertTrue(self.clients["svc-1"]["serviceAccountsEnabled"])
        self.assertEqual(self.clients["svc-1"]["attributes"], {"keep": "me"})
        self.assertNotIn(("PUT", f"{app_clients.CLIENTS_PATH}/svc-2"), [(m, p) for m, p, _ in self.writes])
        self.assertEqual(pending, [])

    def test_redirect_uris_reject_wildcards_and_values_without_a_scheme(self):
        for value in ("*", "/*", "callback", ":/callback"):
            with self.subTest(value=value):
                with self.assertRaises(RuntimeError):
                    app_clients.redirect_uris(value)
        self.assertEqual(app_clients.redirect_uris(" , http://127.0.0.1/*"), ["http://127.0.0.1/*"])

    def test_missing_realm_scope_fails_before_any_write(self):
        del self.scopes["velotime"]
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.assertEqual(self.writes, [])

    def test_errors_do_not_create_clients(self):
        for status in (401, 403, 500):
            with self.subTest(status=status):
                self.api.request.side_effect = APIError(status)
                with self.assertRaises(APIError):
                    self.reconcile()
        self.assertEqual(self.writes, [])

    @patch("app_clients.authenticate", return_value=None)
    def test_authentication_failure_does_not_modify_clients(self, authenticate):
        with self.assertRaises(RuntimeError):
            self.reconcile()
        self.api.request.assert_not_called()

    def test_readback_mismatch_is_reported(self):
        original = self.request

        def incorrect(method, path, token=None, payload=None):
            result = original(method, path, token, payload)
            if method == "GET" and isinstance(result, dict):
                result["publicClient"] = False
            return result

        self.api.request.side_effect = incorrect
        with self.assertRaises(RuntimeError):
            self.reconcile()

    @patch("app_clients.credentials", side_effect=RuntimeError("sensitive-value"))
    @patch("builtins.print")
    def test_errors_do_not_log_sensitive_details(self, output, credentials):
        self.assertEqual(app_clients.main(), 1)
        self.assertNotIn("sensitive-value", str(output.call_args_list))


if __name__ == "__main__":
    unittest.main()
