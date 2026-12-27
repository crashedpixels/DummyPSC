"""The settings the app and the web page show, and which controllers have use for them."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .lightbar import EFFECTS
from .protocol import ControllerModel, has_lightbar, supports_battery_voltage

NAMES = {
    ControllerModel.DS3: "DualShock 3",
    ControllerModel.DS4_V1: "DualShock 4",
    ControllerModel.DS4_V2: "DualShock 4",
    ControllerModel.DS4_DONGLE: "DualShock 4",
    ControllerModel.DUALSENSE: "DualSense",
    ControllerModel.DUALSENSE_EDGE: "DualSense Edge",
    ControllerModel.XBOX: "Xbox Controller",
    ControllerModel.SWITCH_PRO: "Switch Pro Controller",
}
# Its picture in web/, and with _light at the end the mask for its light. The others get the plain drawing
PICTURES = {
    ControllerModel.DS4_V1: "ps4",
    ControllerModel.DS4_V2: "ps4",
    ControllerModel.DS4_DONGLE: "ps4",
    ControllerModel.DUALSENSE: "ps5",
    ControllerModel.DUALSENSE_EDGE: "ps5",
    ControllerModel.XBOX: "xbox",
    ControllerModel.SWITCH_PRO: "switch",
}
PLAIN_PICTURE = "controller"
_PADS = (ControllerModel.XBOX, ControllerModel.SWITCH_PRO)


def capabilities(model: ControllerModel, bluetooth: bool, has_battery: bool) -> list[str]:
    """What this controller can do, in the words that Setting.needs uses."""
    sony = model not in _PADS
    light = has_lightbar(model)
    reads_sticks = model != ControllerModel.DS3  # its reports aren't understood, so it never counts as idle
    can = {
        "sony": sony,
        "lightbar": light,
        "motion": light,
        "rumble": light or not sony,
        "triggers": supports_battery_voltage(model),  # the same two have both
        "voltage": supports_battery_voltage(model),
        "edge": model == ControllerModel.DUALSENSE_EDGE,
        "letters": model == ControllerModel.SWITCH_PRO,
        "battery": sony or has_battery,
        "sticks": reads_sticks,
        "power_off": bluetooth and reads_sticks,
    }
    return [name for name, yes in can.items() if yes]


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    kind: str  # switch, choice, color, slider, or device (one of OpenRGB's)
    hint: str = ""
    needs: str = ""  # a capability; empty: every controller
    when: tuple[tuple[str, tuple], ...] = ()  # only shown while these settings have one of these values
    choices: tuple[tuple[str, str], ...] = ()
    low: float = 0
    high: float = 100
    step: float = 1
    unit: str = ""  # "time": seconds, shown as minutes
    zero: str = ""  # what to show instead of 0
    optional: bool = False  # a color that can be left to the game
    invert: bool = False  # a switch that's on while the setting is off


@dataclass(frozen=True)
class Section:
    title: str
    settings: tuple[Setting, ...]


_OWN = ("lightbar_source", ("own",))
_IN_COLOR = tuple(key for key, (_, uses) in EFFECTS.items() if uses)
_MOVING = tuple(key for key in EFFECTS if key not in ("none", "react", "battery"))
_LIT = ("lightbar_idle", ("dim", "off"))

SECTIONS = (
    Section("Controller", (
        Setting("output_mode", "Games See", "choice", "Xbox works in more games, PlayStation keeps the touchpad and motion", "sony",
                choices=(("sony", "PlayStation"), ("xbox", "Xbox 360"))),
        Setting("hide_physical_controller", "Hide the Real Controller", "switch", "So Steam and games don't get every press twice"),
        Setting("spoof_edge_as_dualsense", "Show the Edge as a DualSense", "switch", "For games that don't know the Edge", "edge"),
        Setting("switch_buttons_by_label", "Go by the Letters", "switch", "A is the game's A, though it's on the right", "letters"),
    )),
    Section("Light Bar", (
        Setting("lightbar_source", "Color Comes From", "choice", needs="lightbar",
                choices=(("own", "DummyController"), ("openrgb", "OpenRGB"), ("signalrgb", "SignalRGB"))),
        Setting("openrgb_device", "Device to Follow", "device", "The light bar gets the color in the middle of it", "lightbar",
                when=(("lightbar_source", ("openrgb",)),)),
        Setting("lightbar_effect", "Effect", "choice", needs="lightbar", when=(_OWN,),
                choices=tuple((key, label) for key, (label, _) in EFFECTS.items())),
        Setting("lightbar_color", "Your Own Color", "color", "Off: Steam or the game decides", "lightbar",
                when=(_OWN, ("lightbar_effect", _IN_COLOR)), optional=True),
        Setting("lightbar_second_color", "Fades To", "color", needs="lightbar", when=(_OWN, ("lightbar_effect", ("fade",)))),
        Setting("lightbar_effect_speed_pct", "Effect Speed", "slider", needs="lightbar", when=(_OWN, ("lightbar_effect", _MOVING)),
                low=25, high=200, step=5, unit="%"),
        Setting("lightbar_brightness_pct", "Brightness", "slider", needs="lightbar", step=5, unit="%", zero="Off"),
        Setting("dim_on_low_battery", "Dim on Low Battery", "switch", "At 20% or less", "lightbar"),
    )),
    Section("When You Stop Playing", (
        Setting("lightbar_idle", "Light Bar", "choice", needs="lightbar",
                choices=(("keep", "Stays On"), ("dim", "Dims"), ("off", "Turns Off"))),
        Setting("lightbar_idle_seconds", "After", "slider", needs="lightbar", when=(_LIT,), low=10, high=1800, step=10, unit="time"),
        Setting("lightbar_idle_dim_pct", "Dims To", "slider", needs="lightbar", when=(("lightbar_idle", ("dim",)),),
                low=1, high=50, unit="%"),
        Setting("lightbar_idle_off_seconds", "Then Turns Off After", "slider", "Counted from when it dims", "lightbar",
                when=(("lightbar_idle", ("dim",)),), high=1800, step=10, unit="time", zero="Never"),
        Setting("idle_disconnect_enabled", "Turn the Controller Off", "switch", needs="power_off"),
        Setting("idle_timeout_seconds", "Turn It Off After", "slider", needs="power_off", when=(("idle_disconnect_enabled", (True,)),),
                low=30, high=3600, step=30, unit="time"),
        Setting("stick_deadzone", "Ignore Stick Drift Up To", "slider", "So a worn stick doesn't count as playing", "sticks",
                high=0.3, step=0.01, unit="share"),
    )),
    Section("Rumble, Triggers and Motion", (
        Setting("suppress_rumble", "Rumble", "switch", needs="rumble", invert=True),
        Setting("release_adaptive_triggers", "Adaptive Trigger Resistance", "switch", "Off saves battery", "triggers", invert=True),
        Setting("suppress_imu", "Motion Sensors", "switch", needs="motion", invert=True),
    )),
    Section("Battery", (
        Setting("read_battery_voltage", "Read the Voltage", "switch", "Once a minute", "voltage"),
        Setting("battery_capacity_mah", "Battery Size", "slider", "Set it if you replaced the battery", "battery",
                high=5000, step=10, unit=" mAh", zero="Original"),
        Setting("deduplicate_output_reports", "Skip Repeated Packets", "switch", "Saves radio time", "sony"),
        Setting("output_rate_limit_hz", "Most Packets per Second", "slider", needs="sony", high=120, unit="", zero="No limit"),
    )),
)


# The ones on the first page, too
QUICK = ("output_mode", "hide_physical_controller", "lightbar_brightness_pct", "suppress_rumble", "idle_disconnect_enabled", "idle_timeout_seconds")


def quick() -> list[Setting]:
    every = {setting.key: setting for section in SECTIONS for setting in section.settings}
    return [every[key] for key in QUICK]


def show_value(setting: Setting, value: float) -> str:
    if not value and setting.zero:
        return setting.zero
    if setting.unit == "time":
        minutes, seconds = divmod(int(value), 60)
        return " ".join(([f"{minutes} min"] if minutes else []) + ([f"{seconds} s"] if seconds or not minutes else []))
    if setting.unit == "share":
        return f"{round(value * 100)}%"
    return f"{int(value)}{setting.unit}"


def is_shown(setting: Setting, can: list[str] | None, config: dict) -> bool:
    """`can` is None when no controller is connected: then only what goes for every controller shows."""
    if setting.key not in config or (setting.needs and setting.needs not in (can or ())):
        return False
    return all(config.get(key) in values for key, values in setting.when)


def as_json() -> list[dict]:
    return [asdict(section) for section in SECTIONS]
