import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import realm_email


SMTP_VALUES = {
    "host": "smtp.tem.scaleway.com",
    "port": "587",
    "username": "11111111-1111-1111-1111-111111111111",
    "password": "22222222-2222-2222-2222-222222222222",
    "from": "no-reply@mail.development.veloti.me",
}


def write_smtp(directory, values):
    for name, value in values.items():
        (Path(directory) / name).write_text(value + "\n")


class SmtpSettingsTests(unittest.TestCase):
    def test_reads_the_mounted_secret_into_keycloak_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            write_smtp(directory, SMTP_VALUES)
            smtp = realm_email.smtp_settings(directory)

        self.assertEqual("smtp.tem.scaleway.com", smtp["host"])
        self.assertEqual("587", smtp["port"])
        self.assertEqual(SMTP_VALUES["username"], smtp["user"])
        self.assertEqual(SMTP_VALUES["password"], smtp["password"])
        self.assertEqual("no-reply@mail.development.veloti.me", smtp["from"])
        self.assertEqual("VeloTime", smtp["fromDisplayName"])
        self.assertEqual(("true", "true", "false"), (smtp["auth"], smtp["starttls"], smtp["ssl"]))

    def test_rejects_empty_values(self):
        with tempfile.TemporaryDirectory() as directory:
            write_smtp(directory, {**SMTP_VALUES, "password": ""})
            with self.assertRaises(ValueError):
                realm_email.smtp_settings(directory)

    def test_rejects_a_non_numeric_port(self):
        with tempfile.TemporaryDirectory() as directory:
            write_smtp(directory, {**SMTP_VALUES, "port": "smtp"})
            with self.assertRaises(ValueError):
                realm_email.smtp_settings(directory)


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as directory:
            write_smtp(directory, SMTP_VALUES)
            self.smtp = realm_email.smtp_settings(directory)
        self.realm = {"realm": "velotime", "loginTheme": "velotime", "smtpServer": {}}
        self.writes = []
        self.api = Mock()
        self.api.request.side_effect = self.request
        self.authentication = patch("realm_email.authenticate", return_value="operator-token")
        self.authentication.start()
        self.addCleanup(self.authentication.stop)

    def request(self, method, path, token=None, payload=None):
        if method == "GET":
            realm = copy.deepcopy(self.realm)
            if realm["smtpServer"].get("password"):
                realm["smtpServer"]["password"] = "**********"
            return realm
        self.writes.append(copy.deepcopy(payload))
        self.realm.update(payload)

    def test_writes_only_the_smtp_settings(self):
        realm_email.reconcile(self.api, {"client-id": "operator"}, self.smtp)

        self.assertEqual([{"smtpServer": self.smtp}], self.writes)
        self.assertEqual(SMTP_VALUES["password"], self.realm["smtpServer"]["password"])
        self.assertEqual("velotime", self.realm["loginTheme"])

    def test_sends_the_password_again_when_the_rest_matches(self):
        self.realm["smtpServer"] = copy.deepcopy(self.smtp)

        realm_email.reconcile(self.api, {"client-id": "operator"}, self.smtp)

        self.assertEqual(1, len(self.writes))
        self.assertEqual(SMTP_VALUES["password"], self.writes[0]["smtpServer"]["password"])

    def test_fails_when_the_update_does_not_stick(self):
        original = self.request

        def ignore_writes(method, path, token=None, payload=None):
            if method == "PUT":
                return None
            return original(method, path, token, payload)

        self.api.request.side_effect = ignore_writes

        with self.assertRaises(RuntimeError):
            realm_email.reconcile(self.api, {"client-id": "operator"}, self.smtp)

    def test_fails_without_operator_access(self):
        with patch("realm_email.authenticate", return_value=None):
            with self.assertRaises(RuntimeError):
                realm_email.reconcile(self.api, {"client-id": "operator"}, self.smtp)

        self.assertEqual([], self.writes)


if __name__ == "__main__":
    unittest.main()
