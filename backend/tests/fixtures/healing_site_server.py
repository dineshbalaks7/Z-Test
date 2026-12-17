"""Controlled multi-version local HTTP/HTML test website for Module 8 self-healing tests."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from urllib.parse import urlparse


class HealingSiteState:
    """Mutable state tracking server-side mutations and toggles across app versions."""

    def __init__(self) -> None:
        self.saved_count: int = 0
        self.transfer_count: int = 0
        self.fail_assertion_mode: bool = True
        self.break_memory_selector: bool = False


def run_healing_test_site_server() -> tuple[ThreadingHTTPServer, HealingSiteState]:
    state = HealingSiteState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send(self, code: int, content_type: str, body: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0") or 0)
            _ = self.rfile.read(length)

            if path == "/api/save-order":
                state.saved_count += 1
                self._send(201, "application/json", json.dumps({"ok": True, "count": state.saved_count}))
                return

            if path == "/api/transfer":
                state.transfer_count += 1
                self._send(200, "application/json", json.dumps({"transferred": True, "count": state.transfer_count}))
                return

            if path == "/api/broken-save":
                self._send(200, "application/json", json.dumps({"ok": False, "status": "Order Rejected By Business Rule"}))
                return

            self._send(404, "application/json", json.dumps({"error": "Not found"}))

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path

            # 1. Changed ID & CSS class + moved input inside form
            if path == "/v2/changed-id-and-class":
                btn_id = "submit-order-v3-broken" if state.break_memory_selector else "submit-order-v2"
                html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Checkout V2</title></head>
<body>
  <h1>Checkout Form</h1>
  <form id="order-form" name="order-form">
    <div class="rearranged-slot">
      <label for="cust-email-v2">Customer Email</label>
      <input id="cust-email-v2" type="email" name="customer_email" placeholder="buyer@example.com" />
    </div>
    <button type="button" id="{btn_id}" class="btn-cta-modern" aria-label="Place Order"
      onclick="fetch('/api/save-order', {{method:'POST'}}).then(() => {{ document.getElementById('status').textContent = 'Order Placed'; }})">
      Place Order
    </button>
    <button type="button" id="cancel-btn" aria-label="Cancel">Cancel</button>
  </form>
  <div id="status" data-testid="order-status">Ready</div>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 2. Changed button text & accessible name + opposite Delete button
            if path == "/v2/changed-text-and-name":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Profile Settings V2</title></head>
<body>
  <h1>Account Preferences</h1>
  <form id="prefs-form">
    <label for="display-name-v2">Display Name</label>
    <input id="display-name-v2" type="text" name="display_name" />
    <button type="button" id="save-prefs-btn-new" class="action-btn"
      onclick="fetch('/api/save-order', {method:'POST'}).then(() => { document.getElementById('prefs-status').textContent = 'Preferences Saved'; })">
      Save User Preferences
    </button>
    <button type="button" id="delete-acct-btn" class="danger-btn">Delete Account</button>
    <button type="button" id="cancel-prefs-btn">Cancel</button>
  </form>
  <div id="prefs-status" data-testid="prefs-status">Idle</div>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 3. Moderate / LLM disambiguation candidates
            if path == "/v2/llm-disambiguate":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Subscription Checkout</title></head>
<body>
  <h1>Complete Purchase</h1>
  <form id="sub-form">
    <button type="button" id="finalize-tx-btn"
      onclick="fetch('/api/save-order', {method:'POST'}).then(() => { document.getElementById('sub-status').textContent = 'Order Confirmed'; })">
      Complete Order Checkout
    </button>
    <button type="button" id="preview-invoice-btn">View Order Summary</button>
  </form>
  <div id="sub-status" data-testid="sub-status">Pending</div>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 4. Ambiguous twin buttons (tie margin 0.0 -> must NOT auto-pick)
            if path == "/v2/ambiguous-twins":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Ambiguous Step</title></head>
<body>
  <h1>Choose Plan</h1>
  <button type="button" id="twin-left" class="twin-card">Continue Workflow</button>
  <button type="button" id="twin-right" class="twin-card">Continue Workflow</button>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 5. Opposite intent & unsafe candidate (Enable vs Disable, Delete vs Save)
            if path == "/v2/opposite-intent":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Security Settings</title></head>
<body>
  <h1>Notifications</h1>
  <button type="button" id="disable-notif-btn">Disable Notifications</button>
  <button type="button" id="delete-ws-btn">Delete Notifications Rule</button>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 6. Removed functionality (zero compatible controls)
            if path == "/v2/removed-functionality":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Retired Feature</title></head>
<body>
  <h1>Legacy Export Retired</h1>
  <a href="/v2/changed-id-and-class" id="help-link">Documentation</a>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 7. Delayed rendering + stale detach/re-attach
            if path == "/v2/delayed-and-stale":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Dynamic Render</title></head>
<body>
  <h1>Async Actions</h1>
  <div id="slot"></div>
  <div id="async-status" data-testid="async-status">Waiting</div>
  <script>
    setTimeout(() => {
      const btn = document.createElement('button');
      btn.setAttribute('data-testid', 'delayed-submit-btn');
      btn.textContent = 'Confirm Delayed';
      btn.onclick = () => { document.getElementById('async-status').textContent = 'Confirmed Async'; };
      document.getElementById('slot').appendChild(btn);
    }, 180);
  </script>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 8. Healed click succeeds, BUT business assertion fails!
            if path == "/v2/assertion-fail":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Validation Failure</title></head>
<body>
  <h1>Submit Item</h1>
  <form id="broken-form">
    <button type="button" id="submit-item-v2" aria-label="Submit Item"
      onclick="fetch('/api/broken-save', {method:'POST'}).then(r => r.json()).then(d => { document.getElementById('broken-status').textContent = d.status; })">
      Submit Item
    </button>
  </form>
  <div id="broken-status" data-testid="broken-status">Initial</div>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 9. High-risk transfer button for HITL healing approval test
            if path == "/v2/high-risk-transfer":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Transfer Funds</title></head>
<body>
  <h1>Wire Approval</h1>
  <form id="transfer-form">
    <button type="button" id="transfer-exec-v2"
      onclick="fetch('/api/transfer', {method:'POST'}).then(() => { document.getElementById('tx-status').textContent = 'Transfer Sent'; })">
      Approve Funds Transfer
    </button>
  </form>
  <div id="tx-status" data-testid="tx-status">Pending</div>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            # 10. Sensitive password isolation page
            if path == "/v2/sensitive-isolation":
                html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8" /><title>Credentials</title></head>
<body>
  <h1>Login Form</h1>
  <form id="login-form">
    <label for="pw-v2">Account Secret</label>
    <input id="pw-v2" type="password" name="password" value="TopSecret99!" />
  </form>
</body></html>"""
                self._send(200, "text/html; charset=utf-8", html)
                return

            self._send(404, "text/plain", "Not found")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    return server, state


@contextmanager
def run_healing_test_site() -> Iterator[tuple[str, HealingSiteState]]:
    """Context manager yielding `(base_url, state)` for Module 8 integration tests."""
    server, state = run_healing_test_site_server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
