import copy
import unittest
from unittest.mock import Mock, patch

import service_clients
from bootstrap import APIError


class ServiceClientTests(unittest.TestCase):
    def setUp(self):
        self.clients = {}
        self.mapped = {}
        self.roles = {name: {"id": f"role-{name}", "name": name}
                      for roles in service_clients.CLIENT_ROLE_SCOPES.values() for name in roles}
        self.roles["velotime-user"] = {"id": "role-velotime-user", "name": "velotime-user"}
        self.client_roles = {}
        self.client_mapped = {}
        self.account_roles = {}
        self.writes = []
        self.api = Mock()
        self.api.request.side_effect = self.request

    def add(self, internal_id, client_id, **fields):
        self.clients[internal_id] = {"id": internal_id, "clientId": client_id, "fullScopeAllowed": True, **fields}
        self.mapped.setdefault(internal_id, {})

    def request(self, method, path, token=None, payload=None):
        base = service_clients.CLIENTS_PATH
        if path.endswith("/service-account-user"):
            return {"id": "account-" + path.split("/")[-2]}
        if path.startswith(service_clients.USERS_PATH + "/"):
            held = self.account_roles.setdefault(path.split("/")[-3], {})
            if method == "GET":
                return [copy.deepcopy(role) for role in held.values()]
            self.writes.append((method, path, copy.deepcopy(payload)))
            held.update({role["name"]: role for role in payload})
            return None
        if method == "POST" and path == service_clients.ROLES_PATH:
            self.writes.append((method, path, copy.deepcopy(payload)))
            self.roles[payload["name"]] = {"id": f"role-{payload['name']}", **payload}
            return None
        if path.startswith(service_clients.ROLES_PATH + "/"):
            name = path.rsplit("/", 1)[1]
            if name not in self.roles:
                raise APIError(404)
            return copy.deepcopy(self.roles[name])
        if path.startswith(f"/admin/realms/{service_clients.REALM}/identity-provider/instances"):
            if method == "GET":
                return {"alias": "kubernetes", "providerId": "kubernetes", "enabled": True}
            self.writes.append((method, path, payload))
            return None
        if method == "GET" and path.startswith(base + "?"):
            return [copy.deepcopy(client) for client in self.clients.values()]
        rest = path[len(base) + 1:].split("/")
        internal_id = rest[0]
        if len(rest) == 1:
            if method == "GET":
                return copy.deepcopy(self.clients[internal_id])
            self.writes.append((method, path, copy.deepcopy(payload)))
            self.clients[internal_id] = copy.deepcopy(payload)
            return None
        if rest[1] == "roles":
            role = self.client_roles.get((internal_id, rest[2]))
            if role is None:
                raise APIError(404)
            return copy.deepcopy(role)
        mapped = (self.mapped[internal_id] if rest[2] == "realm"
                  else self.client_mapped.setdefault((internal_id, rest[3]), {}))
        if method == "GET":
            return [copy.deepcopy(role) for role in mapped.values()]
        self.writes.append((method, path, copy.deepcopy(payload)))
        for role in payload:
            if method == "POST":
                mapped[role["name"]] = role
            else:
                mapped.pop(role["name"], None)
        return None

    def test_maps_exactly_the_listed_roles_and_turns_full_scope_off(self):
        self.add("svc-1", "velotime.webui.directory", attributes={"keep": "me"})
        self.add("svc-2", "velotime.statistics.processor")
        self.mapped["svc-2"]["velotime-user"] = self.roles["velotime-user"]
        pending = service_clients.ensure_role_scopes(self.api, "token")
        self.assertEqual(set(self.mapped["svc-1"]), {"velotime-user-directory"})
        self.assertEqual(set(self.mapped["svc-2"]), {"statistics-processor"})
        self.assertFalse(self.clients["svc-1"]["fullScopeAllowed"])
        self.assertEqual(self.clients["svc-1"]["attributes"], {"keep": "me"})
        self.assertIn("velotime-apps", pending)
        # Roles are mapped before full scope goes off, so tokens never miss a role.
        order = [(method, path.rsplit("/", 1)[-1]) for method, path, _ in self.writes if "svc-1" in path]
        self.assertLess(order.index(("POST", "realm")), order.index(("PUT", "svc-1")))

    def test_repeat_runs_write_nothing(self):
        self.add("svc-1", "velotime.webui.directory")
        service_clients.ensure_role_scopes(self.api, "token")
        self.writes.clear()
        service_clients.ensure_role_scopes(self.api, "token")
        self.assertEqual(self.writes, [])
        self.assertFalse(self.clients["svc-1"]["fullScopeAllowed"])

    def test_missing_realm_role_fails_before_full_scope_changes(self):
        del self.roles["velotime-admin"]
        self.add("web", "velotime.webui")
        with self.assertRaises(RuntimeError):
            service_clients.ensure_role_scopes(self.api, "token")
        self.assertTrue(self.clients["web"]["fullScopeAllowed"])

    def add_account_client(self):
        self.add("acct", "account")
        for name in ("manage-account", "view-profile", "manage-account-links"):
            self.client_roles[("acct", name)] = {"id": f"acct-{name}", "name": name, "clientRole": True}

    def test_missing_service_realm_roles_are_created(self):
        del self.roles["export-api"]
        service_clients.ensure_realm_roles(self.api, "token")
        self.assertEqual(self.writes, [("POST", service_clients.ROLES_PATH, {
            "name": "export-api", "description": service_clients.SERVICE_REALM_ROLES["export-api"]})])
        self.assertIn("export-api", self.roles)

    def test_service_accounts_get_their_missing_roles(self):
        self.add("stats", "velotime.statistics.processor")
        self.add("export", "velotime.export.api")
        self.account_roles["account-stats"] = {"statistics-processor": self.roles["statistics-processor"]}
        pending = service_clients.ensure_service_account_roles(self.api, "token")
        self.assertEqual(pending, ["velotime.challenges.api", "velotime.webui.directory"])
        self.assertEqual(self.writes, [("POST", f"{service_clients.USERS_PATH}/account-export/role-mappings/realm",
                                        [self.roles["export-api"]])])
        service_clients.ensure_service_account_roles(self.api, "token")
        self.assertEqual(len(self.writes), 1)

    def test_existing_service_realm_roles_are_left_alone(self):
        service_clients.ensure_realm_roles(self.api, "token")
        self.assertEqual(self.writes, [])

    def test_webui_keeps_the_account_roles_the_account_api_needs(self):
        self.add_account_client()
        self.add("web", "velotime.webui")
        self.client_mapped[("web", "acct")] = {"manage-account-links": self.client_roles[("acct", "manage-account-links")]}
        service_clients.ensure_role_scopes(self.api, "token")
        self.assertEqual(set(self.client_mapped[("web", "acct")]), {"manage-account", "view-profile"})
        self.assertEqual(set(self.mapped["web"]), {"velotime-admin"})
        self.assertFalse(self.clients["web"]["fullScopeAllowed"])
        order = [(method, path.rsplit("/", 1)[-1]) for method, path, _ in self.writes if "web" in path]
        self.assertLess(order.index(("POST", "acct")), order.index(("PUT", "web")))
        self.writes.clear()
        service_clients.ensure_role_scopes(self.api, "token")
        self.assertEqual(self.writes, [])

    def test_missing_account_role_fails_before_full_scope_changes(self):
        self.add_account_client()
        del self.client_roles[("acct", "view-profile")]
        self.add("web", "velotime.webui")
        with self.assertRaises(RuntimeError):
            service_clients.ensure_role_scopes(self.api, "token")
        self.assertTrue(self.clients["web"]["fullScopeAllowed"])

    def test_binds_service_clients_to_service_accounts(self):
        self.add("svc-1", "velotime.statistics.processor", clientAuthenticatorType="client-secret",
                 attributes={"keep": "me"})
        accounts = service_clients.service_accounts(
            '[{"clientId": "velotime.statistics.processor", "serviceAccount": "velotime:stats"},'
            ' {"clientId": "velotime.webui.directory", "serviceAccount": "velotime:webui"}]')
        pending = service_clients.ensure_service_accounts(self.api, "token", accounts)
        client = self.clients["svc-1"]
        self.assertEqual(client["clientAuthenticatorType"], "federated-jwt")
        self.assertEqual(client["attributes"], {"keep": "me", "jwt.credential.issuer": "kubernetes",
                                                "jwt.credential.sub": "system:serviceaccount:velotime:stats"})
        self.assertEqual(pending, ["velotime.webui.directory"])
        self.writes.clear()
        service_clients.ensure_service_accounts(self.api, "token", accounts)
        self.assertEqual([w for w in self.writes if "svc-1" in w[1]], [])

    def test_unbound_service_clients_go_back_to_their_secret(self):
        self.add("svc-1", "velotime.statistics.processor", clientAuthenticatorType="federated-jwt",
                 attributes={"keep": "me", "jwt.credential.issuer": "kubernetes",
                             "jwt.credential.sub": "system:serviceaccount:velotime:stats"})
        self.add("svc-2", "velotime.webui.directory", clientAuthenticatorType="federated-jwt",
                 attributes={"jwt.credential.issuer": "kubernetes", "jwt.credential.sub": "system:serviceaccount:velotime:webui"})
        accounts = service_clients.service_accounts(
            '[{"clientId": "velotime.webui.directory", "serviceAccount": "velotime:webui"}]')
        service_clients.clear_unbound_service_accounts(self.api, "token", accounts)
        self.assertEqual(self.clients["svc-1"]["clientAuthenticatorType"], "client-secret")
        self.assertEqual(self.clients["svc-1"]["attributes"],
                         {"keep": "me", "jwt.credential.issuer": "", "jwt.credential.sub": ""})
        self.assertEqual(self.clients["svc-2"]["clientAuthenticatorType"], "federated-jwt")
        self.writes.clear()
        self.clients["svc-1"]["attributes"] = {"keep": "me"}
        service_clients.clear_unbound_service_accounts(self.api, "token", accounts)
        self.assertEqual(self.writes, [])

    def test_no_accounts_touch_nothing(self):
        self.assertEqual(service_clients.ensure_service_accounts(self.api, "token", []), [])
        self.api.request.assert_not_called()

    def test_mode_is_validated(self):
        self.assertEqual(service_clients.scope_mode(None), "full")
        self.assertEqual(service_clients.scope_mode("mapped"), "mapped")
        with self.assertRaises(ValueError):
            service_clients.scope_mode("none")


