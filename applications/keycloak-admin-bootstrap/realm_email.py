import sys
from pathlib import Path
from urllib.error import URLError

from bootstrap import APIError, KeycloakAPI, REALM, authenticate, credentials


# Realm email (forgot password, verification) through the environment's transactional email relay: Scaleway TEM
# from velotime-infra terraform/email, whose velotime-smtp-* vault secrets External Secrets mounts here.
DISPLAY_NAME = "VeloTime"
REALM_PATH = f"/admin/realms/{REALM}"
SMTP_FILES = ("host", "port", "username", "password", "from")


def smtp_settings(directory):
    values = {name: (Path(directory) / name).read_text().strip() for name in SMTP_FILES}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ValueError(f"Empty SMTP settings: {', '.join(missing)}")
    int(values["port"])
    # Port 587 with STARTTLS; Keycloak takes every SMTP value as a string.
    return {
        "host": values["host"],
        "port": values["port"],
        "from": values["from"],
        "fromDisplayName": DISPLAY_NAME,
        "auth": "true",
        "user": values["username"],
        "password": values["password"],
        "starttls": "true",
        "ssl": "false",
    }


def differs(current, wanted):
    # Keycloak never returns the password (it reads back masked), so only the other values can be compared.
    current = current or {}
    return any(current.get(key) != value for key, value in wanted.items() if key != "password")


def reconcile(api, operator, smtp):
    token = authenticate(api, operator)
    if token is None:
        raise RuntimeError("Permanent operator authentication failed")
    # The password cannot be read back, so a rotated key is only noticed by sending it again: every run writes the
    # SMTP settings. Keycloak applies only the fields a realm update carries.
    api.request("PUT", REALM_PATH, token, payload={"smtpServer": smtp})
    if differs(api.request("GET", REALM_PATH, token).get("smtpServer"), smtp):
        raise RuntimeError("Realm SMTP settings verification failed")


def main():
    try:
        reconcile(KeycloakAPI(), credentials("/credentials/operator"), smtp_settings("/credentials/smtp"))
    except APIError as error:
        print(f"Realm email reconciliation failed (HTTP {error.status}); check operator permissions.", file=sys.stderr)
        return 1
    except (URLError, OSError, RuntimeError, ValueError, KeyError):
        print("Realm email reconciliation failed; check connectivity, SMTP secrets and realm readiness.", file=sys.stderr)
        return 1
    print("Realm SMTP settings reconciled.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
