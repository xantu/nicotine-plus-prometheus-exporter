import queue
import threading
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer

import pynicotine
from pynicotine.events import events
from pynicotine.pluginsystem import BasePlugin

import prometheus_metrics

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class _MetricsHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Plugin(BasePlugin):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.settings = {
            "host": "127.0.0.1",
            "port": 9469,
            "scrape_timeout": 5,
            "detail_level": prometheus_metrics.DETAIL_LEVEL_NAMES[0],
        }
        self.metasettings = {
            "host": {
                "description": "Bind address for the /metrics endpoint (re-enable plugin to apply)",
                "type": "string",
            },
            "port": {
                "description": "TCP port for the /metrics endpoint (re-enable plugin to apply)",
                "type": "int",
                "minimum": 1024,
                "maximum": 65535,
            },
            "scrape_timeout": {
                "description": "Seconds to wait for the main thread to collect metrics",
                "type": "int",
                "minimum": 1,
                "maximum": 60,
            },
            "detail_level": {
                "description": "Collector detail level (per-file metrics can produce many series)",
                "type": "dropdown",
                "options": list(prometheus_metrics.DETAIL_LEVEL_NAMES),
            },
        }

        self._server = None
        self._server_thread = None
        self._main_thread = None
        self._total_conns = None
        self._logged_errors = set()

    def init(self):
        self._main_thread = threading.current_thread()
        events.connect("set-connection-stats", self._on_connection_stats)
        self._start_server()

    def disable(self):
        self._stop_server()

        try:
            events.disconnect("set-connection-stats", self._on_connection_stats)
        except ValueError:
            pass

    def shutdown_notification(self):
        self._stop_server()

    def _on_connection_stats(self, total_conns=0, **_unused):
        self._total_conns = total_conns

    def _start_server(self):
        self._stop_server()

        host = str(self.settings.get("host", "127.0.0.1")).strip() or "127.0.0.1"
        port = int(self.settings.get("port", 9469))

        try:
            self._server = _MetricsHTTPServer((host, port), self._build_handler_class())
        except OSError as error:
            self._server = None
            self.log("Failed to start Prometheus exporter on %s:%s: %s", (host, port, error))
            return

        self._server_thread = threading.Thread(
            target=self._server.serve_forever, name=f"{self.internal_name}-http", daemon=True)
        self._server_thread.start()
        self.log("Prometheus exporter listening on http://%s:%s/metrics", (host, port))

    def _stop_server(self):
        if self._server is None:
            return

        try:
            self._server.shutdown()
            self._server.server_close()
        finally:
            self._server = None

        if self._server_thread is not None and self._server_thread.is_alive():
            self._server_thread.join(timeout=2)

        self._server_thread = None

    def _collect(self):
        families, errors = prometheus_metrics.collect(
            self.core, self.config, version=pynicotine.__version__, total_conns=self._total_conns,
            detail_level=prometheus_metrics.parse_detail_level(self.settings.get("detail_level")))

        for section, error in errors:
            # Avoid flooding the log on every scrape
            key = (section, repr(error))
            if key not in self._logged_errors:
                self._logged_errors.add(key)
                self.log("Collector section '%s' failed: %s", (section, error))

        return prometheus_metrics.render(families)

    def _call_main_thread(self, callback, timeout):
        # Core state is owned by the main thread; never read it from the HTTP thread
        if threading.current_thread() is self._main_thread:
            return callback()

        result_queue = queue.Queue(maxsize=1)

        def run_callback():
            try:
                result_queue.put((True, callback()))
            except Exception as error:  # pylint: disable=broad-except
                result_queue.put((False, error))

        events.invoke_main_thread(run_callback)

        try:
            success, payload = result_queue.get(timeout=timeout)
        except queue.Empty as error:
            raise TimeoutError("Timed out waiting for main thread") from error

        if success:
            return payload

        raise payload

    def _build_handler_class(self):
        plugin = self

        class MetricsHandler(BaseHTTPRequestHandler):
            server_version = "NicotinePrometheusExporter/1.0"

            def do_GET(self):
                path = self.path.split("?", 1)[0]

                if path == "/metrics":
                    try:
                        body = plugin._call_main_thread(
                            plugin._collect, timeout=int(plugin.settings.get("scrape_timeout", 5)))
                    except TimeoutError as error:
                        return self._send(503, str(error) + "\n")
                    except Exception as error:  # pylint: disable=broad-except
                        plugin.log("Metrics scrape failed: %s", (error,))
                        return self._send(500, "internal error\n")
                    return self._send(200, body, CONTENT_TYPE)

                if path == "/health":
                    return self._send(200, "ok\n")

                if path == "/":
                    return self._send(200, '<html><body><a href="/metrics">Metrics</a></body></html>\n',
                                      "text/html; charset=utf-8")

                return self._send(404, "not found\n")

            def _send(self, status_code, body, content_type="text/plain; charset=utf-8"):
                data = body.encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, _format, *_args):
                return

        return MetricsHandler
