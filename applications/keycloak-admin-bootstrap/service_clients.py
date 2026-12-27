from urllib.parse import quote, urlencode

from azure_federation import IDP_ALIAS, ensure_identity_provider, federated_clients
from bootstrap import APIError, REALM


# Keycloak 26.8 deprecates "Full scope allowed" (it puts every role the user or service account holds in every token).
# With CLIENT_ROLE_SCOPES=mapped the app-clients job turns it off and gives each client explicit realm role scope
# mappings instead: exactly the roles its tokens need. A composite role brings its own composites along, so
# velotime-user-directory still carries realm-management view-users and query-users. Clients not listed keep their
# settings. VELOTIME_SERVICE_CLIENT_ACCOUNTS binds operator-managed service clients to pod ServiceAccounts
# (federated-jwt, VeloTimer docs/azure-workload-identity-plan.md "Keycloak service clients"): the KeycloakOIDCClient
# can declare auth.method federated-jwt but not the issuer and subject, which this sets.
CLIENTS_PATH = f"/admin/realms/{REALM}/clients"
ROLES_PATH = f"/admin/realms/{REALM}/roles"
CLIENT_ROLE_SCOPES = {
    "velotime.statistics.processor": ("statistics-processor",),
    "velotime.export.api": ("export-api",),
    "velotime.challenges.api": ("challenges-api",),
    "velotime.webui.directory": ("velotime-user-directory",),
    # Sign-in clients: VeloTime reads only the platform administrator role from realm_access; the rest comes from
    # the Access module.
    "velotime.webui": ("velotime-admin",),
    "velotime-apps": ("velotime-admin",),
}
# Realm roles service clients hold (serviceAccountRoles), created when missing. The realm import defines them too, but
# Keycloak skips the import for an existing realm, so a role added later never reaches it, and the KeycloakOIDCClient
# then fails ("Cannot assign role to the service account").
SERVICE_REALM_ROLES = {
    "statistics-processor": "Statistics processor service account; maps to timing.ownership.read (VeloTimer AccessRealmRoles)",
    "export-api": "Export API service account; maps to statistics.sessions.export and notifications.send (VeloTimer AccessRealmRoles)",
    "challenges-api": "Challenges API service account; maps to statistics.scores.read (VeloTimer AccessRealmRoles)",
}
# Realm roles each operator-managed service client's service account holds (its KeycloakOIDCClient serviceAccountRoles).
# The operator assigns them only while reconciling the CR: when the role did not exist yet, it records HasErrors and
# does not try again, so the account never gets the role and the service's calls fail with 403. Added when missing.
SERVICE_ACCOUNT_ROLES = {
    "velotime.statistics.processor": ("statistics-processor",),
    "velotime.export.api": ("export-api",),
    "velotime.challenges.api": ("challenges-api",),
    "velotime.webui.directory": ("velotime-user-directory",),
}
USERS_PATH = f"/admin/realms/{REALM}/users"
# Client roles a client's tokens need, by the client that owns them. The WebUI calls the Keycloak account API with the
# rider's token (linked accounts, username, account linking), which needs the account client's roles; without full
# scope they only reach the token through these mappings. manage-account brings manage-account-links along.
CLIENT_CLIENT_ROLE_SCOPES = {
    "velotime.webui": {"account": ("manage-account", "view-profile")},
}
MODES = ("full", "mapped")
FEDERATED_AUTHENTICATOR = "federated-jwt"
SECRET_AUTHENTICATOR = "client-secret"
BINDING_ATTRIBUTES = ("jwt.credential.issuer", "jwt.credential.sub")


def scope_mode(value):
    mode = (value or "full").strip()
    if mode not in MODES:
        raise ValueError("CLIENT_ROLE_SCOPES must be full or mapped")
    return mode


def service_accounts(value):
    """Clients from VELOTIME_SERVICE_CLIENT_ACCOUNTS, same JSON shape as AZURE_FEDERATED_CLIENTS."""
    return federated_clients(value)


def find(api, token, client_id):
    matches = api.request("GET", f"{CLIENTS_PATH}?{urlencode({'clientId': client_id})}", token) or []
    matches = [client for client in matches if client.get("clientId") == client_id]
    if len(matches) > 1:
        raise RuntimeError("Multiple clients matched a client ID")
    return matches[0] if matches else None


def realm_role(api, token, name):
    try:
        return api.request("GET", f"{ROLES_PATH}/{quote(name, safe='')}", token)
    except APIError as error:
        if error.status == 404:
            raise RuntimeError("A realm role a client scope needs is missing") from error
        raise


def ensure_realm_roles(api, token):
    """Creates the service clients' realm roles that are missing. Never changes or deletes an existing role."""
    for name, description in SERVICE_REALM_ROLES.items():
        path = f"{ROLES_PATH}/{quote(name, safe='')}"
        try:
            api.request("GET", path, token)
            continue
        except APIError as error:
            if error.status != 404:
                raise
        api.request("POST", ROLES_PATH, token, payload={"name": name, "description": description})
        try:
            api.request("GET", path, token)
        except APIError as error:
            if error.status == 404:
                raise RuntimeError("A service realm role was not created") from error
            raise


def ensure_service_account_roles(api, token):
    """Gives each service client's service account its realm roles. Adds only. Returns the clients not created yet."""
    pending = []
    for client_id, roles in SERVICE_ACCOUNT_ROLES.items():
        client = find(api, token, client_id)
        if client is None:
            pending.append(client_id)
            continue
        user = api.request("GET", f"{CLIENTS_PATH}/{client['id']}/service-account-user", token)
        path = f"{USERS_PATH}/{user['id']}/role-mappings/realm"
        held = {role["name"] for role in api.request("GET", path, token) or []}
        missing = [realm_role(api, token, name) for name in roles if name not in held]
        if not missing:
            continue
        api.request("POST", path, token, payload=missing)
        held = {role["name"] for role in api.request("GET", path, token) or []}
        if not set(roles) <= held:
            raise RuntimeError("Service account role assignment verification failed")
    return pending


