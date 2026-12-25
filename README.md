# Velotime Infrastructure

## Dependency Updates

[Dependabot](.github/dependabot.yml) checks weekly for GitHub Actions updates,
Terraform/OpenTofu provider and module updates in both deployments and all local
modules, Python test dependencies in `tests/requirements.txt`, and Dev Container
Features in `.devcontainer/devcontainer.json`. Flux HelmRelease chart versions,
Kustomize remote resources, and container images in Kubernetes manifests are not
covered by this configuration and must be maintained separately.

## GitHub Actions

Workflows use GitHub [deployment environments](https://docs.github.com/en/actions/deployment/targeting-different-environments/using-environments-for-deployment):

- Pull requests to `main` or `production` run `tofu -chdir=terraform fmt -check` and `tofu -chdir=flux-bootstrap fmt -check` only.
- Pushes to `main` run the core `terraform/` deployment for development, then production, through the reusable [`tofu-deploy.yml`](.github/workflows/tofu-deploy.yml). After each environment's core deployment succeeds, that environment's `flux-bootstrap/` deployment runs.
- The plan job saves the plan (`tofu plan -out`), shows it in the job summary (a `Plan:` line plus the full plan under a fold), and stores the saved plan and the provider lock file in the environment's state bucket under `velotime-infra/plans/<run id>-<attempt>/`. The apply job fetches them, initialises with that lock file (`-lockfile=readonly`), runs `tofu apply` on exactly that plan, and then removes it. If the state changed after the plan, the apply fails as stale; re-run the whole workflow to plan again. When the plan has no changes, the apply job is skipped. Plans are not stored as workflow artifacts because saved plans can hold secret values and this repository is public.
- The Flux bootstrap job plans with `-out`, shows the plan in its summary, and applies that saved plan in the same job, because the runner's IP is only allowed on the cluster API while the job runs.

Production is gated by required reviewers on the `production` GitHub Environment. Each production job that uses it (plan, apply, and the Flux bootstrap) waits for approval, so read the production plan in the plan job's summary before approving the apply job. Keep Terraform variables and secrets on the `development` and `production` environments.

Each deployment job's GitHub Environment is used as the state bucket name and selects a committed variable file:

- `development`: `terraform/environments/development.tfvars`, `flux-bootstrap/environments/development.tfvars`, and state bucket `development`.
- `production`: `terraform/environments/production.tfvars`, `flux-bootstrap/environments/production.tfvars`, and state bucket `production`.

The core Terraform files define the environment basename, zone, network, and resource plans. The Flux bootstrap files define the environment selected for Flux synchronization and the bootstrap revision. Add matching files in both locations before deploying a new environment.

PostgreSQL uses componentized database plans (UpCloud provider >= 5.46.0): `database_plan_compute`, `database_plan_node_count`, `database_plan_storage_gib`, and `database_plan_backups` replace the legacy `database_plan` input. Development configures `rdb.development.1CPU-1GB`, one node, 10 GiB of storage per node, and the `mini` backup tier. Production configures `rdb.standard.2CPU-8GB`, one node, 100 GiB of storage, and the `regular` backup tier (15-day point-in-time recovery), with three `STARTER-2xCPU-8GB` worker nodes (with one drained for an upgrade, memory requests fill ~61% of the other two; see [Production replay nodes](#production-replay-nodes) for the move from four `CLOUDNATIVE-2xCPU-4GB` nodes). Production's database maintenance window is Monday 23:00 UTC (`database_maintenance_window_dow`/`_time`), which is 00:00 Oslo on Tuesday in winter and 01:00 in summer; development keeps UpCloud's default. `termination_protection` covers the database and cache as well as the Key Vault. Review an environment-specific plan before applying this migration to an existing database.

### Environment Configuration

Configure the following variables in each Terraform GitHub Environment (`development` and `production`):

- `BACKEND_REGION`: The region of the Object Storage bucket (e.g., `europe-1`).
- `BACKEND_ENDPOINT`: The S3-compatible endpoint URL (e.g., `https://spfj4.upcloudobjects.com`).
- `ADMIN_IP_FILTER`: JSON array of allowed IP addresses/CIDRs for admin access, such as `["203.0.113.10/32"]`. Passed as-is to Terraform's `admin_ip_filter` variable, which sets the cluster's `control_plane_ip_filter`. The `flux-bootstrap` workflow separately opens the control-plane API to its own runner's IP for the duration of its run (see [Flux CD Bootstrap](#flux-cd-bootstrap)); it does not modify this variable's persisted value.
- `AZURE_TF_CLIENT_ID`: Client ID of the dedicated Terraform service principal used by the `terraform/keyvault` module (authenticates via GitHub Actions OIDC federated credential, no client secret).
- `AZURE_TENANT_ID`: Azure AD tenant ID for that service principal.
- `AZURE_ESO_OBJECT_ID`: Azure AD object ID (not client ID) of the External Secrets service principal (`AZURE_CLIENT_ID` below), granted read-only access to the Key Vault created by `terraform/keyvault`.

The `flux-bootstrap` workflow additionally accepts `AZURE_CLIENT_ID`, the non-sensitive client ID used by the `external-secrets` `azure-keyvault` `ClusterSecretStore` (see the [shared store](infrastructure/external-secrets-crs/clustersecretstore.yaml) and [development configuration](clusters/development/infrastructure/external-secrets-crs/clustersecretstore-patch.yaml)). When it is unset, `flux-bootstrap` skips creating the `external-secrets-azure-config` authentication Secret in `flux-system`. This service principal needs permission to read secrets from the configured Key Vault.

### Secrets

Configure these secrets (at the environment or repository level):

- `UPCLOUD_TOKEN`: UpCloud API token used by the provider.
- `UPCLOUD_S3_ACCESS_KEY_ID`: UpCloud Object Storage access key ID.
- `UPCLOUD_S3_SECRET_ACCESS_KEY`: UpCloud Object Storage secret access key.
- `CLUSTER_SSH_KEYS`: SSH public keys for cluster access.
- `AZURE_SUBSCRIPTION_ID`: Azure subscription for the `terraform/keyvault` module's resource group and Key Vault.

The `flux-bootstrap` workflow additionally requires:

- `UPCLOUD_TOKEN`, `UPCLOUD_S3_ACCESS_KEY_ID`, `UPCLOUD_S3_SECRET_ACCESS_KEY` (shared with the core deployment above).
- `AZURE_CLIENT_SECRET`: Client secret paired with `AZURE_CLIENT_ID`, used by the External Secrets Operator to authenticate to Azure Key Vault.

For each environment that deploys external-dns, Terraform (`terraform/dns-identity`) writes the DNS service principal's
credentials to the vault referenced by its `azure-keyvault` `ClusterSecretStore`:

- `velotime-dns-azure-tenant-id`, `velotime-dns-azure-subscription-id`: tenant and subscription of the DNS zones.
- `velotime-dns-azure-resource-group`: resource group of the DNS zones; it must match the HelmRelease's `azure-resource-group` argument.
- `velotime-dns-azure-client-id`: client ID of the DNS service principal.
- `velotime-dns-azure-client-secret`: its client secret, written by the DNS Secret Rotation workflow (see [DNS service principal](#dns-service-principal)).

The external-dns service principal needs `Reader` on the resource group and `Contributor` or `DNS Zone Contributor` on the DNS zone. Within the infrastructure layer, `external-dns-secrets` waits for both `external-dns-namespace` and the shared store (`external-secrets-crs`), then its ExternalSecret renders these values into the `external-dns/external-dns-azure-config` Secret's `azure.json` key; Reloader restarts external-dns when a rotated secret syncs. The external-dns Kustomization waits for `external-dns-secrets` before reconciling its HelmRelease; OpenTofu no longer creates the namespace or configuration Secret. The shared store does not depend on external-dns.

#### DNS service principal

`terraform/dns-identity` creates the DNS service principal per environment: the app registration
`velotime-<basename>-dns` with `Reader` on `dns_resource_group_name` and `DNS Zone Contributor` on the veloti.me and
skati.me zones, and writes its tenant, subscription, resource group and client ID to the vault as
`velotime-dns-azure-*`. It stays a client-secret identity on purpose: the infrastructure layer (external-dns,
cert-manager DNS-01, External Secrets) must not depend on Keycloak, and neither external-dns nor cert-manager's Azure DNS
solver accepts a client certificate.

Terraform never holds the password. The [DNS Secret Rotation](.github/workflows/dns-secret-rotation.yml) workflow runs
daily ([scripts/rotate-dns-client-secret.sh](scripts/rotate-dns-client-secret.sh)): when the password named by the
vault secret's `keyId` tag is 30 days old it adds a new one valid for 60 days, writes it to
`velotime-dns-azure-client-secret` as a new version, and removes passwords only once they have expired, so the old one
keeps working until External Secrets syncs the new one. Run it by hand with `force` to rotate now (for example after a
leak; then remove the leaked password in Entra ID), or with `dry_run` to see what it would do.

The workflow runs in its own GitHub environment, `<environment>-dns-rotation`, which has no required reviewers, so
production rotates without the core deployment's approval. That is safe because its identity, the user-assigned
managed identity `velotime-<basename>-dns-rotation`, can do nothing else: its federated credential trusts only that
environment, its only Azure role is `Key Vault Secrets Officer` on the one secret, and its Microsoft Graph permission
`Application.ReadWrite.OwnedBy` covers only applications it owns (the DNS app). It needs no state bucket or UpCloud
credentials.

One-time setup per environment:

1. Before the first apply, grant the deploy identity (`AZURE_TF_CLIENT_ID`) the Microsoft Graph application permission
   `Application.ReadWrite.OwnedBy` with admin consent, so it can create the app registration it then owns. It also
   needs to create role assignments on the DNS resource group.
2. After the apply, grant the rotation identity the same Graph permission (Terraform cannot without the far broader
   `AppRoleAssignment.ReadWrite.All`):

   ```sh
   principal=$(tofu -chdir=terraform output -raw dns_rotation_principal_id)
   graph=$(az ad sp show --id 00000003-0000-0000-c000-000000000000 --query id -o tsv)
   role=$(az ad sp show --id 00000003-0000-0000-c000-000000000000 \
     --query "appRoles[?value=='Application.ReadWrite.OwnedBy'].id" -o tsv)
   az rest --method post --url "https://graph.microsoft.com/v1.0/servicePrincipals/${principal}/appRoleAssignments" \
     --body "{\"principalId\":\"${principal}\",\"resourceId\":\"${graph}\",\"appRoleId\":\"${role}\"}"
   ```

3. Create the GitHub environment `<environment>-dns-rotation` with no reviewers and deployment branches limited to
   `main`, and set its variables `AZURE_CLIENT_ID` (output `dns_rotation_client_id`), `AZURE_TENANT_ID` and
   `DNS_APP_OBJECT_ID` (output `dns_app_object_id`). The workflow skips an environment until these are set.
4. Run the workflow once by hand. Until then `velotime-dns-azure-client-secret` holds the placeholder
   `pending-rotation`.

### State storage bootstrap

[`scripts/bootstrap-state-storage.sh`](scripts/bootstrap-state-storage.sh) sets up the OpenTofu state storage that `BACKEND_ENDPOINT`, `BACKEND_REGION`, `UPCLOUD_S3_ACCESS_KEY_ID`, and `UPCLOUD_S3_SECRET_ACCESS_KEY` point at. It uses `upctl` for the Object Storage service, buckets, users, and access keys, and the UpCloud API for inline user policies, which `upctl` does not cover. It creates or reuses:

- one Managed Object Storage service, `velotime-infra-state` (region `europe-1`, public endpoint), shared by all environments;
- per environment: a bucket named after the environment (the workflows use `bucket=<environment>`), a user `velotime-infra-<environment>`, an inline policy `velotime-infra-<environment>-state` that allows list/read/write/delete on that bucket only, and an access key;
- in the GitHub environment of the same name: variables `BACKEND_ENDPOINT` and `BACKEND_REGION`, and secrets `UPCLOUD_S3_ACCESS_KEY_ID` and `UPCLOUD_S3_SECRET_ACCESS_KEY`.

It needs `UPCLOUD_TOKEN` (an API token allowed to manage Object Storage), `upctl`, `curl`, `jq`, `gh` (signed in with admin access to this repository), and the `aws` CLI. It never creates or edits GitHub environments, so their protection rules stay as they are; create missing environments first. Reruns are safe: existing buckets and users are kept, the inline policy is rewritten, and a user that already has an access key is left alone unless `--rotate-key` is given. `--rotate-key` verifies bucket access with the new key, stores it in GitHub, then deletes the older keys.

Before it writes GitHub settings, the script verifies that the new key can access the bucket, then checks that the bucket holds `velotime-infra/terraform.tfstate` and `velotime-infra/flux-bootstrap.tfstate`. Pointing an environment that has been applied at an empty bucket would make the next plan try to recreate everything. If either check fails, it deletes the new key and changes nothing in GitHub. Pass `--allow-empty-state` only for an environment that has never been applied; it skips the state-file check but still verifies bucket access.

Moving an environment that already has state (development today) is an operational change: hold the `main` deploy workflow while doing it.

1. `UPCLOUD_TOKEN=... scripts/bootstrap-state-storage.sh --skip-github development` creates the service, bucket, user, and policy, and prints a new key once.
2. Copy the state objects from the old bucket to the new one, using the old key for the download and the printed key for the upload:

   ```sh
   AWS_ACCESS_KEY_ID=<old key> AWS_SECRET_ACCESS_KEY=<old secret> \
     aws s3 cp s3://development/velotime-infra/ ./state-backup/ --recursive \
     --endpoint-url https://spfj4.upcloudobjects.com --region europe-1
   AWS_ACCESS_KEY_ID=<new key> AWS_SECRET_ACCESS_KEY=<new secret> \
     aws s3 cp ./state-backup/ s3://development/velotime-infra/ --recursive \
     --endpoint-url <new endpoint> --region europe-1
   ```

3. `UPCLOUD_TOKEN=... scripts/bootstrap-state-storage.sh --rotate-key development` finds the state, writes the GitHub settings with a fresh key, and deletes the printed key.
4. Run the development plan and check that it shows no changes before removing the old bucket. Keep `./state-backup/` out of git and delete it afterwards.

For an environment that has never been applied (production today), run `UPCLOUD_TOKEN=... scripts/bootstrap-state-storage.sh --allow-empty-state production`.

### Development Keycloak telemetry

The [development Keycloak overlay](clusters/development/services/keycloak/)
enables native OpenTelemetry tracing and default server metrics. Keycloak sends
traces over OTLP/gRPC to the existing telemetry gateway, with the
`traceidratio` sampler set to `1.0` (100%). The
[gateway overlay](clusters/development/services/opentelemetry-collector/)
scrapes each Keycloak pod's management `/metrics` endpoint on port 9000 every
30 seconds, using DNS A records from the operator-managed headless
`keycloak-discovery` service. Existing OTLP receivers and logs, metrics, and
traces pipelines continue to forward to the configured monitoring destination.
No management endpoint is added to the public HTTPRoute.

The headless service publishes not-ready pod addresses, so scrapes can fail
temporarily during startup or rollout. Collection uses HTTP and OTLP traffic is
unencrypted on the configured network paths. Traces can include login-event
details, session IDs, and token IDs; assess access and retention before
reconciliation. At 100% sampling, monitor volume and resource usage.

Both Keycloak options are build-time settings and may restart its single
instance; the gateway configuration change can also interrupt existing
telemetry during its rollout. After reconciliation, check Keycloak readiness,
the gateway collector logs for scrape/export errors, the discovery service
endpoints, and `/metrics` on the management interface from inside the cluster.
Generate a safe test request and verify that Keycloak metrics and traces appear
at the monitoring destination. Offline rendering does not verify delivery.
To roll back, revert the development overlay changes and reconcile; allow for
another Keycloak and collector rollout.

### Production database and cache metrics

The production [database collector](clusters/production/database-opentelemetry-collector/)
adds a separate `database-telemetry` OpenTelemetry collector in
`velotime-instrumentation`. Every 30 seconds it scrapes
`https://<database-host>:9273/metrics` and `https://<cache-host>:9273/metrics`,
using the existing `velotime-database-host` and `velotime-cache-host` vault
secrets. Metrics are exported via OTLP to the existing VeloTime telemetry
collector at `telemetry-collector.velotime-instrumentation.svc.cluster.local:4317`,
which forwards them to its configured destination. Its logs, metrics, and traces
pipelines are unchanged.

Before reconciling production, an operator must configure the metrics endpoints
and provision these secrets in the production Azure Key Vault:

- `database-metrics-user` and `database-metrics-password`: database metrics basic auth.
- `cache-metrics-user` and `cache-metrics-password`: cache metrics basic auth.

These four credentials are operator-managed, **not managed by Terraform**, and
must match the endpoints' metrics credentials, not the database/cache login
credentials. The `database-metrics` ExternalSecret reads them through the shared
`azure-keyvault` store into a Kubernetes Secret consumed by the new collector.
Allow the collector's network access to both endpoints on port 9273.
Terraform keeps both endpoints off the public Internet
(`public_access_prometheus = false`); the collector reaches them over the private
network. The metrics credentials themselves are set in the UpCloud console; the
provider and `upctl` have no setting for them.
The scrapes use HTTPS but skip certificate verification
(`insecure_skip_verify`), so the basic-auth credentials are encrypted in transit
but the endpoints' identity is not checked; keep the network path trusted.

The database collector has its own root-level Flux Kustomization outside the
deployment layers. It waits for the services layer (including the existing
telemetry collector) and checks its own generated Deployment.
No Kustomization depends on database telemetry. Missing metrics secrets or a
failed database collector remain visible on its Kustomization without blocking
services or applications.
After rotating credentials or changing hostnames, wait for the ExternalSecret to
refresh (up to one hour), then restart the collector to reload its environment:

```sh
kubectl --context <production-context> -n velotime-instrumentation \
  rollout restart deployment/database-telemetry-collector
```

### Production load balancer metrics

The UpCloud load balancer in front of the production gateway has no metrics endpoint of its own; its numbers come from
the UpCloud API (`GET /1.3/load-balancer/{uuid}/metrics`, running totals per frontend, backend and member). The
[database collector](clusters/production/database-opentelemetry-collector/) directory also runs `upcloud-lb-exporter`
in `velotime-instrumentation`: a standard-library Python script
([upcloud_lb_exporter.py](clusters/production/database-opentelemetry-collector/upcloud_lb_exporter.py)) on the stock
Python image that turns those totals into Prometheus metrics on each scrape (`upcloud_lb_*`; `*_total` counters,
`*_seconds` gauges, `upcloud_lb_member_status{status}` and `upcloud_lb_scrape_success`). The `database-telemetry`
collector scrapes it once a minute as job `velotime-load-balancer` and sends the metrics on with the database and
cache metrics. This adapts UpCloud's
[load balancer metrics guide](https://upcloud.com/docs/guides/monitor-load-balancer-metrics-grafana/), which uses a
cron job writing SQLite, to the OTel pipeline.

The load balancer is created by the UpCloud cloud controller, not Terraform, so its UUID is not known in advance. The
controller labels the load balancers it creates with `ccm_cluster_id=<cluster UUID>`; the exporter lists load
balancers with that label (from the `upcloud-cluster-id` vault secret) on every scrape, so a recreated load balancer
is picked up without changes. `upcloud_lb_load_balancers` shows how many it found.

Before reconciling, an operator must put an UpCloud API token in the production Key Vault as
`upcloud-lb-metrics-token`. Create it for a dedicated sub-account that has API access and access to load balancers
only (not servers, storage or Kubernetes): do not reuse `upcloud-autoscaler-token`, which can resize node groups.
UpCloud API tokens last at most a year; renew it before it expires. The `upcloud-lb-metrics` ExternalSecret reads it,
and the exporter Deployment is a health check of the `database-opentelemetry-collector` Kustomization, so a missing
token shows there without blocking anything else. After rotating the token, wait for the ExternalSecret to refresh
(up to one hour), then restart the exporter:

```sh
kubectl --context <production-context> -n velotime-instrumentation \
  rollout restart deployment/upcloud-lb-exporter
```

### Production node and cluster metrics

Two independent, production-only root Flux Kustomizations add a node Collector
DaemonSet and a single-replica cluster-state Collector Deployment. Each waits for
the services layer, checks its generated workload, and has no dependants. The
existing gateway, its external transport, and the database/cache collector are
unchanged. Development runs none of the standalone database, node, or cluster
collectors.

Both Collectors use the Kubernetes Collector distribution pinned to `0.162.0`
and collect metrics only; neither collects container logs.

- The **node Collector** uses the `kubeletstats` receiver for kubelet
  node/pod/container/volume metrics and the `hostmetrics` receiver for host CPU,
  disk, filesystem, memory, and network metrics. It mounts the host root
  read-only at `/hostfs` and runs as root only to read it; it drops all Linux
  capabilities, disables privilege escalation, and has a read-only root
  filesystem. Its service account may get nodes and `nodes/stats` and get, list,
  and watch pods.
- The **cluster Collector** uses the `k8s_cluster` receiver for cluster-state
  metrics (node conditions, allocatable resources, workload state) and runs as a
  non-root user.

Both send OTLP to the existing `telemetry-collector.velotime-instrumentation`
service, which upserts `deployment.environment.name=production`. Requests and limits
are set per Collector (256 MiB request, 512 MiB limit).

The kubeletstats receiver authenticates with its service-account token but skips
server certificate verification because the kubelet uses a private CA (UpCloud
kubelet certificates also have no IP SANs; metrics-server skips the same check).
TLS without identity verification still permits kubelet impersonation and metric
tampering. The Collector-to-gateway connection uses the existing plaintext OTLP
transport inside the cluster.

After reconciliation, check that the DaemonSet is ready on every node and the
cluster Collector has exactly one ready replica, inspect receiver/exporter error
and dropped-record metrics, and confirm node and cluster metrics arrive at the
monitoring destination. Offline layout tests do not verify delivery.

To roll back, revert or remove the two standalone entries from the production
root Kustomization and let Flux prune their Collector resources and RBAC. Do not
hand-delete Flux-owned resources. The existing gateway and database/cache
collector remain independently managed.

### Production replay nodes

Production has two UpCloud node groups (`terraform/cluster`):

- Worker groups from `cluster_node_groups` (group name → plan and node count), fixed size: nothing autoscales them;
  change a count and apply to resize. Production runs `main` (3 × `STARTER-2xCPU-8GB`); it
  replaced `default` (4 × `CLOUDNATIVE-2xCPU-4GB`) on 2026-12-11. UpCloud can't change a group's plan in place, so a plan change adds a group under a new
  name, drains the old group and then removes its entry. Groups other than `default` label their nodes
  `velotime.app/node-pool=<name>`; `default` keeps its original labels so it isn't replaced. Development runs `main`
  (1 × `STARTER-4xCPU-8GB`); it replaced `default` (2 × `CLOUDNATIVE-1xCPU-4GB`) on 2026-12-11. With one node, every
  development pod restarts when that node is upgraded or replaced, and Cilium runs a single operator replica.

Moving production from `default` to `main`:

1. Apply with both groups in `cluster_node_groups`. `main` comes up next to `default`; nothing moves yet.
2. Cordon the old nodes (the only workers without a `velotime.app/node-pool` label), then drain them one at a time,
   so PodDisruptionBudgets keep one replica of every service serving:

   ```sh
   kubectl cordon -l '!velotime.app/node-pool'
   for node in $(kubectl get nodes -l '!velotime.app/node-pool' -o name); do
     kubectl drain "$node" --ignore-daemonsets --delete-emptydir-data --timeout=10m
   done
   ```

3. Check that only DaemonSet pods are left on them
   (`kubectl get pods -A -o wide --field-selector spec.nodeName=<node>`), then remove `default` from
   `cluster_node_groups` and apply. UpCloud deletes the group and its nodes.
- `replay`: **0 to 2** `STARTER-4xCPU-8GB` nodes, only while replay pods run (one holds all six replay pods). Its nodes carry the label and the
  `NoSchedule` taint `velotime.app/node-pool=replay`, so only pods that select and tolerate it land there: the
  Timing and Statistics replay lanes (`velotime-module-{timing,statistics}-processor-replay`, which KEDA scales from 0
  on replay messages and background recomputes). A Flux post-renderer in
  [the production HelmRelease patch](clusters/production/applications/velotime/helmrelease-patch.yaml) adds the
  label, nodeSelector and toleration, so it works with every pinned chart. The node telemetry collector tolerates the
  taint too. Development has no replay group (`cluster_replay_node_group` is unset).

UpCloud's Cluster Autoscaler fork cannot scale a group to or from zero (it rejects a `--nodes` minimum of 0 and has
no node template for an empty group), so production runs a small sizer instead of it
([replay-nodes](clusters/production/replay-nodes)): a CronJob in `kube-system` that runs
[size-replay-nodes.sh](clusters/production/replay-nodes/size-replay-nodes.sh) once a minute and sets the group's
size through the UpCloud API:

- replay pods (label `velotime.app/node-pool=replay`) exist and the group is empty: **1** node;
- pods are `Unschedulable` while every replay node is Ready: **one more**, up to 2;
- no replay pods for **5 minutes** (after KEDA's own cooldown): **0**.

It never removes one node of two while replays run (UpCloud would choose which node goes), and it does nothing
while the group is changing size. A new node takes a few minutes, so a replay starts that much later. Cost: about
€0.03 an hour per replay node (Starter includes its disk), only while it exists. Changing
`cluster_replay_node_plan` replaces the group: apply it while no replay runs.

The sizer reads `UPCLOUD_CLUSTER_ID` and `UPCLOUD_TOKEN` from the `upcloud-replay-node-sizer` Secret in
`kube-system`, which an ExternalSecret fills from the vault:

- `upcloud-cluster-id`: written by `terraform/keyvault` from the cluster module.
- `upcloud-autoscaler-token`: an UpCloud API token, **set by hand**, because the provider cannot create tokens (named
  for the cluster autoscaler it was first made for). Create it in the UpCloud console (API tokens) for a user that
  can manage Kubernetes clusters, limit it to the cluster's NAT egress IP if you like, and store it with
  `az keyvault secret set --vault-name velotime-production --name upcloud-autoscaler-token --file <file>`.
  Tokens last at most 365 days: set a reminder to rotate it. Each run reads the Secret afresh.

It is a standalone root Flux Kustomization that waits for the infrastructure layer and has no dependants, so a
missing or expired token fails only the sizer's Jobs and never holds back the layers. Without a working sizer the
replay pods stay Pending; scale the group by hand with `upctl kubernetes nodegroup scale` or the console.

Check it with `kubectl -n kube-system logs job/<latest replay-node-sizer job>` (each run logs the group size and the
replay pods it saw), `kubectl get nodes -l velotime.app/node-pool=replay` and
`kubectl -n kube-system get configmap replay-node-sizer-state -o yaml` (the idle clock).

### Azure Key Vault (`terraform/keyvault`)

The VeloTimer message-bus topology Helm hook needs a separate Key Vault secret
named `velotime-messagebus-management` containing a Service Bus connection string
with Manage rights. Do not reuse the runtime `velotime-messagebus` credential.

The Service Bus namespace itself is `terraform/servicebus`: `velotime-<basename>` in the
`velotime-infra-<basename>` resource group, `Standard` tier, region `servicebus_location` (Norway East),
with `prevent_destroy` so a plan that would replace it fails. Topics and subscriptions stay with the chart's
topology Job. In production Terraform also creates the access rules `velotime` (Listen, Send) and
`velotime-management` (Manage) and writes their connection strings to `velotime-messagebus` and
`velotime-messagebus-management`. Development's namespace and both secrets were created by hand:
`servicebus_import_existing = true` imports the namespace (a no-op once it is in state) and
`servicebus_manage_secrets = false` leaves the hand-set secrets alone.
The `velotime-secrets` ExternalSecret syncs it into the
`velotime-messagebus-management` Kubernetes Secret under the
`ConnectionStrings__MessageBusManagement` key, which the chart's topology Job
reads. Provision this credential in each environment's Key Vault before
installing or upgrading the chart.

#### Backing up operator-managed secrets

Some vault secrets exist only in the vault: the `external-dns-azure-*` credentials, the
`*-metrics-user`/`*-metrics-password` pairs, the `keycloak-{google,facebook,strava}-*` social login secrets, production's `upcloud-autoscaler-token` and `upcloud-lb-metrics-token`, and development's hand-set
`velotime-messagebus` strings. `scripts/export-unmanaged-keyvault-secrets.sh` lists each
environment's vault (from its `ClusterSecretStore` patch), drops every name `terraform/keyvault`
writes for that environment (including the `count`-guarded Service Bus secrets, resolved through
`terraform/environments/<env>.tfvars`), and exports the rest with their values as JSON:

```sh
az login
scripts/export-unmanaged-keyvault-secrets.sh --names-only          # names only, both environments
scripts/export-unmanaged-keyvault-secrets.sh -o ~/velotime-vault-backup.json production
```

The export is **plaintext**. The script refuses output paths inside this repository and creates the
file with mode 600; store it encrypted and delete it afterwards. `--list-managed` prints the
Terraform-managed names without Azure access, and `tests/keyvault_export_test.py` checks the parser.

#### Archiving the legacy v1 databases

Before VeloTimer v1 is decommissioned, `scripts/dump-legacy-databases.sh` dumps the two v1
databases, using the `velotimerdb` and `velotimeridentitydb` connection strings (hand-set vault secrets):

- `velotimer` (v1 PostgreSQL, passings in `velotimer.passing`): `pg_dump --format=custom`, one
  consistent snapshot, verified with `pg_restore --list` (the `.toc` file next to the dump).
- `identity` (v1 ASP.NET Identity on Azure SQL Database): Azure SQL has no `BACKUP TO DISK`, so it is
  exported with SqlPackage to a `.bacpac`. An export is not transactionally consistent: run it with
  v1 stopped, or export a copy made with `az sql db copy`. The server firewall must allow your IP.

```sh
az login
scripts/dump-legacy-databases.sh --from-keyvault production -o ~/velotimer-v1-archive
# or with connection strings in the environment (ADO.NET form, read without echo):
read -rs VELOTIMERDB && export VELOTIMERDB
read -rs VELOTIMERIDENTITYDB && export VELOTIMERIDENTITYDB
scripts/dump-legacy-databases.sh -o ~/velotimer-v1-archive velotimer identity
```

`--dry-run` parses the connection strings and prints the targets without passwords. Like Npgsql,
`SSL Mode=VerifyFull`/`VerifyCA` without a `Root Certificate` verifies against the system trust store
(`sslrootcert=system`, libpq 16 or newer). Azure's built-in PgBouncer port 6432 is swapped for the
direct port 5432, because `pg_dump` needs a session; `--pg-port` overrides it. Without a local
`pg_dump` (or with one older than the server) or `sqlpackage`, the script runs them in `postgres:18`
and `mcr.microsoft.com/dotnet/sdk:10.0` containers, streaming through stdout so the devcontainer's
host Docker socket works. Files get mode 600 in a mode 700 directory outside the repository, with a
`SHA256SUMS`. The dumps hold personal data and password hashes: store them encrypted.
Restore with `pg_restore --no-owner -d <db> velotimer-*.dump` and
`sqlpackage /Action:Import /SourceFile:identity-*.bacpac /TargetConnectionString:...`.
`tests/legacy_dump_test.py` checks the connection string parsing.

#### PostgreSQL connection pools (PgBouncer)

`terraform/database` creates two transaction-mode PgBouncer pools on the managed PostgreSQL service:
`velotimedb-pool` (size `database_velotime_pool_size`) and `keycloak-pool` (size `database_keycloak_pool_size`,
default 5). Pool sizes are server connections, and all pools together must fit within the plan's
`max_connections` minus 3 (UpCloud: 25 at 2 GB, 100 at 4 GB, 200 at 8 GB), or the API refuses them with 409. Size for the CPU, not the
limit: production runs 100 for velotimedb and 10 for Keycloak.
Their port and name go to the vault as `velotime-database-pool-port`/`-pool-name` and
`keycloak-database-pool-port`/`-pool-name`.

The VeloTime services' `ConnectionStrings__velotimedb` points at the pool (pool name as the database,
`No Reset On Close=true`, at most 50 client connections per pod: PgBouncer queues them onto the pool's server
connections), and Keycloak uses `keycloak-pool` with `prepareThreshold=0`, since named server-side
prepared statements don't survive transaction pooling. Direct connections stay for the schema migration hooks
(`velotime-migration-database` via `migrationJobs.domains.*.existingSecret`), the grant Jobs and bootstrap.
Code on the pool must keep session state inside a transaction: only
`pg_advisory_xact_lock`, no session advisory locks, `LISTEN`, temp tables or session `SET`.

Deployments read their Secrets at start, so a changed Secret only takes effect after a restart. That restart is
automatic: [Reloader](#secret-and-configmap-reloads) rolls the VeloTime Deployments once their ExternalSecrets
refresh (hourly, or at once with `kubectl annotate externalsecret <name> force-sync=$(date +%s) --overwrite`), and the
Keycloak operator rolls Keycloak within about a minute of a change to a Secret the `Keycloak` resource references.

#### Secret and ConfigMap reloads

[Stakater Reloader](infrastructure/reloader/) runs in the `reloader` namespace of both clusters and watches every
namespace. It restarts a Deployment or StatefulSet whose Secrets or ConfigMaps change, but only one annotated
`reloader.stakater.com/auto: "true"`; the VeloTimer chart sets that on all its Deployments. It restarts with the
`annotations` strategy (a pod template annotation, rolling like `kubectl rollout restart`). Keycloak is not
annotated: the Keycloak operator already polls the Secrets its `Keycloak` resource references and rolls the pods
itself. Other workloads (operators, collectors) are not annotated and still need a manual restart.

The `module-profiles-api` deployment in the VeloTimer `v2` chart uses the existing
`velotimedb` database for its Profiles schema. Its ExternalSecret reads
`velotime-database-host`, `velotime-database-port`, `velotime-database-user`, and
`velotime-database-password`, plus `velotime-cache-host`, `velotime-cache-port`,
`velotime-cache-username`, and `velotime-cache-password`, already provisioned by
this module. It exposes the cache values as `CACHE_HOST`, `CACHE_PORT`,
`CACHE_USER`, and `CACHE_PASSWORD`, with TLS connections in `CACHE_URI` and
`ConnectionStrings__cache`. No additional vault credentials or Keycloak service
client are needed. The HelmRelease sets
`module-profiles-api.existingSecret` so both the API and its `profiles-migration`
init container receive the database connection. Application reconciliation
already waits for `velotime-secrets` and `velotime-db-grant`, and the init
container migrates the Profiles schema before the API starts.

The VeloTimer `v2` Notifications API uses the External Secret
`module-notifications-api`, selected by the HelmRelease's `existingSecret` value.
It needs only the `velotime-database-*` vault credentials for `velotimedb`; it has
no cache, message bus or Data Protection key ring. There is no Notifications
processor, and WebUI no longer reads the runtime `velotime-messagebus` credential.

The chart creates the Notifications ConfigMaps using `global.oidcAuthority` and
`global.oidcAudience`, already set by the development overlay. Its WebUI ConfigMap
also supplies internal Notifications API service discovery; do not create
duplicate ConfigMaps or expose a separate API HTTPRoute. The chart's Notifications
migration hook uses the API's existing Secret, and application reconciliation
waits for `velotime-secrets` and `velotime-db-grant`. Notifications use no Service
Bus topic. The topology job does not delete topics it no longer declares, so delete
the old `velotime-notifications` topic from the namespace once by hand.

The VeloTimer `v2` Displays API (info screens) uses the External Secret
`module-displays-api`, selected by the HelmRelease's `existingSecret` value. Like
Profiles, it reads the existing `velotime-database-*` and `velotime-cache-*` vault
credentials for `velotimedb` and the shared cache, so no new vault secrets, Keycloak
service client, Service Bus topic or HTTPRoute are needed. The chart creates its
ConfigMaps (Keycloak authority, audience and internal Facilities/Displays service
discovery), and its `displays` migration hook creates the Displays schema in
`velotimedb` with the database-wide privileges granted by `velotime-db-grant`.
Administrators need a Displays grant on the VeloTimer Access page (or the
`velotime-admin` realm role).

The VeloTimer `v2` Access API (app-owned authorization, VeloTimer
`docs/access-control-plan.md`) uses the External Secret `module-access-api`,
selected by the HelmRelease's `existingSecret` value. Like Displays, it reads the
existing `velotime-database-*` and `velotime-cache-*` vault credentials for
`velotimedb` and the shared cache (which holds the permission snapshots other
services read), so no new vault secrets, Keycloak service client, client secret,
Service Bus topic or HTTPRoute are needed. The chart creates its ConfigMap (Keycloak
authority and audience), adds `module-access-api` service discovery to every module
API and WebUI ConfigMap, and its `access` migration hook creates the Access schema in
`velotimedb` with the database-wide privileges granted by `velotime-db-grant`.

Per-module human admin realm roles are gone: grant platform roles to people on the
new Admin -> Access page instead (signed in with `velotime-admin`), and keep
`velotime-admin` only as break-glass. The realm import no longer defines
`facilities-admin`, `timing-admin`, `statistics-admin` or `displays-admin`, but imports
apply to new realms only. After deploying, in the existing `velotime` realm, delete
those four realm roles by hand in the Keycloak admin console (this also removes them
from any user), then re-grant the affected administrators on the Access page.

The core `terraform/` deployment provisions a per-environment Azure resource group (`velotime-infra-<basename>`) and Key Vault (`velotime-<basename>`), and writes the cache/database host, port, username, and Terraform-generated password into it as `velotime-cache-*`/`velotime-database-*` secrets. It also writes the database service port separately as `velotime-database-admin-port` for the database grant job. It creates a `keycloak` logical database with its own user, then writes those connection values as `keycloak-database-host`, `keycloak-database-port`, `keycloak-database-name`, `keycloak-database-user`, and `keycloak-database-password` — the same secret names the `external-secrets` `azure-keyvault` `ClusterSecretStore` reads from. Database usernames default to `velotime` for cache and application database access and `keycloak` for Keycloak database access. Database passwords are generated inside the Terraform modules and are not passed through GitHub environment secrets. Authentication uses `AZURE_TF_CLIENT_ID`/`AZURE_TENANT_ID`/`AZURE_SUBSCRIPTION_ID` via GitHub Actions OIDC (`ARM_USE_OIDC`); a matching federated credential must exist on that app registration in Azure AD for each environment (issuer `https://token.actions.githubusercontent.com`, audience `api://AzureADTokenExchange`). GitHub sends subjects that include the owner and repository IDs, for example `repo:asbjorjo@514378/velotime-infra@1368685034:environment:production`; copy the exact subject from a failed run's `AADSTS700213` error if in doubt, since the older `repo:<owner>/<repo>:environment:<name>` form does not match. The module grants itself `Key Vault Secrets Officer` and grants the existing `AZURE_ESO_OBJECT_ID` principal `Key Vault Secrets User`.

The derived Object Storage buckets must exist before their workflows run. Object Storage credentials should have read and write access to the respective state bucket and the `velotime-infra/terraform.tfstate` state key. Migrate existing state, including state in legacy buckets such as `velotime-tfstate-dev`, to the derived bucket before the apply workflow runs.

Pull requests from forks run the same format check as other pull requests and do not receive state-backed plans.

Configure required reviewers on the `production` GitHub Environment; it is the only production gate.

### Agent image registry (`terraform/agent-registry`)

Operators who run a timing agent pull its image with their installation's own pull-only login, issued and revoked on
the installation's **Agent access** tab (VeloTimer `docs/agent-registry-access-plan.md`). There is one registry for
all environments: development runs the `alpha` tags, production `latest`.

Production (`agent_registry_owner = true`) creates, in `velotime-infra-production`:

- a Basic Azure Container Registry `velotimeagents` (no admin user, no anonymous pulls) for agent images only, under
  `agents/`, in the "RBAC Registry + ABAC Repository Permissions" mode (so `AcrPull`/`AcrPush` are not honored);
- scope map `agents-pull` (pull and list tags) for installation logins;
- for each entry in `agent_registry_push_repositories` (GitHub repository name, numeric repository ID, image
  repository): a managed identity `velotime-agents-push-<repo>` with a federated credential for that repository's
  `agent-images` GitHub environment (immutable subject `repo:asbjorjo@514378/<repo>@<id>:environment:agent-images`)
  and "Container Registry Repository Writer" on the registry, conditioned to its own image repository. No password
  exists. The client IDs are the `agent_registry_push_client_ids` output (also on each identity in the portal). The
  agent repositories' push job runs in their `agent-images` environment, signs in with `azure/login` (client ID,
  tenant ID, `allow-no-subscriptions: true`) and exchanges its Entra token at
  `https://velotimeagents.azurecr.io/oauth2/exchange` for a `docker login` (user
  `00000000-0000-0000-0000-000000000000`); `az acr login` would also need a control-plane role, so it is not used.
- when there is at least one push repository, a storage account `velotimeagents` (`examples_account_name`) for the
  agents' deploy examples (each agent repository's `deploy/` folder as `.tar.gz` and `.zip`), so operators can download
  them while the repositories and images stay private. Each agent gets a container named after its image (e.g.
  `velotime-agent-x2`) with anonymous blob reads (no listing), and its push identity gets "Storage Blob Data
  Contributor" on that container only. The agent repositories' Deploy Examples workflow uploads
  `<channel or version>/<image>-deploy.{tar.gz,zip}`; set each repository's `agent-images` environment variable
  `DEPLOY_EXAMPLES_URL` to its entry in the `agent_registry_examples_urls` output (e.g.
  `https://velotimeagents.blob.core.windows.net/velotime-agent-x2`).

Every environment with `agent_registry_enabled` adds the following. Development looks the registry up by name; the
environments deploy in parallel, so until production has created it development writes blank vault values (the Timing
API then says no registry is set up) and completes on its next apply:

- the custom role "VeloTime agent registry login manager (<basename>)" on the registry, assigned to its `timing-api`
  managed identity from `terraform/identity`: it can create and delete tokens and generate their passwords, nothing
  else. Azure cannot limit this by token name, so each environment's Timing API could manage the other's logins; they
  only ever pull agent images;
- vault secrets `velotime-agent-registry-id`, `-login-server`, `-repositories` (`agent_registry_images`) and
  `-token-prefix` (`agent_registry_token_prefix`: `agent-` on production, `agent-dev-` on development), which the
  `module-timing-api` ExternalSecret adds as `AgentRegistry__*`. Apply Terraform before Flux syncs that Secret.

### Keycloak-brokered Azure identities (`terraform/identity`)

Pods reach Azure without stored secrets through Keycloak (VeloTimer `docs/azure-workload-identity-plan.md`). UKS issues
service account tokens as `https://kubernetes.default.svc.cluster.local`, which Entra ID cannot read, so native Azure
Workload Identity does not work. Instead:

1. A pod's projected service account token (audience: the Keycloak realm issuer) authenticates its own Keycloak client
   (`federated-jwt`, Kubernetes identity provider). `keycloak-admin-bootstrap`'s `keycloak-azure-federation` CronJob
   keeps the provider and the clients listed in `AZURE_FEDERATED_CLIENTS` in shape (empty in the base; the development
   and production overlays list every Service Bus host: Statistics and Timing processors, Timing, Facilities,
   Statistics and Conditions APIs, and the topology hook job's `velotime-messagebus-topology` ServiceAccount). The
   replay lanes run as their processor's ServiceAccount and share its identity.
2. Keycloak answers with a token whose `aud` is `api://AzureADTokenExchange` and whose `sub` is the client ID.
3. `terraform/identity` creates one user-assigned managed identity per `azure_federated_identities` entry, a federated
   credential trusting `azure_federation_issuer` with that subject, and its Service Bus data roles on the namespace. It
   writes `velotime-azure-<key>-client-id` and `velotime-azure-tenant-id` to the vault, which the service's
   ExternalSecret adds as `AzureIdentity__ClientId` / `AzureIdentity__TenantId`.

Roles follow what each host does: processors that only consume and publish get Data Receiver/Sender, APIs Data
Sender, and the Timing processor (agent subscription reconciler) and topology job Data Owner, since a host's identity
also stands in for its `MessageBusManagement` connection. The Timing API keeps the `agent-token-*` SAS rules it signs
agent tokens with. Development's Secrets no longer carry `ConnectionStrings__MessageBus` or
`ConnectionStrings__MessageBusManagement` (`clusters/development/applications/velotime-secrets/messagebus-sas/`).
Production runs the same identities but keeps both strings and the Keycloak client secrets until the identities have
proven themselves there; before dropping `ConnectionStrings__MessageBusManagement`, move KEDA's replay-lane Service Bus
trigger (`replay.autoscaling.connectionSecret`) off it.

The same Keycloak mechanism replaces client secrets for calls to our own APIs: a service client's
`KeycloakOIDCClient` sets `auth.method: federated-jwt`, the `keycloak-app-clients` CronJob binds it to the pod's
ServiceAccount (`VELOTIME_SERVICE_CLIENT_ACCOUNTS`), and the VeloTime chart's `keycloakIdentity.enabled` makes the app
send its token. With `CLIENT_ROLE_SCOPES=mapped` the same job replaces the deprecated "Full scope allowed" with explicit
realm role scope mappings (`service_clients.py` `CLIENT_ROLE_SCOPES`), plus the `account` client roles the WebUI needs
for the Keycloak account API (`CLIENT_CLIENT_ROLE_SCOPES`: linked accounts, username); development and production
run both.
The job also creates the service clients' realm roles (`SERVICE_REALM_ROLES`, e.g. `export-api`) when they are
missing: the realm import defines them, but Keycloak skips the import for an existing realm, and a
`KeycloakOIDCClient` whose `serviceAccountRoles` names a missing role fails with "Cannot assign role to the service
account" until the role exists. The operator does not try that assignment again, so the job also gives each service
account the realm roles its client CR names (`SERVICE_ACCOUNT_ROLES`); without them the service's calls get 403.

Keycloak finds a `federated-jwt` client by the token's issuer and subject, so a ServiceAccount can belong to one client
only. A pod with both identities uses its API client for both: `AZURE_SHARED_CLIENTS` (azure-federation CronJob) makes
an optional client scope named like the old Azure client with the Azure audience and subject, leaves `service_account`
as the client's only default scope, adds `velotime` and the Azure scope as optional ones, and deletes the old Azure
client. The chart's `keycloakIdentity.scope: velotime` and `azureIdentity.keycloakScope` pick the token per call;
the managed identity's federated credential is unchanged. Both clusters do this for the Statistics processor.

Order for a new identity: apply Terraform first (a missing vault key stops the ExternalSecret's refresh), then let Flux
apply the Keycloak client and the chart values. Keycloak's `CLIENT_LOGIN_ERROR` events say why it refused a token;
Entra refusals show as `AADSTS7002xx` in the service log. The module's tests run from its directory:
`tofu -chdir=terraform/identity init -backend=false && tofu -chdir=terraform/identity test`.

### Transactional email (`terraform/email`)

Keycloak (forgot password, email verification), and later the VeloTime services, send mail through
[Scaleway Transactional Email](https://www.scaleway.com/en/transactional-email-tem/) (TEM): an EU provider (Paris),
pay as you go (300 emails a month free, then about EUR 0.25 per 1,000), SMTP and a REST API. Azure Communication
Services Email was ruled out because Microsoft retires it on 30 September 2028.

Setting `email_domain` (a subdomain of `velotime_dns_zone`; development: `mail.development.veloti.me`, production:
`mail.veloti.me`) makes the module
create, per environment:

- the Scaleway Project `velotime-<basename>`, subscribed to TEM's pay-as-you-go Essential offer (an API call from
  the deploy job: TEM refuses domains in a Project without an offer, and the provider has no resource for it), and the
  TEM domain in it;
- in Azure DNS: SPF (TXT on the subdomain), DKIM (TXT `<project id>._domainkey.<subdomain>`), DMARC (TXT
  `_dmarc.<subdomain>`, `p=none` until reports are clean; `dmarc_policy`), and TEM's blackhole MX. Terraform owns them;
  external-dns never touches them. Sending from a subdomain keeps SPF off the zone apex;
- the IAM application `velotime-<basename>-email`, allowed only `TransactionalEmailEmailSmtpCreate` and
  `TransactionalEmailEmailApiCreate` in that Project, and an API key for it;
- the vault secrets `velotime-smtp-host` (`smtp.tem.scaleway.com`), `velotime-smtp-port` (587, STARTTLS),
  `velotime-smtp-username` (the Project ID, TEM's SMTP user), `velotime-smtp-password` (the API key's secret) and
  `velotime-smtp-from` (`no-reply@<email_domain>`).

Without `email_domain` nothing is created and the deployment needs no Scaleway credentials; the deploy workflow only
exports `SCW_*` when the environment has them, because the provider rejects empty values. Both environments set it,
because the `keycloak-realm-email` job below runs in both and its ExternalSecret needs the vault secrets.

The `keycloak-realm-email` CronJob (`keycloak-admin-bootstrap`, `realm_email.py`) reads those
secrets through its ExternalSecret and writes the realm's SMTP settings (From display name "VeloTime"). Keycloak never
returns the SMTP password, so it writes them every hour; a rotated key reaches Keycloak within about two hours (External
Secrets refresh plus the next run). The key rotates by itself: the first apply 300 days after it was made creates a new
one (`time_rotating`), and each key expires 60 days after that date, inside the organization's one-year cap. A key
without an expiry of its own would get the cap's expiry from Scaleway and be replaced on every apply.

One-time setup per environment:

1. In the Scaleway console, create an IAM application for Terraform (for example `velotime-terraform`) with a policy
   of two rules: Organization level `IAMManager` and `ProjectManager`, and "All current and future Projects"
   `TransactionalEmailFullAccess`. Generate an API key for it. One application can serve both environments.
2. On the GitHub environment, add the secrets `SCW_ACCESS_KEY` and `SCW_SECRET_KEY` (that API key) and the variable
   `SCW_DEFAULT_ORGANIZATION_ID`. Do this before merging a change that sets `email_domain`, or the apply fails.
3. After the apply, TEM checks the DNS records by itself; the domain shows as verified in the console (Transactional
   Email, Domains) once it has. Check that before testing.
4. Run the CronJob once instead of waiting for minute 23:
   `kubectl -n keycloak create job --from=cronjob/keycloak-realm-email realm-email-now`, then try "Forgot password?"
   on the sign-in page.

Until the production apply has written the vault secrets, production's `keycloak-admin-bootstrap` Kustomization waits on
the ExternalSecret; the other Keycloak jobs keep running. The module's tests run from its directory: `tofu -chdir=terraform/email init -backend=false && tofu -chdir=terraform/email test`.

## Flux CD Bootstrap

The `flux-bootstrap/` root module is a separate Terraform deployment from `terraform/`, with its
own state (`velotime-infra/flux-bootstrap.tfstate` in the same environment bucket). It bootstraps
[Flux Operator](https://fluxcd.control-plane.io/operator/) on the cluster created by the
`terraform/` deployment, via the
[`flux-operator-bootstrap`](https://github.com/controlplaneio-fluxcd/terraform-kubernetes-flux-operator-bootstrap)
module. It reads the `FluxInstance` manifest from
`clusters/<environment>/flux-system/flux-instance.yaml`, where `<environment>` is loaded from
the matching `flux-bootstrap/environments/<environment>.tfvars` file — a matching manifest must
exist for each environment before that environment's plan or apply can succeed. Flux syncs this repository over
anonymous HTTPS (it is public), so the `FluxInstance` has no `sync.pullSecret` and the bootstrap provisions no git
credentials.

Since `flux-bootstrap/` has no `upcloud` provider, its `helm` and `kubernetes` providers read a
kubeconfig file (`flux-bootstrap/kubeconfig.yml`, git-ignored) that the `flux-bootstrap-apply.yml`
workflow fetches at runtime with `upctl kubernetes config <basename>-cluster`, after temporarily
allowing the runner's IP through the cluster's control-plane IP filter with
`upctl kubernetes modify <basename>-cluster --kubernetes-api-allow-ip <runner-ip>`. The cluster
name is assumed to follow the `<basename>-cluster` convention used by the `cluster` module. The
`flux-bootstrap-apply.yml` workflow is called by the `terraform-apply.yml` ("OpenTofu Deploy")
workflow after each environment's core `tofu apply` succeeds.

### Shared manifests and deployment layers

Reusable Flux definitions and resource bases are separated from cluster configuration:

| Layer | Shared configuration | Responsibility |
| --- | --- | --- |
| Infrastructure | [`infrastructure/`](infrastructure/) | Gateway API, Cilium, cert-manager/issuer, gateway, External Secrets/store, external-dns, OpenTelemetry operator, Keycloak namespace/operator, KEDA, metrics-server, Reloader |
| Services | [`services/`](services/) | Telemetry collector, Keycloak database grants/bootstrap credential, Keycloak instance/route |
| Applications | [`applications/`](applications/) | Velotime realm/client credentials, admin/social-login bootstrap and clients, all Velotime workloads |

Each shared layer's `kustomization.yaml` aggregates component
`flux-kustomization.yaml` definitions and upstream sources, not workload builds.
Local components have their own `kustomization.yaml`, manifests, and reusable
patches. Upstream components retain their upstream GitRepository paths.

The [development root](clusters/development/kustomization.yaml) includes its
FluxInstance, ArtifactGenerator, and three layer Flux Kustomizations. The
[production root](clusters/production/kustomization.yaml) adds standalone database,
node-telemetry, and cluster-telemetry Kustomizations:

```text
infrastructure -> services -> applications
                       \----> database-opentelemetry-collector
                       \----> node-telemetry-collector
                       \----> cluster-telemetry-collector
```

Each layer builds its matching directory under
[`clusters/development/`](clusters/development/). That directory imports the shared
layer and patches component paths to development overlays where necessary.
Uncustomized components reconcile their shared base directly.

An [ArtifactGenerator](clusters/production/flux-system/artifact-generator.yaml) splits this repository into one
artifact per layer, one for the `velotime` component, and one per standalone Kustomization. An artifact changes only
when its files do, so a commit reconciles only the parts it touches: moving the chart tag in
`applications/velotime/ocirepository.yaml` reconciles the `velotime` Kustomization and no layer. Every Kustomization
still runs hourly to correct drift. Two things follow:

- **Order holds only within one artifact.** `dependsOn` waits for a dependency to reach the same commit only when both
  use the same artifact; otherwise it only checks that the dependency is Ready. When an upgrade needs a change
  elsewhere (a new Secret key, a Keycloak client, a new operator), merge that change first, wait for its layer to be
  Ready, then merge the upgrade.
- **New files need an artifact.** A component must build from the files of its own layer. A new standalone
  Kustomization needs its own entry in the generator. The layout tests check both.

**Component `dependsOn` references stay within a layer.** Layer
Kustomizations establish the inter-layer dependencies; each standalone telemetry
Kustomization depends on the services layer and has no dependants of its own. The
old cross-boundary component dependencies are not retained.

Layer gates wait for all child Kustomizations to report Ready at their current
generation, with neither Reconciling nor Stalled set to True. Children wait for
their resources or use explicit health checks: the collector checks its generated
Deployment, Keycloak checks its Ready condition, and the gateway checks current
Accepted/Programmed conditions as well as certificate readiness. Layer timeouts
are 30 minutes, with one-minute retries.

These are Flux reconciliation gates, not runtime isolation or a global pause.
An upstream failure blocks the dependent **layer's** reconciliation; it does not
stop existing Pods or suspend already-created child Kustomizations, which continue
their own reconciliations. A fresh deployment creates downstream component
definitions only after the preceding layer is Ready.

Within services, `keycloak-db-grant` owns both the `keycloak-db-secret` and
`keycloak-db-admin-secret` ExternalSecrets alongside its database grant Job.
The Job starts once External Secrets has materialized its required Secret keys;
the component's `wait: true` gate requires the Job to complete before `keycloak`
reconciles. Keycloak also waits for `keycloak-bootstrap-secrets`. The database
secret must not be owned by `keycloak` itself, since that would prevent its
prerequisite grant Job from starting on a fresh installation.

The facilities API's `module-facilities-api` and statistics API's
`module-statistics-api` Secrets expose
`ConnectionStrings__MessageBus` from the existing `velotime-messagebus` secret in
the environment's Azure Key Vault, matching the timing API and processors.

Development overlays contain hostnames/URLs, Key Vault/tenant configuration, DNS
ownership/domain/resource-group settings, ACME contact, telemetry destination,
application revision/replica choices, and captured Cilium adoption values.
Keep `flux-kustomization.yaml` out of both its own component build and its own
layer build to avoid self-reconciliation. Import shared **directories**, so normal
Kustomize load restrictions remain enabled.

To opt another cluster in later, add its three layer definitions/aggregators,
root, and `flux-system/artifact-generator.yaml` (the shared component definitions
read its artifacts), then provide its component overlays and patch the corresponding Flux paths.
Do not copy development domains, vault/DNS settings, source revision, replica
settings, or captured Cilium values into that cluster. Several shared bases
deliberately omit required environment fields and are not directly deployable
until configured by an overlay. Production is opted in through `clusters/production`
(see [Production overlay](#production-overlay)).
Keep bootstrap manifests at `clusters/<environment>/flux-system/flux-instance.yaml`.

Validate the root, each layer, and every effective local component path:

```sh
kubectl kustomize clusters/development
kubectl kustomize clusters/development/infrastructure
kubectl kustomize clusters/development/services
kubectl kustomize clusters/development/applications
# Examples of a development overlay and an uncustomized shared base:
kubectl kustomize clusters/development/infrastructure/cilium
kubectl kustomize applications/keycloak-clients
```

In a Python virtual environment outside the repository, install the layout-test
dependencies and run the offline regression tests:

```sh
python3 -m pip install -r tests/requirements.txt
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p '*_test.py' -v
```

The tests build all local bases/effective components, reject duplicate ownership
and cross-layer component dependencies, and evaluate gate CEL expressions against
missing, stale, progressing, failed, and Ready child statuses. They do not prove
live controller readiness, external connectivity, or a safe inventory handoff.

#### HTTP to HTTPS redirect

In both clusters `infrastructure/gateway/https-redirect.yaml` answers plain HTTP with a 301 to the same URL over HTTPS.
It names no host, and a route that does name one wins over it, so every application route sets
`sectionName: port-443` in its `parentRefs`. Two kinds of route stay on port 80: `www-redirect`, which goes straight to
`https://veloti.me`, and the temporary routes cert-manager creates for HTTP-01 challenges. While a challenge is open,
plain HTTP to other paths on that host can answer 404 instead of the redirect.

#### Client addresses at the gateway

The load balancer passes TCP connections on, so by itself it hides who is calling: the gateway sees the load
balancer's address for every visitor. The load balancer therefore starts each connection with a PROXY
protocol v2 header that holds the visitor's address, and the gateway puts that address last in `X-Forwarded-For`,
where the VeloTime APIs read it for their limits per address.

Two settings make this work, and each cluster has both or neither (the layout tests check it):

- `outbound_proxy_protocol: v2` on both backends in `clusters/<environment>/infrastructure/gateway/patch-upcloud-annotations.yaml`
- `gatewayAPI.enableProxyProtocol: true` in `clusters/<environment>/infrastructure/cilium/helmrelease-patch.yaml`,
  with `operator.rollOutPods: true` so that cilium-operator restarts and reads it

VeloTime's `module-statistics-api.live.maxFacilityStreamsPerAddress` and `webui.live.maxStreamsPerAddress` belong in the
same change: without visitors' own addresses, everyone would share those limits.

From VeloTime 2.16.0 a facility can also limit its info screens to its own network addresses (Admin → Info screens →
Who can open). That needs the header too: before switching it off, give screens that are limited to addresses only a
secret link, or lift their limit, or they are all shut out. For the same reason, switch a cluster on before a facility
there uses address limits.

**Merging alone takes every site behind the gateway down for a while**, when switching on and when reverting. Cilium's
gateway accepts either only connections with the header or only connections without it, and Flux changes the two sides
one after the other: `cilium` first, and `gateway` only once `cilium`, `cert-manager` and `cert-manager-issuer` are
Ready at the new commit, checking every 30 seconds. That is up to about 90 seconds plus the time UpCloud needs, and if
one of them does not become Ready, the sites stay down until the load balancer is changed by hand (step 3 below).

The steps below avoid that by letting the gateway accept both kinds of connection during the switch. Development was
switched on with them on 2026-12-25, with no change to any command: the sites and the load balancer's members stayed up,
so the health check in step 4 works with the header on. Switching off has not been tried on a cluster.

0. Before the first switch, check that the Service's status shows a `hostname` and no `ip`. With an `ip`, Cilium would
   send calls from pods to a public host such as `auth.development.veloti.me` straight to the gateway, without the
   header, and sign-in would fail.

   ```sh
   kubectl -n gateway-system get svc cilium-gateway-gateway -o jsonpath='{.status.loadBalancer}'
   ```

1. Stop Flux and cilium-operator from changing the gateway. Traffic keeps flowing, but until step 5 new nodes get no
   pod addresses and route changes have no effect.

   ```sh
   flux suspend kustomization gateway cilium
   kubectl -n kube-system scale deploy/cilium-operator --replicas=0
   kubectl -n kube-system wait --for=delete pod -l name=cilium-operator --timeout=2m
   kubectl -n kube-system get pod -l name=cilium-operator
   ```

   Go on only when the last command finds no pods: an operator that is still shutting down can undo step 2.

2. Let the gateway accept connections with and without the header. Use `add` to switch on and `replace` to switch off,
   where the strict filter is already first. Every node must then list the setting; do not go on otherwise.

   ```sh
   op=add
   kubectl -n gateway-system patch ciliumenvoyconfig cilium-gateway-gateway --type=json -p '[
     {"op": "test", "path": "/spec/resources/0/@type", "value": "type.googleapis.com/envoy.config.listener.v3.Listener"},
     {"op": "'$op'", "path": "/spec/resources/0/listenerFilters/0", "value": {
       "name": "envoy.filters.listener.proxy_protocol",
       "typedConfig": {
         "@type": "type.googleapis.com/envoy.extensions.filters.listener.proxy_protocol.v3.ProxyProtocol",
         "allow_requests_without_proxy_protocol": true}}}]'
   for pod in $(kubectl -n kube-system get pod -l k8s-app=cilium -o name); do
     echo "$pod $(kubectl -n kube-system exec "$pod" -c cilium-agent -- \
       cilium-dbg envoy admin config listeners | grep -c allow_requests_without_proxy_protocol)"
   done
   ```

   A client that reaches a node port directly could now claim any address, so do not leave it like this.

3. Change the load balancer, through both the Gateway and its Service: the operator is stopped, so it does not copy the
   annotation, and once it starts it copies the Gateway's. To switch off, use
   `del(.backends[].properties.outbound_proxy_protocol)` as the `change`.

   ```sh
   change='.backends[].properties.outbound_proxy_protocol = "v2"'
   key=service.beta.kubernetes.io/upcloud-load-balancer-config
   config=$(kubectl -n gateway-system get gateway gateway -o json \
     | jq -r --arg key "$key" '.spec.infrastructure.annotations[$key]' | jq -c "$change")
   echo "$config"
   kubectl -n gateway-system patch gateway gateway --type=merge -p "$(jq -n --arg key "$key" --arg config "$config" \
     '{spec: {infrastructure: {annotations: {($key): $config}}}}')"
   kubectl -n gateway-system annotate svc cilium-gateway-gateway --overwrite "$key=$config"
   ```

4. Check that the load balancer has the change and its members are up in the UpCloud console, and that the sites
   answer. The health check asks each node's `healthCheckNodePort`, a different port from the traffic, which should
   not get the header. If the members go down, undo step 3. In production, Grafana shows the members too
   (`upcloud_lb_member_status`, `upcloud_lb_member_check_status`).

   ```sh
   kubectl -n gateway-system get events --field-selector involvedObject.name=cilium-gateway-gateway
   curl -sSI https://development.veloti.me/  # production: https://veloti.me/
   ```

5. Merge the change (or the revert), and let Flux upgrade Cilium first. The operator must not start before the new
   setting is in place: with the old one it writes the old filter back, which cuts off every connection.

   ```sh
   flux reconcile source git flux-system
   flux reconcile artifact generator flux-system  # rebuilds the infrastructure artifact; needs Flux CLI 2.7+
   flux resume kustomization cilium
   kubectl -n kube-system get configmap cilium-config -o jsonpath='{.data.enable-gateway-api-proxy-protocol}'
   kubectl -n kube-system get deploy/cilium-operator
   ```

   Once the setting reads `true` (`false` after switching off), the operator should run again. If it stays at 0
   replicas, scale it to 1 in development or 2 in production. Then:

   ```sh
   kubectl -n kube-system rollout status deploy/cilium-operator
   kubectl -n gateway-system get ciliumenvoyconfig cilium-gateway-gateway -o yaml | grep -A3 proxy_protocol
   flux resume kustomization gateway
   ```

   The filter must be there without `allow_requests_without_proxy_protocol`, or gone after switching off.

   To give up before merging, undo step 3, check the sites, resume both Kustomizations and scale the operator back up.
   It then removes the filter.

6. After switching on, check that the gateway really sees visitors' own addresses. From VeloTime 2.16.0, Admin →
   Info screens → Who can open shows the address you come from, which must be your own public one. To check the stream
   limit itself, open 51 streams of `/api/statistics/public/facilities/<id>/live` on `api.development.veloti.me`
   (production: `api.veloti.me`) from one network, where the last gets 429, and then one from another network, such as
   a phone, which gets 200. Production runs two API replicas that count separately, so it takes up to 101 there.

Calling the gateway Service directly inside the cluster does not work while this is on; nothing does.

#### Production overlay

`clusters/production` mirrors `clusters/development` file by file (VeloTimer
`docs/production-cluster-plan.md`, Production overlay). The layout tests run every shared check against both
clusters, plus production-only checks. The differences:

- **Hosts.** WebUI at `veloti.me` since the v1 cut-over (`production.veloti.me` serves it too), Keycloak at `auth.veloti.me`, and the
  Statistics API for third-party apps at `api.veloti.me` (Swagger off). The certificate, realm redirect URIs and
  audience and `oidcAudience`/`oidcAuthority` follow them. external-dns uses
  `txtOwnerId: production`, so the two clusters never fight over records in the shared zone.
- **`veloti.me` apex.** A zone apex cannot be a CNAME, so Terraform owns the `veloti.me` A record
  (pointing at the gateway's floating IP, see Fixed gateway IP) and production external-dns skips the bare name with
  `regex-domain-filter`/`regex-domain-exclusion`, while it keeps publishing the other `veloti.me` hosts. The
  certificate lists `veloti.me` and validates it over DNS-01 (it was covered before the cut-over, while the record
  still pointed at v1): HTTP-01
  cannot validate a name that points elsewhere, so the production `letsencrypt-prod` issuer adds a DNS-01 Azure DNS
  solver selected for `veloti.me` only; every other name keeps HTTP-01. The solver reuses the DNS service
  principal (DNS Zone Contributor on the zone): `cert-manager-dns01-secrets` renders `velotime-dns-azure-client-secret`
  into `cert-manager/cert-manager-azure-dns`, and the tenant, subscription, resource group and client ID into
  `flux-system/cert-manager-azure-dns-vars`, which the `cert-manager-issuer` Kustomization substitutes into the issuer
  (`postBuild.substituteFrom`; cert-manager takes those as plain fields). cert-manager only writes
  `_acme-challenge.veloti.me` TXT records.
- **Fixed gateway IP.** The `veloti.me` and `skati.me` apex records point at the gateway load balancer's
  IPv4 address, so that address must not change. UpCloud load balancers take dedicated floating IPv4 addresses
  (`ip_addresses` in the CCM annotation, `clusters/production/infrastructure/gateway/patch-upcloud-annotations.yaml`),
  and an address with `release_policy: keep` stays in the account when the load balancer is deleted, so a recreated
  load balancer gets the same address back. Terraform owns the address (`upcloud_floating_ip_address.gateway`,
  `gateway_floating_ip = true` in `production.tfvars`; UpCloud picks the address in `zone`) and nothing hard-codes
  it: both apex A records take it from the resource, and Terraform writes it to the vault as `velotime-gateway-ipv4`,
  which `gateway-vars` renders into `flux-system/gateway-vars` for the `gateway` Kustomization to substitute into the
  annotation (`${GATEWAY_IPV4}`). The CCM attaches the address. The current address (145.225.93.61) is the one the
  load balancer was first created with, adopted on 2026-12-15.

  `prevent_destroy` stops a plan from releasing the address. Moving production to another zone replaces it: remove
  `prevent_destroy` for that apply, and the apex records, the vault secret and the annotation all follow the new
  address. Development keeps a changing address: its hosts are CNAMEs that external-dns follows.
- **Secrets.** The `azure-keyvault` store reads `velotime-production`, the vault the production core deployment
  creates. It needs every secret name development reads (see Azure Key Vault above), including the ones
  Terraform does not write, such as the Service Bus connection strings.
- **Release.** The shared `applications/velotime` base installs the published VeloTime chart from GHCR:
  `OCIRepository` source `velotime-chart` (`ocirepository.yaml`) pinned to a stable release tag, and the HelmRelease
  uses `chartRef`. Production takes them as
  they are. The chart version is the release version and the chart names that release's images, so there is no
  `global.image.tag` override. Promote a release with a PR that moves the tag and nothing outside `applications/velotime`
  (see [the artifact split](#shared-manifests-and-deployment-layers)). List the migrations and
  topology changes between the two releases in the PR and say whether it is a maintenance release. The chart
  packages must be public in GHCR (like the images), or the sources need a pull secret. Development overrides this
  in its overlay: a `velotime` GitRepository on VeloTimer's `develop` branch, HelmRelease patched back to
  `./charts/velotime` from it, and the OCIRepository deleted.
- **Values.** Every HTTP service runs 2 replicas at the chart's resource requests (no 5m CPU trims), the processors
  run 1, and the replay lanes scale from 0 with KEDA (Timing up to 3, Statistics up to 2). (Development runs no replay lane: its topology override
  sends replayed passings to the live `timing` and `statistics` subscriptions.) No seed data: `bootstrap.enabled: false` and no
  `velotime-bootstrap-secrets` Kustomization. No topology override: production uses the chart topology from the
  pinned tag, and agents provision their own control subscriptions. The HelmRelease timeout is 30 minutes for the
  migration hooks.
- **v1 info screen redirects.** `applications/velotime/legacy-info-screen-redirects.yaml` sends the v1 screen URLs
  to the Displays basic (no-JS) screens with a 302: `/InfoScreen/Records/...` to `/d/rekorder/b`, and
  `/InfoScreen/LapTimes/sola-arena/200m` and `.../Runde` (also with track id `1` in place of `sola-arena`) to `/d/200/b` and `/d/runde/b`. Gateway
  API path matches are case-sensitive, so each rule lists the spellings in use. The displays with those slugs must
  exist. The route names `veloti.me`, where v1 screens point, and `production.veloti.me`.
- **`www.veloti.me`.** `applications/velotime/www-redirect.yaml` sends every `www.veloti.me` request to
  `https://veloti.me` with a 301, keeping the path and query. external-dns publishes the `www` record from that route
  (it only skips the bare `veloti.me`), and the certificate validates `www.veloti.me` over DNS-01 with the apex.
- **Keycloak.** Two instances, tracing sampled at 10%.
- **Telemetry.** Same destination as development; the gateway collector upserts
  `deployment.environment.name=production` on every signal (development upserts `development`), and the node, cluster and database collectors export
  through it.
- **Metrics API.** The shared infrastructure layer installs
  [metrics-server](infrastructure/metrics-server/) in `kube-system`, which serves `metrics.k8s.io` for
  `kubectl top` and CPU/memory autoscaling. UpCloud Managed Kubernetes does not ship one, and its kubelet serving
  certificates have no IP SANs, so it runs with `--kubelet-insecure-tls`. It runs two replicas on different
  nodes with a disruption budget of one available, so `kubectl top` and autoscaling survive a node drain. Development
  deletes it in its infrastructure overlay.
- **Platform.** No CPU trims for KEDA, Keycloak operator or OpenTelemetry operator. The Cilium values are copied
  from development: compare them with the production cluster's preinstalled release
  (`helm -n kube-system get values cilium`) before the first reconcile.

#### Existing development cluster: staged ownership handoff

**Do not deploy the final layout directly to an existing installation.** Moving
child Kustomizations out of the sync root changes their inventory owner; splitting
secret components also changes ownership of two ExternalSecrets. Pruning can
otherwise delete those objects and cascade into workloads, client finalizers, or
generated Secrets even though their rendered configuration is unchanged.

Use the [Flux resource-move procedure](https://fluxcd.io/flux/faq/#how-can-i-safely-move-resources-from-one-dir-to-another)
in separately reviewed intermediate Git revisions, against an explicitly selected
development context:

1. Before moving files, add
   `kustomize.toolkit.fluxcd.io/prune: disabled` annotations to **all 29 existing
   component Flux Kustomizations** and the two root-owned GitRepositories
   (`gateway-api` and `keycloak-operator-resources` in `flux-system`), plus the `external-dns-azure-config`
   ExternalSecret in `external-dns` and the `keycloak-bootstrap-admin`
   ExternalSecret in `keycloak`. Commit and reconcile the old layout. Verify the
   annotations are present on every affected live object without printing Secret
   contents.
2. Deploy an intermediate revision of the new layout that **retains those
   annotations at the destinations**. Do not remove protections in the same
   revision as the move. Keep object names/namespaces and pod templates unchanged.
   The annotations prevent old inventory pruning while new owners adopt them.
3. Reconcile and inspect the sync root and the three layer inventories, then the
   affected component inventories. Require the root to own only its FluxInstance
   and three layer definitions; each component must appear in exactly one layer.
   Require infrastructure to own both moved GitRepository sources,
   `external-dns-secrets` to own the DNS ExternalSecret, and
   `keycloak-bootstrap-secrets` to own the bootstrap ExternalSecret. Reconcile
   their old owners (`external-secrets-crs` and `keycloak-realm-secrets`) and verify
   those old inventories no longer contain the moved ExternalSecrets. Use
   `flux tree kustomization <name> -n flux-system` to inspect ownership.
4. Verify all layers/children are Ready, protected objects have no deletion
   timestamp, generated Secrets still exist, and no workload or bootstrap Job was
   replaced. Stop and investigate any pruning, adoption, or readiness failure;
   never delete a realm, client, database, or credential to force this move.
5. Only after the old inventories have released every moved object, remove the
   temporary annotations in a final revision (the steady-state layout in this
   repository). Reconcile and verify normal pruning and ownership again.

The handoff is an operational procedure, not performed by rendering tests or
automatically by this refactor. Verify live layer readiness, Keycloak realm/client
status and application authentication afterward; do not run user-data migrations
solely to validate the layout change.

#### Existing cluster: Keycloak database secret ownership handoff

If `keycloak` currently owns the `keycloak-db-secret` ExternalSecret, do not
deploy its move into `keycloak-db-grant` directly. Its `creationPolicy: Owner`
means pruning the ExternalSecret can also delete the generated database Secret.
Use separately reviewed intermediate Git revisions and an explicitly selected
cluster context, following the same resource-move procedure above:

1. In the old layout, add the annotation
   `kustomize.toolkit.fluxcd.io/prune: disabled` to the `keycloak-db-secret`
   ExternalSecret in `keycloak`. Reconcile its current `keycloak` owner and verify
   the live annotation before moving the manifest. If the owner cannot reconcile,
   stop and resolve the prerequisite failure rather than deploying an
   unprotected move.
2. Move the ExternalSecret into `keycloak-db-grant`, retaining that annotation at
   its destination. Keep the ExternalSecret's identity and spec, the generated
   Secret name, and the grant Job's pod template unchanged.
3. Reconcile `keycloak-db-grant`, then the old `keycloak` owner. Inspect both
   inventories using `flux tree kustomization <name> -n flux-system`: the grant
   component must own the ExternalSecret and the Keycloak inventory must no
   longer contain it. Verify the ExternalSecret is Ready, has no deletion
   timestamp, the generated Secret still exists, and the grant and Keycloak
   components are Ready. Do not print Secret contents.
4. Only after the old inventory has released the ExternalSecret, remove the
   temporary annotation in a final revision and reconcile again. Stop and
   investigate any pruning, adoption, or readiness failure; do not delete the
   Secret, database, or credentials to force the handoff.

Fresh installations can use the final layout directly. Offline layout tests
verify ownership and dependencies, not safe live inventory transfer or database
connectivity.

### Development Keycloak Realm And Clients

The development realm is initialized by
[`keycloak-realm`](applications/keycloak-realm/keycloakrealmimport.yaml),
configured by its [development overlay](clusters/development/applications/keycloak-realm/).
It imports realm settings, roles, shared token scopes, a public-client PKCE policy,
and the public WebUI client, but no users. The baseline is the application's
[`velotime-realm.json`](https://github.com/asbjorjo/VeloTimer/blob/8e5b046df98666355d2351e157e794854b79135b/config/keycloak/realms/velotime-realm.json),
without its test account or wildcard redirects. Built-in scopes are explicitly
preserved alongside `velotime:all`; the shared scope supplies the exact API audience
`https://development.veloti.me`, subject, realm roles and client-role claims even
when a service requests a token without specifying scopes.

[`keycloak-clients`](applications/keycloak-clients/kustomization.yaml)
manages the service clients separately using the operator's
`KeycloakOIDCClient` v2alpha1 API.
The pinned Keycloak/operator release is `26.7.4`. Client management requires the
**experimental** `client-admin-api:v2` feature, enabled in the Keycloak CR.

| Client ID | Flow | Vault Secret |
| --- | --- | --- |
| `velotime.webui` | Public authorization code with S256 PKCE | None |
| `velotime.statistics.processor` | Client credentials | `velotime-statistics-secret` |
| `velotime.webui.directory` | Client credentials | `velotime-webui-directory-secret` |
| `velotime.export.api` | Client credentials with the pod's service account token (`velotime-module-export-api`) | None |

The WebUI only allows `https://development.veloti.me/signin-oidc` and
`https://development.veloti.me/signout-callback-oidc` redirects, with
`https://development.veloti.me` as its web origin. Its authority is
`https://auth.development.veloti.me/realms/velotime`. Implicit and password grants
are disabled. Processor accounts receive no administrator roles.
The `velotime.webui.directory` account receives the `velotime-user-directory` composite realm role
(`realm-management` `view-users`/`query-users`); the WebUI reads it as `USER_DIRECTORY_CLIENT_SECRET` to show owner
names and grant access by email, after checking VeloTimer's own access policies.
Google, Facebook and Strava identity providers are reconciled separately as described
below. SMTP is not provisioned here.

The WebUI client is initialized by the realm import, not continuously reconciled
as a `KeycloakOIDCClient`. Realm imports skip existing realms, so changing this
definition does not update an already deployed realm. Before deploying this move
to an existing environment, arrange an explicit ownership handoff for the existing
`velotime.webui` client: verify its settings in Keycloak and the operator's deletion
behavior before allowing Flux to prune the old CR. Do not delete the realm to
re-run the import.

#### VeloTime Sign-in Theme

The sign-in, registration and password pages use the `velotime` login theme from VeloTimer
(`src/Keycloak.Theme`). It ships in the `ghcr.io/asbjorjo/velotime-keycloak:<version>` image, which every VeloTimer
release publishes: the Keycloak base image of the same version as the operator, plus the theme. A cluster opts in by
setting `spec.image` to that image and `spec.startOptimized: false` (the image is not pre-built with `kc.sh build`) in
its Keycloak patch; the development cluster follows develop's alpha images, production takes a stable release's image.
Keep the image's Keycloak version on the operator's version when either moves.

The `keycloak-realm-settings` CronJob (in `keycloak-admin-bootstrap`) sets the realm's display name to VeloTime,
selects the `velotime` login theme and enables English and Norwegian bokmål (`en`, `nb`) every 15 minutes, on new
and existing realms. While Keycloak runs an image without the theme, it leaves the theme unchanged. The same job sets
the session lifetimes: "Remember me" on the login page keeps the Keycloak session for 14 idle days (30 days at most),
and offline sessions (the WebUI's refresh token behind its 30-day sliding sign-in cookie) last 30 idle days. Without
"Remember me", the Keycloak defaults stay (30 minutes idle, 10 hours at most).

#### Google, Facebook And Strava Login

The `keycloak-admin-bootstrap` component includes a `keycloak-social-logins`
CronJob that reconciles the `google`, `facebook` and `strava` aliases every five minutes.
It works for both new and existing `velotime` realms without deleting or
reimporting the realm. All three providers appear on the login screen, use the
built-in `first broker login` flow and do not automatically
trust provider email addresses or store provider tokens. Existing-account linking
retains Keycloak's default verification requirements.

Google and Facebook request email access. Strava has no OpenID Connect support,
so `strava` is a generic **OAuth v2** provider (`providerId` `oauth2`) with
Strava's authorize, token and athlete (`/api/v3/athlete`) endpoints, scope
`read`, and the athlete `id` as the user ID (`username`, `firstname`, `lastname`
map to the profile). Strava never returns an email address, so first broker
login asks the user for one. The Strava login does not store tokens; Strava
uploads use a separate export consent through the same Strava app, not this
provider.

Before deploying, create real OAuth applications in Google Cloud, Meta's
developer console and Strava (<https://www.strava.com/settings/api>) and populate these six secrets in the development Azure Key
Vault (these are externally issued credentials, not Terraform-generated values):

| Provider | Client ID / app ID vault secret | Client / app secret vault secret | Authorized redirect URI |
| --- | --- | --- | --- |
| Google | `keycloak-google-client-id` | `keycloak-google-client-secret` | `https://auth.development.veloti.me/realms/velotime/broker/google/endpoint` |
| Facebook | `keycloak-facebook-client-id` | `keycloak-facebook-client-secret` | `https://auth.development.veloti.me/realms/velotime/broker/facebook/endpoint` |
| Strava | `keycloak-strava-client-id` | `keycloak-strava-client-secret` | `https://auth.development.veloti.me/realms/velotime/broker/strava/endpoint` |

Configure the Google consent screen/audience and Meta app domains, Facebook Login
and app mode/review requirements for the users who should sign in. Strava does not
hold redirects to the app's **Authorization Callback Domain** (the field is
informational), so one Strava app serves sign-in and session export in every
environment, and both share its athlete limit. Development or testing apps may
restrict login to explicitly listed testers.

External Secrets copies these values into `keycloak-social-logins` in the
`keycloak` namespace. Missing vault values prevent that ExternalSecret from
becoming Ready and block the bootstrap Kustomization and its dependents; provision
them before rollout. Rotation is picked up on the next scheduled run after the
one-hour ExternalSecret refresh. Each run writes the vault secret even when
Keycloak masks the stored value. Only these three aliases are managed; other
providers and additional provider configuration are preserved. An existing,
hand-configured `strava` provider is adopted when it is an OAuth v2 provider
(existing user links keep working because the user ID is the athlete `id`); if it
was created as another provider type the run fails without touching it, so
recreate it as OAuth v2 first (deleting a provider removes its user links). Removing the
CronJob does not delete the providers. Do not edit managed fields in the Admin UI;
the next run restores them.

**Existing installations require a one-time permission grant before rollout:**
using an independently authorized master-realm administrator, select the
`velotime-operator` client in `master`, then its service-account role mappings.
Grant the **master realm's `velotime-realm` client's**
`manage-identity-providers` role. This is scoped to the `velotime` realm; do not
grant `realm-admin` or master administration. The operator cannot grant itself this
role after temporary bootstrap access has been removed. New installations receive
the role automatically. The changed scripts replace the bootstrap Job; its
permission verification must pass, so grant the role before deploying this change.

The first scheduled run occurs within five minutes after deployment. Check the
ExternalSecret is Ready and the CronJob's latest Job succeeds; CronJob creation
alone does not confirm that provider reconciliation succeeded. Failures are
reported in Job status and sanitized logs, including HTTP status for API errors.
Then test both login buttons with authorized test accounts, including existing
account linking. No live OAuth credentials or login tests are run by repository
unit tests.

#### Atmospheric conditions (MET Norway)

VeloTimer's Conditions service (`module-conditions-api`) fetches MET Norway's Locationforecast for facilities with a
map pin. MET's terms require a contact (an e-mail address or URL) in the User-Agent; both repositories are public,
so the contact lives only in Key Vault. Its `module-conditions-api` ExternalSecret reads the usual database and cache
credentials and:

| Vault secret | Source |
| --- | --- |
| `velotime-met-contact` | The contact for MET's User-Agent (set by hand in each cluster's vault **before** this ExternalSecret syncs; the fetcher stays off while it is empty) |
| `velotime-azure-conditions-api-client-id`, `velotime-azure-tenant-id` | `terraform/identity`: the managed identity that receives track sensor readings from `velotime-timing` |
| `velotime-frost-client-id` | A MET Frost client id for station observations (register at https://frost.met.no/auth/requestCredentials.html; set by hand **before** this ExternalSecret syncs; to keep observations off, set `module-conditions-api.frost.enabled: false` in the cluster's HelmRelease values, since Key Vault cannot hold an empty value) |

The pods need egress to `https://api.met.no` and `https://frost.met.no`. The migration uses `velotime-migration-database` like the other domains.

Both clusters run it from VeloTimer 2.12.0: the ExternalSecret, `existingSecret` and `conditions` migration domain are
in the shared bases, and each cluster's HelmRelease patch sets the Service Bus identity (production: 2 replicas,
192Mi / 512Mi). `velotime-secrets` is a Flux Kustomization with `wait: true` that the `velotime` release depends on,
so an ExternalSecret that can't sync (a missing vault key) stalls the release: create the vault keys first.

Track sensors (VeloTimer `docs/atmospheric-conditions-plan.md`, phase 4): agents send `AtmosphericReadingV1`, the
Timing processor forwards `FacilityAtmosphericReadingV1` on `velotime-timing`, and the Conditions API consumes it from
subscription `conditions` through its Keycloak-brokered managed identity (`velotime.azure.conditions-api`, Data
Receiver; `conditions-api` in `development.tfvars`). The development topology patch carries both rules. Apply
Terraform before Flux picks up the ExternalSecret change, or the missing vault key stalls the release. Production has the
same identity (`conditions-api` in `production.tfvars`, federated in the production `keycloak-azure-federation`
patch), created ahead of the chart bump that brings the Conditions module so its vault key exists first.

#### Strava Session Export

VeloTimer's Export service (`module-export-api`) sends riders' sessions to Strava with a consent of its own,
separate from Strava sign-in but through the same Strava app. Its `module-export-api` ExternalSecret reads the
database credentials (through the PgBouncer pool; its migration uses `velotime-migration-database`) and:

| Vault secret | Source |
| --- | --- |
| `keycloak-strava-client-id` | The Strava app's Client ID (set by hand, shared with sign-in) |
| `keycloak-strava-client-secret` | The Strava app's Client Secret (set by hand, shared with sign-in) |
| `velotime-strava-webhook-verify-token` | Generated by `terraform/keyvault`; also the secret last path segment of the webhook URL |
| `velotime-export-key-ring-key` | Generated by `terraform/keyvault`; encrypts the key ring that protects riders' Strava tokens (replacing it means riders reconnect) |

The redirect URI is `https://development.veloti.me/export/strava/callback` in development and
`https://veloti.me/export/strava/callback` in production, the main WebUI host since the v1 cut-over (HelmRelease
patches). Production runs two replicas: the upload queue and Strava's rate-limit pause live in the
`export` schema. Production's Strava sign-in is set up by hand in Keycloak (no social-login CronJob there), so check
that its vault holds the two `keycloak-strava-*` secrets. Missing vault values keep the ExternalSecret from becoming Ready and block the `velotime-secrets`
Kustomization and the release, so create them (and apply `terraform/keyvault`) before rollout.

After the first rollout, create Strava's push subscription once, so deauthorizations and deleted activities reach
VeloTime (the WebUI forwards `/webhooks/strava/<key>` to the Export API, which ignores events without the right key):

```bash
curl -X POST https://www.strava.com/api/v3/push_subscriptions \
  -F client_id=<client id> -F client_secret=<client secret> \
  -F callback_url=https://<WebUI host>/webhooks/strava/<velotime-strava-webhook-verify-token> \
  -F verify_token=<velotime-strava-webhook-verify-token>
```

Optionally set the returned `id` as `module-export-api.strava.webhookSubscriptionId` so events for any other
subscription are ignored.

Strava allows one push subscription per app, so with one app only one environment gets these events: point it at
production. Development then learns of a deauthorization when its next token refresh fails and shows the rider
"reconnect needed"; an activity deleted on Strava stays marked as sent there.

#### First Deployment Prerequisites

The core `terraform/` deployment automatically generates all three application
client secrets above and these two additional, independent credentials in each
environment's Azure Key Vault before Flux bootstrap runs:

- `keycloak-bootstrap-admin-client-secret`: temporary master-realm bootstrap service account.
- `keycloak-operator-client-secret`: permanent operator service account.

Each credential is a separate 32-character alphanumeric `random_password`, retained
in OpenTofu state across applies. No manual secret generation or Keycloak Admin UI
interaction is needed for a fresh installation once GitHub/Azure authentication
and External Secrets access are configured. These credentials are sensitive state
data; restrict access to the state bucket and never expose their values in logs.

The vault resources seed values only on creation (`ignore_changes = [value]`), so
later applies do not undo coordinated credential rotation. Replacing a random
resource alone does not rotate an existing vault secret or Keycloak account.

**Existing installations:** before applying this change, import each of the five
existing vault secrets into the core deployment's matching resource address,
`module.keyvault.azurerm_key_vault_secret.keycloak_client["<secret-name>"]`, using
its Azure Key Vault secret identifier. Use the explicitly selected environment's
backend and variable file, following the backend setup above. Imported values are
preserved even though the new random resources generate unused initial values.
Review the environment's plan to ensure no existing credential is replaced; do
not delete/recreate secrets to resolve ownership conflicts. Importing secrets does
not provision missing admin accounts in an already-initialized Keycloak database.

In the services layer, `keycloak-bootstrap-secrets` mirrors the temporary bootstrap
credential into the `keycloak` namespace before Keycloak starts. In the applications
layer, `keycloak-realm-secrets` mirrors the permanent operator and application
client credentials into that namespace.
The bootstrap and permanent Kubernetes Secrets are `keycloak-bootstrap-admin`
and `keycloak-admin`, with fixed client IDs `velotime-bootstrap-admin` and
`velotime-operator` respectively. The operator reads `client-id`/`client-secret`
from `keycloak-admin`. Application workloads keep their existing secrets in
the `velotime` namespace; no secret values are committed to Git.

**This automatic bootstrap requires a new Keycloak database without a master realm.**
`spec.bootstrapAdmin.service` is ignored once the master realm exists. Do not delete
or reset an existing database to satisfy this requirement; use a separately reviewed
admin recovery/provisioning procedure for an already-initialized installation.

Flux first makes infrastructure Ready, then applies service-owned bootstrap
credentials and database grants before Keycloak. Once services are Ready, the
applications layer applies the realm import and realm/client secrets, then
`keycloak-admin-bootstrap`, then `keycloak-clients`. Application deployment and
migration wait for successful client reconciliation. The bootstrap Job uses the
temporary account to create the permanent account in `master`, granting only the
Velotime management client's `manage-clients`, `view-clients`, `manage-users`,
`view-users`, `manage-realm`, and `manage-identity-providers` roles. It grants no
master-realm administration or permission to create other realms. It verifies permanent API access before
deleting the temporary account. A retry works after cleanup using permanent
credentials; failed verification retains temporary access. Retained completed
Jobs are not periodically rerun. A changed bootstrap script replaces its Job via
the Flux force annotation; it must remain idempotent.

The operator account is not a human master administrator. Establish an independent,
secure recovery procedure before removing bootstrap access. If master administration
is later needed, follow Keycloak's
[admin recovery guide](https://www.keycloak.org/server/bootstrap-admin-recovery);
the recovery command requires all Keycloak nodes to be stopped.

The bootstrap Job uses separate Pods for retries (`restartPolicy: Never`) so
failed attempts retain their logs until the Job is replaced or deleted. Python
output is unbuffered; progress logs identify each access check and report HTTP
status without credentials or response bodies. Inspect failures with
`kubectl -n keycloak get pods -l job-name=keycloak-admin-bootstrap` and
`kubectl -n keycloak logs <pod-name>`. A failed Job is terminal; Flux's force
annotation replaces it when its pod template changes, not on every reconciliation.
If realm endpoints return 404 while the import CR still reports `Done=True`,
verify realm discovery directly: the import completion flag does not detect a
realm deleted after import. Restore or recreate that realm only through a
separately reviewed recovery procedure; restarting bootstrap does not restore
realm data.

#### Reconciliation And Verification

`KeycloakRealmImport` creates a realm only once: edits do not update an existing
realm or delete it. Keep the import CR managed by Flux to retain its completion
status and avoid recreating a tracked resource through manual cleanup. Changes to
realm settings (other than the separately reconciled social providers), policies,
scopes or composite roles after import need a separately reviewed update procedure,
not a realm deletion/reimport.

Client CR changes are reconciled by the operator. Referenced client secrets are
polled, allowing vault-backed secret rotation; coordinate this with the existing
application ExternalSecrets' one-hour refresh and workload restarts. Do not rotate
secrets in the Admin UI or mutate operator-managed clients through the Admin API.
The operator does not continuously detect external edits. **Removing a client CR
from Git deletes the live Keycloak client through Flux pruning and its finalizer.**

The permanent operator credential is different: changing its vault secret alone
does not rotate its master-realm client. The completed bootstrap Job does not run
on secret refresh. Coordinate that credential's rotation using an authorized admin
session, the vault value, and the operator; never remove the last working credential.
Keep the bootstrap secret available for retry mounts, but its deleted account
cannot authenticate. Changing it will not recreate an account in an existing master realm.

Run the vault credential tests with mocked Azure resources (no cloud access),
after `tofu -chdir=terraform init -backend=false -input=false`:

```sh
tofu -chdir=terraform test -filter=tests/keycloak_bootstrap.tftest.hcl
```

Run the bootstrap and social login safety tests with:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s applications/keycloak-admin-bootstrap -p '*_test.py' -v
```

Build the four new components separately as well as the development root. After
deployment to the explicitly selected development context, verify ExternalSecrets
are Ready, the realm import reports `Done=True`, the bootstrap Job is Complete,
and every client reports current `observedGeneration`, a nonempty `hash`, and
`HasErrors=False`. The Flux health expressions reject missing or stale client status.
Client readiness does not require `status.uuid`, which the operator may omit even
after successful reconciliation.
Check realm discovery at
`https://auth.development.veloti.me/realms/velotime/.well-known/openid-configuration`,
then test WebUI login/logout and fresh service tokens' exact issuer, audience,
subject and permitted/forbidden API operations. Never print secrets or tokens in
logs, and do not run user-data migrations solely as an authentication test.
