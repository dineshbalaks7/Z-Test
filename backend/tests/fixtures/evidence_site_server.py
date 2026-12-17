"""Controlled local HTTP + HTML test site fixture for Module 9 evidence collection integration tests."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time


@dataclass
class EvidenceSiteState:
    polling_hits: int = 0
    unexpected_500_hits: int = 0
    expected_400_hits: int = 0


def _build_handler(state: EvidenceSiteState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            _ = (format, args)

        def _send_html(self, code: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, code: int, payload: dict[str, object]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/":
                self._send_html(
                    200,
                    """<!doctype html>
<html>
<head><title>Z-Test Evidence Portal</title></head>
<body>
  <h1>Evidence Test Portal</h1>
  <nav>
    <a href="/secure-form" data-testid="nav-secure">Secure Form</a>
    <a href="/evolved" data-testid="nav-evolved">Evolved Flow</a>
    <a href="/telemetry-lab" data-testid="nav-lab">Telemetry Lab</a>
    <a href="/api/redir" data-testid="nav-redir">Redirect Target</a>
  </nav>
</body>
</html>""",
                )
            elif path == "/secure-form":
                self._send_html(
                    200,
                    """<!doctype html>
<html>
<head><title>Secure Form</title></head>
<body>
  <h1>Account Credentials Form</h1>
  <form id="cred-form">
    <label for="acct-user">Account User</label>
    <input id="acct-user" name="username" type="text" placeholder="Enter user" />
    <label for="acct-pass">Account Password</label>
    <input id="acct-pass" name="password" type="password" placeholder="Password" />
    <button type="button" data-testid="save-contradictory-btn" onclick="submitContradictory()">
      Save Settings
    </button>
    <button type="button" data-testid="bad-req-btn" onclick="submitBad()">
      Validate Negative
    </button>
  </form>
  <div data-testid="save-banner"></div>
  <div data-testid="neg-banner"></div>
  <script>
    function submitContradictory() {
      fetch('/api/save-contradictory', {method: 'POST', headers: {'Authorization': 'Bearer top_secret_jwt_abc'}})
        .then(() => {
          document.querySelector('[data-testid="save-banner"]').textContent = 'Settings Saved OK';
        });
    }
    function submitBad() {
      fetch('/api/validate-bad', {method: 'POST'})
        .then(r => {
          document.querySelector('[data-testid="neg-banner"]').textContent = 'Validation HTTP ' + r.status;
        });
    }
  </script>
</body>
</html>""",
                )
            elif path == "/telemetry-lab":
                self._send_html(
                    200,
                    """<!doctype html>
<html>
<head><title>Telemetry Lab</title></head>
<body>
  <h1>Console and Network Telemetry Lab</h1>
  <button type="button" data-testid="emit-telemetry-btn" onclick="emitAll()">
    Emit Telemetry
  </button>
  <div data-testid="lab-done">Idle</div>
  <script>
    function emitAll() {
      console.info('lab info initialized');
      console.log('duplicate warning test preparing');
      console.warn('Repeating deprecation notice');
      console.warn('Repeating deprecation notice');
      console.error('Console failure bearer Bearer sk-secretkey999999999999');
      fetch('/api/heartbeat');
      fetch('http://127.0.0.1:1/unreachable-endpoint').catch(() => {});
      document.querySelector('[data-testid="lab-done"]').textContent = 'Emitted';
      setTimeout(() => { throw new Error('Unhandled telemetry uncaught boom'); }, 10);
    }
  </script>
</body>
</html>""",
                )
            elif path == "/evolved":
                self._send_html(
                    200,
                    """<!doctype html>
<html>
<head><title>Evolved Confirm Page</title></head>
<body>
  <h1>Confirm Profile Update</h1>
  <form id="evolve-form">
    <button type="button" data-testid="evolved-submit-btn" onclick="finish()">
      Confirm Profile Update
    </button>
  </form>
  <div data-testid="evolve-status">Pending</div>
  <script>
    function finish() {
      document.querySelector('[data-testid="evolve-status"]').textContent = 'Profile Updated';
    }
  </script>
</body>
</html>""",
                )
            elif path == "/api/redir":
                self.send_response(302)
                self.send_header("Location", "/final-dest")
                self.end_headers()
            elif path == "/final-dest":
                self._send_html(200, "<html><head><title>Redirect Complete</title></head><body><h1>Reached Final Destination</h1></body></html>")
            elif path == "/api/heartbeat":
                state.polling_hits += 1
                self._send_json(200, {"alive": True, "hits": state.polling_hits})
            elif path == "/api/slow":
                time.sleep(0.3)
                self._send_json(200, {"slow": True})
            else:
                self._send_html(404, "<html><body>Not Found</body></html>")

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/save-contradictory":
                state.unexpected_500_hits += 1
                self._send_json(500, {"error": "Internal backend failure", "secret": "gsk_supersecret1234567890"})
            elif path == "/api/validate-bad":
                state.expected_400_hits += 1
                self._send_json(400, {"error": "Validation rejected negative input"})
            else:
                self._send_json(404, {"error": "unknown endpoint"})

    return Handler


@contextmanager
def run_evidence_test_site() -> Iterator[tuple[str, EvidenceSiteState]]:
    state = EvidenceSiteState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _build_handler(state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
