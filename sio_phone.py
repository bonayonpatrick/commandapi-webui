"""A second transport for the same web UI: talks to phones through a Socket.IO relay server instead of
a direct TCP connection. A SioPhone exposes the same three methods as phone.Phone (status/send/download),
so app.py and the templates do not need to know which transport is behind "the phone" they are talking to.

How the relay works (from the request/response examples the server owner gave us):
  - Every phone and every browser connects to the same Socket.IO server and gets a "chat" event relayed
    to everyone else as "response" (or "error_response" on the "error" event).
  - A command aimed at one phone is sent as {"target": <uuid>, "message": {"command": ..., ...}}.
  - "echo" with no target is a broadcast: every phone that is listening answers with its own uuid as
    "sender", which is how we discover phones (there is no "list devices" command, echo *is* the list).
  - While a phone is busy it may emit its own download/upload progress, e.g.
    {"message": {"status": "upload_speed", "percent": ..., "uploaded": ..., "total": ...}, "sender": uuid}
    (the figures are megabytes), before the real reply arrives.
  - A file the phone saved (camera.jpg, video.mp4, recording.m4a) is fetched from the relay's own
    GET /download/<filename>; a file to send to the phone (audio_play) is uploaded first with
    POST /upload, then referenced by filename in the command.
"""
import json
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import requests

import config
from phone import PhoneError  # re-used so app.py's existing except clauses cover both transports

try:
    import socketio
except ImportError:  # pragma: no cover - only hit if the optional dependency is missing
    socketio = None

STATE_DIR = Path(__file__).parent / "instance"
SETTINGS_FILE = STATE_DIR / "socketio_settings.json"
NAMES_FILE = STATE_DIR / "socketio_names.json"

DEFAULT_ADDRESS = "https://socketio-test-21039120938120.onrender.com"
CLIENT_ID = "webui"  # our own "sender" on the "chat" event; devices route by "target", not by this
CONNECT_TIMEOUT = 10
MEGABYTE = 1024 * 1024


# ---------- tiny JSON-file persistence (mirrors how config.py keeps everything in one place) ----------

_io_lock = threading.Lock()


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with _io_lock:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        tmp.replace(path)


def _load_settings():
    data = _read_json(SETTINGS_FILE, {})
    return {
        "mode": data.get("mode") if data.get("mode") in ("tcp", "socketio") else "tcp",
        "address": data.get("address") or DEFAULT_ADDRESS,
        "token": data.get("token") or "",
    }


def _save_settings(settings):
    _write_json(SETTINGS_FILE, settings)


def _load_names():
    data = _read_json(NAMES_FILE, {})
    return data if isinstance(data, dict) else {}


def _save_names(names):
    _write_json(NAMES_FILE, names)


_settings = _load_settings()
_names = _load_names()
_settings_lock = threading.Lock()


def get_mode():
    with _settings_lock:
        return _settings["mode"]


def set_mode(mode):
    if mode not in ("tcp", "socketio"):
        raise ValueError("mode must be 'tcp' or 'socketio'")
    with _settings_lock:
        _settings["mode"] = mode
        _save_settings(dict(_settings))


def get_address():
    with _settings_lock:
        return _settings["address"]


def set_address(address):
    address = (address or "").strip().rstrip("/")
    if not address:
        raise ValueError("Address cannot be empty")
    if not (address.startswith("http://") or address.startswith("https://")):
        raise ValueError("Address must start with http:// or https://")
    with _settings_lock:
        _settings["address"] = address
        _save_settings(dict(_settings))
    _manager.on_address_changed(address)


def get_token():
    with _settings_lock:
        return _settings["token"]


def set_token(token):
    """The bearer token the relay server expects (Authorization: Bearer <token>). Empty removes it."""
    token = (token or "").strip()
    if any(ch in token for ch in "\r\n"):
        raise ValueError("The token cannot contain line breaks")
    with _settings_lock:
        _settings["token"] = token
        _save_settings(dict(_settings))
    _manager.on_address_changed(get_address())  # reconnect with the new token


def auth_headers():
    """The Authorization header for every request to the relay (empty when no token is set)."""
    token = get_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def get_name(uuid):
    with _settings_lock:
        return _names.get(uuid)


def set_name(uuid, name):
    name = (name or "").strip()
    with _settings_lock:
        if name:
            _names[uuid] = name
        else:
            _names.pop(uuid, None)
        _save_names(dict(_names))


