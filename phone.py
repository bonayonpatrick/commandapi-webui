"""Talks to the CommandAPI app on a phone: one JSON line in, one JSON object out (see the app's README)."""
import json
import socket
import threading
import time
from contextlib import contextmanager

import config


CHUNK = 64 * 1024  # how much is sent or read at once


class PhoneError(Exception):
    """The phone could not be reached, or what it sent back is unusable."""


class Phone:
    def __init__(self, name, host):
        self.name = name
        self.address = (host, config.PORT)
        self._busy = threading.Lock()  # the app serves one request at a time, so we send one at a time too
        self._count = threading.Lock()  # protects _waiting
        self._waiting = 0  # requests standing in line for the phone
        self._activity = None  # what the request that holds the phone is doing right now (shown by the pages)

    def status(self):
        """What this phone is doing right now. The pages ask for it every second while they wait."""
        activity, now = self._activity, time.monotonic()
        return {"name": self.name, "waiting": self._waiting, "activity": activity and {
            "command": activity["command"], "phase": activity["phase"], "done": activity["done"], "total": activity["total"],
            "seconds": now - activity["started"], "phase_seconds": now - activity["phase_started"]}}

    def _phase(self, phase, done=0, total=0):
        """Records the step the request is in: connecting, sending, uploading, waiting (for the answer) or receiving."""
        self._activity.update(phase=phase, phase_started=time.monotonic(), done=done, total=total)

    def _progress(self, done):
        self._activity["done"] = done

    def send(self, command, timeout=config.DEFAULT_TIMEOUT, audio=b"", **fields):
        """Runs a command and returns the phone's JSON reply as a dict. `audio` is the raw file that follows an audio_play line.
        When there is audio, the reply also gets "upload": {"bytes", "seconds"}. The phone answers once it has the whole file."""
        with self._session(command, fields, timeout) as sock:
            started = time.perf_counter()
            if audio: self._upload(sock, audio)
            sock.shutdown(socket.SHUT_WR)  # tells the phone the request is complete
            self._phase("waiting")
            reply = _read_all(sock)
            seconds = time.perf_counter() - started
        data = _parse(reply)
        if audio: data["upload"] = {"bytes": len(audio), "seconds": seconds}
        return data

    transfer_source = "phone"  # over TCP the time of a download is the phone sending the file to the server

    def download(self, filename=None, timeout=config.DEFAULT_TIMEOUT, expected=0, path=None, stats=None):
        """A file the phone saved, as (bytes, seconds the transfer took). Raises FileNotFoundError if the phone does not have it.
        `expected` is the size the browser expects (0 = unknown); it only lets the page show a progress bar, the phone does not announce a size."""
        fields = {"path": path} if path is not None else {"filename": filename}
        with self._session("request_file", fields, timeout) as sock:
            sock.shutdown(socket.SHUT_WR)
            self._phase("waiting")
            status = sock.recv(1)
            started = time.perf_counter()
            if status == b"\x01": self._phase("receiving", total=expected)
            content = _read_all(sock, self._progress) if status == b"\x01" else b""
            seconds = time.perf_counter() - started
        if status == b"\x00": raise FileNotFoundError(path or filename)
        if status != b"\x01": raise PhoneError("The phone refused the request (wrong token or invalid file name)")
        return content, seconds

    def _upload(self, sock, data):
        """Sends the file in pieces so the pages can show how much has gone out. `timeout` now applies to each piece."""
        self._phase("uploading", total=len(data))
        view = memoryview(data)
        for start in range(0, len(data), CHUNK):
            sock.sendall(view[start:start + CHUNK])
            self._progress(min(start + CHUNK, len(data)))

    @contextmanager
    def _session(self, command, fields, timeout):
        """Connects, sends the command line and hands over the socket. The phone stays reserved until the block ends."""
        message = {"command": command, **fields}
        if config.TOKEN: message["token"] = config.TOKEN
        with self._count: self._waiting += 1
        with self._busy:
            with self._count: self._waiting -= 1
            now = time.monotonic()
            self._activity = {"command": command, "phase": "connecting", "done": 0, "total": 0, "started": now, "phase_started": now}
            try:
                with socket.create_connection(self.address, config.CONNECT_TIMEOUT) as sock:
                    sock.settimeout(timeout)
                    self._phase("sending")
                    sock.sendall(json.dumps(message).encode("utf-8") + b"\n")
                    yield sock
            except socket.timeout as error: raise PhoneError(f"{self.name} did not answer in time") from error
            except OSError as error: raise PhoneError(f"{self.name} is not reachable ({error})") from error
            finally: self._activity = None


def _read_all(sock, on_progress=None):
    """Reads until the phone closes the connection, because it does not announce a length. `on_progress(bytes so far)` is optional."""
    chunks, size = [], 0
    while chunk := sock.recv(CHUNK):
        chunks.append(chunk)
        size += len(chunk)
        if on_progress: on_progress(size)
    return b"".join(chunks)


def _parse(reply):
    """The reply as a dict. A failure the phone reports inside "message" (battery, volume) becomes a normal failure."""
    try: data = json.loads(reply)
    except ValueError: data = None
    if not isinstance(data, dict): raise PhoneError("The phone sent no usable reply (wrong token, or the request was not valid)")
    inner = data.get("message")
    if data.get("success") and isinstance(inner, dict) and inner.get("success") is False:
        return {**data, "success": False, "message": inner.get("error", "The command failed")}
    return data


PHONES = {key: Phone(device.name, device.host) for key, device in config.DEVICES.items()}
