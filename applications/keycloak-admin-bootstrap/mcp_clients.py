from urllib.parse import urlencode

from bootstrap import REALM
import service_clients


# Sign-in for AI assistants through the VeloTime MCP server (VeloTimer docs/mcp-server-plan.md "Signing in", phase 2).
# Assistants (Claude's and Mistral's custom connectors, GitHub Copilot in VS Code, Claude Code) enter the public client
# id velotime-mcp; its tokens carry only the rider's subject and the velotime-mcp scope, whose audience is the MCP server
# (and the exchange client, which Keycloak's standard token exchange requires). The MCP server swaps them for API
# tokens through the confidential client velotime.mcp.server, which authenticates with the MCP pod's service account
# token (VELOTIME_SERVICE_CLIENT_ACCOUNTS binds it). Runs only when VELOTIME_MCP_RESOURCES names the server's URLs.
PUBLIC_CLIENT_ID = "velotime-mcp"
EXCHANGE_CLIENT_ID = "velotime.mcp.server"
SCOPE = "velotime-mcp"
CONSENT_TEXT = "Read your VeloTime lap times, results and the tracks"
REDIRECT_URIS = (
    # Claude on the web, Desktop and mobile.
    "https://claude.ai/api/mcp/auth_callback",
    # Mistral on the web and mobile (Vibe, formerly Le Chat) and Mistral Studio connectors.
    "https://callback.mistral.ai/v1/integrations_auth/oauth2_callback",
    # GitHub Copilot in VS Code (vscode.dev and desktop).
    "https://vscode.dev/redirect",
    # Native clients (Claude Code, Mistral Vibe CLI, VS Code, JetBrains) on the loopback address; Keycloak ignores its
    # port (RFC 8252 7.3).
    "http://127.0.0.1/*",
    "http://localhost/*",
)
PUBLIC_SCOPES = ("basic", SCOPE)
PUBLIC_OPTIONAL_SCOPES = ("offline_access",)
# The exchanged token carries the API audience and the rider's subject, and no roles: the MCP server only reads, and
# the APIs hold its tokens (azp velotime.mcp.server) to the endpoints that allow mcp:read (VeloTimer
# McpDelegatedTokens), so even a platform administrator's assistant gets no admin access.
EXCHANGE_SCOPES = ("basic", "velotime")
EXCHANGE_REALM_ROLES = ()
CLIENTS_PATH = f"/admin/realms/{REALM}/clients"
SCOPES_PATH = f"/admin/realms/{REALM}/client-scopes"
MAPPER_PREFIX = "mcp-"


def resources(value):
    """MCP server URLs from VELOTIME_MCP_RESOURCES (comma-separated), each https with a path."""
    found = [uri.strip() for uri in (value or "").split(",") if uri.strip()]
    if any(not uri.startswith("https://") or "*" in uri or "?" in uri or "#" in uri for uri in found):
        raise RuntimeError("MCP resources must be https URLs without wildcards, query or fragment")
    return list(dict.fromkeys(found))


def public_client():
    return {
        "clientId": PUBLIC_CLIENT_ID,
        "name": "VeloTime AI assistants",
        "description": "AI assistants that read a rider's lap times through the VeloTime MCP server",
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
        # The token carries no roles: the MCP server needs only the subject.
        "fullScopeAllowed": False,
        "redirectUris": list(REDIRECT_URIS),
        "webOrigins": [],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "oauth2.device.authorization.grant.enabled": "false",
        },
    }


def exchange_client():
    return {
        "clientId": EXCHANGE_CLIENT_ID,
        "name": "VeloTime MCP server",
        "description": "Swaps an assistant's MCP token for a VeloTime API token (standard token exchange)",
        "enabled": True,
        "protocol": "openid-connect",
        "publicClient": False,
        "bearerOnly": False,
        "consentRequired": False,
        "standardFlowEnabled": False,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "fullScopeAllowed": False,
        "redirectUris": [],
        "webOrigins": [],
        "attributes": {
            "standard.token.exchange.enabled": "true",
            "oauth2.device.authorization.grant.enabled": "false",
        },
    }


def desired_mappers(urls):
    mappers = [{
        "name": f"{MAPPER_PREFIX}resource-{index}",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": {"included.custom.audience": url, "access.token.claim": "true", "id.token.claim": "false",
                   "introspection.token.claim": "true"},
    } for index, url in enumerate(urls)]
    mappers.append({
        "name": f"{MAPPER_PREFIX}token-exchange",
        "protocol": "openid-connect",
        "protocolMapper": "oidc-audience-mapper",
        "config": {"included.client.audience": EXCHANGE_CLIENT_ID, "access.token.claim": "true",
                   "id.token.claim": "false", "introspection.token.claim": "true"},
    })
    return mappers


def scope_attributes():
    return {"include.in.token.scope": "true", "display.on.consent.screen": "true", "consent.screen.text": CONSENT_TEXT}


