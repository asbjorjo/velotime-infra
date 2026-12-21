import os
import sys
from urllib.error import URLError
from urllib.parse import urlencode

from bootstrap import APIError, KeycloakAPI, REALM, authenticate, credentials
import mcp_clients
import service_clients


# Third-party apps sign riders in with Authorization Code and PKCE (VeloTimer docs/live-rider-feed-plan.md phase 4,
# docs/app-developer-guide.md). The KeycloakOIDCClient CRD cannot declare a public client with consent, so this job
# keeps the client in shape through the admin API.
CLIENT_ID = "velotime-apps"
# Native and command-line apps use the loopback address; Keycloak ignores its port (RFC 8252 section 7.3).
DEFAULT_REDIRECT_URIS = ("http://127.0.0.1/*",)
DEFAULT_SCOPES = ("profile", "email", "roles", "web-origins", "basic", "velotime")
OPTIONAL_SCOPES = ("offline_access",)
CLIENTS_PATH = f"/admin/realms/{REALM}/clients"
# Service clients managed by KeycloakOIDCClient CRs (applications/keycloak-clients). The CRD cannot set "Full scope
# allowed", and without it the service account's realm roles never reach its tokens: VeloTime answers 403 and the
# Keycloak admin API refuses the directory client. Keycloak's default for clients created that way is off.
SERVICE_CLIENT_IDS = (
    "velotime.statistics.processor",
    "velotime.webui.directory",
)


def redirect_uris(value):
    """Redirect URIs from VELOTIME_APPS_REDIRECT_URIS (comma-separated), after the loopback default."""
    extra = [uri.strip() for uri in (value or "").split(",") if uri.strip()]
    if any(uri in ("*", "/*") or ":" not in uri or not uri.split(":", 1)[0] for uri in extra):
        raise RuntimeError("App redirect URIs must name a scheme and must not be a bare wildcard")
    return list(dict.fromkeys([*DEFAULT_REDIRECT_URIS, *extra]))


def desired(uris, full_scope=True):
    return {
        "clientId": CLIENT_ID,
        "name": "VeloTime apps",
        "description": "Third-party apps that read a rider's live lap times on their behalf",
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": True,
        "bearerOnly": False,
        "consentRequired": True,
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "frontchannelLogout": True,
        # Off with CLIENT_ROLE_SCOPES=mapped: service_clients maps the roles its tokens need instead.
        "fullScopeAllowed": full_scope,
        "redirectUris": uris,
        "webOrigins": [],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": "+",
            "oauth2.device.authorization.grant.enabled": "false",
        },
    }


def find(api, token, client_id=CLIENT_ID):
    matches = api.request("GET", f"{CLIENTS_PATH}?{urlencode({'clientId': client_id})}", token) or []
    matches = [client for client in matches if client.get("clientId") == client_id]
    if len(matches) > 1:
        raise RuntimeError("Multiple clients matched a client ID")
    return matches[0] if matches else None


def ensure_service_clients_full_scope(api, token):
    """Turns on full scope for the operator-managed service clients; ones the operator has not created yet wait."""
    pending = []
    for client_id in SERVICE_CLIENT_IDS:
        client = find(api, token, client_id)
        if client is None:
            pending.append(client_id)
            continue
        if client.get("fullScopeAllowed") is True:
            continue
        api.request("PUT", f"{CLIENTS_PATH}/{client['id']}", token, payload={**client, "fullScopeAllowed": True})
        if api.request("GET", f"{CLIENTS_PATH}/{client['id']}", token).get("fullScopeAllowed") is not True:
            raise RuntimeError("Service client verification failed")
    return pending


def realm_scopes(api, token):
    scopes = {scope["name"]: scope["id"] for scope in api.request("GET", f"/admin/realms/{REALM}/client-scopes", token)}
    if any(name not in scopes for name in (*DEFAULT_SCOPES, *OPTIONAL_SCOPES)):
        raise RuntimeError("A client scope the apps client needs is missing from the realm")
    return scopes


