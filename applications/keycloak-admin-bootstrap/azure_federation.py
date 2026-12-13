import json
import os
import sys
from urllib.error import URLError
from urllib.parse import quote, urlencode

from bootstrap import APIError, KeycloakAPI, REALM, authenticate, credentials


# Keycloak-brokered Azure identities (VeloTimer docs/azure-workload-identity-plan.md). UKS issues service account
# tokens as https://kubernetes.default.svc.cluster.local, which Entra ID cannot read, so a pod trades its projected
# token at Keycloak for one that a managed identity's federated credential trusts (terraform/identity). This job keeps
# the realm's Kubernetes identity provider and one client per pod identity in shape. The KeycloakOIDCClient CRD cannot
# declare the federated-jwt authenticator or the mappers, so the admin API does it.
#
# AZURE_FEDERATED_CLIENTS is a JSON list of {"clientId": ..., "serviceAccount": "<namespace>:<name>"}. The client ID is
# also the sub of its tokens, which is the federated credential's subject.
#
# Keycloak binds a ServiceAccount to one federated-jwt client only, so a pod that also calls VeloTime APIs keeps a
# single client. AZURE_SHARED_CLIENTS is a JSON list of {"scope": ..., "clientId": ...}: the scope (named like the
# Azure client it replaces, so the federated credential's subject stays) is an optional client scope with the Azure
# audience and subject, the client is the pod's API client (bound to the ServiceAccount by the app-clients job). The
# client keeps only service_account as default scope and gets velotime (API audience and roles) and the Azure scope as
# optional ones, so the scope a token request asks for decides what the token carries. The old Azure client is removed.
IDP_ALIAS = "kubernetes"
IDP_PATH = f"/admin/realms/{REALM}/identity-provider/instances"
CLIENTS_PATH = f"/admin/realms/{REALM}/clients"
SCOPES_PATH = f"/admin/realms/{REALM}/client-scopes"
API_SCOPE = "velotime"
AZURE_AUDIENCE = "api://AzureADTokenExchange"
# Kept on every client: it is what makes a client_credentials token at all. Every other scope would add claims or
# audiences (roles add "account") the Entra exchange does not want.
KEPT_DEFAULT_SCOPES = ("service_account",)
# Keycloak accepts a Kubernetes token for at most an hour; the access token only has to outlive one Entra exchange.
ACCESS_TOKEN_LIFESPAN = "300"


def federated_clients(value):
    """The clients from AZURE_FEDERATED_CLIENTS; empty when unset."""
    entries = json.loads(value) if value and value.strip() else []
    if not isinstance(entries, list):
        raise ValueError("AZURE_FEDERATED_CLIENTS must be a JSON list")
    clients = []
    for entry in entries:
        client_id = entry.get("clientId", "") if isinstance(entry, dict) else ""
        account = entry.get("serviceAccount", "") if isinstance(entry, dict) else ""
        namespace, _, name = account.partition(":")
        if not client_id.strip() or not namespace or not name or ":" in name:
            raise ValueError("Each federated client needs clientId and serviceAccount as <namespace>:<name>")
        clients.append((client_id.strip(), f"system:serviceaccount:{namespace}:{name}"))
    if len({client_id for client_id, _ in clients}) != len(clients):
        raise ValueError("Federated client IDs must be unique")
    return clients


def shared_clients(value):
    """The (scope, client ID) pairs from AZURE_SHARED_CLIENTS; empty when unset."""
    entries = json.loads(value) if value and value.strip() else []
    if not isinstance(entries, list):
        raise ValueError("AZURE_SHARED_CLIENTS must be a JSON list")
    pairs = []
    for entry in entries:
        scope = entry.get("scope", "") if isinstance(entry, dict) else ""
        client_id = entry.get("clientId", "") if isinstance(entry, dict) else ""
        if not scope.strip() or not client_id.strip():
            raise ValueError("Each shared client needs scope and clientId")
        pairs.append((scope.strip(), client_id.strip()))
    if len({scope for scope, _ in pairs}) != len(pairs) or len({client for _, client in pairs}) != len(pairs):
        raise ValueError("Shared client scopes and client IDs must be unique")
    return pairs


def desired_identity_provider():
    # No issuer: Keycloak defaults to https://kubernetes.default.svc.cluster.local and, in the cluster, reads the
    # discovery document and keys with its own service account token.
    return {"alias": IDP_ALIAS, "providerId": "kubernetes", "enabled": True, "hideOnLogin": True, "config": {}}


