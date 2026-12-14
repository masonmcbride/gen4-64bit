from local_plaza_channels import Channels
"""Local GameSpy PeerChat transport for the original Nintendo PPW client."""

import argparse
import re
import secrets
import socket
import socketserver
import threading

HOST = "127.0.0.1"
PORT = 6667

GAME_KEYS = {
    b"pokemonplatds": b"IIup73",
}


class ChatCipher:
    """Nintendo gs_prepare_key and gs_crypt semantics."""

    def __init__(self, key):
        if not key:
            raise ValueError("Empty cipher key")

        self.state = list(range(255, -1, -1))
        self.x = self.y = 0
        j = 0

        for i in range(256):
            j = (
                j + self.state[i] + key[i % len(key)]
            ) & 255
            self.state[i], self.state[j] = (
                self.state[j], self.state[i]
            )

    def crypt(self, data):
        out = bytearray(data)
        s = self.state
        x, y = self.x, self.y

        for i in range(len(out)):
            x = (x + 1) & 255
            y = (y + s[x]) & 255
            s[x], s[y] = s[y], s[x]
            out[i] ^= s[(s[x] + s[y]) & 255]

        self.x, self.y = x, y
        return bytes(out)


def xcode(data, key):
    return bytes(
        c ^ key[i % len(key)]
        for i, c in enumerate(data)
    )


def wire_key():
    # Printable, non-delimiting bytes for the plaintext 705 reply.
    alphabet = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return bytes(secrets.choice(alphabet) for _ in range(16))


class PeerChatHandler(socketserver.BaseRequestHandler):


    def send_line(self, line):
        with self.server.lock:
            data = line + b"\r\n"
            if self.tx is not None:
                data = self.tx.crypt(data)
            self.request.sendall(data)

    def read_line(self):
        while b"\n" not in self.buffer:
            data = self.request.recv(4096)
            if not data:
                raise EOFError

            if self.rx is not None:
                data = self.rx.crypt(data)

            self.buffer += data

            if len(self.buffer) > 65536:
                raise ValueError("Oversized PeerChat frame")

        line, self.buffer = self.buffer.split(b"\n", 1)
        return line.rstrip(b"\r")

    def negotiate(self):
        line = self.read_line()
        parts = line.split()

        if (
            len(parts) != 4
            or parts[:2] != [b"CRYPT", b"des"]
            or parts[3] not in GAME_KEYS
        ):
            raise ValueError("Unsupported CRYPT negotiation")

        game_key = GAME_KEYS[parts[3]]
        client_output = wire_key()
        client_input = wire_key()

        if self.buffer:
            raise ValueError("Unexpected pre-negotiation data")

        self.send_line(
            b":localhost 705 * "
            + client_output + b" " + client_input
        )

        # Client output is server input, and vice versa.
        self.rx = ChatCipher(xcode(client_output, game_key))
        self.tx = ChatCipher(xcode(client_input, game_key))

        print(
            "PeerChat: encrypted transport negotiated",
            flush=True,
        )

    def register(self):
        user = None
        nick = None

        while user is None or nick is None:
            line = self.read_line()
            command, _, args = line.partition(b" ")
            command = command.upper()

            if command == b"USRIP":
                self.send_line(
                    b":localhost 302 * :*=+user@127.0.0.1"
                )
            elif command == b"USER":
                user = args
            elif command == b"NICK":
                candidate = args.lstrip(b":")
                if not re.fullmatch(
                    rb"N_-?[0-9]+_[0-9]{1,3}", candidate
                ):
                    raise ValueError("Unexpected Plaza nickname format")
                nick = candidate
            else:
                raise ValueError(
                    "Unexpected registration command: "
                    + command.decode("ascii", errors="replace")
                )

        with self.server.lock:
            if nick in self.server.nicknames:
                self.send_line(
                    b":localhost 433 * " + nick
                    + b" :Nickname already in use"
                )
                raise ValueError("Duplicate nickname")

            self.server.nicknames.add(nick)
            self.nick = nick
            self.server.clients[nick] = self

        self.send_line(
            b":localhost 001 " + nick
            + b" :Welcome to the local Nintendo lobby"
        )

        print(
            "PeerChat: original nickname registration completed",
            flush=True,
        )


    def dispatch_channel(self, command, args):
        with self.server.lock:
            return self.server.channels.dispatch(
                self, command, args
            )

    def handle(self):
        self.rx = None
        self.tx = None
        self.nick = None
        self.buffer = b""

        self.request.settimeout(120)

        print("PeerChat: TCP connection accepted", flush=True)

        try:
            self.negotiate()
            self.register()
            self.request.settimeout(None)

            while True:
                line = self.read_line()
                command, _, args = line.partition(b" ")
                command = command.upper()

                if command == b"PING":
                    self.send_line(b"PONG " + args)
                elif command == b"QUIT":
                    break

                elif self.dispatch_channel(command, args):
                    continue
                else:
                    # Do not fabricate successful channel responses.
                    print(
                        "PeerChat: next protocol operation: "
                        + command.decode("ascii", errors="replace"),
                        flush=True,
                    )
                    break

        except EOFError:
            pass
        except (ValueError, OSError) as error:
            print(
                f"PeerChat: session ended: {error}",
                flush=True,
            )
        finally:
            if self.nick is not None:
                with self.server.lock:
                    self.server.channels.disconnect(self)
                    self.server.clients.pop(self.nick, None)
                    self.server.nicknames.discard(self.nick)


class PeerChatServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_peerchat_server(port=PORT):
    server = PeerChatServer((HOST, port), PeerChatHandler)
    server.lock = threading.RLock()
    server.nicknames = set()
    server.clients = {}
    server.channels = Channels()
    return server


def self_test():
    key = b"IIup73"
    data = bytes(range(256)) * 4

    encrypted = ChatCipher(key).crypt(data)
    assert encrypted != data
    assert ChatCipher(key).crypt(encrypted) == data

    split = ChatCipher(key)
    assert (
        split.crypt(data[:17]) + split.crypt(data[17:])
        == encrypted
    )

    print("PASS: cipher round-trip and stream continuity")

    with create_peerchat_server(0) as server:
        worker = threading.Thread(
            target=server.serve_forever, daemon=True
        )
        worker.start()

        try:
            with socket.create_connection(
                server.server_address, timeout=3
            ) as client:

                client.sendall(
                    b"CRYPT des 1 pokemonplatds\r\n"
                )

                def read_line(cipher=None):
                    result = bytearray()
                    while not result.endswith(b"\r\n"):
                        byte = client.recv(1)
                        assert byte, "Unexpected EOF"
                        result += (
                            cipher.crypt(byte)
                            if cipher else byte
                        )
                    return bytes(result[:-2])

                parts = read_line().split()
                assert parts[:3] == [
                    b":localhost", b"705", b"*"
                ]

                tx = ChatCipher(xcode(parts[3], key))
                rx = ChatCipher(xcode(parts[4], key))

                client.sendall(tx.crypt(b"USRIP\r\n"))
                assert b"127.0.0.1" in read_line(rx)

                client.sendall(tx.crypt(
                    b"USER test localhost localhost :DWCName\r\n"
                    b"NICK N_123456_001\r\n"
                ))

                reply = read_line(rx)
                assert reply.startswith(
                    b":localhost 001 N_123456_001 "
                )

                client.sendall(tx.crypt(b"PING :probe\r\n"))
                assert read_line(rx) == b"PONG :probe"

                client.sendall(tx.crypt(b"QUIT\r\n"))

                print("PASS: encrypted TCP negotiation")
                print("PASS: encrypted USRIP response")
                print("PASS: nickname registration")
                print("PASS: encrypted PING/PONG")

        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        self_test()
    else:
        with create_peerchat_server() as server:
            print("PeerChat listening on 127.0.0.1:6667")
            server.serve_forever()