def ensure_scope(api, token, urls):
    """The velotime-mcp client scope with exactly the managed audience mappers. Returns the realm's scopes by name."""
    scopes = {scope["name"]: scope for scope in api.request("GET", SCOPES_PATH, token)}
    scope = scopes.get(SCOPE)
    if scope is None:
        api.request("POST", SCOPES_PATH, token, payload={
            "name": SCOPE, "description": "VeloTime MCP server audience", "protocol": "openid-connect",
            "attributes": scope_attributes()})
        scopes = {scope["name"]: scope for scope in api.request("GET", SCOPES_PATH, token)}
        scope = scopes.get(SCOPE)
        if scope is None:
            raise RuntimeError("The MCP client scope was not created")
    elif any(scope.get("attributes", {}).get(key) != value for key, value in scope_attributes().items()):
        api.request("PUT", f"{SCOPES_PATH}/{scope['id']}", token, payload={
            **scope, "attributes": {**scope.get("attributes", {}), **scope_attributes()}})

    models = f"{SCOPES_PATH}/{scope['id']}/protocol-mappers/models"
    current = {mapper["name"]: mapper for mapper in api.request("GET", models, token) or []}
    wanted = {mapper["name"]: mapper for mapper in desired_mappers(urls)}
    for name, mapper in wanted.items():
        existing = current.get(name)
        if existing is None:
            api.request("POST", models, token, payload=mapper)
        elif existing.get("protocolMapper") != mapper["protocolMapper"] or any(
                existing.get("config", {}).get(key) != value for key, value in mapper["config"].items()):
            api.request("PUT", f"{models}/{existing['id']}", token, payload={**existing, **mapper,
                                                                              "id": existing["id"]})
    for name, mapper in current.items():
        if name.startswith(MAPPER_PREFIX) and name not in wanted:
            api.request("DELETE", f"{models}/{mapper['id']}", token)
    actual = {mapper["name"]: mapper for mapper in api.request("GET", models, token) or []}
    if any(name not in actual or any(actual[name].get("config", {}).get(key) != value for key, value in mapper["config"].items())
           for name, mapper in wanted.items()):
        raise RuntimeError("MCP client scope verification failed")
    return {name: value["id"] for name, value in scopes.items()}


def find(api, token, client_id):
    matches = api.request("GET", f"{CLIENTS_PATH}?{urlencode({'clientId': client_id})}", token) or []
    matches = [client for client in matches if client.get("clientId") == client_id]
    if len(matches) > 1:
        raise RuntimeError("Multiple clients matched a client ID")
    return matches[0] if matches else None


def ensure_client(api, token, wanted, scopes, default_scopes, optional_scopes=()):
    """Creates or updates a client to wanted (keeping fields it does not manage) and gives it the scopes exactly."""
    if any(name not in scopes for name in (*default_scopes, *optional_scopes)):
        raise RuntimeError("A client scope the MCP clients need is missing from the realm")
    existing = find(api, token, wanted["clientId"])
    if existing is not None and existing.get("protocol", "openid-connect") != "openid-connect":
        raise RuntimeError("An MCP client ID belongs to a non-OIDC client")
    payload = dict(existing or {})
    payload.update({key: value for key, value in wanted.items() if key != "attributes"})
    payload["attributes"] = {**payload.get("attributes", {}), **wanted["attributes"]}
    if existing is None:
        # A new confidential client starts on a secret; the service account binding moves it to federated-jwt.
        api.request("POST", CLIENTS_PATH, token, payload={
            **payload, "defaultClientScopes": list(default_scopes), "optionalClientScopes": list(optional_scopes)})
        existing = find(api, token, wanted["clientId"])
        if existing is None:
            raise RuntimeError("An MCP client was not created")
    else:
        api.request("PUT", f"{CLIENTS_PATH}/{existing['id']}", token, payload=payload)

    for kind, names in (("default-client-scopes", default_scopes), ("optional-client-scopes", optional_scopes)):
        path = f"{CLIENTS_PATH}/{existing['id']}/{kind}"
        current = {scope["name"]: scope["id"] for scope in api.request("GET", path, token) or []}
        for name in names:
            if name not in current:
                api.request("PUT", f"{path}/{scopes[name]}", token)
        # Exactly these scopes: a leftover default scope would put another audience or roles in the token.
        for name, scope_id in current.items():
            if name not in names:
                api.request("DELETE", f"{path}/{scope_id}", token)

    actual = api.request("GET", f"{CLIENTS_PATH}/{existing['id']}", token)
    def same(key, value):
        current = actual.get(key)
        return sorted(current or []) == sorted(value) if isinstance(value, list) else current == value
    if any(not same(key, value) for key, value in wanted.items() if key != "attributes") or any(
            actual.get("attributes", {}).get(key) != value for key, value in wanted["attributes"].items()):
        raise RuntimeError("MCP client verification failed")
    return existing


def reconcile(api, token, urls):
    """Keeps the MCP client scope and both MCP clients in shape. Nothing happens without resources."""
    if not urls:
        return
    scopes = ensure_scope(api, token, urls)
    ensure_client(api, token, public_client(), scopes, PUBLIC_SCOPES, PUBLIC_OPTIONAL_SCOPES)
    exchange = ensure_client(api, token, exchange_client(), scopes, EXCHANGE_SCOPES)
    service_clients.sync_mappings(api, token, f"{CLIENTS_PATH}/{exchange['id']}/scope-mappings/realm", EXCHANGE_REALM_ROLES,
                                  lambda name: service_clients.realm_role(api, token, name))
    mapped = {role["name"] for role in api.request("GET", f"{CLIENTS_PATH}/{exchange['id']}/scope-mappings/realm", token) or []}
    if mapped != set(EXCHANGE_REALM_ROLES):
        raise RuntimeError("MCP exchange client role scope verification failed")
