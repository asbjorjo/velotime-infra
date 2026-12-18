import importlib.util
import json
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "clusters" / "production" / "database-opentelemetry-collector" / "upcloud_lb_exporter.py"
spec = importlib.util.spec_from_file_location("upcloud_lb_exporter", SCRIPT)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)

LOAD_BALANCERS = [{"uuid": "0aded5c1-0000", "name": "lb-gateway", "plan": "essentials",
                   "operational_state": "running"}]
METRICS = {
    "frontends": [{
        "name": "https", "created_at": "2026-12-18T10:00:00Z", "updated_at": "2026-12-18T10:01:00Z",
        "current_sessions": 12, "request_rate": 3, "total_http_requests": 1000,
        "total_http_responses_2xx": 950, "total_http_responses_5xx": 2, "total_request_bytes": 4096,
    }],
    "backends": [{
        "name": "web", "avg_server_response_time_ms": 250, "total_server_aborted": 1,
        "members": [{"name": "node-1", "status": "UP", "check_status": "L7OK", "check_http_code": 200,
                     "total_failed_checks": 3}],
    }],
}


def fake_get(path, token):
    assert token == "token"
    if path.startswith("/load-balancer?"):
        assert path == "/load-balancer?label=ccm_cluster_id%3Dcluster"
        return LOAD_BALANCERS
    assert path == "/load-balancer/0aded5c1-0000/metrics"
    return json.loads(json.dumps(METRICS))


class UpCloudLoadBalancerExporterTest(unittest.TestCase):
    def collect(self, get=fake_get):
        with mock.patch.object(exporter, "get_json", side_effect=get):
            return exporter.collect("token", "ccm_cluster_id=cluster")

    def test_maps_api_totals_to_prometheus_metrics(self):
        text = self.collect()
        lb = 'load_balancer="lb-gateway"'
        for line in (
            "# TYPE upcloud_lb_frontend_http_requests_total counter",
            f'upcloud_lb_frontend_http_requests_total{{{lb},frontend="https"}} 1000',
            f'upcloud_lb_frontend_http_responses_total{{{lb},frontend="https",code_class="2xx"}} 950',
            f'upcloud_lb_frontend_http_responses_total{{{lb},frontend="https",code_class="5xx"}} 2',
            f'upcloud_lb_frontend_request_bytes_total{{{lb},frontend="https"}} 4096',
            "# TYPE upcloud_lb_frontend_current_sessions gauge",
            f'upcloud_lb_frontend_current_sessions{{{lb},frontend="https"}} 12',
            f'upcloud_lb_backend_avg_server_response_time_seconds{{{lb},backend="web"}} 0.25',
            f'upcloud_lb_backend_server_aborted_total{{{lb},backend="web"}} 1',
            f'upcloud_lb_member_status{{{lb},backend="web",member="node-1",status="UP"}} 1',
            f'upcloud_lb_member_check_http_code{{{lb},backend="web",member="node-1"}} 200',
            f'upcloud_lb_member_failed_checks_total{{{lb},backend="web",member="node-1"}} 3',
            "upcloud_lb_load_balancers 1",
            "upcloud_lb_scrape_success 1",
        ):
            with self.subTest(line=line):
                self.assertIn(line + "\n", text)
        self.assertNotIn("created_at", text)
        # One HELP/TYPE header per metric name.
        self.assertEqual(text.count("# TYPE upcloud_lb_frontend_http_responses_total "), 1)

    def test_api_failure_reports_scrape_failure_instead_of_erroring(self):
        def failing(path, token):
            raise OSError("connection refused")

        with self.assertLogs(level="ERROR"):
            text = self.collect(failing)
        self.assertIn("upcloud_lb_scrape_success 0\n", text)

    def test_label_values_are_escaped(self):
        self.assertEqual(exporter.format_labels({"a": 'x"y\\z'}), '{a="x\\"y\\\\z"}')


if __name__ == "__main__":
    unittest.main()
