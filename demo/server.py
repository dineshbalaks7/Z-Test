"""Separate synthetic target. No real accounts, external calls or persistent customer data."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json

STYLE = '<style>body{font:16px system-ui;max-width:900px;margin:50px auto;background:#f4f6fa;color:#172335}nav{display:flex;gap:20px;margin:25px 0}main{background:white;padding:30px;border-radius:14px}input,button{padding:12px;margin:8px}label{display:block}button{background:#183e67;color:white;border:0;border-radius:6px}table{width:100%;text-align:left}td,th{padding:15px;border-bottom:1px solid #ddd}</style>'
NAV = '<nav><a href="/">Dashboard</a><a href="/login">Login</a><a href="/customers">Customers</a><a href="/search">Search</a><a href="/api-error">Service health</a><a href="/healing">Locator lab</a></nav>'


class DemoHandler(BaseHTTPRequestHandler):
    changed_locator = False

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path == '/control/change-locator':
            DemoHandler.changed_locator = True
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'Locator changed for demonstration')
        else:
            self.send_error(404)

    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/api/customers':
            self.send_response(503)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"error":"Controlled demonstration service failure"}')
            return
        pages = {
            '/': ('Demo Dashboard', '<h1>Customer operations</h1><p>Synthetic testing environment</p><p>Use the navigation to explore login, validation, record creation and controlled faults.</p>'),
            '/login': ('Login', '<h1>Login</h1><form onsubmit="event.preventDefault();document.querySelector(\'#message\').textContent=\'Signed in with synthetic account\'"><label>Username<input name="username" required></label><label>Password<input name="password" type="password" required minlength="6"></label><button data-testid="login-submit">Sign in</button></form><p id="message"></p>'),
            '/customers': ('Customers', '<h1>Customers</h1><form onsubmit="event.preventDefault();document.querySelector(\'#message\').textContent=\'Customer could not be created\';console.error(\'Controlled record creation defect\')"><label>Customer name<input name="customer" required minlength="2" maxlength="80"></label><label>Email<input type="email" name="email" required></label><button data-testid="create-customer">Create customer</button></form><p id="message">Ready to create a synthetic customer</p><table><thead><tr><th>Name</th><th>Email</th></tr></thead><tbody><tr><td>Demo Customer</td><td>demo@example.test</td></tr></tbody></table>'),
            '/search': ('Search', '<h1>Customer search</h1><label>Search<input type="search" placeholder="Search customers" oninput="document.querySelector(\'#results\').textContent=this.value.toLowerCase().includes(\'demo\') ? \'Demo Customer\' : \'No customers found\'"></label><p id="results">Demo Customer</p>'),
            '/api-error': ('Service health', '<h1>Service health</h1><p id="health">Checking service</p><script>fetch(\'/api/customers\').then(r=>{document.querySelector(\'#health\').textContent=r.ok?\'All systems operational\':\'Customer service unavailable\';if(!r.ok)console.error(\'Customer API returned 503\')})</script>'),
            '/healing': ('Locator lab', f'<h1>Locator lab</h1><p>Changes to the selector preserve the same accessible intent.</p><button data-testid="{"save-current" if self.changed_locator else "save-original"}" onclick="document.querySelector(\'#result\').textContent=\'Saved successfully\'">Save preferences</button><p id="result"></p>'),
        }
        if path not in pages:
            self.send_error(404)
            return
        title, body = pages[path]
        html = f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>{STYLE}</head><body><small>Z-TEST / CONTROLLED DEMONSTRATION TARGET</small>{NAV}<main>{body}</main></body></html>'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(html.encode())


if __name__ == '__main__':
    print('Synthetic demo target: http://127.0.0.1:8765')
    ThreadingHTTPServer(('127.0.0.1', 8765), DemoHandler).serve_forever()
