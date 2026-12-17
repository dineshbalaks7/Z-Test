"""Controlled multi-page local HTTP test website for Module 3 discovery tests."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.parse import parse_qs, urlparse


class SiteTracker:
    """Tracks requests received by the test site to assert zero destructive or form-submit hits."""

    def __init__(self) -> None:
        self.form_submissions: int = 0
        self.destructive_hits: list[str] = []
        self.visited_paths: list[str] = []


def _layout(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>{title}</title></head>
<body>
  <header>
    <nav aria-label="Primary">
      <a href="/" data-testid="nav-home">Dashboard</a>
      <a href="/items" data-testid="nav-items">Items</a>
      <a href="/login" data-testid="nav-login">Login</a>
      <a href="/register" data-testid="nav-register">Register</a>
      <a href="/settings" data-testid="nav-settings">Settings</a>
      <a href="/reports" data-testid="nav-reports">Reports</a>
      <a href="/logout" data-testid="nav-logout">Logout</a>
      <a href="/delete-account" data-testid="nav-delete">Delete Account</a>
      <a href="/billing/checkout" data-testid="nav-pay">Checkout</a>
      <a href="/export.pdf" download="report.pdf" data-testid="nav-download">Download PDF</a>
      <a href="https://external.example.com/docs" data-testid="nav-external">External Docs</a>
    </nav>
  </header>
  <aside class="sidebar">
    <a href="/items?utm_source=sidebar" data-testid="sidebar-items-dup">Items Mirror</a>
    <a href="/broken-404" data-testid="sidebar-error">Broken Page</a>
  </aside>
  <main>
    {body}
  </main>
</body>
</html>"""


