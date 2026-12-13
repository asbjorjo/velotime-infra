import sys
from pathlib import Path
from urllib.error import URLError

from bootstrap import APIError, KeycloakAPI, REALM, authenticate, credentials


# alias -> (Keycloak provider type, display name, provider-specific config).
PROVIDERS = {
    "google": ("google", "Google", {"defaultScope": "openid profile email"}),
    "facebook": ("facebook", "Facebook", {"defaultScope": "email"}),
    # Strava is plain OAuth 2.0 (no OpenID Connect), so it uses Keycloak's generic OAuth v2 broker.
    # The athlete profile has no email address; first broker login asks for one.
    "strava": ("oauth2", "Strava", {
        "authorizationUrl": "https://www.strava.com/oauth/authorize",
        "tokenUrl": "https://www.strava.com/oauth/token",
        "userInfoUrl": "https://www.strava.com/api/v3/athlete",
        "clientAuthMethod": "client_secret_post",
        "defaultScope": "read",
        "userIDClaim": "id",
        "userNameClaim": "username",
        "emailClaim": "email",
        "givenNameClaim": "firstname",
        "familyNameClaim": "lastname",
    }),
}
BASE_PATH = f"/admin/realms/{REALM}/identity-provider/instances"


def provider_credentials(directory):
    accounts = {
        alias: {
            field: (Path(directory) / f"{alias}-{field}").read_text().strip()
            for field in ("client-id", "client-secret")
        }
        for alias in PROVIDERS
    }
    if any(not value for account in accounts.values() for value in account.values()):
        raise RuntimeError("Social login credentials must not be empty")
    return accounts


def reconcile(api, operator, accounts):
    token = authenticate(api, operator)
    if token is None:
        raise RuntimeError("Permanent operator authentication failed")
    for alias, (provider_id, display_name, provider_config) in PROVIDERS.items():
        path = f"{BASE_PATH}/{alias}"
        try:
            existing = api.request("GET", path, token)
        except APIError as error:
            if error.status != 404:
                raise
            existing = None
        if existing is not None and existing.get("providerId") != provider_id:
            raise RuntimeError("Social provider alias belongs to a different provider type")
        payload = dict(existing or {})
        payload.update({
            "alias": alias,
            "providerId": provider_id,
            "displayName": display_name,
            "enabled": True,
            "hideOnLogin": False,
            "trustEmail": False,
            "storeToken": False,
            "addReadTokenRoleOnCreate": False,
            "authenticateByDefault": False,
            "linkOnly": False,
            "firstBrokerLoginFlowAlias": "first broker login",
            "config": {
                **payload.get("config", {}),
                "clientId": accounts[alias]["client-id"],
                "clientSecret": accounts[alias]["client-secret"],
                **provider_config,
                "syncMode": "IMPORT",
            },
        })
        # Keycloak masks stored secrets on reads; always write the vault value for rotation.
        if existing is None:
            api.request("POST", BASE_PATH, token, payload=payload)
        else:
            api.request("PUT", path, token, payload=payload)
        actual = api.request("GET", path, token)
        if (
            any(actual.get(key) != value for key, value in payload.items() if key != "config")
            or any(
                actual.get("config", {}).get(key) != value
                for key, value in payload["config"].items()
                if key != "clientSecret"
            )
        ):
            raise RuntimeError("Social provider configuration verification failed")


def main():
    try:
        reconcile(
            KeycloakAPI(),
            credentials("/credentials/operator"),
            provider_credentials("/credentials/social"),
        )
    except APIError as error:
        print(f"Social login reconciliation failed (HTTP {error.status}); check operator permissions and provider configuration.", file=sys.stderr)
        return 1
    except (URLError, OSError, RuntimeError, ValueError, KeyError):
        print("Social login reconciliation failed; check connectivity, credentials and realm readiness.", file=sys.stderr)
        return 1
    print("Google, Facebook and Strava login providers reconciled.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
