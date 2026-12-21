#!/usr/bin/env python3
"""Local connection test, NAS, GameSpy, PeerChat, QR2 and Plaza stats services.

Bind only to loopback. Each process owns one title's profile and in-memory sessions.
"""

import argparse
import os
from contextlib import contextmanager
from pathlib import Path
import tempfile
import time
import hmac
import hashlib
import secrets
import base64
import binascii
import threading
import socket
import socketserver
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import peerchat
import plaza_stats
from plaza_stats import PlazaStats, ProtocolError

# Native HeartGold cartridges also carry the original source header's ADAJ code.
GAME_CODES = {"heartgold": b"IPKE", "platinum": b"CPUE"}
TITLE_BY_CODE = {code: game for game, code in GAME_CODES.items()}
TITLE_BY_CODE[b"ADAJ"] = "heartgold"
LOOPBACK = "127.0.0.1"


def nas_encode(data):
    return base64.b64encode(data).translate(
        bytes.maketrans(b"+/=", b".-*")
    ).decode("ascii")


def nas_decode(value):
    raw = value.encode("ascii")
    translated = raw.translate(bytes.maketrans(b".-*", b"+/="))
    decoded = base64.b64decode(translated, validate=True)
    if nas_encode(decoded) != value:
        raise ValueError("Noncanonical NAS encoding")
    return decoded


def nas_fields(body):
    pairs = parse_qsl(
        body.decode("ascii"), keep_blank_values=True,
        strict_parsing=True,
    )
    result = {}
    for key, encoded in pairs:
        if key in result or not key.isascii():
            raise ValueError("Duplicate or invalid NAS field")
        result[key] = nas_decode(encoded)
    return result


def gamespy_digest(nas_challenge, token, first, second):
    password_hash = hashlib.md5(
        nas_challenge.encode("ascii")
    ).hexdigest()
    message = (
        password_hash + (" " * 48)
        + token + first + second + password_hash
    )
    return hashlib.md5(message.encode("ascii")).hexdigest()


def gamespy_identity_id(identity, domain):
    material = (
        domain + "\\0" + identity[0] + "\\0" + identity[1]
    ).encode("ascii")
    return (
        int.from_bytes(hashlib.sha256(material).digest()[:8], "big")
        % 2147483646
    ) + 1


def gamespy_frames(sock):
    """Keep partial TCP messages across reads and bound each individual frame."""
    pending = bytearray()
    end = b"\\final\\"
    while True:
        at = pending.find(end)
        size = at + len(end) if at >= 0 else len(pending)
        if size > 8192:
            raise ValueError("Oversized GameSpy message")
        if at >= 0:
            message = bytes(pending[:size])
            del pending[:size]
            yield message
        else:
            chunk = sock.recv(4096)
            if not chunk:
                if pending:
                    raise ValueError("Incomplete GameSpy message")
                return
            pending.extend(chunk)


def gamespy_fields(frame):
    parts = frame.decode("ascii").split("\\")
    if parts[0] or len(parts) % 2 == 0 or parts[-2:] != ["final", ""]:
        raise ValueError("Invalid GameSpy frame")
    fields = dict(zip(parts[1::2], parts[2::2]))
    if len(fields) != len(parts) // 2:
        raise ValueError("Duplicate GameSpy field")
    return fields


