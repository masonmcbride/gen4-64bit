"""Stateful local Plaza channel registry."""

import fnmatch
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


class Channels:
    def __init__(self):
        self.rooms = {}

    def numeric(self, client, code, payload):
        client.send_line(
            b":localhost " + str(code).encode()
            + b" " + client.nick + b" " + payload
        )

    def broadcast(self, room, line):
        for client in list(room.members.values()):
            try:
                client.send_line(line)
            except OSError:
                pass

    def names(self, client, room):
        names = b" ".join(
            (b"@" if i == 0 else b"") + nick
            for i, nick in enumerate(room.members)
        )
        self.numeric(
            client, 353,
            b"= " + room.name + b" :" + names
        )
        self.numeric(
            client, 366,
            room.name + b" :End of NAMES"
        )

    def remove(self, client, name):
        room = self.rooms.get(name)

        if room is None or client.nick not in room.members:
            return

        self.broadcast(
            room,
            b":" + client.nick + b"!user@localhost PART " + name
        )

        room.members.pop(client.nick, None)
        room.user_keys.pop(client.nick, None)

        if not room.members:
            del self.rooms[name]

    def disconnect(self, client):
        for name in list(self.rooms):
            self.remove(client, name)


    @staticmethod
    def key_fields(payload):
        if not payload:
            return []

        if not payload.startswith(b"\\"):
            raise ValueError("Invalid key field delimiter")

        return payload[1:].split(b"\\")

    @staticmethod
    def pack_fields(fields):
        return b"".join(b"\\" + field for field in fields)

    def dispatch_keys(self, client, command, args):
        head, separator, payload = args.partition(b" :")

        if not separator:
            raise ValueError("Missing metadata payload")

        words = head.split()

        if not words:
            raise ValueError("Missing metadata channel")

        name = words[0]
        room = self.rooms.get(name)

        if room is None or client.nick not in room.members:
            self.numeric(
                client, 442, name + b" :Not on channel"
            )
            return True

        fields = self.key_fields(payload)

        if command in (b"SETCKEY", b"SETCHANKEY"):
            if len(fields) % 2:
                raise ValueError("Incomplete key-value pair")

            if command == b"SETCKEY":
                if len(words) != 2:
                    raise ValueError("Invalid SETCKEY arguments")

                target = words[1]

                if target != client.nick:
                    self.numeric(
                        client, 482,
                        name + b" :Cannot change another user"
                    )
                    return True

                storage = room.user_keys.setdefault(target, {})

            else:
                if len(words) != 1:
                    raise ValueError("Invalid SETCHANKEY arguments")

                if next(iter(room.members), None) != client.nick:
                    self.numeric(
                        client, 482, name + b" :Not operator"
                    )
                    return True

                storage = room.keys

            changed = []

            for key, value in zip(fields[::2], fields[1::2]):
                if not key or len(key) > 128 or len(value) > 8192:
                    raise ValueError("Invalid metadata extent")

                if storage.get(key) == value:
                    continue

                storage[key] = value

                if key.startswith(b"b_"):
                    changed.extend((key, value))

            if changed:
                encoded = self.pack_fields(changed)

                for peer in list(room.members.values()):
                    if command == b"SETCKEY":
                        self.numeric(
                            peer, 702,
                            name + b" " + target
                            + b" BCAST :" + encoded
                        )
                    else:
                        self.numeric(
                            peer, 704,
                            name + b" BCAST :" + encoded
                        )

            return True

        if command == b"GETCKEY":
            if len(words) != 4:
                raise ValueError("Invalid GETCKEY arguments")

            _, target, cookie, flags = words

            all_users = target == b"*"

            targets = (
                list(room.members)
                if all_users
                else [target]
            )

            for nick in targets:
                storage = room.user_keys.get(nick, {})

                values = [
                    storage.get(key, b"")
                    for key in fields
                ]

                if flags == b"1":
                    for key, value in storage.items():
                        if key.startswith(b"b_") and key not in fields:
                            values.extend((key, value))

                self.numeric(
                    client, 702,
                    name + b" " + nick + b" " + cookie
                    + b" :" + self.pack_fields(values)
                )

            if all_users:
                self.numeric(
                    client, 703,
                    name + b" " + cookie + b" :End of keys"
                )

            return True

        if command == b"GETCHANKEY":
            if len(words) not in (2, 3):
                raise ValueError("Invalid GETCHANKEY arguments")

            cookie = words[1]

            if fields:
                values = [
                    room.keys.get(key, b"")
                    for key in fields
                ]
            else:
                values = [
                    field
                    for item in room.keys.items()
                    for field in item
                ]

            self.numeric(
                client, 704,
                name + b" " + cookie
                + b" :" + self.pack_fields(values)
            )

            return True

        return False


    def dispatch(self, client, command, args):

        if command in (
            b"GETCKEY", b"SETCKEY",
            b"GETCHANKEY", b"SETCHANKEY",
        ):
            return self.dispatch_keys(client, command, args)

        words = args.split()

        if command == b"LIST":
            pattern = words[0] if words else b"*"

            self.numeric(client, 321, b"Channel :Users Name")

            for room in self.rooms.values():
                if ord("s") in room.modes:
                    continue

                if fnmatch.fnmatchcase(room.name, pattern):
                    self.numeric(
                        client, 322,
                        room.name + b" "
                        + str(len(room.members)).encode()
                        + b" :" + room.topic
                    )

            self.numeric(client, 323, b":End of LIST")
            return True

        if command == b"JOIN":
            if not words:
                raise ValueError("Missing channel")

            name = words[0]

            room = self.rooms.setdefault(name, Channel(name))

            if client.nick not in room.members:
                if len(room.members) >= room.limit:
                    self.numeric(
                        client, 471, name + b" :Channel full"
                    )
                    return True

                room.members[client.nick] = client

            self.broadcast(
                room,
                b":" + client.nick
                + b"!user@localhost JOIN :" + name
            )

            self.names(client, room)
            return True

        if command == b"PART":
            if words:
                self.remove(client, words[0])
            return True

        if command == b"NAMES":
            for name in words:
                room = self.rooms.get(name)
                if room:
                    self.names(client, room)
                else:
                    self.numeric(
                        client, 366, name + b" :End of NAMES"
                    )
            return True

        if command == b"MODE":
            if not words:
                raise ValueError("Missing MODE target")

            room = self.rooms.get(words[0])

            if room is None:
                self.numeric(
                    client, 403, words[0] + b" :Unknown channel"
                )
                return True

            if len(words) == 1:
                modes = b"+" + bytes(sorted(room.modes))
                payload = room.name + b" " + modes

                if b"l"[0] in room.modes:
                    payload += b" " + str(room.limit).encode()

                self.numeric(client, 324, payload)
                return True

            if next(iter(room.members), None) != client.nick:
                self.numeric(
                    client, 482, room.name + b" :Not operator"
                )
                return True

            adding = True
            params = iter(words[2:])

            for flag in words[1]:
                if flag == ord("+"):
                    adding = True
                elif flag == ord("-"):
                    adding = False
                elif flag == ord("l"):
                    if adding:
                        room.limit = int(next(params))
                        if not 1 <= room.limit <= 100:
                            raise ValueError("Invalid channel limit")
                        room.modes.add(flag)
                    else:
                        room.modes.discard(flag)
                elif flag in b"spmntie":
                    if adding:
                        room.modes.add(flag)
                    else:
                        room.modes.discard(flag)
                else:
                    raise ValueError("Unsupported channel mode")

            self.broadcast(
                room,
                b":" + client.nick
                + b"!user@localhost MODE " + args
            )
            return True

        if command in (b"PRIVMSG", b"NOTICE", b"UTM", b"ATM"):
            target, separator, message = args.partition(b" ")

            if not separator:
                raise ValueError("Missing message body")

            line = (
                b":" + client.nick + b"!user@localhost "
                + command + b" " + args
            )

            room = self.rooms.get(target)

            if room and client.nick in room.members:
                for nick, peer in room.members.items():
                    if nick != client.nick:
                        peer.send_line(line)

            elif target in client.server.clients:
                client.server.clients[target].send_line(line)

            return True

        return False