def desired_client(client_id, subject):
    return {
        "clientId": client_id,
        "name": "Azure identity broker",
        "description": "Trades a pod's Kubernetes service account token for an Entra client assertion",
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": False,
        "bearerOnly": False,
        "standardFlowEnabled": False,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": True,
        "fullScopeAllowed": False,
        "clientAuthenticatorType": "federated-jwt",
        "attributes": {
            "jwt.credential.issuer": IDP_ALIAS,
            "jwt.credential.sub": subject,
            "access.token.lifespan": ACCESS_TOKEN_LIFESPAN,
        },
    }


def desired_mappers(client_id):
    claim = {"access.token.claim": "true", "id.token.claim": "false", "introspection.token.claim": "true"}
    return [
        {"name": "azure-audience", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
         "config": {**claim, "included.custom.audience": AZURE_AUDIENCE}},
        # The service account user's ID would be the default sub; a fixed one lets Terraform name the subject up front.
        {"name": "azure-subject", "protocol": "openid-connect", "protocolMapper": "oidc-hardcoded-claim-mapper",
         "config": {**claim, "userinfo.token.claim": "false", "claim.name": "sub", "claim.value": client_id,
                    "jsonType.label": "String"}},
    ]


def find(api, token, client_id):
    matches = api.request("GET", f"{CLIENTS_PATH}?{urlencode({'clientId': client_id})}", token) or []
    matches = [client for client in matches if client.get("clientId") == client_id]
    if len(matches) > 1:
        raise RuntimeError("Multiple clients matched a client ID")
    return matches[0] if matches else None


def ensure_identity_provider(api, token):
    try:
        existing = api.request("GET", f"{IDP_PATH}/{IDP_ALIAS}", token)
    except APIError as error:
        if error.status != 404:
            raise
        existing = None
    if existing is None:
        api.request("POST", IDP_PATH, token, payload=desired_identity_provider())
    elif existing.get("providerId") != "kubernetes":
        raise RuntimeError("The kubernetes identity provider alias belongs to another provider type")
    elif existing.get("enabled") is not True:
        api.request("PUT", f"{IDP_PATH}/{IDP_ALIAS}", token, payload={**existing, "enabled": True})


def ensure_mappers(api, token, internal_id, client_id, owner=CLIENTS_PATH):
    path = f"{owner}/{internal_id}/protocol-mappers/models"
    current = {mapper["name"]: mapper for mapper in api.request("GET", path, token) or []}
    for mapper in desired_mappers(client_id):
        existing = current.get(mapper["name"])
        if existing is None:
            api.request("POST", path, token, payload=mapper)
        elif existing.get("protocolMapper") != mapper["protocolMapper"] or any(
                existing.get("config", {}).get(key) != value for key, value in mapper["config"].items()):
            api.request("PUT", f"{path}/{existing['id']}", token, payload={**mapper, "id": existing["id"]})


def ensure_scopes(api, token, internal_id):
    for kind, kept in (("default-client-scopes", KEPT_DEFAULT_SCOPES), ("optional-client-scopes", ())):
        for scope in api.request("GET", f"{CLIENTS_PATH}/{internal_id}/{kind}", token) or []:
            if scope["name"] not in kept:
                api.request("DELETE", f"{CLIENTS_PATH}/{internal_id}/{kind}/{scope['id']}", token)


def ensure_client(api, token, client_id, subject):
    wanted = desired_client(client_id, subject)
    existing = find(api, token, client_id)
    if existing is None:
        api.request("POST", CLIENTS_PATH, token, payload={
            **wanted, "defaultClientScopes": list(KEPT_DEFAULT_SCOPES), "optionalClientScopes": []})
        existing = find(api, token, client_id)
        if existing is None:
            raise RuntimeError("A federated client was not created")
    else:
        if existing.get("protocol", "openid-connect") != "openid-connect":
            raise RuntimeError("A federated client ID belongs to a non-OIDC client")
        payload = {**existing, **{key: value for key, value in wanted.items() if key != "attributes"}}
        payload["attributes"] = {**existing.get("attributes", {}), **wanted["attributes"]}
        api.request("PUT", f"{CLIENTS_PATH}/{existing['id']}", token, payload=payload)
    internal_id = existing["id"]
    ensure_mappers(api, token, internal_id, client_id)
    ensure_scopes(api, token, internal_id)

    actual = api.request("GET", f"{CLIENTS_PATH}/{quote(internal_id)}", token)
    mismatched = [key for key, value in wanted.items() if key != "attributes" and actual.get(key) != value]
    mismatched += [key for key, value in wanted["attributes"].items() if actual.get("attributes", {}).get(key) != value]
    if mismatched:
        raise RuntimeError("Federated client verification failed")


