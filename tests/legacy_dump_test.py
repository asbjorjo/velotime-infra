import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "dump-legacy-databases.sh"


def dry_run(*targets, **env):
    result = subprocess.run(
        [str(SCRIPT), "--dry-run", *targets],
        cwd=ROOT, capture_output=True, text=True,
        env={"PATH": os.environ["PATH"], **env},
    )
    return result


class LegacyDumpTest(unittest.TestCase):
    """The dump script must read the ADO.NET connection strings the v1 apps and Users.Migration used."""

    def test_npgsql_connection_string_maps_to_libpq(self):
        result = dry_run(
            "velotimer",
            VELOTIMERDB='Host=pg.example.com; Port=11569;Database=velotimer;User Id=velo;Password="a;b""c";SSL Mode=VerifyFull',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        line = result.stdout.splitlines()[0]
        self.assertIn("host=pg.example.com port=11569 dbname=velotimer user=velo sslmode=verify-full sslrootcert=system (with password)", line)
        self.assertNotIn("a;b", result.stdout + result.stderr)

    def test_npgsql_defaults(self):
        result = dry_run("velotimer", VELOTIMERDB="Server=h;Database=d;Username=u")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("port=5432 dbname=d user=u sslmode=prefer sslrootcert=default (no password)", result.stdout)

    def test_azure_pgbouncer_port_becomes_direct_port(self):
        conn = "Host=v1.postgres.database.azure.com;Port=6432;Database=d;Username=u;SSL Mode=Require"
        result = dry_run("velotimer", VELOTIMERDB=conn)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("port=5432 dbname=d", result.stdout)
        self.assertIn("sslrootcert=default", result.stdout)
        result = subprocess.run(
            [str(SCRIPT), "--dry-run", "--pg-port", "6432", "velotimer"],
            cwd=ROOT, capture_output=True, text=True,
            env={"PATH": os.environ["PATH"], "VELOTIMERDB": conn},
        )
        self.assertIn("port=6432 dbname=d", result.stdout)

    def test_root_certificate_is_kept(self):
        result = dry_run("velotimer", VELOTIMERDB="Host=h;Database=d;Username=u;SSL Mode=VerifyCA;Root Certificate=/ca.pem")
        self.assertIn("sslmode=verify-ca sslrootcert=/ca.pem", result.stdout)

    def test_uri_is_refused(self):
        result = dry_run("velotimer", VELOTIMERDB="postgres://u:p@h/d")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Npgsql form", result.stderr)

    def test_identity_target_is_described_without_password(self):
        result = dry_run(
            "identity",
            VELOTIMERIDENTITYDB="Server=tcp:v1.database.windows.net,1433;Initial Catalog=identity;User ID=x;Password=secret",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("tcp:v1.database.windows.net,1433/identity", result.stdout)
        self.assertNotIn("secret", result.stdout + result.stderr)

    def test_missing_connection_string_fails(self):
        result = dry_run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("VELOTIMERDB", result.stderr)

    def test_refuses_output_inside_repository(self):
        result = subprocess.run(
            [str(SCRIPT), "-o", str(ROOT / "legacy-dumps"), "velotimer"],
            cwd=ROOT, capture_output=True, text=True,
            env={"PATH": os.environ["PATH"], "VELOTIMERDB": "Host=h;Database=d;Username=u"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("inside the repository", result.stderr)
        self.assertFalse((ROOT / "legacy-dumps").exists())


if __name__ == "__main__":
    unittest.main()