# ---------- the Socket.IO connection and everything in flight on it ----------

# Seconds without progress from the phone before a transfer counts as stalled
TRANSFER_SILENCE = 10


class _PendingReply:
    """One outstanding command: what we're waiting for, and the progress reported so far."""

    def __init__(self, command):
        self.command = command
        self.event = threading.Event()
        self.result = None   # (data, is_error) once the event is set
        self.activity = {"command": command, "phase": "sending", "done": 0, "total": 0,
                          "started": time.monotonic(), "phase_started": time.monotonic()}
        self.lock = threading.Lock()
        self.accept = None   # the only progress message this command listens to ("upload_speed" or "download_speed")

    def set_transfer(self, phase, done, total, speed):
        """Progress from the phone. The phase clock only restarts when the phase changes, so the speed can be worked out."""
        with self.lock:
            now = time.monotonic()
            if self.activity["phase"] != phase:
                self.activity["phase"] = phase
                self.activity["phase_started"] = now
            if "first_at" not in self.activity:
                self.activity.update(first_at=now, first_done=done)
            self.activity.update(done=done, total=total, speed=speed, progress_at=now)

    def phone_transfer(self):
        """How the phone's transfer went (its upload to the relay, or its download of our file), as {"bytes", "seconds"}: the rate
        between its first and last progress message, applied to the whole size. None when there is no usable progress
        (a very short transfer sends too few messages)."""
        with self.lock:
            a = self.activity
            if "first_at" not in a or not a.get("total"): return None
            elapsed, moved = a["progress_at"] - a["first_at"], a["done"] - a["first_done"]
            if elapsed <= 0 or moved <= 0: return None
            return {"bytes": int(a["total"]), "seconds": a["total"] / (moved / elapsed)}

    def set_phase(self, phase, done=None, total=None):
        with self.lock:
            self.activity["phase"] = phase
            self.activity["phase_started"] = time.monotonic()
            if done is not None: self.activity["done"] = done
            if total is not None: self.activity["total"] = total

    def set_progress(self, done):
        with self.lock:
            self.activity["done"] = done

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            activity = dict(self.activity)
        activity["seconds"] = now - activity["started"]
        activity["phase_seconds"] = now - activity["phase_started"]
        activity["silence"] = now - activity.get("progress_at", activity["phase_started"])
        return activity


