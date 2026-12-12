"""Minimal MQTT 3.1.1 publisher, standard library only.

Enough for Home Assistant MQTT discovery: connect (user/password, TLS,
last will), publish QoS 0 messages with or without retain, keep the
connection alive, disconnect. No subscriptions, no QoS 1/2.
"""

from __future__ import annotations

import socket
import ssl
import struct
import threading
import time

CONNACK_ERRORS = {
    1: "unacceptable protocol version",
    2: "client identifier rejected",
    3: "broker unavailable",
    4: "bad user name or password",
    5: "not authorized",
}


class MqttError(Exception):
    pass


def _string(value: str | bytes) -> bytes:
    data = value.encode("utf-8") if isinstance(value, str) else value
    if len(data) > 0xFFFF:
        raise MqttError("string too long for MQTT")
    return struct.pack("!H", len(data)) + data


def _remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte, length = length % 128, length // 128
        out.append(byte | (0x80 if length else 0))
        if not length:
            return bytes(out)


def _packet(header: int, body: bytes) -> bytes:
    return bytes([header]) + _remaining_length(len(body)) + body


class MqttClient:
    def __init__(self, host: str, port: int = 1883, username: str | None = None, password: str | None = None,
                 client_id: str = "mcp-gateway", tls: bool = False, tls_insecure: bool = False,
                 keepalive: int = 60, timeout: float = 10):
        self.host, self.port = host, int(port)
        self.username, self.password = username or None, password or None
        self.client_id = client_id
        self.tls, self.tls_insecure = tls, tls_insecure
        self.keepalive = keepalive
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self.lock = threading.Lock()
        self.last_sent = 0.0

    @property
    def connected(self) -> bool:
        return self.sock is not None

    def connect(self, will_topic: str | None = None, will_payload: str = "", will_retain: bool = True) -> None:
        self.close()
        try:
            raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as err:
            raise MqttError(f"cannot reach {self.host}:{self.port}: {err}") from err
        sock: socket.socket = raw
        if self.tls:
            context = ssl.create_default_context()
            if self.tls_insecure:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            try:
                sock = context.wrap_socket(raw, server_hostname=self.host)
            except (ssl.SSLError, OSError) as err:
                raw.close()
                raise MqttError(f"TLS with {self.host}:{self.port} failed: {err}") from err
        flags = 0x02  # clean session
        payload = _string(self.client_id)
        if will_topic:
            flags |= 0x04 | (0x20 if will_retain else 0)
            payload += _string(will_topic) + _string(will_payload)
        if self.username:
            flags |= 0x80
            payload += _string(self.username)
            if self.password:
                flags |= 0x40
                payload += _string(self.password)
        body = _string("MQTT") + bytes([4, flags]) + struct.pack("!H", self.keepalive) + payload
        try:
            sock.sendall(_packet(0x10, body))
            answer = self._read_exact(sock, 4)
        except (OSError, MqttError) as err:
            sock.close()
            raise MqttError(f"no answer from {self.host}:{self.port}: {err}") from err
        if answer[0] != 0x20:
            sock.close()
            raise MqttError("unexpected answer to CONNECT (is it an MQTT broker?)")
        if answer[3] != 0:
            sock.close()
            raise MqttError(f"connection refused: {CONNACK_ERRORS.get(answer[3], f'code {answer[3]}')}")
        # From here on nothing needs to be read but PINGRESP; a short read
        # timeout lets ping() drain it without blocking.
        sock.settimeout(self.timeout)
        self.sock = sock
        self.last_sent = time.monotonic()

    @staticmethod
    def _read_exact(sock: socket.socket, count: int) -> bytes:
        data = b""
        while len(data) < count:
            chunk = sock.recv(count - len(data))
            if not chunk:
                raise MqttError("connection closed by the broker")
            data += chunk
        return data

    def _send(self, data: bytes) -> None:
        with self.lock:
            if self.sock is None:
                raise MqttError("not connected")
            try:
                self.sock.sendall(data)
            except OSError as err:
                self._drop()
                raise MqttError(f"connection lost: {err}") from err
            self.last_sent = time.monotonic()

    def publish(self, topic: str, payload: str | bytes, retain: bool = False) -> None:
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        self._send(_packet(0x30 | (0x01 if retain else 0), _string(topic) + data))

    def ping(self) -> None:
        """Keep the connection open between publications, and notice a dead one."""
        self._send(b"\xc0\x00")
        with self.lock:
            sock = self.sock
            if sock is None:
                return
            try:
                answer = self._read_exact(sock, 2)
            except (OSError, MqttError) as err:
                self._drop()
                raise MqttError(f"no answer to PINGREQ: {err}") from err
        if answer != b"\xd0\x00":
            self._drop()
            raise MqttError("unexpected answer to PINGREQ")

    def _drop(self) -> None:
        sock, self.sock = self.sock, None
        if sock:
            try:
                sock.close()
            except OSError:
                pass

    def close(self, graceful: bool = False) -> None:
        """graceful: send DISCONNECT, so the broker does not publish the will."""
        if graceful and self.sock is not None:
            try:
                self._send(b"\xe0\x00")
            except MqttError:
                pass
        with self.lock:
            self._drop()