class AppClientsModeTests(unittest.TestCase):
    @patch("app_clients.authenticate", return_value="token")
    @patch("service_clients.ensure_service_account_roles", return_value=[])
    @patch("service_clients.ensure_realm_roles")
    @patch("service_clients.clear_unbound_service_accounts")
    @patch("service_clients.ensure_service_accounts", return_value=[])
    @patch("service_clients.ensure_role_scopes", return_value=["velotime.webui"])
    @patch("app_clients.ensure_service_clients_full_scope")
    def test_mapped_mode_replaces_full_scope(self, full_scope, role_scopes, accounts, unbound, realm_roles, account_roles, authenticate):
        import app_clients
        api = Mock()
        written = {}

        def request(method, path, token=None, payload=None):
            if path.endswith("/client-scopes"):
                return [{"id": name, "name": name} for name in (*app_clients.DEFAULT_SCOPES, *app_clients.OPTIONAL_SCOPES)]
            if method == "GET" and "?" in path:
                return [written["client"]] if written else []
            if method == "POST" and path == app_clients.CLIENTS_PATH:
                written["client"] = {**payload, "id": "apps"}
                written["client"].pop("defaultClientScopes")
                written["client"].pop("optionalClientScopes")
                return None
            if method == "GET" and path.endswith("-client-scopes"):
                return [{"name": name} for name in (*app_clients.DEFAULT_SCOPES, *app_clients.OPTIONAL_SCOPES)]
            if method == "GET":
                return written["client"]
            return None

        api.request.side_effect = request
        pending = app_clients.reconcile(api, {}, app_clients.redirect_uris(None), "mapped", [("c", "s")])
        self.assertFalse(written["client"]["fullScopeAllowed"])
        full_scope.assert_not_called()
        role_scopes.assert_called_once()
        accounts.assert_called_once_with(api, "token", [("c", "s")])
        unbound.assert_called_once_with(api, "token", [("c", "s")])
        realm_roles.assert_called_once_with(api, "token")
        account_roles.assert_called_once_with(api, "token")
        self.assertEqual(pending, ["velotime.webui"])


if __name__ == "__main__":
    unittest.main()
