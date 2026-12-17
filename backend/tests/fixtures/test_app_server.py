"""Controlled local HTTP test application server for deterministic Playwright integration tests."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.parse import parse_qs, urlparse

_INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Z-Test Sandbox App</title>
  <style>
    body { font-family: sans-serif; padding: 20px; min-height: 1800px; }
    .hidden-box { display: none; }
  </style>
</head>
<body>
  <h1>Z-Test Controlled Sandbox</h1>
  <h2>Login Section</h2>

  <form id="login-form">
    <label for="username">Username</label>
    <input id="username" name="username" data-testid="username-input" placeholder="Enter username" required />

    <label for="password">Password</label>
    <input id="password" name="password" type="password" value="SuperSecretPassword123!" required />

    <input type="hidden" id="csrf-token" name="csrf_token" value="hidden_csrf_secret_999" />

    <button id="login-btn" type="submit" data-testid="login-submit">Sign In</button>
    <p id="login-status" role="status"></p>
  </form>

  <h2>Interactive Controls</h2>
  <div>
    <label for="notes">Notes</label>
    <input id="notes" data-testid="notes-input" placeholder="Add notes" />

    <label for="env-select">Environment</label>
    <select id="env-select" data-testid="env-select">
      <option value="staging">Staging</option>
      <option value="qa">QA</option>
      <option value="sandbox">Sandbox</option>
    </select>

    <label for="agree-box">Accept Terms</label>
    <input id="agree-box" type="checkbox" data-testid="agree-box" />

    <button id="disabled-btn" disabled>Disabled Action</button>
    <button id="key-btn" data-testid="key-btn">Key Target</button>
    <span id="key-status"></span>
  </div>

  <div>
    <button class="dup-btn">Duplicate Action</button>
    <button class="dup-btn">Duplicate Action</button>
  </div>

  <div>
    <button id="spawn-delayed" data-testid="spawn-delayed">Spawn Delayed</button>
    <div id="delayed-container"></div>
  </div>

  <div>
    <button id="dynamic-btn" data-testid="dynamic-btn">Dynamic Target</button>
    <button id="remove-dynamic" data-testid="remove-dynamic">Remove Dynamic</button>
  </div>

  <div>
    <button id="trigger-js-error" data-testid="trigger-js-error">Trigger JS Error</button>
    <button id="trigger-http-error" data-testid="trigger-http-error">Trigger HTTP Error</button>
    <button id="trigger-net-fail" data-testid="trigger-net-fail">Trigger Network Fail</button>
  </div>

  <nav>
    <a href="/next-page" data-testid="next-link">Next Page</a>
    <a href="/download" download="sample.txt" data-testid="download-link">Download Sample</a>
    <button id="popup-btn" data-testid="popup-btn">Open Popup</button>
  </nav>

  <script>
    document.getElementById('login-form').addEventListener('submit', (e) => {
      e.preventDefault();
      const user = document.getElementById('username').value.trim();
      const pass = document.getElementById('password').value;
      const status = document.getElementById('login-status');
      if (!user || !pass) {
        status.textContent = 'Username and password are required';
        return;
      }
      status.textContent = 'Signed in as ' + user;
    });

    document.getElementById('key-btn').addEventListener('keydown', (e) => {
      document.getElementById('key-status').textContent = 'Pressed: ' + e.key;
    });

    document.getElementById('spawn-delayed').addEventListener('click', () => {
      setTimeout(() => {
        const el = document.createElement('div');
        el.setAttribute('data-testid', 'delayed-banner');
        el.id = 'delayed-banner';
        el.textContent = 'Delayed Content Ready';
        document.getElementById('delayed-container').appendChild(el);
      }, 300);
    });

    document.getElementById('remove-dynamic').addEventListener('click', () => {
      const target = document.getElementById('dynamic-btn');
      if (target) target.remove();
    });

    document.getElementById('trigger-js-error').addEventListener('click', () => {
      console.warn('Sandbox warning message');
      console.error('Sandbox error Bearer secret_jwt_value_123');
      setTimeout(() => {
        throw new Error('Deliberate uncaught JS exception token=gsk_secretvalue12345');
      }, 10);
    });

    document.getElementById('trigger-http-error').addEventListener('click', () => {
      fetch('/api/fail-500').catch(() => {});
      fetch('/api/not-found').catch(() => {});
    });

    document.getElementById('trigger-net-fail').addEventListener('click', () => {
      fetch('http://127.0.0.1:1/unreachable').catch(() => {});
    });

    document.getElementById('popup-btn').addEventListener('click', () => {
      window.open('/next-page', '_blank');
    });
  </script>
</body>
</html>
"""

_NEXT_PAGE_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Z-Test Next Page</title></head>
<body>
  <h1>Next Page</h1>
  <p>Navigation target page.</p>
  <a href="/" data-testid="home-link">Back Home</a>
</body>
</html>
"""


class _SandboxHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return  # Suppress noisy stdout HTTP logs during pytest

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/":
            self._send_html(200, _INDEX_HTML)
        elif path == "/next-page":
            self._send_html(200, _NEXT_PAGE_HTML)
        elif path == "/subresource-blocked":
            self._send_html(
                200,
                "<!doctype html><html><head><title>Subresource Guard</title>"
                '<script src="http://169.254.169.254/metadata.js"></script>'
                '<script src="https://nonexistent.invalid/analytics.js"></script>'
                "</head><body><h1>Main Content Loaded</h1></body></html>",
            )
        elif path == "/api/fail-500":
            self._send_json(500, '{"detail":"Deliberate 500 error"}')
        elif path == "/api/not-found":
            self._send_json(404, '{"detail":"Deliberate 404 error"}')
        elif path == "/redirect-metadata":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
        elif path == "/set-cookie":
            params = parse_qs(parsed.query)
            val = params.get("value", ["default"])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Set-Cookie", f"ztest_session={val}; Path=/")
            self.end_headers()
            self.wfile.write(f"<html><body><p id='cookie-set'>{val}</p></body></html>".encode())
        elif path == "/read-cookie":
            cookie_header = self.headers.get("Cookie", "")
            self._send_html(
                200,
                f"<html><body><p id='cookie-val' data-testid='cookie-val'>{cookie_header}</p></body></html>",
            )
        elif path == "/download":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Disposition", 'attachment; filename="sample.txt"')
            self.end_headers()
            self.wfile.write(b"sample download payload")
        else:
            self._send_html(404, "<html><body>Not Found</body></html>")

    def _send_html(self, status_code: int, content: str) -> None:
        data = content.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status_code: int, content: str) -> None:
        data = content.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def run_sandbox_server() -> Iterator[str]:
    """Start a local ThreadingHTTPServer on an ephemeral localhost port and yield its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SandboxHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
