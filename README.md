# CommandAPI Web UI

Control the phones that run the CommandAPI Android app from a browser.

    pip install -r requirements.txt
    python app.py          # then open http://127.0.0.1:5000

## Where things are

| File | What it does |
|---|---|
| `config.py` | Phones (IP addresses), menu pages, timeouts and limits. **Change phones here.** |
| `phone.py` | Talks TCP to one phone: `send()` for commands, `download()` for saved files. Also records what it is doing (`status()`). |
| `app.py` | Flask: the pages (`/<page>?device=...`) and one `/api/<device>/...` route per command. |
| `templates/base.html` | Head, navbar and scripts shared by all pages. |
| `templates/_macros.html` | Repeated pieces (preview box, camera switch, slider, progress bar, status line). |
| `templates/<page>.html` | Only what is special to that page. |
| `static/style.css`, `static/app.js` | All CSS (dark glass UI: sidebar on desktop, bottom tab bar on phones), and the JS every page shares. |

## Add a phone
Add one line to `DEVICES` in `config.py`.

## Add a command and page
1. `config.py`: add `"my_page": "My Page"` to `PAGES`.
2. `app.py`: add a route like the others, e.g. `jsonify(phone.send("my_command", some_field=...))`.
3. `templates/my_page.html`: extend `base.html`. In the page script, call `post("my_command", {...})`, wrap the click handler in `busy(button, async () => {...})` and show results with `setStatus()`.

## Pages
Camera, Battery Info, Video Record, Torch, Audio Record, Audio Play (with pause/resume), Volume, plus:

| Page | Command(s) | Notes |
|---|---|---|
| Device Info | `device_info` | Model, Android version, display, uptime. |
| Sensors | `sensors_read` | One slow `sensors_read` of every sensor when the page opens (refresh the page to read again); nothing refreshes by itself. Tapping a sensor opens a window that reads just that sensor (`sensors_read` + `sensor`) about once a second until it is closed. |
| IP Addresses | `ip_addresses` | Grouped by interface, IPv4 first. |
| Bluetooth | `bluetooth_get`, `bluetooth_set`, `bluetooth_scan` | On/off switch and a 10-20 s scan (timeout: `BLUETOOTH_SCAN_TIMEOUT`). |
| Wi-Fi Scan | `wifi_scan` | Sorted by signal; the phone returns nothing unless its Location is on. |

Audio Play works with the audio files saved on the phone: **Upload to Phone** (`audio_upload`, the file follows the command; the name is cleaned up first), a list of the phone's files (`list_audio_files`, may be empty) with **Play** (`audio_play` + `filename`) and **Delete** (`delete_audio_file` + `filename`) on every row.
The phone is asked `audio_is_playing` on load, after every action and every 5 s: the button next to Upload says **Playing** (green) or **Resume**, and the playing file's row gets a "Playing" mark when the reply names the file (`filename`/`file`/`name`).

## Two transports: TCP or Socket.IO

The navbar's gear icon opens **Connection**, where you can:
- Switch between **TCP** (the original, direct connection to a phone's IP on your LAN) and **Socket.IO**
  (phones and this server both connect to a shared relay server, e.g. one running the Flask+Socket.IO
  code you'd point your Android app at; commands are relayed by the phone's `sender` uuid).
- Edit the **Socket.IO server address** at any time; saving it reconnects right away.
- Set the **Auth token** if the relay is secured with `Authorization: Bearer <token>`. It is sent on the Socket.IO
  connection and on `/upload` and `/download`. It is stored in `instance/socketio_settings.json` (git-ignored) and is
  never sent back to the browser. Leave it empty and press Save to remove it.
- In Socket.IO mode, the device dropdown lists every phone that has answered an `echo` broadcast, with
  a pencil icon next to each one to give it a friendly name instead of its uuid. "Discover devices"
  re-broadcasts `echo` and waits ~2.5s for replies.

Everything else (pages, buttons, live progress, downloads) works exactly the same under both transports,
because `sio_phone.SioPhone` exposes the same `status()` / `send()` / `download()` methods as `phone.Phone`;
`app.py` just asks `find_phone(device)` for whichever one is active. The only new files are:

| File | What it does |
|---|---|
| `sio_phone.py` | The Socket.IO transport: connects to the relay, echoes every 10 s in the background to keep the device list fresh, matches replies to requests by the sender's uuid, tracks upload/download progress, discovers devices via `echo`, persists the address, the chosen transport and device names under `instance/`. |
| `static/settings.js` | The navbar's Connection modal: switching transport, saving the address, renaming and (re)discovering devices. |

Socket.IO mode needs the extra dependency in `requirements.txt` (`python-socketio[client]`); if it isn't
installed, Socket.IO commands fail with a clear message instead of crashing the server, and TCP mode is
unaffected either way.

The settings in `instance/*.json` are shared by the whole server (not per-browser), same as `phone.py`'s
original single-process design — simplest for a personal LAN tool, but means switching transport affects
whoever else is also using the page at that moment.

## Good to know
- **Live status.** While a command runs, the line under the card is rewritten every second with the time passed and the current step: sending the request, connecting to the phone, uploading (x of y MB, speed), waiting for the phone's answer, recording countdown, receiving the file from the phone, downloading it to the browser. The server step comes from `GET /api/<device>/status`, which the page asks every second and which never waits for the phone. If that does not answer for 3 seconds the line says so (a slow connection between browser and server). The navbar counts the seconds while the battery level is loading.
- A phone handles one request at a time, so `phone.py` queues requests per phone.
- After a photo, video or recording is downloaded, two speeds are shown: the browser's download from the server, and "Phone to server". The audio upload message shows the speed between the server and the phone.
- Pages never wait for a phone. The battery level in the navbar loads after the page, and shows "Offline" if the phone does not answer.
- The server only listens on your own computer. To open it from another device use `app.run(host="0.0.0.0")`, but anyone on the network could then use the camera and microphone, because there is no login.