def find_scope(api, token, name):
    matches = [scope for scope in api.request("GET", SCOPES_PATH, token) or [] if scope.get("name") == name]
    if len(matches) > 1:
        raise RuntimeError("Multiple client scopes matched a name")
    return matches[0] if matches else None


def ensure_azure_scope(api, token, name):
    scope = find_scope(api, token, name)
    if scope is None:
        api.request("POST", SCOPES_PATH, token, payload={
            "name": name, "protocol": "openid-connect",
            "description": "Azure audience and subject for a pod's Entra client assertion",
            "attributes": {"include.in.token.scope": "false", "display.on.consent.screen": "false"}})
        scope = find_scope(api, token, name)
        if scope is None:
            raise RuntimeError("An Azure client scope was not created")
    ensure_mappers(api, token, scope["id"], name, owner=SCOPES_PATH)
    return scope


def ensure_shared_client(api, token, scope_name, client_id):
    """Returns False while the API client does not exist yet."""
    retired = find(api, token, scope_name)
    if retired is not None:
        # The old per-pod Azure client: bound to the same ServiceAccount, it would make Keycloak's lookup ambiguous.
        api.request("DELETE", f"{CLIENTS_PATH}/{quote(retired['id'])}", token)
    azure_scope = ensure_azure_scope(api, token, scope_name)
    api_scope = find_scope(api, token, API_SCOPE)
    if api_scope is None:
        raise RuntimeError("The API client scope is missing")
    client = find(api, token, client_id)
    if client is None:
        return False
    internal_id = client["id"]
    base = f"{CLIENTS_PATH}/{quote(internal_id)}"
    defaults = {scope["name"]: scope for scope in api.request("GET", f"{base}/default-client-scopes", token) or []}
    for name, scope in defaults.items():
        if name not in KEPT_DEFAULT_SCOPES:
            api.request("DELETE", f"{base}/default-client-scopes/{scope['id']}", token)
    for name in KEPT_DEFAULT_SCOPES:
        if name not in defaults:
            kept = find_scope(api, token, name)
            if kept is None:
                raise RuntimeError("A kept default client scope is missing")
            api.request("PUT", f"{base}/default-client-scopes/{kept['id']}", token)
    optional = {scope["name"] for scope in api.request("GET", f"{base}/optional-client-scopes", token) or []}
    for scope in (api_scope, azure_scope):
        if scope["name"] not in optional:
            api.request("PUT", f"{base}/optional-client-scopes/{scope['id']}", token)

    defaults = {scope["name"] for scope in api.request("GET", f"{base}/default-client-scopes", token) or []}
    optional = {scope["name"] for scope in api.request("GET", f"{base}/optional-client-scopes", token) or []}
    if defaults != set(KEPT_DEFAULT_SCOPES) or not {API_SCOPE, scope_name} <= optional:
        raise RuntimeError("Shared client scope verification failed")
    return True


def reconcile(api, operator, clients, shared=()):
    if not clients and not shared:
        return 0
    token = authenticate(api, operator)
    if token is None:
        raise RuntimeError("Permanent operator authentication failed")
    ensure_identity_provider(api, token)
    for client_id, subject in clients:
        ensure_client(api, token, client_id, subject)
    pending = [client_id for scope, client_id in shared if not ensure_shared_client(api, token, scope, client_id)]
    if pending:
        print(f"Shared clients not created yet: {len(pending)}.")
    return len(clients) + len(shared) - len(pending)


def main():
    try:
        clients = federated_clients(os.environ.get("AZURE_FEDERATED_CLIENTS"))
        shared = shared_clients(os.environ.get("AZURE_SHARED_CLIENTS"))
        count = reconcile(KeycloakAPI(), credentials("/credentials/operator"), clients, shared)
    except APIError as error:
        print(f"Azure federation reconciliation failed (HTTP {error.status}); check operator permissions and realm readiness.", file=sys.stderr)
        return 1
    except (URLError, OSError, RuntimeError, ValueError, KeyError, TypeError):
        print("Azure federation reconciliation failed; check connectivity, credentials, AZURE_FEDERATED_CLIENTS, AZURE_SHARED_CLIENTS and realm readiness.", file=sys.stderr)
        return 1
    print(f"Azure federated clients reconciled: {count}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