class GameSpyHandler(socketserver.BaseRequestHandler):
    """Local GameSpy presence transport bound to NAS sessions."""

    def send(self, **fields):
        body = "".join(f"\\{key}\\{value}" for key, value in fields.items())
        self.request.sendall((body + "\\final\\").encode("ascii"))

    def login(self, frame, challenge):
        if not frame.startswith(b"\\login\\"):
            raise ValueError("Unexpected GameSpy command")
        fields = gamespy_fields(frame)
        token = fields.get("authtoken", "")
        client = fields.get("challenge", "")
        response = fields.get("response", "")
        with self.nas.registry_lock:
            session = self.nas.sessions.get(token)
        if not session or not session.get("authenticated") or len(client) != 32 or len(response) != 32:
            raise ValueError("Invalid GameSpy login session")
        if not hmac.compare_digest(gamespy_digest(session["challenge"], token, client, challenge), response):
            raise ValueError("GameSpy client proof rejected")

        self.identity = session["identity"]
        self.profile_id = gamespy_identity_id(self.identity, "profile")
        self.nas.plaza_stats.register(self.profile_id)
        self.session_key = str(secrets.randbelow(2147483646) + 1)
        self.send(lc=2, sesskey=self.session_key, userid=gamespy_identity_id(self.identity, "user"),
                  profileid=self.profile_id, proof=gamespy_digest(session["challenge"], token, challenge, client), id=1)
        print("Local GameSpy: client proof verified; server proof issued; session established", flush=True)

    def profile(self, command, fields):
        if fields.get("sesskey") != self.session_key:
            raise ValueError("Invalid GameSpy profile session key")
        if command == "updatepro":
            if fields.keys() - {"updatepro", "sesskey", "lastname", "final"}:
                raise ValueError("Unsupported profile update field")
            lastname = fields.get("lastname", "")
            if not 1 <= len(lastname) <= 20 or "\\" in lastname:
                raise ValueError("Invalid profile lastname")
            with self.nas.registry_lock:
                self.nas.gamespy_profiles[self.identity] = {"lastname": lastname}
            print("Local GameSpy: authenticated profile lastname updated", flush=True)
            return

        operation = fields.get("id", "")
        if fields.get("profileid") != str(self.profile_id) or not operation.isdecimal() or int(operation) <= 0:
            raise ValueError("Invalid GameSpy profile request")
        with self.nas.registry_lock:
            profile = self.nas.gamespy_profiles.get(self.identity, {})
        self.send(pi="", profileid=self.profile_id, lastname=profile.get("lastname", ""), sig=0, id=operation)
        print(f"Local GameSpy: profile response issued; operation={operation}", flush=True)

    def handle(self):
        self.nas = self.server.nas_server
        self.request.settimeout(10)
        challenge = secrets.token_hex(16)
        frames = gamespy_frames(self.request)
        try:
            self.send(lc=1, challenge=challenge, id=1)
            print("Local GameSpy: server challenge issued", flush=True)
            self.login(next(frames, b""), challenge)
            self.request.settimeout(None)
            for message in frames:
                command = message.split(b"\\", 2)[1].decode("ascii", errors="replace")
                if command in ("getprofile", "updatepro"):
                    self.profile(command, gamespy_fields(message))
                else:
                    print(f"Local GameSpy: subsequent command={command}; "
                          f"bytes={len(message)}; response not implemented", flush=True)
            print("Local GameSpy: client disconnected", flush=True)
        except (OSError, ValueError) as error:
            reason = str(error) if type(error) is ValueError else type(error).__name__
            print(f"Local GameSpy: {reason}", flush=True)


class LocalTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_gamespy_server(nas_server, port=29900):
    server = LocalTCPServer((LOOPBACK, port), GameSpyHandler)
    server.nas_server = nas_server
    return server


