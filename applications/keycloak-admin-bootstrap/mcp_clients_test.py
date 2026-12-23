import copy
import unittest
from unittest.mock import Mock

import mcp_clients
from bootstrap import REALM


class FakeKeycloak:
    """Client scopes with protocol mappers, clients with default/optional scopes and realm role scope mappings."""

    def __init__(self):
        self.scopes = {f"scope-{name}": {"id": f"scope-{name}", "name": name, "attributes": {}}
                       for name in ("basic", "roles", "velotime", "offline_access", "profile")}
        self.mappers = {}
        self.clients = {}
        self.assigned = {}
        self.realm_mappings = {}
        self.writes = []
        self.counter = 0

    def next_id(self, prefix):
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def request(self, method, path, token=None, payload=None):
        if method != "GET":
            self.writes.append((method, path))
        scopes = mcp_clients.SCOPES_PATH
        clients = mcp_clients.CLIENTS_PATH
        if path == scopes:
            if method == "GET":
                return [copy.deepcopy(scope) for scope in self.scopes.values()]
            scope_id = self.next_id("scope")
            self.scopes[scope_id] = {**copy.deepcopy(payload), "id": scope_id}
            return None
        if path.startswith(scopes + "/"):
            rest = path[len(scopes) + 1:].split("/")
            if len(rest) == 1:
                self.scopes[rest[0]] = copy.deepcopy(payload)
                return None
            models = self.mappers.setdefault(rest[0], {})
            if len(rest) == 3:
                if method == "GET":
                    return [copy.deepcopy(mapper) for mapper in models.values()]
                mapper_id = self.next_id("mapper")
                models[mapper_id] = {**copy.deepcopy(payload), "id": mapper_id}
                return None
            if method == "DELETE":
                del models[rest[3]]
            else:
                models[rest[3]] = copy.deepcopy(payload)
            return None
        if path.startswith(f"/admin/realms/{REALM}/roles/"):
            return {"name": path.rsplit("/", 1)[1]}
        if method == "GET" and path.startswith(clients + "?"):
            return [copy.deepcopy(client) for client in self.clients.values()]
        if method == "POST" and path == clients:
            client = copy.deepcopy(payload)
            client_id = self.next_id("client")
            client["id"] = client_id
            by_name = {scope["name"]: scope_id for scope_id, scope in self.scopes.items()}
            self.assigned[client_id] = {
                "default-client-scopes": {by_name[name] for name in client.pop("defaultClientScopes")},
                "optional-client-scopes": {by_name[name] for name in client.pop("optionalClientScopes")},
            }
            self.clients[client_id] = client
            return None
        rest = path[len(clients) + 1:].split("/")
        client_id = rest[0]
        if len(rest) == 1:
            if method == "GET":
                return copy.deepcopy(self.clients[client_id])
            self.clients[client_id] = copy.deepcopy(payload)
            return None
        if rest[1] == "scope-mappings":
            held = self.realm_mappings.setdefault(client_id, set())
            if method == "GET":
                return [{"name": name} for name in sorted(held)]
            names = {role["name"] for role in payload}
            if method == "POST":
                held |= names
            else:
                held -= names
            return None
        kind = rest[1]
        assigned = self.assigned[client_id][kind]
        if method == "GET":
            return [{"name": self.scopes[scope_id]["name"], "id": scope_id} for scope_id in sorted(assigned)]
        if method == "PUT":
            assigned.add(rest[2])
        else:
            assigned.discard(rest[2])
        return None

    def client(self, client_id):
        return next(client for client in self.clients.values() if client["clientId"] == client_id)

    def scope_names(self, client_id, kind):
        internal = self.client(client_id)["id"]
        return {self.scopes[scope_id]["name"] for scope_id in self.assigned[internal][kind]}

    def mcp_mappers(self):
        scope = next(scope for scope in self.scopes.values() if scope["name"] == mcp_clients.SCOPE)
        return {mapper["name"]: mapper for mapper in self.mappers.get(scope["id"], {}).values()}


