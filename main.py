import atexit
from collections import deque
import base64
import copy
import datetime as dt
import zlib
import ctypes
import json
import os
import hashlib
import importlib.util
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import types
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

import cv2
from thebums_raid_result import RaidResultDetector, FILES as RAID_RESULT_FILES, THRESHOLD as RAID_RESULT_THRESHOLD
import mss
import numpy as np
import thebums_reconnect as image_rc
import thebums_universal_reconnect as universal_rc
import thebums_adaptive_reconnect as adaptive_rc
import thebums_compatibility as compat
import thebums_recording as recording
from thebums_focus_guard import ForegroundGuard, FocusGuardError
import thebums_modifiers as modifiers
import thebums_modifier_scroll as modifier_scroll
import thebums_extra_failsafe as extra_fs
from thebums_skill_scheduler import BloodSkillScheduler
from thebums_hybrid_ai import CpuOnnxBackend, HybridAdvisor
from thebums_update_download import download_verified, validate_release, DownloadCancelled, DownloadNetworkError
from thebums_update_handoff import (prepare_helper, verify_staged, diagnostic,
                                    HandoffCancelled, HandoffUncertain, HandoffIntegrityError,
                                    authorize_install, cancel_uncommitted)
from thebums_update_recovery import (reservation_gate, recover_abandoned, write_journal,
                                     digest_file, require_space)
from thebums_diagnostics import make_report, save_report
from thebums_studio import VersionHistory, StudioError
from thebums_user_labels import screen_label
from thebums_features import ConfigPresetStore, SessionHistory, ErrorSnapshotStore, UpdateHistory, _atomic_json

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# Windows-only, local graphics capture. Standard Mode never needs this dependency.
# A native capture API is preferred over PrintWindow for occluded DirectX windows.
try:
    if IS_WIN:
        import windows_capture
    else:
        windows_capture = None
except (ImportError, OSError):
    windows_capture = None


class _MacKeyboard:
    """The few functions of the `keyboard` library this macro uses, on macOS (built on pynput).
    `keyboard` itself needs root there; this only needs the Accessibility / Input Monitoring
    permission. Key names are given in the keyboard library's style ('left shift', 'f8', ...)."""
    NAMES = {"shift": "left shift", "shift_l": "left shift", "shift_r": "right shift",
             "ctrl": "left ctrl", "ctrl_l": "left ctrl", "ctrl_r": "right ctrl",
             "alt": "left alt", "alt_l": "left alt", "alt_r": "right alt", "alt_gr": "right alt",
             "cmd": "left windows", "cmd_l": "left windows", "cmd_r": "right windows",
             "caps_lock": "caps lock", "page_up": "page up", "page_down": "page down",
             "print_screen": "print screen", "num_lock": "num lock", "scroll_lock": "scroll lock",
             "esc": "esc", "enter": "enter", "space": "space", "tab": "tab"}

    def __init__(self):
        self._listener = None
        self._pk = None
        self._entries = {}          # id -> (kind, spec, handler)
        self._next = 1
        self._down = set()          # names of the keys that are down now (modifiers without side)
        self._lock = threading.Lock()

    @staticmethod
    def _base(name):
        for side in ("left ", "right "):
            if name.startswith(side):
                return name[len(side):]
        return name

    def _name(self, key):
        if isinstance(key, self._pk.Key):
            return self.NAMES.get(key.name, key.name.replace("_", " "))
        ch = getattr(key, "char", None)
        return ch.lower() if ch else None

    def _ensure(self):
        if self._listener is None:
            from pynput import keyboard as pk      # imported late: only needed on macOS
            self._pk = pk
            self._listener = pk.Listener(on_press=self._on_press, on_release=self._on_release)
            self._listener.daemon = True
            self._listener.start()

    def _on_press(self, key):
        name = self._name(key)
        if not name:
            return
        base = self._base(name)
        self._down.add(base)
        event = types.SimpleNamespace(name=name, is_keypad=False)
        with self._lock:
            entries = list(self._entries.values())
        for kind, spec, handler in entries:
            try:
                if kind == "key" and spec == name:
                    handler(event)
                elif kind == "combo" and base in spec and spec <= self._down:
                    handler()
                elif kind == "any":
                    handler(event)
            except Exception:  # noqa: BLE001  (never let a callback kill the listener thread)
                pass

    def _on_release(self, key):
        name = self._name(key)
        if name:
            self._down.discard(self._base(name))
            event = types.SimpleNamespace(name=name, is_keypad=False)
            with self._lock:
                entries = list(self._entries.values())
            for kind, _spec, handler in entries:
                if kind == "anyup":
                    try:
                        handler(event)
                    except Exception:  # noqa: BLE001
                        pass

    def _add(self, kind, spec, handler):
        self._ensure()
        with self._lock:
            hid = self._next
            self._next += 1
            self._entries[hid] = (kind, spec, handler)
        return hid

    def add_hotkey(self, combo, handler):
        return self._add("combo", {self._base(k.strip().lower()) for k in combo.split("+")}, handler)

    def on_press_key(self, key, handler):
        return self._add("key", str(key).lower(), handler)

    def on_press(self, handler):
        return self._add("any", None, handler)

    def on_release(self, handler):
        return self._add("anyup", None, handler)

    def remove_hotkey(self, hid):
        self.unhook(hid)

    def unhook(self, hid):
        with self._lock:
            self._entries.pop(hid, None)

    def unhook_all(self):
        with self._lock:
            self._entries.clear()
        if self._listener is not None:
            self._listener.stop()
            self._listener = None


if IS_WIN:
    import keyboard
    import pydirectinput
else:
    import pyautogui as pydirectinput       # same keyDown / keyUp / moveTo / moveRel / click calls
    keyboard = _MacKeyboard()

if IS_WIN:
    _orig_moveTo = pydirectinput.moveTo

    def _moveTo(x=None, y=None, *args, **kwargs):
        """pydirectinput only knows the PRIMARY monitor. A spot that is outside of it (a second
        monitor) is reached with SetCursorPos; spots on the primary monitor behave exactly as before."""
        try:
            u = ctypes.windll.user32
            pw, ph = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
            if x is not None and y is not None and not (0 <= x < pw and 0 <= y < ph):
                u.SetCursorPos(int(x), int(y))
                return
        except Exception:  # noqa: BLE001
            pass
        return _orig_moveTo(x, y, *args, **kwargs)
    pydirectinput.moveTo = _moveTo

# ----------------------------- SETTINGS ---------------------------------
APP_NAME = "The Bums Macro"
VERSION = "TheBumsMacro_v1.5.5"  # Windows/Roblox playtest remains required

# --- Update checker (footer > Updates) ---
UPDATE_REPO = "HuyHG245/TheBums_macro"   # <-- your GitHub "owner/repo" (public). Releases are read from it
UPDATE_CHECK_ON_START = False       # look for a newer release a moment after the window opens
UPDATE_TIMEOUT = 15                # seconds before a GitHub request is given up

# --- Window logo (keep next to this script; falls back to the text "thebums" if missing) ---
LOGO_FILE = "thebums_logo_app.png"
ICON_FILE = "thebums.ico"   # window / taskbar icon (the lambda); skipped if missing
FILE_ICON_FILE = "thebums.ico"   # icon of the .tbmacro files in Explorer (only the lambda: white, black outline,
                                   # transparent). Lives in the image folder next to thebums.ico; skipped if missing

# --- Retry button detection ---
TEMPLATE_FILE = "retry_text.png"     # just the word RETRY (keep next to this script)
THRESHOLD = 0.92          # NEVER relaxed: conservative Retry confirmation
ALT_RETRY_FILE = "alt_retry_button.png"   # optional: a picture of the WHOLE retry button, "RETRY (0/1)".
                                          # Only used as an extra check when retry_text.png finds nothing.
ALT_RETRY_THRESHOLD = 0.92   # never lower the absolute Retry confidence threshold
ALT_RETRY_WORD_COLS = (24, 100)   # the RETRY word only (x range inside the alt picture), because the
                                  # "(0/1)" counter changes; it is tried as well as the whole picture
SCAN_INTERVAL = 0.5       # seconds between screen checks for the retry button
FAST_SCAN_INTERVAL = 0.1  # the same in fast mode (Edit configs)
FAST_START_POLL = 0.05    # fast mode: seconds between looks for the mission-start icon (normally 0.2)
MONITOR_INDEX = 1         # 1 = primary monitor, 2 = second monitor, ...
SCALES = [1.0]            # extra sizes to try on top of the automatic resolution scaling (leave as is)
RETRY_SCALES = [0.80, 0.85, 0.90, 0.95, 1.0, 1.05, 1.10, 1.15, 1.20, 1.30]
                          # extra sizes tried ONLY for the retry button on screens that are not 1080p.
                          # Roblox buttons / text do not always grow exactly with the screen height, so
                          # the 1080p picture of the screen can show the button a bit bigger or smaller
                          # than retry_text.png. Whichever size fits best wins.
RETRY_DEBUG = False       # True = write the best retry score to the log every few seconds
                          # (to see how close a screen is to being detected)
BASE_HEIGHT = 1080        # all template images were taken at this screen height (1080p)
FORCE_SCALE = None        # None = automatic (screen height / 1080). Set e.g. 1.33 to force a scale
SCALE_THRESHOLD_RELAX = 0.05   # on a non-1080p screen every match threshold is lowered by this much
                               # (scaling the picture blurs it a little, so scores come out lower)
AFTER_CLICK_DELAY = 7     # seconds of doing NOTHING right after clicking retry
RETRY_CLICK_TIME = 0.0     # one verified click; no uncontrolled repeated presses
RETRY_CLICK_INTERVAL = 0.1  # pause between those clicks
RETRY_CONFIRM_DELAY = 0.4 # re-check this long after first sighting (buttons fade in)
RECONNECT_MOVE_SETTLE_DELAY = 0.5  # pause after moving the cursor before clicking reconnect-route buttons

# --- Mission result detection (the gold COMPLETED / FAILED text on the end screen) ---
RESULT_FILES = {"completed": "result_completed.png", "failed": "result_failed.png"}
RESULT_THRESHOLD = 0.70   # lower it if results aren't detected

# --- Loot detection (looked for on the end screen, right before clicking retry) ---
LOOT_ENABLED = True
LOOT_FILES = {                       # kind -> template file (the icon only, no number)
    "scroll": "loot_scroll.png",
    "body": "loot_body.png",         # yellow fragment
    "defence": "loot_defence.png",   # blue fragment
    "offence": "loot_offence.png",   # red fragment
    "support": "loot_support.png",   # green fragment
    "vessel": "loot_vessel.png",     # Female Raid / custom raid vessel
    "attack_vessel": "primordial_devil.png",  # Primordial Devil - Attack Titan Raid only
    "attack_serum": "loot_attack_serum.png",       # green
    "armor_serum": "loot_armor_serum.png",         # orange
    "female_serum": "loot_female_serum.png",       # blue
    "beast_serum": "loot_beast_serum.png",         # brown
    "colossal_serum": "loot_colossal_serum.png",   # red
    "crystal_necklace": "loot_crystal_necklace.png",
    "female_scars": "loot_female_scars.png",
    "female_shard": "loot_female_shard.png",
}
# Additional pictures that still count as the SAME loot kind.
# Example: if either loot_scroll.png OR loot_scroll2.png is seen on the same result screen,
# it still records exactly one Scroll.
EXTRA_LOOT_FILES = {
    "scroll": ("loot_scroll2.png",),
    # Same legacy vessel key: Scarlet Blossom must never be counted twice.
    # Additional Mythic Vessel variants are intentionally not scanned.
    "vessel": ("loot_scarlet_blossom.png",),
    "female_serum": ("loot_female_serum_result_alt.png",),
}
FEMALE_LOOT_KINDS = ("crystal_necklace", "female_scars", "female_shard")
FEMALE_LOOT_NAMES = {"crystal_necklace": "Crystal Necklace",
                     "vessel": "Scarlet Blossom",
                     "female_scars": "Female Scars",
                     "female_shard": "Female Shard"}
FRAGMENT_KINDS = ("body", "defence", "offence", "support")
SERUM_KINDS = ("attack_serum", "armor_serum", "female_serum", "beast_serum", "colossal_serum")


def active_loot_kinds():
    """Match only the Vessel artwork appropriate to the selected raid.

    Attack Titan uses Primordial Devil, Female Raid/custom raids use
    their original Vessel template; missions do not scan either Vessel.
    All other loot kinds (including Attack Serum) retain existing behavior.
    """
    family = custom_effective_family() if settings["family"].startswith("custom:") else settings["family"]
    is_attack = family in ATTACK_FAMILIES
    is_raid = raid_counting()
    return [k for k in LOOT_FILES
            if (k != "attack_vessel" or is_attack)
            and (k != "vessel" or (is_raid and not is_attack))
            and (k not in FEMALE_LOOT_KINDS or family == "Female Raid")]
LOOT_THRESHOLD = 0.75     # lower it if loot is missed, raise it if you get false hits
LOOT_SCAN_TIME = 2.3      # allow loot icons to fade in before clicking Retry
LOOT_SCAN_STEP = 0.25     # seconds between looks during that time
LOOT_FIX_SCALES = [0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15,
                   1.2, 1.3, 1.4, 1.5, 1.65, 1.8, 2.0]   # "Fix loot tracking": icon sizes tried
LOOT_FIX_RELAX = 0.05     # "Fix loot tracking": loot threshold is this much lower (resized icons are blurrier)
LOOT_SAFE_THRESHOLD = 0.82  # stricter than the old 0.75; reduce HUD and similar-icon false hits
LOOT_SAFE_SINGLE_THRESHOLD = 0.88  # fast mode has only one captured frame, so require more confidence
LOW_LOOT_SCAN_TIME = 3.0  # low quality only: the loot is looked for ONLY during this many seconds
                          # right after the retry click (nothing is looked for before the click)

# --- Grabbed detection (the red YOUR STREAK IS IN DANGER text) ---
GRAB_ENABLED = True
GRAB_FILE = "grabbed_text.png"   # screenshot of just that text (keep next to this script)
GRAB_THRESHOLD = 0.70            # lower it if the grab isn't noticed, raise it for false hits
GRAB_REPEAT = 1.0                # while the text stays, press the key again after this many seconds

# --- Mission start detection (ability 2 icon) ---
START_TEMPLATE_FILE = "mission_start.png"
START_THRESHOLD = 0.80    # lower it if the icon isn't being detected
START_SETTLE_DELAY = 1.0  # extra wait after the icon appears, before ability 2
ICON_GONE_TIMEOUT = 20    # after retry, max seconds to wait for the old HUD to vanish

# --- Ability 4 cooldown (it can't be used until this long after ability 3) ---
ABILITY4_COOLDOWN = 15.0           # seconds of buying time after ability 3
ABILITY4_COOLDOWN_MARGIN = 0.3     # tiny extra, so ability 4 is surely off cooldown

# --- Stuck-mission rescue (a very rare obscure bug after the shift can leave the macro stuck) ---
MISSION_TIMEOUT = 120.0     # DEFAULT failsafe time (2 min); the live value is in Settings > Recovery > Failsafe
MIN_FAILSAFE_SECONDS = 10   # the failsafe time can't be set lower than this
MAX_FAILSAFE_MINUTES = 60
RESCUE_CLICK_DELAY = 0.5    # seconds between the failsafe clicks
# Before clicking, the character is forced to look at the ground: press ctrl, move the mouse down
# for LOOK_DOWN_TIME seconds, press ctrl again.
# Before that look-down, ability 2 is ALWAYS spammed for STILL_SHIFTED_SPAM_TIME (it ejects the
# player if shifted; no icon check). The wait before looking down (STILL_SHIFTED_WAIT) starts
# STILL_SHIFTED_WAIT_START seconds after the spam started, so it runs partly during the spam.
# Then the macro looks down and tries to kill the player.
STILL_SHIFTED_SPAM_TIME = 5.0        # spam ability 2 this long
STILL_SHIFTED_SPAM_INTERVAL = 0.1    # seconds between those ability 2 presses
STILL_SHIFTED_WAIT_START = 2.0       # the wait below starts this many seconds after the spam started
STILL_SHIFTED_WAIT = 15.0            # wait this long before looking down
LOOK_UP_TIME = 0.5          # missions: the look up at the very start (ctrl, mouse up, ctrl) takes this long in total
LOOK_UP_PIXELS = 150        # ... and moves the mouse up this many pixels in total
LOOK_DOWN_KEY = "ctrl"
LOOK_DOWN_TIME = 2.0        # seconds the mouse is moved down
LOOK_DOWN_STEP = 0.01       # seconds between two small downward mouse movements
LOOK_DOWN_PIXELS = 15       # pixels moved down per step (relative movement, works in a locked mouse)

# --- Saved stats (kept between runs; the Reset button in the window erases them) ---
STATS_FILE = "aotr_stats.json"   # saved in Documents\thebums Macro
CONFIG_FILE = "config.json"      # same folder: ONLY the timings changed in Edit configs (the overrides)
STATS_FOLDER = "The Bums"      # folder created inside your Documents folder
OVERRIDE_FOLDER = "asset_override"   # inside Documents\thebums Macro: the user's own pictures win over image/
IMAGE_FOLDER = "image"           # all images (templates, logo, icon) are loaded from this folder,
                                 # next to this script / .exe
LOW_FOLDER = "low quality fix"   # inside the image folder: the low graphics looks of the retry button,
                                 # the ability 2 icon and the loot (same file names as the normal ones)

# --- Mission routine timings ---
AFTER_ABILITY_DELAY = 0.6        # pause after ability 3 / 4
AFTER_STRAFE_DELAY = 0.3         # Shiki: pause after the strafe, before ability 3
BLOOD_STRAFE_LEFT_TIME = 8.0     # Blood Awakening: A is held this long after the movement, before the shift
AFTER_STRAFE_DELAY_FAST = 0.0    # Universal / Blood Awakening: go straight to ability 3 / 5 after the strafe
AFTER_ABILITY2_DELAY = 1.5       # pause after ability 2, before the dash sequence starts
DOUBLE_TAP_GAP = (0.06, 0.12)    # seconds between the two presses of ONE dash/strafe
STRAFE_DELAY = (0.15, 0.25)      # seconds between A strafes while buying time (~0.2)
SHIFT_SPAM_TIME = 5.0            # after ability 4: spam ability 5 for this long, so the shift is used for sure
SHIFT_SPAM_INTERVAL = 0.2        # seconds between those ability 5 presses
SHIFT_SPAM_EXTRA = 4.0           # keeps spamming ability 5 this much longer, but INSIDE the wait below:
                                 # the macro already counts the shift as used after SHIFT_SPAM_TIME and
                                 # starts the wait below, while still pressing 5 in the background
                                 # (5s + 4s = 9s of real spamming)
SHIFTED4_SPAM_AT = 17.0          # the shift takes ~22s; this many seconds after the 5 spam, start spamming
                                 # the shifted ability 4 (it runs past the 22s mark, that's intended)
SHIFTED4_SPAM_TIME = 8.0         # spam the shifted ability 4 for this long
SHIFTED4_SPAM_INTERVAL = 0.2     # seconds between those ability 4 presses
SHIFTED_4_TO_5_DELAY = 3.0       # after the shifted ability 4 spam, wait this long, then ability 5
ABILITY_5_CHECK_INTERVAL = 1.0   # how often to press 5 (set to its cooldown
                                 # if pressing early causes problems)

# --- Default keys (change them in the Settings window; your choice is saved in STATS_FILE) ---
KEY_ABILITY_1ST = "2"
KEY_ABILITY_2ND = "3"
KEY_ABILITY_3RD = "4"
KEY_ABILITY_LAST = "5"
KEY_DASH = "space"
KEY_STRAFE = "a"
KEY_STRAFE_D = "d"    # the other strafe direction (Universal family)
KEY_GRAB = "1"       # pressed when you get grabbed
KEY_BACK = "s"
# moves rotated (each one double-tapped) while waiting for ability 4: just A, spammed
BUY_TIME_MOVES = [KEY_STRAFE]

# --- Default hotkeys (also changeable in the Settings window) ---
START_KEY = "f8"
PAUSE_KEY = "f6"
QUIT_KEY = "f7"   # stops the macro (the window stays open)

# --- Family "Shiki": ability 4 icon during the buying time ---
# While strafing A after ability 3, the ability 4 icon (shiki_ability4.png, same two folders) is
# watched. The moment it shows up, ability 4 is spammed for SHIKI_ABILITY4_SPAM_TIME and the buying
# time is over (the plain ABILITY4_COOLDOWN timer stays as a fallback if the icon is never seen).
SHIKI_ABILITY4_FILE = "shiki_ability4.png"
SHIKI_ABILITY4_THRESHOLD = 0.80      # lower it if the icon isn't being detected
SHIKI_ABILITY4_CHECK_INTERVAL = 0.25 # seconds between two looks for the icon
SHIKI_ABILITY4_CHECK_AFTER = 3.0     # start looking for the icon this many seconds after ability 3
SHIKI_ABILITY4_SPAM_TIME = 2.0       # spam ability 4 this long once the icon is seen
SHIKI_ABILITY4_SPAM_INTERVAL = 0.1   # seconds between those ability 4 presses

# --- Movement (every config): dashing copied from a recorded macro, Space spammed non-stop ---
UNIVERSAL_DASH_TIME = 8.2         # seconds of spamming
SHIFT_LOCK_FIX_HOLD = 0.06        # Movement > Fix shift lock at start: how long ctrl is held
SHIFT_LOCK_FIX_SETTLE = 0.15      # ... and the pause after it, before anything else happens
UNIVERSAL_DASH_HOLD = (0.065, 0.09)  # how long each Space press is held
UNIVERSAL_DASH_PRESS_GAP = (0.05, 0.08)  # pause between two presses
UNIVERSAL_ABILITY4_SPAM_TIME = 3.5      # Universal: spam ability 4 this long after looking down
UNIVERSAL_ABILITY4_SPAM_INTERVAL = 0.1  # seconds between those ability 4 presses
# Universal family: right after ability 3: ctrl, mouse dragged down (LOOK_DOWN_TIME), ctrl again (forces the player to look down),
# then ability 4 spammed for UNIVERSAL_ABILITY4_SPAM_TIME, then the shifting sequence goes on as usual (no buying time, no icon check)

# --- Settings window ---
MINI_POS_OPTIONS = ("Left", "Middle", "Right")      # where the mini stats bar sits on Roblox
DEFAULT_MINI_POS = "Middle"
MINI_POS_BADGES = {
    "Left":   ("L", "#3b82f6", "#ffffff"),
    "Middle": ("M", "#a855f7", "#ffffff"),
    "Right":  ("R", "#14b8a6", "#ffffff"),
}
MOVE_SHIFTED_OPTIONS = ("Left", "Right", "Straight", "Backwards", "Stand")   # "Move while shifted" (step 9)
DEFAULT_MOVE_SHIFTED = "Right"
MOVE_SHIFTED_BADGES = {
    "Left":  ("L", "#3b82f6", "#ffffff"),
    "Right": ("R", "#14b8a6", "#ffffff"),
    "Straight": ("W", "#a78bfa", "#ffffff"),
    "Backwards": ("S", "#d97706", "#ffffff"),
    "Stand": ("S", "#7a8398", "#ffffff"),
}
ATTACK_FRITZ_KEY = "Attack Titan Raid"
ATTACK_BLOOD_KEY = "Attack Titan Raid Blood Awakening"
OUTSKIRTS_FRITZ_KEY = "Outskirts Fritz"
ATTACK_FAMILIES = (ATTACK_FRITZ_KEY, ATTACK_BLOOD_KEY)
FAMILIES = ("Shiki", "Universal", "Blood Awakening", "Female Raid", OUTSKIRTS_FRITZ_KEY, *ATTACK_FAMILIES)
DEFAULT_FAMILY = "Shiki"
FAMILY_LABELS = {f: f for f in FAMILIES}   # what the dropdown shows
COLOSSAL_RAIDS = (*ATTACK_FAMILIES, "Female Raid")
FAMILY_LABELS["Female Raid"] = "Female Raid Blood Awakening"
FAMILY_LABELS[ATTACK_FRITZ_KEY] = "Attack Titan Raid Fritz (Not Recommended)"
FAMILY_LABELS[ATTACK_BLOOD_KEY] = "Attack Titan Raid Blood Awakening"
FAMILY_LABELS[OUTSKIRTS_FRITZ_KEY] = "Outskirts Fritz"
FAMILY_LABELS["__custom_macro__"] = "Custom Macro Guide"
ATTACK_DISPLAY_NAME = FAMILY_LABELS[ATTACK_FRITZ_KEY]
LOCKED_BLOOD_FAMILIES = frozenset(("Blood Awakening", "Female Raid"))
FAMILY_LABELS["Blood Awakening"] = "Outskirts Blood Awakening (Locked Until Update)"
FAMILY_LABELS["Female Raid"] = "Female Raid Blood Awakening (Locked Until Update)"
FAMILY_TAGS = {f: "Locked" for f in LOCKED_BLOOD_FAMILIES}   # entry -> tag text in the dropdown ("WIP" yellow, "Beta" blue), e.g. {"Universal": "Beta"}
# icon next to each entry: (letter, badge colour, letter colour)
FAMILY_BADGES = {
    "Shiki":           ("S", "#3b82f6", "#ffffff"),   # blue S
    "Universal":       ("U", "#facc15", "#1a1500"),   # yellow U
    "Blood Awakening": ("B", "#ef4444", "#ffffff"),   # red B
    "Female Raid":     ("F", "#ef4444", "#ffffff"),   # red F
    "Outskirts Fritz": ("O", "#06b6d4", "#06232a"),
    "Attack Titan Raid": ("A", "#f59e0b", "#1a1500"),
    "Attack Titan Raid Blood Awakening": ("B", "#a855f7", "#ffffff"),
}

# --- Family "Female Raid": pictures it needs (same two folders / asset_override rules as the others) ---
RAID_SKIP_FILE = "skip.png"          # the skip button
RAID_START_FILE = "raid_start.png"   # shows up when the raid starts: starts the raid and the buffs (ability 1, 3, 5)
RAID_START_THRESHOLD = 0.80
RAID_FINISH_FILE = "finish_button.png"   # the finish button
RAID_HEATWAVE_FILE = "heatwave.png"      # seen after the Nth skip -> ability 1 is spammed
RAID_HEATWAVE_THRESHOLD = 0.80
ATTACK_START_FILE = "acoustic_shells.png"  # Attack Titan only: Skill 2 acoustic icon
ATTACK_BLOOD_START_FILE = "flash_bang.png"
ATTACK_START_THRESHOLD = 0.78
ATTACK_FINISH_FILE = "finish.png"
ATTACK_FINISH_THRESHOLD = 0.80
OUTSKIRTS_PRE_ABILITY4_DELAY = 1.0   # Outskirts Fritz: after Skill 3, use Skill 1 then wait this long before Skill 4
KEY_RAID_SKIP = "e"              # pressed over and over while the skip button is on screen
RAID_SKIP_THRESHOLD = 0.67       # (skip button lowered from 0.80 - it was detected late) lower them if the buttons aren't being detected
RAID_FINISH_THRESHOLD = 0.80
RAID_SKIP_FIRST_SPAM_TIME = 0.5  # the FIRST skip button: spam E this long (fixed)
RAID_SKIP_SPAM_TIME = 2.0        # every skip button after the first: spam E this long (runs in the background, alongside other actions)
RAID_SKIP_SPAM_INTERVAL = 0.1    # seconds between those E presses
RAID_SKIP_NUMBER = 3             # after this skip button (the first one = no. 1) the macro waits for heatwave.png
RAID_HEATWAVE_TIME = 6.0         # after the Nth skip the macro waits for heatwave.png, then spams ability 1 this long
RAID_HEATWAVE_INTERVAL = 0.1
RAID_A3_TIME = 2.0               # opening: after ability 1, spam ability 3 this long
RAID_A3_INTERVAL = 0.1
RAID_A5_TIME = 3.0               # then ability 5 this long
RAID_A5_INTERVAL = 0.1
RAID_WAIT_TIME = 17.0            # then wait this long
RAID_OPEN_A1_TIME = 1.5          # opening: ability 1 is spammed this long first (fixed)
RAID_A1_TIME = 4.0               # then spam ability 1 this long
RAID_A1_INTERVAL = 0.1
RAID_RANDOM_GAP = 2.0            # then ability 4 -> 3 -> 2 (over and over), one every this many seconds, until the raid ends
RAID_HEATWAVE_REPEAT = 16.0      # after a heatwave ability 1 spam: seeing heatwave.png again only counts after this many seconds
RAID_CHEST_CLICK_TIME = 2.0      # a chest is clicked over and over this long ...
RAID_CHEST_CLICK_INTERVAL = 0.1
RAID_FINISH_WAIT = 30.0          # ... then the macro waits (at most) this long for the finish button to show again ("Opening chest")
RAID_FINISH_CLICK_TIME = 2.0     # the finish button is clicked over and over this long
RAID_FINISH_CLICK_INTERVAL = 0.1
RAID_FAILSAFE_AFTER_SEQUENCE = 180.0   # raid failsafe (fixed, not the Failsafe timer): this long after the shifting + waiting sequence ...
RAID_FAILSAFE_MAX_TIME = 180.0         # ... or when the raid has lasted this long (3 min), whichever comes first
RAID_FINISH_LOOK = 0.1          # seconds between two looks for the finish button while a chest opens (not editable)
RAID_LOOP_DELAY = 0.02           # seconds between two checks while waiting during a raid (not editable)
RAID_LOOK_INTERVAL = 0.05        # seconds between two looks for the skip / finish button (not editable)


# --- Edit configs (Settings > Macros > Abilities > Edit configs) ---
# Every timing of the routine can be changed there, per part: Movement (shared by all) and the three
# ability configs. The constants above are the DEFAULTS; only values the user changed are saved
# (settings["timings"]). field = (key, label, kind, default, low, high, group, hint)
#   kind: "sec" = seconds | "range" = (min, max) seconds, a random value in between each time
#         "pix" = whole pixels | "num" = plain number | "bool" = on/off switch (low / high unused)
#         "spot" = a screen coordinate (x, y) picked with the picker, default None = not set
#                  (low / high = allowed pixel range)
def _f(key, label, kind, default, lo, hi, group, hint=""):
    return (key, label, kind, default, lo, hi, group, hint)


def _skip_ability2_field():
    return _f("skip_ability2", "Skip ability 2", "bool", False, 0, 1, "Start",
              "On: the mission starts without ability 2 (and without the wait after it). The ability 2 "
              "of the stuck-mission rescue is not affected.")


def _fast_mode_field(on=False):
    return _f("fast_mode", "Fast mode", "bool", on, 0, 1, "Fast mode",
              "On: retry is clicked the moment it is seen (checked every 0.1s, no confirmation look), the "
              "win/loss and loot are logged right after from the screenshot taken then, and the next "
              "mission starts without the extra wait after its start icon shows. Loot that only fades in "
              "after the retry button can be missed.")


def _shift_fields():
    """The shifting sequence (ability 5 shift, wait, shifted ability 4, ability 5) - every config has its own copy."""
    g = "Shift sequence"
    return [
        _f("shift_spam_time", "Ability 5 spam time", "sec", SHIFT_SPAM_TIME, 0, 60, g,
           "How long ability 5 is spammed so the shift is used."),
        _f("shift_spam_interval", "Ability 5 spam interval", "sec", SHIFT_SPAM_INTERVAL, 0.02, 5, g,
           "Pause between those presses."),
        _f("shift_spam_extra", "Extra spam inside the wait", "sec", SHIFT_SPAM_EXTRA, 0, 60, g,
           "Ability 5 keeps being pressed quietly this long, inside the wait below."),
        _f("shifted4_at", "Wait for the shift", "sec", SHIFTED4_SPAM_AT, 0, 120, g,
           "Seconds after the ability 5 spam before the shifted ability 4 starts."),
        _f("shifted4_time", "Shifted ability 4 spam time", "sec", SHIFTED4_SPAM_TIME, 0, 60, g,
           "How long the shifted ability 4 is spammed."),
        _f("shifted4_interval", "Shifted ability 4 interval", "sec", SHIFTED4_SPAM_INTERVAL, 0.02, 5, g,
           "Pause between those presses."),
        _f("shifted4_to5", "Wait before ability 5", "sec", SHIFTED_4_TO_5_DELAY, 0, 60, g,
           "Pause after the shifted ability 4, before the last ability 5 loop."),
        _f("ability5_interval", "Ability 5 press interval", "sec", ABILITY_5_CHECK_INTERVAL, 0.05, 30,
           "Last step", "How often ability 5 is pressed (while holding the move key) until the retry button shows up."),
    ]


CONFIG_SECTIONS = ("Movement",) + FAMILIES
CONFIG_FIELDS = {
    "Movement": [
        _f("look_up", "Look up at the start", "bool", False, 0, 1, "Look up",
           "Missions: the very first thing - ctrl, the mouse moves up a bit, ctrl again."),
        _f("look_up_time", "Look up total time", "sec", LOOK_UP_TIME, 0.2, 5, "Look up",
           "The whole look up (both ctrl presses and the mouse move) takes this long."),
        _f("look_up_pixels", "Look up amount", "pix", LOOK_UP_PIXELS, 1, 2000, "Look up",
           "How far the mouse moves up, in pixels (relative movement, works in a locked mouse)."),
        _f("after_ability2", "Wait after ability 2", "sec", AFTER_ABILITY2_DELAY, 0, 30, "Start",
           "Nothing else happens during this wait, then the dashing starts."),
        _f("dash_time", "Dash spam time", "sec", UNIVERSAL_DASH_TIME, 0, 60, "Dashing",
           "How long Space is spammed."),
        _f("dash_hold", "Hold per press", "range", UNIVERSAL_DASH_HOLD, 0.01, 1, "Dashing",
           "How long each Space press is held (min - max, random in between)."),
        _f("dash_gap", "Gap between presses", "range", UNIVERSAL_DASH_PRESS_GAP, 0, 1, "Dashing",
           "Pause between two presses (min - max, random in between)."),
        _f("tap_gap", "Strafe double-tap gap", "range", DOUBLE_TAP_GAP, 0, 1, "Strafe",
           "Pause between the two presses of one strafe, like A-A (min - max)."),
        _f("retry_click_time", "Retry click spam time", "sec", RETRY_CLICK_TIME, 0.05, 10, "Retry button",
           "The retry button is clicked over and over this long instead of once."),
        _f("retry_click_interval", "Retry click interval", "sec", RETRY_CLICK_INTERVAL, 0.02, 2,
           "Retry button", "Pause between those clicks."),
        _f("fix_shift_lock", "Fix shift lock at start", "bool", False, 0, 1, "Shift lock",
           "On: ctrl is pressed once the moment the mission starts (before anything else)."),
    ],
    "Shiki": [
        _skip_ability2_field(),
        _fast_mode_field(),
        _f("after_strafe", "Wait after strafe", "sec", AFTER_STRAFE_DELAY, 0, 10, "Ability 3",
           "Pause between the strafe and ability 3."),
        _f("cooldown", "Buying time", "sec", ABILITY4_COOLDOWN, 0, 120, "Buying time",
           "Seconds of strafing after ability 3 (the ability 4 cooldown)."),
        _f("cooldown_margin", "Cooldown margin", "sec", ABILITY4_COOLDOWN_MARGIN, 0, 10, "Buying time",
           "Tiny extra so ability 4 is surely off cooldown."),
        _f("strafe_gap", "Gap between strafes", "range", STRAFE_DELAY, 0, 5, "Buying time",
           "Pause between the strafes while buying time (min - max)."),
        _f("icon_after", "Look for the icon after", "sec", SHIKI_ABILITY4_CHECK_AFTER, 0, 120,
           "Ability 4 icon", "Start looking for the ability 4 icon this long after ability 3."),
        _f("icon_interval", "Icon check interval", "sec", SHIKI_ABILITY4_CHECK_INTERVAL, 0.05, 10,
           "Ability 4 icon", "Seconds between two looks for the icon."),
        _f("icon_threshold", "Icon match threshold", "num", SHIKI_ABILITY4_THRESHOLD, 0.3, 1,
           "Ability 4 icon", "Lower it if the icon isn't being detected."),
        _f("ability4_time", "Ability 4 spam time", "sec", SHIKI_ABILITY4_SPAM_TIME, 0, 30, "Ability 4",
           "How long ability 4 is spammed once the icon is seen."),
        _f("ability4_interval", "Ability 4 spam interval", "sec", SHIKI_ABILITY4_SPAM_INTERVAL, 0.02, 5,
           "Ability 4", "Pause between those presses."),
        _f("after_ability", "Wait after ability 4", "sec", AFTER_ABILITY_DELAY, 0, 10, "Ability 4",
           "Pause before the shift sequence starts."),
    ] + _shift_fields(),
    "Universal": [
        _skip_ability2_field(),
        _fast_mode_field(),
        _f("after_strafe", "Wait after strafe", "sec", AFTER_STRAFE_DELAY_FAST, 0, 10, "Ability 3",
           "Pause between the strafe and ability 3."),
        _f("look_time", "Look down time", "sec", LOOK_DOWN_TIME, 0, 20, "Look down",
           "Seconds the mouse is dragged down (ctrl, mouse down, ctrl)."),
        _f("look_pixels", "Pixels per step", "pix", LOOK_DOWN_PIXELS, 1, 200, "Look down",
           "Pixels the mouse moves down every 0.01 s."),
        _f("ability4_time", "Ability 4 spam time", "sec", UNIVERSAL_ABILITY4_SPAM_TIME, 0, 30, "Ability 4",
           "How long ability 4 is spammed after looking down."),
        _f("ability4_interval", "Ability 4 spam interval", "sec", UNIVERSAL_ABILITY4_SPAM_INTERVAL, 0.02, 5,
           "Ability 4", "Pause between those presses."),
        _f("after_ability", "Wait after ability 4", "sec", AFTER_ABILITY_DELAY, 0, 10, "Ability 4",
           "Pause before the shift sequence starts."),
    ] + _shift_fields(),
    "Outskirts Fritz": [
        _skip_ability2_field(),
        _fast_mode_field(),
        _f("after_strafe", "Wait after strafe", "sec", AFTER_STRAFE_DELAY_FAST, 0, 10, "Ability 3",
           "Pause between the strafe and ability 3."),
        _f("look_time", "Skill 3 animation / Camera down time", "sec", LOOK_DOWN_TIME, 0, 20, "After Skill 3",
           "Same wait as Universal: Ctrl, move camera down over this duration, Ctrl; then cast Skill 1."),
        _f("look_pixels", "Camera down pixels per step", "pix", LOOK_DOWN_PIXELS, 1, 200, "After Skill 3",
           "Same downward camera movement as Universal (pixels per 0.01 second)."),
        _f("skill3_settle", "Extra Skill 3 animation wait", "sec", 1.5, 0, 10, "After Skill 3",
           "Extra wait AFTER the Universal-style camera-down action, BEFORE tapping Skill 1. "
           "Default adds 1.5 seconds because Skill 1 is tapped only once and may be ignored during the animation."),
        _f("before_ability4", "Wait after Skill 1", "sec", OUTSKIRTS_PRE_ABILITY4_DELAY, 0, 10, "Ability 4",
           "After Skill 3 and the Universal camera-down wait, press Skill 1, then wait before Skill 4."),
        _f("ability4_time", "Ability 4 spam time", "sec", UNIVERSAL_ABILITY4_SPAM_TIME, 0, 30, "Ability 4",
           "How long ability 4 is spammed before the shift sequence starts."),
        _f("ability4_interval", "Ability 4 spam interval", "sec", UNIVERSAL_ABILITY4_SPAM_INTERVAL, 0.02, 5,
           "Ability 4", "Pause between those presses."),
        _f("after_ability", "Wait after ability 4", "sec", AFTER_ABILITY_DELAY, 0, 10, "Ability 4",
           "Pause before the shift sequence starts."),
    ] + _shift_fields(),
    "Blood Awakening": [
        _skip_ability2_field(),
        _fast_mode_field(),
        _f("strafe_left_time", "Strafe left time", "sec", BLOOD_STRAFE_LEFT_TIME, 0, 60, "Start of the shift",
           "After the movement, A is strafed (double-tapped over and over, like Shiki's buying time) "
           "this long, then the ability 5 shift starts. 0 = off."),
        _f("strafe_gap", "Gap between strafes", "range", STRAFE_DELAY, 0, 5, "Start of the shift",
           "Random pause between two strafes while strafing left."),
        _f("verify_shift", "Confirm Colossal Shift", "bool", True, 0, 1, "Shift reliability",
           "Check heatwave.png to confirm the Colossal Titan form after Skill 5."),
        _f("shift_retry_wait", "Extra Shift verification wait", "sec", 14.0, 0, 45, "Shift reliability",
           "If Shift is not confirmed at the expected time, keep pressing Skill 5 during this extra window."),
    ] + _shift_fields(),
    "Female Raid": [
        _f("chest1", "Chest 1", "spot", None, 0, 20000, "Chests",
           "Screen coordinate of chest 1. Pick it with the Pick button (click on the chest) - the raid "
           "needs it."),
        _f("chest2", "Chest 2", "spot", None, 0, 20000, "Chests",
           "Screen coordinate of chest 2."),
        _f("open_free_chest", "Open Free Chest", "bool", True, 0, 1, "Chests",
           "Open the left free chest before Finish. Disable to skip it."),
        _f("open_chest2", "Open Emperor’s Trove (uses an Emperor Key)", "bool", False, 0, 1, "Chests",
           "Open the right chest independently of Open Free Chest."),
        _f("chest_click_time", "Click spam time", "sec", RAID_CHEST_CLICK_TIME, 0, 30, "Chests",
           "A chest is clicked over and over this long."),
        _f("chest_click_interval", "Click spam interval", "sec", RAID_CHEST_CLICK_INTERVAL, 0.02, 5,
           "Chests", "Pause between those clicks."),
        _f("finish_wait", "Max wait for finish button", "sec", RAID_FINISH_WAIT, 1, 300, "Chests",
           "After clicking a chest the macro looks for finish_button.png - when it shows up the "
           "chest is open. This is the longest it waits for it (the status card says Opening chest)."),
        _f("finish_click_time", "Click spam time", "sec", RAID_FINISH_CLICK_TIME, 0, 30,
           "Finish button", "The finish button is clicked over and over this long."),
        _f("finish_click_interval", "Click spam interval", "sec", RAID_FINISH_CLICK_INTERVAL, 0.02, 5,
           "Finish button", "Pause between those clicks."),
        _fast_mode_field(True),     # on by default for the raid
        _f("skip_spam_time", "E spam time", "sec", RAID_SKIP_SPAM_TIME, 0, 30, "Skip button",
           "How long E is spammed every time the skip button is seen."),
        _f("skip_spam_interval", "E spam interval", "sec", RAID_SKIP_SPAM_INTERVAL, 0.02, 5, "Skip button",
           "Pause between those E presses."),
        _f("skip_number", "Wait for heatwave after skip no.", "num", RAID_SKIP_NUMBER, 2, 50,
           "Heatwave",
           "After this skip button (the first one, that marks the raid's start, is no. 1) the macro "
           "does ability 3 once and looks for heatwave.png; once it is seen ability 1 is spammed."),
        _f("heatwave_time", "Ability 1 spam time", "sec", RAID_HEATWAVE_TIME, 0, 60, "Heatwave",
           "How long ability 1 is spammed once heatwave.png is seen."),
        _f("heatwave_interval", "Ability 1 spam interval", "sec", RAID_HEATWAVE_INTERVAL, 0.02, 5,
           "Heatwave", "Pause between those presses."),
        _f("heatwave_repeat", "Pause before it can repeat", "sec", RAID_HEATWAVE_REPEAT, 0, 300,
           "Heatwave",
           "After the 3rd skip, every time heatwave.png is seen the ability 1 spam is done (ability 4 "
           "once first). This many seconds must have passed since the last one ended. 0 = no pause."),
        _f("a3_time", "Ability 3 spam time", "sec", RAID_A3_TIME, 0, 60, "Opening",
           "After the first skip: ability 1 once, then ability 3 is spammed this long."),
        _f("a3_interval", "Ability 3 spam interval", "sec", RAID_A3_INTERVAL, 0.02, 5, "Opening",
           "Pause between those presses."),
        _f("a5_time", "Ability 5 spam time", "sec", RAID_A5_TIME, 0, 60, "Opening",
           "Then ability 5 is spammed this long."),
        _f("a5_interval", "Ability 5 spam interval", "sec", RAID_A5_INTERVAL, 0.02, 5, "Opening",
           "Pause between those presses."),
        _f("wait_time", "Wait before ability 1", "sec", RAID_WAIT_TIME, 0, 120, "Opening",
           "Pause after the ability 5 spam."),
        _f("a1_time", "Ability 1 spam time", "sec", RAID_A1_TIME, 0, 60, "Opening",
           "Then ability 1 is spammed this long."),
        _f("a1_interval", "Ability 1 spam interval", "sec", RAID_A1_INTERVAL, 0.02, 5, "Opening",
           "Pause between those presses."),
        _f("random_gap", "Gap between abilities", "sec", RAID_RANDOM_GAP, 0.05, 60,
           "Ability cycle",
           "After the opening ability 4, 3, 2 are pressed one after the other (then again from 4), "
           "one this often, until the raid ends."),
    ],
    "Attack Titan Raid": [
        _f("auto_skip_cutscene", "Auto skip cutscenes", "bool", True, 0, 1, "Cutscenes",
           "When enabled, detect skip.png and press E during intro and phase transitions."),
        _f("skip_press_interval", "Repeat Skip every", "sec", 0.9, 0.4, 5, "Cutscenes",
           "Retry E only while the skip button remains on screen. No inputs if disabled."),
        _f("chest1", "Raider's Chest", "spot", None, 0, 20000, "Chests",
           "Left chest position. Use Pick spot in Settings > Macros."),
        _f("chest2", "Emperor's Trove", "spot", None, 0, 20000, "Chests",
           "Optional right chest position. Uses an Emperor's Key when enabled."),
        _f("open_free_chest", "Open Free Chest", "bool", True, 0, 1, "Chests",
           "Open the left free chest before Finish. Disable to skip it."),
        _f("open_chest2", "Open Emperor's Trove", "bool", False, 0, 1, "Chests",
           "OFF by default to save Emperor's Keys."),
        _f("chest_click_time", "Chest click time", "sec", 0.8, 0.1, 10, "Chests",
           "Click the selected chest for this long."),
        _f("chest_click_interval", "Chest click interval", "sec", 0.12, 0.02, 3, "Chests",
           "Time between clicks."),
        _f("finish_wait", "Wait for chest animation", "sec", 45.0, 1, 120, "Chests",
           "Maximum wait for finish.png to reappear after opening a chest."),
        _f("finish_click_time", "Finish click time", "sec", 0.8, 0.1, 10, "Chests",
           "Click the FINISH button for this long."),
        _f("finish_click_interval", "Finish click interval", "sec", 0.12, 0.02, 3, "Chests",
           "Time between FINISH clicks."),
        _fast_mode_field(True),
        _f("right_dash_cooldown", "Gap between first Right Dashes", "sec", 1.3, 0.1, 15, "Before Shift",
           "Pause between the two opening D-D right dashes only."),
        _f("camera_down_time", "Camera down time", "sec", LOOK_DOWN_TIME, 0.1, 20, "Before Shift",
           "CTRL -> relative mouse down -> CTRL, same camera motion as Universal."),
        _f("camera_down_pixels", "Camera down pixels / step", "pix", LOOK_DOWN_PIXELS, 1, 200, "Before Shift",
           "Mouse Y movement per step during the Fritz camera-down action."),
        _f("skill3_animation", "Skill 3 animation", "sec", 3.0, 0.2, 10, "Before Shift",
           "Wait after the Fritz Skill 3 animation before dashing left."),
        _f("after_left_dash", "Pause after first Left Dash", "sec", 0.3, 0, 5, "Before Shift",
           "Wait after Left Dash and before Acoustic Shells (Skill 2)."),
        _f("after_right_dash", "Pause after later Right Dash", "sec", 0.3, 0, 5, "Before Shift",
           "Wait after Right Dash and before the next Left Dash. Dash cooldown still applies."),
        _f("after_last_left_dash", "Pause after last Left Dash", "sec", 0.3, 0, 5, "Before Shift",
           "Wait after the final Left Dash before the additional 1-second pause."),
        _f("before_skill4", "Additional wait before Skill 4", "sec", 1.0, 0, 5, "Before Shift",
           "Additional 1s after the final Left Dash + 0.3s pause, then cast Skill 4."),
        _f("after_skill4", "Skill 4 animation", "sec", 0.5, 0, 5, "Before Shift",
           "Wait after Skill 4 before the second use of Skill 1."),
        _f("after_skill2", "Wait after Skill 2", "sec", 0.0, 0, 3, "Before Shift",
           "Optional wait after Fritz Skill 2 before Right Dash; default is zero."),
        _f("shift_spam_interval", "Shift key press interval", "sec", SHIFT_SPAM_INTERVAL, 0.08, 2, "Colossal Titan",
           "Time between Skill 5 attempts while the Colossal transformation is unconfirmed."),
        _f("skill1_interval", "Colossal Skill 1 interval", "sec", 3.0, 0.2, 60, "Colossal Titan",
           "Independent repeat timer; not image-detected."),
        _f("skill3_interval", "Colossal Skill 3 interval", "sec", 6.0, 0.2, 60, "Colossal Titan",
           "Independent repeat timer; not image-detected."),
        _f("skill5_interval", "Colossal Skill 5 interval", "sec", 8.0, 0.2, 60, "Colossal Titan",
           "Independent repeat timer; not image-detected."),
        _f("heatwave_threshold", "Heatwave match threshold", "num", 0.80, 0.3, 1, "Colossal Titan",
           "Icon matching score threshold."),
        _f("heatwave_confirm", "Heatwave stable state", "sec", 0.35, 0.1, 2, "Colossal Titan",
           "Icon must stay visible or hidden this long before a state transition."),
    ],
}
# Blood Awakening + Colossal uses the same cutscene, chest, retry, Shift and
# post-Shift settings, but does not expose Fritz's unrelated opening combo.
_ATTACK_SHARED_FIELDS = {
    "auto_skip_cutscene", "skip_press_interval", "chest1", "chest2",
    "open_free_chest", "open_chest2", "chest_click_time", "chest_click_interval", "finish_wait",
    "finish_click_time", "finish_click_interval", "fast_mode",
    "shift_spam_interval", "skill1_interval", "skill3_interval",
    "skill5_interval", "heatwave_threshold", "heatwave_confirm",
}
CONFIG_FIELDS[ATTACK_BLOOD_KEY] = [
    spec for spec in CONFIG_FIELDS[ATTACK_FRITZ_KEY] if spec[0] in _ATTACK_SHARED_FIELDS
]
# Retain the Female Raid settings key and its existing chest coordinates.
_female_chest_fields = [f for f in CONFIG_FIELDS["Female Raid"] if f[0] in _ATTACK_SHARED_FIELDS]
_female_keys = {f[0] for f in _female_chest_fields}
CONFIG_FIELDS["Female Raid"] = [f for f in (_female_chest_fields + [
    f for f in CONFIG_FIELDS[ATTACK_BLOOD_KEY] if f[0] not in _female_keys
]) if f[0] not in ("skill1_interval", "skill5_interval")]
CONFIG_FIELDS["Female Raid"].insert(0, _f("buff_before_shift", "Buff before Shift", "bool", False, 0, 1,
    "Opening", "Optional Black Flare (1) -> confirmed cooldown -> Founder's Order (2) -> confirmed cooldown -> Shift (5)."))
CONFIG_FIELDS['Female Raid'].insert(1,_f('opening_right_turn','Opening right turn','pix',0,0,2000,'Opening',
    'Optional relative mouse units before skills; calibrate 90 degrees on your own sensitivity. Zero preserves original opening.'))
# Attack Blood opening settings stay separate from Fritz and Female.
CONFIG_FIELDS[ATTACK_BLOOD_KEY] = [f for f in CONFIG_FIELDS[ATTACK_BLOOD_KEY] if f[0] != "skill1_interval"]
CONFIG_FIELDS[ATTACK_BLOOD_KEY] += [
    _f("raid_entry_wait", "Wait after Raid detected", "sec", 3.0, 0, 30, "Before Shift", "Pause after verified Flash Bang HUD before one native Right Dash (D-D)."),
    _f("flash_to_chaos_delay", "Wait after Flash Bang", "sec", 0.0, 0, 5, "Before Shift", "Optional pause before Meteoric Rain. Zero proceeds immediately to visual Meteoric Rain readiness."),
]
# Female: Skill 1 disabled; Skills 3/5 use visual readiness, not fixed timers.
# Female Heatwave: verified cooldown -> 40s monotonic lock -> visual Ready retry.
CONFIG_INDEX = {sec: {f[0]: f for f in fields} for sec, fields in CONFIG_FIELDS.items()}
# fields that live in Settings > Macros instead of the Edit configs window (still saved in the same place)
CONFIG_HIDDEN = {"Blood Awakening": ("strafe_left_time", "strafe_gap"),
                 "Female Raid": ("chest1", "chest2", "skill3_interval"),
                 "Attack Titan Raid": ("chest1", "chest2"),
                 ATTACK_BLOOD_KEY: ("chest1", "chest2", "skill3_interval")}
CONFIG_BADGES = dict(FAMILY_BADGES, Movement=("M", "#a78bfa", "#1a1033"))   # purple M
CONFIG_INFO = {
    "Movement": "Used by every config: the wait after ability 2, the dashing and the strafe.",
    "Shiki": "Used while the Shiki abilities are selected.",
    "Universal": "Used while the Universal abilities are selected.",
    OUTSKIRTS_FRITZ_KEY: "Fritz skills with Universal movement. Extra Skill 3 animation wait is editable here.",
    "Blood Awakening": "Used while the Blood Awakening abilities are selected.",
    "Female Raid": "Black Flare -> immediate Shift, or optional Buff before Shift (Black Flare / Founder's Order). Chest locations: Settings > Macros.",
    "Attack Titan Raid": "Attack Titan Raid Fritz (Not Recommended). Colossal chest spots are set in Settings > Macros.",
    ATTACK_BLOOD_KEY: "Wait 3s after Raid detection, one Right Dash, Flash Bang (2), verified Meteoric Rain cooldown (4), Shift (5), then Colossal combat.",
}



# v11: Edit Configs is scoped to the family selected in Settings.
# Only shared settings which actually affect this family are offered.
# These continue to be saved under "Movement" so older config.json data works.
_SHARED_MISSION_KEYS = (
    "look_up", "look_up_time", "look_up_pixels", "after_ability2",
    "dash_time", "dash_hold", "dash_gap", "tap_gap",
    "retry_click_time", "retry_click_interval", "fix_shift_lock",
)
CONFIG_SHARED_KEYS = {
    "Shiki": _SHARED_MISSION_KEYS,
    "Universal": _SHARED_MISSION_KEYS,
    OUTSKIRTS_FRITZ_KEY: _SHARED_MISSION_KEYS,
    "Blood Awakening": _SHARED_MISSION_KEYS,
    "Female Raid": ("retry_click_time", "retry_click_interval", "fix_shift_lock"),
    "Attack Titan Raid": ("tap_gap", "retry_click_time", "retry_click_interval",
                          "fix_shift_lock"),
    ATTACK_BLOOD_KEY: ("tap_gap", "retry_click_time", "retry_click_interval",
                       "fix_shift_lock"),
}


def edit_config_sections(family):
    """One selected macro plus only the relevant shared-control section."""
    if family not in FAMILIES:
        raise ValueError("Choose a built-in macro before opening Edit Configs")
    return (family, "Movement") if CONFIG_SHARED_KEYS.get(family) else (family,)


def edit_config_menu_items(family):
    return [
        (section,
         FAMILY_LABELS.get(section, section) if section != "Movement" else "Shared controls",
         CONFIG_BADGES[section], None)
        for section in edit_config_sections(family)
    ]


def edit_config_fields(family, section):
    """Never expose Universal/Blood-only timings while editing Fritz or Female Raid."""
    if section == family:
        return [spec for spec in CONFIG_FIELDS[family]
                if spec[0] not in CONFIG_HIDDEN.get(family, ())]
    if section == "Movement":
        allowed = set(CONFIG_SHARED_KEYS.get(family, ()))
        return [spec for spec in CONFIG_FIELDS["Movement"] if spec[0] in allowed]
    return []


def clean_cfg_value(spec, raw):
    """A saved / typed value checked against its field's limits. Returns the value (a float, an
    int for pixels, a (min, max) tuple for ranges) or None when it is not usable."""
    kind, lo, hi = spec[2], spec[4], spec[5]
    if kind == "bool":
        return raw if isinstance(raw, bool) else None
    if kind == "spot":
        if (isinstance(raw, (list, tuple)) and len(raw) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi for v in raw)):
            return (int(raw[0]), int(raw[1]))
        return None

    def num(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:   # v != v: NaN
            return None
        if kind == "pix":
            return int(v) if float(v).is_integer() and lo <= v <= hi else None
        return float(v) if lo <= v <= hi else None

    if kind == "range":
        if isinstance(raw, (list, tuple)) and len(raw) == 2:
            a, b = num(raw[0]), num(raw[1])
            if a is not None and b is not None and a <= b:
                return (a, b)
        return None
    return num(raw)


def parse_cfg_text(spec, texts):
    """The text(s) of the entry box(es) -> a checked value, or None when it is not valid."""
    nums = []
    for t in texts:
        try:
            nums.append(float(t.strip().replace(",", ".")))
        except ValueError:
            return None
    return clean_cfg_value(spec, nums if spec[2] == "range" else nums[0])


def parse_spot_text(spec, texts):
    """The X / Y boxes of a coordinate row -> (valid, value). Both empty = not set = (True, None)."""
    if not any(t.strip() for t in texts):
        return True, None
    try:
        nums = [int(t.strip()) for t in texts]
    except ValueError:
        return False, None
    val = clean_cfg_value(spec, nums)
    return val is not None, val


def tv(section, key):
    """Current timing for the active family; preserves legacy global Movement fallback."""
    spec = CONFIG_INDEX.get(section, {}).get(key)
    if spec is None:
        return False
    val = None
    if section == "Movement":
        family = settings.get("family")
        if family in FAMILIES:
            overrides = settings["timings"].get(family, {}).get("_movement", {})
            if isinstance(overrides, dict):
                val = overrides.get(key)
    if val is None:
        val = settings["timings"].get(section, {}).get(key)
    if val is None:
        val = spec[3]
    if spec[2] in ("range", "spot"):
        return tuple(val) if val is not None else None
    return val


# --- Themes (Settings > Themes). Every theme = 5 base colours (the rest is blended from
# them) + optional hand-picked overrides + style (font, corner radius, card outline).
DEFAULT_THEME = "Default"
_BASE_STYLE = dict(FONT="Segoe UI", MONO="Consolas",
                   R_TILE=10,      # corner radius of the buttons / tiles
                   R_PILL=None,    # corner radius of the status pill (None = fully round)
                   R_SEG=3,        # corner radius of the step bar
                   R_SWITCH=10,    # roundness of the on/off switches (10 = fully round)
                   CARD_BW=1)      # card outline: 1 = thin line, 0 = borderless
THEMES = {
    "Default": dict(
        colors=("#0b0e14", "#11151e", "#e6e9f2", "#7a8398", "#3b82f6"),   # bg, card, text, sub, accent
        over={
            "BORDER": "#1a2030", "LOGBG": "#0f121a", "FIELD": "#1a1e29", "FIELD_EDGE": "#2a3042",
            "FIELD_HOVER": "#212637", "FIELD_EDGE_HOVER": "#3a4156", "ACCENT_BG": "#16254a",
            "ACCENT_BG_HOVER": "#1d3266", "ACCENT_LINE": "#3b6fe0", "ACCENT_BADGE": "#3b5cb0",
            "ACCENT_TEXT": "#9db8ff", "ACCENT_SOFT": "#7aa7ff", "STEP_DONE": "#2f55b8",
            "STEP_PENDING": "#232a3b", "SCROLL": "#262c3d", "SCROLL_HOVER": "#323a52",
            "DIS_FILL": "#13161e", "DIS_EDGE": "#1b202c", "DIS_TEXT": "#4b5264",
            "DIS_BADGE": "#232837", "DIS_ICON": "#3c4254", "BADGE_HOVER": "#4a5270",
            "BADGE_FG": "#9aa3b8", "BADGE_FG_HOVER": "#b4bcd0", "LOG_TS": "#586073",
            "SWITCH_OFF": "#272e40",
            "PILLS": {"idle": ("Idle", "#1d2230", "#9aa3b8"),
                      "waiting": ("Waiting", "#2e2410", "#fbbf24"),
                      "running": ("Running", "#0f2a22", "#34d399"),
                      "retrying": ("Retrying", "#14243f", "#60a5fa"),
                      "paused": ("Paused", "#251d3f", "#a78bfa")},
        },
        style={}),
    "Violet": dict(
        colors=("#0e0b17", "#161225", "#ece8f8", "#8a82a8", "#8b5cf6"),
        over={}, style=dict(R_TILE=12)),
    "Rose": dict(
        colors=("#140c10", "#1f1319", "#f7e9ee", "#a88994", "#f472b6"),
        over={}, style=dict(R_TILE=16, CARD_BW=0)),
    "Ember": dict(
        colors=("#12100d", "#1b1814", "#f1ebe2", "#9a8f80", "#f97316"),
        over={}, style=dict(FONT="Bahnschrift", R_TILE=6, R_SEG=1, R_SWITCH=6)),
    "Terminal": dict(
        colors=("#050806", "#0a110c", "#c7f9d4", "#5f8f6f", "#22c55e"),
        over={"BORDER": lambda P: _mix(P["CARD"], P["ACCENT"], 0.35),
              "FIELD_EDGE": lambda P: _mix(P["CARD"], P["ACCENT"], 0.3)},
        style=dict(FONT="Consolas", R_TILE=2, R_PILL=2, R_SEG=0, R_SWITCH=2)),
    "Ocean": dict(
        colors=("#08111a", "#0d1a27", "#e3f1f7", "#7e97a8", "#06b6d4"),
        over={}, style=dict(R_TILE=8, CARD_BW=0)),
    "Crimson": dict(
        colors=("#110a0b", "#1a1012", "#f5e8e9", "#a38588", "#ef4444"),
        over={}, style=dict(R_TILE=8, R_SEG=2)),
    "Gold": dict(
        colors=("#110e08", "#1a150c", "#f6efdc", "#a39777", "#eab308"),
        over={"BORDER": lambda P: _mix(P["CARD"], "#ffffff", 0.8),          # white outlines
              "FIELD_EDGE": lambda P: _mix(P["CARD"], "#ffffff", 0.7),
              "FIELD_EDGE_HOVER": "#ffffff"},
        style=dict(R_TILE=10, R_SEG=3, CARD_BW=1)),
    "Midnight": dict(
        colors=("#070a1a", "#0d1229", "#e4e8fb", "#7f89b5", "#818cf8"),
        over={}, style=dict(R_TILE=14, CARD_BW=0, R_SEG=4)),
    "Mono": dict(
        colors=("#0a0a0a", "#141414", "#ededed", "#8a8a8a", "#d4d4d4"),
        over={}, style=dict(FONT="Bahnschrift", R_TILE=4, R_SEG=1, R_SWITCH=4)),
}


def _mix(a, b, t):
    """Blend colour a towards colour b by t (0..1). Colours are '#rrggbb'."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(ca, cb))


_font_names = None


def _font_or(family, fallback="Segoe UI"):
    """The font if this PC has it, otherwise the fallback (so a theme never looks broken)."""
    global _font_names
    if _font_names is None:
        try:
            from tkinter import font as tkfont
            _font_names = {f.lower() for f in tkfont.families()}
        except Exception:
            _font_names = set()
    return family if (not _font_names or family.lower() in _font_names) else fallback


def build_palette(name):
    """All colours + style values of one theme, as a dict (keys become App.<KEY>)."""
    spec = THEMES.get(name) or THEMES[DEFAULT_THEME]
    bg, card, text, sub, accent = spec["colors"]
    m = _mix
    field = m(card, text, 0.05)
    acc_bg = m(card, accent, 0.22)
    soft = m(accent, "#ffffff", 0.3)
    P = {
        "BG": bg, "CARD": card, "TEXT": text, "SUB": sub, "ACCENT": accent,
        "BORDER": m(card, text, 0.07), "LOGBG": m(bg, card, 0.65),
        "FIELD": field, "FIELD_EDGE": m(card, text, 0.12), "FIELD_HOVER": m(card, text, 0.09),
        "FIELD_EDGE_HOVER": m(card, text, 0.18),
        "ACCENT_BG": acc_bg, "ACCENT_BG_HOVER": m(card, accent, 0.32),
        "ACCENT_LINE": m(accent, "#000000", 0.1), "ACCENT_BADGE": m(card, accent, 0.65),
        "ACCENT_TEXT": m(accent, "#ffffff", 0.45), "ACCENT_SOFT": soft,
        "STEP_DONE": m(card, accent, 0.75), "STEP_PENDING": m(card, text, 0.09),
        "SCROLL": m(card, text, 0.12), "SCROLL_HOVER": m(card, text, 0.2),
        "DIS_FILL": m(card, bg, 0.3), "DIS_EDGE": m(card, text, 0.08),
        "DIS_TEXT": m(card, text, 0.28), "DIS_BADGE": m(card, text, 0.1),
        "DIS_ICON": m(card, text, 0.22), "BADGE_HOVER": m(card, text, 0.25),
        "BADGE_FG": m(card, text, 0.63), "BADGE_FG_HOVER": m(card, text, 0.76),
        "LOG_TS": m(card, text, 0.35), "SWITCH_OFF": m(card, text, 0.12), "KNOB": "#ffffff",
        "PILLS": {"idle": ("Idle", field, m(card, text, 0.63)),
                  "waiting": ("Waiting", m(card, "#fbbf24", 0.16), "#fbbf24"),
                  "running": ("Running", m(card, "#34d399", 0.16), "#34d399"),
                  "retrying": ("Retrying", acc_bg, soft),
                  "paused": ("Paused", m(card, "#a78bfa", 0.16), "#a78bfa")},
    }
    for key, value in spec["over"].items():
        P[key] = value(P) if callable(value) else value
    P.update(_BASE_STYLE)
    P.update(spec["style"])
    P["FONT"] = _font_or(P["FONT"])
    P["MONO"] = _font_or(P["MONO"], "Courier New")
    return P

MAX_GRAPH_HOURS = 24             # the stats graph interval can be 1 .. this many hours
WEBHOOK_TIMEOUT = 15             # seconds before a Discord request is given up
# -------------------------------------------------------------------------

if IS_WIN:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

pydirectinput.PAUSE = 0.0
pydirectinput.FAILSAFE = True


def app_dir():
    """Folder of the .exe (when compiled) or of this script. Templates, stats and
    debug screenshots live here, so they survive between runs."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def asset_path(filename):
    """Images are loaded from the "image" folder. One next to the .exe / script wins
    (so you can swap an image without recompiling); otherwise the copy bundled
    inside the .exe is used."""
    local = os.path.join(app_dir(), IMAGE_FOLDER, filename)
    if os.path.exists(local):
        return local
    return os.path.join(getattr(sys, "_MEIPASS", app_dir()), IMAGE_FOLDER, filename)


GUIDE_FOLDER = "guides"     # the Guide window reads build_<name>.txt from here
GUIDE_NAMES = {"Shiki": "shiki", "Universal": "universal", "Blood Awakening": "blood",
               "Female Raid": "female", OUTSKIRTS_FRITZ_KEY: "outskirts_fritz", "Attack Titan Raid": "attack_titan",
               ATTACK_BLOOD_KEY: "attack_titan_blood", "__custom_macro__": "custom_macro_commands"}      # family -> the <name> part of the md file names


def guide_path(filename):
    """guides/<filename>: one next to the .exe / script wins, else the copy bundled in the .exe."""
    local = os.path.join(app_dir(), GUIDE_FOLDER, filename)
    if os.path.exists(local):
        return local
    return os.path.join(getattr(sys, "_MEIPASS", app_dir()), GUIDE_FOLDER, filename)


def documents_dir():
    """The user's real Documents folder (follows OneDrive redirection on Windows)."""
    if sys.platform == "win32":
        try:
            buf = ctypes.create_unicode_buffer(260)
            # CSIDL_PERSONAL = 5 (My Documents), SHGFP_TYPE_CURRENT = 0
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return buf.value
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def data_dir():
    """Documents\\thebums Macro - created if it doesn't exist yet. The json lives here."""
    path = os.path.join(documents_dir(), STATS_FOLDER)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return app_dir()   # can't create it: fall back to next to the script
    return path

def override_dir():
    """Documents\\thebums Macro\\asset_override - the user's own pictures (not created here)."""
    return os.path.join(data_dir(), OVERRIDE_FOLDER)


def ensure_override_dir():
    """Create the asset_override folder if it doesn't exist yet and return its path."""
    path = override_dir()
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


def override_path(filename):
    """The user's own copy of an image (asset_override/<filename>) or None if they didn't add one.
    `filename` is relative to the image folder, e.g. "retry_text.png" or
    "low quality fix/retry_text.png"."""
    path = os.path.join(override_dir(), filename)
    return path if os.path.isfile(path) else None


def open_override_folder():
    """Open the asset_override folder in the file explorer."""
    try:
        folder = ensure_override_dir()
        if IS_WIN:
            os.startfile(folder)
        else:
            subprocess.Popen(["open" if IS_MAC else "xdg-open", folder])
    except Exception:  # noqa: BLE001
        pass


STEP_NAMES = ["Ability 2", "Dashing", "Strafe", "Ability 3",
              "Buying time", "Ability 4", "Shift", "Shifted 4", "Ability 5"]

ATTACK_STEP_NAMES = ["Right Dashes", "Fritz opening skills", "Fritz positioning", "Colossal Shift", "Opening chests", "Clicking retry"]
ATTACK_BLOOD_STEP_NAMES = ["Entry wait / Right Dash / Flash Bang", "Meteoric Rain cooldown", "Colossal Shift", "Colossal combat", "Opening chests", "Clicking retry"]

RAID_STEP_NAMES = ["Acoustic Shells", "Ready to Shift", "Colossal Shift", "Colossal combat",
                   "Opening chests", "Clicking retry"]


def step_names():
    """The steps shown on the status card for the config that is picked now."""
    if settings["family"] == ATTACK_FRITZ_KEY:
        return ATTACK_STEP_NAMES
    if settings["family"] == ATTACK_BLOOD_KEY:
        return ATTACK_BLOOD_STEP_NAMES
    if settings["family"] == "Female Raid":
        return RAID_STEP_NAMES
    if is_custom(settings["family"]):
        return CUSTOM_STEP_NAMES
    return STEP_NAMES


# ------------------------------ settings --------------------------------
# bind id -> (label shown in the Settings window, default key)
HOTKEY_BINDS = {
    "start": ("Start / manual start", START_KEY),
    "pause": ("Pause / resume", PAUSE_KEY),
    "stop": ("Stop", QUIT_KEY),
}
GAME_BINDS = {
    "ability2": ("Ability 2", KEY_ABILITY_1ST),
    "ability3": ("Ability 3", KEY_ABILITY_2ND),
    "ability4": ("Ability 4", KEY_ABILITY_3RD),
    "ability5": ("Ability 5", KEY_ABILITY_LAST),
    "dash": ("Dash", KEY_DASH),
    "strafe": ("Strafe A", KEY_STRAFE),
    "strafe_d": ("Strafe D", KEY_STRAFE_D),
    "back": ("Back Dash", KEY_BACK),
    "grab": ("Escape grab", KEY_GRAB),
}
BIND_LABELS = {k: v[0] for k, v in {**HOTKEY_BINDS, **GAME_BINDS}.items()}
DEFAULT_KEYBINDS = {k: v[1] for k, v in {**HOTKEY_BINDS, **GAME_BINDS}.items()}
DEFAULT_WEBHOOK = {
    "url": "",              # empty = Discord is off
    "mention": False,       # ping the user in error messages
    "notify_disconnect_ping": True,  # ping User ID once per real disconnect (default ON)
    "user_id": "",          # the Discord user ID that gets pinged
    "hourly_graph": False,  # send a stats graph every graph_hours hours
    "graph_hours": 1,       # that interval, in hours
    "notify_mission": True, # post a stats embed after every finished mission
    "notify_error": True,   # message when the macro hits an error
    "use_bot": False,       # True = send with a Discord bot (and obey its !commands) instead of the webhook
    "bot_token": "",        # the bot's token
    "channel_id": "",       # the channel the bot posts in and listens to
    "loot_emoji_ids": {},   # optional guild emoji IDs for webhook-only loot fields
}

DEFAULT_FAILSAFE = {
    "minutes": 2,       # failsafe triggers when a mission lasts longer than minutes + seconds
    "seconds": 0,
    "click_x": None,    # where the failsafe clicks (screen pixels). None = X centre, 80% down the Y axis;
    "click_y": None,    # a picked coordinate overrides the middle
    "look_down": False, # before clicking: ctrl, mouse moved down, ctrl (off by default)
    "look_time": LOOK_DOWN_TIME,      # Configure window: seconds the mouse is moved down
    "look_pixels": LOOK_DOWN_PIXELS,  # ... pixels per step
    "look_step": LOOK_DOWN_STEP,      # ... seconds between two steps
}
RECONNECT_IMAGE_FILE = "disconnect.png"      # the Disconnect Image (saved in asset_override)
ROBLOX_GAME_ID = 13379208636                 # Reconnect rejoins this game (roblox://placeId=...)
RECONNECT_THRESHOLD = 0.75                   # how well the Disconnect Image must match
RECONNECT_CHECK_INTERVAL = 1.0               # look for it this often (seconds)
RECONNECT_CLOSE_WAIT = 3.0                   # after closing Roblox, before launching it again
RECONNECT_LOAD_WAIT = 25.0                   # after launching: hands off while the game loads
RECONNECT_COOLDOWN = 60.0                    # after a rejoin the image is ignored this long
RECONNECT_CLICK_DELAY = 2.5                  # then: seconds before EACH of the other coordinates is clicked (default;
                                             # tweakable in Recovery > Reconnect > Configure > Click delay)
RECONNECT_CLICK_DELAY_RANGE = (0.0, 60.0)    # what the Click delay boxes accept (seconds)
RECONNECT_PLAY_DELAY = 0.5                   # the wait between Create and Play (default; tweakable like the click delay)
RECONNECT_PLAY_KEYS = ("m_play", "r_play")   # the Play spots of the Missions / Raids tab (they use that wait)
DEFAULT_RECONNECT = {"enabled": False, "spots": {}, "click_delay": RECONNECT_CLICK_DELAY,
                     "play_delay": RECONNECT_PLAY_DELAY, "method": "image", "method_selected": False,
                     "server_mode": "public", "ps_code": ""}   # Recovery > Reconnect > Configure: off until it is set up
RECONNECT_FIRST_DELAY = 2.0                  # the first click happens this long after the Select picture is seen
# Level 2 uses 2 x the active mission/raid deadline; no fixed rescue timer.
# The two pictures under the coordinates (saved in asset_override, like the Disconnect Image). They are the
# same for both tabs: the first click (Pick a slot) waits until "Select" is on screen, and
# Click play (lobby) waits until "Play" is on screen.
RECONNECT_SELECT_FILE = "reconnect_select.png"
RECONNECT_PLAY_FILE = "reconnect_play.png"
RECONNECT_IMAGE_FILES = {"select": RECONNECT_SELECT_FILE, "play": RECONNECT_PLAY_FILE}
RECONNECT_IMAGE_NAMES = {"disconnect": "Disconnect", "select": "Select", "play": "Play"}
# every picture of the Images section of the window, in that order (the Disconnect Image is the one the
# macro watches for; Select / Play gate two of the clicks)
RECONNECT_ALL_IMAGES = {"disconnect": RECONNECT_IMAGE_FILE, **RECONNECT_IMAGE_FILES}
RECONNECT_STEP_GATES = {"pick_slot": "select", "click_play_lobby": "play"}   # spot key -> picture it waits for
RECONNECT_IMAGE_TIMEOUT = 120.0              # a picture that has not shown after this long: rejoin again
RECONNECT_MAX_ATTEMPTS = 3                   # ... at most this many rejoins in a row
# the coordinates picked in the Reconnect window (Recovery > Reconnect > Configure), 2 sub tabs.
# Both tabs start with the same 4 shared coordinates (one set of values, shown in both), then:
#   Missions - Click missions, then Pick outskirts > Create > Play   (mission macros)
#   Raids    - Click Raids, then Pick female raid > Create > Play    (Female Raid / raid macros)
# (key, name). The whole tab of the macro in use has to be filled in or Reconnect stays off.
RECONNECT_SHARED_SPOTS = (("pick_slot", "Pick a slot"), ("click_play", "Click play"),
                          ("choose_lobby", "Choose lobby"), ("click_play_lobby", "Click play (lobby)"))
RECONNECT_MISSION_SPOTS = (("click_missions", "Click missions"), ("m_pick_outskirts", "Pick outskirts"),
                           ("m_create", "Create"), ("m_play", "Play"))
RECONNECT_RAID_SPOTS = (("click_raids", "Click Raids"), ("r_pick_female_raid", "Pick female raid"),
                        ("r_create", "Create"), ("r_play", "Play"))
RECONNECT_TABS = ("Missions", "Raids")
RECONNECT_TAB_SPOTS = {"Missions": RECONNECT_SHARED_SPOTS + RECONNECT_MISSION_SPOTS,
                       "Raids": RECONNECT_SHARED_SPOTS + RECONNECT_RAID_SPOTS}
RECONNECT_SPOTS = RECONNECT_SHARED_SPOTS + RECONNECT_MISSION_SPOTS + RECONNECT_RAID_SPOTS   # every saved key
FAILSAFE_LOOK_LIMITS = {"look_time": (0.1, 20.0), "look_pixels": (1, 200), "look_step": (0.005, 1.0)}

# the live settings (saved in STATS_FILE under "settings")
settings = {
    "keybinds": dict(DEFAULT_KEYBINDS),
    "webhook": dict(DEFAULT_WEBHOOK),
    "family": DEFAULT_FAMILY,
    "theme": DEFAULT_THEME,
    "move_shifted": DEFAULT_MOVE_SHIFTED,   # Left / Right / Straight (W) / Backwards (S) / Stand
    "move_shifted_repeat": False,  # opt-in tap once per second instead of continuous hold
    "timings": {},          # Edit configs: {section: {key: value}} - only what the user changed
    "failsafe": dict(DEFAULT_FAILSAFE),     # stuck-mission rescue: time before it triggers + click spot
    "reconnect": {"enabled": False, "spots": {}, "click_delay": RECONNECT_CLICK_DELAY,
                  "play_delay": RECONNECT_PLAY_DELAY, "method": "image", "method_selected": False,
                  "server_mode": "public", "ps_code": ""},   # Recovery tab (off by default)
    "retry_scale": None,    # template size that last found the retry button on a non-1080p screen
                            # (None = not found yet). Tried first; updated when another size matches
    "config_section": CONFIG_SECTIONS[0],   # Edit configs: the part that was open last (kept between runs)
    "opacity": 100,         # The Bums: saved window transparency setting
    "always_on_top": False, # footer switch "Always on top" (kept between runs)
    "compact_ui": False,    # Settings > App > "Compact mode": while the macro runs, hide the main
                            # window and show the small stats bar instead (off = keep the window)
    "mini_pos": DEFAULT_MINI_POS,   # Settings > App: Left / Middle / Right edge of Roblox
    "animations": False,    # Settings > App > "GUI animations": slide / fade effects (off = the plain look)
    "recognition_mode": "standard",  # effective engine, not merely the preference
    "hybrid_opt_in": False,  # explicit preference; may wait for a verified model
    "fix_loot": False,      # Settings > Detection > Fix image detection > "Fix loot tracking" (Beta): look for
                            # the loot icons at many sizes, for UIs where the drops are resized
    "auto_monitor": True,     # The Bums: prefer the Roblox window monitor when found
    "adaptive_resolution": False,  # opt-in Beta: crop the Roblox client and remap clicks; OFF is legacy
    "background_mode": False,   # experimental window-scoped Win32 I/O; Standard is always default
    "update_prefs": {"automatic":False,"download":True,"install_mode":"automatic"},
    "reward_analytics": False,  # optional user-facing reward estimates; no confirmed ledger writes
    "performance_mode": "balanced",  # Eco/Balanced/Fast recognition scheduling
    "monitor": 1,           # Settings > Roblox > Monitor: 1 = first monitor, 2 = second, ...
    "window": None,         # {"x", "y", "w", "h"} of the main window (None = never moved/resized)
}


MIN_OPACITY = 30

def clamp_opacity(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 100
    return int(min(100, max(MIN_OPACITY, round(value))))

def apply_opacity(win):
    """Window opacity from the footer slider (Windows fades the whole window, text included).
    At 100 % a window that was never faded is left alone: setting -alpha, even to 1.0, makes
    Windows draw it as a "layered" window, which repaints slowly and leaves ghost images behind
    when pages are switched quickly."""
    value = clamp_opacity(settings.get("opacity", 100))
    if value >= 100 and not getattr(win, "_faded", False):
        return
    try:
        win.attributes("-alpha", value / 100)
        win._faded = value < 100
    except tk.TclError:
        pass

def apply_settings():
    """Copy the saved keybinds into the key variables the macro uses."""
    global START_KEY, PAUSE_KEY, QUIT_KEY
    global KEY_ABILITY_1ST, KEY_ABILITY_2ND, KEY_ABILITY_3RD, KEY_ABILITY_LAST
    global KEY_DASH, KEY_STRAFE, KEY_STRAFE_D, KEY_GRAB, BUY_TIME_MOVES, MONITOR_INDEX
    kb = settings["keybinds"]
    START_KEY, PAUSE_KEY, QUIT_KEY = kb["start"], kb["pause"], kb["stop"]
    KEY_ABILITY_1ST, KEY_ABILITY_2ND = kb["ability2"], kb["ability3"]
    KEY_ABILITY_3RD, KEY_ABILITY_LAST = kb["ability4"], kb["ability5"]
    KEY_DASH, KEY_STRAFE, KEY_GRAB = kb["dash"], kb["strafe"], kb["grab"]
    KEY_STRAFE_D = kb["strafe_d"]
    BUY_TIME_MOVES = [KEY_STRAFE]
    MONITOR_INDEX = max(1, int(settings["monitor"]))


def load_settings(saved):
    """Merge the "settings" part of the json into the defaults (bad values are ignored)."""
    if not isinstance(saved, dict):
        return
    kb = saved.get("keybinds")
    if isinstance(kb, dict):
        merged = dict(DEFAULT_KEYBINDS)
        for bind_id in merged:
            value = kb.get(bind_id)
            if isinstance(value, str) and value.strip():
                merged[bind_id] = value.strip().lower()
        if len(set(merged.values())) == len(merged):   # a hand-edited file with clashes -> defaults
            settings["keybinds"] = merged
    wh = saved.get("webhook")
    if isinstance(wh, dict):
        for key, default in DEFAULT_WEBHOOK.items():
            value = wh.get(key, default)
            settings["webhook"][key] = value if isinstance(value, type(default)) else default
        hours = settings["webhook"]["graph_hours"]
        settings["webhook"]["graph_hours"] = min(MAX_GRAPH_HOURS, max(1, hours))
    if family_valid(saved.get("family")):
        settings["family"] = saved["family"]
    if saved.get("theme") in THEMES:
        settings["theme"] = saved["theme"]
    if "opacity" in saved:
        settings["opacity"] = clamp_opacity(saved["opacity"])
    if saved.get("move_shifted") in MOVE_SHIFTED_OPTIONS:
        settings["move_shifted"] = saved["move_shifted"]
    if isinstance(saved.get("move_shifted_repeat"), bool):
        settings["move_shifted_repeat"] = saved["move_shifted_repeat"]
    apply_timings(saved.get("timings"))     # only present in older stats files (now config.json)
    fs = saved.get("failsafe")
    if isinstance(fs, dict):
        def _int(v):
            return v if isinstance(v, int) and not isinstance(v, bool) else None
        mins, secs = _int(fs.get("minutes")), _int(fs.get("seconds"))
        if mins is not None and secs is not None:
            settings["failsafe"]["minutes"] = min(MAX_FAILSAFE_MINUTES, max(0, mins))
            settings["failsafe"]["seconds"] = min(59, max(0, secs))
        cx, cy = _int(fs.get("click_x")), _int(fs.get("click_y"))
        if cx is not None and cy is not None and cx >= 0 and cy >= 0:
            settings["failsafe"]["click_x"], settings["failsafe"]["click_y"] = cx, cy
        if isinstance(fs.get("look_down"), bool):
            settings["failsafe"]["look_down"] = fs["look_down"]
        for key, (lo, hi) in FAILSAFE_LOOK_LIMITS.items():
            v = fs.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                settings["failsafe"][key] = (int(min(hi, max(lo, v))) if key == "look_pixels"
                                             else float(min(hi, max(lo, v))))
    rc = saved.get("reconnect")
    if isinstance(rc, dict):
        if 'modifier_profiles' in rc:
            settings['reconnect']['modifier_profiles'] = modifiers.clean_profiles(rc['modifier_profiles'])
        settings['reconnect']['method'] = restored_reconnect_method(rc)
        settings['reconnect']['method_selected'] = rc.get('method_selected') is True
        if rc.get('server_mode') in ('public','ps_code','gamepass'):
            settings['reconnect']['server_mode'] = rc['server_mode']
        if isinstance(rc.get('ps_code'), str) and len(rc['ps_code']) <= 128:
            settings['reconnect']['ps_code'] = rc['ps_code']
        spots = rc.get("spots")
        if isinstance(spots, dict):
            for key, _name in RECONNECT_SPOTS:
                v = spots.get(key)
                if (isinstance(v, (list, tuple)) and len(v) == 2
                        and all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in v)):
                    settings["reconnect"]["spots"][key] = [v[0], v[1]]
        cd = rc.get("click_delay")
        if isinstance(cd, (int, float)) and not isinstance(cd, bool):
            lo, hi = RECONNECT_CLICK_DELAY_RANGE
            settings["reconnect"]["click_delay"] = float(min(hi, max(lo, cd)))
        pd = rc.get("play_delay")
        if isinstance(pd, (int, float)) and not isinstance(pd, bool):
            lo, hi = RECONNECT_CLICK_DELAY_RANGE
            settings["reconnect"]["play_delay"] = float(min(hi, max(lo, pd)))
        if rc.get("enabled") is True and not reconnect_missing():
            settings["reconnect"]["enabled"] = True    # only stays on while everything it needs is set
    if saved.get("config_section") in CONFIG_SECTIONS:
        settings["config_section"] = saved["config_section"]
    if isinstance(saved.get("always_on_top"), bool):
        settings["always_on_top"] = saved["always_on_top"]
    if saved.get("mini_pos") in MINI_POS_OPTIONS:
        settings["mini_pos"] = saved["mini_pos"]
    if isinstance(saved.get("compact_ui"), bool):
        settings["compact_ui"] = saved["compact_ui"]
    elif isinstance(saved.get("legacy_ui"), bool):       # the first name of this switch (inverted)
        settings["compact_ui"] = not saved["legacy_ui"]
    if saved.get("recognition_mode") in ("standard", "hybrid_beta"):
        settings["recognition_mode"] = saved["recognition_mode"]
    settings["hybrid_opt_in"] = saved.get("hybrid_opt_in") is True or (
        "hybrid_opt_in" not in saved and saved.get("recognition_mode") == "hybrid_beta")
    if isinstance(saved.get("reward_analytics"), bool):
        settings["reward_analytics"] = saved["reward_analytics"]
    if isinstance(saved.get("fix_loot"), bool):
        settings["fix_loot"] = saved["fix_loot"]
    if isinstance(saved.get("animations"), bool):
        settings["animations"] = saved["animations"]
    if isinstance(saved.get("auto_monitor"), bool):
        settings["auto_monitor"] = saved["auto_monitor"]
    if isinstance(saved.get("adaptive_resolution"), bool):
        settings["adaptive_resolution"] = saved["adaptive_resolution"]
    # Background Mode is In Development and cannot be enabled by old settings or presets.
    settings["background_mode"] = False
    if saved.get('performance_mode') in ('eco','balanced','fast'):
        settings['performance_mode']=saved['performance_mode']
    up=saved.get('update_prefs')
    if isinstance(up,dict):
        for key in ('automatic','download'):
            if isinstance(up.get(key),bool):settings['update_prefs'][key]=up[key]
        if up.get('install_mode') in ('automatic','ask'):
            settings['update_prefs']['install_mode']=up['install_mode']
    mon = saved.get("monitor")
    if isinstance(mon, int) and not isinstance(mon, bool) and 1 <= mon <= 16:
        settings["monitor"] = mon
    rs = saved.get("retry_scale")
    if isinstance(rs, (int, float)) and not isinstance(rs, bool) and 0.3 <= rs <= 3.0:
        settings["retry_scale"] = float(rs)
    win = saved.get("window")
    if (isinstance(win, dict) and all(
            isinstance(win.get(k), int) and not isinstance(win.get(k), bool)
            for k in ("x", "y", "w", "h"))):
        settings["window"] = {k: win[k] for k in ("x", "y", "w", "h")}


def apply_timings(tm):
    """Load per-macro edits, including validated family-specific Movement overrides.

    Legacy global Movement values remain readable and serve as defaults until
    the user changes that setting in a particular macro.
    """
    if not isinstance(tm, dict):
        return
    for section, fields in CONFIG_FIELDS.items():
        sv = tm.get(section)
        if not isinstance(sv, dict):
            continue
        for spec in fields:
            val = clean_cfg_value(spec, sv.get(spec[0]))
            if val is not None:
                settings["timings"].setdefault(section, {})[spec[0]] = val
    for family in FAMILIES:
        saved = tm.get(family)
        if not isinstance(saved, dict) or not isinstance(saved.get("_movement"), dict):
            continue
        allowed = set(CONFIG_SHARED_KEYS.get(family, ()))
        for spec in CONFIG_FIELDS["Movement"]:
            key = spec[0]
            if key not in allowed:
                continue
            val = clean_cfg_value(spec, saved["_movement"].get(key))
            if val is not None:
                settings["timings"].setdefault(family, {}).setdefault("_movement", {})[key] = val


def mission_timeout():
    """Seconds a mission may last before the failsafe (stuck-mission rescue) triggers."""
    fs = settings["failsafe"]
    return float(max(MIN_FAILSAFE_SECONDS, fs["minutes"] * 60 + fs["seconds"]))


def list_monitors():
    """The real monitors as mss sees them (left / top / width / height), first monitor first."""
    try:
        with mss.mss() as sct:
            return [dict(m) for m in sct.monitors[1:]]
    except Exception:  # noqa: BLE001
        return []


def pick_monitor(monitors):
    """`monitors` = an mss .monitors list (entry 0 = all screens together). The monitor chosen in
    Settings > Roblox > Monitor, or the first one when that monitor isn't connected any more."""
    idx = MONITOR_INDEX if 1 <= MONITOR_INDEX < len(monitors) else 1
    return monitors[idx] if idx < len(monitors) else monitors[0]


def macro_monitor_rect(owner=None):
    """(left, top, width, height) of the chosen monitor, in screen pixels."""
    try:
        with mss.mss() as sct:
            m = pick_monitor(sct.monitors)
            return m["left"], m["top"], m["width"], m["height"]
    except Exception:  # noqa: BLE001
        if owner is not None:
            return 0, 0, owner.winfo_screenwidth(), owner.winfo_screenheight()
        return 0, 0, 1920, 1080


FAILSAFE_DEFAULT_Y = 0.80    # default failsafe click: middle of the X axis, this fraction down the Y axis


def reconnect_macro_tab():
    """Which of the two macro tabs the selected macro needs: Raids for a raid macro, else Missions."""
    return "Raids" if family_is_raid(settings["family"]) else "Missions"


def image_reconnect_supported():
    if settings['family'].startswith('custom:'):
        meta=custom_native_meta()
        return (meta.get('native_profile') in ('mission','female','attack') and
                ('recording' not in meta or meta.get('recording_reconnect','off')=='on'))
    return settings['family'] in ('Universal', 'Blood Awakening', OUTSKIRTS_FRITZ_KEY, *COLOSSAL_RAIDS)


def restored_reconnect_method(saved):
    """Migrate only unused legacy defaults; preserve explicit choices and saved calibration."""
    method = saved.get('method')
    if method == 'image':
        return 'image'
    if method == 'coordinates' or method is None:
        spots = saved.get('spots')
        calibrated = isinstance(spots, dict) and any(v is not None for v in spots.values())
        if (saved.get('method_selected') is True or calibrated or
                saved.get('enabled') is True or
                any(override_path(name) for name in RECONNECT_ALL_IMAGES.values())):
            return 'coordinates'
    return 'image'


def image_reconnect_folder():
    """Use a single complete packaged bank, independent of personal overrides."""
    return os.path.join(getattr(sys, '_MEIPASS', app_dir()), IMAGE_FOLDER)


def reconnect_missing():
    """Validate the active method only; image mode never needs coordinate calibration."""
    missing = []
    rec_meta=custom_native_meta() if settings['family'].startswith('custom:') else {}
    if 'recording' in rec_meta:
        if rec_meta.get('recording_reconnect','off')!='on':
            return ['Enable Recording Auto Reconnect in Custom Macro > Native features']
        if settings['reconnect'].get('method')!='image':
            return ['TinyTask recording recovery requires Image Recognition (Beta)']
    if settings['reconnect'].get('method') == 'image':
        if not image_reconnect_supported():
            missing.append('Image Reconnect supports Outskirts, Attack Titan and Female Titan macros only; choose Coordinate Recognition for other macros')
        mode = settings['reconnect'].get('server_mode', 'public')
        if mode not in ('public', 'ps_code', 'gamepass'):
            missing.append('Server Mode')
        if mode == 'ps_code' and not settings['reconnect'].get('ps_code', '').strip():
            missing.append('Private Server Code')
        missing.extend(image_rc.missing_shared_templates(image_reconnect_folder(), raid=(settings['family'] in COLOSSAL_RAIDS or (settings['family'].startswith('custom:') and custom_native_meta().get('native_profile') in ('female','attack')))))
        return missing
    if not override_path(RECONNECT_IMAGE_FILE):
        missing.append("Disconnect Image")
    for kind, filename in RECONNECT_IMAGE_FILES.items():
        if not override_path(filename):
            missing.append(RECONNECT_IMAGE_NAMES[kind] + " Image")
    spots = settings["reconnect"]["spots"]
    tab = reconnect_macro_tab()
    shared = {k for k, _n in RECONNECT_SHARED_SPOTS}
    for key, name in RECONNECT_TAB_SPOTS[tab]:
        if spots.get(key) is None:
            missing.append(name if key in shared else f"{tab} > {name}")
    return missing


def reconnect_click_delay():
    """Seconds between the Reconnect clicks (Click delay in the Reconnect window)."""
    try:
        return float(settings["reconnect"].get("click_delay", RECONNECT_CLICK_DELAY))
    except (TypeError, ValueError):
        return float(RECONNECT_CLICK_DELAY)


def reconnect_play_delay():
    """Seconds between Create and Play (Play delay in the Reconnect window)."""
    try:
        return float(settings["reconnect"].get("play_delay", RECONNECT_PLAY_DELAY))
    except (TypeError, ValueError):
        return float(RECONNECT_PLAY_DELAY)


def reconnect_steps():
    """The clicks after a rejoin, in order: [(label, (x, y), picture, spot key), ...] - the 4 shared
    coordinates, then the tab's own: Click missions / Click Raids, then 3 more. `picture` is
    "select" / "play" when the click waits for that picture to show, else None."""
    spots = settings["reconnect"]["spots"]
    tab = reconnect_macro_tab()
    shared = {k for k, _n in RECONNECT_SHARED_SPOTS}
    steps = []
    for key, name in RECONNECT_TAB_SPOTS[tab]:
        xy = spots.get(key)
        if xy:
            steps.append((name if key in shared else f"{tab} > {name}", (xy[0], xy[1]),
                          RECONNECT_STEP_GATES.get(key), key))
    return steps


def failsafe_default_point():
    """The failsafe click when no spot is picked: centre of the X axis, 80% down the Y axis."""
    return (_monitor["left"] + _monitor["width"] // 2,
            _monitor["top"] + int(_monitor["height"] * FAILSAFE_DEFAULT_Y))


def failsafe_click_point(cx, cy):
    """Where the failsafe clicks: the picked coordinate if there is one, else (cx, cy)."""
    fs = settings["failsafe"]
    if fs["click_x"] is not None and fs["click_y"] is not None:
        return fs["click_x"], fs["click_y"]
    return cx, cy


# ----------------------------- hotkeys ----------------------------------
_hotkey_handles = []


HOTKEY_REPEAT_GAP = 0.6   # a hotkey can't fire again within this long (also ignores a held key's repeats)


def unregister_hotkeys():
    for kind, handle in _hotkey_handles:
        try:
            if kind == "combo":
                keyboard.remove_hotkey(handle)
            else:
                keyboard.unhook(handle)
        except Exception:  # noqa: BLE001
            pass
    _hotkey_handles.clear()


def _hotkey_handler(name, fn):
    """Wrap a hotkey action: never raises (an exception inside a keyboard callback can kill
    the library's listener thread, and then NO hotkey works any more) and ignores key repeats."""
    last = [0.0]

    def handler(_event=None):
        now = time.time()
        gap = now - last[0]
        last[0] = now        # a held key keeps refreshing this, so its repeats never re-fire
        if gap < HOTKEY_REPEAT_GAP:
            return
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            log(f"Hotkey '{name}' error: {type(e).__name__}: {e}")
    return handler


def register_hotkeys():
    """(Re)bind F8 / F6 / F7 - or whatever they were changed to in Settings.
    A single key is bound with on_press_key, so it fires whatever other keys are (or seem to
    be) held down - add_hotkey stops working when the library thinks some key is stuck."""
    unregister_hotkeys()
    for key, fn in ((PAUSE_KEY, toggle_pause), (QUIT_KEY, request_stop),
                    (START_KEY, request_start)):
        handler = _hotkey_handler(key, fn)
        try:
            if "+" in key and key != "+":
                _hotkey_handles.append(("combo", keyboard.add_hotkey(key, handler)))
            else:
                _hotkey_handles.append(("key", keyboard.on_press_key(key, handler)))
        except (ValueError, KeyError) as e:
            log(f"Error: could not bind hotkey '{key}': {e}")


def to_game_key(name, keypad=False):
    """Turn a name from the keyboard library ('left shift') into one pydirectinput
    understands ('shiftleft'). Returns None if pydirectinput can't press that key."""
    n = name.lower().strip()
    if keypad and n.isdigit():
        n = "num" + n
    for side in ("left", "right"):
        if n.startswith(side + " "):
            n = n[len(side) + 1:] + side
    n = n.replace(" ", "").replace("windows", "win")
    known = getattr(pydirectinput, "KEYBOARD_MAPPING", None) or getattr(pydirectinput, "KEYBOARD_KEYS", None)
    if known is not None and n not in known:
        return None
    return n


# --------------------------- custom macros (.tbmacro) -------------------------
# Settings > Macros > "+" : your own macro, written as a pseudo-script or recorded. Every macro is
# ONE plain text file in Documents\thebums Macro\Custom-Macros, so sharing it = sending the file
# (drop a received .tbmacro into that folder and it shows up in the dropdown).
CUSTOM_FOLDER = "Custom-Macros"
MACRO_EXT = ".tbmacro"
CUSTOM_PREFIX = "custom:"          # settings["family"] of a custom macro = "custom:<file name>"
CUSTOM_STEP_NAMES = ["Running macro", "Waiting for retry"]
CUSTOM_BADGE_COLORS = (("#14b8a6", "#04201d"), ("#a855f7", "#ffffff"), ("#f97316", "#1c0a00"),
                       ("#ec4899", "#ffffff"), ("#22c55e", "#052e12"), ("#0ea5e9", "#021824"))
MACRO_HEADER_RE = re.compile(r"^(name|author|description|version|type|native_profile|native_skip|recording|recording_resolution|recording_start|recording_mode|recording_chest|recording_reconnect|recording_rescue|recording_scale|recording_client|recording_timeout_rejoin|recording_recovery_after|recording_allow_shift|recording_heatwatch|recording_heatlock|recording_heatgrace)\s*:\s*(.*)$", re.I)
# "type: ..." tells the macro what a run of this script IS, so the counters stay honest:
#   mission  - every run is one mission: counted in Missions, Completed / Failed, Discord embeds
#   raid     - every run is one raid: counted in Raids / Vessels / the raid's Completed / Failed (like
#              the Female Raid config), and the start is the skip button / raid_start.png
MACRO_TYPES = {
    "mission": "counts every run as a mission (default)",
    "raid": "counts every run as a raid (Raids, Vessels, raid Completed / Failed)",
}
# "utility" was the old name of "raid" (it and its aliases still work in older macros)
MACRO_TYPE_ALIASES = {"missions": "mission", "raids": "raid", "utility": "raid", "none": "raid",
                      "other": "raid", "loop": "raid", "afk": "raid", "farm": "raid"}
# functions a macro can call (with or without the brackets):  retry()  trackloot()  openchest() ...
MACRO_FUNCS = ("retry", "trackloot", "openchest", "addwin", "addlose", "addmission", "addraid")
MACRO_CALL_RE = re.compile(r"^([A-Za-z_]+)\s*\(\s*\)$")
DEFAULT_MACRO_TYPE = "mission"             # a macro without a type: line behaves like it always did
MACRO_MAX_SECONDS = 3600.0
MACRO_MAX_DEPTH = 6                 # repeat / if inside repeat / if inside ...
MACRO_IMG_EXTS = (".png", ".jpg", ".jpeg", ".bmp")   # pictures a macro can look for (find / imgclick)
MACRO_INDENT = "    "                # one level of indentation (optional in a script, ignored when running)
CUSTOM_IMG_THRESHOLD = 0.85         # how well a macro picture has to match to count as seen
_custom_held = set()                # keys a macro has pressed with "down" and not released yet


def custom_dir():
    """Documents\\thebums Macro\\Custom-Macros - created if it doesn't exist yet."""
    path = os.path.join(data_dir(), CUSTOM_FOLDER)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


FILE_PROGID = "thebums.Macro"      # the Windows file type .tbmacro is attached to


def register_thebums_file_type():
    """Windows: give every .tbmacro file its own icon in Explorer (the lambda, FILE_ICON_FILE).
    Written under HKEY_CURRENT_USER, so no admin rights are needed, and only when something is
    different, so a normal start touches nothing. The icon is copied into Documents\\thebums Macro first:
    a one-file .exe unpacks itself into a temp folder that is deleted again, and the registry has to
    point at a file that stays. Double-clicking a .tbmacro is not changed (no open command is set).
    Never raises - a missing icon or a locked registry just means the files keep the plain icon."""
    if not IS_WIN:
        return
    try:
        import filecmp
        import winreg
        src = asset_path(FILE_ICON_FILE)
        if not os.path.isfile(src):
            return
        icon = os.path.join(data_dir(), FILE_ICON_FILE)
        try:
            if not os.path.isfile(icon) or not filecmp.cmp(src, icon, shallow=False):
                shutil.copyfile(src, icon)
        except OSError:
            icon = src                          # can't copy it: point at the bundled one
        changed = False

        def put(path, name, value):
            nonlocal changed
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0,
                                    winreg.KEY_READ | winreg.KEY_WRITE) as key:
                try:
                    if winreg.QueryValueEx(key, name)[0] == value:
                        return
                except OSError:
                    pass
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
                changed = True

        classes = "Software\\Classes\\"
        put(classes + MACRO_EXT, "", FILE_PROGID)
        put(classes + MACRO_EXT, "Content Type", "text/plain")      # a .tbmacro is plain text
        put(classes + MACRO_EXT, "PerceivedType", "text")
        put(classes + FILE_PROGID, "", "thebums macro")                # the "Type" column in Explorer
        put(classes + FILE_PROGID + "\\DefaultIcon", "", icon + ",0")
        if changed:                             # tell Explorer, so the icon shows without a restart
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)   # SHCNE_ASSOCCHANGED
    except Exception:  # noqa: BLE001
        pass


def is_custom(key):
    return isinstance(key, str) and key.startswith(CUSTOM_PREFIX)


def custom_filename(key):
    return key[len(CUSTOM_PREFIX):] if is_custom(key) else str(key)


def custom_path(key):
    """Full path of a macro; basename() so a hand-edited setting can never leave the folder."""
    return os.path.join(custom_dir(), os.path.basename(custom_filename(key)))


def family_valid(key):
    """A built-in config, or a custom macro whose file is still there."""
    if key in FAMILIES:
        return True
    return is_custom(key) and os.path.isfile(custom_path(key))


def safe_macro_filename(name):
    base = re.sub(r"[^\w\- ]+", "", name, flags=re.UNICODE).strip().replace(" ", "_")[:60]
    return (base or "macro") + MACRO_EXT


def custom_badge(name):
    letter = next((ch for ch in name if ch.isalnum()), "?").upper()
    bg, fg = CUSTOM_BADGE_COLORS[sum(name.encode("utf-8")) % len(CUSTOM_BADGE_COLORS)]
    return (letter, bg, fg)


def list_custom_macros():
    """[(key, display name, file name)] of every .tbmacro in the Custom-Macros folder."""
    found = []
    try:
        files = sorted(os.listdir(custom_dir()), key=str.lower)
    except OSError:
        return found
    for fname in files:
        if not fname.lower().endswith(MACRO_EXT):
            continue
        name = os.path.splitext(fname)[0]
        try:
            with open(os.path.join(custom_dir(), fname), "r", encoding="utf-8-sig") as fh:
                for i, line in enumerate(fh):
                    m = MACRO_HEADER_RE.match(line.strip())
                    if m and m.group(1).lower() == "name" and m.group(2).strip():
                        name = m.group(2).strip()
                        break
                    if i > 40:
                        break
        except (OSError, UnicodeDecodeError):
            continue
        found.append((CUSTOM_PREFIX + fname, name, fname))
    return found


def normalize_macro_type(word):
    """'Mission' / 'raid' ... -> 'mission' | 'raid'. None when it is not a known type."""
    w = (word or "").strip().lower()
    w = MACRO_TYPE_ALIASES.get(w, w)
    return w if w in MACRO_TYPES else None


_macro_type_cache = {}      # file name -> (mtime, type)


def custom_macro_type(key):
    """The type: of a custom macro ('mission' when the line is missing or unknown)."""
    path = custom_path(key)
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return DEFAULT_MACRO_TYPE
    hit = _macro_type_cache.get(path)
    if hit and hit[0] == stamp:
        return hit[1]
    kind = DEFAULT_MACRO_TYPE
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            for i, line in enumerate(fh):
                m = MACRO_HEADER_RE.match(_strip_macro_comment(line))
                if m and m.group(1).lower() == "type":
                    kind = normalize_macro_type(m.group(2)) or DEFAULT_MACRO_TYPE
                    break
                if i > 40:
                    break
    except (OSError, UnicodeDecodeError):
        pass
    _macro_type_cache[path] = (stamp, kind)
    return kind


def family_is_raid(fam):
    """Female Raid, or a custom macro of type: raid - they count raids / vessels, not missions."""
    return fam == "Female Raid" or fam in ATTACK_FAMILIES or (is_custom(fam) and custom_macro_type(fam) == "raid")


def raid_counting():
    """family_is_raid() of the config that is picked now."""
    return family_is_raid(settings["family"])


_macro_chest_cache = {}      # path -> (mtime, uses openchest)


def custom_uses_chest(key):
    """Does that custom macro call openchest()? (Then Settings > Macros shows the chest spots.)"""
    path = custom_path(key)
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return False
    hit = _macro_chest_cache.get(path)
    if hit and hit[0] == stamp:
        return hit[1]
    uses = False
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            uses = any(re.match(r"openchest\b", _strip_macro_comment(line), re.I) for line in fh)
    except (OSError, UnicodeDecodeError):
        pass
    _macro_chest_cache[path] = (stamp, uses)
    return uses


def family_items():
    """Everything the config dropdown lists: the built-in configs, then the custom macros."""
    items = [(f, FAMILY_LABELS[f], FAMILY_BADGES[f], FAMILY_TAGS.get(f)) for f in FAMILIES]
    for key, name, _fname in list_custom_macros():
        items.append((key, name, custom_badge(name), "Raid" if custom_macro_type(key) == "raid" else None))
    return items


# ----- the pseudo-script: parsing -----
class MacroSyntaxError(Exception):
    pass


def resolve_macro_key(word):
    """A key word of a script -> what pydirectinput presses (None = unknown key).
    ability1..ability5 / dash / strafe / strafe_d / back / grab are YOUR keybinds from Settings, so a
    shared macro uses the keys of whoever runs it."""
    n = word.strip().lower()
    # Ability 1 and Escape grab are the same in-game slot in this macro.
    # Keep one configurable keybind to avoid a duplicate-key conflict in Settings.
    if n == "ability1":
        return settings["keybinds"].get("grab")
    if n in GAME_BINDS:
        return settings["keybinds"].get(n)
    key = to_game_key(n)
    if key is None and "_" in n:
        key = to_game_key(n.replace("_", " "))
    return key


def normalize_image_name(word):
    """What a script wrote after find / imgclick -> the file name in asset_override ('retry' and
    'retry.png' both give 'retry.png'). None when it can't be a picture there (folders, odd names)."""
    w = (word or "").strip()
    if (not w or w.startswith(".") or "/" in w or "\\" in w
            or not re.fullmatch(r"[\w\-.]+", w, re.UNICODE)):
        return None
    if not w.lower().endswith(MACRO_IMG_EXTS):
        w += ".png"
    return w


def safe_image_name(name):
    """A name typed in a dialog -> a file name a script can use (no spaces / folders)."""
    base = os.path.basename((name or "").replace("\\", "/"))
    stem, ext = os.path.splitext(base)
    stem = re.sub(r"[^\w\-]+", "_", stem, flags=re.UNICODE).strip("_")[:50]
    if not stem:
        return None
    ext = ext.lower()
    return stem + (ext if ext in MACRO_IMG_EXTS else ".png")


def image_exists(name):
    """Is there a picture of that name - the user's own (asset_override) or a built-in one?"""
    return bool(override_path(name) or os.path.isfile(asset_path(name)))


def _parse_condition(words):
    """The words after 'if' -> a condition tree:
    ('find', picture) | ('not', cond) | ('and', a, b) | ('or', a, b)   (and binds tighter than or)"""
    usage = "if find IMAGE.png   (also: not find ..., and, or)"
    pos = [0]

    def peek():
        return words[pos[0]].lower() if pos[0] < len(words) else None

    def take():
        pos[0] += 1
        return words[pos[0] - 1]

    def atom():
        w = peek()
        if w is None:
            raise MacroSyntaxError(f"the condition is not finished - use: {usage}")
        if w == "not":
            take()
            return ("not", atom())
        if w == "find":
            take()
            if peek() is None:
                raise MacroSyntaxError("'find' needs a picture, like: find retry.png")
            raw = take()
            img = normalize_image_name(raw)
            if img is None:
                raise MacroSyntaxError(f"'{raw}' is not a picture file name (use a name like "
                                       "retry.png - no spaces, no folders)")
            return ("find", img)
        raise MacroSyntaxError(f"unknown condition '{words[pos[0]]}' - use: {usage}")

    def conj():
        node = atom()
        while peek() == "and":
            take()
            node = ("and", node, atom())
        return node

    def disj():
        node = conj()
        while peek() == "or":
            take()
            node = ("or", node, conj())
        return node

    node = disj()
    if pos[0] < len(words):
        raise MacroSyntaxError(f"unexpected '{words[pos[0]]}' in the condition - use: {usage}")
    return node


def macro_node_images(nodes):
    """Every picture name a parsed script looks for (find / imgclick), sorted."""
    out = set()

    def conds(c):
        if c is None:
            return
        if c[0] == "find":
            out.add(c[1])
        elif c[0] == "not":
            conds(c[1])
        else:
            conds(c[1])
            conds(c[2])

    def walk(ns):
        for n in ns:
            if n[0] in ("imgclick", "waitimage"):
                out.add(n[1])
            elif n[0] == "if":
                conds(n[1])
                walk(n[2])
                walk(n[3])
            elif n[0] == "repeat":
                walk(n[2])
    walk(nodes)
    return sorted(out, key=str.lower)


def macro_image_usage():
    """{picture name: [names of the macros that use it]} over every .tbmacro in Custom-Macros. Anyone
    who gets a macro sees its pictures listed in Fix image detection > Macros (their own copy of
    each picture goes in asset_override, with the same name)."""
    used = {}
    for key, name, _fname in list_custom_macros():
        try:
            with open(custom_path(key), "r", encoding="utf-8-sig") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            continue
        for raw in text.splitlines():
            words = _strip_macro_comment(raw).split()
            if not words:
                continue
            found = []
            if words[0].lower() == "imgclick" and len(words) > 1:
                found.append(words[1])
            found += [words[i + 1] for i, w in enumerate(words[:-1]) if w.lower() == "find"]
            for w in found:
                img = normalize_image_name(w)
                if img and name not in used.setdefault(img, []):
                    used[img].append(name)
    return used


def macro_picture_list():
    """[(file name, [macros that use it])] for the Macros tab of Fix image detection: every picture
    a macro looks for, plus every picture the user dropped into asset_override that isn't one of
    the macro's own (those are on the UI / Loot tabs)."""
    builtin = {f for _label, f in ASSET_LIST}
    used = macro_image_usage()
    names = set(used)
    try:
        for f in os.listdir(override_dir()):
            if f.lower().endswith(MACRO_IMG_EXTS) and os.path.isfile(os.path.join(override_dir(), f)):
                names.add(f)
    except OSError:
        pass
    names -= builtin
    return [(n, used.get(n, [])) for n in sorted(names, key=str.lower)]


# ---------------- built-in command editor (opt-in, beta) ----------------
# Original native routines remain the default. Saving an edited template creates
# a per-family override. Resetting deletes that override and restores the routine.
BUILTIN_NATIVE_ALLOWED = {
    "Shiki": {"prepare", "dash_spam", "strafe", "shiki_ability4", "shift"},
    "Universal": {"prepare", "dash_spam", "strafe", "look_down", "shift"},
    OUTSKIRTS_FRITZ_KEY: {"prepare", "dash_spam", "strafe", "look_down", "shift"},
    "Blood Awakening": {"prepare", "dash_spam", "blood_strafe", "shift"},
    "Female Raid": {"female_raid"},
    ATTACK_FRITZ_KEY: {"attack_raid_init", "attack_camera_down", "attack_shift_and_colossal"},
    ATTACK_BLOOD_KEY: {"attack_raid_init", "attack_shift_and_colossal"},
}
BUILTIN_NATIVE_REQUIRED = {
    "Shiki": "shift", "Universal": "shift", OUTSKIRTS_FRITZ_KEY: "shift",
    "Blood Awakening": "shift", "Female Raid": "female_raid",
    ATTACK_FRITZ_KEY: "attack_shift_and_colossal", ATTACK_BLOOD_KEY: "attack_shift_and_colossal",
}
BUILTIN_NATIVE_ALL = set().union(*BUILTIN_NATIVE_ALLOWED.values())
_builtin_editor_thread = threading.local()


def builtin_commands_dir():
    return os.path.join(data_dir(), "BuiltIn-Commands")


def builtin_commands_path(family):
    if family not in FAMILIES:
        raise ValueError("Not a built-in macro")
    safe_name = re.sub(r"[^a-z0-9]+", "_", family.lower()).strip("_")
    return os.path.join(builtin_commands_dir(), safe_name + ".tbmacro")


def default_builtin_commands(family):
    """Editable representation of the normal actions with stateful work in native blocks.

    Saving this template opts in to custom ordering. The native routines are never
    replaced unless a valid override is present; raid loops remain image-driven.
    """
    prefix = "# Built-in command override (Beta): " + FAMILY_LABELS[family] + "\n"
    prefix += "# No override file = the exact original Python routine.\n"
    prefix += "# Native = original game-state-aware action; Edit Configs tunes its internal timing.\n"
    prefix += "# Press / wait / spam / dash commands can be changed or reordered.\n"
    if family in ("Shiki", "Universal", "Blood Awakening", OUTSKIRTS_FRITZ_KEY):
        prefix += "# Saving these commands overrides the normal opening on NEXT Start.\n"
        body = ["native prepare", "native dash_spam"]
        if family == "Blood Awakening":
            body += ["native shift"]
        else:
            body += ["native strafe", "press ability3"]
            if family == "Shiki":
                body += ["native shiki_ability4"]
            else:
                body += ["native look_down"]
                if family == OUTSKIRTS_FRITZ_KEY:
                    body += ["wait " + format(float(tv(family, "skill3_settle")), "g"),
                             "press ability1",
                             "wait " + format(float(tv(family, "before_ability4")), "g")]
                body += ["spam ability4 " + format(float(tv(family, "ability4_time")), "g")
                         + " " + format(float(tv(family, "ability4_interval")), "g")]
            body += ["wait " + format(float(tv(family, "after_ability")), "g"), "native shift"]
    elif family == ATTACK_FRITZ_KEY:
        prefix += "# Opening steps are editable; post-Shift combat and chests stay native.\n"
        d = lambda key: format(float(tv(family, key)), "g")
        body = ["native attack_raid_init", "dash right 2 " + d("right_dash_cooldown"),
                "press ability1", "native attack_camera_down", "dash back", "press ability3",
                "wait " + d("skill3_animation"), "dash left", "wait " + d("after_left_dash"),
                "press ability2", "wait " + d("after_skill2"), "dash right",
                "wait " + d("after_right_dash"), "dash left", "wait " + d("after_last_left_dash"),
                "wait " + d("before_skill4"), "press ability4", "wait " + d("after_skill4"),
                "press ability1", "native attack_shift_and_colossal"]
    elif family == ATTACK_BLOOD_KEY:
        prefix += "# Verified opening and Meteoric Rain gate are native; timing is editable in Edit configs.\n"
        body = ["native attack_raid_init", "native attack_shift_and_colossal"]
    else:
        # Female Raid stays native: animation-driven transitions can't safely be
        # flattened into a blind sequence of keyboard presses.
        prefix += "# Female Raid combat, cutscenes and chests stay native for safety.\n"
        prefix += "# You may add regular commands above the REQUIRED native line.\n"
        body = ["native female_raid"]
    return prefix + "\n".join(body) + "\n"


def _builtin_native_nodes(nodes):
    for node in nodes:
        if node[0] == "native":
            yield node[1]
        elif node[0] == "repeat":
            yield from _builtin_native_nodes(node[2])
        elif node[0] == "if":
            yield from _builtin_native_nodes(node[2])
            yield from _builtin_native_nodes(node[3])


def validate_builtin_commands(family, source):
    if family not in FAMILIES:
        return [(0, "Choose a built-in macro")]
    if len(source.encode("utf-8")) > 64000:
        return [(0, "Script must be smaller than 64 KB")]
    _, nodes, errors = parse_macro(source, allow_native=True)
    if family == ATTACK_BLOOD_KEY and [tuple(n[:2]) for n in nodes] != [("native", "attack_raid_init"), ("native", "attack_shift_and_colossal")]:
        errors.append((0, "Attack Blood opening is native to enforce Meteoric Rain cooldown before Shift; use Edit configs."))
    allowed = BUILTIN_NATIVE_ALLOWED[family]
    found = list(_builtin_native_nodes(nodes))
    for n in found:
        if n not in allowed:
            errors.append((0, f"Native action '{n}' is not available for {FAMILY_LABELS[family]}"))
    required = BUILTIN_NATIVE_REQUIRED[family]
    top_level_required = [node for node in nodes if node[0] == "native" and node[1] == required]
    if found.count(required) != 1 or len(top_level_required) != 1:
        errors.append((0, f"Keep exactly one top-level 'native {required}' line for the built-in routine"))
    if family in ("Female Raid", ATTACK_FRITZ_KEY, ATTACK_BLOOD_KEY):
        if not nodes or nodes[-1][0] != "native" or nodes[-1][1] != required:
            errors.append((0, "The required native raid routine must be the LAST command"))
        if family in ATTACK_FAMILIES and (not nodes or nodes[0][:2] != ("native", "attack_raid_init")):
            errors.append((0, "Attack Titan opening must start with 'native attack_raid_init'"))
    return errors


def load_builtin_commands(family):
    path = builtin_commands_path(family)
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            source = fh.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        log(f"Cannot read built-in command override for {family}: {e}; original preserved")
        return None
    if family == ATTACK_BLOOD_KEY:
        commands = [line.strip() for line in source.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        if commands == ["native attack_raid_init", "press ability2", "dash forward", "native attack_shift_and_colossal"]:
            return default_builtin_commands(family)
    errors = validate_builtin_commands(family, source)
    if errors:
        log(f"Invalid built-in commands for {family}: {errors[0][1]}; original preserved")
        return None
    return source


def _run_builtin_native(name):
    family = getattr(_builtin_editor_thread, "family", None)
    if family not in BUILTIN_NATIVE_ALLOWED or name not in BUILTIN_NATIVE_ALLOWED[family]:
        raise RuntimeError("Native actions work only inside their own built-in macro override")
    if name == "prepare":
        if tv("Movement", "look_up"):
            show("Looking up", "Original camera up")
            look_up(lambda: tick(scan_retry=False), tv("Movement", "look_up_time"),
                    tv("Movement", "look_up_pixels"))
        set_step(0)
        if tv(family, "skip_ability2"):
            log("Ability 2 skipped")
        else:
            show("Ability 2", "Built-in opening")
            tap(KEY_ABILITY_1ST)
            wait(tv("Movement", "after_ability2"))
    elif name == "dash_spam":
        set_step(1)
        spam_recorded_dash(KEY_DASH, tv("Movement", "dash_time"))
    elif name == "strafe":
        set_step(2)
        double_tap(KEY_STRAFE)
        wait(tv(family, "after_strafe"), scan=False)
    elif name == "blood_strafe":
        set_step(2)
        left_time = float(tv(family, "strafe_left_time"))
        deadline = time.monotonic() + left_time
        gap = tv(family, "strafe_gap")
        while time.monotonic() < deadline:
            double_tap(KEY_STRAFE)
            wait(min(random.uniform(*gap), max(0, deadline - time.monotonic())), scan=False)
    elif name == "look_down":
        set_step(4)
        look_down(lambda: tick(scan_retry=False),
                  tv(family, "look_time"), tv(family, "look_pixels"), settle=0)
    elif name == "shiki_ability4":
        set_step(4)
        icon_seen = buy_time_until_ability4_ready()
        set_step(5)
        if icon_seen:
            spam_key_for(KEY_ABILITY_3RD, tv("Shiki", "ability4_time"),
                         tv("Shiki", "ability4_interval"), "ability 4")
        else:
            tap(KEY_ABILITY_3RD)
    elif name == "shift":
        shift_sequence(family)
    elif name == "female_raid":
        raid_routine()
    elif name == "attack_raid_init":
        _attack_skip.update(next_scan=0.0, last_press=-100., last_seen=-100., streak=0, busy=False)
        _raid.update(step=-1, title=FAMILY_LABELS[family], detail="Editable opening")
        show(FAMILY_LABELS[family], "Editable Attack Titan Raid opening")
        log(f"{FAMILY_LABELS[family]}: executing saved opening commands")
    elif name == "attack_camera_down":
        show("Looking down", "CTRL -> mouse down -> CTRL")
        look_down(lambda: tick(scan_retry=False),
                  seconds=tv(family, "camera_down_time"),
                  pixels=tv(family, "camera_down_pixels"), settle=0.15)
    elif name == "attack_shift_and_colossal":
        if family == ATTACK_BLOOD_KEY:
            return attack_titan_blood_routine()
        if family == "Female Raid":
            raid_phase(3, "Colossal Shift", "Skill 5 until Colossal HUD confirms form")
            detector = ColossalHUD(_raid_templates, tv(family, "heatwave_threshold"))
            if family == "Female Raid" and female_buff_enabled():
                female_buff_before_shift()
                first_frame = blood_shift_until_confirmed(detector, _female_buff_hud)
            else:
                first_frame = blood_shift_until_confirmed(detector)
            raid_phase(3, "Colossal Titan", "Heatwave > Skill 3 > Seismic Shock" if family == "Female Raid" else "Heatwave + independent Skills 5, 3, 1")
            blood_colossal_priority(detector, first_frame)
        else:
            raid_phase(3, "Colossal Shift", "Skill 5 until Heatwave confirms Colossal")
            attack_titan_shift_until_confirmed()
            raid_phase(3, "Colossal Titan", "Heatwave and independent Skills 5, 3, 1")
            attack_titan_colossal()


def run_builtin_commands(family, source):
    errors = validate_builtin_commands(family, source)
    if errors:
        raise RuntimeError(f"Invalid built-in commands for {family}: {errors[0][1]}")
    _, program, _ = parse_macro(source, allow_native=True)
    _builtin_editor_thread.family = family
    try:
        log(f"Built-in command override enabled: {FAMILY_LABELS[family]}")
        try:
            run_macro_nodes(program)
        except AttackTitanChestFound:
            if family == "Female Raid":
                female_chests()
            elif family in ATTACK_FAMILIES:
                attack_titan_chests()
            else:
                raise
        show("Waiting for retry", "Built-in commands finished")
        while True:
            wait(0.1)
    finally:
        _builtin_editor_thread.family = None
        for key in list(_custom_held):
            try:
                pydirectinput.keyUp(key)
            except Exception:
                pass
        _custom_held.clear()


def _macro_num(word, what, lo=0.0, hi=MACRO_MAX_SECONDS):
    try:
        v = float(word)
    except ValueError:
        raise MacroSyntaxError(f"'{word}' is not a number ({what})")
    if not (lo <= v <= hi):
        raise MacroSyntaxError(f"{what} must be between {lo:g} and {hi:g}")
    return v


def _macro_int(word, what, lo=-20000, hi=20000):
    try:
        v = int(word)
    except ValueError:
        raise MacroSyntaxError(f"'{word}' is not a whole number ({what})")
    if not (lo <= v <= hi):
        raise MacroSyntaxError(f"{what} must be between {lo} and {hi}")
    return v


def _macro_key(word):
    key = resolve_macro_key(word)
    if not key:
        raise MacroSyntaxError(f"unknown key '{word}'")
    return key


STRAFE_WORDS = {"left": "strafe", "l": "strafe", "right": "strafe_d", "r": "strafe_d",
                "back": "back", "backward": "back", "b": "back"}
DASH_DIRECTION_BINDS = {"forward": "dash", "straight": "dash", "front": "dash", "f": "dash",
                        "left": "strafe", "l": "strafe", "right": "strafe_d", "r": "strafe_d",
                        "back": "back", "backward": "back", "b": "back"}


def _strafe_key(word):
    """'left' / 'right' -> your Strafe A / Strafe D keybind. Anything else is read as a key (a, d ...)."""
    bind = STRAFE_WORDS.get(word.strip().lower())
    return resolve_macro_key(bind) if bind else resolve_macro_key(word)


def _macro_args(cmd, args, lo, hi, usage):
    if not (lo <= len(args) <= hi):
        raise MacroSyntaxError(f"'{cmd}' needs: {usage}")


def _strip_macro_comment(s):
    s = s.strip()
    if s.startswith("#") or s.startswith("//"):
        return ""
    return re.split(r"\s+(?:#|//)", s, maxsplit=1)[0].strip()


def _parse_macro_command(cmd, args, line, allow_native=False):
    """One line -> a node tuple (op, ...)."""
    if cmd == "native":
        if not allow_native:
            raise MacroSyntaxError("native is reserved for Edit Macro Commands on built-in modes")
        _macro_args(cmd, args, 1, 1, "native ACTION")
        if args[0].lower() not in BUILTIN_NATIVE_ALL:
            raise MacroSyntaxError("unknown built-in native action; see Edit Macro Commands")
        return ("native", args[0].lower())
    if cmd in ("press", "tap"):
        _macro_args(cmd, args, 1, 1, "press KEY")
        return ("press", _macro_key(args[0]))
    if cmd in ("doubletap", "dtap"):
        _macro_args(cmd, args, 1, 1, "doubletap KEY")
        return ("doubletap", _macro_key(args[0]))
    if cmd == "down":
        _macro_args(cmd, args, 1, 1, "down KEY")
        return ("down", _macro_key(args[0]))
    if cmd == "up":
        _macro_args(cmd, args, 1, 1, "up KEY")
        return ("up", _macro_key(args[0]))
    if cmd == "hold":
        _macro_args(cmd, args, 2, 2, "hold KEY SECONDS")
        return ("hold", _macro_key(args[0]), _macro_num(args[1], "seconds"))
    if cmd in ("wait", "sleep"):
        _macro_args(cmd, args, 1, 1, "wait SECONDS   (or a random one: wait 0.5-1.2)")
        word = args[0]
        if "-" in word[1:]:
            a, b = word.split("-", 1)
            lo, hi = _macro_num(a, "seconds"), _macro_num(b, "seconds")
            if hi < lo:
                raise MacroSyntaxError("in 'wait A-B' the second number must not be smaller")
            return ("wait", lo, hi)
        v = _macro_num(word, "seconds")
        return ("wait", v, v)
    if cmd == "strafe":
        usage = "strafe left|right|back|KEY [SECONDS] [GAP]   (no SECONDS = one dash)"
        _macro_args(cmd, args, 1, 3, usage)
        key = _strafe_key(args[0])
        if not key:
            raise MacroSyntaxError(f"'{args[0]}' is not a dash direction - use left, right, back or a key like a / d / s")
        secs = _macro_num(args[1], "seconds") if len(args) >= 2 else 0.0
        gap = _macro_num(args[2], "gap", 0.0, 60) if len(args) == 3 else None
        return ("strafe", key, secs, gap, args[0].lower())
    if cmd in ("dash", "backdash", "dashback"):
        # dash [DIRECTION] [COUNT] [COOLDOWN] — a single dash means two taps of the direction key.
        # e.g. dash right 2 1.0 = D-D, wait 1 second, D-D. No Space key is sent.
        remaining = list(args)
        direction = "back" if cmd in ("backdash", "dashback") else "forward"
        if cmd == "dash" and remaining and remaining[0].lower() in DASH_DIRECTION_BINDS:
            direction = remaining.pop(0).lower()
        _macro_args(cmd, remaining, 0, 2, "dash [forward|left|right|back] [COUNT] [COOLDOWN]")
        count = _macro_int(remaining[0], "dash count", 1, 50) if remaining else 1
        cooldown = _macro_num(remaining[1], "dash cooldown", 0.0, 60.0) if len(remaining) > 1 else 1.0
        bind = DASH_DIRECTION_BINDS[direction]
        key = _macro_key(bind)
        return ("directional_dash", key, count, cooldown, direction)
    if cmd == "spam":
        _macro_args(cmd, args, 2, 3, "spam KEY SECONDS [GAP]")
        gap = _macro_num(args[2], "gap", 0.02, 60) if len(args) == 3 else 0.1
        return ("spam", _macro_key(args[0]), _macro_num(args[1], "seconds"), gap, args[0].lower())
    if cmd == "click":
        button = "left"
        rest = list(args)
        if rest and rest[-1].lower() in ("left", "right"):
            button = rest.pop().lower()
        if len(rest) not in (0, 2):
            raise MacroSyntaxError("'click' needs: click   or   click X Y   (+ left / right)")
        if rest:
            return ("click", _macro_int(rest[0], "X", 0), _macro_int(rest[1], "Y", 0), button)
        return ("click", None, None, button)
    if cmd == "move":
        _macro_args(cmd, args, 2, 2, "move X Y")
        return ("move", _macro_int(args[0], "X", 0), _macro_int(args[1], "Y", 0))
    if cmd == "moverel":
        _macro_args(cmd, args, 2, 2, "moverel DX DY")
        return ("moverel", _macro_int(args[0], "DX"), _macro_int(args[1], "DY"))
    if cmd == "imgclick":
        usage = "imgclick IMAGE.png [SECONDS] [right]   (SECONDS = keep looking for it that long)"
        rest = list(args)
        button = "left"
        if rest and rest[-1].lower() in ("left", "right"):
            button = rest.pop().lower()
        if not 1 <= len(rest) <= 2:
            raise MacroSyntaxError(f"'imgclick' needs: {usage}")
        img = normalize_image_name(rest[0])
        if img is None:
            raise MacroSyntaxError(f"'{rest[0]}' is not a picture file name (use a name like "
                                   "retry.png - no spaces, no folders)")
        secs = _macro_num(rest[1], "seconds") if len(rest) == 2 else 0.0
        return ("imgclick", img, secs, button)
    if cmd == "waitimage":
        _macro_args(cmd,args,2,2,"waitimage IMAGE.png TIMEOUT")
        name=normalize_image_name(args[0])
        if name is None:raise MacroSyntaxError('Invalid image filename')
        return ('waitimage',name,_macro_num(args[1],'timeout',.1,300))
    if cmd in ('confirmshift','skipcutscene','waitcooldown'):
        _macro_args(cmd,args,2 if cmd=='waitcooldown' else 1,2 if cmd=='waitcooldown' else 1,
                    'waitcooldown SLOT TIMEOUT' if cmd=='waitcooldown' else cmd+' TIMEOUT')
        timeout=_macro_num(args[-1],'timeout',.1,300)
        return ('native_wait',cmd,_macro_int(args[0],'slot',1,5) if cmd=='waitcooldown' else 0,timeout)
    if cmd == 'openfreechest':
        _macro_args(cmd,args,0,0,'openfreechest()')
        return ('native_freechest',)
    if cmd in MACRO_FUNCS:
        _macro_args(cmd, args, 0, 0, f"{cmd}()")
        return (cmd,)
    if cmd == "find":
        raise MacroSyntaxError("'find' only works inside a condition, like:  if find retry.png")
    if cmd in ("log", "status"):
        text = line.split(None, 1)[1] if len(args) else ""
        return (cmd, text)
    raise MacroSyntaxError(f"unknown command '{cmd}'")


def parse_macro(text, allow_native=False):
    """Pseudo-script text -> (meta dict, program, errors).
    program = list of nodes. A repeat node is ("repeat", count or None, [nodes], line); an if node is
    ("if", condition, [nodes when true], [nodes when false], line).
    errors = [(line number, message)] - empty when the script is fine.
    Indentation is optional: only the words on a line matter, never the spaces before them."""
    meta, errors = {}, []
    root = []
    stack = [(root, 0, "root", None)]   # (list the next node goes into, line that opened it, kind, node)
    for no, raw in enumerate(text.splitlines(), 1):
        line = _strip_macro_comment(raw)
        if not line:
            continue
        m = MACRO_HEADER_RE.match(line)
        if m:
            field, value = m.group(1).lower(), m.group(2).strip()
            if field == "type":
                kind = normalize_macro_type(value)
                if kind is None:
                    errors.append((no, f"unknown type '{value}' - use: " + ", ".join(MACRO_TYPES)))
                else:
                    value = kind
            meta[field] = value
            continue
        parts = line.split()
        call = MACRO_CALL_RE.match(line)            # retry()  /  addwin ( )
        if call:
            cmd, args = call.group(1).lower(), []
        else:
            cmd, args = parts[0].lower(), parts[1:]
        try:
            if cmd == "repeat":
                _macro_args(cmd, args, 0, 1, "repeat [TIMES]  ...  end")
                times = _macro_int(args[0], "times", 1, 100000) if args else None
                if len(stack) > MACRO_MAX_DEPTH:
                    raise MacroSyntaxError(f"blocks are nested more than {MACRO_MAX_DEPTH} deep")
                node = ("repeat", times, [], no)
                stack[-1][0].append(node)
                stack.append((node[2], no, "repeat", node))
            elif cmd == "if":
                err = None
                try:
                    cond = _parse_condition(args)
                except MacroSyntaxError as e:
                    cond, err = None, e         # still opens a block, so its 'end' isn't a second error
                if len(stack) > MACRO_MAX_DEPTH and err is None:
                    err = MacroSyntaxError(f"blocks are nested more than {MACRO_MAX_DEPTH} deep")
                node = ("if", cond, [], [], no)
                stack[-1][0].append(node)
                stack.append((node[2], no, "if", node))
                if err is not None:
                    raise err
            elif cmd == "else":
                _macro_args(cmd, args, 0, 0, "else   (on its own line)")
                if stack[-1][2] == "else":
                    raise MacroSyntaxError("this 'if' already has an 'else'")
                if stack[-1][2] != "if":
                    raise MacroSyntaxError("'else' without an 'if' above it")
                _body, opened, _kind, node = stack[-1]
                stack[-1] = (node[3], opened, "else", node)
            elif cmd == "end":
                _macro_args(cmd, args, 0, 0, "end   (on its own line)")
                if len(stack) == 1:
                    raise MacroSyntaxError("'end' without an 'if' or 'repeat' above it")
                stack.pop()
            else:
                stack[-1][0].append(_parse_macro_command(cmd, args, line, allow_native=allow_native) + (no,))
        except MacroSyntaxError as e:
            errors.append((no, str(e)))
    for _body, opened, kind, _node in stack[1:]:
        errors.append((opened, f"'{'if' if kind == 'else' else kind}' is never closed with 'end'"))
    profile=meta.get('native_profile','legacy')
    if profile not in ('legacy','mission','female','attack'):
        errors.append((1,'Invalid native_profile (legacy, mission, female, attack)'))
    elif profile!='legacy' and (meta.get('type',DEFAULT_MACRO_TYPE)=='raid') != (profile in ('female','attack')):
        errors.append((1,'Native profile must agree with macro type'))
    if meta.get('native_skip','off') not in ('on','off'):
        errors.append((1,'native_skip must be on or off'))
    if 'recording' in meta and meta.get('native_skip','off')=='on':
        errors.append((1,'Original/Hybrid .rec cannot inject Auto Skip'))
    if "recording" in meta:
        rescue = meta.get('recording_rescue', 'off').strip().lower()
        if rescue not in ('off', 'attack_shift'):
            errors.append((1, 'recording_rescue must be off or attack_shift'))
        elif rescue != 'off':
            if meta.get('recording_start', 'result') == 'manual':
                errors.append((1, 'Shift rescue is unavailable for Manual playback'))
            elif meta.get('native_profile') != 'attack':
                errors.append((1, 'Shift rescue currently requires Native profile: attack'))
            elif meta.get('type', DEFAULT_MACRO_TYPE) != 'raid':
                errors.append((1, 'Shift rescue is for raid recordings only'))
        try:
            recording.metadata(meta, root)
            if meta.get("recording_chest", "off") not in ("off", "finish", "free"):
                raise recording.RecordingError("Invalid chest mode")
        except recording.RecordingError as exc:
            errors.append((1, str(exc)))
    return meta, root, sorted(errors)


def count_macro_nodes(nodes):
    total = 0
    for n in nodes:
        total += 1
        if n[0] == "repeat":
            total += count_macro_nodes(n[2])
        elif n[0] == "if":
            total += count_macro_nodes(n[2]) + count_macro_nodes(n[3])
    return total


# ----- the pseudo-script: running (inside the macro thread, so stop / pause / retry just work) -----
def _macro_mouse_rel(dx, dy):
    if _background_unfocused():
        return _background_backend.move_relative(dx, dy)
    if IS_WIN:
        _guard_standard_input('move')
        ctypes.windll.user32.mouse_event(0x0001, int(dx), int(dy), 0, 0)   # MOUSEEVENTF_MOVE
    else:
        pydirectinput.moveRel(int(dx), int(dy), _pause=False)


def _macro_click(x, y, button):
    from thebums_input import positioned_click
    return positioned_click(pydirectinput, x, y, button=button,
                            sleep=lambda seconds: wait(seconds, scan=False))


_macro_img_cache = {}      # picture name -> (stamp, template or None)
_macro_img_warned = set()  # pictures already reported as missing (one log line each)


def _macro_image(name):
    """The picture a script looks for: the user's own copy in asset_override wins, else a built-in
    one of that name in the image folder. Their picture is scaled to 1080p size like every other
    (see load_template). Returns None - and says so once in the log - when there is none."""
    mine = override_path(name)
    try:
        stamp = ("mine", os.path.getmtime(mine)) if mine else ("built", os.path.isfile(asset_path(name)))
    except OSError:
        stamp = ("mine", 0)
    stamp += (round(_scale, 3),)
    hit = _macro_img_cache.get(name)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        tpl = load_template(name)
    except FileNotFoundError:
        tpl = None
    _macro_img_cache[name] = (stamp, tpl)
    if tpl is None and name not in _macro_img_warned:
        _macro_img_warned.add(name)
        log(f"Macro picture '{name}' not found - add it in Settings > Detection > Fix image detection > Macros "
            "(until then 'find' says not seen)")
    return tpl


def _macro_find(name, screen):
    """Match (cx, cy, score, w, h) of the picture on that screenshot, or None."""
    tpl = _macro_image(name)
    if tpl is None:
        return None
    return find_template(screen, tpl, CUSTOM_IMG_THRESHOLD)


def _macro_eval(cond, shot):
    """True / False for a condition tree. `shot` = [screenshot or None]: taken the first time a
    'find' needs it, so 'a and b' / 'a or b' look at one and the same picture of the screen."""
    kind = cond[0]
    if kind == "find":
        if shot[0] is None:
            shot[0] = grab_screen()
        return _macro_find(cond[1], shot[0]) is not None
    if kind == "not":
        return not _macro_eval(cond[1], shot)
    if kind == "and":
        return _macro_eval(cond[1], shot) and _macro_eval(cond[2], shot)
    return _macro_eval(cond[1], shot) or _macro_eval(cond[2], shot)


def _macro_imgclick(name, seconds, button):
    """Find the picture on screen and click its middle. With seconds > 0 keep looking that long
    (stop / pause / the retry button keep working meanwhile); not found = skipped, the macro goes on."""
    end = time.time() + seconds
    while True:
        tick()
        hit = _macro_find(name, grab_screen())
        if hit:
            cx, cy, _score, tw, th = hit
            jit = max(1, int(min(tw, th) * _scale)) // 6
            x, y = frame_to_screen(cx, cy)
            x += random.randint(-jit, jit)
            y += random.randint(-jit, jit)
            detail(f"Clicking {name}")
            _macro_click(x, y, button)
            return True
        left = end - time.time()
        if left <= 0:
            if seconds > 0:
                log(f"imgclick: {name} not seen after {seconds:g}s - skipped")
            else:
                detail(f"{name} not on screen - skipped")
            return False
        detail(f"Looking for {name}... {left:.0f}s")
        wait(min(0.15, left))


def _macro_strafe(key, seconds, gap, label):
    """One strafe = the key double-tapped (like a-a). With SECONDS: strafe again and again that long,
    with the same random pause between strafes as the built-in configs (or your own GAP)."""
    double_tap(key)
    if seconds <= 0:
        return
    end = time.time() + seconds
    while True:
        left = end - time.time()
        if left <= 0:
            return
        detail(f"Strafing {label}... {left:.0f}s left")
        pause = gap if gap is not None else random.uniform(*tv("Shiki", "strafe_gap"))
        wait(min(pause, left))
        if end - time.time() <= 0:
            return
        double_tap(key)


def macro_retry():
    """retry(): do what every config does at the end of a mission - wait for the retry button. When
    it shows up the normal retry handling takes over (result + loot, click, hands off, next
    mission), so the lines below a retry() never run."""
    set_step(1)
    show("Waiting for retry", "retry() - waiting for the retry button")
    log("Macro: retry() - waiting for the retry button")
    while True:
        wait(0.1)


def macro_trackloot():
    """trackloot(): look for the loot pictures on screen now and add what is seen to the loot
    counters. The retry handling then doesn't count the same loot a second time."""
    if not any(_loot_templates.values()):
        log("trackloot(): no loot pictures loaded - nothing to look for (Settings > Detection > Fix image detection)")
        return
    show("Tracking loot", "Looking for the loot pictures")
    found = {}
    for quality, scan_time in (("normal", None), ("low", LOW_LOOT_SCAN_TIME)):
        if not _loot_templates.get(quality):
            continue
        got, _result = scan_end_screen(quality, want_loot=True, want_result=False,
                                       scan_time=scan_time)
        found.update(got)
        if found:
            break
    record_loot(found)
    if found:
        state["macro_loot"] = {**(state.get("macro_loot") or {}), **found}


def macro_openchest():
    """openchest(): the raid's chest part. Waits for the finish button, then opens chest 1 (and chest
    2 when it is on) and clicks finish - the spots and click times are the Female Raid ones
    (Settings > Macros > Chest locations / Edit configs)."""
    if not _raid_templates.get("finish"):
        log("openchest(): finish_button.png not found - add it in Settings > Macros > "
            "Fix image detection")
        return
    log("openchest(): waiting for the finish button")
    previous = state.get('raid_chest_active', False)
    state['raid_chest_active'] = True
    try:
        hit = chest_wait_panel(lambda frame: raid_find('finish', frame), CHEST_FINISH_TIMEOUT)
        if hit is None:
            chest_recovery_failed('custom_chest_panel_timeout')
        raid_finish(hit, phase=False)
    finally:
        state['raid_chest_active'] = previous


def macro_add_result(kind):
    """addwin() / addlose(): one more Completed / Failed (the raid's for a raid macro). The
    retry handling then doesn't read the result a second time. Raid scripts defer to the visual result."""
    if raid_counting():
        log("Raid result: script addwin/addlose deferred to verified visual heading")
        return
    state["macro_result"] = kind
    counters()[1][kind] += 1
    log(f"Result: {kind.capitalize()} (added by the macro)")
    push_stats()


def macro_add_count(raid):
    """addmission() / addraid(): one more in the Missions / Raids counter."""
    (raid_stats if raid else stats)["missions"] += 1
    log(f"{'Raid' if raid else 'Mission'} added by the macro")
    push_stats()


def run_macro_nodes(nodes):
    for node in nodes:
        # Edited Attack Titan openings retain the original finish/chest state guard.
        script_family = getattr(_builtin_editor_thread, "family", None)
        if script_family in COLOSSAL_RAIDS:
            tick()
            check_colossal_chest()
        elif state.get("mission_t0") is not None:
            tick()  # custom scripts also check their Mission Settings deadline between commands
        op = node[0]
        if op == "native":
            _run_builtin_native(node[1])
        elif op == "press":
            tap(node[1])
        elif op == "doubletap":
            double_tap(node[1])
        elif op == "down":
            pydirectinput.keyDown(node[1])
            _custom_held.add(node[1])
        elif op == "up":
            pydirectinput.keyUp(node[1])
            _custom_held.discard(node[1])
        elif op == "hold":
            pydirectinput.keyDown(node[1])
            try:
                wait(node[2])
            finally:
                pydirectinput.keyUp(node[1])
        elif op == "wait":
            secs = random.uniform(node[1], node[2]) if node[2] > node[1] else node[1]
            detail(f"Waiting {secs:.1f}s")
            wait(secs)
        elif op == "spam":
            spam_key_for(node[1], node[2], node[3], node[4])
        elif op == "strafe":
            _macro_strafe(node[1], node[2], node[3], node[4])
        elif op == "directional_dash":
            key, count, cooldown, direction = node[1:5]
            for i in range(count):
                tick()
                detail(f"{direction.capitalize()} Dash {i+1}/{count}")
                if getattr(_builtin_editor_thread, "family", None) in ATTACK_FAMILIES:
                    attack_titan_directional_dash(key, f"{direction.capitalize()} Dash {i+1}/{count}")
                else:
                    double_tap(key)           # one dash = two taps of the direction key
                if i + 1 < count:
                    wait(cooldown)             # cooldown between dashes, never between taps
        elif op == "click":
            _macro_click(node[1], node[2], node[3])
        elif op == "imgclick":
            _macro_imgclick(node[1], node[2], node[3])
        elif op == "if":
            tick()                              # stop / pause / retry work even in a tight loop of ifs
            run_macro_nodes(node[2] if _macro_eval(node[1], [None]) else node[3])
        elif op == "waitimage":
            custom_native_wait(lambda f: _macro_find(node[1],f) is not None,node[2],node[1])
        elif op == "native_wait":
            custom_wait_action(node[1],node[2],node[3])
        elif op == "native_freechest":
            if custom_native_meta().get('native_profile')!='female':
                raise RuntimeError('openfreechest requires Female Raid profile')
            custom_native_wait(female_finish_button, CHEST_FINISH_TIMEOUT,'CHESTS')
            recording_finish_chest(True)
        elif op == "retry":
            macro_retry()
        elif op == "trackloot":
            macro_trackloot()
        elif op == "openchest":
            macro_openchest()
        elif op == "addwin":
            macro_add_result("completed")
        elif op == "addlose":
            macro_add_result("failed")
        elif op == "addmission":
            macro_add_count(False)
        elif op == "addraid":
            macro_add_count(True)
        elif op == "move":
            pydirectinput.moveTo(node[1], node[2])
        elif op == "moverel":
            _macro_mouse_rel(node[1], node[2])
        elif op == "log":
            log(node[1])
        elif op == "status":
            show(node[1])
        elif op == "repeat":
            if node[1] is None:             # no number: until the mission ends (the retry button)
                while True:
                    run_macro_nodes(node[2])
                    wait(0.02)              # never a hot loop, even with an empty body
            else:
                for _ in range(node[1]):
                    run_macro_nodes(node[2])


def custom_native_meta():
    if not is_custom(settings['family']):
        return {}
    frozen=state.get('_custom_session_snapshot')
    if frozen and frozen[0]==settings['family']:return frozen[2]
    # Cache per file modification, so editing does not require new process.
    path = custom_path(settings['family'])
    try:
        stat = os.stat(path)
        stamp = (path, stat.st_mtime_ns, stat.st_size)
        if state.get('_custom_meta_stamp') == stamp:
            return state.get('_custom_meta', {})
        with open(path, encoding='utf-8-sig') as fh:
            meta, nodes, errors = parse_macro(fh.read())
        if errors:
            return {}
        state['_custom_meta_stamp'] = stamp
        state['_custom_meta'] = meta
        return meta
    except (OSError, UnicodeError):
        return {}


def custom_effective_family():
    fam=settings['family']
    if fam.startswith('custom:'):
        return {'female':'Female Raid','attack':'Attack Titan Raid','mission':'Universal'}.get(custom_native_meta().get('native_profile'),fam)
    return fam


def custom_profile_ready(frame,profile):
    if profile=='female':return female_human_ready(frame)
    if profile=='attack':return attack_titan_start_icon_visible(frame)
    if profile=='mission':return bool(_start_template and find_quality_template(frame,_start_template,START_THRESHOLD))
    return False


def custom_native_skip(frame=None,force=False,during_reconnect=False):
    meta=custom_native_meta()
    if ('recording' in meta or meta.get('native_profile') not in ('female','attack')
            or (not force and meta.get('native_skip')!='on')):
        return False
    if (state.get('reconnecting') and not during_reconnect) or any(state.get(k) for k in ('retry_processing','rescuing','raid_chest_active','raid_terminal_wait')):
        return False
    now=time.monotonic()
    if now<state.get('custom_skip_next',0.):return False
    state['custom_skip_next']=now+.15
    frame=grab_screen() if frame is None else frame
    strong,weak=raid_skip_observation(frame)
    state['custom_skip_streak']=state.get('custom_skip_streak',0)+1 if strong or weak else 0
    if strong or (weak and state['custom_skip_streak']>=2):
        # A direct key pair avoids recursively calling tick() via tap/wait.
        pydirectinput.keyDown(KEY_RAID_SKIP)
        try:time.sleep(.04)
        finally:pydirectinput.keyUp(KEY_RAID_SKIP)
        state['custom_skip_next']=time.monotonic()+.35
        log('Custom native: verified Skip')
    return bool(strong or weak)


def custom_native_wait(predicate,timeout,label):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        tick(defer_raid_skip=True)
        if predicate(grab_screen()):return
        time.sleep(.06)
    raise RuntimeError('Native action timed out: '+label)


def custom_wait_action(action,slot,timeout):
    if custom_native_meta().get('native_profile') not in ('female','attack'):
        raise RuntimeError('Select a Raid native profile first')
    if action=='skipcutscene':
        # Explicit native action waits until a strong prompt has been pressed
        # and two later frames show that the prompt is gone.
        deadline=time.monotonic()+timeout; seen=False; clear=0
        while time.monotonic()<deadline:
            tick(defer_raid_skip=True);frame=grab_screen();strong,weak=raid_skip_observation(frame)
            if strong:
                seen=True;clear=0;custom_native_skip(frame,force=True)
            elif seen and not weak:
                clear+=1
                if clear>=2:return
            else:clear=0
            time.sleep(.08)
        raise RuntimeError('Native Skip confirmation timed out')
    hud=ColossalHUD(_raid_templates, .84)
    if action=='confirmshift':
        custom_native_wait(lambda f:hud.observe(f)[0],timeout,'Colossal Shift');return
    if slot not in (1,2,3,4,5):raise RuntimeError('Invalid skill slot')
    def cooldown(frame):
        if slot in (1,2) and _female_buff_hud is not None:
            return _female_buff_hud.observe(frame)[slot-1]=='cooldown'
        if slot in (3,4,5):
            ok,heat,seismic,three=hud.observe_skills(frame)
            return bool(ok and {3:three,4:heat,5:seismic}[slot] is False)
        return False
    custom_native_wait(cooldown,timeout,f'Skill {slot} cooldown')


def custom_recording_meta():
    meta = custom_native_meta()
    return meta if 'recording' in meta else None


def recording_result_heading(frame):
    heading = raid_terminal_heading(frame)
    if heading:
        return heading
    supplemental = _supplemental_raid_controls.result_heading(frame,asset_path)
    # Legacy compact heading is terminal evidence only, not Raid win evidence.
    return "unknown" if supplemental and globals().get("_raid_result_detector") is not None else supplemental


def recording_find_retry(frame):
    """Recording-only result-panel search. Do not write persisted Retry scale settings."""
    from thebums_universal_reconnect import modal_present
    bounds=(.49,.61,.74,.88)
    # This compact template is a full, ready Retry button, never a countdown.
    # Explicit user overrides retain priority through the original matcher.
    names=(TEMPLATE_FILE,ALT_RETRY_FILE,'retry_button.png')
    if not any(override_path(n) for n in (*names,*(os.path.join(LOW_FOLDER,n) for n in names))):
        hit=_supplemental_raid_controls.find(frame,'recording_retry',asset_path)
        if hit and _retry_inside_panel(hit,frame):return (hit,'normal') if not modal_present(frame) else None
    sizes=(1.,.95,1.05,.85,1.15,.80,1.20,1.30)
    for templates,offset,threshold in ((_retry_template or {},0,THRESHOLD),
            *((t,dx,ALT_RETRY_THRESHOLD) for t,dx in _alt_retry_templates)):
        for quality,tpl in templates.items():
            hit=locate_raid_fast(frame,{quality:tpl},bounds,threshold,scales=sizes)
            if hit:
                x,y,score,w,h=hit
                candidate=(x+offset*w/tpl.shape[1],y,score,w,h)
                if _retry_inside_panel(candidate,frame):return (candidate,quality) if not modal_present(frame) else None
    # Compatibility backstop: only after a verified result heading, and only
    # in the results panel. Full native thresholds still apply.
    h,w=frame.shape[:2];x,y=int(.40*w),int(.56*h)
    panel=frame[y:int(.94*h),x:int(.79*w)]
    found=_match_retry(panel,RETRY_SCALES)
    if found:
        (cx,cy,score,tw,th),quality,_=found
        candidate=(cx+x,cy+y,score,tw,th)
        if _retry_inside_panel(candidate,frame):return (candidate,quality) if not modal_present(frame) else None
    return None


def recording_guarded_result(frame):
    # A real result is required before expensive Retry searches. The
    # recording owns its start gate; native combat detectors are unchanged.
    if not recording_result_heading(frame):return None
    return recording_find_retry(frame)


def recording_start_retry_click(hit, deadline, strict_guard=None):
    """Only for recordings without Retry; preserve fresh visual/focus gates."""
    from thebums_input import positioned_click, InputRejected
    tick(scan_retry=False)
    if strict_guard:strict_guard()
    if time.monotonic()>=deadline or (not strict_guard and not chest_focus_game()):return False
    x,y=frame_to_screen(*hit[0][:2])
    fresh=recording_guarded_result(grab_screen())
    if not fresh or max(abs(a-b) for a,b in zip(hit[0][:2],fresh[0][:2]))>15:return False
    nx,ny=frame_to_screen(*fresh[0][:2])
    if max(abs(nx-x),abs(ny-y))>5:return False
    def guard():
        if state.get('quit'):raise SystemExit
        if state.get('paused') or time.monotonic()>=deadline:raise InputRejected('paused or deadline reached')
        if strict_guard:strict_guard()
    try:
        positioned_click(pydirectinput.original if strict_guard else pydirectinput,nx,ny,sleep=time.sleep,guard=guard,
            pointer_safe=chest_pointer_safe,geometry_safe=lambda:frame_to_screen(*fresh[0][:2])==(nx,ny))
    except InputRejected:return False
    log('Recording: native Retry dispatched before non-Result recording; awaiting start')
    return True


def recording_check_monitor(size):
    actual=(_monitor['left'],_monitor['top'],_monitor['width'],_monitor['height'])
    if actual!=(0,0,*size):
        raise RuntimeError(f'Recording source {size[0]}x{size[1]} differs from desktop {actual[2]}x{actual[3]} at ({actual[0]},{actual[1]}). Use original resolution/primary monitor or Convert resolution on a copy.')


def recording_foreground_ready():
    try:
        api=_StandardFocusAPI();target=api.resolve()
        return api.recording_focus_state(target)[0] == "focused"
    except BackgroundModeUnavailable:
        return False


_recording_attack_hud_cache = (None, None)


def recording_profile_ready(frame, profile):
    """Recording-only HUD route; supports both Attack layouts without changing built-ins."""
    if profile!='attack':return custom_profile_ready(frame,profile)
    global _recording_attack_hud_cache
    ref,detector=_recording_attack_hud_cache
    if ref is not _attack_start_template or detector is None:
        from thebums_attack_blood import AttackBloodHUD
        stable=BuffHUD({name:load_template('buff_'+name+'.png') for name in ('anchor5','key3','key4')})
        detector=AttackBloodHUD(load_template(ATTACK_BLOOD_START_FILE),stable.templates['anchor5'],
            load_template('attack_blood_meteoric_rain.png'),stable_hud=stable,
            alternate_flash=load_template('attack_blood_flash_new.png'))
        _recording_attack_hud_cache=(_attack_start_template,detector)
    return detector.flash_ready(frame) or custom_profile_ready(frame,'attack')


def recording_wait_manual():
    log('Recording: Manual one-shot; focus Roblox at the exact recording start position. Playback begins after 2 seconds of continuous focus.')
    set_status('waiting');set_step(-1)
    show('Recording start','Manual: focus Roblox; 2 second grace period')
    focused_since=None
    state['recording_input_active']=True
    try:
        while True:
            if state.get('quit') or state.get('paused'):raise SystemExit
            now=time.monotonic()
            if not recording_foreground_ready():focused_since=None
            elif focused_since is None:focused_since=now
            elif now-focused_since>=2.:return
            time.sleep(.05)
    finally:
        state.pop('recording_input_active',None)


def recording_wait_start(meta):
    """Result recordings own Retry; other recordings start at their declared marker."""
    if not IS_WIN or _background_run_enabled:
        raise RuntimeError('TinyTask recording playback requires foreground Windows Roblox')
    if 'recording' in meta:
        _,size,_,_=recording.metadata(meta,[])
        if meta.get('recording_scale','exact')=='exact':recording_check_monitor(size)
    origin=meta.get('recording_start','result')
    if origin=='manual':
        return recording_wait_manual()
    log(f'Recording: waiting for verified {origin}; Retry owner={"recording" if origin=="result" else "native"}')
    state['recording_cycle_departed']=origin!='result'
    recovery=bool(state.get('recording_recovery_pending'))
    # Only recovery has a finite wait. Initial Start may be left waiting deliberately.
    deadline=state.get('recording_recovery_deadline',float('inf')) if recovery else float('inf')
    set_status('waiting'); set_step(-1)
    show('Recording recovery' if recovery else 'Recording start',
         'Waiting for verified result (no combat input)' if recovery and origin=='result' else 'Waiting for verified '+origin)
    state['recording_input_active']=True
    previous=None; next_click=0.; native_clicked=False; attempts=0; next_notice=time.monotonic()+5.
    try:
        while time.monotonic()<deadline:
            tick(scan_retry=False)
            frame=grab_screen()
            hit=recording_guarded_result(frame)
            stable=bool(hit and previous and max(abs(a-b) for a,b in zip(hit[0][:2],previous[0][:2]))<=15)
            previous=hit
            # Recovery permits FINISH only; initial Start respects explicit chest policy.
            if not hit and meta.get('type','raid')=='raid' and (recovery or meta.get('recording_chest','off')!='off') and female_finish_button(frame):
                try:recording_finish_chest(not recovery and meta.get('recording_chest')=='free')
                except RetryFound:pass
                previous=None
                continue
            if origin=='result':
                ok=stable
            else:
                if hit:
                    ok=False
                    if stable and time.monotonic()>=next_click:
                        if attempts>=5:raise RuntimeError('Recording native Retry not confirmed after five attempts')
                        attempts+=1;next_click=time.monotonic()+2.5
                        if recording_start_retry_click(hit,deadline):native_clicked=True
                        previous=None
                elif origin=='cutscene':ok=bool(raid_skip_observation(frame)[0] or legacy_raid_skip(frame))
                else:
                    profile=meta.get('native_profile','female')
                    ready=female_human_ready(frame) if profile=='female' else recording_profile_ready(frame,profile)
                    ok=ready and not recording_result_heading(frame)
            if ok and 'recording' in meta and not recording_foreground_ready():
                ok=False
                if time.monotonic()>=next_notice:
                    log('Recording: start marker verified, but Roblox is not foreground. Click into Roblox; no input sent.')
                    next_notice=time.monotonic()+5.
            if ok:
                log(f'Recording: {origin} start confirmed; preparing playback from event 1')
                if native_clicked:
                    counters()[0]['retries']+=1;push_stats()
                if recovery:
                    state.pop('recording_recovery_pending',None)
                    state.pop('recording_recovery_deadline',None)
                    log('Recording recovery: declared start confirmed; restart original recording at event 1')
                    try:session_history().record('recording_recovery_ready',origin=origin)
                    except OSError:pass
                return
            if time.monotonic() >= next_notice:
                heading=recording_result_heading(frame)
                focus=recording_foreground_ready() if 'recording' in meta else None
                log(f'Recording: waiting for {origin}; heading={heading or "none"}; verified Retry={bool(hit)}; stable={stable}; Roblox foreground={focus}; no recording input sent yet')
                next_notice=time.monotonic()+5.
            time.sleep(.12)
    finally:
        state.pop('recording_input_active',None)
    raise RuntimeError('Recording recovery timed out waiting for declared start; no blind replay')


def recording_reconnect_allowed(meta):
    return bool(meta and meta.get('recording_reconnect','off')=='on'
                and settings['reconnect'].get('enabled')
                and settings['reconnect'].get('method')=='image'
                and IS_WIN and not _background_run_enabled)


def recording_recover(meta, reason):
    """A new raid after rejoin is not the recorded cycle. Never replay mid-raid."""
    if not state.get('recording_recovery_enabled') or not recording_reconnect_allowed(meta):
        raise RuntimeError('Recording interrupted; enable Recording Auto Reconnect and Image Recognition to recover automatically')
    state['mission_t0']=None
    state['fs2_started']=None
    state['retry_processing']=False
    state['recording_cycle_departed']=False
    state.pop('recording_watch',None)
    state.pop('recording_input_active',None)
    state.pop('reward_terminal_mission',None)
    release_all_keys()
    if not reconnect_rejoin(reason):
        raise RuntimeError('Recording rejoin failed; no blind replay')
    state['recording_recovery_pending']=True
    state['recording_recovery_deadline']=time.monotonic()+max(300.,mission_timeout())
    log('Recording: rejoined; waiting for declared start without advancing recording')
    try:session_history().record('recording_recovery_started',origin=meta.get('recording_start','result'))
    except OSError:pass


def recording_attack_shift_rescue(meta, reason, guard):
    """Opt-in, bounded takeover of confirmed Colossal combat, not the human opening.

    Keep the custom family and result/retry ownership intact. No input on a
    focus/geometry failure; terminal handling always takes precedence.
    """
    if (meta.get('recording_rescue','off') != 'attack_shift'
            or meta.get('native_profile') != 'attack' or meta.get('type') != 'raid'
            or meta.get('recording_start','result') == 'manual'):
        return False
    log('Recording rescue: '+reason+'; checking for confirmed Colossal HUD')
    detector=ColossalHUD(_raid_templates, tv(ATTACK_BLOOD_KEY,'heatwave_threshold'))
    deadline=time.monotonic()+8.
    streak=0;last=None;scheduler=None
    human_streak=0;human_last=None;shift_sent=False
    human=attack_blood_hud() if meta.get('recording_allow_shift')=='on' else None
    heatwatch=meta.get('_heatwave_monitor')
    if heatwatch is not None:heatwatch.reset_evidence()
    heat_first=heatwatch is not None and reason.startswith('Heatwave Ready')
    # Runtime owns recording_input_active, even after the timeline is released.
    while time.monotonic()<deadline:
        guard();tick(scan_retry=False);guard()
        frame=grab_screen();now=time.monotonic()
        hit=recording_guarded_result(frame)
        if hit:
            time.sleep(RETRY_CONFIRM_DELAY);guard();tick(scan_retry=False);guard()
            fresh=grab_screen();again=recording_guarded_result(fresh)
            if again and max(abs(a-b) for a,b in zip(hit[0][:2],again[0][:2]))<=15:
                raise RetryFound(again[0],again[1],fresh)
            streak=0;last=None;human_streak=0;human_last=None
            continue
        if recording_result_heading(frame):
            streak=0;last=None;human_streak=0;human_last=None;time.sleep(.08);continue
        if female_finish_button(frame):
            if meta.get('recording_chest','off')!='off':
                guard()
                if heatwatch is not None:recording_finish_verified(meta.get('recording_chest')=='free',guard)
                else:recording_finish_chest(meta.get('recording_chest')=='free')
            return False  # do not fight a chest screen, even if policy is Off
        hud,heat,seismic,skill3=detector.observe_skills(frame,strict_heat=heatwatch is not None)
        if scheduler is None:
            if human is not None and not hud and not shift_sent:
                valid=human.chaos_state(frame)=='cooldown'
                human_streak=(human_streak+1 if human_last is not None and 0<now-human_last<=1. else 1) if valid else 0
                human_last=now if valid else None
                if human_streak>=2:
                    guard()
                    shift_sent=True;deadline=time.monotonic()+8.
                    if tap(KEY_ABILITY_LAST) is not False:
                        log('Recording rescue: Meteoric Rain cooldown and Shift HUD confirmed; one native Shift sent')
                    else:log('Recording rescue: Shift input rejected; no blind repeat')
                    time.sleep(.08);continue
            elif hud:human_streak=0;human_last=None
            streak=(streak+1 if last is not None and 0<now-last<=1. else 1) if hud else 0
            last=now if hud else None
            if streak>=2:
                scheduler=BloodSkillScheduler({k:tv(ATTACK_BLOOD_KEY,'skill'+k+'_interval') for k in ('5','3')},now,
                    stable_for=tv(ATTACK_BLOOD_KEY,'heatwave_confirm'),min_frames=2,action_gap=.04,enable_skill1=False,visual_three=True)
                deadline=now+max(30.,mission_timeout())
                log('Recording rescue: Colossal confirmed; native priority 4 > 5 > 3')
                show('Recording combat fallback','Verified Colossal form - Skills 4, 5, 3')
        if scheduler is not None:
            # Unknown skill state never authorizes an input in fallback.
            if heatwatch is not None:
                heatwatch.observe(now,hud,heat)
                # Heatwave uses the explicit timed lock; lower abilities use
                # the native visual scheduler, not the recorded timeline.
                slot=scheduler.observe(now,hud=hud,heatwave=None,seismic=seismic is True,skill3=skill3)
                if heatwatch.ready(now) or (heat_first and hud and heat is True and heatwatch.frames>=2 and heatwatch.pending is None and now>=heatwatch.unlock):slot='4'
                elif slot=='4' or (heat_first and hud and heat is not False):slot=None
                elif heat_first and heat is False:heat_first=False
            else:
                slot=scheduler.observe(now,hud=hud,heatwave=heat,seismic=seismic is True,skill3=skill3)
            if slot and hud and {'4':heat,'5':seismic,'3':skill3}.get(slot) is True:
                guard()
                if tap({'4':KEY_ABILITY_3RD,'5':KEY_ABILITY_LAST,'3':KEY_ABILITY_2ND}[slot]) is not False:
                    scheduler.sent(slot,time.monotonic())
                    if heatwatch is not None:
                        heatwatch.note_skill(slot,time.monotonic())
                        if slot=='4':heat_first=False
                        log(f'Recording native takeover: Skill {slot} sent')
        time.sleep(.04 if scheduler is not None else .08)
    if scheduler is not None:
        if meta.get('recording_timeout_rejoin')=='on' and recording_reconnect_allowed(meta) and state.get('recording_recovery_enabled'):
            guard();frame=grab_screen()
            if not recording_result_heading(frame) and not female_finish_button(frame) and detector.observe_skills(frame,strict_heat=False)[0]:
                time.sleep(.1);guard();fresh=grab_screen()
                if not recording_result_heading(fresh) and not female_finish_button(fresh) and detector.observe_skills(fresh,strict_heat=False)[0]:
                    raise Disconnected('Recording combat fallback timeout: verified Colossal HUD; configured rejoin')
        raise RuntimeError('Recording combat fallback timed out without verified result; no blind Retry')
    log('Recording rescue: no confirmed Colossal form; no Colossal combat input sent')
    return False


def recording_runtime(meta):
    """Absolute desktop playback, same resolution/origin only. No stale HWND use."""
    rec, size, origin, mode = recording.metadata(meta, [])
    # Terminal/focus recovery belongs to Smart Handoff, independently of Heatwave.
    managed_loop = mode=='hybrid' and origin!='manual'
    heatwatch = (recording.HeatwaveWatch(float(meta.get('recording_heatlock','40')),float(meta.get('recording_heatgrace','2')))
                 if meta.get('recording_heatwatch')=='on' else None)
    if heatwatch is not None:
        meta=dict(meta,recording_rescue='attack_shift',recording_chest='finish' if meta.get('recording_chest','off')=='off' else meta['recording_chest'])
        meta['_heatwave_monitor']=heatwatch
    log(f'Recording: preflight {len(rec.events)} events / {rec.duration_ms/1000:.3f}s; {mode}; source {size[0]}x{size[1]}')
    if managed_loop:log('Recording: terminal restart enabled; Heatwave monitoring '+('ON' if heatwatch is not None else 'OFF'))
    if not IS_WIN or _background_run_enabled:
        raise RuntimeError('Original Playback requires Standard Windows mode')
    actual=(_monitor['width'],_monitor['height'])
    if meta.get('recording_scale','exact')=='exact':recording_check_monitor(size)
    elif (_monitor['left'],_monitor['top'])!=(0,0):raise RuntimeError('Recording scaling requires the primary desktop monitor')
    api = _StandardFocusAPI(); target = api.resolve(); u = api.u
    # Position and dimensions must remain stable while playing.
    area = api.backend.geometry()
    if area['left'] > 16 or area['top'] > 100 or area['width'] < actual[0]*.95 or area['height'] < actual[1]*.85:
        raise RuntimeError('Maximize Roblox on the original recording monitor before playback')
    rec=recording.adapt(rec,size,actual,meta.get('recording_scale','exact'),meta.get('recording_client',''),
        tuple(area[k] for k in ('left','top','width','height')))
    if size!=actual or meta.get('recording_scale')=='client':log(f'Recording: in-memory coordinate adaptation {size} -> {actual}; original unchanged')
    sender=api.recording_input(actual)
    # Recording-specific verification: do not relax the native input guard.
    def focus_state():
        if hasattr(api, 'recording_focus_state'):
            return api.recording_focus_state(target)
        if not api.valid(target):return 'invalid', 'target invalid'
        return ('focused', 'target foreground') if api.focused(target) else ('other', 'foreground mismatch')
    status,detail=focus_state()
    if status!='focused':
        raise RuntimeError('Focus Roblox before starting recording: '+detail)
    if any(not (area['left']<=e.low<area['left']+area['width'] and area['top']<=e.high<area['top']+area['height'])
           for e in rec.events if e.message in recording.MOUSE_MSG):
        raise RuntimeError('Recording contains mouse targets outside current Roblox client; no input sent')
    keys = set(); buttons = set()
    button_flags = {'left':(2,4), 'right':(8,16), 'middle':(32,64)}
    sent_events=0
    # Recording skill identification uses the configured native key (digit or letter).
    heat_key=str(globals().get('KEY_ABILITY_3RD','4')).upper()
    heat_vk=ord(heat_key) if len(heat_key)==1 else 0x34
    skill_vks={ord(str(globals().get(name,slot)).upper()):slot for name,slot in
        [('KEY_GRAB','1'),('KEY_ABILITY_1ST','2'),('KEY_ABILITY_2ND','3'),('KEY_ABILITY_3RD','4'),('KEY_ABILITY_LAST','5')]
        if len(str(globals().get(name,slot)))==1}
    prefix=recording.retry_prefix(rec) if origin=='result' else None
    prefix_checked=False; last_progress=-100.; last_log=-100.
    timeline_started=time.monotonic(); paused_time=0.
    first_key_checked=False; departure_checked_at=-100.
    checkpoint=float(meta.get('recording_recovery_after','0'));checkpoint_checked=False;checkpoint_reason=None
    def require_focus(phase, allow_grace=False):
        if state.get('quit') or state.get('paused'):raise SystemExit
        status,detail=focus_state()
        if status=='focused':return 0.
        # A single Win32 sample may be transient. No new input is sent while
        # the foreground is unverified. Never wait with held input or rebind.
        if allow_grace and status in ('other','none') and not keys and not buttons:
            begin=time.monotonic()
            deadline=begin+(.75 if status=='none' and mode=='hybrid' else .075)
            while time.monotonic()<deadline:
                time.sleep(min(.01,max(0.,deadline-time.monotonic())))
                if state.get('quit') or state.get('paused'):raise SystemExit
                status,detail=focus_state()
                if status=='focused':
                    log(f'Recording: transient foreground interruption cleared; next event {sent_events+1}/{len(rec.events)}')
                    elapsed=time.monotonic()-begin
                    return elapsed if elapsed>.075 else 0.
                if status=='invalid':break
                if status=='other' and time.monotonic()-begin>=.075:break
        raise (recording.RecordingFocusLost if managed_loop and status in ('other','none') else RuntimeError)(f'Recording stopped: {status}; {phase}; next event {sent_events+1}/{len(rec.events)}; {detail}')
    def rescue_guard():
        require_focus('combat fallback')
        if api.backend.geometry()!=area:
            raise RuntimeError('Recording target geometry changed during combat fallback')
    def confirm_terminal():
        # Passive verification is safe even when another window is foreground.
        # This function never sends input or claims the starting result again.
        if state.get('quit') or state.get('paused'):raise SystemExit
        if _disconnect_template is not None and (reconnect_watchdog_hit() or state.pop('rc_request',False)):
            raise Disconnected('Recording terminal recovery interrupted by disconnect')
        frame=grab_screen();hit=recording_guarded_result(frame)
        if not hit:return None
        time.sleep(RETRY_CONFIRM_DELAY)
        if state.get('quit') or state.get('paused'):raise SystemExit
        if _disconnect_template is not None and reconnect_watchdog_hit():raise Disconnected('Recording terminal recovery interrupted by disconnect')
        fresh=grab_screen();again=recording_guarded_result(fresh)
        if again and max(abs(a-b) for a,b in zip(hit[0][:2],again[0][:2]))<=15:
            return again,fresh
        return None
    def wait_recovery_focus():
        # Only call after the timeline has released input or a native action
        # has unwound. Never wait inside a mouse click or key dispatch guard.
        until=time.monotonic()+30.;next_terminal_scan=time.monotonic()+1.
        show('Recording recovery','Focus Roblox to recover this raid; no input sent')
        while time.monotonic()<until and focus_state()[0] in ('other','none'):
            if state.get('quit') or state.get('paused'):raise SystemExit
            if _disconnect_template is not None and reconnect_watchdog_hit():raise Disconnected('Recording focus recovery interrupted by disconnect')
            if time.monotonic()>=next_terminal_scan:
                terminal=confirm_terminal()
                if terminal is not None:return terminal
                next_terminal_scan=time.monotonic()+1.
            time.sleep(.1)
        rescue_guard()
        if heatwatch is not None:heatwatch.reset_evidence()
        return None
    def check():
        if state.get('quit') or state.get('paused'):
            # A paused recording must not continue its stale wall-clock timeline.
            raise SystemExit
        nonlocal prefix_checked,last_progress,last_log,paused_time,departure_checked_at,checkpoint_checked,checkpoint_reason
        if _disconnect_template is not None and (reconnect_watchdog_hit() or state.pop('rc_request',False)):
            raise Disconnected('Recording interrupted by Disconnect / Reconnect request')
        watch = state.get('recording_watch', {})
        if managed_loop and watch.get('departed'):
            candidate=watch.get('terminal_candidate')
            if candidate is not None and 0<=time.monotonic()-candidate<=2.:
                log('Recording: result + Retry observed; releasing timeline before fresh terminal confirmation')
                return False
            if recording_handoff_ready(watch, meta, time.monotonic()):
                return False
        delay=require_focus('playback wait', allow_grace=True)
        if heatwatch is not None and watch.get('departed'):
            sample=watch.get('heat_sample')
            if sample and sample[0] > (heatwatch.last if heatwatch.last is not None else -1) and (heatwatch.last_cast is None or sample[0]>heatwatch.last_cast):
                before=heatwatch.ack_count
                heatwatch.observe(*sample)
                if heatwatch.ack_count>before:log(f'Recording Heatwave: cooldown confirmed; locked {heatwatch.lock:g}s')
            if not keys and not buttons and heatwatch.ready(time.monotonic()):
                # Give an imminent recorded 4 the opportunity to cast first.
                elapsed=time.monotonic()-timeline_started-paused_time-delay
                future_heat=next((e for e in rec.events[sent_events:] if e.message in (0x100,0x104) and e.key()[0]==heat_vk),None)
                # The original first Colossal cast may intentionally be delayed.
                # Do not interrupt that planned cast before it has been tried.
                upcoming=future_heat is not None and (heatwatch.last_cast is None or future_heat.elapsed_ms/1000.-elapsed<=1.)
                if not upcoming:
                    checkpoint_reason='Heatwave Ready after lock; recording missed cast'
                    log('Recording: '+checkpoint_reason+'; releasing all recording input before takeover')
                    return False
        if origin!='manual' and time.monotonic()-last_progress>=.5:
            last_progress=time.monotonic()
            nxt=rec.events[min(sent_events,len(rec.events)-1)]
            action=('Key '+str(nxt.key()[0])) if nxt.message in recording.KEY_MSG else ('Mouse move' if nxt.message==0x200 else 'Mouse '+recording.BUTTONS[nxt.message][0])
            elapsed=max(0.,time.monotonic()-timeline_started-paused_time-delay)
            remaining=max(0.,nxt.elapsed_ms/1000.-elapsed)
            detail=f'Event {sent_events}/{len(rec.events)} | {elapsed:.1f}/{rec.duration_ms/1000:.1f}s | Next: {action} in {remaining:.2f}s'
            show('TinyTask playback' if watch.get('departed') else 'Recording: confirming Retry',detail)
            if time.monotonic()-last_log>=10.:
                last_log=time.monotonic();log('Recording progress: '+detail)
        if prefix is not None and sent_events==prefix and not prefix_checked:
            prefix_checked=True
            if not watch.get('departed'):
                # The recording has a balanced mouse opening and a loading gap.
                # Allow its own Retry to settle, then verify the result again.
                start_check=time.monotonic()
                wait_until=start_check+1.0
                while time.monotonic()<wait_until:
                    rescue_guard()
                    if _disconnect_template is not None and reconnect_watchdog_hit():raise Disconnected('Recording Retry interrupted by disconnect')
                    if watch.get('departed'):break
                    time.sleep(.05)
                rescue_guard()
                hit=recording_guarded_result(grab_screen()) if not watch.get('departed') else None
                if hit and mode=='hybrid':
                    log('Recording: original Retry still visible; trying one verified native Retry')
                    rescue_guard()
                    if not recording_start_retry_click(hit,time.monotonic()+3.,strict_guard=rescue_guard):
                        raise RuntimeError('Recording: native Retry could not be verified/dispatched; no combat input sent')
                    # Rebase to retain the recorded loading interval after this click.
                    delay+=time.monotonic()-start_check
                elif hit:
                    log('Recording: original Retry still visible; Original mode will not insert a click')
                # Wait for the observer during the original loading interval.
        if prefix is not None and sent_events==prefix and prefix_checked:
            # Recheck the result near the first keyboard action. Never let a
            # false passive departure send combat keys into the old result.
            remaining=rec.events[prefix].elapsed_ms/1000.-(time.monotonic()-timeline_started-paused_time-delay)
            if 0<=remaining<=.8 and time.monotonic()-departure_checked_at>=.5:
                departure_checked_at=time.monotonic();rescue_guard()
                frame=grab_screen()
                if recording_result_heading(frame):
                    hit=recording_guarded_result(frame)
                    if watch.get('departed') and hit and managed_loop:return False
                    raise RuntimeError('Recording: result screen still visible before keyboard input; no combat input sent')
        if checkpoint and not checkpoint_checked and mode=='hybrid' and watch.get('departed') and not keys and not buttons and time.monotonic()-timeline_started-paused_time-delay>=checkpoint:
            checkpoint_checked=True;begin=time.monotonic();rescue_guard()
            detector=ColossalHUD(_raid_templates,tv(ATTACK_BLOOD_KEY,'heatwave_threshold'))
            human=attack_blood_hud() if meta.get('recording_allow_shift')=='on' else None
            def compatible(frame):
                if recording_result_heading(frame) or female_finish_button(frame):return None
                if detector.observe_skills(frame,strict_heat=False)[0]:return 'Colossal'
                if human is not None and human.chaos_state(frame)=='cooldown':return 'Meteoric Rain cooldown'
                return None
            first=compatible(grab_screen());time.sleep(.08);rescue_guard();second=compatible(grab_screen())
            if first and first==second:
                checkpoint_reason=f'configured progress checkpoint {checkpoint:g}s: verified {second}'
                log('Recording: '+checkpoint_reason+'; releasing timeline before native takeover')
                return False
            log('Recording: progress checkpoint found no verified recovery state; continuing recording')
            delay+=time.monotonic()-begin
        paused_time+=delay
        return delay if delay else True
    def emit(e):
        # Recheck Stop, focus and unchanged geometry immediately at input boundary.
        if state.get('quit') or state.get('paused'):
            raise SystemExit
        nonlocal sent_events,first_key_checked
        require_focus('before geometry check')
        if api.backend.geometry()!=area:
            raise RuntimeError(f'Recording target geometry changed before event {sent_events+1}')
        require_focus('before input')
        if e.message in recording.KEY_MSG:
            if prefix is not None and not first_key_checked:
                first_key_checked=True
                if not state['recording_watch'].get('departed'):
                    raise RuntimeError('Recording: Retry departure not confirmed before first keyboard event; no combat input sent')
            vk,scan=e.key(); down=e.message in (0x100,0x104)
            sender.key(vk,scan,recording.key_flags(vk,down))
            if down:
                if heatwatch is not None and (vk,scan) not in keys and vk in skill_vks:
                    sample=state['recording_watch'].get('heat_sample')
                    slot=skill_vks[vk]
                    if sample and sample[1] and 0<=time.monotonic()-sample[0]<=1.5:
                        heatwatch.note_skill(slot,time.monotonic())
                        log(f'Recording skill {slot}: event {sent_events+1}; Colossal HUD observed')
                    else:
                        log(f'Recording skill {slot}: event {sent_events+1}; form not verified')
                keys.add((vk,scan))
            else: keys.discard((vk,scan))
        else:
            x,y=e.xy()
            if not (area['left']<=x<area['left']+area['width'] and area['top']<=y<area['top']+area['height']):
                raise RuntimeError('Recorded mouse target outside Roblox client')
            sender.move(x,y)
            # SendInput movement is asynchronous on some Windows systems.
            # Wait only for a bounded pointer verification, not a per-event native click pause.
            pointer_deadline=time.monotonic()+.025
            while not api.pointer_on_target(target) or (e.message in recording.BUTTONS and not api.recording_pointer_at(target,x,y)):
                if time.monotonic()>=pointer_deadline:
                    raise RuntimeError(f'Recorded pointer target is occluded or unavailable: event {sent_events+1}/{len(rec.events)}, screen=({x},{y})')
                require_focus('after moving recorded pointer');time.sleep(.005)
            require_focus('after moving recorded pointer')
            if e.message in recording.BUTTONS:
                name,down=recording.BUTTONS[e.message]
                sender.button(button_flags[name][0 if down else 1])
                if down:buttons.add(name)
                else:buttons.discard(name)
        sent_events+=1
        if prefix is not None and sent_events==prefix:log(f'Recording: opening mouse block complete ({prefix} events); checking Retry departure')
    def release():
        for vk,scan in list(keys):
            try:sender.key(vk,scan,recording.key_flags(vk,False))
            except Exception as exc:log('Recording cleanup: key release failed: '+str(exc))
        for name in list(buttons):
            try:sender.button(button_flags[name][1])
            except Exception as exc:log('Recording cleanup: mouse release failed: '+str(exc))
        keys.clear();buttons.clear()
    # Initial result is NOT a new Raid. The passive observer must first see its departure.
    state['recording_watch']={'started':time.monotonic(),'departed':origin!='result','clear':0,
                              'chest_streak':0,'chest_ready':False,'result_streak':0,'result_ready':False,'hybrid':mode=='hybrid',
                              'observe_chest':meta.get('recording_chest','off')!='off'}
    if heatwatch is not None:
        state['recording_watch']['heat_detector']=ColossalHUD(_raid_templates,tv(ATTACK_BLOOD_KEY,'heatwave_threshold'))
    state['recording_input_active']=True
    focus_interrupted=False; terminal_after_focus=None
    state.pop('recording_free_attempted',None)
    try:
        log(f'Recording: playback started (event 1/{len(rec.events)})')
        try:
            sent,late,handoff=recording.playback(rec,emit,check,release)
        except recording.RecordingFocusLost as exc:
            # Timeline has already released held inputs. Never resume a stale
            # timeline or steal focus. Wait briefly for the user to return.
            focus_interrupted=True;handoff=False;sent=sent_events;late=0.
            if not state['recording_watch'].get('departed'):
                raise  # starting result is not a new Raid result
            log(str(exc)+'; recording released; checking terminal screen before focus recovery')
            terminal_after_focus=confirm_terminal()
            if terminal_after_focus is None:
                terminal_after_focus=wait_recovery_focus()
                checkpoint_reason='foreground restored; verify result or Colossal HUD'
            if terminal_after_focus is not None:
                log('Recording: result verified during focus interruption; next cycle waits for Roblox foreground')
        except recording.RecordingError as exc:
            if (meta.get('recording_rescue','off')!='attack_shift' or origin=='manual'
                    or not state['recording_watch'].get('departed') or 'late' not in str(exc)):
                raise
            if heatwatch is None:
                if origin=='result':
                    counters()[0]['retries']+=1;push_stats()
                recording_attack_shift_rescue(meta,'timeline timing error',rescue_guard)
                raise
            sent=sent_events;late=0.;handoff=False
            checkpoint_reason='timeline timing error; verify result or Colossal HUD'
            log('Recording: '+str(exc)+'; entering verified recovery')
        log(f'Recording: {sent}/{len(rec.events)} events sent; worst dispatch lateness {late*1000:.1f}ms; hybrid handoff={handoff}')
        if origin=='manual':
            log('Recording: Manual one-shot completed; no native Retry or result counters')
            return
        if not state['recording_watch'].get('departed'):
            raise RuntimeError('Recording did not leave its original result screen; no duplicate result counted')
        if origin=='result':
            counters()[0]['retries']+=1
            push_stats()
        if terminal_after_focus is not None:
            again,fresh=terminal_after_focus
            raise RetryFound(again[0],again[1],fresh)
    finally:
        state.pop('recording_input_active',None)
        state.pop('recording_watch',None)
    # Optional terminal handling only AFTER Original Playback, or explicit Hybrid handoff.
    # Never opens a paid chest. No automatic Skip is inserted into a recording.
    deadline=time.monotonic()+max(30.,mission_timeout())
    state['recording_input_active']=True
    try:
        recovery_focus_attempts=0
        while True:
            try:
                if managed_loop and (handoff or focus_interrupted):
                    terminal=confirm_terminal()
                    if terminal is not None:
                        again,fresh=terminal
                        log('Recording: verified terminal handoff; restarting at declared start')
                        raise RetryFound(again[0],again[1],fresh)
                if meta.get('recording_rescue','off')=='attack_shift' and (not handoff or checkpoint_reason or focus_interrupted):
                    recording_attack_shift_rescue(meta,checkpoint_reason or 'timeline ended before result',rescue_guard)
                while time.monotonic()<deadline:
                    rescue_guard();tick(scan_retry=False)
                    frame=grab_screen()
                    hit=recording_guarded_result(frame)
                    if hit:
                        time.sleep(RETRY_CONFIRM_DELAY)
                        tick(scan_retry=False)
                        rescue_guard();fresh=grab_screen();again=recording_guarded_result(fresh)
                        if again and max(abs(a-b) for a,b in zip(hit[0][:2],again[0][:2]))<=15:
                            raise RetryFound(again[0],again[1],fresh)
                    if meta.get('recording_chest','off')!='off' and female_finish_button(frame):
                        rescue_guard()
                        if heatwatch is not None:recording_finish_verified(meta.get('recording_chest')=='free',rescue_guard)
                        else:recording_finish_chest(meta.get('recording_chest')=='free')
                    time.sleep(.10)
                break
            except recording.RecordingFocusLost:
                if not managed_loop or recovery_focus_attempts>=3:raise
                terminal=confirm_terminal()
                if terminal is not None:
                    again,fresh=terminal
                    raise RetryFound(again[0],again[1],fresh)
                recovery_focus_attempts+=1
                log('Recording: native phase interrupted by focus; rechecking after foreground returns')
                terminal=wait_recovery_focus()
                if terminal is not None:
                    again,fresh=terminal
                    raise RetryFound(again[0],again[1],fresh)
                checkpoint_reason='foreground restored during native phase'
                deadline=time.monotonic()+max(30.,mission_timeout())
    finally:
        state.pop('recording_input_active',None)
    raise RuntimeError('Recording ended without a verified result; no blind Retry')


def recording_finish_verified(open_free, guard):
    """Recording takeover owns Finish only; the next recording owns Retry.

    Use recording's result detector throughout, rather than generic find_retry.
    No paid chest, no focus stealing, no recorded events during this stage.
    """
    from thebums_input import positioned_click, InputRejected
    state['raid_chest_active']=True
    show('Recording: finishing raid','Verified Finish, then restart at Retry')
    deadline=time.monotonic()+60.;last_click=-100.;attempts=0;free_attempted=not open_free or state.get('recording_free_attempted',False)
    try:
        while time.monotonic()<deadline:
            guard();tick(scan_retry=False);guard()
            frame=grab_screen();hit=recording_guarded_result(frame)
            if hit:
                time.sleep(RETRY_CONFIRM_DELAY);guard();fresh=grab_screen();again=recording_guarded_result(fresh)
                if again and max(abs(a-b) for a,b in zip(hit[0][:2],again[0][:2]))<=15:
                    log('Recording: Finish complete; verified Retry; restarting recording at declared start')
                    raise RetryFound(again[0],again[1],fresh)
                continue
            if recording_result_heading(frame):time.sleep(.1);continue
            finish=female_finish_button(frame)
            if finish and time.monotonic()-last_click>=2.5 and attempts<5:
                locate=female_finish_button
                button=finish;is_free=False
                if not free_attempted:
                    free_attempted=True
                    state['recording_free_attempted']=True
                    free=female_open_button(frame,'left')
                    if free:
                        locate=lambda f:female_open_button(f,'left') if female_finish_button(f) else None
                        button=free;is_free=True
                fresh=locate(grab_screen())
                if fresh and max(abs(a-b) for a,b in zip(button[:2],fresh[:2]))<=15:
                    x,y=frame_to_screen(*fresh[:2]);guard()
                    try:
                        positioned_click(pydirectinput.original,x,y,sleep=time.sleep,guard=guard,
                            pointer_safe=chest_pointer_safe,geometry_safe=lambda:frame_to_screen(*fresh[:2])==(x,y))
                        log('Recording: verified '+('free chest' if is_free else 'Finish')+' dispatched')
                    except InputRejected as exc:log('Recording: Finish input rejected: '+str(exc))
                    last_click=time.monotonic()
                    if not is_free:attempts+=1
            time.sleep(.1)
    finally:state['raid_chest_active']=False
    raise RuntimeError('Recording: Finish/Retry verification timed out; no blind Retry')


def recording_finish_chest(open_free):
    state['raid_chest_active']=True
    try:
        if open_free:
            deadline=time.monotonic()+CHEST_OPEN_TIMEOUT
            # One verified click, then wait for disappearance (no paid chest).
            frame=grab_screen(); hit=female_open_button(frame,'left') if female_finish_button(frame) else None
            if hit and chest_verified_click(lambda f:female_open_button(f,'left') if female_finish_button(f) else None,hit,deadline):
                while time.monotonic()<deadline:
                    chest_poll(); frame=grab_screen()
                    if female_finish_button(frame) and not female_open_button(frame,'left'):break
                    time.sleep(.15)
        chest_finish_and_retry(female_finish_button)
    finally:
        state['raid_chest_active']=False


def recording_handoff_ready(watch, meta, now):
    """Only recent distinct passive evidence may terminate a Hybrid timeline."""
    evidence=watch.get('handoff')
    if not evidence or not watch.get('hybrid') or not watch.get('departed'):return False
    seen,kind=evidence
    return bool(0<=now-seen<=2.0 and (kind=='result' or
                (kind=='chest' and meta.get('recording_chest','off')!='off')))


def recording_result_observer(frame, found, retry_scan, captured_at, *, guarded=False):
    """Passive only; called on the existing observer thread for recordings, not natives."""
    watch=state.get('recording_watch')
    if not watch or not retry_scan or frame is None or captured_at<watch['started']:
        return
    previous=watch.get('observed_at')
    if previous is not None and captured_at<=previous:return
    if previous is not None and captured_at-previous>2.0:
        watch.update(clear=0,chest_streak=0,result_streak=0,chest_ready=False,result_ready=False)
    # Publish after matching. Clearing a confirmed result before a slow scan
    # creates a window in which the foreground may send obsolete combat inputs.
    watch['observed_at']=captured_at
    if not watch['departed']:
        clear=found is None and not recording_result_heading(frame)
        watch['clear']=watch['clear']+1 if clear else 0
        if watch['clear']>=2:
            watch['departed']=True
            state['recording_cycle_departed']=True
    elif watch['hybrid']:
        result=bool(found and (guarded or (_retry_inside_panel(found[0],frame) and recording_result_heading(frame))))
        watch['result_streak']=watch['result_streak']+1 if result else 0
        watch['result_ready']=watch['result_streak']>=2
        chest=bool(female_finish_button(frame)) if not result and watch.get('observe_chest',True) else False
        watch['chest_streak']=watch['chest_streak']+1 if chest else 0
        watch['chest_ready']=watch['chest_streak']>=2
        watch['terminal_candidate']=captured_at if result else None
        if watch['result_ready']:watch['handoff']=(captured_at,'result')
        elif watch['chest_ready']:watch['handoff']=(captured_at,'chest')
        else:watch['handoff']=None


def record_result_owned_by_recording(r,mission_t0):
    """Result-origin recording owns Retry. Ledger/webhook run once, never click here."""
    fresh=grab_screen();hit=recording_guarded_result(fresh)
    if not hit:
        fresh=getattr(r,'screen',None)
        hit=recording_guarded_result(fresh) if fresh is not None else None
        if not hit:
            log('Recording: result disappeared before ledger verification; waiting for declared start without counting')
            return
    state['reward_terminal_mission']=state.get('grid_mission',0)
    ctx=reward_capture_context();submit_reward_capture(ctx,fresh);finish_reward_capture(fresh)
    found,result=scan_end_screen(hit[1],frame=fresh,retry_anchor=hit[0][0])
    if result is None and not raid_counting():
        heading=recording_result_heading(fresh)
        if heading in ("completed", "failed"):result=(heading,None)
    result = record_result(result)
    record_retry_loot(found)
    notify_mission_async(result,found,time.time()-mission_t0 if mission_t0 else None,shot=fresh)
    log('Recording: result verified; next start gate controls Retry ownership')


def custom_routine():
    """The mission of a custom macro: run the script once, then wait for the retry button like every
    other config. Never returns normally (ends with RetryFound / stop)."""
    key = settings["family"]
    try:
        frozen=state.get('_custom_session_snapshot')
        if frozen and frozen[0]==key:text=frozen[1]
        else:
            with open(custom_path(key), "r", encoding="utf-8-sig") as fh:
                text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise RuntimeError(f"custom macro '{custom_filename(key)}' could not be read: {e}")
    meta, program, errors = parse_macro(text)
    title = meta.get("name") or os.path.splitext(custom_filename(key))[0]
    if errors:
        for no, msg in errors[:8]:
            log(f"{title}: line {no}: {msg}")
        raise RuntimeError(f"custom macro '{title}' has {len(errors)} error(s) - fix it in "
                           "Settings > Macros (the Edit button next to the dropdown)")
    if "recording" in meta:
        return recording_runtime(meta)
    _macro_img_cache.clear()
    _macro_img_warned.clear()
    set_step(0)
    show(title, "Running your macro")
    kind = normalize_macro_type(meta.get("type")) or DEFAULT_MACRO_TYPE
    log(f"Custom macro '{title}': running  (type: {kind}"
        + ("" if kind == "mission" else " - not counted as a mission") + ")")
    try:
        run_macro_nodes(program)
        set_step(1)
        show("Waiting for retry", f"'{title}' is finished")
        log(f"Custom macro '{title}': finished - waiting for the retry button")
        while True:
            wait(0.1)
    finally:
        for k in list(_custom_held):        # a macro that pressed "down" and never "up"
            try:
                pydirectinput.keyUp(k)
            except Exception:  # noqa: BLE001
                pass
        _custom_held.clear()


# ----- recording -----
def start_mouse_watch(on_click):
    """Call on_click(x, y, 'left' | 'right') for every click anywhere on the screen.
    Returns a function that stops watching, or None if clicks can't be watched on this system."""
    if IS_WIN:
        from ctypes import wintypes
        stop = threading.Event()

        def poll():
            user32 = ctypes.windll.user32
            pt = wintypes.POINT()
            was = {0x01: False, 0x02: False}
            while not stop.is_set():
                for vk, name in ((0x01, "left"), (0x02, "right")):
                    down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                    if down and not was[vk]:
                        user32.GetCursorPos(ctypes.byref(pt))
                        try:
                            on_click(pt.x, pt.y, name)
                        except Exception:  # noqa: BLE001
                            pass
                    was[vk] = down
                time.sleep(0.004)
        threading.Thread(target=poll, daemon=True).start()
        return stop.set
    try:
        from pynput import mouse as pm
    except Exception:  # noqa: BLE001
        return None

    def on_c(x, y, button, pressed):
        if pressed and button in (pm.Button.left, pm.Button.right):
            on_click(int(x), int(y), "left" if button == pm.Button.left else "right")
    lis = pm.Listener(on_click=on_c)
    lis.daemon = True
    lis.start()
    return lis.stop


class MacroRecorder:
    """Records key presses and mouse clicks and turns them into pseudo-script lines.
    Not recorded: mouse movement (camera turns) - add those with 'moverel'."""
    MIN_WAIT = 0.02         # shorter gaps are not written
    PRESS_MAX = 0.30        # a key held shorter than this becomes 'press', longer becomes 'hold'
    PRESS_COST = 0.05       # what a 'press' takes while it runs (taken off the next 'wait')
    CLICK_COST = 0.15

    def __init__(self, use_binds=True):
        self.use_binds = use_binds
        self.events = []                # (seconds, "down" | "up" | "click", data)
        self.t0 = None                  # None = not recording yet (countdown)
        self.stop_requested = False
        self.skipped = set()
        self.ignore = None              # (x1, y1, x2, y2): clicks in here (the indicator) are not recorded
        self.mouse_ok = False
        self._down = set()
        self._handles = []
        self._mouse_stop = None

    def start(self):
        unregister_hotkeys()            # F8 / F6 / F7 must not run the macro while the player plays
        self._handles = [keyboard.on_press(self._on_down), keyboard.on_release(self._on_up)]
        self._mouse_stop = start_mouse_watch(self._on_click)
        self.mouse_ok = self._mouse_stop is not None

    def begin(self):
        self.t0 = time.perf_counter()

    def stop(self):
        for h in self._handles:
            try:
                keyboard.unhook(h)
            except (KeyError, ValueError):
                pass
        self._handles = []
        if self._mouse_stop is not None:
            try:
                self._mouse_stop()
            except Exception:  # noqa: BLE001
                pass
            self._mouse_stop = None
        register_hotkeys()

    def _now(self):
        return time.perf_counter() - self.t0

    def _on_down(self, e):
        if self.t0 is None:
            return
        name = (e.name or "").lower()
        if name == QUIT_KEY.lower():
            self.stop_requested = True
            return
        if name in (START_KEY.lower(), PAUSE_KEY.lower()):
            return
        key = to_game_key(name, bool(getattr(e, "is_keypad", False)))
        if key is None:
            self.skipped.add(name)
            return
        if key in self._down:           # auto-repeat of a key that is held
            return
        self._down.add(key)
        self.events.append((self._now(), "down", key))

    def _on_up(self, e):
        if self.t0 is None:
            return
        key = to_game_key((e.name or "").lower(), bool(getattr(e, "is_keypad", False)))
        if key is None or key not in self._down:
            return
        self._down.discard(key)
        self.events.append((self._now(), "up", key))

    def _on_click(self, x, y, button):
        if self.t0 is None:
            return
        r = self.ignore
        if r and r[0] <= x <= r[2] and r[1] <= y <= r[3]:
            return
        self.events.append((self._now(), "click", (int(x), int(y), button)))

    def _name(self, key):
        """With 'use my keybind names' on, the key you bound to ability 2 is written as ability2."""
        if self.use_binds:
            if settings["keybinds"].get("grab") == key:
                return "ability1"
            for bind_id in GAME_BINDS:
                if settings["keybinds"].get(bind_id) == key:
                    return bind_id
        return key

    def to_lines(self):
        evs = sorted(self.events, key=lambda e: e[0])
        lines, held = [], set()
        cursor, owed, i = 0.0, 0.0, 0
        while i < len(evs):
            t, kind, data = evs[i]
            span = t - cursor
            if span - owed >= self.MIN_WAIT:
                lines.append(f"wait {span - owed:.2f}")
                owed = 0.0
            else:
                owed = max(0.0, owed - span)
            cursor = t
            if kind == "click":
                x, y, button = data
                lines.append(f"click {x} {y}" + (" right" if button == "right" else ""))
                owed += self.CLICK_COST
            elif kind == "down":
                nxt = evs[i + 1] if i + 1 < len(evs) else None
                if nxt and nxt[1] == "up" and nxt[2] == data:
                    dur = nxt[0] - t
                    if dur < self.PRESS_MAX:
                        lines.append(f"press {self._name(data)}")
                        owed += self.PRESS_COST
                    else:
                        lines.append(f"hold {self._name(data)} {dur:.2f}")
                    cursor = nxt[0]
                    i += 1
                else:
                    lines.append(f"down {self._name(data)}")
                    held.add(data)
            else:
                lines.append(f"up {self._name(data)}")
                held.discard(data)
            i += 1
        for k in sorted(held):          # still held when recording stopped
            lines.append(f"up {self._name(k)}")
        return lines


# --------------------------- Discord webhook ----------------------------
DISCORD_API = "https://discord.com/api/v10"


def bot_ready():
    """True when bot mode is on and the token / channel ID look usable."""
    wh = settings["webhook"]
    return bool(wh["use_bot"] and len(wh["bot_token"].strip()) >= 30
                and wh["channel_id"].strip().isdigit())


def webhook_url():
    """Where messages are sent: the bot's channel (bot mode) or the webhook URL. '' = Discord is off.
    (The name is kept: every "is Discord on?" check in the macro uses it.)"""
    wh = settings["webhook"]
    if wh["use_bot"]:
        return f"{DISCORD_API}/channels/{wh['channel_id'].strip()}/messages" if bot_ready() else ""
    url = wh["url"].strip()
    return url if url.startswith("https://") and "/api/webhooks/" in url else ""


def mention_id():
    wh = settings["webhook"]
    uid = wh["user_id"].strip()
    return uid if wh["mention"] and uid.isdigit() else ""


def loot_icon_strip(embed):
    """Render actual bundled loot PNGs if an applicable embed lacks inline emoji IDs.

    The counts come from the already-built embed, not live settings or counters.
    Only mode-specific loot fields qualify. Never fabricate a Discord emoji ID.
    Returns (title, PNG bytes) or None. The original screenshot is not modified.
    """
    if not isinstance(embed, dict):
        return None
    fields = {f.get("name"): f.get("value", "") for f in embed.get("fields", [])}
    female = (("SCARLET BLOSSOM", "emoji_scarlet_blossom.png"),
              ("CRYSTAL NECKLACE", "emoji_crystal_necklace.png"),
              ("FEMALE SCARS", "emoji_female_scars.png"),
              ("FEMALE SHARD", "emoji_female_shard.png"))
    attack = (("PRIMORDIAL DEVIL", "primordial_devil.png"),)
    if all(label in fields for label, _ in female):
        items, heading = female, "Female Raid loot icons"
    elif all(label in fields for label, _ in attack):
        items, heading = attack, "Attack Titan Raid loot icon"
    else:
        return None
    if all(re.search(r"<a?:\w+:\d+>", fields[label]) for label, _ in items):
        return None
    rows = (len(items) + 1) // 2
    cols = min(2, len(items))
    width, height = 240, 70
    canvas = np.full((height * rows, width * cols, 3), (44, 42, 38), dtype=np.uint8)
    for n, (label, filename) in enumerate(items):
        value = re.search(r"\*\*(\d+)\*\*", fields[label])
        if not value:
            return None
        x, y = (n % cols) * width, (n // cols) * height
        cv2.rectangle(canvas, (x+4, y+4), (x+width-5, y+height-5), (57, 54, 52), -1)
        with open(asset_path(filename), "rb") as stream:
            icon = cv2.imdecode(np.frombuffer(stream.read(), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if icon is None or icon.ndim != 3 or icon.shape[2] not in (3, 4):
            return None
        scale = 42 / max(icon.shape[:2])
        icon = cv2.resize(icon, (max(1, round(icon.shape[1]*scale)), max(1, round(icon.shape[0]*scale))),
                          interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_NEAREST)
        iy, ix = y+(height-icon.shape[0])//2, x+12+(42-icon.shape[1])//2
        patch = canvas[iy:iy+icon.shape[0], ix:ix+icon.shape[1]]
        if icon.shape[2] == 4:
            alpha = icon[:, :, 3:4].astype(np.float32)/255.0
            patch[:] = (icon[:, :, :3]*alpha + patch*(1-alpha)).round().astype(np.uint8)
        else:
            patch[:] = icon
        cv2.putText(canvas, label, (x+63, y+25), cv2.FONT_HERSHEY_SIMPLEX,
                    .42, (215, 210, 205), 1, cv2.LINE_AA)
        cv2.putText(canvas, value.group(1), (x+63, y+51), cv2.FONT_HERSHEY_SIMPLEX,
                    .64, (245, 245, 245), 1, cv2.LINE_AA)
    ok, encoded = cv2.imencode(".png", canvas)
    return (heading, encoded.tobytes()) if ok else None


def post_webhook(text, png=None, ping=True, title="thebums", embed=None, disconnect_ping=False):
    """Send one message (optionally with a PNG picture). Blocks; returns (ok, message)."""
    url = webhook_url()
    if not url:
        if settings["webhook"]["use_bot"]:
            return False, "The bot token or the channel ID is missing / not valid"
        return False, "No valid webhook URL (it starts with https://discord.com/api/webhooks/)"
    # Disconnect alerts have their own opt-in switch, independent of error mentions.
    # An explicit allowlist prevents accidental @everyone/@here or role pings.
    wh = settings["webhook"]
    disconnect_id = wh["user_id"].strip()
    uid = (disconnect_id if disconnect_ping and wh.get("notify_disconnect_ping", True)
           and disconnect_id.isdigit() else mention_id() if ping else "")
    payload = {"content": f"<@{uid}> {text}" if uid else text,
               "allowed_mentions": {"users": [uid]} if uid else {"parse": []}}
    files = []
    if embed is not None:
        payload["embeds"] = [embed]
    if png is not None:
        base = embed if embed is not None else {"title": title, "color": 0x3B82F6}
        payload["embeds"] = [dict(base, image={"url": "attachment://stats.png"})]
        files.append(("stats.png", png))
    try:
        strip = loot_icon_strip(embed)
    except Exception as exc:  # icon rendering must never prevent sending the original report
        log(f"Discord loot artwork: {type(exc).__name__}")
        strip = None
    if strip is not None:
        heading, artwork = strip
        payload.setdefault("embeds", []).append({"title": heading,
            "color": embed.get("color", 0xA855F7), "image": {"url": "attachment://loot-icons.png"}})
        files.append(("loot-icons.png", artwork))
    if not files:
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
    else:
        boundary = uuid.uuid4().hex
        chunks = [(f"--{boundary}\r\n"
                   'Content-Disposition: form-data; name="payload_json"\r\n'
                   "Content-Type: application/json\r\n\r\n").encode(),
                  json.dumps(payload).encode("utf-8"), b"\r\n"]
        for i, (filename, data) in enumerate(files):
            chunks.extend([(f"--{boundary}\r\n"
                           f'Content-Disposition: form-data; name="files[{i}]"; filename="{filename}"\r\n'
                           "Content-Type: image/png\r\n\r\n").encode(), data, b"\r\n"])
        chunks.append(f"--{boundary}--\r\n".encode())
        body = b"".join(chunks)
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    headers["User-Agent"] = "thebums-macro/1.0"   # Discord rejects the default python user agent
    if settings["webhook"]["use_bot"]:
        headers["Authorization"] = "Bot " + settings["webhook"]["bot_token"].strip()
    try:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=WEBHOOK_TIMEOUT):
            return True, "Sent"
    except urllib.error.HTTPError as e:
        if settings["webhook"]["use_bot"] and e.code in (401, 403, 404):
            return False, {401: "Discord rejected the bot token (401)",
                           403: "The bot can't write in that channel (403): give it View Channel, "
                                "Send Messages and Attach Files",
                           404: "Channel not found (404): check the channel ID"}[e.code]
        return False, f"Discord answered {e.code} {e.reason}"
    except (urllib.error.URLError, OSError, ValueError) as e:
        return False, f"Could not reach Discord: {e}"


def notify_async(text):
    """Send a webhook message in the background (never slows the macro down)."""
    if not webhook_url():
        return

    def work():
        ok, msg = post_webhook(text)
        if not ok:
            log(f"Discord: {msg}")
    threading.Thread(target=work, daemon=True).start()


def is_game_disconnect(reason):
    """Only genuine on-screen disconnections, never manual !reconnect or a failsafe."""
    reason = str(reason).lower()
    return ('disconnect image' in reason or 'reconnect button detected' in reason
            or 'leave dialog' in reason or 'leave-only disconnect' in reason
            or 'universal disconnect' in reason)


def notify_disconnect_once(reason):
    """Notify once per detected disconnect episode, on both reconnect routes.

    The latch is reset only after a successful recovery (or a new run), not
    after a failed retry. A missing Discord connection never blocks recovery.
    """
    if not is_game_disconnect(reason) or state.get('disconnect_alert_sent'):
        return
    state['disconnect_alert_sent'] = True
    if not webhook_url():
        return
    message = ('Roblox disconnected. Auto Reconnect is attempting to restore the game.'
               if settings['reconnect'].get('enabled') else
               'Roblox disconnected. Auto Reconnect is turned off.')

    def work():
        ok, msg = post_webhook(message, ping=False, disconnect_ping=True)
        if not ok:
            log('Discord disconnect alert: ' + msg)
    threading.Thread(target=work, daemon=True).start()


# ------------------------- Discord bot: !commands -------------------------
# The bot reads the channel with plain HTTPS requests (no extra library): every BOT_POLL_SECONDS it
# asks for the messages that are newer than the last one it has seen. Needs "Message Content Intent"
# turned on for the bot in the Discord developer portal. Only the user IDs typed in Settings may use it.
BOT_PREFIX = "!"
BOT_POLL_SECONDS = 2.0
BOT_COMMANDS_TEXT = "!start  !pause  !resume  !stop  !reconnect  !screenshot  !stats  !status  !help"
_bot = {"stop": None, "sig": None}


def bot_allowed_ids():
    """The Discord user IDs that may give commands (the User ID box; several separated by commas)."""
    raw = settings["webhook"]["user_id"]
    return {p for p in re.split(r"[,\s]+", raw.strip()) if p.isdigit()}


def _bot_api_get(path, token):
    req = urllib.request.Request(DISCORD_API + path, method="GET", headers={
        "Authorization": "Bot " + token, "User-Agent": "thebums-macro/1.0"})
    with urllib.request.urlopen(req, timeout=WEBHOOK_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8") or "[]")


def _bot_say(text, png=None, title="thebums"):
    ok, msg = post_webhook(text, png=png, ping=False, title=title)
    if not ok:
        log(f"Discord bot: {msg}")


def _bot_status_text():
    st, res, _loot = counters()
    if not running():
        phase = "Not running"
    elif state["quit"]:
        phase = "Stopping"
    elif state["paused"]:
        phase = "Paused"
    else:
        phase = str(state["phase_status"]).capitalize()
    return (f"{phase}  -  missions: {st['missions']}, completed: {res['completed']}, "
            f"failed: {res['failed']}")


def _bot_run(cmd):
    """Run one command (in its own thread, so a slow screenshot never blocks the listener)."""
    try:
        if cmd == "start":
            if running() and not state["quit"]:
                request_start()
                _bot_say("The macro is already running. " + _bot_status_text())
            else:
                request_start()
                _bot_say("Starting the macro...")
        elif cmd == "pause":
            if not running():
                _bot_say("The macro isn't running.")
            else:
                toggle_pause()
                _bot_say("Paused." if state["paused"] else "Resumed.")
        elif cmd == "resume":
            if running() and state["paused"]:
                toggle_pause()
                _bot_say("Resumed.")
            else:
                _bot_say("The macro isn't paused.")
        elif cmd == "stop":
            if running():
                request_stop()
                _bot_say("Stopping the macro...")
            else:
                _bot_say("The macro isn't running.")
        elif cmd in ("screenshot", "ss", "screen"):
            png = cv2.imencode(".png", grab_roblox())[1].tobytes()
            _bot_say("", png=png, title="Screenshot")
        elif cmd in ("stats", "graph"):
            ok, msg = send_stats_graph("Stats", partial=True)
            if not ok:
                _bot_say(f"Could not send the stats: {msg}")
        elif cmd == "status":
            _bot_say(_bot_status_text())
        elif cmd == "reconnect":
            if not running():
                _bot_say("The macro isn't running.")
            elif _disconnect_template is None:
                missing = reconnect_missing()
                _bot_say("Reconnect is off. " + ("Still needed: " + ", ".join(missing) + "."
                                                 if missing else "Turn it on in Recovery > Reconnect."))
            elif state.get("reconnecting"):
                _bot_say("Already reconnecting.")
            else:
                state["rc_request"] = True
                _bot_say("Reconnecting: closing Roblox, rejoining and clicking through the lobby...")
        elif cmd in ("help", "commands"):
            _bot_say("Commands: " + BOT_COMMANDS_TEXT)
    except Exception as e:  # noqa: BLE001
        log(f"Discord bot: command '{cmd}' failed: {type(e).__name__}: {e}")


def _bot_handle(msg, warned):
    author = msg.get("author") or {}
    if author.get("bot"):
        return
    text = (msg.get("content") or "").strip()
    if not text:
        if not warned.get("empty") and not msg.get("attachments") and not msg.get("embeds"):
            warned["empty"] = True
            log("Discord bot: the messages arrive empty - turn on 'Message Content Intent' "
                "for the bot in the Discord developer portal")
        return
    if not text.startswith(BOT_PREFIX):
        return
    parts = text[len(BOT_PREFIX):].split()
    if not parts:
        return
    cmd = parts[0].lower()
    allowed = bot_allowed_ids()
    if str(author.get("id")) not in allowed:
        if not allowed and not warned.get("noid"):
            warned["noid"] = True
            _bot_say("Commands are off: type your Discord user ID in thebums > Settings > Discord first.")
        return
    threading.Thread(target=_bot_run, args=(cmd,), daemon=True).start()


def _bot_loop(stop, token, channel):
    last, warned, down = None, {}, False
    while not stop.is_set():
        wait_s = BOT_POLL_SECONDS
        try:
            if last is None:     # first look: remember the newest message, don't run old commands
                first = _bot_api_get(f"/channels/{channel}/messages?limit=1", token)
                last = max((int(m["id"]) for m in first), default=0)
                log(f"Discord bot: listening for commands ({BOT_COMMANDS_TEXT})")
            else:
                msgs = _bot_api_get(f"/channels/{channel}/messages?after={last}&limit=20", token)
                for m in sorted(msgs, key=lambda m: int(m["id"])):
                    last = max(last, int(m["id"]))
                    _bot_handle(m, warned)
            down = False
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                why = {401: "the token was rejected (401)",
                       403: "the bot can't read that channel (403): give it View Channel + Read Message History",
                       404: "channel not found (404)"}[e.code]
                log(f"Discord bot: {why} - check Settings > Discord")
                return
            if e.code == 429:
                try:
                    wait_s = min(30.0, float(json.loads(e.read().decode("utf-8")).get("retry_after", 5)))
                except Exception:  # noqa: BLE001
                    wait_s = 5.0
            elif not down:
                down = True
                log(f"Discord bot: Discord answered {e.code} {e.reason}")
        except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as e:
            if not down:
                down = True
                log(f"Discord bot: could not reach Discord ({e})")
        stop.wait(wait_s)


def bot_restart():
    """Start / stop / restart the command listener so it matches the Discord settings."""
    wh = settings["webhook"]
    sig = (bool(wh["use_bot"]), wh["bot_token"].strip(), wh["channel_id"].strip())
    if sig == _bot["sig"]:
        return
    _bot["sig"] = sig
    if _bot["stop"] is not None:
        _bot["stop"].set()
        _bot["stop"] = None
    if bot_ready():
        stop = threading.Event()
        _bot["stop"] = stop
        threading.Thread(target=_bot_loop, args=(stop, sig[1], sig[2]), daemon=True).start()


def loot_parts(found):
    """['1 scroll', '2 fragments (body, defence)', '1 serum (attack)'] for the kinds in `found`."""
    parts = []
    raid = raid_counting()
    if "scroll" in found and not raid:
        parts.append("1 scroll")
    if "attack_vessel" in found:
        parts.append("1 Primordial Devil vessel")
    elif "vessel" in found and raid:
        parts.append("1 Scarlet Blossom" if settings["family"] == "Female Raid" else "1 vessel")
    if settings["family"] == "Female Raid":
        parts.extend("1 " + FEMALE_LOOT_NAMES[k] for k in FEMALE_LOOT_KINDS if k in found)
    frags = [k for k in FRAGMENT_KINDS if k in found]
    if frags:
        parts.append(f"{len(frags)} fragment{'s' if len(frags) != 1 else ''} ({', '.join(frags)})")
    serums = [k.replace("_serum", "") for k in SERUM_KINDS if k in found]
    if serums:
        parts.append(f"{len(serums)} serum{'s' if len(serums) != 1 else ''} ({', '.join(serums)})")
    return parts


LOOT_PINK = 0xF472B6      # the embed colour when any tracked loot dropped


# Custom Discord emojis (from another server: needs "Use External Emojis" for @everyone in the channel).
LOOT_EMOJI = {"scroll": "<:scroll:1502824781207310346>", "body": "<:body:1566849647677407352>",
              "defence": "<:defence:1566849590752186480>",
              "offence": "<:offence:1566849540211089428>",
              "support": "<:support:1566849487173849188>",
              "fragments": "<:fragments:1566862673713438851>",
              "vessel": "<:ScarletBlossomVessel:1566848731134034172>",
              # No existing public Discord emoji ID for the supplied Primordial Devil icon.
              # Bot mode uploads the exact supplied local image; webhook mode shows its name.
              "attack_vessel": "",
              # Default Female Raid Discord emojis supplied by the maintainer.
              "crystal_necklace": "<:CrystalNecklace:1502942898407211038>",
              "female_scars": "<:FemaleScars:1503127616817725712>",
              "female_shard": "<:FemaleShard:1503147041470152764>",
              "attack_serum": "<:AttackSerum:1566849853684715661>",
              "armor_serum": "<:ArmoredSerum:1566849901071962163>",
              "female_serum": "<:FemaleSerum:1566849755076759693>",
              "beast_serum": "<:BeastSerum:1566849940641292499>",
              "colossal_serum": "<:ColossalSerum:1566849808508002354>",
              "serums": "<:SerumBag:1566875481523884305>"}


# Bot mode: a bot can only show another server's emojis when it is in that server AND has "Use External
# Emojis", which is why they showed as plain :name: text. So the bot gets its own copies instead
# ("application emojis", owned by the bot, usable in every server it is in): the pictures are fetched from
# Discord's CDN by the ids above and uploaded once; later runs find them by name and reuse them.
_app_emoji = {"token": None, "map": {}, "retry": 0.0, "done": False}
_app_emoji_lock = threading.Lock()
EMOJI_PREFIX = "thebums_"


def _discord_call(method, path, token, payload=None):
    """One authenticated JSON call to the Discord API (waits out a 429 once or twice)."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": "Bot " + token, "User-Agent": "thebums-macro/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    for _ in range(3):
        try:
            req = urllib.request.Request(DISCORD_API + path, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=WEBHOOK_TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            try:
                delay = float(json.loads(e.read().decode("utf-8")).get("retry_after", 1))
            except (ValueError, OSError):
                delay = 1.0
            time.sleep(min(10.0, max(0.2, delay)))
    raise OSError("Discord rate limit")


def bot_emoji_map():
    """{loot key: '<:thebums_key:id>'} for the bot's own emojis (created on first use). Keys that could
    not be made are missing; a failed try is repeated after 5 minutes."""
    token = settings["webhook"]["bot_token"].strip()
    with _app_emoji_lock:
        c = _app_emoji
        if c["token"] != token:
            c.update(token=token, map={}, retry=0.0, done=False)
        if c["done"] or time.time() < c["retry"] or not token:
            return dict(c["map"])
        c["retry"] = time.time() + 300
        try:
            app_id = _discord_call("GET", "/applications/@me", token)["id"]
            have = _discord_call("GET", f"/applications/{app_id}/emojis", token).get("items", [])
            ids = {e["name"]: e["id"] for e in have}
        except Exception as exc:  # noqa: BLE001
            log(f"Discord bot emojis: could not read the bot's emojis ({type(exc).__name__}: {exc})")
            return dict(c["map"])
        for key, markup in LOOT_EMOJI.items():
            # Aggregate icons provided by The Bums replace the originals only for these two totals.
            # Other item emojis retain their existing source images.
            female_icon = key in FEMALE_LOOT_NAMES
            custom = female_icon or key in ("fragments", "serums", "attack_vessel")
            name = (EMOJI_PREFIX + ("scarlet_blossom" if key == "vessel" else key)
                    if female_icon else (EMOJI_PREFIX + ("gold_fragments_v6" if key == "fragments"
                                    else "red_serums_v6" if key == "serums"
                                    else "primordial_evil_v10")) if custom else EMOJI_PREFIX + key)
            try:
                if name not in ids:
                    if custom:
                        image_file = (("emoji_scarlet_blossom.png" if key == "vessel" else "emoji_" + key + ".png")
                                      if female_icon else ("primordial_devil.png" if key == "attack_vessel"
                                      else "emoji_" + key + ".png"))
                        with open(asset_path(image_file), "rb") as pic:
                            img = pic.read()
                    else:
                        src = re.match(r"<a?:\w+:(\d+)>", markup).group(1)
                        req = urllib.request.Request(
                            f"https://cdn.discordapp.com/emojis/{src}.png?size=128",
                            headers={"User-Agent": "thebums-macro/1.0"})
                        with urllib.request.urlopen(req, timeout=WEBHOOK_TIMEOUT) as r:
                            img = r.read()
                    made = _discord_call("POST", f"/applications/{app_id}/emojis", token, {
                        "name": name, "image": "data:image/png;base64," + base64.b64encode(img).decode()})
                    ids[name] = made["id"]
                c["map"][key] = f"<:{name}:{ids[name]}>"
            except Exception as exc:  # noqa: BLE001
                log(f"Discord bot emojis: {key} not made ({type(exc).__name__}: {exc})")
        c["done"] = len(c["map"]) == len(LOOT_EMOJI)
        return dict(c["map"])


def loot_emoji(key):
    """The emoji text for a loot kind: the original custom emoji for a webhook, the bot's own copy in bot
    mode ('' when that copy is not available, so no broken :name: text shows up)."""
    if settings["webhook"]["use_bot"]:
        return bot_emoji_map().get(key, "")
    # An incoming webhook cannot register a PNG as an emoji. Use an explicitly
    # configured server emoji ID when available; otherwise send the local artwork.
    names = {"vessel": "ScarletBlossom", "attack_vessel": "PrimordialDevil",
             "crystal_necklace": "CrystalNecklace", "female_scars": "FemaleScars",
             "female_shard": "FemaleShard"}
    configured = settings["webhook"].get("loot_emoji_ids", {})
    if key in names and isinstance(configured, dict):
        raw = str(configured.get(key, "")).strip()
        match = re.fullmatch(r"([0-9]{17,20})|<a?:[A-Za-z0-9_]+:([0-9]{17,20})>", raw)
        if match:
            emoji_id = match.group(1) or match.group(2)
            if int(emoji_id) > 0:
                return f"<:{names[key]}:{emoji_id}>"
    return LOOT_EMOJI.get(key, "")


def loot_name(kind):
    """Human-readable item names for status messages and Discord reports."""
    if kind in FEMALE_LOOT_KINDS or (kind == "vessel" and settings["family"] == "Female Raid"):
        return FEMALE_LOOT_NAMES[kind]
    return {"attack_vessel": "Primordial Devil", "attack_serum": "Attack Serum"}.get(
        kind, kind.replace("_", " ").capitalize())


def mission_embed(result, found, mission_seconds=None):
    """The stats shown in Discord after every mission / raid, laid out like the app's stat cards
    (a screenshot is attached below them). Only the loot that can drop is shown:
    missions -> fragments, scrolls, serums totals, then each fragment and serum;
    Female Raid -> vessels, female serum, each fragment."""
    kind = result[0] if result else None
    stats, _results, loot = counters()
    raid = raid_counting()
    word = "Raid" if raid else "Mission"
    family=custom_effective_family() if settings["family"].startswith("custom:") else settings["family"]
    attack_raid = family in ATTACK_FAMILIES
    main_item = "attack_vessel" if attack_raid else ("vessel" if raid else "scroll")
    serum_kinds = (("attack_serum",) if attack_raid else ("female_serum",)) if raid else SERUM_KINDS
    snap = snapshot()
    done = snap["completed"] + snap["failed"]
    rate = f"{100 * snap['completed'] // done}%" if done else "-"
    female_items = FEMALE_LOOT_KINDS if family == "Female Raid" else ()
    got = [f"{loot_emoji(k)} {loot_name(k)}".strip()
           for k in (((main_item,) + female_items + serum_kinds + FRAGMENT_KINDS) if raid
                     else ((main_item,) + FRAGMENT_KINDS + serum_kinds)) if k in found]
    run = fmt_time(time.time() - report["t0"]) if report["t0"] else "--:--"
    length = fmt_time(mission_seconds) if mission_seconds else "--:--"
    head = {"completed": "Completed", "failed": "Failed"}.get(kind, "Unknown" if raid else "Result not detected")

    def field(name, value=""):
        return {"name": name, "value": value or "​", "inline": True}

    def emo(k, name=None):   # a loot count with its emoji, like the app's coloured dots
        return field(name or k.upper(), f"{loot_emoji(k)} **{loot.get(k, 0)}**".strip())
    if raid:   # Raid-specific Vessel and Serum, then the 4 fragments
        loot_fields = [emo(main_item, "PRIMORDIAL DEVIL" if attack_raid else
                           "SCARLET BLOSSOM" if female_items else "VESSELS"),
                       emo("attack_serum", "ATTACK SERUM") if attack_raid
                       else emo("female_serum", "FEMALE SERUM"),
                       *(emo(k) for k in FRAGMENT_KINDS),
                       *(emo(k, FEMALE_LOOT_NAMES[k].upper()) for k in female_items)]
    else:
        loot_fields = [field("FRAGMENTS", f"{loot_emoji('fragments')} **{snap['fragments']}**"),
                       emo("scroll", ui_word("scrolls").upper()),
                       field("SERUMS", f"{loot_emoji('serums')} **{snap['serums']}**"),
                       # below the totals: each fragment, then each serum (9 = 3 full rows)
                       *(emo(k) for k in FRAGMENT_KINDS),
                       *(emo(k, k.split("_")[0].upper()) for k in SERUM_KINDS)]
    return {
        "author": {"name": "The Bums"},
        "title": f"{word} #{stats['missions']}  ·  {head}",
        # purple completed, red failed, grey otherwise
        "color": {"completed": 0xA855F7, "failed": 0xF87171}.get(kind, 0x7A8398),
        "description": "**LOOT**  " + ("   ".join(got) if got else f"nothing this {word.lower()}"),
        "fields": [field(ui_word("missions").upper(), f"**{stats['missions']}**"),
                   field("COMPLETED", f"🟣 **{snap['completed']}**"),
                   field("FAILED", f"🔴 **{snap['failed']}**"),
                   field("SUCCESS RATE", f"**{rate}**"),
                   field(ui_word("mission_time").upper(), f"`{length}`"),
                   field("RUN TIME", f"`{run}`"),
                   *loot_fields],
        "footer": {"text": "thebums  ·  by The Bums"},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


# ---------------- Background Mode (Windows, opt-in Beta) ------------------
# This is deliberately a separate backend. Standard Mode never uses GDI/window
# messages, and a failed Beta operation must NEVER send input to another app.
# Windows messages are experimental with Roblox raw input; a successful queue
# operation does not prove that Roblox consumed the game action.
class BackgroundModeUnavailable(RuntimeError):
    pass


def _bg_win_vk(name):
    """Convert configured game keys to Win32 virtual keys; unknown keys fail closed."""
    key = str(name).strip().lower().replace(' ', '')
    names = {'space': 0x20, 'enter': 0x0d, 'return': 0x0d,
             'tab': 0x09, 'esc': 0x1b, 'escape': 0x1b,
             'ctrl': 0x11, 'control': 0x11, 'ctrlleft': 0xa2, 'ctrlright': 0xa3,
             'shift': 0x10, 'shiftleft': 0xa0, 'shiftright': 0xa1,
             'alt': 0x12, 'altleft': 0xa4, 'altright': 0xa5,
             'up': 0x26, 'down': 0x28, 'left': 0x25, 'right': 0x27,
             'backspace': 0x08, 'delete': 0x2e}
    if key in names:
        return names[key]
    if len(key) == 1 and key in 'abcdefghijklmnopqrstuvwxyz0123456789':
        return ord(key.upper())
    if key.startswith('f') and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return 0x6f + int(key[1:])
    if key.startswith('num') and len(key) == 4 and key[3:].isdigit():
        return 0x60 + int(key[3:])
    raise BackgroundModeUnavailable('Background Beta cannot map game key: ' + key)


def _bg_mouse_lparam(x, y):
    return (int(x) & 0xffff) | ((int(y) & 0xffff) << 16)


class _BackgroundWgcFrames:
    """Read-only, window-scoped WGC frames. No disk writes or game input.

    The callback runs on the capture library's thread and owns the copy of the
    pixel data. We never expose the native frame buffer beyond its callback.
    """
    def __init__(self, hwnd):
        if windows_capture is None:
            raise BackgroundModeUnavailable('Windows Graphics Capture library is not installed')
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._frame = None
        self._updated = 0.0
        self._closed = False
        self._error = None
        self._control = None
        capture = windows_capture.WindowsCapture(
            window_hwnd=int(hwnd), cursor_capture=False, draw_border=False,
            minimum_update_interval=100)

        @capture.event
        def on_frame_arrived(frame, _control):
            try:
                pixels = frame.frame_buffer
                if pixels.ndim != 3 or pixels.shape[2] < 3:
                    raise ValueError('WGC returned an unsupported pixel format')
                bgr = np.ascontiguousarray(pixels[:, :, :3])
                with self._lock:
                    self._frame = bgr
                    self._updated = time.monotonic()
                self._ready.set()
            except Exception as exc:
                with self._lock:
                    self._error = f'{type(exc).__name__}: {exc}'
                self._ready.set()

        @capture.event
        def on_closed():
            with self._lock:
                self._closed = True
            self._ready.set()

        self._control = capture.start_free_threaded()

    def latest(self, timeout=2.0, max_age=5.0):
        self._ready.wait(timeout)
        with self._lock:
            if self._error:
                raise BackgroundModeUnavailable('WGC capture failed: ' + self._error)
            if self._closed:
                raise BackgroundModeUnavailable('WGC window capture session closed')
            if self._frame is None:
                raise BackgroundModeUnavailable('No WGC frame received from Roblox')
            if time.monotonic() - self._updated > max_age:
                raise BackgroundModeUnavailable('WGC Roblox frames stopped updating')
            return self._frame

    def stop(self):
        control, self._control = self._control, None
        if control is not None:
            try:
                control.stop()
            except Exception:
                pass


class _BackgroundRobloxWindow:
    """Pinned Win32 Roblox target, client-only capture and client-scoped messages.

    PrintWindow is best-effort for DirectX games. Invalid/black captures and
    unsupported inputs raise instead of degrading to desktop input.
    """
    def __init__(self):
        if not IS_WIN:
            raise BackgroundModeUnavailable('Background Beta is Windows-only')
        from ctypes import wintypes as wt
        self.wt = wt
        self.u = ctypes.WinDLL('user32', use_last_error=True)
        self.gdi = ctypes.WinDLL('gdi32', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.hwnd = None
        self.pointer = None      # client-relative location; never read other apps' cursor
        self.last_capture_at = 0.0
        self.lock = threading.RLock()
        self._wgc = None
        self._wgc_hwnd = None
        self._pw_signature = None
        self._pw_unchanged_since = None
        self.capture_engine_name = 'WGC' if windows_capture is not None else 'PrintWindow (fallback)'
        ptr = ctypes.c_void_p
        self.u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        self.u.FindWindowW.restype = ptr
        for name in ('IsWindow', 'IsIconic'):
            getattr(self.u, name).argtypes = [ptr]
            getattr(self.u, name).restype = ctypes.c_int
        self.u.GetForegroundWindow.restype = ptr
        self.u.GetWindowRect.argtypes = [ptr, ctypes.POINTER(wt.RECT)]
        self.u.GetWindowRect.restype = ctypes.c_int
        self.u.GetClientRect.argtypes = [ptr, ctypes.POINTER(wt.RECT)]
        self.u.GetClientRect.restype = ctypes.c_int
        self.u.ClientToScreen.argtypes = [ptr, ctypes.POINTER(wt.POINT)]
        self.u.ClientToScreen.restype = ctypes.c_int
        self.u.ScreenToClient.argtypes = [ptr, ctypes.POINTER(wt.POINT)]
        self.u.ScreenToClient.restype = ctypes.c_int
        self.u.PostMessageW.argtypes = [ptr, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        self.u.PostMessageW.restype = ctypes.c_int
        self.u.GetWindowThreadProcessId.argtypes = [ptr, ctypes.POINTER(wt.DWORD)]
        self.u.GetWindowThreadProcessId.restype = wt.DWORD
        self.kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        self.kernel.OpenProcess.restype = ptr
        self.kernel.QueryFullProcessImageNameW.argtypes = [ptr, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        self.kernel.QueryFullProcessImageNameW.restype = wt.BOOL
        self.kernel.CloseHandle.argtypes = [ptr]
        self.kernel.CloseHandle.restype = wt.BOOL
        self.u.PrintWindow.argtypes = [ptr, ptr, ctypes.c_uint]
        self.u.PrintWindow.restype = ctypes.c_int
        self.gdi.CreateCompatibleDC.argtypes = [ptr]
        self.gdi.CreateCompatibleDC.restype = ptr
        self.gdi.CreateDIBSection.argtypes = [ptr, ptr, ctypes.c_uint, ctypes.POINTER(ptr), ptr, ctypes.c_uint]
        self.gdi.CreateDIBSection.restype = ptr
        self.gdi.SelectObject.argtypes = [ptr, ptr]
        self.gdi.SelectObject.restype = ptr
        self.gdi.DeleteObject.argtypes = [ptr]
        self.gdi.DeleteObject.restype = ctypes.c_int
        self.gdi.DeleteDC.argtypes = [ptr]
        self.gdi.DeleteDC.restype = ctypes.c_int

    def _is_roblox_process(self, hwnd):
        pid = self.wt.DWORD()
        if not self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
            return False
        process = self.kernel.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
        if not process:
            return False
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = self.wt.DWORD(len(buf))
            if not self.kernel.QueryFullProcessImageNameW(process, 0, buf, ctypes.byref(size)):
                return False
            return os.path.basename(buf.value).lower() == 'robloxplayerbeta.exe'
        finally:
            self.kernel.CloseHandle(process)

    def bind(self):
        with self.lock:
            if self.hwnd and self.u.IsWindow(self.hwnd) and self._is_roblox_process(self.hwnd):
                return self.hwnd
            candidate = self.u.FindWindowW(None, 'Roblox')
            if not candidate or not self._is_roblox_process(candidate):
                self.hwnd = None
                self.pointer = None
                raise BackgroundModeUnavailable('RobloxPlayerBeta.exe window is not available')
            self.close()
            self.hwnd = candidate
            self.pointer = None
            self.last_capture_at = 0.0
            self._pw_signature = None
            self._pw_unchanged_since = None
            return candidate

    def geometry(self):
        hwnd = self.bind()
        if self.u.IsIconic(hwnd):
            raise BackgroundModeUnavailable('Minimized Roblox cannot be controlled reliably')
        rect = self.wt.RECT()
        pos = self.wt.POINT(0, 0)
        if not self.u.GetClientRect(hwnd, ctypes.byref(rect)) or not self.u.ClientToScreen(hwnd, ctypes.byref(pos)):
            raise BackgroundModeUnavailable('Could not read Roblox client geometry')
        width, height = int(rect.right), int(rect.bottom)
        if width < 200 or height < 200:
            raise BackgroundModeUnavailable('Roblox client is too small for template detection')
        return {'left': int(pos.x), 'top': int(pos.y), 'width': width, 'height': height}

    def unfocused(self):
        return self.bind() != self.u.GetForegroundWindow()

    def _post(self, message, wparam, lparam):
        self.geometry()       # revalidate HWND/process/minimized before EVERY action
        # Queueing WM_* is not proof of delivery. Require an actual, recent
        # client-only capture before attempting any unfocused game action.
        if self.unfocused() and time.monotonic() - self.last_capture_at > 2.0:
            self.capture()
        if not self.u.PostMessageW(self.hwnd, message, wparam, lparam):
            raise BackgroundModeUnavailable('Roblox did not accept a window message')

    def key(self, name, down):
        with self.lock:
            vk = _bg_win_vk(name)
            # WM_KEYDOWN / WM_KEYUP; scan code and previous-state flag where applicable
            scan = int(self.u.MapVirtualKeyW(vk, 0)) & 0xff
            lparam = 1 | (scan << 16) | (0 if down else (3 << 30))
            self._post(0x0100 if down else 0x0101, vk, lparam)

    def move_to_screen(self, x, y):
        with self.lock:
            self.geometry()
            pt = self.wt.POINT(int(x), int(y))
            if not self.u.ScreenToClient(self.hwnd, ctypes.byref(pt)):
                raise BackgroundModeUnavailable('Screen-to-client mapping failed')
            area = self.geometry()
            # Never reuse a screen-coordinate match from an earlier capture if
            # the user moved/resized Roblox before the click. Capturing again
            # lets the existing detector recompute a fresh position.
            captured = _capture_rect if _adaptive_run_enabled else None
            if (_background_run_enabled and self.unfocused() and captured and
                    any(int(captured[k]) != int(area[k]) for k in
                        ('left', 'top', 'width', 'height'))):
                raise BackgroundModeUnavailable('Roblox window moved/resized after recognition')
            if not (0 <= pt.x < area['width'] and 0 <= pt.y < area['height']):
                raise BackgroundModeUnavailable('Background click falls outside Roblox client')
            self.pointer = (int(pt.x), int(pt.y))
            self._post(0x0200, 0, _bg_mouse_lparam(*self.pointer))

    def move_relative(self, dx, dy):
        # Two-pixel mouse nudge before a UI click is supported; camera turning
        # through raw/relative mouse input is NOT supported by window messages.
        with self.lock:
            if abs(int(dx)) > 2 or abs(int(dy)) > 2:
                raise BackgroundModeUnavailable('Relative camera movement needs Roblox focus')
            if self.pointer is None:
                raise BackgroundModeUnavailable('Background mouse position has not been set')
            area = self.geometry()
            x = max(0, min(area['width'] - 1, self.pointer[0] + int(dx)))
            y = max(0, min(area['height'] - 1, self.pointer[1] + int(dy)))
            self.pointer = (x, y)
            self._post(0x0200, 0, _bg_mouse_lparam(x, y))

    def click(self, button='left'):
        with self.lock:
            if self.pointer is None:
                raise BackgroundModeUnavailable('Background click has no validated target point')
            which = str(button).lower()
            if which not in ('left', 'right'):
                raise BackgroundModeUnavailable('Unsupported background mouse button: ' + which)
            lparam = _bg_mouse_lparam(*self.pointer)
            self._post(0x0201 if which == 'left' else 0x0204,
                       1 if which == 'left' else 2, lparam)
            self._post(0x0202 if which == 'left' else 0x0205, 0, lparam)

    def close(self):
        """Release optional native capture resources on Stop/window change."""
        session, self._wgc = self._wgc, None
        self._wgc_hwnd = None
        if session is not None:
            session.stop()

    def _wgc_client_frame(self, frame, area):
        """Crop a window-wide WGC image to the actual game *client* pixels.

        Cropping based on an unverified title-bar offset is unsafe: recognition
        would silently shift click coordinates. Accept only matched Win32/DWM
        window dimensions (or an already-client-sized frame).
        """
        height, width = area['height'], area['width']
        fh, fw = frame.shape[:2]
        if (fh, fw) == (height, width):
            return frame
        bounds = []
        rect = self.wt.RECT()
        if self.u.GetWindowRect(self.hwnd, ctypes.byref(rect)):
            bounds.append((int(rect.left), int(rect.top),
                           int(rect.right), int(rect.bottom)))
        try:
            dwm = ctypes.WinDLL('dwmapi', use_last_error=True)
            dwm.DwmGetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                                  ctypes.c_void_p, ctypes.c_uint]
            dwm.DwmGetWindowAttribute.restype = ctypes.c_int
            r = self.wt.RECT()
            # DWMWA_EXTENDED_FRAME_BOUNDS (9) removes invisible resize borders.
            if dwm.DwmGetWindowAttribute(self.hwnd, 9, ctypes.byref(r),
                                         ctypes.sizeof(r)) == 0:
                bounds.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
        except (AttributeError, OSError):
            pass
        for left, top, right, bottom in bounds:
            if abs((right-left)-fw) > 2 or abs((bottom-top)-fh) > 2:
                continue
            x, y = area['left']-left, area['top']-top
            if 0 <= x <= fw-width and 0 <= y <= fh-height:
                return frame[y:y+height, x:x+width]
        raise BackgroundModeUnavailable(
            f'WGC image {fw}x{fh} cannot be aligned to Roblox client '
            f'{width}x{height}; refusing inaccurate recognition')

    def _capture_wgc(self, area):
        if self._wgc is None or self._wgc_hwnd != self.hwnd:
            self.close()
            try:
                self._wgc = _BackgroundWgcFrames(self.hwnd)
            except Exception as exc:
                raise BackgroundModeUnavailable('Cannot start WGC Roblox capture: '
                                                + str(exc)) from exc
            self._wgc_hwnd = self.hwnd
        frame = self._wgc_client_frame(self._wgc.latest(), area)
        sample = frame[::max(1, frame.shape[0]//80),
                       ::max(1, frame.shape[1]//80)]
        if sample.max() < 8 or float(sample.std()) < 2.0:
            raise BackgroundModeUnavailable('WGC Roblox frame is blank or uniform')
        self.last_capture_at = time.monotonic()
        return frame

    def capture(self):
        """Read Roblox client pixels via WGC, or legacy PrintWindow if absent.

        Never fall back to screenshots of other windows when Roblox is occluded.
        """
        if windows_capture is not None:
            with self.lock:
                return self._capture_wgc(self.geometry())
        return self._capture_printwindow()

    def _capture_printwindow(self):
        """Legacy client-only PrintWindow; reject blank and frozen renders."""
        with self.lock:
            area = self.geometry()
            width, height = area['width'], area['height']
            class Header(ctypes.Structure):
                _fields_ = [('size', ctypes.c_uint32), ('width', ctypes.c_int32),
                            ('height', ctypes.c_int32), ('planes', ctypes.c_uint16),
                            ('bitcount', ctypes.c_uint16), ('compression', ctypes.c_uint32),
                            ('image_size', ctypes.c_uint32), ('xppm', ctypes.c_int32),
                            ('yppm', ctypes.c_int32), ('used', ctypes.c_uint32),
                            ('important', ctypes.c_uint32)]
            class Info(ctypes.Structure):
                _fields_ = [('header', Header), ('colors', ctypes.c_uint32 * 1)]
            info = Info()
            info.header.size = ctypes.sizeof(Header)
            info.header.width = width
            info.header.height = -height         # top-down BGR(A)
            info.header.planes = 1
            info.header.bitcount = 32
            bits = ctypes.c_void_p()
            dc = self.gdi.CreateCompatibleDC(None)
            if not dc:
                raise BackgroundModeUnavailable('Cannot allocate background capture DC')
            bitmap = None
            old = None
            try:
                bitmap = self.gdi.CreateDIBSection(dc, ctypes.byref(info), 0,
                                                   ctypes.byref(bits), None, 0)
                if not bitmap or not bits.value:
                    raise BackgroundModeUnavailable('Cannot allocate background capture bitmap')
                old = self.gdi.SelectObject(dc, bitmap)
                # PW_CLIENTONLY | PW_RENDERFULLCONTENT; GPU games may ignore these.
                if not self.u.PrintWindow(self.hwnd, dc, 0x00000003):
                    raise BackgroundModeUnavailable('Roblox does not support PrintWindow capture')
                buf = (ctypes.c_ubyte * (width * height * 4)).from_address(bits.value)
                frame = np.ctypeslib.as_array(buf).reshape(height, width, 4)[:, :, :3].copy()
                sample = frame[::max(1, height // 80), ::max(1, width // 80)]
                if sample.max() < 8 or float(sample.std()) < 2.0:
                    raise BackgroundModeUnavailable('Roblox background capture is blank or uniform')
                # PrintWindow can succeed while returning a frozen GPU frame.
                # Treat prolonged byte-identical samples as unusable rather
                # than letting the macro wait forever for a mission icon.
                thumb = cv2.resize(sample, (32, 18), interpolation=cv2.INTER_AREA)
                now = time.monotonic()
                if self._pw_signature is not None and np.array_equal(thumb, self._pw_signature):
                    if self._pw_unchanged_since is not None and now - self._pw_unchanged_since > 8.0:
                        raise BackgroundModeUnavailable('PrintWindow Roblox image has not changed for 8s')
                else:
                    self._pw_signature = thumb
                    self._pw_unchanged_since = now
                self.last_capture_at = now
                return frame
            finally:
                if old:
                    self.gdi.SelectObject(dc, old)
                if bitmap:
                    self.gdi.DeleteObject(bitmap)
                self.gdi.DeleteDC(dc)


_background_run_enabled = False
_background_backend = None


def _background_unfocused():
    if not (IS_WIN and _background_run_enabled):
        return False
    # An uninitialized/failed Beta backend must never send desktop input.
    if _background_backend is None:
        raise BackgroundModeUnavailable('Background Beta target is not initialized')
    return _background_backend.unfocused()


def await_standard_ps_input():
    """Pause the reconnect worker until the user explicitly chooses Standard.

    No keyboard or mouse input is emitted while waiting. Resume is accepted
    only after the pinned Roblox window has focus and the Background switch
    has been disabled in Settings. The switch remains off for the rest of
    this run; it is not silently re-enabled after reconnecting.
    """
    global _background_run_enabled, _adaptive_run_enabled
    if not _background_run_enabled:
        return
    state['background_ps_code_waiting'] = True
    state['paused'] = True
    ev.put(('status', 'paused'))
    notice = ('Auto Reconnect needs Standard Mode to enter your PS Code safely. '
              'In Settings > Roblox, turn off Background Mode, focus Roblox, '
              'then press Resume (F6).')
    log(notice)
    show('Auto Reconnect paused', notice)
    try:
        last_warning = ''
        while True:
            if state['quit']:
                raise SystemExit
            standard_selected = not settings.get('background_mode', False)
            if not standard_selected and not state['paused']:
                state['paused'] = True
                ev.put(('status', 'paused'))
            if standard_selected and not state['paused']:
                try:
                    roblox_focused = (_background_backend is not None
                                      and not _background_backend.unfocused())
                except BackgroundModeUnavailable:
                    roblox_focused = False
                if roblox_focused:
                    # All active keys were released upon entering reconnect.
                    _background_run_enabled = False
                    # Keep this run's client-area capture mode: the templates
                    # were normalized to that geometry at macro startup.
                    # Switching to full-monitor capture here could invalidate
                    # _scale and every remaining recognition/click coordinate.
                    log('Auto Reconnect: Standard input confirmed; client-area recognition preserved')
                    return
                state['paused'] = True
                ev.put(('status', 'paused'))
                warning = 'Bring Roblox to the foreground, then press Resume (F6).'
                if warning != last_warning:
                    log(warning)
                    last_warning = warning
            time.sleep(.15)
    finally:
        state['background_ps_code_waiting'] = False


class _StandardFocusAPI:
    """Reuse the verified Roblox process lookup; fast path checks HWND + PID."""
    def __init__(self):
        self.backend = _BackgroundRobloxWindow()
        self.u = self.backend.u
        self.wt = self.backend.wt
        self.u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        self.u.SetForegroundWindow.restype = self.wt.BOOL
        self.u.GetCursorPos.argtypes = [ctypes.POINTER(self.wt.POINT)]
        self.u.GetCursorPos.restype = self.wt.BOOL
        self.u.WindowFromPoint.argtypes = [self.wt.POINT]
        self.u.WindowFromPoint.restype = ctypes.c_void_p
        self.u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        self.u.GetAncestor.restype = ctypes.c_void_p

    def _pid(self, hwnd):
        pid = self.wt.DWORD()
        if not self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return 0
        return pid.value

    def resolve(self):
        hwnd = self.backend.bind()
        return hwnd, self._pid(hwnd)

    def valid(self, target):
        hwnd, pid = target
        return bool(pid and self.u.IsWindow(hwnd) and not self.u.IsIconic(hwnd)
                    and self._pid(hwnd) == pid)

    def focused(self, target):
        return self.u.GetForegroundWindow() == target[0]

    def recording_focus_state(self, target):
        """Verify the pinned game root and PID; never accept another top-level window."""
        hwnd,pid=target
        if not self.valid(target):
            return 'invalid', f'Roblox HWND={hwnd}, PID={pid} invalid/minimized/changed'
        fg=self.u.GetForegroundWindow()
        if not fg:
            return 'none', f'Win32 foreground=NULL; Roblox HWND={hwnd}, PID={pid}'
        fg_pid=self._pid(fg)
        root=self.u.GetAncestor(fg,2) or fg
        detail=f'foreground HWND={fg}, root={root}, PID={fg_pid}; Roblox HWND={hwnd}, PID={pid}'
        if root==hwnd and fg_pid==pid:
            return 'focused',detail
        return 'other',detail

    def recording_input(self, size):
        from thebums_input import RecordingDesktopInput
        return RecordingDesktopInput(self.u,*size)

    def recording_pointer_at(self,target,x,y):
        pt=self.wt.POINT()
        return bool(self.u.GetCursorPos(ctypes.byref(pt)) and max(abs(pt.x-x),abs(pt.y-y))<=3 and self.pointer_on_target(target))

    def activate(self, target):
        self.u.SetForegroundWindow(target[0])

    def pointer_on_target(self, target):
        pt = self.wt.POINT()
        if not self.u.GetCursorPos(ctypes.byref(pt)):
            return False
        hit = self.u.WindowFromPoint(pt)
        return bool(hit and self.u.GetAncestor(hit, 2) == target[0])


_standard_guard = None
_standard_guard_lock = threading.RLock()


def _guard_standard_input(action):
    """Only active Windows runs may restore focus; never touch idle/settings input."""
    global _standard_guard
    if not IS_WIN or _background_run_enabled or not running():
        return
    while True:
        if state.get('quit'):
            raise SystemExit
        # Preserve ordinary Pause/Resume. Do not activate a window during Pause.
        if state.get('paused'):
            time.sleep(.05)
            continue
        with _standard_guard_lock:
            try:
                if _standard_guard is None:
                    _standard_guard = ForegroundGuard(_StandardFocusAPI())
                restored = _standard_guard.check(action,
                    lambda: state.get('quit') or state.get('paused'),
                    allow_rebind=bool(state.get('reconnecting')))
                if restored:
                    log('Popup protection: Roblox foreground restored')
                return
            except Exception as exc:
                if state.get('quit'):
                    raise SystemExit
                if state.get('paused'):
                    continue
                reason = str(exc) if isinstance(exc, FocusGuardError) else type(exc).__name__
                if state.get('reconnecting') and settings['reconnect'].get('method') == 'image':
                    raise image_rc.ReconnectError('Popup protection: ' + reason) from exc
                message = 'Popup protection: ' + reason + '; stopped to prevent repeated failed runs.'
                state['quit'] = True
                log(message)
                show('Input protection stopped macro', message)
                if settings.get('webhook', {}).get('notify_error', False):
                    notify_async(message)
                raise SystemExit


class _BackgroundInputProxy:
    """Preserve original pydirectinput exactly unless an opt-in run is unfocused."""
    def __init__(self, original):
        self.original = original
        self._held = {}  # (thread id, key) -> delivery path for paired keyUp
        self._lock = threading.RLock()

    # These methods bypass the explicit key/click routing above. In Beta they
    # must NEVER fall through to desktop-wide input by way of __getattr__.
    _UNROUTED_INPUT = frozenset({
        'press', 'write', 'typewrite', 'hotkey', 'mouseDown', 'mouseUp',
        'doubleClick', 'tripleClick', 'scroll', 'hscroll', 'vscroll',
        'dragTo', 'dragRel', 'keyHold', 'mouseDrag',
    })

    def __getattr__(self, name):
        original = getattr(self.original, name)
        if name not in self._UNROUTED_INPUT or not callable(original):
            return original

        def checked(*args, **kwargs):
            if _background_run_enabled:
                raise BackgroundModeUnavailable(
                    'Background Beta blocks desktop-only input method: ' + name)
            return original(*args, **kwargs)
        return checked

    def keyDown(self, key, *args, **kwargs):
        path = 'window' if _background_unfocused() else 'desktop'
        if path == 'desktop':
            _guard_standard_input('key')
        if path == 'window':
            result = _background_backend.key(key, True)
        else:
            result = self.original.keyDown(key, *args, **kwargs)
        with self._lock:
            self._held[(threading.get_ident(), str(key))] = path
        return result

    def keyUp(self, key, *args, **kwargs):
        token = (threading.get_ident(), str(key))
        with self._lock:
            path = self._held.pop(token, None)
            if path is None:  # cleanup may come from a different macro worker
                aliases = [k for k in self._held if k[1] == str(key)]
                if aliases:
                    path = self._held.pop(aliases[0])
        if path == 'window':
            # Matching the keyDown path avoids a stuck key when focus changes.
            if _background_backend is not None:
                return _background_backend.key(key, False)
            return None
        if path == 'desktop':
            # A previously-held desktop key must be released even when focus
            # changes; unlike a new keyDown, a keyUp clears the global hold.
            return self.original.keyUp(key, *args, **kwargs)
        if _background_run_enabled:
            # There was no tracked keyDown. Do not emit stray keyUp events to
            # whatever app is currently in front, especially on startup error.
            return None
        return self.original.keyUp(key, *args, **kwargs)

    def moveTo(self, x=None, y=None, *args, **kwargs):
        if _background_unfocused():
            if x is None or y is None:
                raise BackgroundModeUnavailable('Background mouse requires explicit coordinates')
            return _background_backend.move_to_screen(x, y)
        _guard_standard_input('position')
        return self.original.moveTo(x, y, *args, **kwargs)

    def moveRel(self, dx=0, dy=0, *args, **kwargs):
        if _background_unfocused():
            return _background_backend.move_relative(dx, dy)
        _guard_standard_input('move')
        return self.original.moveRel(dx, dy, *args, **kwargs)

    def click(self, *args, **kwargs):
        if _background_unfocused():
            if args:
                raise BackgroundModeUnavailable('Background click requires a named button')
            return _background_backend.click(kwargs.get('button', 'left'))
        _guard_standard_input('click')
        return self.original.click(*args, **kwargs)


# The adapter is transparent in Standard Mode. Unlike global SendInput, its
# experimental background path never steals focus or moves the user's cursor.
pydirectinput = _BackgroundInputProxy(pydirectinput)


def roblox_area():
    """Screen area inside the Roblox window (below its title bar) as an mss-style dict,
    or None if Roblox isn't open or is minimized."""
    if not IS_WIN:
        return None
    from ctypes import wintypes as wt
    u = ctypes.windll.user32
    u.FindWindowW.argtypes=[wt.LPCWSTR,wt.LPCWSTR];u.FindWindowW.restype=wt.HWND
    u.IsIconic.argtypes=[wt.HWND];u.IsIconic.restype=wt.BOOL
    u.GetClientRect.argtypes=[wt.HWND,ctypes.POINTER(wt.RECT)];u.GetClientRect.restype=wt.BOOL
    u.ClientToScreen.argtypes=[wt.HWND,ctypes.POINTER(wt.POINT)];u.ClientToScreen.restype=wt.BOOL
    hwnd = u.FindWindowW(None, "Roblox")
    rect=wt.RECT();point=wt.POINT(0,0)
    if not (hwnd and not u.IsIconic(hwnd) and u.GetClientRect(hwnd,ctypes.byref(rect))):
        return None
    w,h=int(rect.right-rect.left),int(rect.bottom-rect.top)
    if w<=0 or h<=0 or not u.ClientToScreen(hwnd,ctypes.byref(point)):
        return None
    return {"left":int(point.x),"top":int(point.y),"width":w,"height":h}


def _background_area():
    if _background_run_enabled and _background_backend:
        return _background_backend.geometry()
    return None


def adaptive_capture_area():
    """The Roblox client rectangle if Beta is active, or None for legacy monitor capture.

    Keep the Windows-only branch separate: non-Windows and a missing/minimized
    Roblox window continue using the exact original monitor-based path.
    """
    if not (_adaptive_run_enabled and IS_WIN):
        return None
    # No fallback to a desktop monitor while Background Beta is active.
    if _background_run_enabled:
        return _background_area()
    try:
        area = roblox_area()
        if area and area["width"] >= 200 and area["height"] >= 200:
            return area
    except Exception:  # the fallback must always be safe
        pass
    return None


def frame_to_screen(cx, cy):
    """Map a normalized template match back into absolute desktop coordinates."""
    area = _capture_rect if _adaptive_run_enabled and _capture_rect else _monitor
    if not area:
        raise RuntimeError("Screen capture has not been initialized")
    if _adaptive_run_enabled and IS_WIN and not _background_run_enabled:
        if not compat.geometry_current(area, roblox_area()):
            raise RuntimeError("Adaptive Resolution: Roblox client moved or is unavailable; restart after repositioning")
    return (int(area["left"] + cx * _scale),
            int(area["top"] + cy * _scale))


def capture_mode_description():
    return "Adaptive Roblox client" if _adaptive_run_enabled else "Legacy full monitor"


def grab_roblox():
    """BGR screenshot of the inside of the Roblox window (no title bar, no taskbar); the whole
    monitor if Roblox isn't open or is minimized. At most 1080 tall (Discord upload limit).
    Uses its own mss instance, so it works from any thread and when the macro isn't running."""
    if _background_run_enabled:
        if _background_backend is None:
            raise BackgroundModeUnavailable('Background Beta target is not initialized')
        if _background_backend.unfocused():
            shot = _background_backend.capture()
        else:
            with mss.mss() as sct:
                shot = cv2.cvtColor(np.array(sct.grab(_background_backend.geometry())),
                                    cv2.COLOR_BGRA2BGR)
    else:
        with mss.mss() as sct:
            area = adaptive_capture_area() or pick_monitor(sct.monitors)
            shot = cv2.cvtColor(np.array(sct.grab(area)), cv2.COLOR_BGRA2BGR)
    if shot.shape[0] > 1080:
        f = 1080 / shot.shape[0]
        shot = cv2.resize(shot, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    return shot


def notify_mission_async(result, found, mission_seconds=None, *, shot=None):
    """Attach the verified pre-Retry image, never a new post-click capture."""
    if not webhook_url() or not settings["webhook"]["notify_mission"]:
        return
    if raid_counting():
        run = state.get("grid_mission", 0)
        if state.get("raid_reported_run") == run:
            return
        state["raid_reported_run"] = run
    embed = mission_embed(result, found, mission_seconds)

    review = _grid_review
    mission = state.get("grid_mission", 0)
    reward_family = custom_effective_family() if settings["family"].startswith("custom:") else settings["family"]
    def work():
        from grid114.reward_summary import reward_field
        if review is not None:
            from grid114.reward_preview import preview_field
            try:
                if mission_seconds is not None:
                    time.sleep(.8)  # Discord worker only; allow already-running observer to finish terminal sampling
                    summary=review.snapshot(mission)
                else:summary=None
            except Exception:summary=None
            embed["fields"].append(preview_field(summary, reward_family))
        else:
            field = reward_field(None, reward_family)
            field['name'] = 'REWARD ANALYTICS (BETA)'
            field['value'] = 'Reward Analytics is disabled or unavailable. Enable reward estimates in Settings > Detection before Start.'
            embed['fields'].append(field)
        report_shot = shot
        if report_shot is not None and report_shot.shape[0] > 1080:
            factor = 1080 / report_shot.shape[0]
            report_shot = cv2.resize(report_shot, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
        png = None if report_shot is None else cv2.imencode(".png", report_shot)[1].tobytes()
        ok, msg = post_webhook("", png=png, ping=False, embed=embed)
        if not ok:
            log(f"Discord: {msg}")
    threading.Thread(target=work, daemon=True).start()


def rescue_embed(eliminated, mission_no, mission_seconds=None):
    """Discord embed for the stuck-mission rescue: it started / it worked."""
    timeout = mission_timeout()
    limit = f"{int(timeout // 60)}m {int(timeout % 60):02d}s"
    word = "Raid" if raid_counting() else "Mission"
    low = word.lower()
    if eliminated:
        embed = {
            "title": f"{word} #{mission_no} - Player eliminated",
            "color": 0xA855F7,
            "description": f"The retry button showed up, so the stuck {low} is over: "
                           "the player was **successfully eliminated**.",
        }
        if mission_seconds is not None:
            embed["footer"] = {"text": f"{word} length {fmt_time(mission_seconds)}"}
    else:
        embed = {
            "title": f"{word} #{mission_no} - Stuck {low}",
            "color": 0xFBBF24,
            "description": f"This {low} ran longer than {limit}, so the macro is now "
                           "**trying to eliminate the player** (looking at the ground, then "
                           "clicking until retry shows up).",
        }
    embed["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return embed


def notify_rescue_async(eliminated, mission_no, mission_seconds=None):
    """Send the rescue embed in the background (only if a webhook is set). Mentions you when
    mentions are on and a user ID is set."""
    if not webhook_url():
        return
    embed = rescue_embed(eliminated, mission_no, mission_seconds)

    def work():
        ok, msg = post_webhook("", ping=True, embed=embed)
        if not ok:
            log(f"Discord: {msg}")
    threading.Thread(target=work, daemon=True).start()


# ------------------------- hourly stats graph ---------------------------
report = {"run": 0, "base": None, "hourly": [], "t0": 0.0}


def snapshot():
    _st, results, loot = counters()
    return {"completed": results["completed"], "failed": results["failed"],
            "scrolls": (loot.get("vessel", 0) + loot.get("attack_vessel", 0))
                       if raid_counting() else loot.get("scroll", 0),
            "fragments": sum(loot.get(k, 0) for k in FRAGMENT_KINDS),
            "serums": sum(loot.get(k, 0) for k in SERUM_KINDS)}


def report_rebase():
    """Call after the stats were reset, so the next hour doesn't count negative."""
    report["base"] = snapshot()


def render_graph(hourly, totals, run_seconds, hours=1):
    """Draw the report picture (bars per hour + totals) and return it as PNG bytes."""
    W, H = 960, 830
    BG, CARD, GRID = (23, 16, 13), (34, 23, 19), (56, 40, 34)       # BGR colours
    TEXT, SUB = (242, 233, 230), (152, 131, 122)
    GREEN, RED = (153, 211, 52), (113, 113, 248)
    GOLD, PINK, CYAN = (36, 191, 251), (182, 114, 244), (238, 211, 34)      # scrolls/vessels, fragments, serums
    font = cv2.FONT_HERSHEY_SIMPLEX
    img = np.full((H, W, 3), BG, np.uint8)

    def text(s, x, y, scale=0.55, color=TEXT, thick=1, anchor="l"):
        (tw, _), _ = cv2.getTextSize(s, font, scale, thick)
        if anchor == "c":
            x -= tw // 2
        elif anchor == "r":
            x -= tw
        cv2.putText(img, s, (int(x), int(y)), font, scale, color, thick, cv2.LINE_AA)

    text("thebums  |  stats report", 30, 48, 0.9, TEXT, 2)
    text(time.strftime("%Y-%m-%d %H:%M"), W - 30, 48, 0.55, SUB, 1, "r")
    cv2.rectangle(img, (660, 70), (940, 810), CARD, -1)

    def bar_chart(y1, y2, title, series, empty_text):
        """One panel of bars per interval. series = [(label, key, colour)], one bar each per slot."""
        cv2.rectangle(img, (20, y1), (640, y2), CARD, -1)
        text(title, 40, y1 + 32, 0.6, SUB)
        x = 620                                     # legend, right aligned
        for label, _key, color in reversed(series):
            (tw, _), _ = cv2.getTextSize(label, font, 0.45, 1)
            x -= tw
            text(label, x, y1 + 32, 0.45)
            x -= 18
            cv2.rectangle(img, (x, y1 + 20), (x + 12, y1 + 32), color, -1)
            x -= 16
        bars = hourly[-12:]
        left, right, top_y, bottom_y = 70, 620, y1 + 65, y2 - 50
        peak = max([1] + [h.get(key, 0) for h in bars for _l, key, _c in series])
        step = max(1, -(-peak // 5))
        top = step * -(-peak // step)
        for v in range(0, top + 1, step):
            y = bottom_y - (bottom_y - top_y) * v // top
            cv2.line(img, (left, y), (right, y), GRID, 1)
            text(str(v), left - 10, y + 5, 0.45, SUB, 1, "r")
        if not bars:
            text(empty_text, (left + right) // 2, (top_y + bottom_y) // 2, 0.6, SUB, 1, "c")
            return
        n = len(series)
        slot = (right - left) / len(bars)
        bar_w = int(min(36, slot * 0.8 / n))
        total_w = n * bar_w + (n - 1) * 2
        for i, h in enumerate(bars):
            cx = int(left + slot * (i + 0.5))
            for j, (_label, key, color) in enumerate(series):
                v = h.get(key, 0)
                if v:
                    x1 = cx - total_w // 2 + j * (bar_w + 2)
                    y1b = bottom_y - (bottom_y - top_y) * v // top
                    cv2.rectangle(img, (x1, y1b), (x1 + bar_w, bottom_y), color, -1)
                    text(str(v), x1 + bar_w // 2, y1b - 6, 0.45, TEXT, 1, "c")
            text(time.strftime("%H:%M", time.localtime(h["t"])), cx, bottom_y + 24, 0.45, SUB, 1, "c")

    per = "per hour" if hours == 1 else f"per {hours} hours"
    bar_chart(70, 435, f"{ui_word('missions')} {per}",
              [("Completed", "completed", GREEN), ("Failed", "failed", RED)],
              "No full hour recorded yet")
    bar_chart(445, 810, f"Loot {per}",
              [(ui_word("scrolls"), "scrolls", GOLD), ("Fragments", "fragments", PINK),
               ("Serums", "serums", CYAN)],
              "No full hour recorded yet")

    # --- totals ---
    text("Totals (since reset)", 680, 102, 0.6, SUB)
    done = totals["completed"] + totals["failed"]
    rate = f"{100 * totals['completed'] // done}%" if done else "-"
    rows = ((ui_word("missions"), totals["missions"], TEXT), ("Completed", totals["completed"], GREEN),
            ("Failed", totals["failed"], RED), ("Success rate", rate, TEXT),
            (ui_word("scrolls"), totals["scrolls"], TEXT), ("Fragments", totals["fragments"], TEXT),
            ("Serums", totals["serums"], TEXT),
            ("Run time", fmt_time(run_seconds), TEXT))
    y = 144
    for label, value, color in rows:
        text(label, 680, y, 0.55, SUB)
        text(str(value), 920, y, 0.7, color, 2, "r")
        y += 40
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()


def current_entry():
    """What happened since the last report (or all-time numbers if nothing is running yet)."""
    now, base = snapshot(), report["base"]
    entry = {"t": time.time()}
    entry.update(now if base is None else {k: max(0, now[k] - base[k]) for k in now})
    return entry


def send_stats_graph(label, partial=False):
    """Draw the graph and post it. partial=True adds the interval that is still running
    (used by the test button). Blocks; returns (ok, message)."""
    hours = settings["webhook"]["graph_hours"]
    entries = list(report["hourly"])
    if partial:
        entries.append(current_entry())
    totals = dict(snapshot(), missions=counters()[0]["missions"])   # all-time numbers (since reset)
    run = time.time() - report["t0"] if report["t0"] and running() else 0
    png = render_graph(entries, totals, run, hours)
    return post_webhook(label, png=png, ping=False, title="Stats report")


def reporter_main(run_id):
    """Background timer: every N hours (Settings) while the macro runs, record that interval
    and (if turned on) send the graph to Discord."""
    last = time.time()
    while report["run"] == run_id and running():
        time.sleep(1)
        if time.time() - last < 3600 * settings["webhook"]["graph_hours"]:
            continue
        last = time.time()
        entry = current_entry()
        report["base"] = snapshot()
        report["hourly"].append(entry)
        del report["hourly"][:-24]
        if settings["webhook"]["hourly_graph"] and webhook_url():
            try:
                ok, msg = send_stats_graph("Stats report")
                log("Discord: stats graph sent" if ok else f"Discord: {msg}")
            except Exception as e:  # noqa: BLE001 - never kill the timer
                log(f"Discord: could not build the graph: {type(e).__name__}: {e}")


def start_reporter():
    report["run"] += 1
    report.update(base=snapshot(), hourly=[], t0=time.time())
    threading.Thread(target=reporter_main, args=(report["run"],), daemon=True).start()


# ------------------- shared state + events to the window ----------------
ev = queue.Queue()  # macro thread -> window
state = {"paused": False, "quit": False, "manual_start": False,
         "session_active": False,   # sticky: a Start was attempted in this app process
         "user_stopped": False,     # explicit Stop since the most recent Start
         "phase_status": "waiting",
         "mission_t0": None,        # when the current mission began (None = no mission running)
         "rescuing": False,         # True while the stuck-mission rescue is clicking
         "rescued": False}          # True once the rescue started in the current mission
stats = {"missions": 0, "retries": 0}
loot = {kind: 0 for kind in LOOT_FILES}
results = {"completed": 0, "failed": 0}
# Female Raid keeps its own mission / retry / result counters ("missions" here = raids), saved
# separately in the json. The LOOT counter is shared: raids and missions add to the same one.
raid_stats = {"missions": 0, "retries": 0}
raid_loot = loot
raid_results = {"completed": 0, "failed": 0}
# New session starts at zero on each app launch; never overwrites saved historical loot.
session_scrolls = 0
worker = None


def counters():
    """(stats, results, loot) of the config that is picked now: the raid's own counts while Female
    Raid is selected, the mission ones for every other config. The loot is the same for both."""
    if raid_counting():
        return raid_stats, raid_results, raid_loot
    return stats, results, loot

_sct = None
_sct_lock = threading.Lock()   # guards _sct re-creation when the monitor turns off/on
_monitor = None
_scale = 1.0     # real capture height / BASE_HEIGHT (set when the macro starts)
_adaptive_run_enabled = False  # frozen on Start so changing Settings cannot interrupt combat
_capture_rect = None         # exact area used to create the latest normalized detection frame
_retry_template = None
_alt_retry_templates = []        # extra looks of the retry button: [(templates, dx)] - see load_alt_retry()
_start_template = None
_attack_start_template = None    # only loaded when Attack Titan Raid is selected
_shiki_ability4_icon = None      # Shiki: ability 4 icon, seen = ability 4 is ready
_raid_templates = {}             # Female Raid: {"skip": {...}, "finish": {...}} (see load_quality_templates)
_loot_templates = {}
_loot_extra_templates = {}
_result_templates = {}
_raid_result_detector = None  # strict full heading; Mission templates remain separate
_grab_template = None
_disconnect_template = None       # Reconnect: the Disconnect Image (None = reconnect off)
_reconnect_images = {}            # Reconnect: {"select": templates, "play": templates}
_last_scan = 0.0
_last_grab = 0.0
# Passive Retry watchdog - never clicks or runs a macro on this thread.
_retry_watch_lock = threading.Lock()
_retry_watch_hit = None          # (match, quality, screen, timestamp_monotonic)
_retry_watch_stop = None
_retry_watch_thread = None
RETRY_WATCH_POLL = 0.50
RETRY_WATCH_TTL = 1.8
RETRY_GUARD_EXTRA = 1.2       # extra time after each Retry click before inspecting another one
RETRY_WATCH_CONFIRM = 3       # three stable frames before foreground handling

# The passive observer already captures Retry + Disconnect in one frame. Share
# only very recent, geometry-matched frames with NON-decisive foreground scans.
# Never serve a cached frame to click/reconnect verification or skill detection.
_SHARED_SCAN_TTL = 0.18
_shared_scan_lock = threading.Lock()
_shared_scan_frame = None       # (read-only BGR, monotonic time, geometry, scale)
_shared_scan_counts = {'published': 0, 'reused': 0}


_grid_review = None


def reward_capture_context():
    """Stamp a genuinely new capture before acquisition; never use shared cache."""
    review = _grid_review
    watch=state.get('recording_watch')
    if state.get('recording_cycle_departed') is False or (watch is not None and not watch.get('departed')):return None
    mission = state.get('grid_mission',0)
    terminal = state.get('reward_terminal_mission') == mission
    if (review is None or not mission or state.get('quit') or state.get('paused')
            or state.get('reconnecting') or
            (state.get('mission_t0') is None and not terminal)):
        return None
    return review, mission, time.monotonic()


def submit_reward_capture(context, frame):
    """Nonblocking, analytics-only path. Recheck session/run after capture."""
    if context is None or frame is None:
        return
    review, mission, captured_at = context
    now = reward_capture_context()
    if (now is None or now[:2] != (review, mission) or
            now[2] - captured_at > 2 or now[2] < captured_at):
        return
    try:review.submit(frame, mission, captured_at, trusted_capture=True)
    except Exception:pass


def finish_reward_capture(frame=None):
    """Seal only a known in-session result; never count an initial/stale Retry."""
    mission = state.pop('reward_terminal_mission',None)
    review = _grid_review
    if review is not None and mission and mission == state.get('grid_mission'):
        try:
            accepted = review.request_finish(mission) if frame is None else review.request_finish(mission, terminal_frame=frame)
            if not accepted:
                log('Reward Analytics: terminal handoff unavailable; result unknown')
        except Exception:pass


def _publish_shared_scan(frame, area, scale):
    global _shared_scan_frame
    if frame is None or area is None or frame.size == 0:
        return
    # The watchdog owns this array. Making it read-only prevents later accidental
    # writes from altering a frame another thread is using to detect UI elements.
    frame.setflags(write=False)
    coords = tuple(int(area[k]) for k in ('left', 'top', 'width', 'height'))
    with _shared_scan_lock:
        _shared_scan_frame = (frame, time.monotonic(), coords, scale)
        _shared_scan_counts['published'] += 1


def _latest_shared_scan(max_age=_SHARED_SCAN_TTL):
    """Return a safe recent observer frame, or None. Never return a stale crop."""
    with _shared_scan_lock:
        cached = _shared_scan_frame
    if cached is None or not 0 <= time.monotonic() - cached[1] <= max_age:
        return None
    frame, _stamp, coords, scale = cached
    try:
        if _background_unfocused():
            area = _background_backend.geometry()
        else:
            area = adaptive_capture_area() or _monitor
        if area is None:
            return None
        expected = tuple(int(area[k]) for k in ('left', 'top', 'width', 'height'))
        expected_scale = FORCE_SCALE if FORCE_SCALE else area['height'] / BASE_HEIGHT
    except Exception:
        return None
    if coords != expected or abs(scale - expected_scale) > .001:
        return None
    with _shared_scan_lock:
        _shared_scan_counts['reused'] += 1
    return frame, dict(zip(('left', 'top', 'width', 'height'), coords)), scale


def passive_scan_screen():
    """Reuse an ultra-fresh watchdog image for non-decisive scans only."""
    global _scale, _capture_rect
    cached = _latest_shared_scan()
    if cached is not None:
        frame, area, scale = cached
        _scale, _capture_rect = scale, area
        return frame
    return grab_screen()  # original direct capture / monitor-off recovery


def _reset_shared_scan():
    global _shared_scan_frame
    with _shared_scan_lock:
        _shared_scan_frame = None


def _watchdog_scan_interval():
    """Prioritize live missions; save CPU when paused or reconnecting."""
    interval = {'eco': .75, 'balanced': .42, 'fast': .22}.get(
        settings.get('performance_mode', 'balanced'), .42)
    if state.get('paused'):
        return max(interval, .85)
    if state.get('reconnecting'):
        return max(interval, .65)
    if state.get('phase_status') == 'waiting':
        return max(interval, .40)
    return interval


def _watchdog_scan_retry(frame_number):
    if state.get('reconnecting') or state.get('retry_processing'):
        return False
    if time.monotonic() < state.get('retry_guard_until', 0.0):
        return False
    if state.get('mission_t0') is None:
        return True
    if state.get('recording_watch',{}).get('hybrid'):
        return True  # terminal result takes priority over remaining recorded inputs
    if settings["family"] == "Female Raid":
        return True  # exact passive safety scan on every captured frame
    return frame_number % 2 == 0

# Loaded lazily, only in opt-in Beta. Neither model nor onnxruntime is required
# for the standard macro. All model failures fall back to STANDARD recognition.
_hybrid_advisor = None
_hybrid_init_done = False
_hybrid_init_error = ''
_hybrid_init_lock = threading.Lock()


def reset_hybrid_advisor():
    global _hybrid_advisor, _hybrid_init_done, _hybrid_init_error
    with _hybrid_init_lock:
        _hybrid_advisor = None
        _hybrid_init_done = False
        _hybrid_init_error = ''


def _hybrid_models_dir():
    """Prefer a bundled model; use a manually installed local model otherwise."""
    local_models = os.path.join(app_dir(), 'models')
    packaged_models = os.path.join(getattr(sys, '_MEIPASS', app_dir()), 'models')
    if os.path.isfile(os.path.join(packaged_models, 'hybrid_manifest.json')):
        return packaged_models
    return local_models


def hybrid_install_status():
    """Fast GUI status check; never install packages or enable missing AI."""
    root = _hybrid_models_dir()
    manifest_path = os.path.join(root, 'hybrid_manifest.json')
    if not os.path.isfile(manifest_path):
        return False, 'Shared AI model has not been released yet. Standard/OpenCV remains available.'
    try:
        with open(manifest_path, encoding='utf-8') as fh:
            meta = json.load(fh)
        name = meta.get('model')
        if meta.get('schema_version') != 1 or meta.get('validated') is not True or meta.get('calibrated') is not True:
            raise ValueError('Model has not passed validation/calibration')
        if not isinstance(name, str) or not name.endswith('.onnx') or os.path.basename(name) != name:
            raise ValueError('Bad ONNX model filename')
        path = os.path.join(root, name)
        if not os.path.isfile(path):
            raise FileNotFoundError('Model weights missing')
        expected = meta.get('model_sha256')
        if expected:
            with open(path, 'rb') as fh:
                if hashlib.sha256(fh.read()).hexdigest() != expected.lower():
                    raise ValueError('Model SHA-256 mismatch')
        if importlib.util.find_spec('onnxruntime') is None:
            return False, 'CPU ONNX Runtime is missing. Run setup.bat for a bundled model.'
    except (OSError, ValueError, TypeError) as exc:
        return False, 'Invalid AI model: ' + str(exc)
    return True, 'Shared offline AI model is ready.'


def get_hybrid_advisor():
    """Return a CPU-only local advisor, or None. Never fail a macro run."""
    global _hybrid_advisor, _hybrid_init_done, _hybrid_init_error
    if settings.get('recognition_mode') != 'hybrid_beta':
        return None
    with _hybrid_init_lock:
        if not _hybrid_init_done:
            _hybrid_init_done = True
            try:
                _hybrid_advisor = HybridAdvisor(CpuOnnxBackend(_hybrid_models_dir()))
            except Exception as exc:
                _hybrid_init_error = f'{type(exc).__name__}: {exc}'
                settings['recognition_mode'] = 'standard'
                log('Hybrid AI unavailable; Standard Mode retained (' + type(exc).__name__ + ')')
        return _hybrid_advisor


def apply_hybrid_preference():
    """Apply explicit opt-in, keeping Standard active until a verified model loads."""
    settings["recognition_mode"] = "hybrid_beta" if settings.get("hybrid_opt_in") else "standard"
    reset_hybrid_advisor()
    if settings["recognition_mode"] == "hybrid_beta":
        ready, message = hybrid_install_status()
        if not ready:
            settings["recognition_mode"] = "standard"
            log("Hybrid AI opt-in pending; Standard/OpenCV active: " + message)
            return False, message
        if get_hybrid_advisor() is None:
            settings["recognition_mode"] = "standard"
            return False, "Verified model could not load. Standard/OpenCV active."
        return True, "Hybrid AI (Beta) active: verified local model."
    return False, "Standard/OpenCV active."


def hybrid_confirm(frame, label, candidate, threshold, roi=None):
    """Keep the old OpenCV match; ask AI only about near misses."""
    advisor = get_hybrid_advisor()
    return bool(advisor and advisor.verify(frame, label, candidate, threshold, roi).accepted)


class RetryFound(Exception):
    def __init__(self, match, quality="normal", screen=None):
        super().__init__("retry button found")
        self.match = match
        self.quality = quality    # which look matched: "normal" or "low" (low graphics)
        self.screen = screen      # fast mode only: the screenshot the button was found on


class Disconnected(Exception):
    """Rejoin the game after a disconnect or an explicit reconnect request."""

    def __init__(self, reason="the Disconnect Image was seen"):
        super().__init__(reason)
        self.reason = reason


class ExtraFailsafe(Disconnected):
    """Time-only second recovery stage (not a genuine disconnect)."""


def extra_failsafe_check():
    blocked = any(state.get(key) for key in (
        "reconnecting", "retry_processing", "raid_chest_active", "raid_terminal_wait"))
    if not extra_fs.level2_due(state.get("fs2_started"), state.get("fs2_timeout"),
                              time.monotonic(), active=state.get("mission_t0") is not None,
                              blocked=blocked):
        return
    # Give the existing confirmed Retry/terminal/chest path precedence.
    # Do not run the grabbed-player combat handler as part of this preflight.
    scan_for_retry(check_grab=False)
    frame = grab_screen()
    kind = raid_terminal_heading(frame)
    if kind:
        time.sleep(RETRY_CONFIRM_DELAY)
        if raid_terminal_heading(grab_screen()) == kind:
            wait_raid_terminal_retry(kind)
            return
        return  # ambiguous terminal transition: no forced Leave on this tick
    if settings["family"] in COLOSSAL_RAIDS:
        check_colossal_chest(frame)
    raise ExtraFailsafe("failsafe level 2: twice the mission/raid deadline")


def extra_failsafe_recover():
    """Voluntary Leave, followed by the selected existing Rejoin route.

    The entire operation is bounded and fails closed. A failed recovery is not
    a new mission and must never re-enter the normal mission-counting loop.
    """
    state["reconnecting"] = True  # suppress Retry/reconnect observers and FS2 recursion
    state["mission_t0"] = None
    state["fs2_started"] = None
    state["rescue_t0"] = None
    state["rescuing"] = False
    state["retry_processing"] = False
    _skip_spam["until"] = 0.0
    release_all_keys()
    for key in list(_custom_held):
        try:
            pydirectinput.keyUp(key)
        except Exception:
            pass
    _custom_held.clear()
    log("Failsafe Level 2: deadline reached; opening Roblox menu and leaving")
    notify_async("Failsafe Level 2: mission/raid exceeded twice the failsafe time. Leaving Roblox.")
    show("Failsafe Level 2", "Verifying Roblox Leave sequence")

    def check():
        tick(scan_retry=False)  # pause/stop, without competing watchdog actions

    def click(hit):
        if state["quit"]:
            raise SystemExit
        if state["paused"]:
            raise extra_fs.LeaveError("Paused before click; no stale input sent")
        px, py = frame_to_screen(hit.x, hit.y)
        click_middle(px, py)

    def handoff(frame):
        if (image_rc.find_leave_disconnect(frame) or
                image_rc.find_roblox_home_game(frame) or
                image_rc.find_roblox_game_play(frame) or
                (settings["reconnect"].get("method") == "image" and
                 image_rc.find_roblox_home_shell(frame))):
            return True
        if _disconnect_template is not None:
            return bool(image_rc.find_scaled_reconnect(frame, _disconnect_template.get("normal")) or
                        find_quality_template(frame, _disconnect_template, RECONNECT_THRESHOLD))
        return False

    def progress(message):
        log("Failsafe Level 2: " + message)
        show("Failsafe Level 2", message)

    try:
        matcher = extra_fs.LeaveMatcher(asset_path)
        extra_fs.LeaveNavigator(matcher, grab_screen, click, check, handoff, progress).run()
    except extra_fs.LeaveError as exc:
        log("Failsafe Level 2 failed: " + str(exc))
        capture_error_snapshot("failsafe_level2_leave_failed")
        notify_async("Failsafe Level 2 failed to verify Leave. Macro stopped; please check Roblox.")
        return False
    finally:
        state["reconnecting"] = False
        release_all_keys()

    if not settings["reconnect"]["enabled"] or _disconnect_template is None:
        log("Failsafe Level 2: Leave verified, but Auto Reconnect is off or not configured")
        notify_async("Failsafe Level 2: Leave verified. Auto Reconnect is off/unavailable; macro stopped.")
        return False
    # The image route already navigates Roblox Home/detail -> Play -> Slot A.
    # The coordinate route keeps its original configured launch behavior.
    log("Failsafe Level 2: handing off to existing Auto Rejoin")
    recovered = reconnect_rejoin("failsafe level 2: verified voluntary Leave")
    if not recovered:
        notify_async("Failsafe Level 2: Auto Rejoin failed. Macro stopped safely.")
        return False
    log("Failsafe Level 2: Auto Rejoin completed; waiting for verified mission start")
    notify_async("Failsafe Level 2: Auto Rejoin completed. Waiting for mission/raid start.")
    return True



_recent_logs = deque(maxlen=60)
_recent_logs_lock = threading.Lock()

def log(msg):
    # Ring buffer reuses existing activity messages; no background disk writes.
    with _recent_logs_lock:
        _recent_logs.append(str(msg)[:600])
    ev.put(("log", msg, time.strftime("%H:%M:%S")))


# No network access, automation or input is performed by this observer.
_health_lock = threading.Lock()


def _health_stage(title, description):
    """Ignore countdown changes; count only actual UI states/steps as progress."""
    title = str(title)[:80]
    if title.casefold().startswith('reconnect'):
        match = re.search(r'\b(?:Step\s+\d+/\d+|attempt\s+\d+/\d+)\b',
                          str(description), flags=re.I)
        if match:
            return title, match.group(0).casefold()
    return title, state.get('last_step', -1)


def _health_progress(stage):
    now = time.monotonic()
    with _health_lock:
        if state.get('_health_stage') != stage:
            state['_health_stage'] = stage
            state['last_progress_at'] = now
            state['health_warned'] = False
            state['_health_alert_stage'] = None


def check_macro_health(now=None):
    """Passive stall diagnostics; NEVER guess clicks or restart combat."""
    if state.get('quit') or state.get('paused') or not state.get('session_active'):
        return False
    reconnecting = bool(state.get('reconnecting'))
    active_mission = state.get('mission_t0') is not None
    if not (reconnecting or active_mission):
        return False  # idle mission waiting can legitimately last hours
    now = time.monotonic() if now is None else now
    limit = 130.0 if reconnecting else 210.0
    with _health_lock:
        last = state.get('last_progress_at')
        if last is None:
            state['last_progress_at'] = now
            return False
        stage = ('reconnect' if reconnecting else 'mission', state.get('_health_stage'))
        if (now - last < limit or state.get('_health_alert_stage') == stage
                or state.get('health_warned')):
            return False
        state['health_warned'] = True
        state['_health_alert_stage'] = stage
    label = 'Reconnect' if reconnecting else 'Mission'
    log(f'Health Monitor: {label.lower()} has had no confirmed step change '
        f'for {int(now-last)} seconds (passive alert; no unverified inputs).')
    capture_error_snapshot('reconnect_stall' if reconnecting else 'mission_no_progress')
    try:
        session_history().record('health_warning', phase=label.lower(),
                                 seconds=int(now-last))
    except (OSError, ValueError):
        pass
    return True


def show(title, detail_text=""):
    _health_progress(_health_stage(title, detail_text))
    state['last_screen_state'] = str(title)[:80]
    ev.put(("now", title, detail_text))


def detail(text):
    ev.put(("detail", text))


def set_step(i):
    if i != state.get('last_step'):
        _health_progress(('step', i, state.get('phase_status')))
    state['last_step'] = i
    ev.put(("step", i))


# Full local snapshots + self-contained offline share codes.  Legacy 7-field
# presets are still readable; no external server, API key, or account is needed.
class CompletePresetStore(ConfigPresetStore):
    SHARE_PREFIX = 'TBP1'
    MAX_UNPACKED = 65536
    SHARE_OMIT_ROOT = frozenset(('window', 'retry_scale'))
    SHARE_PRIVATE_FIELDS = frozenset((
        'ps_code', 'bot_token', 'token', 'access_token', 'refresh_token',
        'api_key', 'password', 'passwd', 'secret', 'cookie', 'authorization',
        'user_id', 'channel_id', 'guild_id', 'session_id',
    ))

    @classmethod
    def shareable(cls, values):
        """Remove credentials/personal identifiers; preserve all portable options.

        Even a forged share code cannot import a credential or unexpected root
        setting. The local saved preset retains all settings verbatim.
        """
        if not isinstance(values, dict):
            raise ValueError('Preset has no settings')
        allowed = set(settings) - cls.SHARE_OMIT_ROOT
        result = {}
        for key, value in values.items():
            if key not in allowed:
                continue
            if key == 'webhook' and isinstance(value, dict):
                result[key] = {k: copy.deepcopy(v) for k, v in value.items()
                               if k not in cls.SHARE_PRIVATE_FIELDS and k != 'url'}
            elif key == 'reconnect' and isinstance(value, dict):
                safe = {k: copy.deepcopy(v) for k, v in value.items()
                        if k not in cls.SHARE_PRIVATE_FIELDS}
                # A received preset must not silently start a private-server
                # recovery with the recipient's existing local PS Code.
                safe['enabled'] = False
                result[key] = safe
            elif key not in cls.SHARE_PRIVATE_FIELDS:
                result[key] = copy.deepcopy(value)
        return result

    def save(self, name, current):
        key = self._valid_name(name)
        values = copy.deepcopy(current)  # ALL settings, including all macro timings
        # Catch unserializable fields before changing the preset store.
        json.dumps(values, allow_nan=False)
        with self.lock:
            entries = self.list()
            if key not in entries and len(entries) >= 100:
                raise ValueError('Maximum of 100 presets')
            entries[key] = {
                'created': dt.datetime.now(dt.timezone.utc).isoformat(),
                'schema': 2, 'family': str(values.get('family', '')),
                'values': values, 'shared': False,
            }
            _atomic_json(self.path, {'schema': 2, 'presets': entries})
        return key

    def load(self, name, current_family=None):
        record = self.list().get(name)
        if not record:
            raise KeyError('Preset not found')
        if record.get('schema') != 2:
            return super().load(name, current_family)  # old macro-only preset
        values = copy.deepcopy(record.get('values', {}))
        if not isinstance(values, dict):
            raise ValueError('Preset data is invalid')
        if record.get('shared'):
            values = self.shareable(values)  # safety even if storage was edited
        return values

    def export_code(self, name):
        entry = self.list().get(name)
        if not entry:
            raise KeyError('Select a preset to share')
        values = self.shareable(entry.get('values', {}))
        payload = {
            'format': 'TheBumsPreset', 'version': 1,
            'id': uuid.uuid4().hex,  # independent of any account/server/preset ID
            'name': name, 'values': values,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('utf-8')
        if len(raw) > self.MAX_UNPACKED:
            raise ValueError('Preset is too large to share as a code')
        compressed = zlib.compress(raw, 9)
        code = base64.urlsafe_b64encode(compressed).rstrip(b'=').decode('ascii')
        digest = hashlib.sha256(compressed).hexdigest()[:16]
        return f'{self.SHARE_PREFIX}.{code}.{digest}'

    @classmethod
    def parse_code(cls, code):
        if not isinstance(code, str):
            raise ValueError('Paste a preset share code')
        code = ''.join(code.split())  # accept wrapped/multiline pasted codes
        if len(code) > 30000:
            raise ValueError('Share code is too long')
        parts = code.split('.')
        if len(parts) != 3 or parts[0] != cls.SHARE_PREFIX:
            raise ValueError('Invalid preset code (expected TBP1)')
        try:
            chunk = parts[1].encode('ascii')
            digest = parts[2]
            compressed = base64.b64decode(
                chunk + b'=' * (-len(chunk) % 4), altchars=b'-_', validate=True)
        except (ValueError, UnicodeError, base64.binascii.Error) as exc:
            raise ValueError('Preset code contains invalid characters') from exc
        if len(compressed) > 24576 or len(digest) != 16:
            raise ValueError('Preset code is too large or incomplete')
        if hashlib.sha256(compressed).hexdigest()[:16] != digest:
            raise ValueError('Preset code was altered or truncated')
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(compressed, cls.MAX_UNPACKED + 1)
            if (len(raw) > cls.MAX_UNPACKED or not decoder.eof or
                    decoder.unused_data or decoder.unconsumed_tail):
                raise ValueError('Preset code has an invalid payload size')
            def reject_nonfinite(_value):
                raise ValueError('Non-finite values are not allowed in share codes')
            payload = json.loads(raw.decode('utf-8'), parse_constant=reject_nonfinite)
        except (zlib.error, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError('Preset code data could not be decoded') from exc
        if (not isinstance(payload, dict) or
                payload.get('format') != 'TheBumsPreset' or
                payload.get('version') != 1 or
                not isinstance(payload.get('values'), dict) or
                not isinstance(payload.get('name'), str) or
                not isinstance(payload.get('id'), str)):
            raise ValueError('Unsupported or invalid preset code')
        if not (1 <= len(payload['name']) <= 48):
            raise ValueError('Invalid preset name in share code')
        return payload['name'], cls.shareable(payload['values'])

    def import_code(self, code):
        supplied_name, values = self.parse_code(code)
        name = self._valid_name(supplied_name)
        with self.lock:
            entries = self.list()
            if len(entries) >= 100:
                raise ValueError('Maximum of 100 presets')
            base = name[:42]
            i = 1
            while name in entries:
                suffix = f' ({i})'
                name = base[:48 - len(suffix)] + suffix
                i += 1
            entries[name] = {
                'created': dt.datetime.now(dt.timezone.utc).isoformat(),
                'schema': 2, 'family': str(values.get('family', '')),
                'values': values, 'shared': True,
            }
            _atomic_json(self.path, {'schema': 2, 'presets': entries})
        return name


# Small persistent facilities, lazily initialized after data_dir() is available.
_session_history = None
_error_snapshots = None
_preset_store = None
_update_history = None

def session_history():
    global _session_history
    if _session_history is None:_session_history=SessionHistory(data_dir())
    return _session_history

def error_snapshots():
    global _error_snapshots
    if _error_snapshots is None:_error_snapshots=ErrorSnapshotStore(data_dir())
    return _error_snapshots

def preset_store():
    global _preset_store
    if _preset_store is None:_preset_store=CompletePresetStore(data_dir())
    return _preset_store

def update_history():
    global _update_history
    if _update_history is None:_update_history=UpdateHistory(data_dir())
    return _update_history


def capture_error_snapshot(reason):
    """Save once per unique error; never save private-server code entry screens."""
    def work():
        try:
            frame=None
            sensitive=bool(state.get('reconnecting') and
                           settings['reconnect'].get('server_mode')=='ps_code')
            if not sensitive:
                if _background_run_enabled:
                    # Error reporting must not screenshot another app when the
                    # Beta backend is missing, unfocused, or failed to capture.
                    if _background_backend is not None:
                        try:
                            frame = _background_backend.capture()
                        except BackgroundModeUnavailable:
                            frame = None
                else:
                    with mss.mss() as capture:
                        area=adaptive_capture_area() or pick_monitor(capture.monitors)
                        frame=cv2.cvtColor(np.asarray(capture.grab(area)),cv2.COLOR_BGRA2BGR)
            with _recent_logs_lock:
                lines=list(_recent_logs)
            # PS codes and Discord credentials must never end up in diagnostic files.
            privacy=[settings['reconnect'].get('ps_code','')]
            privacy.extend(str(value) for key,value in settings.get('webhook',{}).items()
                           if isinstance(value,str) and len(value)>6 and
                           any(mark in key.lower() for mark in ('token','url','secret')))
            path=error_snapshots().save(
                str(reason), {'macro':settings['family'],
                              'phase':state.get('phase_status',''),
                              'step':state.get('last_step',-1),
                              'reconnecting':state.get('reconnecting',False),
                              'retry_processing':state.get('retry_processing',False)},
                frame=frame, sensitive_screen=sensitive,
                secrets=tuple(privacy), log_lines=lines)
            if path:log(f'Error Snapshot saved to {path}')
        except Exception as exc:
            log(f'Error Snapshot could not be saved: {type(exc).__name__}')
    threading.Thread(target=work,daemon=True,name='ErrorSnapshot').start()


def stats_path():
    return os.path.join(data_dir(), STATS_FILE)


def migrate_old_stats():
    """One time: if the json used to live next to the script, copy it into the Documents/thebums Macro folder."""
    old = os.path.join(app_dir(), STATS_FILE)
    new = stats_path()
    if os.path.exists(old) and not os.path.exists(new) and os.path.abspath(old) != os.path.abspath(new):
        try:
            shutil.copy2(old, new)
        except OSError:
            pass


_save_lock = threading.Lock()


def save_stats():
    """Writes stats AND settings (same json). Resetting stats never touches settings."""
    settings["background_mode"] = False  # persist the disabled In Development state
    data = {"missions": stats["missions"], "retries": stats["retries"],
            "completed": results["completed"], "failed": results["failed"],
            "loot": dict(loot),
            "raid": {"raids": raid_stats["missions"], "retries": raid_stats["retries"],
                     "completed": raid_results["completed"], "failed": raid_results["failed"]},
            "settings": {k: v for k, v in settings.items() if k != "timings"}}
    try:
        with _save_lock:   # the macro thread and the Settings window both save
            tmp = stats_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, stats_path())  # never leaves a half-written file behind
    except OSError as e:
        log(f"Could not save stats: {e}")


def config_path():
    return os.path.join(data_dir(), CONFIG_FILE)


def save_timings():
    """config.json (Documents/thebums Macro): ONLY the timings changed in Edit configs."""
    try:
        with _save_lock:
            tmp = config_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(settings["timings"], f, indent=2)
            os.replace(tmp, config_path())   # never leaves a half-written file behind
    except OSError as e:
        log(f"Could not save {CONFIG_FILE}: {e}")


def load_timings():
    """Read config.json into settings["timings"]. First run after the update: timings that an
    older version kept in aotr_stats.json are moved over into config.json."""
    try:
        with open(config_path(), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        if settings["timings"]:
            save_timings()
            save_stats()        # the stats file does not keep them any more
        return
    except (OSError, ValueError):
        return                  # unreadable: keep what there is, the next change rewrites it
    settings["timings"] = {}
    apply_timings(data)
    attack = settings["timings"].get("Attack Titan Raid", {})
    changed = False
    if attack.get("right_dash_cooldown") == 2.5:
        attack["right_dash_cooldown"] = 1.3
        changed = True
        log("Attack Titan Raid Fritz: migrated legacy 2.5s opening right-dash value to 1.3s")
    # v8's default before_skill4=0.5s is now an additional 1.0s, after a
    # separately configurable 0.5s pause. Preserve non-default personal values.
    if attack.get("before_skill4") == 0.5 and "after_last_left_dash" not in attack:
        attack["before_skill4"] = 1.0
        changed = True
        log("Attack Titan Raid Fritz: updated default before-Skill-4 pause to 1.0s")
    if attack.get("after_skill2") == 0.1 and "after_right_dash" not in attack:
        attack["after_skill2"] = 0.0
        changed = True
    if changed:
        save_timings()


def load_stats():
    migrate_old_stats()
    try:
        with open(stats_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return  # no file yet (or unreadable): start from zero
    load_settings(data.get("settings"))
    try:
        stats["missions"] = int(data.get("missions", 0))
        stats["retries"] = int(data.get("retries", 0))
        results["completed"] = int(data.get("completed", 0))
        results["failed"] = int(data.get("failed", 0))
        saved_loot = data.get("loot", {})
        for kind in loot:
            loot[kind] = int(saved_loot.get(kind, 0))
    except (TypeError, ValueError):
        pass
    raid = data.get("raid")
    if isinstance(raid, dict):
        try:
            raid_stats["missions"] = int(raid.get("raids", 0))
            raid_stats["retries"] = int(raid.get("retries", 0))
            raid_results["completed"] = int(raid.get("completed", 0))
            raid_results["failed"] = int(raid.get("failed", 0))
            saved_raid_loot = raid.get("loot", {})    # older json: the raid had its own loot - merge it in
            if isinstance(saved_raid_loot, dict):
                for kind in loot:
                    loot[kind] += int(saved_raid_loot.get(kind, 0))
        except (TypeError, ValueError):
            pass


def push_stats(save=True):
    st, res, lt = counters()       # the window shows the counters of the picked config
    loot_view = dict(lt)
    loot_view["session_scroll"] = session_scrolls
    ev.put(("stats", st["missions"], st["retries"], loot_view, dict(res)))
    if save:
        save_stats()


def reset_stats():
    global session_scrolls
    """Erase the counters of the picked config (missions, or raids for Female Raid) back to 0.
    The other one's counts (and every setting) stay; the loot is shared, so it is cleared for both."""
    st, res, lt = counters()
    st.update(missions=0, retries=0)
    res.update(completed=0, failed=0)
    for kind in lt:
        lt[kind] = 0
    session_scrolls = 0
    report_rebase()
    push_stats()
    log("Raid stats reset to 0" if raid_counting() else "Mission stats reset to 0")


def set_status(key):
    if key in ("waiting", "running", "retrying"):
        state["phase_status"] = key
    if not state["paused"] or key in ("idle", "paused"):
        ev.put(("status", key))


# ----------------------------- controls ---------------------------------
def running():
    return worker is not None and worker.is_alive()


def toggle_pause():
    if not running():
        return
    state["paused"] = not state["paused"]
    if state["paused"]:
        ev.put(("status", "paused"))
        log("Paused")
    else:
        # User-driven Pause must not count as a stalled macro.
        with _health_lock:
            state['last_progress_at'] = time.monotonic()
            state['health_warned'] = False
            state['_health_alert_stage'] = None
        ev.put(("status", state["phase_status"]))
        log("Resumed")


def request_stop():
    # Serialize with Start so a Stop cannot land before its worker is published.
    # Never infer an explicit Stop from Pause, Retry or an unexpected exit.
    with _update_install_guard:
        state['user_stopped']=True
        if running():
            state["quit"] = True
            state["paused"] = False
            ev.put(("stopping",))   # hide the mini bar now, not when the worker has finished


def start_macro(manual=False):
    global worker
    # Atomic against the updater's final safe-idle check, including hotkey callbacks
    # invoked from a non-Tk thread. Never start mid-installation.
    with _update_install_guard:
        if running():
            return
        if settings.get("family") in LOCKED_BLOOD_FAMILIES:
            msg = "Locked Until Update: Blood Awakening mechanics changed. Select another macro."
            log(msg)
            ev.put(("now", "Locked Until Update", msg))
            return
        if _update.get('install_launched') or _update.get('handoff_pending') or _update.get('handoff_uncertain'):
            log('Macro start refused: application update is already installing or needs recovery')
            return
        if settings.get('background_mode', False):
            # Defense in depth for a changed runtime setting: never run a mission
            # using an unverified background input backend.
            msg = ('Background Mode is In Development and disabled in v1.4. '
                   'Use Standard Mode to run macros.')
            log(msg)
            ev.put(('now', 'Background Mode: In Development', msg))
            return
        state.update(paused=False, quit=False, manual_start=manual,
                     phase_status="waiting", mission_t0=None, rescuing=False,
                     retry_processing=False, retry_guard_until=0.0)
        state['session_active']=True
        state.pop('recording_cycle_departed',None)
        state.pop('recording_recovery_pending',None)
        state.pop('recording_recovery_deadline',None)
        state.pop('recording_recovery_enabled',None)
        state.pop('reward_terminal_mission',None)
        state['user_stopped']=False
        state['disconnect_alert_sent']=False
        state['background_ps_code_waiting']=False
        with _health_lock:
            state['_health_stage'] = None
            state['_health_alert_stage'] = None
            state['last_progress_at'] = time.monotonic()
            state['health_warned'] = False
        _reset_shared_scan()
        with _shared_scan_lock:
            _shared_scan_counts.update(published=0, reused=0)
        # Keep the guard until the worker is published and started. Otherwise
        # Stop could authorize an install in the gap after state initialization.
        try:
            from grid114.profile_analytics import session_profile
            profile = session_profile(settings, state.get('analytics_preset'))
        except Exception:
            profile = None  # optional analytics must not prevent Start
        state.pop('_custom_session_snapshot',None)
        if settings['family'].startswith('custom:'):
            try:
                import hashlib
                with open(custom_path(settings['family']),'rb') as fh: raw=fh.read(3*recording.MAX_BYTES+1)
                if len(raw)>3*recording.MAX_BYTES:raise ValueError('Macro exceeds size limit')
                text=raw.decode('utf-8-sig');meta,_,errors=parse_macro(text)
                if errors:raise ValueError(str(errors[0]))
                state['_custom_session_snapshot']=(settings['family'],text,meta)
                if 'recording' in meta:
                    log(f"Start selected TinyTask recording: {meta.get('name') or custom_filename(settings['family'])}")
                profile=dict(profile or {},macro_digest=hashlib.sha256(raw).hexdigest(),native_profile=meta.get('native_profile','legacy'))
            except (OSError,ValueError) as exc:
                state['session_active']=False
                log('Custom Macro start refused: '+str(exc));return
        try:session_history().begin(settings['family'], profile)
        except OSError:pass
        worker = threading.Thread(target=macro_main, daemon=True)
        worker.start()
        start_reporter()
        ev.put(("started",))


def request_start():
    if running():
        if state["quit"]:
            # still shutting down after a stop: start again as soon as it has finished
            old = worker

            def restart():
                old.join(3.0)
                if not running():
                    start_macro()
            threading.Thread(target=restart, daemon=True).start()
        elif state["phase_status"] == "waiting" and not state["paused"]:
            state["manual_start"] = True      # F8 while waiting = start the mission now
            log("Manual start requested")
        # during a mission F8 does nothing (it must not leave a stale manual start behind)
    else:
        start_macro()    # like the Start button: waits for the ability 2 icon


# ------------------------- screen detection -----------------------------
def _read_image(path):
    """cv2.imread that also works with non-ASCII folder names (Documents of a user called "José")."""
    try:
        data = np.fromfile(path, dtype=np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        return None


def load_template(filename):
    """Load one picture. The user's own copy in asset_override wins over the built-in one.
    Their picture is taken on THEIR screen, so it is scaled to the 1080p size the screen is
    matched at (see grab_screen); the built-in pictures already are 1080p."""
    mine = override_path(filename)
    if mine:
        img = _read_image(mine)
        if img is not None:
            if abs(_scale - 1.0) > 0.01:
                interp = cv2.INTER_AREA if _scale > 1 else cv2.INTER_CUBIC
                img = cv2.resize(img, None, fx=1 / _scale, fy=1 / _scale, interpolation=interp)
            return img
        log(f"asset_override: could not read {filename} - using the built-in picture")
    path = asset_path(filename)
    img = _read_image(path)
    if img is None:
        raise FileNotFoundError(f"Could not load template image: {path}")
    return img


def load_quality_templates(filename):
    """{"normal": img, "low": img} for one template. The normal one is image/<filename>, the low
    graphics one is image/low quality fix/<filename>. At least one of them has to exist.
    If the user put their own copy of it in asset_override, ONLY their copy is used (the built-in
    looks of that picture are skipped, they are what didn't match on their setup)."""
    names = (("normal", filename), ("low", os.path.join(LOW_FOLDER, filename)))
    mine = {q for q, name in names
            if override_path(name)}
    found = {}
    for quality, name in names:
        if mine and quality not in mine:
            continue
        try:
            found[quality] = load_template(name)
        except FileNotFoundError:
            pass
    if not found:
        raise FileNotFoundError(f"Could not load template image: {asset_path(filename)}")
    return found


def find_quality_template(screen_bgr, templates, threshold, scales=None):
    """Look for every look of a template. Returns (match, quality) of the best one that
    passes the threshold, or None. The quality says which look it was ("normal" / "low")."""
    best = None
    for quality, tpl in templates.items():
        m = find_template(screen_bgr, tpl, threshold, scales)
        if m and (best is None or m[2] > best[0][2]):
            best = (m, quality)
    return best


_small_cache = (None, None)
_scale_hint = {}      # id(template) -> (best size, scans left before sweeping again)


def _coarse_best_scale(screen_bgr, template, scales):
    """Pick the template size that fits best using a half-resolution picture (4x cheaper than
    matching every size at full resolution)."""
    global _small_cache
    hint = _scale_hint.get(id(template))
    if hint and hint[1] > 0:                  # the best size is the same every scan: reuse it
        _scale_hint[id(template)] = (hint[0], hint[1] - 1)
        return hint[0]
    if _small_cache[0] is not screen_bgr:
        _small_cache = (screen_bgr, cv2.resize(screen_bgr, None, fx=0.5, fy=0.5,
                                               interpolation=cv2.INTER_AREA))
    small = _small_cache[1]
    best_scale, best_score = 1.0, -1.0
    for scale in scales:
        t = cv2.resize(template, None, fx=scale * 0.5, fy=scale * 0.5,
                       interpolation=cv2.INTER_AREA)
        th, tw = t.shape[:2]
        if th < 4 or tw < 4 or th > small.shape[0] or tw > small.shape[1]:
            continue
        score = cv2.minMaxLoc(cv2.matchTemplate(small, t, cv2.TM_CCOEFF_NORMED))[1]
        if score > best_score:
            best_scale, best_score = scale, score
    if best_score >= 0.6:       # only trust it when the button really is on screen
        _scale_hint[id(template)] = (best_scale, 20)     # sweep again after 20 scans
    return best_scale


def best_match(screen_bgr, template, scales=None):
    """Return (center_x, center_y, score, w, h) of the best match, or None."""
    best = None
    scales = scales or SCALES
    if len(scales) > 1:
        scales = [_coarse_best_scale(screen_bgr, template, scales)]   # one full-size match only
    for scale in scales:
        t = template if scale == 1.0 else cv2.resize(
            template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        th, tw = t.shape[:2]
        if th > screen_bgr.shape[0] or tw > screen_bgr.shape[1]:
            continue
        result = cv2.matchTemplate(screen_bgr, t, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(result)
        if best is None or score > best[2]:
            best = (loc[0] + tw // 2, loc[1] + th // 2, score, tw, th)
    return best


def _any_size_match(screen_bgr, small, template, scales, top=3):
    """The work of best_match_any_size. `small` = the screen at half resolution. Touches no shared
    state, so the asset test window can use it while the macro runs.
    Returns ((center_x, center_y, score, w, h), size) or (None, 1.0)."""
    coarse = []
    for scale in scales:
        t = cv2.resize(template, None, fx=scale * 0.5, fy=scale * 0.5, interpolation=cv2.INTER_AREA)
        th, tw = t.shape[:2]
        if th < 4 or tw < 4 or th > small.shape[0] or tw > small.shape[1]:
            continue
        coarse.append((cv2.minMaxLoc(cv2.matchTemplate(small, t, cv2.TM_CCOEFF_NORMED))[1], scale))
    coarse.sort(reverse=True)
    best, best_scale = None, 1.0
    for _score, scale in coarse[:top]:
        t = template if scale == 1.0 else cv2.resize(
            template, None, fx=scale, fy=scale,
            interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        th, tw = t.shape[:2]
        if th > screen_bgr.shape[0] or tw > screen_bgr.shape[1]:
            continue
        _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(screen_bgr, t, cv2.TM_CCOEFF_NORMED))
        if best is None or score > best[2]:
            best = (loc[0] + tw // 2, loc[1] + th // 2, score, tw, th)
            best_scale = scale
    return best, best_scale


def best_match_any_size(screen_bgr, template, scales, top=3):
    """Like best_match, but for a picture that can be shown at ANY size (resized loot drops).
    Every size in `scales` is tried on a half-resolution copy of the screen (cheap), then the
    `top` best sizes are checked again at full resolution.
    Returns ((center_x, center_y, score, w, h), size) or (None, 1.0)."""
    global _small_cache
    if _small_cache[0] is not screen_bgr:
        _small_cache = (screen_bgr, cv2.resize(screen_bgr, None, fx=0.5, fy=0.5,
                                               interpolation=cv2.INTER_AREA))
    return _any_size_match(screen_bgr, _small_cache[1], template, scales, top)


def relax(threshold):
    """Match thresholds are a bit lower on screens that are not 1080p (the scaled picture is blurrier)."""
    if abs(_scale - 1.0) > 0.01:
        return threshold - SCALE_THRESHOLD_RELAX
    return threshold


def find_template(screen_bgr, template, threshold, scales=None):
    best = best_match(screen_bgr, template, scales)
    if best and best[2] >= relax(threshold):
        if threshold<.90 or not compat.compact_capture(_scale) or best[2]>=threshold:
            return best
    if compat.compact_capture(_scale):
        compact=compat.compact_match(screen_bgr,template,_scale,threshold=threshold,
            sizes=tuple(scales) if scales else (1.,.9,1.1,.8,1.2,.7,1.3,1.4))
        if compact is not None:return compact
    if best and best[2]>=relax(threshold):return best
    return None


# --- Monitor turned off (DisplayPort drops the display when the monitor is switched off) ---
_MONITOR_OFF_RETRY_INTERVAL = 2.0   # seconds between reinit attempts while the monitor is off
_monitor_was_off = False            # used to log "monitor back" once


def _reinit_mss():
    """Create a fresh mss instance (called when a grab fails or returns a black frame).
    Returns True when the new instance works, False when the monitor is still unreachable."""
    global _sct, _monitor, _scale
    with _sct_lock:
        # Close the stale instance cleanly (best-effort).
        try:
            if _sct is not None:
                _sct.close()
        except Exception:  # noqa: BLE001
            pass
        new_sct = None
        try:
            new_sct = mss.mss()
            mon = pick_monitor(new_sct.monitors)
            # Quick sanity-grab to confirm the monitor is really back.
            test = np.array(new_sct.grab(mon))
            if test.max() == 0:
                new_sct.close()
                return False
            _sct = new_sct
            _monitor = mon
            area = adaptive_capture_area() or _monitor
            _scale = FORCE_SCALE if FORCE_SCALE else area["height"] / BASE_HEIGHT
            return True
        except Exception:  # noqa: BLE001
            try:
                if new_sct is not None:
                    new_sct.close()
            except Exception:  # noqa: BLE001
                pass
            return False


def _to_points(img):
    """macOS Retina: mss returns the screenshot in real pixels (2x) while the monitor size and the
    mouse use points. Bring it to the monitor size so every position / scale below stays right."""
    if IS_MAC and _monitor and img.shape[1] != _monitor["width"]:
        img = cv2.resize(img, (_monitor["width"], _monitor["height"]), interpolation=cv2.INTER_AREA)
    return img


def _background_capture_if_needed():
    if _background_unfocused():
        area = _background_backend.geometry()
        return _background_backend.capture(), area
    return None, None


def grab_screen():
    """The screen as a BGR image, always scaled to 1080p size so the template images (which are
    1080p) match on any resolution. Positions in this image are 1080p positions: multiply by
    _scale to get real screen pixels.

    If the monitor is turned off (physical button), mss raises or returns a black frame.
    The function then waits in a loop, logging once, until the monitor comes back, and
    continues transparently so the macro never crashes or stops. Stop (F7) still works
    while it waits."""
    global _monitor_was_off, _scale, _capture_rect
    background_failure_since = None
    while True:
        try:
            client = adaptive_capture_area()
            area = client or _monitor
            bg_frame, bg_area = _background_capture_if_needed()
            if bg_frame is not None:
                img = bg_frame
                area = bg_area
                client = bg_area
            else:
                shot = np.array(_sct.grab(area))
                img = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
            if not client:
                img = _to_points(img)  # unchanged Retina/monitor behavior in Legacy mode
            scale = (FORCE_SCALE if FORCE_SCALE else area["height"] / BASE_HEIGHT)
            # An all-black frame means the monitor is off (or going to sleep).
            if img.max() == 0 and not state.get("reconnecting"):
                raise OSError("All-black frame - monitor appears to be of")
            if _monitor_was_off:
                _monitor_was_off = False
                log("Monitor is back - resuming screen detection")
            if abs(scale - 1.0) > 0.01:
                interp = cv2.INTER_AREA if scale > 1 else cv2.INTER_CUBIC
                img = cv2.resize(img, None, fx=1 / scale, fy=1 / scale, interpolation=interp)
            # Publish the geometry only after a successful frame capture.
            _scale = scale
            _capture_rect = dict(area)
            if _background_run_enabled:
                state.pop('_background_capture_warning', None)
            return img
        except SystemExit:
            raise
        except BackgroundModeUnavailable as err:
            # Never fall back to the foreground desktop. A persistent fault
            # must stop the run rather than leave held keys/waits running forever.
            if state['quit']:
                raise SystemExit
            if not _background_run_enabled:
                raise
            msg = str(err)
            if state.get('_background_capture_warning') != msg:
                state['_background_capture_warning'] = msg
                log('Background Beta capture warning: ' + msg)
            if background_failure_since is None:
                background_failure_since = time.monotonic()
            if time.monotonic() - background_failure_since >= 12.0:
                raise BackgroundModeUnavailable('Background Beta stopped after 12s capture failure: ' + msg) from err
            time.sleep(0.25)
        except Exception as exc:  # noqa: BLE001
            if _background_run_enabled:
                if state['quit']:
                    raise SystemExit
                msg = type(exc).__name__
                if state.get('_background_capture_warning') != msg:
                    state['_background_capture_warning'] = msg
                    log('Background Beta capture unavailable: ' + msg)
                if background_failure_since is None:
                    background_failure_since = time.monotonic()
                if time.monotonic() - background_failure_since >= 12.0:
                    raise BackgroundModeUnavailable('Background Beta stopped after 12s capture failure: ' + msg) from exc
                time.sleep(0.25)
                continue
            if not _monitor_was_off:
                _monitor_was_off = True
                log("Monitor appears to be off - waiting for it to come back (screen detection paused)")
            if state["quit"]:
                raise SystemExit
            # Try to reconnect mss; if it fails, wait and try again (in short steps, so Stop works).
            if not _reinit_mss():
                end = time.time() + _MONITOR_OFF_RETRY_INTERVAL
                while time.time() < end:
                    if state["quit"]:
                        raise SystemExit
                    time.sleep(0.1)


def red_mask(bgr):
    """Black/white image of the red text pixels (so the changing background doesn't matter)."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return (cv2.inRange(hsv, (0, 120, 90), (10, 255, 255))
            | cv2.inRange(hsv, (170, 120, 90), (180, 255, 255)))


def check_grabbed(screen):
    """If the YOUR STREAK IS IN DANGER text is on screen, press the escape key."""
    global _last_grab
    if _grab_template is None or time.time() - _last_grab < GRAB_REPEAT:
        return
    if settings["family"] in ("Shiki", "Female Raid", *ATTACK_FAMILIES):
        return   # Raid skill 1 is handled by the combat scheduler, not grabbed-text recognition
    if find_template(red_mask(screen), _grab_template, GRAB_THRESHOLD):
        _last_grab = time.time()
        log(f"Grabbed! Pressing {KEY_GRAB.upper()}")
        tap(KEY_GRAB)


def icon_visible():
    frame = grab_screen()
    hit = find_quality_template(frame, _start_template, START_THRESHOLD)
    if not hit and _background_run_enabled:
        # Client-area (rather than whole-monitor) capture can alter HUD size.
        # Throttle the extra multi-scale pass to avoid 20 expensive full-frame
        # scans/second with FAST_START_POLL, and do not lower old thresholds.
        now = time.monotonic()
        if now - state.get('bg_start_extra_at', 0.0) >= 0.65:
            state['bg_start_extra_at'] = now
            hit = find_quality_template(frame, _start_template, START_THRESHOLD,
                                        scales=[0.85, 0.93, 1.0, 1.07, 1.15])
    return hit is not None


# --------------------- tick / wait (stay responsive) --------------------
def load_alt_retry():
    """alt_retry_button.png (and image/low quality fix/alt_retry_button.png): the whole button.
    Two looks are made of it: the whole picture and the RETRY word only (the "(0/1)" counter
    changes). dx = how far the picture's centre is from the whole button's centre, so a match
    can be turned back into the button centre for the click."""
    _alt_retry_templates.clear()
    try:
        whole = load_quality_templates(ALT_RETRY_FILE)
    except FileNotFoundError:
        return
    _alt_retry_templates.append((whole, 0))
    x0, x1 = ALT_RETRY_WORD_COLS
    word, dx = {}, 0
    for quality, img in whole.items():
        name = ALT_RETRY_FILE if quality == "normal" else os.path.join(LOW_FOLDER, ALT_RETRY_FILE)
        if override_path(name):
            continue     # the user's own picture: the word columns are the built-in one's, skip the crop
        w = img.shape[1]
        if 0 <= x0 < x1 <= w:
            word[quality] = img[:, x0:x1]
            dx = w / 2 - (x0 + x1) / 2
    if word:
        _alt_retry_templates.append((word, dx))
    # User's raid capture: keep this additional fallback so Attack Titan Retry
    # can be found without creating or renaming any image file.
    try:
        user_retry_button = load_quality_templates("retry_button.png")
    except FileNotFoundError:
        pass
    else:
        _alt_retry_templates.append((user_retry_button, 0))
        log("retry_button.png loaded as an additional Retry fallback")
    log(f"{ALT_RETRY_FILE} loaded - used as an extra check for the retry button")


_last_debug_log = 0.0


def _log_retry_score(screen, scales):
    """RETRY_DEBUG: log the best retry score (even when it is below the threshold)."""
    global _last_debug_log
    if time.time() - _last_debug_log < 5:
        return
    _last_debug_log = time.time()
    for quality, tpl in _retry_template.items():
        best = best_match(screen, tpl, scales)
        if best:
            log(f"[debug] retry best score ({quality}): {best[2]:.3f} "
                f"(needs {relax(THRESHOLD):.2f}), template size {best[3]}x{best[4]}")


_retry_scans = 0


def _match_retry(screen, scales):
    """retry_text.png first, then alt_retry_button.png, at the given template sizes.
    Returns (match, quality, size) or None. size = how much bigger/smaller than the picture."""
    # Female Raid accepts Retry only in _retry_inside_panel(). Search that
    # region plus sufficient template/offset padding, not the entire screen.
    # Keep exact BGR matching and translate the result back to frame coordinates.
    def probe(templates, threshold, offset=0):
        if settings["family"] != "Female Raid" or not templates:
            return find_quality_template(screen, templates, threshold, scales)
        h, w = screen.shape[:2]
        factor = max(scales or SCALES)
        padx = max(int((tpl.shape[1] + abs(offset))*factor)+2 for tpl in templates.values())
        pady = max(int(tpl.shape[0]*factor)+2 for tpl in templates.values())
        x0, y0 = max(0,int(.40*w)-padx), max(0,int(.56*h)-pady)
        x1, y1 = min(w,int(.79*w)+padx+1), min(h,int(.94*h)+pady+1)
        hit = find_quality_template(screen[y0:y1,x0:x1], templates, threshold, scales)
        if not hit:
            return None
        (x,y,score,tw,th), quality = hit
        return (x+x0,y+y0,score,tw,th),quality
    found = probe(_retry_template, THRESHOLD)
    if found and found[0][2] < THRESHOLD:
        found = None
    if found:
        match, quality = found
        return match, quality, match[3] / _retry_template[quality].shape[1]
    for templates, dx in _alt_retry_templates:
        alt = probe(templates, ALT_RETRY_THRESHOLD, dx)
        if alt and alt[0][2] >= ALT_RETRY_THRESHOLD:
            (cx, cy, score, w, h), quality = alt
            size = w / templates[quality].shape[1]
            # centre of the whole button (dx is in picture pixels, so it grows with the size)
            return (cx + dx * size, cy, score, w, h), quality, size
    return None


def _hybrid_retry_candidate(screen, scales=None):
    """Opt-in: check near misses ONLY inside the existing Retry panel.

    Original retry_text and alt_retry_button checks always run first.
    Does not click: the watchdog/foreground must still verify fresh frames.
    """
    if settings.get('recognition_mode') != 'hybrid_beta' or get_hybrid_advisor() is None:
        return None
    h, w = screen.shape[:2]
    roi = (int(.40*w), int(.56*h), int(.79*w), int(.94*h))
    # The original scanner already covered the full frame. Only recheck the
    # smaller valid results panel (~15% of the screen) for borderline misses.
    panel = screen[roi[1]:roi[3], roi[0]:roi[2]]
    for templates, label, threshold, offset in (
            (_retry_template or {}, 'retry_text', THRESHOLD, 0),
            *((t, 'alt_retry_button', ALT_RETRY_THRESHOLD, dx)
              for t, dx in _alt_retry_templates)):
        candidates = []
        for quality, tpl in templates.items():
            cand = best_match(panel, tpl, scales)
            if cand is not None and cand[2] < threshold:
                px, py, score, tw, th = cand
                full_cand = (px + roi[0], py + roi[1], score, tw, th)
                candidates.append((score, full_cand, quality, tpl))
        for _score, cand, quality, tpl in sorted(candidates, reverse=True, key=lambda v:v[0]):
            if hybrid_confirm(screen, label, cand, threshold, roi):
                cx, cy, score, cw, ch = cand
                ratio = cw / tpl.shape[1]
                # Legacy alt button has an offset to center the clickable target.
                return (cx + offset * ratio, cy, score, cw, ch), quality, ratio
    return None


def find_retry(screen):
    """The retry button: retry_text.png first, then (extra check) alt_retry_button.png.
    Returns (match, quality) like find_quality_template, or None.

    Not 1080p: the size that matched last time (settings "retry_scale", saved in the json) is
    tried first. Only when it misses are the other sizes (RETRY_SCALES) tried - and if one of
    those matches, it becomes the saved size from then on."""
    from thebums_universal_reconnect import modal_present
    global _retry_scans
    if abs(_scale - 1.0) <= 0.01:
        found = _match_retry(screen, None)
        if not found:
            found = _hybrid_retry_candidate(screen)
        return found[:2] if found and not modal_present(screen) else None
    if RETRY_DEBUG:
        _log_retry_score(screen, RETRY_SCALES)
    saved = settings.get("retry_scale")
    found = _match_retry(screen, [saved]) if saved else None
    if not found:
        # the other sizes cost more: with a saved size they are tried every 4th scan only
        _retry_scans += 1
        if not saved or _retry_scans % 4 == 0:
            found = _match_retry(screen, RETRY_SCALES)
            if found:
                size = min(RETRY_SCALES, key=lambda sc: abs(sc - found[2]))
                if saved is None or abs(size - saved) > 0.001:
                    settings["retry_scale"] = size
                    save_stats()
                    log(f"Retry button matched at size x{size:.2f} (score {found[0][2]:.2f}) "
                        "- saved, it is tried first from now on")
    if not found:
        found = _hybrid_retry_candidate(screen, [saved] if saved else RETRY_SCALES)
    return found[:2] if found and not modal_present(screen) else None


def _retry_watch_capture(sct):
    """Read one screen in this thread's own MSS context; never touch the macro's MSS handle."""
    client = adaptive_capture_area()
    area = client or _monitor
    bg_frame, bg_area = _background_capture_if_needed()
    if bg_frame is not None:
        frame = bg_frame
        area = bg_area
        client = bg_area
    else:
        shot = np.asarray(sct.grab(area))
        frame = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
    if not client and IS_MAC and frame.shape[1] != _monitor["width"]:
        frame = cv2.resize(frame, (_monitor["width"], _monitor["height"]), interpolation=cv2.INTER_AREA)
    if frame.max() == 0:
        return None
    scale = FORCE_SCALE if FORCE_SCALE else area["height"] / BASE_HEIGHT
    if abs(scale - 1.0) > .01:
        interp = cv2.INTER_AREA if scale > 1 else cv2.INTER_CUBIC
        frame = cv2.resize(frame, None, fx=1 / scale, fy=1 / scale, interpolation=interp)
    _publish_shared_scan(frame, area, scale)
    return frame


def _retry_inside_panel(match, frame):
    cx, cy = match[0], match[1]
    h, w = frame.shape[:2]
    return (0.40*w < cx < 0.79*w and 0.56*h < cy < 0.94*h)


def _retry_watch_match(frame, count):
    """Use original Retry templates, with a cheap cached-size probe and periodic scale sweep."""
    if abs(_scale - 1.0) <= .01:
        found = _match_retry(frame, None)
    else:
        saved = settings.get("retry_scale")
        found = _match_retry(frame, [saved]) if saved else None
        if not found and (not saved or count % 4 == 0):
            found = _match_retry(frame, RETRY_SCALES)
    if not found:
        saved = settings.get("retry_scale")
        found = _hybrid_retry_candidate(frame, None if abs(_scale - 1.0) <= .01
                                         else ([saved] if saved else RETRY_SCALES))
    if not found:
        return None
    (cx, cy, score, tw, th), quality, _scale_of_match = found
    h, w = frame.shape[:2]
    # Retry is in the game's central bottom results panel, not in macro logs / HUD labels.
    if not _retry_inside_panel(found[0], frame):
        return None
    if universal_rc.modal_present(frame):
        return None
    return found


def _retry_watch_worker(stop):
    global _retry_watch_hit, _rc_watch_hit
    seen, consecutive, n = None, 0, 0
    try:
        with mss.mss() as scout:
            while not stop.wait(_watchdog_scan_interval()):
                if state["quit"]:
                    break
                check_macro_health()
                # Reconnect must still be OBSERVED while paused (never clicked).
                # The foreground tick blocks input until the user resumes.
                if _monitor is None:
                    continue
                try:
                    captured_at = time.monotonic()
                    reward_context = reward_capture_context()
                    reward_window = bool(state.get('raid_terminal_wait') or state.get('raid_chest_active')
                                         or state.get('reward_terminal_mission') == state.get('grid_mission',0))
                    frame = _retry_watch_capture(scout)
                    n += 1
                    # A single capture feeds both passive observers.
                    if _disconnect_template is not None and frame is not None:
                        if settings['reconnect'].get('method')=='image' or state.get('recording_input_active'):
                            tpl=_disconnect_template.get('normal')
                            hit=bool(tpl is not None and
                                     (lambda m: m is not None and m[2]>=.90)(best_match(frame,tpl)))
                            if not hit:
                                hit = image_rc.find_scaled_reconnect(frame, tpl) is not None
                        else:
                            dm=find_quality_template(frame,_disconnect_template,RECONNECT_THRESHOLD)
                            hit=bool(dm and dm[0][2]>=RECONNECT_THRESHOLD)
                        # Roblox also has a Leave-only disconnect dialog (e.g.
                        # Error 282). The old rc_reconnect.png cannot see it.
                        # Keep OpenCV and confirm twice on shared frames.
                        leave_hit=image_rc.find_leave_disconnect(frame) is not None
                        kind='leave' if leave_hit else 'reconnect' if hit else None
                        universal_checked = kind is None and settings['reconnect'].get('method')=='image'
                        if universal_checked and universal_rc.modal_present(frame):
                            kind='universal'
                        if not stop.is_set():
                            publish_reconnect_observation(kind,captured_at,
                                negative_frame=frame if universal_checked and kind is None else None)
                    # Keep Retry verification prioritized near results; slower
                    # while combat animation is active to reduce CPU.
                    retry_scan = _watchdog_scan_retry(n)
                    if state.get('_rc_watch_kind'):
                        retry_scan = False
                    recording_scan=bool(frame is not None and retry_scan and state.get('recording_input_active'))
                    if recording_scan:
                        rec_hit=recording_guarded_result(frame)
                        found=(*rec_hit,1.) if rec_hit else None
                    else:
                        found = (_retry_watch_match(frame, n) if frame is not None and retry_scan
                                 else None)
                    watch=state.get('recording_watch')
                    if watch:
                        recording_result_observer(frame, found, retry_scan, captured_at, guarded=recording_scan)
                        detector=watch.get('heat_detector')
                        if detector is not None and frame is not None and watch.get('departed') and not state.get('_rc_watch_kind'):
                            if watch.get('handoff') or watch.get('terminal_candidate') is not None or (retry_scan and (found or watch.get('chest_streak'))):
                                watch['heat_sample']=(captured_at,False,None)
                            else:
                                hud,heat,_,_=detector.observe_skills(frame,strict_heat=True)
                                watch['heat_sample']=(captured_at,hud,heat)
                    # Same watchdog acquisition, no extra captures or matching.
                    if not stop.is_set() and (reward_window or found is not None):
                        submit_reward_capture(reward_context, frame)
                    if (frame is not None and retry_scan and not stop.is_set()
                            and settings["family"] in ("Female Raid", ATTACK_BLOOD_KEY)):
                        # Freshness is measured from capture, not from the end
                        # of a potentially slow matcher. A fault cannot extend it.
                        state["female_exact_retry_at"] = captured_at
                except Exception as e:  # screenshot interruptions should never stop the real macro
                    if not stop.is_set():
                        state.pop("female_exact_retry_at", None)
                        state.pop("_rc_negative_frame", None)
                    if n % 20 == 0:
                        log(f"Retry watchdog temporarily unable to read screen: {type(e).__name__}")
                    seen, consecutive = None, 0
                    continue
                if found:
                    match, quality, _sz = found
                    if seen and quality == seen[1] and abs(seen[0][0] - match[0]) < 16 and abs(seen[0][1] - match[1]) < 16:
                        consecutive += 1
                    else:
                        consecutive = 1
                    seen = (match, quality)
                    if consecutive >= RETRY_WATCH_CONFIRM:
                        with _retry_watch_lock:
                            _retry_watch_hit = (match, quality, frame, time.monotonic())
                else:
                    seen, consecutive = None, 0
                    with _retry_watch_lock:
                        _retry_watch_hit = None
    except Exception as e:
        log(f"Retry watchdog unavailable; the normal Retry scanner remains active: {e}")


def start_retry_watchdog():
    """Start once after screen templates and monitor are ready; observer has NO input privileges."""
    global _retry_watch_stop, _retry_watch_thread, _retry_watch_hit
    stop_retry_watchdog()
    with _retry_watch_lock:
        _retry_watch_hit = None
    _reset_shared_scan()
    _retry_watch_stop = threading.Event()
    _retry_watch_thread = threading.Thread(target=_retry_watch_worker, args=(_retry_watch_stop,), daemon=True,
                                           name="RetryWatchdog")
    _retry_watch_thread.start()
    log("Passive Retry watchdog ON: observing all macro modes without sending inputs")


def stop_retry_watchdog():
    global _retry_watch_stop, _retry_watch_thread, _retry_watch_hit
    if _retry_watch_stop is not None:
        _retry_watch_stop.set()
    _retry_watch_stop = None
    _retry_watch_thread = None
    state.pop("female_exact_retry_at", None)
    state.pop("_rc_negative_frame", None)
    with _retry_watch_lock:
        _retry_watch_hit = None
    _reset_shared_scan()


def cached_retry_hit():
    """Nonblocking flag read - safe to use in every tick, including during keyboard input."""
    if state.get("retry_processing") or state.get("reconnecting") or time.monotonic() < state.get("retry_guard_until", 0.0):
        return None
    with _retry_watch_lock:
        cached = _retry_watch_hit
    if cached and time.monotonic() - cached[3] <= RETRY_WATCH_TTL:
        return cached
    return None


def female_retry_needs_exact(screen):
    """Screen a narrow panel only when a recent exact passive scan is healthy.

    Coarse negative evidence alone is not sufficient when the watchdog is
    unavailable, stale, or Hybrid Beta is enabled. Full verification is still
    required for every positive candidate and all terminal/recovery paths.
    """
    stamp = state.get("female_exact_retry_at")
    if (settings.get("recognition_mode") == "hybrid_beta" or stamp is None
            or time.monotonic()-stamp > 2.5 or time.monotonic()-stamp < 0
            or _retry_watch_thread is None or not _retry_watch_thread.is_alive()):
        return True
    h,w=screen.shape[:2]
    scales=RETRY_SCALES if abs(_scale-1.)>.01 else SCALES
    factor=max(scales)
    for templates, offset, threshold in ((_retry_template or {},0,THRESHOLD),
            *((tpl,dx,ALT_RETRY_THRESHOLD) for tpl,dx in _alt_retry_templates)):
        if not templates:
            continue
        padx=max(int((t.shape[1]+abs(offset))*factor)+2 for t in templates.values())
        pady=max(int(t.shape[0]*factor)+2 for t in templates.values())
        bounds=(max(0.,.40-padx/w),max(0.,.56-pady/h),min(1.,.79+padx/w),min(1.,.94+pady/h))
        # Conservative screening threshold below exact threshold; no action
        # can be initiated from this result alone.
        if locate_raid_fast(screen,templates,bounds,threshold-.08,tuple(scales)):
            return True
    return False


def scan_for_retry(check_grab=True, *, fast_screening=False):
    """Look for the end of the mission once (and for a grab). Raises RetryFound if it is there.
    The end of the mission is the retry button."""
    global _last_scan
    _last_scan = time.time()
    screen = passive_scan_screen()
    if check_grab:
        check_grabbed(screen)
    if fast_screening and not female_retry_needs_exact(screen):
        return
    found = find_retry(screen)
    if found and _retry_inside_panel(found[0], screen):
        # Fast Mode may shorten scan intervals but NEVER bypass confirmation.
        match = found[0]
        time.sleep(RETRY_CONFIRM_DELAY)
        reward_context = reward_capture_context()
        fresh = grab_screen()
        again = find_retry(fresh)
        if (again and _retry_inside_panel(again[0], fresh)
                and abs(again[0][0] - match[0]) <= 15
                and abs(again[0][1] - match[1]) <= 15):
            submit_reward_capture(reward_context, fresh)
            raise RetryFound(again[0], again[1], fresh if tv(settings["family"], "fast_mode") else None)


def _mouse_move_down(pixels):
    """Relative mouse movement (what a locked mouse in Roblox needs to turn the camera)."""
    if _background_unfocused():
        return _background_backend.move_relative(0, pixels)
    if IS_WIN:
        _guard_standard_input('move')
        ctypes.windll.user32.mouse_event(0x0001, 0, int(pixels), 0, 0)   # MOUSEEVENTF_MOVE
    else:
        pydirectinput.moveRel(0, int(pixels), _pause=False)


def look_down(check, seconds=None, pixels=None, settle=0.15, step=None):
    """Press ctrl, move the mouse down for `seconds` (default LOOK_DOWN_TIME), press ctrl again.
    `settle` = pause after the second ctrl (0 = return the moment the look down has ended).
    `check` is called all the time (stop / pause handling, may raise SystemExit)."""
    seconds = LOOK_DOWN_TIME if seconds is None else seconds
    pixels = LOOK_DOWN_PIXELS if pixels is None else pixels
    step = LOOK_DOWN_STEP if step is None else step
    def press_ctrl():
        pydirectinput.keyDown(LOOK_DOWN_KEY)
        try:
            end = time.time() + 0.06
            while time.time() < end:
                check()
                time.sleep(0.01)
        finally:
            pydirectinput.keyUp(LOOK_DOWN_KEY)

    press_ctrl()
    end = time.time() + 0.15                 # let the cursor lock before moving
    while time.time() < end:
        check()
        time.sleep(0.01)
    end = time.time() + seconds
    while time.time() < end:
        check()
        _mouse_move_down(pixels)
        time.sleep(step)
    press_ctrl()
    end = time.time() + settle               # let the cursor unlock before clicking
    while time.time() < end:
        check()
        time.sleep(0.01)


def fix_shift_lock(check):
    """Movement > Fix shift lock at start: press ctrl once (the very start of a mission)."""
    pydirectinput.keyDown(LOOK_DOWN_KEY)
    try:
        end = time.time() + SHIFT_LOCK_FIX_HOLD
        while time.time() < end:
            check()
            time.sleep(0.005)
    finally:
        pydirectinput.keyUp(LOOK_DOWN_KEY)
    end = time.time() + SHIFT_LOCK_FIX_SETTLE
    while time.time() < end:
        check()
        time.sleep(0.005)


def look_up(check, total=None, pixels=None):
    """The look up at the start of a mission: press ctrl, move the mouse up `pixels` in total, press
    ctrl again - the whole thing takes `total` seconds (default LOOK_UP_TIME).
    `check` is called all the time (stop / pause handling, may raise SystemExit)."""
    total = LOOK_UP_TIME if total is None else total
    pixels = LOOK_UP_PIXELS if pixels is None else pixels
    press, lock, unlock = 0.06, 0.08, 0.10         # ctrl held / cursor locks / cursor unlocks
    move = max(0.05, total - 2 * press - lock - unlock)

    def pause(seconds):
        end = time.time() + seconds
        while time.time() < end:
            check()
            time.sleep(0.005)

    def press_ctrl():
        pydirectinput.keyDown(LOOK_DOWN_KEY)
        try:
            pause(press)
        finally:
            pydirectinput.keyUp(LOOK_DOWN_KEY)

    press_ctrl()
    pause(lock)
    steps = max(1, int(move / LOOK_DOWN_STEP))
    done = 0
    for i in range(1, steps + 1):                  # spread the pixels evenly, no rounding loss
        check()
        target = round(pixels * i / steps)
        if target > done:
            _mouse_move_down(-(target - done))     # negative = up
            done = target
        time.sleep(move / steps)
    press_ctrl()
    pause(unlock)


def click_middle(cx, cy):
    from thebums_input import positioned_click
    return positioned_click(pydirectinput,cx,cy,sleep=time.sleep)


def rescue_clicks(debug=False, reason=None):
    """Stuck mission (longer than the failsafe time): spam ability 2, wait, look at the ground
    (ctrl, mouse down for 2s, ctrl), then click (X centre / 80% Y, or the coordinate picked in
    Settings) every RESCUE_CLICK_DELAY seconds until the retry button can be seen. The retry button being found raises RetryFound, so the normal
    end-of-mission handling takes over."""
    if reason and settings["family"] in COLOSSAL_RAIDS:
        if not raid_runtime_recovery_check(force=True, allow_rescue=False):
            return  # possible terminal transition; do not start Eject yet
    state["rescuing"] = True
    state["rescue_t0"] = None if debug else time.time()   # diagnostic only; FS2 uses mission start
    if not debug:
        state["rescued"] = True
    release_all_keys()
    for held in list(_custom_held):
        try:
            pydirectinput.keyUp(held)
        except Exception:  # noqa: BLE001
            pass
    _custom_held.clear()
    _skip_spam["until"] = 0.0
    if not debug:
        notify_rescue_async(False, counters()[0]["missions"])  # Discord: stuck, trying to eliminate
    cx, cy = failsafe_click_point(*failsafe_default_point())
    where = "the picked spot" if (cx, cy) != failsafe_default_point() else "bottom-centre (50% X, 80% Y)"
    look = bool(settings["failsafe"]["look_down"])      # Settings > Recovery > Failsafe > Look down
    ground = "looking at the ground, " if look else ""
    if reason:      # raid failsafe
        log(f"Raid failsafe ({reason}) - ejecting, {ground}"
            f"then clicking {where} ({cx}, {cy}) until retry shows up")
        show("Stuck raid", f"Ejecting, {ground}then clicking {where}")
    else:
        log(f"Mission is taking longer than {mission_timeout():g}s - ejecting, {ground}"
            f"then clicking {where} ({cx}, {cy}) until retry shows up")
        show("Stuck mission", f"Ejecting, {ground}then clicking {where}")

    def click_phase():
        """Click every RESCUE_CLICK_DELAY seconds until retry shows up."""
        while True:
            tick(scan_retry=False)                      # stop / pause
            loop_start = time.time()
            scan_for_retry()                            # raises RetryFound when it is visible
            if reason and settings["family"] in COLOSSAL_RAIDS:
                # Route the correct Female/Attack chest handler via its existing exception.
                if not raid_runtime_recovery_check(force=True, allow_rescue=False, retry_checked=True):
                    time.sleep(.05)
                    continue  # uncertain heading: do not click the rescue spot
            elif reason and "finish" in _raid_templates:  # legacy/custom raid path
                fin = raid_find("finish", grab_screen())
                if fin:
                    log("Raid failsafe: finish button seen - failsafe stopped")
                    state["rescuing"] = False
                    raid_finish(fin)
                    raise RaidFinished
            click_middle(cx, cy)
            end = loop_start + RESCUE_CLICK_DELAY      # click-to-click gap = exactly the delay
            while time.time() < end:
                tick(scan_retry=False)
                time.sleep(0.05)

    try:
        if debug:
            log("DEBUG F3+K: running the rescue now")
        # always use ability 2 (ejects the player if shifted), then wait before looking down
        rescue_title = "Stuck raid" if reason else "Stuck mission"
        show(rescue_title, f"Spamming ability 2 for {STILL_SHIFTED_SPAM_TIME:g}s")
        log(f"Rescue: spamming ability 2 for {STILL_SHIFTED_SPAM_TIME:g}s, the {STILL_SHIFTED_WAIT:g}s "
            f"wait starts {STILL_SHIFTED_WAIT_START:g}s after the spam started")
        spam_start = time.time()
        wait_end = spam_start + STILL_SHIFTED_WAIT_START + STILL_SHIFTED_WAIT
        spam_key_for(KEY_ABILITY_1ST, STILL_SHIFTED_SPAM_TIME, STILL_SHIFTED_SPAM_INTERVAL,
                     "ability 2")
        while True:     # the rest of the wait (it started during the spam)
            remaining = wait_end - time.time()
            if remaining <= 0:
                break
            show(rescue_title, f"Waiting {remaining:.0f}s before "
                                  f"{'looking down' if look else 'clicking'}")
            wait(min(0.5, remaining))
        if look:        # ctrl, mouse down, ctrl - off by default (on some setups the camera goes UP)
            fsl = settings["failsafe"]      # Failsafe > Configure: time / pixels / step delay
            look_down(lambda: tick(scan_retry=bool(reason)), seconds=fsl["look_time"],
                      pixels=fsl["look_pixels"], step=fsl["look_step"])
        click_phase()
    finally:
        state["rescuing"] = False
        state["rescue_t0"] = None


_fs_test = {"cancel": threading.Event(), "thread": None, "msgs": queue.Queue()}


def failsafe_test_running():
    th = _fs_test["thread"]
    return th is not None and th.is_alive()


def failsafe_test_stop():
    _fs_test["cancel"].set()


def failsafe_test_start(countdown=3.0, clicks=5):
    """Failsafe > Test: only the look down (if it is on) and the clicking part of the rescue, once
    - no ability 2, no waiting, no retry detection. Messages go to _fs_test["msgs"] as
    (text, kind) with kind None / "good" / "error" / "done"."""
    cancel = _fs_test["cancel"]
    cancel.clear()
    msgs = _fs_test["msgs"]

    def check():
        if cancel.is_set() or state["quit"]:
            raise SystemExit

    def nap(seconds):
        end = time.time() + seconds
        while time.time() < end:
            check()
            time.sleep(0.02)

    def run():
        try:
            fs = dict(settings["failsafe"])
            left = countdown
            while left > 0:
                msgs.put((f"Test: click into Roblox - starting in {left:.0f}s", None))
                nap(min(1.0, left))
                left -= 1.0
            with mss.mss() as sct:
                m = pick_monitor(sct.monitors)
            dx, dy = m["left"] + m["width"] // 2, m["top"] + int(m["height"] * FAILSAFE_DEFAULT_Y)
            cx, cy = (fs["click_x"], fs["click_y"]) if (
                fs["click_x"] is not None and fs["click_y"] is not None) else (dx, dy)
            if fs["look_down"]:
                msgs.put((f"Test: looking down ({fs['look_time']:g}s, {fs['look_pixels']}px "
                          f"every {fs['look_step']:g}s)", None))
                look_down(check, seconds=fs["look_time"], pixels=fs["look_pixels"],
                          step=fs["look_step"])
            else:
                msgs.put(("Test: look down is off - clicking only", None))
            for i in range(1, clicks + 1):
                check()
                msgs.put((f"Test: click {i}/{clicks} at {cx}, {cy}", None))
                click_middle(cx, cy)
                nap(RESCUE_CLICK_DELAY)
            msgs.put(("Test finished", "good"))
        except SystemExit:
            msgs.put(("Test stopped", None))
        except Exception as exc:  # noqa: BLE001
            msgs.put((f"Test failed: {exc}", "error"))
        finally:
            try:
                pydirectinput.keyUp(LOOK_DOWN_KEY)      # never leave ctrl held
            except Exception:  # noqa: BLE001
                pass
            msgs.put(("", "done"))

    th = threading.Thread(target=run, daemon=True)
    _fs_test["thread"] = th
    th.start()


def reconnect_seen(kind):
    """True when the Select / Play picture of Reconnect is on the screen right now."""
    tpl = _reconnect_images.get(kind)
    return bool(tpl) and bool(find_quality_template(grab_screen(), tpl, RECONNECT_THRESHOLD))


def reconnect_wait_for(gate, i, total, name):
    """Wait until the Select / Play picture is on screen. False when it has not shown within
    RECONNECT_IMAGE_TIMEOUT."""
    label = RECONNECT_IMAGE_NAMES[gate]
    give_up = time.time() + RECONNECT_IMAGE_TIMEOUT
    while not reconnect_seen(gate):
        left = give_up - time.time()
        if left <= 0:
            log(f'Reconnect: the "{label}" picture did not show within '
                f"{RECONNECT_IMAGE_TIMEOUT:g}s - {name} was not clicked")
            return False
        show("Reconnecting", f'Step {i}/{total}: waiting for "{label}" to show ({left:.0f}s)')
        wait(0.5, scan=False)
    log(f'Reconnect: "{label}" seen')
    return True


def reconnect_countdown(i, total, name, seconds):
    end = time.time() + seconds
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            break
        show("Reconnecting", f"Step {i}/{total}: {name} in {remaining:.0f}s")
        wait(min(0.5, remaining), scan=False)


def reconnect_modifier_mode():
    fam = settings['family']
    if fam == 'Female Raid': return 'female'
    if fam in ATTACK_FAMILIES: return 'attack'
    if not family_is_raid(fam): return 'mission'
    return None


def active_modifier_profile():
    mode = reconnect_modifier_mode()
    if mode is None: return None
    profile = modifiers.clean_profiles(settings['reconnect'].get('modifier_profiles'))[mode]
    return (mode, profile) if profile['enabled'] else None


def make_modifier_runner(matcher, mode, profile, capture, convert, check, progress):
    if not IS_WIN or _background_run_enabled:
        raise image_rc.ReconnectError('Modifiers require foreground Roblox on Windows')
    if settings.get('adaptive_resolution', False):
        raise image_rc.ReconnectError('Video-calibrated Modifiers requires Legacy capture for this test build')
    vision=modifier_scroll.MenuVision(os.path.dirname(asset_path('modifiers_video/panel.png')),mode)
    initial_area=roblox_area()
    if not initial_area:raise image_rc.ReconnectError('Modifiers: Roblox client unavailable')
    def disconnected(frame):
        return bool(matcher.find(frame,'reconnect') or image_rc.find_leave_disconnect(frame))
    def foreground():
        check()
        try:
            backend=_BackgroundRobloxWindow(); hwnd=backend.bind()
            if not hwnd or backend.unfocused():raise image_rc.ReconnectError('Modifiers: focus Roblox')
            if roblox_area()!=initial_area:raise image_rc.ReconnectError('Modifiers: Roblox window changed')
        except image_rc.ReconnectError:raise
        except Exception as exc:raise image_rc.ReconnectError('Modifiers: foreground unavailable') from exc
    def guarded_capture():
        foreground(); frame=capture(); foreground(); return frame
    def move_safe(x,y):
        foreground();pydirectinput.moveTo(x,y);foreground()
        if not chest_pointer_safe(x,y):raise image_rc.ReconnectError('Modifiers: focus or pointer changed')
    def safe_click(hit):
        from thebums_input import positioned_click, InputRejected
        x,y=convert(hit.x,hit.y)
        try:
            positioned_click(pydirectinput,x,y,sleep=time.sleep,guard=foreground,
                pointer_safe=chest_pointer_safe,geometry_safe=lambda:convert(hit.x,hit.y)==(x,y))
        except InputRejected as exc:
            raise image_rc.ReconnectError('Modifiers: '+str(exc)) from exc
        if hit.name!='start':
            # Preserve modifier-specific post-click hover removal.
            time.sleep(.15)
            nx,ny=convert(960,310);move_safe(nx,ny)
    def safe_scroll(hit,direction):
        x,y=convert(hit.x,hit.y);move_safe(x,y);check()
        if convert(hit.x,hit.y)!=(x,y) or not chest_pointer_safe(x,y):raise image_rc.ReconnectError('Modifiers: target changed before scroll')
        ctypes.windll.user32.mouse_event(0x0800,0,0,ctypes.c_ulong(120*direction).value,0)
    return modifier_scroll.ScrollRestore(vision,profile['selected'],guarded_capture,safe_click,safe_scroll,check,disconnected,progress)


def restore_reconnect_modifiers(matcher, mode, profile):
    # The existing reconnect owner retains exclusive input ownership.
    def check():
        tick(scan_retry=False)
        if state.get('quit'):raise SystemExit
        if state.get('paused'):raise image_rc.ReconnectError('Modifiers: paused')
    def progress(msg):
        show('Reconnecting',msg);log('Reconnect: '+msg)
    return make_modifier_runner(matcher,mode,profile,grab_screen,frame_to_screen,check,progress).run()


def start_modifier_test(mode, selected, start_after=False):
    """DEVELOPMENT ONLY: same restore routine, no reconnect, no combat, no stats."""
    global worker
    with _update_install_guard:
        if running() or failsafe_test_running():raise image_rc.ReconnectError('Stop all macro/test runs first')
        if any(_update.get(k) for k in ('install_launched','handoff_pending','handoff_uncertain')):
            raise image_rc.ReconnectError('Update is pending; test unavailable')
        if not IS_WIN or settings.get('background_mode') or settings.get('adaptive_resolution'):
            raise image_rc.ReconnectError('Test requires Windows, Standard/Legacy capture')
        if FORCE_SCALE:
            raise image_rc.ReconnectError('Test requires default capture scale')
        profile={'selected':list(selected)}
        state.update(quit=False,paused=False,phase_status='waiting',user_stopped=False,session_active=True,manual_start=False)
        def check():
            if state.get('quit'):raise SystemExit
            if state.get('paused'):raise image_rc.ReconnectError('Test paused; stopped before next input')
        def work():
            outcome='Modifier test cancelled';started=False
            try:
                for n in range(5,0,-1):
                    log(f'Modifier test: switch to Roblox lobby in {n}s')
                    for _ in range(10):check();time.sleep(.1)
                if settings.get('auto_monitor',True):auto_detect_roblox_monitor()
                with mss.mss() as sct:
                    mon=dict(pick_monitor(sct.monitors))
                    if (mon['width'],mon['height']) not in ((1920,1080),(1918,1078)):
                        raise image_rc.ReconnectError('Initial test supports only calibrated 1920x1080 Legacy monitor')
                    initial=roblox_area()
                    if not initial:raise image_rc.ReconnectError('Roblox window unavailable')
                    def geometry():
                        if roblox_area()!=initial:raise image_rc.ReconnectError('Roblox window changed during test')
                    def capture():
                        check();geometry();return cv2.cvtColor(np.array(sct.grab(mon)),cv2.COLOR_BGRA2BGR)
                    def convert(x,y):
                        geometry();return mon['left']+int(x),mon['top']+int(y)
                    matcher=image_rc.ImageMatcher(image_reconnect_folder())
                    runner=make_modifier_runner(matcher,mode,profile,capture,convert,check,lambda msg:log('Modifier test: '+msg))
                    runner.run()
                    if start_after:runner.start();started=True
                    outcome='Modifier test: verified '+('START clicked; combat macro not running' if started else 'lobby; START not clicked')
                    log(outcome)
            except SystemExit:log(outcome)
            except Exception as exc:
                outcome='Modifier test failed: '+str(exc);log(outcome)
            finally:
                state.update(quit=False,paused=False,session_active=False,user_stopped=True,manual_start=False)
                ev.put(('done',))
                ev.put(('modifier_test_result', outcome, started))
        worker=threading.Thread(target=work,daemon=True);worker.start()
        ev.put(('status','waiting'))



def start_reconnect_test(from_screen, start_after=False):
    """Manual Windows test using production entry/step gates; no combat or accounting."""
    global worker
    if start_after and settings["family"] in LOCKED_BLOOD_FAMILIES:
        raise image_rc.ReconnectError("Locked Until Update: selected Blood Awakening macro")
    if from_screen not in ('game_page','slot'):
        raise image_rc.ReconnectError('Choose Game Page or Slot A')
    with _update_install_guard:
        if running() or failsafe_test_running():raise image_rc.ReconnectError('Stop the current macro or test first')
        if any(_update.get(k) for k in ('install_launched','handoff_pending','handoff_uncertain')):
            raise image_rc.ReconnectError('An application update is pending')
        if not IS_WIN or settings.get('background_mode'):
            raise image_rc.ReconnectError('Reconnect test requires Windows Standard Mode')
        if settings['reconnect'].get('method')!='image' or reconnect_missing():
            raise image_rc.ReconnectError('Complete the Image Recognition reconnect settings first')
        state.update(quit=False,paused=False,phase_status='waiting',manual_start=False,
                     reconnecting=False,mission_t0=None,retry_processing=False,rescuing=False)
        def work():
            global _sct,_monitor,_scale,_capture_rect,_adaptive_run_enabled
            global _background_run_enabled,_background_backend,_standard_guard
            global _start_template,_retry_template,_attack_start_template,_female_buff_hud
            outcome='Reconnect test cancelled';success=False
            saved_raid_templates=dict(_raid_templates)
            saved=(_sct,_monitor,_scale,_capture_rect,_adaptive_run_enabled,_background_run_enabled,
                   _background_backend,_standard_guard,_start_template,_retry_template,
                   _attack_start_template,_female_buff_hud)
            try:
                for n in range(5,0,-1):
                    show('Reconnect test',f'Focus Roblox in {n} seconds')
                    log(f'Reconnect test: switch to Roblox in {n}s')
                    for _ in range(10):
                        if state.get('quit'):raise SystemExit
                        time.sleep(.1)
                _background_run_enabled=False;_background_backend=None;_standard_guard=None
                _adaptive_run_enabled=bool(settings.get('adaptive_resolution',False))
                _capture_rect=None
                if settings.get('auto_monitor',True):auto_detect_roblox_monitor()
                _sct=mss.mss();_monitor=pick_monitor(_sct.monitors)
                _scale=_screen_scale()
                if not roblox_area() or _BackgroundRobloxWindow().unfocused():
                    raise image_rc.ReconnectError('Focus the Roblox window before testing')
                if start_after:
                    _start_template=load_quality_templates(START_TEMPLATE_FILE)
                    _retry_template=load_quality_templates(TEMPLATE_FILE)
                    _attack_start_template=None;_female_buff_hud=None
                    _raid_templates.clear()
                    for kind,filename in (('skip',RAID_SKIP_FILE),('skip_text','raid_skip_text.png')):
                        try:_raid_templates[kind]=load_quality_templates(filename)
                        except FileNotFoundError:pass
                    if settings['family']=='Female Raid' or custom_native_meta().get('native_profile')=='female':
                        _female_buff_hud=BuffHUD({k:load_template('buff_'+k+'.png') for k in BUFF_TEMPLATE_NAMES})
                    if settings['family'] in COLOSSAL_RAIDS or custom_native_meta().get('native_profile')=='attack':
                        _attack_start_template=load_quality_templates(ATTACK_BLOOD_START_FILE if settings["family"] == ATTACK_BLOOD_KEY else ATTACK_START_FILE)
                if not image_reconnect_rejoin('Manual reconnect test',test_from=from_screen,test_start=start_after):
                    raise image_rc.ReconnectError('Reconnect test did not finish')
                success=True
                outcome=('Reconnect test passed: game started; combat macro not running' if start_after
                         else 'Reconnect test passed: room ready; START not clicked')
            except SystemExit:pass
            except Exception as exc:outcome='Reconnect test failed: '+str(exc)
            finally:
                release_all_keys()
                with _sct_lock:
                    if _sct is not None and _sct is not saved[0]:
                        try:_sct.close()
                        except Exception:pass
                (_sct,_monitor,_scale,_capture_rect,_adaptive_run_enabled,_background_run_enabled,
                 _background_backend,_standard_guard,_start_template,_retry_template,
                 _attack_start_template,_female_buff_hud)=saved
                _raid_templates.clear();_raid_templates.update(saved_raid_templates)
                state.update(quit=False,paused=False,reconnecting=False,mission_t0=None,
                             manual_start=False,retry_processing=False,rescuing=False)
                log(outcome);ev.put(('done',));ev.put(('reconnect_test_result',outcome,success,start_after))
        worker=threading.Thread(target=work,daemon=True);worker.start()
        ev.put(('status','waiting'))

def reconnect_clicks():
    """After the rejoin: click the picked coordinates one by one (the 4 shared ones, then the 4 of
    the Missions / Raids tab). The first click (Pick a slot) waits until the Select picture is on
    screen and happens RECONNECT_FIRST_DELAY seconds later - no other wait before it. Every other
    click waits the Click delay (reconnect_click_delay(), 2.5s by default; the Play click after Create waits the Play delay, 0.5s by default), and Click play (lobby) then also waits until the Play
    picture is on screen. Returns False when a picture did not show within RECONNECT_IMAGE_TIMEOUT
    (nothing more is clicked then), True when every click was made."""
    steps = reconnect_steps()
    profile_at_start = active_modifier_profile() if settings["reconnect"].get("modifier_profiles") else None
    total = len(steps)
    for i, (name, (x, y), gate, key) in enumerate(steps, 1):
        if gate == "select":
            if not reconnect_wait_for(gate, i, total, name):
                return False
            if not state.get("rc_notified"):      # Discord: the game is back (Select seen) - once per rejoin
                state["rc_notified"] = True
                notify_async("Reconnected successfully - the game has loaded, clicking through the lobby now.")
            reconnect_countdown(i, total, name, RECONNECT_FIRST_DELAY)
        else:
            reconnect_countdown(i, total, name, reconnect_play_delay() if key in RECONNECT_PLAY_KEYS
                                else reconnect_click_delay())
            if gate and not reconnect_wait_for(gate, i, total, name):
                return False
        if key in RECONNECT_PLAY_KEYS and profile_at_start:
            mode, profile = profile_at_start
            try:
                matcher = image_rc.ImageMatcher(image_reconnect_folder())
                restore_reconnect_modifiers(matcher,mode,profile)
                tick(scan_retry=False)
                frame=grab_screen(); marker='start' if mode=='mission' else 'raid_start'
                hit=matcher.find(frame,marker)
                if not hit or matcher.find(frame,'reconnect') or image_rc.find_leave_disconnect(frame):
                    raise image_rc.ReconnectError('Modifiers: lobby START not confirmed')
                px,py=frame_to_screen(hit.x,hit.y)
                if abs(x-px)>max(12,hit.width*_scale/2) or abs(y-py)>max(8,hit.height*_scale/2):
                    raise image_rc.ReconnectError('Modifiers: saved START coordinate differs from verified control')
                from thebums_input import positioned_click, InputRejected
                def start_guard():
                    if state.get('quit'):raise SystemExit
                    if state.get('paused'):raise image_rc.ReconnectError('Modifiers: START paused')
                try:
                    positioned_click(pydirectinput,x,y,sleep=time.sleep,guard=start_guard,
                        pointer_safe=chest_pointer_safe,geometry_safe=lambda:frame_to_screen(hit.x,hit.y)==(px,py))
                except InputRejected as exc:
                    raise image_rc.ReconnectError('Modifiers: '+str(exc)) from exc
            except image_rc.ReconnectError as exc:
                log(str(exc));return False
            continue
        show("Reconnecting", f"Step {i}/{total}: clicking {name}")
        log(f"Reconnect step {i}/{total}: clicking {name} ({x}, {y})")
        click_middle(x, y)
    return True


def reconnect_launch(reason):
    """One rejoin: close Roblox, launch the game again (roblox://placeId=...), stay hands off while
    it loads - for at most RECONNECT_LOAD_WAIT seconds: the wait ends as soon as the Select picture
    is on screen."""
    state["rescuing"] = False
    state["rescue_t0"] = None
    state["mission_t0"] = None
    _raid["active"] = False
    _skip_spam["until"] = 0.0
    release_all_keys()
    set_status("waiting")
    show("Reconnecting", "Closing Roblox")
    log(f"Reconnect: {reason} - closing Roblox and rejoining the game")
    if IS_WIN:
        for exe in ("RobloxPlayerBeta.exe", "Windows10Universal.exe"):
            try:
                subprocess.run(["taskkill", "/F", "/IM", exe], capture_output=True,
                               timeout=10, creationflags=0x08000000)
            except Exception:  # noqa: BLE001
                pass
    wait(RECONNECT_CLOSE_WAIT, scan=False)
    link = f"roblox://placeId={ROBLOX_GAME_ID}"
    show("Reconnecting", f"Launching game {ROBLOX_GAME_ID}")
    log(f"Launching {link}")
    try:
        if IS_WIN:
            os.startfile(link)
        else:
            webbrowser.open(link)
    except Exception as exc:  # noqa: BLE001
        log(f"Could not launch Roblox: {type(exc).__name__}: {exc}")
    end = time.time() + RECONNECT_LOAD_WAIT
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            break
        if reconnect_seen("select"):          # the lobby is up: no need to wait out the rest
            log('Reconnect: "Select" seen - skipping the rest of the load wait')
            break
        show("Reconnecting", f"Waiting for the game to load... {remaining:.0f}s")
        wait(min(0.5, remaining), scan=False)


def _image_reconnect_progress(i, total, label, stage, attempt):
    # Never include PS codes or credentials in this event or log.
    ev.put(('reconnect_progress', i, total, label, stage, attempt))
    show('Auto Reconnect', f'Step {i}/{total} · {label} · {stage} · Attempt {attempt}/3')
    if stage in ('Confirmed','Retrying','Typing','Verifying'):
        log(f'Reconnect step {i}/{total}: {label} — {stage}')


def _type_private_server_code(code, key_api, guard_focus, pause=time.sleep, capslock_on=None):
    """Enter a mixed-case PS Code as paced physical key-down/key-up events.

    The previous keyboard.write(char) loop with 25 ms between calls could
    outpace Roblox's text field. Keep the code intact, never use the clipboard,
    and never print/log its characters. guard_focus runs before EVERY key-down.
    Other printable symbols retain the previous keyboard.write fallback.
    """
    if (not isinstance(code, str) or not code or len(code) > 128 or
            any(ord(c) < 32 for c in code)):
        raise ValueError('PS Code must be 1–128 printable characters')

    if capslock_on is None:
        def capslock_on():
            return bool(IS_WIN and (ctypes.windll.user32.GetKeyState(0x14) & 1))

    def held_key(key, modifier=None):
        guard_focus()
        if modifier:
            key_api.press(modifier)
        try:
            guard_focus()
            key_api.press(key)
            try:
                pause(.075)  # allow Roblox to poll a complete key-down
            finally:
                key_api.release(key)
        finally:
            if modifier:
                key_api.release(modifier)
        pause(.085)  # let the text input process the key-up before the next key

    # Explicit Ctrl+A with a held key; a single fast combo can be missed too.
    held_key('a', 'ctrl')
    pause(.10)
    for char in code:
        if char.isascii() and char.isalpha():
            shift = char.isupper() != bool(capslock_on())
            held_key(char.lower(), 'shift' if shift else None)
        elif char.isascii() and char.isdigit():
            held_key(char)
        elif char in ('-', '_'):
            held_key('-', 'shift' if char == '_' else None)
        elif char == ' ':
            held_key('space')
        else:
            # Preserve rather than discard legacy printable characters.
            guard_focus()
            key_api.write(char, delay=.10)
            pause(.085)
    guard_focus()


def image_reconnect_rejoin(reason, *, test_from=None, test_start=False):
    """Reconnect button -> Slot A -> chosen server -> selected mission/raid -> verified HUD.
    The whole state route is restarted if another disconnect appears.
    """
    state['reconnecting'] = True
    state['mission_t0'] = None
    state['retry_processing'] = False
    release_all_keys()
    profile = active_modifier_profile() if settings["reconnect"].get("modifier_profiles") else None
    matcher = image_rc.ImageMatcher(image_reconnect_folder(), advisor=get_hybrid_advisor())
    matcher.native_scale = lambda: _scale
    from thebums_vn_popup import locate as vn_popup_locate
    popup_folder = image_reconnect_folder()
    def capture():
        frame = grab_screen()
        if not IS_WIN or _background_run_enabled:
            return frame
        for _ in range(3):
            hit = vn_popup_locate(frame,popup_folder)
            if hit is None:return frame
            check()
            from thebums_input import positioned_click, InputRejected
            px,py=frame_to_screen(*hit[:2])
            fresh=grab_screen()
            current=vn_popup_locate(fresh,popup_folder)
            if current is None:return fresh
            if max(abs(current[0]-hit[0]),abs(current[1]-hit[1]))>8:
                frame=fresh
                continue
            if frame_to_screen(*current[:2])!=(px,py):
                raise image_rc.ReconnectError('VN popup: geometry changed')
            def popup_guard():
                if state.get('quit'):raise SystemExit
                if state.get('paused') or time.monotonic()>=route_deadline:
                    raise image_rc.ReconnectError('VN popup: paused or timed out')
            try:
                positioned_click(pydirectinput,px,py,sleep=time.sleep,guard=popup_guard,
                    pointer_safe=chest_pointer_safe,geometry_safe=lambda:frame_to_screen(*current[:2])==(px,py))
            except InputRejected as exc:
                raise image_rc.ReconnectError('VN popup: '+str(exc)) from exc
            log('Image Reconnect: clicked verified Roblox - VN close; awaiting disappearance')
            for _ in range(5):
                check();time.sleep(.10)
            frame=grab_screen()
        if vn_popup_locate(frame,popup_folder):
            raise image_rc.ReconnectError('Roblox - VN popup still present')
        return frame
    route_deadline=time.monotonic()+1200.
    def check():
        if test_from is not None:
            if state.get('quit'):raise SystemExit
            while state.get('paused'):
                if state.get('quit'):raise SystemExit
                time.sleep(.1)
        else:
            tick(scan_retry=False) # handles Pause/Stop; Retry watchdog is disabled while reconnecting
        if time.monotonic()>=route_deadline:
            raise adaptive_rc.Limit('Image Reconnect total time budget exceeded')
    def disconnect(frame):
        return (matcher.find(frame, 'reconnect') is not None or
                image_rc.find_leave_disconnect(frame) is not None or
                universal_rc.modal_present(frame))
    def click(match):
        px, py=frame_to_screen(match.x,match.y)
        if getattr(match, 'source', '') in ('universal_ocr','universal_geometry'):
            if state.get('quit'):raise SystemExit
            if state.get('paused') or not IS_WIN or _background_run_enabled:
                raise universal_rc.UnsafeDisconnect('Universal reconnect needs foreground Windows Roblox')
            fresh=universal_rc.detect(capture(),fresh=True)
            again=fresh.choose((match.name,)) if fresh else None
            if not universal_rc.same(match,again) or frame_to_screen(again.x,again.y)!=(px,py):
                raise image_rc.NewDisconnect('Universal button changed before mouse move')
            def universal_guard():
                if state.get('quit'):raise SystemExit
                if state.get('paused') or time.monotonic()>=route_deadline:
                    raise image_rc.ReconnectError('Universal reconnect paused or timed out')
            image_rc.click_navigation_fast(again,to_screen=frame_to_screen,input_api=pydirectinput,
                guard=universal_guard,pointer_safe=chest_pointer_safe)
            log('Universal Reconnect: settled click dispatched for '+match.name)
            return
        if getattr(match, 'source', '') == 'opencv_stalled_reconnect':
            # A fallback must never target another foreground application.
            if state.get('quit'):
                raise SystemExit
            if state.get('paused') or not IS_WIN or _background_run_enabled:
                raise image_rc.ReconnectError('Stalled Reconnect Leave requires foreground Windows Roblox')
            def guard_stalled_leave():
                if state.get('quit'):raise SystemExit
                if state.get('paused') or time.monotonic()>=route_deadline:
                    raise image_rc.ReconnectError('Stalled Reconnect Leave paused or timed out')
            image_rc.click_navigation_fast(match,to_screen=frame_to_screen,input_api=pydirectinput,
                guard=guard_stalled_leave,pointer_safe=chest_pointer_safe)
            log('Image Reconnect: clicked verified Leave after stalled Reconnect')
            return
        # Ordinary image-route navigation uses a fresh match from the caller.
        # Do not match a color-sensitive button after hover. Preserve
        # the separate Universal/Leave safety paths above and the legacy
        # platform/background implementation below.
        def guard_navigation():
            if state.get('quit'):raise SystemExit
            if state.get('paused'):raise image_rc.ReconnectError('Paused before reconnect navigation click')
            if time.monotonic()>=route_deadline:raise adaptive_rc.Limit('Reconnect time budget exceeded')
        if IS_WIN and not _background_run_enabled:
            try:
                if getattr(match, 'name', '') == 'codes':
                    clicked=image_rc.click_codes_fast(match,matcher=matcher,capture=capture,
                        disconnect=disconnect,to_screen=frame_to_screen,input_api=pydirectinput,
                        guard=guard_navigation,pointer_safe=chest_pointer_safe)
                    log('Image Reconnect: CODES click sent; waiting for private server panel' if clicked else
                        'Image Reconnect: private server panel already visible; CODES click skipped')
                else:
                    image_rc.click_navigation_fast(match,to_screen=frame_to_screen,input_api=pydirectinput,
                        guard=guard_navigation,pointer_safe=chest_pointer_safe)
                    log('Image Reconnect: settled click dispatched for '+str(match.name)+'; awaiting visual confirmation')
            except image_rc.ReconnectError as exc:
                log('Image Reconnect: '+str(match.name)+' input rejected: '+str(exc))
                raise
            return
        # Preserve the special START guard outside foreground Standard Mode.
        if getattr(match, 'name', '') in ('start','raid_start') and profile:
            if state.get('quit'):raise SystemExit
            if state.get('paused'):raise image_rc.ReconnectError('Modifiers: paused before START')
            from thebums_input import positioned_click, InputRejected
            try:
                positioned_click(pydirectinput,px,py,sleep=time.sleep,guard=guard_navigation,
                    pointer_safe=chest_pointer_safe,geometry_safe=lambda:frame_to_screen(match.x,match.y)==(px,py),
                    settle=RECONNECT_MOVE_SETTLE_DELAY)
            except InputRejected as exc:
                raise image_rc.ReconnectError('Modifiers: '+str(exc)) from exc
            return
        guard_navigation()
        click_middle(px,py)
        log('Image Reconnect: click dispatched for '+str(match.name)+'; awaiting visual confirmation')
    def scroll_home(hit):
        # Verified Home heading only; never click a clipped card.
        check()
        if state.get('quit') or state.get('paused'):
            raise image_rc.ReconnectError('Stopped/paused before Home scroll')
        if not IS_WIN or _background_run_enabled:
            raise image_rc.ReconnectError('Home scroll requires foreground Windows Roblox')
        try:
            from ctypes import wintypes as wt
            target = _BackgroundRobloxWindow()
            hwnd = target.bind()
            u = target.u
            u.WindowFromPoint.argtypes = [wt.POINT]
            u.WindowFromPoint.restype = ctypes.c_void_p
            u.GetAncestor.argtypes = [ctypes.c_void_p, wt.UINT]
            u.GetAncestor.restype = ctypes.c_void_p
            px, py = frame_to_screen(hit.x, hit.y)
            def safe():
                under = u.WindowFromPoint(wt.POINT(px, py))
                return (not state.get('quit') and not state.get('paused')
                        and not target.unfocused() and under
                        and u.GetAncestor(under, 2) == hwnd)
            if not safe():
                raise image_rc.ReconnectError('Roblox Home not foreground or scroll point occluded')
            pydirectinput.moveTo(px, py)
            if not safe():
                raise image_rc.ReconnectError('Roblox Home focus changed before scroll')
            u.mouse_event(0x0800, 0, 0, ctypes.c_ulong(-240).value, 0)
            log('Image Reconnect: verified Home; scrolling Continue to reveal AOT:R')
        except image_rc.ReconnectError:
            raise
        except Exception as exc:
            raise image_rc.ReconnectError('Home scroll unavailable: '+type(exc).__name__) from exc
    def enter_code(code):
        # In Background Beta, pause AT the unsafe input step, not at Settings.
        if _background_run_enabled:
            await_standard_ps_input()
        # Protect even ordinary Standard-mode entry from a late focus change.
        ps_focus_backend = (_background_backend if _background_backend is not None
                            else _BackgroundRobloxWindow()) if IS_WIN else None
        def guard_focus():
            if state['quit']:
                raise SystemExit
            if state.get('paused'):
                raise image_rc.ReconnectError('Private server code entry interrupted by Pause')
            if time.monotonic()>=route_deadline:
                raise adaptive_rc.Limit('Private server code entry time budget exceeded')
            if ps_focus_backend is not None and ps_focus_backend.unfocused():
                raise BackgroundModeUnavailable(
                    'PS Code entry stopped: focus Roblox before continuing in Standard Mode.')
        _type_private_server_code(code, keyboard, guard_focus)
    family = settings['family']
    native = custom_native_meta().get('native_profile') if family.startswith('custom:') else None
    destination = native if native in ('female','attack','mission') else ('female' if family == 'Female Raid' else ('attack' if family in ATTACK_FAMILIES else 'mission'))
    if destination != 'mission':
        _attack_skip.update(next_scan=0., last_press=-100., last_seen=-100., streak=0, busy=False)
    def mission_ready(frame):
        if test_from is not None:
            # The manual test confirms the game entered, but never sends intro
            # Skip or combat keys and never calls find_retry (which can save scale).
            if destination=='mission':
                return bool(_start_template and find_quality_template(frame,_start_template,START_THRESHOLD))
            if any(raid_skip_observation(frame)):return True
            return recording_profile_ready(frame,native) if custom_recording_meta() else (female_human_ready(frame) if destination=='female' else attack_titan_start_icon_visible(frame))
        rec_meta=custom_recording_meta()
        if rec_meta:
            origin=rec_meta.get('recording_start','result')
            if origin=='cutscene':return bool(raid_skip_observation(frame)[0] or legacy_raid_skip(frame))
            if origin=='result':
                # Rejoin is confirmed at the first raid marker; recovery then
                # waits for a new terminal screen without combat or Retry input.
                return bool(recording_guarded_result(frame) or recording_profile_ready(frame,rec_meta.get('native_profile','female')) or raid_skip_observation(frame)[0] or legacy_raid_skip(frame))
            return recording_profile_ready(frame,rec_meta.get('native_profile','female')) and not recording_result_heading(frame)
        if native in ('female','attack','mission'):
            if native in ('female','attack') and custom_native_skip(frame,during_reconnect=True):return False
            return custom_profile_ready(frame,native)
        if destination != 'mission':
            # This callback runs only after the verified Raid START click.
            return raid_start_ready(frame, reconnect=True)
        return bool(_start_template and find_quality_template(frame,_start_template,START_THRESHOLD))
    def observe_entry(frame):
        return not disconnect(frame) and bool(matcher.slot_a_select(frame) or image_rc.find_roblox_home_game(frame)
                    or image_rc.find_roblox_game_play(frame) or image_rc.find_roblox_home_shell(frame))
    def legacy_navigator():
        nav=image_rc.RobloxLeaveNavigator(matcher,capture,click,check,_image_reconnect_progress,scroll_home=scroll_home)
        nav.unknown_disconnect=universal_after_old
        nav.interrupt_disconnect=disconnect
        return nav
    def legacy_transition(frame):
        if image_rc.find_leave_disconnect(frame) or matcher.find(frame,'reconnect'):
            raise image_rc.NewDisconnect('Known legacy disconnect returned during universal recovery')
    def universal_after_old(frame):
        if image_rc.find_leave_disconnect(frame) or matcher.find(frame,'reconnect'):
            return False
        dialog=universal_rc.detect(frame)
        if dialog is None:return False
        log('Universal Reconnect: new dialog; using additive geometry/OCR fallback')
        nav=universal_rc.Navigator(capture,click,check,observe_entry,
            lambda f: legacy_navigator().run(first_frame=f),
            report=lambda f,d,r: universal_rc.collect(f,d,os.path.join(data_dir(),'disconnect_diagnostics'),r),
            legacy_transition=legacy_transition)
        nav.run(frame,dialog)
        return True
    reconnect_pending = False
    completed = False
    attempt = 0
    try:
        while True:
            check()
            attempt += 1
            if attempt>6:raise adaptive_rc.Limit('Image Reconnect route attempt budget exhausted')
            log(f'Image Reconnect: route attempt {attempt} (Stop to cancel)')
            try:
                # Entry is a verified screen state, not the absence of a match.
                # All recovery handlers remain the original input owners.
                scanner=adaptive_rc.EntryScanner(matcher,image_rc,universal_rc)
                entry_labels={'slot':'Slot A','game_page':'Game Page','home_game':'Roblox Home - Game Card',
                              'home_shell':'Roblox Home','leave':'Leave dialog','reconnect':'Reconnect dialog',
                              'disconnect':'Disconnect dialog','unknown':'Waiting for a recognizable screen'}
                def entry_progress(kind):
                    _image_reconnect_progress(0,10,entry_labels[kind],'Detecting',attempt)
                    log('Auto Reconnect screen: '+entry_labels[kind])
                def entry_wait():
                    return adaptive_rc.wait_for_entry(scanner,capture,check,entry_progress)
                if reconnect_pending:
                    log('Image Reconnect: previous click unresolved; checking Home/Slot A or verified Leave')
                    legacy_navigator().wait_after_reconnect()
                    reconnect_pending=False
                try:
                    observed,frame=entry_wait()
                except adaptive_rc.Limit as exc:
                    # Keep the existing relaunch recovery for ordinary runs only,
                    # but never on a single failed recognition or in a manual test.
                    if test_from is not None or (attempt==1 and not str(reason).startswith('chest recovery:')):
                        raise image_rc.ReconnectError(str(exc)) from exc
                    check();log('Image Reconnect: entry scan timed out; existing game relaunch fallback')
                    reconnect_launch(reason)
                    try:observed,frame=entry_wait()
                    except adaptive_rc.Limit as retry_exc:raise image_rc.ReconnectError(str(retry_exc)) from retry_exc
                if test_from is not None and attempt==1 and observed.kind!=test_from:
                    raise universal_rc.UnsafeDisconnect('Test starting screen does not match: '+entry_labels[observed.kind])
                for entry_attempt in range(6):
                    check();kind=observed.kind
                    if kind=='slot':break
                    if kind=='reconnect':
                        # Entry scanner already checked two captures; repeat immediately
                        # before the click to reject a late dialog change.
                        fresh=capture();again=scanner.scan(fresh)
                        if not again or again.kind!='reconnect' or abs(again.hit.x-observed.hit.x)>16 or abs(again.hit.y-observed.hit.y)>16:
                            raise image_rc.NewDisconnect('Reconnect screen changed before click')
                        _image_reconnect_progress(0,10,'Reconnect','Clicking',attempt)
                        click(again.hit);reconnect_pending=True
                        legacy_navigator().wait_after_reconnect();reconnect_pending=False
                    elif kind=='disconnect':
                        if not universal_after_old(frame):raise image_rc.NewDisconnect('Disconnect dialog changed before recovery')
                    else:
                        # Error 256 / Leave-only / Home / Game Page preserve the existing navigator.
                        if kind=='leave' and observed.hit.source=='opencv_error_256':
                            log('Image Reconnect: Error 256 detected; using Leave -> game Play -> Slot A')
                        legacy_navigator().run(first_frame=frame)
                    # A handler returning success is not enough: inspect again.
                    try:observed,frame=entry_wait()
                    except adaptive_rc.Limit as exc:raise image_rc.ReconnectError(str(exc)) from exc
                else:raise image_rc.ReconnectError('Entry recovery transition limit reached')
                log('Auto Reconnect screen verified: Slot A; starting selected route')
                modifier_options = ({'before_start': lambda: restore_reconnect_modifiers(matcher, *profile)}
                                    if profile else {})
                flow=image_rc.ImageReconnectFlow(
                    matcher,capture,click,check,disconnect,_image_reconnect_progress,
                    enter_code,mission_ready,
                    server_mode=settings['reconnect'].get('server_mode','public'),
                    ps_code=settings['reconnect'].get('ps_code',''), destination=destination,
                    adaptive=True, adaptive_entry=lambda f: (image_rc.find_roblox_home_game(f) or image_rc.find_roblox_game_play(f) or image_rc.find_roblox_home_shell(f)),
                    **modifier_options)
                flow.stop_before_start=bool(test_from is not None and not test_start)
                flow.run()
                if test_from is not None:
                    completed=True
                    ev.put(('reconnect_done',))
                    return True
                log(f'Image Reconnect confirmed: {destination} HUD visible; resuming selected macro')
                state['disconnect_alert_sent'] = False
                rearm_image_reconnect()
                completed = True
                try:session_history().record('reconnect_completed',method='image')
                except OSError:pass
                ev.put(('reconnect_done',))
                return True
            except universal_rc.UnsafeDisconnect as exc:
                log(f'Universal Reconnect stopped safely: {exc}')
                release_all_keys()
                if test_from is not None:raise image_rc.ReconnectError(str(exc)) from exc
                notify_async(f'Universal Reconnect stopped: {exc}')
                raise SystemExit
            except image_rc.NewDisconnect:
                reconnect_pending=False
                log('Another Roblox disconnect appeared during navigation; restarting route')
                release_all_keys()
            except image_rc.ReconnectError as exc:
                reconnect_pending=False
                log(f'Image Reconnect verification failed: {exc}')
                release_all_keys()
            # A failed verification is recoverable. Keep waiting/retrying until
            # the user stops; never skip a gate or click an unknown position.
            if test_from is not None:
                raise image_rc.ReconnectError('Reconnect test did not complete; see Activity for the failed screen/step')
            if attempt == RECONNECT_MAX_ATTEMPTS:
                capture_error_snapshot('reconnect_retrying')
                notify_async('Image Reconnect still retrying; Stop to cancel.')
            delay = min(30, 3 * attempt)
            show('Reconnecting', f'Verification failed; retrying in {delay}s')
            for _ in range(delay * 5):
                check();time.sleep(.2)
    except adaptive_rc.Limit as exc:
        log(f'Adaptive Reconnect stopped safely: {exc}')
        release_all_keys()
        if test_from is not None:raise image_rc.ReconnectError(str(exc)) from exc
        notify_async(f'Adaptive Reconnect stopped: {exc}')
        raise SystemExit
    finally:
        state['reconnecting']=False
        if not completed:
            state['rc_next']=time.time()+RECONNECT_COOLDOWN


def reconnect_rejoin(reason="the Disconnect Image was seen"):
    notify_disconnect_once(reason)
    if settings['reconnect'].get('method') == 'image':
        return image_reconnect_rejoin(reason)
    """Force a rejoin: reconnect_launch(), then click the picked coordinates step by step
    (reconnect_clicks). If the Select / Play picture never shows, the whole rejoin is tried again
    (up to RECONNECT_MAX_ATTEMPTS). The macro goes back to waiting for the next mission afterwards."""
    state["reconnecting"] = True
    state["retry_processing"] = False
    state["rc_notified"] = False
    # Genuine disconnect alerts are sent once by reconnect_rejoin() for BOTH
    # Image Reconnect and coordinate routes. Manual requests retain a status msg.
    if not is_game_disconnect(reason):
        notify_async(f"Rejoining the game ({reason}) - closing Roblox and rejoining...")
    try:
        for attempt in range(1, RECONNECT_MAX_ATTEMPTS + 1):
            reconnect_launch(reason)
            log(f"Game loaded - waiting for the Select picture, then clicking "
                f"{len(reconnect_steps())} spots ({reconnect_click_delay():g}s apart)")
            if reconnect_clicks():
                log("Rejoin done - waiting for the next mission")
                state["disconnect_alert_sent"] = False
                try:session_history().record('reconnect_completed',method='coordinates')
                except OSError:pass
                return True
            reason = "a Reconnect picture did not show"
            if attempt < RECONNECT_MAX_ATTEMPTS:
                log(f"Rejoining again (attempt {attempt + 1}/{RECONNECT_MAX_ATTEMPTS})")
        log(f"Reconnect gave up after {RECONNECT_MAX_ATTEMPTS} attempts - waiting for the next mission")
        notify_async(f"Reconnect FAILED after {RECONNECT_MAX_ATTEMPTS} attempts - please check the game.")
        return False
    finally:
        state["reconnecting"] = False
        state["rc_next"] = time.time() + RECONNECT_COOLDOWN


# Passive always-on Reconnect observer. The foreground macro alone may click.
_rc_watch_stop = None
_rc_watch_thread = None
_rc_watch_hit = 0.0
_rc_watch_lock = threading.Lock()


def publish_reconnect_observation(kind,captured_at,negative_frame=None):
    """Discard frames captured before a completed image reconnect."""
    global _rc_watch_hit
    with _rc_watch_lock:
        if captured_at < state.get('_rc_accept_after',0.):return
        state['_rc_negative_frame'] = (captured_at, negative_frame) if kind is None and negative_frame is not None else None
        previous=state.get('_rc_watch_kind')
        count=(state.get('_rc_watch_count',0)+1 if kind is not None and kind==previous else 1 if kind else 0)
        state['_rc_watch_kind']=kind
        state['_rc_watch_count']=count
        # Freshness is capture time, not the end of a slow scan.
        _rc_watch_hit=captured_at if count>=2 else 0.


def rearm_image_reconnect():
    """Allow another genuine disconnect immediately, not a stale modal."""
    global _rc_watch_hit
    with _rc_watch_lock:
        state['_rc_accept_after']=time.monotonic()
        state['_rc_watch_count']=0
        state['_rc_watch_kind']=None
        state.pop('_rc_negative_frame',None)
        _rc_watch_hit=0.
    state['rc_next']=time.time()+RECONNECT_CHECK_INTERVAL


def reconnect_watchdog_hit():
    with _rc_watch_lock:
        return bool(_rc_watch_hit and time.monotonic()-_rc_watch_hit < 1.8)


def start_reconnect_watchdog():
    """The Retry observer already captures frames for both watchers.
    This does not launch another screenshot thread.
    """
    global _rc_watch_hit
    with _rc_watch_lock:_rc_watch_hit=0.0
    state['_rc_watch_count']=0
    state['_rc_watch_kind']=None
    state.pop('_rc_negative_frame',None)
    if _disconnect_template is not None:
        log('Reconnect Watchdog ON (shared passive screenshot engine)')


def stop_reconnect_watchdog():
    global _rc_watch_hit
    with _rc_watch_lock:_rc_watch_hit=0.0
    state['_rc_watch_count']=0
    state['_rc_watch_kind']=None
    state.pop('_rc_negative_frame',None)


def fresh_negative_disconnect():
    """Combat-only handoff from the completed passive Universal scan.

    Legacy foreground checks still run. Unknown/stale/changed geometry, a
    pending positive, an interrupted worker or a new unscanned frame all
    fall back to the full foreground Universal detector. Never used to click.
    """
    if (state.get('mission_t0') is None or state.get('reconnecting') or state.get('paused')
            or state.get('raid_terminal_wait') or state.get('raid_chest_active')
            or state.get('retry_processing') or state.get('rescuing')
            or settings['reconnect'].get('method') != 'image'
            or _retry_watch_thread is None or not _retry_watch_thread.is_alive()):
        return False
    with _rc_watch_lock:
        proof = state.get('_rc_negative_frame')
        if state.get('_rc_watch_kind') or not proof:
            return False
    stamp, frame = proof
    if not 0 <= time.monotonic()-stamp <= .9 or stamp < state.get('_rc_accept_after',0.):
        return False
    shared = _latest_shared_scan(max_age=.9)
    if shared is None or shared[0] is not frame:
        return False
    with _rc_watch_lock:
        return state.get('_rc_negative_frame') is proof and not state.get('_rc_watch_kind')


def tick(scan_retry=True, *, defer_raid_skip=False):
    """Handles stop/pause/rescue and consumes the passive Retry observer without input delay."""
    if state["quit"]:
        raise SystemExit
    check_macro_health()
    while state["paused"]:
        if state["quit"]:
            raise SystemExit
        time.sleep(0.1)
    # Detection is independent of scan_retry. A passive observer can stop a stalled routine
    # even inside a precise-timing wait; only the foreground macro thread handles Retry.
    if _disconnect_template is not None and not state.get('reconnecting'):
        if reconnect_watchdog_hit():
            if state.get('_rc_watch_kind')=='leave':
                raise Disconnected('Leave dialog detected by image watchdog')
            if state.get('_rc_watch_kind')=='universal':
                raise Disconnected('Universal disconnect detected by image watchdog')
            raise Disconnected('Reconnect button detected by image watchdog')
    # A passive Retry hit cached before entering the Reconnect flow must not
    # interrupt a verified Leave -> Home -> Slot A navigation.
    if not state.get('reconnecting') and not state.get("recording_input_active"):
        watchdog = cached_retry_hit()
        if watchdog:
            match, quality, screen, _timestamp = watchdog
            raise RetryFound(match, quality, screen if tv(settings["family"], "fast_mode") else None)
    if _disconnect_template is not None and not state.get("reconnecting"):
        # Reconnect is on: manual request or a verified disconnect.
        if state.pop("rc_request", False):
            raise Disconnected("the bot command !reconnect was used")
        if time.time() >= state.get("rc_next", 0.0):
            state["rc_next"] = time.time() + RECONNECT_CHECK_INTERVAL
            frame=passive_scan_screen()
            if image_rc.find_leave_disconnect(frame):
                raise Disconnected('Leave dialog detected by foreground scan')
            if find_quality_template(frame, _disconnect_template, RECONNECT_THRESHOLD):
                raise Disconnected('the Disconnect Image was seen')
            if (settings['reconnect'].get('method') == 'image' and
                    image_rc.find_scaled_reconnect(frame, _disconnect_template.get('normal'))):
                raise Disconnected('Scaled Reconnect dialog detected by foreground scan')
            if (settings['reconnect'].get('method')=='image' and not fresh_negative_disconnect()
                    and universal_rc.modal_present(frame)):
                raise Disconnected('Universal disconnect detected by foreground scan')
    # Also runs in rescue_clicks and waits that deliberately disable ordinary scans.
    if not state.get("recording_input_active"):
        extra_failsafe_check()
    if scan_retry and not state.get("recording_input_active"):
        if not defer_raid_skip and settings["family"].startswith(CUSTOM_PREFIX):
            custom_native_skip()
        t0 = state["mission_t0"]
        # Retry and disconnect watchdogs above always take precedence over recovery.
        # Even a precise-timing loop reaches this check on its next normal tick.
        if (t0 is not None and settings["family"] in COLOSSAL_RAIDS
                and not state.get("retry_processing") and not state.get("reconnecting")):
            raid_runtime_recovery_check()
        if (not defer_raid_skip and settings["family"] in COLOSSAL_RAIDS and not state.get("retry_processing")
                and not state.get("reconnecting") and not state.get("rescuing")
                and not (t0 is not None and state.get("raid_chest_active"))
                and not state.get("raid_terminal_wait")):
            attack_titan_auto_skip()
        if (not state["rescuing"] and t0 is not None
                and settings["family"] != "Female Raid" and settings["family"] not in ATTACK_FAMILIES    # raid routines manage retry
                and time.time() - t0 > (state.get("fs2_timeout") or mission_timeout())):
            rescue_clicks()
        if (not defer_raid_skip and _raid["active"] and not _raid["in_raid_wait"]
                and not state["rescuing"]):
            raid_skip_poll()        # the skip button is watched during every other raid action too
        interval = FAST_SCAN_INTERVAL if tv(settings["family"], "fast_mode") else SCAN_INTERVAL
        if time.time() - _last_scan >= interval and not state.get("retry_processing") \
                and time.monotonic() >= state.get("retry_guard_until", 0.0):
            if defer_raid_skip and settings["family"] in ("Female Raid", ATTACK_BLOOD_KEY):
                scan_for_retry(fast_screening=True)
            else:
                scan_for_retry()  # full scanner stays as a fallback and handles Grab detection


def wait(seconds, scan=True):
    end = time.time() + seconds
    while True:
        tick(scan)
        remaining = end - time.time()
        if remaining <= 0:
            break
        time.sleep(min(0.05, remaining))


# ----------------------------- inputs -----------------------------------
def tap(key):
    # In native Female combat the outer loop already checks stop/retry/
    # disconnect/failsafe. Do not hold a toggle key down through an expensive
    # screenshot/matcher inside wait(). Keep ordinary tap semantics elsewhere.
    fast_raid_key = ((settings["family"] == "Female Raid"
                     and (key in (KEY_ABILITY_2ND, KEY_ABILITY_3RD, KEY_ABILITY_LAST, KEY_RAID_SKIP)
                          or (tv("Female Raid", "buff_before_shift") and key in (KEY_GRAB, KEY_ABILITY_1ST))))
                     or (settings["family"] == ATTACK_BLOOD_KEY and key in (KEY_ABILITY_1ST, KEY_ABILITY_2ND, KEY_ABILITY_3RD, KEY_ABILITY_LAST, KEY_RAID_SKIP)))
    fast_raid_key = (fast_raid_key
                     and not any(state.get(k) for k in ("reconnecting", "rescuing",
                                 "retry_processing", "raid_chest_active", "raid_terminal_wait")))
    if fast_raid_key and (state.get("quit") or state.get("paused")):
        tick(scan_retry=False)
    down_result = pydirectinput.keyDown(key)
    try:
        if fast_raid_key:
            time.sleep(.04)  # input hold, not a recognition polling interval
        else:
            wait(random.uniform(0.03, 0.07), scan=False)
    finally:
        up_result = pydirectinput.keyUp(key)
    if fast_raid_key and (state.get("quit") or state.get("paused")):
        tick(scan_retry=False)
    return down_result is not False and up_result is not False


def release_all_keys():
    """Best effort: let go of every key the macro presses (called when it stops)."""
    for key in {KEY_ABILITY_1ST, KEY_ABILITY_2ND, KEY_ABILITY_3RD, KEY_ABILITY_LAST,
                KEY_DASH, KEY_STRAFE, KEY_STRAFE_D, KEY_GRAB, KEY_BACK, KEY_RAID_SKIP, "w", "s"}:
        try:
            pydirectinput.keyUp(key)
        except Exception:  # noqa: BLE001
            pass


def double_tap(key):
    """One dash/strafe = the key pressed twice (like a-a)."""
    tap(key)
    wait(random.uniform(*tv("Movement", "tap_gap")), scan=False)
    tap(key)


def click_at(x, y, tw, th):
    x += random.randint(-tw // 6, tw // 6)
    y += random.randint(-th // 6, th // 6)
    from thebums_input import prepare_pointer, dispatch_click
    prepare_pointer(pydirectinput,x, y,sleep=time.sleep,settle=random.uniform(0.08,0.2))
    # spam the button for a moment instead of one click (stop still works)
    end = time.time() + tv("Movement", "retry_click_time")
    interval = tv("Movement", "retry_click_interval")
    while True:
        if state["quit"]:
            raise SystemExit
        dispatch_click(pydirectinput)
        remaining = end - time.time()
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))


# ----------------------------- loot tracking ----------------------------
def gold_mask(bgr):
    """Black/white image of the gold text pixels (so the background doesn't matter)."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (12, 70, 150), (40, 255, 255))


_loot_fix_log = {"size": None}


def scan_end_screen(quality="normal", want_loot=True, want_result=True,
                    scan_time=None, frame=None, retry_anchor=None):
    """Scan the result screen without matching loot icons anywhere on the desktop.

    Loot is searched only in the central game result area, not the app's own
    counters/HUD on screen edges. Multi-frame scans require two consistent hits;
    fast mode's one saved frame requires a higher confidence score. Result text
    matching uses full Raid headings or legacy Mission titles. retry_anchor is the detected Retry button x.
    """
    loot_hits = {}   # kind -> [(center_x, center_y, score, w, h)]
    hybrid_loot_kinds = set()  # Hybrid candidates always require two real frames
    loot_last_frame = {}     # for stronger Beta-only consecutive-frame checks
    loot_current_streak = {}
    loot_max_streak = {}     # source's legacy standard multi-hit rule stays untouched
    loot_sizes = {}
    result_best = {}
    raid_result = raid_counting() if want_result else False
    fix = bool(settings.get("fix_loot"))
    threshold = max(LOOT_SAFE_THRESHOLD, relax(LOOT_THRESHOLD) -
                    (LOOT_FIX_RELAX if fix else 0.0))
    if frame is not None:
        threshold = max(threshold, LOOT_SAFE_SINGLE_THRESHOLD)
    wanted = active_loot_kinds()
    loot_tpls = ({k: [_loot_templates.get(quality, {}).get(k)]
                     + list(_loot_extra_templates.get(quality, {}).get(k, []))
                  for k in wanted if _loot_templates.get(quality, {}).get(k) is not None}
                 if want_loot else {})
    serum_guard = None
    if 'female_serum' in loot_tpls:
        # Do not allow broad background matches or Hybrid to count Serum.
        try:
            from grid114.serum_quantity import verified_serum_hit
            from grid114.reward_preview import ROOT as reward_root
            ref = _read_image(asset_path('loot_female_serum_result_alt.png'))
            with np.load(reward_root/'v114/panel_candidate.npz',allow_pickle=False) as data:
                panel = dict(data)
            serum_guard = lambda screen: verified_serum_hit(screen,ref,panel)
        except Exception as exc:
            log('Female Serum guard unavailable: '+type(exc).__name__)
        loot_tpls['female_serum'] = []  # exclusively handled by strict grid guard
    end = time.time() + (LOOT_SCAN_TIME if scan_time is None else scan_time)
    frames = 0
    while True:
        reward_context = (reward_capture_context() if frame is None and
                          state.get('reward_terminal_mission') == state.get('grid_mission',0) else None)
        screen = frame if frame is not None else grab_screen()
        # Saved fast-mode frames have already been observed (or their provenance
        # is unknown); never submit them again as fresh.
        submit_reward_capture(reward_context, screen)
        frames += 1
        height, width = screen.shape[:2]
        # The Retry button and its loot/result panel are near the screen center.
        # Restrict horizontal search to avoid counting the The Bums window or HUD.
        center = retry_anchor if retry_anchor is not None else width / 2
        pad = width * 0.23
        x0 = max(0, int(center - pad))
        x1 = min(width, int(center + pad))
        y0, y1 = int(height * 0.16), int(height * 0.90)
        crop = screen[y0:y1, x0:x1]
        for kind, templates in loot_tpls.items():
            best = None
            uncertain = None
            size = 1.0
            if kind=='female_serum' and serum_guard is not None:
                try:
                    hit=serum_guard(screen)
                    if hit is not None:best=(hit[0]-x0,hit[1]-y0,*hit[2:])
                except Exception as exc:
                    log('Female Serum guard rejected frame: '+type(exc).__name__)
            for tpl in templates:
                if tpl is None:
                    continue
                if fix:
                    cand, cand_size = best_match_any_size(crop, tpl, LOOT_FIX_SCALES)
                else:
                    cand, cand_size = best_match(crop, tpl), 1.0
                if cand and cand[2] >= threshold and (best is None or cand[2] > best[2]):
                    best, size = cand, cand_size
                elif cand and (uncertain is None or cand[2] > uncertain[0][2]):
                    uncertain = (cand, cand_size)
            # No AI shortcut in the one-frame fast path; a successful AI-assisted
            # loot observation still needs to appear in two consecutive captures.
            if (best is None and frame is None and uncertain is not None
                    and kind not in FEMALE_LOOT_KINDS):
                cand, cand_size = uncertain
                if hybrid_confirm(crop, 'loot_' + kind, cand, threshold):
                    best, size = cand, cand_size
                    hybrid_loot_kinds.add(kind)
            if best and (best[2] >= threshold or kind in hybrid_loot_kinds):
                cx, cy, score, tw, th = best
                hit = (cx + x0, cy + y0, score, tw, th)
                prev = loot_hits.setdefault(kind, [])
                # Same icon has to stay at roughly the same position as the
                # result animation settles. Do not combine unrelated positions.
                if not prev or any(abs(hit[0] - h[0]) <= max(hit[3], h[3])
                                   and abs(hit[1] - h[1]) <= max(hit[4], h[4])
                                   for h in prev):
                    prev.append(hit)
                    streak = (loot_current_streak.get(kind, 0) + 1
                              if loot_last_frame.get(kind) == frames - 1 else 1)
                    loot_last_frame[kind] = frames
                    loot_current_streak[kind] = streak
                    loot_max_streak[kind] = max(loot_max_streak.get(kind, 0), streak)
                    loot_sizes[kind] = size
        if raid_result:
            hit = _raid_result_detector.classify(screen) if _raid_result_detector is not None else None
            if hit and (hit[0] not in result_best or hit[1][2] > result_best[hit[0]][2]):
                result_best[hit[0]] = hit[1]
        elif _result_templates and want_result:
            mask = gold_mask(screen)
            for kind, tpl in _result_templates.items():
                th, tw = tpl.shape[:2]
                if th > mask.shape[0] or tw > mask.shape[1]:
                    continue
                res = cv2.matchTemplate(mask, tpl, cv2.TM_CCOEFF_NORMED)
                _, score, _, loc = cv2.minMaxLoc(res)
                if kind not in result_best or score > result_best[kind][2]:
                    result_best[kind] = (loc[0] + tw // 2, loc[1] + th // 2, score, tw, th)
        if frame is not None or time.time() >= end:
            break
        wait(LOOT_SCAN_STEP, scan=False)

    loot_found = {}
    required_hits = 1 if frame is not None else 2
    for kind, hits in loot_hits.items():
        best_hit = max(hits, key=lambda x: x[2])
        confirmed_completed = (want_result and 'completed' in result_best
                               and (not raid_result or len(result_best) == 1)
                               and result_best['completed'][2] >= RESULT_THRESHOLD)
        if ((len(hits) >= required_hits and
             (kind not in hybrid_loot_kinds or loot_max_streak.get(kind, 0) >= 2)) or
                (kind not in hybrid_loot_kinds and len(hits) == 1 and confirmed_completed
                 and best_hit[2] >= 0.94)):
            loot_found[kind] = best_hit
        else:
            log(f"Loot candidate rejected: {kind} matched only {len(hits)} frame(s), "
                f"best score {best_hit[2]:.3f}, Completed={confirmed_completed}")

    # Multiple templates may resemble the exact SAME on-screen reward icon.
    # Keep the highest-scoring class for each location, rather than counting
    # Body+Offence or other similar icons from a single graphic.
    for a in list(loot_found):
        if a not in loot_found:
            continue
        ah = loot_found[a]
        for b in list(loot_found):
            if a == b or b not in loot_found:
                continue
            bh = loot_found[b]
            if (abs(ah[0]-bh[0]) < max(ah[3],bh[3]) * 0.65
                    and abs(ah[1]-bh[1]) < max(ah[4],bh[4]) * 0.65):
                loser = b if ah[2] >= bh[2] else a
                winner = a if loser == b else b
                log(f"Loot overlap: selected {winner} instead of {loser} at same position")
                loot_found.pop(loser, None)
                if loser == a:
                    break

    if fix and loot_found:
        size = loot_sizes[max(loot_found, key=lambda k: loot_found[k][2])]
        if _loot_fix_log["size"] != size:
            _loot_fix_log["size"] = size
            log(f"Fix loot tracking: confirmed icons at size x{size:.2f}")
    for kind, hit in loot_found.items():
        log(f"Loot confirmed: {kind} (score {hit[2]:.2f}, "
            f"hits {len(loot_hits[kind])}/{frames})")

    if raid_result:
        # Conflicting fresh observations are not a win or loss.
        return loot_found, (next(iter(result_best.items())) if len(result_best) == 1
                            else ("unknown", None) if result_best else None)
    result = None
    for kind, m in result_best.items():
        if m[2] >= relax(RESULT_THRESHOLD) and (result is None or m[2] > result[1][2]):
            result = (kind, m)

    return loot_found, result


def record_result(result, counted=False):
    """Count the mission as completed or failed (if the text was seen). counted=True: the macro
    already added it itself (addwin / addlose)."""
    if raid_counting():
        run = state.get("grid_mission", 0)
        previous = state.get("raid_recorded_result")
        if previous is not None and previous[0] == run:
            return previous[1]
        if not result or result[0] not in ("completed", "failed"):
            result = None
        state["raid_recorded_result"] = (run, result)
        if result is None:
            log("Result: Unknown (no unambiguous Raid heading)")
            try:session_history().record("mission_unknown", mission=run)
            except OSError:pass
            push_stats()
            return None
        # Script declarations do not override Raid screen evidence.
        counted = False
    if counted:
        push_stats()
        return result
    if result is None:
        log("Result: not detected")
    else:
        kind = result[0]
        counters()[1][kind] += 1
        try:session_history().record('mission_completed' if kind=='completed' else 'mission_failed', **({"mission": run} if raid_counting() else {}))
        except OSError:pass
        log(f"Result: {kind.capitalize()}")
    push_stats()
    return result


def record_retry_loot(found):
    """Record native Retry loot once per raid; leave manual trackloot alone."""
    if raid_counting():
        run = state.get("grid_mission", 0)
        previous_run, seen = state.get("raid_loot_recorded_run", (None, set()))
        if previous_run != run:
            seen = set()
        new = {k: v for k, v in found.items() if k not in seen}
        if found and not new:
            return
        if not found and previous_run == run:
            return
        state["raid_loot_recorded_run"] = (run, seen | set(new))
        found = new
    record_loot(found)


def record_loot(found):
    """Add detected drops once per completed result and update the current session Scroll count."""
    global session_scrolls
    if found:
        try:session_history().record('loot',kinds=','.join(sorted(found.keys())))
        except OSError:pass
    lt = counters()[2]
    for kind in found:
        lt[kind] += 1
        if kind == "scroll":
            session_scrolls += 1
            log(f"Scrolls this session: {session_scrolls}")
    if not found:
        log("Loot: nothing found")
    else:
        log("Loot: " + ", ".join(loot_parts(found)))
    push_stats()


# ------------------- mission start / end handling -----------------------
def recover_retry_while_waiting(found):
    """One click recovery after an unsuccessful Retry click. Do not count the result twice."""
    global _retry_watch_hit
    # A cached match can become stale while the result screen is animating.
    fresh = find_retry(grab_screen())
    if not fresh:
        return
    (cx, cy, score, tw, th), quality = fresh
    # The live match must agree with the watchdog's confirmed results-panel location.
    if abs(cx - found.match[0]) > 32 or abs(cy - found.match[1]) > 32:
        return
    x, y = frame_to_screen(cx, cy)
    log(f"Retry still visible after previous click (score {score:.2f}); retrying click without counting the mission again")
    show("Retry recovery", "Retry still visible - clicking again")
    state["retry_processing"] = True
    try:
        with _retry_watch_lock:
            _retry_watch_hit = None
        click_at(x, y, int(tw * _scale), int(th * _scale))
        state["retry_guard_until"] = time.monotonic() + AFTER_CLICK_DELAY + RETRY_GUARD_EXTRA
        if settings["family"] not in ("Female Raid", ATTACK_BLOOD_KEY):
            hands_off_wait(AFTER_CLICK_DELAY)
            wait_for_icon_gone()
    finally:
        state["retry_processing"] = False


def wait_for_mission_start(scan_retry=True, after_retry=False):
    """Wait for the correct family-specific start marker, monitoring Retry throughout.

    after_retry=True recovers a still-visible Retry button without counting mission / loot twice.
    """
    rec_meta = custom_recording_meta()
    if rec_meta:
        return recording_wait_start(rec_meta)
    set_status("waiting")
    set_step(-1)
    raid = raid_counting()
    attack_mode = settings["family"] in COLOSSAL_RAIDS
    female = settings["family"] == "Female Raid"
    continuous = female or settings["family"] == ATTACK_BLOOD_KEY
    start_note = "Looking for Black Flare (Skill 1)" if female else "Looking for Flash Bang (Skill 2)" if settings["family"] == ATTACK_BLOOD_KEY else "Looking for acoustic_shells.png (Skill 2)" if attack_mode else ("Looking for the skip button / raid_start.png" if raid else "Looking for the ability 2 icon")
    show("Waiting for the raid" if raid else "Waiting for the mission", start_note)
    log("Waiting for the raid: " + start_note if raid else "Waiting for the mission to start")
    background_wait_since = None
    background_warned = False
    attack_clear_seen = False
    attack_blood = settings["family"] == ATTACK_BLOOD_KEY
    def poll_wait(*, priority=False):
        nonlocal attack_clear_seen
        try:
            if attack_blood and priority:
                tick(scan_retry=False)
            elif continuous:
                tick(scan_retry=scan_retry, defer_raid_skip=True)
            else:
                tick(scan_retry=scan_retry)
        except RetryFound as found:
            if not after_retry:
                raise
            recover_retry_while_waiting(found)
            attack_clear_seen = False
            return False
        return True
    while True:
        if not poll_wait(priority=True):
            continue
        if state["manual_start"]:
            state["manual_start"] = False
            return
        if _background_run_enabled and _background_unfocused():
            now = time.monotonic()
            if background_wait_since is None:
                background_wait_since = now
            elapsed = now - background_wait_since
            if elapsed > 12.0 and not background_warned:
                background_warned = True
                note = ('Background Beta: mission start icon not detected after 12s. '
                        'Check whether window capture shows LIVE Roblox gameplay; '
                        'try the capture test in Settings > Roblox.')
                log(note)
                show('Waiting for mission - capture check', note)
            if elapsed > 60.0:
                raise BackgroundModeUnavailable(
                    'No mission start icon after 60s in background. '
                    'Stopped safely; capture may be stale, cropped, or incompatible '
                    'with Roblox. Check WGC capture and Windowed Mode.')
        else:
            background_wait_since = None
            background_warned = False
        fast = tv(settings["family"], "fast_mode")
        # Suppress stale HUD icons during the transition from result screen to the next raid.
        if settings["family"] == ATTACK_BLOOD_KEY and after_retry and not attack_clear_seen:
            frame = grab_screen()
            # Only release the stale-HUD guard early after a verified HUD disappearance
            # or visible Skip. Keep the native timeout if all captures still show old HUD.
            if attack_titan_skip_visible(frame, auto_skip=True):
                attack_clear_seen = True
                poll_wait()
                continue
            if attack_blood_hud().locate(frame) is None:
                attack_clear_seen = True
                poll_wait()
                continue
            if time.monotonic() < state.get("retry_guard_until", 0.0):
                poll_wait()
                continue
        elif not continuous and after_retry and time.monotonic() < state.get("retry_guard_until", 0.0):
            time.sleep(0.1)
            continue
        if (raid_start_ready(grab_screen(), continuous=True) if continuous else start_marker_visible()):
            if raid:
                log(f"{FAMILY_LABELS[settings['family']]}: {start_note.removeprefix('Looking for ')} detected" if attack_mode else "Raid started (skip button or raid_start.png seen)")
                return
            log("Mission started (icon detected)")
            if not fast:
                wait(START_SETTLE_DELAY, scan=False)    # fast mode: not a moment is wasted
            return
        if attack_blood:
            # Skip has already been examined (and pressed if verified) on this
            # fresh frame. Native exact Retry/recovery remains in the loop.
            poll_wait()
        if not continuous:
            time.sleep(FAST_START_POLL if fast else 0.2)


def hands_off_wait(seconds):
    """Do nothing (no scanning, no inputs) for a while, showing a countdown."""
    end = time.time() + seconds
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            break
        show("Hands of", f"Waiting after the retry click... {remaining:.0f}s")
        wait(min(0.5, remaining), scan=False)


def wait_for_icon_gone():
    """After retry, wait for the old mission HUD to disappear (loading)."""
    show("Hands of", "Waiting for the next mission to load")
    deadline = time.time() + ICON_GONE_TIMEOUT
    while time.time() < deadline:
        tick(scan_retry=False)
        if not start_marker_visible():
            return
        time.sleep(0.2)


def buy_time_until_ability4_ready():
    """Strafe A for the length of ability 4's cooldown. Call right after ability 3.
    Returns True when the Shiki ability 4 icon was seen (buying time over early), else False."""
    start = time.time()
    total = tv("Shiki", "cooldown") + tv("Shiki", "cooldown_margin")
    keys = BUY_TIME_MOVES
    i = 0
    next_strafe = start
    next_look = start + tv("Shiki", "icon_after")
    while True:
        now = time.time()
        remaining = total - (now - start)
        if remaining <= 0:
            return False
        if _shiki_ability4_icon and now >= next_look:
            next_look = now + tv("Shiki", "icon_interval")
            if find_quality_template(grab_screen(), _shiki_ability4_icon,
                                     tv("Shiki", "icon_threshold")) is not None:
                log("Shiki ability 4 icon seen")
                return True
        detail(f"Strafing {KEY_STRAFE.upper()}... ability 4 ready in {remaining:.0f}s")
        if now >= next_strafe:
            double_tap(keys[i % len(keys)])
            i += 1
            next_strafe = time.time() + random.uniform(*tv("Shiki", "strafe_gap"))
        wait(0.05)


def spam_key_for(key, seconds, interval, label):
    """Press one key over and over for a while."""
    end = time.time() + seconds
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            return
        detail(f"Spamming {label}... {remaining:.0f}s left")
        tap(key)
        wait(min(interval, max(remaining, 0.01)))


def spam_recorded_dash(key, seconds):
    """The movement (every config): Space pressed over and over with the timings of a recorded macro
    (each press held ~65-90 ms, ~50-80 ms between presses)."""
    end = time.time() + seconds
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            return
        show("Dashing", f"Spamming dash... {remaining:.0f}s left")
        pydirectinput.keyDown(key)
        try:
            wait(random.uniform(*tv("Movement", "dash_hold")), scan=False)
        finally:
            pydirectinput.keyUp(key)
        if time.time() >= end:      # last press done: no trailing gap, move on at once
            return
        wait(random.uniform(*tv("Movement", "dash_gap")), scan=False)


def shifted_movement_key():
    return {"Right": KEY_STRAFE_D, "Left": KEY_STRAFE, "Straight": "w", "Backwards": "s"}.get(settings.get("move_shifted"))


def shifted_movement_pulse(key, next_due, *, eligible=True):
    """Single synchronous short tap, no new detector or blocking one-second wait.
    Return the next deadline. No catch-up burst after cutscene/lag/pause.
    """
    if not eligible or not key or any(state.get(k) for k in (
            'quit','paused','reconnecting','rescuing','retry_processing',
            'raid_chest_active','raid_terminal_wait')):
        return next_due
    now = time.monotonic()
    if now < next_due:
        return next_due
    try:
        pydirectinput.keyDown(key)
        time.sleep(.04)
    finally:
        pydirectinput.keyUp(key)
    return now + 1.0


def shift_sequence(fam=None):
    """The shift: ability 5 spam, the wait, shifted ability 4, then ability 5 until the retry
    button shows up."""
    fam = fam or settings["family"]     # this config's own shift timings (Edit configs)
    shift_spam_time = tv(fam, "shift_spam_time")
    shift_spam_interval = tv(fam, "shift_spam_interval")
    shift_spam_extra = tv(fam, "shift_spam_extra")
    shifted4_at = tv(fam, "shifted4_at")
    shifted4_time = tv(fam, "shifted4_time")
    shifted4_interval = tv(fam, "shifted4_interval")
    shifted4_to5 = tv(fam, "shifted4_to5")
    ability5_interval = tv(fam, "ability5_interval")
    # Colossal HUD image is available from the existing raid asset loader for every mode.
    verify_blood = (fam == "Blood Awakening" and bool(tv(fam, "verify_shift"))
                    and bool(_raid_templates.get("heatwave")))
    if fam == "Blood Awakening" and tv(fam, "verify_shift") and not verify_blood:
        log("Blood Awakening: heatwave.png is missing; using legacy timed Shift sequence")
    blood_confirm_hits = 0
    blood_shift_confirmed = False

    def check_blood_shift():
        nonlocal blood_confirm_hits, blood_shift_confirmed
        if not verify_blood or blood_shift_confirmed:
            return blood_shift_confirmed
        found = raid_find("heatwave", grab_screen()) is not None
        blood_confirm_hits = (blood_confirm_hits + 1) if found else 0
        if blood_confirm_hits >= 2:
            blood_shift_confirmed = True
            log("Blood Awakening: Shift CONFIRMED - Colossal Heatwave icon detected twice")
        return blood_shift_confirmed

    set_step(6)
    show("Shift", "Spamming ability 5 so the shift is used")
    log(f"Ability 5 spam for {shift_spam_time:g}s (shift)")
    spam_end = time.time() + shift_spam_time
    shift_presses = 0
    while time.time() < spam_end:
        if check_blood_shift():
            break
        tap(KEY_ABILITY_LAST)
        shift_presses += 1
        wait(shift_spam_interval)
        if check_blood_shift():
            break
    if fam == "Blood Awakening":
        log(f"Blood Awakening: {shift_presses} Shift key presses sent; "
            f"verification {'active' if verify_blood else 'not available'}")
    log(f"Waiting {shifted4_at:g}s for the shift (then shifted ability 4)")
    shift_end = time.time() + shifted4_at
    extra_end = time.time() + shift_spam_extra   # still pressing 5 quietly during the first seconds of the wait
    while True:
        remaining = shift_end - time.time()
        if remaining <= 0:
            break
        show("Shift", f"Waiting for the shift... {remaining:.0f}s")
        # If Colossal icon is already visible, do NOT keep pressing 5: the
        # transformed skill can be triggered by the same key after Shift.
        confirmed = check_blood_shift()
        if time.time() < extra_end and not confirmed:
            tap(KEY_ABILITY_LAST)
            shift_presses += 1
            wait(min(shift_spam_interval, remaining))
        else:
            wait(min(0.35 if verify_blood and not confirmed else 0.5, remaining))
    if verify_blood and not check_blood_shift():
        extra = float(tv(fam, "shift_retry_wait"))
        deadline = time.time() + max(0.0, extra)
        if extra:
            log(f"Blood Awakening: Shift NOT confirmed after expected delay; retrying 5 for {extra:g}s")
            show("Shift recovery", "Waiting for Colossal Heatwave icon")
        while time.time() < deadline and not check_blood_shift():
            tap(KEY_ABILITY_LAST)
            shift_presses += 1
            wait(min(max(shift_spam_interval, 0.3), max(0, deadline-time.time())))
        if not check_blood_shift():
            log("WARNING: Blood Awakening Shift UNCONFIRMED after recovery; "
                "using legacy continuation. Check Roblox focus, Shift meter, and heatwave.png.")
        else:
            log(f"Blood Awakening: Shift recovery succeeded after {shift_presses} Skill 5 presses")

    set_step(7)
    log(f"Shifted ability 4 spam for {shifted4_time:g}s")
    spam_key_for(KEY_ABILITY_3RD, shifted4_time, shifted4_interval,
                 "shifted ability 4")
    show("Shifted ability 4", f"Waiting {shifted4_to5:g}s before ability 5")
    wait(shifted4_to5)

    set_step(8)
    move = settings["move_shifted"]
    hold_key = {"Right": KEY_STRAFE_D, "Left": KEY_STRAFE, "Straight": "w", "Backwards": "s"}.get(move)
    repeat_move = settings.get("move_shifted_repeat") is True
    next_move = 0.
    hold_txt = ((f"tapping {hold_key.upper()} every 1s" if repeat_move else f"holding {hold_key.upper()}")
                if hold_key else "standing still")
    log(f"Ability 5 over and over + {hold_txt} (until the mission ends "
        f"or the mission passes {mission_timeout():g}s)")
    presses = 0
    next_5 = time.time()
    d_held = False
    try:
        while True:
            now = time.time()
            t0 = state["mission_t0"]
            timed_out = t0 is not None and now - t0 > mission_timeout()
            if timed_out:
                if d_held:                       # mission too long: let go of the key
                    pydirectinput.keyUp(hold_key)
                    d_held = False
                    log(f"Mission over {mission_timeout():g}s - released {hold_key.upper()}")
            elif hold_key and repeat_move:
                next_move = shifted_movement_pulse(hold_key, next_move)
            elif hold_key and not d_held:
                pydirectinput.keyDown(hold_key)   # hold the selected movement key until mission end
                d_held = True
            if now >= next_5:
                presses += 1
                show("Ability 5", f"Pressed x{presses} + {hold_txt} "
                                  "- until the mission ends")
                tap(KEY_ABILITY_LAST)
                next_5 = time.time() + ability5_interval
            wait(0.05)
    finally:
        if hold_key:
            pydirectinput.keyUp(hold_key)    # retry found / stop / error: never leave it held


# ---------------------------- the routine -------------------------------
from raid_vision import locate as locate_raid_control, locate_skip, ColossalHUD, locate_chest_button, locate_raid_fast, AttackBloodSkipScanner
_attack_blood_skip_scanner = AttackBloodSkipScanner()
from thebums_buff import BUFF_TEMPLATE_NAMES, BuffHUD, BuffSequence
from thebums_multires_raid import SupplementalRaidControls


def raid_find(kind, screen):
    """Look for the skip / finish button. Returns the match (cx, cy, score, w, h) or None."""
    tpl = _raid_templates.get(kind)
    if not tpl:
        return None
    thr = {"skip": RAID_SKIP_THRESHOLD, "finish": RAID_FINISH_THRESHOLD,
           "heatwave": (tv(settings["family"], "heatwave_threshold") if settings["family"] in COLOSSAL_RAIDS else RAID_HEATWAVE_THRESHOLD),
           "start": RAID_START_THRESHOLD, "attack_finish": ATTACK_FINISH_THRESHOLD}[kind]
    hit = find_quality_template(screen, tpl, thr)
    return hit[0] if hit else None


def raid_skip_visible():
    return raid_find("skip", grab_screen()) is not None


_attack_blood_detector = None
_attack_blood_template_ref = None


def attack_blood_hud():
    global _attack_blood_detector, _attack_blood_template_ref
    if _attack_blood_detector is None or _attack_blood_template_ref is not _attack_start_template:
        from thebums_attack_blood import AttackBloodHUD
        from thebums_buff import BuffHUD
        stable = BuffHUD({name: load_template("buff_" + name + ".png")
                          for name in ("anchor5", "key3", "key4")})
        _attack_blood_detector = AttackBloodHUD(
            (_attack_start_template or {}).get("normal", next(iter((_attack_start_template or {}).values()), None)),
            stable.templates["anchor5"], load_template("attack_blood_meteoric_rain.png"),
            None, stable_hud=stable, alternate_flash=load_template("attack_blood_flash_new.png"))
        _attack_blood_template_ref = _attack_start_template
    return _attack_blood_detector


def attack_titan_start_icon_visible(frame):
    """Match the family-specific start icon inside the skill-bar HUD.

    Female Raid now uses Black Flare (Skill 1) as the shared raid-entry
    marker whether Buff before Shift is enabled or not. Other colossal
    routes use Acoustic Shells (Fritz) or the slot-local Flash Bang detector (Blood).
    """
    if settings["family"] == "Female Raid":
        return female_human_ready(frame)
    if settings["family"] == ATTACK_BLOOD_KEY:
        hud = attack_blood_hud()
        ready = hud.flash_ready(frame)
        now = time.monotonic()
        if not ready and now - state.get("attack_blood_entry_debug_at", -100.) >= 5.:
            state["attack_blood_entry_debug_at"] = now
            log("Attack Blood HUD: " + hud.entry_detail)
        return ready
    templates = _attack_start_template or {}
    if not templates:
        return False
    h, w = frame.shape[:2]
    x0, x1, y0 = int(w * 0.20), int(w * 0.85), int(h * 0.57)
    roi = frame[y0:, x0:x1]
    best_score = -1.0
    for tpl in templates.values():
        match, _scale_used = best_match_any_size(
            roi, tpl, [0.55, 0.65, 0.75, 0.85, 1.0, 1.10, 1.20], top=3)
        if match:
            best_score = max(best_score, match[2])
            if match[2] >= relax(ATTACK_START_THRESHOLD):
                return True
    now = time.monotonic()
    if now - state.get("attack_start_debug_at", 0.0) > 10.0:
        state["attack_start_debug_at"] = now
        log(f"Acoustic Shells HUD scan: best score {best_score:.2f} / required {relax(ATTACK_START_THRESHOLD):.2f}")
    return False


_female_buff_hud = None


def female_buff_enabled():
    return settings['family']=='Female Raid' and bool(tv('Female Raid','buff_before_shift'))


def female_human_ready(frame):
    return _female_buff_hud is not None and _female_buff_hud.entry_ready(frame)


def raid_start_ready(frame, reconnect=False, continuous=False):
    """Shared normal/reconnect raid gate; only the post-START callback may skip here."""
    if continuous and settings["family"] in ("Female Raid", ATTACK_BLOOD_KEY):
        # Scan both controls every captured frame. Only run the costly Retry
        # overlay guard when there is positive evidence that could send input.
        strong, weak = raid_skip_observation(frame)
        acoustic = not (strong or weak) and (female_human_ready(frame) if settings["family"] == "Female Raid" else attack_titan_start_icon_visible(frame))
        if not (strong or weak or acoustic):
            _attack_skip["streak"] = 0
            return False
        retry = find_retry(frame) if female_retry_needs_exact(frame) else None
        if retry:
            cx, cy = retry[0][:2]
            h,w = frame.shape[:2]
            if .20*w < cx < .82*w and .48*h < cy < .96*h:
                return False
        attack_titan_auto_skip(frame, observation=(strong,weak))
        return bool(acoustic)
    retry = find_retry(frame)
    if retry:
        cx, cy = retry[0][:2]
        h, w = frame.shape[:2]
        if .20*w < cx < .82*w and .48*h < cy < .96*h:
            return False
    if reconnect:
        attack_titan_auto_skip(frame)
    return raid_intro_clear(frame) and (female_human_ready(frame) if settings["family"] == "Female Raid"
                                        else attack_titan_start_icon_visible(frame))


def start_marker_visible():
    """Detect the selected macro's actual start icon, not another macro's icon."""
    if settings["family"] in COLOSSAL_RAIDS:
        return raid_start_ready(grab_screen())
    profile=custom_native_meta().get("native_profile","legacy")
    if profile!="legacy":
        frame=grab_screen()
        if recording_guarded_result(frame):return False
        return custom_profile_ready(frame,profile)
    if raid_counting():
        screen = grab_screen()
        return raid_find("skip", screen) is not None or raid_find("start", screen) is not None
    return icon_visible()


def raid_click_spam(x, y, seconds, interval, label, jitter=2):
    """Move onto a screen spot and click it over and over for `seconds` (stop / pause still work)."""
    x += random.randint(-jitter, jitter)
    y += random.randint(-jitter, jitter)
    from thebums_input import prepare_pointer, dispatch_click
    prepare_pointer(pydirectinput,int(x), int(y),sleep=time.sleep,settle=random.uniform(0.08,0.2))
    end = time.time() + seconds
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            return
        detail(f"Clicking {label}... {remaining:.0f}s left")
        dispatch_click(pydirectinput)
        wait(min(interval, max(remaining, 0.01)), scan=False)


class RaidFinished(Exception):
    """The finish button was handled: nothing is left to do but the retry button."""


_raid = {"skips": 0, "skip_visible": False, "last_look": 0.0, "heatwave": False,
         "next_a1": None, "start_seen": False, "step": -1, "title": "Raid", "detail": "",
         "seq_done_t": None,     # when the shifting + waiting sequence ended (raid failsafe timer)
         "active": False, "in_raid_wait": False, "last_skip_look": 0.0}
_skip_spam = {"until": 0.0, "thread": None}


def _skip_spam_worker():
    """Background E presses, so the skip spam overlaps whatever the macro is doing meanwhile."""
    while time.time() < _skip_spam["until"] and not state["quit"]:
        if state["paused"] or state["rescuing"]:
            time.sleep(0.05)
            continue
        try:
            pydirectinput.keyDown(KEY_RAID_SKIP)
            time.sleep(random.uniform(0.03, 0.06))
            pydirectinput.keyUp(KEY_RAID_SKIP)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(max(0.02, tv("Female Raid", "skip_spam_interval")))
    _skip_spam["thread"] = None


def raid_skip_e_spam(seconds):
    """Spam E for `seconds` from now (a new sighting restarts / extends the time)."""
    _skip_spam["until"] = time.time() + seconds
    th = _skip_spam["thread"]
    if th is None or not th.is_alive():
        th = threading.Thread(target=_skip_spam_worker, daemon=True)
        _skip_spam["thread"] = th
        th.start()


def raid_skip_handle(screen):
    """The skip button check (used by raid_watch and, during other actions, by tick). Returns True
    while the button is on screen. E is spammed in the background for the E spam time (3s); a skip
    button counts once per time it shows up."""
    if not raid_find("skip", screen):
        _raid["skip_visible"] = False
        return False
    new = not _raid["skip_visible"]
    _raid["skip_visible"] = True
    if new:
        _raid["skips"] += 1
        _raid["start_seen"] = True          # the first skip starts the buffs
        n = _raid["skips"]
        e_time = RAID_SKIP_FIRST_SPAM_TIME if n == 1 else tv("Female Raid", "skip_spam_time")
        raid_skip_e_spam(e_time)            # once per sighting (the first skip: 0.5s, the rest: 2s)
        log(f"Skip button seen (no. {n}) - spamming {KEY_RAID_SKIP.upper()} for {e_time:g}s")
        if n == 2:
            raid_phase(2, "Killing Eren", "Skip no. 2")
        if n == int(tv("Female Raid", "skip_number")):
            show("Ability 3", f"Skip no. {n}: ability 3 once")
            log(f"Skip no. {n}: ability 3 once")
            tap(KEY_ABILITY_2ND)
            _raid["heatwave"] = True
            raid_phase(3, "Killing Female titan", f"Skip no. {n}: waiting for heatwave")
            log(f"Skip no. {n}: waiting for heatwave.png (then ability 1)")
    return True


def raid_skip_poll():
    """tick() calls this during every raid action, so the skip button is noticed in time."""
    now = time.time()
    if now - max(_raid["last_skip_look"], _raid["last_look"]) < RAID_LOOK_INTERVAL:
        return
    _raid["last_skip_look"] = now
    raid_skip_handle(grab_screen())


def raid_trigger_failsafe(reason):
    """Raid failsafe: the same rescue as the mission failsafe (ability 2, look at the ground, click
    the spot picked in Settings > Failsafe - or the middle - until retry shows up). Only the trigger
    differs. Never returns: it ends with RetryFound / stop."""
    rescue_clicks(reason=reason)


def raid_failsafe_reason(now=None):
    """The existing fixed raid deadline, independent of the Mission Settings timer."""
    t0 = state["mission_t0"]
    if t0 is None or state["rescuing"] or state.get("raid_chest_active"):
        return None
    now = time.time() if now is None else now
    if now - t0 > RAID_FAILSAFE_MAX_TIME:
        return f"raid longer than {RAID_FAILSAFE_MAX_TIME / 60:g} min"
    seq = _raid.get("seq_done_t")
    if seq is not None and now - seq > RAID_FAILSAFE_AFTER_SEQUENCE:
        return f"{RAID_FAILSAFE_AFTER_SEQUENCE / 60:g} min after the shifting + waiting sequence"
    return None


def raid_failsafe_time_check():
    """Legacy caller; current Colossal routines reach the same deadline through tick()."""
    reason = raid_failsafe_reason()
    if reason:
        raid_trigger_failsafe(reason)


def raid_terminal_heading(frame):
    """Strong result-title evidence in the upper results ROI (not click authority).

    Existing COMPLETED / FAILED templates match both Mission and Raid suffixes.
    A dim mask is accepted only here, to stop inputs; Retry still uses the
    original thresholds, panel check and fresh-frame verification.
    """
    h, w = frame.shape[:2]
    if h < 100 or w < 100:
        return None
    roi = frame[int(.11*h):int(.36*h), int(.27*w):int(.73*w)]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    masks = [cv2.inRange(hsv, (12, 70, v), (40, 255, 255)) for v in (150, 75)]
    # Half-size screening keeps ordinary combat scans cheap. A match must still
    # pass the original full-size .86 threshold; the coarse probe never confirms.
    small_masks = [cv2.resize(mask, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
                   for mask in masks]
    best = (.86, None)
    for kind, tpl in _result_templates.items():
        for scale in (.75, .85, 1., 1.15, 1.30):
            scaled = cv2.resize(tpl, None, fx=scale, fy=scale)
            if scaled.shape[0] > roi.shape[0] or scaled.shape[1] > roi.shape[1]:
                continue
            small_tpl = cv2.resize(scaled, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
            for mask, small_mask in zip(masks, small_masks):
                coarse = float(cv2.matchTemplate(small_mask, small_tpl, cv2.TM_CCOEFF_NORMED).max())
                if coarse < .72:
                    continue
                score = float(cv2.matchTemplate(mask, scaled, cv2.TM_CCOEFF_NORMED).max())
                if score >= best[0]:
                    best = (score, kind)
    # Suffix matching remains a cheap terminal safety gate, never a Raid
    # outcome decision. Strict full heading is used only on a candidate.
    detector = globals().get("_raid_result_detector")
    if detector is not None:
        if best[1] or detector.maybe_retreat_failed(frame):
            hit = detector.classify(frame)
            if hit:
                return hit[0]
            # A coarse candidate alone cannot declare a terminal outcome.
            return "unknown" if best[1] else None
    return best[1]


def wait_raid_terminal_retry(kind):
    """Terminal confirmed: suspend combat/rescue, wait for a verified Retry only."""
    state["raid_terminal_wait"] = True
    state["rescue_t0"] = None  # a result screen is not an ongoing failed Eject
    _skip_spam["until"] = 0.0
    release_all_keys()
    for key in list(_custom_held):
        try:
            pydirectinput.keyUp(key)
        except Exception:
            pass
    _custom_held.clear()
    label = "Raid" if raid_counting() else "Mission"
    log(f"{label} terminal {kind} confirmed - combat stopped; waiting for verified Retry")
    show(f"{label} ended", "Waiting for verified Retry (no combat inputs)")
    try:
        while True:
            tick(scan_retry=False)  # pause, stop, disconnect and cached Retry remain live
            scan_for_retry()        # the original two-frame verifier raises RetryFound
            time.sleep(.25)
    finally:
        state["raid_terminal_wait"] = False


def raid_runtime_recovery_check(force=False, allow_rescue=True, retry_checked=False):
    """Shared foreground recovery for native/edited Female and Attack raids.

    Rate-limited normal scans; force a fresh check before any rescue input.
    Do not Eject during chest handling or an already confirmed terminal screen.
    """
    if (state.get("mission_t0") is None or state.get("reconnecting")
            or state.get("retry_processing") or state.get("raid_terminal_wait")):
        return
    reason = raid_failsafe_reason() if allow_rescue else None
    now = time.monotonic()
    if not force and not reason and now < state.get("raid_recovery_next", 0.):
        return
    state["raid_recovery_next"] = now + .5
    frame = grab_screen() if (force or reason) else passive_scan_screen()
    kind = raid_terminal_heading(frame)
    if kind:
        time.sleep(RETRY_CONFIRM_DELAY)
        if raid_terminal_heading(grab_screen()) == kind:
            wait_raid_terminal_retry(kind)  # raises RetryFound / Disconnected / SystemExit
            return
        # A possible result is not evidence of combat. In particular, do not
        # initiate Eject on a single ambiguous result frame at the deadline.
        if reason or force:
            if not retry_checked:
                scan_for_retry()
            return False
    if state.get("raid_chest_active"):
        return False
    if reason or force or state["rescuing"]:
        if not retry_checked:
            scan_for_retry()  # Retry wins even if the result header was obscured
        # The correct chest exception unwinds the combat/rescue stack.
        check_colossal_chest(grab_screen())
    if reason:
        raid_trigger_failsafe(reason)
    return True  # forced preflight may continue only after a clear check


def raid_phase(step, title, detail_text=""):
    """Move the status card to a raid step (0-5). It never goes back to an earlier step; the same
    step may get a new title."""
    if step < _raid["step"]:
        return
    _raid.update(step=step, title=title, detail=detail_text)
    set_step(step)
    show(title, detail_text)


def raid_back_to_phase():
    """Show the current raid step's title again (after a temporary 'Skip' / 'Ability 1' title)."""
    show(_raid["title"], _raid["detail"] or "Waiting for the skip / finish / retry button")


def raid_wait_finish_button(timeout):
    """After a chest was clicked: wait with 'Opening chest' on the status card until the finish
    button (finish_button.png) shows up - that is how we know the chest is open. Returns its match,
    or None after `timeout` seconds (stop / pause / the retry button still work)."""
    end = time.time() + timeout
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            return None
        show("Opening chests", f"Waiting for the finish button... {remaining:.0f}s")
        hit = raid_find("finish", grab_screen())
        if hit:
            return hit
        wait(RAID_FINISH_LOOK, scan=True)


def raid_finish(match, phase=True):
    """Legacy/custom coordinate chest route; use fresh panel evidence before inputs."""
    previous = state.get('raid_chest_active', False)
    state['raid_chest_active'] = True
    try:
        t = lambda key: tv('Female Raid', key)
        locate = lambda frame: raid_find('finish', frame)
        log('Finish button seen')
        if phase:
            raid_phase(4, 'Opening chests', 'Finish button seen')
        for n, key in ((1, 'chest1'), (2, 'chest2')):
            if (n == 1 and not t('open_free_chest')) or (n == 2 and not t('open_chest2')):
                continue
            spot = t(key)
            if spot is None:
                log(f'WARNING: Female Raid - Chest {n} coordinate is not set, not opening it')
                continue
            if not chest_wait_panel(locate, t('finish_wait')):
                log(f'Chest Recovery: panel unavailable for chest {n}')
                continue
            chest_coordinate_burst(spot, locate, t('chest_click_time'), t('chest_click_interval'), f'chest {n}', paid=n==2)
            if not chest_wait_panel(locate, t('finish_wait')):
                log(f'WARNING: finish button not seen after chest {n}')
        if phase:
            chest_finish_and_retry(locate)
        else:
            if t('finish_click_time') <= 0:
                return  # preserve the custom command's configured no-click behavior
            deadline = time.monotonic() + CHEST_FINISH_TIMEOUT
            while time.monotonic() < deadline:
                chest_poll()
                match = locate(grab_screen())
                if chest_verified_click(locate, match, deadline):
                    log('Custom chest: clicked verified FINISH')
                    # Preserve the custom command's bounded configured click burst,
                    # but stop immediately if FINISH is no longer visible.
                    end = time.monotonic() + float(t('finish_click_time'))
                    while time.monotonic() < end:
                        time.sleep(max(.02, float(t('finish_click_interval'))))
                        chest_poll()
                        if time.monotonic() >= end:
                            break
                        match = locate(grab_screen())
                        if not chest_verified_click(locate, match, end):
                            break
                    return
                time.sleep(.15)
            chest_recovery_failed('custom_finish_timeout')
    finally:
        state['raid_chest_active'] = previous


def raid_watch(force=False):
    """One look at the screen (every RAID_LOOK_INTERVAL, or at once with force). The skip button is
    checked first so its E presses start right away:
      skip button     -> E spam; after the Nth skip (Edit configs, default 3) ability 3 is pressed once
                         and the macro starts waiting for heatwave.png
      finish button   -> chests + finish click, then RaidFinished is raised
      heatwave.png    -> (only while waiting for it) ability 1 spam
    A skip button counts once per time it shows up (while it stays on screen it is the same one)."""
    now = time.time()
    if not force and now - _raid["last_look"] < RAID_LOOK_INTERVAL:
        return
    _raid["last_look"] = now
    screen = grab_screen()
    _raid["last_skip_look"] = now
    if raid_skip_handle(screen):
        raid_back_to_phase()
    fin = raid_find("finish", screen)
    if fin:
        raid_finish(fin)
        raise RaidFinished
    if (_raid["heatwave"]                      # armed by the 3rd skip, stays armed
            and raid_find("heatwave", screen)):
        log("Heatwave seen")
        raid_ability1_burst()
    elif (_raid["seq_done_t"] is not None and not state["rescuing"]
            and "start" in _raid_templates and raid_find("start", screen)):
        log("raid_start.png seen again after the shifting + waiting sequence")
        raid_trigger_failsafe("raid_start.png seen")


def raid_ability1_burst():
    """Ability 4 once, then spam ability 1 for as long as heatwave.png stays on screen. Nothing
    else is done meanwhile (no skip handling, no ability cycle) - only stop / pause / the retry
    button and the raid failsafe keep working. When the heatwave is gone the raid goes on."""
    _skip_spam["until"] = 0.0                       # drop any E spam still running
    interval = tv("Female Raid", "heatwave_interval")
    show("Ability 1", "Ability 4 once, then ability 1")
    log("Ability 4 once")
    tap(KEY_ABILITY_3RD)
    log("Spamming ability 1 while the heatwave is visible")
    _raid["in_raid_wait"] = True                    # tick() must not look for the skip button now
    t_start = time.time()
    misses = 0
    try:
        while True:
            show("Ability 1", f"Spamming ability 1 while the heatwave is visible "
                              f"({time.time() - t_start:.0f}s)")
            if raid_find("heatwave", grab_screen()):
                misses = 0
                tap(KEY_GRAB)
            else:
                misses += 1
                if misses >= 2:                     # gone on two looks in a row
                    break
            wait(max(0.02, interval))
            raid_failsafe_time_check()
    finally:
        _raid["in_raid_wait"] = False
    log(f"Heatwave gone after {time.time() - t_start:.1f}s - ability 1 spam stopped")
    _raid["next_a1"] = None
    raid_back_to_phase()


def raid_wait(seconds):
    """wait() that also keeps an eye on the skip / finish button."""
    end = time.time() + seconds
    while True:
        _raid["in_raid_wait"] = True        # raid_watch() below looks for the skip button itself
        try:
            tick()
        finally:
            _raid["in_raid_wait"] = False
        raid_watch()
        raid_failsafe_time_check()
        remaining = end - time.time()
        if remaining <= 0:
            return
        time.sleep(min(RAID_LOOP_DELAY, remaining))


def raid_spam(key, seconds, interval, label):
    """spam_key_for() that also keeps an eye on the skip / finish button."""
    end = time.time() + seconds
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            return
        detail(f"Spamming {label}... {remaining:.0f}s left")
        tap(key)
        raid_wait(min(interval, max(remaining, 0.01)))


def raid_sequence():
    """After the first skip: ability 1, spam ability 3, spam ability 5, wait, spam ability 1, then
    ability 4 -> 3 -> 2 (over and over) every few seconds until the raid ends. (Ability 1 is the
    "escape grab" key in Settings > Keybinds - the same key in the game.) Every number is in Edit configs."""
    t = lambda key: tv("Female Raid", key)    # noqa: E731
    raid_phase(0, "Using buffs", "Ability 1")
    log(f"Ability 1 spam for {RAID_OPEN_A1_TIME:g}s")
    raid_spam(KEY_GRAB, RAID_OPEN_A1_TIME, t("a1_interval"), "ability 1")
    log(f"Ability 3 spam for {t('a3_time'):g}s")
    raid_spam(KEY_ABILITY_2ND, t("a3_time"), t("a3_interval"), "ability 3")
    log(f"Ability 5 spam for {t('a5_time'):g}s")
    raid_spam(KEY_ABILITY_LAST, t("a5_time"), t("a5_interval"), "ability 5")
    log(f"Waiting {t('wait_time'):g}s")
    end = time.time() + t("wait_time")
    while True:
        remaining = end - time.time()
        if remaining <= 0:
            break
        raid_phase(1, "Shifting", f"Waiting... {remaining:.0f}s")
        raid_wait(min(0.5, remaining))
    _raid["seq_done_t"] = time.time()     # shifting + waiting is done: the raid failsafe timer starts
    log(f"Shifting + waiting done - raid failsafe in {RAID_FAILSAFE_AFTER_SEQUENCE / 60:g} min")
    raid_phase(1, "Killing Female titan", "Ability 1 spam")
    log(f"Ability 1 spam for {t('a1_time'):g}s")
    raid_spam(KEY_GRAB, t("a1_time"), t("a1_interval"), "ability 1")
    log("Abilities 4 -> 3 -> 2 (over and over) until the raid ends")
    cycle = ((4, KEY_ABILITY_3RD), (3, KEY_ABILITY_2ND), (2, KEY_ABILITY_1ST))
    n = 0
    while True:
        num, key = cycle[n % 3]
        n += 1
        show(_raid["title"], f"Ability {num}")
        tap(key)
        raid_wait(t("random_gap"))


def raid_routine():
    """Native Female override and normal dispatch share the Blood Awakening route."""
    attack_titan_blood_routine()


def warn_raid_config():
    """Console warnings when Female Raid is the picked config and a chest spot is missing."""
    if settings["family"] != "Female Raid" and settings["family"] not in ATTACK_FAMILIES:
        return
    fam = settings["family"]
    if fam == "Female Raid":
        return
    if tv(fam, "open_free_chest") and tv(fam, "chest1") is None:
        log(f"WARNING: {fam} - Chest 1 coordinate is not set! "
            "Set it in Settings > Macros > Chest locations.")
    if tv(fam, "open_chest2") and tv(fam, "chest2") is None:
        log(f"WARNING: {fam} - Chest 2 is enabled but its coordinate is not set.")



# ---------------------------- Attack Titan Raid Fritz ----------------------------
_attack_skip = {"next_scan": 0.0, "last_press": 0.0, "streak": 0, "busy": False}


def attack_titan_auto_skip(frame=None, observation=None):
    """Press on the first strong text match; debounce weaker legacy matches."""
    if _attack_skip["busy"] or not tv(settings["family"], "auto_skip_cutscene"):
        return False
    now = time.monotonic()
    continuous = settings["family"] in ("Female Raid", ATTACK_BLOOD_KEY) and observation is not None
    if not continuous and now < _attack_skip["next_scan"]:
        return False
    _attack_skip["next_scan"] = now + .075
    if observation is None:
        frame = grab_screen() if frame is None else frame
        strong, weak = raid_skip_observation(frame)
    else:
        strong, weak = observation
    if not strong and not weak:
        _attack_skip["streak"] = 0
        return False
    _attack_skip["streak"] += 1
    _attack_skip["last_seen"] = time.monotonic()
    first_verified = (continuous and now - _attack_skip["last_press"] >= .12
                      and (bool(strong) and _attack_skip["streak"] == 1
                           or not strong and _attack_skip["streak"] == 2))
    if ((strong or _attack_skip["streak"] >= 2)
            and (first_verified or now - _attack_skip["last_press"] >= float(tv(settings["family"], "skip_press_interval")))):
        _attack_skip["busy"] = True
        try:
            tap(KEY_RAID_SKIP)
            _attack_skip["last_press"] = time.monotonic()
            log("Raid cutscene: pressed Skip")
        finally:
            _attack_skip["busy"] = False
    return True


_supplemental_raid_controls = SupplementalRaidControls()

def supplemental_raid_enabled():
    return bool(_adaptive_run_enabled or abs(_scale - 1.0) > .02)

def supplemental_raid_match(frame, name, *, side=None):
    if not supplemental_raid_enabled():
        return None
    # An explicit user override remains authoritative.
    original = {"skip": "raid_skip_text.png", "finish": "finish_button.png",
                "attack_finish": "finish.png", "header": "chest_header.png", "open": "female_open.png"}[name]
    if (override_path(original) or override_path(os.path.join(LOW_FOLDER, original))
            or (name == "skip" and (override_path(RAID_SKIP_FILE) or override_path(os.path.join(LOW_FOLDER, RAID_SKIP_FILE))))):
        return None
    hit=_supplemental_raid_controls.find(frame, name, asset_path, side=side)
    if hit and name in ('skip','finish','attack_finish'):
        stamp=(name,round(_scale,3),bool(_adaptive_run_enabled))
        if state.get('_supplemental_control_log')!=stamp:
            log(f'Compact raid {name}: supplemental template confirmed ({hit[2]:.3f}); legacy tried first')
            state['_supplemental_control_log']=stamp
    return hit

def raid_skip_observation(frame):
    # Preserve the exact v1.5.1 strong/weak decision, including debounce.
    scanner = globals().get("_attack_blood_skip_scanner")
    if scanner is not None and settings["family"] == ATTACK_BLOOD_KEY:
        scanner.begin(frame)
        try:
            strong = raid_skip_text(frame)
            weak = not strong and legacy_raid_skip(frame)
        finally:
            scanner.end()
        if not strong and not weak:
            strong = supplemental_raid_match(frame, "skip")
        return strong, weak
    strong = raid_skip_text(frame)
    weak = not strong and legacy_raid_skip(frame)
    if not strong and not weak:
        strong = supplemental_raid_match(frame, "skip")
    return strong, weak

def raid_skip_text(frame):
    if settings["family"] == ATTACK_BLOOD_KEY:
        return _attack_blood_skip_scanner.match(frame, _raid_templates.get("skip_text", {}), .89)
    matcher = locate_raid_fast if settings["family"] == "Female Raid" else locate_skip
    return matcher(frame, _raid_templates.get("skip_text", {}),
                               (.65, .68, 1., 1.), .89,
                               scales=(1., .85, 1.15, .70, 1.30, .55, 1.50))


def legacy_raid_skip(frame):
    if settings["family"] == ATTACK_BLOOD_KEY:
        return _attack_blood_skip_scanner.match(frame, _raid_templates.get("skip", {}), .84) is not None
    matcher = locate_raid_fast if settings["family"] == "Female Raid" else locate_skip
    return matcher(frame, _raid_templates.get("skip", {}),
                               (.65, .68, 1., 1.), .84,
                               scales=(1., .85, 1.15, .70, 1.30, .55, 1.50)) is not None


def attack_titan_skip_visible(frame=None, auto_skip=False):
    frame = grab_screen() if frame is None else frame
    strong, weak = raid_skip_observation(frame)
    if (auto_skip and not state.get("retry_processing") and not state.get("reconnecting")
            and not state.get("rescuing") and not state.get("raid_chest_active")
            and not state.get("raid_terminal_wait")):
        attack_titan_auto_skip(frame, observation=(strong, weak))
    if strong or weak:
        _attack_skip["last_seen"] = time.monotonic()
        return True
    return False


def raid_intro_clear(frame):
    """Require the Skip prompt to clear before allowing a raid opening."""
    return (not attack_titan_skip_visible(frame)
            and time.monotonic() - _attack_skip.get("last_seen", -100.) >= .35)


class AttackTitanChestFound(Exception):
    """finish.png found. Stop all combat before clicking on the CHESTS screen."""


def attack_titan_picture(kind, frame=None):
    frame = grab_screen() if frame is None else frame
    original = raid_find(kind, frame)
    return original or (supplemental_raid_match(frame, "attack_finish") if kind == "attack_finish" else None)


def female_finish_button(frame):
    return (locate_chest_button(frame, _raid_templates.get("finish", {}),
                               (.30, .77, .70, 1.), RAID_FINISH_THRESHOLD,
                               _raid_templates.get("chest_header", {}), .88)
            or supplemental_raid_match(frame, "finish"))


def female_open_button(frame, side):
    bounds = (.10, .53, .48, .81) if side == "left" else (.52, .53, .90, .81)
    return (locate_chest_button(frame, _raid_templates.get("female_open", {}), bounds, .84,
                               _raid_templates.get("chest_header", {}), .84)
            or supplemental_raid_match(frame, "open", side=side))


# Chest recovery is separate from combat recovery. These are wall-clock limits,
# not changes to the existing Mission or Raid combat failsafe timers.
CHEST_OPEN_TIMEOUT = 30.0
CHEST_MAX_ATTEMPTS = 5
CHEST_RETRY_INTERVAL = 2.5
CHEST_SETTLE = .15
CHEST_FINISH_TIMEOUT = 30.0


def chest_poll():
    """Keep stop/pause/Disconnect/Retry live without combat or terminal-wait loops."""
    tick(scan_retry=False)
    if time.time() - _last_scan >= (FAST_SCAN_INTERVAL if tv(settings['family'], 'fast_mode') else SCAN_INTERVAL):
        scan_for_retry(check_grab=False)


def chest_recovery_failed(reason):
    """One bounded recovery exit. Never Eject or click an unverified control."""
    tick(scan_retry=False)
    scan_for_retry(check_grab=False)  # final chance for a verified Retry
    log(f"Chest Recovery: {reason}")
    capture_error_snapshot('chest_recovery_' + reason)
    if settings['reconnect'].get('enabled') and _disconnect_template is not None:
        log('Chest Recovery: using configured Auto Reconnect')
        raise Disconnected('chest recovery: ' + reason)
    show('Chest Recovery', 'Stopped safely: ' + reason)
    log('Chest Recovery: Auto Reconnect unavailable; stopping safely')
    raise SystemExit


def chest_focus_game():
    """Activate the actual Roblox window in Standard mode; never click to steal focus."""
    if not IS_WIN or _background_run_enabled:
        return True
    try:
        backend = _BackgroundRobloxWindow()
        hwnd = backend.bind()
        if backend.u.IsIconic(hwnd):
            return False
        if backend.u.GetForegroundWindow() != hwnd:
            backend.u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            backend.u.SetForegroundWindow(hwnd)
            time.sleep(.15)
        return backend.u.GetForegroundWindow() == hwnd
    except Exception:
        return False


def chest_pointer_safe(x, y):
    """Check actual desktop cursor, window focus and hit target immediately before input."""
    if not IS_WIN or _background_unfocused():
        return True
    try:
        from ctypes import wintypes as wt
        backend = _BackgroundRobloxWindow()
        hwnd = backend.bind()
        u = backend.u
        if u.GetForegroundWindow() != hwnd:
            return False
        pt = wt.POINT()
        if not u.GetCursorPos(ctypes.byref(pt)) or max(abs(pt.x-x), abs(pt.y-y)) > 3:
            return False
        u.WindowFromPoint.argtypes = [wt.POINT]
        u.WindowFromPoint.restype = ctypes.c_void_p
        u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        u.GetAncestor.restype = ctypes.c_void_p
        hit = u.WindowFromPoint(pt)
        return bool(hit and u.GetAncestor(hit, 2) == hwnd)
    except Exception:
        return False


def chest_verified_click(locate, match, deadline):
    """Fresh visual proof before movement; use the common macro input path.

    True means one click was dispatched (or its outcome is uncertain), NOT
    that a chest opened. A paid caller must never repeat such a dispatch.
    """
    from thebums_input import positioned_click, InputRejected
    if not match or time.monotonic() >= deadline:
        return False
    if not chest_focus_game():
        log('Chest input blocked: Roblox is not foreground')
        return False
    x,y=frame_to_screen(*match[:2])
    chest_poll()
    fresh=locate(grab_screen())
    if not fresh or time.monotonic()>=deadline:return False
    nx,ny=frame_to_screen(*fresh[:2])
    if max(abs(nx-x),abs(ny-y))>5:return False
    def guard():
        if state.get('quit'):raise SystemExit
        if state.get('paused') or time.monotonic()>=deadline:
            raise InputRejected('paused or deadline reached')
    try:
        positioned_click(pydirectinput,nx,ny,sleep=time.sleep,guard=guard,
            pointer_safe=chest_pointer_safe,
            geometry_safe=lambda:frame_to_screen(*fresh[:2])==(nx,ny))
    except InputRejected as exc:
        log('Chest input: '+str(exc))
        return exc.dispatched
    return True


def chest_finish_and_retry(locate, timeout=CHEST_FINISH_TIMEOUT):
    """Bound both FINISH acquisition and the post-click wait for verified Retry."""
    deadline = time.monotonic() + timeout
    last_attempt = -float('inf')
    attempts = 0
    finish_clicked = False
    show('Opening chests', 'Waiting for verified FINISH / RETRY')
    while time.monotonic() < deadline:
        chest_poll()
        if time.monotonic() >= deadline:
            break
        frame = grab_screen()
        match = locate(frame)
        now = time.monotonic()
        if match and attempts < CHEST_MAX_ATTEMPTS and now-last_attempt >= CHEST_RETRY_INTERVAL:
            last_attempt = now
            attempts += 1
            if chest_verified_click(locate, match, deadline):
                log(f'Chest Recovery: clicked verified FINISH ({attempts}/{CHEST_MAX_ATTEMPTS})')
                if not finish_clicked:
                    finish_clicked = True
                    deadline = time.monotonic() + timeout  # one separate Retry window
        time.sleep(.15)
    chest_recovery_failed('finish_or_retry_timeout')


def female_chests():
    """Bounded image-based OPEN flow; optional paid chest is never clicked twice."""
    state['raid_chest_active'] = True
    try:
        release_all_keys()
        chest_focus_game()
        sides = (['left'] if tv('Female Raid', 'open_free_chest') else [])
        if tv('Female Raid', 'open_chest2'):
            sides.append('right')
        for side in sides:
            raid_phase(4, 'Opening chests', 'Free chest' if side == 'left' else "Emperor's Trove")
            deadline = time.monotonic() + CHEST_OPEN_TIMEOUT
            max_attempts = CHEST_MAX_ATTEMPTS if side == 'left' else 1
            attempts = 0
            clicked = False
            last_attempt = -float('inf')
            absent_since = None
            cleared = False

            def locate(frame):
                return female_open_button(frame, side) if female_finish_button(frame) else None

            while time.monotonic() < deadline:
                chest_poll()
                if time.monotonic() >= deadline:
                    break
                frame = grab_screen()
                now = time.monotonic()
                panel = female_finish_button(frame)
                button = None
                if panel:
                    button = female_open_button(frame, side)
                    if button:
                        absent_since = None
                        if attempts < max_attempts and now-last_attempt >= CHEST_RETRY_INTERVAL:
                            last_attempt = now
                            # A rejected pre-click verification is not a paid click.
                            if chest_verified_click(locate, button, deadline):
                                attempts += 1
                                clicked = True
                                log(f'Female Raid: {side} OPEN input dispatched ({attempts}/{max_attempts}); awaiting visual confirmation')
                    elif clicked:
                        if absent_since is None:
                            absent_since = now
                        elif now-absent_since >= .45:
                            cleared = True
                            log(f'Female Raid: {side} OPEN no longer visible on chest panel; opening inferred, not independently verified')
                            break
                else:
                    absent_since = None  # animation/occlusion is not proof of opening
                if attempts >= max_attempts and now-last_attempt >= (CHEST_RETRY_INTERVAL if side == 'left' else max(6., float(tv('Female Raid','finish_wait')))):
                    # A missing panel may still be an animation; allow it to return until deadline.
                    if panel and button:
                        break
                time.sleep(.12)
            if not cleared:
                log(f'Chest Recovery: {side} OPEN {"unconfirmed after input" if clicked else "not verified before deadline"}; skipping further clicks on this chest')
                capture_error_snapshot('chest_open_unconfirmed_' + side)
        chest_finish_and_retry(female_finish_button)
    finally:
        state['raid_chest_active'] = False


def resume_visible_raid_chest():
    """Recover an existing chest screen on Start without spending another key."""
    if settings['family'] not in COLOSSAL_RAIDS:
        return
    locate = female_finish_button if settings['family'] == 'Female Raid' else (
        lambda frame: attack_titan_picture('attack_finish', frame))
    def confirmed(frame):
        return bool(locate(frame) and (locate_raid_control(
            frame, _raid_templates.get('chest_header', {}), (.30, .025, .70, .20), .88)
            or supplemental_raid_match(frame, 'header')))
    if not confirmed(grab_screen()):
        return
    tick(scan_retry=False)
    time.sleep(.20)
    if not confirmed(grab_screen()):
        return
    log('Chest Recovery: existing CHESTS on Start; finishing only (no repeated paid OPEN)')
    state['raid_chest_active'] = True
    try:
        release_all_keys()
        chest_focus_game()
        chest_finish_and_retry(locate)
    finally:
        state['raid_chest_active'] = False


def check_colossal_chest(frame=None, *, fast=False, quick_only=False):
    kind = "finish" if settings["family"] == "Female Raid" else "attack_finish"
    if kind == "finish":
        frame = grab_screen() if frame is None else frame
        if fast:
            finish = locate_raid_fast(frame, _raid_templates.get("finish", {}),
                                      (.30,.77,.70,1.), RAID_FINISH_THRESHOLD,
                                      (1.,.85,1.15,.70,1.30))
            header = locate_raid_fast(frame, _raid_templates.get("chest_header", {}),
                                      (.30,.025,.70,.20), .88)
            if not (finish or header):
                if not supplemental_raid_enabled() or not supplemental_raid_match(frame, "header"):
                    return
        match = female_finish_button(frame)
    else:
        if fast and settings["family"] == ATTACK_BLOOD_KEY:
            frame = grab_screen() if frame is None else frame
            candidate = locate_raid_fast(frame, _raid_templates.get("attack_finish", {}),
                                         (.10,.48,.90,1.), ATTACK_FINISH_THRESHOLD-.08)
            if not candidate and (quick_only or not supplemental_raid_match(frame, "attack_finish")):
                # Retain exact native Finish recognition periodically, including user overrides.
                now = time.monotonic()
                if quick_only or now - state.get("attack_blood_full_chest_at", -100.) < .5:
                    return
                state["attack_blood_full_chest_at"] = now
        match = attack_titan_picture(kind, frame)
    if match:
        raise AttackTitanChestFound(match)


def attack_titan_wait(seconds, check_finish=True):
    end = time.monotonic() + max(0.0, float(seconds))
    while True:
        if settings["family"] == ATTACK_BLOOD_KEY:
            tick(scan_retry=False)
            frame = grab_screen()
            attack_titan_skip_visible(frame, auto_skip=True)
            tick(defer_raid_skip=True)
            if check_finish:
                check_colossal_chest(frame, fast=True)
        else:
            tick()
            if check_finish:
                check_colossal_chest()
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.06, remaining))


def attack_titan_directional_dash(key, name):
    """Perform exactly one D-D, A-A or S-S Dash.

    Fritz pacing is defined by the explicit waits in its opening routine:
    1.3s between the first two Right Dashes and 0.3s after later side Dashes.
    An extra global cooldown here would silently override those timings.
    """
    tick(scan_retry=False)
    if settings["family"] == ATTACK_BLOOD_KEY:
        # Same native double tap as Fritz, without its unbounded full-screen
        # Finish search before each dash. A positive candidate still verifies.
        frame = grab_screen()
        check_colossal_chest(frame, fast=True, quick_only=attack_blood_hud().locate(frame) is not None)
    elif attack_titan_picture("attack_finish"):
        raise AttackTitanChestFound
    log(f"Attack Titan: {name}: {key.upper()} + {key.upper()}")
    show("Directional Dash", f"{name}: {key.upper()} + {key.upper()}")
    double_tap(key)


def attack_titan_heatwave_transition(current, candidate, confirmed, stable_for):
    """Pure edge-debounce helper: report a change only after the new icon state is stable."""
    now = time.monotonic()
    if candidate != confirmed["candidate"]:
        confirmed["candidate"] = candidate
        confirmed["since"] = now
    if candidate != current and now - confirmed["since"] >= stable_for:
        return candidate
    return current


def chest_coordinate_burst(spot, locate, seconds, interval, label, paid=False):
    """Retain configured coordinate-based Attack/legacy chest selection.

    Never continue the burst once the panel disappears or moves. A paid
    chest receives at most one click; the coordinate itself is user supplied.
    """
    if seconds <= 0:
        return
    deadline = time.monotonic() + max(CHEST_SETTLE + .1, float(seconds))
    chest_poll()
    match = locate(grab_screen())
    if not match:
        return
    anchor = frame_to_screen(*match[:2])
    if not chest_focus_game():
        log("Chest coordinate input blocked: Roblox is not foreground")
        return
    from thebums_input import prepare_pointer, dispatch_click, InputRejected
    x,y=int(spot[0]),int(spot[1])
    def guard():
        if state.get('quit'):raise SystemExit
        if state.get('paused') or time.monotonic()>=deadline:
            raise InputRejected('paused or deadline reached')
    try:
        prepare_pointer(pydirectinput,x,y,sleep=time.sleep,guard=guard,pointer_safe=chest_pointer_safe,
            geometry_safe=lambda:frame_to_screen(*match[:2])==anchor)
    except InputRejected as exc:
        log('Chest coordinate input blocked: '+str(exc));return
    while time.monotonic()<deadline:
        chest_poll()
        if time.monotonic()>=deadline:return
        fresh=locate(grab_screen())
        if not fresh or time.monotonic()>=deadline:return
        point=frame_to_screen(*fresh[:2])
        if max(abs(point[0]-anchor[0]),abs(point[1]-anchor[1]))>5:return
        try:
            guard()
            if not chest_pointer_safe(x+1,y):raise InputRejected('cursor/focus/target changed')
            dispatch_click(pydirectinput)
        except InputRejected as exc:
            log('Chest coordinate input: '+str(exc));return
        if paid:
            log('Chest Recovery: '+label+' input dispatched once; awaiting game response (not proof of opening)')
            return
        time.sleep(max(.02,float(interval)))


def chest_wait_panel(locate, timeout):
    deadline = time.monotonic() + max(0., float(timeout))
    while time.monotonic() < deadline:
        chest_poll()
        if time.monotonic() >= deadline:
            break
        match = locate(grab_screen())
        if match:
            return match
        time.sleep(.15)
    return None


def attack_titan_chests():
    """Keep Attack Raid coordinate settings, bound the final FINISH/Retry stage."""
    state['raid_chest_active'] = True
    try:
        release_all_keys()
        chest_focus_game()
        fam = settings['family']
        t = lambda k: tv(fam, k)
        locate = lambda frame: attack_titan_picture('attack_finish', frame)
        raid_phase(4, 'Opening chests', 'CHESTS screen detected')
        for key, label, enabled in (
            ('chest1', "Raider's Chest", bool(t('open_free_chest'))),
            ('chest2', "Emperor's Trove", bool(t('open_chest2'))),
        ):
            if not enabled:
                log(f'Attack Titan Raid: skipping {label} (disabled)')
                continue
            spot = t(key)
            if spot is None:
                log(f'WARNING: {label} position not set. Use Pick spot in Settings > Macros.')
                continue
            if not chest_wait_panel(locate, t('finish_wait')):
                log(f'Chest Recovery: panel unavailable for {label}; skipping chest')
                capture_error_snapshot('chest_panel_unavailable_' + key)
                continue
            log(f'Attack Titan Raid: opening {label} at {spot[0]}, {spot[1]}')
            chest_coordinate_burst(spot, locate, t('chest_click_time'), t('chest_click_interval'), label, paid=key=='chest2')
            # Preserve existing animation delay and configured finish_wait.
            end = time.monotonic() + .75
            while time.monotonic() < end:
                chest_poll()
                time.sleep(.05)
            if not chest_wait_panel(locate, t('finish_wait')):
                log(f'WARNING: finish.png did not return after opening {label}')
                capture_error_snapshot('chest_panel_not_returned_' + key)
        chest_finish_and_retry(locate)
    finally:
        state['raid_chest_active'] = False


def blood_colossal_priority(detector=None, first_frame=None, visual_seismic=True):
    """Shared Colossal combat; Fritz retains timer-based Skill 5."""
    t = lambda k: tv(settings["family"], k)
    detector = detector or ColossalHUD(_raid_templates, t("heatwave_threshold"))
    female = settings["family"] == "Female Raid"
    attack_blood = not female and settings["family"] == ATTACK_BLOOD_KEY
    continuous = female or attack_blood
    from scan_stage_timings import ScanStageTimings
    stages = ScanStageTimings(enabled=female)
    timed = stages.call
    intervals = ({"5": 0., "3": .75} if female else
                 {slot: t("skill" + slot + "_interval") for slot in (("5", "3") if attack_blood else ("5", "3", "1"))})
    scheduler = BloodSkillScheduler(
        intervals, time.monotonic(), stable_for=t("heatwave_confirm"), min_frames=2,
        female_strict=female, female_visual_three=female, female_heat_lock=40. if female else 0.,
        female_fast_visual=female, female_heat_priority=female,
        female_repeat_ack_frames=2 if female else 1,
        female_ack_ready_gap=3. if female else 1.,
        female_ack_window=6. if female else None,
        action_gap=.04 if continuous else .12, enable_skill1=not attack_blood, visual_three=attack_blood)
    keys = {"4": KEY_ABILITY_3RD, "5": KEY_ABILITY_LAST,
            "3": KEY_ABILITY_2ND}
    if not continuous:
        keys["1"] = KEY_GRAB
    log("Colossal Titan: priority 4 > 3 > 5; first Heatwave confirmed before other skills; 40s lock; Skill 1 disabled"
        if female else "Colossal Titan: priority 4 > 5 > 3; Skill 1 disabled" if attack_blood else "Colossal Titan: priority 4 > 5 > 3 > 1; slot-local HUD confirmation")
    last_diagnostic = None
    last_diagnostic_at = -100.
    last_capture_at = None
    last_slow_log = -100.
    next_full_chest = 0.
    pulse_key = shifted_movement_key() if settings.get('move_shifted_repeat') is True else None
    next_move = 0.
    if pulse_key:
        log(f"Move While Shifted: tapping {pulse_key.upper()} every 1s (verified Colossal HUD)")
    while True:
        if first_frame is not None:
            frame, first_frame = first_frame, None
        else:
            timed("tick", tick, defer_raid_skip=True) if continuous else tick()
            frame = timed("capture", grab_screen)
        if pulse_key:
            move_frame_at = time.monotonic()
        if female:
            captured_at = time.monotonic()
            if last_capture_at is not None:
                gap = captured_at - last_capture_at
                if gap > .5 and captured_at - last_slow_log >= 5.:
                    log(f"Female Raid combat scan gap {gap*1000:.0f}ms (target <=500ms)")
                    last_slow_log = captured_at
                    log("Female Raid scan stage timing: " + stages.report(reset=True))
            last_capture_at = captured_at
            stages.expire_if_old()
        cutscene = (timed("skip", attack_titan_skip_visible, frame, auto_skip=True) if continuous
                    else attack_titan_skip_visible(frame))
        now = time.monotonic()
        if cutscene or (not female and now - _attack_skip.get("last_seen", -100.) < .35):
            if female and last_diagnostic != "cutscene":
                log("Female Raid HUD: cutscene; suspending combat and invalidating pending observations")
                last_diagnostic = "cutscene"
            if female and cutscene:
                scheduler.mark_cutscene()
            scheduler.observe(now, hud=False)
            if scheduler.last_event:
                log(scheduler.last_event)
            if not continuous:
                time.sleep(.01)
            continue
        if female:
            hud, heat, seismic, skill3 = timed("hud", detector.observe_skills, frame)
        elif attack_blood:
            hud, heat, seismic, skill3 = timed("hud", detector.observe_skills, frame, strict_heat=False)
        else:
            hud, heat, seismic = timed("hud", detector.observe, frame)
            skill3 = None
        if female:
            diagnostic = (hud, heat, seismic, skill3, scheduler.stage, scheduler.confirmed_activations)
            if (diagnostic != last_diagnostic and now - last_diagnostic_at >= 2.
                    or now - last_diagnostic_at >= 10.):
                log(f"Female Raid HUD: form={hud}; Heatwave={heat}; Seismic={seismic}; "
                    f"Skill3={skill3}; stage={scheduler.stage}; post-skip={scheduler.post_cutscene_pending}; "
                    f"lock remaining={max(0., scheduler.female_heat_unlock_at-now):.1f}s; "
                    f"confirmed activations={scheduler.confirmed_activations}")
                last_diagnostic, last_diagnostic_at = diagnostic, now
        if attack_blood:
            diagnostic = (hud, heat, seismic, skill3, scheduler.stage)
            if ((diagnostic != last_diagnostic and now - last_diagnostic_at >= 2.)
                    or now - last_diagnostic_at >= 10.):
                log(f"Attack Blood HUD: form={hud}; Heatwave={heat}; Seismic={seismic}; Skill3={skill3}; stage={scheduler.stage}")
                last_diagnostic, last_diagnostic_at = diagnostic, now
        # Check the chest panel on HUD loss and again before every key;
        # a chest overlay must never receive a combat input.
        if not hud:
            if female:
                full = now >= next_full_chest
                timed("chest", check_colossal_chest, frame, fast=not full)
                if full:
                    next_full_chest = time.monotonic() + .5
            else:
                check_colossal_chest(frame)
        # None is unknown rather than proof of cooldown. For Skill 5 use
        # positive readiness, with the existing timer fallback only if no
        # visual template is present.
        if not visual_seismic:
            seismic = None
        elif not female and detector.templates['seismic_local'] is not None:
            seismic = seismic is True
        resuming_combat = female and scheduler.post_cutscene_pending
        slot = scheduler.observe(time.monotonic(), hud=hud, heatwave=heat, seismic=seismic, skill3=skill3,
                                 observed_at=captured_at if female else None)
        if scheduler.last_event:
            log(scheduler.last_event)
        if slot:
            if female and slot == "4" and scheduler.stage == 'await_first_dark':
                # Before repeating a toggle, reject stale Ready evidence.
                # This is separate from the first activation's priority.
                retry_frame = timed("capture", grab_screen)
                retry_capture_at = time.monotonic()
                retry_hud, retry_heat, _, _ = timed("ack_hud", detector.observe_skills, retry_frame)
                if timed("ack_skip", attack_titan_skip_visible, retry_frame):
                    scheduler.mark_cutscene()
                    retry_hud = False
                timed("chest", check_colossal_chest, retry_frame, fast=retry_hud)
                scheduler.observe_female_heat_ack(time.monotonic(), hud=retry_hud, heatwave=retry_heat,
                                                  observed_at=retry_capture_at)
                if scheduler.last_event:
                    log(scheduler.last_event)
                if (scheduler.stage != 'await_first_dark' or not scheduler.female_retry_safe
                        or not retry_hud or retry_heat is not True
                        or time.monotonic() - retry_capture_at > .5):
                    continue
            else:
                if continuous:
                    timed("chest", check_colossal_chest, frame, fast=hud)
                else:
                    check_colossal_chest(frame)
            if resuming_combat and not (slot == "4" and scheduler.stage == "await_first_dark") and time.monotonic()-captured_at > .5:
                continue  # expired observation: reacquire instead of sending a stale skill
            if slot == "4":
                log("Heatwave: sending Skill 4; waiting for confirmed cooldown")
            elif slot == "5" and seismic is not None:
                log("Seismic Shock: sending Skill 5 on ready icon")
            elif continuous:
                log(f"{'Female Raid' if female else 'Attack Blood'}: sending Skill {slot} (verified ready icon)")
            delivered = timed("input", tap, keys[slot])
            if continuous and delivered is False:
                log(f"Colossal Raid: Skill {slot} input reported failure; no new activation recorded")
                continue
            scheduler.sent(slot, time.monotonic())
            if female and slot == '4':
                log("Heatwave: input returned; awaiting visual ACK (not proof of game activation)")
            if female and slot == '4':
                # Bounded ACK scan burst immediately after key-up. No lower
                # combat key or second toggle during this observation window.
                # Return to tick promptly for Retry/Disconnect/Stop/Failsafe.
                ack_started = time.monotonic()
                for ack_index in range(6):
                    if state.get('quit') or state.get('paused'):
                        scheduler.observe_female_heat_ack(time.monotonic(), hud=False, heatwave=None)
                        break
                    if ack_index and time.monotonic() - ack_started >= .35:
                        break
                    ack_frame = timed("capture", grab_screen)
                    ack_capture_at = time.monotonic()
                    ack_hud, ack_heat, _, _ = timed("ack_hud", detector.observe_skills, ack_frame)
                    if timed("ack_skip", attack_titan_skip_visible, ack_frame):
                        scheduler.mark_cutscene()
                        ack_hud = False
                    confirmed = scheduler.observe_female_heat_ack(
                        time.monotonic(), hud=ack_hud, heatwave=ack_heat, observed_at=ack_capture_at)
                    if scheduler.last_event:
                        log(scheduler.last_event)
                    if confirmed or not ack_hud or ack_heat is None:
                        break
        # Never insert a movement tap into a Heatwave ACK window.  Only use
        # a recent verified combat frame, never a cutscene/result/chest.
        if pulse_key and hud and slot != '4' and time.monotonic() >= next_move:
            t0 = state.get('mission_t0')
            if (t0 is None or time.time() - t0 <= mission_timeout()) and time.monotonic() - move_frame_at <= .5:
                if not slot:
                    timed("chest", check_colossal_chest, frame, fast=continuous)
                if time.monotonic() - move_frame_at <= .5:
                    next_move = timed("movement", shifted_movement_pulse, pulse_key, next_move)
        if not continuous:
            time.sleep(.045)


def attack_titan_colossal():
    """Use the verified double-cooldown scheduler for Fritz and Blood."""
    if settings["family"] in (ATTACK_BLOOD_KEY, "Female Raid"):
        return blood_colossal_priority()
    show("Colossal Titan", "Waiting for verified Heatwave HUD")
    return blood_colossal_priority(visual_seismic=False)


def attack_titan_heatwave_visible(frame):
    """Try exact icon, then the bottom HUD in several UI sizes.

    Shift failures on 1920x1009 Roblox windows can be false negatives from HUD scaling.
    Only the lower skill row is examined for a fallback, never full-screen blurry matches.
    """
    images = _raid_templates.get("heatwave") or {}
    if not images:
        return False
    h, w = frame.shape[:2]
    roi = frame[int(h * .67):, int(w * .31):int(w * .82)]
    if raid_find("heatwave", roi):
        return True
    threshold = float(tv(settings["family"], "heatwave_threshold"))
    for tpl in images.values():
        best, _s = best_match_any_size(roi, tpl,
                                       (0.55, 0.65, 0.75, 0.85, 1.0, 1.15, 1.30), top=2)
        if best and best[2] >= relax(threshold):
            return True
    return False


def blood_shift_until_confirmed(detector, buff_hud=None):
    """Confirm form from two distinct frames, independent of Heatwave readiness."""
    t = lambda k: tv(settings["family"], k)
    sightings, presses, next_press = 0, 0, 0.
    female = settings["family"] == "Female Raid"
    attack_blood = not female and settings["family"] == ATTACK_BLOOD_KEY
    continuous = female or attack_blood
    from scan_stage_timings import ScanStageTimings
    stages = ScanStageTimings(enabled=female)
    timed = stages.call
    status_at = time.monotonic() + (5. if female else 20.)
    last_capture_at = None
    max_gap = 0.
    scan_count = 0
    next_full_chest = 0.
    last_slow_log = -100.
    log("Female Raid: continuous Shift HUD scan; no timed scan batches" if female else
        "Blood Awakening: confirming Colossal from form HUD (slots 2/3)")
    while True:
        if attack_blood and not presses and not sightings:
            timed("tick", tick, scan_retry=False)
        else:
            timed("tick", tick, defer_raid_skip=True) if continuous else tick()
        frame = timed("capture", grab_screen)
        if female:
            captured_at = time.monotonic()
            scan_count += 1
            if last_capture_at is not None:
                gap = captured_at - last_capture_at
                max_gap = max(max_gap, gap)
                if gap > .5 and captured_at - last_slow_log >= 5.:
                    log(f"Female Raid Shift scan gap {gap*1000:.0f}ms (target <=500ms)")
                    last_slow_log = captured_at
                    log("Female Raid scan stage timing: " + stages.report(reset=True))
            last_capture_at = captured_at
            stages.expire_if_old()
        if (timed("skip", attack_titan_skip_visible, frame, auto_skip=True) if continuous else attack_titan_skip_visible(frame)):
            sightings = 0
            if attack_blood and not presses:
                tick(defer_raid_skip=True)
            if not continuous:
                time.sleep(.045)
            continue
        # Reuse a negative Acoustic observation of this exact frame below.
        # No cached recognition is reused across different captures.
        acoustic_checked = female and not presses
        acoustic_ready = (bool(buff_hud.locate(frame)) if buff_hud is not None else
                          timed("acoustic", attack_titan_start_icon_visible, frame)) if acoustic_checked else None
        if acoustic_checked and acoustic_ready is True:
            timed("chest", check_colossal_chest, frame, fast=True)
            timed("input", tap, KEY_ABILITY_LAST)
            presses += 1
            log("Female Raid: Skill 5 Shift sent after confirmed buffs" if buff_hud is not None else
                "Female Raid: Skill 5 Shift sent immediately on verified Black Flare")
            next_press = time.monotonic() + float(t("shift_spam_interval"))
            continue
        if attack_blood and not presses and attack_blood_hud().locate(frame) is not None:
            # The caller has already confirmed Meteoric Rain. Do not search the whole
            # Colossal HUD before sending the very first Shift on human form.
            timed("chest", check_colossal_chest, frame, fast=True, quick_only=True)
            if timed("input", tap, KEY_ABILITY_LAST) is not False:
                presses += 1
                log("Attack Blood: immediate Skill 5 after verified Meteoric Rain")
                next_press = time.monotonic() + float(t("shift_spam_interval"))
            else:
                tick(defer_raid_skip=True)
            continue
        hud, heat, _ = timed("hud", detector.observe, frame)
        if hud:
            sightings += 1
            if sightings >= 2:
                log(f"Colossal Shift CONFIRMED after {presses} Skill 5 presses; entering combat immediately")
                return frame
            # No chest scan, sleep-heavy wait or another Shift key between
            # positive form sightings. Keep tick's stop/retry monitoring.
            if not continuous:
                time.sleep(.035)
            continue
        sightings = 0
        now = time.monotonic()
        # The key interval controls input only, never observation. Female
        # evaluates Acoustic Shells every eligible frame, including between presses.
        human_ready = (acoustic_ready if acoustic_checked else
                       (bool(buff_hud.locate(frame)) if buff_hud is not None else
                        timed("acoustic", attack_titan_start_icon_visible, frame))) if female else True
        if attack_blood:
            human_ready = attack_blood_hud().locate(frame) is not None
            if not presses:
                tick(defer_raid_skip=True)
        if continuous:
            # No combat input on unknown HUD. Screen chest candidates each
            # frame, retain periodic full recognition on animation/HUD loss.
            full = not human_ready and now >= next_full_chest
            timed("chest", check_colossal_chest, frame, fast=not full)
            if full:
                next_full_chest = time.monotonic() + .5
        else:
            check_colossal_chest(frame)
        if now >= next_press and human_ready:
            timed("input", tap, KEY_ABILITY_LAST)
            presses += 1
            if female and presses == 1:
                log("Female Raid: Skill 5 Shift sent on verified Black Flare")
            next_press = time.monotonic() + float(t("shift_spam_interval"))
        if now >= status_at:
            if female:
                log(f"Shift still unconfirmed; continuous scans={scan_count}; "
                    f"max frame gap={max_gap*1000:.0f}ms; Acoustic={human_ready}")
                scan_count, max_gap = 0, 0.
            else:
                log("Shift still unconfirmed; waiting for Colossal HUD; Retry monitored")
            status_at = now + (5. if female else 20.)
        if not continuous:
            time.sleep(.045)


def attack_titan_shift_until_confirmed():
    """Continue Shift until Colossal is confirmed or a REAL end screen appears.

    No separate Shift timeout; tick() enforces the shared Raid failsafe deadline.
    The existing tick() / Retry watchdog always runs; F7 and pause remain usable.
    """
    t = lambda k: tv(settings["family"], k)
    sightings = 0
    presses = 0
    next_press = 0.0
    status_at = time.monotonic() + 20.0
    log(f"{FAMILY_LABELS[settings['family']]}: repeating Skill 5 until heatwave.png confirms Shift or Retry appears")
    show("Colossal Shift", "Repeating Skill 5; waiting for heatwave.png or Retry")
    while True:
        tick()  # includes Retry, pause, stop and optional skip.png
        frame = grab_screen()
        check_colossal_chest(frame)
        if attack_titan_skip_visible(frame):
            sightings = 0
            time.sleep(0.12)
            continue
        if attack_titan_heatwave_visible(frame):
            sightings += 1
            if sightings >= 2:
                log(f"{FAMILY_LABELS[settings['family']]}: Colossal Shift CONFIRMED after {presses} Skill 5 presses")
                return
            # Do not accidentally cast Colossal Skill 5 during confirmation frames.
            attack_titan_wait(0.10)
            continue
        sightings = 0
        now = time.monotonic()
        if now >= next_press:
            tap(KEY_ABILITY_LAST)
            presses += 1
            next_press = time.monotonic() + float(t("shift_spam_interval"))
        if now >= status_at:
            log("Shift still unconfirmed; continuing Skill 5 until confirmation or Raid failsafe. Retry remains monitored")
            status_at = now + 20.0
        attack_titan_wait(0.10)


def attack_titan_raid_routine():
    """Fritz opening route. Other built-in and custom macro routines are unchanged."""
    t = lambda k: tv(settings["family"], k)
    _attack_skip.update(next_scan=0.0, last_press=-100., last_seen=-100., streak=0, busy=False)
    _raid.update(step=-1, title=ATTACK_DISPLAY_NAME, detail="Fritz opening combo")
    show(ATTACK_DISPLAY_NAME, "Fritz opening combo")
    log("Attack Titan Raid Fritz: acoustic_shells.png detected; entering Fritz opening")
    try:
        raid_phase(0, "Right Dashes", "D-D, pause, D-D")
        attack_titan_directional_dash(KEY_STRAFE_D, "Right Dash 1/2")
        log(f"Attack Titan Fritz: pause {t('right_dash_cooldown'):g}s between the opening Right Dashes")
        attack_titan_wait(t("right_dash_cooldown"))
        attack_titan_directional_dash(KEY_STRAFE_D, "Right Dash 2/2")
        raid_phase(1, "Fritz opening", "Skill 1, Back Dash, Skill 3")
        log("Attack Titan Fritz: Skill 1 - Flashbang")
        tap(KEY_GRAB)
        # Mandatory camera-down after Flashbang, BEFORE the single S-S Back Dash.
        # Reuses Universal's CTRL -> relative mouse movement -> CTRL implementation.
        show("Looking down", "CTRL -> mouse down -> CTRL")
        log("Attack Titan Fritz: looking down after Flashbang (Universal camera control)")
        look_down(lambda: tick(scan_retry=False),
                  seconds=t("camera_down_time"),
                  pixels=t("camera_down_pixels"),
                  settle=0.15)
        attack_titan_directional_dash(KEY_BACK, "Back Dash 1/1")
        log("Attack Titan Fritz: Skill 3 -> animation wait")
        tap(KEY_ABILITY_2ND)
        attack_titan_wait(t("skill3_animation"))
        raid_phase(2, "Fritz positioning", "Left Dash, Skill 2, Right Dash, Left Dash, Skill 4, Skill 1")
        attack_titan_directional_dash(KEY_STRAFE, "Left Dash 1/2")
        attack_titan_wait(t("after_left_dash"))       # 0.3s after first A-A
        log("Attack Titan Fritz: Skill 2 Acoustic Shells")
        tap(KEY_ABILITY_1ST)
        attack_titan_wait(t("after_skill2"))          # 0.0s by default
        attack_titan_directional_dash(KEY_STRAFE_D, "Right Dash 1/1")
        attack_titan_wait(t("after_right_dash"))      # 0.3s after D-D
        attack_titan_directional_dash(KEY_STRAFE, "Left Dash 2/2")
        attack_titan_wait(t("after_last_left_dash"))  # 0.3s after second A-A
        attack_titan_wait(t("before_skill4"))         # additional 1.0s before Skill 4
        log("Attack Titan Fritz: Skill 4")
        tap(KEY_ABILITY_3RD)
        attack_titan_wait(t("after_skill4"))
        log("Attack Titan Fritz: Skill 1 (second cast)")
        tap(KEY_GRAB)
        raid_phase(3, "Colossal Shift", "Skill 5 until Heatwave confirms Colossal")
        attack_titan_shift_until_confirmed()
        # Phase 1 can end at any time; the combat loop waits out/auto-skips cutscenes.
        attack_titan_colossal()
    except AttackTitanChestFound:
        attack_titan_chests()


def female_buff_before_shift():
    """Fresh, guarded observations; no Shift on an unknown/missing buff icon."""
    from scan_stage_timings import ScanStageTimings
    timings = ScanStageTimings()
    timed = timings.call
    sequence = BuffSequence()
    keys = {1: KEY_GRAB, 2: KEY_ABILITY_1ST}
    names = {1: 'Black Flare', 2: "Founder's Order"}
    last_notice = -100.
    next_full_chest = 0.
    if _female_buff_hud is None:
        raise RuntimeError('Buff before Shift templates unavailable')
    # Keep the cached HUD geometry from the raid-start detector when available.
    while not sequence.done:
        timed("tick", tick, defer_raid_skip=True)
        frame = timed("capture", grab_screen)
        if timed("skip", attack_titan_skip_visible, frame, auto_skip=True):
            sequence.dark = 0
            continue
        # Retry/terminal/chest handling retains ownership of the next action.
        values = timed("buff_hud", _female_buff_hud.observe, frame)
        now = time.monotonic()
        if now >= next_full_chest:
            timed("chest", check_colossal_chest, frame, fast=values != (None,None))
            next_full_chest = now + .35
        old = sequence.stage
        sent_at = sequence.sent_at
        slot = sequence.observe(values, now)
        if sequence.stage != old:
            log(f'Female Raid buff: {names[old+1]} cooldown confirmed after {(now-sent_at)*1000:.0f}ms')
        if slot is not None:
            raid_phase(0, names[slot], 'Waiting for verified cooldown')
            if timed("input", tap, keys[slot]) is not False:
                sequence.sent(slot, time.monotonic())
                log(f'Female Raid buff: {names[slot]} pressed')
        if now-last_notice>=5 and not sequence.done:
            log(f'Female Raid buff: stage {sequence.stage+1}; Black Flare={values[0]}; Founder\'s Order={values[1]}')
            log("Female Raid buff scan timing: " + timings.report(reset=True))
            last_notice=now
        # Continuous scans as in after-Shift; no extra polling sleep.
    log("Female Raid buff scan timing: " + timings.report())
    # Continue directly to the native Shift confirmation loop.


def attack_blood_opening():
    """Wait after entry, one native Right Dash, Flash Bang; verified Meteoric Rain permits Shift."""
    t = lambda k: tv(ATTACK_BLOOD_KEY, k)
    hud = attack_blood_hud()
    while True:
        tick(scan_retry=False)
        frame = grab_screen()
        if attack_titan_skip_visible(frame, auto_skip=True):
            tick(defer_raid_skip=True)
            continue
        ready = hud.flash_ready(frame)
        check_colossal_chest(frame, fast=True, quick_only=ready)
        if ready:
            break
        tick(defer_raid_skip=True)
    raid_phase(0, "Entry wait", f"{t('raid_entry_wait'):g}s after verified Raid entry")
    log(f"Attack Blood: waiting {t('raid_entry_wait'):g}s after Raid entry")
    if t("raid_entry_wait") > 0:
        attack_titan_wait(t("raid_entry_wait"))
    raid_phase(0, "Right Dash", "One native D-D (Fritz)")
    attack_titan_directional_dash(KEY_STRAFE_D, "Right Dash 1/1")
    raid_phase(0, "Flash Bang", "Skill 2")
    tick(scan_retry=False)
    tap(KEY_ABILITY_1ST)
    if t("flash_to_chaos_delay") > 0:
        attack_titan_wait(t("flash_to_chaos_delay"))
    raid_phase(1, "Meteoric Rain", "Skill 4; verify fresh cooldown before Shift")
    sent_at = None
    hits = 0
    last_hit = None
    last_debug = -100.
    while True:
        # Like Female's immediate Heatwave ACK: prioritize fresh frames in a
        # bounded 350ms burst, never insert a broad negative Finish search.
        # Passive Retry, disconnect, Stop and extra failsafe remain active.
        burst = sent_at is not None and time.monotonic() - sent_at < .35
        tick(scan_retry=False)
        frame = grab_screen()
        captured = time.monotonic()
        if attack_titan_skip_visible(frame, auto_skip=True):
            hits, last_hit = 0, None
            tick(defer_raid_skip=True)
            continue
        status = hud.chaos_state(frame)
        # Positive, post-cast cooldown observations do not send any input.
        # Check Finish at the next action boundary, not between ACK frames.
        positive_ack = status == "cooldown" and sent_at is not None and captured > sent_at
        cast_due = status == "ready" and (sent_at is None or captured - sent_at >= .75)
        if not positive_ack:
            check_colossal_chest(frame, fast=True, quick_only=cast_due or (burst and status is not None))
        if status is None and captured - last_debug >= 2.:
            log("Attack Blood: Meteoric Rain HUD unknown; waiting for positive cooldown")
            last_debug = captured
        if status == "ready":
            hits, last_hit = 0, None
            if cast_due:
                if tap(KEY_ABILITY_3RD) is not False:
                    sent_at = time.monotonic()
                    continue  # immediate fresh ACK capture, before full Retry/Finish scans
        elif status == "cooldown" and sent_at is not None and captured > sent_at:
            hits = hits + 1 if last_hit is not None and 0 < captured - last_hit <= 1.0 else 1
            last_hit = captured
            if hits >= 2:
                log(f"Attack Blood: Meteoric Rain cooldown CONFIRMED on two fresh HUD frames; Shift permitted ({(captured-sent_at)*1000:.0f}ms after input)")
                return
            # Even when the first ACK arrives after the initial burst, take
            # its second fresh sample immediately, still with passive guards.
            continue
        else:
            hits, last_hit = 0, None
        if not burst or status is None:
            tick(defer_raid_skip=True)


def attack_titan_blood_routine():
    """Blood Awakening raid openings share the verified Shift and Heatwave loop."""
    fam = settings["family"]
    t = lambda k: tv(fam, k)
    female = fam == "Female Raid"
    label = FAMILY_LABELS[fam]
    # Preserve recent Skip sightings across reconnect / normal start handoff.
    _raid.update(step=-1, title=label, detail="Blood Awakening opening")
    log(f"{label}: starting Blood Awakening opening")
    try:
        if female:
            turn=int(tv('Female Raid','opening_right_turn'))
            if turn and not _background_unfocused():
                _macro_mouse_rel(turn,0)
                time.sleep(.03)
                log(f'Female Raid opening right turn: {turn} units')
            if female_buff_enabled():
                raid_phase(0, "Buff before Shift", "Black Flare -> Founder's Order")
                female_buff_before_shift()
            else:
                raid_phase(0, "Black Flare", "Immediate Shift; no opening dash or delay")
                log("Female Raid: immediate Skill 5 Shift on fresh Black Flare HUD")
        else:
            attack_blood_opening()
        raid_phase(2, "Colossal Shift", "Skill 5 until Colossal HUD confirms form")
        detector = ColossalHUD(_raid_templates, t("heatwave_threshold"))
        first_frame = (blood_shift_until_confirmed(detector, _female_buff_hud)
                       if female and female_buff_enabled() else blood_shift_until_confirmed(detector))
        raid_phase(3, "Colossal Titan", "Heatwave > Skill 3 > Seismic Shock" if female else "Heatwave > Seismic Shock > Skill 3")
        blood_colossal_priority(detector, first_frame)
    except AttackTitanChestFound as chest:
        if female:
            return female_chests()
        attack_titan_chests()


def run_mission():
    if settings["family"] in LOCKED_BLOOD_FAMILIES:
        log("Locked Until Update: refusing obsolete Blood Awakening routine")
        raise SystemExit
    state.pop('reward_terminal_mission',None)
    state["grid_mission"] = state.get("grid_mission", 0) + 1
    state["manual_start"] = False   # a mission is running now: forget any leftover F8 press
    state["mission_t0"] = time.time()   # for the stuck-mission rescue (failsafe time)
    state["fs2_started"] = time.monotonic()
    state["fs2_timeout"] = (RAID_FAILSAFE_MAX_TIME if settings["family"] in COLOSSAL_RAIDS else mission_timeout())
    state["rescued"] = False
    state.update(raid_chest_active=False, raid_terminal_wait=False, raid_recovery_next=0.0)
    _raid["seq_done_t"] = None
    state.pop("macro_loot", None)   # what trackloot() / addwin() / addlose() of a custom macro
    state.pop("macro_result", None)  # counted in this run (so the retry handling skips it)
    counters()[0]["missions"] += 1  # a mission - or a raid (Female Raid / custom type: raid)
    push_stats()
    ev.put(("mission_started",))
    set_status("running")

    # read once per mission: the movement is the same for every config,
    # the family (abilities) decides what happens from ability 3 on
    fam = settings["family"]

    if fam != "Female Raid" and not custom_recording_meta() and tv("Movement", "fix_shift_lock"):
        show("Fixing shift lock", "ctrl once")
        log("Fix shift lock: ctrl pressed once")
        fix_shift_lock(lambda: tick(scan_retry=False))

    if fam in FAMILIES:
        command_override = load_builtin_commands(fam)
        if command_override is not None:
            run_builtin_commands(fam, command_override)
            return

    if fam == "Female Raid":
        return raid_routine()
    if fam in ATTACK_FAMILIES:
        log(f"Dispatch: {FAMILY_LABELS[fam]} selected - starting Raid routine")
        if fam == ATTACK_FRITZ_KEY:
            attack_titan_raid_routine()
        else:
            attack_titan_blood_routine()
        return

    if is_custom(fam):
        custom_routine()        # your own .tbmacro macro; never returns: ends with RetryFound / stop

    if tv("Movement", "look_up"):
        show("Looking up", "ctrl, mouse up, ctrl")
        log(f"Looking up ({tv('Movement', 'look_up_time'):g}s: ctrl, mouse up {tv('Movement', 'look_up_pixels')}px, ctrl)")
        look_up(lambda: tick(scan_retry=False), tv("Movement", "look_up_time"),
                tv("Movement", "look_up_pixels"))

    set_step(0)
    if tv(fam, "skip_ability2"):
        show("Ability 2", "Skipped (Skip ability 2 is on)")
        log("Ability 2 skipped")
    else:
        show("Ability 2", "Only ability 2 for now - no dashing yet")
        log("Ability 2")
        tap(KEY_ABILITY_1ST)
        wait(tv("Movement", "after_ability2"))  # nothing else happens until the dash sequence

    universal = fam == "Universal"   # ability 3, wait, look down, ability 4, shift
    outskirts = fam == OUTSKIRTS_FRITZ_KEY
    blood = fam == "Blood Awakening"

    set_step(1)
    dash_time = tv("Movement", "dash_time")
    log(f"Movement: spamming dash for {dash_time:g}s")
    spam_recorded_dash(KEY_DASH, dash_time)

    if not blood:
        set_step(2)
        show("Strafe", f"Double-tap {KEY_STRAFE.upper()}")
        double_tap(KEY_STRAFE)
        wait(tv(fam, "after_strafe"), scan=False)

    if blood:
        log("Blood Awakening: dash complete; going directly to Skill 5 Shift")
    else:
        set_step(3)
        show("Ability 3")
        log("Ability 3")
        tap(KEY_ABILITY_2ND)  # no pause: buying time starts right away

        if universal:
            # Universal: ability 3 -> look down at once (ctrl, drag mouse down, ctrl) -> ability 4
            set_step(4)
            show("Looking down", "ctrl, mouse down, ctrl")
            log("Universal: looking down (ctrl, mouse down, ctrl)")
            look_down(lambda: tick(scan_retry=False),
                      tv("Universal", "look_time"), tv("Universal", "look_pixels"),
                      settle=0)      # ability 4 right when the look down ends, no delay
            set_step(5)
            u4_time = tv("Universal", "ability4_time")
            show("Ability 4", f"Spamming ability 4 for {u4_time:g}s")
            log(f"Ability 4 spam for {u4_time:g}s")
            spam_key_for(KEY_ABILITY_3RD, u4_time,
                         tv("Universal", "ability4_interval"), "ability 4")
            wait(tv("Universal", "after_ability"))
        elif outskirts:
            # Keep Universal's Skill 3 animation wait (Ctrl -> look down -> Ctrl),
            # THEN Skill 1, a separate 1s wait, and Skill 4. Everything afterward is Universal.
            set_step(4)
            show("Looking down", "Universal camera-down animation wait")
            log("Outskirts Fritz: waiting for Skill 3 animation via Universal camera-down movement")
            look_down(lambda: tick(scan_retry=False),
                      tv(OUTSKIRTS_FRITZ_KEY, "look_time"),
                      tv(OUTSKIRTS_FRITZ_KEY, "look_pixels"), settle=0)
            show("Skill 1", "Pressing Skill 1 after Skill 3 animation")
            extra_settle = float(tv(OUTSKIRTS_FRITZ_KEY, "skill3_settle"))
            log(f"Outskirts Fritz: extra {extra_settle:g}s for Skill 3 animation before Skill 1")
            wait(extra_settle, scan=True)
            log("Outskirts Fritz: animation settle ended -> Skill 1")
            tap(KEY_GRAB)
            wait(tv(OUTSKIRTS_FRITZ_KEY, "before_ability4"), scan=False)
            set_step(5)
            u4_time = tv(OUTSKIRTS_FRITZ_KEY, "ability4_time")
            show("Ability 4", f"Spamming ability 4 for {u4_time:g}s")
            log(f"Outskirts Fritz: ability 4 spam for {u4_time:g}s")
            spam_key_for(KEY_ABILITY_3RD, u4_time,
                         tv(OUTSKIRTS_FRITZ_KEY, "ability4_interval"), "ability 4")
            wait(tv(OUTSKIRTS_FRITZ_KEY, "after_ability"))
        else:
            set_step(4)
            show("Buying time", f"Strafing {KEY_STRAFE.upper()} until ability 4 is off cooldown")
            log(f"Buying time for {tv('Shiki', 'cooldown'):.0f}s (ability 4 cooldown)")
            icon_seen = buy_time_until_ability4_ready()

            set_step(5)
            if icon_seen:
                s4_time = tv("Shiki", "ability4_time")
                show("Ability 4", f"Icon seen - spamming ability 4 for {s4_time:g}s")
                log(f"Ability 4 spam for {s4_time:g}s (icon seen)")
                spam_key_for(KEY_ABILITY_3RD, s4_time,
                             tv("Shiki", "ability4_interval"), "ability 4")
            else:
                show("Ability 4")
                log("Ability 4")
                tap(KEY_ABILITY_3RD)
            wait(tv("Shiki", "after_ability"))

    shift_sequence(fam)


# --------------------------- macro thread -------------------------------
def _screen_scale():
    """real screen height / BASE_HEIGHT, worked out before the pictures are loaded (the user's own
    pictures have to be scaled to 1080p size when they are loaded)."""
    if FORCE_SCALE:
        return FORCE_SCALE
    area = adaptive_capture_area()
    if area:
        return area["height"] / BASE_HEIGHT
    try:
        with mss.mss() as tmp:
            return pick_monitor(tmp.monitors)["height"] / BASE_HEIGHT
    except Exception:  # noqa: BLE001
        return 1.0


def auto_detect_roblox_monitor():
    """Look at the monitor the Roblox window is on (MONITOR_INDEX is only the fallback), and say so
    in the log when the picture can not be read well: the images are matched at screen size, so
    Use Roblox Windowed Mode and preferably Adaptive Resolution for client capture."""
    global MONITOR_INDEX
    if not IS_WIN:
        return
    try:
        area = roblox_area()
        if area is None:
            log(f"Roblox window not found yet - watching monitor {MONITOR_INDEX}. "
                "Please use Windowed Screen, not Fullscreen.")
            return
        cx, cy = area["left"] + area["width"] // 2, area["top"] + area["height"] // 2
        with mss.mss() as sct:
            mons = list(sct.monitors)[1:]
        hit = compat.monitor_for_client(area, mons)
        if hit is None:
            return
        if hit != MONITOR_INDEX:
            MONITOR_INDEX = hit
            log(f"Roblox is on monitor {hit} - watching that one")
        mon = mons[hit - 1]
        if abs(area["height"] - mon["height"]) > 0.03 * mon["height"] \
                or abs(area["width"] - mon["width"]) > 0.03 * mon["width"]:
            log(f"Warning: the Roblox window is {area['width']}x{area['height']} but the screen "
                f"is {mon['width']}x{mon['height']}. Use Windowed Mode; "
                "enable Adaptive Resolution if recognition needs the client area.")
        else:
            log(f"Roblox fills the screen ({mon['width']}x{mon['height']}) - the pictures can be read")
    except Exception as e:  # noqa: BLE001
        log(f"Screen check skipped ({type(e).__name__}: {e})")

def _log_overrides():
    """Tell the user which of their own pictures from asset_override are in use."""
    folder = ensure_override_dir()
    mine = []
    for root, _dirs, files in os.walk(folder):
        for f in files:
            if f.lower().endswith((".png", ".jpg", ".jpeg", ".bmp")):
                mine.append(os.path.relpath(os.path.join(root, f), folder).replace("\\", "/"))
    if mine:
        log(f"asset_override: using your own picture(s) instead of the built-in ones: "
            f"{', '.join(sorted(mine))}")


def macro_main():
    global _sct, _monitor, _scale, _retry_template, _start_template, _attack_start_template, _grab_template
    global _shiki_ability4_icon, _disconnect_template, _adaptive_run_enabled, _capture_rect, _female_buff_hud
    global _background_run_enabled, _background_backend, _standard_guard, _raid_result_detector
    _standard_guard = None
    for key in ("raid_recorded_result", "raid_loot_recorded_run", "raid_reported_run"):
        state.pop(key, None)
    _raid_result_detector = None
    try:
        # In Development: cannot start even if an old configuration toggled the flag.
        _background_run_enabled = False
        _background_backend = None
        _adaptive_run_enabled = (bool(settings.get("adaptive_resolution", False))
                                 or _background_run_enabled) and IS_WIN
        _capture_rect = None
        if settings.get("auto_monitor", True):
            auto_detect_roblox_monitor()
        log(f"Resolution mode: {capture_mode_description()}" +
            (" (Beta: fallback to monitor if Roblox window is unavailable)"
             if _adaptive_run_enabled else ""))
        _scale = _screen_scale()     # the user's own pictures (asset_override) are scaled with it
        _log_overrides()
        if compat.compact_capture(_scale):
            log("Compact resolution detection active: normalized capture, native-resolution template fallback")
        _retry_template = load_quality_templates(TEMPLATE_FILE)
        load_alt_retry()
        _start_template = load_quality_templates(START_TEMPLATE_FILE)
        _attack_start_template = None
        _female_buff_hud = None
        if settings["family"] == "Female Raid" or custom_native_meta().get("native_profile")=="female":
            _female_buff_hud = BuffHUD({k:load_template('buff_'+k+'.png') for k in
                BUFF_TEMPLATE_NAMES})
            log('Female Raid: Black Flare HUD loaded for raid-start detection' +
                ('; Buff before Shift enabled (Black Flare / Founder\'s Order)' if female_buff_enabled() else ''))
        if settings["family"] in COLOSSAL_RAIDS or custom_native_meta().get("native_profile")=="attack":
            _attack_skip.update(next_scan=0.0, last_press=-100., last_seen=-100., streak=0, busy=False)
            _attack_start_template = load_quality_templates(ATTACK_BLOOD_START_FILE if settings["family"] == ATTACK_BLOOD_KEY else ATTACK_START_FILE)
            if settings["family"] != "Female Raid":
                log(f"{FAMILY_LABELS.get(settings['family'], 'Custom Macro')}: {ATTACK_BLOOD_START_FILE if settings['family'] == ATTACK_BLOOD_KEY else ATTACK_START_FILE} loaded for raid-start detection")
        try:
            _shiki_ability4_icon = load_quality_templates(SHIKI_ABILITY4_FILE)
        except FileNotFoundError:
            _shiki_ability4_icon = None
            log(f"Shiki: {SHIKI_ABILITY4_FILE} not found - buying time uses the {tv('Shiki', 'cooldown'):.0f}s timer")
        _raid_templates.clear()
        _supplemental_raid_controls.clear()
        for kind, filename in (("skip", RAID_SKIP_FILE), ("finish", RAID_FINISH_FILE),
                               ("heatwave", RAID_HEATWAVE_FILE), ("start", RAID_START_FILE),
                               ("attack_finish", ATTACK_FINISH_FILE),
                               ("female_open", "female_open.png"), ("chest_header", "chest_header.png"), ("skip_text", "raid_skip_text.png"),
                               ("slot3", "colossal_slot3.png"), ("seismic", "seismic_shock.png"),
                               ("form2", "colossal_form2.png"), ("form3", "colossal_form3.png"),
                               ("heat_ready", "colossal_heat_ready.png"),
                               ("seismic_local", "colossal_seismic_ready.png")):
            try:
                _raid_templates[kind] = load_quality_templates(filename)
            except FileNotFoundError:
                pass            # a missing picture is not logged
        _disconnect_template = None
        _reconnect_images.clear()
        state["rc_next"] = 0.0
        state["rc_request"] = False
        state["rescue_t0"] = None
        state.pop('recording_recovery_enabled',None)
        rec_meta=custom_recording_meta()
        if rec_meta:
            log(f"Selected TinyTask Custom Macro: {rec_meta.get('name') or custom_filename(settings['family'])}")
            _disconnect_template={'normal':image_rc.read_shared_template(image_reconnect_folder(),'reconnect')}
            state['recording_recovery_enabled']=recording_reconnect_allowed(rec_meta) and not reconnect_missing()
            log('Recording: '+('Manual one-shot; focus/Stop guards only, no native recovery' if rec_meta.get('recording_start')=='manual' else ('Image Reconnect enabled; restart only at declared origin' if state['recording_recovery_enabled'] else 'passive Disconnect guard; automatic rejoin disabled or incomplete')))
        elif settings["reconnect"]["enabled"] and reconnect_missing():
            log("Reconnect is switched on but not complete for this macro (still needed: "
                + ", ".join(reconnect_missing()) + ") - it stays of")
        elif settings["reconnect"]["enabled"]:
            try:
                if settings['reconnect'].get('method') == 'image':
                    _disconnect_template = {'normal': image_rc.read_shared_template(image_reconnect_folder(), 'reconnect')}
                    log("Image Reconnect is ON: verified states + always-on reconnect observer")
                else:
                    for kind, filename in RECONNECT_IMAGE_FILES.items():
                        _reconnect_images[kind] = load_quality_templates(filename)
                    _disconnect_template = load_quality_templates(RECONNECT_IMAGE_FILE)
                log(f"Reconnect is ON ({settings['reconnect'].get('method')}): rejoining game "
                    f"{ROBLOX_GAME_ID} on a disconnect, verified Level 2 Leave, or !reconnect")
            except FileNotFoundError:
                _reconnect_images.clear()
                log("Reconnect: one of its pictures could not be loaded - it stays of")
        _grab_template = None
        if GRAB_ENABLED:
            try:
                _grab_template = red_mask(load_template(GRAB_FILE))
            except FileNotFoundError:
                pass            # a missing picture is not logged
        _result_templates.clear()
        for kind, filename in RESULT_FILES.items():
            try:
                _result_templates[kind] = gold_mask(load_template(filename))
            except FileNotFoundError:
                pass            # a missing picture is not logged
        if raid_counting():
            raid_headings = {}
            for kind, filename in RAID_RESULT_FILES.items():
                try:raid_headings[kind] = load_template(filename)
                except FileNotFoundError:log(f"Raid result template missing: {filename}")
            _raid_result_detector = RaidResultDetector(raid_headings)
        _loot_templates.clear()
        _loot_extra_templates.clear()
        if LOOT_ENABLED:
            for quality, folder in (("normal", ""), ("low", LOW_FOLDER)):
                _loot_templates[quality] = {}
                _loot_extra_templates[quality] = {}
                for kind, filename in LOOT_FILES.items():
                    if kind in FEMALE_LOOT_KINDS and settings["family"] != "Female Raid":
                        continue
                    try:
                        _loot_templates[quality][kind] = load_template(
                            os.path.join(folder, filename))
                    except FileNotFoundError:
                        if quality == "normal" or any(
                                os.path.exists(asset_path(os.path.join(LOW_FOLDER, f)))
                                for f in LOOT_FILES.values()):
                            tag = "" if quality == "normal" else " (low quality)"
                            pass            # a missing picture is not logged
                    if quality == "low" and settings["family"] == "Female Raid" and kind in FEMALE_LOOT_KINDS and kind not in _loot_templates[quality]:
                        # Fall back to the verified normal artwork, not a fabricated low-quality template.
                        if kind in _loot_templates["normal"]:
                            _loot_templates[quality][kind] = _loot_templates["normal"][kind]
                    if kind == "vessel" and settings["family"] != "Female Raid":
                        continue
                    if (kind == "vessel" and quality == "low"
                            and kind not in _loot_templates[quality]):
                        try:
                            _loot_templates[quality][kind] = load_template("loot_scarlet_blossom.png")
                        except FileNotFoundError:
                            pass
                    for extra_name in EXTRA_LOOT_FILES.get(kind, ()):
                        try:
                            _loot_extra_templates[quality].setdefault(kind, []).append(
                                load_template(os.path.join(folder, extra_name)))
                        except FileNotFoundError:
                            # Female Serum result art is available only at normal
                            # quality until independently verified low-quality data.
                            if kind == "female_serum" and quality == "low":
                                try:
                                    _loot_extra_templates[quality].setdefault(kind, []).append(
                                        load_template(extra_name))
                                except FileNotFoundError:
                                    pass
                            # Other optional alternate icons remain unchanged.
        if LOOT_ENABLED and settings.get("fix_loot"):
            log("Fix loot tracking (Beta) is ON: loot icons are looked for at any size")
        if rec_meta:
            origin=rec_meta.get('recording_start','result')
            marker={'result':'RAID COMPLETED/FAILED with Retry (do not click Retry manually)',
                    'cutscene':'opening cutscene','hud':'selected native combat HUD','manual':'manual start (focus Roblox)'}[origin]
            log('Started TinyTask recording. Focus Roblox; waiting for '+marker+'.')
        else:
            log("Started. Click into Roblox; the routine starts when the mission begins.")
        warn_raid_config()

        # Initialise mss manually so _reinit_mss() can replace it while running.
        try:
            _sct = mss.mss()
            _monitor = pick_monitor(_sct.monitors)
            _scale = FORCE_SCALE if FORCE_SCALE else _monitor["height"] / BASE_HEIGHT
            if abs(_scale - 1.0) > 0.01:
                log(f"Capture reference: {capture_mode_description()}; scaling frames "
                    f"to 1080p size (x{1 / _scale:.2f}) to match template images")

            global _grid_review
            from grid114.session_rates import reward_family_allowed
            reader_family=custom_effective_family()
            if settings.get('reward_analytics',False) and reward_family_allowed(settings['family'],reader_family):
                try:
                    from grid114.reward_preview import RewardObserver, RewardReader
                    journal = session_history()
                    reward_session, reward_family = journal.session_id, journal.family
                    def persist_reward(mission, values):
                        journal.record_reward_estimate(reward_session, reward_family, mission, values, profile_family=reader_family)
                    _grid_review = RewardObserver(log, reader_factory=lambda:RewardReader(family=reader_family),
                                                  on_finish=persist_reward)
                except Exception as exc:
                    _grid_review = None
                    log('Reward Analytics unavailable: '+type(exc).__name__+'; gameplay unchanged')
            log("Reward Analytics: " + ("enabled" if _grid_review is not None else "disabled or unavailable; enable in Settings > Detection before Start"))
            if rec_meta and rec_meta.get('recording_start')=='manual':
                recording_wait_start(rec_meta)
                set_status('running');recording_runtime(rec_meta)
                state['recording_manual_finished']=True
                return
            start_retry_watchdog()
            start_reconnect_watchdog()
            need_start = True
            after_retry = False
            while True:
                try:
                    try:
                        if need_start:
                            # After Retry, monitor continuously; if Retry is still visible,
                            # recover the click instead of waiting forever on a result screen.
                            if not after_retry:
                                resume_visible_raid_chest()
                            wait_for_mission_start(scan_retry=True, after_retry=after_retry)
                            need_start = False
                            after_retry = False
                        run_mission()
                    except RetryFound as r:
                        state["retry_processing"] = True
                        mission_t0 = state["mission_t0"]
                        rec_meta = custom_recording_meta()
                        if rec_meta:
                            if mission_t0 is not None:
                                record_result_owned_by_recording(r, mission_t0)
                            state['mission_t0']=None
                            state['retry_processing']=False
                            log('Recording: raid cycle closed; waiting for declared start to replay event 1')
                            need_start=True;after_retry=False
                            continue
                        if mission_t0 is not None and _grid_review is not None:
                            state['reward_terminal_mission'] = state.get('grid_mission',0)
                        state["mission_t0"] = None     # the mission is over (no rescue needed)
                        mission_len = time.time() - mission_t0 if mission_t0 else None
                        was_rescued, state["rescued"] = state["rescued"], False
                        cx, cy, score, tw, th = r.match
                        # cx, cy are 1080p-picture positions: back to real screen pixels
                        abs_x, abs_y = frame_to_screen(cx, cy)
                        ev.put(("mission_ended",))
                        set_status("retrying")
                        raid_mode = settings["family"] == "Female Raid" or settings["family"] in ATTACK_FAMILIES
                        retry_title = "Clicking retry" if raid_mode else "Retry found"
                        set_step(5 if raid_mode else -1)
                        log(f"Retry found ({r.quality} quality, score {score:.2f})")
                        if was_rescued:
                            log("Stuck mission is over - player eliminated")
                            notify_rescue_async(True, counters()[0]["missions"],
                                                time.time() - mission_t0 if mission_t0 else None)
                        low = r.quality == "low"
                        q = r.quality
                        loot_found, result = {}, None
                        # a custom macro that called trackloot() / addwin() / addlose() has counted that
                        # itself: it is not counted a second time here
                        tracked = state.pop("macro_loot", None)
                        macro_result = state.pop("macro_result", None)
                        is_raid_result = raid_counting()
                        if is_raid_result:
                            macro_result = None  # never substitute script declaration for visual evidence
                        macro_result_tuple = (macro_result, None) if macro_result else None
                        loot_on = bool(_loot_templates.get(q)) and tracked is None   # icons of THIS quality
                        # fast mode: click first, read result + loot afterwards from the screenshot
                        # taken when the button was found
                        fast = bool(tv(settings["family"], "fast_mode")) and r.screen is not None
                        # normal quality: result + loot are read before the click.
                        # low quality: only the result now, the loot after the click (see below)
                        if not fast and (is_raid_result or _result_templates or (loot_on and not low)):
                            show(retry_title, "Checking the result and loot..."
                                 if not low else "Checking the result...")
                            loot_found, result = scan_end_screen(
                                q, want_loot=loot_on and not low, want_result=True,
                                retry_anchor=cx)
                            if _result_templates and not is_raid_result:
                                record_result(result, counted=bool(macro_result))
                            if loot_on and not low:
                                record_retry_loot(loot_found)
                        show(retry_title, "Verifying Retry before click...")
                        reward_context = reward_capture_context()
                        fresh = grab_screen()
                        verified = find_retry(fresh)
                        if (not verified or not _retry_inside_panel(verified[0], fresh)
                                or abs(verified[0][0] - cx) > 18
                                or abs(verified[0][1] - cy) > 18):
                            log("Retry button changed/disappeared: click cancelled")
                            finish_reward_capture()
                            # Normal mode already recorded the result. Report it without
                            # attaching an unverified image if Retry vanished.
                            if is_raid_result and result and result[0] in ("completed", "failed"):
                                result = record_result(result)
                            if not low and not fast and (not is_raid_result or (result and result[0] in ("completed", "failed"))):
                                notify_mission_async(result or macro_result_tuple, loot_found or tracked or {}, mission_len)
                            state["retry_processing"] = False
                            need_start = True
                            after_retry = True
                            continue
                        if is_raid_result and not fast:
                            # Final verified pre-click frame can resolve an earlier abstention.
                            fresh_result = _raid_result_detector.classify(fresh) if _raid_result_detector else None
                            if result and (result[0] == "unknown" or (fresh_result and result[0] != fresh_result[0])):
                                result = None
                            else:
                                result = result or fresh_result
                            result = record_result(result)
                        cx, cy, score, tw, th = verified[0]
                        abs_x, abs_y = frame_to_screen(cx, cy)
                        submit_reward_capture(reward_context, fresh)
                        if not low:
                            finish_reward_capture(fresh)
                        log(f"Clicking verified Retry (score {score:.3f})")
                        click_at(abs_x, abs_y, int(tw * _scale), int(th * _scale))
                        clicked_at = time.time()
                        state["retry_guard_until"] = time.monotonic() + AFTER_CLICK_DELAY + RETRY_GUARD_EXTRA
                        counters()[0]["retries"] += 1
                        push_stats()
                        if not low and not fast:
                            notify_mission_async(result or macro_result_tuple, loot_found or tracked or {}, mission_len, shot=fresh)
                        if fast:
                            if is_raid_result or _result_templates or (loot_on and not low):
                                show("Retry clicked", "Fast mode: reading the result and loot")
                                loot_found, result = scan_end_screen(
                                    q, want_loot=loot_on and not low, want_result=True,
                                    frame=fresh if is_raid_result else r.screen, retry_anchor=cx)
                                if is_raid_result:
                                    result = record_result(result)
                                elif _result_templates:
                                    record_result(result, counted=bool(macro_result))
                                if loot_on and not low:
                                    record_retry_loot(loot_found)
                            if not low:
                                notify_mission_async(result or macro_result_tuple, loot_found or tracked or {}, mission_len, shot=fresh)
                        if low:
                            if loot_on:
                                show("Checking loot", f"Low quality: looking for the loot for "
                                                      f"{LOW_LOOT_SCAN_TIME:g}s after the click")
                                log(f"Low quality: checking the loot for {LOW_LOOT_SCAN_TIME:g}s "
                                    "after the retry click")
                                loot_found, _ = scan_end_screen(
                                    q, want_loot=True, want_result=False,
                                    scan_time=LOW_LOOT_SCAN_TIME, retry_anchor=cx)
                                record_retry_loot(loot_found)
                            finish_reward_capture(fresh)  # seal before the Discord worker starts waiting
                            notify_mission_async(result or macro_result_tuple, loot_found or tracked or {}, mission_len, shot=fresh)
                        # the loot scan above counts as part of the hands-off time
                        left = max(0.0, AFTER_CLICK_DELAY - (time.time() - clicked_at))
                        if settings["family"] in ("Female Raid", ATTACK_BLOOD_KEY):
                            log("Continuous raid scan: waiting for next raid HUD / Skip")
                        else:
                            log(f"Hands off for {left:.0f}s more, then waiting for the next mission")
                            hands_off_wait(left)
                            wait_for_icon_gone()
                        after_retry = True
                        need_start = True
                        state["retry_processing"] = False
                except Disconnected as dc:
                    rec_meta=custom_recording_meta()
                    if rec_meta:
                        recording_recover(rec_meta,dc.reason)
                        need_start=True;after_retry=False
                        continue
                    state.pop('reward_terminal_mission',None)
                    if isinstance(dc, ExtraFailsafe):
                        recovered = extra_failsafe_recover()
                        if not recovered:
                            raise SystemExit
                    else:
                        recovered = reconnect_rejoin(dc.reason)
                    if str(dc.reason).startswith("chest recovery:") and recovered is False:
                        log("Chest Recovery: rejoin failed; stopping instead of waiting on a stale screen")
                        raise SystemExit
                    need_start = True
                    after_retry = False
        finally:
            stop_retry_watchdog()
            state.pop('reward_terminal_mission',None)
            review, _grid_review = _grid_review, None
            if review is not None:
                review.close()
            stop_reconnect_watchdog()
            # Clean up the mss instance (whether we're stopping or _reinit_mss() replaced it):
            # close whatever is current now.
            with _sct_lock:
                try:
                    if _sct is not None:
                        _sct.close()
                except Exception:  # noqa: BLE001
                    pass
    except SystemExit:
        log("Stopped")
    except Exception as e:  # noqa: BLE001 - show any error in the window
        log(f"Error: {type(e).__name__}: {e}")
        try:session_history().record('error',reason=type(e).__name__)
        except OSError:pass
        capture_error_snapshot('macro_exception')
        if settings["webhook"]["notify_error"]:
            notify_async(f"thebums stopped because of an error: {type(e).__name__}: {e}")
    finally:
        state["mission_t0"] = None
        try:session_history().end('recording_completed' if state.pop('recording_manual_finished',False) else ('user_stopped' if state.get('user_stopped') else 'unexpected_end'))
        except OSError:pass
        release_all_keys()
        if _background_backend is not None:
            _background_backend.close()
        _background_run_enabled = False
        _background_backend = None
        state.pop('_custom_session_snapshot',None)
        state.pop('recording_cycle_departed',None)
        state.pop('recording_recovery_pending',None)
        state.pop('recording_recovery_deadline',None)
        state.pop('recording_recovery_enabled',None)
        ev.put(("done",))


# ------------------------------- window ---------------------------------
def fmt_time(sec):
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


GITHUB_URL = "https://github.com/HuyHG245/TheBums_macro"
DISCORD_URL = ""     # Settings footer > Discord (invite link)
# 64x64 alpha mask of the GitHub mark; it is tinted + resized at runtime (any theme colour, any DPI)
GITHUB_MASK_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAAAAACPAi4CAAADt0lEQVR42pVXW2yMQRT+dnbpUvRCU3Vp1a0Xl7RItEE9IAgSkVQkLiVUCNEiooQEaUKppCX60gfx5E5F4vZC0jTufRGqoi5NpFRbLVva0j0edv+d88/+u//seZoz53zfP//MnMs4EEJScrPTUhNj3OjpbP3QWP+kGRGIyDvTRIq8r5zn0IQPL/lIlvKhZLgOvNxDIcVzMt4G7ir+QWGlY5czHH7Kc7KVpxmh8Vt+k4Z0bwq1/CrSlLOWvzHoNmnLLbcF/gFFIPeDGFy3KSKpUf+iiiKUSmX/KWLZwPGZgfNbNmPthZ+hML8vFWRndRu3Mo1tQOD+vAaAocUtVvAfh+MB4KahPxYA4AKAnbMMqocA8KuiumRfFLoamr62ERCblJo5At7qQ20AgEcr/b45288Z8SPv/3aDKaMwjUdv8rq5xnBBwLndiKxTcpmr7MN1mvQ+7l+AJyKCKdL7ZxwggK3R0ppgT5Aoh0O3AAKikFmn2xNwl60OAHn8qF7ZE1zj/rkAzjDdu1xjBd0McBoAz79VOkm3iAHeAuOY2qWTdeFqZJDRYjYzXWjXIfjHAzFXzGDaRb3CcaVfjrNFulQ8z/QI2thZpYsUqTT0a9au13I4ToyUyjfd2tkihyNFjFT6dAmYY4yIkspAXQLmOEiw+VhdAuZIolcqSboEo+WwR3SypiRKk2CyHHYKtvWuLM0OZDw7EPGZWRbqESxg2fKTaGCW1XoE+WzcgDU8P8zTwSf3EU+iKZygVqcRO88Ro4D3XN9pj1/iZf5vAFRygt5FdvipHdy/HMB8c/3MD4+f02pyzwEgzG2ltzpMXosu/WtyfusAgANERNR45FitPzOWTbSGjzr4VSnYe1hpuyWAxcb6XpatTBUm8NilR+v+qQW/y58LThIR0b1kIKNdWutYZDhuWDYcpcbd9m3slxRgRcDYN5kvIMGqA/4eCOtd/ibWxW7JZfP/l1sQbAtYnU99M7sB9x2/db2ZIC8YX8d2Kd1X7zqGAc6iZiLyXFWyS2xw62/6x42+ySIAcEyamTEg6Ax7VQJlib4a3RK6wehW8BWK3VlDRETPQuZF5SVwI6hhd9/zdV6HJgAABquB/ceEv2uRPt1GB/m9/kX9F+9gxdzD8dct06+zgvtEh9nEilDvpg2s4RuiljP55CkIk/DrAm7DFFMgjp+khX2zbmvz+6l1zh+K7TucdnWvtIuIiNS00k9E9OtEnEbWjdn7jqhZ/dAboqb9cZq1z5G7eYw6l7R5vu7jOzL5D54ffEhC1T+eAAAAAElFTkSuQmCC"
)


DISCORD_MASK_B64 = (     # 64x64 alpha mask of the Discord mark (same use as the GitHub one)
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAAAAACPAi4CAAADKUlEQVRYCaXBf2iUdRzA8ffnca5Mc3rZEVuxCik2c3Yz7YcQ5sjZls2MsCEUShmSsfAH6JwLF2tROiSJ3NZqMBhLZH/UUqozzITM0igXcYxWWxbr0DvB9sNt19PdPc+z+z43Cu/5vl6CJkGToEnQJGgSNAmaBE3CFLPK1pTMrGrFrbTDONnVfYl0gpv/yTUrsoGxB75HldszFxg/c6T7FxOVoCgsf2qJgeX33WdGcWQtqluA7XzXJ9+SIjiMzS8VcG0GmhtHsAmOt1/m2n20NoZFsK08ZpCBF5uxCJbrfryLTFwqDJMkWPbUkZm2DSQJSQXnricz/5QGSRCSgiVkKlQ0RpyQUNlB5mrqiRPifD/7ydxIIAQIcU2b8CL4KCDAg19Nw5PKThDI/roYb/4oiiCw4028OrQZ4caBOXg1cXefsK4T76obhL21ePfhM8KBKtKEPg/fXnYLbpePhnKWF5PmWJlw+Glchra0x2BGdbWBonVHFOSxD/y4nL1P+PhxVFdXnSBpy0FSGrebJBSc8qH69U7hu8Wo6l7F1l2O43zxBJbn2lBFfULvfBSjuVFsy07heLYdW1bfbShMnxCZi+KLEhxZgzdhieWGcbQ8jypfciIGipZNTDpbjCXij+HY2YBqmeRdQPXeC0w6F8AS8cdw7Hod1Xq5/zSqE4/gmD7owxK7dRBH60ZU9bKuE9VoXgTbw1/i2NCGLeu3PFS9srcWl/oaLHJ0FY6fAuNYNrbiJj0LcBkrD5K0dT8pB6tMEhaenIObmKQZeeX9CZhVu81A0b71IhgVzfNIIyZT9AXDd6y8Gbcrn4VmL7+HKcREj5joERM9YqJHTPSIiR4ZnoEWuaFi10K8Gmg8ImBU1N6LF3+9dWgIIU5W715KSl/vEh9TDX0zc6kw6cK+lmFASJLSNxZh66ocmx4oLQnMJmW45/inp6+yswHbxdeaR0kQbMbaPUUkDBZGScr1zcvLzp/WP95/OdqP5fgKEsL73v0bizDJeKJmMbC+g/+W/0MO/Lm/aQiHoJCybQ+9s93kf6xuu9J0YIQUQZOgSdAkaBI0CZoETYImQdO/36PgccbCGAwAAAAASUVORK5CYII="
)


def tinted_icon(color_hex, px, mask_b64=None):
    """The GitHub mark (or the mask given) in one colour, px x px, as a tk.PhotoImage (None if it
    can't be made)."""
    try:
        raw = base64.b64decode(mask_b64 or GITHUB_MASK_B64)
        mask = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
        mask = cv2.resize(mask, (px, px), interpolation=cv2.INTER_AREA)
        r, g, b = (int(color_hex[i:i + 2], 16) for i in (1, 3, 5))
        img = np.zeros((px, px, 4), np.uint8)
        img[..., 0], img[..., 1], img[..., 2], img[..., 3] = b, g, r, mask
        ok, buf = cv2.imencode(".png", img)
        return tk.PhotoImage(data=base64.b64encode(buf.tobytes())) if ok else None
    except Exception:
        return None


def book_icon(color_hex, px):
    """An open book in one colour, px x px, as a tk.PhotoImage (None if it can't be made). Drawn
    here because the book emoji doesn't render in tkinter labels."""
    try:
        s = 8                                   # draw big, shrink = smooth edges
        n = px * s
        mask = np.zeros((n, n), np.uint8)
        u = n / 16.0
        def pt(x, y):
            return [int(x * u), int(y * u)]
        # two pages (slightly curved tops meeting at the spine) ...
        left = np.array([pt(1, 3.2), pt(7.5, 4.4), pt(7.5, 13.6), pt(1, 12.4)], np.int32)
        right = np.array([pt(15, 3.2), pt(8.5, 4.4), pt(8.5, 13.6), pt(15, 12.4)], np.int32)
        cv2.fillPoly(mask, [left, right], 255)
        # ... and a few text lines cut out of the pages
        for y in (6.6, 8.6, 10.6):
            cv2.line(mask, tuple(pt(2.6, y)), tuple(pt(6.2, y + 0.5)), 0, max(1, int(0.7 * u)))
            cv2.line(mask, tuple(pt(9.8, y + 0.5)), tuple(pt(13.4, y)), 0, max(1, int(0.7 * u)))
        mask = cv2.resize(mask, (px, px), interpolation=cv2.INTER_AREA)
        r, g, b = (int(color_hex[i:i + 2], 16) for i in (1, 3, 5))
        img = np.zeros((px, px, 4), np.uint8)
        img[..., 0], img[..., 1], img[..., 2], img[..., 3] = b, g, r, mask
        ok, buf = cv2.imencode(".png", img)
        return tk.PhotoImage(data=base64.b64encode(buf.tobytes())) if ok else None
    except Exception:
        return None


_icon_warned = set()


def emoji_icon(filename, px):
    """A Discord emoji PNG from the image folder, px x px, as a tk.PhotoImage (None if missing).
    The mini bar and the main window's loot counters both use this, so they show the same pictures."""
    try:
        img = cv2.imdecode(np.fromfile(asset_path(filename), np.uint8), cv2.IMREAD_UNCHANGED)
        img = cv2.resize(img, (px, px), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".png", img)
        return tk.PhotoImage(data=base64.b64encode(buf.tobytes())) if ok else None
    except Exception:
        if filename not in _icon_warned:        # tell once, so a missing picture is easy to find
            _icon_warned.add(filename)
            log(f"Icon not loaded: {filename} (looked in {asset_path(filename)})")
        return None


def rounded_rect(c, x1, y1, x2, y2, r, **kw):
    """Draw a rounded rectangle on a canvas (a plain rectangle when the corners are ~square)."""
    if r < 2.5:
        return c.create_rectangle(x1, y1, x2, y2, **kw)
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
           x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
           x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


class ActionTile(tk.Canvas):
    """
    Control tile: icon top-left, hotkey badge top-right, label bottom-left.

    States:  normal  -> clickable
             active  -> blue border + tinted background (the current mode)
             disabled-> dimmed, not clickable
    """
    # (fill, outline, outline_width, label_fg, badge_outline, badge_fg)
    LOOK = {
        "normal":   ("#1a1e29", "#2a3042", 1, "#e6e9f2", "#3a4156", "#9aa3b8"),
        "hover":    ("#212637", "#3a4156", 1, "#ffffff", "#4a5270", "#b4bcd0"),
        "active":   ("#16254a", "#3b6fe0", 2, "#ffffff", "#3b5cb0", "#9db8ff"),
        "disabled": ("#13161e", "#1b202c", 1, "#4b5264", "#232837", "#4b5264"),
    }
    OFF_ICON = "#3c4254"

    def __init__(self, parent, label, key_text, icon, icon_color, on_click,
                 parent_bg, height=66):
        super().__init__(parent, width=120, height=height, bg=parent_bg,
                         highlightthickness=0, bd=0)
        self.th = height
        self.label_text = label
        self.key_text = key_text
        self.icon = icon
        self.icon_color = icon_color
        self.on_click = on_click
        self.enabled = True
        self.active = False
        self.hovering = False
        self.pressed = False
        self.bind("<Configure>", lambda _e: self.draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    # ----- drawing -----
    def draw(self):
        self.delete("all")
        w, h = max(self.winfo_width(), 60), self.th
        if not self.enabled:
            look = self.LOOK["disabled"]
        elif self.active:
            look = self.LOOK["active"]
        elif self.hovering:
            look = self.LOOK["hover"]
        else:
            look = self.LOOK["normal"]
        fill, outline, ow, label_fg, badge_line, badge_fg = look

        inset = ow / 2 + 0.5
        rounded_rect(self, inset, inset, w - inset, h - inset, App.R_TILE,
                     fill=fill, outline=outline, width=ow)

        self._draw_icon(24, 24, self.icon_color if self.enabled else self.OFF_ICON)

        # hotkey badge
        bx2, by1, bx2_h = w - 12, 12, 18
        bx1 = bx2 - max(30, 8 * len(self.key_text) + 14)
        rounded_rect(self, bx1, by1, bx2, by1 + bx2_h, min(5, App.R_TILE),
                     fill="", outline=badge_line, width=1)
        self.create_text((bx1 + bx2) / 2, by1 + bx2_h / 2, text=self.key_text,
                         fill=badge_fg, font=(App.FONT, 8, "bold"))

        self.create_text(16, h - 15, text=self.label_text, fill=label_fg,
                         anchor="w", font=(App.FONT, 10, "bold"))

    def _draw_icon(self, cx, cy, color):
        if self.icon == "play":
            self.create_polygon(cx - 5, cy - 8, cx - 5, cy + 8, cx + 8, cy,
                                fill=color, outline=color, width=2, joinstyle="round")
        elif self.icon == "pause":
            for dx in (-6, 2):
                rounded_rect(self, cx + dx, cy - 8, cx + dx + 5, cy + 8, 1.5,
                             fill=color, outline="")
        elif self.icon == "stop":
            rounded_rect(self, cx - 7, cy - 7, cx + 7, cy + 7, min(3, App.R_TILE),
                         fill=color, outline="")

    # ----- state -----
    def update_tile(self, label=None, enabled=None, active=None, key_text=None):
        if label is not None:
            self.label_text = label
        if key_text is not None:
            self.key_text = key_text
        if enabled is not None:
            self.enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
        if active is not None:
            self.active = active
        self.draw()

    # ----- mouse -----
    def _on_enter(self, _e):
        self.hovering = True
        self.draw()

    def _on_leave(self, _e):
        self.hovering = False
        self.pressed = False
        self.draw()

    def _on_press(self, _e):
        self.pressed = True

    def _on_release(self, e):
        was_pressed, self.pressed = self.pressed, False
        if (was_pressed and self.enabled and self.on_click
                and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.th):
            self.on_click()


class Pill(tk.Canvas):
    """Small rounded status badge with a coloured dot."""

    def __init__(self, parent, parent_bg, width=94, height=26):
        super().__init__(parent, width=width, height=height, bg=parent_bg,
                         highlightthickness=0, bd=0)
        self.pw, self.ph = width, height

    def update_pill(self, text, bg, fg):
        self.delete("all")
        rounded_rect(self, 1, 1, self.pw - 1, self.ph - 1,
                     self.ph // 2 if App.R_PILL is None else App.R_PILL,
                     fill=bg, outline="")
        r = 3.5
        self.create_oval(14 - r, self.ph / 2 - r, 14 + r, self.ph / 2 + r,
                         fill=fg, outline="")
        self.create_text(26, self.ph / 2, text=text, fill=fg, anchor="w",
                         font=(App.FONT, 9, "bold"))


class HoverHelp(tk.Canvas):
    """Round ? icon; a small English explanation appears when hovered or clicked."""
    def __init__(self, parent, message, parent_bg=None):
        super().__init__(parent, width=20, height=20, bg=parent_bg or App.CARD,
                         highlightthickness=0, bd=0, cursor="question_arrow")
        self.message = message
        self.tip = None
        self.job = None
        self.create_oval(2, 2, 18, 18, outline=App.SUB, width=1)
        self.create_text(10, 10, text="?", fill=App.SUB, font=(App.FONT, 9, "bold"))
        self.bind("<Enter>", self.schedule)
        self.bind("<Leave>", self.hide)
        self.bind("<Button-1>", self.show)
        self.bind("<Destroy>", self.hide)

    def schedule(self, _event=None):
        self.cancel_job()
        self.job = self.after(280, self.show)

    def cancel_job(self):
        if self.job is not None:
            try:
                self.after_cancel(self.job)
            except tk.TclError:
                pass
        self.job = None

    def show(self, _event=None):
        self.cancel_job()
        if self.tip is not None:
            return
        try:
            tip = tk.Toplevel(self)
            tip.withdraw()
            tip.overrideredirect(True)
            tip.attributes("-topmost", True)
            outer = tk.Frame(tip, bg=App.BORDER, padx=1, pady=1)
            outer.pack()
            tk.Label(outer, text=self.message, font=(App.FONT, 9), bg=App.CARD,
                     fg=App.TEXT, justify="left", anchor="w", wraplength=315,
                     padx=12, pady=10).pack()
            tip.update_idletasks()
            x = self.winfo_rootx() - 210
            y = self.winfo_rooty() + 25
            x = max(0, min(x, self.winfo_screenwidth() - tip.winfo_reqwidth()))
            y = max(0, min(y, self.winfo_screenheight() - tip.winfo_reqheight()))
            tip.geometry(f"+{x}+{y}")
            tip.deiconify()
            self.tip = tip
        except tk.TclError:
            pass

    def hide(self, _event=None):
        self.cancel_job()
        tip, self.tip = self.tip, None
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass


class ToggleSwitch(tk.Canvas):
    """Modern on/off switch bound to a BooleanVar (replaces the old tick boxes)."""
    ON, OFF, KNOB = "#3b82f6", "#272e40", "#ffffff"

    def __init__(self, parent, variable, command=None, parent_bg=None, disabled=False):
        super().__init__(parent, width=38, height=22, bg=parent_bg or App.CARD,
                         highlightthickness=0, bd=0,
                         cursor="arrow" if disabled else "hand2")
        self.disabled = disabled
        self.var = variable
        self.command = command
        self.var.trace_add("write", lambda *_: self.draw())
        self.bind("<Button-1>", self.flip)
        self.draw()

    def flip(self, _e=None):
        if self.disabled:
            return
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def draw(self):
        try:
            self.delete("all")
            on = bool(self.var.get())
            fill = "#343b49" if self.disabled else (self.ON if on else self.OFF)
            knob = "#6b7280" if self.disabled else self.KNOB
            rounded_rect(self, 1, 1, 37, 21, App.R_SWITCH, fill=fill, outline="")
            x = 28 if on else 10
            rounded_rect(self, x - 7, 11 - 7, x + 7, 11 + 7, max(0, App.R_SWITCH - 3),
                         fill=knob, outline="")
        except tk.TclError:
            pass    # the window was closed


class OpacitySlider(tk.Canvas):
    """Small slider for the window opacity (30-100 %). Click or drag; the wheel moves it too."""
    W, H, PAD, STEP = 66, 22, 8, 5

    def __init__(self, parent, value, command, parent_bg=None):
        super().__init__(parent, width=self.W, height=self.H, bg=parent_bg or App.BG,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.value = clamp_opacity(value)
        self.command = command
        self.bind("<Button-1>", self.on_drag)
        self.bind("<B1-Motion>", self.on_drag)
        self.bind("<MouseWheel>", self.on_wheel)
        self.draw()

    def on_drag(self, e):
        span = self.W - 2 * self.PAD
        frac = min(1.0, max(0.0, (e.x - self.PAD) / span))
        raw = MIN_OPACITY + frac * (100 - MIN_OPACITY)
        self.set(self.STEP * round(raw / self.STEP))

    def on_wheel(self, e):
        self.set(self.value + (self.STEP if e.delta > 0 else -self.STEP))

    def set(self, value):
        value = clamp_opacity(value)
        if value == self.value:
            return
        self.value = value
        self.draw()
        self.command(value)

    def draw(self):
        try:
            self.delete("all")
            mid = self.H / 2
            frac = (self.value - MIN_OPACITY) / (100 - MIN_OPACITY)
            x = self.PAD + frac * (self.W - 2 * self.PAD)
            rounded_rect(self, self.PAD, mid - 2, self.W - self.PAD, mid + 2, 2,
                         fill=ToggleSwitch.OFF, outline="")
            rounded_rect(self, self.PAD, mid - 2, x, mid + 2, 2, fill=ToggleSwitch.ON, outline="")
            self.create_oval(x - 6, mid - 6, x + 6, mid + 6, fill=ToggleSwitch.KNOB, outline="")
        except tk.TclError:
            pass

def switch_row(parent, text, var, command, bg, fg, sub_font=None, pady=4, disabled=False):
    """Label on the left, switch on the right. Clicking the label flips it too."""
    row = tk.Frame(parent, bg=bg)
    row.pack(fill="x", pady=pady)
    sw = ToggleSwitch(row, var, command, parent_bg=bg, disabled=disabled)
    sw.pack(side="right")
    lbl = tk.Label(row, text=text, font=sub_font or (App.FONT, 10), fg=fg, bg=bg, anchor="w",
                   cursor="arrow" if disabled else "hand2")
    lbl.pack(side="left", fill="x", expand=True)
    if not disabled:
        lbl.bind("<Button-1>", sw.flip)
    return row


class Stepper(tk.Canvas):
    """A row of small segments showing which mission step is running."""

    def __init__(self, parent, n_segments, parent_bg, colors):
        super().__init__(parent, height=6, bg=parent_bg, highlightthickness=0, bd=0)
        self.n_segments = n_segments
        self.current = -1
        self.seg_colors = colors  # (done, current, pending)
        self.bind("<Configure>", lambda _e: self.draw())

    def set_index(self, idx):
        self.current = idx
        self.draw()

    def set_count(self, n):
        self.n_segments = n
        self.draw()

    def draw(self):
        self.delete("all")
        width = max(int(self.winfo_width()), 20)
        gap = 5
        seg = (width - gap * (self.n_segments - 1)) / self.n_segments
        done, cur, pending = self.seg_colors
        for i in range(self.n_segments):
            x1 = i * (seg + gap)
            if self.current < 0 or i > self.current:
                col = pending
            elif i < self.current:
                col = done
            else:
                col = cur
            rounded_rect(self, x1, 0, x1 + seg, 6, App.R_SEG, fill=col, outline="")


def prepare_window(win):
    """First line of a window's __init__: invisible AND hidden while it is being built, so nothing
    of it can show (the default white window background, a half-built layout, the light title
    bar) before it is finished."""
    try:
        win.attributes("-alpha", 0.0)
    except tk.TclError:
        pass
    win.withdraw()


def _ease_out(t):
    return 1 - (1 - t) ** 3


def animations_on():
    """Settings > App > GUI animations (off by default)."""
    return bool(settings.get("animations"))


def mix_color(c1, c2, t):
    """Colour t (0..1) of the way from c1 to c2 (both '#rrggbb')."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def _win_pos(win):
    """(x, y) of the window's top-left corner as wm geometry reports it, or None."""
    m = re.search(r"([+-]-?\d+)([+-]-?\d+)$", win.geometry())
    if not m:
        return None
    return int(m.group(1).replace("+-", "-")), int(m.group(2).replace("+-", "-"))


def reveal_window(win, steps=9, delay=14, rise=14):
    """Show a window that is completely built. It is mapped while still fully transparent, Tk lays
    it out and paints it (all the <Configure> re-wrapping happens now, unseen), and only then it
    fades in - so it appears finished instead of flashing white / jumping into place.
    Sub windows also glide up `rise` pixels while they fade in (the main window only fades)."""
    try:
        win.attributes("-alpha", 0.0)
        win.deiconify()
        win.update()
    except tk.TclError:
        return
    anim = animations_on()
    if not anim:                         # animations off: the plain quick fade, no gliding
        steps, delay, rise = 6, 12, 0
    pos = _win_pos(win) if isinstance(win, tk.Toplevel) and rise else None

    def step(i=1):
        try:
            if not win.winfo_exists():
                return
            k = _ease_out(min(1.0, i / steps)) if anim else min(1.0, i / steps)
            win.attributes("-alpha", k * (clamp_opacity(settings.get("opacity", 100)) / 100.0))
            if pos:
                win.geometry(f"+{pos[0]}+{pos[1] + round(rise * (1 - k))}")
        except tk.TclError:
            return
        if i < steps:
            win.after(delay, step, i + 1)
    step()


def fade_close(win, steps=5, delay=12):
    """Fade a window out, then destroy it (use instead of win.destroy() for a close button)."""
    if getattr(win, "_closing", False):
        return
    win._closing = True
    if not animations_on():              # animations off: close right away
        try:
            win.destroy()
        except tk.TclError:
            pass
        return

    def step(i=1):
        try:
            if not win.winfo_exists():
                return
            win.attributes("-alpha", max(0.0, 1 - i / steps) * (clamp_opacity(settings.get("opacity", 100)) / 100.0))
        except tk.TclError:
            return
        if i < steps:
            win.after(delay, step, i + 1)
        else:
            try:
                win.destroy()
            except tk.TclError:
                pass
    step()


# ---- collapsing a window to its title bar ------------------------------------------------
COLLAPSED_H = 46          # height of the strip that stays visible when a window is collapsed


def _animate_height(win, h0, h1, done=None, steps=10, delay=14):
    """Smoothly change the window height (width and place stay) from h0 to h1."""
    try:
        w = win.winfo_width()
        if not animations_on():          # animations off: jump straight to the end size
            win.geometry(f"{w}x{max(1, h1)}")
            win.update_idletasks()
            if done:
                done()
            return
    except tk.TclError:
        return

    def step(i=1):
        try:
            if not win.winfo_exists():
                return
            k = _ease_out(min(1.0, i / steps))
            win.geometry(f"{w}x{max(1, round(h0 + (h1 - h0) * k))}")
        except tk.TclError:
            return
        if i < steps:
            win.after(delay, step, i + 1)
        elif done:
            done()
    step()


def toggle_collapse(win):
    """Minimize <-> restore: the window rolls up to a slim bar under its title bar (with the
    title in big text) and rolls back down to the size it had. Never raises: if anything goes
    wrong the window is simply left as it is."""
    try:
        if not win.winfo_exists():
            return
        st = win.__dict__.setdefault("_col", {"on": False, "busy": False})
        if st["busy"]:
            return
        st["busy"] = True
        if not st["on"]:
            st.update(h=win.winfo_height(), min=win.minsize(), max=win.maxsize(),
                      title=win.title())
            win.minsize(st["min"][0], 1)             # lift the minimum height while collapsed

            def collapsed():
                try:
                    name = st["title"].split(" - ", 1)[-1]
                    name = name[:1].upper() + name[1:]
                    bg = getattr(App, "CARD", "#11151e")
                    strip = tk.Frame(win, bg=bg, cursor="hand2")
                    strip.place(x=0, y=0, relwidth=1, relheight=1)
                    tk.Frame(strip, bg=getattr(App, "ACCENT", "#3b82f6"), width=4).pack(
                        side="left", fill="y")
                    lbl = tk.Label(strip, text=name, font=(App.FONT, 16, "bold"), fg=App.TEXT,
                                   bg=bg, anchor="w", cursor="hand2")
                    lbl.pack(side="left", padx=(14, 8), fill="y")
                    chev = tk.Label(strip, text="\u25be", font=(App.FONT, 16), fg=App.SUB,
                                    bg=bg, cursor="hand2")
                    chev.pack(side="right", padx=16, fill="y")
                    for wdg in (strip, lbl, chev):
                        wdg.bind("<Button-1>", lambda _e: toggle_collapse(win))
                    win.title(APP_NAME)                # the big text says which window it is
                    win.maxsize(st["max"][0], COLLAPSED_H)    # can't be dragged taller
                    st["strip"] = strip
                    st["on"] = True
                except Exception as e:  # noqa: BLE001
                    log(f"Error: collapse - {type(e).__name__}: {e}")
                finally:
                    st["busy"] = False
            _animate_height(win, st["h"], COLLAPSED_H, collapsed)
        else:
            try:
                st["strip"].destroy()
            except Exception:  # noqa: BLE001
                pass
            win.title(st["title"])
            win.maxsize(*st["max"])

            def expanded():
                try:
                    win.minsize(*st["min"])
                except Exception:  # noqa: BLE001
                    pass
                st["on"] = False
                st["busy"] = False
            _animate_height(win, win.winfo_height(), st["h"], expanded)
    except Exception as e:  # noqa: BLE001
        try:
            win.__dict__["_col"]["busy"] = False
        except Exception:  # noqa: BLE001
            pass
        log(f"Error: collapse - {type(e).__name__}: {e}")


def _unminimize(win):
    """The minimize button was pressed: bring the window straight back and collapse it."""
    try:
        if win.winfo_exists() and win.state() == "iconic":
            win.deiconify()
            toggle_collapse(win)
    except Exception:  # noqa: BLE001
        pass


if IS_WIN:
    from ctypes import wintypes
    _U32 = ctypes.WinDLL("user32")
    _U32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _U32.GetWindowLongW.restype = ctypes.c_long
    _U32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _U32.SetWindowLongW.restype = ctypes.c_long
    _U32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT]


def _enable_collapse(win):
    """Give a sub window a minimize button (Windows) - pressing it collapses / restores the
    window instead of sending it to the taskbar. No window-procedure hooks are used: the button
    is switched on with a style flag and the resulting minimize is turned into a collapse.
    macOS: Cmd+M does the same."""
    try:
        if IS_MAC:
            win.bind("<Command-m>", lambda _e: (toggle_collapse(win), "break")[1])
            return
        if not IS_WIN:
            return
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        if hwnd:
            style = _U32.GetWindowLongW(hwnd, -16)
            if not style & 0x20000:                   # WS_MINIMIZEBOX
                _U32.SetWindowLongW(hwnd, -16, style | 0x20000)
                _U32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x37)   # redraw the frame
        if not win.__dict__.get("_min_bound"):
            win.__dict__["_min_bound"] = True

            def on_unmap(e):
                try:
                    if e.widget is win and win.state() == "iconic":
                        win.after(0, _unminimize, win)
                except Exception:  # noqa: BLE001
                    pass
            win.bind("<Unmap>", on_unmap, add="+")
    except Exception:  # noqa: BLE001  (no minimize button - everything else still works)
        pass


def style_title_bar(root, bg_hex):
    """Dark title bar on Windows 10/11 (silently skipped if unsupported / on macOS)."""
    if not IS_WIN:
        if isinstance(root, tk.Toplevel):
            _enable_collapse(root)
        return
    try:
        root.update()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / old id)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), ctypes.sizeof(on))
        r, g, b = (int(bg_hex[i:i + 2], 16) for i in (1, 3, 5))
        color = ctypes.c_int(b << 16 | g << 8 | r)  # COLORREF 0x00BBGGRR
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), ctypes.sizeof(color))   # caption
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(color), ctypes.sizeof(color))   # border (Win 11)
        txt = App.TEXT
        tr, tg, tb = (int(txt[i:i + 2], 16) for i in (1, 3, 5))
        tcolor = ctypes.c_int(tb << 16 | tg << 8 | tr)
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(tcolor), ctypes.sizeof(tcolor))  # caption text
    except Exception:
        pass
    if isinstance(root, tk.Toplevel):
        _enable_collapse(root)      # minimize button = collapse to the title bar


# ------------------------------- updater --------------------------------
_update = {'busy':False,'staged':None,'release':None,'install_launched':False,
           'prompted':False,'lockfile':None,'downloading':False,'cancel':None,
           'handoff_pending':False,'handoff_cancel':None}
_update_install_guard = threading.Lock()  # serializes Start/Stop with final safe-idle installation


def parse_version(text):
    """'v1.1.2' -> (1, 1, 2, 0) so versions can be compared."""
    nums = [int(n) for n in re.findall(r"\d+", str(text))][:4]
    return tuple(nums + [0] * (4 - len(nums)))


def update_repo_ok():
    return bool(re.fullmatch(r"[\w.-]+/[\w.-]+", UPDATE_REPO)) and "REPO_NAME" not in UPDATE_REPO


def _github_api(path):
    """Fetch current public repository information (never execute remote code)."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{UPDATE_REPO}/{path}",
        headers={"User-Agent": "thebums-macro-updater", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=UPDATE_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def local_build_revision():
    """An optional Git revision embedded at build time; local beta files may have no known SHA."""
    for folder in (app_dir(), getattr(sys, "_MEIPASS", app_dir())):
        try:
            revision = open(os.path.join(folder, "build_revision.txt"), encoding="utf-8").read().strip()
        except OSError:
            continue
        if re.fullmatch(r"[a-fA-F0-9]{40}", revision):
            return revision.lower()
    return None


def fetch_repo_updates():
    """Ask GitHub about both releases and default-branch commits.
    A repository without Releases is valid: the Commits API is still checked.
    """
    latest_release = None
    try:
        release = _github_api("releases/latest")
        asset=next((a for a in release.get('assets', [])
                    if a.get('name')=='TheBumsMacro.exe' and
                    isinstance(a.get('browser_download_url'),str)),None)
        exe=None
        if asset:
            uri=asset['browser_download_url']
            if uri.startswith('https://github.com/'+UPDATE_REPO+'/releases/download/'):
                exe={'url':uri,'size':asset.get('size'),
                     'digest':asset.get('digest') or ''}
        latest_release = {"tag": str(release.get("tag_name", "")),
                          "page": release.get("html_url") or GITHUB_URL + "/releases",
                          "title": release.get("name") or str(release.get("tag_name", "")),
                          "exe":exe}
    except urllib.error.HTTPError as exc:
        if exc.code != 404:  # 404 means this project has no published release, not a broken repository
            raise
    # Commit metadata is informational; a transient failure must not hide a valid release.
    try:
        commits = _github_api("commits?per_page=1")
    except (OSError, ValueError):
        if latest_release is None:
            raise
        commits = []
    latest_commit = None
    if commits:
        obj = commits[0]
        raw = obj.get("commit", {})
        latest_commit = {"sha": obj.get("sha", ""),
                         "message": str(raw.get("message", "")).split("\n")[0][:150],
                         "date": raw.get("committer", {}).get("date") or
                                 raw.get("author", {}).get("date") or "Unknown date",
                         "page": obj.get("html_url") or GITHUB_URL + "/commits"}
    return {"release": latest_release, "commit": latest_commit, "local_sha": local_build_revision()}


def _update_check_worker(manual):
    info, error = None, None
    try:
        info = fetch_repo_updates()
    except urllib.error.HTTPError as exc:
        error = f"GitHub API returned HTTP {exc.code}"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    ev.put(("update_result", manual, info, error))


def start_update_check(manual=False):
    if _update["busy"] or _update.get("staged"):
        return
    if not update_repo_ok():
        if manual:
            log("Error: update checker - set UPDATE_REPO (owner/repo) at the top of the script")
        return
    _update["busy"] = True
    if manual:
        log("Checking for updates...")
    try:
        threading.Thread(target=_update_check_worker, args=(manual,), daemon=True).start()
    except Exception as exc:
        _update['busy']=False
        log(f'Could not start update check: {type(exc).__name__}')


def can_install_update():
    """Allow pristine idle or an explicitly stopped, fully exited macro.

    session_active is a sticky per-process latch: once Start has been attempted,
    a dead worker is not enough to authorize an installation. Pause, reconnect,
    rescue and an in-flight mission are never safe idle.
    """
    if (running() or state.get('reconnecting') or state.get('paused')
            or state.get('rescuing') or state.get('mission_t0') is not None):
        return False
    return bool(state.get('user_stopped') or not state.get('session_active'))


def acquire_update_lock():
    """Process-wide update reservation in the EXE directory, shared across instances."""
    name=sys.executable+'.updating'
    with reservation_gate(sys.executable):
        if os.path.exists(name) and not recover_abandoned(sys.executable):
            log('Update reservation is active or cannot be safely recovered. Current EXE kept; use the official release if needed.')
            return False
        # A journal from an earlier transaction must not match a recycled PID.
        try:os.remove(sys.executable+'.update-journal.json')
        except FileNotFoundError:pass
        descriptor=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        try:
            with os.fdopen(descriptor,'wb') as f:
                f.write(str(os.getpid()).encode('ascii'))
                f.flush()
                os.fsync(f.fileno())
            write_journal(sys.executable,os.getpid(),'reserved')
        except Exception:
            try:os.remove(name)
            except OSError:pass
            raise
        _update['lockfile']=name
        return True


def owns_update_lock(name):
    if not name:return False
    try:
        with open(name,encoding='ascii') as f:
            return f.read().strip()==str(os.getpid())
    except (OSError,UnicodeError):
        return False


def release_update_lock():
    name=_update.get('lockfile')
    if name:
        try:
            if owns_update_lock(name):
                try:os.remove(name[:-len('.updating')]+'.update-journal.json')
                except FileNotFoundError:pass
                os.remove(name)
        except OSError:pass
        _update['lockfile']=None


def _install_update_worker(info):
    """ONLY download + verify. Actual installation is a later safe-idle-gated event."""
    exe=sys.executable
    new_path=exe+'.new'
    reuse=False
    try:
        if not IS_WIN or not getattr(sys,'frozen',False):
            raise RuntimeError('Auto-install requires the official Windows EXE build')
        validate_release(info, UPDATE_REPO)
        if update_history().blocked(info['tag'],info['digest']):
            raise RuntimeError('This failed release is blocked from automatic reinstallation')
        if os.path.isfile(new_path):
            try:
                verify_staged(new_path,info['digest'],info.get('size'),_update['cancel'])
                reuse=True
            except HandoffCancelled as exc:
                raise DownloadCancelled('Download cancelled') from exc
            except HandoffIntegrityError:
                # Old/incomplete bytes cannot be used for a different release.
                os.remove(new_path)
        require_space(exe, 0 if reuse else (info.get('size') or 500_000_000))
        if reuse:
            log('Update: retained staged EXE reverified against the current release')
        else:
            log(f"Downloading verified update {info['tag']}...")
            def progress(done,total,speed,eta):
                ev.put(('update_progress',done,total,speed,eta))
            download_verified(info,new_path,repo=UPDATE_REPO,cancel=_update['cancel'],
                              progress=progress,status=log,timeout=UPDATE_TIMEOUT)
        if _update['cancel'].is_set():
            raise DownloadCancelled('Download cancelled')
        update_history().record(info['tag'],'downloaded',info['digest'])
        _update['staged']=new_path
        _update['release']=info
        log('Update downloaded and verified. Install when idle; if a session is active or ended unexpectedly, press Stop (F7 by default) first.')
    except Exception as exc:
        cancelled=isinstance(exc,DownloadCancelled)
        log(f"Update download {'cancelled' if cancelled else 'failed'}: {type(exc).__name__}: {exc}")
        try:
            update_history().record(info.get('tag','unknown'),
                'download_cancelled' if cancelled else 'download_failed',info.get('digest',''),str(exc))
        finally:
            if not reuse or cancelled:
                try:os.remove(new_path)
                except OSError:pass
            release_update_lock()
        if not cancelled and info.get('manual'):
            ev.put(('update_download_failed',))
    finally:
        _update['busy']=False
        _update['downloading']=False
        ev.put(('update_download_done',))
        if _update.get('staged'):
            ev.put(('update_staged',))


def supports_exe_update():
    """Only one-file PyInstaller builds can be replaced by a single release EXE."""
    if not IS_WIN or not getattr(sys,'frozen',False):return False
    bundle=getattr(sys,'_MEIPASS',None)
    if not bundle:return False
    try:
        folder=os.path.normcase(os.path.realpath(os.path.dirname(sys.executable)))
        bundle=os.path.normcase(os.path.realpath(bundle))
        return os.path.commonpath([folder,bundle])!=folder
    except ValueError:  # extraction directory is on a different Windows volume
        return True


def install_update(info):
    if _update['busy'] or _update.get('staged'):return
    if not supports_exe_update():
        log('Auto Update requires the official one-file EXE. Download the complete release manually.')
        if info.get('manual'):ev.put(('update_download_failed',))
        return
    try:
        reserved=acquire_update_lock()
    except OSError as exc:
        log(f'Cannot prepare update in the EXE folder: {exc}')
        reserved=False
    if not reserved:
        log('Update reservation is unavailable; close other instances or use the official release')
        if info.get('manual'):ev.put(('update_download_failed',))
        return
    _update['busy']=True
    _update['downloading']=True
    _update['cancel']=threading.Event()
    try:
        threading.Thread(target=_install_update_worker,args=(info,),daemon=True,
                         name='UpdateDownloader').start()
    except Exception as exc:
        _update['busy']=False
        _update['downloading']=False
        release_update_lock()
        log(f'Could not start update download: {type(exc).__name__}: {exc}')
        if info.get('manual'):ev.put(('update_download_failed',))


def launch_staged_update():
    """Reserve installation before starting the non-GUI handoff worker."""
    with _update_install_guard:
        info=_update.get('release')
        staged=_update.get('staged')
        if (not info or not staged
                or not can_install_update() or not supports_exe_update()
                or _update.get('install_launched') or _update.get('handoff_pending')
                or _update.get('handoff_uncertain') or _update.get('downloading')):
            return False
        _update['install_launched']=True  # Start/hotkeys remain gated through authorization.
        _update['handoff_pending']=True
        cancel=threading.Event()
        _update['handoff_cancel']=cancel
    ev.put(('update_handoff_started',))
    try:
        threading.Thread(target=_handoff_worker,args=(dict(info),staged,cancel),
                         daemon=True,name='UpdateHandoff').start()
        return True
    except Exception as exc:
        with _update_install_guard:
            _update['install_launched']=False
            _update['handoff_pending']=False
            _update['handoff_cancel']=None
            _update['prompted']=True
        ev.put(('update_handoff_failed',str(exc),'',False,False))
        return False


def _handoff_worker(info, staged, cancel):
    process=None
    commit=None
    cleanup=()
    logfile=None
    try:
        logfile=os.path.join(data_dir(),'update_handoff_'+uuid.uuid4().hex+'.log')
        diagnostic(logfile,'Preparing verified staged update; checking local files')
        bundled_helper=os.path.join(getattr(sys,'_MEIPASS',app_dir()),'updater.ps1')
        if not os.path.isfile(bundled_helper):
            raise RuntimeError('Bundled installer is missing; download the official one-file EXE')
        if staged != sys.executable+'.new' or _update.get('lockfile') != sys.executable+'.updating':
            raise RuntimeError('Update reservation or staged path is invalid')
        with open(_update['lockfile'],encoding='ascii') as f:
            if f.read().strip()!=str(os.getpid()):
                raise RuntimeError('Update reservation belongs to another process')
        try:
            verify_staged(staged,info['digest'],info.get('size'),cancel)
        except (HandoffIntegrityError,FileNotFoundError):
            # Never advertise a damaged or missing file as a verified retry.
            try:os.remove(staged)
            except OSError:pass
            _update['staged']=None
            _update['release']=None
            release_update_lock()
            raise
        require_space(sys.executable)
        original_digest=digest_file(sys.executable)
        diagnostic(logfile,'Staged EXE SHA-256 and size verified again')

        def make_attempt():
            txn=uuid.uuid4().hex
            health=os.path.join(data_dir(),'update_health_'+txn+'.ok')
            ready=health+'.ready'
            commit=health+'.commit'
            helper=os.path.join(tempfile.gettempdir(),'thebums_updater_'+txn+'.ps1')
            try:
                shutil.copy2(bundled_helper,helper)
            except OSError:
                try:os.remove(helper)
                except OSError:pass
                raise
            argv=['-File',helper,'-CurrentExe',sys.executable,'-StagedExe',staged,
                  '-HealthFile',health,'-StatusFile',os.path.join(data_dir(),'update_status.json'),
                  '-ReleaseTag',info['tag'],'-Digest',info['digest'],'-ParentPid',str(os.getpid()),
                  '-ReadyFile',ready,'-CommitFile',commit]
            return argv,ready,commit,(ready,commit,helper)

        process,commit,cleanup=prepare_helper(make_attempt,logfile,cwd=app_dir(),cancel=cancel,status=log)
        with _update_install_guard:
            if cancel.is_set():
                raise HandoffCancelled('Update preparation cancelled')
            if not can_install_update():
                raise RuntimeError('Macro is no longer safely idle or explicitly stopped')
            # Persist evidence before authorization; a crash cannot hide a live helper.
            write_journal(sys.executable,os.getpid(),'authorized',helper=process.pid,
                          original=original_digest,target=info['digest'][7:].lower())
            authorize_install(process,commit)
        diagnostic(logfile,'Installation authorized; GUI close requested')
        log('Update: installer acknowledged; closing for replacement and restart')
        ev.put(('update_ready',))
    except Exception as exc:
        stopped=not isinstance(exc,HandoffUncertain)
        if process is not None:
            stopped=cancel_uncommitted(process,commit)
        with _update_install_guard:
            _update['install_launched']=False
            _update['prompted']=True  # Only explicit Ready may retry after failure.
            if not stopped:
                _update['handoff_uncertain']=True
        if stopped:
            for path in cleanup:
                try:os.remove(path)
                except OSError:pass
        error=f'Could not launch updater: {type(exc).__name__}: {exc}'
        if logfile:diagnostic(logfile,error)
        log(f'{error}. Log: {logfile}')
        ev.put(('update_handoff_failed',str(exc),logfile or '',not stopped,
                isinstance(exc,HandoffCancelled)))


def updater_runtime_health():
    """Non-invasive startup smoke: bundled core assets, OpenCV and updater availability.

    No Roblox, network, screen capture or optional AI dependency required.
    """
    folder=os.path.join(getattr(sys,'_MEIPASS',app_dir()),IMAGE_FOLDER)
    for name in ('retry_text.png','result_completed.png','mission_start.png',
                 'rc_reconnect.png','acoustic_shells.png','heatwave.png'):
        image=cv2.imdecode(np.fromfile(os.path.join(folder,name),dtype=np.uint8),cv2.IMREAD_GRAYSCALE)
        if image is None or image.size==0:
            raise RuntimeError('Bundled runtime image cannot be decoded: '+name)
    helper=os.path.join(getattr(sys,'_MEIPASS',app_dir()),'updater.ps1')
    if not os.path.isfile(helper) or os.path.getsize(helper)==0:
        raise RuntimeError('Bundled updater is missing')
    return True


def update_startup_check(root):
    """Report startup readiness and asynchronously consume completed update history.

    The updater may write its success status *after* the new Tk window opens,
    so reading only once at startup would silently miss successful installs.
    """
    status_file=os.path.join(data_dir(),'update_status.json')
    def consume_status(remaining=120):
        try:
            with open(status_file,encoding='utf-8-sig') as f:
                status=json.load(f)
            if status.get('status') in ('installed','rolled_back','failed'):
                update_history().record(status.get('tag','unknown'),status['status'],
                                        status.get('digest',''),status.get('details',''))
                log('Last update: '+status['status']+' - '+str(status.get('details','')))
                os.remove(status_file)
                return
        except (OSError,ValueError,KeyError):
            pass
        if remaining>0 and root.winfo_exists():
            root.after(2000,lambda:consume_status(remaining-1))
    consume_status()
    def healthy():
        if not root.winfo_exists():return
        try:
            # Legacy helpers expect update_health.ok. New helpers pass a per-transaction name.
            name=os.environ.get('THEBUMS_UPDATE_HEALTH','')
            if not re.fullmatch(r'update_health_[0-9a-f]{32}\.ok',name):
                name='update_health.ok'
            updater_runtime_health()
            # Exclusive marker publication is atomic; a failed check never reports Ready.
            marker=os.path.join(data_dir(),name)
            temp=marker+'.'+str(os.getpid())+'.tmp'
            try:
                with open(temp,'w',encoding='ascii') as f:
                    f.write('ready')
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temp,marker)
            finally:
                try:os.remove(temp)
                except OSError:pass
        except Exception as exc:
            log(f'Update startup health check failed: {type(exc).__name__}')
    root.after(3000,healthy)



# main window words: (not Female Raid, Female Raid)
UI_WORDS = {
    "missions": ("Missions", "Raids"),
    "mission_time": ("Mission time", "Raid time"),
    "scrolls": ("Scrolls", "Vessels"),
}


def ui_word(key):
    """The caption of a main window counter for the config that is picked now."""
    return UI_WORDS[key][raid_counting()]


def session_analytics_dataset(events):
    """Summarize the existing event journal; never change or migrate user history.

    Counts describe recorded events, not gameplay outcomes inferred from missing data.
    Incomplete/rotated session histories remain visible as partial sessions.
    """
    sessions = {}
    total = dict(completed=0, failed=0, unknown=0, reconnects=0, errors=0)
    kinds = {'mission_completed': 'completed', 'mission_failed': 'failed', 'mission_unknown': 'unknown',
             'reconnect_completed': 'reconnects', 'error': 'errors'}
    for event in events:
        kind = event.get('kind')
        if kind in kinds:
            total[kinds[kind]] += 1
        ident = event.get('session')
        if not ident:
            continue
        row = sessions.setdefault(ident, {'id': str(ident), 'family': '',
                                         'started': None, 'ended': None, 'status': None,
                                         'completed': 0, 'failed': 0, 'unknown': 0,
                                         'reconnects': 0, 'errors': 0})
        if event.get('family'):
            row['family'] = str(event['family'])
        if kind == 'session_started':
            row['started'] = event.get('time')
        elif kind == 'session_finished':
            row['ended'] = event.get('time')
            row['status'] = event.get('status')
        elif kind in kinds:
            row[kinds[kind]] += 1
    result = list(sessions.values())
    result.sort(key=lambda r: (r['started'] or r['ended'] or '', r['id']))
    return {'sessions': sum(1 for row in result if row['started']),
            'total': total, 'rows': result,
            'recorded_results': total['completed'] + total['failed']}


def analytics_local_time(value, date_only=False):
    if not value:
        return 'N/A'
    try:
        from datetime import datetime
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime('%d %b %Y' if date_only else '%d %b %Y, %H:%M')
    except (ValueError, TypeError, OverflowError):
        return 'Unknown'


def analytics_duration(start, end):
    if not start or not end:
        return 'In progress / unknown'
    try:
        from datetime import datetime
        left = datetime.fromisoformat(str(start).replace('Z', '+00:00'))
        right = datetime.fromisoformat(str(end).replace('Z', '+00:00'))
        secs = max(0, int((right - left).total_seconds()))
        hours, rest = divmod(secs, 3600)
        minutes, seconds = divmod(rest, 60)
        return f'{hours}h {minutes}m' if hours else f'{minutes}m {seconds}s'
    except (ValueError, TypeError, OverflowError):
        return 'Unknown'


def current_compatibility_report():
    """User support only; no input, capture, settings changes or identifying information."""
    area = None; dpi = None; awareness = None
    if IS_WIN:
        try:
            area = roblox_area()
            u = ctypes.windll.user32
            hwnd = u.FindWindowW(None, "Roblox")
            if hwnd:
                fn = u.GetDpiForWindow
                fn.argtypes = [ctypes.c_void_p]; fn.restype = ctypes.c_uint
                dpi = int(fn(hwnd)) or None
        except Exception:
            pass
        try:
            value = ctypes.c_int()
            if ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(value)) == 0:
                awareness = value.value
        except Exception:
            pass
    return compat.compatibility_report(area, list_monitors(), dpi, awareness)


def show_compatibility_report(root):
    try:
        info = current_compatibility_report()
        lines = [f"Roblox client: {info['client_size'] or 'Unavailable'}",
                 f"Monitors: {info['monitor_count']}",
                 f"Suggested monitor: {info['suggested_monitor'] or 'Unknown'}",
                 f"Display scaling: {round(info['window_dpi']/96*100)}%" if info['window_dpi'] else "Display scaling: Unknown",
                 "\n".join(screen_label(w) for w in info['warnings']) or 'Geometry checks passed. Gameplay recognition still needs a playtest.']
        messagebox.showinfo('Compatibility Check', '\n'.join(lines), parent=root)
    except Exception as exc:
        messagebox.showerror('Compatibility Check', type(exc).__name__, parent=root)


def run_user_diagnostics(root):
    checks=[]
    checks.append(('Roblox window', 'Found' if roblox_area() else 'Not found'))
    checks.append(('Screen capture','Not tested'))
    checks.append(('Background Mode', 'In Development (disabled); Standard Mode is available'))
    with _shared_scan_lock:
        published = _shared_scan_counts['published']
        reused = _shared_scan_counts['reused']
    checks.append(('Shared scan reuse', f'{reused} reused / {published} passive frames'))
    if running():
        checks.append(('Health Monitor', 'Passive stall alerts active; never sends recovery input'))
    else:
        checks.append(('Health Monitor', 'Ready (active during macro sessions)'))
    try:
        with mss.mss() as sct:
            area=pick_monitor(sct.monitors)
            shot=sct.grab(area)
            checks[1]=('Screen capture',f'OK ({shot.width}x{shot.height})')
    except Exception as exc:
        checks[1]=('Screen capture',f'Error: {type(exc).__name__}')
    for name in ('retry_text.png','result_completed.png','rc_reconnect.png',
                 'rc_slot_a.png','rc_start.png','mission_start.png'):
        checks.append((name,'Ready' if os.path.isfile(asset_path(name)) else 'Missing'))
    # Buttons absent from the current screen are NOT classified as detection errors.
    report={'time':time.strftime('%Y-%m-%d %H:%M:%S'),
            'version':VERSION,'checks':dict(checks),
            'note':'A button can be detected only while it is visible on Roblox.'}
    report_path=os.path.join(data_dir(),'diagnostics_report.json')
    with open(report_path,'w',encoding='utf-8') as file:
        json.dump(report,file,indent=2)
    messagebox.showinfo('User Diagnostics',
                        '\n'.join(f'{a}: {b}' for a,b in checks)+
                        f'\n\nReport saved: {report_path}',parent=root)


def export_user_diagnostics(root):
    """One-click privacy-preserving diagnostics, stored where the user chooses."""
    path=filedialog.asksaveasfilename(parent=root,title='Save shareable diagnostics',
            initialfile='TheBums_Diagnostics.json',defaultextension='.json',
            filetypes=[('Diagnostic report','*.json')])
    if not path:return
    try:
        with _recent_logs_lock:
            recent=list(_recent_logs)
        checks={'one_file_update_supported': supports_exe_update(),
                'handoff_pending': bool(_update.get('handoff_pending')),
                'staged_update': bool(_update.get('staged')),
                'handoff_uncertain': bool(_update.get('handoff_uncertain')),
                'logical_cpu_count': os.cpu_count()}
        try:
            area=roblox_area() if IS_WIN else None
            checks['roblox_window_found']=bool(area)
            if area:checks['roblox_client_px']=[int(area['width']),int(area['height'])]
            with mss.mss() as sct:
                monitor=pick_monitor(sct.monitors)
                checks['monitor_px']=[int(monitor['width']),int(monitor['height'])]
        except Exception:pass
        try:
            checks['compatibility'] = current_compatibility_report()
        except Exception:
            pass
        if IS_WIN:
            # No usernames or actual paths exported.
            checks['powershell_present']=os.path.isfile(os.path.join(
                os.environ.get('WINDIR',r'C:\Windows'),'System32','WindowsPowerShell','v1.0','powershell.exe'))
        try:
            checks['runtime_assets']=bool(updater_runtime_health())
        except Exception:
            checks['runtime_assets']=False
        try:
            checks['free_disk_mb']=int(shutil.disk_usage(app_dir()).free//(1024*1024))
        except OSError:pass
        save_report(path,make_report(data_dir(),VERSION,recent,checks))
        messagebox.showinfo('Diagnostics','Report saved. You can send this JSON file to support. No raw logs, screenshots or credentials are included.',parent=root)
    except Exception as exc:
        messagebox.showerror('Diagnostics','Could not export report: '+type(exc).__name__,parent=root)


class App:
    frag_open = False    # the "Details" section under the loot row (kept while the window lives)
    last_loot = None     # the loot counts last received (so a config change can swap scrolls <-> vessels)
    BG = "#0b0e14"
    CARD = "#11151e"
    BORDER = "#1a2030"
    LOGBG = "#0f121a"
    TEXT = "#e6e9f2"
    SUB = "#7a8398"
    ACCENT = "#3b82f6"
    # label, pill background, pill text/dot colour
    PILLS = {
        "idle":     ("Idle",     "#1d2230", "#9aa3b8"),
        "waiting":  ("Waiting",  "#2e2410", "#fbbf24"),
        "running":  ("Running",  "#0f2a22", "#34d399"),
        "retrying": ("Retrying", "#14243f", "#60a5fa"),
        "paused":   ("Paused",   "#251d3f", "#a78bfa"),
    }
    def idle_hint(self):
        return (f"Press Start or {START_KEY.upper()}. "
                "Keep this window off the game area.")

    def __init__(self, root):
        self.root = root
        self.run_t0 = None
        self.mission_t0 = None
        self.mission_last = None
        self.reset_armed = False
        self.reset_job = None
        self.settings_win = None      # currently visible Settings page, if any
        self._settings_cached = None  # preserve widgets across Dashboard/Settings navigation
        self.pill_key = "idle"
        self.step_idx = -1
        self.geo_job = None
        self.mini = None    # small stats bar shown instead of the window while the macro runs

        prepare_window(root)    # hidden + transparent while building, so the window never flickers on open
        apply_theme(settings["theme"])
        root.title(APP_NAME)
        try:
            root.iconbitmap(asset_path(ICON_FILE))
        except (tk.TclError, OSError):
            pass  # no icon file: keep the default window icon
        root.configure(bg=self.BG)
        root.geometry("430x720+20+20")  # top-left, away from the game's HUD/buttons
        root.minsize(400, 660)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        try:
            ttk.Style(root).theme_use("clam")
        except tk.TclError:
            pass

        self.build_ui()
        self.set_pill("idle")
        self.set_step(-1)
        # size the window to what the content really needs (fonts get bigger with
        # Windows display scaling), so nothing is cut off when it opens
        root.update_idletasks()
        w = max(430, root.winfo_reqwidth())
        h = max(720, root.winfo_reqheight())
        min_h = max(560, h - 160)
        w, h, x, y = self.restore_geometry(w, h, min_h)   # last size / spot (default: top-left)
        root.geometry(f"{w}x{h}+{x}+{y}")
        root.minsize(400, min_h)
        style_title_bar(root, self.BG)
        reveal_window(root)
        root.bind("<Configure>", self.on_configure)       # remember moves / resizes
        root.bind("<FocusIn>", self.keep_settings_on_top, add="+")   # settings stays above this window
        root.bind("<ButtonPress>", self.keep_settings_on_top, add="+")
        self.pump()
        update_startup_check(root)
        self.root.after(1500,self.auto_check_updates)
        if UPDATE_CHECK_ON_START:
            root.after(1500, start_update_check)

    def auto_check_updates(self):
        if settings.get('update_prefs',{}).get('automatic'):
            start_update_check(manual=False)
        self.root.after(6*60*60*1000,self.auto_check_updates)

    # ----- (re)building the window, themes -----
    def apply_styles(self):
        style = ttk.Style(self.root)
        style.configure("Vertical.TScrollbar", troughcolor=self.LOGBG,
                        background=self.SCROLL, bordercolor=self.LOGBG,
                        arrowcolor=self.SUB, lightcolor=self.SCROLL,
                        darkcolor=self.SCROLL, gripcount=0)
        style.map("Vertical.TScrollbar", background=[("active", self.SCROLL_HOVER)])

    def build_ui(self):
        self.apply_styles()
        self.build_header()
        self.build_now()
        self.build_stats()
        self.build_loot()
        self.build_footer()    # bottom-packed first, so these two never get cut off
        self.build_controls()
        self.build_log()       # the log takes whatever space is left

    def set_theme(self, name):
        apply_theme(name)
        save_stats()           # the theme lives in the settings part of the json
        self.rebuild_ui()

    def rebuild_ui(self):
        """Rebuild every widget in the new theme and put back what was on screen."""
        r = self.root
        self.disarm_reset()
        geo = r.geometry()      # size + position now: the theme change must not move / resize the window
        try:
            r.attributes("-alpha", 0.0)     # rebuilt unseen, then shown at once (no half-drawn flicker)
        except tk.TclError:
            pass
        keep = {
            "title": self.now_title.cget("text"),
            "detail": self.now_detail.cget("text"),
            "stats": {k: w.cget("text") for k, w in self.stat_labels.items()},
            "loot": {k: w.cget("text") for k, w in self.loot_labels.items()},
            "topmost": bool(self.topmost.get()),
            "log": self.log_text.dump("1.0", "end-1c", text=True, tag=True),
        }
        for child in r.winfo_children():
            if child is not self.settings_win and child is not self._settings_cached:
                # The hidden Settings page is a persistent sibling of Dashboard.
                child.destroy()
        had_mini, self.mini = self.mini is not None, None   # (destroyed above with the rest)
        r.configure(bg=self.BG)
        self.build_ui()
        if had_mini:
            self.show_mini()
        self.now_title.configure(text=keep["title"])
        self.now_detail.configure(text=keep["detail"])
        for k, text in keep["stats"].items():
            self.stat_labels[k].configure(text=text)
        for k, text in keep["loot"].items():
            self.loot_labels[k].configure(text=text)
        self.topmost.set(keep["topmost"])
        self.set_pill(self.pill_key)
        self.set_step(self.step_idx)
        t = self.log_text
        t.configure(state="normal")
        active = set()
        for kind, value, _index in keep["log"]:
            if kind == "tagon":
                active.add(value)
            elif kind == "tagof":
                active.discard(value)
            elif kind == "text":
                t.insert("end", value, tuple(tag for tag in active if tag in
                                             ("ts", "err", "good", "info")))
        t.see("end")
        t.configure(state="disabled")
        r.update_idletasks()
        r.geometry(geo)         # same size and place as before (the log takes up any difference)
        style_title_bar(r, self.BG)
        r.update()
        try:
            r.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        self.keep_settings_on_top()      # (debounced: one single lift, no flicker)

    # ----- layout helpers -----
    def card(self, title=None, expand=False, pad=(18, 14)):
        outer = tk.Frame(self.root, bg=self.CARD, highlightbackground=self.BORDER,
                         highlightthickness=self.CARD_BW)
        outer.pack(fill="both" if expand else "x", expand=expand, padx=16, pady=6)
        inner = tk.Frame(outer, bg=self.CARD)
        inner.pack(fill="both", expand=True, padx=pad[0], pady=pad[1])
        if title:
            tk.Label(inner, text=title, font=(App.FONT, 8, "bold"), fg=self.SUB,
                     bg=self.CARD, anchor="w").pack(fill="x", pady=(0, 10))
        return inner

    def build_header(self):
        head = tk.Frame(self.root, bg=self.BG)
        head.pack(fill="x", padx=18, pady=(16, 8))
        self.logo_img = None  # keep a reference, or tkinter drops the image
        try:
            logo_path = asset_path(LOGO_FILE)
            self.logo_img = tk.PhotoImage(file=logo_path)
        except (tk.TclError, OSError):
            pass
        brand = tk.Frame(head, bg=self.BG)
        brand.pack(side="left", fill="x", expand=True)
        if self.logo_img:
            tk.Label(brand, image=self.logo_img, bg=self.BG, bd=0).pack(side="top", anchor="w")
        else:
            tk.Label(brand, text=APP_NAME, font=(App.FONT, 16, "bold"),
                     fg=self.TEXT, bg=self.BG).pack(side="top", anchor="w")
        tk.Label(brand, text="This is just a macro • keyboard/mouse automation only",
                 font=(App.FONT, 8), fg=self.SUB, bg=self.BG,
                 anchor="w", justify="left").pack(side="top", anchor="w", pady=(4, 0))
        tk.Label(brand, text="ⓘ  Please use Windowed Screen, not Fullscreen",
                 font=(App.FONT, 8), fg=self.SUB, bg=self.BG,
                 anchor="w").pack(side="top", anchor="w", pady=(2, 0))
        self.pill = Pill(head, self.BG)
        self.pill.pack(side="right")

    def build_controls(self):
        row = tk.Frame(self.root, bg=self.BG)
        row.pack(side="bottom", fill="x", padx=16, pady=(5, 5))
        for col in range(3):
            row.columnconfigure(col, weight=1, uniform="tiles")

        self.btn_start = ActionTile(row, "Start", START_KEY.upper(), "play",
                                    self.ACCENT, lambda: start_macro(), self.BG)
        self.btn_pause = ActionTile(row, "Pause", PAUSE_KEY.upper(), "pause",
                                    "#f5b942", toggle_pause, self.BG)
        self.btn_stop = ActionTile(row, "Stop", QUIT_KEY.upper(), "stop",
                                   "#ef5350", request_stop, self.BG)
        for col, tile in enumerate((self.btn_start, self.btn_pause, self.btn_stop)):
            tile.grid(row=0, column=col, sticky="ew",
                      padx=(0 if col == 0 else 4, 0 if col == 2 else 4))

    def build_now(self):
        c = self.card()
        top = tk.Frame(c, bg=self.CARD)
        top.pack(fill="x")
        self.now_title = tk.Label(top, text="Not running", font=(App.FONT, 16, "bold"),
                                  fg=self.TEXT, bg=self.CARD, anchor="w")
        self.now_title.pack(side="left")
        self.step_count = tk.Label(top, text="", font=(App.FONT, 9),
                                   fg=self.SUB, bg=self.CARD)
        self.step_count.pack(side="right")
        self.now_detail = tk.Label(c, text=self.idle_hint(), font=(App.FONT, 10),
                                   fg=self.SUB, bg=self.CARD, anchor="w",
                                   justify="left", wraplength=360)
        self.now_detail.pack(fill="x", pady=(2, 12))
        self.stepper = Stepper(c, len(step_names()), self.CARD,
                               (self.STEP_DONE, self.ACCENT_SOFT, self.STEP_PENDING))
        self.stepper.pack(fill="x")
        self.reconnect_bar = ttk.Progressbar(c, orient='horizontal',mode='determinate',maximum=100)
        self.reconnect_detail = tk.Label(c, text='', font=(App.FONT,8),fg=self.SUB,bg=self.CARD)
        # Both are hidden until a reconnect begins.

    def build_stats(self):
        c = self.card()
        row = tk.Frame(c, bg=self.CARD)
        row.pack(fill="x")
        self.stat_labels = {}
        self.stat_captions = {}
        items = (("missions", ui_word("missions")), ("completed", "Completed"),
                 ("failed", "Failed"), ("mission_time", ui_word("mission_time")),
                 ("run_time", "Run time"))
        colors = {"completed": "#34d399", "failed": "#f87171"}
        for i, (key, caption) in enumerate(items):
            if i:
                tk.Frame(row, width=1, bg=self.BORDER).pack(side="left", fill="y", pady=2)
            box = tk.Frame(row, bg=self.CARD)
            box.pack(side="left", expand=True, fill="x")
            val = tk.Label(box, text="--:--" if key.endswith("_time") else "0",
                           font=(App.FONT, 16, "bold"),
                           fg=colors.get(key, self.TEXT), bg=self.CARD)
            val.pack()
            cap = tk.Label(box, text=caption.upper(), font=(App.FONT, 7, "bold"), fg=self.SUB,
                           bg=self.CARD)
            cap.pack(pady=(1, 0))
            self.stat_captions[key] = cap
            self.stat_labels[key] = val

    LOOT_CHIPS = (("body", "Body", "#fbbf24"), ("defence", "Defence", "#60a5fa"),
                  ("offence", "Offence", "#f87171"), ("support", "Support", "#34d399"))
    SERUM_CHIPS = (("attack_serum", "Attack", "#34d399"), ("armor_serum", "Armor", "#fb923c"),
                   ("female_serum", "Female", "#60a5fa"), ("beast_serum", "Beast", "#a16c3a"),
                   ("colossal_serum", "Colossal", "#f87171"))

    def build_loot(self):
        c = self.card(pad=(10, 10))
        self.loot_labels = {}
        self.loot_captions = {}
        self._detail_icon_targets = {}
        self.loot_icon_labels = {}      # key -> the icon label (so Scrolls <-> Vessels can swap it)
        # the Discord emoji pictures (image/emoji_*.png), same ones as the mini bar; a picture
        # that is missing is just left out
        px = max(18, round(20 * max(1.0, self.root.winfo_fpixels("1i") / 96)))
        self.loot_imgs = {name: emoji_icon(f"emoji_{name}.png", px)
                          for name in ("scroll", "vessel", "fragments", "serums")}
        self.loot_imgs.update({kind: emoji_icon(LOOT_FILES[kind], max(14, px-3))
                               for kind in FRAGMENT_KINDS + SERUM_KINDS})
        raid = raid_counting()
        top_icons = {"scrolls": "scroll", "vessels": "vessel",
                     "fragments": "fragments", "serums": "serums"}

        def counter(parent, col, key, caption, color=None, size=15):
            parent.columnconfigure(col, weight=1, uniform=f"loot_{id(parent)}")
            box = tk.Frame(parent, bg=self.CARD)
            box.grid(row=0, column=col, sticky="ew")
            line = tk.Frame(box, bg=self.CARD)
            line.pack()
            img = self.loot_imgs.get(top_icons.get(key, key))
            if img is not None:
                ic = tk.Label(line, image=img, bg=self.CARD, bd=0)
                ic.pack(side="left", padx=(0, 5))
                self.loot_icon_labels[key] = ic
            val = tk.Label(line, text="0", font=(App.FONT, size, "bold"),
                           fg=self.TEXT, bg=self.CARD)
            val.pack(side="left")
            cap = tk.Frame(box, bg=self.CARD)
            cap.pack()
            if color and img is None:
                tk.Label(cap, text="\u25cf", font=(App.FONT, 7), fg=color,
                         bg=self.CARD).pack(side="left", padx=(0, 4))
            name = tk.Label(cap, text=caption.upper(), font=(App.FONT, 7, "bold"), fg=self.SUB,
                            bg=self.CARD)
            name.pack(side="left")
            if key in FRAGMENT_KINDS + SERUM_KINDS:
                self._detail_icon_targets[key]=(line,cap,img is None)
            self.loot_labels[key] = val
            self.loot_captions[key] = name

        def ridge(parent, col):
            """A thin vertical divider between two counters."""
            tk.Frame(parent, bg=self.BORDER, width=1).grid(row=0, column=col, sticky="ns", pady=2)

        # Always show the scrolls obtained in THIS app session separately from raid vessels.
        top = tk.Frame(c, bg=self.CARD)
        top.pack(fill="x")
        counter(top, 0, "scrolls", "Scrolls", size=14)
        ridge(top, 1)
        counter(top, 2, "vessels", "Vessels", size=14)
        ridge(top, 3)
        counter(top, 4, "fragments", "Fragments", size=14)
        ridge(top, 5)
        counter(top, 6, "serums", "Serums", size=14)

        # "Details" section: the fragment types, a ridge, then the serum types; opened / closed
        # with the line above it
        self.frag_toggle = tk.Label(c, text="", font=(App.FONT, 8), fg=self.SUB, bg=self.CARD,
                                    cursor="hand2")
        self.frag_toggle.pack(pady=(6, 0))
        self.frag_toggle.bind("<Button-1>", self.toggle_fragments)
        self.frag_toggle.bind("<Enter>", lambda _e: self.frag_toggle.configure(fg=self.TEXT))
        self.frag_toggle.bind("<Leave>", lambda _e: self.frag_toggle.configure(fg=self.SUB))
        self.frag_frame = tk.Frame(c, bg=self.CARD)
        frag_row = tk.Frame(self.frag_frame, bg=self.CARD)
        frag_row.pack(fill="x")
        for n, (key, caption, color) in enumerate(self.LOOT_CHIPS):
            counter(frag_row, n, key, caption, color, size=13)
        tk.Frame(self.frag_frame, bg=self.BORDER, height=1).pack(fill="x", pady=6)
        serum_row = tk.Frame(self.frag_frame, bg=self.CARD)
        serum_row.pack(fill="x")
        for n, (key, caption, color) in enumerate(self.SERUM_CHIPS):
            counter(serum_row, n, key, caption, color, size=13)
        self.apply_fragments()
        self.refresh_discord_detail_icons(max(14,px-3))

    def refresh_discord_detail_icons(self,px):
        import thebums_emoji_cache as cache
        folder=os.path.join(data_dir(),'ui_emoji_cache')
        completed=queue.Queue()
        targets=self._detail_icon_targets
        def load():
            try:
                for key in targets:
                    ident=cache.emoji_id(LOOT_EMOJI.get(key))
                    if ident:
                        path=cache.fetch(folder,ident)
                        if path:completed.put((key,path))
            finally:completed.put(None)
        def poll():
            if targets is not self._detail_icon_targets:return
            done=False
            try:
                while True:
                    item=completed.get_nowait()
                    if item is None:done=True;break
                    key,path=item
                    line,cap,_=targets[key]
                    if not line.winfo_exists():continue
                    img=cv2.imdecode(np.fromfile(str(path),np.uint8),cv2.IMREAD_UNCHANGED)
                    if img is None:continue
                    ok,buf=cv2.imencode('.png',cv2.resize(img,(px,px),interpolation=cv2.INTER_AREA))
                    if not ok:continue
                    photo=tk.PhotoImage(data=base64.b64encode(buf.tobytes()))
                    self.loot_imgs[key]=photo
                    ic=self.loot_icon_labels.get(key)
                    if ic is None:
                        ic=tk.Label(line,image=photo,bg=self.CARD,bd=0)
                        ic.pack(side='left',before=self.loot_labels[key],padx=(0,5))
                        self.loot_icon_labels[key]=ic
                        for child in cap.winfo_children():
                            if child.cget('text')=='\u25cf':child.destroy()
                    else:ic.configure(image=photo)
            except queue.Empty:pass
            except (tk.TclError,cv2.error,OSError):return
            if not done:self.root.after(250,poll)
        threading.Thread(target=load,daemon=True).start()
        self.root.after(250,poll)

    def toggle_fragments(self, _e=None):
        App.frag_open = not App.frag_open
        self.apply_fragments()

    def apply_fragments(self):
        if App.frag_open:
            self.frag_frame.pack(fill="x", pady=(6, 0))
        else:
            self.frag_frame.pack_forget()
        self.frag_toggle.configure(
            text=("\u25be" if App.frag_open else "\u25b8") + "  Details")

    def refresh_labels(self):
        """The config was changed in Settings: Missions / Mission time / Scrolls <-> Raids / Raid time / Vessels."""
        try:
            for key in ("missions", "mission_time"):
                self.stat_captions[key].configure(text=ui_word(key).upper())
            self.loot_captions["scrolls"].configure(text="SCROLLS")
            self.loot_captions["vessels"].configure(text="VESSELS")
            self.stepper.set_count(len(step_names()))
            if self.mini is not None:
                self.mini_stepper.set_count(len(step_names()))
            self.set_step(-1 if self.step_idx >= len(step_names()) else self.step_idx)
            if self.last_loot:
                self.show_loot(self.last_loot)
        except (tk.TclError, AttributeError, KeyError):
            pass

    def show_loot(self, counts):
        """Refresh session Scrolls, lifetime Vessels, Fragments and Serums separately."""
        App.last_loot = dict(counts)
        self.loot_labels["scrolls"].configure(text=str(counts.get("session_scroll", 0)))
        self.loot_labels["vessels"].configure(
            text=str(counts.get("vessel", 0) + counts.get("attack_vessel", 0)))
        self.loot_labels["fragments"].configure(
            text=str(sum(counts.get(k, 0) for k in FRAGMENT_KINDS)))
        self.loot_labels["serums"].configure(
            text=str(sum(counts.get(k, 0) for k in SERUM_KINDS)))
        for kind in FRAGMENT_KINDS + SERUM_KINDS:
            self.loot_labels[kind].configure(text=str(counts.get(kind, 0)))

    def on_reset_click(self, _e=None):
        """First click arms the button, a second click within 3s erases everything."""
        if self.reset_armed:
            self.disarm_reset()
            reset_stats()
        else:
            self.reset_armed = True
            self.reset_btn.configure(text="Click again to erase these stats", fg="#f87171")
            self.reset_job = self.root.after(3000, self.disarm_reset)

    def disarm_reset(self):
        if self.reset_job:
            try:
                self.root.after_cancel(self.reset_job)
            except tk.TclError:
                pass
            self.reset_job = None
        self.reset_armed = False
        self.reset_btn.configure(text="Reset stats", fg=self.SUB)

    def build_log(self):
        c = self.card("ACTIVITY", expand=True)
        wrap = tk.Frame(c, bg=self.LOGBG)
        wrap.pack(fill="both", expand=True)
        self.log_text = tk.Text(wrap, height=8, bg=self.LOGBG, fg=self.TEXT, bd=0,
                                highlightthickness=0, font=(App.MONO, 9),
                                wrap="word", state="disabled", padx=10, pady=8,
                                spacing1=1, spacing3=1)
        sb = ttk.Scrollbar(wrap, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        self.log_text.tag_configure("ts", foreground=self.LOG_TS)
        self.log_text.tag_configure("err", foreground="#f87171")
        self.log_text.tag_configure("good", foreground="#34d399")
        self.log_text.tag_configure("info", foreground=self.ACCENT_SOFT)

    def keep_settings_on_top(self, _event=None):
        """Keep the inline Settings page above the dashboard widgets."""
        if self.settings_win is None or getattr(self, "_lift_job", None):
            return
        self._lift_job = self.root.after(60, self._lift_settings)

    def _lift_settings(self):
        self._lift_job = None
        if self.settings_win is not None:
            try:
                self.settings_win.lift()
            except tk.TclError:
                pass

    def on_topmost_toggle(self):
        on = bool(self.topmost.get())
        self.root.attributes("-topmost", on)
        self.keep_settings_on_top()
        settings["always_on_top"] = on
        save_stats()

    def on_opacity(self, value):
        settings["opacity"] = clamp_opacity(value)
        self.opacity_pct.configure(text=f"{settings['opacity']}%")
        apply_opacity(self.root)
        if self.mini is not None:
            apply_opacity(self.mini)
        # Settings is an embedded Frame; the root opacity already applies to it.
        save_stats()

    def build_footer(self):
        foot = tk.Frame(self.root, bg=self.BG)
        foot.pack(side="bottom", fill="x", padx=18, pady=(4, 12))
        self.topmost = tk.BooleanVar(value=bool(settings.get("always_on_top")))
        self.root.attributes("-topmost", self.topmost.get())     # restore the saved state
        left = tk.Frame(foot, bg=self.BG)
        left.pack(side="left")
        sw = ToggleSwitch(left, self.topmost, self.on_topmost_toggle, parent_bg=self.BG)
        sw.pack(side="left")
        lbl = tk.Label(left, text="Always on top", font=(App.FONT, 9), fg=self.SUB,
                       bg=self.BG, cursor="hand2")
        lbl.pack(side="left", padx=(8, 0))
        lbl.bind("<Button-1>", sw.flip)
        tk.Label(left, text="◐", font=(App.FONT, 10), fg=self.SUB, bg=self.BG).pack(side="left", padx=(12, 4))
        self.opacity_slider = OpacitySlider(left, settings["opacity"], self.on_opacity, parent_bg=self.BG)
        self.opacity_slider.pack(side="left")
        self.opacity_pct = tk.Label(left, text=f"{settings['opacity']}%", font=(App.FONT, 9), fg=self.SUB, bg=self.BG, width=4)
        self.opacity_pct.pack(side="left", padx=(4, 0))
        upd = tk.Label(left, text="\u21bb  Updates", font=(App.FONT, 9), fg=self.SUB,
                       bg=self.BG, cursor="hand2")
        upd.pack(side="left", padx=(14, 0))
        self.update_link = upd
        upd.bind("<Button-1>", self.on_update_click)
        upd.bind("<Enter>", lambda _e: upd.configure(fg=self.TEXT))
        upd.bind("<Leave>", lambda _e: upd.configure(fg=self.SUB))
        # Show the installed release immediately beside Updates (not the newest GitHub release).
        tk.Label(left, text=VERSION.rsplit("_", 1)[-1], font=(App.FONT, 8), fg=self.SUB,
                 bg=self.BG).pack(side="left", padx=(7, 0))

        self.reset_btn = tk.Label(foot, text="Reset stats", font=(App.FONT, 9),
                                  fg=self.SUB, bg=self.BG, cursor="hand2")
        self.reset_btn.pack(side="right")
        self.reset_btn.bind("<Button-1>", self.on_reset_click)
        self.reset_btn.bind("<Enter>", lambda _e: self.reset_btn.configure(
            fg="#f87171" if self.reset_armed else self.TEXT))
        self.reset_btn.bind("<Leave>", lambda _e: self.reset_btn.configure(
            fg="#f87171" if self.reset_armed else self.SUB))

        self.settings_btn = tk.Label(foot, text="\u2699  Settings", font=(App.FONT, 9),
                                     fg=self.SUB, bg=self.BG, cursor="hand2")
        self.settings_btn.pack(side="right", padx=(0, 16))
        self.settings_btn.bind("<Button-1>", lambda _e: self.open_settings())
        self.settings_btn.bind("<Enter>", lambda _e: self.settings_btn.configure(fg=self.TEXT))
        self.settings_btn.bind("<Leave>", lambda _e: self.settings_btn.configure(fg=self.SUB))

    # ----- state updates -----
    def set_pill(self, key):
        self.pill_key = key
        text, bg, fg = self.PILLS[key]
        self.pill.update_pill(text, bg, fg)
        self.set_mini_paused(key == "paused")
        if key == "idle":
            self.btn_start.update_tile(enabled=True, active=False)
            self.btn_pause.update_tile(label="Pause", enabled=False, active=False)
            self.btn_stop.update_tile(enabled=bool(_update.get("staged")) and not can_install_update(), active=False)
        elif key == "paused":
            self.btn_start.update_tile(enabled=False, active=False)
            self.btn_pause.update_tile(label="Resume", enabled=True, active=True)
            self.btn_stop.update_tile(enabled=True, active=False)
        else:  # waiting / running / retrying
            self.btn_start.update_tile(enabled=True, active=True)
            self.btn_pause.update_tile(label="Pause", enabled=True, active=False)
            self.btn_stop.update_tile(enabled=True, active=False)

    def set_step(self, idx):
        self.step_idx = idx
        self.stepper.set_index(idx)
        if self.mini is not None:
            self.mini_stepper.set_index(idx)
        self.step_count.configure(
            text="" if idx < 0 else f"Step {idx + 1} of {len(step_names())}")

    def add_log(self, msg, timestamp=None):
        t = self.log_text
        t.configure(state="normal")
        t.insert("end", (timestamp or time.strftime("%H:%M:%S")) + "   ", "ts")
        low = msg.lower()
        if low.startswith("error"):
            tag = "err"
        elif low.startswith(("mission started", "started")):
            tag = "good"
        elif low.startswith("result: completed"):
            tag = "good"
        elif low.startswith("result: failed"):
            tag = "err"
        elif low.startswith("loot:") and "nothing" not in low:
            tag = "good"
        elif low.startswith(("retry found", "hands of", "waiting")):
            tag = "info"
        else:
            tag = ""
        t.insert("end", msg + "\n", tag)
        lines = int(t.index("end-1c").split(".")[0])
        if lines > 300:
            t.delete("1.0", f"{lines - 300}.0")
        t.see("end")
        t.configure(state="disabled")

    def handle(self, e):
        kind = e[0]
        if kind == "log":
            self.add_log(e[1], e[2] if len(e)>2 else None)
        elif kind == "now":
            self.now_title.configure(text=screen_label(e[1]))
            self.now_detail.configure(text=screen_label(e[2]))
        elif kind == "detail":
            self.now_detail.configure(text=screen_label(e[1]))
        elif kind == "step":
            self.set_step(e[1])
        elif kind == "status":
            self.set_pill(e[1])
        elif kind == "stats":
            self.stat_labels["missions"].configure(text=str(e[1]))
            self.stat_labels["completed"].configure(text=str(e[4]["completed"]))
            self.stat_labels["failed"].configure(text=str(e[4]["failed"]))
            self.show_loot(e[3])
        elif kind == "captured":
            if self.settings_win:
                self.settings_win.on_captured(e[1], e[2])
        elif kind == "settings_msg":
            if self.settings_win:
                self.settings_win.say(e[1], error=e[2], good=e[3])
        elif kind == "update_result":
            self.on_update_result(e[1], e[2], e[3])
        elif kind == 'update_progress':
            _,done,total,speed,eta=e
            pct=100*done/total
            self.update_link.configure(text=f"↓ {pct:.0f}%")
            now=time.monotonic()
            if done==total or now-getattr(self,'_update_log_at',-100)>5:
                self._update_log_at=now
                remaining=f"{eta:.0f}s" if eta is not None else "--"
                log(f"Update: {pct:.1f}% · {speed/1_000_000:.2f} MB/s · ETA {remaining}")
        elif kind == 'update_download_done':
            self.update_link.configure(text="↻  Updates")
        elif kind == 'update_download_failed':
            if not getattr(self,'_closing_for_download',False) and messagebox.askyesno('Updates',
                    'Update download failed. Open the official release page?' ,parent=self.root):
                webbrowser.open(GITHUB_URL+'/releases/latest')
        elif kind == 'update_staged':
            if not getattr(self,'_closing_for_download',False):
                self.update_link.configure(text='↓ Ready')
                self.btn_stop.update_tile(enabled=not can_install_update(), active=False)
                self.maybe_install_update()
        elif kind == 'update_handoff_started':
            self.update_link.configure(text='Cancel prep')
        elif kind == 'update_handoff_failed':
            _,reason,logfile,uncertain,cancelled=e
            _update['handoff_pending']=False
            self.update_link.configure(text='↓ Ready' if _update.get('staged') else '↻  Updates')
            if cancelled and not uncertain:
                return
            if messagebox.askyesno('Update installer',
                'The update could not be started safely. Your current EXE was kept.\n'
                + reason + ('\nClose the app before using a separate EXE.' if uncertain else
                            ('\nClick Ready to retry the verified download.' if _update.get('staged') else
                             '\nClick Updates to download again.'))
                + ('\nLog: '+logfile if logfile else '')
                + '\n\nOpen the official release to download the EXE manually?',parent=self.root):
                webbrowser.open(GITHUB_URL+'/releases/latest')
        elif kind == "update_ready":
            _update['handoff_pending']=False
            self.on_close()          # the bundled PowerShell helper replaces the EXE
        elif kind == 'reconnect_progress':
            _,i,total,label,stage,attempt=e
            self.reconnect_bar['value']=round(max(0,i-1)/max(1,total)*100)
            self.reconnect_detail.configure(text=f'{i}/{total}  {screen_label(label)} · {screen_label(stage)} · Attempt {attempt}/3')
            if not self.reconnect_bar.winfo_manager():
                self.reconnect_bar.pack(fill='x',pady=(6,1))
                self.reconnect_detail.pack(fill='x')
        elif kind in ('reconnect_done','reconnect_failed'):
            self.reconnect_bar.pack_forget()
            self.reconnect_detail.pack_forget()
        elif kind == "mission_started":
            self.mission_t0 = time.time()
        elif kind == "mission_ended":
            if self.mission_t0:
                self.mission_last = time.time() - self.mission_t0
            self.mission_t0 = None
        elif kind == "started":
            self.run_t0 = time.time()
            self.mission_t0 = None
            self.mission_last = None
            self.set_pill("waiting")
            self.show_mini()
        elif kind == "stopping":
            self.hide_mini()
        elif kind == 'reconnect_test_result':
            _,outcome,success,started=e
            page=getattr(self.settings_win,'rc_cfg_win',None)
            if page is not None and page.winfo_exists():page.say(outcome,error=not success,good=success)
            if not started or not success:self.root.deiconify()
        elif kind == 'modifier_test_result':
            _, outcome, started = e
            page = getattr(self.settings_win, 'rc_cfg_win', None)
            if page is not None and page.winfo_exists():
                page.say(outcome, error=not outcome.startswith('Modifier test: verified'), good=outcome.startswith('Modifier test: verified'))
            # Never cover a newly started raid. Otherwise show the test result.
            if not started:
                self.root.deiconify()
        elif kind == "done":
            self.root.after(800,self.maybe_install_update)
            self.reconnect_bar.pack_forget()
            self.reconnect_detail.pack_forget()
            self.hide_mini()
            self.run_t0 = None
            self.mission_t0 = None
            self.set_pill("idle")
            self.set_step(-1)
            self.now_title.configure(text="Stopped")
            self.now_detail.configure(text=self.idle_hint())

    def pump(self):
        try:
            while True:
                self.handle(ev.get_nowait())
        except queue.Empty:
            pass
        if self.run_t0:
            self.stat_labels["run_time"].configure(text=fmt_time(time.time() - self.run_t0))
        if self.mission_t0:
            self.stat_labels["mission_time"].configure(
                text=fmt_time(time.time() - self.mission_t0))
        elif self.mission_last is not None:
            self.stat_labels["mission_time"].configure(text=fmt_time(self.mission_last))
        if self.mini is not None:      # the mini bar mirrors the window's numbers
            for key, lbl in self.mini_labels.items():
                src = self.stat_labels.get(key) or self.loot_labels[key]
                lbl.configure(text=src.cget("text"))
        page = self.settings_win
        if (page is not None and getattr(page, 'cur_tab', None) == 'analytics'
                and not page._subpages and time.monotonic() >= getattr(self, '_analytics_next_refresh', 0)):
            self._analytics_next_refresh = time.monotonic() + 5
            page.refresh_analytics(force=False)
        self.root.after(100, self.pump)

    # ----- mini stats bar (instead of the window while the macro runs) -----
    MINI_ITEMS = (("missions", "Missions"), ("completed", "Completed"), ("failed", "Failed"),
                  ("run_time", "Run time"), ("serums", "Serums"), ("scrolls", "Scrolls"),
                  ("vessels", "Vessels"), ("fragments", "Fragments"))
    MINI_ICONS = {"serums": "emoji_serums.png", "scrolls": "emoji_scroll.png",
                  "vessels": "emoji_vessel.png", "fragments": "emoji_fragments.png"}
    MINI_RAID_ICONS = {}

    def show_mini(self):
        """Hide the window and show a small always-on-top stats bar in the top-right corner.
        It goes away (and the window comes back) when the macro stops."""
        if self.mini is not None or not settings.get("compact_ui", False):
            return
        m = self.mini = tk.Toplevel(self.root, bg=self.CARD, highlightbackground=self.BORDER,
                                    highlightthickness=self.CARD_BW)
        m.withdraw()                        # built + placed unseen, shown at the end
        m.overrideredirect(True)            # no title bar / taskbar button
        m.attributes("-topmost", True)
        apply_opacity(m)
        self.mini_labels = {}
        self.mini_imgs = []                 # keep references, or tkinter drops the images
        px = max(14, round(16 * max(1.0, self.root.winfo_fpixels("1i") / 96)))
        colors = {"completed": "#34d399", "failed": "#f87171"}   # same as the stats card
        top = tk.Frame(m, bg=self.CARD)     # the stats row; the step bar goes below it
        top.pack(fill="x")
        # "paused" box at the left end, only packed while paused (see set_mini_paused)
        pz_color = self.PILLS["paused"][2]
        self.mini_pause = pz = tk.Frame(top, bg=self.CARD)
        pbox = tk.Frame(pz, bg=self.CARD)
        pbox.pack(side="left", padx=9, pady=(5, 6))
        icon = tk.Canvas(pbox, width=px, height=px, bg=self.CARD, highlightthickness=0)
        icon.pack()
        for x in (0.18, 0.58):     # the two bars of the pause icon, like the Pause tile
            rounded_rect(icon, px * x, px * 0.12, px * (x + 0.24), px * 0.88, 1.5,
                         fill=pz_color, outline="")
        tk.Label(pbox, text="PAUSED", font=(App.FONT, 6, "bold"), fg=pz_color,
                 bg=self.CARD).pack()
        tk.Frame(pz, width=1, bg=self.BORDER).pack(side="left", fill="y", pady=7)
        for i, (key, caption) in enumerate(self.MINI_ITEMS):
            if i:
                tk.Frame(top, width=1, bg=self.BORDER).pack(side="left", fill="y", pady=7)
            box = tk.Frame(top, bg=self.CARD)
            box.pack(side="left", padx=9, pady=(5, 6))
            row = tk.Frame(box, bg=self.CARD)
            row.pack()
            icons = dict(self.MINI_ICONS, **(self.MINI_RAID_ICONS
                                             if raid_counting() else {}))
            icon = emoji_icon(icons[key], px) if key in icons else None
            if key in UI_WORDS and key != "scrolls":  # Session Scrolls must not turn into Vessels
                caption = ui_word(key)
            if icon is not None:
                self.mini_imgs.append(icon)
                ic = tk.Label(row, image=icon, bg=self.CARD, bd=0)
                ic.pack(side="left", padx=(0, 4))
            val = tk.Label(row, text="0", font=(App.FONT, 11, "bold"),
                           fg=colors.get(key, self.TEXT), bg=self.CARD)
            val.pack(side="left")
            cap = tk.Label(box, text=caption.upper(), font=(App.FONT, 6, "bold"),
                           fg=self.SUB, bg=self.CARD)
            cap.pack()
            self.mini_labels[key] = val
            if not i:
                self.mini_first = box
        # the mission step bar, same as the one in the window (kept in sync by set_step)
        self.mini_stepper = Stepper(m, len(step_names()), self.CARD,
                                    (self.STEP_DONE, self.ACCENT_SOFT, self.STEP_PENDING))
        self.mini_stepper.configure(width=1)   # just fill the bar, don't widen it
        self.mini_stepper.pack(fill="x", padx=10, pady=(0, 8))
        self.mini_stepper.set_index(self.step_idx)
        self.set_mini_paused(self.pill_key == "paused")   # also places the bar
        m.deiconify()
        self.root.withdraw()

    def set_mini_paused(self, on):
        """Show / hide the PAUSED box and keep the bar at the top of Roblox (just under its
        title bar), left / middle / right as picked in Settings > App, or of the screen if Roblox
        isn't found."""
        if self.mini is None:
            return
        if on:
            self.mini_pause.pack(side="left", fill="y", before=self.mini_first)
        else:
            self.mini_pause.pack_forget()
        m = self.mini
        m.update_idletasks()
        a = roblox_area() or {"left": 0, "top": 0, "width": m.winfo_screenwidth()}
        free = a["width"] - m.winfo_reqwidth()           # room left over beside the bar
        pos = settings.get("mini_pos", DEFAULT_MINI_POS)
        x = a["left"] + (0 if pos == "Left" else free if pos == "Right" else free // 2)
        m.geometry(f"+{x}+{a['top']}")

    def hide_mini(self):
        """Remove the stats bar and bring the window back."""
        if self.mini is None:
            return
        self.mini.destroy()
        self.mini = None
        reveal_window(self.root)

    def on_update_click(self, _event=None):
        if _update.get('handoff_pending'):
            _update['handoff_cancel'].set()
            self.update_link.configure(text='Stopping…')
            return
        if _update.get('downloading'):
            if messagebox.askyesno('Updates','Cancel the current download?',parent=self.root):
                _update['cancel'].set()
            return
        if _update.get('staged'):
            if not can_install_update():
                messagebox.showinfo('Updates','Download verified. Stop the active or interrupted macro (F7 by default), then click Ready again.',parent=self.root)
                return
            _update['prompted']=False
            self.maybe_install_update()
            return
        start_update_check(manual=True)

    def on_update_result(self, manual, info, error):
        _update['busy']=False
        if error:
            log(f'GitHub update check failed: {error}')
            if manual:messagebox.showerror('GitHub Updates',str(error),parent=self.root)
            return
        release=(info or {}).get('release')
        if not release:
            if manual:messagebox.showinfo('Updates','No published release found.',parent=self.root)
            return
        if not re.search(r'v?\d+\.\d+',release.get('tag','')):
            if manual:messagebox.showwarning('Updates','Latest release tag has no version number. Check GitHub.',parent=self.root)
            return
        if parse_version(release['tag'])<=parse_version(VERSION):
            if manual:messagebox.showinfo('Updates','You are using the latest release.',parent=self.root)
            return
        exe=release.get('exe')
        if not exe or not exe.get('digest','').startswith('sha256:'):
            if manual and messagebox.askyesno('Updates',
                    'A release is available, but automatic installation cannot verify it.\nOpen GitHub?',
                    parent=self.root):webbrowser.open(release['page'])
            return
        package=dict(exe,tag=release['tag'],manual=manual)
        if update_history().blocked(package['tag'],package['digest']):
            log(f"Update {package['tag']} is blocked after a prior rollback")
            if manual and not messagebox.askyesno('Previous Update Failed',
                    'This version previously failed and was rolled back. Retry manually?',parent=self.root):
                return
            if not manual:return
            # Manual explicit retry may override the block for download.
            h=update_history().read()
            h.get('blocked',{}).pop(package['tag'],None)
            from thebums_features import _atomic_json
            _atomic_json(update_history().path,h)
        if not supports_exe_update():
            if manual and messagebox.askyesno('Updates',
                    'Automatic installation requires the official one-file Windows EXE. Open the release?',parent=self.root):
                webbrowser.open(release['page'])
            return
        if manual:
            if not messagebox.askyesno('Update Available',
                    f"Installed: {VERSION}\nAvailable: {package['tag']}\n\n"
                    'Download and verify this update now? Installation is allowed when safely idle; active sessions must be stopped.',
                    parent=self.root):return
        elif not (settings['update_prefs']['automatic'] and settings['update_prefs']['download']):
            log(f"Update available: {package['tag']} (open Updates to download)")
            return
        install_update(package)

    def maybe_install_update(self):
        if (getattr(self,'_closing_for_download',False) or _update.get('downloading')
                or _update.get('install_launched') or _update.get('handoff_pending')
                or _update.get('handoff_uncertain')
                or not _update.get('staged') or not can_install_update()):return
        if _update.get('prompted'):return
        if settings['update_prefs'].get('install_mode')=='ask':
            _update['prompted']=True
            if not messagebox.askyesno('Install Update',
                    'The update is ready. No macro session is running. Install and restart now?',parent=self.root):
                return
        launch_staged_update()


    def open_settings(self):
        """Show the cached Settings page; never rebuild all tabs on navigation."""
        if self.settings_win is not None:
            self.settings_win.lift()
            self.settings_win.focus_set()
            return
        if self.geo_job is not None:
            self.root.after_cancel(self.geo_job)
            self.geo_job = None
        self.save_window()
        self._dashboard_geometry = self.root.geometry()
        self._dashboard_minsize = self.root.minsize()
        self._settings_transition = True
        try:
            page = self._settings_cached
            if page is None or not page.winfo_exists():
                page = SettingsWindow(self)
                self._settings_cached = page
            # Cover the existing Dashboard BEFORE resizing the OS window so
            # the expensive Dashboard content is never exposed at Settings size.
            self.settings_win = page
            page.place(x=0, y=0, relwidth=1, relheight=1)
            page.lift()
            screen_w = self.root.winfo_screenwidth()
            screen_h = self.root.winfo_screenheight()
            wide = max(580, min(900, screen_w - 60))
            tall = max(460, min(760, screen_h - 100))
            self.root.minsize(min(760, wide), min(540, tall))
            self.root.geometry(f"{wide}x{tall}")
            self.root.title(f"{APP_NAME} - Settings")
            page.activate()
            page.focus_set()
        finally:
            self._settings_transition = False

    def leave_settings(self):
        """Return to the dashboard without changing its saved window dimensions."""
        self.settings_win = None
        self._settings_transition = True
        try:
            if hasattr(self, '_dashboard_minsize'):
                self.root.minsize(*self._dashboard_minsize)
            if hasattr(self, '_dashboard_geometry'):
                self.root.geometry(self._dashboard_geometry)
            self.root.title(APP_NAME)
        finally:
            self._settings_transition = False

    def refresh_hotkeys(self):
        """Hotkeys were changed in Settings: update the tile badges and the hint."""
        self.btn_start.update_tile(key_text=START_KEY.upper())
        self.btn_pause.update_tile(key_text=PAUSE_KEY.upper())
        self.btn_stop.update_tile(key_text=QUIT_KEY.upper())
        if not running():
            self.now_detail.configure(text=self.idle_hint())

    # ----- remembering the window size / position -----
    def restore_geometry(self, w, h, min_h):
        """Saved size + position, kept inside the screen. Returns (w, h, x, y)."""
        win = settings.get("window")
        if not win:
            return w, h, 20, 20
        r = self.root
        vx, vy = r.winfo_vrootx(), r.winfo_vrooty()
        vw = max(r.winfo_vrootwidth(), r.winfo_screenwidth())
        vh = max(r.winfo_vrootheight(), r.winfo_screenheight())
        w = min(max(win["w"], 400), vw)
        h = min(max(win["h"], min_h), vh)
        # keep a good part of the window (and its title bar) on a screen, e.g. after a
        # monitor was unplugged
        x = min(max(win["x"], vx - w + 120), vx + vw - 120)
        y = min(max(win["y"], vy), vy + vh - 80)
        return w, h, x, y

    def on_configure(self, event):
        if event.widget is not self.root or self.settings_win is not None or getattr(self, '_settings_transition', False):
            return   # Settings has a temporary larger page size; never persist it as dashboard size.
        if self.geo_job:
            self.root.after_cancel(self.geo_job)
        self.geo_job = self.root.after(800, self.save_window)   # once it stops moving

    def save_window(self):
        self.geo_job = None
        if self.settings_win is not None or getattr(self, '_settings_transition', False):
            return
        r = self.root
        try:
            if r.state() != "normal":          # minimized / maximized: keep the last good one
                return
            m = re.match(r"(\d+)x(\d+)([+-])(-?\d+)([+-])(-?\d+)$", r.geometry())
        except tk.TclError:
            return
        if not m:
            return
        w, h = int(m.group(1)), int(m.group(2))
        x = int(m.group(4)) * (1 if m.group(3) == "+" else -1)
        y = int(m.group(6)) * (1 if m.group(5) == "+" else -1)
        new = {"x": x, "y": y, "w": w, "h": h}
        if new != settings.get("window"):
            settings["window"] = new
            save_stats()

    def on_close(self):
        # An already-authorized updater must retain its original shutdown path.
        if (self.settings_win is not None and not _update.get('install_launched')
                and not self.settings_win.close_subpages()):
            return
        if _update.get('handoff_pending'):
            _update['handoff_cancel'].set()
            self.update_link.configure(text='Stopping…')
            log('Update preparation is stopping or finishing safely. Close again when it completes.')
            return
        if _update.get('downloading'):
            _update['cancel'].set()
            request_stop()
            if not getattr(self,'_closing_for_download',False):
                self._closing_for_download=True
                self.root.after(100,self._wait_download_close)
            return
        if not _update.get('install_launched') and not _update.get('handoff_uncertain'):
            staged=_update.get('staged')
            if staged and owns_update_lock(_update.get('lockfile')):
                try:os.remove(staged)
                except OSError:pass
                _update['staged']=None
            release_update_lock()
        if self.geo_job:
            self.root.after_cancel(self.geo_job)
        self.save_window()
        if self.settings_win is not None and not _update.get('install_launched'):
            self.settings_win.close()
        request_stop()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        self.root.destroy()


    def _wait_download_close(self):
        if _update.get('downloading'):
            self.root.after(100,self._wait_download_close)
        else:
            self.on_close()


class KeyButton(tk.Label):
    """Clickable key badge: shows the current key, or 'Press a key...' while capturing."""
    NORMAL, HOVER, CAPTURE = "#1a1e29", "#212637", "#16254a"

    def __init__(self, parent, key, on_click):
        super().__init__(parent, width=14, font=(App.FONT, 9, "bold"), bd=0, pady=5,
                         cursor="hand2", highlightthickness=1)
        self.capturing = False
        self.show_key(key)
        self.bind("<Button-1>", lambda _e: on_click())
        self.bind("<Enter>", lambda _e: None if self.capturing else self.configure(bg=self.HOVER))
        self.bind("<Leave>", lambda _e: None if self.capturing else self.configure(bg=self.NORMAL))

    def show_key(self, key):
        self.capturing = False
        self.configure(text=key.upper(), fg=App.TEXT, bg=self.NORMAL,
                       highlightbackground=App.FIELD_EDGE, highlightcolor=App.FIELD_EDGE)

    def show_capturing(self):
        self.capturing = True
        self.configure(text="Press a key...", fg=App.ACCENT_TEXT, bg=self.CAPTURE,
                       highlightbackground=App.ACCENT_LINE, highlightcolor=App.ACCENT_LINE)


class ModernDropdown(tk.Frame):
    """Flat dark dropdown. Every entry shows a round letter badge, its name and an
    optional tag (WIP / Beta). items = [(key, label, (letter, badge_bg, letter_fg), tag), ...]
    where tag is None, "WIP" or "Beta"."""
    BG, HOVER, EDGE = "#1a1e29", "#232a3d", "#2a3042"
    TEXT, SUB, ACCENT = "#e6e9f2", "#7a8398", "#3b82f6"
    WIP_BG, WIP_FG = "#2e2410", "#fbbf24"
    BETA_BG, BETA_FG = "#10223d", "#60a5fa"

    def __init__(self, parent, items, value, on_change, provider=None):
        super().__init__(parent, bg=self.BG, cursor="hand2", highlightthickness=1,
                         highlightbackground=self.EDGE, highlightcolor=self.EDGE)
        self.items = {it[0]: it for it in items}
        self.order = [it[0] for it in items]
        self.value = value if value in self.items else self.order[0]
        self.on_change = on_change
        self.provider = provider    # optional: called each time the list opens (new / deleted entries)
        self.popup = None
        self.row = None
        self.render_trigger()
        self.bind("<Destroy>", lambda e: self.close_popup() if e.widget is self else None)

    # ----- pieces -----
    def make_badge(self, parent, spec, bg):
        letter, color, fg = spec
        c = tk.Canvas(parent, width=22, height=22, bg=bg, highlightthickness=0, bd=0)
        c.create_oval(1, 1, 21, 21, fill=color, outline="")
        c.create_text(11, 11, text=letter, fill=fg, font=(App.FONT, 9, "bold"))
        return c

    def make_row(self, parent, key, bg, trailing):
        """One entry laid out as: badge  name  [WIP]  ........  trailing symbol."""
        _key, label, badge, tag_text = self.items[key]
        row = tk.Frame(parent, bg=bg, cursor="hand2")
        parts = [self.make_badge(row, badge, bg)]
        parts[0].pack(side="left", padx=(12, 10), pady=9)
        name = tk.Label(row, text=label, font=(App.FONT, 10), fg=self.TEXT, bg=bg)
        name.pack(side="left")
        parts.append(name)
        if tag_text:
            beta = tag_text == "Beta"
            tag = tk.Label(row, text=tag_text, font=(App.FONT, 7, "bold"),
                           fg=self.BETA_FG if beta else self.WIP_FG,
                           bg=self.BETA_BG if beta else self.WIP_BG, padx=6, pady=1)
            tag.keep_bg = True
            tag.pack(side="left", padx=(8, 0))
            parts.append(tag)
        sym = tk.Label(row, text=trailing, font=(App.FONT, 9), bg=bg,
                       fg=self.ACCENT if trailing == "\u2713" else self.SUB)
        sym.pack(side="right", padx=(0, 14))
        parts.append(sym)
        return row, parts

    @staticmethod
    def paint(row, bg):
        row.configure(bg=bg)
        for w in row.winfo_children():
            if not getattr(w, "keep_bg", False):
                w.configure(bg=bg)

    # ----- closed state -----
    def render_trigger(self):
        if self.row is not None:
            self.row.destroy()
        self.row, parts = self.make_row(self, self.value, self.BG, "\u25be")
        self.row.pack(fill="x")
        for w in [self, self.row] + parts:
            w.bind("<Button-1>", lambda _e: self.toggle())
            w.bind("<Enter>", lambda _e: self.hover(True))
            w.bind("<Leave>", lambda _e: self.hover(False))

    def hover(self, on):
        edge = self.ACCENT if (on or self.popup) else self.EDGE
        self.configure(highlightbackground=edge, highlightcolor=edge)

    def set_items(self, items, value=None, notify=False):
        """Swap the entries. value=None keeps the pick (falls back to the first entry if it is gone)."""
        old = self.items
        self.items = {it[0]: it for it in items}
        self.order = [it[0] for it in items]
        want = self.value if value is None else value
        new = want if want in self.items else self.order[0]
        changed = new != self.value
        self.value = new
        if changed or value is not None or old.get(new) != self.items.get(new):
            self.render_trigger()
        if changed and notify:
            self.on_change(new)

    # ----- open state -----
    def toggle(self):
        if self.popup is not None:
            self.close_popup()
            return
        if self.provider is not None:
            self.set_items(self.provider(), notify=True)
        self.update_idletasks()
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 4
        pop = tk.Toplevel(self)
        pop.withdraw()                         # hidden until it is sized + placed (no flicker)
        pop.overrideredirect(True)
        pop.attributes("-topmost", True)      # stays above the always-on-top settings window
        pop.attributes("-alpha", 0.0)
        pop.configure(bg=self.EDGE)
        inner = tk.Frame(pop, bg=self.BG)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        for key in self.order:
            selected = key == self.value
            row, parts = self.make_row(inner, key, self.BG, "\u2713" if selected else "")
            row.pack(fill="x")
            for w in [row] + parts:
                w.bind("<Button-1>", lambda _e, k=key: self.pick(k))
                w.bind("<Enter>", lambda _e, r=row: self.paint(r, self.HOVER))
                w.bind("<Leave>", lambda _e, r=row: self.paint(r, self.BG))
        pop.update_idletasks()
        pop.geometry(f"{self.winfo_width()}x{pop.winfo_reqheight()}+{x}+{y}")
        pop.bind("<Escape>", lambda _e: self.close_popup())
        pop.bind("<FocusOut>", lambda _e: self.after(60, self.check_focus))
        self.popup = pop
        self.hover(True)
        pop.deiconify()
        pop.update_idletasks()
        pop.attributes("-alpha", 1.0)
        pop.lift()
        pop.focus_force()

    def check_focus(self):
        """Close when the user clicks anywhere outside the list."""
        pop = self.popup
        if pop is None:
            return
        try:
            f = pop.focus_get()
        except KeyError:
            f = None
        if f is None or not str(f).startswith(str(pop)):
            self.close_popup()

    def close_popup(self):
        pop, self.popup = self.popup, None
        if pop is not None:
            try:
                pop.destroy()
            except tk.TclError:
                pass
        try:
            self.hover(False)
        except tk.TclError:
            pass

    def pick(self, key):
        self.close_popup()
        if key != self.value:
            self.value = key
            self.render_trigger()
            self.on_change(key)


class ThemeCard(tk.Canvas):
    """Clickable preview of one theme: a tiny mock of the window in that theme's look."""
    W, H = 170, 96

    def __init__(self, parent, name, selected, on_click, parent_bg):
        super().__init__(parent, width=self.W, height=self.H, bg=parent_bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.name, self.selected, self.on_click = name, selected, on_click
        self.P = build_palette(name)
        self.hover = False
        self.bind("<Enter>", lambda _e: self.set_hover(True))
        self.bind("<Leave>", lambda _e: self.set_hover(False))
        self.bind("<Button-1>", lambda _e: self.on_click(self.name))
        self.draw()

    def set_hover(self, on):
        self.hover = on
        self.draw()

    def draw(self):
        P, W, H = self.P, self.W, self.H
        self.delete("all")
        if self.selected:
            line, lw = P["ACCENT"], 2
        elif self.hover:
            line, lw = P["FIELD_EDGE_HOVER"], 2
        else:
            line, lw = P["FIELD_EDGE"], 1
        rounded_rect(self, 1, 1, W - 1, H - 1, min(P["R_TILE"] + 2, 14),
                     fill=P["BG"], outline=line, width=lw)
        cr = min(P["R_TILE"] // 2, 6)
        # mini card: title bars + a status pill
        rounded_rect(self, 10, 10, W - 10, 40, cr, fill=P["CARD"],
                     outline=P["BORDER"] if P["CARD_BW"] else "")
        rounded_rect(self, 18, 18, 66, 24, 2, fill=P["TEXT"], outline="")
        rounded_rect(self, 18, 28, 48, 32, 2, fill=P["SUB"], outline="")
        pill_r = 7 if P["R_PILL"] is None else min(P["R_PILL"], 7)
        rounded_rect(self, W - 54, 18, W - 18, 32, pill_r, fill=P["ACCENT_BG"], outline="")
        self.create_oval(W - 48, 22, W - 42, 28, fill=P["ACCENT"], outline="")
        # three mini tiles, the first one "active"
        tw = (W - 20 - 12) / 3
        for i in range(3):
            x1 = 10 + i * (tw + 6)
            if i == 0:
                rounded_rect(self, x1, 48, x1 + tw, 64, cr, fill=P["ACCENT_BG"],
                             outline=P["ACCENT_LINE"], width=1)
            else:
                rounded_rect(self, x1, 48, x1 + tw, 64, cr, fill=P["FIELD"],
                             outline=P["FIELD_EDGE"], width=1)
        # name (in the theme's own font) + a tick when selected
        self.create_text(12, H - 16, text=self.name, fill=P["TEXT"], anchor="w",
                         font=(P["FONT"], 9, "bold"))
        if self.selected:
            self.create_oval(W - 25, H - 23, W - 11, H - 9, fill=P["ACCENT"], outline="")
            self.create_text(W - 18, H - 16, text="\u2713", fill="#ffffff",
                             font=("Segoe UI", 8, "bold"))
        else:
            self.create_oval(W - 20, H - 20, W - 12, H - 12, fill=P["ACCENT"], outline="")


class SettingsWindow(tk.Frame):
    """In-window Settings page: no second top-level window, same saved config keys."""
    TABS = (("keys", "Keybinds"), ("family", "Macros"), ("recovery", "Recovery"),
            ("roblox", "Roblox"), ("detection", "Detection"),
            ("discord", "Discord"), ("app", "App"))
    UID_HELP = ("Discord > Settings > Advanced > Developer Mode on, then right-click "
                "your name > Copy User ID.")

    def __init__(self, app):
        super().__init__(app.root, bg=App.BG)
        self.app = app
        self.capturing = None       # bind id waiting for a key press
        self.capture_hook = None
        self.save_job = None
        self.say_job = None
        self.key_buttons = {}
        self.pages = {}
        self.tab_widgets = {}
        self._tab_yview = {}  # scroll positions survive tab navigation
        self._root_wheel_bind = None
        self._subpages = []

        self.wrap_w = 560  # updated from the right-hand content canvas width
        self.build_ui("keys")

    def show_subpage(self, page):
        if page in self._subpages:
            if self._subpages[-1] is not page:
                return  # preserve an active nested editor, including unsaved changes
        else:
            self.cancel_capture()
            self._subpages.append(page)
        page.place(x=0, y=0, relwidth=1, relheight=1)
        tk.Frame.tkraise(page)

    def remove_subpage(self, page):
        if page in self._subpages:
            self._subpages.remove(page)
        if self._subpages:
            tk.Frame.tkraise(self._subpages[-1])

    def close_subpages(self):
        while self._subpages:
            if not self._subpages[-1].request_close():
                return False
        return True

    def activate(self):
        """Resume a hidden Settings page without recreating any Tk widgets."""
        if getattr(self, '_built_theme', None) != settings['theme']:
            self.build_ui(getattr(self, 'cur_tab', 'keys'))
        if self._root_wheel_bind is None:
            self._root_wheel_bind = self.app.root.bind('<MouseWheel>', self.on_wheel, add='+')
        self.refresh_key_buttons()
        if self.cur_tab == 'analytics':
            self.refresh_analytics(force=False)
        elif self.cur_tab == 'presets':
            self.refresh_presets()
        self.after_idle(self.on_size)

    def build_ui(self, tab):
        """(Re)build every widget - on open, and again when the theme changes."""
        self.cancel_capture()
        for child in self.winfo_children():
            if isinstance(child, (AssetOverrideWindow, ConfigEditorWindow, GuideWindow,
                                  FailsafeConfigWindow, ReconnectConfigWindow)):
                continue
            child.destroy()
        self.key_buttons, self.pages, self.tab_widgets = {}, {}, {}
        # A theme change is an intentional rebuild; ordinary tab switching is not.
        self._tab_yview.clear()
        self._wrapped_pages = {}  # defer costly label reflow until each page is visible
        self.cur_tab = None
        self._built_theme = settings['theme']
        self.configure(bg=App.BG)
        self.build_tab_bar()
        # Footer is pinned within the content column while pages scroll independently.
        foot = tk.Frame(self.content_host, bg=App.BG)
        foot.pack(side="bottom", fill="x", padx=22, pady=(4, 14))
        # the pages sit in a scrollable area: the window can be resized, a scrollbar shows when
        # the content no longer fits
        body = tk.Frame(self.content_host, bg=App.BG)
        body.pack(side="top", fill="both", expand=True, padx=(18, 4))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(body, bg=App.BG, highlightthickness=0, bd=0)
        self.vscroll = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        # the scrollbar's column keeps its width even while the bar is hidden: the pages then
        # keep the same width on every tab, so switching tabs never re-wraps / jumps the text
        body.columnconfigure(1, minsize=max(12, self.vscroll.winfo_reqwidth()))
        self.canvas.configure(yscrollcommand=self.vscroll.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vscroll.grid(row=0, column=1, sticky="ns")
        inner = tk.Frame(self.canvas, bg=App.BG)
        self.inner_id = self.canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.columnconfigure(0, weight=1)
        inner.rowconfigure(0, weight=1)
        inner.bind("<Configure>", lambda _e: self.on_size())
        self.canvas.bind("<Configure>", lambda e: self.on_size(e.width))
        for key in [k for k, _text in self.TABS] + ['presets', 'analytics']:
            # Utility pages use the same canvas/sidebar as the seven main tabs.
            page = tk.Frame(inner, bg=App.BG)
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = page
        self.build_keys(self.pages["keys"])
        self.build_discord(self.pages["discord"])
        self.build_family(self.pages["family"])
        self.build_presets(self.pages["presets"])
        self.build_analytics(self.pages["analytics"])
        self.build_recovery(self.pages["recovery"])
        self.build_roblox(self.pages["roblox"])
        self.build_detection(self.pages["detection"])
        self.build_themes(self.pages["app"])
        self.update_idletasks()
        # opens tall enough to show the whole Configs tab (capped to the screen in __init__);
        # a taller page on another tab is reached by scrolling
        try:
            shown = self.pages["family"].winfo_reqheight()
        except (KeyError, tk.TclError):
            shown = inner.winfo_reqheight()
        self.canvas.configure(height=shown)

        # Footer: status on the left, The Bums GitHub shortcut on the right.
        # The Discord Settings tab and notifications still work; only its footer icon is hidden.
        self.status = tk.Label(foot, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                               anchor="w", wraplength=170, justify="left")
        self.status.pack(side="left", fill="x", expand=True)
        links = tk.Frame(foot, bg=App.BG)
        links.pack(side="right")
        px = max(14, round(16 * max(1.0, self.winfo_fpixels("1i") / 96)))
        # GitHub icon opens the official The Bums Macro repository.
        self.gh_dim, self.gh_hi = tinted_icon(App.SUB, px), tinted_icon(App.TEXT, px)
        if self.gh_dim is not None and self.gh_hi is not None:
            gh = tk.Label(links, image=self.gh_dim, bg=App.BG, bd=0, cursor="hand2")
            gh.bind("<Enter>", lambda _e: gh.configure(image=self.gh_hi))
            gh.bind("<Leave>", lambda _e: gh.configure(image=self.gh_dim))
        else:
            gh = tk.Label(links, text="GitHub", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                          cursor="hand2")
            gh.bind("<Enter>", lambda _e: gh.configure(fg=App.TEXT))
            gh.bind("<Leave>", lambda _e: gh.configure(fg=App.SUB))
        gh.pack(side="left", padx=(16, 0))
        gh.bind("<Button-1>", lambda _e: webbrowser.open(GITHUB_URL))
        self.show_tab(tab)

    def on_size(self, width=None):
        """Keep the pages as wide as the window, wrap the notes to it, show the scrollbar only if needed."""
        try:
            inner = self.canvas.nametowidget(self.canvas.itemcget(self.inner_id, "window"))
            if width is not None:
                self.canvas.itemconfigure(self.inner_id, width=width)
                wrap = max(200, width - 34)
                if wrap != self.wrap_w:
                    self.wrap_w = wrap
                    active = getattr(self, 'cur_tab', None)
                    if active in self.pages:
                        self.rewrap(self.pages[active])
                        self._wrapped_pages[active] = wrap
            page = self.pages.get(getattr(self, "cur_tab", None))
            need = page.winfo_reqheight() if page is not None else inner.winfo_reqheight()
            self.canvas.configure(scrollregion=(0, 0, 1, need))
            if need > self.canvas.winfo_height() > 1:
                self.vscroll.grid()
            else:
                self.vscroll.grid_remove()
                self.canvas.yview_moveto(0)
        except tk.TclError:
            pass

    def rewrap(self, widget):
        for w in widget.winfo_children():
            if isinstance(w, tk.Label) and int(w.cget("wraplength") or 0) > 0:
                w.configure(wraplength=self.wrap_w)
            self.rewrap(w)

    def on_wheel(self, e):
        if self._subpages:
            page = self._subpages[-1]
            # Text widgets have their own class bindings; do not scroll them twice.
            if isinstance(e.widget, tk.Text):
                return
            canvas = getattr(page, 'canvas', None)
            if canvas is not None:
                canvas.yview_scroll(-1 if e.delta > 0 else 1, 'units')
                return 'break'
            return
        if self.vscroll.winfo_ismapped():
            self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def retheme(self, tab):
        """Rebuild the embedded page using the newly chosen theme."""
        self.commit()
        self.build_ui(tab)
        self.app.keep_settings_on_top()

    # ----- look -----
    def setup_styles(self):
        pass    # nothing to style: the dropdown and theme cards are custom widgets

    def card(self, parent, title, note=None, hot=False):
        """hot=True: a brighter, bigger title and note (for a card that must not be overlooked)."""
        outer = tk.Frame(parent, bg=App.CARD, highlightbackground=App.BORDER,
                         highlightthickness=App.CARD_BW)
        outer.pack(fill="x", pady=6)
        inner = tk.Frame(outer, bg=App.CARD)
        inner.pack(fill="x", padx=16, pady=14)
        tk.Label(inner, text=title, font=(App.FONT, 10 if hot else 8, "bold"),
                 fg=App.TEXT if hot else App.SUB, bg=App.CARD,
                 anchor="w").pack(fill="x")
        if note:
            tk.Label(inner, text=note, font=(App.FONT, 9), fg=App.TEXT if hot else App.SUB,
                     bg=App.CARD,
                     anchor="w", justify="left",
                     wraplength=self.wrap_w).pack(fill="x", pady=(2, 0))
        tk.Frame(inner, height=8, bg=App.CARD).pack()
        return inner

    def check(self, parent, text, var, command, disabled=False):
        return switch_row(parent, text, var, command, App.CARD, App.TEXT,
                          disabled=disabled)

    def entry(self, parent, var, show=None):
        e = tk.Entry(parent, textvariable=var, show=show, font=(App.FONT, 10),
                     bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT, relief="flat",
                     disabledbackground=App.DIS_FILL, disabledforeground=App.DIS_TEXT,
                     highlightthickness=1, highlightbackground=App.BORDER,
                     highlightcolor=App.ACCENT)
        e.pack(fill="x", ipady=5)
        return e

    def flat_button(self, parent, text, command):
        b = tk.Label(parent, text=text, font=(App.FONT, 9, "bold"), fg=App.ACCENT_TEXT,
                     bg=App.ACCENT_BG, padx=14, pady=6, cursor="hand2",
                     highlightthickness=1, highlightbackground=App.ACCENT_BG,
                     highlightcolor=App.ACCENT_BG)
        b.bind("<Button-1>", lambda _e: command())
        b.bind("<Enter>", lambda _e: b.configure(bg=App.ACCENT_BG_HOVER,
                                                 highlightbackground=App.ACCENT_LINE))
        b.bind("<Leave>", lambda _e: b.configure(bg=App.ACCENT_BG,
                                                 highlightbackground=App.ACCENT_BG))
        return b

    def hint(self, parent, text="", color=None):
        lbl = tk.Label(parent, text=text, font=(App.FONT, 8), fg=color or App.SUB,
                       bg=App.CARD, anchor="w", justify="left", wraplength=self.wrap_w)
        lbl.pack(fill="x", pady=(4, 0))
        return lbl

    # ----- tabs -----
    def build_tab_bar(self):
        """Persistent left sidebar; Dashboard and Settings share the same OS window."""
        shell = tk.Frame(self, bg=App.BG)
        shell.pack(fill="both", expand=True)
        sidebar = tk.Frame(shell, width=192, bg=App.CARD,
                           highlightbackground=App.BORDER, highlightthickness=1)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="THE BUMS", bg=App.CARD, fg=App.TEXT,
                 font=(App.FONT, 14, "bold"), anchor="w").pack(fill="x", padx=18, pady=(24, 2))
        tk.Label(sidebar, text="SETTINGS", bg=App.CARD, fg=App.SUB,
                 font=(App.FONT, 8, "bold"), anchor="w").pack(fill="x", padx=18, pady=(0, 18))
        back = tk.Label(sidebar, text="‹  Back to Dashboard", font=(App.FONT, 10, "bold"),
                        bg=App.FIELD, fg=App.TEXT, anchor="w", padx=14, pady=12,
                        cursor="hand2")
        back.pack(fill="x", padx=12, pady=(0, 16))
        back.bind("<Button-1>", lambda _e: self.close())
        back.bind("<Enter>", lambda _e: back.configure(bg=App.FIELD_HOVER))
        back.bind("<Leave>", lambda _e: back.configure(bg=App.FIELD))
        tk.Frame(sidebar, bg=App.BORDER, height=1).pack(fill="x", padx=12, pady=(0, 10))
        for key, caption in self.TABS:
            entry = tk.Frame(sidebar, bg=App.CARD, cursor="hand2")
            entry.pack(fill="x", padx=8, pady=2)
            marker = tk.Frame(entry, bg=App.CARD, width=3)
            marker.pack(side="left", fill="y")
            label = tk.Label(entry, text=caption, font=(App.FONT, 10, "bold"),
                             fg=App.SUB, bg=App.CARD, anchor="w", padx=14,
                             pady=10, cursor="hand2")
            label.pack(side="left", fill="x", expand=True)
            for target in (entry, marker, label):
                target.bind('<Button-1>', lambda _e, k=key: self.show_tab(k))
            self.tab_widgets[key] = (label, marker)
        self.content_host = tk.Frame(shell, bg=App.BG)
        self.content_host.pack(side="left", fill="both", expand=True)
        heading = tk.Frame(self.content_host, bg=App.BG)
        heading.pack(side="top", fill="x", padx=24, pady=(22, 8))
        self.page_heading = tk.Label(heading, text="", bg=App.BG, fg=App.TEXT,
                                     font=(App.FONT, 17, "bold"), anchor="w")
        self.page_heading.pack(side="left")
        self.flat_button(heading, "Dashboard", self.close).pack(side="right")

    def show_tab(self, key):
        if not self.close_subpages():
            return
        if key == getattr(self, 'cur_tab', None):
            return  # no redundant redraw when clicking the already selected tab
        self.cancel_capture()
        prev = getattr(self, "cur_tab", None)
        if prev in self.pages:
            self._tab_yview[prev] = self.canvas.yview()[0]
        job = getattr(self, "tab_job", None)
        if job:                              # a switch still animating: finish it at once
            try:
                self.after_cancel(job)
                self.canvas.coords(self.inner_id, 0, 0)
            except tk.TclError:
                pass
            self.tab_job = None
        animate = (animations_on() and prev in self.pages and prev != key
                   and prev not in ('presets', 'analytics')
                   and key not in ('presets', 'analytics'))
        if not animate:
            for k, (lbl, line) in self.tab_widgets.items():
                on = k == ("family" if key in ("presets", "analytics") else key)
                lbl.configure(fg=App.TEXT if on else App.SUB,
                              bg=App.FIELD if on else App.CARD)
                line.configure(bg=App.ACCENT if on else App.CARD)
        self.page_heading.configure(text={**dict(self.TABS),
                                          'presets': 'Config Presets',
                                          'analytics': 'Session Analytics'}[key])
        self.pages[key].tkraise()
        if self._wrapped_pages.get(key) != self.wrap_w:
            self.rewrap(self.pages[key])
            self._wrapped_pages[key] = self.wrap_w
        if key == 'presets':
            self.refresh_presets()
        elif key == 'analytics':
            self.refresh_analytics(force=False)
        self.cur_tab = key
        self.on_size()                       # scroll extent / scrollbar follow this page
        self.canvas.yview_moveto(self._tab_yview.get(key, 0.0))
        self.say("")
        if animate:
            self.animate_tab(prev, key)

    def animate_tab(self, old, new, steps=6, delay=15):
        """Animate just the sidebar highlight, not the full content canvas.

        Moving the entire canvas on every animation frame invalidated large Tk
        regions and looked like the settings were reloading on every click.
        """
        def paint(k):
            for name, (lbl, line) in self.tab_widgets.items():
                if name == new:
                    lbl.configure(fg=mix_color(App.SUB, App.TEXT, k),
                                  bg=App.FIELD)
                    line.configure(bg=mix_color(App.CARD, App.ACCENT, k))
                elif name == old:
                    lbl.configure(fg=mix_color(App.TEXT, App.SUB, k),
                                  bg=App.CARD)
                    line.configure(bg=mix_color(App.ACCENT, App.CARD, k))
                else:
                    lbl.configure(fg=App.SUB, bg=App.CARD)
                    line.configure(bg=App.CARD)
            # Keep the page content stationary: the sidebar is the only animation.

        def step(i=1):
            try:
                paint(_ease_out(min(1.0, i / steps)))
            except (tk.TclError, ValueError):
                self.tab_job = None
                return
            self.tab_job = self.after(delay, step, i + 1) if i < steps else None
        try:
            paint(0)
        except (tk.TclError, ValueError):
            return
        step()

    # ----- keybinds tab -----
    def build_keys(self, page):
        c = self.card(page, "HOTKEYS", "Work even while Roblox is focused.")
        for bind_id, (label, _default) in HOTKEY_BINDS.items():
            self.key_row(c, bind_id, label)
        c = self.card(page, "IN-GAME KEYS",
                      "Set these to match your keybinds in Roblox.")
        for bind_id, (label, _default) in GAME_BINDS.items():
            self.key_row(c, bind_id, label)
        reset = tk.Label(c, text="Reset all keybinds to default", font=(App.FONT, 9),
                         fg=App.SUB, bg=App.CARD, cursor="hand2")
        reset.pack(anchor="e", pady=(8, 0))
        reset.bind("<Button-1>", lambda _e: self.reset_keybinds())
        reset.bind("<Enter>", lambda _e: reset.configure(fg=App.TEXT))
        reset.bind("<Leave>", lambda _e: reset.configure(fg=App.SUB))

    def build_monitor_card(self, page):
        """More than one screen: pick the monitor the macro looks at and clicks on."""
        mons = list_monitors()
        c = self.card(page, "MONITOR",
                      "Using more than one screen? Pick the monitor Roblox is on - the macro "
                      "only looks at and clicks on that one.")
        if not mons:
            self.hint(c, "Could not read your monitors.", "#f87171")
            return
        items = []
        for i, m in enumerate(mons, 1):
            label = f"Monitor {i}  \u00b7  {m['width']}\u00d7{m['height']}"
            if m["left"] == 0 and m["top"] == 0:
                label += "  \u00b7  main"
            items.append((i, label, (str(i), "#10223d", "#60a5fa"), None))
        cur = settings["monitor"] if settings["monitor"] <= len(mons) else 1
        self.monitor_dd = ModernDropdown(c, items, cur, self.on_monitor_pick)
        self.monitor_dd.pack(fill="x")
        self.hint(c, "Change it before pressing Start. After switching monitors, pick the "
                     "failsafe spot again (Configs > Failsafe).")

    def on_monitor_pick(self, key):
        if running():
            self.say("Stop the macro before changing the monitor.", error=True)
            self.monitor_dd.value = min(settings["monitor"], len(self.monitor_dd.order))
            self.monitor_dd.render_trigger()
            return
        settings["monitor"] = int(key)
        apply_settings()
        save_stats()
        self.say(f"Monitor {key} selected", good=True)

    def key_row(self, parent, bind_id, label):
        row = tk.Frame(parent, bg=App.CARD)
        row.pack(fill="x", pady=4)
        tk.Label(row, text=label, font=(App.FONT, 10), fg=App.TEXT,
                 bg=App.CARD).pack(side="left")
        btn = KeyButton(row, settings["keybinds"][bind_id],
                        lambda b=bind_id: self.start_capture(b))
        btn.pack(side="right")
        self.key_buttons[bind_id] = btn

    def refresh_key_buttons(self):
        for bind_id, btn in self.key_buttons.items():
            btn.show_key(settings["keybinds"][bind_id])

    def start_capture(self, bind_id):
        if running():
            self.say("Stop the macro before changing keybinds.", error=True)
            return
        self.cancel_capture()
        self.capturing = bind_id
        self.key_buttons[bind_id].show_capturing()
        unregister_hotkeys()    # so pressing e.g. F8 here doesn't start the macro
        self.capture_hook = keyboard.on_press(
            lambda e: ev.put(("captured", e.name, bool(getattr(e, "is_keypad", False)))))
        self.say(f"Press the new key for {BIND_LABELS[bind_id]} (Esc to cancel)")

    def cancel_capture(self):
        if self.capturing is None:
            return
        if self.capture_hook is not None:
            try:
                keyboard.unhook(self.capture_hook)
            except (KeyError, ValueError):
                pass
            self.capture_hook = None
        self.capturing = None
        self.refresh_key_buttons()
        register_hotkeys()

    def on_captured(self, name, keypad):
        """A key was pressed while a button was waiting for one."""
        bind_id = self.capturing
        if bind_id is None:
            return
        self.cancel_capture()
        name = name.lower()
        if name == "esc":
            self.say("Cancelled")
            return
        if bind_id in GAME_BINDS:
            key = to_game_key(name, keypad)
            if key is None:
                self.say(f"'{name}' can't be pressed by the macro - try another key.",
                         error=True)
                return
        else:
            key = name
        for other, value in settings["keybinds"].items():
            if other != bind_id and value == key:
                self.say(f"{key.upper()} is already used by {BIND_LABELS[other]}.", error=True)
                return
        settings["keybinds"][bind_id] = key
        self.keybinds_changed()
        self.say(f"{BIND_LABELS[bind_id]} = {key.upper()}", good=True)

    def reset_keybinds(self):
        if running():
            self.say("Stop the macro before changing keybinds.", error=True)
            return
        self.cancel_capture()
        settings["keybinds"] = dict(DEFAULT_KEYBINDS)
        self.keybinds_changed()
        self.say("Keybinds reset to default", good=True)

    def keybinds_changed(self):
        apply_settings()
        register_hotkeys()
        save_stats()
        self.refresh_key_buttons()
        self.app.refresh_hotkeys()

    # ----- discord tab -----
    def build_discord(self, page):
        wh = settings["webhook"]
        self.v_url = tk.StringVar(value=wh["url"])
        self.v_mention = tk.BooleanVar(value=wh["mention"])
        self.v_disconnect_ping = tk.BooleanVar(value=wh.get("notify_disconnect_ping", True))
        self.v_uid = tk.StringVar(value=wh["user_id"])
        self.v_hourly = tk.BooleanVar(value=wh["hourly_graph"])
        self.v_hours = tk.StringVar(value=str(wh["graph_hours"]))
        self.v_mission = tk.BooleanVar(value=wh["notify_mission"])
        self.v_error = tk.BooleanVar(value=wh["notify_error"])
        self.v_bot = tk.BooleanVar(value=wh["use_bot"])
        self.v_token = tk.StringVar(value=wh["bot_token"])
        self.v_channel = tk.StringVar(value=wh["channel_id"])
        self.v_show_token = tk.BooleanVar(value=False)

        c = self.card(page, "CONNECTION",
                      "Send the Discord messages with a webhook, or with a bot - a bot can also be "
                      "controlled from Discord with commands like !start, !pause and !stop.")
        self.check(c, "Use a bot instead of a webhook", self.v_bot, self.on_bot_toggle)

        c = self.card(page, "WEBHOOK", "Optional. Leave the URL empty to keep Discord off.")
        self.wh_outer = c.master
        self.url_entry = self.entry(c, self.v_url, show="\u2022")
        self.hint_url = self.hint(c, "", "#f87171")
        row = tk.Frame(c, bg=App.CARD)
        row.pack(fill="x", pady=(6, 0))
        self.v_show = tk.BooleanVar(value=False)
        show = tk.Frame(row, bg=App.CARD)
        show.pack(side="left")
        sw = ToggleSwitch(show, self.v_show, self.toggle_show, parent_bg=App.CARD)
        sw.pack(side="left")
        lbl = tk.Label(show, text="Show URL", font=(App.FONT, 9), fg=App.SUB, bg=App.CARD,
                       cursor="hand2")
        lbl.pack(side="left", padx=(8, 0))
        lbl.bind("<Button-1>", sw.flip)
        self.flat_button(row, "Send test message", self.test_webhook).pack(side="right")
        self.hint(c, "By Hemo")
        self.hint(c, "Loot icons are attached automatically when an inline emoji is unavailable. "
                     "Female Raid has built-in emoji IDs; optional entries override the defaults.")
        emoji_options = tk.Frame(c, bg=App.CARD)
        self.flat_button(c, "Loot emoji IDs (optional)",
                         lambda: (emoji_options.pack_forget() if emoji_options.winfo_manager()
                                  else emoji_options.pack(fill="x", pady=(6, 0)), self.on_size())).pack(anchor="w", pady=(4, 0))
        saved_ids = wh.get("loot_emoji_ids", {})
        if not isinstance(saved_ids, dict):
            saved_ids = {}
        self.v_loot_emoji_ids = {}
        for key, label in (("vessel", "Scarlet Blossom"), ("crystal_necklace", "Crystal Necklace"),
                           ("female_scars", "Female Scars"), ("female_shard", "Female Shard"),
                           ("attack_vessel", "Primordial Devil")):
            var = tk.StringVar(value=str(saved_ids.get(key, "")))
            self.v_loot_emoji_ids[key] = var
            tk.Label(emoji_options, text=label, bg=App.CARD, fg=App.SUB,
                     font=(App.FONT, 9), anchor="w").pack(fill="x", pady=(4, 1))
            self.entry(emoji_options, var)
            var.trace_add("write", lambda *_: self.save_soon())

        c = self.card(page, "BOT", "Your bot posts the messages and listens for commands in one channel.")
        self.bot_outer = c.master
        for label, var, secret in (("Bot token", self.v_token, True),
                                   ("Channel ID", self.v_channel, False),
                                   ("Your user ID  (only you can use the commands)", self.v_uid, False)):
            tk.Label(c, text=label, font=(App.FONT, 9), fg=App.SUB, bg=App.CARD,
                     anchor="w").pack(fill="x", pady=(8, 2))
            e = self.entry(c, var, show="\u2022" if secret else None)
            if secret:
                self.token_entry = e
        self.hint_bot = self.hint(c, "", "#f87171")
        row = tk.Frame(c, bg=App.CARD)
        row.pack(fill="x", pady=(6, 0))
        show = tk.Frame(row, bg=App.CARD)
        show.pack(side="left")
        sw = ToggleSwitch(show, self.v_show_token, self.toggle_show_token, parent_bg=App.CARD)
        sw.pack(side="left")
        lbl = tk.Label(show, text="Show token", font=(App.FONT, 9), fg=App.SUB, bg=App.CARD,
                       cursor="hand2")
        lbl.pack(side="left", padx=(8, 0))
        lbl.bind("<Button-1>", sw.flip)
        self.flat_button(row, "Send test message", self.test_webhook).pack(side="right")
        self.hint(c, "Commands:  " + BOT_COMMANDS_TEXT + "\n"
                     "Setup: discord.com/developers > New Application > Bot. Turn on Message Content "
                     "Intent, copy the token, then invite the bot to your server with View Channel, "
                     "Send Messages, Attach Files and Read Message History. Channel ID: Developer "
                     "Mode on, right-click the channel > Copy Channel ID.")

        c = self.card(page, "MESSAGES")
        self.msgs_outer = c.master
        self.check(c, "Post my stats + a screenshot after every mission / raid", self.v_mission,
                   self.on_toggle)
        self.check(c, "Message me when the macro hits an error", self.v_error, self.on_toggle)
        self.check(c, "Mention me in error messages", self.v_mention, self.on_toggle)
        self.check(c, "Ping my Discord User ID when Roblox disconnects",
                   self.v_disconnect_ping, self.on_toggle)
        self.hint(c, 'On by default. Auto Reconnect needs to be ON to detect disconnects. '
                     'Configure the User ID and a webhook/bot. Sends only one ping per disconnect.')
        row = tk.Frame(c, bg=App.CARD)
        row.pack(fill="x", pady=(4, 0))
        tk.Label(row, text="User ID", font=(App.FONT, 10), fg=App.TEXT,
                 bg=App.CARD).pack(side="left", padx=(0, 10))
        inner = tk.Frame(row, bg=App.CARD)
        inner.pack(side="left", fill="x", expand=True)
        self.uid_entry = self.entry(inner, self.v_uid)
        self.hint_uid = self.hint(c, self.UID_HELP)

        c = self.card(page, "STATS GRAPH")
        self.check(c, "Send a stats graph on an interval", self.v_hourly, self.on_toggle)
        row = tk.Frame(c, bg=App.CARD)
        row.pack(fill="x", pady=(4, 0))
        tk.Label(row, text="Every", font=(App.FONT, 10), fg=App.TEXT,
                 bg=App.CARD).pack(side="left", padx=(0, 8))
        self.hours_spin = tk.Spinbox(row, from_=1, to=MAX_GRAPH_HOURS, width=4,
                                     textvariable=self.v_hours, command=self.save_soon,
                                     font=(App.FONT, 10), justify="center", bg=App.LOGBG,
                                     fg=App.TEXT, insertbackground=App.TEXT,
                                     buttonbackground=App.FIELD, relief="flat",
                                     highlightthickness=1, highlightbackground=App.BORDER,
                                     highlightcolor=App.ACCENT)
        self.hours_spin.pack(side="left", ipady=3)
        tk.Label(row, text="hour(s)", font=(App.FONT, 10), fg=App.TEXT,
                 bg=App.CARD).pack(side="left", padx=(8, 0))
        self.flat_button(row, "Send test graph", self.test_graph).pack(side="right")
        self.hint(c, "Sent while the macro is running. It never pings you.")

        for var in (self.v_url, self.v_uid, self.v_hours, self.v_token, self.v_channel):
            var.trace_add("write", lambda *_: self.save_soon())
        self.update_dependents()
        self.show_bot_cards(redraw=False)

    def toggle_show(self):
        self.url_entry.configure(show="" if self.v_show.get() else "\u2022")

    def toggle_show_token(self):
        self.token_entry.configure(show="" if self.v_show_token.get() else "\u2022")

    def show_bot_cards(self, redraw=True):
        """Bot switch on: the BOT card replaces the WEBHOOK card."""
        on = bool(self.v_bot.get())
        self.wh_outer.pack_forget()
        self.bot_outer.pack_forget()
        (self.bot_outer if on else self.wh_outer).pack(fill="x", pady=6, before=self.msgs_outer)
        if redraw:
            self.on_size()

    def on_bot_toggle(self):
        self.show_bot_cards()
        self.commit()

    def update_dependents(self):
        # Shared with bot command authorization and the separate disconnect ping.
        self.uid_entry.configure(state="normal")

    def on_toggle(self):
        self.update_dependents()
        self.commit()

    def test_webhook(self):
        self.commit()
        if not webhook_url():
            self.say("Fill in the bot token and the channel ID first." if self.v_bot.get()
                     else "Paste a valid webhook URL first.", error=True)
            return
        self.say("Sending test message...")

        def work():
            try:
                png = cv2.imencode(".png", grab_roblox())[1].tobytes()
                embed = dict(mission_embed(("completed",), set()),
                             title="Test message  ·  the webhook works")
                ok, msg = post_webhook("Test message from thebums - the webhook works.",
                                       png=png, embed=embed)
            except Exception as e:  # noqa: BLE001
                ok, msg = False, f"Could not take the screenshot: {type(e).__name__}: {e}"
            ev.put(("settings_msg", "Test message sent" if ok else msg, not ok, ok))
        threading.Thread(target=work, daemon=True).start()

    def test_graph(self):
        self.commit()
        if not webhook_url():
            self.say("Fill in the bot token and the channel ID first." if self.v_bot.get()
                     else "Paste a valid webhook URL first.", error=True)
            return
        self.say("Building the graph...")

        def work():
            try:
                ok, msg = send_stats_graph("Test graph", partial=True)
            except Exception as e:  # noqa: BLE001
                ok, msg = False, f"Could not build the graph: {type(e).__name__}: {e}"
            ev.put(("settings_msg", "Test graph sent" if ok else msg, not ok, ok))
        threading.Thread(target=work, daemon=True).start()

    # ----- in-page Config Presets and Session Analytics -----
    def utility_header(self, page, description):
        bar = tk.Frame(page, bg=App.BG)
        bar.pack(fill='x', pady=(4, 12))
        self.flat_button(bar, '‹  Back to Macros',
                         lambda:self.show_tab('family')).pack(side='left')
        tk.Label(page, text=description, bg=App.BG, fg=App.SUB,
                 font=(App.FONT, 9), justify='left', anchor='w',
                 wraplength=self.wrap_w).pack(fill='x', pady=(0, 8))

    def build_presets(self, page):
        self.utility_header(
            page, 'Save ALL local settings, including every macro timing and recovery option. '
                  'Generate a standalone offline code to share portable settings safely.')
        c = self.card(page, 'SAVED CONFIGURATION PRESETS')
        self.preset_family_label = tk.Label(c, bg=App.CARD, fg=App.SUB,
                                            font=(App.FONT, 9), anchor='w')
        self.preset_family_label.pack(fill='x', pady=(0, 8))
        list_frame = tk.Frame(c, bg=App.CARD)
        list_frame.pack(fill='x')
        self.preset_list = tk.Listbox(list_frame, bg=App.LOGBG, fg=App.TEXT,
                                      font=(App.FONT, 10), height=7, relief='flat',
                                      selectbackground=App.ACCENT, exportselection=False,
                                      highlightthickness=1, highlightbackground=App.BORDER)
        sb = ttk.Scrollbar(list_frame, command=self.preset_list.yview)
        self.preset_list.configure(yscrollcommand=sb.set)
        self.preset_list.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        self.preset_list.bind('<<ListboxSelect>>', self.preset_selection_changed)
        tk.Label(c, text='Preset name (Save / Duplicate / Rename)',
                 bg=App.CARD, fg=App.SUB, font=(App.FONT, 9),
                 anchor='w').pack(fill='x', pady=(12, 4))
        self.preset_name = tk.StringVar()
        self.entry(c, self.preset_name)
        for group in ((('Save All Settings', 'save'), ('Apply', 'apply'),
                       ('Duplicate', 'duplicate')),
                      (('Rename', 'rename'), ('Delete', 'delete'))):
            actions = tk.Frame(c, bg=App.CARD)
            actions.pack(fill='x', pady=(8, 1))
            for label, operation in group:
                self.flat_button(actions, label,
                                 lambda x=operation:self.preset_action(x)).pack(
                    side='left', padx=(0, 6), pady=2)
        share = self.card(page, 'SHARE / IMPORT PRESET (OFFLINE)')
        self.hint(share, 'Generate a self-contained code for the selected preset, then Copy. '
                  'To import, paste a code and click Import. No server, login or API needed.')
        self.preset_code = tk.Text(share, height=5, wrap='char',
                                   bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT,
                                   font=('Consolas', 9), relief='flat', bd=1,
                                   highlightthickness=1, highlightbackground=App.BORDER)
        self.preset_code.pack(fill='x', pady=(9, 8))
        actions = tk.Frame(share, bg=App.CARD)
        actions.pack(fill='x')
        for label, operation in (('Generate Share Code', 'export'),
                                 ('Copy Code', 'copy'), ('Import Code', 'import')):
            self.flat_button(actions, label,
                             lambda x=operation:self.preset_action(x)).pack(
                side='left', padx=(0, 6), pady=2)
        self.hint(share, 'Shared codes exclude private-server PS Code, Discord token, '
                  'webhook URL, Discord user/channel IDs and device-specific window data. '
                  'Import saves a new preset; it does NOT apply it automatically. '
                  'After applying an imported preset, reconfigure private credentials.')
        self.preset_notice = tk.Label(share, text='', bg=App.CARD, fg=App.SUB,
                                      font=(App.FONT, 9), anchor='w',
                                      justify='left', wraplength=self.wrap_w)
        self.preset_notice.pack(fill='x', pady=(9, 0))
        self.preset_pending = None

    def preset_selection_changed(self, _event=None):
        self.preset_pending = None

    def refresh_presets(self, select_name=None):
        if not hasattr(self, 'preset_list'):
            return
        old = select_name if select_name is not None else self.preset_selected()
        self.preset_family_label.configure(
            text='All macros and settings · Legacy presets are supported')
        presets = preset_store().list()
        names = tuple(sorted(presets, key=str.casefold))
        if names != self.preset_list.get(0, 'end'):
            # Rebuild the Listbox only when names actually change; on navigation
            # keep its selection and scroll position without a visual reset.
            self.preset_list.delete(0, 'end')
            for name in names:
                self.preset_list.insert('end', name)
        if old:
            names = self.preset_list.get(0, 'end')
            if old in names:
                idx = names.index(old)
                self.preset_list.selection_set(idx)
                self.preset_list.see(idx)
        self.preset_pending = None

    def preset_selected(self):
        sel = self.preset_list.curselection()
        return self.preset_list.get(sel[0]) if sel else None

    def preset_message(self, text, error=False):
        self.preset_notice.configure(text=text, fg='#f87171' if error else '#34d399')

    def preset_action(self, operation):
        # Import/export are local-only operations and never interact with Roblox.
        if (operation not in ('export', 'copy', 'import') and
                (running() or (state.get('session_active') and not state.get('user_stopped')))):
            self.preset_message('Stop the active macro before changing presets.', error=True)
            return
        selected = self.preset_selected()
        name = self.preset_name.get().strip()
        try:
            store = preset_store()
            if operation == 'save':
                if not name:
                    raise ValueError('Enter a new preset name first.')
                existing = store.list().get(name)
                if existing and self.preset_pending != ('overwrite', name):
                    self.preset_pending = ('overwrite', name)
                    self.preset_message('Preset exists. Click Save All Settings again to overwrite.', error=True)
                    return
                self.commit()
                store.save(name, settings)
                self.refresh_presets(name)
                self.preset_message(f'Saved all settings: {name}')
            elif operation == 'apply':
                if not selected:
                    raise ValueError('Select a preset to apply.')
                self.commit()
                record = store.list().get(selected, {})
                shared = bool(record.get('shared'))
                if shared and self.preset_pending != ('apply-shared', selected):
                    self.preset_pending = ('apply-shared', selected)
                    self.preset_message(
                        'Imported preset: click Apply again to replace your portable settings. '
                        'Private credentials stay local and Auto Reconnect will be disabled.',
                        error=True)
                    return
                values = store.load(selected, settings['family'])
                old_family = settings['family']
                old_theme = settings['theme']
                if shared:
                    # Retain THIS user's secret credentials, not the sender's.
                    if isinstance(values.get('webhook'), dict):
                        values['webhook'] = {**settings['webhook'], **values['webhook']}
                    if isinstance(values.get('reconnect'), dict):
                        values['reconnect'] = {**settings['reconnect'], **values['reconnect']}
                        values['reconnect']['enabled'] = False
                if 'timings' in values:
                    settings['timings'].clear()
                    apply_timings(values['timings'])
                # load_settings() only enables valid reconnect setups; explicitly
                # clear the previous enabled state before loading the snapshot.
                if 'reconnect' in values:
                    settings['reconnect']['enabled'] = False
                load_settings({k: v for k, v in values.items() if k != 'timings'})
                # Legacy presets never stored the other settings: don't reset them.
                if shared:
                    settings['reconnect']['enabled'] = False
                if family_is_raid(old_family) != raid_counting():
                    report_rebase()
                    push_stats(save=False)
                apply_settings()
                save_stats()
                save_timings()
                register_hotkeys()
                bot_restart()
                if old_theme != settings['theme']:
                    self.app.set_theme(settings['theme'])
                self.app.topmost.set(bool(settings['always_on_top']))
                self.app.root.attributes('-topmost', bool(settings['always_on_top']))
                apply_opacity(self.app.root)
                self.app.refresh_labels()
                try:
                    from grid114.profile_analytics import profile_signature
                    state['analytics_preset'] = (selected, profile_signature(settings))
                except Exception:
                    state.pop('analytics_preset',None)  # analytics must not affect Apply
                log(f'Config preset applied: {selected}')
                self.build_ui('presets')
                self.refresh_presets(selected)
                note = ('Apply complete. Reconfigure private PS Code / Discord credentials '
                        'if needed; shared presets leave Auto Reconnect disabled.'
                        if shared else f'Applied all saved settings: {selected}')
                self.preset_message(note)
            elif operation == 'duplicate':
                if not selected or not name:
                    raise ValueError('Select a preset and enter its new name.')
                store.duplicate(selected, name)
                self.refresh_presets(name)
                self.preset_message(f'Duplicated: {name}')
            elif operation == 'rename':
                if not selected or not name:
                    raise ValueError('Select a preset and enter its new name.')
                store.rename(selected, name)
                self.refresh_presets(name)
                self.preset_message(f'Renamed to: {name}')
            elif operation == 'delete':
                if not selected:
                    raise ValueError('Select a preset to delete.')
                if self.preset_pending != ('delete', selected):
                    self.preset_pending = ('delete', selected)
                    self.preset_message(f'Click Delete again to remove {selected}.', error=True)
                    return
                store.delete(selected)
                self.refresh_presets()
                self.preset_message(f'Deleted: {selected}')
            elif operation == 'export':
                if not selected:
                    raise ValueError('Select a saved preset to generate its share code.')
                code = store.export_code(selected)
                self.preset_code.delete('1.0', 'end')
                self.preset_code.insert('1.0', code)
                self.preset_message('Self-contained share code generated. Click Copy Code.')
            elif operation == 'copy':
                code = self.preset_code.get('1.0', 'end-1c').strip()
                if not code:
                    raise ValueError('Generate or paste a code first.')
                self.clipboard_clear()
                self.clipboard_append(code)
                self.update_idletasks()
                self.preset_message('Code copied to clipboard.')
            elif operation == 'import':
                code = self.preset_code.get('1.0', 'end-1c')
                imported = store.import_code(code)
                self.refresh_presets(imported)
                self.preset_message(f'Imported preset: {imported}. Select Apply to use it.')
        except (KeyError, ValueError, OSError, TypeError) as exc:
            self.preset_pending = None
            self.preset_message(str(exc), error=True)

    def open_session_explorer(self):
        from thebums_session_explorer_ui import open_explorer
        try:events=session_history().analytics_events()
        except OSError:events=[]
        open_explorer(self,events)

    def build_analytics(self, page):
        self.utility_header(page, 'Visual summary of locally recorded sessions. '
                            'Counts come from your existing Session History; no network access.')
        toolbar = tk.Frame(page, bg=App.BG)
        toolbar.pack(fill='x', pady=(0, 8))
        tk.Label(toolbar, text='Results from recorded events', bg=App.BG, fg=App.SUB,
                 font=(App.FONT, 9)).pack(side='left')
        self.flat_button(toolbar, 'Refresh', self.refresh_analytics).pack(side='right')
        self.flat_button(toolbar, 'Reset Analytics', self.reset_analytics_view).pack(side='right', padx=(0,6))
        self.flat_button(page, "Session Explorer & Export", self.open_session_explorer).pack(anchor="w",pady=(0,6))
        self.analytics_kpis = {}
        metrics = [('sessions', 'SESSIONS', App.ACCENT),
                   ('completed', 'COMPLETED', '#34d399'),
                   ('failed', 'FAILED', '#f87171'),
                   ('rate', 'COMPLETION RATE', '#60a5fa'),
                   ('reconnects', 'RECONNECTS', '#fbbf24'),
                   ('errors', 'ERRORS', '#c084fc')]
        for offset in (0, 3):
            line = tk.Frame(page, bg=App.BG)
            line.pack(fill='x', pady=3)
            for key, label, color in metrics[offset:offset+3]:
                tile = tk.Frame(line, bg=App.CARD, highlightbackground=App.BORDER,
                                highlightthickness=1)
                tile.pack(side='left', fill='both', expand=True, padx=(0, 6))
                tk.Label(tile, text=label, bg=App.CARD, fg=App.SUB,
                         font=(App.FONT, 8, 'bold')).pack(anchor='w', padx=12, pady=(11, 3))
                value = tk.Label(tile, text='—', bg=App.CARD, fg=color,
                                 font=(App.FONT, 19, 'bold'), anchor='w')
                value.pack(anchor='w', padx=12, pady=(0, 11))
                self.analytics_kpis[key] = value
        c = self.card(page, 'RESULTS BY SESSION',
                      'Most recent 12 sessions · green: completed · red: failed')
        self.analytics_chart = tk.Canvas(c, height=180, bg=App.CARD,
                                         highlightthickness=0, bd=0)
        self.analytics_chart.pack(fill='x', expand=True)
        self.analytics_chart.bind('<Configure>', lambda _e:self.draw_analytics_chart())
        self.analytics_chart.bind('<Motion>', self.on_analytics_chart_motion)
        self.analytics_chart.bind('<Leave>', self.hide_analytics_chart_tooltip)
        self.analytics_chart.bind('<Unmap>', self.hide_analytics_chart_tooltip)
        self._analytics_chart_rows = []
        self._analytics_chart_bars = []
        self._analytics_hover_index = None
        self._analytics_rendered = False
        self.analytics_last = self.card(page, 'LAST RECORDED SESSION')
        self.analytics_last_text = tk.Label(self.analytics_last, bg=App.CARD, fg=App.TEXT,
                                            font=(App.FONT, 9), anchor='w', justify='left',
                                            wraplength=self.wrap_w)
        self.analytics_last_text.pack(fill='x')
        self.analytics_rewards = self.card(page, 'SESSION REWARD ESTIMATES (BETA)',
                                           'Built-in and profiled Custom Macro modes · local journal · not confirmed earnings')
        self.analytics_rewards_text = tk.Label(self.analytics_rewards, bg=App.CARD, fg=App.TEXT,
                                               font=(App.FONT, 9), anchor='w', justify='left',
                                               wraplength=self.wrap_w)
        self.analytics_rewards_text.pack(fill='x')
        self.analytics_profiles = self.card(page, 'PROFILE COMPARISON (BETA)',
                                            'Finished sessions · configuration at Start, not verified game modifiers')
        self.analytics_profiles_text = tk.Label(self.analytics_profiles, bg=App.CARD, fg=App.TEXT,
                                                font=(App.FONT, 9), anchor='w', justify='left',
                                                wraplength=self.wrap_w)
        self.analytics_profiles_text.pack(fill='x')
        bench=self.card(page,'CUSTOM MACRO BENCHMARK (BETA)','Finished sessions only · grouped by macro file and saved version; estimates with coverage')
        self.analytics_custom_text=tk.Label(bench,bg=App.CARD,fg=App.TEXT,font=(App.FONT,9),anchor='w',justify='left',wraplength=self.wrap_w)
        self.analytics_custom_text.pack(fill='x')
        self.analytics_recent = self.card(page, 'RECENT SESSIONS')
        self.analytics_recent_rows = tk.Frame(self.analytics_recent, bg=App.CARD)
        self.analytics_recent_rows.pack(fill='x')
        self.analytics_note = tk.Label(page, bg=App.BG, fg=App.SUB,
                                       font=(App.FONT, 8), justify='left', anchor='w',
                                       wraplength=self.wrap_w)
        self.analytics_note.pack(fill='x', pady=(5, 8))

    def draw_analytics_chart(self):
        canvas = getattr(self, 'analytics_chart', None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete('all')
        self._analytics_chart_bars = []
        self._analytics_hover_index = None
        rows = self._analytics_chart_rows
        width = max(180, canvas.winfo_width())
        height = max(140, canvas.winfo_height())
        left, right, top, bottom = 35, width-12, 12, height-30
        if not rows:
            canvas.create_text(width/2, height/2, text='No recorded sessions yet',
                               fill=App.SUB, font=(App.FONT, 10))
            return
        max_v = max(1, *(r['completed']+r['failed'] for r in rows))
        for ratio in (0, 0.5, 1):
            y = bottom - (bottom-top)*ratio
            canvas.create_line(left, y, right, y, fill=App.BORDER)
            canvas.create_text(left-5, y, text=str(round(max_v*ratio)),
                               anchor='e', fill=App.SUB, font=(App.FONT, 8))
        step = (right-left)/len(rows)
        bw = min(29, max(9, step*0.52))
        for idx, row in enumerate(rows):
            x = left + step*(idx+0.5)
            complete = (bottom-top)*row['completed']/max_v
            failed = (bottom-top)*row['failed']/max_v
            if complete:
                canvas.create_rectangle(x-bw/2, bottom-complete, x+bw/2, bottom,
                                        fill='#34d399', outline='')
            if failed:
                canvas.create_rectangle(x-bw/2, bottom-complete-failed,
                                        x+bw/2, bottom-complete, fill='#f87171', outline='')
            canvas.create_text(x, bottom+12, text=str(idx+1), fill=App.SUB,
                               font=(App.FONT, 8))
            # Keep hover bounds in canvas coordinates. Even a zero-result session
            # can be inspected by pointing at its number along the x axis.
            self._analytics_chart_bars.append((idx, x, bw,
                                               bottom-complete-failed, bottom))

    def hide_analytics_chart_tooltip(self, _event=None):
        canvas = getattr(self, 'analytics_chart', None)
        if canvas is not None and canvas.winfo_exists():
            canvas.delete('analytics_hover')
            canvas.configure(cursor='')
        self._analytics_hover_index = None

    def on_analytics_chart_motion(self, event):
        """Show per-session values inside the canvas; no popup windows or re-render."""
        canvas = getattr(self, 'analytics_chart', None)
        if canvas is None or not canvas.winfo_exists():
            return
        hovered = None
        for idx, x, bw, bar_top, bottom in getattr(self, '_analytics_chart_bars', ()):
            # Small bars remain easy to target; large gaps between columns do not.
            if (abs(event.x-x) <= bw/2+5 and
                    min(bar_top-4, bottom-10) <= event.y <= bottom+18):
                hovered = idx
                break
        if hovered == self._analytics_hover_index:
            return
        self.hide_analytics_chart_tooltip()
        if hovered is None or hovered >= len(self._analytics_chart_rows):
            return
        self._analytics_hover_index = hovered
        row = self._analytics_chart_rows[hovered]
        idx, center_x, bw, bar_top, bottom = self._analytics_chart_bars[hovered]
        canvas.configure(cursor='hand2')
        if row['completed'] or row['failed']:
            canvas.create_rectangle(center_x-bw/2-2, bar_top-2,
                                    center_x+bw/2+2, bottom+2, outline=App.ACCENT,
                                    width=1, tags='analytics_hover')
        cw, ch = canvas.winfo_width(), canvas.winfo_height()
        popup_w, popup_h = min(226, max(156, cw-12)), 111
        px = center_x + bw/2 + 14
        if px + popup_w > cw - 6:
            px = center_x - bw/2 - popup_w - 14
        px = max(5, min(px, cw-popup_w-5))
        py = max(5, min(event.y - popup_h/2, ch-popup_h-5))
        canvas.create_rectangle(px, py, px+popup_w, py+popup_h,
                                fill=App.LOGBG, outline=App.ACCENT,
                                width=1, tags='analytics_hover')
        label_x = px + 10
        canvas.create_text(label_x, py+9, anchor='nw',
                           text=f'SESSION {hovered+1}', fill=App.TEXT,
                           font=(App.FONT, 9, 'bold'), tags='analytics_hover')
        family = str(row.get('family') or 'Unknown')
        if len(family) > 29:
            family = family[:26] + '...'
        canvas.create_text(label_x, py+30, anchor='nw', text=family, fill=App.SUB,
                           font=(App.FONT, 8), tags='analytics_hover')
        canvas.create_text(label_x, py+49, anchor='nw',
                           text=f"Completed: {row['completed']}", fill='#34d399',
                           font=(App.FONT, 9, 'bold'), tags='analytics_hover')
        canvas.create_text(label_x+110, py+49, anchor='nw',
                           text=f"Failed: {row['failed']}", fill='#f87171',
                           font=(App.FONT, 9, 'bold'), tags='analytics_hover')
        canvas.create_text(label_x, py+69, anchor='nw',
                           text=f"Total results: {row['completed']+row['failed']}",
                           fill=App.TEXT, font=(App.FONT, 8), tags='analytics_hover')
        canvas.create_text(label_x, py+88, anchor='nw',
                           text=analytics_local_time(row.get('started') or row.get('ended')),
                           fill=App.SUB, font=(App.FONT, 8), tags='analytics_hover')

    def refresh_live_reward_text(self, history):
        from grid114.session_rates import format_session_rewards, live_reward_view
        active = running() and history.session_id == getattr(self, '_analytics_reward_session', None)
        row = live_reward_view(getattr(self, '_analytics_reward_row', None), active=active)
        text = format_session_rewards(row)
        if self.analytics_rewards_text.cget('text') != text:
            self.analytics_rewards_text.configure(text=text)

    def reset_analytics_view(self):
        if running():
            messagebox.showwarning('Reset Analytics','Stop the macro before resetting analytics.',parent=self)
            return
        if not messagebox.askyesno('Reset Analytics','Start a new analytics history view? Original journal and lifetime loot counters will be preserved.',parent=self):return
        try:session_history().reset_analytics_view()
        except OSError as exc:
            messagebox.showerror('Reset Analytics',str(exc),parent=self);return
        self.refresh_analytics(force=True)

    def refresh_analytics(self, force=True):
        if not hasattr(self, 'analytics_kpis'):
            return
        history = session_history()
        try:
            stat = history.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        if (not force and self._analytics_rendered and
                stamp == getattr(self, '_analytics_stamp', None)):
            self.refresh_live_reward_text(history)
            return  # avoid rebuilding chart and history rows on ordinary navigation
        from grid114.session_rates import reward_sessions
        try:
            events = history.analytics_events()
        except OSError:
            events = []
        data = session_analytics_dataset(events)
        reward_data = reward_sessions(events)
        from grid114.profile_analytics import comparisons, format_comparisons
        self.analytics_profiles_text.configure(text=format_comparisons(comparisons(events,reward_data)))
        from grid114.custom_benchmark import summarize, format_rows
        self.analytics_custom_text.configure(text=format_rows(summarize(events,reward_data)))
        total = data['total']; result_count = data['recorded_results']
        rate = f"{total['completed']/result_count*100:.1f}%" if result_count else '—'
        values = dict(sessions=data['sessions'], rate=rate, **total)
        for key, widget in self.analytics_kpis.items():
            widget.configure(text=str(values[key]))
        rows = data['rows']
        self._analytics_chart_rows = rows[-12:]
        self.draw_analytics_chart()
        last = rows[-1] if rows else None
        self._analytics_reward_row = reward_data.get(last['id']) if last else None
        self._analytics_reward_session = last['id'] if last else None
        self.refresh_live_reward_text(history)
        if last is None:
            self.analytics_last_text.configure(text='No sessions recorded yet.')
        else:
            self.analytics_last_text.configure(
                text=f"Macro: {last['family'] or 'Unknown'}\n"
                     f"Started: {analytics_local_time(last['started'])}\n"
                     f"Ended: {analytics_local_time(last['ended']) if last['ended'] else 'Not recorded'}"
                     f"  ·  Duration: {analytics_duration(last['started'], last['ended'])}\n"
                     f"Completed: {last['completed']}   Failed: {last['failed']}   Unknown: {last['unknown']}"
                     f"   Reconnects: {last['reconnects']}   Errors: {last['errors']}")
        for item in self.analytics_recent_rows.winfo_children():
            item.destroy()
        if not rows:
            tk.Label(self.analytics_recent_rows, text='Your sessions will appear here.',
                     bg=App.CARD, fg=App.SUB, font=(App.FONT, 9)).pack(anchor='w')
        else:
            for row in reversed(rows[-6:]):
                line = tk.Frame(self.analytics_recent_rows, bg=App.CARD)
                line.pack(fill='x', pady=4)
                tk.Label(line, bg=App.CARD, fg=App.TEXT, font=(App.FONT, 9, 'bold'),
                         text=f"{analytics_local_time(row['started'] or row['ended'], True)} · "
                              f"{row['family'] or 'Unknown'}", anchor='w').pack(fill='x')
                tk.Label(line, bg=App.CARD, fg=App.SUB, font=(App.FONT, 8),
                         text=(f"Completed {row['completed']}  ·  Failed {row['failed']}  ·  Unknown {row['unknown']}  ·  "
                               f"Reconnects {row['reconnects']}  ·  Errors {row['errors']}"),
                         anchor='w').pack(fill='x')
        self._analytics_stamp = stamp
        self._analytics_rendered = True
        self.analytics_note.configure(
            text=('Completion rate = completed / (completed + failed); Unknown is excluded. '
                  'Totals include recorded sessions since the last analytics reset. '
                  'Only events present in the local journal are counted; '
                  'older/rotated or incomplete records may not appear.'))
        self.after_idle(self.on_size)

    # ----- configs tab -----
    def build_family(self, page):
        tools=self.card(page,'SESSION & CONFIG TOOLS',
                        'View session history and manage complete configuration presets, including offline sharing.')
        toolrow=tk.Frame(tools,bg=App.CARD);toolrow.pack(fill='x',pady=5)
        self.flat_button(toolrow,'Config Presets',
                         lambda:self.show_tab('presets')).pack(side='left',padx=(0,8))
        self.flat_button(toolrow,'Session Analytics',
                         lambda:self.show_tab('analytics')).pack(side='left')
        # section 1: abilities (the family)
        self.v_family = tk.StringVar(value=settings["family"])
        c = self.card(page, "ABILITIES")
        dd_row = tk.Frame(c, bg=App.CARD)
        dd_row.pack(fill="x")
        self.family_dd = ModernDropdown(dd_row, family_items(), settings["family"],
                                        self.on_family_pick, provider=family_items)
        self.family_dd.pack(side="left", fill="x", expand=True)
        self.add_macro_btn = self.square_button(dd_row, "+", self.open_macro_editor)
        self.add_macro_btn.pack(side="left", fill="y", padx=(8, 0))
        self.edit_macro_btn = self.square_button(dd_row, "Edit", self.edit_current_macro)
        self.update_edit_btn()
        btn_row = tk.Frame(c, bg=App.CARD)
        btn_row.pack(anchor="w", pady=(10, 0))
        self.flat_button(btn_row, "Edit configs", self.open_config_window).pack(side="left")
        self.flat_button(btn_row, "Edit macro commands", self.open_builtin_commands).pack(
            side="left", padx=(8, 0))
        self.book_img = book_icon(App.ACCENT_TEXT, max(14, round(15 * max(1.0, self.winfo_fpixels("1i") / 96))))
        guide_btn = self.flat_button(btn_row, " Guide" if self.book_img else "Guide",
                                     self.open_guide_window)
        if self.book_img is not None:
            guide_btn.configure(image=self.book_img, compound="left")
        guide_btn.pack(side="left", padx=(8, 0))
        self.hint(c, "Edit the selected macro's timing; settings are saved separately for each macro.")
        self.hint(c, "+ makes your own macro: write it as a pseudo-script or record it. It is saved as "
                     "a .tbmacro file in Documents/thebums Macro/Custom-Macros - send that file to share it.")

        # section 2: movement while shifted (step 9)
        self.v_move_shifted = tk.StringVar(value=settings["move_shifted"])
        ms = self.card(page, "MOVE WHILE SHIFTED",
                       "The direction you move in after shifting (while spamming ability 5). "
                       f"Left holds {KEY_STRAFE.upper()}, Right holds {KEY_STRAFE_D.upper()}, "
                       "Straight holds W, Backwards holds S, Stand holds nothing.")
        ms_items = [(o, o, MOVE_SHIFTED_BADGES[o], None) for o in MOVE_SHIFTED_OPTIONS]
        self.move_shifted_dd = ModernDropdown(ms, ms_items, settings["move_shifted"],
                                              self.on_move_shifted_pick)
        self.move_shifted_dd.pack(fill="x")
        self.v_move_shifted_repeat = tk.BooleanVar(value=settings.get('move_shifted_repeat', False))
        self.check(ms, "Tap movement key every 1s", self.v_move_shifted_repeat, self.commit)
        self.hint(ms, "OFF: existing movement behavior. ON: short repeated taps in shifted combat, including Female/Attack Raid. Stand never sends a movement key.")

        # section 3: failsafe (stuck-mission rescue) - or, while Female Raid is picked, the chest
        # spots. One slot that is rebuilt when the config changes (the variables live on).
        fs = settings["failsafe"]
        self.v_fs_min = tk.StringVar(value=str(fs["minutes"]))
        self.v_fs_sec = tk.StringVar(value=str(fs["seconds"]))
        self.v_fs_x = tk.StringVar(value="" if fs["click_x"] is None else str(fs["click_x"]))
        self.v_fs_y = tk.StringVar(value="" if fs["click_y"] is None else str(fs["click_y"]))
        self.v_fs_look = tk.BooleanVar(value=bool(fs["look_down"]))
        for var in (self.v_fs_min, self.v_fs_sec, self.v_fs_x, self.v_fs_y):
            var.trace_add("write", lambda *_: self.save_soon())

        self.v_chest = {}
        self.chest_family = settings["family"] if settings["family"] == "Female Raid" or settings["family"] in ATTACK_FAMILIES else "Female Raid"
        for key in ("chest1", "chest2"):
            cur = tv(self.chest_family, key)
            vx = tk.StringVar(value="" if cur is None else str(cur[0]))
            vy = tk.StringVar(value="" if cur is None else str(cur[1]))
            for v in (vx, vy):
                v.trace_add("write", lambda *_: self.save_soon())
            self.v_chest[key] = (vx, vy)
        self._chest_saved = {k: tv(self.chest_family, k) for k in self.v_chest}
        self.fs_slot = tk.Frame(page, bg=page.cget("bg"))
        self.fs_slot.pack(fill="x")
        self.build_fs_slot()

    def on_fix_loot(self):
        settings["fix_loot"] = bool(self.v_fix_loot.get())
        save_stats()

    # ----- custom macros (the "+" next to the config dropdown) -----
    def square_button(self, parent, text, command):
        """A small button that looks like the dropdown next to it."""
        one = len(text) == 1
        b = tk.Label(parent, text=text, font=(App.FONT, 15 if one else 9, "bold"),
                     fg=ModernDropdown.ACCENT, bg=ModernDropdown.BG, width=3 if one else 5,
                     cursor="hand2", highlightthickness=1,
                     highlightbackground=ModernDropdown.EDGE, highlightcolor=ModernDropdown.EDGE)
        b.bind("<Button-1>", lambda _e: command())
        b.bind("<Enter>", lambda _e: b.configure(highlightbackground=ModernDropdown.ACCENT))
        b.bind("<Leave>", lambda _e: b.configure(highlightbackground=ModernDropdown.EDGE))
        return b

    def update_edit_btn(self):
        """The Edit button only exists while one of your own macros is picked."""
        if is_custom(self.v_family.get()):
            self.edit_macro_btn.pack(side="left", fill="y", padx=(8, 0))
        else:
            self.edit_macro_btn.pack_forget()

    def open_macro_editor(self, key=None):
        win = getattr(self, "macro_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.deiconify()
                win.lift()
                win.focus_force()
                return
        except tk.TclError:
            pass
        self.macro_win = MacroEditorWindow(self, key if is_custom(key) else None)

    def edit_current_macro(self):
        self.open_macro_editor(self.v_family.get())

    def macro_saved(self, key):
        """The editor saved a macro: list it and pick it."""
        self.v_family.set(key)
        self.family_dd.set_items(family_items(), key)
        self.commit()
        self.update_edit_btn()
        self.build_fs_slot()

    def macro_deleted(self, key):
        if self.v_family.get() == key:
            self.v_family.set(DEFAULT_FAMILY)
        self.family_dd.set_items(family_items(), self.v_family.get())
        self.commit()
        self.update_edit_btn()
        self.build_fs_slot()

    def build_fs_slot(self):
        """The chest spots card (Female Raid, or a custom macro that opens chests). The failsafe
        itself lives in the Recovery tab."""
        for w in self.fs_slot.winfo_children():
            w.destroy()
        self.chest_warn = None
        fam = settings["family"]
        if fam == "Female Raid" or fam in ATTACK_FAMILIES or (is_custom(fam) and (
                custom_macro_type(fam) == "raid" or custom_uses_chest(fam))):
            self.build_chest_card(self.fs_slot)         # openchest() clicks these spots

    def open_performance_check(self):
        from thebums_performance_ui import open_performance
        def logs():
            with _recent_logs_lock:return list(_recent_logs)
        def counts():
            with _shared_scan_lock:return _shared_scan_counts['published'],_shared_scan_counts['reused']
        open_performance(self,compatibility=current_compatibility_report,logs=logs,counts=counts,
                         running=running,resolve=lambda name:override_path(name) or asset_path(name))

    def save_performance_mode(self):
        # Affect passive scan rate only; NEVER relax Retry/Reconnect confidence.
        settings['performance_mode']=self.perf_mode.get()
        save_stats()
        log('Performance Mode: '+self.perf_mode.get())

    def build_recovery(self, page):
        """Recovery tab: what happens when something goes wrong - the failsafe and Reconnect."""
        self.build_failsafe_card(page)
        self.build_reconnect_card(page)

    def build_hybrid_card(self, parent):
        f = self.card(parent, 'RECOGNITION ENGINE',
                      'Standard/OpenCV is the default. Opt in to Hybrid AI (Beta) to '
                      'use a verified offline CPU model when available. No model means '
                      'Standard remains active; no unvalidated AI controls gameplay.')
        self.v_hybrid = tk.BooleanVar(value=bool(settings.get('hybrid_opt_in')))
        self.check(f, 'Hybrid AI (Beta) - opt in', self.v_hybrid,
                   self.on_hybrid_toggle)
        active = settings.get('recognition_mode') == 'hybrid_beta' and get_hybrid_advisor() is not None
        ai_ready, ai_message = hybrid_install_status()
        self.hybrid_status_hint = self.hint(f,
            'Hybrid AI (Beta) ACTIVE.' if active else
            ('Standard/OpenCV ACTIVE. Opt-in pending: ' if self.v_hybrid.get() else
             'Standard/OpenCV ACTIVE. ') + ai_message,
            color=App.SUB if active or ai_ready else '#fbbf24')
    def on_hybrid_toggle(self):
        if running():
            self.v_hybrid.set(bool(settings.get('hybrid_opt_in')))
            self.say('Stop the macro before switching recognition engines.', error=True)
            return
        settings['hybrid_opt_in'] = bool(self.v_hybrid.get())
        active, message = apply_hybrid_preference()
        pending = self.v_hybrid.get() and not active
        status = ('Hybrid AI (Beta) ACTIVE.' if active else
                  ('Standard/OpenCV ACTIVE. Opt-in pending: ' + message if pending else
                   'Standard/OpenCV ACTIVE.'))
        hint = getattr(self, 'hybrid_status_hint', None)
        if hint is not None:
            hint.configure(text=status, fg='#fbbf24' if pending else App.SUB)
        self.say(status, error=True) if pending else self.say(status, good=True)
        save_stats()

    def build_reconnect_card(self, parent):
        f = self.card(parent, "RECONNECT",
                      "Rejoins the game and clicks back into a mission / raid when you disconnect, "
                      "after Failsafe Level 2 (twice the configured deadline), or on the bot command "
                      "!reconnect. Off by default - Configure it first.")
        row = tk.Frame(f, bg=App.CARD)
        row.pack(fill="x", pady=(10, 0))
        self.reconnect_status = tk.Label(row, text="", font=(App.FONT, 10), anchor="w",
                                         bg=App.CARD)
        self.reconnect_status.pack(side="left")
        self.flat_button(row, "Configure", self.open_reconnect_config).pack(side="right")
        self.update_reconnect_status()

    def update_reconnect_status(self):
        lbl = getattr(self, "reconnect_status", None)
        if lbl is None:
            return
        on = settings["reconnect"]["enabled"]
        incomplete = on and bool(reconnect_missing())     # e.g. unsupported custom family or missing assets
        try:
            if incomplete:
                lbl.configure(text="Reconnect: Off - check the selected method in Configure", fg="#fbbf24")
            else:
                lbl.configure(text=("Reconnect: On (Image)" if settings['reconnect'].get('method')=='image'
                                    else "Reconnect: On (Coordinates)") if on else "Reconnect: Off",
                              fg="#34d399" if on else App.SUB)
        except tk.TclError:
            pass

    def open_reconnect_config(self):
        win = getattr(self, "rc_cfg_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.lift()
                win.focus_force()
                return
        except tk.TclError:
            pass
        self.rc_cfg_win = ReconnectConfigWindow(self)

    def build_failsafe_card(self, parent):
        f = self.card(parent, "FAILSAFE",
                      "If a mission lasts longer than the time below, the macro spams ability 2, "
                      "waits 15s and clicks until the retry button shows up. Built-in Female and "
                      "Attack Raids use the fixed 3 min raid failsafe (the wait time below isn't used there).")

        def spin(parent, var, hi, unit):
            sp = tk.Spinbox(parent, from_=0, to=hi, width=4, textvariable=var,
                            command=self.save_soon, font=(App.FONT, 10), justify="center",
                            bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT,
                            buttonbackground=App.FIELD, relief="flat", highlightthickness=1,
                            highlightbackground=App.BORDER, highlightcolor=App.ACCENT)
            sp.pack(side="left", ipady=3)
            tk.Label(parent, text=unit, font=(App.FONT, 10), fg=App.TEXT,
                     bg=App.CARD).pack(side="left", padx=(6, 14))

        row = tk.Frame(f, bg=App.CARD)
        row.pack(fill="x", pady=(0, 2))
        tk.Label(row, text="Wait time", font=(App.FONT, 10), fg=App.TEXT,
                 bg=App.CARD).pack(side="left", padx=(0, 10))
        spin(row, self.v_fs_min, MAX_FAILSAFE_MINUTES, "min")
        spin(row, self.v_fs_sec, 59, "s")
        self.hint(f, f"How long a mission can run before the failsafe triggers "
                     f"(default 2 min 0 s, minimum {MIN_FAILSAFE_SECONDS}s).")

        row = tk.Frame(f, bg=App.CARD)
        row.pack(fill="x", pady=(10, 2))
        tk.Label(row, text="Click at", font=(App.FONT, 10), fg=App.TEXT,
                 bg=App.CARD).pack(side="left", padx=(0, 10))
        for label, var in (("X", self.v_fs_x), ("Y", self.v_fs_y)):
            tk.Label(row, text=label, font=(App.FONT, 9), fg=App.SUB,
                     bg=App.CARD).pack(side="left", padx=(0, 4))
            e = tk.Entry(row, textvariable=var, width=6, font=(App.FONT, 10), justify="center",
                         bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT, relief="flat",
                         highlightthickness=1, highlightbackground=App.BORDER,
                         highlightcolor=App.ACCENT)
            e.pack(side="left", ipady=3, padx=(0, 10))
        row2 = tk.Frame(f, bg=App.CARD)
        row2.pack(fill="x", pady=(6, 0))
        self.flat_button(row2, "Pick spot", self.pick_failsafe_spot).pack(side="left")
        reset = tk.Label(row2, text="Use default (bottom center)", font=(App.FONT, 9), fg=App.SUB,
                         bg=App.CARD, cursor="hand2")
        reset.pack(side="left", padx=(14, 0))
        reset.bind("<Button-1>", lambda _e: self.clear_failsafe_spot())
        reset.bind("<Enter>", lambda _e: reset.configure(fg=App.TEXT))
        reset.bind("<Leave>", lambda _e: reset.configure(fg=App.SUB))
        self.hint(f, "Where the failsafe clicks. Empty = middle of the X axis, 80% down the Y axis; "
                     "a picked coordinate overrides it. Tip: pick a spot near the HP bar.")

        row = tk.Frame(f, bg=App.CARD)
        row.pack(fill="x", pady=(14, 2))
        tk.Label(row, text="Look down", font=(App.FONT, 10), fg=App.TEXT, bg=App.CARD,
                 anchor="w").pack(side="left")
        self.flat_button(row, "Configure", self.open_failsafe_config).pack(side="right")
        tb = self.flat_button(row, "Test", self.toggle_failsafe_test)
        tb.pack(side="right", padx=(0, 8))
        self.fs_test_btns = [tb]
        self.hint(f, "Before clicking: press ctrl, move the mouse down, press ctrl again (off by "
                     "default). Configure turns it on and sets the time / pixels. Test runs only the "
                     "look down + clicking part, 3s after you press it - click into Roblox first.")
        self.hint(f, "Adaptation not recommended", color=App.SUB).configure(font=(App.FONT, 7))

    def build_chest_card(self, parent):
        """Female Raid: where the chests are on the screen (the same two coordinates as
        the Female Raid timings)."""
        if settings["family"] == "Female Raid":
            card = self.card(parent, "RAID CHESTS", "Open Free Chest in Edit configs controls the left chest (on by default).")
            self.hint(card, "Enable Emperor’s Trove in Edit configs to open the right chest with an Emperor Key.")
            return
        c = self.card(parent, "CHEST LOCATIONS",
                      "Where the raid clicks to open the chests. Click Pick spot, then click on the "
                      "chest on your screen.")
        title = c.winfo_children()[0]               # the card title: put a yellow ! next to it
        head = tk.Frame(c, bg=App.CARD)
        head.pack(fill="x", before=title)
        title.pack_forget()
        title.pack(in_=head, side="left")
        self.chest_warn = tk.Label(head, text="!", font=(App.FONT, 10, "bold"), fg="#facc15",
                                   bg=App.CARD)
        self.chest_warn.pack(side="left", padx=(6, 0))
        self.update_chest_warning()
        names = (("chest1", "Raider's Chest"), ("chest2", "Emperor's Trove")) if settings["family"] in ATTACK_FAMILIES else (("chest1", "Chest 1"), ("chest2", "Chest 2"))
        for key, label in names:
            vx, vy = self.v_chest[key]
            row = tk.Frame(c, bg=App.CARD)
            row.pack(fill="x", pady=(8, 2))
            tk.Label(row, text=label, font=(App.FONT, 10), fg=App.TEXT,
                     bg=App.CARD).pack(side="left", padx=(0, 10))
            for axis, var in (("X", vx), ("Y", vy)):
                tk.Label(row, text=axis, font=(App.FONT, 9), fg=App.SUB,
                         bg=App.CARD).pack(side="left", padx=(0, 4))
                e = tk.Entry(row, textvariable=var, width=6, font=(App.FONT, 10), justify="center",
                             bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT, relief="flat",
                             highlightthickness=1, highlightbackground=App.BORDER,
                             highlightcolor=App.ACCENT)
                e.pack(side="left", ipady=3, padx=(0, 10))
            row2 = tk.Frame(c, bg=App.CARD)
            row2.pack(fill="x", pady=(4, 0))
            self.flat_button(row2, "Pick spot",
                             lambda k=key, l=label: self.pick_chest_spot(k, l)).pack(side="left")
            clear = tk.Label(row2, text="Clear", font=(App.FONT, 9), fg=App.SUB, bg=App.CARD,
                             cursor="hand2")
            clear.pack(side="left", padx=(14, 0))
            clear.bind("<Button-1>", lambda _e, k=key, l=label: self.clear_chest_spot(k, l))
            clear.bind("<Enter>", lambda _e, w=clear: w.configure(fg=App.TEXT))
            clear.bind("<Leave>", lambda _e, w=clear: w.configure(fg=App.SUB))
        self.hint(c, "Chest 1 is required only if Open Free Chest is enabled. Chest 2 can be enabled in Edit configs "
                     "for the selected Raid mode.")

    def update_chest_warning(self):
        """Yellow ! next to CHEST LOCATIONS while the Chest 1 coordinate is not provided."""
        lbl = getattr(self, "chest_warn", None)
        if lbl is None:
            return
        try:
            vx, vy = self.v_chest["chest1"]
            valid, val = parse_spot_text(CONFIG_INDEX[self.chest_family]["chest1"], [vx.get(), vy.get()])
            if not tv(self.chest_family, "open_free_chest") or (valid and val is not None):
                lbl.configure(text="")
            else:
                lbl.configure(text="!")
        except tk.TclError:
            pass

    def pick_chest_spot(self, key, label):
        def picked(x, y):
            self.v_chest[key][0].set(str(x))
            self.v_chest[key][1].set(str(y))
            self.commit()
            self.say(f"{label} set to {x}, {y}", good=True)
        pick_screen_spot(self, f"Click on {label}   (Esc to cancel)", picked)

    def clear_chest_spot(self, key, label):
        self.v_chest[key][0].set("")
        self.v_chest[key][1].set("")
        self.commit()
        self.say(f"{label} cleared", good=True)

    def commit_chests(self):
        """Save the chest spots into the Female Raid timings (same place as Edit configs). Only a
        changed spot is written, so an older value in these boxes never overwrites a newer one
        that was set in Edit configs."""
        store = settings["timings"].setdefault(self.chest_family, {})
        changed = False
        for key, (vx, vy) in self.v_chest.items():
            spec = CONFIG_INDEX[self.chest_family][key]
            valid, val = parse_spot_text(spec, [vx.get(), vy.get()])
            if not valid or val == self._chest_saved[key]:
                continue
            self._chest_saved[key] = val
            if val == spec[3]:
                store.pop(key, None)
            else:
                store[key] = val
            changed = True
        if not store:
            settings["timings"].pop(self.chest_family, None)
        self.update_chest_warning()
        if not changed:
            return
        save_timings()

    def open_asset_window(self, tab=None):
        """tab = "UI" / "Loot" / "Macros": open straight on that tab (the macro editor's Images button)."""
        win = getattr(self, "asset_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.deiconify()
                win.lift()
                win.focus_force()
                if tab:
                    win.set_tab(tab, force=True)
                return
        except tk.TclError:
            pass
        self.asset_win = AssetOverrideWindow(self)
        if tab:
            self.asset_win.set_tab(tab, force=True)

    def open_guide_window(self):
        fam = self.v_family.get()
        if is_custom(fam):              # the "guide" of your own macro is its script
            self.open_macro_editor(fam)
            return
        win = getattr(self, "guide_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.set_family(fam)
                win.deiconify()
                win.lift()
                win.focus_force()
                return
        except tk.TclError:
            pass
        self.guide_win = GuideWindow(self, fam)

    def open_builtin_commands(self):
        family = self.v_family.get()
        if is_custom(family):
            self.open_macro_editor(family)
            return
        if family not in FAMILIES:
            return
        win = getattr(self, "builtin_cmd_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.set_family(family)
                win.lift()
                win.focus_force()
                return
        except tk.TclError:
            pass
        self.builtin_cmd_win = BuiltInMacroCommandsWindow(self, family)

    def open_config_window(self):
        family = self.v_family.get()
        if is_custom(family):
            # Custom macros store their per-action timings in the macro script.
            self.open_macro_editor(family)
            return
        win = getattr(self, "config_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.set_family(family)
                win.deiconify()
                win.lift()
                win.focus_force()
                return
        except tk.TclError:
            pass
        self.config_win = ConfigEditorWindow(self)

    def pick_failsafe_spot(self):
        """Tint the screen, show the live coordinates next to the cursor, and store the spot of
        the next click as the failsafe click."""
        def picked(x, y):
            self.v_fs_x.set(str(x))
            self.v_fs_y.set(str(y))
            self.commit()
            self.say(f"Failsafe click spot set to {x}, {y}", good=True)
        pick_screen_spot(self, "Click where the failsafe should click   (Esc to cancel)", picked)

    def open_failsafe_config(self):
        win = getattr(self, "fs_cfg_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.lift()
                win.focus_force()
                return
        except tk.TclError:
            pass
        self.fs_cfg_win = FailsafeConfigWindow(self)

    def fs_say(self, msg, error=False, good=False):
        self.say(msg, error=error, good=good)
        win = getattr(self, "fs_cfg_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.say(msg, error=error, good=good)
        except tk.TclError:
            pass

    def set_fs_test_buttons(self, running):
        btns = list(getattr(self, "fs_test_btns", []))
        win = getattr(self, "fs_cfg_win", None)
        try:
            if win is not None and win.winfo_exists():
                btns.append(win.test_btn)
        except tk.TclError:
            pass
        for b in btns:
            try:
                b.configure(text="Stop test" if running else "Test")
            except tk.TclError:
                pass

    def toggle_failsafe_test(self):
        """Test the failsafe's look down + clicking part only (press again to stop it)."""
        if failsafe_test_running():
            failsafe_test_stop()
            return
        if worker is not None and worker.is_alive():
            self.fs_say("Stop the macro first, then test the failsafe", error=True)
            return
        self.commit()
        failsafe_test_start()
        self.set_fs_test_buttons(True)
        self.after(100, self.poll_failsafe_test)

    def poll_failsafe_test(self):
        try:
            while True:
                msg, kind = _fs_test["msgs"].get_nowait()
                if kind == "done":
                    self.set_fs_test_buttons(False)
                    return
                self.fs_say(msg, error=(kind == "error"), good=(kind == "good"))
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if failsafe_test_running() or not _fs_test["msgs"].empty():
            self.after(100, self.poll_failsafe_test)
        else:
            self.set_fs_test_buttons(False)

    def clear_failsafe_spot(self):
        self.v_fs_x.set("")
        self.v_fs_y.set("")
        self.commit()
        self.say("Failsafe will click the default spot (X centre, 80% Y)", good=True)

    def on_move_shifted_pick(self, key):
        self.v_move_shifted.set(key)
        self.commit()

    def on_family_pick(self, key):
        old = getattr(self, "chest_family", "Female Raid")
        if settings["family"] == "Female Raid" or settings["family"] in ATTACK_FAMILIES:
            self.commit_chests()
        self.v_family.set(key)
        self.chest_family = key if key == "Female Raid" or key in ATTACK_FAMILIES else "Female Raid"
        for chest_key, (vx, vy) in self.v_chest.items():
            cur = tv(self.chest_family, chest_key)
            vx.set("" if cur is None else str(cur[0]))
            vy.set("" if cur is None else str(cur[1]))
        self._chest_saved = {chest_key: tv(self.chest_family, chest_key) for chest_key in self.v_chest}
        self.commit()
        self.build_fs_slot()
        self.update_edit_btn()
        cfg_win = getattr(self, "config_win", None)
        try:
            if cfg_win is not None and cfg_win.winfo_exists():
                if key in FAMILIES:
                    cfg_win.set_family(key)
                else:
                    cfg_win.commit()
                    cfg_win.destroy()
                    self.config_win = None
        except tk.TclError:
            pass
        win = getattr(self, "guide_win", None)      # an open Guide window follows the pick
        try:
            if win is not None and win.winfo_exists() and not is_custom(key):
                win.set_family(key)
        except tk.TclError:
            pass

    # ----- themes tab -----
    def save_update_prefs(self):
        settings['update_prefs']={'automatic':bool(self.up_auto.get()),
                                  'download':bool(self.up_download.get()),
                                  'install_mode':self.up_install.get()}
        save_stats()

    def show_update_history(self):
        data=update_history().read()
        lines=[]
        for e in data.get('entries',[])[:20]:
            lines.append(f"{e.get('time','')[:16]}  {e.get('version')}  {e.get('status')}")
            if e.get('details'):lines.append('  '+e['details'][:130])
        messagebox.showinfo('Update History','\n'.join(lines) or 'No updates recorded yet.',parent=self)

    def build_roblox(self, page):
        """Game window, monitor and background controls (not image matching)."""
        self.build_monitor_card(page)
        perf = self.card(page, 'PERFORMANCE',
                         'Control how frequently the macro scans; conservative Retry thresholds remain unchanged.')
        perfrow=tk.Frame(perf,bg=App.CARD);perfrow.pack(fill='x',pady=(8,1))
        tk.Label(perfrow,text='Performance Mode',bg=App.CARD,fg=App.SUB,
                 font=(App.FONT,9)).pack(side='left',padx=(0,9))
        self.perf_mode=tk.StringVar(value=settings.get('performance_mode','balanced'))
        for value in ('eco','balanced','fast'):
            tk.Radiobutton(perfrow,text=value.capitalize(),variable=self.perf_mode,
                           value=value,command=self.save_performance_mode,bg=App.CARD,
                           fg=App.TEXT,selectcolor=App.LOGBG,
                           activebackground=App.CARD,activeforeground=App.TEXT).pack(side='left')
        self.flat_button(perf, "Performance and Display Check", self.open_performance_check).pack(anchor="w",pady=(6,0))
        c = self.card(page, "ROBLOX MONITOR")
        self.v_auto_monitor = tk.BooleanVar(value=bool(settings.get("auto_monitor", True)))
        self.check(c, "Auto-detect Roblox monitor", self.v_auto_monitor, self.on_auto_monitor_toggle)
        self.hint(c, "The Bums: use the monitor Roblox is on, falling back to the selected monitor.")
        self.flat_button(c, "Check Compatibility", lambda: show_compatibility_report(self)).pack(anchor="w", pady=(5,0))
        adaptive_row = tk.Frame(c, bg=App.CARD)
        adaptive_row.pack(fill="x", pady=(12, 2))
        self.v_adaptive = tk.BooleanVar(value=bool(settings.get("adaptive_resolution", False)))
        adaptive_switch = ToggleSwitch(adaptive_row, self.v_adaptive,
                                       self.on_adaptive_resolution_toggle, parent_bg=App.CARD)
        adaptive_switch.pack(side="right")
        help_text = (
            "Adaptive Resolution (Beta)\n\n"
            "OFF (recommended): original full-monitor image detection.\n\n"
            "ON (Windows): capture the Roblox game window's client area, normalize images by "
            "its height, and translate detected clicks back to desktop coordinates. "
            "May improve windowed mode or non-1080p detection.\n\n"
            "Experimental: Game interface scaling differences may still cause missed images. "
            "Turn OFF if you notice incorrect detection. Changes take effect next Start."
        )
        help_icon = HoverHelp(adaptive_row, help_text, parent_bg=App.CARD)
        help_icon.pack(side="right", padx=(0, 8))  # directly beside the switch
        adaptive_label = tk.Label(adaptive_row, text="Adaptive Resolution (Beta)",
                                  fg=App.TEXT, bg=App.CARD, font=(App.FONT, 10),
                                  anchor="w", cursor="hand2")
        adaptive_label.pack(side="left", fill="x", expand=True)
        adaptive_label.bind("<Button-1>", adaptive_switch.flip)
        self.hint(c, "OFF by default. Hover over ? for details. Applies when starting the macro.")
        # Visible, deliberately disabled: this feature does not accept Roblox gameplay input
        # while unfocused. Keep the control for discoverability, not as an operable toggle.
        settings['background_mode'] = False
        self.v_background = tk.BooleanVar(value=False)
        background_row = tk.Frame(c, bg=App.CARD)
        background_row.pack(fill='x', pady=(12, 2))
        ToggleSwitch(background_row, self.v_background, parent_bg=App.CARD,
                     disabled=True).pack(side='right')
        tk.Label(background_row, text='Background Mode', fg=App.DIS_TEXT,
                 bg=App.CARD, font=(App.FONT, 10), anchor='w').pack(side='left')
        tk.Label(background_row, text='In Development', fg=App.SUB,
                 bg=App.CARD, font=(App.FONT, 8, 'bold')).pack(side='left', padx=(9, 0))
        self.hint(c, 'Unavailable for now. Roblox did not respond to background input '
                     'during Windows testing. Standard Mode remains enabled. '
                     'This switch cannot be turned on in this version.')

    def save_reward_analytics(self):
        settings["reward_analytics"]=bool(self.v_reward_analytics.get())
        save_stats()

    def build_detection(self, page):
        """All image-recognition settings in one place, independent of Roblox window controls."""
        self.build_hybrid_card(page)
        reward=self.card(page,'REWARD ANALYTICS (BETA)',
                         'Built-in Mission and Raid modes: optional OpenCV reward estimates in local Session Analytics and Discord (if enabled). Unknown amounts stay ?. Estimates are not confirmed earnings. No extra capture or faster scan rate. Applies next Start.')
        self.v_reward_analytics=tk.BooleanVar(value=bool(settings.get('reward_analytics',False)))
        self.check(reward,'Enable reward estimates',self.v_reward_analytics,self.save_reward_analytics)
        # section 4: fix image detection (replace the macro's pictures with your own)
        a = self.card(page, "FIX IMAGE DETECTION",
                      "Detection not working? Replace the macro's pictures with your own screenshots.",
                      hot=True)
        self.asset_open_btn = self.flat_button(a, "Open", self.open_asset_window)
        self.asset_open_btn.pack(anchor="w")
        tk.Frame(a, height=10, bg=App.CARD).pack()
        self.v_fix_loot = tk.BooleanVar(value=bool(settings.get("fix_loot")))
        row = tk.Frame(a, bg=App.CARD)
        row.pack(fill="x", pady=(0, 2))
        sw = ToggleSwitch(row, self.v_fix_loot, self.on_fix_loot, parent_bg=App.CARD)
        sw.pack(side="right")
        lbl = tk.Label(row, text="Fix loot tracking", font=(App.FONT, 10), fg=App.TEXT,
                       bg=App.CARD, anchor="w", cursor="hand2")
        lbl.pack(side="left")
        lbl.bind("<Button-1>", sw.flip)
        tk.Label(row, text="Beta", font=(App.FONT, 7, "bold"), fg=ModernDropdown.BETA_FG,
                 bg=ModernDropdown.BETA_BG, padx=6, pady=1).pack(side="left", padx=(8, 0))
        self.hint(a, "Some UIs let you resize the loot drops, so the loot pictures no longer match. "
                     "When on, every loot icon is looked for at many sizes. Costs a little extra time "
                     "when the mission ends. Off by default.", App.TEXT)

        diag = self.card(page, 'USER DIAGNOSTICS',
                         'Check screen capture and required image assets without game input.')
        self.flat_button(diag, 'Run Diagnostics',
                         lambda: run_user_diagnostics(self)).pack(anchor='w', pady=6)
        self.flat_button(diag, 'Export Diagnostics',
                         lambda: export_user_diagnostics(self)).pack(anchor='w', pady=6)

    def build_themes(self, page):
        up=self.card(page,'UPDATE MANAGER',
                     'Install when safely idle. Active or interrupted sessions require Stop. Downloads are allowed during runs.')
        self.up_auto=tk.BooleanVar(value=settings['update_prefs']['automatic'])
        self.up_download=tk.BooleanVar(value=settings['update_prefs']['download'])
        self.up_install=tk.StringVar(value=settings['update_prefs']['install_mode'])
        for label,var in [('Automatic Updates',self.up_auto),('Auto Download Updates',self.up_download)]:
            tk.Checkbutton(up,text=label,variable=var,command=self.save_update_prefs,
                           bg=App.CARD,fg=App.TEXT,selectcolor=App.LOGBG,
                           activebackground=App.CARD,activeforeground=App.TEXT).pack(anchor='w',pady=3)
        tk.Label(up,text='Install preference',font=(App.FONT,9,'bold'),bg=App.CARD,
                 fg=App.SUB).pack(anchor='w',pady=(8,2))
        for label,value in [('Install automatically when safely idle','automatic'),('Ask before installing','ask')]:
            tk.Radiobutton(up,text=label,variable=self.up_install,value=value,
                           command=self.save_update_prefs,bg=App.CARD,fg=App.TEXT,
                           selectcolor=App.LOGBG,activebackground=App.CARD,
                           activeforeground=App.TEXT).pack(anchor='w')
        self.flat_button(up,'Update History',self.show_update_history).pack(anchor='w',pady=8)
        c = self.card(page, "THEME", "Pick a look - the whole app updates instantly.")
        grid = tk.Frame(c, bg=App.CARD)
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        for i, name in enumerate(THEMES):
            card = ThemeCard(grid, name, name == settings["theme"], self.on_theme_pick,
                             App.CARD)
            card.grid(row=i // 2, column=i % 2, padx=4, pady=4)

        c = self.card(page, "LAYOUT")
        self.v_compact = tk.BooleanVar(value=bool(settings.get("compact_ui", False)))
        self.check(c, "Compact mode", self.v_compact, self.on_compact_toggle)
        self.hint(c, "On: while the macro runs, the window is replaced by a small stats bar "
                     "over Roblox. Off: the main window stays open.")
        c = self.card(page, "ANIMATIONS")
        self.v_anim = tk.BooleanVar(value=bool(settings.get("animations", False)))
        self.check(c, "GUI animations", self.v_anim, self.on_animations_toggle)
        self.hint(c, "On: windows glide and fade in and out, tabs slide, and collapsing a window "
                     "is animated. Off (default): everything appears instantly.")
        c = self.card(page, "MINI BAR POSITION",
                      "Where the small stats bar sits along the top of Roblox (when Compact mode is on).")
        items = [(o, o, MINI_POS_BADGES[o], None) for o in MINI_POS_OPTIONS]
        self.mini_pos_dd = ModernDropdown(c, items, settings.get("mini_pos", DEFAULT_MINI_POS),
                                          self.on_mini_pos_pick)
        self.mini_pos_dd.pack(fill="x")

    def on_auto_monitor_toggle(self):
        settings["auto_monitor"] = bool(self.v_auto_monitor.get())
        save_stats()

    def on_adaptive_resolution_toggle(self):
        settings["adaptive_resolution"] = bool(self.v_adaptive.get())
        save_stats()
        self.say("Adaptive Resolution setting saved. It takes effect next time you press Start.", good=True)

    def on_mini_pos_pick(self, key):
        if key not in MINI_POS_OPTIONS:
            return
        settings["mini_pos"] = key
        save_stats()
        self.app.set_mini_paused(self.app.pill_key == "paused")   # move the bar right away

    def on_animations_toggle(self):
        settings["animations"] = bool(self.v_anim.get())
        save_stats()

    def on_compact_toggle(self):
        settings["compact_ui"] = bool(self.v_compact.get())
        save_stats()
        if not settings["compact_ui"]:
            self.app.hide_mini()                 # bar goes away, window comes back
        elif running():
            self.app.show_mini()

    def on_theme_pick(self, name):
        if name == settings["theme"]:
            return
        self.app.set_theme(name)                           # main window rebuilds right now
        self.after(10, lambda: self.retheme("app"))     # then this window follows

    # ----- saving -----
    def save_soon(self):
        """Typing in a text box saves a moment after the last key."""
        if self.save_job:
            self.after_cancel(self.save_job)
        self.save_job = self.after(500, self.commit)

    def commit(self):
        if self.save_job:
            try:
                self.after_cancel(self.save_job)
            except tk.TclError:
                pass
            self.save_job = None
        wh = settings["webhook"]
        wh["url"] = self.v_url.get().strip()
        wh["mention"] = bool(self.v_mention.get())
        wh["notify_disconnect_ping"] = bool(self.v_disconnect_ping.get())
        wh["user_id"] = self.v_uid.get().strip()
        wh["hourly_graph"] = bool(self.v_hourly.get())
        wh["notify_mission"] = bool(self.v_mission.get())
        try:
            hours = int(self.v_hours.get())
        except ValueError:
            hours = wh["graph_hours"]      # box is empty / being typed: keep the old value
        wh["graph_hours"] = min(MAX_GRAPH_HOURS, max(1, hours))
        wh["notify_error"] = bool(self.v_error.get())
        wh["use_bot"] = bool(self.v_bot.get())
        wh["bot_token"] = self.v_token.get().strip()
        wh["channel_id"] = self.v_channel.get().strip()
        if hasattr(self, "v_loot_emoji_ids"):
            wh["loot_emoji_ids"] = {k: var.get().strip() for k, var in self.v_loot_emoji_ids.items()
                                    if var.get().strip()}
        fam = self.v_family.get()
        old_fam = settings["family"]
        settings["family"] = fam if family_valid(fam) else DEFAULT_FAMILY
        if family_is_raid(old_fam) != raid_counting():
            report_rebase()
            push_stats(save=False)      # mission <-> raid counters on the main window
        if old_fam != settings['family']:
            # Settings is often opened just to read a value. Avoid redrawing the
            # dashboard's stepper/counters on every return when nothing changed.
            self.app.refresh_labels()
        ms = self.v_move_shifted.get()
        settings["move_shifted"] = ms if ms in MOVE_SHIFTED_OPTIONS else DEFAULT_MOVE_SHIFTED
        if hasattr(self, 'v_move_shifted_repeat'):
            settings['move_shifted_repeat'] = bool(self.v_move_shifted_repeat.get())
        fs = settings["failsafe"]
        try:
            fs["minutes"] = min(MAX_FAILSAFE_MINUTES, max(0, int(self.v_fs_min.get())))
        except ValueError:
            pass                            # being typed / empty: keep the old value
        try:
            fs["seconds"] = min(59, max(0, int(self.v_fs_sec.get())))
        except ValueError:
            pass
        try:
            fx, fy = int(self.v_fs_x.get()), int(self.v_fs_y.get())
            if fx >= 0 and fy >= 0:
                fs["click_x"], fs["click_y"] = fx, fy
        except ValueError:
            if not self.v_fs_x.get().strip() and not self.v_fs_y.get().strip():
                fs["click_x"] = fs["click_y"] = None     # both empty = default spot
        fs["look_down"] = bool(self.v_fs_look.get())
        self.commit_chests()
        save_stats()
        bot_restart()                       # start / stop the Discord command listener if needed
        # gentle warnings (it still saves what was typed)
        bad_url = (not wh["use_bot"]) and bool(wh["url"]) and not webhook_url()
        self.hint_url.configure(
            text="That doesn't look like a Discord webhook URL." if bad_url else "")
        bad_uid = (wh["mention"] or wh["notify_disconnect_ping"]) and bool(wh["user_id"]) and not wh["user_id"].isdigit()
        self.hint_uid.configure(
            text="The user ID must be numbers only." if bad_uid else
                 self.UID_HELP,
            fg="#f87171" if bad_uid else App.SUB)
        bad_bot = wh["use_bot"] and bool(wh["bot_token"] or wh["channel_id"]) and not bot_ready()
        self.hint_bot.configure(
            text="Check the bot token and the channel ID (numbers only)." if bad_bot else "")

    def say(self, msg, error=False, good=False):
        self.status.configure(text=msg,
                              fg="#f87171" if error else "#34d399" if good else App.SUB)
        if self.say_job:
            self.after_cancel(self.say_job)
            self.say_job = None
        if msg and not msg.startswith("Press the new key"):
            self.say_job = self.after(5000, lambda: self.status.configure(text=""))

    def close(self):
        """Hide Settings without destroying tabs or user-entered UI state."""
        if self.app.settings_win is not self:
            return
        if not self.close_subpages():
            return False
        failsafe_test_stop()
        self.cancel_capture()
        self.commit()
        if self._root_wheel_bind is not None:
            try:
                self.app.root.unbind('<MouseWheel>', self._root_wheel_bind)
            except (tk.TclError, ValueError):
                pass
            self._root_wheel_bind = None
        # Keep this page over the Dashboard until the original geometry is
        # restored. Only then unmap it to avoid a momentary blank/expanded UI.
        self.app.leave_settings()
        self.place_forget()
        return True


_spot_picker = {"win": None}   # the open picker overlay (only one at a time)


def pick_screen_spot(owner, prompt, on_pick):
    """Tint the screen, show the live coordinates next to the cursor and call on_pick(x, y) with
    the spot of the next click (Esc / right click cancels). Used by the failsafe and the Female
    Raid chests."""
    if _spot_picker["win"] is not None:
        return
    ml, mt, sw, sh = macro_monitor_rect(owner)     # the monitor the macro runs on
    pk = tk.Toplevel(owner)
    _spot_picker["win"] = pk
    pk.overrideredirect(True)
    pk.attributes("-topmost", True)
    pk.attributes("-alpha", 0.55)                    # the tint
    pk.configure(bg="black", cursor="fleur")         # "fleur" = the four-arrow move cursor
    pk.geometry(f"{sw}x{sh}{ml:+d}{mt:+d}")
    tk.Label(pk, text=prompt, font=(App.FONT, 16, "bold"), fg="white", bg="black",
             cursor="fleur").pack(pady=40)

    # the coordinates live in their own opaque little window that follows the cursor
    tip = tk.Toplevel(pk)
    tip.overrideredirect(True)
    tip.attributes("-topmost", True)
    tip.configure(bg="#111111")
    lbl = tk.Label(tip, text="", font=("Consolas", 11, "bold"), fg="white", bg="#111111",
                   padx=8, pady=3)
    lbl.pack()

    def follow(x, y):
        lbl.configure(text=f"{x}, {y}")
        tip.update_idletasks()
        w, h = tip.winfo_reqwidth(), tip.winfo_reqheight()
        tx, ty = x + 18, y + 18                      # bottom right of the cursor
        if tx + w > ml + sw:                         # flip near the screen edges
            tx = x - 18 - w
        if ty + h > mt + sh:
            ty = y - 18 - h
        tip.geometry(f"+{tx}+{ty}")

    def close():
        _spot_picker["win"] = None
        try:
            tip.destroy()
            pk.destroy()
        except tk.TclError:
            pass
        try:
            owner.lift()
        except tk.TclError:
            pass

    def done(event):
        x, y = int(event.x_root), int(event.y_root)
        close()
        on_pick(x, y)

    pk.bind("<Motion>", lambda e: follow(int(e.x_root), int(e.y_root)))
    pk.bind("<Button-1>", done)
    pk.bind("<Escape>", lambda _e: close())
    pk.bind("<Button-3>", lambda _e: close())
    follow(pk.winfo_pointerx(), pk.winfo_pointery())
    pk.focus_force()


class SettingsSubpage(tk.Frame):
    """Embedded editor with independent scrolling and an explicit back route."""
    def __init__(self, owner):
        self.settings_page = owner.settings_page if isinstance(owner, SettingsSubpage) else owner
        super().__init__(self.settings_page.content_host, bg=App.BG)
        self._close_action = self.destroy
        self._page_title = tk.StringVar(value="Settings")
        nav = tk.Frame(self, bg=App.BG)
        nav.pack(side="top", fill="x", padx=18, pady=(12, 4))
        self.settings_page.flat_button(nav, "‹ Back", self.request_close).pack(side="left")
        tk.Label(nav, textvariable=self._page_title, bg=App.BG, fg=App.TEXT,
                 font=(App.FONT, 12, "bold"), anchor="w", wraplength=440,
                 justify="left").pack(side="left", fill="x", expand=True, padx=(12, 0))

    def title(self, text):
        label = text.removeprefix(APP_NAME + " - ")
        # Capitalize the title only, preserving the displayed family names.
        self._page_title.set(label[:1].upper() + label[1:])

    def request_close(self):
        self._close_action()
        return not self.winfo_exists()

    def deiconify(self):
        self.settings_page.show_subpage(self)

    def lift(self, aboveThis=None):
        self.settings_page.show_subpage(self)

    def destroy(self):
        for name in ('say_job', 'save_job', 'refit_job', 'hl_job'):
            job = getattr(self, name, None)
            if job:
                try:self.after_cancel(job)
                except tk.TclError:pass
                setattr(self, name, None)
        self.settings_page.remove_subpage(self)
        super().destroy()


class MacroEditorWindow(SettingsSubpage):
    """The "+" window: write a macro as a pseudo-script (or record one), check it and save it as a
    .tbmacro file in Documents/thebums Macro/Custom-Macros."""
    # the Syntax box: ("title", text) / ("row", usage, description) / ("code", lines) / ("note", text)
    SYNTAX_DOC = (
        ("title", "COMMANDS   (one per line, everything after a # is a comment)"),
        ("row", "press KEY", "tap a key once; e.g. press ability1, press ability2, ... press ability5"),
        ("row", "press ability1  ... ability5", "ability1 uses Escape grab; 2-5 use their own Keybinds"),
        ("row", "doubletap KEY", "tap it twice (a dash)"),
        ("row", "hold KEY SECONDS", "hold a key down for a while"),
        ("row", "down KEY  /  up KEY", "press / release (don't forget the 'up')"),
        ("row", "strafe left|right|back", "one directional Dash: tap A/A, D/D or S/S"),
        ("row", "strafe left|right|back SECONDS [GAP]", "keep repeating Dashes for SECONDS; GAP in seconds"),
        ("row", "dash [DIRECTION] [COUNT] [COOLDOWN]", "forward/left/right/back; COUNT dashes; pause between them in seconds"),
        ("row", "dash right 2 1.0", "D-D, wait 1.0 second, then D-D again"),
        ("row", "backdash [COUNT] [COOLDOWN]", "S-S once by default; e.g. backdash 2 1.0"),
        ("row", "spam KEY SECONDS [GAP]", "tap over and over (GAP = seconds between taps, default 0.1)"),
        ("row", "wait SECONDS", "pause   (wait 0.5-1.2 = a random pause)"),
        ("row", "click [X Y] [right]", "click where the mouse is, or at a screen spot"),
        ("row", "imgclick IMAGE [SECONDS] [right]",
         "find the picture on screen and click it (SECONDS = keep looking that long, "
         "not found = skipped)"),
        ("row", "move X Y", "move the mouse to a screen spot"),
        ("row", "moverel DX DY", "move the mouse by pixels (turns the camera)"),
        ("row", "status TEXT", "show TEXT on the status card"),
        ("row", "log TEXT", "write TEXT in the log"),
        ("row", "name: / author: / description:",
         "info about the macro (name and type come from the boxes at the top)"),
        ("row", "type: mission", "every run counts as a mission (Missions, Completed / Failed, Discord)"),
        ("row", "type: raid", "every run counts as a raid (Raids, Vessels, raid Completed / Failed)"),
        ("title", "FUNCTIONS   (the () is optional)"),
        ("row", "retry()", "wait for the retry button and retry, like every config (nothing below it runs)"),
        ("row", "trackloot()", "look for the loot pictures now and add what is seen to the loot"),
        ("row", "openchest()", "the raid's chests: wait for the finish button, open the chests, click "
                               "finish (spots: Settings > Macros)"),
        ("row", "addwin()  /  addlose()", "add one to Mission Completed / Failed; Raid uses verified result heading"),
        ("row", "addmission()  /  addraid()", "add one to the Missions / Raids counter"),
        ("title", "LOGIC"),
        ("row", "if CONDITION", "run the lines below only when the condition is true"),
        ("row", "else", "(optional) run the lines below when it is not"),
        ("row", "end", "closes an if / repeat"),
        ("row", "repeat [N] ... end", "run the lines inside N times (no N = until the mission ends)"),
        ("row", "CONDITION", "find IMAGE   -   picture is on screen now"),
        ("row", "", "not find IMAGE   -   it is not"),
        ("row", "", "a and b   /   a or b   (and goes first)"),
        ("title", "EXAMPLE — timed double-tap dashes and five abilities"),
        ("code", ("type: mission",
                  "dash right 2 1.0",
                  "press ability1",
                  "moverel 0 600",
                  "backdash 1",
                  "press ability2",
                  "wait 0.4",
                  "press ability4",
                  "press ability3",
                  "wait 0.7",
                  "press ability5",
                  "if find finish.png",
                  "    log Result screen found",
                  "end",
                  "retry()")),
        ("note", "Indenting is optional: Tab adds 4 spaces, Enter keeps the indent, 'Tidy' fixes the "
                 "whole script. The macro only reads the words."),
        ("title", "PICTURES   (IMAGE = a file name like retry.png)"),
        ("note", "Add them with the Images button (or drop the files into asset_override). Every "
                 "picture a macro uses is listed in Settings > Detection > Fix image detection > Macros, so "
                 "whoever gets your .tbmacro sees what it looks for. Send the picture files along with "
                 "it - they go into their asset_override folder. A picture that is missing shows "
                 "red in the editor."),
        ("title", "KEYS"),
        ("note", "KEY = ability1 ability2 ability3 ability4 ability5 dash strafe strafe_d back grab\n"
                 "(those follow Settings > Keybinds, so a shared macro uses the keys of whoever "
                 "runs it) or any key: a  2  space  f1  shiftleft  ctrlleft  enter ...\n"
                 "When the lines run out the macro waits for the retry button, like every other "
                 "config."),
    )
    STARTER = (
        "author: you\n"
        "# Example: two right Dashes, one back Dash, and abilities 1-5.\n"
        "dash right 2 1.0\n"
        "press ability1\n"
        "moverel 0 600\n"
        "backdash 1\n"
        "press ability2\n"
        "wait 0.4\n"
        "press ability4\n"
        "press ability3\n"
        "wait 0.7\n"
        "press ability5\n"
        "retry()\n")

    def __init__(self, settings_win, key=None):
        super().__init__(settings_win)
        self.sw = settings_win
        self.key = key                          # None = a new macro
        self.orig_file = custom_filename(key) if key else None
        self.say_job = None
        self.rec = None
        self.indicator = None
        self.title(f"{APP_NAME} - edit macro" if key else f"{APP_NAME} - new macro")
        self.configure(bg=App.BG)
        self._close_action = self.close

        # bottom bar first, so it always stays visible
        bottom = tk.Frame(self, bg=App.BG)
        bottom.pack(side="bottom", fill="x", padx=18, pady=(8, 14))
        self.sw.flat_button(bottom, "Save", self.save).pack(side="right")
        if key:
            self.sw.flat_button(bottom, "Delete", self.delete).pack(side="right", padx=(0, 8))
        self.sw.flat_button(bottom, "Open folder", self.open_folder).pack(side="left")
        self.note = tk.Label(self, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                             anchor="w", justify="left", wraplength=480)
        self.note.pack(side="bottom", fill="x", padx=18)

        top = tk.Frame(self, bg=App.BG)
        top.pack(side="top", fill="x", padx=18, pady=(16, 0))
        top.columnconfigure(0, weight=1)
        tk.Label(top, text="NAME", font=(App.FONT, 8, "bold"), fg=App.SUB, bg=App.BG,
                 anchor="w").grid(row=0, column=0, sticky="w")
        tk.Label(top, text="TYPE", font=(App.FONT, 8, "bold"), fg=App.SUB, bg=App.BG,
                 anchor="w").grid(row=0, column=1, sticky="w", padx=(14, 0))
        self.v_name = tk.StringVar()
        tk.Entry(top, textvariable=self.v_name, font=(App.FONT, 10), bg=App.LOGBG, fg=App.TEXT,
                 insertbackground=App.TEXT, relief="flat", highlightthickness=1,
                 highlightbackground=App.BORDER, highlightcolor=App.ACCENT).grid(
            row=1, column=0, sticky="ew", ipady=6, pady=(4, 0))
        self.v_type = tk.StringVar(value=DEFAULT_MACRO_TYPE)
        self.type_btns = {}
        seg = tk.Frame(top, bg=App.BORDER, padx=1, pady=1)
        seg.grid(row=1, column=1, sticky="ns", padx=(14, 0), pady=(4, 0))
        for kind in MACRO_TYPES:
            b = tk.Label(seg, text=kind.capitalize(), font=(App.FONT, 9, "bold"), padx=12,
                         cursor="hand2", bg=App.CARD, fg=App.SUB)
            b.pack(side="left", fill="y")
            b.bind("<Button-1>", lambda _e, k=kind: self.set_type(k))
            b.bind("<Enter>", lambda _e, k=kind: self.paint_type(hover=k))
            b.bind("<Leave>", lambda _e: self.paint_type())
            self.type_btns[kind] = b
        self.paint_type()
        self.type_hint = tk.Label(self, text="", font=(App.FONT, 8), fg=App.SUB, bg=App.BG,
                                  anchor="w", justify="left")
        self.type_hint.pack(side="top", fill="x", padx=18, pady=(4, 0))
        self.paint_type()

        bar = tk.Frame(self, bg=App.BG)
        bar.pack(side="top", fill="x", padx=18, pady=(10, 0))
        self.rec_btn = self.sw.flat_button(bar, "Record", self.start_record)
        self.rec_btn.pack(side="left")
        self.sw.flat_button(bar, "Pick click spot", self.pick_click).pack(side="left", padx=(8, 0))
        self.sw.flat_button(bar, "Check", self.check).pack(side="left", padx=(8, 0))
        self.sw.flat_button(bar, "Syntax", self.toggle_syntax).pack(side="left", padx=(8, 0))
        self.sw.flat_button(bar, "Tidy", self.tidy).pack(side="left", padx=(8, 0))
        self.sw.flat_button(bar, "Images", lambda: self.sw.open_asset_window("Macros")).pack(
            side="left", padx=(8, 0))
        tools_bar = tk.Frame(self, bg=App.BG)
        tools_bar.pack(side="top", fill="x", padx=18, pady=(5,0))
        for i,(label, fn) in enumerate((("Import TinyTask (.rec)", self.import_tinytask), ("Timeline", self.recording_timeline),
                          ("Convert resolution", self.convert_recording), ("Import pack", self.import_pack), ("Export pack", self.export_pack), ("Built-in Features", self.native_features), ("Actions", self.native_actions))):
            self.sw.flat_button(tools_bar, label, fn).grid(row=i//4,column=i%4,padx=(0,4),pady=2,sticky="w")
        studio_bar = tk.Frame(self, bg=App.BG)
        studio_bar.pack(side="top", fill="x", padx=18, pady=(4,0))
        for i,(label,fn) in enumerate((("Visual Builder",self.visual_builder), ("Test Without Input",self.script_test),
                                    ("Required Pictures",self.required_files), ("Version History",self.version_history))):
            self.sw.flat_button(studio_bar,label,fn).grid(row=i//2,column=i%2,padx=(0,4),pady=2,sticky="ew")
        studio_bar.columnconfigure(0,weight=1);studio_bar.columnconfigure(1,weight=1)
        self.v_binds = tk.BooleanVar(value=True)
        bind_row = switch_row(self, "Record keys as my keybind names (ability1–5, dash ...)", self.v_binds,
                   lambda: None, App.BG, App.SUB, sub_font=(App.FONT, 9), pady=6)
        bind_row.pack_configure(padx=18, side="top")
        help_bar = tk.Frame(self, bg=App.BG)
        help_bar.pack(side="top", fill="x", padx=18, pady=(0, 3))
        tk.Label(help_bar, text="Commands, parameters and timing examples",
                 font=(App.FONT, 8), fg=App.SUB, bg=App.BG).pack(side="left")
        self.sw.flat_button(help_bar, "Guide", self.open_command_guide).pack(side="right")

        self.syntax_wrap = tk.Frame(self, bg=App.BG)
        self.doc_col = tkfont.Font(font=("Consolas", 9)).measure("0") * 36     # description column
        self.syntax_box = tk.Text(self.syntax_wrap, height=16, font=("Consolas", 9), bg=App.CARD,
                                  fg=App.TEXT, relief="flat", wrap="word", highlightthickness=1,
                                  highlightbackground=App.BORDER, padx=8, pady=6,
                                  tabs=(self.doc_col,), cursor="arrow")
        doc_sb = ttk.Scrollbar(self.syntax_wrap, orient="vertical", command=self.syntax_box.yview)
        self.syntax_box.configure(yscrollcommand=doc_sb.set)
        doc_sb.pack(side="right", fill="y")
        self.syntax_box.pack(side="left", fill="both", expand=True)
        for tag, opts in self.HL_STYLES.items():
            self.syntax_box.tag_configure(tag, **opts)
        self.fill_syntax()
        self.syntax_shown = False

        wrap = tk.Frame(self, bg=App.BG)
        wrap.pack(side="top", fill="both", expand=True, padx=18, pady=(4, 6))
        self.text = tk.Text(wrap, font=("Consolas", 10), bg=App.LOGBG, fg=App.TEXT,
                            insertbackground=App.TEXT, relief="flat", undo=True, wrap="none",
                            highlightthickness=1, highlightbackground=App.BORDER,
                            highlightcolor=App.ACCENT, padx=8, pady=6)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        for tag, opts in self.HL_STYLES.items():
            self.text.tag_configure(tag, **opts)
        self.text.tag_configure("bad", background="#3b1219")
        self.text.tag_raise("bad")                  # error lines stay visible under the colours
        self.hl_job = None
        self.text.bind("<KeyRelease>", self.on_key_release)
        self.text.bind("<Return>", self.on_return)
        self.text.bind("<Tab>", self.on_tab)
        for seq in ("<Shift-Tab>", "<ISO_Left_Tab>"):
            try:
                self.text.bind(seq, self.on_shift_tab)
            except tk.TclError:
                pass
        self.text.bind("<FocusIn>", self.hl_soon)     # (a picture may have been added meanwhile)
        for seq in ("<<Paste>>", "<<Cut>>", "<<Undo>>", "<<Redo>>"):
            self.text.bind(seq, self.hl_soon, add="+")

        self._script_layout = [(w, w.pack_info()) for w in (bar, tools_bar, studio_bar, bind_row, help_bar, wrap)]
        self._recording_shell = None
        self._recording_options = None
        self._recording_views = {}
        self.load()
        self.highlight()
        self.sync_recording_editor()
        self.update_idletasks()
        x, y = settings_win.winfo_rootx() + 30, settings_win.winfo_rooty() + 30
        self.deiconify()
        self.lift()
        self.focus_force()

    # ----- the Type selector -----
    HEAD_LINES = 2          # name: and type: are written on top of the file by Save / Check

    def set_type(self, kind):
        self.v_type.set(kind)
        self.paint_type()
        self.text.edit_modified(True)

    def paint_type(self, hover=None):
        cur = self.v_type.get()
        for kind, b in self.type_btns.items():
            on = kind == cur
            b.configure(bg=App.ACCENT_BG if on else (App.FIELD_HOVER if kind == hover else App.CARD),
                        fg=App.ACCENT_TEXT if on else App.SUB)
        if hasattr(self, "type_hint"):
            self.type_hint.configure(text=f"type: {cur}  -  {MACRO_TYPES.get(cur, '')}")

    # ----- syntax highlighting -----
    HL_STYLES = {
        "hl_comment": {"foreground": "#6b7694"},
        "hl_header": {"foreground": "#fbbf24"},
        "hl_cmd": {"foreground": "#60a5fa"},
        "hl_flow": {"foreground": "#c084fc"},
        "hl_key": {"foreground": "#34d399"},
        "hl_num": {"foreground": "#fb923c"},
        "hl_text": {"foreground": "#a5b4cf"},
        "hl_img": {"foreground": "#2dd4bf"},                  # a picture that exists
        "hl_imgbad": {"foreground": "#f87171", "underline": True},   # a picture that is missing
        "hl_arg": {"foreground": "#fda4af"},                  # KEY / SECONDS ... in the docs
        "hl_desc": {"foreground": "#8b97b5"},                 # the docs' descriptions
        "hl_title": {"foreground": "#e2e8f0", "font": ("Consolas", 9, "bold"), "spacing1": 8,
                     "spacing3": 2},
    }
    HL_KEY_CMDS = ("press", "tap", "doubletap", "dtap", "down", "up", "hold", "spam")
    HL_TEXT_CMDS = ("log", "status")
    HL_FLOW = ("repeat", "end", "if", "else")
    HL_COND = ("not", "and", "or")
    HL_CMDS = (HL_KEY_CMDS + HL_TEXT_CMDS
               + ("strafe", "dash", "backdash", "dashback", "wait", "sleep", "click", "imgclick", "move", "moverel", "find")
               + MACRO_FUNCS)
    HL_NUM_RE = re.compile(r"^-?\d+(\.\d+)?(-\d+(\.\d+)?)?$")

    def hl_soon(self, _event=None):
        """Colour the text a moment after the last change (one pass, however fast you type)."""
        if self.hl_job:
            self.after_cancel(self.hl_job)
        self.hl_job = self.after(60, self.highlight)

    def _img_tag(self, word, cache):
        """hl_img when the picture exists, hl_imgbad when it doesn't (None: not a picture name)."""
        name = normalize_image_name(word)
        if name is None:
            return None
        if name not in cache:
            cache[name] = image_exists(name)
        return "hl_img" if cache[name] else "hl_imgbad"

    def _hl_line(self, t, ln, line, cache):
        """Colour one line of code (indentation is just spaces and is skipped)."""
        cut = len(line)
        m = re.search(r"(^|\s)(#|//)", line)        # a comment starts at # or // (after a space)
        if m:
            cut = m.start(2)
            t.tag_add("hl_comment", f"{ln}.{cut}", f"{ln}.{len(line)}")
        code = line[:cut]

        def mark(tag, a, b):
            t.tag_add(tag, f"{ln}.{a}", f"{ln}.{b}")

        h = MACRO_HEADER_RE.match(code.strip())
        if h:
            a = code.index(h.group(1))
            mark("hl_header", a, a + len(h.group(1)) + 1)       # "name:"
            if h.group(1).lower() == "type":
                v = code.index(h.group(2), a + len(h.group(1))) if h.group(2) else -1
                if v >= 0:
                    mark("hl_key" if normalize_macro_type(h.group(2)) else "hl_imgbad", v, v + len(h.group(2)))
            return
        tokens = list(re.finditer(r"\S+", code))
        if not tokens:
            return
        first = tokens[0]
        cmd = first.group().lower()
        if cmd.endswith("()"):
            cmd = cmd[:-2]                              # retry()  ->  retry
        if cmd in self.HL_FLOW:
            mark("hl_flow", first.start(), first.end())
        elif cmd in self.HL_CMDS and cmd != "find":
            mark("hl_cmd", first.start(), first.end())
        else:
            return                                      # unknown command: left plain (Check flags it)
        if cmd in self.HL_TEXT_CMDS:
            if len(tokens) > 1:
                mark("hl_text", tokens[1].start(), len(code.rstrip()))
            return
        prev = ""
        for i, tok in enumerate(tokens[1:]):
            word = tok.group().lower()
            if cmd == "if":
                if word == "find":
                    mark("hl_cmd", tok.start(), tok.end())
                elif prev == "find":
                    tag = self._img_tag(tok.group(), cache)
                    if tag:
                        mark(tag, tok.start(), tok.end())
                elif word in self.HL_COND:
                    mark("hl_flow", tok.start(), tok.end())
            elif i == 0 and cmd == "imgclick":
                tag = self._img_tag(tok.group(), cache)
                if tag:
                    mark(tag, tok.start(), tok.end())
            elif i == 0 and cmd in ("strafe", "dash"):
                if _strafe_key(word) or word in DASH_DIRECTION_BINDS:
                    mark("hl_key", tok.start(), tok.end())
            elif i == 0 and cmd in self.HL_KEY_CMDS:
                if resolve_macro_key(word):
                    mark("hl_key", tok.start(), tok.end())
            elif word in ("left", "right") and cmd in ("click", "imgclick"):
                mark("hl_key", tok.start(), tok.end())
            elif self.HL_NUM_RE.match(word):
                mark("hl_num", tok.start(), tok.end())
            prev = word

    def highlight(self):
        self.hl_job = None
        t = self.text
        for tag in self.HL_STYLES:
            t.tag_remove(tag, "1.0", "end")
        cache = {}
        for ln, line in enumerate(t.get("1.0", "end-1c").split("\n"), 1):
            self._hl_line(t, ln, line, cache)

    # ----- the Syntax box (highlighted like the editor) -----
    def fill_syntax(self):
        box = self.syntax_box
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.tag_configure("doc_row", lmargin1=0, lmargin2=self.doc_col)
        cache = {}
        first = True
        for item in self.SYNTAX_DOC:
            kind = item[0]
            if kind == "title":
                box.insert("end", ("" if first else "\n") + item[1] + "\n", "hl_title")
            elif kind == "row":
                start = box.index("end-1c")
                self._doc_usage(box, item[1])
                box.insert("end", "\t" + item[2] + "\n", "hl_desc")
                box.tag_add("doc_row", start, "end-1c")
            elif kind == "code":
                for line in item[1]:
                    ln = int(box.index("end-1c").split(".")[0])
                    box.insert("end", line + "\n")
                    self._hl_line(box, ln, line, cache)
            else:
                box.insert("end", item[1] + "\n", "hl_desc")
            first = False
        box.configure(state="disabled")

    def _doc_usage(self, box, usage):
        """A usage line like 'spam KEY SECONDS [GAP]': the command coloured, the placeholders too."""
        for m in re.finditer(r"\S+|\s+", usage):
            w = m.group()
            core, low = w.strip("[]"), w.strip("[]").lower()
            if w.isspace() or not core:
                tag = None
            elif core.endswith(":") and MACRO_HEADER_RE.match(core + " x"):
                tag = "hl_header"
            elif low in self.HL_FLOW or low in self.HL_COND:
                tag = "hl_flow"
            elif low in self.HL_CMDS:
                tag = "hl_cmd"
            elif low in ("left", "right"):
                tag = "hl_key"
            elif core.isalpha() and core.isupper():
                tag = "hl_arg"
            else:
                tag = None
            box.insert("end", w, tag) if tag else box.insert("end", w)

    # ----- indentation (optional) -----
    @staticmethod
    def _first_word(line):
        words = _strip_macro_comment(line).lower().split()
        return words[0] if words else ""

    def on_return(self, _event=None):
        """Enter keeps the indentation of the line above (one level deeper after if / else / repeat)."""
        t = self.text
        before = t.get("insert linestart", "insert")
        indent = re.match(r"[ \t]*", before).group()
        if self._first_word(before) in ("if", "else", "repeat"):
            indent += MACRO_INDENT
        t.insert("insert", "\n" + indent)
        t.see("insert")
        self.hl_soon()
        return "break"

    def on_tab(self, _event=None):
        self.text.insert("insert", MACRO_INDENT)
        self.hl_soon()
        return "break"

    def on_shift_tab(self, _event=None):
        t = self.text
        ln = t.index("insert").split(".")[0]
        line = t.get(f"{ln}.0", f"{ln}.end")
        cut = len(line) - len(line.lstrip(" "))
        cut = min(cut, len(MACRO_INDENT))
        if cut:
            t.delete(f"{ln}.0", f"{ln}.{cut}")
        self.hl_soon()
        return "break"

    def on_key_release(self, event=None):
        """Typing 'end' / 'else' at the start of an indented line pulls it back one level."""
        t = self.text
        if event is not None and event.keysym in ("d", "D", "e", "E"):
            ln = t.index("insert").split(".")[0]
            line = t.get(f"{ln}.0", f"{ln}.end")
            if (line.strip().lower() in ("end", "else") and line.startswith(MACRO_INDENT)
                    and t.compare("insert", "==", f"{ln}.end")):
                t.delete(f"{ln}.0", f"{ln}.{len(MACRO_INDENT)}")
        self.hl_soon()

    def tidy(self):
        """Indent the whole script by its if / else / repeat blocks."""
        t = self.text
        pos = t.index("insert")
        level, out = 0, []
        for raw in t.get("1.0", "end-1c").split("\n"):
            word = self._first_word(raw)
            if word in ("end", "else"):
                level = max(0, level - 1)
            out.append(MACRO_INDENT * level + raw.strip() if raw.strip() else "")
            if word in ("if", "else", "repeat"):
                level += 1
        new = "\n".join(out)
        if new != t.get("1.0", "end-1c"):
            t.edit_separator()
            t.delete("1.0", "end")
            t.insert("1.0", new)
            t.edit_separator()
        try:
            t.mark_set("insert", pos)
        except tk.TclError:
            pass
        self.highlight()
        self.say("Indentation fixed.", good=True)

    # ----- file -----
    def load(self):
        body = self.STARTER
        if self.key:
            try:
                with open(custom_path(self.key), "r", encoding="utf-8-sig") as fh:
                    raw = fh.read()
            except (OSError, UnicodeDecodeError) as e:
                raw = ""
                self.say(f"Could not read the file: {e}", error=True)
            meta, _prog, _err = parse_macro(raw)
            self.v_name.set(meta.get("name") or os.path.splitext(self.orig_file)[0])
            self.v_type.set(normalize_macro_type(meta.get("type")) or DEFAULT_MACRO_TYPE)
            self.paint_type()
            kept, dropped, dropped_t = [], False, False
            for line in raw.splitlines():
                m = MACRO_HEADER_RE.match(line.strip())
                if m and m.group(1).lower() == "name" and not dropped:
                    dropped = True          # the Name box owns this line
                    continue
                if m and m.group(1).lower() == "type" and not dropped_t:
                    dropped_t = True        # ... and the Type selector this one
                    continue
                kept.append(line)
            body = "\n".join(kept).strip("\n") + "\n"
        self.text.insert("1.0", body)
        self.text.edit_reset()
        self.text.edit_modified(False)

    def _studio_source(self):
        return self.build_text()[1]

    def _studio_apply(self, raw):
        meta, _, errors = parse_macro(raw)
        if errors: raise StudioError(f"Line {errors[0][0]}: {errors[0][1]}")
        self.v_name.set(meta.get('name',self.v_name.get()))
        self.set_type(meta.get('type',DEFAULT_MACRO_TYPE))
        body = [line for line in raw.splitlines() if not (MACRO_HEADER_RE.match(line.strip())
                and MACRO_HEADER_RE.match(line.strip()).group(1).lower() in ('name','type'))]
        self.text.edit_separator();self.text.delete('1.0','end');self.text.insert('1.0','\n'.join(body)+'\n');self.text.edit_separator()
        self.text.edit_modified(True);self.highlight();self.sync_recording_editor();self.say('Draft updated. Choose Save to keep changes.',good=True)

    def visual_builder(self):
        from thebums_studio_ui import workflow_editor
        try:workflow_editor(self,self._studio_source(),parse_macro,_strip_macro_comment,MACRO_HEADER_RE,self._studio_source,self._studio_apply)
        except StudioError as exc:self.say(str(exc),error=True)

    def script_test(self):
        from thebums_studio_ui import script_debugger
        meta,nodes,errors=parse_macro(self._studio_source())
        if errors:self.show_errors(errors);return
        if 'recording' in meta:
            self.say('Use Recording Timeline to test recorded actions.',warn=True);return
        script_debugger(self,nodes)

    def required_files(self):
        from thebums_studio_ui import picture_preview, window, note, button
        meta,nodes,errors=parse_macro(self._studio_source())
        if errors:self.show_errors(errors);return
        names=macro_node_images(nodes)
        w=window(self,'Required Pictures','620x420')
        note(w,'Pictures used by this script. Your custom picture takes priority over the included one.')
        files = ttk.Treeview(w, columns=('picture','status'), show='headings',height=10)
        files.heading('picture',text='Picture');files.heading('status',text='Availability')
        files.column('picture',width=330);files.column('status',width=100)
        scroll=ttk.Scrollbar(w,command=files.yview);files.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y');files.pack(fill='both',expand=True,padx=10,pady=6)
        for name in names:files.insert('','end',values=(name,'Available' if image_exists(name) else 'Missing'))
        if not names:note(w,'No picture files required by script commands.')
        available=[n for n in names if image_exists(n)]
        if available:button(w,'Test on a saved screenshot',lambda:(w.destroy(),picture_preview(self,available,lambda n:override_path(n) or asset_path(n)))).pack(pady=5)
        button(w,'Close',w.destroy).pack(pady=5)

    def version_history(self):
        from thebums_studio_ui import history_window
        name=self.orig_file or safe_macro_filename(self.v_name.get())
        history_window(self,VersionHistory(os.path.join(data_dir(),'Macro-History'),name),self._studio_apply)

    def native_features(self):
        _,text=self.build_text();meta,program,errors=parse_macro(text)
        if 'recording' in meta:
            self.show_recording_options();return
        value=simpledialog.askstring('Native features','Profile: legacy, mission, female, attack',parent=self,initialvalue=meta.get('native_profile','legacy'))
        if value is None:return
        value=value.strip().lower()
        if value not in ('legacy','mission','female','attack'):
            self.say('Unknown native profile',error=True);return
        skip=value in ('female','attack') and messagebox.askyesno('Auto Skip','Enable native Auto Skip Cutscene for this script?',parent=self)
        if value!='legacy':self.set_type('raid' if value in ('female','attack') else 'mission')
        lines=[line for line in self.text.get('1.0','end-1c').splitlines() if not re.match(r'^\s*native_(profile|skip)\s*:',line,re.I)]
        self.text.delete('1.0','end');self.text.insert('1.0',f'native_profile: {value}\nnative_skip: {"on" if skip else "off"}\n'+'\n'.join(lines))
        self.say('Native profile set; Check and Save to apply.',good=True)

    def native_actions(self):
        _,text=self.build_text();meta,_,_=parse_macro(text)
        if 'recording' in meta:self.say('Lossless recording cannot contain inserted commands.',error=True);return
        win=tk.Toplevel(self);win.title('Built-in Action Library');win.configure(bg=App.BG)
        for label,command in [('Wait for image','waitimage retry_text.png 30'),('Confirm Shift','confirmshift 20'),('Wait cooldown','waitcooldown 4 10'),('Skip cutscene','skipcutscene 20'),('Open Free Chest','openfreechest()'),('Track loot','trackloot()'),('Wait Retry','retry()')]:
            self.sw.flat_button(win,label,lambda c=command:(self.insert_lines([c]),win.destroy())).pack(fill='x',padx=10,pady=3)

    def sync_recording_editor(self):
        """Keep the recording workspace in the same Settings subpage as the script editor."""
        _, raw = self.build_text(); meta, _, _ = parse_macro(raw)
        if self._recording_shell is not None:
            self._recording_shell.destroy()
            self._recording_shell = None
        self._recording_options = None
        self._recording_views = {}
        if 'recording' not in meta:
            for widget, layout in self._script_layout:
                if not widget.winfo_manager(): widget.pack(**layout)
            return
        for widget, _ in self._script_layout: widget.pack_forget()
        self.syntax_wrap.pack_forget(); self.syntax_shown = False
        shell = self._recording_shell = tk.Frame(self, bg=App.BG)
        shell.pack(fill='both', expand=True, padx=18, pady=(8,4))
        nav = tk.Frame(shell, bg=App.BG); nav.pack(fill='x')
        for i,(label,cmd) in enumerate((('Playback settings',self.show_recording_options),('Event timeline',self.recording_timeline),
                ('Import TinyTask .rec',self.import_tinytask),('Import pack',self.import_pack),('Export pack',self.export_pack),
                ('Version history',self.version_history),('How it works',self.recording_help_inline))):
            self.sw.flat_button(nav,label,cmd).grid(row=i//3,column=i%3,sticky='ew',padx=2,pady=2)
        for i in range(3):nav.columnconfigure(i,weight=1)
        self._recording_body=tk.Frame(shell,bg=App.BG);self._recording_body.pack(fill='both',expand=True,pady=(6,0))
        self.show_recording_options()

    def recording_help_inline(self):
        if 'help' not in self._recording_views:
            panel=tk.Frame(self._recording_body,bg=App.BG)
            self._recording_views['help']=panel
            text=tk.Text(panel,bg=App.LOGBG,fg=App.TEXT,wrap='word',relief='flat',padx=12,pady=12,font=(App.FONT,10))
            scroll=ttk.Scrollbar(panel,command=text.yview);scroll.pack(side='right',fill='y');text.configure(yscrollcommand=scroll.set);text.pack(fill='both',expand=True)
            text.insert('end','TINYTASK: QUICK GUIDE\n\nImport .rec, enter the original desktop size, select the helper style and start condition, then Apply / Validate and Save. Start with Roblox focused and the macro window clear of recorded mouse targets.\n\n')
            for key,choices in self.RECORDING_CHOICES.items():
                for code,name in choices.items():text.insert('end',name+'\n'+self.RECORDING_HELP[key][code]+'\n\n')
            text.insert('end','Timeline: inspect and edit a copy; Step Debugger does not send real input. Export original preserves bytes. Resolution conversion exports a separate copy.\n')
            text.configure(state='disabled')
        self._recording_show('help')

    def _recording_show(self, name):
        for view in self._recording_views.values():view.pack_forget()
        self._recording_views[name].pack(fill='both',expand=True)
        self._recording_view=name

    RECORDING_CHOICES = {
        'profile': {'manual': 'Recording only (Manual)', 'female': 'Female Titan Raid',
                    'attack': 'Attack Titan Raid', 'mission': 'Mission / Outskirts'},
        'start': {'result': 'Result screen - recording clicks Retry', 'cutscene': 'Cutscene - built-in Retry',
                  'hud': 'Combat HUD - built-in Retry', 'manual': 'Manual start - play once'},
        'mode': {'original': 'Original - play all recorded inputs',
                 'hybrid': 'Smart handoff - recording + result detection'},
        'reconnect': {'off': 'Off - stop on disconnect', 'on': 'On - reconnect and restart recording'},
        'chest': {'off': 'Off - leave chests to recording', 'finish': 'Finish only - do not open chests',
                  'free': 'Open free chest, then Finish'},
        'rescue': {'off': 'Off - no combat fallback', 'attack_shift': 'On - native Colossal combat fallback'},
        'scale': {'exact':'Exact desktop size','desktop':'Auto scale to current desktop','client':'Adapt to Roblox client area'},
        'timeout_rejoin': {'off':'Stop if recovery times out','on':'Rejoin after verified combat timeout'},
        'heatwatch': {'off':'Off - follow recording timing','on':'On - take over when Heatwave is missed'},
        'allow_shift': {'off':'Only recover after Shift','on':'Allow verified Meteoric Rain -> Shift recovery'},
    }
    RECORDING_HELP = {
        'profile': {'manual': 'Play once after Roblox is focused. No automatic repeat or raid helpers.',
                    'female': 'Use Female Raid detection, result handling and optional recovery.',
                    'attack': 'Use Attack Raid detection for Fritz or Blood Awakening recordings.',
                    'mission': 'Use mission result/HUD detection; raid chest and combat fallback are unavailable.'},
        'start': {'result': 'Choose this if the recording begins by clicking Retry on the result screen.',
                  'cutscene': 'The app clicks Retry, then starts your recording when the opening cutscene is verified.',
                  'hud': 'The app clicks Retry, then starts your recording when the combat skill HUD is verified.',
                  'manual': 'Wait for Roblox focus, then play once without a visual start trigger.'},
        'mode': {'original': 'Play the entire timeline with its original timing unless an error or explicit recovery interrupts it. Native result handling follows playback.',
                 'hybrid': 'Stop playback when a new result and Retry are verified, even if Heatwave monitoring is off. Restart at the selected trigger after Roblox is focused. A failed opening Retry may receive one verified native Retry. This is not Hybrid AI.'},
        'reconnect': {'off': 'No automatic recording recovery after a disconnect.',
                      'on': 'Requires Image Recognition and enabled Reconnect in Recovery settings. Restarts at the selected start trigger after rejoining.'},
        'chest': {'off': 'The app will not open or Finish a chest screen for you during normal recording playback.',
                  'finish': 'Use the verified Finish button without opening a chest.',
                  'free': 'Open only the free chest, then use Finish. Never opens paid chests.'},
        'scale': {'exact':'Require original desktop size.', 'desktop':'Scale absolute mouse positions in memory; original file stays unchanged.', 'client':'Map from the source game client rectangle to the current Roblox client. Enter the exact original rectangle below.'},
        'timeout_rejoin': {'off':'Stop rather than leaving an unfinished raid.', 'on':'If verified Colossal combat recovery times out, use the configured Image Reconnect route. Never rejoin on focus errors.'},
        'heatwatch': {'off':'No proactive Heatwave monitoring.', 'on':'Attack Smart handoff: watch recorded skill order and Colossal Heatwave. When Ready after lock and grace, stop the recording and use native 4 > 5 > 3. Finish is handled automatically; free chest only if selected.'},
        'allow_shift': {'off':'Only take over when Colossal form is confirmed.', 'on':'Attack Blood only: if the human Shift HUD and Meteoric Rain cooldown are confirmed in two fresh frames, send Skill 5 once and wait for verified Colossal form. Other layouts are not eligible.'},
        'rescue': {'off': 'No separate error/end-of-recording fallback. Enabling the Heatwave monitor still authorizes its own combat and Finish recovery.',
                   'attack_shift': 'If timing fails or the recording ends before a verified result, the app may continue combat only after confirming Colossal form. Focus must be restored and geometry unchanged before any recovery input.'},
    }

    def show_recording_options(self):
        if self._recording_shell is None:
            self.sync_recording_editor();return
        if 'options' in self._recording_views:
            self._recording_show('options');return
        _,raw=self.build_text();meta,_,_=parse_macro(raw)
        panel=tk.Frame(self._recording_body,bg=App.BG)
        self._recording_views['options']=panel
        try:
            rec=recording.decode(meta['recording'])
            summary=f'{len(rec.events):,} events  |  {rec.duration_ms/1000:.3f} seconds  |  SHA-256 {rec.sha256[:12]}…'
        except (KeyError,recording.RecordingError) as exc:summary=str(exc)
        tk.Label(panel,text='TinyTask recording settings',bg=App.BG,fg=App.TEXT,font=(App.FONT,12,'bold'),anchor='w').pack(fill='x')
        tk.Label(panel,text=summary,bg=App.BG,fg=App.SUB,font=(App.FONT,9),anchor='w').pack(fill='x',pady=(2,8))
        host=tk.Frame(panel,bg=App.BG);host.pack(fill='both',expand=True)
        canvas=tk.Canvas(host,bg=App.BG,highlightthickness=0);canvas.pack(side='left',fill='both',expand=True)
        scroll=ttk.Scrollbar(host,orient='vertical',command=canvas.yview);scroll.pack(side='right',fill='y');canvas.configure(yscrollcommand=scroll.set)
        form=tk.Frame(canvas,bg=App.BG);wid=canvas.create_window((0,0),window=form,anchor='nw')
        descriptions=[]
        def resize(e):
            canvas.itemconfigure(wid,width=e.width)
            for w in descriptions:w.configure(wraplength=max(160,e.width-32))
        form.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',resize)
        def section(title):
            card=tk.Frame(form,bg=App.CARD,highlightthickness=1,highlightbackground=App.BORDER)
            card.pack(fill='x',pady=(0,8))
            tk.Label(card,text=title,bg=App.CARD,fg=App.TEXT,font=(App.FONT,10,'bold'),anchor='w').pack(fill='x',padx=12,pady=(10,3))
            return card
        def caption(parent,text):
            w=tk.Label(parent,text=text,bg=App.CARD,fg=App.SUB,font=(App.FONT,9),anchor='w',justify='left',wraplength=440)
            w.pack(fill='x',padx=12,pady=(2,9));descriptions.append(w);return w
        profile='manual' if meta.get('recording_start')=='manual' else meta.get('native_profile','manual')
        v=self._recording_options={k:tk.StringVar(value=value) for k,value in {
            'profile':profile if profile in ('manual','female','attack','mission') else 'manual',
            'resolution':meta.get('recording_resolution','1366x768'),
            'start':meta.get('recording_start','result'),'mode':meta.get('recording_mode','original'),
            'reconnect':meta.get('recording_reconnect','off'),'chest':meta.get('recording_chest','off'),
            'heatwatch':meta.get('recording_heatwatch','off'),'heatlock':meta.get('recording_heatlock','40'),'heatgrace':meta.get('recording_heatgrace','2'),'rescue':meta.get('recording_rescue','off'),'scale':meta.get('recording_scale','exact'),'client':meta.get('recording_client',''),'timeout_rejoin':meta.get('recording_timeout_rejoin','off'),'allow_shift':meta.get('recording_allow_shift','off'),'recovery_after':meta.get('recording_recovery_after','0'),'target':'1920x1080'}.items()}
        # Separate display labels from persisted codes. Old .tbmacro files remain valid.
        display=self._recording_display={}
        fields=self._recording_fields={}
        hints={}
        style=ttk.Style(panel)
        style.configure('Recording.TCombobox',fieldbackground=App.LOGBG,background=App.CARD,foreground=App.TEXT,arrowcolor=App.TEXT,padding=5)
        style.map('Recording.TCombobox',fieldbackground=[('readonly',App.LOGBG),('disabled',App.CARD)],foreground=[('readonly',App.TEXT),('disabled',App.SUB)],selectbackground=[('readonly',App.LOGBG)],selectforeground=[('readonly',App.TEXT)])
        def heading(parent,title):
            tk.Label(parent,text=title,bg=App.CARD,fg=App.TEXT,font=(App.FONT,9,'bold'),anchor='w').pack(fill='x',padx=12,pady=(5,2))
        def field(parent,key,title):
            heading(parent,title)
            choices=self.RECORDING_CHOICES[key]
            display[key]=tk.StringVar(value=choices.get(v[key].get(),v[key].get()))
            w=ttk.Combobox(parent,textvariable=display[key],values=tuple(choices.values()),state='readonly',style='Recording.TCombobox',width=1)
            w.pack(fill='x',padx=12);fields[key]=w
            hints[key]=caption(parent,'')
            def selected(_event=None):
                code=next((k for k,label in choices.items() if label==display[key].get()),None)
                if code is not None:v[key].set(code)
            w.bind('<<ComboboxSelected>>',selected)
        def entry(parent,key,title,help_text):
            heading(parent,title)
            w=tk.Entry(parent,textvariable=v[key],bg=App.LOGBG,fg=App.TEXT,insertbackground=App.TEXT,relief='flat',highlightthickness=1,highlightbackground=App.BORDER,highlightcolor=App.ACCENT)
            w.pack(fill='x',padx=12,ipady=5);fields[key]=w
            caption(parent,help_text)
        playback=section('1. Playback and start conditions')
        field(playback,'profile','Built-in helper style')
        field(playback,'start','When should playback start?')
        field(playback,'mode','How should the recording play?')
        recovery=section('2. Recovery and post-raid actions')
        field(recovery,'heatwatch','Monitor Heatwave during playback')
        entry(recovery,'heatlock','Heatwave lock (seconds)','40s default, from the native Female Raid lock. Starts after visual cooldown confirmation following a Colossal Skill 4 attempt.')
        entry(recovery,'heatgrace','Ready grace (seconds)','How long a verified Ready icon can wait before native takeover.')
        field(recovery,'rescue','Fallback when recording fails')
        field(recovery,'allow_shift','Recover a missed Titan Shift')
        entry(recovery,'recovery_after','Expected raid finish (seconds from playback start)','0 = disabled. With Smart handoff and fallback enabled, at this checkpoint a verified compatible combat HUD can take over; recording continues if no compatible HUD is found.')
        field(recovery,'reconnect','Automatic reconnect')
        field(recovery,'timeout_rejoin','When combat recovery times out')
        field(recovery,'chest','Chest handling after raid')
        geometry=section('3. Recording resolution')
        entry(geometry,'resolution','Original recording desktop size','Enter the desktop size used to record the .rec, not the game client size.')
        field(geometry,'scale','How to adapt mouse coordinates')
        entry(geometry,'client','Original Roblox client: left, top, width, height','Only for Adapt to Roblox client area. Example: 0,24,1366,704 (use actual measured values).')
        entry(geometry,'target','Convert a copy to another resolution','Scales absolute mouse coordinates only. Re-import the exported copy and verify HUD/camera alignment before use.')
        self.sw.flat_button(geometry,'Export converted .rec',self.convert_recording).pack(fill='x',padx=12,pady=(0,10))
        overview=section('Current setup')
        summary_label=caption(overview,'')
        def refresh(*_):
            for key in display:
                code=v[key].get();display[key].set(self.RECORDING_CHOICES[key].get(code,code))
                hints[key].configure(text=self.RECORDING_HELP[key].get(code,'Select a valid option.'))
            prof=v['profile'].get()
            hw_allowed=prof=='attack' and v['mode'].get()=='hybrid'
            fields['heatwatch'].configure(state='readonly' if hw_allowed else 'disabled')
            if not hw_allowed and v['heatwatch'].get()!='off':v['heatwatch'].set('off')
            for k in ('heatlock','heatgrace'):fields[k].configure(state='normal' if hw_allowed and v['heatwatch'].get()=='on' else 'disabled')
            combat=prof=='attack' and v['rescue'].get()=='attack_shift'
            fields['allow_shift'].configure(state='readonly' if combat else 'disabled')
            if not combat and v['allow_shift'].get()!='off':v['allow_shift'].set('off')
            checkpoint_allowed=combat and v['mode'].get()=='hybrid'
            fields['recovery_after'].configure(state='normal' if checkpoint_allowed else 'disabled')
            if not checkpoint_allowed and v['recovery_after'].get()!='0':v['recovery_after'].set('0')
            fields['client'].configure(state='normal' if v['scale'].get()=='client' else 'disabled')
            allowed=combat and v['reconnect'].get()=='on'
            fields['timeout_rejoin'].configure(state='readonly' if allowed else 'disabled')
            if not allowed and v['timeout_rejoin'].get()!='off':v['timeout_rejoin'].set('off')
            summary_label.configure(text=('Manual: one playback, no native loop.' if prof=='manual' else
                'Start: '+display['start'].get()+'\nPlayback: '+display['mode'].get()+'\nFallback: '+display['rescue'].get()))
        def profile_changed(*_):
            prof=v['profile'].get();manual=prof=='manual';mission=prof=='mission';attack=prof=='attack'
            starts=('manual',) if manual else ('result','hud') if mission else ('result','cutscene','hud')
            fields['start'].configure(values=tuple(self.RECORDING_CHOICES['start'][k] for k in starts),state='disabled' if manual else 'readonly')
            if v['start'].get() not in starts:v['start'].set(starts[0])
            for key,allowed,default in [('mode',not manual,'original'),('reconnect',not manual,'off'),('chest',not manual and not mission,'off'),('rescue',attack,'off')]:
                fields[key].configure(state='readonly' if allowed else 'disabled')
                if not allowed:v[key].set(default)
            refresh()
        for key in display:v[key].trace_add('write',profile_changed if key=='profile' else refresh)
        profile_changed()
        def wheel(e):
            units=(-1 if e.num==4 else 1) if e.num in (4,5) else -int(e.delta/120)
            if units:canvas.yview_scroll(units,'units')
        def bind_scroll(w):
            if not isinstance(w,(ttk.Combobox,tk.Entry)):
                for event in ('<MouseWheel>','<Button-4>','<Button-5>'):w.bind(event,wheel,add='+')
            for child in w.winfo_children():bind_scroll(child)
        bind_scroll(form);bind_scroll(canvas)
        footer=tk.Frame(panel,bg=App.BG);footer.pack(fill='x',pady=(4,0))
        self.sw.flat_button(footer,'Apply / Validate',lambda:self._commit_recording_options(notify=True)).pack(side='left')
        self.sw.flat_button(footer,'Export original .rec',self.export_recording_original).pack(side='right')
        self._recording_show('options')

    def _commit_recording_options(self, notify=False):
        if self._recording_options is None:return True
        v={k:var.get().strip() for k,var in self._recording_options.items()}
        _,raw=self.build_text();meta,program,_=parse_macro(raw)
        profile=v['profile'];manual=profile=='manual'
        opts=dict(type=self.v_type.get() if manual else 'mission' if profile=='mission' else 'raid',
            native_profile='legacy' if manual else profile,recording_resolution=v['resolution'],
            recording_start='manual' if manual else v['start'],recording_mode='original' if manual else v['mode'],
            recording_reconnect='off' if manual else v['reconnect'],recording_chest='off' if manual or profile=='mission' else v['chest'],
            recording_rescue='off' if manual or profile!='attack' else v.get('rescue','off'),
            recording_scale=v.get('scale','exact'),recording_client=v.get('client',''),recording_timeout_rejoin='off' if manual else v.get('timeout_rejoin','off'),
            recording_allow_shift='off' if manual or profile!='attack' else v.get('allow_shift','off'),
            recording_recovery_after=v.get('recovery_after','0'),recording_heatwatch=v.get('heatwatch','off'),recording_heatlock=v.get('heatlock','40'),recording_heatgrace=v.get('heatgrace','2'))
        try:
            if 'recording' not in meta:raise recording.RecordingError('Open a recording first')
            rec,*_=recording.metadata(dict(meta,**opts),program)
        except recording.RecordingError as exc:self.say(str(exc),error=True);return False
        if any(meta.get(k)!=value for k,value in opts.items()):
            lines=[line for line in self.text.get('1.0','end-1c').splitlines()
                if not re.match(r'^\s*(native_profile|recording_(resolution|start|reconnect|mode|chest|rescue|scale|client|timeout_rejoin|recovery_after|allow_shift|heatwatch|heatlock|heatgrace))\s*:',line,re.I)]
            self.set_type(opts['type']);self.text.edit_separator();self.text.delete('1.0','end')
            self.text.insert('1.0',''.join(f'{k}: {value}\n' for k,value in opts.items() if k!='type')+'\n'.join(lines)+'\n')
            self.text.edit_separator();self.text.edit_modified(True)
        if notify:self.say(f'Validated {len(rec.events)} events. Options applied to draft; Save to keep.',good=True)
        return True

    def import_tinytask(self):
        path=filedialog.askopenfilename(parent=self,filetypes=[('TinyTask recording','*.rec')])
        if not path:return
        try:
            with open(path,'rb') as fh:rec=recording.parse(fh.read(recording.MAX_BYTES+1))
            if not messagebox.askyesno('Import recording',f'{len(rec.events)} events / {rec.duration_ms/1000:.3f}s. Replace current editor contents? No auto-execution.',parent=self):return
            size='1366x768'
            if self._recording_options is not None:size=self._recording_options['resolution'].get()
            meta=dict(native_profile='legacy',recording_start='manual',recording_mode='original',recording_reconnect='off',recording_chest='off',recording_rescue='off',recording_resolution=size,recording=rec.encoded())
            self.v_name.set(os.path.splitext(os.path.basename(path))[0]);self.set_type('mission')
            self.text.delete('1.0','end');self.text.insert('1.0','\n'.join(f'{k}: {value}' for k,value in meta.items())+'\n')
            self.text.edit_modified(True);self.sync_recording_editor()
            self.say(f'Imported {len(rec.events)} events. Verify source resolution and choose options, then Save. Nothing runs automatically.',good=True)
        except (OSError,recording.RecordingError) as exc:self.say(str(exc),error=True)

    def export_recording_original(self):
        if not self._commit_recording_options():return
        _,raw=self.build_text();meta,program,errors=parse_macro(raw)
        if errors:self.show_errors(errors);return
        try:
            rec,*_=recording.metadata(meta,program)
            path=filedialog.asksaveasfilename(parent=self,defaultextension='.rec',filetypes=[('TinyTask recording','*.rec')])
            if not path:return
            with open(path,'xb') as fh:fh.write(rec.raw())
            self.say('Original recording exported byte-for-byte.',good=True)
        except (OSError,recording.RecordingError) as exc:self.say(str(exc),error=True)

    def recording_timeline(self):
        if not self._commit_recording_options():return
        if 'timeline' in self._recording_views:self._recording_show('timeline');return
        _,text=self.build_text();meta,program,errors=parse_macro(text)
        if errors or 'recording' not in meta:self.say('Open a valid TinyTask recording first.',error=True);return
        if self._recording_shell is None:self.sync_recording_editor()
        rec,*_=recording.metadata(meta,program)
        win=tk.Frame(self._recording_body,bg=App.BG);self._recording_views['timeline']=win
        toolbar=tk.Frame(win,bg=App.BG);toolbar.pack(fill='x')
        tk.Label(win,text='Timeline — edits apply to export copy only',bg=App.BG,fg=App.TEXT).pack(fill='x')
        cols=('index','ms','delay','message','low','high','hwnd');tree=ttk.Treeview(win,columns=cols,show='headings')
        for col in cols:tree.heading(col,text=col);tree.column(col,width=72,minwidth=55)
        hscroll=ttk.Scrollbar(win,orient='horizontal',command=tree.xview)
        scroll=ttk.Scrollbar(win,command=tree.yview);tree.configure(yscrollcommand=scroll.set,xscrollcommand=hscroll.set)
        rows=recording.editable_rows(rec)
        editable=len(rows)<=10000
        note=tk.Label(win,bg=App.BG,fg=App.TEXT,text=f'{len(rec.events)} events · original SHA-256 {rec.sha256[:12]}…');note.pack(side='bottom',fill='x')
        edit_value=tk.StringVar();editbar=tk.Frame(win,bg=App.BG);editbar.pack(side='bottom',fill='x')
        tk.Label(editbar,text='message, low, high, delay ms, hwnd',bg=App.BG,fg=App.SUB).pack(anchor='w')
        entry=ttk.Entry(editbar,textvariable=edit_value);entry.pack(fill='x',side='left',expand=True)
        def refresh(selected=None):
            tree.delete(*tree.get_children());elapsed=0
            for i,(m,l,h,d,hwnd) in enumerate(rows[:10000]):
                elapsed+=d;tree.insert('','end',iid=str(i),values=(i+1,elapsed,d,hex(m),hex(l),hex(h),hex(hwnd)))
            if selected is not None and 0<=selected<len(rows):tree.selection_set(str(selected));tree.see(str(selected))
        def selected():
            chosen=tree.selection();return int(chosen[0]) if chosen else None
        def edit():
            i=selected()
            if i is None:return
            value=edit_value.get()
            try:
                row=tuple(int(v.strip(),0) for v in value.split(','))
                if len(row)!=5 or any(not 0<=v<=0xffffffff for v in row):raise ValueError()
                rows[i]=row;refresh(i)
            except ValueError:note.configure(text='Invalid event fields. Original unchanged.')
        def move(step):
            i=selected()
            if i is None or not 0<=i+step<len(rows):return
            rows[i],rows[i+step]=rows[i+step],rows[i];refresh(i+step)
        def remove():
            i=selected()
            if i is not None:rows.pop(i);refresh(min(i,len(rows)-1))
        def duplicate():
            i=selected()
            if i is not None:rows.insert(i+1,rows[i]);refresh(i+1)
        def validate(save=False):
            try:
                copy_rec=recording.edited_copy(rows,rec.events[0].timestamp)
                if save:
                    path=filedialog.asksaveasfilename(parent=win,defaultextension='.rec',filetypes=[('TinyTask recording','*.rec')])
                    if not path:return
                    with open(path,'xb') as f:f.write(copy_rec.raw())
                note.configure(text=f'Validated {len(copy_rec.events)} events · {copy_rec.duration_ms/1000:.3f}s · '+('COPY saved' if save else 'dry run: no input sent'))
            except (OSError,recording.RecordingError) as exc:note.configure(text=str(exc))
        def debug():
            try:self.recording_debugger(recording.edited_copy(rows,rec.events[0].timestamp),win)
            except recording.RecordingError as exc:note.configure(text=str(exc))
        if editable:
            tree.bind('<<TreeviewSelect>>',lambda e:edit_value.set(', '.join(str(v) for v in rows[selected()])) if selected() is not None else None)
            ttk.Button(editbar,text='Apply event edit',command=edit).pack(side='right')
            for i,(label,cmd) in enumerate([('Duplicate',duplicate),('Delete',remove),('Up',lambda:move(-1)),('Down',lambda:move(1)),('Test Without Input',validate),('Save copy',lambda:validate(True)),('Step debugger',debug)]):
                ttk.Button(toolbar,text=label,command=cmd).grid(row=i//4,column=i%4,sticky='ew',padx=2,pady=2)
        else:
            editbar.pack_forget();note.configure(text='Read-only preview of first 10,000 events; original is complete.')
        hscroll.pack(side='bottom',fill='x');scroll.pack(side='right',fill='y');tree.pack(fill='both',expand=True)
        refresh();self._recording_show('timeline')

    def recording_debugger(self,rec,parent):
        from thebums_recording_debugger import RecordingDebugger
        debug=RecordingDebugger(rec)
        if 'debugger' in self._recording_views:self._recording_views.pop('debugger').destroy()
        win=tk.Frame(self._recording_body,bg=App.BG);self._recording_views['debugger']=win
        info=tk.Label(win,bg=App.BG,fg=App.TEXT,justify='left',anchor='w',font=(App.FONT,10))
        info.configure(wraplength=520);info.pack(fill='x',padx=4,pady=4)
        bar=tk.Frame(win,bg=App.BG);bar.pack(fill='x',padx=12)
        tree=ttk.Treeview(win,columns=('index','ms','action','parameters'),show='headings',height=12)
        for col,width in [('index',70),('ms',90),('action',150),('parameters',330)]:
            tree.heading(col,text=col);tree.column(col,width=width)
        hscroll=ttk.Scrollbar(win,orient='horizontal',command=tree.xview);hscroll.pack(side='bottom',fill='x')
        scroll=ttk.Scrollbar(win,command=tree.yview);tree.configure(yscrollcommand=scroll.set,xscrollcommand=hscroll.set)
        scroll.pack(side='right',fill='y');tree.pack(fill='both',expand=True,padx=4,pady=4)
        tree.tag_configure('breakpoint',background='#67462a',foreground='white')
        tree.tag_configure('next',background='#244b66',foreground='white')
        rows=recording.timeline(rec)
        for i,row in enumerate(rows):tree.insert('','end',iid=str(i),values=row)
        previous=[None]
        def refresh(reason='Ready',select_next=True):
            snap=debug.snapshot();idx=snap['next_index']
            info.configure(text=(f"{reason} | {idx}/{snap['total']} events | virtual time {snap['elapsed_ms']/1000:.3f}s\n"
                f"Held key codes: {snap['held_keys'] or 'none'} | Mouse: {snap['held_buttons'] or 'none'} | Cursor: {snap['pointer']}\n"
                'Simulation only — no real input, screenshots, network or native actions.'))
            for i in (previous[0],idx):
                if i is not None and 0<=i<len(rows):tree.item(str(i),tags=('breakpoint',) if i in debug.breakpoints else ('next',) if i==idx else ())
            previous[0]=idx
            if select_next and not debug.done:tree.selection_set(str(idx));tree.see(str(idx))
        def step():debug.step();refresh('Finished' if debug.done else 'Stepped')
        def advance():refresh({'breakpoint':'Pause point reached — Step to continue','finished':'Finished','budget':'1,000-event budget reached — Continue again'}[debug.advance()])
        def breakpoint():
            selected=tree.selection()
            if selected:
                i=int(selected[0]);debug.toggle_breakpoint(i)
                tree.item(str(i),tags=('breakpoint',) if i in debug.breakpoints else ('next',) if i==debug.index else ())
                refresh('Pause point updated',False)
        def reset():debug.reset();refresh('Reset (breakpoints retained)')
        for i,(label,cmd) in enumerate([('Step',step),('Continue',advance),('Toggle pause point',breakpoint),('Reset',reset),('Back to Timeline',self.recording_timeline)]):
            ttk.Button(bar,text=label,command=cmd).grid(row=i//3,column=i%3,sticky='ew',padx=3,pady=2)
        refresh();self._recording_show('debugger')

    def convert_recording(self):
        if not self._commit_recording_options():return
        _,text=self.build_text();meta,program,errors=parse_macro(text)
        if errors or 'recording' not in meta:self.say('Open a valid recording first.',error=True);return
        if self._recording_shell is None:
            self.sync_recording_editor();return
        try:
            rec,source,*_=recording.metadata(meta,program)
            value=self._recording_options['target'].get()
            target=recording.resolution(value)
            copy_rec=recording.convert(rec,source,target)
            path=filedialog.asksaveasfilename(parent=self,defaultextension='.rec',filetypes=[('TinyTask recording','*.rec')])
            if not path:return
            with open(path,'xb') as fh:fh.write(copy_rec.raw())
            self.say('Converted COPY saved. Original untouched. Re-import to use; verify layout first.',good=True)
        except (OSError,recording.RecordingError) as exc:self.say(str(exc),error=True)

    def export_pack(self):
        if not self._commit_recording_options():return
        import thebums_macro_pack as packs
        _,text=self.build_text();meta,program,errors=parse_macro(text)
        if errors:self.show_errors(errors);return
        try:
            images={}
            for name in macro_node_images(program):
                mine=override_path(name)
                if mine:
                    with open(mine,'rb') as fh:images[name]=fh.read(packs.MAX_IMAGE+1)
                elif not os.path.isfile(asset_path(name)):
                    raise recording.RecordingError('Missing referenced image: '+name)
            if images and not messagebox.askyesno('Export pack',f'Include {len(images)} custom referenced image(s)? Review for private information first.',parent=self):return
            data=packs.create(text,images)
            path=filedialog.asksaveasfilename(parent=self,defaultextension='.tbpack',filetypes=[('Macro package','*.tbpack')])
            if path:
                with open(path,'xb') as fh:fh.write(data)
                self.say('Macro package saved.',good=True)
        except (OSError,recording.RecordingError) as exc:self.say(str(exc),error=True)

    def import_pack(self):
        import thebums_macro_pack as packs
        path=filedialog.askopenfilename(parent=self,filetypes=[('Macro package','*.tbpack')])
        if not path:return
        try:
            with open(path,'rb') as fh:text,images=packs.read(fh.read(packs.MAX_TOTAL+1))
            meta,program,errors=parse_macro(text)
            if errors:raise recording.RecordingError(str(errors[0]))
            references=macro_node_images(program)
            if not set(images)<=set(references):raise recording.RecordingError('Package contains unreferenced images')
            missing=packs.missing_dependencies(references,images,image_exists)
            if missing:raise recording.RecordingError('Missing package dependencies: '+', '.join(missing))
            mapping=packs.private_names(images);text=packs.remap_script(text,mapping,normalize_image_name)
            meta,program,errors=parse_macro(text)
            if errors:raise recording.RecordingError(str(errors[0]))
            if not messagebox.askyesno('Import pack',f'Replace editor contents and import {len(images)} isolated image(s)? Nothing will run until you save and start.',parent=self):return
            packs.install_images(ensure_override_dir(),images)
            self.v_name.set(meta.get('name','Imported macro'));self.set_type(meta.get('type','mission'))
            self.text.delete('1.0','end');self.text.insert('1.0',text)
            self.text.edit_modified(True);self.sync_recording_editor()
            self.say('Package imported; images isolated from native detection. Inspect before saving.',good=True)
        except (OSError,recording.RecordingError) as exc:self.say(str(exc),error=True)

    def build_text(self):
        name = self.v_name.get().strip()
        lines = []
        for line in self.text.get("1.0", "end-1c").splitlines():
            m = MACRO_HEADER_RE.match(line.strip())
            if m and m.group(1).lower() in ("name", "type"):
                continue                    # only the Name box / Type selector set these
            lines.append(line)
        return name, f"name: {name}\ntype: {self.v_type.get()}\n" + "\n".join(lines).rstrip() + "\n"

    def save(self):
        if not self._commit_recording_options():return
        name, text = self.build_text()
        if not name:
            self.say("Give the macro a name first.", error=True)
            return
        _meta, _prog, errors = parse_macro(text)
        if errors:
            self.show_errors(errors)
            return
        if 'recording' in _meta and running():
            self.say('Stop the current macro before saving and selecting a recording.',error=True)
            return
        fname = safe_macro_filename(name)
        path = os.path.join(custom_dir(), fname)
        if os.path.exists(path) and fname != self.orig_file:
            if not messagebox.askyesno("thebums", f"{fname} already exists. Replace it?", parent=self):
                return
        try:
            history_root = os.path.join(data_dir(),'Macro-History')
            VersionHistory(history_root,fname).capture(path)
            if self.orig_file and self.orig_file != fname:
                VersionHistory(history_root,self.orig_file).capture(os.path.join(custom_dir(),os.path.basename(self.orig_file)))
        except (OSError,StudioError) as exc:
            if not messagebox.askyesno('Version history unavailable',f'Could not save a previous-version snapshot: {exc}\nSave the macro without a new snapshot?',parent=self):return
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path)           # never leaves a half-written file behind
            if self.orig_file and self.orig_file != fname:      # renamed: remove the old file
                old = os.path.join(custom_dir(), os.path.basename(self.orig_file))
                if os.path.isfile(old):
                    os.remove(old)
        except (OSError,StudioError) as e:
            self.say(f"Could not save: {e}", error=True)
            return
        self.text.edit_modified(False)
        self.sw.macro_saved(CUSTOM_PREFIX + fname)
        self.sw.say(f"Saved {fname} - it is the picked config now", good=True)
        if 'recording' in _meta:
            if settings['family'] == CUSTOM_PREFIX + fname:
                log(f"TinyTask recording saved and selected: {name}. Start from the configured {_meta.get('recording_start','result')} screen.")
            else:
                log(f"TinyTask recording saved: {name}. Select it in Macros before Start.")
        self.destroy()

    def delete(self):
        name = self.v_name.get().strip() or self.orig_file
        if not messagebox.askyesno("thebums", f"Delete '{name}'?\nThe .tbmacro file is removed for good.",
                                   parent=self):
            return
        try:
            os.remove(custom_path(self.key))
        except OSError as e:
            self.say(f"Could not delete: {e}", error=True)
            return
        self.sw.macro_deleted(self.key)
        self.sw.say(f"Deleted {name}", good=True)
        self.destroy()

    def open_folder(self):
        folder = custom_dir()
        try:
            if IS_WIN:
                os.startfile(folder)    # noqa
            else:
                subprocess.Popen(["open" if IS_MAC else "xdg-open", folder])
        except Exception:  # noqa: BLE001
            self.say(folder)

    def close(self):
        if self.rec is not None:
            return                          # recording: finish that first (the stop key)
        pending = False
        if self._recording_options is not None:
            _,raw=self.build_text();meta,_,_=parse_macro(raw)
            pending=any(self._recording_options[k].get()!=meta.get(field,default) for k,field,default in (
                ('resolution','recording_resolution',''),('start','recording_start','result'),('mode','recording_mode','original'),
                ('reconnect','recording_reconnect','off'),('chest','recording_chest','off'),('rescue','recording_rescue','off'),('scale','recording_scale','exact'),('client','recording_client',''),('timeout_rejoin','recording_timeout_rejoin','off'),('allow_shift','recording_allow_shift','off'),('recovery_after','recording_recovery_after','0'),('heatwatch','recording_heatwatch','off'),('heatlock','recording_heatlock','40'),('heatgrace','recording_heatgrace','2')))
            pending=pending or self._recording_options['profile'].get()!=('manual' if meta.get('recording_start')=='manual' else meta.get('native_profile','manual'))
        if (pending or self.text.edit_modified()) and not messagebox.askyesno(
                "thebums", "Close without saving your changes?", parent=self):
            return
        self.destroy()

    # ----- checking -----
    def show_errors(self, errors):
        self.text.tag_remove("bad", "1.0", "end")
        # line numbers of the file = line numbers here + HEAD_LINES (name: / type: are added on top)
        for no, _msg in errors:
            ln = no - self.HEAD_LINES
            if ln >= 1:
                self.text.tag_add("bad", f"{ln}.0", f"{ln}.end+1c")
        no, msg = errors[0]
        more = f"  (+{len(errors) - 1} more)" if len(errors) > 1 else ""
        self.say(f"Line {max(1, no - self.HEAD_LINES)}: {msg}{more}", error=True)
        self.text.see(f"{max(1, no - self.HEAD_LINES)}.0")

    def check(self):
        self.text.tag_remove("bad", "1.0", "end")
        _name, text = self.build_text()
        _meta, prog, errors = parse_macro(text)
        if errors:
            self.show_errors(errors)
        else:
            if 'recording' in _meta:
                rec,*_=recording.metadata(_meta,prog)
                msg=f"Validated {len(rec.events)} recorded events / {rec.duration_ms/1000:.3f}s · SHA-256 {rec.sha256[:12]}…"
                if self._recording_shell is None:self.sync_recording_editor()
            else:
                msg = f"Looks good - {count_macro_nodes(prog)} command(s)."
            missing = [n for n in macro_node_images(prog) if not image_exists(n)]
            if missing:
                self.say(f"{msg} Missing picture(s): {', '.join(missing)} - add them with the "
                         "Images button.", warn=True)
            else:
                self.say(msg, good=True)

    def open_command_guide(self):
        """Open the custom-macro command guide with the same markdown renderer as the raid guides."""
        existing = getattr(self, "command_guide", None)
        if existing is not None and existing.winfo_exists():
            existing.set_family("__custom_macro__")
            existing.deiconify()
            existing.lift()
            existing.focus_force()
            return
        self.command_guide = GuideWindow(self, "__custom_macro__")

    def toggle_syntax(self):
        if self.syntax_shown:
            self.syntax_wrap.pack_forget()
        else:
            self.syntax_wrap.pack(side="top", fill="x", padx=18, pady=(6, 0), before=self.text.master)
        self.syntax_shown = not self.syntax_shown

    # ----- helpers for the text box -----
    def insert_lines(self, lines):
        if self.text.index("insert").split(".")[1] != "0":
            self.text.insert("insert", "\n")
        self.text.insert("insert", "\n".join(lines) + "\n")
        self.text.see("insert")
        self.highlight()

    def pick_click(self):
        def picked(x, y):
            self.insert_lines([f"click {x} {y}"])
            self.say(f"Added: click {x} {y}", good=True)
            self.deiconify()
            self.lift()
        pick_screen_spot(self, "Click the spot the macro should click   (Esc to cancel)", picked)

    # ----- recording -----
    def start_record(self):
        if running():
            self.say("Stop the macro before recording.", error=True)
            return
        if self.rec is not None:
            return
        self.rec = MacroRecorder(use_binds=bool(self.v_binds.get()))
        try:
            self.rec.start()
        except Exception as e:  # noqa: BLE001
            self.rec = None
            self.say(f"Could not start recording: {type(e).__name__}: {e}", error=True)
            return
        self.sw.app.root.withdraw()  # hide the single application window during recording
        ind = tk.Toplevel(self.sw.app.root)
        self.indicator = ind
        ind.overrideredirect(True)
        ind.attributes("-topmost", True)
        ind.configure(bg="#111111", highlightthickness=1, highlightbackground="#ef4444")
        self.ind_label = tk.Label(ind, text="", font=(App.FONT, 11, "bold"), fg="#ffffff",
                                  bg="#111111", padx=14, pady=8)
        self.ind_label.pack(side="left")
        stop = tk.Label(ind, text="Stop", font=(App.FONT, 10, "bold"), fg="#ffffff", bg="#ef4444",
                        padx=12, pady=8, cursor="hand2")
        stop.pack(side="left")
        stop.bind("<Button-1>", lambda _e: setattr(self.rec, "stop_requested", True))
        self.ind_label.configure(text="Recording starts in 3 ... switch to the game")
        ind.update_idletasks()
        ml, mt, mw, _mh = macro_monitor_rect(self)
        w, h = ind.winfo_reqwidth() + 60, ind.winfo_reqheight()
        x, y = ml + (mw - w) // 2, mt + 8
        ind.geometry(f"{w}x{h}{x:+d}{y:+d}")
        self.rec.ignore = (x, y, x + w, y + h)
        self.countdown(3)

    def countdown(self, n):
        if self.rec is None:
            return
        if n > 0:
            self.ind_label.configure(text=f"Recording starts in {n} ... switch to the game")
            self.after(1000, lambda: self.countdown(n - 1))
            return
        self.ind_label.configure(text=f"\u25cf REC   press {QUIT_KEY.upper()} to stop")
        self.rec.begin()
        self.poll_record()

    def poll_record(self):
        if self.rec is None:
            return
        if self.rec.stop_requested:
            self.finish_record()
            return
        self.after(80, self.poll_record)

    def finish_record(self):
        rec, self.rec = self.rec, None
        try:
            lines = rec.to_lines()
        finally:
            rec.stop()                          # also binds F8 / F6 / F7 again
        if self.indicator is not None:
            self.indicator.destroy()
            self.indicator = None
        self.sw.app.root.deiconify()
        self.deiconify()
        self.lift()
        self.focus_force()
        self.sw.app.keep_settings_on_top()
        if not lines:
            self.say("Nothing was recorded - press some keys while it counts as recording.",
                     error=True)
            return
        self.insert_lines(["# recorded " + time.strftime("%Y-%m-%d %H:%M")] + lines)
        extra = ""
        if rec.skipped:
            extra += f" Skipped keys the macro can't press: {', '.join(sorted(rec.skipped))}."
        if not rec.mouse_ok:
            extra += " Mouse clicks can't be recorded on this system."
        self.say(f"Recorded {len(lines)} line(s). Mouse movement is not recorded - "
                 f"use moverel for camera turns.{extra}", good=True)

    def say(self, msg, error=False, good=False, warn=False):
        self.note.configure(text=msg, fg="#f87171" if error else "#34d399" if good
                            else "#fbbf24" if warn else App.SUB)
        if self.say_job:
            self.after_cancel(self.say_job)
            self.say_job = None
        if msg and not error:
            self.say_job = self.after(8000 if not warn else 14000,
                                      lambda: self.note.configure(text=""))


class FailsafeConfigWindow(SettingsSubpage):
    """Failsafe > Configure: the look down switch and its time / pixels / step delay, plus a Test
    button (look down + clicking only). Every change is saved right away."""
    FIELDS = (
        ("look_time", "Time", "sec", "How long the mouse is moved down."),
        ("look_pixels", "Pixels per step", "px", "How far the mouse moves down in one step "
                                                 "(relative movement, works in a locked mouse)."),
        ("look_step", "Step delay", "sec", "Pause between two steps."),
    )

    def __init__(self, sw):
        super().__init__(sw)
        self.sw = sw
        self.save_job = None
        self.say_job = None
        self.vars = {}
        self.title(f"{APP_NAME} - failsafe look down")
        self.configure(bg=App.BG)
        self._close_action = self.close

        card = tk.Frame(self, bg=App.CARD, highlightthickness=1, highlightbackground=App.BORDER)
        card.pack(fill="both", expand=True, padx=18, pady=(16, 8))
        f = tk.Frame(card, bg=App.CARD)
        f.pack(fill="both", expand=True, padx=16, pady=14)
        tk.Label(f, text="LOOK DOWN", font=(App.FONT, 8, "bold"), fg=App.SUB, bg=App.CARD,
                 anchor="w").pack(fill="x")

        row = tk.Frame(f, bg=App.CARD)
        row.pack(fill="x", pady=(10, 2))
        sw_btn = ToggleSwitch(row, sw.v_fs_look, sw.commit, parent_bg=App.CARD)
        sw_btn.pack(side="right")
        lbl = tk.Label(row, text="Look down before clicking", font=(App.FONT, 10), fg=App.TEXT,
                       bg=App.CARD, anchor="w", cursor="hand2")
        lbl.pack(side="left")
        lbl.bind("<Button-1>", sw_btn.flip)
        self.hint(f, "Press ctrl, move the mouse down, press ctrl again - before the failsafe "
                     "clicks. Some setups look up instead, so leave it off if that happens to you.")

        fs = settings["failsafe"]
        for key, label, unit, hint in self.FIELDS:
            row = tk.Frame(f, bg=App.CARD)
            row.pack(fill="x", pady=(12, 0))
            tk.Label(row, text=label, font=(App.FONT, 10), fg=App.TEXT, bg=App.CARD,
                     width=14, anchor="w").pack(side="left")
            var = tk.StringVar(value=f"{fs[key]:g}")
            var.trace_add("write", lambda *_: self.save_soon())
            self.vars[key] = var
            e = tk.Entry(row, textvariable=var, width=8, font=(App.FONT, 10), justify="center",
                         bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT, relief="flat",
                         highlightthickness=1, highlightbackground=App.BORDER,
                         highlightcolor=App.ACCENT)
            e.pack(side="left", ipady=3)
            e.bind("<FocusOut>", lambda _e: self.commit())
            tk.Label(row, text=unit, font=(App.FONT, 9), fg=App.SUB,
                     bg=App.CARD).pack(side="left", padx=(6, 0))
            self.hint(f, hint)
        self.total = tk.Label(f, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.CARD, anchor="w")
        self.total.pack(fill="x", pady=(12, 0))

        btns = tk.Frame(f, bg=App.CARD)
        btns.pack(fill="x", pady=(14, 0))
        self.test_btn = sw.flat_button(btns, "Stop test" if failsafe_test_running() else "Test",
                                       sw.toggle_failsafe_test)
        self.test_btn.pack(side="left")
        sw.flat_button(btns, "Reset", self.reset).pack(side="left", padx=(8, 0))
        self.hint(f, "Test runs only the look down + clicking part (5 clicks at the failsafe spot), "
                     "3s after you press it - click into Roblox first. Press it again to stop.")

        self.note = tk.Label(self, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                             anchor="w", justify="left", wraplength=400)
        self.note.pack(fill="x", padx=20, pady=(0, 12))

        self.update_total()
        self.update_idletasks()
        self.deiconify()
        self.lift()
        self.focus_force()

    def hint(self, parent, text):
        lbl = tk.Label(parent, text=text, font=(App.FONT, 8), fg=App.SUB, bg=App.CARD,
                       anchor="w", justify="left", wraplength=400)
        lbl.pack(fill="x", pady=(4, 0))
        return lbl

    def say(self, msg, error=False, good=False):
        self.note.configure(text=msg, fg="#f87171" if error else "#34d399" if good else App.SUB)
        if self.say_job:
            self.after_cancel(self.say_job)
            self.say_job = None
        if msg and not error:
            self.say_job = self.after(6000, lambda: self.note.configure(text=""))

    def update_total(self):
        fs = settings["failsafe"]
        steps = max(1, int(fs["look_time"] / fs["look_step"]))
        self.total.configure(text=f"About {steps} steps x {fs['look_pixels']}px = "
                                  f"{steps * fs['look_pixels']}px of mouse movement in total")

    def save_soon(self):
        if self.save_job:
            self.after_cancel(self.save_job)
        self.save_job = self.after(500, self.commit)

    def commit(self):
        if self.save_job:
            try:
                self.after_cancel(self.save_job)
            except tk.TclError:
                pass
            self.save_job = None
        fs = settings["failsafe"]
        for key, var in self.vars.items():
            lo, hi = FAILSAFE_LOOK_LIMITS[key]
            try:
                v = float(var.get().replace(",", "."))
            except ValueError:
                continue                        # being typed / empty: keep the old value
            v = min(hi, max(lo, v))
            fs[key] = int(round(v)) if key == "look_pixels" else v
        save_stats()
        self.update_total()

    def reset(self):
        fs = settings["failsafe"]
        defaults = {"look_time": LOOK_DOWN_TIME, "look_pixels": LOOK_DOWN_PIXELS,
                    "look_step": LOOK_DOWN_STEP}
        for key, val in defaults.items():
            fs[key] = val
            self.vars[key].set(f"{val:g}")
        self.commit()
        self.say("Look down settings reset to the defaults", good=True)

    def close(self):
        self.commit()
        self.destroy()


class ReconnectConfigWindow(SettingsSubpage):
    """Recovery > Reconnect > Configure. The Reconnect switch is off by default and can only be
    turned on once every setting below it is filled in (reconnect_missing())."""
    THUMB_W, THUMB_H = 200, 70
    SMALL_W, SMALL_H = 110, 36          # the Select / Play thumbnails

    def __init__(self, sw):
        super().__init__(sw)
        self.sw = sw
        self.say_job = None
        self.save_job = None
        self.spot_vars = {}                 # key -> (X var, Y var)
        for key, _name in RECONNECT_SPOTS:
            cur = settings["reconnect"]["spots"].get(key)
            vx = tk.StringVar(value="" if cur is None else str(cur[0]))
            vy = tk.StringVar(value="" if cur is None else str(cur[1]))
            for v in (vx, vy):
                v.trace_add("write", lambda *_: self.save_soon())
            self.spot_vars[key] = (vx, vy)
        self.title(f"{APP_NAME} - reconnect")
        self.configure(bg=App.BG)
        self._close_action = self.close

        # everything scrolls (mouse wheel or the bar) when the window is shorter than its content
        holder = tk.Frame(self, bg=App.BG)
        self.canvas = tk.Canvas(holder, bg=App.BG, highlightthickness=0, bd=0)
        self.scroll = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=App.BG)
        self.inner_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>",
                        lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self.inner_id, width=e.width))

        card = tk.Frame(self.inner, bg=App.CARD, highlightthickness=1, highlightbackground=App.BORDER)
        card.pack(fill="both", expand=True, padx=(0, 6))
        f = tk.Frame(card, bg=App.CARD)
        f.pack(fill="both", expand=True, padx=16, pady=14)

        # the switch
        self.v_on = tk.BooleanVar(value=bool(settings["reconnect"]["enabled"]))
        row = tk.Frame(f, bg=App.CARD)
        row.pack(fill="x")
        self.toggle = ToggleSwitch(row, self.v_on, self.on_toggle, parent_bg=App.CARD)
        self.toggle.pack(side="right")
        lbl = tk.Label(row, text="Reconnect", font=(App.FONT, 11, "bold"), fg=App.TEXT,
                       bg=App.CARD, anchor="w", cursor="hand2")
        lbl.pack(side="left")
        lbl.bind("<Button-1>", self.toggle.flip)
        self.req = tk.Label(f, text="", font=(App.FONT, 8), anchor="w", justify="left",
                            bg=App.CARD, wraplength=400)
        self.req.pack(fill="x", pady=(4, 0))

        tk.Label(f, text=f"On a disconnect, verified Level 2 Leave, or !reconnect, "
                         f"game {ROBLOX_GAME_ID} is rejoined using the configured recovery route.",
                 font=(App.FONT, 8), fg=App.SUB,
                 bg=App.CARD, anchor="w", justify="left", wraplength=400).pack(fill="x", pady=(4, 0))

        tk.Frame(f, height=1, bg=App.BORDER).pack(fill="x", pady=(12, 10))
        tk.Label(f, text="Reconnect Method", font=(App.FONT,10,"bold"),
                 fg=App.TEXT,bg=App.CARD).pack(anchor='w')
        self.rc_method = tk.StringVar(value=settings['reconnect'].get('method','image'))
        for label,value in (("Image Recognition (Beta)",'image'),
                            ("Coordinate Recognition (Legacy)",'coordinates')):
            tk.Radiobutton(f,text=label,variable=self.rc_method,value=value,
                           command=self._choose_reconnect_method,bg=App.CARD,fg=App.TEXT,
                           selectcolor=App.LOGBG,activebackground=App.CARD,
                           activeforeground=App.TEXT).pack(anchor='w')
        self.rc_mode_host = tk.Frame(f,bg=App.CARD)
        self.rc_mode_host.pack(fill="x")
        self.rc_image_options = tk.Frame(self.rc_mode_host,bg=App.CARD)
        tk.Label(self.rc_image_options,text="Server Mode",font=(App.FONT,10,'bold'),
                 fg=App.TEXT,bg=App.CARD).pack(anchor='w',pady=(6,3))
        self.rc_server = tk.StringVar(value=settings['reconnect'].get('server_mode','public'))
        for label,value in (("Public Server",'public'),
                            ("Private Server (PS Code)",'ps_code'),
                            ("Private Server (Gamepass)",'gamepass')):
            tk.Radiobutton(self.rc_image_options,text=label,variable=self.rc_server,value=value,
                           command=self._save_image_mode,bg=App.CARD,fg=App.TEXT,
                           selectcolor=App.LOGBG,activebackground=App.CARD,
                           activeforeground=App.TEXT).pack(anchor='w')
        self.rc_code_container=tk.Frame(self.rc_image_options,bg=App.CARD)
        tk.Label(self.rc_code_container,text="Private Server Code (stored locally)",
                 font=(App.FONT,8),fg=App.SUB,bg=App.CARD).pack(anchor='w')
        self.rc_code=tk.StringVar(value=settings['reconnect'].get('ps_code',''))
        self.rc_code_entry=tk.Entry(self.rc_code_container,textvariable=self.rc_code,show='•',
                                    bg=App.LOGBG,fg=App.TEXT,insertbackground=App.TEXT,
                                    relief='flat',highlightthickness=1,
                                    highlightbackground=App.BORDER)
        self.rc_code_entry.pack(fill='x',ipady=5,pady=(3,2))
        self.rc_code_entry.bind('<FocusOut>',lambda _e:self._save_image_mode())
        self.rc_show_code=tk.BooleanVar(value=False)
        tk.Checkbutton(self.rc_code_container, text='Show PS Code',
                       variable=self.rc_show_code,
                       command=self._toggle_ps_code_visibility,
                       bg=App.CARD, fg=App.TEXT, selectcolor=App.LOGBG,
                       activebackground=App.CARD, activeforeground=App.TEXT,
                       cursor='hand2').pack(anchor='w', pady=(3, 0))
        tk.Label(self.rc_code_container,
                 text='Codes may contain uppercase/lowercase letters and numbers. Case matters.',
                 font=(App.FONT, 8), fg=App.SUB, bg=App.CARD,
                 wraplength=385, justify='left').pack(anchor='w',pady=(2, 0))
        tk.Label(self.rc_image_options,text="Supports Outskirts, Attack Titan (Fritz/Blood) and Female Titan raids. "
                 "Shared recognition images are included. No screenshots or coordinates to fill in. "
                 "Only PS Code mode requires your own code.",
                 font=(App.FONT,8),fg=App.SUB,bg=App.CARD,
                 wraplength=385,justify='left').pack(anchor='w',pady=(6,4))
        test_box=tk.Frame(self.rc_image_options,bg=App.CARD)
        test_box.pack(fill='x',pady=(8,4))
        tk.Label(test_box,text='Test Auto Reconnect',font=(App.FONT,10,'bold'),fg=App.TEXT,bg=App.CARD).pack(anchor='w')
        tk.Label(test_box,text='Open the selected Roblox screen, then switch to Roblox within 5 seconds. Uses your selected server, mission/raid and modifiers. Stop with F7.',font=(App.FONT,8),fg=App.SUB,bg=App.CARD,wraplength=385,justify='left').pack(anchor='w',pady=(3,4))
        self.rc_test_start=tk.BooleanVar(value=False)
        tk.Checkbutton(test_box,text='Also start the mission or raid (no combat macro)',variable=self.rc_test_start,bg=App.CARD,fg=App.TEXT,selectcolor=App.LOGBG,activebackground=App.CARD,activeforeground=App.TEXT).pack(anchor='w')
        self.sw.flat_button(test_box,'Test from Game Page',lambda:self.run_reconnect_test('game_page')).pack(fill='x',pady=(4,2))
        self.sw.flat_button(test_box,'Test from Slot A',lambda:self.run_reconnect_test('slot')).pack(fill='x',pady=(2,4))
        self.build_modifier_profiles(f)
        self.rc_legacy_options = tk.Frame(f,bg=App.CARD)
        f = self.rc_legacy_options
        tk.Frame(f,height=1,bg=App.BORDER).pack(fill='x',pady=(12,10))

        # setting 1: the Images (the Disconnect Image + the two that gate the clicks)
        tk.Label(f, text="Images", font=(App.FONT, 10, "bold"), fg=App.TEXT, bg=App.CARD,
                 anchor="w").pack(fill="x")
        tk.Label(f, text=f'A screenshot of just that text or button. Disconnect: the message Roblox '
                         f'shows when you are disconnected (the macro watches for it). Select: the '
                         f'first click happens {RECONNECT_FIRST_DELAY:g}s after it shows. Play: '
                         f'Click play (lobby) waits until it shows. Same for both tabs.',
                 font=(App.FONT, 8), fg=App.SUB, bg=App.CARD, anchor="w", justify="left",
                 wraplength=400).pack(fill="x", pady=(2, 0))
        self.img_lbls = {}
        self.img_thumbs = {}
        for kind in RECONNECT_ALL_IMAGES:
            self._image_row(f, kind)

        tk.Frame(f, height=1, bg=App.BORDER).pack(fill="x", pady=(14, 10))

        # setting: the delay between the clicks
        tk.Label(f, text="Click delay", font=(App.FONT, 10, "bold"), fg=App.TEXT, bg=App.CARD,
                 anchor="w").pack(fill="x")
        tk.Label(f, text=f"Seconds the macro waits before each click after the first one "
                         f"(default {RECONNECT_CLICK_DELAY:g}s), except Play after Create. The first click happens "
                         f"{RECONNECT_FIRST_DELAY:g}s after \"Select\" shows.",
                 font=(App.FONT, 8), fg=App.SUB, bg=App.CARD, anchor="w", justify="left",
                 wraplength=400).pack(fill="x", pady=(2, 0))
        drow = tk.Frame(f, bg=App.CARD)
        drow.pack(fill="x", pady=(8, 0))
        tk.Label(drow, text="Delay between clicks", font=(App.FONT, 10), fg=App.TEXT, bg=App.CARD,
                 width=17, anchor="w").pack(side="left")
        self.delay_var = tk.StringVar(value=f"{reconnect_click_delay():g}")
        self.delay_var.trace_add("write", lambda *_: self.save_soon())
        de = tk.Entry(drow, textvariable=self.delay_var, width=6, font=(App.FONT, 10),
                      justify="center", bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT,
                      relief="flat", highlightthickness=1, highlightbackground=App.BORDER,
                      highlightcolor=App.ACCENT)
        de.pack(side="left", ipady=3, padx=(0, 6))
        de.bind("<FocusOut>", lambda _e: self.commit_spots())
        tk.Label(drow, text="sec", font=(App.FONT, 9), fg=App.SUB, bg=App.CARD).pack(side="left")
        prow = tk.Frame(f, bg=App.CARD)
        prow.pack(fill="x", pady=(6, 0))
        tk.Label(prow, text="Create > Play delay", font=(App.FONT, 10), fg=App.TEXT, bg=App.CARD,
                 width=17, anchor="w").pack(side="left")
        self.play_var = tk.StringVar(value=f"{reconnect_play_delay():g}")
        self.play_var.trace_add("write", lambda *_: self.save_soon())
        pe = tk.Entry(prow, textvariable=self.play_var, width=6, font=(App.FONT, 10),
                      justify="center", bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT,
                      relief="flat", highlightthickness=1, highlightbackground=App.BORDER,
                      highlightcolor=App.ACCENT)
        pe.pack(side="left", ipady=3, padx=(0, 6))
        pe.bind("<FocusOut>", lambda _e: self.commit_spots())
        tk.Label(prow, text="sec", font=(App.FONT, 9), fg=App.SUB, bg=App.CARD).pack(side="left")
        tk.Label(f, text=f"The wait before the Play click that follows Create (default "
                         f"{RECONNECT_PLAY_DELAY:g}s).", font=(App.FONT, 8), fg=App.SUB, bg=App.CARD,
                 anchor="w", justify="left", wraplength=400).pack(fill="x", pady=(4, 0))

        tk.Frame(f, height=1, bg=App.BORDER).pack(fill="x", pady=(14, 10))

        # settings 2-11: the coordinates, in three sub tabs
        tk.Label(f, text="Coordinates", font=(App.FONT, 10, "bold"), fg=App.TEXT, bg=App.CARD,
                 anchor="w").pack(fill="x")
        tk.Label(f, text=f"Press Pick, then click on that spot on your screen. After a rejoin the "
                         f"macro clicks them one by one, top to bottom: the first {RECONNECT_FIRST_DELAY:g}s "
                         f"after \"Select\" shows, the rest one Click delay apart. "
                         f"The first 4 are the same in both tabs. Every coordinate of the tab "
                         f"your macro uses (Missions or Raids) has to be filled in before "
                         f"Reconnect can be turned on.",
                 font=(App.FONT, 8), fg=App.SUB, bg=App.CARD, anchor="w", justify="left",
                 wraplength=400).pack(fill="x", pady=(2, 8))
        self.sub = reconnect_macro_tab()     # opens on the tab the selected macro uses
        tabs = tk.Frame(f, bg=App.CARD)
        tabs.pack(fill="x")
        self.sub_btns = {}
        for tab in RECONNECT_TABS:
            lb = tk.Label(tabs, text=tab, font=(App.FONT, 10, "bold"), padx=16, pady=5,
                          cursor="hand2")
            lb.pack(side="left", padx=(0, 6))
            lb.bind("<Button-1>", lambda _e, n=tab: self.show_sub(n))
            self.sub_btns[tab] = lb
        self.sub_note = tk.Label(f, text="", font=(App.FONT, 8), fg=App.SUB, bg=App.CARD,
                                 anchor="w", justify="left", wraplength=400)
        self.sub_note.pack(fill="x", pady=(8, 0))
        self.sub_host = tk.Frame(f, bg=App.CARD)
        self.sub_host.pack(fill="x")
        self.sub_frames = {}
        for tab in RECONNECT_TABS:
            fr = tk.Frame(self.sub_host, bg=App.CARD)
            for key, name in RECONNECT_TAB_SPOTS[tab]:
                self._spot_row(fr, key, name)
            self.sub_frames[tab] = fr

        self.note = tk.Label(self, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                             anchor="w", justify="left", wraplength=400)
        self.note.pack(side="bottom", fill="x", padx=20, pady=(0, 12))   # always visible under the scroll area
        holder.pack(side="top", fill="both", expand=True, padx=(18, 8), pady=(16, 8))

        self._render_image_mode()
        self.show_sub(self.sub)
        self.refresh()
        self.update_idletasks()
        # as tall as the content, but never taller than the screen allows
        maxh = max(260, int(self.winfo_screenheight() * 0.80) - self.note.winfo_reqheight() - 40)
        self.canvas.configure(width=self.inner.winfo_reqwidth(),
                              height=min(self.inner.winfo_reqheight(), maxh))
        self.update_idletasks()
        x = sw.winfo_rootx() + 30
        y = max(0, min(sw.winfo_rooty() + 30, self.winfo_screenheight() - self.winfo_reqheight() - 60))
        self.deiconify()
        self.lift()
        self.focus_force()

    def _wheel(self, e):
        self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    # ----- sub tabs -----
    def _spot_row(self, parent, key, name):
        sw = self.sw
        vx, vy = self.spot_vars[key]
        row = tk.Frame(parent, bg=App.CARD)
        row.pack(fill="x", pady=(6, 0))
        tk.Label(row, text=name, font=(App.FONT, 10), fg=App.TEXT, bg=App.CARD, width=17,
                 anchor="w").pack(side="left")
        for axis, var in (("X", vx), ("Y", vy)):
            tk.Label(row, text=axis, font=(App.FONT, 9), fg=App.SUB,
                     bg=App.CARD).pack(side="left", padx=(0, 3))
            e = tk.Entry(row, textvariable=var, width=5, font=(App.FONT, 10),
                         justify="center", bg=App.LOGBG, fg=App.TEXT,
                         insertbackground=App.TEXT, relief="flat", highlightthickness=1,
                         highlightbackground=App.BORDER, highlightcolor=App.ACCENT)
            e.pack(side="left", ipady=3, padx=(0, 8))
            e.bind("<FocusOut>", lambda _e: self.commit_spots())
        sw.flat_button(row, "Pick",
                       lambda k=key, n=name: self.pick_spot(k, n)).pack(side="left")
        clear = tk.Label(row, text="Clear", font=(App.FONT, 8), fg=App.SUB, bg=App.CARD,
                         cursor="hand2")
        clear.pack(side="left", padx=(10, 0))
        clear.bind("<Button-1>", lambda _e, k=key, n=name: self.clear_spot(k, n))
        clear.bind("<Enter>", lambda _e, w=clear: w.configure(fg=App.TEXT))
        clear.bind("<Leave>", lambda _e, w=clear: w.configure(fg=App.SUB))

    def _image_row(self, parent, kind):
        sw = self.sw
        row = tk.Frame(parent, bg=App.CARD)
        row.pack(fill="x", pady=(8, 0))
        tk.Label(row, text=RECONNECT_IMAGE_NAMES[kind], font=(App.FONT, 10), fg=App.TEXT,
                 bg=App.CARD, width=10, anchor="w").pack(side="left")
        box = tk.Frame(row, bg=App.LOGBG, highlightthickness=1, highlightbackground=App.BORDER,
                       width=self.SMALL_W + 10, height=self.SMALL_H + 10)
        box.pack(side="left")
        box.pack_propagate(False)
        lbl = tk.Label(box, text="No picture", font=(App.FONT, 8), fg=App.SUB, bg=App.LOGBG)
        lbl.pack(expand=True)
        self.img_lbls[kind] = lbl
        sw.flat_button(row, "Change", lambda k=kind: self.img_change(k)).pack(side="left", padx=(8, 0))
        sw.flat_button(row, "Paste", lambda k=kind: self.img_paste(k)).pack(side="left", padx=(4, 0))
        rm = tk.Label(row, text="Remove", font=(App.FONT, 8), fg=App.SUB, bg=App.CARD,
                      cursor="hand2")
        rm.pack(side="left", padx=(10, 0))
        rm.bind("<Button-1>", lambda _e, k=kind: self.img_remove(k))
        rm.bind("<Enter>", lambda _e, w=rm: w.configure(fg=App.TEXT))
        rm.bind("<Leave>", lambda _e, w=rm: w.configure(fg=App.SUB))

    def _make_thumb(self, filename, w, h):
        path = override_path(filename)
        img = _read_image(path) if path else None
        if img is None:
            return None
        ih, iw = img.shape[:2]
        k = min(w / iw, h / ih, 3.0)
        img = cv2.resize(img, (max(1, int(iw * k)), max(1, int(ih * k))),
                         interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        ok, buf = cv2.imencode(".png", img)
        return tk.PhotoImage(data=base64.b64encode(buf.tobytes())) if ok else None

    def refresh_images(self):
        for kind, filename in RECONNECT_ALL_IMAGES.items():
            photo = self._make_thumb(filename, self.SMALL_W, self.SMALL_H)
            self.img_thumbs[kind] = photo            # keep the PhotoImage alive
            lbl = self.img_lbls.get(kind)
            if lbl is not None:
                if photo is not None:
                    lbl.configure(image=photo, text="")
                else:
                    lbl.configure(image="", text="No picture")

    def img_change(self, kind):
        name = RECONNECT_IMAGE_NAMES[kind]
        path = filedialog.askopenfilename(
            parent=self, title=f'Pick your "{name}" picture',
            filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")])
        self.lift()
        if not path:
            return
        if import_override_picture(path, RECONNECT_ALL_IMAGES[kind]):
            self.refresh()
            self.say(f'{name}: your picture is saved.', good=True)
        else:
            self.say("Could not read that picture.", error=True)

    def img_paste(self, kind):
        name = RECONNECT_IMAGE_NAMES[kind]
        img = clipboard_image()
        if img is None:
            self.say("No screenshot on the clipboard. Take one first (Win+Shift+S), then press "
                     "Paste.", error=True)
        elif save_override_image(img, RECONNECT_ALL_IMAGES[kind]):
            self.refresh()
            self.say(f"{name}: pasted from the clipboard.", good=True)
        else:
            self.say("Could not save the picture.", error=True)

    def img_remove(self, kind):
        name = RECONNECT_IMAGE_NAMES[kind]
        if remove_override_picture(RECONNECT_ALL_IMAGES[kind]):
            self.refresh()
            self.say(f"{name} picture removed.", good=True)
        else:
            self.say("Could not remove your picture.", error=True)

    def show_sub(self, name):
        self.sub = name
        for tab, fr in self.sub_frames.items():
            if tab == name:
                fr.pack(fill="x")
            else:
                fr.pack_forget()
        self.style_subtabs()

    def style_subtabs(self):
        """Tab colours + a '!' on the tab of the selected macro while it has an empty coordinate."""
        if not hasattr(self, "sub_frames"):
            return
        used = reconnect_macro_tab()
        spots = settings["reconnect"]["spots"]
        for tab, lb in self.sub_btns.items():
            on = tab == self.sub
            incomplete = (tab == used
                          and any(spots.get(k) is None for k, _n in RECONNECT_TAB_SPOTS[tab]))
            lb.configure(text=tab + ("  !" if incomplete else ""),
                         bg=App.ACCENT_BG if on else App.LOGBG,
                         fg="#ffffff" if on else ("#fbbf24" if incomplete else App.SUB))
        if self.sub == used:
            txt = (f"Your macro ({settings['family']}) uses this tab: all 8 coordinates have "
                   f"to be filled in. The first 4 are shared with the other tab.")
        else:
            txt = (f"Not used by your macro ({settings['family']}) - it uses the {used} tab. "
                   f"The first 4 are shared with that tab.")
        self.sub_note.configure(text=txt)

    def _render_image_mode(self):
        if self.rc_method.get()=='image':
            self.rc_legacy_options.pack_forget()
            self.rc_image_options.pack(fill='x',pady=(6,4))
            if self.rc_server.get()=='ps_code':
                self.rc_code_container.pack(fill='x',pady=(6,4))
            else:
                self.rc_code_container.pack_forget()
        else:
            self.rc_image_options.pack_forget()
            self.rc_legacy_options.pack(fill='x')

    def _choose_reconnect_method(self):
        settings['reconnect']['method_selected'] = True
        self._save_image_mode()

    def _toggle_ps_code_visibility(self):
        # Display-only toggle: never changes, copies or logs the stored code.
        self.rc_code_entry.configure(show='' if self.rc_show_code.get() else '•')

    def _save_image_mode(self):
        rc=settings['reconnect']
        rc['method']=self.rc_method.get()
        rc['server_mode']=self.rc_server.get()
        entered_code=self.rc_code.get()
        invalid_code=len(entered_code)>128 or any(ord(c)<32 for c in entered_code)
        if invalid_code:
            # Never truncate or silently discard characters from a PS Code.
            rc['ps_code']=''
            rc['enabled']=False
            self.v_on.set(False)
        else:
            rc['ps_code']=entered_code  # keep every letter, digit and its case
        # Do not keep reconnect enabled when the new mode is incomplete.
        if reconnect_missing():
            rc['enabled']=False
            self.v_on.set(False)
        save_stats()
        self._render_image_mode()
        self.update_requirements()
        if invalid_code:
            self.say('PS Code must be at most 128 printable characters. Please correct it.',
                     error=True)
        else:
            self.say('Reconnect method saved',good=True)

    # ----- state -----
    def say(self, msg, error=False, good=False):
        self.note.configure(text=msg, fg="#f87171" if error else "#34d399" if good else App.SUB)
        if self.say_job:
            self.after_cancel(self.say_job)
            self.say_job = None
        if msg and not error:
            self.say_job = self.after(6000, lambda: self.note.configure(text=""))

    def refresh(self):
        """The thumbnails, the 'still needed' line and the switch follow what is set right now."""
        self.refresh_images()
        self.update_requirements()

    def update_requirements(self):
        """The 'still needed' line and the switch follow what is set right now."""
        missing = reconnect_missing()
        if missing:
            self.req.configure(text="Fill in before Reconnect can be turned on: "
                                    + ", ".join(missing), fg="#fbbf24")
            if self.v_on.get():                 # something it needs is gone: switch it off
                self.v_on.set(False)
                settings["reconnect"]["enabled"] = False
                save_stats()
        else:
            self.req.configure(text=("Shared image templates ready. No personal calibration needed."
                if settings['reconnect'].get('method')=='image' else "Everything Reconnect needs is set."), fg="#34d399")
        self.style_subtabs()
        self.sw.update_reconnect_status()

    def on_toggle(self):
        wanted = bool(self.v_on.get())
        self._save_image_mode()
        if wanted and reconnect_missing():
            self.v_on.set(False)                # can't be turned on yet
            self.say("Fill in " + ", ".join(reconnect_missing()) + " first", error=True)
            return
        self.v_on.set(wanted)
        settings["reconnect"]["enabled"] = wanted
        save_stats()
        self.sw.update_reconnect_status()
        self.say("Reconnect is on" if self.v_on.get() else "Reconnect is off", good=self.v_on.get())

    # ----- the coordinates -----
    def pick_spot(self, key, name):
        def picked(x, y):
            self.spot_vars[key][0].set(str(x))
            self.spot_vars[key][1].set(str(y))
            self.commit_spots()
            self.say(f"{name} set to {x}, {y}", good=True)
        pick_screen_spot(self, f"Click on: {name}   (Esc to cancel)", picked)

    def clear_spot(self, key, name):
        self.spot_vars[key][0].set("")
        self.spot_vars[key][1].set("")
        self.commit_spots()
        self.say(f"{name} cleared", good=True)

    def save_soon(self):
        if self.save_job:
            self.after_cancel(self.save_job)
        self.save_job = self.after(500, self.commit_spots)

    def build_modifier_profiles(self, parent):
        box=tk.Frame(parent,bg=App.CARD,highlightthickness=1,highlightbackground=App.BORDER)
        box.pack(fill='x',pady=(10,4))
        tk.Label(box,text='AUTO EQUIP MODIFIERS',font=(App.FONT,10,'bold'),bg=App.CARD,fg=App.TEXT).pack(anchor='w',padx=8,pady=6)
        tk.Label(box,text='Optional: after Create Room, before START. Bundled video-calibrated assets. If verification fails, START is blocked.',wraplength=380,justify='left',bg=App.CARD,fg=App.SUB).pack(anchor='w',padx=8)
        profiles=modifiers.clean_profiles(settings['reconnect'].get('modifier_profiles'))
        self.modifier_vars={}
        profile_bar=tk.Frame(box,bg=App.CARD);profile_bar.pack(fill='x',padx=8,pady=(8,2))
        profile_body=tk.Frame(box,bg=App.CARD);profile_body.pack(fill='x',padx=8,pady=5)
        profile_frames={}; profile_buttons={}
        def show_profile(mode):
            for k, row in profile_frames.items():
                row.pack_forget()
                profile_buttons[k].configure(bg=App.ACCENT_BG if k==mode else App.FIELD)
            profile_frames[mode].pack(fill='x')
        for mode,title in (('mission','Mission'),('attack','Attack Raid'),('female','Female Raid')):
            profile_buttons[mode]=self.sw.flat_button(profile_bar,title,lambda m=mode:show_profile(m))
            profile_buttons[mode].pack(side='left',fill='x',expand=True,padx=(0,4))
            row=tk.Frame(profile_body,bg=App.CARD);profile_frames[mode]=row
            enabled=tk.BooleanVar(value=profiles[mode]['enabled'])
            choices={key:tk.BooleanVar(value=key in profiles[mode]['selected']) for key in modifiers.applicable(mode)}
            self.modifier_vars[mode]=(enabled,choices)
            tk.Checkbutton(row,text='Enable '+title+' profile',variable=enabled,command=lambda m=mode:self.save_modifier_profile(m),bg=App.CARD,fg=App.TEXT,selectcolor=App.LOGBG,activebackground=App.CARD,activeforeground=App.TEXT).pack(anchor='w')
            choices_box=tk.Frame(row,bg=App.CARD);choices_box.pack(fill='x',pady=4)
            for i,(key,var) in enumerate(choices.items()):
                tk.Checkbutton(choices_box,text=modifiers.LABELS[key],variable=var,command=lambda m=mode:self.save_modifier_profile(m),bg=App.CARD,fg=App.TEXT,selectcolor=App.LOGBG,activebackground=App.CARD,activeforeground=App.TEXT).grid(row=i//2,column=i%2,sticky='w',padx=(8,12))
            buttons=tk.Frame(row,bg=App.CARD);buttons.pack(fill='x',pady=5)
            self.sw.flat_button(buttons,'Test Modifiers Only',lambda m=mode:self.run_modifier_test(m,False)).pack(side='left',padx=(0,6))
            self.sw.flat_button(buttons,'Test Modifiers & Start',lambda m=mode:self.run_modifier_test(m,True)).pack(side='left')
        show_profile(reconnect_modifier_mode() or 'mission')
        tk.Label(box,text='Development test: 1920x1080 Legacy, English UI, maximized window; F7 stops. Profiles off by default.',wraplength=380,justify='left',bg=App.CARD,fg=App.SUB).pack(anchor='w',padx=8,pady=5)

    def run_reconnect_test(self, from_screen):
        if running():
            messagebox.showwarning('Reconnect test','Stop the current macro first.',parent=self);return
        self._save_image_mode()
        start_after=bool(self.rc_test_start.get())
        label='AOT:R game detail page' if from_screen=='game_page' else 'Slot A selection screen'
        if not messagebox.askyesno('Reconnect test','Prepare the '+label+'. Switch to Roblox within 5 seconds. '+('The test will click START and confirm game entry; it will not skip the cutscene or run combat.' if start_after else 'The test stops at the room START button without starting a match.'),parent=self):return
        try:
            start_reconnect_test(from_screen,start_after)
            self.sw.app.root.iconify()
        except image_rc.ReconnectError as exc:messagebox.showerror('Reconnect test',str(exc),parent=self)

    def run_modifier_test(self, mode, start_after):
        if running():
            messagebox.showwarning('Modifier test','Stop the current macro first.',parent=self);return
        if not messagebox.askyesno('Modifier test', 'Prepare the matching room with LEAVE / MODIFIERS / START. Switch to Roblox within 5 seconds. '+('This test will click START, but will not run combat.' if start_after else 'This test will NOT click START.'),parent=self):return
        _,choices=self.modifier_vars[mode]
        try:
            start_modifier_test(mode,[key for key,var in choices.items() if var.get()],start_after)
            self.sw.app.root.iconify()  # prevent always-on-top Settings from masking the lobby
        except image_rc.ReconnectError as exc:messagebox.showerror('Modifier test',str(exc),parent=self)

    def save_modifier_profile(self, mode):
        enabled, choices=self.modifier_vars[mode]
        if enabled.get():
            try:modifier_scroll.MenuVision(os.path.dirname(asset_path('modifiers_video/panel.png')),mode)
            except image_rc.ReconnectError as exc:
                enabled.set(False);messagebox.showwarning('Modifiers',str(exc),parent=self)
        profiles=modifiers.clean_profiles(settings['reconnect'].get('modifier_profiles'))
        profiles[mode]={'enabled':bool(enabled.get()),'selected':[key for key,var in choices.items() if var.get()]}
        settings['reconnect']['modifier_profiles']=profiles
        save_stats()

    def commit_spots(self):
        if self.save_job:
            try:
                self.after_cancel(self.save_job)
            except tk.TclError:
                pass
            self.save_job = None
        spots = settings["reconnect"]["spots"]
        if hasattr(self, "delay_var"):
            try:
                d = float(self.delay_var.get().strip().replace(",", "."))
                lo, hi = RECONNECT_CLICK_DELAY_RANGE
                settings["reconnect"]["click_delay"] = float(min(hi, max(lo, d)))
            except ValueError:
                pass                            # empty / half typed: keep the last good value
        if hasattr(self, "play_var"):
            try:
                d = float(self.play_var.get().strip().replace(",", "."))
                lo, hi = RECONNECT_CLICK_DELAY_RANGE
                settings["reconnect"]["play_delay"] = float(min(hi, max(lo, d)))
            except ValueError:
                pass
        for key, (vx, vy) in self.spot_vars.items():
            try:
                x, y = int(vx.get()), int(vy.get())
                if x >= 0 and y >= 0:
                    spots[key] = [x, y]
            except ValueError:
                if not vx.get().strip() and not vy.get().strip():
                    spots[key] = None           # both empty = not set
        save_stats()
        self.update_requirements()

    def close(self):
        self.commit_spots()
        self.destroy()


class BuiltInMacroCommandsWindow(SettingsSubpage):
    """Editable commands for each built-in mode. Defaults are not written until Save."""

    def __init__(self, settings_win, family):
        super().__init__(settings_win)
        self.sw = settings_win
        self.family = family
        self.configure(bg=App.BG)
        self.title(f"{APP_NAME} - Edit Macro Commands")
        self.header = tk.Label(self, text="", bg=App.BG, fg=App.TEXT,
                               font=(App.FONT, 13, "bold"), anchor="w")
        self.header.pack(fill="x", padx=18, pady=(16, 6))
        self.help = tk.Label(self, font=(App.FONT, 9), bg=App.BG, fg=App.SUB,
                             text=("One command per line. Press Check before Save. Changes apply next Start.\n"
                                   "'native' runs original image-aware logic; Edit Configs controls its timing.\n"
                                   "Raid combat must keep its native action to preserve Finish/Retry/Heatwave."),
                             justify="left", anchor="w")
        self.help.pack(fill="x", padx=18, pady=(0, 12))
        wrapper = tk.Frame(self, bg=App.BG)
        wrapper.pack(fill="both", expand=True, padx=18)
        self.text = tk.Text(wrapper, font=(App.MONO, 10), bg=App.LOGBG, fg=App.TEXT,
                            insertbackground=App.TEXT, wrap="none", undo=True, relief="flat",
                            padx=12, pady=10, highlightthickness=1,
                            highlightbackground=App.BORDER, highlightcolor=App.ACCENT)
        sc = ttk.Scrollbar(wrapper, orient="vertical", command=self.text.yview)
        sc.pack(side="right", fill="y")
        self.text.configure(yscrollcommand=sc.set)
        self.text.pack(side="left", fill="both", expand=True)
        buttons = tk.Frame(self, bg=App.BG)
        buttons.pack(fill="x", padx=18, pady=(12, 8))
        self.sw.flat_button(buttons, "Check", self.check).pack(side="left")
        self.sw.flat_button(buttons, "Save commands", self.save).pack(side="left", padx=(8, 0))
        self.sw.flat_button(buttons, "Reset to original", self.reset).pack(side="left", padx=(8, 0))
        self.sw.flat_button(buttons, "Command Guide", self.open_guide).pack(side="right")
        self.status = tk.Label(self, text="", font=(App.FONT, 9), fg=App.SUB,
                               bg=App.BG, anchor="w", justify="left")
        self.status.pack(fill="x", padx=18, pady=(0, 14))
        self._close_action = self.close
        self.set_family(family)
        self.deiconify()

    def close(self):
        if self.text.edit_modified() and not messagebox.askyesno(
                "Discard unsaved edits?", "Close without saving command changes?", parent=self):
            return
        self.destroy()

    def set_family(self, family):
        if family not in FAMILIES:
            return
        if getattr(self, "family", None) != family and self.text.edit_modified():
            if not messagebox.askyesno("Discard unsaved edits?",
                                       "Switching macros discards unsaved command changes.", parent=self):
                return
        self.family = family
        self.title(f"{APP_NAME} - Edit Macro Commands - {FAMILY_LABELS[family]}")
        self.header.configure(text=FAMILY_LABELS[family])
        script = load_builtin_commands(family)
        self.text.delete("1.0", "end")
        self.text.insert("1.0", script if script is not None else default_builtin_commands(family))
        self.text.edit_modified(False)
        self.status.configure(text="Custom override enabled" if script else
                              "Original macro is active; this is an editable preview")

    def check(self):
        errors = validate_builtin_commands(self.family, self.text.get("1.0", "end-1c"))
        if errors:
            no, msg = errors[0]
            self.status.configure(text=f"Line {no}: {msg}", fg="#f87171")
            return False
        self.status.configure(text="Syntax OK. Save to enable this command sequence on next Start.",
                              fg="#34d399")
        return True

    def save(self):
        if running():
            messagebox.showwarning("Stop macro first", "Stop the macro before changing commands.", parent=self)
            return
        if not self.check():
            return
        dest = builtin_commands_path(self.family)
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(self.text.get("1.0", "end-1c"))
            os.replace(tmp, dest)
        except OSError as e:
            self.status.configure(text=f"Could not save: {e}", fg="#f87171")
            return
        self.text.edit_modified(False)
        self.status.configure(text="Saved. Your script will run instead of the original next Start.",
                              fg="#34d399")

    def reset(self):
        if running():
            messagebox.showwarning("Stop macro first", "Stop the macro before resetting commands.", parent=self)
            return
        if not messagebox.askyesno("Restore original macro?",
                                   f"Delete command overrides for {FAMILY_LABELS[self.family]}?\n"
                                   "The original Python routine will be restored.", parent=self):
            return
        try:
            os.remove(builtin_commands_path(self.family))
        except FileNotFoundError:
            pass
        except OSError as e:
            self.status.configure(text=f"Reset failed: {e}", fg="#f87171")
            return
        self.text.delete("1.0", "end")
        self.text.insert("1.0", default_builtin_commands(self.family))
        self.text.edit_modified(False)
        self.status.configure(text="Original built-in routine restored (next Start).", fg="#34d399")

    def open_guide(self):
        win = getattr(self, "command_guide", None)
        if win is not None and win.winfo_exists():
            win.lift()
        else:
            self.command_guide = GuideWindow(self, "__custom_macro__")


class ConfigEditorWindow(SettingsSubpage):
    """Edit only the selected built-in macro and its relevant shared controls.

    Values are saved atomically in config.json under the original per-family
    sections, preserving all existing user overrides and backward compatibility.
    """

    def __init__(self, settings_win):
        super().__init__(settings_win)
        self.sw = settings_win
        selected = settings_win.v_family.get()
        self.family = selected if selected in FAMILIES else settings["family"]
        self.available_sections = edit_config_sections(self.family)
        self.section = self.family  # always open on the selected macro, never a stale Movement tab
        self.rows_section = self.section   # the part the boxes on screen belong to
        self.rows = {}              # key -> (spec, [StringVar], [Entry], name label)
        self.save_job = None
        self.say_job = None
        self.title(f"{APP_NAME} - edit configs - {FAMILY_LABELS.get(self.family, self.family)}")
        self.configure(bg=App.BG)
        self._close_action = self.close

        # bottom bar first, so it always stays visible
        bottom = tk.Frame(self, bg=App.BG)
        bottom.pack(side="bottom", fill="x", padx=18, pady=(8, 14))
        self.sw.flat_button(bottom, "Reset shown settings", self.reset_section).pack(side="left")
        self.note = tk.Label(bottom, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                             anchor="w", justify="left", wraplength=280)
        self.note.pack(side="left", padx=(12, 0), fill="x", expand=True)

        top = tk.Frame(self, bg=App.BG)
        top.pack(side="top", fill="x", padx=18, pady=(14, 0))
        tk.Label(top, text="SETTINGS FOR SELECTED MACRO", font=(App.FONT, 8, "bold"),
                 fg=App.SUB, bg=App.BG, anchor="w").pack(fill="x")
        items = edit_config_menu_items(self.family)
        self.dd = ModernDropdown(top, items, self.section, self.on_pick)
        self.dd.pack(fill="x", pady=(4, 0))
        self.info = tk.Label(self, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                             anchor="w", justify="left", wraplength=440)
        self.info.pack(side="top", fill="x", padx=18, pady=(6, 6))

        wrap = tk.Frame(self, bg=App.BG)
        wrap.pack(side="top", fill="both", expand=True, padx=(18, 8))
        self.canvas = tk.Canvas(wrap, bg=App.BG, highlightthickness=0, bd=0)
        self.scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=App.BG)
        self.inner_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>",
                        lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self.inner_id, width=e.width))

        self.build_rows()
        self.update_idletasks()
        x, y = settings_win.winfo_rootx() + 30, settings_win.winfo_rooty() + 30
        self.deiconify()
        self.lift()
        self.focus_force()

    def _wheel(self, e):
        self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    # ----- rows -----
    def build_rows(self):
        """Show the fields of the picked part (the caller has already committed the old ones)."""
        self.rows = {}      # first: a focus-out while the old boxes are destroyed must save nothing
        for child in self.inner.winfo_children():
            child.destroy()
        self.rows_section = self.section
        if self.section == "Movement":
            description = ("Only the shared inputs used by " +
                           FAMILY_LABELS.get(self.family, self.family) +
                           ". Saved changes affect only this macro; legacy global values "
                           "are preserved as fallbacks.")
        else:
            description = CONFIG_INFO[self.family] + "  Changes are saved automatically in config.json."
        self.info.configure(text=description)
        group, card = None, None
        for spec in edit_config_fields(self.family, self.section):
            if spec[6] != group:
                group = spec[6]
                card = self._card(group)
            self._row(card, spec)
        self.update_idletasks()
        self.canvas.yview_moveto(0)

    def _card(self, title):
        outer = tk.Frame(self.inner, bg=App.CARD, highlightbackground=App.BORDER,
                         highlightthickness=App.CARD_BW)
        outer.pack(fill="x", pady=4)
        inner = tk.Frame(outer, bg=App.CARD)
        inner.pack(fill="x", padx=16, pady=(12, 4))
        tk.Label(inner, text=title.upper(), font=(App.FONT, 8, "bold"), fg=App.SUB, bg=App.CARD,
                 anchor="w").pack(fill="x", pady=(0, 8))
        for w in (outer, inner):
            w.bind("<MouseWheel>", self._wheel)
        return inner

    def _bool_row(self, parent, spec):
        key, label, _kind, _default, _lo, _hi, _grp, hint = spec
        row = tk.Frame(parent, bg=App.CARD)
        row.pack(fill="x", pady=(0, 10))
        line = tk.Frame(row, bg=App.CARD)
        line.pack(fill="x")
        edited = (key in settings["timings"].get(self.family, {}).get("_movement", {})
                  if self.section == "Movement" else
                  key in settings["timings"].get(self.section, {}))
        name = tk.Label(line, text=label, font=(App.FONT, 10), fg=App.ACCENT if edited else App.TEXT,
                        bg=App.CARD, anchor="w", cursor="hand2")
        name.pack(side="left")
        var = tk.BooleanVar(value=bool(tv(self.section, key)))
        sw = ToggleSwitch(line, var, self.commit, parent_bg=App.CARD)   # saves right away
        sw.pack(side="right")
        name.bind("<Button-1>", sw.flip)
        tk.Label(row, text=hint, font=(App.FONT, 8), fg=App.SUB, bg=App.CARD, anchor="w",
                 justify="left", wraplength=400).pack(fill="x", pady=(3, 0))
        for w in (row, line, name, sw):
            w.bind("<MouseWheel>", self._wheel)
        self.rows[key] = (spec, [var], [], name)

    def _spot_row(self, parent, spec):
        """A coordinate: X / Y boxes + a Pick button (click on the screen) + Clear."""
        key, label, _kind, _default, lo, hi, _grp, hint = spec
        cur = tv(self.section, key)
        row = tk.Frame(parent, bg=App.CARD)
        row.pack(fill="x", pady=(0, 10))
        line = tk.Frame(row, bg=App.CARD)
        line.pack(fill="x")
        edited = (key in settings["timings"].get(self.family, {}).get("_movement", {})
                  if self.section == "Movement" else
                  key in settings["timings"].get(self.section, {}))
        name = tk.Label(line, text=label, font=(App.FONT, 10), fg=App.ACCENT if edited else App.TEXT,
                        bg=App.CARD, anchor="w")
        name.pack(side="left")
        box = tk.Frame(line, bg=App.CARD)
        box.pack(side="right")
        vars_, entries = [], []
        for i, axis in enumerate(("X", "Y")):
            tk.Label(box, text=axis, font=(App.FONT, 9), fg=App.SUB,
                     bg=App.CARD).pack(side="left", padx=(0 if i == 0 else 8, 4))
            var = tk.StringVar(value="" if cur is None else str(cur[i]))
            e = tk.Entry(box, textvariable=var, width=6, font=(App.FONT, 10), justify="center",
                         bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT, relief="flat",
                         highlightthickness=1, highlightbackground=App.BORDER,
                         highlightcolor=App.ACCENT)
            e.pack(side="left", ipady=3)
            e.bind("<Return>", lambda _e: self.commit())
            e.bind("<FocusOut>", lambda _e: self.commit())
            var.trace_add("write", lambda *_: self.save_soon())
            vars_.append(var)
            entries.append(e)
        btns = tk.Frame(row, bg=App.CARD)
        btns.pack(fill="x", pady=(6, 0))
        self.sw.flat_button(btns, "Pick spot",
                            lambda: self.pick_spot(key, label)).pack(side="left")
        clear = tk.Label(btns, text="Clear", font=(App.FONT, 9), fg=App.SUB, bg=App.CARD,
                         cursor="hand2")
        clear.pack(side="left", padx=(14, 0))
        clear.bind("<Button-1>", lambda _e: self.clear_spot(key, label))
        clear.bind("<Enter>", lambda _e: clear.configure(fg=App.TEXT))
        clear.bind("<Leave>", lambda _e: clear.configure(fg=App.SUB))
        tk.Label(row, text=hint, font=(App.FONT, 8), fg=App.SUB, bg=App.CARD, anchor="w",
                 justify="left", wraplength=400).pack(fill="x", pady=(3, 0))
        for w in (row, line, name, btns):
            w.bind("<MouseWheel>", self._wheel)
        self.rows[key] = (spec, vars_, entries, name)

    def pick_spot(self, key, label):
        row = self.rows.get(key)
        if row is None:
            return

        def picked(x, y):
            if key not in self.rows:      # the part was switched while the picker was open
                return
            row[1][0].set(str(x))
            row[1][1].set(str(y))
            self.commit()
            self.say(f"{label} set to {x}, {y}", good=True)
        pick_screen_spot(self, f"Click on {label}   (Esc to cancel)", picked)

    def clear_spot(self, key, label):
        row = self.rows.get(key)
        if row is None:
            return
        row[1][0].set("")
        row[1][1].set("")
        self.commit()
        self.say(f"{label} cleared", good=True)

    def _row(self, parent, spec):
        key, label, kind, _default, lo, hi, _grp, hint = spec
        if kind == "bool":
            self._bool_row(parent, spec)
            return
        if kind == "spot":
            self._spot_row(parent, spec)
            return
        unit = "px" if kind == "pix" else "" if kind == "num" else "s"
        cur = tv(self.section, key)
        values = list(cur) if kind == "range" else [cur]
        row = tk.Frame(parent, bg=App.CARD)
        row.pack(fill="x", pady=(0, 10))
        line = tk.Frame(row, bg=App.CARD)
        line.pack(fill="x")
        edited = (key in settings["timings"].get(self.family, {}).get("_movement", {})
                  if self.section == "Movement" else
                  key in settings["timings"].get(self.section, {}))
        name = tk.Label(line, text=label, font=(App.FONT, 10), fg=App.ACCENT if edited else App.TEXT,
                        bg=App.CARD, anchor="w")
        name.pack(side="left")
        box = tk.Frame(line, bg=App.CARD)
        box.pack(side="right")
        vars_, entries = [], []
        for i, v in enumerate(values):
            if i:
                tk.Label(box, text="-", font=(App.FONT, 10), fg=App.SUB,
                         bg=App.CARD).pack(side="left", padx=4)
            var = tk.StringVar(value=f"{v:g}")
            e = tk.Entry(box, textvariable=var, width=7, font=(App.FONT, 10), justify="center",
                         bg=App.LOGBG, fg=App.TEXT, insertbackground=App.TEXT, relief="flat",
                         highlightthickness=1, highlightbackground=App.BORDER,
                         highlightcolor=App.ACCENT)
            e.pack(side="left", ipady=3)
            e.bind("<Return>", lambda _e: self.commit())
            e.bind("<FocusOut>", lambda _e: self.commit())
            var.trace_add("write", lambda *_: self.save_soon())
            vars_.append(var)
            entries.append(e)
        tk.Label(box, text=unit, font=(App.FONT, 10), fg=App.TEXT, bg=App.CARD,
                 width=2, anchor="w").pack(side="left", padx=(6, 0))
        limits = f"Allowed: {lo:g} to {hi:g}{unit}."
        tk.Label(row, text=f"{hint} {limits}" if hint else limits, font=(App.FONT, 8), fg=App.SUB,
                 bg=App.CARD, anchor="w", justify="left", wraplength=400).pack(fill="x", pady=(3, 0))
        for w in (row, line, name):
            w.bind("<MouseWheel>", self._wheel)
        self.rows[key] = (spec, vars_, entries, name)

    # ----- saving -----
    def save_soon(self):
        if self.save_job:
            self.after_cancel(self.save_job)
        self.save_job = self.after(400, self.commit)

    def commit(self):
        """Check every box of the shown part and save it (bad boxes turn red and are not saved)."""
        if self.save_job:
            try:
                self.after_cancel(self.save_job)
            except tk.TclError:
                pass
            self.save_job = None
        if not self.rows:
            return
        section = self.rows_section
        if section == "Movement":
            family_store = settings["timings"].setdefault(self.family, {})
            store = family_store.setdefault("_movement", {})
        else:
            family_store = None
            store = settings["timings"].setdefault(section, {})
        bad = 0
        try:
            for key, (spec, vars_, entries, name) in self.rows.items():
                if spec[2] == "bool":
                    val, valid = bool(vars_[0].get()), True
                elif spec[2] == "spot":
                    valid, val = parse_spot_text(spec, [v.get() for v in vars_])
                else:
                    val = parse_cfg_text(spec, [v.get() for v in vars_])
                    valid = val is not None
                if not valid:
                    bad += 1
                    for e in entries:
                        e.configure(highlightbackground="#f87171", highlightcolor="#f87171")
                    continue
                for e in entries:
                    e.configure(highlightbackground=App.BORDER, highlightcolor=App.ACCENT)
                default = (settings["timings"].get("Movement", {}).get(key, spec[3])
                           if section == "Movement" else spec[3])
                same = ((tuple(val) == tuple(default)) if spec[2] == "range"
                        else val == default)
                if same:
                    store.pop(key, None)
                else:
                    store[key] = val
                name.configure(fg=App.ACCENT if key in store else App.TEXT)
        except tk.TclError:
            return                       # the window is closing
        if section == "Movement":
            if not store:
                family_store.pop("_movement", None)
            if not family_store:
                settings["timings"].pop(self.family, None)
        elif not store:
            settings["timings"].pop(section, None)
        save_timings()
        if bad:
            self.say("Some values are not valid numbers (or out of range) - they are marked red and not saved.",
                     error=True)

    def on_pick(self, section):
        if section == self.section or section not in self.available_sections:
            return
        self.commit()
        self.section = section
        self.build_rows()

    def set_family(self, family):
        """Follow Settings > Macros > Abilities without losing unsaved edits."""
        if family not in FAMILIES or family == self.family:
            return
        self.commit()
        self.family = family
        self.title(f"{APP_NAME} - edit configs - {FAMILY_LABELS.get(family, family)}")
        self.available_sections = edit_config_sections(family)
        self.section = family
        self.dd.close_popup()
        self.dd.set_items(edit_config_menu_items(family), value=family, notify=False)
        self.build_rows()

    def reset_section(self):
        if self.save_job:
            self.after_cancel(self.save_job)
            self.save_job = None
        # Clear only the displayed keys for the selected family.
        if self.section == "Movement":
            family_store = settings["timings"].get(self.family, {})
            store = family_store.get("_movement", {})
            for key in self.rows:
                store.pop(key, None)
            if not store:
                family_store.pop("_movement", None)
            if not family_store:
                settings["timings"].pop(self.family, None)
        else:
            store = settings["timings"].get(self.section, {})
            for key in self.rows:
                store.pop(key, None)
            if not store:
                settings["timings"].pop(self.section, None)
        save_timings()
        self.build_rows()
        self.say(f"{FAMILY_LABELS.get(self.section, 'Shared controls')}: shown settings reset.",
                 good=True)

    def say(self, msg, error=False, good=False):
        self.note.configure(text=msg, fg="#f87171" if error else "#34d399" if good else App.SUB)
        if self.say_job:
            self.after_cancel(self.say_job)
        self.say_job = self.after(5000, lambda: self.note.configure(text=""))

    def close(self):
        self.commit()
        self.destroy()


class GuideWindow(SettingsSubpage):
    """Guide: shows guides/build_<name>.txt of the picked config (Blood Awakening -> build_blood.md,
    see GUIDE_NAMES). No tabs, just the one page.
    Markdown: # headings, **bold**, *italic*, `code`, ``` blocks, - / 1. lists, > quotes, ---, [links](url),
    and pictures on their own line: ![text](images/pic.png) - the path is inside the guides folder
    (png / jpg / webp / bmp / gif), big pictures are shrunk to fit the window width."""

    def __init__(self, settings_win, family):
        super().__init__(settings_win)
        self.sw = settings_win
        self.family = family
        self.title(f"{APP_NAME} - guide - {FAMILY_LABELS.get(family, family)}")
        self.configure(bg=App.BG)
        self._close_action = self.destroy

        wrap = tk.Frame(self, bg=App.CARD, highlightbackground=App.BORDER,
                        highlightthickness=App.CARD_BW)
        wrap.pack(side="top", fill="both", expand=True, padx=18, pady=16)
        self.text = tk.Text(wrap, bg=App.CARD, fg=App.TEXT, font=(App.FONT, 10), wrap="word",
                            relief="flat", bd=0, padx=16, pady=12, cursor="arrow",
                            highlightthickness=0, spacing1=2, spacing3=2)
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.setup_tags()
        self.dividers = []          # ridge lines (# / ##) embedded in the text, stretched to the window width
        self.div_end = "1.0"
        self.photos = []            # keeps the shown pictures alive (tk drops them otherwise)
        self.has_images = False
        self.img_w = 0              # window width the pictures were scaled for
        self.refit_job = None
        self.text.bind("<Configure>", lambda _e: self.on_resize(), add="+")
        self.text.bind("<Key>", lambda e: "break" if e.state & 4 == 0 else None)   # read-only

        self.load()
        self.deiconify()
        self.lift()
        self.focus_force()

    def setup_tags(self):
        t, f = self.text, App.FONT
        t.tag_configure("h1", font=(f, 16, "bold"), spacing1=10, spacing3=6)
        t.tag_configure("h2", font=(f, 13, "bold"), foreground=App.ACCENT_TEXT, spacing1=10, spacing3=4)
        t.tag_configure("h3", font=(f, 11, "bold"), spacing1=8, spacing3=2)
        t.tag_configure("bold", font=(f, 10, "bold"))
        t.tag_configure("italic", font=(f, 10, "italic"))
        t.tag_configure("bolditalic", font=(f, 10, "bold italic"))
        t.tag_configure("code", font=(App.MONO, 9), background=App.LOGBG, foreground=App.ACCENT_SOFT)
        t.tag_configure("codeblock", font=(App.MONO, 9), background=App.LOGBG, lmargin1=12,
                        lmargin2=12, spacing1=0, spacing3=0)
        t.tag_configure("quote", foreground=App.SUB, lmargin1=14, lmargin2=14)
        t.tag_configure("bullet", lmargin1=14, lmargin2=30)
        t.tag_configure("rule", font=(f, 4), foreground=App.BORDER)
        t.tag_configure("dim", foreground=App.SUB)
        t.tag_configure("link", foreground=App.ACCENT_SOFT, underline=True)
        t.tag_bind("link", "<Enter>", lambda _e: t.configure(cursor="hand2"))
        t.tag_bind("link", "<Leave>", lambda _e: t.configure(cursor="arrow"))

    def set_family(self, family):
        self.family = family
        self.title(f"{APP_NAME} - guide - {FAMILY_LABELS.get(family, family)}")
        self.load()

    def load(self):
        name = GUIDE_NAMES.get(self.family, re.sub(r"\W+", "_", self.family.lower()))
        fname = "custom_macro_commands.txt" if self.family == "__custom_macro__" else f"build_{name}.txt"
        try:
            with open(guide_path(fname), "r", encoding="utf-8-sig") as fh:
                md = fh.read()
        except (OSError, UnicodeDecodeError):
            md = None
        t = self.text
        t.configure(state="normal")
        for d in self.dividers:
            d.destroy()
        self.dividers = []
        self.photos = []
        self.has_images = False
        t.delete("1.0", "end")
        self.div_end = "1.0"
        if md is None:
            t.insert("end", f"Nothing here yet.\n", "h3")
            t.insert("end", f"Add {GUIDE_FOLDER}/{fname} next to the macro and it shows up here.", "dim")
        else:
            # The lightweight guide renderer supports headings, inline code and bullets,
            # but not Markdown tables. Turn command/reference tables into readable entries.
            if self.family == "__custom_macro__":
                md = self._readable_command_tables(md)
            self.render(md)
        t.configure(state="disabled")
        t.yview_moveto(0)

    @staticmethod
    def _readable_command_tables(markdown):
        """Convert two-column Markdown command tables to command + explanation bullets.

        This prevents raw | and --- markers appearing in the GuideWindow renderer.
        Preserve code formatting and every command entry from the source guide.
        """
        out, in_table = [], False
        for line in markdown.splitlines():
            strip = line.strip()
            if strip.startswith("|") and strip.endswith("|"):
                cells = [cell.strip() for cell in strip.strip("|").split("|")]
                if len(cells) == 2:
                    if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells):
                        in_table = True
                        continue
                    if cells[0].casefold() == "command":
                        in_table = True
                        continue
                    if in_table:
                        out.append(f"- {cells[0]} — {cells[1]}")
                        continue
            in_table = False
            out.append(line)
        return "\n".join(out)

    # ----- pictures -----
    def on_resize(self):
        self.fit_dividers()
        w = self.text.winfo_width()
        if self.has_images and abs(w - self.img_w) > 24:      # re-scale the pictures to the new width
            if self.refit_job:
                self.after_cancel(self.refit_job)
            self.refit_job = self.after(200, self.refit_images)

    def refit_images(self):
        self.refit_job = None
        if not self.winfo_exists():
            return
        frac = self.text.yview()[0]
        self.load()
        self.text.yview_moveto(frac)

    def load_image(self, rel):
        """guides/<rel> -> tk.PhotoImage scaled to the window width (no PIL needed: cv2 decodes it)."""
        rel = urllib.parse.unquote(rel.strip()).replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        try:
            data = np.fromfile(guide_path(rel), dtype=np.uint8)
            img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
        except (OSError, ValueError):
            return None
        if img is None:
            return None
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        if img.shape[2] == 4:                       # transparent picture: blend onto the card colour
            try:
                c = App.CARD.lstrip("#")
                bg = np.array([int(c[4:6], 16), int(c[2:4], 16), int(c[0:2], 16)], dtype=np.float32)
            except (ValueError, IndexError, AttributeError):
                bg = np.zeros(3, dtype=np.float32)
            a = img[:, :, 3:4].astype(np.float32) / 255.0
            img = (img[:, :, :3].astype(np.float32) * a + bg * (1 - a)).astype(np.uint8)
        elif img.dtype != np.uint8:
            img = cv2.convertScaleAbs(img, alpha=255.0 / max(1, float(img.max())))
        tw = self.text.winfo_width()
        self.img_w = tw
        max_w = max(120, (tw if tw > 100 else 520) - 56)
        h, w = img.shape[:2]
        if w > max_w:
            img = cv2.resize(img, (max_w, max(1, int(h * max_w / w))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return None
        return tk.PhotoImage(data=base64.b64encode(buf.tobytes()))

    # ----- ridges between sections -----
    def fit_dividers(self):
        w = max(40, self.text.winfo_width() - 40)
        for d in self.dividers:
            d.configure(width=w)

    def divider(self, kind):
        """kind 'h1': thick accent bar under a # title. 'h2': double ridge line above a ## section."""
        t = self.text
        if kind == "h1":
            box = tk.Frame(t, height=3, bg=App.ACCENT)
        else:
            box = tk.Frame(t, height=5, bg=App.CARD)
            box.pack_propagate(False)
            tk.Frame(box, height=1, bg=App.BORDER).pack(side="top", fill="x")
            tk.Frame(box, height=1, bg=App.CARD).pack(side="top", fill="x")
            tk.Frame(box, height=2, bg=App.BORDER).pack(side="top", fill="x")
        box.configure(width=max(40, t.winfo_width() - 40))
        self.dividers.append(box)
        t.window_create("end", window=box, align="center")
        t.insert("end", "\n", "rule")
        self.div_end = t.index("end-1c")

    # ----- tiny markdown renderer -----
    INLINE = re.compile(r"(\*\*\*.+?\*\*\*|\*\*.+?\*\*|(?<![\w*])\*[^*\s][^*]*?\*(?![\w*])|`[^`]+`|\[[^\]]+\]\([^)]+\))")

    def inline(self, text, *tags):
        t = self.text
        pos = 0
        for m in self.INLINE.finditer(text):
            if m.start() > pos:
                t.insert("end", text[pos:m.start()], tags)
            tok = m.group(0)
            if tok.startswith("***"):
                t.insert("end", tok[3:-3], tags + ("bolditalic",))
            elif tok.startswith("**"):
                t.insert("end", tok[2:-2], tags + ("bold",))
            elif tok.startswith("`"):
                t.insert("end", tok[1:-1], tags + ("code",))
            elif tok.startswith("["):
                label, url = re.match(r"\[([^\]]+)\]\(([^)]+)\)", tok).groups()
                tag = f"link{len(t.tag_names())}"
                t.tag_configure(tag, foreground=App.ACCENT_SOFT, underline=True)
                t.tag_bind(tag, "<Button-1>", lambda _e, u=url: webbrowser.open(u))
                t.tag_bind(tag, "<Enter>", lambda _e: t.configure(cursor="hand2"))
                t.tag_bind(tag, "<Leave>", lambda _e: t.configure(cursor="arrow"))
                t.insert("end", label, tags + (tag,))
            else:
                t.insert("end", tok[1:-1], tags + ("italic",))
            pos = m.end()
        if pos < len(text):
            t.insert("end", text[pos:], tags)

    def render(self, md):
        t = self.text
        in_code = False
        for raw in md.replace("\r\n", "\n").split("\n"):
            line = raw.rstrip()
            if line.strip().startswith("```"):
                in_code = not in_code
                continue
            if in_code:
                t.insert("end", (line or " ") + "\n", "codeblock")
                continue
            stripped = line.strip()
            if not stripped:
                t.insert("end", "\n", "dim")
                continue
            m = re.fullmatch(r'!\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+"[^"]*")?\s*\)', stripped)
            if m:
                self.has_images = True
                photo = self.load_image(m.group(2))
                if photo is None:
                    t.insert("end", f"[picture not found: {m.group(2)}]\n", "dim")
                else:
                    self.photos.append(photo)
                    t.image_create("end", image=photo, padx=0, pady=6)
                    t.insert("end", "\n")
                continue
            m = re.match(r"(#{1,3})\s+(.*)", stripped)
            if m:
                level = len(m.group(1))
                if level == 2 and t.index("end-1c") not in ("1.0", self.div_end):
                    self.divider("h2")      # ridge marks where a new ## section starts
                self.inline(m.group(2), f"h{level}")
                t.insert("end", "\n")
                if level == 1:
                    self.divider("h1")      # bar under the # title
                continue
            if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
                t.insert("end", "\u2500" * 48 + "\n", "rule")
                continue
            m = re.match(r"[-*+]\s+(.*)", stripped)
            if m:
                indent = (len(line) - len(line.lstrip())) // 2
                t.insert("end", "\u2022 ", "bullet")
                self.inline(m.group(1), "bullet")
                t.insert("end", "\n")
                continue
            m = re.match(r"(\d+)[.)]\s+(.*)", stripped)
            if m:
                t.insert("end", f"{m.group(1)}. ", "bullet")
                self.inline(m.group(2), "bullet")
                t.insert("end", "\n")
                continue
            if stripped.startswith(">"):
                self.inline(stripped.lstrip("> ").strip(), "quote")
                t.insert("end", "\n")
                continue
            self.inline(stripped, )
            t.insert("end", "\n")


ASSET_LIST = (
    # (label, file name relative to the image folder) - normal quality pictures only
    ("Retry button text", TEMPLATE_FILE),
    ("Retry button (whole)", ALT_RETRY_FILE),
    ("Mission start (ability 2 icon)", START_TEMPLATE_FILE),
    ("Attack Titan Raid Fritz: Acoustic Shells (Skill 2)", ATTACK_START_FILE),
    ("Attack Titan Raid Blood: Flash Bang (Skill 2)", ATTACK_BLOOD_START_FILE),
    ("Attack Blood: Meteoric Rain ready (Skill 4)", "attack_blood_meteoric_rain.png"),
    ("Shiki ability 4 icon", SHIKI_ABILITY4_FILE),
    ("Grabbed text", GRAB_FILE),
    ("Female Raid / Attack Titan Fritz: skip button", RAID_SKIP_FILE),
    ("Female Raid: raid start", RAID_START_FILE),
    ("Female Raid: finish button", RAID_FINISH_FILE),
    ("Female Raid / Attack Titan: heatwave", RAID_HEATWAVE_FILE),
    ("Blood Awakening: Seismic Shock (Skill 5)", "seismic_shock.png"),
    ("Attack Titan Raid Fritz: CHESTS", ATTACK_FINISH_FILE),
    ("Result: Completed", RESULT_FILES["completed"]),
    ("Result: Failed", RESULT_FILES["failed"]),
    ("Raid Result: RAID COMPLETED", RAID_RESULT_FILES["completed"]),
    ("Raid Result: RETREAT COMPLETED", RAID_RESULT_FILES["failed"]),
    ("Raid Result: RETREAT FAILED", RAID_RESULT_FILES["retreat_failed"]),
    ("Loot: Scroll", LOOT_FILES["scroll"]),
    ("Loot: Scroll (alt)", EXTRA_LOOT_FILES["scroll"][0]),
    ("Loot: Body fragment", LOOT_FILES["body"]),
    ("Loot: Defence fragment", LOOT_FILES["defence"]),
    ("Loot: Offence fragment", LOOT_FILES["offence"]),
    ("Loot: Support fragment", LOOT_FILES["support"]),
    ("Loot: Vessel (Female Raid)", LOOT_FILES["vessel"]),
    ("Loot: Scarlet Blossom (alt)", EXTRA_LOOT_FILES["vessel"][0]),
    *(("Loot: " + FEMALE_LOOT_NAMES[k], LOOT_FILES[k]) for k in FEMALE_LOOT_KINDS),
    ("Loot: Primordial Devil (Attack Titan Raids)", LOOT_FILES["attack_vessel"]),
    ("Loot: Attack Serum", LOOT_FILES["attack_serum"]),
    ("Loot: Armor serum", LOOT_FILES["armor_serum"]),
    ("Loot: Female serum", LOOT_FILES["female_serum"]),
    ("Loot: Beast serum", LOOT_FILES["beast_serum"]),
    ("Loot: Colossal serum", LOOT_FILES["colossal_serum"]),
)


def clipboard_image():
    """The screenshot currently on the clipboard (Win+Shift+S, Print Screen, a copied picture) as
    a BGR array, or None. Windows only, no extra package needed."""
    if sys.platform != "win32":
        return None
    import ctypes.wintypes as wt
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.OpenClipboard.argtypes = [wt.HWND]
    u32.GetClipboardData.argtypes = [wt.UINT]
    u32.GetClipboardData.restype = wt.HANDLE
    k32.GlobalLock.argtypes = [wt.HANDLE]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wt.HANDLE]
    k32.GlobalSize.argtypes = [wt.HANDLE]
    k32.GlobalSize.restype = ctypes.c_size_t
    CF_DIB = 8
    opened = False
    for _ in range(10):                       # the clipboard may be busy for a moment
        if u32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        return None
    data = None
    try:
        handle = u32.GetClipboardData(CF_DIB)
        if handle:
            ptr = k32.GlobalLock(handle)
            if ptr:
                try:
                    data = ctypes.string_at(ptr, k32.GlobalSize(handle))
                finally:
                    k32.GlobalUnlock(handle)
    finally:
        u32.CloseClipboard()
    if not data or len(data) < 40:
        return None
    try:
        import struct
        hdr, = struct.unpack_from("<I", data, 0)
        bpp, = struct.unpack_from("<H", data, 14)
        comp, = struct.unpack_from("<I", data, 16)
        used, = struct.unpack_from("<I", data, 32)
        masks = 12 if (hdr == 40 and comp == 3) else 16 if (hdr == 40 and comp == 6) else 0
        palette = used * 4 if used else ((1 << bpp) * 4 if bpp <= 8 else 0)
        offset = 14 + hdr + masks + palette
        bmp = b"BM" + struct.pack("<IHHI", 14 + len(data), 0, 0, offset) + data
        return cv2.imdecode(np.frombuffer(bmp, dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        return None


def save_override_image(img, filename):
    """Write a picture (BGR array) into asset_override under the macro's file name, as a PNG."""
    dest = os.path.join(ensure_override_dir(), filename)
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return False
        buf.tofile(dest)
    except Exception:  # noqa: BLE001
        return False
    return True


def import_override_picture(src_path, filename):
    """Copy a picture the user picked into asset_override under the macro's file name (always a
    PNG, so jpg / bmp screenshots work too). Returns True when it worked."""
    img = _read_image(src_path)
    return img is not None and save_override_image(img, filename)


def remove_override_picture(filename):
    path = override_path(filename)
    if not path:
        return True
    try:
        os.remove(path)
        return True
    except OSError:
        return False


# ------------- asset test (Asset override window > Test) -------------
def asset_test_entries():
    """[(file name, {look: picture}, threshold, mask function, size kind)] for every picture in
    ASSET_LIST, loaded the way the macro loads it (your own pictures from asset_override win).
    A picture that can't be loaded gets an empty dict."""
    rules = {TEMPLATE_FILE: (THRESHOLD, None, "retry"),
             ALT_RETRY_FILE: (ALT_RETRY_THRESHOLD, None, "retry"),
             START_TEMPLATE_FILE: (START_THRESHOLD, None, None),
             SHIKI_ABILITY4_FILE: (SHIKI_ABILITY4_THRESHOLD, None, None),
             GRAB_FILE: (GRAB_THRESHOLD, red_mask, None),
             RAID_SKIP_FILE: (RAID_SKIP_THRESHOLD, None, None),
             RAID_START_FILE: (RAID_START_THRESHOLD, None, None),
             RAID_FINISH_FILE: (RAID_FINISH_THRESHOLD, None, None),
             RAID_HEATWAVE_FILE: (RAID_HEATWAVE_THRESHOLD, None, None)}
    for f in RESULT_FILES.values():
        rules[f] = (RESULT_THRESHOLD, gold_mask, None)
    for f in RAID_RESULT_FILES.values():
        rules[f] = (RAID_RESULT_THRESHOLD, gold_mask, None)
    for f in LOOT_FILES.values():
        rules[f] = (LOOT_THRESHOLD, None, "loot")
    rules[EXTRA_LOOT_FILES["vessel"][0]] = (LOOT_THRESHOLD, None, "loot")
    entries = []
    for _label, filename in ASSET_LIST:
        thr, mask, kind = rules.get(filename, (0.8, None, None))
        try:
            if mask:                                   # text pictures: matched as a colour mask
                tpls = {"normal": mask(load_template(filename))}
            else:
                tpls = load_quality_templates(filename)
        except FileNotFoundError:
            tpls = {}
        if filename == ALT_RETRY_FILE and tpls:        # the RETRY word alone, like load_alt_retry
            x0, x1 = ALT_RETRY_WORD_COLS
            for quality in list(tpls):
                name = filename if quality == "normal" else os.path.join(LOW_FOLDER, filename)
                if not override_path(name) and 0 <= x0 < x1 <= tpls[quality].shape[1]:
                    tpls[quality + " word"] = tpls[quality][:, x0:x1]
        entries.append((filename, tpls, thr, mask, kind))
    for name, _users in macro_picture_list():          # the pictures of custom macros (Macros tab)
        try:
            tpls = {"normal": load_template(name)}
        except FileNotFoundError:
            tpls = {}
        entries.append((name, tpls, CUSTOM_IMG_THRESHOLD, None, None))
    return entries


def asset_test_scan(screen, entries, scale):
    """Look for every picture on one screenshot (already scaled to 1080p size).
    Returns {file name: True (seen) / False (not seen) / None (no picture)}."""
    relax_by = SCALE_THRESHOLD_RELAX if abs(scale - 1.0) > 0.01 else 0.0
    fix = bool(settings.get("fix_loot"))
    sources, smalls, out = {}, {}, {}
    for filename, tpls, thr, mask, kind in entries:
        if not tpls:
            out[filename] = None
            continue
        thr -= relax_by
        sizes = None
        if kind == "retry" and relax_by:
            sizes = RETRY_SCALES
        elif kind == "loot" and fix:
            sizes = LOOT_FIX_SCALES
            thr -= LOOT_FIX_RELAX
        if mask not in sources:
            sources[mask] = mask(screen) if mask else screen
        src = sources[mask]
        seen = False
        for tpl in tpls.values():
            if sizes:
                if mask not in smalls:
                    smalls[mask] = cv2.resize(src, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
                m, _size = _any_size_match(src, smalls[mask], tpl, sizes)
                score = m[2] if m else -1.0
            else:
                th, tw = tpl.shape[:2]
                if th > src.shape[0] or tw > src.shape[1]:
                    continue
                score = cv2.minMaxLoc(cv2.matchTemplate(src, tpl, cv2.TM_CCOEFF_NORMED))[1]
            if score >= thr:
                seen = True
                break
        out[filename] = seen
    return out


class AssetOverrideWindow(SettingsSubpage):
    """Every picture the macro looks for, with a thumbnail and a Change button. A picture chosen
    here is saved into asset_override with the right name, so the macro uses it instead of the
    built-in one (see load_template)."""
    THUMB_W, THUMB_H = 120, 44

    def __init__(self, settings_win):
        super().__init__(settings_win)
        self.sw = settings_win
        self.thumbs = []                  # keep the PhotoImages alive
        self.testing = False              # the Test button: look for the pictures on screen, live
        self.test_seen = {}               # file name -> True / False / None, written by the test thread
        self.test_rect = None             # where this window is (it is blacked out of the screenshot)
        self.test_dirty = False           # a picture changed: the test thread loads them again
        self.test_stop = None
        self.test_job = None
        self.indicators = {}              # file name -> the little "Seen / Not seen" label
        self.title(f"{APP_NAME} - fix image detection")
        self.configure(bg=App.BG)

        # bottom bar first, so it always stays visible
        bottom = tk.Frame(self, bg=App.BG)
        bottom.pack(side="bottom", fill="x", padx=18, pady=(8, 14))
        self.sw.flat_button(bottom, "Open folder", open_override_folder).pack(side="left")
        self.test_btn = self.sw.flat_button(bottom, "Test", self.toggle_test)
        self.test_btn.pack(side="left", padx=(8, 0))
        self.note = tk.Label(bottom, text="", font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                             anchor="w", justify="left", wraplength=250)
        self.note.pack(side="left", padx=(12, 0), fill="x", expand=True)

        tk.Label(self, text="Pictures the macro looks for", font=(App.FONT, 11, "bold"),
                 fg=App.TEXT, bg=App.BG, anchor="w").pack(side="top", fill="x", padx=18, pady=(14, 0))
        tk.Label(self, text="Change = pick a file.  Paste = use the screenshot on your clipboard.",
                 font=(App.FONT, 9), fg=App.SUB, bg=App.BG,
                 anchor="w").pack(side="top", fill="x", padx=18, pady=(0, 8))

        # tabs: UI (everything but the loot) | Loot (the loot pictures) | Macros (pictures of custom macros)
        self.tab = "UI"
        tabs = tk.Frame(self, bg=App.BG)
        tabs.pack(side="top", fill="x", padx=18, pady=(0, 8))
        self.tab_btns = {}
        for name in ("UI", "Loot", "Macros"):
            lb = tk.Label(tabs, text=name, font=(App.FONT, 10, "bold"), padx=18, pady=5,
                          cursor="hand2")
            lb.pack(side="left", padx=(0, 6))
            lb.bind("<Button-1>", lambda _e, n=name: self.set_tab(n))
            self.tab_btns[name] = lb
        self._style_tabs()

        wrap = tk.Frame(self, bg=App.BG)
        wrap.pack(side="top", fill="both", expand=True, padx=(18, 8))
        self.canvas = tk.Canvas(wrap, bg=App.BG, highlightthickness=0, bd=0)
        self.scroll = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=App.BG)
        self.inner_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>",
                        lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self.inner_id, width=e.width))

        self.refresh()
        self.update_idletasks()
        x, y = settings_win.winfo_rootx() + 30, settings_win.winfo_rooty() + 30
        self._close_action = self.destroy
        self.deiconify()
        self.lift()
        self.focus_force()

    def _wheel(self, e):
        self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def _style_tabs(self):
        for name, lb in self.tab_btns.items():
            on = name == self.tab
            lb.configure(bg=App.ACCENT_BG if on else App.CARD,
                         fg="#ffffff" if on else App.SUB)

    def set_tab(self, name, force=False):
        if name == self.tab and not force:
            return
        self.tab = name
        self._style_tabs()
        self.refresh()
        self.canvas.yview_moveto(0)

    def _thumb(self, filename):
        """(PhotoImage or None, is_custom). Shows the user's picture if there is one."""
        mine = override_path(filename)
        path = mine
        if not path:
            built_in = asset_path(filename)
            path = built_in if os.path.isfile(built_in) else None
        img = _read_image(path) if path else None
        if img is None:
            return None, bool(mine)
        h, w = img.shape[:2]
        k = min(self.THUMB_W / w, self.THUMB_H / h, 3.0)
        img = cv2.resize(img, (max(1, int(w * k)), max(1, int(h * k))),
                         interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return None, bool(mine)
        return tk.PhotoImage(data=base64.b64encode(buf.tobytes())), bool(mine)

    def refresh(self):
        top = self.canvas.yview()[0]
        for child in self.inner.winfo_children():
            child.destroy()
        self.thumbs = []
        self.indicators = {}
        self.test_dirty = True            # (a picture may have changed: the test loads them again)
        if self.tab == "Macros":
            self._macro_head()
            pics = macro_picture_list()
            for name, users in pics:
                self._row(name, name, users=users)
            if not pics:
                tk.Label(self.inner, text="No macro pictures yet. Use 'find' / 'imgclick' in a custom "
                                          "macro, or press Add picture.", font=(App.FONT, 9),
                         fg=App.SUB, bg=App.BG, anchor="w", justify="left",
                         wraplength=440).pack(fill="x", pady=(8, 0))
        else:
            for label, filename in ASSET_LIST:
                if label.startswith("Loot:") == (self.tab == "Loot"):
                    self._row(label, filename)
        self.update_idletasks()
        self.canvas.yview_moveto(top)

    def _macro_head(self):
        """Top of the Macros tab: what it is for + the buttons that add a new picture."""
        head = tk.Frame(self.inner, bg=App.BG)
        head.pack(fill="x", pady=(0, 4))
        tk.Label(head, text="Pictures your custom macros look for (find / imgclick). They live in "
                            "asset_override: send them along with the .tbmacro file, and whoever "
                            "runs the macro sees them here.",
                 font=(App.FONT, 9), fg=App.SUB, bg=App.BG, anchor="w", justify="left",
                 wraplength=440).pack(fill="x", pady=(0, 6))
        btns = tk.Frame(head, bg=App.BG)
        btns.pack(fill="x")
        self.sw.flat_button(btns, "Add picture", self.add_image).pack(side="left")
        self.sw.flat_button(btns, "Paste as new", self.paste_new_image).pack(side="left", padx=(6, 0))

    def _row(self, label, filename, users=None):
        """users = None for the macro's own pictures; a list (maybe empty) of macro names for a row
        of the Macros tab."""
        photo, custom = self._thumb(filename)
        in_macro_tab = users is not None
        has_builtin = os.path.isfile(asset_path(filename))
        row = tk.Frame(self.inner, bg=App.CARD, highlightbackground=App.BORDER,
                       highlightthickness=App.CARD_BW)
        row.pack(fill="x", pady=3)
        box = tk.Frame(row, bg=App.LOGBG, width=self.THUMB_W + 8, height=self.THUMB_H + 8)
        box.pack(side="left", padx=8, pady=8)
        box.pack_propagate(False)
        if photo is not None:
            self.thumbs.append(photo)
            tk.Label(box, image=photo, bg=App.LOGBG, bd=0).pack(expand=True)
        else:
            tk.Label(box, text="no picture", font=(App.FONT, 8), fg=App.SUB,
                     bg=App.LOGBG).pack(expand=True)
        info = tk.Frame(row, bg=App.CARD)
        info.pack(side="left", fill="x", expand=True, padx=(0, 6))
        title = tk.Frame(info, bg=App.CARD)
        title.pack(fill="x")
        tk.Label(title, text=label, font=(App.FONT, 10), fg=App.TEXT, bg=App.CARD,
                 anchor="w").pack(side="left")
        if self.testing:                  # the live "Seen / Not seen" light, only while Test is on
            ind = tk.Label(title, text="", font=(App.FONT, 8, "bold"), bg=App.CARD, anchor="w")
            ind.pack(side="left", padx=(10, 0))
            self.indicators[filename] = ind
            self._paint(filename, ind)
        if in_macro_tab:
            state_txt = ("Your picture" if custom else "Built-in" if has_builtin
                         else "Missing - add your picture")
            if users:
                state_txt += "  -  used by: " + ", ".join(users)
            bad = not custom and not has_builtin
            tk.Label(info, text=state_txt, font=(App.FONT, 8), wraplength=230, justify="left",
                     fg="#f87171" if bad else App.ACCENT if custom else App.SUB,
                     bg=App.CARD, anchor="w").pack(fill="x")
        else:
            tk.Label(info, text="Your picture" if custom else "Built-in", font=(App.FONT, 8),
                     fg=App.ACCENT if custom else App.SUB, bg=App.CARD, anchor="w").pack(fill="x")
        btns = tk.Frame(row, bg=App.CARD)
        btns.pack(side="right", padx=10)
        top_btns = tk.Frame(btns, bg=App.CARD)
        top_btns.pack()
        self.sw.flat_button(top_btns, "Change",
                            lambda f=filename, l=label: self.change(f, l)).pack(side="left")
        self.sw.flat_button(top_btns, "Paste",
                            lambda f=filename, l=label: self.paste(f, l)).pack(side="left",
                                                                               padx=(4, 0))
        if custom:
            reset = tk.Label(btns, text="Reset" if (has_builtin or not in_macro_tab) else "Remove",
                             font=(App.FONT, 8), fg=App.SUB, bg=App.CARD, cursor="hand2")
            reset.pack(pady=(4, 0))
            reset.bind("<Button-1>", lambda _e, f=filename, l=label: self.reset(f, l))
            reset.bind("<Enter>", lambda _e, w=reset: w.configure(fg=App.TEXT))
            reset.bind("<Leave>", lambda _e, w=reset: w.configure(fg=App.SUB))
        for w in (row, info, box):
            w.bind("<MouseWheel>", self._wheel)

    # ----- Test: is the picture on the screen right now? -----
    def _paint(self, filename, lbl):
        v = self.test_seen.get(filename, "wait")
        if v == "wait":
            lbl.configure(text="\u2026 checking", fg=App.SUB)
        elif v is None:
            lbl.configure(text="no picture", fg=App.SUB)
        elif v:
            lbl.configure(text="\u25cf Seen", fg="#34d399")
        else:
            lbl.configure(text="\u25cb Not seen", fg=App.SUB)

    def toggle_test(self):
        self.stop_test() if self.testing else self.start_test()

    def start_test(self):
        global _scale
        _scale = _screen_scale()          # your own pictures are scaled with it when they are loaded
        self.testing = True
        self.test_seen = {}
        self.test_dirty = True
        self.test_rect = (self.winfo_rootx(), self.winfo_rooty(), self.winfo_width(), self.winfo_height())
        self.test_stop = threading.Event()
        threading.Thread(target=self._test_worker, args=(self.test_stop,), daemon=True).start()
        self.test_btn.configure(text="Stop test", fg="#34d399")
        self.note.configure(text="Test is on: open the game and the lights show what the macro "
                                 "sees. Seen pictures are also printed in the log.", fg=App.SUB)
        log("Asset test: ON - looking for the pictures on your screen")
        self.refresh()                    # adds the indicators
        self.test_job = self.after(250, self._poll_test)

    def stop_test(self):
        if self.test_stop:
            self.test_stop.set()
            self.test_stop = None
        if self.test_job:
            try:
                self.after_cancel(self.test_job)
            except tk.TclError:
                pass
            self.test_job = None
        if not self.testing:
            return
        self.testing = False
        try:
            self.test_btn.configure(text="Test", fg=App.ACCENT_TEXT)
            self.note.configure(text="Test stopped.", fg=App.SUB)
            self.refresh()                # removes the indicators
        except tk.TclError:
            pass                          # the window is closing
        log("Asset test: OFF")

    def _poll_test(self):
        self.test_job = None
        if not self.testing:
            return
        try:
            self.test_rect = (self.winfo_rootx(), self.winfo_rooty(),
                              self.winfo_width(), self.winfo_height())
            for filename, lbl in list(self.indicators.items()):
                self._paint(filename, lbl)
        except tk.TclError:
            return
        self.test_job = self.after(250, self._poll_test)

    def _test_worker(self, stop):
        """Own thread + own screen grabber, so it never gets in the way of the macro. Looks at the
        screen about 3 times a second and logs \"<file> is seen\" when a picture shows up."""
        try:
            sct = mss.mss()
        except Exception as e:  # noqa: BLE001
            log(f"Asset test: could not read the screen ({e})")
            return
        try:
            mon = pick_monitor(sct.monitors)
            scale = FORCE_SCALE if FORCE_SCALE else mon["height"] / BASE_HEIGHT
            entries, was_seen = None, set()
            while not stop.is_set():
                if entries is None or self.test_dirty:
                    self.test_dirty = False
                    entries = asset_test_entries()
                img = cv2.cvtColor(np.array(sct.grab(mon)), cv2.COLOR_BGRA2BGR)
                if IS_MAC and img.shape[1] != mon["width"]:
                    img = cv2.resize(img, (mon["width"], mon["height"]), interpolation=cv2.INTER_AREA)
                rect = self.test_rect
                if rect:                  # black out this window: its thumbnails would match themselves
                    x0, y0 = max(0, rect[0] - mon["left"]), max(0, rect[1] - mon["top"])
                    x1, y1 = x0 + rect[2] + 8, y0 + rect[3] + 8
                    img[y0:y1, x0:x1] = 0
                if abs(scale - 1.0) > 0.01:
                    interp = cv2.INTER_AREA if scale > 1 else cv2.INTER_CUBIC
                    img = cv2.resize(img, None, fx=1 / scale, fy=1 / scale, interpolation=interp)
                result = asset_test_scan(img, entries, scale)
                for filename, v in result.items():
                    if v and filename not in was_seen:
                        log(f"{filename} is seen")
                was_seen = {f for f, v in result.items() if v}
                self.test_seen = result
                stop.wait(0.3)
        except Exception as e:  # noqa: BLE001
            log(f"Asset test stopped: {e}")
        finally:
            try:
                sct.close()
            except Exception:  # noqa: BLE001
                pass

    def destroy(self):
        if self.test_stop:
            self.test_stop.set()
            self.test_stop = None
        if self.test_job:
            try:
                self.after_cancel(self.test_job)
            except tk.TclError:
                pass
            self.test_job = None
        super().destroy()

    def change(self, filename, label):
        # the dialog is owned by this (always-on-top) window, so it opens above every macro window
        path = filedialog.askopenfilename(
            parent=self, title=f"Pick your picture for: {label}",
            filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")])
        self.lift()
        if not path:
            return
        if import_override_picture(path, filename):
            self.note.configure(text=f"{label}: your picture is saved.", fg="#34d399")
            self.refresh()
        else:
            self.note.configure(text="Could not read that picture.", fg="#f87171")

    def paste(self, filename, label):
        """Use the screenshot on the clipboard (Win+Shift+S, then Paste)."""
        img = clipboard_image()
        if img is None:
            self.note.configure(text="No screenshot on the clipboard. Take one first "
                                     "(Win+Shift+S), then press Paste.", fg="#f87171")
        elif save_override_image(img, filename):
            self.note.configure(text=f"{label}: pasted from the clipboard.", fg="#34d399")
            self.refresh()
        else:
            self.note.configure(text="Could not save the picture.", fg="#f87171")

    def _ask_image_name(self, default):
        """Ask what a new macro picture is called (the name a script uses: find NAME). None = cancelled."""
        raw = simpledialog.askstring("thebums", "Name of this picture (your macro uses it like: "
                                             "find NAME).", initialvalue=default, parent=self)
        self.lift()
        if not raw:
            return None
        name = safe_image_name(raw)
        if not name:
            self.note.configure(text="That is not a usable name.", fg="#f87171")
            return None
        if name in {f for _l, f in ASSET_LIST}:
            self.note.configure(text=f"{name} is one of the macro's own pictures - pick another name.",
                                fg="#f87171")
            return None
        if override_path(name) and not messagebox.askyesno(
                "thebums", f"{name} already exists. Replace it?", parent=self):
            self.lift()
            return None
        self.lift()
        return name

    def add_image(self):
        """Macros tab > Add picture: pick a file, name it, it is saved into asset_override."""
        path = filedialog.askopenfilename(
            parent=self, title="Pick a picture for your macro",
            filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp"), ("All files", "*.*")])
        self.lift()
        if not path:
            return
        name = self._ask_image_name(safe_image_name(os.path.basename(path)) or "picture.png")
        if not name:
            return
        if import_override_picture(path, name):
            self.note.configure(text=f"{name} added - use it as: find {name}", fg="#34d399")
            self.refresh()
        else:
            self.note.configure(text="Could not read that picture.", fg="#f87171")

    def paste_new_image(self):
        """Macros tab > Paste as new: the screenshot on the clipboard becomes a new macro picture."""
        img = clipboard_image()
        if img is None:
            self.note.configure(text="No screenshot on the clipboard. Take one first "
                                     "(Win+Shift+S), then press Paste as new.", fg="#f87171")
            return
        name = self._ask_image_name("picture.png")
        if not name:
            return
        if save_override_image(img, name):
            self.note.configure(text=f"{name} added - use it as: find {name}", fg="#34d399")
            self.refresh()
        else:
            self.note.configure(text="Could not save the picture.", fg="#f87171")

    def reset(self, filename, label):
        if remove_override_picture(filename):
            if os.path.isfile(asset_path(filename)) or not self.tab == "Macros":
                self.note.configure(text=f"{label}: back to the built-in picture.", fg="#34d399")
            else:
                self.note.configure(text=f"{label}: picture removed.", fg="#34d399")
            self.refresh()
        else:
            self.note.configure(text="Could not remove your picture.", fg="#f87171")


def apply_theme(name):
    """Make `name` the live theme: sets the colours / radii / font every widget reads.
    (Widgets built afterwards use it; App.rebuild_ui() rebuilds the visible ones.)"""
    if name not in THEMES:
        name = DEFAULT_THEME
    P = build_palette(name)
    settings["theme"] = name
    for key, value in P.items():
        setattr(App, key, value)
    ActionTile.LOOK = {   # (fill, outline, outline_width, label_fg, badge_outline, badge_fg)
        "normal":   (P["FIELD"], P["FIELD_EDGE"], 1, P["TEXT"], P["FIELD_EDGE_HOVER"], P["BADGE_FG"]),
        "hover":    (P["FIELD_HOVER"], P["FIELD_EDGE_HOVER"], 1, "#ffffff", P["BADGE_HOVER"],
                     P["BADGE_FG_HOVER"]),
        "active":   (P["ACCENT_BG"], P["ACCENT_LINE"], 2, "#ffffff", P["ACCENT_BADGE"],
                     P["ACCENT_TEXT"]),
        "disabled": (P["DIS_FILL"], P["DIS_EDGE"], 1, P["DIS_TEXT"], P["DIS_BADGE"], P["DIS_TEXT"]),
    }
    ActionTile.OFF_ICON = P["DIS_ICON"]
    ToggleSwitch.ON, ToggleSwitch.OFF, ToggleSwitch.KNOB = P["ACCENT"], P["SWITCH_OFF"], P["KNOB"]
    KeyButton.NORMAL, KeyButton.HOVER, KeyButton.CAPTURE = (
        P["FIELD"], P["FIELD_HOVER"], P["ACCENT_BG"])
    ModernDropdown.BG, ModernDropdown.HOVER, ModernDropdown.EDGE = (
        P["FIELD"], P["FIELD_HOVER"], P["FIELD_EDGE"])
    ModernDropdown.TEXT, ModernDropdown.SUB, ModernDropdown.ACCENT = (
        P["TEXT"], P["SUB"], P["ACCENT"])
    ModernDropdown.WIP_BG, ModernDropdown.WIP_FG = P["PILLS"]["waiting"][1:]
    return name


def main():
    load_stats()          # stats + settings (saved keybinds, webhook, family)
    # The saved opt-in is independent from the effective recognition engine.
    # Recheck on startup; no unverified or missing model controls gameplay.
    apply_hybrid_preference()
    load_timings()        # config.json: the timings changed in Edit configs
    ensure_override_dir() # Documents\\thebums Macro\\asset_override: users drop their own pictures here
    register_thebums_file_type()   # Windows: the lambda icon on .tbmacro files (no admin needed)
    apply_settings()
    register_hotkeys()
    bot_restart()         # Discord bot mode: start listening for !commands
    root = tk.Tk()
    App(root)
    push_stats(save=False)  # show the saved numbers right away
    root.mainloop()


def report_crash():
    """The exe has no console window, so a fatal error would just close the program without a word:
    write it to crash.log in the data folder and show a message box."""
    import traceback
    path = "(could not be saved)"
    try:
        path = os.path.join(data_dir(), "crash.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())
    except Exception:  # noqa: BLE001
        pass
    if IS_WIN:
        try:
            ctypes.windll.user32.MessageBoxW(
                0, f"{APP_NAME} stopped because of an error.\n\nDetails: {path}", APP_NAME, 0x10)
        except Exception:  # noqa: BLE001
            pass

if __name__ == "__main__":
    if len(sys.argv)==2 and sys.argv[1]=="--runtime-self-test":
        try:
            updater_runtime_health()
        except Exception:
            raise SystemExit(1)
        raise SystemExit(0)
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        report_crash()
        raise