class _Manager:
    """One Socket.IO client shared by every SioPhone, however many devices are in use."""

    def __init__(self):
        self._client = None
        self._connected_address = None
        self._conn_lock = threading.Lock()

        self._discovered = {}          # uuid -> last_seen (monotonic)
        self._discovered_lock = threading.Lock()
        self._echo_times = []          # when our recent echoes went out (monotonic), oldest first
        self._auto_started = False
        self._auto_lock = threading.Lock()

        self._pending = {}              # uuid -> _PendingReply, only while a command is outstanding
        self._pending_lock = threading.Lock()

        self._device_locks = {}         # uuid -> threading.Lock, one phone answers one command at a time
        self._device_locks_master = threading.Lock()
        self._waiting = {}               # uuid -> number of requests queued up behind the busy lock

    # ----- connection -----

    def _build_client(self):
        if socketio is None:
            raise PhoneError("The python-socketio package is not installed (pip install python-socketio[client]).")
        client = socketio.Client(reconnection=True, reconnection_attempts=0, logger=False, engineio_logger=False)

        @client.on("response")
        def _on_response(data):
            self._handle_message(data, is_error=False)

        @client.on("error_response")
        def _on_error_response(data):
            self._handle_message(data, is_error=True)

        return client

    def ensure_connected(self):
        address = get_address()
        with self._conn_lock:
            if self._client is not None and self._connected_address == address and self._client.connected:
                return
            if self._client is not None:
                try: self._client.disconnect()
                except Exception: pass
            self._client = self._build_client()
            try:
                self._client.connect(address, headers=auth_headers(), auth=({"token": get_token()} if get_token() else None), wait_timeout=CONNECT_TIMEOUT, transports=["websocket", "polling"])
            except Exception as error:
                self._client = None
                self._connected_address = None
                hint = " - is the token right?" if get_token() or "unauthor" in str(error).lower() else ""
                raise PhoneError(f"Could not reach the Socket.IO server at {address} ({error}){hint}") from error
            self._connected_address = address

    def on_address_changed(self, _new_address):
        with self._conn_lock:
            if self._client is not None:
                try: self._client.disconnect()
                except Exception: pass
                self._client = None
                self._connected_address = None
        # Devices discovered on the old server are no longer meaningful.
        with self._discovered_lock:
            self._discovered.clear()
            self._echo_times.clear()

    # ----- discovery -----

    def _touch(self, uuid):
        if not uuid: return
        with self._discovered_lock:
            self._discovered[uuid] = time.monotonic()

    def known_devices(self):
        """{uuid: seconds_since_last_seen}, without the devices that went offline. Sorted by the name shown in the menu
        (A-Z), not by how recently a phone answered, so the list does not reshuffle every time an echo comes back.

        A device is offline once an echo has been out for DEVICE_TIMEOUT seconds and it has not answered since. Judging
        by the echo (instead of plain "last seen") means a phone is not dropped for a moment just because the next
        echo has not gone out yet."""
        now = time.monotonic()
        with self._discovered_lock:
            expired = [sent for sent in self._echo_times if now - sent >= config.DEVICE_TIMEOUT]
            deadline = expired[-1] if expired else None  # the newest echo every phone has had time to answer
            for uuid in [uuid for uuid, seen in self._discovered.items() if deadline is not None and seen < deadline]:
                del self._discovered[uuid]  # gone for good, it reappears as soon as it answers an echo again
            self._echo_times = [sent for sent in self._echo_times if deadline is None or sent >= deadline]
            items = [(uuid, now - seen) for uuid, seen in self._discovered.items()]
        return dict(sorted(items, key=lambda pair: ((get_name(pair[0]) or _short(pair[0])).casefold(), pair[0])))

    def ping(self):
        """Broadcasts an echo and returns at once. Phones answer on their own time; _handle_message() adds them
        to the list as their replies arrive, so nobody has to sleep here waiting for them."""
        self.ensure_connected()
        try:
            self._client.emit("chat", {"sender": CLIENT_ID, "message": {"command": "echo"}})
            with self._discovered_lock:
                self._echo_times.append(time.monotonic())
        except Exception as error:
            raise PhoneError(f"Could not reach the Socket.IO server ({error})") from error

    def start_auto_discovery(self):
        """Starts (once) a background thread that echoes every config.DISCOVERY_INTERVAL while Socket.IO is the active transport."""
        with self._auto_lock:
            if self._auto_started: return
            self._auto_started = True
        threading.Thread(target=self._auto_loop, name="sio-auto-discovery", daemon=True).start()

    def _auto_loop(self):
        while True:
            if get_mode() == "socketio":
                try: self.ping()
                except Exception: pass  # relay unreachable: try again next round
            time.sleep(config.DISCOVERY_INTERVAL)

    # ----- incoming messages -----

    def _handle_message(self, data, is_error):
        if not isinstance(data, dict):
            return
        sender = data.get("sender")
        inner = data.get("message")
        progress = isinstance(inner, dict) and inner.get("status") in ("upload_speed", "download_speed")
        # The relay repeats everything to everyone: this web UI's own echo, other browsers' commands. Those are not devices.
        # Only a phone's own answer (it has "success" and "command" at the top) or its progress report counts as a phone.
        if sender != CLIENT_ID and ("success" in data or "command" in data or progress):
            self._touch(sender)
        if progress:
            self._apply_progress(sender, inner)
            return
        if sender is None:
            return
        with self._pending_lock:
            pending = self._pending.get(sender)
        if pending is None or pending.event.is_set():
            return
        # The command name is normally at the top of the reply, but a phone that has just finished a transfer may put it
        # inside "message" or leave it out. A reply without any command name that carries "success" is still the answer.
        command = _reply_command(data)
        if command is not None and command != pending.command:
            print(f"[sio] ignored a {command!r} message from {sender} while waiting for {pending.command!r}", flush=True)
            return  # a message about something else this phone is doing; not ours
        if command is None and "success" not in data and not is_error:
            return
        pending.result = (data, is_error)
        pending.event.set()

    def _apply_progress(self, sender, inner):
        with self._pending_lock:
            pending = self._pending.get(sender)
        if pending is None:
            return
        if pending.accept and inner.get("status") != pending.accept:
            return  # the other direction is not this command's transfer
        total = (inner.get("total") or 0) * MEGABYTE
        done_key = "downloaded" if inner.get("status") == "download_speed" else "uploaded"
        done = (inner.get(done_key) or 0) * MEGABYTE
        # "download_speed" is the phone downloading our file (audio_play); "upload_speed" is the phone
        # sending its result to the relay (camera/video/audio_record, request_file). Each has its own phase:
        phase = "phone_downloading" if inner.get("status") == "download_speed" else "phone_uploading"
        pending.set_transfer(phase, done, total, (inner.get("speed") or 0) * MEGABYTE)

    # ----- one phone at a time -----

    def _lock_for(self, uuid):
        with self._device_locks_master:
            lock = self._device_locks.get(uuid)
            if lock is None:
                lock = self._device_locks[uuid] = threading.Lock()
            return lock

    def waiting_for(self, uuid):
        return self._waiting.get(uuid, 0)

    def run_exclusive(self, uuid, command, body):
        """Runs body(pending) with that device's lock held and a _PendingReply registered for `command`.
        `body` should emit the command, wait on pending.event and return its result."""
        lock = self._lock_for(uuid)
        self._waiting[uuid] = self._waiting.get(uuid, 0) + 1
        with lock:
            self._waiting[uuid] = max(0, self._waiting.get(uuid, 1) - 1)
            pending = _PendingReply(command)
            with self._pending_lock:
                self._pending[uuid] = pending
            try:
                return body(pending)
            finally:
                with self._pending_lock:
                    if self._pending.get(uuid) is pending:
                        del self._pending[uuid]

    def emit_command(self, uuid, command, fields):
        self.ensure_connected()
        message = {"command": command, **fields}
        # The relay's "chat" event takes {"sender": <us>, "message": {"target": <device>, "message": {...}}} -
        # the {"target": ..., "message": {...}} shown in the protocol examples is itself the value of "message".
        try:
            self._client.emit("chat", {"sender": CLIENT_ID, "message": {"target": uuid, "message": message}})
        except Exception as error:
            raise PhoneError(f"Could not reach the Socket.IO server ({error})") from error

    def status_for(self, uuid):
        with self._pending_lock:
            pending = self._pending.get(uuid)
        activity = pending.snapshot() if pending else None
        return {"waiting": self.waiting_for(uuid), "activity": activity}