def create_peerchat_server(port=6667):
    server = LocalTCPServer((LOOPBACK, port), peerchat.PeerChatHandler)
    server.lock = threading.RLock()
    server.clients = {}
    server.channels = peerchat.Channels()
    return server


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, content_type, body):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):

        try:
            response = self.server.plaza_stats.handle(self.path)
        except (ProtocolError, ValueError, KeyError) as error:
            print("Plaza StatsUpload rejected:", error, flush=True)
            self.send_error(400, "Invalid Plaza request")
            return

        if response is not None:
            self.reply("application/octet-stream", response)
        elif self.path == "/conntest":
            self.reply("text/html", b"")
        else:
            self.send_error(404, "Unsupported WFC endpoint")

    def do_POST(self):
        if self.path != "/ac":
            self.send_error(404, "Unsupported WFC endpoint")
            return

        try:
            length = int(self.headers.get("Content-Length", "-1"))
            if not 0 <= length <= 8192:
                raise ValueError("Invalid request length")
            fields = nas_fields(self.rfile.read(length))
            action = fields["action"].decode("ascii")
            userid = fields["userid"].decode("ascii")
            gamecd = fields["gamecd"]
            title = gamecd.decode("ascii")
            passwd = fields["passwd"]
            if (
                not userid.isdecimal()
                or int(userid) == 0
                or not gamecd
                or not passwd
            ):
                raise ValueError("Invalid NAS identity fields")
        except (
            ValueError, KeyError, UnicodeError, binascii.Error
        ):
            self.send_error(400, "Invalid NAS request")
            return

        if action not in ("login", "acctcreate"):
            self.send_error(501, "Unsupported NAS action")
            return
        if TITLE_BY_CODE.get(gamecd, self.server.game) != self.server.game:
            self.send_error(400, "Wrong title for this local WFC profile")
            return

        identity = (userid, title)
        credential = hmac.digest(self.server.credential_key, passwd, "sha256")
        with self.server.registry_lock:
            existing = self.server.credentials.get(identity)
            if existing is None:
                if action == "login" and not self.server.enroll_existing:
                    self.send_error(403, "Identity not enrolled")
                    return
                self.server.credentials[identity] = credential
            elif not hmac.compare_digest(existing, credential):
                self.send_error(403, "Credential mismatch" if action == "login" else "NAS identity conflict")
                return

            if action == "acctcreate":
                response_fields = {"returncd": b"2"}
            else:
                token = secrets.token_urlsafe(24)
                challenge = secrets.token_hex(4)

                self.server.sessions[token] = {
                    "identity": identity,
                    "challenge": challenge,
                    "authenticated": True,
                }

                response_fields = {
                    "returncd": b"0",
                    "token": token.encode("ascii"),
                    "challenge": challenge.encode("ascii"),
                }

                print("Local NAS: authenticated session issued", flush=True)

        body = (
            "&".join(
                key + "=" + nas_encode(value)
                for key, value in response_fields.items()
            ) + "\r\n"
        ).encode("ascii")
        self.reply("text/plain", body)

    def log_message(self, fmt, *args):
        print(
            f"Local WFC [{self.client_address[0]}] "
            + fmt % args,
            flush=True,
        )


def create_server(port, enroll_existing=False, *, game="heartgold", profile=None):
    directory = Path(profile or os.environ.get("GEN4_RUNTIME_DIR") or
                     Path(__file__).resolve().parents[3] / "profile" / game)
    stats = PlazaStats(directory / "plaza-stats")
    server = ThreadingHTTPServer((LOOPBACK, port), Handler)
    server.game = game
    server.credentials = {}
    server.gamespy_profiles = {}
    server.sessions = {}
    server.credential_key = secrets.token_bytes(32)
    server.enroll_existing = enroll_existing
    server.registry_lock = threading.Lock()
    server.plaza_stats = stats
    return server


