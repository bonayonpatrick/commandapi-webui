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
    "system_info": "System Info",
    "video_record": "Video Record",
    "torch": "Torch",
    "audio_record": "Audio Record",
    "audio_play": "Audio Play",
    "file_manager": "File Manager",
    "volume": "Volume",
    "device_info": "Device Info",
    "sensors_read": "Sensors",
    "ip_addresses": "IP Addresses",
    "bluetooth": "Bluetooth",
    "wifi_scan": "Wi-Fi Scan",
}

# Audio upload. This page accepts up to 5 MB (the Android app itself refuses anything above 32 MB)
ALLOWED_AUDIO = {"mp3", "wav", "ogg", "m4a", "aac"}
MAX_AUDIO_BYTES = 5 * 1024 * 1024

# File Manager uploads (the Android app accepts up to 32 MB)
MAX_FILE_BYTES = 32 * 1024 * 1024

# Timeouts in seconds
CONNECT_TIMEOUT = 10
DEFAULT_TIMEOUT = 10
CAMERA_TIMEOUT = 20  # opening the camera and taking the photo
UPLOAD_TIMEOUT = 60
BLUETOOTH_SCAN_TIMEOUT = 40  # the phone scans for 10-20 seconds before it answers
WIFI_SCAN_TIMEOUT = 20
SENSORS_READ_TIMEOUT = 30  # sensors_read is slow
MAX_RECORD_SECONDS = 300  # the longest recording the Android app accepts
MAX_VIDEO_SECONDS = 60  # the longest video this UI records (1 minute)
MAX_AUDIO_RECORD_SECONDS = 120  # the longest audio recording this UI makes (2 minutes)
RECORD_EXTRA_SECONDS = 15  # waiting time on top of the recording itself

# Socket.IO device discovery, in seconds
DISCOVERY_INTERVAL = 10  # how often the background echo looks for phones
DEVICE_TIMEOUT = 10  # a phone that does not answer an echo within this long is removed from the list
