#!/usr/bin/env python3
"""Provision local employee browser sign-in for the Keycloak/CaseSignal Plaza loop.

Uses only the existing local development Keycloak container. Credentials stay
in memory or the gitignored mode-0600 native client config; never in output.
Does not run or change the previous CaseSignal demo setup script.
"""
import json
import os
from pathlib import Path
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[3]
PROFILE = Path(os.environ.get('GEN4_RUNTIME_DIR') or ROOT / 'profile/heartgold').resolve()
KEYCLOAK = 'http://localhost:8080'
API = 'http://127.0.0.1:5076'
REALM = 'hr-company'
CLIENT = 'heartgold-plaza-native'


def request(url, method='GET', body=None, token=None, form=False):
    headers = {}
    if body is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
        body = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            data = response.read()
            return response.status, json.loads(data) if data else None
    except urllib.error.HTTPError as error:
        return error.code, None


def admin(path, method='GET', body=None):
    status, data = request(KEYCLOAK + '/admin/realms/' + REALM + path, method, body, admin_token)
    if status >= 300:
        raise RuntimeError(f'Local Keycloak admin operation failed: {method} {path}, HTTP {status}')
    return data


result = subprocess.run(['docker', 'inspect', 'casesignal-keycloak'], check=True, capture_output=True, text=True)
container = json.loads(result.stdout)[0]
environment = dict(value.split('=', 1) for value in container['Config']['Env'] if '=' in value)
password = environment.get('KC_BOOTSTRAP_ADMIN_PASSWORD') or environment.get('KEYCLOAK_ADMIN_PASSWORD')
username = environment.get('KC_BOOTSTRAP_ADMIN_USERNAME') or environment.get('KEYCLOAK_ADMIN') or 'admin'
if not password:
    raise RuntimeError('Existing local Keycloak bootstrap credentials are not configured; no credentials were guessed.')
status, response = request(KEYCLOAK + '/realms/master/protocol/openid-connect/token', 'POST',
    {'grant_type': 'password', 'client_id': 'admin-cli', 'username': username, 'password': password}, form=True)
environment.clear(); password = None; result = None; container = None
if status != 200:
    raise RuntimeError(f'Local Keycloak administration login failed, HTTP {status}')
admin_token = response['access_token']

# Replace the previous machine-only flow with an interactive browser client.
old = admin('/clients?clientId=heartgold-plaza-native')
for previous in old:
    previous['enabled'] = False
    previous['serviceAccountsEnabled'] = False
    admin('/clients/' + previous['id'], 'PUT', previous)
CLIENT = 'casesignal-plaza-browser'
clients = admin('/clients?clientId=' + CLIENT)
client = next((item for item in clients if item['clientId'] == CLIENT), None)
settings = {
    'clientId': CLIENT, 'enabled': True, 'protocol': 'openid-connect',
    'publicClient': False, 'serviceAccountsEnabled': False,
    'standardFlowEnabled': True, 'directAccessGrantsEnabled': False,
    'fullScopeAllowed': False, 'defaultClientScopes': ['basic', 'profile', 'roles'],
    'optionalClientScopes': [], 'redirectUris': [API + '/signin-plaza-oidc'],
    'webOrigins': [API], 'attributes': {'pkce.code.challenge.method': 'S256'}
}
if not client:
    admin('/clients', 'POST', settings)
    client = next(item for item in admin('/clients?clientId=' + CLIENT) if item['clientId'] == CLIENT)
else:
    admin('/clients/' + client['id'], 'PUT', {**client, **settings})