def _build_pages(path: str, query: dict[str, list[str]]) -> tuple[int, str]:
    if path == "/":
        body = """
        <h1>Dashboard Overview</h1>
        <p>Welcome to Z-Test Demo Application.</p>
        <div id="dynamic-slot"></div>
        <script>
          setTimeout(() => {
            const d = document.createElement('section');
            d.innerHTML = '<a href="/items/1" data-testid="dynamic-item-link">Featured Item 1</a>';
            document.getElementById('dynamic-slot').appendChild(d);
          }, 20);
        </script>
        """
        return 200, _layout("Dashboard — Demo App", body)

    if path == "/login":
        body = """
        <h1>Sign In</h1>
        <form id="login-form" action="/submit-forbidden" method="post">
          <label for="login-user">Username</label>
          <input id="login-user" name="username" data-testid="login-user" placeholder="Enter username" minlength="3" maxlength="50" required />

          <label for="login-pass">Password</label>
          <input id="login-pass" name="password" type="password" value="SecretPass999!" minlength="8" required />

          <input type="hidden" name="csrf_token" value="HiddenSecretCSRF_XYZ" />
          <div role="alert" class="error">Please enter valid test credentials.</div>

          <button type="submit" data-testid="login-btn">Sign In</button>
          <button type="button">Cancel</button>
        </form>
        """
        return 200, _layout("Login — Demo App", body)

    if path == "/register":
        # Intentionally JS-driven form without a native <form> tag
        body = """
        <h1>Create Account</h1>
        <div role="form" aria-label="Registration Form" id="js-register-form">
          <label for="reg-email">Email Address</label>
          <input id="reg-email" name="email" placeholder="you@example.com" required pattern=".+@.+" />

          <label for="reg-pass">Password</label>
          <input id="reg-pass" name="password" type="password" required />

          <label for="reg-confirm">Confirm Password</label>
          <input id="reg-confirm" name="confirm_password" type="password" required />

          <label for="reg-bio">Bio</label>
          <textarea id="reg-bio" name="bio" maxlength="200" placeholder="Short bio"></textarea>

          <label><input type="radio" name="plan" value="free" checked /> Free</label>
          <label><input type="radio" name="plan" value="team" /> Team</label>

          <button type="button" data-testid="register-submit">Create Account</button>
          <button type="button">Cancel</button>
        </div>
        """
        return 200, _layout("Register — Demo App", body)

    if path == "/items":
        page_num = query.get("page", ["1"])[0]
        body = f"""
        <h1>Items Catalog (Page {page_num})</h1>
        <nav aria-label="Breadcrumb" class="breadcrumb">
          <a href="/">Home</a> &gt; <a href="/items">Items</a>
        </nav>
        <form id="search-items-form" action="/submit-forbidden" method="post">
          <label for="q">Search Items</label>
          <input id="q" type="search" name="q" placeholder="Search by name" />
          <button type="submit">Search</button>
        </form>
        <div>
          <label for="status-filter">Filter Status</label>
          <select id="status-filter">
            <option value="all">All</option>
            <option value="active">Active</option>
            <option value="archived">Archived</option>
          </select>
        </div>
        <table>
          <caption>Registered Items</caption>
          <thead><tr><th>ID</th><th>Name</th><th>Action</th></tr></thead>
          <tbody>
            <tr><td>1</td><td>Alpha</td><td><a href="/items/1">View Item 1</a></td></tr>
            <tr><td>2</td><td>Beta</td><td><a href="/items/2">View Item 2</a></td></tr>
          </tbody>
        </table>
        <nav aria-label="Pagination" class="pagination">
          <a href="/items?page=1">1</a>
          <a href="/items?page=2">Next Page 2</a>
        </nav>
        """
        return 200, _layout(f"Items Page {page_num} — Demo App", body)

    if path in {"/items/1", "/items/2"}:
        item_id = path.rsplit("/", 1)[-1]
        # Identical layout with volatile timestamp and UUID to test fingerprint scrubbing & duplicate detection
        body = f"""
        <h1>Item Details</h1>
        <p>Item Reference: #{item_id} | Snapshot: 2026-12-16T10:20:30Z | Trace: 550e8400-e29b-41d4-a716-446655440000</p>
        <a href="/items">Back to Items</a>
        """
        return 200, _layout("Item Details — Demo App", body)

    if path == "/settings":
        body = """
        <h1>Account Settings</h1>
        <div role="tablist">
          <a href="/settings" role="tab">General</a>
          <a href="/reports" role="tab">Usage Reports</a>
        </div>
        <form id="settings-form" action="/submit-forbidden" method="post">
          <label for="notify">Email Notifications</label>
          <input id="notify" type="checkbox" checked />
          <label for="age-limit">Retention Days</label>
          <input id="age-limit" type="number" min="1" max="365" />
          <button type="submit">Save Settings</button>
        </form>
        <dialog open aria-label="Notice Dialog">
          <h2>System Notice</h2>
          <p>Read-only settings notice.</p>
        </dialog>
        """
        return 200, _layout("Settings — Demo App", body)

    if path == "/reports":
        body = """
        <h1>Analytics Reports</h1>
        <table>
          <caption>Weekly Summary</caption>
          <thead><tr><th>Metric</th><th>Count</th></tr></thead>
          <tbody><tr><td>Runs</td><td>12</td></tr></tbody>
        </table>
        """
        return 200, _layout("Reports — Demo App", body)

    if path == "/broken-404":
        return 404, _layout("404 Not Found", "<h1>404 Not Found</h1><p>Page missing.</p>")

    return 404, _layout("404 Not Found", "<h1>404 Not Found</h1>")


@contextmanager
def run_discovery_test_site() -> Iterator[tuple[str, SiteTracker]]:
    """Run controlled multi-page local HTTP test site and return (base_url, tracker)."""
    tracker = SiteTracker()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            tracker.visited_paths.append(self.path)

            if path in {"/logout", "/delete-account", "/billing/checkout"}:
                tracker.destructive_hits.append(path)

            if path == "/export.pdf":
                data = b"%PDF-1.4 sample"
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            status_code, html = _build_pages(path, query)
            encoded = html.encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_POST(self) -> None:
            tracker.form_submissions += 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"submitted")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", tracker
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
