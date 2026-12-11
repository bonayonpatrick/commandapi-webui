"""Everything you may want to change: the phones, the pages and a few limits."""
from collections import namedtuple

Device = namedtuple("Device", "name host")

PORT = 8080  # the port CommandAPI listens on, on every phone
TOKEN = ""  # must match AUTH_TOKEN in the Android app (empty = no token)

# URL key -> menu name and IP address. The first phone is the default one.
DEVICES = {
    "samsung": Device("Samsung", "192.168.1.57"),
    "le": Device("LE", "192.168.1.53"),
    "realme": Device("Realme", "192.168.1.56"),
    "infinix": Device("Infinix", "192.168.1.50"),
    "tecno": Device("Tecno", "192.168.1.42"),
    "sofia": Device("Sofia", "10.85.51.122"),
}
DEFAULT_DEVICE = next(iter(DEVICES))

# URL -> title in the menu. Every page needs a templates/<url>.html
PAGES = {
    "camera": "Camera",
    "battery_info": "Battery Info",
    "video_record": "Video Record",
    "torch": "Torch",
    "audio_record": "Audio Record",
    "audio_play": "Audio Play",
    "volume": "Volume",
}

# Audio upload (the Android app refuses anything above 32 MB)
ALLOWED_AUDIO = {"mp3", "wav", "ogg", "m4a", "aac"}
MAX_AUDIO_BYTES = 1 * 1024 * 1024

# Timeouts in seconds
CONNECT_TIMEOUT = 10
DEFAULT_TIMEOUT = 10
CAMERA_TIMEOUT = 20  # opening the camera and taking the photo
UPLOAD_TIMEOUT = 60
MAX_RECORD_SECONDS = 300  # the longest recording the Android app accepts
RECORD_EXTRA_SECONDS = 15  # waiting time on top of the recording itself
