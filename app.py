"""Web UI for the CommandAPI phones. The pages are in templates/, the browser talks to the /api routes below."""
import io
from urllib.parse import urlsplit
from functools import wraps
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for

from werkzeug.utils import secure_filename

import config
import sio_phone
from phone import PHONES, PhoneError

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = max(config.MAX_AUDIO_BYTES, config.MAX_FILE_BYTES) + 64 * 1024  # the upload plus the form around it


# ---------- helpers ----------

def fail(message, status):
    """The error the pages expect: the same {"success": false, "message": ...} the phone itself sends."""
    return jsonify(success=False, message=message), status


def current_devices():
    """The dropdown's {key: Device(name, host)} for whichever transport is active right now."""
    return config.DEVICES if sio_phone.get_mode() == "tcp" else sio_phone.known_devices()


def find_phone(device):
    """The Phone or SioPhone for this key, under the transport that is active right now (or None)."""
    if sio_phone.get_mode() == "tcp": return PHONES.get(device)
    if not device: return None
    return sio_phone.get_phone(device)  # created on demand; "Unknown device" would defeat picking a fresh uuid


def api(view):
    """Finds the phone named in the URL and turns every failure into that JSON error."""
    @wraps(view)
    def wrapper(device, **kwargs):
        phone = find_phone(device)
        if phone is None: return fail("Unknown device", 404)
        try: return view(phone, **kwargs)
        except ValueError as error: return fail(str(error), 400)
        except PhoneError as error: return fail(str(error), 502)
    return wrapper


def body():
    """The JSON object the browser sent (empty if there was none)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def number(data, key, default):
    """A whole number from the browser's JSON."""
    try: return int(data.get(key, default))
    except (TypeError, ValueError): raise ValueError(f"{key} must be a number") from None


def audio_filename(data):
    """The name of an audio file that is already on the phone (the browser got it from the list), checked so it cannot point outside the audio folder."""
    name = data.get("filename")
    if not isinstance(name, str) or not name.strip(): raise ValueError("filename is required")
    if len(name) > 255 or name in (".", "..") or "/" in name or "\\" in name or any(ord(char) < 32 for char in name): raise ValueError("Invalid file name")
    return name


def seconds_of(data, limit=config.MAX_RECORD_SECONDS):
    """The recording length, kept inside this page's limit and what the Android app accepts."""
    return max(1, min(number(data, "duration", 3), limit, config.MAX_RECORD_SECONDS))


@app.context_processor
def menus():
    return {"pages": config.PAGES, "devices": current_devices(), "max_audio_mb": config.MAX_AUDIO_BYTES // (1024 * 1024), "max_file_mb": config.MAX_FILE_BYTES // (1024 * 1024),
            "transport": sio_phone.get_mode(), "socketio_address": sio_phone.get_address(), "socketio_has_token": bool(sio_phone.get_token()),
            "discovery_interval": config.DISCOVERY_INTERVAL}


@app.before_request
def keep_devices_fresh():
    """Socket.IO devices are re-discovered in the background every config.DISCOVERY_INTERVAL seconds (starts on the first request)."""
    sio_phone.start_auto_discovery()


@app.before_request
def refuse_other_sites():
    """Pages on other websites must not be able to use this server to take photos or record audio."""
    origin = request.headers.get("Origin")
    # Only the host is compared, not http/https: behind a tunnel or proxy (Cloudflare) the browser uses https
    # while this server sees plain http, so comparing the whole address would refuse the site's own pages.
    if origin and urlsplit(origin).netloc != request.host: abort(403)


@app.errorhandler(413)
def too_large(_):
    if request.path.endswith("/audio_upload"):
        return fail(f"The audio file is too large (maximum {config.MAX_AUDIO_BYTES // (1024 * 1024)} MB).", 413)
    return fail(f"The file is too large (maximum {config.MAX_FILE_BYTES // (1024 * 1024)} MB).", 413)


# ---------- pages ----------

def default_device():
    devices = current_devices()
    return next(iter(devices), "")


@app.get("/")
def home():
    return redirect(url_for("show_page", page=next(iter(config.PAGES)), device=default_device()))


@app.get("/<page>")
def show_page(page):
    if page not in config.PAGES: abort(404)
    device = request.args.get("device")
    if device not in current_devices():
        fallback = default_device()
        if device != fallback: return redirect(url_for("show_page", page=page, device=fallback))
    return render_template(f"{page}.html", page=page, device=device)


# ---------- API: transport settings ----------

@app.get("/api/settings")
def api_get_settings():
    return jsonify(success=True, mode=sio_phone.get_mode(), address=sio_phone.get_address(), has_token=bool(sio_phone.get_token()))


