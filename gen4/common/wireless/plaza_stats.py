"""Local Nintendo Plaza StatsUpload protocol."""

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit, unquote

KEY = b"uLMOGEiiJogofchScpXb"
MULTIPLIER = 0x244FD
INCREMENT = 0x6015
MODULUS = 0x10000000
CHECKSUM_KEY = 0x5B440E7E

ENDPOINTS = {
    "checkProfile.asp",
    "getSchedule.asp",
    "getVIP.asp",
    "getQuestionnaire.asp",
    "submitQuestionnaire.asp",
}

class ProtocolError(ValueError):
    pass


def scramble(data, total):
    state = (total | (total << 16)) & 0xffffffff
    result = bytearray()

    for value in data:
        state = (
            (MULTIPLIER * state + INCREMENT) & 0xffffffff
        ) % MODULUS

        result.append(value ^ ((state >> 16) & 255))

    return bytes(result)



WIRE_ALPHABET = b'-_='


def wire_base64(data):
    return base64.b64encode(data).translate(
        bytes.maketrans(b"+/=", WIRE_ALPHABET)
    )


def decode_base64(value):
    try:
        raw = base64.b64decode(
            value.encode("ascii").translate(
                bytes.maketrans(WIRE_ALPHABET, b"+/=")
            ),
            validate=True,
        )
        if wire_base64(raw).decode("ascii") != value:
            raise ProtocolError("noncanonical base64")
        return raw
    except (ValueError, binascii.Error) as error:
        raise ProtocolError("invalid base64") from error


def decode_upload(encoded, expected_pid):
    raw = decode_base64(encoded)

    if len(raw) < 12 or len(raw) > 65536:
        raise ProtocolError("invalid upload extent")

    total = struct.unpack_from(">I", raw)[0] ^ CHECKSUM_KEY
    decoded = scramble(raw[4:], total)

    if sum(decoded) & 0xffffffff != total:
        raise ProtocolError("invalid upload checksum")

    pid, size = struct.unpack_from("<II", decoded)

    if pid != expected_pid or size != len(decoded) - 8:
        raise ProtocolError("upload identity or size mismatch")

    body = decoded[8:]

    if len(body) < 20:
        raise ProtocolError("short web request header")

    identity, version = struct.unpack_from("<IH", body)

    if identity != pid or version != 1:
        raise ProtocolError("invalid web request header")

    return body


def signed_response(body):
    encoded = wire_base64(body)

    digest = hashlib.sha1(
        KEY + encoded + KEY
    ).hexdigest().encode("ascii")

    return body + digest