@contextmanager
def worker(name, run, stop, *args):
    thread = threading.Thread(name=name, target=run, args=args, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop()
        thread.join()


@contextmanager
def serving(server):
    with server, worker(server.RequestHandlerClass.__name__, server.serve_forever, server.shutdown, 0.05):
        yield server


def self_test(game):
    scratch = Path(__file__).resolve().parents[3] / 'build/tmp'
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as profile, serving(create_server(0, game=game, profile=profile)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        with urlopen(base + "/conntest", timeout=3) as response:
            assert response.status == 200
            assert response.read() == b""
        print("PASS: /conntest returns HTTP 200")

        for payload in (b"2", b"acctcreate", bytes(range(256))):
            assert nas_decode(nas_encode(payload)) == payload
        print("PASS: Nintendo NAS Base64 round trips")

        def post(action, userid, password, *, code=GAME_CODES[game], status=200):
            params = dict(action=action, userid=userid, gamecd=code, passwd=password)
            body = "&".join(f"{key}={nas_encode(value)}" for key, value in params.items())
            try:
                with urlopen(Request(base + "/ac", data=body.encode("ascii")), timeout=3) as response:
                    assert response.status == status == 200
                    return response.read().rstrip(b"\r\n")
            except HTTPError as error:
                assert error.code == status, (error.code, status)

        account = (b"acctcreate", b"123456789", b"test")
        created = post(*account)
        assert nas_fields(created)["returncd"] == b"2"
        print("PASS: NAS acctcreate returns encoded returncd=2")
        other = next(code for code in GAME_CODES.values() if code != GAME_CODES[game])
        post(*account, code=other, status=400)
        assert (Path(profile) / "plaza-stats").is_dir()
        print(f"PASS: {game} profile isolation")

        login = (b"login", b"987654321", b"local-test-credential")
        post(*login, status=403)
        print("PASS: unknown login denied")
        server.enroll_existing = True
        response_body = post(*login)
        assert b"&token=" in response_body and b"&challenge=" in response_body
        fields = nas_fields(response_body)
        assert fields["returncd"] == b"0"
        token = fields["token"].decode("ascii")
        challenge = fields["challenge"].decode("ascii")
        assert len(challenge) == 8
        assert server.sessions[token]["challenge"] == challenge
        print("PASS: NAS login issues session credentials")

        post(b"login", b"987654321", b"wrong-password", status=403)
        print("PASS: NAS credential mismatch denied")

        with serving(create_gamespy_server(server, 0)) as gamespy:
            def connect_and_login(valid):
                with socket.create_connection(
                    ("127.0.0.1", gamespy.server_address[1]),
                    timeout=3,
                ) as sock:
                    sock.settimeout(3)
                    replies = gamespy_frames(sock)
                    greeting = next(replies)
                    assert greeting.startswith(b"\\lc\\1\\challenge\\")
                    server_challenge = (
                        greeting.split(b"\\challenge\\", 1)[1]
                        .split(b"\\", 1)[0].decode("ascii")
                    )
                    client_challenge = "A" * 32
                    response_hash = gamespy_digest(
                        challenge, token,
                        client_challenge, server_challenge,
                    )
                    if not valid:
                        response_hash = "0" * 32 if response_hash != "0" * 32 else "1" * 32

                    login = (
                        "\\login\\"
                        + "\\challenge\\" + client_challenge
                        + "\\authtoken\\" + token
                        + "\\response\\" + response_hash
                        + "\\final\\"
                    ).encode("ascii")
                    sock.sendall(login)
                    result = next(replies, b"")
                    if not valid:
                        assert result == b"", "Invalid proof accepted"
                        return
                    assert result.startswith(b"\\lc\\2\\")
                    assert result.endswith(b"\\final\\")
                    expected_proof = gamespy_digest(
                        challenge, token,
                        server_challenge, client_challenge,
                    ).encode("ascii")
                    assert b"\\proof\\" + expected_proof in result
                    assert b"\\sesskey\\" in result
                    assert b"\\userid\\" in result
                    assert b"\\profileid\\" in result
                    fields = gamespy_fields(result)
                    key, pid = fields["sesskey"], fields["profileid"]
                    update = f"\\updatepro\\\\sesskey\\{key}\\lastname\\Player\\final\\"
                    lookup = f"\\getprofile\\\\sesskey\\{key}\\profileid\\{pid}\\id\\7\\final\\"
                    sock.sendall((update + lookup).encode("ascii"))
                    expected = f"\\pi\\\\profileid\\{pid}\\lastname\\Player\\sig\\0\\id\\7\\final\\"
                    assert next(replies) == expected.encode("ascii")
                    print("PASS: pipelined GameSpy profile update and lookup")

            connect_and_login(False)
            print("PASS: invalid GameSpy MD5 proof rejected")
            connect_and_login(True)
            print("PASS: valid GameSpy login and server proof")
    with serving(create_peerchat_server(0)) as chat:
        peerchat.self_test(chat)
    plaza_stats.self_test()


QR2_KEYS = {
    b"pokemondpds": b"1vTlwb",
}



def challenge_response(key, challenge):
    table = list(range(256))
    j = 0

    for n in range(256):
        j = (table[n] + key[n % len(key)] + j) & 255
        table[n], table[j] = table[j], table[n]

    data = bytearray(challenge)
    i = j = 0

    for n in range(len(data)):
        i = (i + data[n] + 1) & 255
        j = (table[i] + j) & 255
        table[i], table[j] = table[j], table[i]
        data[n] ^= table[(table[i] + table[j]) & 255]

    data.extend(b"\0" * (-len(data) % 3))
    return base64.b64encode(data)


def heartbeat_fields(payload):
    parts = iter(payload.split(b"\0"))
    fields = {}

    for name in parts:
        if not name:
            break
        fields[name] = next(parts, b"")

    return fields



def create_qr2_socket(port=27900):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((LOOPBACK, port))
        sock.settimeout(0.5)
        return sock
    except BaseException:
        sock.close()
        raise


def serve_qr2(sock, stop_event):

    sessions = {}
    while not stop_event.is_set():
        try:
            packet, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue

        if len(packet) < 5:
            continue

        kind = packet[0]
        instance = packet[1:5]
        payload = packet[5:]
        session_id = (addr, instance)
        now = time.monotonic()

        for sid in list(sessions):
            if now - sessions[sid]["last_seen"] > 180:
                del sessions[sid]

        if kind == 0x03:
            fields = heartbeat_fields(payload)
            game = fields.get(b"gamename")

            if fields.get(b"statechanged") == b"2":
                sessions.pop(session_id, None)
                print(f"QR2: shutdown {addr}", flush=True)
                continue

            if game not in QR2_KEYS:
                print(f"QR2: unsupported game {game!r}", flush=True)
                continue

            session = sessions.get(session_id)

            if session and session["verified"]:
                session["last_seen"] = now
                session["fields"] = fields
                print(f"QR2: heartbeat accepted {addr}", flush=True)
                continue

            ip_hex = socket.inet_aton(addr[0]).hex()
            port_hex = f"{addr[1]:04x}"

            challenge = (
                secrets.token_hex(8) + ip_hex + port_hex
            ).encode("ascii")

            sessions[session_id] = {
                "challenge": challenge,
                "expected": challenge_response(
                    QR2_KEYS[game], challenge
                ),
                "verified": False,
                "last_seen": now,
                "fields": fields,
            }

            sock.sendto(
                b"\xfe\xfd\x01" + instance + challenge + b"\0",
                addr,
            )

            print(f"QR2: challenge sent to {addr}", flush=True)

        elif kind == 0x01:
            session = sessions.get(session_id)

            if not session:
                print("QR2: unsolicited response", flush=True)
                continue

            if not hmac.compare_digest(
                payload, session["expected"] + b"\0"
            ):
                print("QR2: invalid challenge response", flush=True)
                continue

            session["verified"] = True
            session["last_seen"] = now

            print(
                f"QR2: challenge verified; registered {addr}",
                flush=True,
            )

        elif kind == 0x08:
            session = sessions.get(session_id)

            if session and session["verified"]:
                session["last_seen"] = now
                print(f"QR2: keepalive {addr}", flush=True)

        else:
            print(
                f"QR2: packet type={kind:#04x} bytes={len(packet)}",
                flush=True,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", choices=GAME_CODES, default="heartgold")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--service", choices=("all", "peerchat", "qr2"), default="all")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--enroll-existing", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return self_test(args.game)
    stop = threading.Event()
    if args.service == "peerchat":
        with create_peerchat_server() as chat:
            return chat.serve_forever()
    with create_qr2_socket() as qr2:
        if args.service == "qr2":
            return serve_qr2(qr2, stop)
        with create_server(args.port, args.enroll_existing, game=args.game) as server:
            with serving(create_gamespy_server(server)), serving(create_peerchat_server()), \
                    worker("GameSpy-QR2", serve_qr2, stop.set, qr2, stop):
                print(f"Local WFC for {args.game} on {LOOPBACK} "
                      f"(NAS {args.port}, GP 29900, QR2 27900, PeerChat 6667)", flush=True)
                server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
