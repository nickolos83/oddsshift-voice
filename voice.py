#!/usr/bin/env python3
"""OddsShift Voice — hold a key, speak, text appears.

Two modes:
  Left Option (⌥)   → dictate and paste
  Left Control (⌃)   → dictate, paste, and send (Enter)

Floating waveform overlay shows recording/transcribing state.
Powered by OpenAI Whisper. macOS only.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
from scipy.io import wavfile
from openai import OpenAI
from pynput import keyboard
from dotenv import load_dotenv

# PyObjC for native macOS overlay
import objc
import AppKit
from AppKit import (
    NSApplication,
    NSWindow,
    NSView,
    NSColor,
    NSFont,
    NSBezierPath,
    NSTimer,
    NSScreen,
    NSAttributedString,
    NSObject,
)
from Foundation import NSMakeRect

NSFontAttributeName = AppKit.NSFontAttributeName
NSForegroundColorAttributeName = AppKit.NSForegroundColorAttributeName
NSWindowStyleMaskBorderless = 0
NSFloatingWindowLevel = 3  # kCGFloatingWindowLevel
NSBackingStoreBuffered = 2

# ── Config ──────────────────────────────────────────────────────────────────
SAMPLE_RATE = 16000
CHANNELS = 1
HISTORY_DIR = Path.home() / ".voicetext"
HISTORY_FILE = HISTORY_DIR / "history.json"

OVERLAY_W = 70
OVERLAY_H = 20
OVERLAY_BOTTOM = 120
OVERLAY_RADIUS = 10
NUM_BARS = 12

# ── Shared state ────────────────────────────────────────────────────────────
class S:
    """Shared mutable state."""
    recording = False
    auto_send = False  # Right Control → paste + Enter
    audio_chunks: list = []
    stream = None
    lock = threading.Lock()
    overlay = None  # Set in main()

state = S()


# ═══════════════════════════════════════════════════════════════════════════
#  Overlay UI (PyObjC)
# ═══════════════════════════════════════════════════════════════════════════

class WaveformView(NSView):
    """Custom view: draws dark pill with waveform bars or status text."""

    def initWithFrame_(self, frame):
        self = objc.super(WaveformView, self).initWithFrame_(frame)
        if self is not None:
            self._bars = [0.0] * NUM_BARS
            self._phase = 0
            self._mode = "idle"       # idle | recording | transcribing | done
            self._done_text = ""
        return self

    # ── public setters ──────────────────────────────────────────────────
    def setMode_(self, mode):
        self._mode = mode
        self.setNeedsDisplay_(True)

    def setDoneText_(self, text):
        self._done_text = text

    def pushLevel_(self, level):
        self._bars = self._bars[1:] + [min(1.0, level)]
        self._phase += 1
        self.setNeedsDisplay_(True)

    @objc.python_method
    def animateTick(self):
        self._phase += 1
        self.setNeedsDisplay_(True)

    # ── drawing ─────────────────────────────────────────────────────────
    def isOpaque(self):
        return False

    def drawRect_(self, rect):
        w = rect.size.width
        h = rect.size.height

        # Dark rounded background
        bg = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            rect, OVERLAY_RADIUS, OVERLAY_RADIUS,
        )
        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.08, 0.08, 0.10, 0.92).set()
        bg.fill()
        NSColor.colorWithCalibratedRed_green_blue_alpha_(1, 1, 1, 0.06).set()
        bg.setLineWidth_(1.0)
        bg.stroke()

        if self._mode == "recording":
            self.renderRecording(w, h)
        elif self._mode == "transcribing":
            self.renderSpinner(w, h)

    @objc.python_method
    def renderRecording(self, w, h):
        # Pulsing red dot
        dot_r = 3
        dot_x = 5
        dot_y = (h - dot_r * 2) / 2
        pulse = 0.6 + 0.4 * abs(((self._phase % 30) - 15) / 15.0)
        dot = NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(dot_x, dot_y, dot_r * 2, dot_r * 2),
        )
        NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.22, 0.22, pulse).set()
        dot.fill()

        # Waveform bars
        area_x = 15.0
        area_w = w - area_x - 5.0
        gap = area_w / NUM_BARS
        bar_w = max(1.5, gap * 0.55)

        for i, lev in enumerate(self._bars):
            bar_h = max(2.0, lev * (h - 6))
            x = area_x + i * gap
            y = (h - bar_h) / 2.0
            bar = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(x, y, bar_w, bar_h), bar_w / 2, bar_w / 2,
            )
            alpha = 0.25 + 0.75 * lev
            NSColor.colorWithCalibratedRed_green_blue_alpha_(1, 1, 1, alpha).set()
            bar.fill()

    @objc.python_method
    def renderSpinner(self, w, h):
        import math
        cx = w / 2.0
        cy = h / 2.0
        r = min(w, h) / 2.0 - 4.0
        num_dots = 8
        for i in range(num_dots):
            angle = 2.0 * math.pi * i / num_dots - (self._phase * 0.15)
            dx = cx + r * math.cos(angle)
            dy = cy + r * math.sin(angle)
            dot_size = 1.5 + 0.5 * ((i + self._phase) % num_dots) / num_dots
            alpha = 0.15 + 0.85 * ((i + self._phase) % num_dots) / num_dots
            dot = NSBezierPath.bezierPathWithOvalInRect_(
                NSMakeRect(dx - dot_size, dy - dot_size, dot_size * 2, dot_size * 2),
            )
            NSColor.colorWithCalibratedRed_green_blue_alpha_(1, 1, 1, alpha).set()
            dot.fill()


class Animator(NSObject):
    """Timer target — drives overlay animation on the main thread."""

    view = objc.ivar()

    def tick_(self, timer):
        v = self.view
        if v is None:
            return
        if state.recording and state.audio_chunks:
            chunk = state.audio_chunks[-1]
            level = float(np.abs(chunk).mean()) / 32768.0 * 8.0
            v.pushLevel_(level)
        else:
            v.animateTick()


class Overlay:
    """Manages the floating overlay window."""

    def __init__(self):
        screen = NSScreen.mainScreen().frame()
        x = (screen.size.width - OVERLAY_W) / 2
        frame = NSMakeRect(x, OVERLAY_BOTTOM, OVERLAY_W, OVERLAY_H)

        self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame, NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False,
        )
        self.win.setLevel_(NSFloatingWindowLevel)
        self.win.setOpaque_(False)
        self.win.setBackgroundColor_(NSColor.clearColor())
        self.win.setIgnoresMouseEvents_(True)
        self.win.setHasShadow_(True)
        # Join all Spaces
        self.win.setCollectionBehavior_(1 << 0)

        self.view = WaveformView.alloc().initWithFrame_(
            NSMakeRect(0, 0, OVERLAY_W, OVERLAY_H),
        )
        self.win.setContentView_(self.view)

        self._animator = Animator.alloc().init()
        self._animator.view = self.view
        self._timer = None

    # ── public API (call from any thread via _run_on_main) ──────────
    def show_recording(self):
        self._run_on_main(self._show_recording)

    def show_transcribing(self):
        self._run_on_main(self._show_transcribing)

    def show_done(self, text):
        self._run_on_main(lambda: self._show_done(text))

    def hide(self):
        self._run_on_main(self._hide)

    # ── internal (main thread only) ─────────────────────────────────
    def _show_recording(self):
        self.view.setMode_("recording")
        self.win.orderFront_(None)
        self._start_timer()

    def _show_transcribing(self):
        self.view.setMode_("transcribing")
        self._start_timer()

    def _show_done(self, text):
        self.view.setDoneText_(text)
        self.view.setMode_("done")
        self.view.setNeedsDisplay_(True)

    def _hide(self):
        self._stop_timer()
        self.view.setMode_("idle")
        self.win.orderOut_(None)

    def _start_timer(self):
        self._stop_timer()
        self._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.05, self._animator, b"tick:", None, True,
        )

    def _stop_timer(self):
        if self._timer:
            self._timer.invalidate()
            self._timer = None

    @staticmethod
    def _run_on_main(fn):
        """Schedule fn on the main thread."""
        # performSelectorOnMainThread needs an NSObject + selector.
        # Simpler: use AppKit.NSApp + a tiny helper.
        _MainHelper.schedule(fn)


class _MainHelper(NSObject):
    """Tiny helper to run arbitrary callables on the main thread."""
    _pending: list = []
    _lock = threading.Lock()

    @objc.python_method
    @classmethod
    def schedule(cls, fn):
        with cls._lock:
            cls._pending.append(fn)
        inst = cls.alloc().init()
        inst.performSelectorOnMainThread_withObject_waitUntilDone_(
            b"run:", None, False,
        )

    def run_(self, _sender):
        with self.__class__._lock:
            if self.__class__._pending:
                fn = self.__class__._pending.pop(0)
        fn()


# ═══════════════════════════════════════════════════════════════════════════
#  Audio + Transcription
# ═══════════════════════════════════════════════════════════════════════════

def paste_cmd_v():
    """Simulate Cmd+V via Quartz CGEvent — works reliably from any thread."""
    from Quartz import (
        CGEventCreateKeyboardEvent,
        CGEventSetFlags,
        CGEventPost,
        kCGHIDEventTap,
        kCGEventFlagMaskCommand,
    )
    # keycode 9 = 'v' on macOS
    event_down = CGEventCreateKeyboardEvent(None, 9, True)
    CGEventSetFlags(event_down, kCGEventFlagMaskCommand)
    event_up = CGEventCreateKeyboardEvent(None, 9, False)
    CGEventSetFlags(event_up, kCGEventFlagMaskCommand)
    CGEventPost(kCGHIDEventTap, event_down)
    CGEventPost(kCGHIDEventTap, event_up)


def press_enter():
    """Simulate Enter key via Quartz CGEvent."""
    from Quartz import (
        CGEventCreateKeyboardEvent,
        CGEventPost,
        kCGHIDEventTap,
    )
    # keycode 36 = Return/Enter on macOS
    event_down = CGEventCreateKeyboardEvent(None, 36, True)
    event_up = CGEventCreateKeyboardEvent(None, 36, False)
    CGEventPost(kCGHIDEventTap, event_down)
    CGEventPost(kCGHIDEventTap, event_up)


def beep(sound: str = "Tink", volume: float = 0.15):
    path = f"/System/Library/Sounds/{sound}.aiff"
    if os.path.exists(path):
        subprocess.Popen(
            ["afplay", "-v", str(volume), path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


def start_recording():
    with state.lock:
        if state.recording:
            return
        state.recording = True
        state.audio_chunks = []

    def callback(indata, frames, time_info, status):
        if status:
            print(f"  ⚠ {status}", file=sys.stderr)
        state.audio_chunks.append(indata.copy())

    def _open_stream():
        state.stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16", callback=callback,
        )
        state.stream.start()

    try:
        _open_stream()
    except Exception:
        # PortAudio sometimes needs reinit after previous stream
        try:
            sd._terminate()
            sd._initialize()
            _open_stream()
        except Exception as e:
            print(f"\n  ❌ Mic error: {e}", file=sys.stderr)
            with state.lock:
                state.recording = False
            return

    beep("Submarine", 0.05)
    if state.overlay:
        state.overlay.show_recording()
    print("  🎤 Recording...", end="", flush=True)


def stop_recording_and_transcribe(client: OpenAI):
    with state.lock:
        if not state.recording:
            return
        state.recording = False

    if state.stream:
        try:
            state.stream.stop()
            state.stream.close()
        except Exception:
            pass
        state.stream = None

    beep("Funk", 0.03)
    print(" done.")

    if not state.audio_chunks:
        print("  ⚠ No audio captured.")
        if state.overlay:
            state.overlay.hide()
        return

    audio_data = np.concatenate(state.audio_chunks, axis=0)
    duration_s = len(audio_data) / SAMPLE_RATE

    if duration_s < 0.3:
        print("  ⚠ Too short, skipping.")
        if state.overlay:
            state.overlay.hide()
        return

    if state.overlay:
        state.overlay.show_transcribing()
    print(f"  ⏳ Transcribing ({duration_s:.1f}s)...", end="", flush=True)

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        tmp_path = f.name
        wavfile.write(f, SAMPLE_RATE, audio_data)

    try:
        with open(tmp_path, "rb") as audio_file:
            response = client.audio.transcriptions.create(
                model="whisper-1",
                file=audio_file,
                response_format="verbose_json",
            )

        text = response.text.strip() if hasattr(response, "text") else str(response).strip()
        language = getattr(response, "language", "unknown")

        if not text:
            print(" empty result.")
            if state.overlay:
                state.overlay.hide()
            return

        print(f" OK")
        print(f"  📝 [{language}] {text}")

        # Copy to clipboard + paste via Quartz CGEvent (most reliable on macOS)
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
        time.sleep(0.15)
        paste_cmd_v()

        # Auto-send: press Enter if triggered via Left Control
        if state.auto_send:
            time.sleep(0.1)
            press_enter()
            state.auto_send = False

        save_history(text, language, duration_s)

        if state.overlay:
            state.overlay.hide()

    except Exception as e:
        print(f" error: {e}")
        if state.overlay:
            state.overlay.hide()
    finally:
        os.unlink(tmp_path)


def save_history(text: str, language: str, duration_s: float):
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.now().isoformat(),
        "duration_s": round(duration_s, 1),
        "text": text,
        "language": language,
    }
    history = []
    if HISTORY_FILE.exists():
        try:
            history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, ValueError):
            history = []
    history.append(entry)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


# ═══════════════════════════════════════════════════════════════════════════
#  Main
# ═══════════════════════════════════════════════════════════════════════════

def main():
    load_dotenv()

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        print("❌ OPENAI_API_KEY not found. Create .env file with your key.")
        sys.exit(1)

    client = OpenAI(api_key=api_key)

    # ── NSApplication setup ─────────────────────────────────────────
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(2)  # NSApplicationActivationPolicyAccessory (no dock icon)

    state.overlay = Overlay()

    print("=" * 50)
    print("  OddsShift Voice")
    print("  Hold. Speak. Sent.")
    print("=" * 50)
    print("  Left Option (⌥)   → dictate + paste")
    print("  Left Control (⌃)  → dictate + paste + send")
    print("  Ctrl+C to quit")
    print("=" * 50)
    print()

    # ── Keyboard listener (background thread) ───────────────────────
    option_pressed = False
    ctrl_l_pressed = False

    def on_press(key):
        nonlocal option_pressed, ctrl_l_pressed
        # Left Option = dictate only
        if key in (keyboard.Key.alt_l, keyboard.Key.alt) and not option_pressed and not ctrl_l_pressed:
            option_pressed = True
            state.auto_send = False
            start_recording()
        # Left Control = dictate + auto-send (Enter)
        elif key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl) and not ctrl_l_pressed and not option_pressed:
            ctrl_l_pressed = True
            state.auto_send = True
            start_recording()

    def on_release(key):
        nonlocal option_pressed, ctrl_l_pressed
        if key in (keyboard.Key.alt_l, keyboard.Key.alt) and option_pressed:
            option_pressed = False
            threading.Thread(
                target=stop_recording_and_transcribe, args=(client,), daemon=True,
            ).start()
        elif key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl) and ctrl_l_pressed:
            ctrl_l_pressed = False
            threading.Thread(
                target=stop_recording_and_transcribe, args=(client,), daemon=True,
            ).start()

    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.daemon = True
    listener.start()

    # ── Handle Ctrl+C gracefully ────────────────────────────────────
    def handle_sigint(*_):
        print("\n👋 Bye!")
        app.stop_(None)
        # Post a dummy event to unblock runloop
        e = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            15, AppKit.NSPoint(0, 0), 0, 0, 0, None, 0, 0, 0,
        )
        app.postEvent_atStart_(e, True)

    signal.signal(signal.SIGINT, handle_sigint)

    # ── Run main loop (blocks) ──────────────────────────────────────
    app.run()


if __name__ == "__main__":
    main()
