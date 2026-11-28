"""Small Prometheus exporter for host RAPL counters.

The values are cumulative hardware-domain counters. They are not per-pod energy
and must not be added to overlapping whole-node measurements.
"""

from __future__ import annotations

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


POWER_CAP = Path(os.environ.get("POWER_CAP_ROOT", "/host/sys/class/powercap"))


def escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def observations() -> list[tuple[str, str, float, float]]:
    result = []
    for energy_path in sorted(POWER_CAP.glob("**/energy_uj")):
        name_path = energy_path.parent / "name"
        range_path = energy_path.parent / "max_energy_range_uj"
        if not name_path.exists() or not range_path.exists():
            continue
        try:
            result.append(
                (
                    str(energy_path.parent.relative_to(POWER_CAP)),
                    name_path.read_text().strip(),
                    float(energy_path.read_text().strip()) / 1_000_000.0,
                    float(range_path.read_text().strip()) / 1_000_000.0,
                )
            )
        except (OSError, ValueError):
            continue
    return result


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/healthz":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok\n")
            return
        if self.path != "/metrics":
            self.send_error(404)
            return
        lines = [
            "# HELP ecocontinuum_rapl_energy_joules_total Cumulative host RAPL energy by hardware domain.",
            "# TYPE ecocontinuum_rapl_energy_joules_total counter",
            "# HELP ecocontinuum_rapl_max_energy_range_joules Hardware counter range used to resolve wraps.",
            "# TYPE ecocontinuum_rapl_max_energy_range_joules gauge",
        ]
        for path, domain, joules, maximum_joules in observations():
            lines.append(f'ecocontinuum_rapl_energy_joules_total{{path="{escape(path)}",domain="{escape(domain)}"}} {joules}')
            lines.append(f'ecocontinuum_rapl_max_energy_range_joules{{path="{escape(path)}",domain="{escape(domain)}"}} {maximum_joules}')
        body = ("\n".join(lines) + "\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


ThreadingHTTPServer(("0.0.0.0", 9108), Handler).serve_forever()
