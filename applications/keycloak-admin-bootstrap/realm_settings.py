import sys
from urllib.error import URLError

from bootstrap import APIError, KeycloakAPI, REALM, authenticate, credentials


# VeloTime sign-in pages: the velotime login theme from the velotime-keycloak image (VeloTimer src/Keycloak.Theme),
# offered in English and Norwegian bokmål. "nb" rather than Keycloak's "no": the WebUI asks for nb-NO.
THEME = "velotime"
SETTINGS = {
    "displayName": "VeloTime",
    "loginTheme": THEME,
    "internationalizationEnabled": True,
    "supportedLocales": ["en", "nb"],
    "defaultLocale": "en",
}
REALM_PATH = f"/admin/realms/{REALM}"


def theme_available(api, token):
    themes = api.request("GET", "/admin/serverinfo", token).get("themes", {})
    return any(theme.get("name") == THEME for theme in themes.get("login", []))


def differs(realm):
    return any(
        sorted(realm.get(key) or []) != sorted(value) if isinstance(value, list) else realm.get(key) != value
        for key, value in SETTINGS.items()
    )


def reconcile(api, operator):
    token = authenticate(api, operator)
    if token is None:
        raise RuntimeError("Permanent operator authentication failed")
    # Keycloak still running the stock image (before a rollout reaches the theme image, or after a rollback) keeps
    # the realm as it is rather than pointing it at a theme it does not have.
    if not theme_available(api, token):
        return False
    if differs(api.request("GET", REALM_PATH, token)):
        # Keycloak applies only the fields a realm update carries.
        api.request("PUT", REALM_PATH, token, payload=SETTINGS)
        if differs(api.request("GET", REALM_PATH, token)):
            raise RuntimeError("Realm settings verification failed")
    return True


def main():
    try:
        applied = reconcile(KeycloakAPI(), credentials("/credentials/operator"))
    except APIError as error:
        print(f"Realm settings reconciliation failed (HTTP {error.status}); check operator permissions.", file=sys.stderr)
        return 1
    except (URLError, OSError, RuntimeError, ValueError, KeyError):
        print("Realm settings reconciliation failed; check connectivity, credentials and realm readiness.", file=sys.stderr)
        return 1
    if applied:
        print("VeloTime login theme and languages reconciled.")
    else:
        print("Keycloak has no velotime login theme yet; realm left unchanged.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
