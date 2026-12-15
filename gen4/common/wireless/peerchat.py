"""Stateful local Plaza channels and the original PPW PeerChat protocol."""

import fnmatch
import re
import secrets
import socket
import socketserver
from dataclasses import dataclass, field


@dataclass
class Channel:
    name: bytes
    members: dict = field(default_factory=dict)
    keys: dict = field(default_factory=dict)
    user_keys: dict = field(default_factory=dict)
    modes: set = field(default_factory=set)
    limit: int = 20
    topic: bytes = b""

    def operator(self, client):
        return next(iter(self.members), None) == client.nick

    def set_modes(self, flags, params):
        """Validate the entire command before publishing a new room limit."""
        modes, limit = self.modes.copy(), self.limit
        adding = True
        for flag in flags:
            if flag in b"+-":
                adding = flag == ord("+")
                continue
            if flag not in b"lspmntie":
                raise ValueError("Unsupported channel mode")
            if not adding:
                modes.discard(flag)
                continue
            if flag == ord("l"):
                limit = int(next(params, b""))
                if not 1 <= limit <= 100:
                    raise ValueError("Invalid channel limit")
            modes.add(flag)
        self.modes, self.limit = modes, limit


class Channels:
    def __init__(self):
        self.rooms = {}

    @staticmethod
    def numeric(client, code, *args):
        client.send_line(b" ".join((b":localhost", str(code).encode(), client.nick, *args)))

    @staticmethod
    def message(client, command, args):
        return b":" + client.nick + b"!user@localhost " + command + b" " + args

    def broadcast(self, room, client, command, args):
        line = self.message(client, command, args)
        for peer in list(room.members.values()):
            try:
                peer.send_line(line)
            except OSError:
                pass

    def names(self, client, name):
        room = self.rooms.get(name)
        if room:
            names = b" ".join(room.members)
            self.numeric(client, 353, b"=", name, b":@" + names)
        self.numeric(client, 366, name, b":End of NAMES")

    def remove(self, client, name):
        room = self.rooms.get(name)
        if room is None or client.nick not in room.members:
            return
        self.broadcast(room, client, b"PART", name)
        del room.members[client.nick]
        room.user_keys.pop(client.nick, None)
        if not room.members:
            del self.rooms[name]

    def disconnect(self, client):
        for name in list(self.rooms):
            self.remove(client, name)

    def send_keys(self, client, room, nick, cookie, fields, include_broadcast=False):
        if nick is None:
            values = [room.keys.get(key, b"") for key in fields] if fields else [
                field for pair in room.keys.items() for field in pair]
            self.numeric(client, 704, room.name, cookie, self.pack_fields(values))
            return
        storage = room.user_keys.get(nick, {})
        values = [storage.get(key, b"") for key in fields]
        if include_broadcast:
            for key, value in storage.items():
                if key.startswith(b"b_") and key not in fields:
                    values.extend((key, value))
        self.numeric(client, 702, room.name, nick, cookie, self.pack_fields(values))

    @staticmethod
    def pack_fields(fields):
        return b":" + b"".join(b"\\" + field for field in fields)

    def set_keys(self, client, room, nick, fields):
        if nick is not None and nick != client.nick:
            return self.numeric(client, 482, room.name, b":Cannot change another user")
        if nick is None and not room.operator(client):
            return self.numeric(client, 482, room.name, b":Not operator")
        pairs = list(zip(fields[::2], fields[1::2]))
        if any(not key or len(key) > 128 or len(value) > 8192 for key, value in pairs):
            raise ValueError("Invalid metadata extent")

        storage = room.keys if nick is None else room.user_keys.setdefault(nick, {})
        changed = []
        for key, value in pairs:
            if storage.get(key) != value:
                storage[key] = value
                if key.startswith(b"b_"):
                    changed.extend((key, value))
        if changed:
            payload = self.pack_fields(changed)
            for peer in list(room.members.values()):
                if nick is None:
                    self.numeric(peer, 704, room.name, b"BCAST", payload)
                else:
                    self.numeric(peer, 702, room.name, nick, b"BCAST", payload)

    def dispatch_keys(self, client, command, args):
        head, separator, payload = args.partition(b" :")
        words = head.split()
        if not separator or not words:
            raise ValueError("Missing metadata channel or payload")
        name = words[0]
        room = self.rooms.get(name)
        if room is None or client.nick not in room.members:
            return self.numeric(client, 442, name, b":Not on channel")
        if payload and not payload.startswith(b"\\"):
            raise ValueError("Invalid key field delimiter")
        fields = payload.split(b"\\")[1:]

        if command in (b"SETCKEY", b"SETCHANKEY"):
            user = command == b"SETCKEY"
            if len(fields) % 2 or len(words) != (2 if user else 1):
                raise ValueError("Invalid metadata update")
            self.set_keys(client, room, words[1] if user else None, fields)
        elif command == b"GETCHANKEY":
            if len(words) not in (2, 3):
                raise ValueError("Invalid GETCHANKEY arguments")
            self.send_keys(client, room, None, words[1], fields)
        else:
            if len(words) != 4:
                raise ValueError("Invalid GETCKEY arguments")
            _, target, cookie, flags = words
            for nick in room.members if target == b"*" else [target]:
                self.send_keys(client, room, nick, cookie, fields, flags == b"1")
            if target == b"*":
                self.numeric(client, 703, name, cookie, b":End of keys")

    def mode(self, client, words, args):
        if not words:
            raise ValueError("Missing MODE target")
        room = self.rooms.get(words[0])
        if room is None:
            return self.numeric(client, 403, words[0], b":Unknown channel")
        if len(words) == 1:
            modes = b"+" + bytes(sorted(room.modes))
            if ord("l") in room.modes:
                modes += b" " + str(room.limit).encode()
            return self.numeric(client, 324, room.name, modes)
        if not room.operator(client):
            return self.numeric(client, 482, room.name, b":Not operator")
        room.set_modes(words[1], iter(words[2:]))
        self.broadcast(room, client, b"MODE", args)

    def join(self, client, name):
        room = self.rooms.setdefault(name, Channel(name))
        if client.nick not in room.members:
            if len(room.members) >= room.limit:
                return self.numeric(client, 471, name, b":Channel full")
            room.members[client.nick] = client
        self.broadcast(room, client, b"JOIN", b":" + name)
        self.names(client, name)

    def dispatch(self, client, command, args):
        words = args.split()
        if command in (b"GETCKEY", b"SETCKEY", b"GETCHANKEY", b"SETCHANKEY"):
            self.dispatch_keys(client, command, args)
        elif command == b"LIST":
            pattern = words[0] if words else b"*"
            self.numeric(client, 321, b"Channel :Users Name")
            for room in self.rooms.values():
                if ord("s") not in room.modes and fnmatch.fnmatchcase(room.name, pattern):
                    self.numeric(client, 322, room.name, str(len(room.members)).encode(), b":" + room.topic)
            self.numeric(client, 323, b":End of LIST")
        elif command == b"JOIN":
            if not words:
                raise ValueError("Missing channel")
            self.join(client, words[0])
        elif command == b"PART":
            if words:
                self.remove(client, words[0])
        elif command == b"NAMES":
            for name in words:
                self.names(client, name)
        elif command == b"MODE":
            self.mode(client, words, args)
        elif command in (b"PRIVMSG", b"NOTICE", b"UTM", b"ATM"):
            target, separator, _ = args.partition(b" ")
            if not separator:
                raise ValueError("Missing message body")
            line = self.message(client, command, args)
            room = self.rooms.get(target)
            if room and client.nick in room.members:
                for nick, peer in room.members.items():
                    if nick != client.nick:
                        peer.send_line(line)
            elif target in client.server.clients:
                client.server.clients[target].send_line(line)
        else:
            return False
        return True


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
            if nick in self.server.clients:
                self.send_line(
                    b":localhost 433 * " + nick
                    + b" :Nickname already in use"
                )
                raise ValueError("Duplicate nickname")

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


