# Grafana dashboards

Dashboards for the Grafana on the monitoring host (monitor.ajjg.no). They are not part of any Flux build: import them
by hand (Dashboards → New → Import, upload the JSON) or point the monitoring host's file provisioning at this folder.
Re-importing with the same `uid` overwrites the existing dashboard.

| Dashboard | uid | What it answers |
| --- | --- | --- |
| [velotime-service-health.json](dashboards/velotime-service-health.json) | `velotime-service-health` | Is production up, fast and error-free, and if not, which layer: edge traffic, the gateway load balancer, internal APIs, messaging and recompute, PostgreSQL/PgBouncer, Valkey, Kubernetes, .NET runtime, Keycloak, logs and telemetry |

The dashboard expects the datasource uids `prometheus`, `loki` and `tempo`, and filters everything on
`deployment_environment_name="$env"` (the `env` variable defaults to `production`; `development` works for most
panels, but the node, cluster and database collectors only run in production).

Panels that show no data yet, and why:

- **Outbox (Timing/Statistics), dead letters, recompute backlog, live hint latency**: these are VeloTime's own meters.
  They need `OTEL_DOTNET_AUTO_METRICS_ADDITIONAL_SOURCES=VeloTime.*` on the
  [Instrumentation](../../applications/velotime-instrumentation/instrumentation.yaml), which only reaches a pod when it
  is recreated.
- **Service Bus message handling**: Tempo span metrics carry no environment label, so development and production are
  summed together until the monitoring host's Tempo metrics generator adds `deployment.environment.name`.
- **Gateway load balancer (UpCloud)**: empty until the `upcloud-lb-metrics-token` vault secret exists (velotime-infra
  README: Production load balancer metrics). The backend and member panels depend on field names UpCloud's API
  returns; check them against the first real data.
- **Restarts, deployments short of desired, failed job pods**: empty tables mean nothing is wrong.
