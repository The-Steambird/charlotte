import struct

from dataclasses import dataclass

from capture.crypto import FRAMING_SIZE, MAGIC_START, find_session_key, parse, server_seeds, xor
from capture.proto import fields
from utils.strings import translate
lazy from utils.reporter import Reporter


PORTS = (22101, 22102)

# A gap in the segments is skipped after this many seconds. The game doesn't resend a segment that
# only the capture missed.
GAP_SECONDS = 3.0
# The client's clock is searched up to 10 s before and after the server's timestamp.
SESSION_WINDOW_MS = 10_000
RECOVERY_TRIES = 3


@dataclass
class Command:
    id: int
    body: bytes
    from_server: bool


class Kcp:
    """Puts the messages of one direction back together from their KCP segments. A segment has KCP's
    usual 24-byte header with a 4-byte token added after `conv`, and then 4 unknown bytes before the
    data. Only segments with `cmd` 81 carry data, while the others are acknowledgments and window
    probes. Repeated segments are dropped by their sequence number."""

    def __init__(self, conv: int):
        self.conv = conv
        self.next = 0
        self.pending = {}
        self.parts = []
        self.gap_since = None
        self.skipped = 0

    def feed(self, data: bytes, now: float) -> list[bytes]:
        header_size = 32
        pos = 0
        while pos + header_size <= len(data):
            conv, _, cmd, frg, _, _, sn, _, size = struct.unpack_from("<IIBBHIIII", data, pos)
            start = pos + header_size
            end = start + size
            # A segment the capture cut short is treated as missed.
            if end > len(data):
                break
            if conv == self.conv and cmd == 81 and sn >= self.next:
                self.pending[sn] = (frg, data[start:end])
            pos = end

        messages = self.drain()
        if not self.pending:
            self.gap_since = None
        elif self.gap_since is None or messages:
            self.gap_since = now
        elif now - self.gap_since >= GAP_SECONDS:
            self.skip_gap()
            messages += self.drain()
        return messages

    def drain(self) -> list[bytes]:
        messages = []
        while self.next in self.pending:
            frg, part = self.pending.pop(self.next)
            self.next += 1
            self.parts.append(part)
            if frg == 0:
                messages.append(b"".join(self.parts))
                self.parts = []
        return messages

    def skip_gap(self):
        """Drops everything up to the first pending segment with `frg` 0, which is the last segment
        of a message. That is usually the message with the gap. If the gap is at the end of its
        message, the next message is dropped too, and both are counted as one."""
        ends = [sn for sn, (frg, _) in self.pending.items() if frg == 0]
        if not ends:
            return
        end = min(ends)
        self.pending = {sn: part for sn, part in self.pending.items() if sn > end}
        self.next = end + 1
        self.parts = []
        self.gap_since = None
        self.skipped += 1