def self_test(server):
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

        nick = b"N_123456_001"
        client.sendall(tx.crypt(
            b"JOIN #test\r\nMODE #test +l 3\r\n"
            b"SETCHANKEY #test :\\b_count\\2\r\nGETCHANKEY #test 7 :\\b_count\r\n"
        ))
        assert read_line(rx) == b":" + nick + b"!user@localhost JOIN :#test"
        assert read_line(rx) == b":localhost 353 " + nick + b" = #test :@" + nick
        assert read_line(rx) == b":localhost 366 " + nick + b" #test :End of NAMES"
        assert read_line(rx) == b":" + nick + b"!user@localhost MODE #test +l 3"
        assert read_line(rx) == b":localhost 704 " + nick + b" #test BCAST :\\b_count\\2"
        assert read_line(rx) == b":localhost 704 " + nick + b" #test 7 :\\2"
        with server.lock:
            channel = server.channels.rooms[b"#test"]
            try:
                channel.set_modes(b"+sl", iter([b"101"]))
            except ValueError:
                assert channel.limit == 3 and channel.modes == {ord("l")}
            else:
                raise AssertionError("Accepted invalid channel limit")
        client.sendall(tx.crypt(b"QUIT\r\n"))
        print("PASS: PeerChat channel membership, mode rollback and metadata")

        print("PASS: encrypted TCP negotiation")
        print("PASS: encrypted USRIP response")
        print("PASS: nickname registration")
        print("PASS: encrypted PING/PONG")
