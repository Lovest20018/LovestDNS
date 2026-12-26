"""Browser-session client for marked, disposable native test instances."""
import getpass
import http.cookiejar
import json
import urllib.request


class FixtureSession:
    def __init__(self, origin, password=None):
        self.origin = origin
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                  urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ''
        result = self.request('/auth/login', {'password': password or getpass.getpass('Test administrator password: ')})
        self.csrf = result['csrf_token']
        if result['must_change_password']:
            self.logout()
            raise ValueError('Complete first login on the disposable test instance before running the test')

    def request(self, path, body=None, *, method=None, auth=True):
        headers = {'Content-Type': 'application/json', 'Origin': self.origin}
        if self.csrf and auth:
            headers['X-CSRF-Token'] = self.csrf
        payload = None if body is None else json.dumps(body).encode()
        opener = self.opener if auth else urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(self.origin + path, data=payload, headers=headers, method=method)
        with opener.open(req, timeout=20) as response:
            return json.load(response)

    def logout(self):
        self.request('/auth/logout', {})
