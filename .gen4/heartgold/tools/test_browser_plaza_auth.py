#!/usr/bin/env -S uv run --managed-python --script
"""Real local Keycloak authorization-code/PKCE round-trip tests (no forged JWTs)."""
import http.cookiejar
import json
from pathlib import Path
import re
import subprocess
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from local_chrome_cdp import Chrome

ROOT = Path(__file__).resolve().parents[1]
API = 'http://127.0.0.1:5076'
PASSWORD = 'LocalPlaza!2026'  # Intentionally public, fictional local demo credential.


def opener():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(client, url, payload=None, form=False):
    data = None
    headers = {}
    if payload is not None:
        data = urllib.parse.urlencode(payload).encode() if form else json.dumps(payload).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
    try:
        response = client.open(urllib.request.Request(url, data=data, headers=headers), timeout=15)
    except urllib.error.HTTPError as error:
        response = error
    return response.code, response.read().decode(), response.url


def begin():
    status, text, _ = call(opener(), API + '/api/plaza/attempts', {'attemptId': str(uuid.uuid4())})
    assert status == 200, status
    return json.loads(text)


def poll(attempt, token=None):
    status, text, _ = call(opener(), API + '/api/plaza/attempts/' + attempt['attemptId'] + '/status',
                           {'pollToken': token or attempt['pollToken']})
    return status, json.loads(text) if text else None


def login(url, username, wrong_first=False):
    client = Chrome()
    client.call('Network.clearBrowserCookies')
    client.call('Network.clearBrowserCache')
    client.navigate(url)
    client.wait('!!document.getElementById("kc-form-login")')
    assert 'Dovetail HR' in client.evaluate('document.title')
    client.screenshot(ROOT / 'build/game/casesignal-integration/browser-login.png')
    def submit(password):
        client.evaluate('document.getElementById("username").value='+json.dumps(username)+';document.getElementById("password").value='+json.dumps(password)+';document.getElementById("kc-login").click();true')
    if wrong_first:
        submit('incorrect-demo-password')
        client.wait('!!document.getElementById("kc-form-login") && /invalid/i.test(document.body.innerText)')
    submit(PASSWORD)
    client.wait('location.pathname === "/plaza/complete" && document.readyState === "complete"')
    page = client.evaluate('document.body.innerText')
    status = next(code for address, code in reversed(client.documents) if urllib.parse.urlparse(address).path == '/plaza/complete')
    client.screenshot(ROOT / 'build/game/casesignal-integration' / (username+'-browser.png'))
    return status, page, client


attempt = begin()
assert poll(attempt)[1]['status'] == 'pending'
assert poll(attempt, 'not-the-poll-secret')[0] == 404
print('PASS: pending entry requires a browser login; incorrect poll capability rejected')
status, page, client = login(attempt['loginUrl'], 'plaza.hr.employee', wrong_first=True)
assert status == 200 and 'HeartGold entry authorized' in page
status, grant = poll(attempt)
assert status == 200 and grant['status'] == 'authorized' and grant['tenantId'] == 'company-a'
assert grant['attemptId'] == attempt['attemptId']
print('PASS: wrong password rejected; actual HR browser code/PKCE login authorizes the waiting entry')
other = begin()
client.navigate(API + '/plaza/complete?attempt=' + other['attemptId'])
client.wait('document.readyState === "complete" && document.body.innerText.includes("Sign-in required")')
status = next(code for address, code in reversed(client.documents) if urllib.parse.urlparse(address).path == '/plaza/complete')
assert status == 401 and poll(other)[1]['status'] == 'pending'
print('PASS: browser session cannot authorize a different entry attempt')
visitor = begin()
status, _, _ = login(visitor['loginUrl'], 'plaza.visitor')
assert status == 403 and poll(visitor)[1]['status'] == 'denied'
print('PASS: real non-HR browser login is denied')
status, _, _ = call(opener(), API + '/api/plaza/join', {'attemptId': str(uuid.uuid4()), 'interaction': 'plaza.join'})
assert status == 401
print('PASS: unauthenticated direct join rejected')

for username, expected in (('plaza.hr.employee', 0), ('plaza.visitor', 2)):
    path = ROOT / 'build/game/casesignal-integration' / (username + '-native.log')
    environment = {**os.environ, 'HEARTGOLD_WFC_BACKEND': 'local', 'HEARTGOLD_NO_BROWSER': '1',
                   'HEARTGOLD_LOCAL_AUTH_CONFIG': str(ROOT / 'local-runtime/casesignal-plaza-auth.json')}
    with path.open('w') as log:
        process = subprocess.Popen([str(ROOT / 'build/game/local_plaza_join_probe')], env=environment, stdout=log, stderr=log)
        try:
            url = None
            for _ in range(100):
                match = re.search(r'employee browser sign-in required: (http://127\.0\.0\.1:5076/\S+)', path.read_text())
                if match: url = match[1]; break
                if process.poll() is not None: break
                time.sleep(.1)
            assert url, 'Native client did not request an interactive sign-in'
            status, _, _ = login(url, username)
            assert status == (200 if expected == 0 else 403)
            assert process.wait(timeout=15) == expected
        finally:
            if process.poll() is None: process.terminate(); process.wait(timeout=5)
    print('PASS: native entry waits for browser identity and ' + ('allows HR employee' if expected == 0 else 'denies non-HR user'))
