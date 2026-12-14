#!/usr/bin/env python3
"""Local connection test, NAS, GameSpy, PeerChat, QR2 and Plaza stats services.

CaseSignal browser authorization is separate from the original lobby protocol.
"""

import argparse
import os
from pathlib import Path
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


class GameSpyHandler(socketserver.BaseRequestHandler):
    """Local GameSpy presence transport; authentication not yet enabled."""

    def handle(self):
        self.request.settimeout(10)
        challenge = secrets.token_hex(16)

        greeting = (
            "\\lc\\1\\challenge\\" + challenge
            + "\\id\\1\\final\\"
        ).encode("ascii")
        self.request.sendall(greeting)
        print("Local GameSpy: server challenge issued", flush=True)

        data = bytearray()
        terminator = b"\\final\\"

        try:
            while terminator not in data:
                chunk = self.request.recv(4096)
                if not chunk:
                    print(
                        "Local GameSpy: client disconnected; "
                        f"received_bytes={len(data)}; "
                        f"complete_frame={terminator in data}",
                        flush=True,
                    )
                    return
                data.extend(chunk)
                if len(data) > 8192:
                    raise ValueError("Oversized GameSpy message")

            frame = bytes(data[:data.index(terminator) + len(terminator)])
            if not frame.startswith(b"\\login\\"):
                print("Local GameSpy: unexpected command", flush=True)
                return

            parts = frame.split(b"\\")
            fields = {}
            for index in range(1, len(parts) - 1, 2):
                key = parts[index].decode("ascii")
                value = parts[index + 1].decode("ascii")
                if key in fields:
                    raise ValueError("Duplicate GameSpy field")
                fields[key] = value

            token = fields.get("authtoken", "")
            with self.server.nas_server.registry_lock:
                session = self.server.nas_server.sessions.get(token)

            print(
                "Local GameSpy: login received; "
                f"fields={sorted(fields)}; "
                f"NAS session known={session is not None}; "
                f"client challenge present={bool(fields.get('challenge'))}; "
                f"response present={bool(fields.get('response'))}",
                flush=True,
            )

            client_challenge = fields.get("challenge", "")
            client_response = fields.get("response", "")

            if (
                session is None
                or not session.get("authenticated")
                or len(client_challenge) != 32
                or len(client_response) != 32
            ):
                print("Local GameSpy: invalid login session", flush=True)
                return

            expected = gamespy_digest(
                session["challenge"], token,
                client_challenge, challenge,
            )
            if not hmac.compare_digest(expected, client_response):
                print("Local GameSpy: client proof rejected", flush=True)
                return

            identity = session["identity"]
            user_id = gamespy_identity_id(identity, "user")
            profile_id = gamespy_identity_id(identity, "profile")
            self.server.nas_server.plaza_stats.register(profile_id)
            session_key = secrets.randbelow(2147483646) + 1

            proof = gamespy_digest(
                session["challenge"], token,
                challenge, client_challenge,
            )

            reply = (
                "\\lc\\2"
                + "\\sesskey\\" + str(session_key)
                + "\\userid\\" + str(user_id)
                + "\\profileid\\" + str(profile_id)
                + "\\proof\\" + proof
                + "\\id\\1\\final\\"
            ).encode("ascii")

            self.request.sendall(reply)
            print(
                "Local GameSpy: client proof verified; "
                "server proof issued; session established",
                flush=True,
            )

            # Preserve the TCP session for subsequent original
            # GameSpy messages. Do not invent responses to commands
            # that have not yet been implemented.
            self.request.settimeout(None)
            pending = bytearray(
                data[data.index(terminator) + len(terminator):]
            )
            while True:
                while terminator in pending:
                    end = pending.index(terminator) + len(terminator)
                    message = bytes(pending[:end])
                    del pending[:end]
                    parts = message.split(b"\\")
                    command = (
                        parts[1].decode("ascii", errors="replace")
                        if len(parts) > 1 else "unknown"
                    )
                    # Original GameSpy profile lookup and registration.
                    if command in ("getprofile", "updatepro"):
                        items = message.split(b"\\")
                        request_fields = {}
                        for index in range(1, len(items) - 1, 2):
                            key = items[index].decode("ascii")
                            value = items[index + 1].decode("ascii")
                            if key in request_fields:
                                raise ValueError("Duplicate GameSpy profile field")
                            request_fields[key] = value

                        if request_fields.get("sesskey") != str(session_key):
                            raise ValueError("Invalid GameSpy profile session key")

                        with self.server.nas_server.registry_lock:
                            profiles = self.server.nas_server.__dict__.setdefault(
                                "gamespy_profiles", {}
                            )
                            profile = profiles.setdefault(
                                identity, {"lastname": ""}
                            )

                            if command == "updatepro":
                                if set(request_fields) - {
                                    "updatepro", "sesskey", "lastname", "final"
                                }:
                                    raise ValueError("Unsupported profile update field")
                                lastname = request_fields.get("lastname")
                                if lastname is None or not (
                                    1 <= len(lastname) <= 20
                                ) or "\\\\" in lastname:
                                    raise ValueError("Invalid profile lastname")
                                profile["lastname"] = lastname
                                print(
                                    "Local GameSpy: authenticated profile lastname updated",
                                    flush=True,
                                )
                            else:
                                requested_profile = request_fields.get("profileid")
                                operation_id = request_fields.get("id")
                                if (
                                    requested_profile != str(profile_id)
                                    or not operation_id
                                    or not operation_id.isdecimal()
                                    or int(operation_id) <= 0
                                ):
                                    raise ValueError("Invalid GameSpy profile request")
                                lastname = profile["lastname"]

                        if command == "getprofile":
                            reply = (
                                "\\pi\\"
                                + "\\profileid\\" + str(profile_id)
                                + "\\lastname\\" + lastname
                                + "\\sig\\0"
                                + "\\id\\" + operation_id
                                + "\\final\\"
                            ).encode("ascii")
                            self.request.sendall(reply)
                            print(
                                "Local GameSpy: profile response issued; "
                                f"operation={operation_id}; "
                                f"lastname_present={bool(lastname)}",
                                flush=True,
                            )
                        continue

                    print(
                        f"Local GameSpy: subsequent command={command}; "
                        f"bytes={len(message)}; response not implemented",
                        flush=True,
                    )
                if len(pending) > 8192:
                    raise ValueError("Oversized subsequent message")
                chunk = self.request.recv(4096)
                if not chunk:
                    print("Local GameSpy: client disconnected", flush=True)
                    return
                pending.extend(chunk)
        except (OSError, ValueError, UnicodeError) as error:
            print(
                f"Local GameSpy: transport/parser error: "
                f"{type(error).__name__}; "
                f"received_bytes={len(data)}; "
                f"complete_frame={terminator in data}",
                flush=True,
            )


class GameSpyServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_gamespy_server(nas_server, port=29900):
    server = GameSpyServer(("127.0.0.1", port), GameSpyHandler)
    server.nas_server = nas_server
    return server


from local_plaza_stats import PlazaStats, ProtocolError


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):

        try:
            response = self.server.plaza_stats.handle(self.path)
        except (ProtocolError, ValueError, KeyError) as error:
            print("Plaza StatsUpload rejected:", error, flush=True)
            self.send_error(400, "Invalid Plaza request")
            return

        if response is not None:
            self.send_response(200)
            self.send_header(
                "Content-Type", "application/octet-stream"
            )
            self.send_header("Content-Length", str(len(response)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(response)
            self.close_connection = True
            return

        if self.path != "/conntest":
            self.send_error(404, "Unsupported WFC endpoint")
            return

        body = b""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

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
            gamecd = fields["gamecd"].decode("ascii")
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

        # Do not log credentials, console identifiers, or raw POST data.
        print(f"Local NAS: action={action} validated", flush=True)

        identity = (userid, gamecd)
        credential = hmac.digest(
            self.server.credential_key, passwd, "sha256"
        )

        with self.server.registry_lock:
            if action == "acctcreate":
                existing = self.server.credentials.get(identity)
                if existing is None:
                    self.server.accounts.add(identity)
                    self.server.credentials[identity] = credential
                    print("Local NAS: registered console identity", flush=True)
                elif not hmac.compare_digest(existing, credential):
                    self.send_error(403, "NAS identity conflict")
                    return
                response_fields = {"returncd": b"2"}

            elif action == "login":
                existing = self.server.credentials.get(identity)
                if existing is None:
                    if not self.server.enroll_existing:
                        self.send_error(403, "Identity not enrolled")
                        return
                    self.server.accounts.add(identity)
                    self.server.credentials[identity] = credential
                    print("Local NAS: enrolled existing identity", flush=True)
                elif not hmac.compare_digest(existing, credential):
                    self.send_error(403, "Credential mismatch")
                    return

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

            else:
                self.send_error(501, "Unsupported NAS action")
                return

        body = (
            "&".join(
                key + "=" + nas_encode(value)
                for key, value in response_fields.items()
            ) + "\r\n"
        ).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def log_message(self, fmt, *args):
        print(
            f"Local WFC [{self.client_address[0]}] "
            + fmt % args,
            flush=True,
        )


def create_server(port, enroll_existing=False):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.accounts = set()
    server.credentials = {}
    server.sessions = {}
    server.credential_key = secrets.token_bytes(32)
    server.enroll_existing = enroll_existing
    server.registry_lock = threading.Lock()
    profile = Path(os.environ.get("GEN4_RUNTIME_DIR") or Path(__file__).resolve().parents[3] / "profile/heartgold")
    server.plaza_stats = PlazaStats(profile / "plaza-stats")
    return server


def self_test():
    server = create_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        with urlopen(base + "/conntest", timeout=3) as response:
            assert response.status == 200
            assert response.read() == b""
        print("PASS: /conntest returns HTTP 200")

        for payload in (b"2", b"acctcreate", bytes(range(256))):
            assert nas_decode(nas_encode(payload)) == payload
        print("PASS: Nintendo NAS Base64 round trips")

        request_body = (
            "action=" + nas_encode(b"acctcreate")
            + "&userid=" + nas_encode(b"123456789")
            + "&gamecd=" + nas_encode(b"IPKE")
            + "&passwd=" + nas_encode(b"test")
        ).encode("ascii")

        request = Request(
            base + "/ac", data=request_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            assert response.status == 200
            response_body = response.read()
            assert nas_fields(response_body.rstrip(b"\r\n"))["returncd"] == b"2"
        print("PASS: NAS acctcreate returns encoded returncd=2")
        login_body = (
            "action=" + nas_encode(b"login")
            + "&userid=" + nas_encode(b"987654321")
            + "&gamecd=" + nas_encode(b"IPKE")
            + "&passwd=" + nas_encode(b"local-test-credential")
        ).encode("ascii")

        def login_request(body=login_body):
            return Request(base + "/ac", data=body, method="POST")

        try:
            urlopen(login_request(), timeout=3)
            raise AssertionError("Unknown identity accepted")
        except HTTPError as error:
            assert error.code == 403
        print("PASS: unknown login denied")

        server.enroll_existing = True

        with urlopen(login_request(), timeout=3) as response:
            assert response.status == 200
            response_body = response.read().rstrip(b"\r\n")
            assert b"&token=" in response_body
            assert b"&challenge=" in response_body
            fields = nas_fields(response_body)
            assert fields["returncd"] == b"0"
            token = fields["token"].decode("ascii")
            challenge = fields["challenge"].decode("ascii")
            assert len(challenge) == 8
            assert server.sessions[token]["challenge"] == challenge

        print("PASS: NAS login issues session credentials")

        wrong = login_body.replace(
            nas_encode(b"local-test-credential").encode("ascii"),
            nas_encode(b"wrong-password").encode("ascii"),
        )
        try:
            urlopen(login_request(wrong), timeout=3)
            raise AssertionError("Credential mismatch accepted")
        except HTTPError as error:
            assert error.code == 403

        print("PASS: NAS credential mismatch denied")


        with create_gamespy_server(server, 0) as gamespy:
            worker = threading.Thread(
                target=gamespy.serve_forever, daemon=True
            )
            worker.start()
            try:
                def connect_and_login(valid):
                    with socket.create_connection(
                        ("127.0.0.1", gamespy.server_address[1]),
                        timeout=3,
                    ) as sock:
                        sock.settimeout(3)
                        greeting = sock.recv(512)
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
                        result = sock.recv(1024)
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

                connect_and_login(False)
                print("PASS: invalid GameSpy MD5 proof rejected")
                connect_and_login(True)
                print("PASS: valid GameSpy login and server proof")
            finally:
                gamespy.shutdown()
                worker.join()


    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--enroll-existing", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return

    from local_qr2_server import create_qr2_socket, serve_qr2
    from local_peerchat_server import create_peerchat_server

    stop_event = threading.Event()

    with create_server(
        args.port, enroll_existing=args.enroll_existing
    ) as server:
        with create_gamespy_server(server) as gamespy:
            with create_qr2_socket() as qr2, create_peerchat_server() as peerchat:
                workers = [
                    threading.Thread(
                        target=peerchat.serve_forever,
                        name='GameSpy-PeerChat',
                        daemon=True,
                    ),
                    threading.Thread(
                        target=gamespy.serve_forever,
                        name="GameSpy-GP",
                        daemon=True,
                    ),
                    threading.Thread(
                        target=serve_qr2,
                        args=(qr2, stop_event),
                        name="GameSpy-QR2",
                        daemon=True,
                    ),
                ]

                print(
                    "\nLocal Nintendo WFC Backend\n"
                    "--------------------------------------------\n"
                    f"  NAS           TCP   127.0.0.1:{args.port}\n"
                    "  GameSpy GP    TCP   127.0.0.1:29900\n"
                    "  GameSpy QR2   UDP   127.0.0.1:27900\n"
                    "  PeerChat      TCP   127.0.0.1:6667\n"
                    "--------------------------------------------\n"
                    "All services ready.\n",
                    flush=True,
                )

                for worker in workers:
                    worker.start()

                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    stop_event.set()
                    gamespy.shutdown()
                    peerchat.shutdown()

                    for worker in workers:
                        worker.join()


if __name__ == "__main__":
    main()