class McpClientTests(unittest.TestCase):
    URL = "https://mcp.example.net/"

    def setUp(self):
        self.keycloak = FakeKeycloak()
        self.api = Mock()
        self.api.request.side_effect = self.keycloak.request

    def reconcile(self, urls=None):
        mcp_clients.reconcile(self.api, "operator-token", [self.URL] if urls is None else urls)

    def test_nothing_without_resources(self):
        self.reconcile([])
        self.assertEqual([], self.keycloak.writes)

    def test_scope_puts_the_server_and_the_exchange_client_in_the_audience_with_consent_text(self):
        self.reconcile()
        scope = next(scope for scope in self.keycloak.scopes.values() if scope["name"] == "velotime-mcp")
        self.assertEqual("true", scope["attributes"]["display.on.consent.screen"])
        self.assertTrue(scope["attributes"]["consent.screen.text"])
        mappers = self.keycloak.mcp_mappers()
        self.assertEqual(self.URL, mappers["mcp-resource-0"]["config"]["included.custom.audience"])
        self.assertEqual("velotime.mcp.server", mappers["mcp-token-exchange"]["config"]["included.client.audience"])

    def test_public_client_has_consent_pkce_the_assistant_redirects_and_no_api_audience(self):
        self.reconcile()
        client = self.keycloak.client("velotime-mcp")
        self.assertTrue(client["publicClient"])
        self.assertTrue(client["consentRequired"])
        self.assertFalse(client["fullScopeAllowed"])
        self.assertEqual("S256", client["attributes"]["pkce.code.challenge.method"])
        self.assertIn("https://claude.ai/api/mcp/auth_callback", client["redirectUris"])
        self.assertIn("https://callback.mistral.ai/v1/integrations_auth/oauth2_callback", client["redirectUris"])
        self.assertIn("https://vscode.dev/redirect", client["redirectUris"])
        self.assertIn("http://127.0.0.1/*", client["redirectUris"])
        self.assertEqual({"basic", "velotime-mcp"}, self.keycloak.scope_names("velotime-mcp", "default-client-scopes"))
        self.assertNotIn("velotime", self.keycloak.scope_names("velotime-mcp", "optional-client-scopes"))

    def test_exchange_client_is_confidential_with_token_exchange_the_api_scope_and_no_roles(self):
        self.reconcile()
        client = self.keycloak.client("velotime.mcp.server")
        self.assertFalse(client["publicClient"])
        self.assertFalse(client["standardFlowEnabled"])
        self.assertFalse(client["serviceAccountsEnabled"])
        self.assertEqual("true", client["attributes"]["standard.token.exchange.enabled"])
        self.assertEqual({"basic", "velotime"}, self.keycloak.scope_names("velotime.mcp.server", "default-client-scopes"))
        self.assertFalse(client["fullScopeAllowed"])
        self.assertEqual(set(), self.keycloak.realm_mappings.get(client["id"], set()))

    def test_repeat_runs_keep_the_binding_restore_settings_and_drop_stray_scopes_and_mappers(self):
        self.reconcile()
        exchange = self.keycloak.client("velotime.mcp.server")
        # The service account binding (service_clients) and drift made by hand.
        exchange["clientAuthenticatorType"] = "federated-jwt"
        exchange["attributes"]["jwt.credential.sub"] = "velotime:velotime-mcp"
        exchange["attributes"]["standard.token.exchange.enabled"] = "false"
        public = self.keycloak.client("velotime-mcp")
        public["consentRequired"] = False
        self.keycloak.assigned[public["id"]]["default-client-scopes"].add("scope-velotime")
        scope = next(scope for scope in self.keycloak.scopes.values() if scope["name"] == "velotime-mcp")
        self.keycloak.mappers[scope["id"]]["stray"] = {"id": "stray", "name": "mcp-resource-9", "protocolMapper": "oidc-audience-mapper",
                                                       "config": {"included.custom.audience": "https://old.example.net/"}}
        self.reconcile()
        exchange = self.keycloak.client("velotime.mcp.server")
        self.assertEqual("federated-jwt", exchange["clientAuthenticatorType"])
        self.assertEqual("velotime:velotime-mcp", exchange["attributes"]["jwt.credential.sub"])
        self.assertEqual("true", exchange["attributes"]["standard.token.exchange.enabled"])
        self.assertTrue(self.keycloak.client("velotime-mcp")["consentRequired"])
        self.assertNotIn("velotime", self.keycloak.scope_names("velotime-mcp", "default-client-scopes"))
        self.assertNotIn("mcp-resource-9", self.keycloak.mcp_mappers())
        self.assertEqual(1, sum(1 for client in self.keycloak.clients.values() if client["clientId"] == "velotime-mcp"))

    def test_resources_must_be_https_urls(self):
        self.assertEqual([self.URL], mcp_clients.resources(f" {self.URL} ,{self.URL}"))
        self.assertEqual([], mcp_clients.resources(None))
        for bad in ("http://mcp.example.net/", "https://*.example.net/", "https://mcp.example.net/?x=1"):
            with self.assertRaises(RuntimeError):
                mcp_clients.resources(bad)


if __name__ == "__main__":
    unittest.main()