def ensure_scopes(api, token, client_id, scopes):
    for kind, names in (("default-client-scopes", DEFAULT_SCOPES), ("optional-client-scopes", OPTIONAL_SCOPES)):
        current = {scope["name"] for scope in api.request("GET", f"{CLIENTS_PATH}/{client_id}/{kind}", token)}
        for name in names:
            if name not in current:
                api.request("PUT", f"{CLIENTS_PATH}/{client_id}/{kind}/{scopes[name]}", token)


def reconcile(api, operator, uris, mode="full", accounts=(), mcp_resources=()):
    token = authenticate(api, operator)
    if token is None:
        raise RuntimeError("Permanent operator authentication failed")
    scopes = realm_scopes(api, token)
    existing = find(api, token)
    if existing is not None and existing.get("protocol", "openid-connect") != "openid-connect":
        raise RuntimeError("The apps client ID belongs to a non-OIDC client")
    payload = dict(existing or {})
    wanted = desired(uris, full_scope=mode == "full")
    payload.update({key: value for key, value in wanted.items() if key != "attributes"})
    payload["attributes"] = {**payload.get("attributes", {}), **wanted["attributes"]}
    if existing is None:
        api.request("POST", CLIENTS_PATH, token, payload={
            **payload, "defaultClientScopes": list(DEFAULT_SCOPES), "optionalClientScopes": list(OPTIONAL_SCOPES)})
        existing = find(api, token)
        if existing is None:
            raise RuntimeError("The apps client was not created")
    else:
        api.request("PUT", f"{CLIENTS_PATH}/{existing['id']}", token, payload=payload)
    ensure_scopes(api, token, existing["id"], scopes)

    actual = api.request("GET", f"{CLIENTS_PATH}/{existing['id']}", token)
    def same(key, value):
        current = actual.get(key)
        return sorted(current or []) == sorted(value) if isinstance(value, list) else current == value

    mismatched = [key for key, value in wanted.items() if key != "attributes" and not same(key, value)]
    mismatched += [key for key, value in wanted["attributes"].items() if actual.get("attributes", {}).get(key) != value]
    if mismatched:
        raise RuntimeError("Apps client verification failed")
    service_clients.ensure_realm_roles(api, token)
    # Before the service account bindings: they bind velotime.mcp.server once it exists.
    mcp_clients.reconcile(api, token, mcp_resources)
    if mode == "mapped":
        pending = service_clients.ensure_role_scopes(api, token)
    else:
        pending = ensure_service_clients_full_scope(api, token)
    pending += [client for client in service_clients.ensure_service_account_roles(api, token) if client not in pending]
    pending += [client for client in service_clients.ensure_service_accounts(api, token, accounts) if client not in pending]
    service_clients.clear_unbound_service_accounts(api, token, accounts)
    return pending


def main():
    try:
        pending = reconcile(KeycloakAPI(), credentials("/credentials/operator"), redirect_uris(os.environ.get("VELOTIME_APPS_REDIRECT_URIS")),
                            service_clients.scope_mode(os.environ.get("CLIENT_ROLE_SCOPES")),
                            service_clients.service_accounts(os.environ.get("VELOTIME_SERVICE_CLIENT_ACCOUNTS")),
                            mcp_clients.resources(os.environ.get("VELOTIME_MCP_RESOURCES")))
    except APIError as error:
        print(f"Apps client reconciliation failed (HTTP {error.status}); check operator permissions and realm readiness.", file=sys.stderr)
        return 1
    except (URLError, OSError, RuntimeError, ValueError, KeyError, TypeError):
        print("Apps client reconciliation failed; check connectivity, credentials, redirect URIs and realm readiness.", file=sys.stderr)
        return 1
    print("VeloTime apps client reconciled.")
    if pending:
        print(f"Service clients not created yet: {', '.join(pending)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
