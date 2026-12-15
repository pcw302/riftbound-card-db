"""Stop the Ultralytics library from sending usage statistics and installing packages.

Ultralytics (which runs the AI card detector) sends anonymous usage events
over the internet by default, every time a model trains or predicts. This
project doesn't want that, so this is called before any model is used.

Two things are needed, because Ultralytics decides "send events or not" once,
when it is first imported:
  1. the saved setting `sync` is set to false. It lives in
     ~/.config/Ultralytics/settings.json, so it also applies to other programs
     that use Ultralytics on this computer (the README says so);
  2. the switch in the already-imported library is turned off as well, because
     changing the saved setting alone doesn't affect a running program.

It also installs missing packages by itself while the program runs. Importing it replaces
Pillow's Image.open with a version that, when any file can't be opened (such as a damaged
upload), installs `pi-heif` from the internet to try it as HEIC. This project reads HEIC
with pillow-heif already, and only `uv` may change what's installed.
"""

from ultralytics.utils import SETTINGS, checks, patches
from ultralytics.utils.events import events


def disable_ultralytics_telemetry() -> None:
    if SETTINGS["sync"]:
        SETTINGS.update({"sync": False})  # writes the settings file only when it needs changing
    events.enabled = False


def stop_ultralytics_installs() -> None:
    checks.AUTOINSTALL = False  # never install a missing package
    # "HEIC support is already added" (collection/scan.py does it): Image.open then reports an
    # unreadable file as Pillow normally does, instead of looking for pi-heif.
    patches._pil_plugins_registered = True
