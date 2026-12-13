import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "export-unmanaged-keyvault-secrets.sh"


def managed(environment):
    result = subprocess.run(
        [str(SCRIPT), "--list-managed", environment],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    names = set()
    for line in result.stdout.splitlines():
        env, name = line.split("\t")
        assert env == environment
        names.add(name)
    return names


class KeyVaultExportTest(unittest.TestCase):
    """The export script must read the Terraform-managed set from terraform/keyvault."""

    def test_literal_and_generated_names_are_managed(self):
        for environment in ("development", "production"):
            names = managed(environment)
            self.assertIn("velotime-database-password", names)
            self.assertIn("keycloak-operator-client-secret", names)
            self.assertIn("velotime-agent-token-listen", names)

    def test_operator_managed_names_are_not_managed(self):
        for environment in ("development", "production"):
            names = managed(environment)
            for name in ("database-metrics-user", "cache-metrics-password", "external-dns-azure-client-secret"):
                self.assertNotIn(name, names)

    def test_messagebus_secrets_follow_servicebus_manage_secrets(self):
        self.assertNotIn("velotime-messagebus", managed("development"))
        self.assertNotIn("velotime-messagebus-management", managed("development"))
        self.assertIn("velotime-messagebus", managed("production"))
        self.assertIn("velotime-messagebus-management", managed("production"))

    def test_every_keyvault_secret_resource_is_counted(self):
        source = (ROOT / "terraform" / "keyvault" / "main.tf").read_text()
        literal = source.count('resource "azurerm_key_vault_secret"') - 1  # keycloak_client uses for_each
        generated = source.split('resource "random_password" "keycloak_client"')[1].split("])")[0].count('",')
        self.assertGreater(generated, 0)
        self.assertEqual(len(managed("production")), literal + generated)


if __name__ == "__main__":
    unittest.main()
