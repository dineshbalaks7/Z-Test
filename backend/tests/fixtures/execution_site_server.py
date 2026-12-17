"""Controlled local HTTP/HTML test application for Module 6 execution and assertion tests."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from urllib.parse import urlparse


class ExecutionSiteStore:
    """In-memory mutable application backend for verifying persistence, HTTP errors, and cleanup."""

    def __init__(self) -> None:
        self.items: list[dict[str, str]] = [
            {"id": "1", "name": "Alpha Widget", "status": "Active", "category": "tools"},
            {"id": "2", "name": "Beta Sensor", "status": "Archived", "category": "hardware"},
        ]
        self.next_id: int = 3
        self.heartbeat_hits: int = 0
        self.cleanup_hits: int = 0


def run_execution_test_site_server() -> ThreadingHTTPServer:
    store = ExecutionSiteStore()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send(self, code: int, content_type: str, body: str | bytes) -> None:
            raw = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/heartbeat":
                store.heartbeat_hits += 1
                self._send(200, "application/json", json.dumps({"ok": True}))
                return

            if path == "/api/items":
                self._send(200, "application/json", json.dumps({"items": store.items}))
                return

            if path == "/api/secret-info":
                self._send(200, "application/json", json.dumps({"status": "ok", "token": "sk_live_hidden_999"}))
                return

            if path == "/form":
                html = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Form Validation — Z-Test</title></head>
<body>
  <h1>Order Form</h1>
  <form id="order-form" novalidate>
    <label for="email">Email Address</label>
    <input id="email" type="email" name="email" data-testid="email-input" required />

    <label for="qty">Quantity</label>
    <input id="qty" type="number" name="quantity" data-testid="qty-input" min="1" max="10" required />

    <label for="item-name">Item Name</label>
    <input id="item-name" type="text" name="item_name" data-testid="item-name-input" minlength="3" maxlength="40" required />

    <label for="pw">Account Password</label>
    <input id="pw" type="password" name="password" data-testid="password-input" value="TopSecretPass!1" />

    <label for="env">Environment</label>
    <select id="env" data-testid="env-select">
      <option value="dev">Development</option>
      <option value="qa">QA Staging</option>
    </select>

    <label for="agree">Accept Terms</label>
    <input id="agree" type="checkbox" data-testid="agree-checkbox" />

    <div role="alert" id="server-error" class="error-message"></div>
    <button type="button" id="submit-btn" data-testid="submit-btn">Create Item</button>
    <button type="button" id="disabled-btn" data-testid="disabled-btn" disabled>Locked Action</button>
    <button type="button" class="dup">Duplicate Action</button>
    <button type="button" class="dup">Duplicate Action</button>
    <button type="button" data-testid="cleanup-last-btn" onclick="fetch('/api/cleanup-last', {method: 'POST'})">Cleanup Created</button>
  </form>
  <div id="submit-status" data-testid="submit-status"></div>
  <div id="delayed-slot"></div>
  <script>
    localStorage.setItem('marker_probe', localStorage.getItem('marker_probe') || 'fresh');
    setTimeout(() => {
      const p = document.createElement('p');
      p.setAttribute('data-testid', 'delayed-ready');
      p.textContent = 'Async Panel Ready';
      document.getElementById('delayed-slot').appendChild(p);
    }, 220);

    // Background polling every 150ms
    setInterval(() => { fetch('/api/heartbeat').catch(() => {}); }, 150);

    document.getElementById('submit-btn').addEventListener('click', async () => {
      const email = document.getElementById('email').value.trim();
      const name = document.getElementById('item-name').value.trim();
      const qty = document.getElementById('qty').value;
      const errEl = document.getElementById('server-error');
      errEl.textContent = '';

      if (!email || !name) {
        const res = await fetch('/api/items/invalid', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({email, name})
        });
        const data = await res.json();
        errEl.textContent = data.error;
        document.getElementById('submit-status').textContent = 'Validation failed';
        return;
      }

      const res = await fetch('/api/items', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({name, email, qty})
      });
      const created = await res.json();
      document.getElementById('submit-status').textContent = 'Created: ' + created.item.name;
    });
  </script>
</body>
</html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            if path == "/items":
                rows_html = "".join(
                    f"<tr data-row-id='{it['id']}'><td>{it['id']}</td><td>{it['name']}</td><td>{it['status']}</td></tr>"
                    for it in store.items
                )
                html = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Items Directory — Z-Test</title></head>
<body>
  <h1>Items Directory</h1>
  <div data-testid="storage-marker" id="storage-marker"></div>
  <table data-testid="items-table">
    <thead><tr><th>ID</th><th>Name</th><th>Status</th></tr></thead>
    <tbody>{rows_html}</tbody>
  </table>
  <script>
    const cur = localStorage.getItem('test_cookie_check') || 'clean';
    document.getElementById('storage-marker').textContent = 'Isolation=' + cur;
    localStorage.setItem('test_cookie_check', 'dirty');
  </script>
</body>
</html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            if path == "/paginated":
                html = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Paginated Items — Z-Test</title></head>
<body>
  <h1>Paginated Inventory</h1>
  <table data-testid="paged-table">
    <thead><tr><th>ID</th><th>Item</th><th>Status</th></tr></thead>
    <tbody><tr><td>1</td><td>Alpha Widget</td><td>Active</td></tr></tbody>
  </table>
  <nav aria-label="Pagination" class="pagination">
    <button type="button" aria-label="Next Page">Next</button>
  </nav>
</body>
</html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            if path == "/js-error":
                html = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Console Bug — Z-Test</title></head>
<body>
  <h1 data-testid="bug-heading">Broken Widget</h1>
  <script>
    console.error("Critical widget failed to hydrate");
  </script>
</body>
</html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            self._send(404, "text/html; charset=utf-8", "<h1>Not Found</h1>")

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            payload = json.loads(raw_body or "{}")

            if path == "/api/items/invalid":
                self._send(400, "application/json", json.dumps({"error": "Email and Item Name are required."}))
                return

            if path == "/api/items":
                item = {
                    "id": str(store.next_id),
                    "name": str(payload.get("name", f"Item {store.next_id}")),
                    "status": "Created",
                    "category": "tools",
                }
                store.next_id += 1
                store.items.append(item)
                self._send(201, "application/json", json.dumps({"item": item}))
                return

            if path == "/api/cleanup-last":
                store.cleanup_hits += 1
                if len(store.items) > 2:
                    store.items.pop()
                self._send(200, "application/json", json.dumps({"cleaned": True}))
                return

            self._send(404, "application/json", json.dumps({"error": "Unknown API endpoint"}))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    return server


@contextmanager
def run_execution_test_site() -> Iterator[str]:
    """Context manager running the controlled Module 6 HTTP site on localhost."""
    server = run_execution_test_site_server()
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