@app.post("/api/settings")
def api_set_settings():
    data = body()
    try:
        if "mode" in data: sio_phone.set_mode(data["mode"])
        if "address" in data: sio_phone.set_address(data["address"])
        if "token" in data: sio_phone.set_token(data["token"])
    except ValueError as error:
        return fail(str(error), 400)
    except PhoneError as error:
        return fail(str(error), 502)
    return jsonify(success=True, mode=sio_phone.get_mode(), address=sio_phone.get_address(), has_token=bool(sio_phone.get_token()))


@app.get("/api/socketio/devices")
def api_socketio_devices():
    """The devices heard from so far (id = uuid, name = the editable label). It never waits: with ?ping=1 it also
    broadcasts an echo first, and the phones' answers show up in the next call."""
    if request.args.get("ping") == "1":
        try:
            sio_phone.discover()
        except PhoneError as error:
            return fail(str(error), 502)
    devices = current_devices() if sio_phone.get_mode() == "socketio" else sio_phone.known_devices()
    return jsonify(success=True, devices=[{"id": key, "name": info.name} for key, info in devices.items()])


@app.post("/api/socketio/devices/<uuid>/name")
def api_socketio_rename(uuid):
    name = body().get("name", "")
    sio_phone.set_name(uuid, name)
    return jsonify(success=True, id=uuid, name=sio_phone.get_name(uuid) or uuid)


# ---------- API: one route per command ----------

@app.get("/api/<device>/status")
@api
def api_status(phone):
    """What the phone is doing right now (connecting, uploading, waiting, receiving...). It never waits for the phone,
    so the pages can ask it every second while a command is running."""
    return jsonify(success=True, **phone.status())


@app.get("/api/<device>/battery")
@api
def api_battery(phone):
    return jsonify(phone.send("battery_info"))


@app.get("/api/<device>/camera_exposure_range")
@api
def api_camera_exposure_range(phone):
    """This phone's real exposure limits ({"min", "max", "step"}), so the slider can match them instead
    of the generic -15..15 guess it starts with."""
    return jsonify(phone.send("camera_get_exposure"))


@app.post("/api/<device>/camera")
@api
def api_camera(phone):
    data = body()
    return jsonify(phone.send("camera", config.CAMERA_TIMEOUT, face=data.get("face", "back"), flash=bool(data.get("flash")), exposure=number(data, "exposure", 0)))


@app.post("/api/<device>/video_record")
@api
def api_video_record(phone):
    data = body()
    seconds = seconds_of(data, config.MAX_VIDEO_SECONDS)
    return jsonify(phone.send("video_record", seconds + config.RECORD_EXTRA_SECONDS, face=data.get("face", "back"), flash=bool(data.get("flash")), duration=seconds))


@app.post("/api/<device>/audio_record")
@api
def api_audio_record(phone):
    seconds = seconds_of(body(), config.MAX_AUDIO_RECORD_SECONDS)
    return jsonify(phone.send("audio_record", seconds + config.RECORD_EXTRA_SECONDS, duration=seconds))


@app.get("/api/<device>/audio_files")
@api
def api_audio_files(phone):
    """The audio files saved on the phone: {"count", "files": [{"name", "size", "modified"}]} (the list may be empty)."""
    return jsonify(phone.send("list_audio_files"))


@app.post("/api/<device>/audio_upload")
@api
def api_audio_upload(phone):
    upload = request.files.get("audio")
    if upload is None or not upload.filename: return fail("Please select an audio file.", 400)
    original = Path(upload.filename)
    extension = original.suffix.lstrip(".").lower()
    if extension not in config.ALLOWED_AUDIO: return fail("Unsupported audio format.", 400)
    audio = upload.read()
    if not audio: return fail("The audio file is empty.", 400)
    # The phone keeps the file under its own name, so the name is cleaned up first (no folders, spaces or odd characters)
    filename = f"{secure_filename(original.stem) or 'audio'}.{extension}"
    return jsonify(phone.send("audio_upload", config.UPLOAD_TIMEOUT, audio=audio, filename=filename))


@app.post("/api/<device>/audio_play")
@api
def api_audio_play(phone):
    return jsonify(phone.send("audio_play", filename=audio_filename(body())))


@app.post("/api/<device>/audio_delete")
@api
def api_audio_delete(phone):
    return jsonify(phone.send("delete_audio_file", filename=audio_filename(body())))


@app.post("/api/<device>/torch")
@api
def api_torch(phone):
    return jsonify(phone.send("torch", state=bool(body().get("state"))))


@app.get("/api/<device>/volume")
@api
def api_volume_get(phone):
    return jsonify(phone.send("volume_get"))


@app.post("/api/<device>/volume")
@api
def api_volume_set(phone):
    return jsonify(phone.send("volume_set", level=number(body(), "level", None)))


@app.get("/api/<device>/device_info")
@api
def api_device_info(phone):
    return jsonify(phone.send("device_info"))


@app.get("/api/<device>/system_info")
@api
def api_system_info(phone):
    return jsonify(phone.send("system_info"))