class PlazaStats:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.challenges = {}
        self.identities = {}

    def register(self, pid):
        with self.lock:
            self.identities[pid] = time.monotonic()

    def authenticated(self, pid):
        registered = self.identities.get(pid)

        return (
            registered is not None
            and time.monotonic() - registered < 3600
        )

    def challenge(self, pid):
        nonce = secrets.token_hex(16).encode("ascii")

        digest = hashlib.sha1(
            KEY + nonce
        ).hexdigest()

        self.challenges[pid] = (
            digest,
            time.monotonic() + 600,
        )

        return nonce

    def verify(self, pid, digest):
        entry = self.challenges.get(pid)

        return (
            entry is not None
            and time.monotonic() < entry[1]
            and hmac.compare_digest(entry[0], digest)
        )

    def response(self, endpoint, pid, body):

        expected = {
            "checkProfile.asp": 168,
            "getSchedule.asp": 20,
            "getVIP.asp": 24,
            "getQuestionnaire.asp": 20,
            "submitQuestionnaire.asp": 44,
        }[endpoint]

        if len(body) != expected:
            raise ProtocolError(
                f"{endpoint}: expected {expected} bytes, "
                f"received {len(body)}"
            )

        # Four-byte response header followed by the
        # endpoint-specific binary record.
        if endpoint == "checkProfile.asp":
            profile = body[20:]

            if len(profile) != 0x94:
                raise ProtocolError("invalid profile extent")

            destination = self.root / f"profile-{pid}.bin"
            destination.write_bytes(profile)

            return bytes(4) + profile

        if endpoint == "getVIP.asp":
            return bytes(4)

        if endpoint == "getSchedule.asp":
            path = self.root / "schedule.bin"

            if not path.exists():
                raise ProtocolError(
                    "schedule.bin configuration required"
                )

            schedule = path.read_bytes()

            if len(schedule) < 16:
                raise ProtocolError("short schedule record")

            return bytes(4) + schedule

        if endpoint == "getQuestionnaire.asp":
            path = self.root / "questionnaire.bin"

            if not path.exists():
                raise ProtocolError(
                    "questionnaire.bin configuration required"
                )

            questionnaire = path.read_bytes()

            if len(questionnaire) != 0x2d8:
                raise ProtocolError(
                    "invalid questionnaire extent"
                )

            return bytes(4) + questionnaire

        if endpoint == "submitQuestionnaire.asp":
            if len(body) != 44:
                raise ProtocolError(
                    "invalid questionnaire submission extent"
                )

            destination = self.root / f"survey-{pid}.bin"
            destination.write_bytes(body)

            return bytes(4)

        raise ProtocolError("unknown endpoint")

    def handle(self, url):
        parsed = urlsplit(url)
        endpoint = parsed.path.rsplit("/", 1)[-1]

        if endpoint not in ENDPOINTS:
            return None

        if "/web/enc/lobby/" not in parsed.path:
            return None

        fields = {}

        for part in parsed.query.split("&"):
            key, separator, value = part.partition("=")

            if not separator or key in fields:
                raise ProtocolError("invalid query fields")

            fields[key] = unquote(value)

        pid = int(fields["pid"])

        with self.lock:
            if not self.authenticated(pid):
                raise ProtocolError("unverified GameSpy identity")

            if "hash" not in fields:
                if set(fields) != {"pid"}:
                    raise ProtocolError("invalid challenge request")

                return self.challenge(pid)

            if set(fields) != {"pid", "hash", "data"}:
                raise ProtocolError("invalid upload request")

            if not self.verify(pid, fields["hash"]):
                raise ProtocolError("invalid challenge proof")

            body = decode_upload(fields["data"], pid)

            response = self.response(endpoint, pid, body)

            print(
                "Plaza StatsUpload:", endpoint,
                "validated; response bytes:", len(response),
                flush=True,
            )

            return signed_response(response)


def self_test():
    import tempfile

    scratch = Path(__file__).resolve().parents[3] / 'build/tmp'
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        server = PlazaStats(directory)

        pid = 12345
        server.register(pid)

        nonce = server.challenge(pid)

        assert len(nonce) == 32

        digest = hashlib.sha1(
            KEY + nonce
        ).hexdigest()

        assert server.verify(pid, digest)
        assert not server.verify(pid, "0" * 40)
        assert not server.authenticated(pid + 1)

        profile = bytes(0x94)

        body = (
            struct.pack("<IH", pid, 1)
            + bytes(14)
            + profile
        )

        packet = struct.pack(
            "<II", pid, len(body)
        ) + body

        total = sum(packet)

        raw = (
            struct.pack(">I", total ^ CHECKSUM_KEY)
            + scramble(packet, total)
        )

        encoded = wire_base64(raw).decode("ascii")

        assert decode_upload(encoded, pid) == body

        try:
            decode_upload(encoded, pid + 1)
        except ProtocolError:
            pass
        else:
            raise AssertionError("PID mismatch accepted")

        response = server.response(
            "checkProfile.asp", pid, body
        )

        assert len(response) == 0x98
        assert len(signed_response(response)) == 0x98 + 40

        print("PASS StatsUpload protocol regression tests")


if __name__ == "__main__":
    self_test()
