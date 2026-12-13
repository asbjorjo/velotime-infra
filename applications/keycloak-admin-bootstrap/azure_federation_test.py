import copy
import json
import unittest
from unittest.mock import Mock, patch

import azure_federation as af
from bootstrap import APIError


SPEC = json.dumps([{"clientId": "velotime.azure.statistics-processor",
                    "serviceAccount": "velotime:velotime-module-statistics-processor"}])


SHARED = json.dumps([{"scope": "velotime.azure.statistics-processor", "clientId": "velotime.statistics.processor"}])


class FakeKeycloak:
    """Just enough of the admin API: one identity provider, clients, their mappers and scopes."""

    def __init__(self):
        self.idp = None
        self.clients = {}
        self.mappers = {}
        self.scopes = {}
        self.client_scopes = {name: {"id": name, "name": name} for name in ("service_account", "roles", "basic", "velotime")}
        self.scope_mappers = {}
        self.calls = []

    def request(self, method, path, token=None, payload=None):
        self.calls.append((method, path))
        if path == f"{af.IDP_PATH}/{af.IDP_ALIAS}":
            if method == "GET":
                if self.idp is None:
                    raise APIError(404)
                return copy.deepcopy(self.idp)
            self.idp = copy.deepcopy(payload)
            return None
        if path == af.IDP_PATH:
            self.idp = copy.deepcopy(payload)
            return None
        if path == af.SCOPES_PATH:
            if method == "GET":
                return [copy.deepcopy(scope) for scope in self.client_scopes.values()]
            self.client_scopes[payload["name"]] = {**copy.deepcopy(payload), "id": payload["name"]}
            return None
        if path.startswith(af.SCOPES_PATH + "/"):
            scope_id = path[len(af.SCOPES_PATH) + 1:].split("/")[0]
            mappers = self.scope_mappers.setdefault(scope_id, {})
            if method == "GET":
                return [copy.deepcopy(m) for m in mappers.values()]
            mapper = copy.deepcopy(payload)
            mapper.setdefault("id", f"mapper-{mapper['name']}")
            mappers[mapper["name"]] = mapper
            return None
        if path.startswith(af.CLIENTS_PATH + "?"):
            return [copy.deepcopy(c) for c in self.clients.values()]
        if path == af.CLIENTS_PATH:
            client = copy.deepcopy(payload)
            client["id"] = f"internal-{len(self.clients) + 1}"
            # Keycloak adds the realm's default scopes the payload does not name; model one extra.
            self.scopes[client["id"]] = {"default-client-scopes": {"service_account", "roles"}, "optional-client-scopes": {"offline_access"}}
            client.pop("defaultClientScopes")
            client.pop("optionalClientScopes")
            self.clients[client["id"]] = client
            self.mappers[client["id"]] = {}
            return None
        rest = path[len(af.CLIENTS_PATH) + 1:].split("/")
        internal = rest[0]
        if len(rest) == 1:
            if method == "GET":
                return copy.deepcopy(self.clients[internal])
            if method == "DELETE":
                del self.clients[internal]
                return None
            self.clients[internal] = copy.deepcopy(payload)
            return None
        if rest[1] == "protocol-mappers":
            if method == "GET":
                return [copy.deepcopy(m) for m in self.mappers[internal].values()]
            mapper = copy.deepcopy(payload)
            mapper.setdefault("id", f"mapper-{mapper['name']}")
            self.mappers[internal][mapper["name"]] = mapper
            return None
        kind = rest[1]
        if method == "GET":
            return [{"id": name, "name": name} for name in sorted(self.scopes[internal][kind])]
        if method == "PUT":
            self.scopes[internal][kind].add(rest[2])
        else:
            self.scopes[internal][kind].discard(rest[2])
        return None


