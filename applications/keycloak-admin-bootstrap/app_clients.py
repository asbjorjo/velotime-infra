import os
import sys
from urllib.error import URLError
from urllib.parse import urlencode

from bootstrap import APIError, KeycloakAPI, REALM, authenticate, credentials


# Third-party apps sign riders in with Authorization Code and PKCE (VeloTimer docs/live-rider-feed-plan.md phase 4,
# docs/app-developer-guide.md). The KeycloakOIDCClient CRD cannot declare a public client with consent, so this job
# keeps the client in shape through the admin API.
CLIENT_ID = "velotime-apps"
# Native and command-line apps use the loopback address; Keycloak ignores its port (RFC 8252 section 7.3).
DEFAULT_REDIRECT_URIS = ("http://127.0.0.1/*",)
DEFAULT_SCOPES = ("profile", "email", "roles", "web-origins", "basic", "velotime")
OPTIONAL_SCOPES = ("offline_access",)
CLIENTS_PATH = f"/admin/realms/{REALM}/clients"


def redirect_uris(value):
    """Redirect URIs from VELOTIME_APPS_REDIRECT_URIS (comma-separated), after the loopback default."""
    extra = [uri.strip() for uri in (value or "").split(",") if uri.strip()]
    if any(uri in ("*", "/*") or ":" not in uri or not uri.split(":", 1)[0] for uri in extra):
        raise RuntimeError("App redirect URIs must name a scheme and must not be a bare wildcard")
    return list(dict.fromkeys([*DEFAULT_REDIRECT_URIS, *extra]))


def desired(uris):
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
        "fullScopeAllowed": True,
        "redirectUris": uris,
        "webOrigins": [],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": "+",
            "oauth2.device.authorization.grant.enabled": "false",
        },
    }


def find(api, token):
    matches = api.request("GET", f"{CLIENTS_PATH}?{urlencode({'clientId': CLIENT_ID})}", token) or []
    matches = [client for client in matches if client.get("clientId") == CLIENT_ID]
    if len(matches) > 1:
        raise RuntimeError("Multiple clients matched the apps client ID")
    return matches[0] if matches else None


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


def reconcile(api, operator, uris):
    token = authenticate(api, operator)
    if token is None:
        raise RuntimeError("Permanent operator authentication failed")
    scopes = realm_scopes(api, token)
    existing = find(api, token)
    if existing is not None and existing.get("protocol", "openid-connect") != "openid-connect":
        raise RuntimeError("The apps client ID belongs to a non-OIDC client")
    payload = dict(existing or {})
    wanted = desired(uris)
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


def main():
    try:
        reconcile(KeycloakAPI(), credentials("/credentials/operator"), redirect_uris(os.environ.get("VELOTIME_APPS_REDIRECT_URIS")))
    except APIError as error:
        print(f"Apps client reconciliation failed (HTTP {error.status}); check operator permissions and realm readiness.", file=sys.stderr)
        return 1
    except (URLError, OSError, RuntimeError, ValueError, KeyError, TypeError):
        print("Apps client reconciliation failed; check connectivity, credentials, redirect URIs and realm readiness.", file=sys.stderr)
        return 1
    print("VeloTime apps client reconciled.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