class Sniffer:
    def __init__(self, dispatch_keys: dict[int, bytes], rsa_keys: list, reporter: Reporter):
        self.dispatch_keys = dispatch_keys
        self.rsa_keys = rsa_keys
        self.reporter = reporter
        self.logged_in = False
        self.warned_login_missed = False
        self.decrypted = False
        self.broken = 0
        self.kcp = {}
        self.skipped_earlier = 0
        self.reset()

    def reset(self):
        self.skipped_earlier = self.skipped
        self.kcp = {}
        self.key = None
        self.session = False
        self.dead = False
        self.seeds = []
        self.sent_ms = 0
        self.waiting = []
        self.waiting_bytes = 0
        self.tried = 0

    def report_unrecovered(self):
        """Reports an error when the connection or the capture ended while messages were still
        waiting for the session key."""
        if not self.waiting or self.session or self.dead:
            return
        if self.seeds:
            self.report_out_of_window()
        else:
            self.reporter.log("error", translate("CAPTURE_LOGIN_REPLY_MISSED"))
        self.waiting = []

    def finish(self):
        self.report_unrecovered()
        if self.logged_in and not self.decrypted:
            self.reporter.log("warning", translate("CAPTURE_NOTHING_DECRYPTED"))

    @property
    def skipped(self) -> int:
        return self.skipped_earlier + sum(kcp.skipped for kcp in self.kcp.values())

    def feed(self, payload: bytes, src: int, dst: int, now: float) -> list[Command]:
        if src not in PORTS and dst not in PORTS:
            return []
        from_server = src in PORTS
        # Starts over when a new login begins. Packets of 20 bytes or less are handshakes, and the
        # client opens a connection with one that has 255 in its first 4 bytes.
        if len(payload) <= 20:
            if int.from_bytes(payload[:4]) == 0xFF:
                self.report_unrecovered()
                self.reset()
                if not self.logged_in:
                    self.reporter.log("info", translate("CAPTURE_LOGIN_DETECTED"))
                self.logged_in = True
            return []
        if not self.logged_in:
            if not self.warned_login_missed:
                self.reporter.log("warning", translate("CAPTURE_LOGIN_MISSED"))
                self.warned_login_missed = True
            return []
        if self.dead:
            return []

        kcp = self.kcp.get(from_server)
        if kcp is None:
            kcp = Kcp(int.from_bytes(payload[:4], "little"))
            self.kcp[from_server] = kcp
        commands = []
        for message in kcp.feed(payload, now):
            commands += self.decrypt(message, from_server)
        return commands

    def decrypt(self, message: bytes, from_server: bool) -> list[Command]:
        # Skips a message shorter than the 12 bytes of framing to keep it from picking a wrong
        # dispatch key or using up a recovery try.
        if self.dead or len(message) < FRAMING_SIZE:
            return []
        if self.key is None:
            # gi.json lists the dispatch keys by their first two bytes. Every message starts with
            # the magic, so we get those bytes by XORing the start of the message with the magic.
            key_id = int.from_bytes(xor(message[:2], MAGIC_START))
            self.key = self.dispatch_keys.get(key_id)
            if self.key is None:
                self.reporter.log("error", translate("CAPTURE_NO_DISPATCH_KEY", key_id=key_id))
                self.dead = True
                return []

        parsed = parse(xor(message, self.key))
        if parsed is not None:
            command_id, header, body = parsed
            if from_server and not self.session:
                self.read_seeds(header, body)
            commands = [Command(command_id, body, from_server)]
            if self.waiting and self.seeds:
                commands += self.recover()
            return commands
        # With the session key known, a message that doesn't decrypt has lost a part. It is only
        # counted, because the ones after it still decrypt.
        if self.session:
            self.broken += 1
            return []

        # No key decrypts this message yet, so it waits until the session key is found. The limit of
        # 32 MB is well above a whole login, which should be about 2 MB.
        if self.waiting_bytes + len(message) <= 32 * 2**20:
            self.waiting.append((message, from_server))
            self.waiting_bytes += len(message)
        return self.recover() if self.seeds else []

    def recover(self) -> list[Command]:
        """Searches for the session key with up to RECOVERY_TRIES waiting messages, in case one of
        them lost a part and can't lead to the key."""
        while self.tried < min(len(self.waiting), RECOVERY_TRIES):
            message, _ = self.waiting[self.tried]
            self.tried += 1
            key = find_session_key(message, self.seeds, self.sent_ms, SESSION_WINDOW_MS)
            if key is not None:
                return self.start_session(key)
        if self.tried == RECOVERY_TRIES:
            self.report_out_of_window()
            self.dead = True
            self.waiting = []
        return []

    def report_out_of_window(self):
        seconds = SESSION_WINDOW_MS // 1000
        self.reporter.log("error", translate("CAPTURE_SESSION_KEY_OUT_OF_WINDOW", seconds=seconds))

    def start_session(self, key: bytes) -> list[Command]:
        self.key = key
        self.session = True
        self.decrypted = True
        self.reporter.log("info", translate("CAPTURE_SESSION_KEY_FOUND"))
        commands = []
        for message, from_server in self.waiting:
            parsed = parse(xor(message, key))
            if parsed is None:
                self.broken += 1
            else:
                command_id, _, body = parsed
                commands.append(Command(command_id, body, from_server))
        self.waiting = []
        self.waiting_bytes = 0
        return commands

    def read_seeds(self, header: bytes, body: bytes):
        seeds = server_seeds(body, self.rsa_keys)
        if seeds:
            self.seeds = seeds
            header_fields = dict(fields(header).varints)
            self.sent_ms = header_fields.get(6, 0)