class AzureFederationTests(unittest.TestCase):
    def setUp(self):
        self.keycloak = FakeKeycloak()
        self.api = Mock()
        self.api.request.side_effect = self.keycloak.request
        authentication = patch("azure_federation.authenticate", return_value="operator-token")
        authentication.start()
        self.addCleanup(authentication.stop)

    def reconcile(self, spec=SPEC, shared=""):
        return af.reconcile(self.api, {"client-id": "operator"}, af.federated_clients(spec), af.shared_clients(shared))

    def test_parses_clients_and_rejects_malformed_entries(self):
        self.assertEqual([("velotime.azure.statistics-processor",
                           "system:serviceaccount:velotime:velotime-module-statistics-processor")],
                         af.federated_clients(SPEC))
        self.assertEqual([], af.federated_clients(""))
        self.assertEqual([], af.federated_clients(None))
        for bad in ('{"clientId": "x"}', '[{"clientId": "x", "serviceAccount": "no-namespace"}]',
                    '[{"clientId": "", "serviceAccount": "a:b"}]',
                    '[{"clientId": "x", "serviceAccount": "a:b"}, {"clientId": "x", "serviceAccount": "a:c"}]'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                af.federated_clients(bad)

    def test_nothing_configured_touches_nothing(self):
        self.assertEqual(0, self.reconcile("[]"))
        self.assertEqual([], self.keycloak.calls)

    def test_creates_the_kubernetes_provider_and_a_federated_client_for_azure(self):
        self.assertEqual(1, self.reconcile())

        self.assertEqual("kubernetes", self.keycloak.idp["providerId"])
        self.assertNotIn("issuer", self.keycloak.idp["config"])
        client = self.keycloak.clients["internal-1"]
        self.assertEqual("federated-jwt", client["clientAuthenticatorType"])
        self.assertEqual("kubernetes", client["attributes"]["jwt.credential.issuer"])
        self.assertEqual("system:serviceaccount:velotime:velotime-module-statistics-processor",
                         client["attributes"]["jwt.credential.sub"])
        self.assertTrue(client["serviceAccountsEnabled"])
        self.assertFalse(client["standardFlowEnabled"] or client["directAccessGrantsEnabled"] or client["fullScopeAllowed"])
        mappers = self.keycloak.mappers["internal-1"]
        self.assertEqual("api://AzureADTokenExchange", mappers["azure-audience"]["config"]["included.custom.audience"])
        self.assertEqual(("sub", "velotime.azure.statistics-processor"),
                         (mappers["azure-subject"]["config"]["claim.name"], mappers["azure-subject"]["config"]["claim.value"]))
        # Only the service_account scope: no extra audiences or claims in the Entra assertion.
        self.assertEqual({"default-client-scopes": {"service_account"}, "optional-client-scopes": set()},
                         self.keycloak.scopes["internal-1"])

    def test_restores_a_changed_client_and_mapper_and_keeps_the_provider_config(self):
        self.reconcile()
        self.keycloak.idp["config"]["issuerDiscoveryUrl"] = "https://kubernetes.default.svc"
        self.keycloak.clients["internal-1"]["clientAuthenticatorType"] = "client-secret"
        self.keycloak.mappers["internal-1"]["azure-subject"]["config"]["claim.value"] = "other"

        self.reconcile()

        self.assertEqual("federated-jwt", self.keycloak.clients["internal-1"]["clientAuthenticatorType"])
        self.assertEqual("velotime.azure.statistics-processor",
                         self.keycloak.mappers["internal-1"]["azure-subject"]["config"]["claim.value"])
        self.assertEqual("https://kubernetes.default.svc", self.keycloak.idp["config"]["issuerDiscoveryUrl"])
        self.assertEqual(1, len(self.keycloak.clients))

    def test_refuses_an_alias_taken_by_another_provider(self):
        self.keycloak.idp = {"alias": "kubernetes", "providerId": "oidc", "enabled": True, "config": {}}
        with self.assertRaises(RuntimeError):
            self.reconcile()

    def test_shared_client_gets_the_azure_scope_and_the_old_azure_client_goes(self):
        self.reconcile()
        self.assertEqual(1, len(self.keycloak.clients))
        self.keycloak.clients["api"] = {"id": "api", "clientId": "velotime.statistics.processor"}
        self.keycloak.scopes["api"] = {"default-client-scopes": {"basic", "roles", "velotime"},
                                       "optional-client-scopes": {"offline_access"}}

        self.assertEqual(1, self.reconcile("[]", SHARED))

        self.assertEqual(["api"], list(self.keycloak.clients))
        self.assertEqual({"default-client-scopes": {"service_account"},
                          "optional-client-scopes": {"offline_access", "velotime", "velotime.azure.statistics-processor"}},
                         self.keycloak.scopes["api"])
        mappers = self.keycloak.scope_mappers["velotime.azure.statistics-processor"]
        self.assertEqual("api://AzureADTokenExchange", mappers["azure-audience"]["config"]["included.custom.audience"])
        self.assertEqual("velotime.azure.statistics-processor", mappers["azure-subject"]["config"]["claim.value"])
        self.assertEqual("false", self.keycloak.client_scopes["velotime.azure.statistics-processor"]["attributes"]["include.in.token.scope"])

        # A second run changes nothing.
        writes = len([c for c in self.keycloak.calls if c[0] != "GET"])
        self.reconcile("[]", SHARED)
        self.assertEqual(writes, len([c for c in self.keycloak.calls if c[0] != "GET"]))

    def test_shared_client_waits_for_its_api_client(self):
        self.assertEqual(0, self.reconcile("[]", SHARED))
        self.assertIn("velotime.azure.statistics-processor", self.keycloak.client_scopes)

    def test_shared_clients_are_validated(self):
        self.assertEqual([("velotime.azure.statistics-processor", "velotime.statistics.processor")], af.shared_clients(SHARED))
        for bad in ('{"scope": "x"}', '[{"scope": "x"}]',
                    '[{"scope": "x", "clientId": "a"}, {"scope": "x", "clientId": "b"}]'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                af.shared_clients(bad)


if __name__ == "__main__":
    unittest.main()