def client_role(api, token, owner, name):
    try:
        return api.request("GET", f"{CLIENTS_PATH}/{owner['id']}/roles/{quote(name, safe='')}", token)
    except APIError as error:
        if error.status == 404:
            raise RuntimeError("A client role a client scope needs is missing") from error
        raise


def sync_mappings(api, token, path, roles, lookup):
    """Makes the role scope mappings at path exactly roles (by name); lookup(name) loads a role to add."""
    current = {role["name"]: role for role in api.request("GET", path, token) or []}
    missing = [lookup(name) for name in roles if name not in current]
    extra = [role for name, role in current.items() if name not in roles]
    if missing:
        api.request("POST", path, token, payload=missing)
    if extra:
        api.request("DELETE", path, token, payload=extra)


def ensure_role_scopes(api, token):
    """Maps each listed client's realm and client roles, then turns full scope off. Returns the clients not created yet."""
    pending = []
    for client_id, roles in CLIENT_ROLE_SCOPES.items():
        client = find(api, token, client_id)
        if client is None:
            pending.append(client_id)
            continue
        base = f"{CLIENTS_PATH}/{client['id']}/scope-mappings"
        # Add before turning full scope off, so tokens never lose a role in between.
        sync_mappings(api, token, f"{base}/realm", roles, lambda name: realm_role(api, token, name))
        owners = {}
        for owner_id, owner_roles in CLIENT_CLIENT_ROLE_SCOPES.get(client_id, {}).items():
            owner = find(api, token, owner_id)
            if owner is None:
                raise RuntimeError("A client whose roles a client scope needs is missing")
            owners[owner_id] = (owner, owner_roles)
            sync_mappings(api, token, f"{base}/clients/{owner['id']}", owner_roles,
                          lambda name, owner=owner: client_role(api, token, owner, name))
        if client.get("fullScopeAllowed") is not False:
            api.request("PUT", f"{CLIENTS_PATH}/{client['id']}", token, payload={**client, "fullScopeAllowed": False})
        mapped = {role["name"] for role in api.request("GET", f"{base}/realm", token) or []}
        actual = api.request("GET", f"{CLIENTS_PATH}/{client['id']}", token)
        if mapped != set(roles) or actual.get("fullScopeAllowed") is not False:
            raise RuntimeError("Client role scope verification failed")
        for owner, owner_roles in owners.values():
            mapped = {role["name"] for role in api.request("GET", f"{base}/clients/{owner['id']}", token) or []}
            if mapped != set(owner_roles):
                raise RuntimeError("Client role scope verification failed")
    return pending


def ensure_service_accounts(api, token, clients):
    """Binds each service client to its pod ServiceAccount. Returns the clients not created yet."""
    if not clients:
        return []
    ensure_identity_provider(api, token)
    pending = []
    for client_id, subject in clients:
        client = find(api, token, client_id)
        if client is None:
            pending.append(client_id)
            continue
        wanted = {"jwt.credential.issuer": IDP_ALIAS, "jwt.credential.sub": subject}
        attributes = client.get("attributes", {})
        if client.get("clientAuthenticatorType") != FEDERATED_AUTHENTICATOR or any(
                attributes.get(key) != value for key, value in wanted.items()):
            api.request("PUT", f"{CLIENTS_PATH}/{client['id']}", token, payload={
                **client, "clientAuthenticatorType": FEDERATED_AUTHENTICATOR, "attributes": {**attributes, **wanted}})
        actual = api.request("GET", f"{CLIENTS_PATH}/{client['id']}", token)
        if actual.get("clientAuthenticatorType") != FEDERATED_AUTHENTICATOR or any(
                actual.get("attributes", {}).get(key) != value for key, value in wanted.items()):
            raise RuntimeError("Service client federation verification failed")
    return pending


def clear_unbound_service_accounts(api, token, clients):
    """Puts listed service clients that are no longer bound back on their secret and drops their binding.

    Keycloak finds a federated client by the assertion's issuer and subject, so a leftover binding on a client whose
    ServiceAccount also belongs to another client (the Azure clients) makes that lookup pick either one.
    """
    bound = {client_id for client_id, _ in clients}
    for client_id in CLIENT_ROLE_SCOPES:
        if client_id in bound:
            continue
        client = find(api, token, client_id)
        if client is None:
            continue
        attributes = client.get("attributes", {})
        if client.get("clientAuthenticatorType") != FEDERATED_AUTHENTICATOR and not any(
                attributes.get(key) for key in BINDING_ATTRIBUTES):
            continue
        api.request("PUT", f"{CLIENTS_PATH}/{client['id']}", token, payload={
            **client, "clientAuthenticatorType": SECRET_AUTHENTICATOR,
            # Keycloak keeps attributes a PUT leaves out; an empty string removes one.
            "attributes": {**attributes, **{key: "" for key in BINDING_ATTRIBUTES}}})
        actual = api.request("GET", f"{CLIENTS_PATH}/{client['id']}", token)
        if actual.get("clientAuthenticatorType") == FEDERATED_AUTHENTICATOR or any(
                actual.get("attributes", {}).get(key) for key in BINDING_ATTRIBUTES):
            raise RuntimeError("Service client unbinding verification failed")
