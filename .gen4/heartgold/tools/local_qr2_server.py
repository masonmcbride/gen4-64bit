#!/usr/bin/env -S uv run --managed-python --script

import base64
import hmac
import secrets
import socket
import time

PORT = 27900

GAME_KEYS = {
    b"pokemondpds": b"1vTlwb",
}

import threading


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



def create_qr2_socket(port=PORT):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", port))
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

            if game not in GAME_KEYS:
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
                    GAME_KEYS[game], challenge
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


if __name__ == "__main__":
    stop_event = threading.Event()
    with create_qr2_socket() as sock:
        try:
            serve_qr2(sock, stop_event)
        except KeyboardInterrupt:
            stop_event.set()
