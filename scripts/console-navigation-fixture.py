"""Loopback browser fixture for unified console navigation."""
import json
from pathlib import Path
import runpy

from flask import jsonify, request

root = Path(__file__).resolve().parents[1]
home = runpy.run_path(str(root / 'scripts/home-console-fixture.py'))
server = home['server']
home['update_network'].save(home['updates'], home['update_network'].DEFAULT, server.VERSION)
home['seed_update']('0.2.2')
state = {'filter_refreshes': 0}


@server.app.get('/fixture/navigation-state')
def navigation_state():
    settings = home['update_network'].load(home['updates'])
    return jsonify({'filter_refreshes': state['filter_refreshes'], 'network': {key: settings[key] for key in ('channel', 'mode', 'host', 'port')}})


@server.app.before_request
def count_filter_refreshes():
    path = request.path
    if path.startswith('/api/v1/dns-filter') and request.method != 'GET':
        state['filter_refreshes'] += 1


@server.app.after_request
def alter_capabilities(response):
    if request.path == '/api/v1/capabilities' and response.is_json and response.status_code == 200:
        body = response.get_json()
        caps = body['data']
        caps['features']['dns_filter'] = True
        return jsonify(body)
    return response


if __name__ == '__main__':
    httpd = home['fixture']['make_server']('127.0.0.1', 0, server.app, threaded=True)
    print(json.dumps({'port': httpd.server_port}), flush=True)
    httpd.serve_forever()
