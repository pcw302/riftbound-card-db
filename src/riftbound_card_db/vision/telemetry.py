"""Stop the Ultralytics library from sending usage statistics.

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
"""

from ultralytics.utils import SETTINGS
from ultralytics.utils.events import events


def disable_ultralytics_telemetry() -> None:
    if SETTINGS["sync"]:
        SETTINGS.update({"sync": False})  # writes the settings file only when it needs changing
    events.enabled = False
