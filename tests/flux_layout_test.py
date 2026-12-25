import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import celpy
import yaml
from celpy.adapter import json_to_cel


ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("infrastructure", "services", "applications")
FLUX_API = "kustomize.toolkit.fluxcd.io/v1"


def build(path):
    result = subprocess.run(
        ["kubectl", "kustomize", str(path)],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    return list(yaml.safe_load_all(result.stdout))


def identity(resource):
    metadata = resource["metadata"]
    return (
        resource["apiVersion"], resource["kind"],
        metadata.get("namespace", ""), metadata["name"],
    )


class FluxLayoutTests(unittest.TestCase):
    CLUSTER = "clusters/development"
    ENVIRONMENT = "development"
    WEBUI_MEMORY_REQUEST = "256Mi"
    WEBUI_HOST = "development.veloti.me"
    AUTH_HOST = "auth.development.veloti.me"
    # Development reaches Service Bus through Keycloak-brokered managed identities, without SAS connection strings.
    MESSAGEBUS_SAS = False
    STATISTICS_CLIENT_SECRET = False
    # The Export API reaches Service Bus through its managed identity on both clusters (production also keeps the SAS
    # string, see MESSAGEBUS_SAS). Keycloak always uses the pod's service account token.
    EXPORT_POD_IDENTITY = True
    USER_DIRECTORY_CLIENT_SECRET = False
    # Development runs no standalone database, node or cluster telemetry collector.
    STANDALONE_COLLECTORS = ()
    # Other production-only root Kustomizations with no dependants.
    STANDALONE_ROOTS = ()

    @classmethod
    def setUpClass(cls):
        cls.root = build(ROOT / cls.CLUSTER)
        cls.gates = {
            resource["metadata"]["name"]: resource
            for resource in cls.root if resource["apiVersion"] == FLUX_API
        }
        cls.layers = {
            layer: build(ROOT / cls.gates[layer]["spec"]["path"])
            for layer in LAYERS
        }
        cls.components = {
            resource["metadata"]["name"]: (layer, resource)
            for layer, resources in cls.layers.items()
            for resource in resources if resource["apiVersion"] == FLUX_API
        }
        cls.workloads = {
            name: build(ROOT / resource["spec"]["path"])
            for name, (_, resource) in cls.components.items()
            if resource["spec"]["sourceRef"]["kind"] == "ExternalArtifact"
        }
        cls.collector_resources = {
            name: build(ROOT / cls.gates[name]["spec"]["path"])
            for name in cls.STANDALONE_COLLECTORS
        }
        cls.standalone_resources = {
            name: build(ROOT / cls.gates[name]["spec"]["path"])
            for name in cls.STANDALONE_ROOTS
        }
        cls.database_resources = cls.collector_resources.get("database-opentelemetry-collector", [])
        cls.node_resources = cls.collector_resources.get("node-telemetry-collector", [])
        cls.cluster_resources = cls.collector_resources.get("cluster-telemetry-collector", [])

    def test_root_manages_instance_layer_gates_and_standalone_collectors(self):
        standalone = {*self.STANDALONE_COLLECTORS, *self.STANDALONE_ROOTS}
        self.assertEqual(set(self.gates), {*LAYERS, *standalone})
        self.assertEqual(len(self.root), 2 + len(LAYERS) + len(standalone))
        self.assertEqual(
            [resource["kind"] for resource in self.root].count("FluxInstance"), 1,
        )
        self.assertEqual(
            [resource["kind"] for resource in self.root].count("ArtifactGenerator"), 1,
        )
        instance = next(resource for resource in self.root if resource["kind"] == "FluxInstance")
        self.assertIn("source-watcher", instance["spec"]["components"])

    def extract_artifacts(self, directory):
        """Copies the files the way source-watcher does, for the subset of copy operations the generator uses."""
        generator = next(resource for resource in self.root if resource["kind"] == "ArtifactGenerator")
        self.assertEqual(generator["spec"]["sources"], [
            {"alias": "repo", "kind": "GitRepository", "name": "flux-system"},
        ])
        artifacts = {}
        for artifact in generator["spec"]["artifacts"]:
            target = Path(directory) / artifact["name"]
            artifacts[artifact["name"]] = target
            for operation in artifact["copy"]:
                source = operation["from"].removeprefix("@repo/")
                destination = target / operation["to"].removeprefix("@artifact/")
                if not source.endswith("/**"):
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(ROOT / source, destination)
                    continue
                base = ROOT / source.removesuffix("/**")
                self.assertTrue(base.is_dir(), base)
                for path in base.rglob("*"):
                    relative = path.relative_to(base).as_posix()
                    excluded = any(
                        relative.startswith(pattern.removesuffix("**")) if pattern.endswith("/**") else path.name == pattern
                        for pattern in operation.get("exclude", [])
                    )
                    if path.is_file() and not excluded:
                        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy(path, destination / relative)
        return artifacts

    def test_every_kustomization_builds_from_its_own_artifact(self):
        kustomizations = [*self.gates.values(), *(resource for _, resource in self.components.values())]
        used = set()
        with tempfile.TemporaryDirectory() as directory:
            artifacts = self.extract_artifacts(directory)
            for resource in kustomizations:
                spec = resource["spec"]
                if spec["sourceRef"]["kind"] != "ExternalArtifact":
                    continue
                with self.subTest(kustomization=resource["metadata"]["name"]):
                    name = spec["sourceRef"]["name"]
                    used.add(name)
                    self.assertEqual(build(artifacts[name] / spec["path"]), build(ROOT / spec["path"]))
        self.assertEqual(used, set(artifacts))

    def test_a_chart_upgrade_changes_only_the_velotime_artifact(self):
        files = ("applications/velotime/ocirepository.yaml", "applications/velotime/helmrelease.yaml",
                 f"{self.CLUSTER}/applications/velotime/helmrelease-patch.yaml")
        with tempfile.TemporaryDirectory() as directory:
            artifacts = self.extract_artifacts(directory)
            for file in files:
                with self.subTest(file=file):
                    self.assertEqual({"velotime"}, {name for name, path in artifacts.items() if (path / file).exists()})

    def test_layer_dependency_chain(self):
        for layer, expected in zip(LAYERS, ([], ["infrastructure"], ["services"])):
            with self.subTest(layer=layer):
                spec = self.gates[layer]["spec"]
                self.assertEqual(
                    [dependency["name"] for dependency in spec.get("dependsOn", [])],
                    expected,
                )
                self.assertTrue(spec["wait"])
                self.assertTrue(spec["prune"])
                self.assertEqual(spec["sourceRef"], {"kind": "ExternalArtifact", "name": layer})

    def test_layer_health_rejects_missing_stale_or_unready_children(self):
        cases = [
            ({}, False),
            ({"observedGeneration": 2}, False),
            ({"observedGeneration": 2, "conditions": []}, False),
            ({"observedGeneration": 1, "conditions": [
                {"type": "Ready", "status": "True"},
            ]}, False),
            ({"observedGeneration": 2, "conditions": [
                {"type": "Ready", "status": "False"},
            ]}, False),
            ({"observedGeneration": 2, "conditions": [
                {"type": "Ready", "status": "Unknown"},
            ]}, False),
            ({"observedGeneration": 2, "conditions": [
                {"type": "Ready", "status": "True"},
                {"type": "Reconciling", "status": "True"},
            ]}, False),
            ({"observedGeneration": 2, "conditions": [
                {"type": "Ready", "status": "True"},
                {"type": "Stalled", "status": "True"},
            ]}, False),
            ({"observedGeneration": 2, "conditions": [
                {"type": "Ready", "status": "True"},
                {"type": "Reconciling", "status": "False"},
                {"type": "Stalled", "status": "False"},
            ]}, True),
        ]
        for layer in LAYERS:
            checks = self.gates[layer]["spec"]["healthCheckExprs"]
            self.assertEqual(len(checks), 1)
            self.assertEqual(checks[0]["apiVersion"], FLUX_API)
            self.assertEqual(checks[0]["kind"], "Kustomization")
            environment = celpy.Environment()
            program = environment.program(environment.compile(checks[0]["current"]))
            resources = [
                ({"metadata": {"generation": 2}}, False),
                *[
                    ({"metadata": {"generation": 2}, "status": status}, expected)
                    for status, expected in cases
                ],
            ]
            for resource, expected in resources:
                with self.subTest(layer=layer, resource=resource):
                    try:
                        ready = bool(program.evaluate(dict(json_to_cel(resource))))
                    except celpy.CELEvalError:
                        ready = False
                    self.assertEqual(ready, expected)

    def test_components_have_unique_owners_and_local_dependencies(self):
        names = [
            resource["metadata"]["name"]
            for resources in self.layers.values()
            for resource in resources if resource["apiVersion"] == FLUX_API
        ]
        self.assertEqual(len(names), len(set(names)))
        for name, (layer, resource) in self.components.items():
            spec = resource["spec"]
            with self.subTest(component=name):
                self.assertTrue(spec.get("wait") or spec.get("healthChecks"))
                for dependency in spec.get("dependsOn", []):
                    self.assertIn(dependency["name"], self.components)
                    self.assertEqual(self.components[dependency["name"]][0], layer)
                if spec["sourceRef"]["kind"] == "ExternalArtifact":
                    path = (ROOT / spec["path"]).resolve()
                    self.assertTrue(path.is_relative_to(ROOT))
                    self.assertTrue((path / "kustomization.yaml").is_file())
                    self.assertTrue(
                        path.is_relative_to(ROOT / layer)
                        or path.is_relative_to(ROOT / self.CLUSTER / layer),
                    )

    def test_component_dependencies_are_acyclic(self):
        visited = set()

        def visit(name, ancestors):
            self.assertNotIn(name, ancestors, f"Dependency cycle at {name}")
            if name in visited:
                return
            for dependency in self.components[name][1]["spec"].get("dependsOn", []):
                visit(dependency["name"], ancestors | {name})
            visited.add(name)

        for name in self.components:
            visit(name, set())

    def test_workloads_are_not_duplicated_or_self_reconciling(self):
        owners = {}
        workloads = {
            **self.workloads,
            **self.collector_resources,
            **self.standalone_resources,
        }
        for component, resources in workloads.items():
            for resource in resources:
                key = identity(resource)
                with self.subTest(component=component, resource=key):
                    self.assertNotEqual(resource["apiVersion"], FLUX_API)
                    self.assertNotIn(key, owners, f"Already managed by {owners.get(key)}")
                    owners[key] = component

    def test_secret_and_operator_layer_boundaries(self):
        expected = {
            ("ClusterSecretStore", "azure-keyvault"): "infrastructure",
            ("ExternalSecret", "external-dns-azure-config"): "infrastructure",
            ("ExternalSecret", "keycloak-bootstrap-admin"): "services",
            ("Keycloak", "keycloak"): "services",
            ("ExternalSecret", "keycloak-admin"): "applications",
            ("ExternalSecret", "keycloak-realm-client-secrets"): "applications",
            ("KeycloakRealmImport", "velotime"): "applications",
        }
        actual = {
            (resource["kind"], resource["metadata"]["name"]): self.components[name][0]
            for name, resources in self.workloads.items() for resource in resources
        }
        for key, layer in expected.items():
            with self.subTest(resource=key):
                self.assertEqual(actual[key], layer)
        self.assertEqual(self.components["keycloak-operator"][0], "infrastructure")
        self.assertEqual(self.components["keycloak-namespace"][0], "infrastructure")
        self.assertEqual(
            self.components["external-secrets-crs"][1]["spec"]["dependsOn"],
            [{"name": "external-secrets-operator"}],
        )
        self.assertIn(
            {"name": "keycloak-bootstrap-secrets"},
            self.components["keycloak"][1]["spec"]["dependsOn"],
        )

    def test_facilities_uses_existing_vault_messagebus_connection_string(self):
        self.assert_uses_existing_vault_messagebus_connection_string("module-facilities-api")

    def test_bootstrap_runs_as_velotime_hook_after_migrations(self):
        self.assertNotIn("velotime-bootstrap", self.components)
        release = next(resource for resource in self.workloads["velotime"]
                       if resource["kind"] == "HelmRelease")
        self.assertEqual(
            {"enabled": True, "existingSecret": "velotime-bootstrap"},
            release["spec"]["values"]["bootstrap"],
        )
        self.assertIn(
            {"name": "velotime-bootstrap-secrets"},
            self.components["velotime"][1]["spec"]["dependsOn"],
        )

    def test_velotime_fixed_replicas(self):
        resources = self.workloads["velotime"]
        release = next(resource for resource in resources if resource["kind"] == "HelmRelease")
        values = release["spec"]["values"]
        self.assertEqual(values["webui"]["resources"]["requests"]["memory"], self.WEBUI_MEMORY_REQUEST)
        self.assertFalse(any(
            resource["kind"] == "HorizontalPodAutoscaler" for resource in resources
        ))
        # Post-renderers may only place the replay lanes on their node group, never change replicas or autoscaling.
        for renderer in release["spec"].get("postRenderers", []):
            for patch in renderer["kustomize"]["patches"]:
                self.assertEqual(
                    {"kind": "Deployment", "name": "velotime-module-(timing|statistics)-processor-replay"},
                    patch["target"],
                )
                for op in yaml.safe_load(patch["patch"]):
                    self.assertTrue(op["path"].startswith(("/spec/template/metadata/labels/", "/spec/template/spec/")))
                    self.assertNotIn("replicas", op["path"])
        for name in ("webui", "module-timing-api", "module-facilities-api", "module-statistics-api"):
            self.assertEqual(values[name]["replicaCount"], 2, name)

    def test_development_webui_keeps_the_development_environment(self):
        release = next(resource for resource in self.workloads["velotime"] if resource["kind"] == "HelmRelease")
        self.assertEqual("Development", release["spec"]["values"]["webui"]["environment"])
        self.assertNotIn("postRenderers", release["spec"])

    def test_statistics_api_uses_existing_vault_messagebus_connection_string(self):
        self.assert_uses_existing_vault_messagebus_connection_string("module-statistics-api")

    def assert_uses_existing_vault_messagebus_connection_string(self, module):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        secret_name = release["spec"]["values"][module]["existingSecret"]
        self.assertEqual(secret_name, module)
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == secret_name
        )
        self.assertEqual(secret["metadata"]["namespace"], release["spec"]["targetNamespace"])
        spec = secret["spec"]
        self.assertEqual(spec["secretStoreRef"], {
            "kind": "ClusterSecretStore", "name": "azure-keyvault",
        })
        self.assertEqual(spec["target"]["name"], secret_name)
        self.assertEqual(spec["target"]["creationPolicy"], "Owner")
        self.assertEqual(spec["target"]["template"]["engineVersion"], "v2")
        if not self.MESSAGEBUS_SAS:
            self.assertNotIn("ConnectionStrings__MessageBus", spec["target"]["template"]["data"])
            self.assertFalse([e for e in spec["data"] if e["secretKey"].startswith("ConnectionStrings__MessageBus")])
            return
        self.assertEqual(
            spec["target"]["template"]["data"]["ConnectionStrings__MessageBus"],
            "{{ .ConnectionStrings__MessageBus }}",
        )
        self.assertEqual(
            [
                entry for entry in spec["data"]
                if entry["secretKey"] == "ConnectionStrings__MessageBus"
            ],
            [{
                "secretKey": "ConnectionStrings__MessageBus",
                "remoteRef": {"key": "velotime-messagebus"},
            }],
        )
        self.assertIn(
            {"name": "velotime-secrets"},
            self.components["velotime"][1]["spec"]["dependsOn"],
        )

    def test_statistics_processor_client_secret_follows_its_keycloak_identity(self):
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret" and resource["metadata"]["name"] == "module-statistics-processor"
        )
        keys = [entry["secretKey"] for entry in secret["spec"]["data"]]
        template = secret["spec"]["target"]["template"]["data"]
        self.assertEqual(self.STATISTICS_CLIENT_SECRET, "CLIENT_SECRET" in keys)
        self.assertEqual(self.STATISTICS_CLIENT_SECRET, "CLIENT_SECRET" in template)

    def test_timing_processor_has_no_keycloak_client(self):
        # The Timing processor calls no VeloTime API since VeloTime 2.9.0 (VeloTimer #445).
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret" and resource["metadata"]["name"] == "module-timing-processor"
        )
        keys = [entry["secretKey"] for entry in secret["spec"]["data"]]
        self.assertNotIn("CLIENT_SECRET", keys)
        self.assertNotIn("CLIENT_SECRET", secret["spec"]["target"]["template"]["data"])
        clients = {
            resource["metadata"]["name"] for resource in self.workloads["keycloak-clients"]
            if resource["kind"] == "KeycloakOIDCClient"
        }
        self.assertNotIn("velotime.timing.processor", clients)

    def test_realm_email_reads_the_terraform_smtp_secrets(self):
        resources = self.workloads["keycloak-admin-bootstrap"]
        names = {(resource["kind"], resource["metadata"]["name"]) for resource in resources}
        self.assertIn(("CronJob", "keycloak-realm-email"), names)
        self.assertIn(("ExternalSecret", "keycloak-realm-email"), names)
        secret = next(
            resource for resource in resources
            if resource["kind"] == "ExternalSecret" and resource["metadata"]["name"] == "keycloak-realm-email"
        )
        self.assertEqual(
            {name: f"velotime-smtp-{name}" for name in ("host", "port", "username", "password", "from")},
            {entry["secretKey"]: entry["remoteRef"]["key"] for entry in secret["spec"]["data"]},
        )
        job = next(
            resource for resource in resources
            if resource["kind"] == "CronJob" and resource["metadata"]["name"] == "keycloak-realm-email"
        )
        pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        self.assertEqual("keycloak-realm-email", volumes["smtp-credentials"]["secret"]["secretName"])
        scripts = next(
            resource for resource in resources
            if resource["kind"] == "ConfigMap" and resource["metadata"]["name"] == volumes["scripts"]["configMap"]["name"]
        )
        self.assertIn("realm_email.py", scripts["data"])
        self.assertEqual(["python3", "-B", "/scripts/realm_email.py"], pod["containers"][0]["command"])

    def test_webui_directory_client_secret_follows_its_keycloak_identity(self):
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret" and resource["metadata"]["name"] == "webui"
        )
        keys = [entry["secretKey"] for entry in secret["spec"]["data"]]
        template = secret["spec"]["target"]["template"]["data"]
        self.assertEqual(self.USER_DIRECTORY_CLIENT_SECRET, "USER_DIRECTORY_CLIENT_SECRET" in keys)
        self.assertEqual(self.USER_DIRECTORY_CLIENT_SECRET, "USER_DIRECTORY_CLIENT_SECRET" in template)

    def test_profiles_uses_existing_vault_database_and_cache_credentials(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        secret_name = release["spec"]["values"]["module-profiles-api"]["existingSecret"]
        self.assertEqual(secret_name, "module-profiles-api")
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == secret_name
        )
        self.assertEqual(secret["metadata"]["namespace"], release["spec"]["targetNamespace"])
        spec = secret["spec"]
        self.assertEqual(spec["secretStoreRef"], {
            "kind": "ClusterSecretStore", "name": "azure-keyvault",
        })
        self.assertEqual(spec["target"]["name"], secret_name)
        self.assertEqual(spec["target"]["creationPolicy"], "Owner")
        remote_keys = {
            entry["secretKey"]: entry["remoteRef"]["key"] for entry in spec["data"]
        }
        self.assertEqual(remote_keys, {
            "CACHE_HOST": "velotime-cache-host",
            "CACHE_PORT": "velotime-cache-port",
            "CACHE_USER": "velotime-cache-username",
            "CACHE_PASSWORD": "velotime-cache-password",
            "VELOTIMEDB_HOST": "velotime-database-host",
            "VELOTIMEDB_PORT": "velotime-database-port",
            "VELOTIMEDB_USER": "velotime-database-user",
            "VELOTIMEDB_PASSWORD": "velotime-database-password",
            "VELOTIMEDB_POOL_PORT": "velotime-database-pool-port",
            "VELOTIMEDB_POOL_NAME": "velotime-database-pool-name",
        })
        vault = (ROOT / "terraform/keyvault/main.tf").read_text()
        for key in remote_keys.values():
            with self.subTest(vault_secret=key):
                self.assertIn(f'name         = "{key}"', vault)
        self.assertEqual(spec["target"]["template"]["engineVersion"], "v2")
        self.assertEqual(spec["target"]["template"]["data"], {
            "CACHE_HOST": "{{ .CACHE_HOST }}",
            "CACHE_PORT": "{{ .CACHE_PORT }}",
            "CACHE_USER": "{{ .CACHE_USER }}",
            "CACHE_PASSWORD": "{{ .CACHE_PASSWORD }}",
            "CACHE_URI": (
                "rediss://{{ .CACHE_USER }}:{{ .CACHE_PASSWORD }}"
                "@{{ .CACHE_HOST }}:{{ .CACHE_PORT }}"
            ),
            "ConnectionStrings__cache": (
                "{{ .CACHE_HOST }}:{{ .CACHE_PORT }},user={{ .CACHE_USER }},"
                "password={{ .CACHE_PASSWORD }},ssl=true"
            ),
            "VELOTIMEDB_PASSWORD": "{{ .VELOTIMEDB_PASSWORD }}",
            "VELOTIMEDB_URI": (
                "postgresql://{{ .VELOTIMEDB_USER }}:{{ .VELOTIMEDB_PASSWORD }}"
                "@{{ .VELOTIMEDB_HOST }}:{{ .VELOTIMEDB_PORT }}/velotimedb"
            ),
            "ConnectionStrings__velotimedb": (
                "Host={{ .VELOTIMEDB_HOST }};port={{ .VELOTIMEDB_POOL_PORT }};"
                "Username={{ .VELOTIMEDB_USER }};Password={{ .VELOTIMEDB_PASSWORD }};"
                "Database={{ .VELOTIMEDB_POOL_NAME }};SSL Mode=Require;No Reset On Close=true;Maximum Pool Size=50"
            ),
        })
        dependencies = self.components["velotime"][1]["spec"]["dependsOn"]
        self.assertIn({"name": "velotime-secrets"}, dependencies)
        self.assertIn({"name": "velotime-db-grant"}, dependencies)

    def test_notifications_api_uses_only_existing_vault_database_credentials(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        name = "module-notifications-api"
        self.assertEqual(release["spec"]["values"][name]["existingSecret"], name)
        self.assertNotIn("module-notifications-processor", release["spec"]["values"])
        secrets = [
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
        ]
        self.assertNotIn(
            "module-notifications-processor",
            [secret["metadata"]["name"] for secret in secrets],
        )
        secret = next(secret for secret in secrets if secret["metadata"]["name"] == name)
        self.assertEqual(secret["metadata"]["namespace"], release["spec"]["targetNamespace"])
        spec = secret["spec"]
        self.assertEqual(spec["secretStoreRef"], {
            "kind": "ClusterSecretStore", "name": "azure-keyvault",
        })
        self.assertEqual(spec["target"]["name"], name)
        self.assertEqual(spec["target"]["creationPolicy"], "Owner")
        self.assertEqual({
            entry["secretKey"]: entry["remoteRef"]["key"]
            for entry in spec["data"]
        }, {
            "VELOTIMEDB_HOST": "velotime-database-host",
            "VELOTIMEDB_PORT": "velotime-database-port",
            "VELOTIMEDB_USER": "velotime-database-user",
            "VELOTIMEDB_PASSWORD": "velotime-database-password",
            "VELOTIMEDB_POOL_PORT": "velotime-database-pool-port",
            "VELOTIMEDB_POOL_NAME": "velotime-database-pool-name",
        })
        self.assertEqual(spec["target"]["template"]["engineVersion"], "v2")
        self.assertEqual(spec["target"]["template"]["data"], {
            "VELOTIMEDB_PASSWORD": "{{ .VELOTIMEDB_PASSWORD }}",
            "VELOTIMEDB_URI": (
                "postgresql://{{ .VELOTIMEDB_USER }}:{{ .VELOTIMEDB_PASSWORD }}"
                "@{{ .VELOTIMEDB_HOST }}:{{ .VELOTIMEDB_PORT }}/velotimedb?sslmode=require"
            ),
            "ConnectionStrings__velotimedb": (
                "Host={{ .VELOTIMEDB_HOST }};port={{ .VELOTIMEDB_POOL_PORT }};"
                "Username={{ .VELOTIMEDB_USER }};Password={{ .VELOTIMEDB_PASSWORD }};"
                "Database={{ .VELOTIMEDB_POOL_NAME }};SSL Mode=Require;No Reset On Close=true;Maximum Pool Size=50"
            ),
        })
        dependencies = self.components["velotime"][1]["spec"]["dependsOn"]
        self.assertIn({"name": "velotime-secrets"}, dependencies)
        self.assertIn({"name": "velotime-db-grant"}, dependencies)

    def test_schema_migrations_connect_directly_not_through_the_pool(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        domains = release["spec"]["values"]["migrationJobs"]["domains"]
        self.assertEqual(set(domains), {
            "facilities", "statistics", "timing", "profiles", "notifications", "displays", "access", "export",
            "conditions",
        })
        for domain, overrides in domains.items():
            with self.subTest(domain=domain):
                self.assertEqual(overrides["existingSecret"], "velotime-migration-database")
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == "velotime-migration-database"
        )
        self.assertEqual(secret["spec"]["target"]["template"]["data"], {
            "ConnectionStrings__velotimedb": (
                "Host={{ .VELOTIMEDB_HOST }};port={{ .VELOTIMEDB_PORT }};"
                "Username={{ .VELOTIMEDB_USER }};Password={{ .VELOTIMEDB_PASSWORD }};"
                "Database=velotimedb;SSL Mode=Require"
            ),
        })
        self.assertEqual(
            {entry["secretKey"]: entry["remoteRef"]["key"] for entry in secret["spec"]["data"]}["VELOTIMEDB_PORT"],
            "velotime-database-port",
        )

    def test_displays_and_access_apis_use_existing_vault_database_and_cache_credentials(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        for name in ("module-displays-api", "module-access-api"):
            with self.subTest(api=name):
                self.assert_module_api_secret(release, name)

    def test_conditions_api_reads_the_met_contact_from_the_vault_only(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        self.assertEqual(release["spec"]["values"]["module-conditions-api"]["existingSecret"], "module-conditions-api")
        self.assertNotIn("met", release["spec"]["values"]["module-conditions-api"])
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == "module-conditions-api"
        )
        remote_keys = {entry["secretKey"]: entry["remoteRef"]["key"] for entry in secret["spec"]["data"]}
        self.assertEqual(remote_keys["MET_CONTACT"], "velotime-met-contact")
        self.assertEqual(remote_keys["VELOTIMEDB_POOL_NAME"], "velotime-database-pool-name")
        template = secret["spec"]["target"]["template"]["data"]
        self.assertEqual(template["Conditions__Met__Contact"], "{{ .MET_CONTACT }}")
        self.assertEqual(remote_keys["FROST_CLIENT_ID"], "velotime-frost-client-id")
        self.assertEqual(template["Conditions__Frost__ClientId"], "{{ .FROST_CLIENT_ID }}")
        self.assertEqual(remote_keys["AzureIdentity__ClientId"], "velotime-azure-conditions-api-client-id")
        self.assertIn("ConnectionStrings__velotimedb", template)
        self.assertIn("ConnectionStrings__cache", template)

    def test_export_api_uses_vault_database_and_strava_credentials(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        self.assertEqual(release["spec"]["values"]["module-export-api"]["existingSecret"], "module-export-api")
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == "module-export-api"
        )
        self.assertEqual(secret["metadata"]["namespace"], release["spec"]["targetNamespace"])
        spec = secret["spec"]
        remote_keys = {entry["secretKey"]: entry["remoteRef"]["key"] for entry in spec["data"]}
        self.assertEqual(remote_keys, {
            "VELOTIMEDB_HOST": "velotime-database-host",
            "VELOTIMEDB_PORT": "velotime-database-port",
            "VELOTIMEDB_USER": "velotime-database-user",
            "VELOTIMEDB_PASSWORD": "velotime-database-password",
            "VELOTIMEDB_POOL_PORT": "velotime-database-pool-port",
            "VELOTIMEDB_POOL_NAME": "velotime-database-pool-name",
            "STRAVA_CLIENT_ID": "keycloak-strava-client-id",
            "STRAVA_CLIENT_SECRET": "keycloak-strava-client-secret",
            "STRAVA_WEBHOOK_VERIFY_TOKEN": "velotime-strava-webhook-verify-token",
            "EXPORT_KEY_RING_KEY": "velotime-export-key-ring-key",
            **({
                "AzureIdentity__ClientId": "velotime-azure-export-api-client-id",
                "AzureIdentity__TenantId": "velotime-azure-tenant-id",
            } if self.EXPORT_POD_IDENTITY else {}),
            # Production keeps the SAS string beside the identity until the identities have run (rollback).
            **({
                "ConnectionStrings__MessageBus": "velotime-messagebus",
            } if self.MESSAGEBUS_SAS or not self.EXPORT_POD_IDENTITY else {}),
        })
        self.assertNotIn("CLIENT_SECRET", spec["target"]["template"]["data"])
        vault = (ROOT / "terraform/keyvault/main.tf").read_text()
        self.assertIn('name         = "velotime-strava-webhook-verify-token"', vault)
        self.assertIn('name         = "velotime-export-key-ring-key"', vault)
        data = spec["target"]["template"]["data"]
        self.assertEqual(data["Export__Strava__ClientSecret"], "{{ .STRAVA_CLIENT_SECRET }}")
        self.assertNotIn("ConnectionStrings__cache", data)
        self.assertIn("{{ .VELOTIMEDB_POOL_PORT }}", data["ConnectionStrings__velotimedb"])
        self.assertEqual(release["spec"]["values"]["migrationJobs"]["domains"]["export"],
                         {"existingSecret": "velotime-migration-database"})
        for cluster, host in (("development", "development.veloti.me"), ("production", "veloti.me")):
            with self.subTest(cluster=cluster):
                patch = yaml.safe_load(
                    (ROOT / f"clusters/{cluster}/applications/velotime/helmrelease-patch.yaml").read_text())
                self.assertEqual(patch["spec"]["values"]["module-export-api"]["strava"]["redirectUri"],
                                 f"https://{host}/export/strava/callback")

    def assert_module_api_secret(self, release, name):
        self.assertEqual(release["spec"]["values"][name]["existingSecret"], name)
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == name
        )
        self.assertEqual(secret["metadata"]["namespace"], release["spec"]["targetNamespace"])
        spec = secret["spec"]
        self.assertEqual(spec["secretStoreRef"], {
            "kind": "ClusterSecretStore", "name": "azure-keyvault",
        })
        self.assertEqual(spec["target"]["name"], name)
        self.assertEqual(spec["target"]["creationPolicy"], "Owner")
        remote_keys = {
            entry["secretKey"]: entry["remoteRef"]["key"] for entry in spec["data"]
        }
        self.assertEqual(remote_keys, {
            "CACHE_HOST": "velotime-cache-host",
            "CACHE_PORT": "velotime-cache-port",
            "CACHE_USER": "velotime-cache-username",
            "CACHE_PASSWORD": "velotime-cache-password",
            "VELOTIMEDB_HOST": "velotime-database-host",
            "VELOTIMEDB_PORT": "velotime-database-port",
            "VELOTIMEDB_USER": "velotime-database-user",
            "VELOTIMEDB_PASSWORD": "velotime-database-password",
            "VELOTIMEDB_POOL_PORT": "velotime-database-pool-port",
            "VELOTIMEDB_POOL_NAME": "velotime-database-pool-name",
        })
        vault = (ROOT / "terraform/keyvault/main.tf").read_text()
        for key in remote_keys.values():
            with self.subTest(vault_secret=key):
                self.assertIn(f'name         = "{key}"', vault)
        data = spec["target"]["template"]["data"]
        self.assertEqual(spec["target"]["template"]["engineVersion"], "v2")
        self.assertEqual(data["ConnectionStrings__cache"], (
            "{{ .CACHE_HOST }}:{{ .CACHE_PORT }},user={{ .CACHE_USER }},"
            "password={{ .CACHE_PASSWORD }},ssl=true"
        ))
        self.assertEqual(data["ConnectionStrings__velotimedb"], (
            "Host={{ .VELOTIMEDB_HOST }};port={{ .VELOTIMEDB_POOL_PORT }};"
            "Username={{ .VELOTIMEDB_USER }};Password={{ .VELOTIMEDB_PASSWORD }};"
            "Database={{ .VELOTIMEDB_POOL_NAME }};SSL Mode=Require;No Reset On Close=true;Maximum Pool Size=50"
        ))
        self.assertNotIn("ConnectionStrings__MessageBus", data)
        dependencies = self.components["velotime"][1]["spec"]["dependsOn"]
        self.assertIn({"name": "velotime-secrets"}, dependencies)
        self.assertIn({"name": "velotime-db-grant"}, dependencies)

    def test_realm_import_has_no_per_module_admin_roles(self):
        # Human permissions are VeloTimer Access grants; velotime-admin stays as break-glass.
        realm = yaml.safe_load(
            (ROOT / "applications/keycloak-realm/keycloakrealmimport.yaml").read_text(),
        )
        roles = {role["name"]: role for role in realm["spec"]["realm"]["roles"]["realm"]}
        self.assertIn("velotime-admin", roles)
        for removed in ("facilities-admin", "timing-admin", "statistics-admin", "displays-admin"):
            with self.subTest(role=removed):
                self.assertNotIn(removed, roles)
        self.assertNotIn("velotime-users-migration", roles)

    def test_pod_identities_are_wired_end_to_end(self):
        # Keycloak-brokered identities (README "Keycloak-brokered Azure identities"): every chart identity needs its
        # Keycloak client bound to the pod's ServiceAccount, a managed identity subject in the environment's tfvars,
        # and, for Azure, the client and tenant IDs in the pod's Secret. Keycloak finds a federated client by its
        # ServiceAccount, so each ServiceAccount may be bound once.
        release = next(r for r in self.workloads["velotime"] if r["kind"] == "HelmRelease")
        values = release["spec"]["values"]
        namespace = release["spec"]["targetNamespace"]
        prefix = release["spec"]["releaseName"]

        def env(cronjob, name):
            job = next(r for r in self.workloads["keycloak-admin-bootstrap"]
                       if r["kind"] == "CronJob" and r["metadata"]["name"] == cronjob)
            container = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
            return json.loads(next((e["value"] for e in container["env"] if e["name"] == name), "[]"))

        federated = {e["clientId"]: e["serviceAccount"] for e in env("keycloak-azure-federation", "AZURE_FEDERATED_CLIENTS")}
        shared = {e["clientId"]: e["scope"] for e in env("keycloak-azure-federation", "AZURE_SHARED_CLIENTS")}
        service = {e["clientId"]: e["serviceAccount"]
                   for e in env("keycloak-app-clients", "VELOTIME_SERVICE_CLIENT_ACCOUNTS")}
        bindings = list(federated.values()) + list(service.values())
        self.assertEqual(len(bindings), len(set(bindings)))
        clients = {r["metadata"]["name"]: r for r in self.workloads["keycloak-clients"] if r["kind"] == "KeycloakOIDCClient"}
        secrets = {r["metadata"]["name"]: r for r in self.workloads["velotime-secrets"] if r["kind"] == "ExternalSecret"}
        tfvars = (ROOT / f"terraform/environments/{self.ENVIRONMENT}.tfvars").read_text()

        hosts = {name: (f"{prefix}-{name}", name) for name, value in values.items()
                 if isinstance(value, dict) and name != "messageBusTopology"}
        hosts["messageBusTopology"] = (f"{prefix}-messagebus-topology", "velotime-messagebus-management")
        wired = 0
        for name, (account, secret) in hosts.items():
            azure = values.get(name, {}).get("azureIdentity", {})
            keycloak = values.get(name, {}).get("keycloakIdentity", {})
            account = f"{namespace}:{account}"
            with self.subTest(host=name):
                if keycloak.get("enabled"):
                    wired += 1
                    self.assertIn(account, service.values())
                    client = next(c for c, a in service.items() if a == account)
                    if client == "velotime.mcp.server":
                        # No CR: the app-clients job creates the MCP token exchange client (mcp_clients.py) when it
                        # knows the MCP server's URL, and the binding moves it to federated-jwt.
                        job = next(r for r in self.workloads["keycloak-admin-bootstrap"]
                                   if r["kind"] == "CronJob" and r["metadata"]["name"] == "keycloak-app-clients")
                        variables = {e["name"]: e.get("value") for e in
                                     job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"]}
                        self.assertEqual(values[name]["oauth"]["resource"], variables.get("VELOTIME_MCP_RESOURCES"))
                        continue
                    self.assertEqual(clients[client]["spec"]["client"]["auth"]["method"], "federated-jwt")
                if not azure.get("enabled"):
                    continue
                wired += 1
                self.assertEqual(azure["serviceBusNamespace"], f"velotime-{self.ENVIRONMENT}.servicebus.windows.net")
                client = azure["keycloakClientId"]
                if azure.get("keycloakScope"):
                    self.assertEqual(shared.get(client), azure["keycloakScope"])
                    self.assertEqual(service.get(client), account)
                    self.assertEqual(keycloak.get("scope"), "velotime")
                    subject = azure["keycloakScope"]
                else:
                    self.assertEqual(federated.get(client), account)
                    subject = client
                self.assertIn(f'subject          = "{subject}"', tfvars)
                template = secrets[secret]["spec"]["target"]["template"]["data"]
                self.assertEqual(template.get("AzureIdentity__ClientId"), "{{ .AzureIdentity__ClientId }}")
                self.assertEqual(template.get("AzureIdentity__TenantId"), "{{ .AzureIdentity__TenantId }}")
        self.assertTrue(wired)

    def test_service_accounts_hold_their_realm_roles(self):
        # VeloTimer maps these realm roles to platform permissions (AccessRealmRoles.ServicePermissions); a service
        # account without its role gets 403 from the APIs it calls.
        realm = yaml.safe_load(
            (ROOT / "applications/keycloak-realm/keycloakrealmimport.yaml").read_text(),
        )
        roles = {role["name"] for role in realm["spec"]["realm"]["roles"]["realm"]}
        clients = {
            resource["metadata"]["name"]: resource
            for resource in self.workloads["keycloak-clients"] if resource["kind"] == "KeycloakOIDCClient"
        }
        expected = {
            "velotime.statistics.processor": "statistics-processor",
            "velotime.export.api": "export-api",
        }
        for client, role in expected.items():
            with self.subTest(client=client):
                self.assertIn(role, roles)
                self.assertIn(role, clients[client]["spec"]["client"]["serviceAccountRoles"])

    def test_webui_has_cache_but_no_messagebus_and_no_notifications_topic(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        secret_name = release["spec"]["values"]["webui"]["existingSecret"]
        secret = next(
            resource for resource in self.workloads["velotime-secrets"]
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == secret_name
        )
        data = secret["spec"]["target"]["template"]["data"]
        self.assertNotIn("ConnectionStrings__MessageBus", data)
        self.assertIn("ConnectionStrings__cache", data)
        self.assertNotIn(
            "ConnectionStrings__MessageBus",
            [entry["secretKey"] for entry in secret["spec"]["data"]],
        )
        values = release["spec"]["values"]
        self.assertEqual(values["global"]["oidcAudience"], f"https://{self.WEBUI_HOST}")
        self.assertEqual(values["global"]["oidcAuthority"], f"https://{self.AUTH_HOST}/")
        # A cluster without a topology override uses the chart's own topology.
        self.assertNotIn(
            "velotime-notifications",
            [topic["name"] for topic in values.get("messageBusTopology", {}).get("topics", [])],
        )

    def test_development_agent_topology_matches_chart_control_plane(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        topics = {
            topic["name"]: topic
            for topic in release["spec"]["values"]["messageBusTopology"]["topics"]
        }
        agent = {sub["name"]: sub for sub in topics["velotime-agent"]["subscriptions"]}
        self.assertEqual(set(agent), {"timing", "timing-replay", "infrastructure"})
        self.assertEqual(
            [rule["name"] for rule in agent["infrastructure"]["rules"]],
            [
                "InstallationLayoutEvent", "LoopStatusV1",
                "AgentCapabilitiesV1", "PassingReplayStatusV1",
            ],
        )
        # Agents provision their own per-agent subscriptions on the control topic.
        self.assertEqual(topics["velotime-agent-control"]["subscriptions"], [])

    def test_development_live_processors_take_replayed_passings(self):
        release = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HelmRelease"
        )
        values = release["spec"]["values"]
        topics = {
            topic["name"]: {sub["name"]: sub for sub in topic["subscriptions"]}
            for topic in values["messageBusTopology"]["topics"]
        }
        live = {
            ("velotime-agent", "timing"): "PassingObservedV1",
            ("velotime-timing", "statistics"): "PassingRecordedV1",
        }
        for (topic, name), rule in live.items():
            with self.subTest(topic=topic):
                subscription = topics[topic][name]
                self.assertTrue(subscription["requiresSession"])
                self.assertIn({"name": rule, "sqlFilter": f"MessageName = '{rule}'"}, subscription["rules"])
                self.assertFalse(any(sub.endswith("-replay") for sub in topics[topic]))
        for processor in ("module-timing-processor", "module-statistics-processor"):
            with self.subTest(processor=processor):
                self.assertEqual(values[processor]["replay"], {"enabled": False})

    def test_development_installs_charts_from_the_develop_branch(self):
        # The base pins the published charts (production); development overrides them with VeloTimer's develop branch.
        source = next(
            resource for resource in self.workloads["velotime-namespace"]
            if resource["kind"] == "GitRepository" and resource["metadata"]["name"] == "velotime"
        )
        self.assertEqual(source["spec"]["ref"], {"branch": "develop"})
        for component in ("velotime",):
            with self.subTest(component=component):
                self.assertFalse([
                    resource for resource in self.workloads[component] if resource["kind"] == "OCIRepository"
                ])
                release = next(
                    resource for resource in self.workloads[component] if resource["kind"] == "HelmRelease"
                )
                self.assertNotIn("chartRef", release["spec"])
                self.assertEqual(release["spec"]["chart"]["spec"]["chart"], f"./charts/{component}")
                self.assertEqual(release["spec"]["chart"]["spec"]["sourceRef"], {
                    "kind": "GitRepository", "name": "velotime", "namespace": "flux-system",
                })

    def test_development_runs_no_metrics_server_or_standalone_collectors(self):
        self.assertNotIn("metrics-server", self.components)
        self.assertIn(
            "metrics-server/flux-kustomization.yaml", (ROOT / "infrastructure/kustomization.yaml").read_text(),
        )
        for name in ("database-opentelemetry-collector", "node-telemetry-collector", "cluster-telemetry-collector"):
            with self.subTest(collector=name):
                self.assertNotIn(name, self.gates)
                self.assertFalse((ROOT / self.CLUSTER / name).exists())

    def test_development_runs_no_replay_nodes(self):
        self.assertNotIn("replay-nodes", self.gates)
        self.assertNotIn("replay-nodes", self.components)
        self.assertFalse((ROOT / self.CLUSTER / "replay-nodes").exists())
        release = next(resource for resource in self.workloads["velotime"] if resource["kind"] == "HelmRelease")
        self.assertNotIn("postRenderers", release["spec"])

    def test_development_runs_no_keda(self):
        self.assertNotIn("keda", self.components)
        self.assertIn("keda/flux-kustomization.yaml", (ROOT / "infrastructure/kustomization.yaml").read_text())

    def test_reloader_rolls_annotated_workloads_in_every_cluster(self):
        # Pods pick up refreshed ExternalSecrets (connection strings, keys) without a manual restart.
        self.assertEqual(self.components["reloader"][0], "infrastructure")
        self.assertNotIn("patches", self.components["reloader"][1]["spec"])
        release = next(
            resource for resource in self.workloads["reloader"] if resource["kind"] == "HelmRelease"
        )
        values = release["spec"]["values"]["reloader"]
        # Infrastructure reconciles before the velotime namespace exists.
        self.assertTrue(values["watchGlobally"])
        self.assertEqual(values["reloadStrategy"], "annotations")
        self.assertIn("requests", values["deployment"]["resources"])

    def test_keycloak_database_secrets_are_owned_by_grant(self):
        for name in ("keycloak-db-secret", "keycloak-db-admin-secret"):
            owners = [
                component
                for component, resources in self.workloads.items()
                for resource in resources
                if resource["kind"] == "ExternalSecret"
                and resource["metadata"]["namespace"] == "keycloak"
                and resource["spec"]["target"]["name"] == name
            ]
            with self.subTest(secret=name):
                self.assertEqual(owners, ["keycloak-db-grant"])

    def test_keycloak_and_velotime_database_connections_require_ssl(self):
        keycloak = next(
            resource for resource in self.workloads["keycloak"]
            if resource["kind"] == "Keycloak"
        )
        keycloak_options = {
            option["name"]: option
            for option in keycloak["spec"]["additionalOptions"]
        }
        self.assertEqual(
            keycloak_options["db-url-properties"]["value"], "?sslmode=require&prepareThreshold=0",
        )

        database_templates = []
        for component in ("velotime-bootstrap-secrets", "velotime-secrets"):
            if component not in self.workloads:
                continue
            database_templates.extend(
                resource["spec"]["target"]["template"]["data"]
                for resource in self.workloads[component]
                if resource["kind"] == "ExternalSecret"
                and (
                    "VELOTIMEDB_URI"
                    in resource["spec"]["target"]["template"].get("data", {})
                    or "ConnectionStrings__velotimedb"
                    in resource["spec"]["target"]["template"].get("data", {})
                )
            )
        self.assertTrue(database_templates)
        for data in database_templates:
            with self.subTest(data=data):
                if "VELOTIMEDB_URI" in data:
                    self.assertTrue(data["VELOTIMEDB_URI"].endswith("?sslmode=require"))
                if "ConnectionStrings__velotimedb" in data:
                    self.assertIn("SSL Mode=Require", data["ConnectionStrings__velotimedb"])

    def test_development_keycloak_tracing_and_metrics_preserve_base_configuration(self):
        keycloak = next(
            resource for resource in self.workloads["keycloak"]
            if resource["kind"] == "Keycloak"
        )
        base_resources = build(ROOT / "services/keycloak")
        base = next(resource for resource in base_resources if resource["kind"] == "Keycloak")
        self.assertNotIn("tracing", base["spec"])
        self.assertEqual(keycloak["spec"]["tracing"], {
            "enabled": True,
            "endpoint": "http://telemetry-collector.velotime-instrumentation.svc.cluster.local:4317",
            "samplerType": "traceidratio",
            "samplerRatio": 1.0,
        })
        self.assertEqual(
            keycloak["spec"]["additionalOptions"],
            base["spec"]["additionalOptions"] + [{"name": "metrics-enabled", "value": "true"}],
        )
        route = next(
            resource for resource in self.workloads["keycloak"]
            if resource["kind"] == "HTTPRoute"
        )
        base_route = next(resource for resource in base_resources if resource["kind"] == "HTTPRoute")
        self.assertEqual(route["spec"]["rules"], base_route["spec"]["rules"])

    def test_development_gateway_scrapes_keycloak_and_labels_otlp_pipelines(self):
        collector = next(
            resource for resource in self.workloads["opentelemetry-collector"]
            if resource["kind"] == "OpenTelemetryCollector"
        )
        config = collector["spec"]["config"]
        self.assertEqual(config["receivers"]["prometheus"]["config"]["scrape_configs"], [{
            "job_name": "keycloak",
            "scrape_interval": "30s",
            "metrics_path": "/metrics",
            "dns_sd_configs": [{
                "names": ["keycloak-discovery.keycloak.svc.cluster.local"],
                "type": "A",
                "port": 9000,
            }],
        }])
        base = next(
            resource for resource in build(ROOT / "services/opentelemetry-collector")
            if resource["kind"] == "OpenTelemetryCollector"
        )["spec"]["config"]
        self.assertEqual(config["receivers"]["otlp"], base["receivers"]["otlp"])
        for signal in ("logs", "traces"):
            self.assertEqual(config["service"]["pipelines"][signal], {
                **base["service"]["pipelines"][signal],
                "processors": ["resource/environment"],
            })
        self.assertEqual(config["service"]["pipelines"]["metrics"], {
            **base["service"]["pipelines"]["metrics"],
            "receivers": ["otlp", "prometheus"],
            "processors": ["resource/environment"],
        })
        self.assertEqual(config["exporters"]["otlp"]["tls"], base["exporters"]["otlp"]["tls"])

    def test_keycloak_grant_secret_keys_are_available_in_its_component(self):
        resources = self.workloads["keycloak-db-grant"]
        secrets = {
            (resource["metadata"]["namespace"], resource["spec"]["target"]["name"]):
                resource["spec"]["target"]["template"]["data"]
            for resource in resources if resource["kind"] == "ExternalSecret"
        }
        jobs = [resource for resource in resources if resource["kind"] == "Job"]
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        references = [
            variable["valueFrom"]["secretKeyRef"]
            for container in job["spec"]["template"]["spec"]["containers"]
            for variable in container["env"]
            if "secretKeyRef" in variable.get("valueFrom", {})
        ]
        self.assertTrue(references)
        for reference in references:
            target = (job["metadata"]["namespace"], reference["name"])
            with self.subTest(secret=target, key=reference["key"]):
                self.assertIn(target, secrets)
                self.assertIn(reference["key"], secrets[target])

    def test_velotime_grant_uses_separate_admin_port_secret(self):
        resources = self.workloads["velotime-db-grant"]
        port_secret = next(
            resource for resource in resources
            if resource["kind"] == "ExternalSecret"
            and resource["spec"]["target"]["name"] == "velotime-db-admin-port-secret"
        )
        self.assertEqual(
            port_secret["spec"]["target"]["template"]["data"],
            {"port": "{{ .port }}"},
        )
        self.assertIn({
            "secretKey": "port",
            "remoteRef": {"key": "velotime-database-admin-port"},
        }, port_secret["spec"]["data"])

        job = next(resource for resource in resources if resource["kind"] == "Job")
        pgport = next(
            variable for variable in job["spec"]["template"]["spec"]["containers"][0]["env"]
            if variable["name"] == "PGPORT"
        )
        self.assertEqual(
            pgport["valueFrom"]["secretKeyRef"],
            {"name": "velotime-db-admin-port-secret", "key": "port"},
        )

    def test_keycloak_waits_for_grant_completion_and_bootstrap_secret(self):
        self.assertTrue(self.components["keycloak-db-grant"][1]["spec"]["wait"])
        dependencies = self.components["keycloak"][1]["spec"]["dependsOn"]
        self.assertIn({"name": "keycloak-db-grant"}, dependencies)
        self.assertIn({"name": "keycloak-bootstrap-secrets"}, dependencies)

    def test_collector_checks_generated_deployment(self):
        spec = self.components["opentelemetry-collector"][1]["spec"]
        self.assertFalse(spec.get("wait", False))
        self.assertEqual(spec["healthChecks"], [{
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "name": "telemetry-collector",
            "namespace": "velotime-instrumentation",
        }])

    def test_load_balancer_drops_frozen_nodes_quickly(self):
        # Frozen-node routing (2026-12-10): externalTrafficPolicy Local gives the gateway Service a healthCheckNodePort,
        # and the UpCloud CCM health-checks it over HTTP only while health_check_type and health_check_url stay unset.
        cilium = next(r for r in self.workloads["cilium"] if r["kind"] == "HelmRelease")
        self.assertEqual("Local", cilium["spec"]["values"]["gatewayAPI"]["externalTrafficPolicy"])
        self.assertTrue(cilium["spec"]["values"]["gatewayAPI"]["enabled"])
        gateway = next(r for r in self.workloads["gateway"] if r["kind"] == "Gateway")
        config = json.loads(
            gateway["spec"]["infrastructure"]["annotations"]["service.beta.kubernetes.io/upcloud-load-balancer-config"]
        )
        listeners = [listener["name"] for listener in gateway["spec"]["listeners"]]
        self.assertEqual(listeners, [backend["name"] for backend in config["backends"]])
        for backend in config["backends"]:
            with self.subTest(backend=backend["name"]):
                properties = backend["properties"]
                self.assertNotIn("health_check_type", properties)
                self.assertNotIn("health_check_url", properties)
                self.assertEqual((3, 2, 2), (properties["health_check_interval"], properties["health_check_fall"],
                                             properties["health_check_rise"]))
                self.assertEqual((10, 3600), (properties["timeout_server"], properties["timeout_tunnel"]))

    def test_load_balancer_and_gateway_agree_on_proxy_protocol(self):
        # The gateway accepts either only connections with a PROXY header or only connections without one, so a
        # mismatch takes every site down. The per-address stream limit needs visitors' own addresses.
        cilium = next(r for r in self.workloads["cilium"] if r["kind"] == "HelmRelease")["spec"]["values"]
        expected = cilium["gatewayAPI"].get("enableProxyProtocol", False)
        gateway = next(r for r in self.workloads["gateway"] if r["kind"] == "Gateway")
        config = json.loads(
            gateway["spec"]["infrastructure"]["annotations"]["service.beta.kubernetes.io/upcloud-load-balancer-config"]
        )
        for backend in config["backends"]:
            with self.subTest(backend=backend["name"]):
                self.assertEqual("v2" if expected else None, backend["properties"].get("outbound_proxy_protocol"))
        # cilium-operator reads the setting only when it starts.
        if expected:
            self.assertTrue(cilium["operator"]["rollOutPods"])
        velotime = next(
            r for r in self.workloads["velotime"]
            if r["kind"] == "HelmRelease" and r["metadata"]["name"] == "velotime"
        )
        for chart, limit in (("module-statistics-api", "maxFacilityStreamsPerAddress"), ("webui", "maxStreamsPerAddress")):
            with self.subTest(chart=chart):
                self.assertEqual(expected, limit in velotime["spec"]["values"][chart].get("live", {}))

    def test_plain_http_is_redirected_and_application_routes_attach_to_https_only(self):
        route = next(
            r for r in self.workloads["gateway"]
            if r["kind"] == "HTTPRoute" and r["metadata"]["name"] == "https-redirect"
        )
        self.assertNotIn("hostnames", route["spec"])
        self.assertEqual(
            route["spec"]["parentRefs"],
            [{"name": "gateway", "namespace": "gateway-system", "sectionName": "port-80"}],
        )
        self.assertEqual(route["spec"]["rules"], [{"filters": [
            {"type": "RequestRedirect", "requestRedirect": {"scheme": "https", "statusCode": 301}},
        ]}])
        gateway = next(r for r in self.workloads["gateway"] if r["kind"] == "Gateway")
        self.assertEqual(
            {"port-80": "HTTP", "port-443": "HTTPS"},
            {listener["name"]: listener["protocol"] for listener in gateway["spec"]["listeners"]},
        )

        # A route with a hostname on port-80 would win over the redirect and serve plain HTTP.
        parent_refs = {}
        for component, resources in self.workloads.items():
            for resource in resources:
                name = resource["metadata"]["name"]
                if resource["kind"] == "HTTPRoute" and name not in ("https-redirect", "www-redirect"):
                    parent_refs[name] = resource["spec"]["parentRefs"]
                elif component == "velotime" and resource["kind"] == "HelmRelease":
                    for chart, values in resource["spec"]["values"].items():
                        if isinstance(values, dict) and "parentRefs" in values.get("httpRoute", {}):
                            parent_refs[chart] = values["httpRoute"]["parentRefs"]
        self.assertLessEqual({"keycloak", "webui", "mcp", "module-timing-api", "module-statistics-api"}, set(parent_refs))
        for name, refs in parent_refs.items():
            with self.subTest(route=name):
                self.assertEqual(
                    refs, [{"name": "gateway", "namespace": "gateway-system", "sectionName": "port-443"}],
                )

        # HTTP-01 challenges still arrive on port-80.
        issuer = next(r for r in self.workloads["cert-manager-issuer"] if r["kind"] == "ClusterIssuer")
        solvers = [s["http01"] for s in issuer["spec"]["acme"]["solvers"] if "http01" in s]
        self.assertTrue(solvers)
        for solver in solvers:
            for ref in solver["gatewayHTTPRoute"]["parentRefs"]:
                self.assertEqual(ref.get("sectionName", "port-80"), "port-80")

    def test_gateway_checks_current_accepted_and_programmed_conditions(self):
        checks = self.components["gateway"][1]["spec"]["healthCheckExprs"]
        gateway_check = next(check for check in checks if check["kind"] == "Gateway")
        environment = celpy.Environment()
        program = environment.program(environment.compile(gateway_check["current"]))
        for generation in (1, 2):
            for accepted in ("True", "False", "Unknown"):
                for programmed in ("True", "False", "Unknown"):
                    resource = {
                        "metadata": {"generation": 2},
                        "status": {"conditions": [
                            {
                                "type": "Accepted", "status": accepted,
                                "observedGeneration": generation,
                            },
                            {
                                "type": "Programmed", "status": programmed,
                                "observedGeneration": generation,
                            },
                        ]},
                    }
                    with self.subTest(
                        generation=generation, accepted=accepted, programmed=programmed,
                    ):
                        self.assertEqual(
                            bool(program.evaluate(dict(json_to_cel(resource)))),
                            generation == 2 and accepted == programmed == "True",
                        )

    def test_every_component_source_exists_in_its_layer(self):
        for layer, resources in self.layers.items():
            sources = {
                identity(resource)
                for resource in resources if resource["kind"] == "GitRepository"
            }
            sources.update(
                identity(resource)
                for name, workload in self.workloads.items()
                if self.components[name][0] == layer
                for resource in workload if resource["kind"] == "GitRepository"
            )
            for name, (owner, resource) in self.components.items():
                if owner != layer:
                    continue
                source = resource["spec"]["sourceRef"]
                if source["kind"] == "ExternalArtifact":
                    # The velotime component has its own artifact, so a chart upgrade reconciles nothing else.
                    self.assertEqual(source["name"], "velotime" if name == "velotime" else layer)
                    continue
                with self.subTest(component=name):
                    self.assertIn((
                        "source.toolkit.fluxcd.io/v1", "GitRepository",
                        source.get("namespace", resource["metadata"]["namespace"]),
                        source["name"],
                    ), sources)

    def test_shared_bases_have_no_development_settings_and_all_build(self):
        for layer in LAYERS:
            for path in (ROOT / layer).rglob("*.yaml"):
                with self.subTest(path=path):
                    self.assertNotIn("development", path.read_text())
            for path in (ROOT / layer).rglob("kustomization.yaml"):
                with self.subTest(path=path.parent):
                    build(path.parent)

    def test_telemetry_is_labelled_with_cluster_environment(self):
        collector = next(
            resource for resource in self.workloads["opentelemetry-collector"]
            if resource["kind"] == "OpenTelemetryCollector"
        )
        config = collector["spec"]["config"]
        self.assertEqual(config["processors"]["resource/environment"]["attributes"], [{
            "key": "deployment.environment.name", "value": self.ENVIRONMENT, "action": "upsert",
        }])
        for name, pipeline in config["service"]["pipelines"].items():
            with self.subTest(pipeline=name):
                self.assertEqual(pipeline["processors"], ["resource/environment"])
                self.assertEqual(pipeline["exporters"], ["otlp"])
                self.assertIn("otlp", pipeline["receivers"])


class StandaloneCollectorTests:
    """Checks for the standalone database, node and cluster telemetry collectors, which only production runs."""

    def test_database_collector_is_standalone_and_has_no_dependants(self):
        name = "database-opentelemetry-collector"
        kustomizations = list(self.gates.values()) + [
            resource for _, resource in self.components.values()
        ]
        for resource in kustomizations:
            with self.subTest(kustomization=resource["metadata"]["name"]):
                self.assertNotIn(
                    name,
                    [dependency["name"] for dependency in resource["spec"].get("dependsOn", [])],
                )
        services = self.gates["services"]["spec"]
        self.assertTrue(services["wait"])
        self.assertNotIn(name, self.components)
        spec = self.gates[name]["spec"]
        self.assertEqual(spec["dependsOn"], [{"name": "services"}])
        self.assertEqual(spec["path"], f"./{self.CLUSTER}/database-opentelemetry-collector")
        self.assertEqual(spec["sourceRef"], {"kind": "ExternalArtifact", "name": name})
        self.assertEqual(spec["healthChecks"], [
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "name": "database-telemetry-collector",
                "namespace": "velotime-instrumentation",
            },
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "name": "upcloud-lb-exporter",
                "namespace": "velotime-instrumentation",
            },
        ])

    def test_node_and_cluster_collectors_are_standalone_and_check_generated_workloads(self):
        expected = {
            "node-telemetry-collector": (
                "DaemonSet", "node-telemetry-collector", self.node_resources,
            ),
            "cluster-telemetry-collector": (
                "Deployment", "cluster-telemetry-collector", self.cluster_resources,
            ),
        }
        root_kustomizations = [
            resource for resource in self.root if resource["apiVersion"] == FLUX_API
        ]
        all_kustomizations = root_kustomizations + [
            resource for _, resource in self.components.values()
        ]
        for name, (kind, workload, resources) in expected.items():
            spec = self.gates[name]["spec"]
            with self.subTest(component=name):
                self.assertNotIn("suspend", spec)
                self.assertEqual(spec["dependsOn"], [{"name": "services"}])
                self.assertEqual(
                    spec["path"], f"./{self.CLUSTER}/{name}",
                )
                self.assertEqual(
                    spec["sourceRef"], {"kind": "ExternalArtifact", "name": name},
                )
                self.assertEqual(spec["healthChecks"], [{
                    "apiVersion": "apps/v1",
                    "kind": kind,
                    "name": workload,
                    "namespace": "velotime-instrumentation",
                }])
                self.assertFalse(any(
                    resource["apiVersion"] == FLUX_API
                    for resource in resources
                ))
                for other in all_kustomizations:
                    if other["metadata"]["name"] == name:
                        continue
                    self.assertNotIn(
                        name,
                        [
                            dependency["name"]
                            for dependency in other["spec"].get("dependsOn", [])
                        ],
                    )

    def test_node_collector_collects_node_metrics_only(self):
        collector = next(
            resource for resource in self.node_resources
            if resource["kind"] == "OpenTelemetryCollector"
        )
        config = collector["spec"]["config"]
        self.assertEqual(collector["spec"]["mode"], "daemonset")
        self.assertEqual(collector["spec"]["image"], next(
            resource["spec"]["image"]
            for resource in self.cluster_resources
            if resource["kind"] == "OpenTelemetryCollector"
        ))
        self.assertEqual(collector["spec"]["serviceAccount"], "node-telemetry")
        self.assertEqual(set(config["receivers"]), {"kubeletstats", "hostmetrics"})
        self.assertNotIn("logs", config["service"]["pipelines"])

    def test_node_collector_mounts_host_data_read_only_and_uses_minimal_rbac(self):
        collector = next(
            resource for resource in self.node_resources
            if resource["kind"] == "OpenTelemetryCollector"
        )
        self.assertEqual(collector["spec"]["mode"], "daemonset")
        volumes = {
            volume["name"]: volume["hostPath"]["path"]
            for volume in collector["spec"]["volumes"]
        }
        self.assertEqual(volumes, {"host-root": "/"})
        mounts = {
            mount["name"]: mount
            for mount in collector["spec"]["volumeMounts"]
        }
        self.assertTrue(all(mount["readOnly"] for mount in mounts.values()))
        config = collector["spec"]["config"]
        self.assertEqual(
            config["receivers"]["hostmetrics"]["root_path"],
            "/hostfs",
        )
        cluster_role = next(
            resource for resource in self.node_resources
            if resource["kind"] == "ClusterRole"
        )
        self.assertEqual({
            (resource, tuple(rule["verbs"]))
            for rule in cluster_role["rules"]
            for resource in rule["resources"]
        }, {
            ("nodes", ("get",)),
            ("nodes/stats", ("get",)),
            ("pods", ("get", "list", "watch")),
        })

    def test_node_and_cluster_collectors_use_distinct_read_only_service_accounts(self):
        expected = {
            "node-telemetry": self.node_resources,
            "cluster-telemetry": self.cluster_resources,
        }
        for account, resources in expected.items():
            service_accounts = [
                resource for resource in resources
                if resource["kind"] == "ServiceAccount"
            ]
            roles = [
                resource for resource in resources
                if resource["kind"] == "ClusterRole"
            ]
            bindings = [
                resource for resource in resources
                if resource["kind"] == "ClusterRoleBinding"
            ]
            with self.subTest(service_account=account):
                self.assertEqual(len(service_accounts), 1)
                self.assertEqual(service_accounts[0]["metadata"]["name"], account)
                self.assertEqual(len(roles), 1)
                self.assertEqual(len(bindings), 1)
                self.assertEqual(bindings[0]["roleRef"]["name"], roles[0]["metadata"]["name"])
                self.assertEqual(bindings[0]["subjects"], [{
                    "kind": "ServiceAccount",
                    "name": account,
                    "namespace": "velotime-instrumentation",
                }])
                self.assertEqual(
                    next(
                        resource["spec"]["serviceAccount"]
                        for resource in resources
                        if resource["kind"] == "OpenTelemetryCollector"
                    ),
                    account,
                )
                self.assertTrue(all(
                    set(rule["verbs"]) <= {"get", "list", "watch"}
                    and "*" not in rule["resources"]
                    for rule in roles[0]["rules"]
                ))

    def test_node_and_cluster_collectors_export_metrics_to_existing_gateway(self):
        expected_receivers = {
            "node-telemetry-collector": {
                "metrics": ["kubeletstats", "hostmetrics"],
            },
            "cluster-telemetry-collector": {
                "metrics": ["k8s_cluster"],
            },
        }
        resources_by_name = {
            "node-telemetry-collector": self.node_resources,
            "cluster-telemetry-collector": self.cluster_resources,
        }
        endpoint = (
            "telemetry-collector.velotime-instrumentation.svc.cluster.local:4317"
        )
        for name, resources in resources_by_name.items():
            collector = next(
                resource for resource in resources
                if resource["kind"] == "OpenTelemetryCollector"
            )
            config = collector["spec"]["config"]
            with self.subTest(component=name):
                self.assertEqual(
                    config["exporters"]["otlp"]["endpoint"], endpoint,
                )
                self.assertEqual(
                    config["exporters"]["otlp"]["tls"], {"insecure": True},
                )
                self.assertEqual(
                    set(config["service"]["pipelines"]),
                    set(expected_receivers[name]),
                )
                for signal, receivers in expected_receivers[name].items():
                    self.assertEqual(
                        config["service"]["pipelines"][signal]["receivers"],
                        receivers,
                    )
                self.assertIn("memory_limiter", config["processors"])
                self.assertIn("batch", config["processors"])
                self.assertTrue(
                    config["exporters"]["otlp"]["sending_queue"]["enabled"],
                )
                self.assertTrue(
                    config["exporters"]["otlp"]["retry_on_failure"]["enabled"],
                )

        node_config = next(
            resource for resource in self.node_resources
            if resource["kind"] == "OpenTelemetryCollector"
        )["spec"]["config"]
        self.assertTrue(
            node_config["receivers"]["kubeletstats"]["insecure_skip_verify"],
        )
        cluster = next(
            resource for resource in self.cluster_resources
            if resource["kind"] == "OpenTelemetryCollector"
        )
        self.assertEqual(cluster["spec"]["mode"], "deployment")
        self.assertEqual(cluster["spec"]["replicas"], 1)

    def test_load_balancer_exporter_reads_cluster_load_balancers_with_its_own_token(self):
        resources = {
            (resource["kind"], resource["metadata"]["name"]): resource for resource in self.database_resources
        }
        secret = resources[("ExternalSecret", "upcloud-lb-metrics")]
        self.assertEqual(secret["metadata"]["namespace"], "velotime-instrumentation")
        self.assertEqual({
            entry["secretKey"]: entry["remoteRef"]["key"] for entry in secret["spec"]["data"]
        }, {
            "cluster-id": "upcloud-cluster-id",
            # Its own token: the replay node sizer's token can resize node groups.
            "token": "upcloud-lb-metrics-token",
        })
        deployment = resources[("Deployment", "upcloud-lb-exporter")]
        pod = deployment["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertTrue(pod["securityContext"]["runAsNonRoot"])
        container = pod["containers"][0]
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        env = {entry["name"]: entry for entry in container["env"]}
        self.assertEqual(env["UPCLOUD_TOKEN"]["valueFrom"]["secretKeyRef"],
                         {"name": "upcloud-lb-metrics", "key": "token"})
        self.assertEqual(env["UPCLOUD_CLUSTER_ID"]["valueFrom"]["secretKeyRef"],
                         {"name": "upcloud-lb-metrics", "key": "cluster-id"})
        # The cloud controller labels the load balancers it creates with the cluster UUID; the variable must be
        # declared after UPCLOUD_CLUSTER_ID for Kubernetes to expand it.
        self.assertEqual(env["LOAD_BALANCER_LABEL"]["value"], "ccm_cluster_id=$(UPCLOUD_CLUSTER_ID)")
        names = [entry["name"] for entry in container["env"]]
        self.assertLess(names.index("UPCLOUD_CLUSTER_ID"), names.index("LOAD_BALANCER_LABEL"))
        script = next(
            resource for (kind, name), resource in resources.items()
            if kind == "ConfigMap" and name.startswith("upcloud-lb-exporter-script")
        )
        self.assertIn("upcloud_lb_exporter.py", script["data"])
        self.assertEqual(pod["volumes"][0]["configMap"]["name"], script["metadata"]["name"])
        service = resources[("Service", "upcloud-lb-exporter")]
        self.assertEqual(service["spec"]["selector"], deployment["spec"]["selector"]["matchLabels"])
        self.assertEqual(service["spec"]["ports"][0]["port"], 9101)

    def test_database_collector_scrapes_with_separate_vault_credentials(self):
        resources = self.database_resources
        collectors = {
            resource["metadata"]["name"]: resource
            for resource in resources if resource["kind"] == "OpenTelemetryCollector"
        }
        self.assertEqual(set(collectors), {"database-telemetry"})
        collector = collectors["database-telemetry"]
        secret = next(
            resource for resource in resources
            if resource["kind"] == "ExternalSecret"
            and resource["metadata"]["name"] == "database-metrics"
        )
        self.assertEqual(collector["metadata"]["namespace"], secret["metadata"]["namespace"])
        self.assertEqual(collector["spec"]["envFrom"], [
            {"secretRef": {"name": secret["spec"]["target"]["name"]}},
        ])
        self.assertEqual(secret["spec"]["secretStoreRef"], {
            "kind": "ClusterSecretStore", "name": "azure-keyvault",
        })
        self.assertEqual({
            entry["secretKey"]: entry["remoteRef"]["key"]
            for entry in secret["spec"]["data"]
        }, {
            "DATABASE_HOST": "velotime-database-host",
            "CACHE_HOST": "velotime-cache-host",
            "DATABASE_METRICS_USER": "database-metrics-user",
            "DATABASE_METRICS_PASSWORD": "database-metrics-password",
            "CACHE_METRICS_USER": "cache-metrics-user",
            "CACHE_METRICS_PASSWORD": "cache-metrics-password",
        })
        config = collector["spec"]["config"]
        jobs = config["receivers"]["prometheus"]["config"]["scrape_configs"]
        self.assertEqual(len(jobs), 3)
        for job, component in zip(jobs[:2], ("DATABASE", "CACHE")):
            with self.subTest(component=component):
                self.assertEqual(job["job_name"], f"velotime-{component.lower()}")
                self.assertEqual(job["scheme"], "https")
                # The metrics endpoints present certificates the collector cannot verify.
                self.assertEqual(job["tls_config"], {"insecure_skip_verify": True})
                self.assertEqual(job["metrics_path"], "/metrics")
                self.assertEqual(job["static_configs"], [
                    {"targets": [f"${{env:{component}_HOST}}:9273"]},
                ])
                self.assertEqual(job["basic_auth"], {
                    "username": f"${{env:{component}_METRICS_USER}}",
                    "password": f"${{env:{component}_METRICS_PASSWORD}}",
                })
        load_balancer = jobs[2]
        self.assertEqual(load_balancer["job_name"], "velotime-load-balancer")
        self.assertNotIn("basic_auth", load_balancer)
        self.assertEqual(load_balancer["static_configs"], [
            {"targets": ["upcloud-lb-exporter.velotime-instrumentation.svc.cluster.local:9101"]},
        ])
        self.assertEqual(config["service"]["pipelines"], {
            "metrics": {"receivers": ["prometheus"], "exporters": ["otlp"]},
        })
        self.assertEqual(
            config["exporters"],
            {"otlp": {
                "endpoint": "telemetry-collector.velotime-instrumentation.svc.cluster.local:4317",
                "tls": {"insecure": True},
            }},
        )
        telemetry = next(
            resource for resource in self.workloads["opentelemetry-collector"]
            if resource["kind"] == "OpenTelemetryCollector"
        )
        self.assertEqual(
            telemetry["spec"]["config"]["receivers"]["otlp"]["protocols"]["grpc"]["endpoint"],
            "0.0.0.0:4317",
        )
        self.assertEqual(
            set(telemetry["spec"]["config"]["service"]["pipelines"]),
            {"logs", "metrics", "traces"},
        )


class ProductionFluxLayoutTests(StandaloneCollectorTests, FluxLayoutTests):
    """Runs the shared layout checks against clusters/production, plus its own values.

    The development-only checks below are switched off; their production counterparts follow.
    """

    CLUSTER = "clusters/production"
    ENVIRONMENT = "production"
    WEBUI_HOST = "production.veloti.me"
    WEBUI_MEMORY_REQUEST = "384Mi"
    AUTH_HOST = "auth.veloti.me"
    MESSAGEBUS_SAS = True
    STATISTICS_CLIENT_SECRET = True
    EXPORT_POD_IDENTITY = True
    USER_DIRECTORY_CLIENT_SECRET = True
    STANDALONE_COLLECTORS = (
        "database-opentelemetry-collector", "node-telemetry-collector", "cluster-telemetry-collector",
    )
    STANDALONE_ROOTS = ("replay-nodes",)
    HTTP_SERVICES = (
        "webui", "module-timing-api", "module-facilities-api", "module-statistics-api",
        "module-profiles-api", "module-notifications-api", "module-displays-api", "module-access-api",
        "module-export-api", "module-conditions-api",
    )

    test_bootstrap_runs_as_velotime_hook_after_migrations = None
    test_development_agent_topology_matches_chart_control_plane = None
    test_development_live_processors_take_replayed_passings = None
    test_development_runs_no_keda = None
    test_development_runs_no_replay_nodes = None
    test_development_runs_no_metrics_server_or_standalone_collectors = None
    test_development_installs_charts_from_the_develop_branch = None
    test_development_keycloak_tracing_and_metrics_preserve_base_configuration = None
    test_development_gateway_scrapes_keycloak_and_labels_otlp_pipelines = None
    test_development_webui_keeps_the_development_environment = None

    def release(self, component):
        return next(
            resource for resource in self.workloads[component]
            if resource["kind"] == "HelmRelease"
        )

    def test_production_webui_runs_as_production_behind_the_gateway(self):
        release = self.release("velotime")
        self.assertNotEqual("Development", release["spec"]["values"]["webui"].get("environment", "Production"))
        # From VeloTimer 2.5.0 the chart defaults webui.environment to Production and trusts forwarded headers,
        # so production needs no post-renderer over the WebUI ConfigMap.
        for renderer in release["spec"].get("postRenderers", []):
            for patch in renderer["kustomize"]["patches"]:
                self.assertNotEqual("ConfigMap", patch["target"]["kind"])

    def test_production_files_name_no_development_hosts_or_vault(self):
        for path in (ROOT / self.CLUSTER).rglob("*.yaml"):
            with self.subTest(path=path):
                text = path.read_text()
                self.assertNotIn("development.veloti.me", text)
                self.assertNotIn("velotime-development", text)
                self.assertNotIn("clusters/development", text)

    def test_production_flux_instance_syncs_production_from_main(self):
        instance = yaml.safe_load(
            (ROOT / self.CLUSTER / "flux-system/flux-instance.yaml").read_text(),
        )
        self.assertEqual(instance["spec"]["sync"]["path"], self.CLUSTER)
        self.assertEqual(instance["spec"]["sync"]["ref"], "refs/heads/main")

    def test_production_is_pinned_to_one_release(self):
        # Production installs the published chart from GHCR at a stable release; the chart version
        # is the release version and the chart names that release's images.
        self.assertFalse([
            resource for resource in self.workloads["velotime-namespace"]
            if resource["kind"] == "GitRepository"
        ])
        tags = set()
        for component in ("velotime",):
            with self.subTest(component=component):
                source = next(
                    resource for resource in self.workloads[component]
                    if resource["kind"] == "OCIRepository"
                )
                self.assertEqual(source["apiVersion"], "source.toolkit.fluxcd.io/v1")
                self.assertEqual(source["spec"]["url"], f"oci://ghcr.io/asbjorjo/charts/{component}")
                self.assertEqual(set(source["spec"]["ref"]), {"tag"})
                self.assertRegex(source["spec"]["ref"]["tag"], r"^\d+\.\d+\.\d+$")
                self.assertEqual(source["spec"]["interval"], "1h")
                self.assertEqual(
                    source["spec"]["layerSelector"]["mediaType"],
                    "application/vnd.cncf.helm.chart.content.v1.tar+gzip",
                )
                tags.add(source["spec"]["ref"]["tag"])
                release = self.release(component)
                self.assertNotIn("chart", release["spec"])
                self.assertEqual(release["spec"]["chartRef"], {
                    "kind": "OCIRepository",
                    "name": source["metadata"]["name"],
                    "namespace": source["metadata"]["namespace"],
                })
                self.assertNotIn("tag", release["spec"]["values"]["global"].get("image", {}))
        self.assertEqual(len(tags), 1)

    def test_production_hosts_and_certificate(self):
        certificate = next(
            resource for resource in self.workloads["gateway"] if resource["kind"] == "Certificate"
        )
        self.assertEqual(
            set(certificate["spec"]["dnsNames"]),
            {"production.veloti.me", "veloti.me", "www.veloti.me", "auth.veloti.me", "api.veloti.me", "mcp.veloti.me",
             "skati.me"},
        )
        values = self.release("velotime")["spec"]["values"]
        self.assertEqual(values["webui"]["httpRoute"]["hostnames"], ["veloti.me", self.WEBUI_HOST])
        # skati.me opens the same WebUI on long track skating (VeloTimer docs/multi-sport-plan.md): the chart renders
        # its route from webui.sportHosts, so the overlay no longer carries a hand-made one with the same name.
        self.assertEqual(
            values["webui"]["sportHosts"], [{"sport": "LongTrackSkating", "hostnames": ["skati.me"]}],
        )
        self.assertFalse(
            any(
                resource["kind"] == "HTTPRoute" and resource["metadata"]["name"] == "webui-longtrackskating"
                for resource in self.workloads["velotime"]
            )
        )
        self.assertEqual(
            values["module-statistics-api"]["httpRoute"]["hostnames"], ["api.veloti.me"],
        )
        self.assertFalse(values["module-statistics-api"]["openApi"]["enabled"])
        # The MCP server on its own host, signing in for that URL; the WebUI shows the same address.
        self.assertEqual(values["mcp"]["httpRoute"]["hostnames"], ["mcp.veloti.me"])
        self.assertEqual(values["mcp"]["oauth"]["resource"], "https://mcp.veloti.me/")
        self.assertEqual(values["webui"]["mcpUrl"], "https://mcp.veloti.me/")
        route = next(
            resource for resource in self.workloads["keycloak"] if resource["kind"] == "HTTPRoute"
        )
        self.assertEqual(route["spec"]["hostnames"], [self.AUTH_HOST])
        external_dns = self.release("external-dns")
        self.assertEqual(external_dns["spec"]["values"]["txtOwnerId"], "production")
        self.assertEqual(external_dns["spec"]["values"]["domainFilters"], ["veloti.me"])

    def test_production_external_dns_leaves_the_zone_apexes_to_terraform(self):
        # A zone apex cannot be a CNAME: Terraform owns the veloti.me and skati.me apex A records, so external-dns
        # must skip both even when a route names them, while it keeps publishing veloti.me subdomains.
        args = self.release("external-dns")["spec"]["values"]["extraArgs"]
        include = re.compile(args["regex-domain-filter"])
        exclude = re.compile(args["regex-domain-exclusion"])

        def managed(name):
            return not exclude.search(name) and bool(include.search(name))

        for name in ("production.veloti.me", "auth.veloti.me", "api.veloti.me", "www.veloti.me"):
            self.assertTrue(managed(name), name)
        for name in ("veloti.me", "skati.me", "development.skati.me", "notveloti.me"):
            self.assertFalse(managed(name), name)
        # The exclusion also drops the veloti.me zone, which the Azure provider picks with the same filters, so the
        # zone name filter has to select it.
        self.assertEqual(args["zone-name-filter"], "veloti.me")
        store = next(
            resource for resource in self.workloads["external-secrets-crs"]
            if resource["kind"] == "ClusterSecretStore"
        )
        self.assertEqual(
            store["spec"]["provider"]["azurekv"]["vaultUrl"],
            "https://velotime-production.vault.azure.net",
        )

    def test_production_validates_veloti_me_over_dns01(self):
        # veloti.me was on the certificate ahead of the v1 cut-over, while its record still pointed at v1, so HTTP-01
        # could not reach it and only veloti.me (and www) use DNS-01. Terraform owns the apex record since.
        issuer = next(
            resource for resource in self.workloads["cert-manager-issuer"]
            if resource["kind"] == "ClusterIssuer"
        )
        solvers = issuer["spec"]["acme"]["solvers"]
        self.assertIn("http01", solvers[0])
        self.assertNotIn("selector", solvers[0])
        # skati.me also validates over DNS-01, so its certificate does not wait on the apex record.
        dns01 = [solver for solver in solvers if "dns01" in solver]
        self.assertEqual(
            [(solver["selector"], solver["dns01"]["azureDNS"]["hostedZoneName"]) for solver in dns01],
            [({"dnsNames": ["veloti.me", "www.veloti.me"]}, "veloti.me"), ({"dnsNames": ["skati.me"]}, "skati.me")],
        )
        for solver in dns01:
            azure = solver["dns01"]["azureDNS"]
            self.assertEqual(
                azure["clientSecretSecretRef"], {"name": "cert-manager-azure-dns", "key": "client-secret"},
            )
            for field in ("tenantID", "subscriptionID", "resourceGroupName", "clientID"):
                self.assertRegex(azure[field], r"^\$\{AZURE_DNS_[A-Z_]+\}$")

        gate = self.components["cert-manager-issuer"][1]["spec"]
        self.assertIn({"name": "cert-manager-dns01-secrets"}, gate["dependsOn"])
        self.assertEqual(
            gate["postBuild"]["substituteFrom"],
            [{"kind": "Secret", "name": "cert-manager-azure-dns-vars"}],
        )
        secrets = {
            (resource["metadata"]["namespace"], resource["spec"]["target"]["name"]): {
                entry["secretKey"]: entry["remoteRef"]["key"] for entry in resource["spec"]["data"]
            }
            for resource in self.workloads["cert-manager-dns01-secrets"]
            if resource["kind"] == "ExternalSecret"
        }
        self.assertEqual(
            secrets[("cert-manager", "cert-manager-azure-dns")],
            {"client-secret": "velotime-dns-azure-client-secret"},
        )
        variables = secrets[("flux-system", "cert-manager-azure-dns-vars")]
        for field in ("tenantID", "subscriptionID", "resourceGroupName", "clientID"):
            self.assertIn(azure[field][2:-1], variables)

    def test_external_dns_reads_rotated_terraform_credentials(self):
        (secret,) = [
            resource for resource in self.workloads["external-dns-secrets"] if resource["kind"] == "ExternalSecret"
        ]
        self.assertTrue(all(entry["remoteRef"]["key"].startswith("velotime-dns-azure-") for entry in secret["spec"]["data"]))
        release = next(
            resource for resource in self.workloads["external-dns"] if resource["kind"] == "HelmRelease"
        )
        # external-dns reads azure.json only at startup, so a rotated client secret needs a restart.
        self.assertEqual(release["spec"]["values"]["deploymentAnnotations"], {"reloader.stakater.com/auto": "true"})

    def test_production_redirects_www_to_the_apex(self):
        route = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HTTPRoute" and resource["metadata"]["name"] == "www-redirect"
        )
        self.assertEqual(route["spec"]["hostnames"], ["www.veloti.me"])
        self.assertEqual(
            route["spec"]["parentRefs"], [{"name": "gateway", "namespace": "gateway-system"}],
        )
        # One catch-all rule; no path filter, so the path and query carry over.
        (rule,) = route["spec"]["rules"]
        self.assertNotIn("matches", rule)
        (redirect,) = rule["filters"]
        self.assertEqual(redirect["type"], "RequestRedirect")
        self.assertEqual(
            redirect["requestRedirect"], {"scheme": "https", "hostname": "veloti.me", "statusCode": 301},
        )
        certificate = next(
            resource for resource in self.workloads["gateway"] if resource["kind"] == "Certificate"
        )
        self.assertIn("www.veloti.me", certificate["spec"]["dnsNames"])

    def test_production_redirects_v1_info_screens_to_basic_displays(self):
        route = next(
            resource for resource in self.workloads["velotime"]
            if resource["kind"] == "HTTPRoute"
            and resource["metadata"]["name"] == "legacy-info-screen-redirects"
        )
        # v1 screens ask for veloti.me, served here since the cut-over.
        self.assertEqual(route["spec"]["hostnames"], ["veloti.me", self.WEBUI_HOST])
        self.assertEqual(
            route["spec"]["parentRefs"],
            [{"name": "gateway", "namespace": "gateway-system", "sectionName": "port-443"}],
        )
        targets = {}
        for rule in route["spec"]["rules"]:
            (redirect,) = rule["filters"]
            self.assertEqual(redirect["type"], "RequestRedirect")
            self.assertEqual(redirect["requestRedirect"]["statusCode"], 302)
            path = redirect["requestRedirect"]["path"]
            self.assertEqual(path["type"], "ReplaceFullPath")
            for match in rule["matches"]:
                self.assertEqual(match["path"]["type"], "PathPrefix")
                targets[match["path"]["value"]] = path["replaceFullPath"]
        self.assertEqual(targets["/InfoScreen/Records"], "/d/rekorder/b")
        self.assertEqual(targets["/InfoScreen/LapTimes/sola-arena/200m"], "/d/200/b")
        self.assertEqual(targets["/InfoScreen/Laptimes/sola-arena/Runde"], "/d/runde/b")
        self.assertEqual(targets["/infoscreen/laptimes/sola-arena/200m"], "/d/200/b")
        # v1 also took the track id in place of its slug.
        self.assertEqual(targets["/InfoScreen/LapTimes/1/200m"], "/d/200/b")
        self.assertEqual(targets["/infoscreen/laptimes/1/Runde"], "/d/runde/b")

    def test_production_realm_redirects_and_audience(self):
        realm = next(
            resource for resource in self.workloads["keycloak-realm"]
            if resource["kind"] == "KeycloakRealmImport"
        )["spec"]["realm"]
        webui = next(client for client in realm["clients"] if client["clientId"] == "velotime.webui")
        origin = f"https://{self.WEBUI_HOST}"
        main = "https://veloti.me"
        self.assertEqual(webui["rootUrl"], main)
        skating = "https://skati.me"
        self.assertEqual(
            webui["redirectUris"], [
                f"{main}/signin-oidc", f"{main}/signout-callback-oidc",
                f"{origin}/signin-oidc", f"{origin}/signout-callback-oidc",
                f"{skating}/signin-oidc", f"{skating}/signout-callback-oidc",
            ],
        )
        self.assertEqual(webui["webOrigins"], [main, origin, skating])
        mapper = realm["clientScopes"][0]["protocolMappers"][0]
        self.assertEqual(mapper["config"]["included.custom.audience"], origin)

    def test_production_keycloak_runs_two_instances_with_sampled_tracing(self):
        keycloak = next(
            resource for resource in self.workloads["keycloak"] if resource["kind"] == "Keycloak"
        )
        self.assertEqual(keycloak["spec"]["instances"], 2)
        self.assertEqual(keycloak["spec"]["hostname"]["hostname"], f"https://{self.AUTH_HOST}")
        self.assertEqual(keycloak["spec"]["tracing"]["samplerRatio"], 0.1)
        self.assertIn(
            {"name": "metrics-enabled", "value": "true"}, keycloak["spec"]["additionalOptions"],
        )

    def test_production_http_services_run_two_replicas_at_chart_cpu(self):
        values = self.release("velotime")["spec"]["values"]
        for name in self.HTTP_SERVICES:
            with self.subTest(service=name):
                self.assertEqual(values[name]["replicaCount"], 2)
                self.assertNotIn("cpu", values[name].get("resources", {}).get("requests", {}))
        expected_replay = {
            "module-timing-processor": {"autoscaling": {"enabled": True, "maxReplicas": 3}},
            "module-statistics-processor": {
                "autoscaling": {"enabled": True, "maxReplicas": 3},
                "resources": {"requests": {"cpu": "250m", "memory": "256Mi"}, "limits": {"memory": "512Mi"}},
            },
        }
        for processor, replay in expected_replay.items():
            with self.subTest(processor=processor):
                self.assertNotIn("replicaCount", values[processor])
                self.assertNotIn("messaging", values[processor])
                self.assertEqual(values[processor]["replay"], replay)

    def test_production_services_set_measured_memory(self):
        # Requests near measured use and limits about twice that (2026-12-08), instead of the chart's 256Mi/1Gi.
        values = self.release("velotime")["spec"]["values"]
        expected = {
            "module-access-api": ("192Mi", "512Mi"),
            "module-export-api": ("192Mi", "512Mi"),
            "module-conditions-api": ("192Mi", "512Mi"),
            "module-notifications-api": ("192Mi", "512Mi"),
            "module-profiles-api": ("192Mi", "512Mi"),
            "module-displays-api": ("320Mi", "768Mi"),
            "module-facilities-api": ("320Mi", "768Mi"),
            "module-statistics-api": ("512Mi", "1Gi"),
            "module-timing-api": ("320Mi", "768Mi"),
            "module-timing-processor": ("256Mi", "512Mi"),
            "module-statistics-processor": ("384Mi", "768Mi"),
            "webui": ("384Mi", "1Gi"),
        }
        for name, (request, limit) in expected.items():
            with self.subTest(service=name):
                resources = values[name]["resources"]
                self.assertEqual(resources["requests"]["memory"], request)
                self.assertEqual(resources["limits"]["memory"], limit)

    def test_production_platform_memory_requests(self):
        keycloak = next(
            resource for resource in self.workloads["keycloak"] if resource["kind"] == "Keycloak"
        )
        self.assertEqual(keycloak["spec"]["resources"]["requests"]["memory"], "640Mi")
        self.assertEqual(keycloak["spec"]["resources"]["limits"]["memory"], "1Gi")
        (patch,) = self.components["keycloak-operator"][1]["spec"]["patches"]
        self.assertIn("memory: 320Mi", patch["patch"])
        self.assertIn("cpu: 20m", patch["patch"])
        metrics_server = next(
            resource for resource in self.workloads["metrics-server"] if resource["kind"] == "HelmRelease"
        )
        self.assertEqual(metrics_server["spec"]["values"]["resources"]["requests"]["memory"], "64Mi")
        for collector in self.node_resources + self.cluster_resources:
            if collector["kind"] != "OpenTelemetryCollector":
                continue
            with self.subTest(collector=collector["metadata"]["name"]):
                self.assertEqual(collector["spec"]["resources"]["requests"]["memory"], "64Mi")
                self.assertEqual(collector["spec"]["resources"]["limits"]["memory"], "256Mi")
                self.assertEqual(
                    collector["spec"]["config"]["processors"]["memory_limiter"]["limit_mib"], 192,
                )

    def test_production_release_has_no_seed_data_or_topology_override(self):
        release = self.release("velotime")
        values = release["spec"]["values"]
        self.assertEqual(release["spec"]["timeout"], "30m")
        self.assertEqual(release["spec"]["upgrade"]["remediation"]["retries"], 3)
        self.assertFalse(values["bootstrap"]["enabled"])
        self.assertNotIn("velotime-bootstrap-secrets", self.components)
        self.assertNotIn(
            {"name": "velotime-bootstrap-secrets"}, self.components["velotime"][1]["spec"]["dependsOn"],
        )
        # The chart's topology from the pinned tag; agents provision their own control subscriptions.
        self.assertNotIn("topics", values.get("messageBusTopology", {}))
        self.assertEqual(values["valkey"]["replicaCount"], 0)
        self.assertNotIn("velotime-migration", self.components)

    def test_production_serves_the_metrics_api(self):
        self.assertEqual(self.components["metrics-server"][0], "infrastructure")
        self.assertNotIn("patches", self.components["metrics-server"][1]["spec"])
        release = next(
            resource for resource in self.workloads["metrics-server"] if resource["kind"] == "HelmRelease"
        )
        self.assertEqual(release["spec"]["targetNamespace"], "kube-system")
        # UpCloud kubelet serving certificates have no IP SANs.
        self.assertIn("--kubelet-insecure-tls", release["spec"]["values"]["args"])
        # Highly available: two replicas on different nodes, one kept through drains.
        values = release["spec"]["values"]
        self.assertEqual(values["replicas"], 2)
        self.assertEqual(values["podDisruptionBudget"], {"enabled": True, "minAvailable": 1})
        (term,) = values["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        self.assertEqual(term["topologyKey"], "kubernetes.io/hostname")
        self.assertEqual(
            term["labelSelector"]["matchLabels"],
            {"app.kubernetes.io/name": "metrics-server", "app.kubernetes.io/instance": "metrics-server"},
        )

    def test_production_default_node_group_is_fixed(self):
        cluster = (ROOT / "terraform/cluster/main.tf").read_text()
        default = cluster[cluster.index('resource "upcloud_kubernetes_node_group" "group"'):
                          cluster.index('resource "upcloud_kubernetes_node_group" "replay"')]
        # Nothing autoscales the worker groups (owner, 2026-12-10): Terraform owns their size.
        self.assertIn("for_each = var.node_groups", default)
        self.assertIn("name = each.key", default)
        self.assertNotIn("ignore_changes", default)
        tfvars = (ROOT / "terraform/environments/production.tfvars").read_text()
        self.assertRegex(tfvars, r'main\s*=\s*\{ plan = "STARTER-2xCPU-8GB", count = 3 \}')
        for name, resource in self.gates.items():
            with self.subTest(gate=name):
                self.assertNotIn("cluster-autoscaler", name)
        self.assertFalse((ROOT / self.CLUSTER / "cluster-autoscaler").exists())

    def test_production_replay_node_group_is_tainted_and_sized_from_zero(self):
        cluster = (ROOT / "terraform/cluster/main.tf").read_text()
        replay = cluster[cluster.index('resource "upcloud_kubernetes_node_group" "replay"'):]
        replay = replay[:replay.index("\n}\n")]
        self.assertIn('name    = "replay"', replay)
        self.assertIn("count = var.replay_node_group ? 1 : 0", replay)
        self.assertIn("node_count = 0", replay)
        # The sizer owns the size after creation.
        self.assertRegex(replay, r"ignore_changes\s*=\s*\[node_count\]")
        # A new plan replaces the (stateless, usually empty) group instead of failing an in-place update.
        self.assertRegex(replay, r"replace_triggered_by\s*=\s*\[terraform_data.replay_node_plan\]")
        self.assertRegex(
            (ROOT / "terraform/environments/production.tfvars").read_text(),
            r'(?m)^cluster_replay_node_plan\s*=\s*"STARTER-4xCPU-8GB"$',
        )
        self.assertIn('"velotime.app/node-pool" = "replay"', replay)
        self.assertRegex(replay, r'taint \{\s*effect = "NoSchedule"\s*key    = "velotime.app/node-pool"\s*value  = "replay"')
        tfvars = (ROOT / "terraform/environments/production.tfvars").read_text()
        self.assertRegex(tfvars, r"(?m)^cluster_replay_node_group\s*=\s*true$")
        self.assertNotIn("cluster_replay_node_group", (ROOT / "terraform/environments/development.tfvars").read_text())

    def test_production_gateway_pins_the_terraform_floating_ip(self):
        # The apex A records can't follow a changing load balancer address (owner, 2026-12-15): Terraform owns a
        # floating IP, and the gateway annotation takes it from the vault through gateway-vars, never hard-coded.
        gateway = next(r for r in self.workloads["gateway"] if r["kind"] == "Gateway")
        config = json.loads(
            gateway["spec"]["infrastructure"]["annotations"]["service.beta.kubernetes.io/upcloud-load-balancer-config"]
        )
        self.assertEqual(config["ip_addresses"], [{"network_name": "public-IPv4", "address": "${GATEWAY_IPV4}"}])
        gate = self.components["gateway"][1]["spec"]
        self.assertEqual(gate["postBuild"]["substituteFrom"], [{"kind": "Secret", "name": "gateway-vars"}])
        self.assertEqual(
            [entry["name"] for entry in gate["dependsOn"]], ["gateway-api-crds", "cert-manager-issuer", "gateway-vars"]
        )
        (secret,) = [r for r in self.workloads["gateway-vars"] if r["kind"] == "ExternalSecret"]
        self.assertEqual(
            ("flux-system", "gateway-vars"), (secret["metadata"]["namespace"], secret["spec"]["target"]["name"])
        )
        self.assertEqual(
            {entry["secretKey"]: entry["remoteRef"]["key"] for entry in secret["spec"]["data"]},
            {"GATEWAY_IPV4": "velotime-gateway-ipv4"},
        )
        tfvars = (ROOT / "terraform/environments/production.tfvars").read_text()
        self.assertRegex(tfvars, r"(?m)^gateway_floating_ip\s*=\s*true$")
        self.assertNotRegex(tfvars, r"(?m)^[a-z_]*ipv4\s*=")
        self.assertIn('name         = "velotime-gateway-ipv4"', (ROOT / "terraform/keyvault/main.tf").read_text())

    def test_production_replay_node_sizer(self):
        gate = self.gates["replay-nodes"]["spec"]
        # Standalone: a missing token must not hold back a layer, and nothing depends on it.
        self.assertEqual(gate["dependsOn"], [{"name": "infrastructure"}])
        self.assertTrue(gate["prune"])
        self.assertNotIn("replay-nodes", self.components)
        for name, resource in self.gates.items():
            with self.subTest(dependant=name):
                self.assertNotIn({"name": "replay-nodes"}, resource["spec"].get("dependsOn", []))
        resources = {(resource["kind"], resource["metadata"]["name"]): resource
                     for resource in self.standalone_resources["replay-nodes"]}
        cronjob = resources[("CronJob", "replay-node-sizer")]
        self.assertEqual(cronjob["metadata"]["namespace"], "kube-system")
        self.assertEqual(cronjob["spec"]["concurrencyPolicy"], "Forbid")
        pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "replay-node-sizer")
        (container,) = pod["containers"]
        env = {item["name"]: item for item in container["env"]}
        self.assertEqual(env["NODE_GROUP"]["value"], "replay")
        self.assertEqual(env["MAX_NODES"]["value"], "2")
        self.assertEqual(env["UPCLOUD_CLUSTER_ID"]["valueFrom"]["secretKeyRef"],
                         {"name": "upcloud-replay-node-sizer", "key": "cluster-id"})
        self.assertEqual(env["UPCLOUD_TOKEN"]["valueFrom"]["secretKeyRef"],
                         {"name": "upcloud-replay-node-sizer", "key": "token"})
        script = resources[("ConfigMap", "replay-node-sizer-script")]
        self.assertEqual(script["metadata"]["namespace"], "kube-system")
        self.assertIn("size-replay-nodes.sh", script["data"])
        (volume,) = [v for v in pod["volumes"] if "configMap" in v]
        self.assertEqual(volume["configMap"]["name"], "replay-node-sizer-script")
        secret = resources[("ExternalSecret", "upcloud-replay-node-sizer")]
        self.assertEqual(secret["metadata"]["namespace"], "kube-system")
        self.assertEqual(
            {item["secretKey"]: item["remoteRef"]["key"] for item in secret["spec"]["data"]},
            {"cluster-id": "upcloud-cluster-id", "token": "upcloud-autoscaler-token"},
        )
        pods_role = resources[("Role", "replay-node-sizer-pods")]
        self.assertEqual(pods_role["metadata"]["namespace"], "velotime")

    def test_production_replay_lanes_run_on_replay_nodes(self):
        (renderer,) = self.release("velotime")["spec"]["postRenderers"]
        (patch,) = renderer["kustomize"]["patches"]
        self.assertEqual(patch["target"], {
            "kind": "Deployment", "name": "velotime-module-(timing|statistics)-processor-replay",
        })
        ops = {op["path"]: op["value"] for op in yaml.safe_load(patch["patch"])}
        selector = {"velotime.app/node-pool": "replay"}
        # The label is what the sizer counts; the selector and toleration put the pods on the tainted group.
        self.assertEqual(ops["/spec/template/metadata/labels/velotime.app~1node-pool"], "replay")
        self.assertEqual(ops["/spec/template/spec/nodeSelector"], selector)
        self.assertEqual(ops["/spec/template/spec/tolerations"], [
            {"key": "velotime.app/node-pool", "operator": "Equal", "value": "replay", "effect": "NoSchedule"},
        ])
        sizer = next(resource for resource in self.standalone_resources["replay-nodes"]
                     if resource["kind"] == "CronJob")
        self.assertIn('SELECTOR="${SELECTOR:-velotime.app/node-pool=replay}"',
                      (ROOT / self.CLUSTER / "replay-nodes/size-replay-nodes.sh").read_text())
        self.assertEqual(sizer["metadata"]["name"], "replay-node-sizer")
        # Node metrics also cover the replay nodes.
        (collector,) = [r for r in self.node_resources if r["kind"] == "OpenTelemetryCollector"]
        self.assertIn({"key": "velotime.app/node-pool", "operator": "Equal", "value": "replay",
                       "effect": "NoSchedule"}, collector["spec"]["tolerations"])

    def test_production_keda_runs_untrimmed(self):
        self.assertEqual(self.components["keda"][0], "infrastructure")
        self.assertNotIn("patches", self.components["keda"][1]["spec"])
        # Infrastructure reconciles before the velotime namespace exists, so KEDA must not depend on it.
        self.assertNotIn("watchNamespace", self.release("keda")["spec"]["values"])


if __name__ == "__main__":
    unittest.main()
