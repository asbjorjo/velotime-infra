import sys
from urllib.error import URLError

from bootstrap import APIError, KeycloakAPI, REALM, authenticate, credentials


# VeloTime sign-in pages: the velotime login theme from the velotime-keycloak image (VeloTimer src/Keycloak.Theme),
# offered in English and Norwegian bokmål. "nb" rather than Keycloak's "no": the WebUI asks for nb-NO.
THEME = "velotime"
THEME_SETTINGS = {
    "displayName": "VeloTime",
    "loginTheme": THEME,
    "internationalizationEnabled": True,
    "supportedLocales": ["en", "nb"],
    "defaultLocale": "en",
}
DAY = 24 * 60 * 60
# Session lifetimes, in seconds. The WebUI keeps people signed in with its own 30-day sliding cookie and an offline
# refresh token (VeloTimer CookieRegister.SignInLifetime), so the offline idle must not be shorter than that cookie.
# "Remember me" on the login page keeps the Keycloak session for 14 idle days (30 at most), so a new sign-in from the
# WebUI or the apps needs no password in that time. Without it the realm defaults stay: 30 min idle, 10 h at most.
SESSION_SETTINGS = {
    "rememberMe": True,
    "ssoSessionIdleTimeoutRememberMe": 14 * DAY,
    "ssoSessionMaxLifespanRememberMe": 30 * DAY,
    "offlineSessionIdleTimeout": 30 * DAY,
}
REALM_PATH = f"/admin/realms/{REALM}"


def theme_available(api, token):
    themes = api.request("GET", "/admin/serverinfo", token).get("themes", {})
    return any(theme.get("name") == THEME for theme in themes.get("login", []))


def differs(realm, settings):
    return any(
        sorted(realm.get(key) or []) != sorted(value) if isinstance(value, list) else realm.get(key) != value
        for key, value in settings.items()
    )


def reconcile(api, operator):
    """Applies the session settings, and the theme settings once Keycloak has the theme. True when the theme is set."""
    token = authenticate(api, operator)
    if token is None:
        raise RuntimeError("Permanent operator authentication failed")
    # Keycloak still running the stock image (before a rollout reaches the theme image, or after a rollback) keeps
    # its current theme rather than pointing the realm at a theme it does not have.
    themed = theme_available(api, token)
    settings = {**SESSION_SETTINGS, **(THEME_SETTINGS if themed else {})}
    if differs(api.request("GET", REALM_PATH, token), settings):
        # Keycloak applies only the fields a realm update carries.
        api.request("PUT", REALM_PATH, token, payload=settings)
        if differs(api.request("GET", REALM_PATH, token), settings):
            raise RuntimeError("Realm settings verification failed")
    return themed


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
        print("VeloTime session lifetimes, login theme and languages reconciled.")
    else:
        print("VeloTime session lifetimes reconciled; Keycloak has no velotime login theme yet, theme left unchanged.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