@app.get("/api/<device>/sensors_read")
@api
def api_sensors_read(phone):
    """Current values of every sensor, or of one sensor type with ?sensor=android.sensor.accelerometer."""
    sensor = (request.args.get("sensor") or "").strip()
    if len(sensor) > 200: raise ValueError("sensor is too long")
    fields = {"sensor": sensor} if sensor else {}
    return jsonify(phone.send("sensors_read", config.SENSORS_READ_TIMEOUT, **fields))


@app.get("/api/<device>/ip_addresses")
@api
def api_ip_addresses(phone):
    return jsonify(phone.send("ip_addresses"))


@app.get("/api/<device>/audio_is_playing")
@api
def api_audio_is_playing(phone):
    return jsonify(phone.send("audio_is_playing"))


@app.post("/api/<device>/audio_pause")
@api
def api_audio_pause(phone):
    return jsonify(phone.send("audio_pause"))


@app.post("/api/<device>/audio_resume")
@api
def api_audio_resume(phone):
    return jsonify(phone.send("audio_resume"))


@app.post("/api/<device>/audio_stop")
@api
def api_audio_stop(phone):
    return jsonify(phone.send("audio_stop"))


@app.get("/api/<device>/bluetooth")
@api
def api_bluetooth_get(phone):
    return jsonify(phone.send("bluetooth_get"))


@app.post("/api/<device>/bluetooth")
@api
def api_bluetooth_set(phone):
    state = body().get("state")
    if not isinstance(state, bool): raise ValueError("state must be true or false")
    return jsonify(phone.send("bluetooth_set", state=state))


@app.post("/api/<device>/bluetooth_scan")
@api
def api_bluetooth_scan(phone):
    return jsonify(phone.send("bluetooth_scan", config.BLUETOOTH_SCAN_TIMEOUT))


@app.get("/api/<device>/wifi_scan")
@api
def api_wifi_scan(phone):
    return jsonify(phone.send("wifi_scan", config.WIFI_SCAN_TIMEOUT))


# ---------- API: File Manager (list, upload, download, delete) ----------

@app.get("/api/<device>/list_files")
@api
def api_list_files(phone):
    path = request.args.get("path")
    return jsonify(phone.send("list_files", **({"path": path} if path else {})))


@app.post("/api/<device>/upload_file")
@api
def api_upload_file(phone):
    upload = request.files.get("file")
    if upload is None or not upload.filename: return fail("Please select a file.", 400)
    content = upload.read()
    if not content: return fail("The file is empty.", 400)
    if len(content) > config.MAX_FILE_BYTES: return fail(f"The file is too large (maximum {config.MAX_FILE_BYTES // (1024 * 1024)} MB).", 413)
    name = secure_filename(Path(upload.filename).name) or "file"
    folder = request.form.get("path") or None
    return jsonify(phone.send("upload_file", config.UPLOAD_TIMEOUT, audio=content, filename=name, **({"path": folder} if folder else {})))


@app.get("/api/<device>/request_file")
@api
def api_request_file(phone):
    """A file on the phone, sent to the browser as a download."""
    path = request.args.get("path", "").strip()
    if not path: raise ValueError("path is required")
    stats = {}
    try: content, seconds = phone.download(path=path, timeout=config.UPLOAD_TIMEOUT, stats=stats)
    except FileNotFoundError: return fail("No such file on the phone.", 404)
    response = send_file(io.BytesIO(content), download_name=path.rsplit("/", 1)[-1] or "file", as_attachment=True, max_age=0)
    response.headers["X-Transfer-Seconds"] = f"{seconds:.6f}"
    response.headers["X-Transfer-From"] = getattr(phone, "transfer_source", "phone")
    if upload := stats.get("phone_upload"): response.headers["X-Phone-Upload"] = f"{upload['bytes']},{upload['seconds']:.6f}"
    return response


@app.post("/api/<device>/delete_file")
@api
def api_delete_file(phone):
    data = body()
    path = data.get("path")
    if not isinstance(path, str) or not path.strip(): raise ValueError("path is required")
    return jsonify(phone.send("delete_file", path=path.strip(), recursive=bool(data.get("recursive"))))


@app.get("/api/<device>/files/<filename>")
@api
def api_file(phone, filename):
    """A photo, video or recording the phone saved. It is sent whole, so the phone is free again right away.
    The X-Transfer-Seconds header says how long the phone took to send it (the browser works out the speed)."""
    expected = max(0, request.args.get("size", 0, type=int))  # the size the browser expects, only for its progress bar
    try: content, seconds = phone.download(filename, config.UPLOAD_TIMEOUT, expected)
    except FileNotFoundError: return fail("The file is no longer on the phone.", 404)
    response = send_file(io.BytesIO(content), download_name=filename, max_age=0)
    response.headers["X-Transfer-Seconds"] = f"{seconds:.6f}"
    response.headers["X-Transfer-From"] = getattr(phone, "transfer_source", "phone")
    return response


if __name__ == "__main__":
    app.run(host="0.0.0.0", debug=True)
