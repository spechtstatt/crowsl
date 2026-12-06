"""First-use Pi Web workspace registration through its local HTTP API."""
import http.client
import json
import socket
import time


def request(endpoint, method, path, body=None):
    # Fixed Unix socket only: never use ambient HTTP proxies or arbitrary hosts.
    connection = http.client.HTTPConnection('localhost', timeout=2)
    try:
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(2)
        connection.sock.connect(str(endpoint))
        connection.request(method, path, body=json.dumps(body) if body is not None else None,
                           headers={'Content-Type': 'application/json'})
        response = connection.getresponse()
        data = response.read()
        if response.status != 200:
            raise ValueError(f'Pi Web workspace API returned HTTP {response.status}')
        return json.loads(data)
    finally:
        connection.close()


def prepare_workspace(endpoint):
    # The application and its container socket can take a moment to become ready.
    for attempt in range(30):
        try:
            listing = request(endpoint, 'GET', '/api/workspaces')
            break
        except (OSError, http.client.HTTPException) as error:
            if attempt == 29:
                raise OSError('Pi Web workspace API did not become ready') from error
            time.sleep(1)
    if not isinstance(listing, dict) or 'workspaces' not in listing:
        raise ValueError('Invalid Pi Web workspace listing')
    workspaces = listing['workspaces']
    if workspaces is not None and not isinstance(workspaces, list):
        raise ValueError('Invalid Pi Web workspace list')
    if not workspaces:
        request(endpoint, 'POST', '/api/workspaces/open', {'path': '/workspace'})