_manager = _Manager()


# ---------- the per-device object app.py actually talks to ----------

class SioPhone:
    """Same shape as phone.Phone: status(), send(), download(). `uuid` is the phone's sender id on the relay."""

    def __init__(self, uuid):
        self.uuid = uuid

    @property
    def name(self):
        return get_name(self.uuid) or self.uuid

    def status(self):
        info = _manager.status_for(self.uuid)
        return {"name": self.name, "waiting": info["waiting"], "activity": info["activity"]}

    def send(self, command, timeout=config.DEFAULT_TIMEOUT, audio=b"", **fields):
        def body(pending):
            relay_seconds = 0.0
            if audio:
                pending.set_phase("server_uploading", total=len(audio))
                began = time.perf_counter()
                fields["filename"] = _upload_to_relay(get_address(), fields.get("filename", "upload.bin"), audio, pending)
                relay_seconds = time.perf_counter() - began
            pending.accept = "download_speed" if audio else "upload_speed"
            _manager.emit_command(self.uuid, command, fields)
            reply = _parse(*_await_reply(pending, timeout, self.name))
            # The pages' summary: our upload to the Socket.IO server, then the phone's download of it (or, when the phone
            # sends something, the phone's upload to the server)
            transfer = pending.phone_transfer()
            if audio:
                reply["server_upload"] = {"bytes": len(audio), "seconds": max(relay_seconds, 0.001)}
                if transfer: reply["phone_download"] = transfer
            elif transfer:
                reply["phone_upload"] = transfer
            return reply
        started = time.perf_counter()
        result = _manager.run_exclusive(self.uuid, command, body)
        if audio:
            result["upload"] = {"bytes": len(audio), "seconds": time.perf_counter() - started}
        return result

    @staticmethod
    def _fetch(name, timeout):
        try:
            return _relay_request("GET", f"{get_address()}/download/{quote(name)}", stream=True, timeout=timeout, headers=auth_headers())
        except requests.RequestException as error:
            raise PhoneError(f"Could not reach the Socket.IO server ({error})") from error

    transfer_source = "server"  # the time of a download is the time to get the file from the Socket.IO server

    def download(self, filename=None, timeout=60, expected=0, path=None, stats=None):
        """A file from the phone, as (bytes, seconds). With `path`, the phone is asked to send it first (request_file):
        it uploads the file to the relay, then the relay sends it here. Both steps are reported as the device's activity."""
        def body(pending):
            name = filename
            if path is not None:
                pending.accept = "upload_speed"
                _manager.emit_command(self.uuid, "request_file", {"path": path})
                reply = _parse(*_await_reply(pending, timeout, self.name))
                name = filename_in(reply) or path.rsplit("/", 1)[-1]
                if stats is not None and (upload := pending.phone_transfer()): stats["phone_upload"] = upload
            _manager.ensure_connected()
            started = time.perf_counter()
            response = self._fetch(name, timeout)
            if response.status_code == 404 and path is None:
                # The relay does not have it (the phone did not push it after the command): ask the phone to send it now.
                pending.accept = "upload_speed"
                pending.event.clear(); pending.result = None; pending.command = "request_file"
                _manager.emit_command(self.uuid, "request_file", {"filename": name, "path": name})
                try: _parse(*_await_reply(pending, min(timeout, 30), self.name))
                except PhoneError: pass
                response = self._fetch(name, timeout)
            if response.status_code == 404:
                raise FileNotFoundError(path or name)
            if response.status_code in (401, 403):
                raise PhoneError("The Socket.IO server refused the token (check it in Connection settings)")
            if not response.ok:
                raise PhoneError(f"The relay server returned an error ({response.status_code})")
            pending.set_phase("server_receiving", done=0, total=int(response.headers.get("Content-Length") or expected or 0))
            chunks, done = [], 0
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if not chunk: continue
                chunks.append(chunk)
                done += len(chunk)
                pending.set_progress(done)
            return b"".join(chunks), time.perf_counter() - started
        return _manager.run_exclusive(self.uuid, "request_file" if path is not None else "download", body)