client_id = client['id']
mappers = admin('/clients/' + client_id + '/protocol-mappers/models')
for name, kind, config in (
    ('casesignal-plaza-audience', 'oidc-audience-mapper', {'included.custom.audience': 'casesignal-api'}),
    ('casesignal-plaza-tenant', 'oidc-hardcoded-claim-mapper',
     {'claim.name': 'tenant_id', 'claim.value': 'company-a', 'jsonType.label': 'String'}),
):
    desired = {'name': name, 'protocol': 'openid-connect', 'protocolMapper': kind,
               'config': {**config, 'access.token.claim': 'true', 'id.token.claim': 'true'}}
    existing = next((item for item in mappers if item['name'] == name), None)
    if existing:
        admin('/clients/' + client_id + '/protocol-mappers/models/' + existing['id'], 'PUT',
              {**desired, 'id': existing['id']})
    else:
        admin('/clients/' + client_id + '/protocol-mappers/models', 'POST', desired)
scope = next((item for item in admin('/client-scopes') if item['name'] == 'plaza:join'), None)
if not scope:
    admin('/client-scopes', 'POST', {'name': 'plaza:join', 'protocol': 'openid-connect',
          'attributes': {'include.in.token.scope': 'true', 'display.on.consent.screen': 'false'}})
    scope = next(item for item in admin('/client-scopes') if item['name'] == 'plaza:join')
admin('/clients/' + client_id + '/optional-client-scopes/' + scope['id'], 'PUT')
roles = admin('/roles')
role = next((item for item in roles if item['name'] == 'hr_employee'), None)
if role is None:
    admin('/roles', 'POST', {'name': 'hr_employee', 'description': 'Local HR employee may authorize a Plaza entry.'})
    role = admin('/roles/hr_employee')
admin('/clients/' + client_id + '/scope-mappings/realm', 'POST', [role])
for username, email, first, last, hr in (
    ('plaza.hr.employee', 'hr.employee@dovetail.test', 'Avery', 'Morgan', True),
    ('plaza.visitor', 'visitor@dovetail.test', 'Jordan', 'Visitor', False),
):
    users = admin('/users?username=' + username + '&exact=true')
    details = {'username': username, 'email': email, 'emailVerified': True, 'enabled': True,
               'firstName': first, 'lastName': last, 'requiredActions': []}
    if not users:
        admin('/users', 'POST', details)
        users = admin('/users?username=' + username + '&exact=true')
    user_id = users[0]['id']
    admin('/users/' + user_id, 'PUT', details)
    admin('/users/' + user_id + '/reset-password', 'PUT',
          {'type': 'password', 'value': 'LocalPlaza!2026', 'temporary': False})
    mappings = admin('/users/' + user_id + '/role-mappings/realm')
    has_role = any(item['id'] == role['id'] for item in mappings)
    if hr and not has_role: admin('/users/' + user_id + '/role-mappings/realm', 'POST', [role])
    if not hr and has_role: admin('/users/' + user_id + '/role-mappings/realm', 'DELETE', [role])
subprocess.run(['docker', 'cp', str(ROOT / 'gen4/heartgold/wireless/keycloak-theme/dovetail-local') + '/.',
                'casesignal-keycloak:/opt/keycloak/themes/dovetail-local'], check=True, capture_output=True)
realm = admin('')
realm.update({'loginTheme': 'dovetail-local', 'displayName': 'Dovetail HR · Local demo'})
admin('', 'PUT', realm)
secret = admin('/clients/' + client_id + '/client-secret')['value']
admin_token = None

def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, 'w') as file: json.dump(value, file)

private_json(PROFILE / 'casesignal-browser-server.json', {'Plaza': {'BrowserClientSecret': secret}})
private_json(PROFILE / 'casesignal-plaza-auth.json', {
    'beginUrl': API + '/api/plaza/attempts', 'statusBaseUrl': API + '/api/plaza/attempts/'})
print('Provisioned interactive Keycloak browser client, HR employee and non-HR test accounts.')
print('Disabled previous service-account Plaza client; native config contains no client secret.')
print('Mock HR sign-in: plaza.hr.employee / LocalPlaza!2026')
print('Mock denied account: plaza.visitor / LocalPlaza!2026')
