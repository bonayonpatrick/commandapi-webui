"""Web UI for the CommandAPI phones. The pages are in templates/, the browser talks to the /api routes below."""
import io
from urllib.parse import urlsplit
from functools import wraps
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for

import config
import sio_phone
from phone import PHONES, PhoneError

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = config.MAX_AUDIO_BYTES + 64 * 1024  # the upload plus the form around it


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


def seconds_of(data, limit=config.MAX_RECORD_SECONDS):
    """The recording length, kept inside this page's limit and what the Android app accepts."""
    return max(1, min(number(data, "duration", 3), limit, config.MAX_RECORD_SECONDS))


@app.context_processor
def menus():
    return {"pages": config.PAGES, "devices": current_devices(), "max_audio_mb": config.MAX_AUDIO_BYTES // (1024 * 1024),
            "transport": sio_phone.get_mode(), "socketio_address": sio_phone.get_address(),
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
    return fail(f"The audio file is too large (maximum {config.MAX_AUDIO_BYTES // (1024 * 1024)} MB).", 413)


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
    return jsonify(success=True, mode=sio_phone.get_mode(), address=sio_phone.get_address())


@app.post("/api/settings")
def api_set_settings():
    data = body()
    try:
        if "mode" in data: sio_phone.set_mode(data["mode"])
        if "address" in data: sio_phone.set_address(data["address"])
    except ValueError as error:
        return fail(str(error), 400)
    except PhoneError as error:
        return fail(str(error), 502)
    return jsonify(success=True, mode=sio_phone.get_mode(), address=sio_phone.get_address())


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


@app.post("/api/<device>/audio_play")
@api
def api_audio_play(phone):
    upload = request.files.get("audio")
    if upload is None or not upload.filename: return fail("Please select an audio file.", 400)
    extension = Path(upload.filename).suffix.lstrip(".").lower()
    if extension not in config.ALLOWED_AUDIO: return fail("Unsupported audio format.", 400)
    audio = upload.read()
    if not audio: return fail("The audio file is empty.", 400)
    # Always the same name on the phone, so an upload can never replace camera.jpg, video.mp4 or recording.m4a there
    return jsonify(phone.send("audio_play", config.UPLOAD_TIMEOUT, audio=audio, filename=f"playback.{extension}"))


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
    return response


if __name__ == "__main__":
    app.run(host="0.0.0.0", debug=True)