def _reply_command(data):
    """The command a reply answers: at the top, or inside "message". None when the phone did not say."""
    command = data.get("command")
    if command is None and isinstance(data.get("message"), dict):
        command = data["message"].get("command")
    return command


def filename_in(reply):
    """The name of the file the phone saved or sent, wherever it put it (top level or inside \"message\")."""
    for source in (reply, reply.get("message")):
        if isinstance(source, str) and source.strip(): return source.strip().rsplit("/", 1)[-1]
        if isinstance(source, dict):
            for key in ("filename", "fileName", "file_name", "file", "name"):
                value = source.get(key)
                if isinstance(value, str) and value.strip(): return value.strip().rsplit("/", 1)[-1]
    return None


def _await_reply(pending, timeout, name):
    """Waits for the phone's answer to the command. The phone may still be sending it (a long recording uploaded to the relay);
    its progress messages keep the wait going, and only TRANSFER_SILENCE seconds without progress counts as a timeout."""
    pending.set_phase("waiting")
    deadline = time.monotonic() + timeout
    while not pending.event.wait(0.5):
        if time.monotonic() < deadline: continue
        activity = pending.snapshot()
        if activity["phase"] in ("phone_uploading", "phone_downloading", "server_receiving") and activity["silence"] < TRANSFER_SILENCE:
            deadline = time.monotonic() + TRANSFER_SILENCE
            continue
        raise PhoneError(f"{name} did not answer in time")
    return pending.result

class _ProgressBody:
    """The multipart upload body, read in pieces by `requests` as it goes out, so the progress can be reported while it is sent.
    The first `skip` bytes are the multipart header; they are not part of the file and do not count."""

    def __init__(self, head, data, tail, on_progress):
        self._data = head + data + tail
        self._position = 0
        self._skip, self._size = len(head), len(data)
        self._on_progress = on_progress

    def __len__(self):
        return len(self._data)

    def __iter__(self):  # makes `requests` stream it instead of copying it
        while chunk := self.read(64 * 1024):
            yield chunk

    def read(self, size=-1):
        end = len(self._data) if size is None or size < 0 else min(self._position + size, len(self._data))
        chunk = self._data[self._position:end]
        self._position = end
        self._on_progress(min(max(0, end - self._skip), self._size))
        return chunk


