"""Prometheus exporter for UpCloud managed load balancer metrics (README: Production load balancer metrics).

Each scrape lists the load balancers that carry LOAD_BALANCER_LABEL (the cloud controller labels the ones it creates
with ccm_cluster_id=<cluster UUID>), reads GET /1.3/load-balancer/{uuid}/metrics for each and returns the totals in
the Prometheus text format. Nothing is kept between scrapes. Standard library only, so it runs on the stock Python
image from a ConfigMap.

Naming, per frontend, backend and member: total_http_responses_<class> -> <scope>_http_responses_total{code_class},
total_<x> -> <scope>_<x>_total (counter), <x>_ms -> <scope>_<x>_seconds (gauge, SI), other numbers -> <scope>_<x>
(gauge), text fields such as status -> <scope>_<x>{<x>="<value>"} 1.
"""

import json
import logging
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_URL = os.environ.get("UPCLOUD_API_URL", "https://api.upcloud.com/1.3")
PREFIX = "upcloud_lb"
SKIPPED_FIELDS = {"name", "created_at", "updated_at", "members"}
HTTP_RESPONSES = re.compile(r"^total_http_responses_(\w+)$")


class Metrics:
    """Collects samples by metric name so each name gets one HELP/TYPE header."""

    def __init__(self):
        self.families = {}

    def add(self, name, kind, help_text, labels, value):
        family = self.families.setdefault(name, {"kind": kind, "help": help_text, "samples": []})
        family["samples"].append((labels, value))

    def render(self):
        lines = []
        for name, family in self.families.items():
            lines.append(f"# HELP {name} {family['help']}")
            lines.append(f"# TYPE {name} {family['kind']}")
            for labels, value in family["samples"]:
                lines.append(f"{name}{format_labels(labels)} {format_value(value)}")
        return "\n".join(lines) + "\n"


def format_labels(labels):
    if not labels:
        return ""
    escaped = (
        f'{key}="{str(value).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34)).replace(chr(10), " ")}"'
        for key, value in labels.items()
    )
    return "{" + ",".join(escaped) + "}"


def format_value(value):
    if isinstance(value, float):
        return repr(value)
    return str(value)


def metric_name(text):
    return re.sub(r"[^a-zA-Z0-9_]", "_", text).lower()


def add_entity(metrics, scope, labels, entity):
    """Adds every metric field of one frontend, backend or member."""
    for field, value in entity.items():
        if field in SKIPPED_FIELDS or value is None:
            continue
        responses = HTTP_RESPONSES.match(field)
        if isinstance(value, bool):
            metrics.add(f"{PREFIX}_{scope}_{metric_name(field)}", "gauge",
                        f"UpCloud load balancer {scope} {field} (1 = true).", labels, int(value))
        elif isinstance(value, (int, float)):
            if responses:
                metrics.add(f"{PREFIX}_{scope}_http_responses_total", "counter",
                            f"HTTP responses sent by the {scope}, by status class.",
                            {**labels, "code_class": responses.group(1)}, value)
            elif field.startswith("total_"):
                metrics.add(f"{PREFIX}_{scope}_{metric_name(field[len('total_'):])}_total", "counter",
                            f"UpCloud load balancer {scope} {field}.", labels, value)
            elif field.endswith("_ms"):
                metrics.add(f"{PREFIX}_{scope}_{metric_name(field[:-len('_ms')])}_seconds", "gauge",
                            f"UpCloud load balancer {scope} {field}, in seconds.", labels, value / 1000)
            else:
                metrics.add(f"{PREFIX}_{scope}_{metric_name(field)}", "gauge",
                            f"UpCloud load balancer {scope} {field}.", labels, value)
        elif isinstance(value, str):
            key = metric_name(field)
            metrics.add(f"{PREFIX}_{scope}_{key}", "gauge",
                        f"UpCloud load balancer {scope} {field} (value in the {key} label).",
                        {**labels, key: value}, 1)


def add_load_balancer(metrics, load_balancer, payload):
    base = {"load_balancer": load_balancer.get("name") or load_balancer["uuid"]}
    metrics.add(f"{PREFIX}_info", "gauge", "One series per load balancer found, with its UUID, plan and state.",
                {**base, "uuid": load_balancer["uuid"],
                 "operational_state": load_balancer.get("operational_state", ""),
                 "plan": load_balancer.get("plan", "")}, 1)
    for frontend in payload.get("frontends") or []:
        add_entity(metrics, "frontend", {**base, "frontend": frontend.get("name", "")}, frontend)
    for backend in payload.get("backends") or []:
        labels = {**base, "backend": backend.get("name", "")}
        add_entity(metrics, "backend", labels, backend)
        for member in backend.get("members") or []:
            add_entity(metrics, "member", {**labels, "member": member.get("name", "")}, member)


def get_json(path, token):
    request = urllib.request.Request(
        f"{API_URL}{path}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def collect(token, label):
    metrics = Metrics()
    started = time.monotonic()
    success = 1
    try:
        query = urllib.parse.urlencode({"label": label}) if label else ""
        load_balancers = get_json(f"/load-balancer?{query}", token)
        if isinstance(load_balancers, dict):
            load_balancers = load_balancers.get("load_balancers") or []
        metrics.add(f"{PREFIX}_load_balancers", "gauge",
                    "UpCloud load balancers found by the label filter.", {}, len(load_balancers))
        if not load_balancers:
            logging.warning("no load balancer has label %s", label)
        for load_balancer in load_balancers:
            try:
                payload = get_json(f"/load-balancer/{load_balancer['uuid']}/metrics", token)
                add_load_balancer(metrics, load_balancer, payload)
            except Exception:  # One failing load balancer must not hide the others.
                success = 0
                logging.exception("metrics for load balancer %s failed", load_balancer.get("uuid"))
    except Exception:
        success = 0
        logging.exception("listing load balancers failed")
    metrics.add(f"{PREFIX}_scrape_success", "gauge",
                "1 when every UpCloud API call of this scrape succeeded.", {}, success)
    metrics.add(f"{PREFIX}_scrape_duration_seconds", "gauge",
                "Time spent calling the UpCloud API for this scrape.", {}, time.monotonic() - started)
    return metrics.render()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            body, status = b"ok\n", 200
        elif self.path == "/metrics":
            body = collect(os.environ["UPCLOUD_TOKEN"], os.environ.get("LOAD_BALANCER_LABEL", "")).encode()
            status = 200
        else:
            body, status = b"not found\n", 404
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # Keep probe and scrape requests out of the log.
        pass


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    if not os.environ.get("UPCLOUD_TOKEN"):
        sys.exit("UPCLOUD_TOKEN is not set")
    port = int(os.environ.get("PORT", "9101"))
    logging.info("serving UpCloud load balancer metrics on :%d for label %s",
                 port, os.environ.get("LOAD_BALANCER_LABEL", ""))
    ThreadingHTTPServer(("", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