def _relay_request(method, url, **kwargs):
    """requests.request that keeps the Authorization header across redirects (requests drops it when the host changes),
    and logs what the relay answered when it did not accept the request."""
    for _ in range(5):
        if hasattr(kwargs.get("data"), "_position"): kwargs["data"]._position = 0  # a redirect re-sends the body from the start
        response = requests.request(method, url, allow_redirects=False, **kwargs)
        if response.is_redirect and response.headers.get("Location"):
            url = requests.compat.urljoin(url, response.headers["Location"])
            continue
        break
    if not response.ok:
        print(f"[sio] {method} {url} -> {response.status_code} {response.text[:200]!r}", flush=True)
    return response


def _upload_to_relay(address, filename, audio, pending=None):
    boundary = uuid.uuid4().hex
    safe_name = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
            f'Content-Type: application/octet-stream\r\n\r\n').encode()
    body = _ProgressBody(head, audio, f"\r\n--{boundary}--\r\n".encode(), pending.set_progress if pending is not None else (lambda done: None))
    try:
        response = _relay_request("POST", f"{address}/upload", data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}", **auth_headers()}, timeout=60)
    except requests.RequestException as error:
        raise PhoneError(f"Could not upload the file to the Socket.IO server ({error})") from error
    if not response.ok:
        if response.status_code in (401, 403):
            raise PhoneError("The Socket.IO server refused the token (check it in Connection settings)")
        raise PhoneError(f"The Socket.IO server rejected the upload ({response.status_code})")
    if pending is not None:
        pending.set_phase("server_uploading", done=len(audio), total=len(audio))
    # Some relays answer 200 but keep the file under another name (or not at all). Use the name it reports, then check
    # the file can be fetched, because that is exactly what the phone is about to do.
    stored = filename
    try:
        reply = response.json()
        for source in (reply, reply.get("message") if isinstance(reply, dict) else None):
            if isinstance(source, dict):
                stored = next((source[k] for k in ("filename", "file_name", "name", "file") if isinstance(source.get(k), str) and source[k].strip()), stored)
    except ValueError:
        pass
    stored = stored.rsplit("/", 1)[-1]
    print(f"[sio] upload of {filename!r} -> {response.status_code} {response.text[:200]!r} (stored as {stored!r})", flush=True)
    check = _relay_request("GET", f"{address}/download/{quote(stored)}", stream=True, timeout=30, headers=auth_headers())
    check.close()
    if check.status_code == 404:
        raise PhoneError(f"The Socket.IO server accepted the upload but does not have {stored} afterwards (it answered {response.status_code}: {response.text[:120].strip() or 'no body'}). Check how its /upload route saves files.")
    return stored


def _parse(data, is_error):
    """Matches phone._parse's shape, so both transports report failures the same way."""
    if is_error or data.get("success") is False:
        return {**data, "success": False, "message": data.get("message") or data.get("error") or "The command failed"}
    inner = data.get("message")
    if data.get("success") and isinstance(inner, dict) and inner.get("success") is False:
        return {**data, "success": False, "message": inner.get("error", "The command failed")}
    return data


# ---------- registry app.py uses, parallel to phone.PHONES ----------

_phones = {}
_phones_lock = threading.Lock()


def get_phone(uuid):
    """The SioPhone for this uuid, creating it the first time it's asked for (even before it has been
    "discovered" this run, so a device key saved in a bookmark still works once it answers again)."""
    with _phones_lock:
        phone = _phones.get(uuid)
        if phone is None:
            phone = _phones[uuid] = SioPhone(uuid)
        return phone


def known_devices():
    """{uuid: Device(name, uuid)} for every phone seen recently - drop-in replacement for config.DEVICES."""
    from config import Device  # local import to avoid a circular import at module load time
    return {uuid: Device(get_name(uuid) or _short(uuid), uuid) for uuid in _manager.known_devices()}


def discover():
    """Broadcasts echo and returns immediately; phones show up in known_devices() as they answer.
    Raises PhoneError if the relay cannot be reached at all."""
    _manager.ping()


def start_auto_discovery():
    """Echo every config.DISCOVERY_INTERVAL in the background (safe to call many times)."""
    _manager.start_auto_discovery()


def _short(uuid):
    return uuid[:8] if len(uuid) > 10 else uuid
