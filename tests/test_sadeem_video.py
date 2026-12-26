#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Unit & integration tests for Sadeem Video (فيديو سديم).
Runs both locally (with live libmpv.so.2 probe) and headlessly on Ubuntu CI
under xvfb-run without requiring libmpv.so.2 to be installed.
"""

import ctypes
import locale
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
VIDEO_DIR = os.path.join(REPO_ROOT, "usr/share/sadeem-video")

if VIDEO_DIR in sys.path:
    sys.path.remove(VIDEO_DIR)
sys.path.insert(0, VIDEO_DIR)

for mod_name in ("app", "i18n", "mpris", "mpv_engine", "playlist", "popovers", "thumbnails"):
    sys.modules.pop(mod_name, None)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

Adw.init()

import app as video_app
import i18n as video_i18n
import mpv_engine
import playlist


class _FakeMpvLib:
    """Minimal mock of libmpv.so.2 C functions for CI & unit verification."""

    def __init__(self) -> None:
        self.options = {}
        self.props_str = {"volume": "100", "hwdec-current": "vaapi", "video-codec": "h264"}
        self.props_bool = {"pause": 0, "mute": 0}
        self.props_int = {"aid": 1, "sid": 0, "video-rotate": 0, "width": 1920, "height": 1080}
        self.props_double = {"volume": 100.0, "speed": 1.0, "time-pos": 12.5, "duration": 120.0}
        self.commands = []
        self.async_commands = []
        self.terminated = False
        self.queued_events = []
        self._allocated = []
        self.render_params = []
        self.update_calls = 0
        self.swap_calls = 0
        self.update_return_flags = mpv_engine.MPV_RENDER_UPDATE_FRAME

    def mpv_create(self):
        return 0x123456

    def mpv_initialize(self, _ctx):
        return 0

    def mpv_terminate_destroy(self, _ctx):
        self.terminated = True

    def mpv_set_option_string(self, _ctx, k, v):
        self.options[k.decode("utf-8")] = v.decode("utf-8")
        return 0

    def mpv_set_property_string(self, _ctx, k, v):
        self.props_str[k.decode("utf-8")] = v.decode("utf-8")
        return 0

    def mpv_set_property(self, _ctx, k, fmt, val_ptr):
        key = k.decode("utf-8")
        if fmt == mpv_engine.MPV_FORMAT_FLAG:
            self.props_bool[key] = ctypes.cast(val_ptr, ctypes.POINTER(ctypes.c_int)).contents.value
        elif fmt == mpv_engine.MPV_FORMAT_INT64:
            self.props_int[key] = ctypes.cast(val_ptr, ctypes.POINTER(ctypes.c_int64)).contents.value
        elif fmt == mpv_engine.MPV_FORMAT_DOUBLE:
            self.props_double[key] = ctypes.cast(val_ptr, ctypes.POINTER(ctypes.c_double)).contents.value
        return 0

    def mpv_get_property(self, _ctx, k, fmt, out_ptr):
        key = k.decode("utf-8")
        if fmt == mpv_engine.MPV_FORMAT_FLAG:
            ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_int)).contents.value = self.props_bool.get(key, 0)
            return 0
        if fmt == mpv_engine.MPV_FORMAT_INT64:
            ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_int64)).contents.value = self.props_int.get(key, 0)
            return 0
        if fmt == mpv_engine.MPV_FORMAT_DOUBLE:
            ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_double)).contents.value = self.props_double.get(key, 0.0)
            return 0
        return -1

    def mpv_get_property_string(self, _ctx, k):
        key = k.decode("utf-8")
        val = self.props_str.get(key)
        if val is None:
            return None
        buf = ctypes.create_string_buffer(val.encode("utf-8"))
        self._allocated.append(buf)
        return ctypes.cast(buf, ctypes.c_void_p).value

    def mpv_free(self, _ptr):
        pass

    def mpv_free_node_contents(self, _node):
        pass

    def mpv_error_string(self, rc):
        return f"error {rc}".encode("utf-8")

    def mpv_command(self, _ctx, arr):
        items = []
        i = 0
        while arr[i] is not None:
            items.append(arr[i].decode("utf-8"))
            i += 1
        self.commands.append(items)
        return 0

    def mpv_command_async(self, _ctx, reply_userdata, arr):
        items = []
        i = 0
        while arr[i] is not None:
            items.append(arr[i].decode("utf-8"))
            i += 1
        self.async_commands.append((reply_userdata, items))
        return 0

    def mpv_wait_event(self, _ctx, _timeout):
        if self.queued_events:
            ev = self.queued_events.pop(0)
        else:
            ev = mpv_engine.MpvEvent(mpv_engine.MPV_EVENT_NONE, 0, 0, None)
        return ctypes.pointer(ev)

    def mpv_render_context_update(self, _rctx):
        self.update_calls += 1
        return self.update_return_flags

    def mpv_render_context_render(self, _rctx, params):
        self.render_params.clear()
        i = 0
        while params[i].type != mpv_engine.MPV_RENDER_PARAM_INVALID:
            ptype = int(params[i].type)
            pval = None
            if ptype in (mpv_engine.MPV_RENDER_PARAM_FLIP_Y, mpv_engine.MPV_RENDER_PARAM_BLOCK_FOR_TARGET_TIME):
                pval = ctypes.cast(params[i].data, ctypes.POINTER(ctypes.c_int)).contents.value
            self.render_params.append((ptype, pval))
            i += 1
        return 0

    def mpv_render_context_report_swap(self, _rctx):
        self.swap_calls += 1

    def mpv_render_context_free(self, _rctx):
        pass


class TestSadeemVideo(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="sadeem_video_test_")

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_playlist_natural_sort_and_siblings(self):
        d = self.tmp_dir.name
        names = ["ep10.mp4", "ep2.mp4", "ep1.mp4", "Alpha_12.mkv", "Alpha_3.mkv", "readme.txt", ".hidden.mp4", "sub.srt"]
        for n in names:
            with open(os.path.join(d, n), "wb") as fp:
                fp.write(b"data")

        siblings = playlist.scan_sibling_videos(os.path.join(d, "ep2.mp4"))
        basenames = [os.path.basename(p) for p in siblings]
        self.assertEqual(basenames, ["Alpha_3.mkv", "Alpha_12.mkv", "ep1.mp4", "ep2.mp4", "ep10.mp4"])

        mgr = playlist.PlaylistManager()
        cur = mgr.load_with_siblings(os.path.join(d, "ep2.mp4"))
        self.assertEqual(os.path.basename(cur), "ep2.mp4")
        self.assertEqual(os.path.basename(mgr.next()), "ep10.mp4")
        self.assertIsNone(mgr.next(wrap=False))
        self.assertEqual(os.path.basename(mgr.next(wrap=True)), "Alpha_3.mkv")
        self.assertEqual(os.path.basename(mgr.previous(wrap=True)), "ep10.mp4")

    def test_state_store_persistence_and_resume_thresholds(self):
        state_path = os.path.join(self.tmp_dir.name, "sub", "state.json")
        store = playlist.StateStore(state_path=state_path)
        vid = os.path.join(self.tmp_dir.name, "clip.mp4")

        store.set_position(vid, 2.0, 100.0)
        store.set_position(vid + "_mid", 45.25, 100.0)
        store.set_position(vid + "_end", 97.0, 100.0)
        store.set_setting("volume", 125.0)
        store.set_setting("muted", True)
        store.set_setting("speed", 1.5)
        store.set_setting("loop_mode", "playlist")
        store.save()

        reloaded = playlist.StateStore(state_path=state_path)
        self.assertEqual(reloaded.get_resume_position(vid), 0.0)
        self.assertAlmostEqual(reloaded.get_resume_position(vid + "_mid"), 45.25, places=2)
        self.assertEqual(reloaded.get_resume_position(vid + "_end"), 0.0)
        self.assertEqual(reloaded.get_setting("volume"), 125.0)
        self.assertTrue(reloaded.get_setting("muted"))
        self.assertEqual(reloaded.get_setting("speed"), 1.5)
        self.assertEqual(reloaded.get_setting("loop_mode"), "playlist")

    def test_i18n_eighteen_languages_complete(self):
        expected_langs = (
            "en", "ar", "fr", "es", "de", "tr", "ru", "pt", "it", "zh",
            "hi", "ur", "ms", "id", "fa", "ps", "uz", "tk",
        )
        self.assertEqual(video_i18n.SUPPORTED_LANGUAGES, expected_langs)
        self.assertEqual(set(video_i18n.STRINGS.keys()), set(expected_langs))
        base_keys = set(video_i18n.STRINGS["en"].keys())
        self.assertGreaterEqual(len(base_keys), 50)
        for lang in video_i18n.SUPPORTED_LANGUAGES:
            table = video_i18n.STRINGS[lang]
            self.assertEqual(set(table.keys()), base_keys, f"Key mismatch in {lang}")
            for k, val in table.items():
                self.assertTrue(isinstance(val, str) and len(val.strip()) > 0, f"Empty {lang}.{k}")
            # Verify formatted keys don't raise
            self.assertTrue(table["track_untitled"].format(id=1))
            self.assertTrue(table["osd_volume"].format(v=100))
            self.assertTrue(table["osd_unmuted"].format(v=80))
            self.assertTrue(table["osd_speed"].format(v=1.25))
            self.assertTrue(table["osd_seek_fwd"].format(s=5))
            self.assertTrue(table["osd_seek_back"].format(s=5))
            self.assertTrue(table["osd_screenshot_saved"].format(name="snap.png"))
            self.assertTrue(table["osd_audio_next"].format(name="English"))
            self.assertTrue(table["osd_ab_a"].format(t="00:10"))
            self.assertTrue(table["resume_banner_msg"].format(t="01:20"))
            self.assertTrue(table["osd_resumed_at"].format(t="01:20"))
            self.assertTrue(table["playlist_count"].format(n=3))

        # Locale detection aliases, fallback & RTL checks
        for env_val, expected in (
            ("prs_AF.UTF-8", "fa"),
            ("fa_AF.UTF-8", "fa"),
            ("ps_AF.UTF-8", "ps"),
            ("hi_IN.UTF-8", "hi"),
            ("ur_PK.UTF-8", "ur"),
            ("ms_MY.UTF-8", "ms"),
            ("id_ID.UTF-8", "id"),
            ("uz_UZ.UTF-8", "uz"),
            ("tk_TM.UTF-8", "tk"),
            ("ja_JP.UTF-8", "en"),
        ):
            with mock.patch.dict(os.environ, {"LANG": env_val}, clear=True), \
                 mock.patch("i18n.locale.getlocale", return_value=(None, None)):
                self.assertEqual(video_i18n.detect_lang(), expected, f"Failed for {env_val}")

        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch("i18n.locale.getlocale", return_value=(None, None)):
            self.assertEqual(video_i18n.detect_lang(), "en")

        for rtl_code in ("ar", "ur", "fa", "ps", "he", "prs", "fa_AF"):
            self.assertTrue(video_i18n.is_rtl(rtl_code), f"{rtl_code} must be RTL")
        for ltr_code in ("en", "fr", "hi", "ms", "id", "uz", "tk"):
            self.assertFalse(video_i18n.is_rtl(ltr_code), f"{ltr_code} must be LTR")

    def test_mpv_engine_mock_commands_and_properties(self):
        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        eng.initialize()

        self.assertEqual(fake.options["vo"], "libmpv")
        self.assertEqual(fake.options["hwdec"], "auto-copy")
        self.assertEqual(fake.options["keep-open"], "yes")
        self.assertEqual(fake.options["sub-auto"], "fuzzy")
        self.assertEqual(fake.options["sub-codepage"], "utf-8:cp1256")
        self.assertEqual(fake.options["sub-vsfilter-bidi-compat"], "no")
        self.assertEqual(fake.options["sub-margin-y"], "34")
        self.assertEqual(fake.options["sub-border-size"], "2.5")
        self.assertEqual(fake.options["embeddedfonts"], "yes")

        with open(os.path.join(VIDEO_DIR, "mpv_engine.py"), "r", encoding="utf-8") as fp:
            eng_src = fp.read()
        self.assertNotIn("utf8:cp1256", eng_src)
        self.assertEqual(fake.options["volume-max"], "200")
        self.assertEqual(fake.options["osd-level"], "0")

        eng.load_file("/tmp/demo.mp4", start_seconds=25.0)
        self.assertIn((0, ["loadfile", "/tmp/demo.mp4", "replace", "-1", "start=25.000"]), fake.async_commands)

        eng.add_subtitle("/tmp/arabic.srt")
        self.assertIn((0, ["sub-add", "/tmp/arabic.srt", "select"]), fake.async_commands)

        self.assertFalse(eng.get_sub_bidi_compat())
        eng.set_sub_bidi_compat(True)
        self.assertEqual(fake.props_str["sub-vsfilter-bidi-compat"], "yes")
        self.assertTrue(eng.get_sub_bidi_compat())
        eng.set_sub_bidi_compat(False)
        self.assertEqual(fake.props_str["sub-vsfilter-bidi-compat"], "no")
        self.assertFalse(eng.get_sub_bidi_compat())
        eng.seek(10.0)
        self.assertIn((0, ["seek", "10.000", "relative"]), fake.async_commands)

        eng.set_volume(250.0)
        self.assertEqual(fake.props_double["volume"], 200.0)
        eng.set_volume(175.0)
        self.assertEqual(fake.props_double["volume"], 175.0)
        eng.set_volume(-10.0)
        self.assertEqual(fake.props_double["volume"], 0.0)

        # Named audio filters (@night + @eq) + audio-delay
        eng.set_night_mode(True)
        self.assertIn((0, ["af", "add", "@night:lavfi=[dynaudnorm=f=150:g=15:p=0.9]"]), fake.async_commands)
        eng.set_audio_eq_preset("cinema")
        self.assertIn((0, ["af", "add", f"@eq:lavfi=[{mpv_engine.MpvEngine.AUDIO_EQ_PRESETS['cinema']}]"]), fake.async_commands)
        eng.set_night_mode(False)
        self.assertIn((0, ["af", "remove", "@night"]), fake.async_commands)
        eng.set_audio_eq_preset("normal")
        self.assertIn((0, ["af", "remove", "@eq"]), fake.async_commands)
        eng.set_audio_delay(0.4)
        self.assertEqual(fake.props_double["audio-delay"], 0.4)

        # Secondary subtitle & appearance options
        eng.set_secondary_subtitle_track(2)
        self.assertEqual(fake.props_int["secondary-sid"], 2)
        eng.set_secondary_subtitle_track(None)
        self.assertEqual(fake.props_str["secondary-sid"], "no")
        eng.set_sub_pos(85)
        self.assertEqual(fake.props_int["sub-pos"], 85)
        eng.set_sub_color("#FACC15")
        self.assertEqual(fake.props_str["sub-color"], "#FACC15")
        eng.set_sub_back_box(True)
        self.assertEqual(fake.props_str["sub-border-style"], "opaque-box")
        self.assertEqual(fake.props_str["sub-back-color"], "#80000000")
        eng.set_sub_back_box(False)
        self.assertEqual(fake.props_str["sub-border-style"], "outline-and-shadow")
        eng.set_sub_font("Noto Sans Arabic")
        self.assertEqual(fake.props_str["sub-font"], "Noto Sans Arabic")

        # Frame stepping, zoom, panscan, chapters
        eng.frame_step()
        eng.frame_back_step()
        self.assertIn(["frame-step"], fake.commands)
        self.assertIn(["frame-back-step"], fake.commands)
        eng.set_video_zoom(0.25)
        self.assertEqual(fake.props_double["video-zoom"], 0.25)
        eng.set_panscan(1.0)
        self.assertEqual(fake.props_double["panscan"], 1.0)
        eng.jump_to_chapter(2)
        self.assertEqual(fake.props_int["chapter"], 2)

        eng.set_speed(2.0)
        self.assertEqual(fake.props_double["speed"], 2.0)
        eng.set_aspect_ratio("fill")
        self.assertEqual(fake.props_double["panscan"], 1.0)
        eng.set_rotation(90)
        self.assertEqual(fake.props_int["video-rotate"], 90)
        eng.set_equalizer(brightness=10.0, contrast=-5.0, saturation=15.0, gamma=3.0)
        self.assertEqual(fake.props_double["brightness"], 10.0)
        self.assertEqual(fake.props_double["contrast"], -5.0)
        eng.reset_equalizer()
        self.assertEqual(fake.props_double["brightness"], 0.0)

        shot = os.path.join(self.tmp_dir.name, "shots", "snap.png")
        eng.take_screenshot(shot)
        self.assertIn(["screenshot-to-file", shot, "subtitles"], fake.commands)

        fake.queued_events = [
            mpv_engine.MpvEvent(mpv_engine.MPV_EVENT_START_FILE, 0, 0, None),
            mpv_engine.MpvEvent(mpv_engine.MPV_EVENT_FILE_LOADED, 0, 0, None),
        ]
        events = eng.drain_events()
        self.assertEqual([e["event_id"] for e in events], [6, 8])

        eng.destroy()
        self.assertTrue(fake.terminated)

    def test_real_libmpv_if_available(self):
        try:
            mpv_engine.load_libmpv()
        except mpv_engine.MpvUnavailableError:
            # Skip live C probe cleanly on CI machines without libmpv.so.2
            return

        eng = mpv_engine.MpvEngine()
        eng.initialize()
        try:
            ver = eng.get_property_string("mpv-version")
            self.assertIsNotNone(ver)
            self.assertEqual(eng.get_property_string("vo"), "libmpv")
            eng.drain_events()
        finally:
            eng.destroy()

    def test_sadeem_video_window_ui_ltr_bidi_and_css(self):
        # Validate CSS compiles with zero warnings/errors
        css_errors = []
        provider = Gtk.CssProvider()
        provider.connect("parsing-error", lambda _p, _sec, err: css_errors.append(err.message))
        provider.load_from_string(video_app.SADEEM_VIDEO_PLAYER_CSS)
        self.assertEqual(css_errors, [], f"CSS errors found: {css_errors}")

        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        store = playlist.StateStore(state_path=os.path.join(self.tmp_dir.name, "state.json"))
        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestUI")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)

        # Verify LC_NUMERIC="C" was enforced in do_startup
        self.assertEqual(locale.setlocale(locale.LC_NUMERIC), "C")

        vid = os.path.join(self.tmp_dir.name, "تجربة_فيديو.mp4")
        with open(vid, "wb") as fp:
            fp.write(b"fake")

        win = video_app.SadeemVideoWindow(app=app, initial_files=[vid], engine=eng, state_store=store)
        try:
            self.assertEqual(video_app.APP_ID, "org.sadeem.Video")
            self.assertEqual(win.get_icon_name(), "sadeem-video")
            self.assertEqual(win.progress_row.get_direction(), Gtk.TextDirection.LTR)
            self.assertEqual(win.seek_scale.get_direction(), Gtk.TextDirection.LTR)
            self.assertEqual(win.transport_box.get_direction(), Gtk.TextDirection.LTR)

            # Revealer CROSSFADE + Adw.Clamp capsule + crisp info icon (never lightbulb)
            self.assertIsInstance(win.top_revealer, Gtk.Revealer)
            self.assertIsInstance(win.bottom_revealer, Gtk.Revealer)
            self.assertEqual(win.top_revealer.get_transition_type(), Gtk.RevealerTransitionType.CROSSFADE)
            self.assertEqual(win.bottom_revealer.get_transition_type(), Gtk.RevealerTransitionType.CROSSFADE)
            self.assertIsInstance(win.bottom_clamp, Adw.Clamp)
            self.assertEqual(win.info_btn.get_icon_name(), "info-outline-symbolic")

            with open(os.path.join(VIDEO_DIR, "app.py"), "r", encoding="utf-8") as fp:
                app_src = fp.read()
            self.assertNotIn("dialog-information-symbolic", app_src)

            # Verify Settings Popover uses Gtk.Stack with expected sub-pages & zero burgundy inside popovers
            self.assertIsInstance(win.settings_stack, Gtk.Stack)
            self.assertEqual(
                win.settings_stack.get_transition_type(),
                Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
            )
            self.assertFalse(win.settings_stack.get_vhomogeneous())
            for page_name in ("main", "speed", "repeat", "video", "eq"):
                self.assertIsNotNone(win.settings_stack.get_child_by_name(page_name))
            self.assertEqual(win.settings_stack.get_visible_child_name(), "main")
            win.settings_stack.set_visible_child_name("speed")
            self.assertEqual(win.settings_stack.get_visible_child_name(), "speed")

            self.assertNotIn("rgba(122, 28, 51", video_app.SADEEM_VIDEO_PLAYER_CSS)
            self.assertNotIn("sadeem-pill-active", video_app.SADEEM_VIDEO_PLAYER_CSS)
            self.assertNotIn("sadeem-row-active", video_app.SADEEM_VIDEO_PLAYER_CSS)
            self.assertIn(".sadeem-popover-active", video_app.SADEEM_VIDEO_PLAYER_CSS)
            self.assertIn("alpha(currentColor, 0.10)", video_app.SADEEM_VIDEO_PLAYER_CSS)

            # Start playback directly (without requiring GL realize in headless CI)
            win._start_playback(vid)
            self.assertTrue(win.is_playing)
            self.assertEqual(win.play_btn.get_icon_name(), "media-playback-pause-symbolic")

            win.toggle_hud()
            self.assertFalse(win.top_revealer.get_reveal_child())
            self.assertFalse(win.bottom_revealer.get_reveal_child())

            # Seed initial pointer position, then send small jitter <= 2px -> must stay hidden
            win._on_stage_pointer_motion(None, 200.0, 200.0)
            win.toggle_hud()
            self.assertFalse(win.bottom_revealer.get_reveal_child())
            win._on_stage_pointer_motion(None, 201.0, 201.5)
            self.assertFalse(win.bottom_revealer.get_reveal_child())

            # Real movement (> 2px) reveals HUD and schedules auto-hide
            win._on_stage_pointer_motion(None, 230.0, 230.0)
            self.assertTrue(win.top_revealer.get_reveal_child())
            self.assertTrue(win.bottom_revealer.get_reveal_child())

            # Auto-hide fires while playing; pause cancels auto-hide & switches icon
            win._on_hud_hide_timeout()
            self.assertFalse(win.bottom_revealer.get_reveal_child())

            win.toggle_play_pause()
            self.assertFalse(win.is_playing)
            self.assertEqual(win.play_btn.get_icon_name(), "media-playback-start-symbolic")
            self.assertTrue(win.bottom_revealer.get_reveal_child())

            title_txt = win.title_label.get_text()
            self.assertTrue(title_txt.startswith("\u2066") and title_txt.endswith("\u2069"))
            self.assertIn("تجربة_فيديو.mp4", title_txt)
        finally:
            win.shutdown()
            win.destroy()

    def test_system_integration_desktop_icon_spec(self):
        launcher = os.path.join(REPO_ROOT, "usr/bin/sadeem-video")
        self.assertTrue(os.path.isfile(launcher))
        self.assertTrue(os.access(launcher, os.X_OK))
        res = subprocess.run(["bash", "-n", launcher], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

        desktop = os.path.join(REPO_ROOT, "usr/share/applications/sadeem-video.desktop")
        with open(desktop, "r", encoding="utf-8") as f:
            desk_txt = f.read()
        self.assertIn("StartupWMClass=org.sadeem.Video", desk_txt)
        self.assertIn("Exec=/usr/bin/sadeem-video", desk_txt)
        self.assertIn("Icon=sadeem-video", desk_txt)

        required_mimes = (
            "video/mp4",
            "video/x-matroska",
            "video/webm",
            "video/quicktime",
            "video/x-msvideo",
            "video/x-flv",
            "video/mpeg",
            "video/ogg",
            "video/mp2t",
            "video/3gpp",
        )
        for m in required_mimes:
            self.assertIn(m, desk_txt)

        svg_path = os.path.join(REPO_ROOT, "usr/share/icons/hicolor/scalable/apps/sadeem-video.svg")
        svg_tree = ET.parse(svg_path)
        svg_root = svg_tree.getroot()
        self.assertEqual(svg_root.attrib.get("viewBox"), "0 0 128 128")
        self.assertEqual(svg_root.attrib.get("width"), "128")
        self.assertEqual(svg_root.attrib.get("height"), "128")
        with open(svg_path, "r", encoding="utf-8") as f:
            svg_txt = f.read()
        self.assertIn("#7a1c33", svg_txt)
        self.assertIn("#442646", svg_txt)
        self.assertIn("#0f4c5c", svg_txt)
        self.assertIn('x="8" y="8" width="112" height="112" rx="26"', svg_txt)
        self.assertIn("clipPath", svg_txt)
        self.assertIn("feGaussianBlur", svg_txt)
        self.assertNotIn("<image", svg_txt)
        self.assertNotIn(".jpg", svg_txt.lower())
        self.assertTrue(os.path.exists(
            os.path.join(REPO_ROOT, "usr/share/icons/hicolor/scalable/apps/org.sadeem.Video.svg")
        ))

        spec_path = os.path.join(REPO_ROOT, "sadeem-video.spec")
        with open(spec_path, "r", encoding="utf-8") as f:
            spec_txt = f.read()
        for req in ("GPL-3.0-or-later", "mpv-libs", "gtk4", "libadwaita", "python3-gobject", "%license LICENSE"):
            self.assertIn(req, spec_txt)

        license_path = os.path.join(REPO_ROOT, "LICENSE")
        with open(license_path, "r", encoding="utf-8") as f:
            lic_txt = f.read()
        self.assertIn("GNU GENERAL PUBLIC LICENSE", lic_txt)
        self.assertIn("Version 3, 29 June 2007", lic_txt)

        self.assertFalse(os.path.exists(os.path.join(VIDEO_DIR, "subtitle_utils.py")))

    def test_native_bidi_compat_toggle_and_i18n_ten_languages(self):
        for lang in video_i18n.SUPPORTED_LANGUAGES:
            self.assertIn("sub_bidi_compat", video_i18n.STRINGS[lang])
            self.assertTrue(video_i18n.STRINGS[lang]["sub_bidi_compat"].strip())

        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        store = playlist.StateStore(state_path=os.path.join(self.tmp_dir.name, "state_bidi.json"))
        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestBidiToggle")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)

        win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
        try:
            self.assertFalse(win.sub_bidi_switch.get_active())
            self.assertEqual(fake.props_str.get("sub-vsfilter-bidi-compat"), "no")

            win.sub_bidi_switch.set_active(True)
            self.assertEqual(fake.props_str.get("sub-vsfilter-bidi-compat"), "yes")
            self.assertTrue(store.get_setting("sub_bidi_compat"))

            win.sub_bidi_switch.set_active(False)
            self.assertEqual(fake.props_str.get("sub-vsfilter-bidi-compat"), "no")
            self.assertFalse(store.get_setting("sub_bidi_compat"))
        finally:
            win.shutdown()
            win.destroy()

    def test_phase1_resume_modes_chapters_zoom_audio_and_fullscreen_safety(self):
        # 1. Verify StateStore resume thresholds (>10s and < dur - 30s) & 3 modes
        state_path = os.path.join(self.tmp_dir.name, "phase1_state.json")
        store = playlist.StateStore(state_path=state_path)
        vid = os.path.join(self.tmp_dir.name, "movie.mp4")
        with open(vid, "wb") as fp:
            fp.write(b"fake")

        store.set_position(vid, 9.5, 200.0)
        self.assertEqual(store.get_resume_position(vid), 0.0)
        store.set_position(vid, 175.0, 200.0)
        self.assertEqual(store.get_resume_position(vid), 0.0)
        store.set_position(vid, 65.0, 200.0)
        self.assertAlmostEqual(store.get_resume_position(vid), 65.0, places=2)

        store.set_setting("resume_mode", "ask")
        self.assertEqual(store.get_resume_action(vid), ("ask", 0.0, 65.0))
        store.set_setting("resume_mode", "auto")
        self.assertEqual(store.get_resume_action(vid), ("auto", 65.0, 0.0))
        store.set_setting("resume_mode", "never")
        self.assertEqual(store.get_resume_action(vid), ("never", 0.0, 0.0))

        # 2. Verify app.py modular split (< 80 KB) and popovers.py + fullscreen geometry safety
        self.assertTrue(os.path.isfile(os.path.join(VIDEO_DIR, "popovers.py")))
        self.assertLess(os.path.getsize(os.path.join(VIDEO_DIR, "app.py")), 80 * 1024)
        with open(os.path.join(VIDEO_DIR, "app.py"), "r", encoding="utf-8") as fp:
            app_src = fp.read()
        fs_section = app_src.split("def toggle_fullscreen", 1)[1].split("def toggle_mini_mode", 1)[0]
        self.assertNotIn("set_default_size", fs_section)
        self.assertNotIn("maximize(", fs_section)
        self.assertNotIn("unmaximize(", fs_section)

        # 3. Verify SadeemVideoWindow resume banner, skip_intro, mini_mode, chapter marks & tracks stack
        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        store.set_setting("resume_mode", "ask")
        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestPhase1")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)

        win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
        try:
            self.assertIsInstance(win.resume_revealer, Gtk.Revealer)
            self.assertIsInstance(win.tracks_stack, Gtk.Stack)
            self.assertEqual(win.vol_adj.get_upper(), 200.0)
            for pname in ("main", "audio_eq", "secondary_sub", "sub_style"):
                self.assertIsNotNone(win.tracks_stack.get_child_by_name(pname))
            self.assertIsNotNone(win.settings_stack.get_child_by_name("resume"))
            self.assertIsNotNone(win.settings_stack.get_child_by_name("chapters"))

            # Start file -> 'ask' mode loads at 0.0 and reveals resume banner at 65s
            win.open_paths([vid])
            win._start_playback(vid)
            self.assertTrue(win.resume_revealer.get_reveal_child())
            self.assertIn((0, ["loadfile", vid, "replace"]), fake.async_commands)
            win._on_resume_action_clicked(None)
            self.assertFalse(win.resume_revealer.get_reveal_child())
            self.assertIn((0, ["seek", "65.000", "absolute"]), fake.async_commands)

            # Skip intro +85s
            win.skip_intro(85.0)
            self.assertIn((0, ["seek", "85.000", "relative"]), fake.async_commands)

            # Chapter marks on seek_scale
            win.seek_scale.clear_marks()
            win.seek_scale.add_mark(42.0, Gtk.PositionType.TOP, None)

            # Mini player toggle on/off
            self.assertFalse(win._is_mini_mode)
            win.toggle_mini_mode()
            self.assertTrue(win._is_mini_mode)
            self.assertFalse(win.edit_btn.get_visible())
            win.toggle_mini_mode()
            self.assertFalse(win._is_mini_mode)
            self.assertTrue(win.edit_btn.get_visible())

            # Sub appearance & Night mode UI switches
            win.night_mode_switch.set_active(True)
            self.assertTrue(store.get_setting("audio_night_mode"))
            win.set_audio_eq_preset("voice")
            self.assertEqual(store.get_setting("audio_eq_preset"), "voice")
            win.set_sub_pos(82)
            self.assertEqual(fake.props_int["sub-pos"], 82)
            win.sub_back_box_switch.set_active(True)
            self.assertEqual(fake.props_str["sub-border-style"], "opaque-box")
            win.reset_video_view(reset_speed=True)
            self.assertEqual(fake.props_double["video-zoom"], 0.0)
            self.assertEqual(fake.props_double["panscan"], 0.0)
        finally:
            win.shutdown()
            win.destroy()

    def test_gl_sync_coalescing_and_tracks_popover_tabs_and_icons(self):
        import popovers

        self.assertEqual(mpv_engine.MPV_RENDER_PARAM_BLOCK_FOR_TARGET_TIME, 12)
        self.assertEqual(mpv_engine.MPV_RENDER_UPDATE_FRAME, 1)

        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        store = playlist.StateStore(state_path=os.path.join(self.tmp_dir.name, "gl_tabs_state.json"))
        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestGlTabs")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)

        win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
        try:
            # 1. Verify render_frame passes BLOCK_FOR_TARGET_TIME=0 and calls report_swap
            self.assertEqual(eng.update_render_context(), 0)
            eng._render_ctx = 0xCAFE
            self.assertTrue(eng.render_frame(1280, 720, fbo_id=1))
            self.assertIn((12, 0), fake.render_params)
            self.assertEqual(fake.swap_calls, 1)
            self.assertEqual(eng.update_render_context(), 1)

            # 2. Verify _queue_gl_redraw coalescing & conditional queue_render
            scheduled = []
            render_calls = []
            orig_idle_add = video_app.GLib.idle_add
            orig_realized = win.gl_area.get_realized
            orig_queue_render = win.gl_area.queue_render
            try:
                video_app.GLib.idle_add = lambda fn, *a: (scheduled.append(fn), 1)[1]
                win.gl_area.get_realized = lambda: True
                win.gl_area.queue_render = lambda: render_calls.append(1)

                # Reset initial flag to test pure update-flag gating
                win._gl_needs_initial_draw = False
                fake.update_calls = 0
                fake.update_return_flags = 0

                for _ in range(5):
                    win._queue_gl_redraw()
                self.assertEqual(len(scheduled), 1)
                self.assertTrue(win._gl_redraw_pending)

                scheduled.pop(0)()
                self.assertFalse(win._gl_redraw_pending)
                self.assertEqual(fake.update_calls, 1)
                self.assertEqual(len(render_calls), 0)

                fake.update_return_flags = mpv_engine.MPV_RENDER_UPDATE_FRAME
                win._queue_gl_redraw()
                scheduled.pop(0)()
                self.assertEqual(fake.update_calls, 2)
                self.assertEqual(len(render_calls), 1)
            finally:
                video_app.GLib.idle_add = orig_idle_add
                win.gl_area.get_realized = orig_realized
                win.gl_area.queue_render = orig_queue_render
                eng._render_ctx = None

            # 3. Verify toggle_fullscreen relies directly on self.is_fullscreen()
            fs_actions = []
            orig_is_fs = win.is_fullscreen
            orig_unfs = win.unfullscreen
            orig_fs = win.fullscreen
            try:
                win._is_fullscreen = False
                win.is_fullscreen = lambda: True
                win.unfullscreen = lambda: fs_actions.append("unfs")
                win.fullscreen = lambda: fs_actions.append("fs")
                win.toggle_fullscreen()
                self.assertEqual(fs_actions, ["unfs"])
            finally:
                win.is_fullscreen = orig_is_fs
                win.unfullscreen = orig_unfs
                win.fullscreen = orig_fs

            # 4. Verify tracks_popover two-tab structure, 345px width & icon-only reset buttons
            self.assertEqual(win.tracks_stack.get_size_request()[0], 345)
            self.assertIsInstance(win.tracks_tab_audio_btn, Gtk.ToggleButton)
            self.assertIsInstance(win.tracks_tab_sub_btn, Gtk.ToggleButton)
            self.assertEqual(win.tracks_tab_stack.get_visible_child_name(), "audio_tab")

            win.tracks_tab_sub_btn.set_active(True)
            self.assertEqual(win.tracks_tab_stack.get_visible_child_name(), "sub_tab")
            win.tracks_stack.set_visible_child_name("sub_style")
            win.tracks_stack.set_visible_child_name("main")
            self.assertEqual(win.tracks_tab_stack.get_visible_child_name(), "sub_tab")

            # Collect all Gtk.Buttons inside audio_delay/sub_delay/sub_scale/sub_pos rows
            def _walk_buttons(widget):
                out = []
                if isinstance(widget, Gtk.Button):
                    out.append(widget)
                child = widget.get_first_child()
                while child is not None:
                    out.extend(_walk_buttons(child))
                    child = child.get_next_sibling()
                return out

            buttons = _walk_buttons(win.tracks_stack)
            icon_names = [b.get_icon_name() for b in buttons if b.get_icon_name()]
            self.assertGreaterEqual(icon_names.count("edit-undo-symbolic"), 4)
            text_reset_btns = [b for b in buttons if b.get_label() == video_i18n.t("reset")]
            self.assertEqual(text_reset_btns, [])

            # 5. Verify _make_directional_arrow for RTL vs LTR
            orig_dir = Gtk.Widget.get_default_direction()
            try:
                Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)
                arr_enter_rtl = popovers._make_directional_arrow(entering=True)
                arr_back_rtl = popovers._make_directional_arrow(entering=False)
                self.assertEqual(arr_enter_rtl.get_icon_name(), "go-previous-symbolic")
                self.assertEqual(arr_back_rtl.get_icon_name(), "go-next-symbolic")
                self.assertEqual(arr_enter_rtl.get_direction(), Gtk.TextDirection.LTR)
                self.assertEqual(arr_back_rtl.get_direction(), Gtk.TextDirection.LTR)

                Gtk.Widget.set_default_direction(Gtk.TextDirection.LTR)
                arr_enter_ltr = popovers._make_directional_arrow(entering=True)
                arr_back_ltr = popovers._make_directional_arrow(entering=False)
                self.assertEqual(arr_enter_ltr.get_icon_name(), "go-next-symbolic")
                self.assertEqual(arr_back_ltr.get_icon_name(), "go-previous-symbolic")
            finally:
                Gtk.Widget.set_default_direction(orig_dir)
        finally:
            win.shutdown()
            win.destroy()

    def test_phase2_thumbnails_mpris_recent_url_inhibit_shortcuts_and_vlc_removal(self):
        import json
        import mpris
        import thumbnails

        # 1. Thumbnails module: quantization, LRU eviction, network URL rejection, missing ffmpeg safety
        self.assertEqual(thumbnails.compute_quantized_step(120.0), 2.0)
        self.assertEqual(thumbnails.compute_quantized_step(900.0), 3.0)
        self.assertEqual(thumbnails.compute_quantized_step(2400.0), 4.0)
        self.assertEqual(thumbnails.compute_quantized_step(5400.0), 5.0)
        self.assertEqual(thumbnails.quantize_timestamp(11.3, 120.0), 12.0)
        self.assertLessEqual(thumbnails.quantize_timestamp(119.9, 120.0), 119.5)

        self.assertTrue(thumbnails.is_network_url("https://example.com/live.m3u8"))
        self.assertTrue(thumbnails.is_network_url("rtsp://cam.local/stream"))
        self.assertFalse(thumbnails.is_network_url("/tmp/movie.mp4"))
        self.assertFalse(thumbnails.is_network_url("file:///tmp/movie.mp4"))

        vid = os.path.join(self.tmp_dir.name, "sample_thumb.mp4")
        with open(vid, "wb") as fp:
            fp.write(b"fakevideo")

        ext_no_ff = thumbnails.ThumbnailExtractor(ffmpeg_bin="")
        self.assertFalse(ext_no_ff.is_available)
        self.assertFalse(ext_no_ff.request_thumbnail(vid, 10.0, 100.0, lambda *_: None))

        ext = thumbnails.ThumbnailExtractor(ffmpeg_bin="/bin/true", cache_size=2, debounce_ms=10)
        self.assertTrue(ext.is_available)
        self.assertFalse(ext.can_extract_for("https://example.com/a.mp4"))
        self.assertFalse(ext.request_thumbnail("https://example.com/a.mp4", 5.0, 100.0, lambda *_: None))
        ext._put_cached((vid, 2.0), b"PNG1")
        ext._put_cached((vid, 4.0), b"PNG2")
        ext._put_cached((vid, 6.0), b"PNG3")
        self.assertIsNone(ext.get_cached(vid, 2.0, 100.0))
        self.assertEqual(ext.get_cached(vid, 4.0, 100.0), b"PNG2")
        self.assertEqual(ext.get_cached(vid, 6.0, 100.0), b"PNG3")
        ext.shutdown()

        # 2. StateStore recent_files ordering, cap=8, existing_only filtering & clear
        state_path = os.path.join(self.tmp_dir.name, "phase2_state.json")
        store = playlist.StateStore(state_path=state_path)
        created_vids = []
        for idx in range(10):
            p = os.path.join(self.tmp_dir.name, f"v{idx}.mp4")
            with open(p, "wb") as fp:
                fp.write(b"v")
            created_vids.append(p)
            store.set_position(p, 20.0 + idx, 100.0)
            # Ensure strictly increasing timestamp ordering
            store.data["recent_files"][0]["last_watched"] = 1000.0 + idx
        store.record_recent("https://example.com/stream.m3u8", 0.0, 0.0)
        store.data["recent_files"][0]["last_watched"] = 2000.0
        store.save()

        reloaded = playlist.StateStore(state_path=state_path)
        self.assertEqual(len(reloaded.get_recent_files(existing_only=False)), 8)
        self.assertEqual(reloaded.get_recent_files(existing_only=False)[0]["path"], "https://example.com/stream.m3u8")
        os.remove(created_vids[-1])
        filtered = reloaded.get_recent_files(existing_only=True)
        self.assertNotIn(created_vids[-1], [it["path"] for it in filtered])
        reloaded.clear_recent_files()
        self.assertEqual(reloaded.get_recent_files(existing_only=False), [])

        # 3. MPRIS2 helper conversions & Metadata formatting
        self.assertEqual(mpris.seconds_to_us(12.5), 12_500_000)
        self.assertAlmostEqual(mpris.us_to_seconds(-5_000_000), -5.0, places=3)
        self.assertEqual(mpris.playback_status_str(False, False), "Stopped")
        self.assertEqual(mpris.playback_status_str(True, True), "Playing")
        self.assertEqual(mpris.playback_status_str(True, False), "Paused")
        meta = mpris.build_metadata_variants(0, "movie.mp4", created_vids[0], 95.0)
        self.assertEqual(meta["mpris:length"].get_int64(), 95_000_000)
        self.assertEqual(meta["xesam:title"].get_string(), "movie.mp4")

        # 4. Window Phase 2: recent UI, open_url, inhibit/uninhibit, pause_on_minimize, shortcuts & media info
        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        store.record_recent(created_vids[0], 30.0, 120.0)
        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestPhase2")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)

        inhibit_log = []
        app.inhibit = lambda win_, flags_, reason_: (inhibit_log.append(("in", int(flags_))), 77)[1]
        app.uninhibit = lambda cookie: inhibit_log.append(("out", cookie))

        win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
        try:
            self.assertTrue(win.recent_section_box.get_visible())
            self.assertIsInstance(win.open_url_welcome_btn, Gtk.Button)

            # Open invalid vs valid network URL
            self.assertFalse(win.open_url("not-a-valid-url"))
            self.assertTrue(win.open_url("https://example.com/video.mp4"))
            self.assertFalse(win.welcome_box.get_visible())
            self.assertFalse(win.edit_btn.get_sensitive())
            win._start_playback("https://example.com/video.mp4")
            self.assertIn((0, ["loadfile", "https://example.com/video.mp4", "replace"]), fake.async_commands)

            # Check inhibit/uninhibit transitions
            self.assertTrue(win.is_playing)
            self.assertIn(("in", int(Gtk.ApplicationInhibitFlags.IDLE)), inhibit_log)

            # Pause on minimize
            self.assertTrue(win._pause_on_minimize)
            win._handle_window_minimized(True)
            self.assertFalse(win.is_playing)
            self.assertTrue(win._paused_by_minimize)
            self.assertIn(("out", 77), inhibit_log)
            win._handle_window_minimized(False)
            self.assertFalse(win._paused_by_minimize)

            # Play local file, test MPRIS properties, shortcuts dialog & media info page
            win.play_path(created_vids[0])
            win._start_playback(created_vids[0])
            props = win.mpris_service.get_player_properties()
            self.assertEqual(props["PlaybackStatus"].get_string(), "Playing")
            self.assertEqual(props["Metadata"].unpack()["xesam:title"], os.path.basename(created_vids[0]))

            sc_page = win.build_shortcuts_page()
            self.assertIsInstance(sc_page, Adw.ToolbarView)
            info_page = win.build_media_info_page()
            self.assertIsInstance(info_page, Adw.ToolbarView)

            # Verify MenuButton double-ring fix & stream URL hint/ytdl setting
            self.assertFalse(win.tracks_btn.get_has_frame())
            self.assertFalse(win.settings_btn.get_has_frame())
            css = video_app.SADEEM_VIDEO_PLAYER_CSS
            self.assertIn("menubutton.sadeem-hud-btn > button", css)
            self.assertIn("menubutton.sadeem-hud-btn > button:checked", css)
            self.assertIn("menubutton.sadeem-hud-btn,", css)
            mb_rule = css.split("menubutton.sadeem-hud-btn,", 1)[1].split("}", 1)[0]
            self.assertIn("padding: 0;", mb_rule)
            self.assertIn("min-width: 0;", mb_rule)
            self.assertIn("background-color: transparent;", mb_rule)
            self.assertEqual(mpv_engine.MpvEngine.DEFAULT_OPTIONS.get("ytdl"), "no")
            for lang in video_i18n.SUPPORTED_LANGUAGES:
                self.assertIn("m3u8", video_i18n.STRINGS[lang]["open_url_hint"])
                self.assertIn("rtsp", video_i18n.STRINGS[lang]["open_url_hint"])

            win.stop_playback()
            self.assertTrue(win.welcome_box.get_visible())
            win._on_clear_recent_clicked()
            self.assertFalse(win.recent_section_box.get_visible())
        finally:
            win.shutdown()
            win.destroy()

    def test_wayland_rtl_outer_window_direction_isolation(self):
        orig_dir = Gtk.Widget.get_default_direction()
        orig_lang = video_app.i18n.LANG
        try:
            video_app.i18n.LANG = "ar"
            Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)
            fake = _FakeMpvLib()
            eng = mpv_engine.MpvEngine(libmpv=fake)
            store = playlist.StateStore(state_path=os.path.join(self.tmp_dir.name, "rtl_iso_state.json"))
            app = video_app.SadeemVideoApp()
            app.set_application_id("org.sadeem.Video.TestRtlIso")
            app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
            app.register(None)
            Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)

            win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
            try:
                self.assertEqual(win.get_direction(), Gtk.TextDirection.LTR)
                self.assertEqual(win._ui_direction, Gtk.TextDirection.RTL)
                self.assertEqual(Gtk.Widget.get_default_direction(), Gtk.TextDirection.RTL)
                self.assertEqual(win.toast_overlay.get_direction(), Gtk.TextDirection.RTL)
                self.assertEqual(win.split_view.get_direction(), Gtk.TextDirection.RTL)
                self.assertEqual(win.progress_row.get_direction(), Gtk.TextDirection.LTR)

                for dlg in (
                    win.show_media_info_dialog(),
                    win.show_shortcuts_dialog(),
                    win.prompt_open_url(),
                ):
                    self.assertIsNotNone(dlg)
                    self.assertEqual(dlg.get_direction(), Gtk.TextDirection.RTL)
                    if hasattr(dlg, "force_close"):
                        dlg.force_close()
                    elif hasattr(dlg, "close"):
                        dlg.close()
            finally:
                win.shutdown()
                win.destroy()
        finally:
            video_app.i18n.LANG = orig_lang
            Gtk.Widget.set_default_direction(orig_dir)


    def test_wave4_preexec_subtitles_atomic_state_mpv_cleanup_seek_and_eof(self):
        import json
        import thumbnails

        # 1. Absence of preexec_fn in ThumbnailExtractor._run_ffmpeg
        vid = os.path.join(self.tmp_dir.name, "w4_vid.mp4")
        sub = os.path.join(self.tmp_dir.name, "w4_sub.srt")
        with open(vid, "wb") as fp:
            fp.write(b"fakevid")
        with open(sub, "w", encoding="utf-8") as fp:
            fp.write("1\n00:00:00,000 --> 00:00:01,000\nHi\n")

        ext = thumbnails.ThumbnailExtractor(ffmpeg_bin="/usr/bin/ffmpeg")
        ext._current_video = vid
        ext._request_seq = 1
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = 0
        fake_proc.communicate.return_value = (b"\x89PNG\r\n\x1a\n" + b"0" * 32, b"")
        fake_proc.returncode = 0
        with mock.patch("thumbnails.subprocess.Popen", return_value=fake_proc) as mock_popen:
            ext._run_ffmpeg(1, vid, 2.0, lambda *_: None)
            mock_popen.assert_called_once()
            self.assertNotIn("preexec_fn", mock_popen.call_args.kwargs)
        ext.shutdown()

        # 2. Reject subtitles as video when no active video & in PlaylistManager.add_files
        pm = playlist.PlaylistManager()
        self.assertEqual(pm.add_files([sub]), 0)
        self.assertEqual(pm.items, [])

        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        store = playlist.StateStore(state_path=os.path.join(self.tmp_dir.name, "w4_state.json"))
        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestWave4")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)
        win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
        try:
            win.open_paths([sub])
            self.assertIsNone(win.playlist_mgr.current_path)
            self.assertEqual(win.playlist_mgr.items, [])
            self.assertTrue(win.welcome_box.get_visible())

            # 3. Atomic StateStore.save(): uses os.replace, cleans tmp on failure
            store.set_position(vid, 12.0, 60.0)
            with mock.patch("playlist.os.replace", wraps=os.replace) as spy_replace:
                store.save()
                spy_replace.assert_called_once()
            with open(store.state_path, "r", encoding="utf-8") as fp:
                loaded = json.load(fp)
            self.assertIn(os.path.abspath(vid), loaded["positions"])

            with mock.patch("playlist.json.dump", side_effect=OSError("io fail")):
                store.save()
            leftover = [fn for fn in os.listdir(self.tmp_dir.name) if fn.startswith(".state-")]
            self.assertEqual(leftover, [])

            # 4. MpvEngine.initialize() destroys mpv handle on option/init failure
            bad_fake = _FakeMpvLib()
            bad_fake.mpv_set_option_string = mock.Mock(return_value=-1)
            bad_fake.mpv_terminate_destroy = mock.Mock()
            bad_eng = mpv_engine.MpvEngine(libmpv=bad_fake)
            with self.assertRaises(mpv_engine.MpvError):
                bad_eng.initialize()
            bad_fake.mpv_terminate_destroy.assert_called_once()
            self.assertIsNone(bad_eng._ctx)

            # 5. Seek clamping + _seeking_from_ui guard stays active after seek_absolute
            win.play_path(vid)
            win._start_playback(vid)
            fake.props_double["duration"] = 100.0
            fake.async_commands.clear()
            win._on_seek_change_value(win.seek_scale, Gtk.ScrollType.JUMP, 250.0)
            self.assertTrue(win._seeking_from_ui)
            self.assertIn((0, ["seek", "100.000", "absolute"]), fake.async_commands)
            win._on_seek_change_value(win.seek_scale, Gtk.ScrollType.JUMP, -10.0)
            self.assertIn((0, ["seek", "0.000", "absolute"]), fake.async_commands)

            # 6. Restart from 0.0 on EOF (keep-open=yes / eof-reached)
            fake.async_commands.clear()
            fake.props_bool["eof-reached"] = 1
            fake.props_bool["pause"] = 1
            win.toggle_play_pause()
            self.assertIn((0, ["seek", "0.000", "absolute"]), fake.async_commands)
            self.assertEqual(fake.props_bool["pause"], 0)
            self.assertFalse(win._at_eof)
        finally:
            win.shutdown()
            win.destroy()

    def test_phase1_audit_fixes_markup_keys_resume_wrap_uri_minimode_panscan(self):
        from urllib.parse import quote
        import thumbnails

        # 1. file:// URI normalization across playlist, ThumbnailExtractor & open_paths
        vid_special = os.path.join(self.tmp_dir.name, "Tom & Jerry.mp4")
        vid_two = os.path.join(self.tmp_dir.name, "Episode 2.mp4")
        for p in (vid_special, vid_two):
            with open(p, "wb") as fp:
                fp.write(b"data")

        file_uri = "file://" + quote(vid_special)
        self.assertEqual(playlist.normalize_media_target(file_uri), os.path.abspath(vid_special))
        self.assertTrue(playlist.is_video_file(file_uri))

        pm = playlist.PlaylistManager()
        self.assertEqual(pm.load_with_siblings(file_uri), os.path.abspath(vid_special))
        self.assertEqual(len(pm.items), 2)
        pm.clear()
        self.assertEqual(pm.add_files([file_uri, "file://" + quote(vid_two)]), 2)

        ext = thumbnails.ThumbnailExtractor(ffmpeg_bin="/bin/true")
        self.assertTrue(ext.can_extract_for(file_uri))
        ext._put_cached((os.path.abspath(vid_special), 2.0), b"PNG_URI")
        self.assertEqual(ext.get_cached(file_uri, 2.0, 100.0), b"PNG_URI")
        ext.shutdown()

        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        store = playlist.StateStore(state_path=os.path.join(self.tmp_dir.name, "audit_p1.json"))
        store.set_position(vid_special, 450.0, 1200.0)
        store.set_setting("resume_mode", "ask")
        store.save()

        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestAuditP1")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)
        win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
        try:
            # 2. Resume position in 'ask' mode preserved across FILE_LOADED & 3s poll ticks
            win.open_paths([file_uri])
            self.assertEqual(win.playlist_mgr.current_path, os.path.abspath(vid_special))
            win._start_playback(win.playlist_mgr.current_path)
            self.assertTrue(win.resume_revealer.get_reveal_child())

            fake.props_double["duration"] = 1200.0
            fake.props_double["time-pos"] = 0.0
            win._handle_mpv_event({"event_id": mpv_engine.MPV_EVENT_FILE_LOADED, "error": 0})
            self.assertAlmostEqual(store.get_resume_position(vid_special), 450.0, places=1)
            self.assertAlmostEqual(store.data["recent_files"][0]["pos"], 450.0, places=1)

            fake.props_double["time-pos"] = 3.0
            win._last_saved_save_tick = 0.0
            win._sync_playback_ui()
            self.assertAlmostEqual(store.get_resume_position(vid_special), 450.0, places=1)
            self.assertAlmostEqual(store.data["recent_files"][0]["pos"], 450.0, places=1)

            # Accepting resume clears pending lock so subsequent ticks update normally
            win._on_resume_action_clicked(None)
            self.assertIsNone(win._awaiting_resume_path)
            fake.props_double["time-pos"] = 460.0
            win._last_saved_save_tick = 0.0
            win._sync_playback_ui()
            self.assertAlmostEqual(store.get_resume_position(vid_special), 460.0, places=1)

            # 3. Media Info Adw.ActionRow disables markup so '&' filenames don't fail parsing
            win.play_path(vid_special)
            info_page = win.build_media_info_page()

            def _collect_action_rows(widget):
                out = []
                if isinstance(widget, Adw.ActionRow):
                    out.append(widget)
                child = widget.get_first_child()
                while child is not None:
                    out.extend(_collect_action_rows(child))
                    child = child.get_next_sibling()
                return out

            rows = _collect_action_rows(info_page)
            self.assertTrue(rows)
            self.assertTrue(all(not r.get_use_markup() for r in rows))
            self.assertTrue(any("Tom & Jerry.mp4" in (r.get_subtitle() or "") for r in rows))

            # 4. loop_playlist wrap on play_next / play_previous & MPRIS CanGoNext / CanGoPrevious
            win.set_loop_mode("playlist")
            win.playlist_mgr.set_current(len(win.playlist_mgr.items) - 1)
            props = win.mpris_service.get_player_properties()
            self.assertTrue(props["CanGoNext"].get_boolean())
            self.assertTrue(props["CanGoPrevious"].get_boolean())
            win.play_next()
            self.assertEqual(win.playlist_mgr.current_index, 0)
            win.play_previous()
            self.assertEqual(win.playlist_mgr.current_index, len(win.playlist_mgr.items) - 1)

            # 5. toggle_mini_mode calls unmaximize() when maximized & restores maximize on exit
            win_actions = []
            orig_is_max = win.is_maximized
            orig_unmax = win.unmaximize
            orig_max = win.maximize
            try:
                win.is_maximized = lambda: True
                win.unmaximize = lambda: win_actions.append("unmaximize")
                win.maximize = lambda: win_actions.append("maximize")
                win.toggle_mini_mode()
                self.assertIn("unmaximize", win_actions)
                self.assertTrue(win._is_mini_mode)
                win.toggle_mini_mode()
                self.assertIn("maximize", win_actions)
                self.assertFalse(win._is_mini_mode)
            finally:
                win.is_maximized = orig_is_max
                win.unmaximize = orig_unmax
                win.maximize = orig_max

            # 6. aspect_fill <-> panscan_switch sync
            win._set_aspect("fill")
            self.assertTrue(win._panscan_enabled)
            self.assertTrue(win.panscan_switch.get_active())
            win.panscan_switch.set_active(False)
            self.assertEqual(win._current_aspect, "auto")
            self.assertFalse(win._panscan_enabled)

            # 7. _on_key_pressed: modifier isolation, popover/dialog protection & focus widgets
            calls = []
            orig_fs_toggle = win.toggle_fullscreen
            orig_shot = win.take_screenshot
            orig_play = win.toggle_play_pause
            orig_seek = win.seek_relative
            orig_unfs = win.unfullscreen
            orig_is_fs = win.is_fullscreen
            orig_get_focus = win.get_focus
            orig_get_dlg = getattr(win, "get_visible_dialog", None)
            try:
                win.toggle_fullscreen = lambda: calls.append("fs")
                win.take_screenshot = lambda: calls.append("shot")
                win.toggle_play_pause = lambda: calls.append("play")
                win.seek_relative = lambda d: calls.append(("seek", d))
                win.unfullscreen = lambda: calls.append("unfs")

                # Ctrl+F / Ctrl+S must NOT trigger F / S shortcuts
                self.assertFalse(win._on_key_pressed(None, Gdk.KEY_f, 0, Gdk.ModifierType.CONTROL_MASK))
                self.assertFalse(win._on_key_pressed(None, Gdk.KEY_s, 0, Gdk.ModifierType.CONTROL_MASK))
                self.assertFalse(win._on_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType.CONTROL_MASK))
                self.assertEqual(calls, [])

                # Plain F triggers fullscreen
                self.assertTrue(win._on_key_pressed(None, Gdk.KEY_f, 0, Gdk.ModifierType(0)))
                self.assertEqual(calls, ["fs"])
                calls.clear()

                # Popover open blocks Space, letters, and Escape from unfullscreening
                win._active_popovers = 1
                win.is_fullscreen = lambda: True
                self.assertFalse(win._on_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0)))
                self.assertFalse(win._on_key_pressed(None, Gdk.KEY_Left, 0, Gdk.ModifierType(0)))
                self.assertFalse(win._on_key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0)))
                self.assertEqual(calls, [])
                win._active_popovers = 0

                # Visible Adw.Dialog blocks Space and Escape
                if hasattr(win, "get_visible_dialog"):
                    win.get_visible_dialog = lambda: object()
                    self.assertFalse(win._on_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0)))
                    self.assertFalse(win._on_key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0)))
                    self.assertEqual(calls, [])
                    win.get_visible_dialog = orig_get_dlg

                # Focused Gtk.Scale / Gtk.Switch / Gtk.Button / Gtk.ListBoxRow ignores Space & Arrows
                for widget in (win.volume_scale, win.panscan_switch, win.open_btn, Gtk.ListBoxRow()):
                    win.get_focus = lambda w=widget: w
                    self.assertFalse(win._on_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0)))
                    self.assertFalse(win._on_key_pressed(None, Gdk.KEY_Left, 0, Gdk.ModifierType(0)))
                    self.assertFalse(win._on_key_pressed(None, Gdk.KEY_Up, 0, Gdk.ModifierType(0)))
                self.assertEqual(calls, [])
            finally:
                win.toggle_fullscreen = orig_fs_toggle
                win.take_screenshot = orig_shot
                win.toggle_play_pause = orig_play
                win.seek_relative = orig_seek
                win.unfullscreen = orig_unfs
                win.is_fullscreen = orig_is_fs
                win.get_focus = orig_get_focus
                if orig_get_dlg is not None:
                    win.get_visible_dialog = orig_get_dlg
        finally:
            win.shutdown()
            win.destroy()

    def test_phase2_audit_subtitles_throttle_deadlock_corrupt_state_mpris_and_close(self):
        import json
        import mpris
        import thumbnails

        # 1. ThumbnailExtractor: cache-hit callback with dispatcher=None does NOT deadlock + proc.wait on terminate
        vid = os.path.join(self.tmp_dir.name, "p2_clip.mp4")
        sub = os.path.join(self.tmp_dir.name, "p2_sub.srt")
        with open(vid, "wb") as fp:
            fp.write(b"fakevid")
        with open(sub, "w", encoding="utf-8") as fp:
            fp.write("1\n00:00:00,000 --> 00:00:01,000\nHello\n")

        ext = thumbnails.ThumbnailExtractor(ffmpeg_bin="/bin/true", dispatcher=None)
        ext._put_cached((os.path.abspath(vid), 2.0), b"PNG_DATA")
        reentered = []

        def _on_hit(vp, ts, _data):
            reentered.append(ext.get_cached(vp, ts, 100.0))

        self.assertTrue(ext.request_thumbnail(vid, 2.0, 100.0, _on_hit))
        self.assertEqual(reentered, [b"PNG_DATA"])

        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        ext._active_proc = fake_proc
        ext.clear()
        fake_proc.kill.assert_called_once()
        fake_proc.wait.assert_called_once()
        ext.shutdown()

        # 2. StateStore.save() & window init tolerate corrupted non-numeric JSON fields
        bad_state_path = os.path.join(self.tmp_dir.name, "corrupt_state.json")
        with open(bad_state_path, "w", encoding="utf-8") as fp:
            json.dump(
                {
                    "positions": {vid: {"pos": "bad", "duration": "oops", "updated": "nope"}},
                    "recent_files": [{"path": vid, "last_watched": "nan_str", "pos": "x", "duration": "y"}],
                    "settings": {"volume": "broken", "speed": None, "sub_pos": "bad"},
                },
                fp,
            )
        store = playlist.StateStore(state_path=bad_state_path)
        store.save()  # must not crash or raise
        self.assertEqual(store.get_resume_position(vid), 0.0)

        # 3. Window checks with corrupted state, deferred sub-add, seek throttle, dialog guard, editor check & Ctrl+Q/W
        fake = _FakeMpvLib()
        eng = mpv_engine.MpvEngine(libmpv=fake)
        app = video_app.SadeemVideoApp()
        app.set_application_id("org.sadeem.Video.TestAuditP2")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE | Gio.ApplicationFlags.HANDLES_OPEN)
        app.register(None)
        win = video_app.SadeemVideoWindow(app=app, engine=eng, state_store=store)
        try:
            self.assertEqual(win._current_speed, 1.0)
            self.assertEqual(win._sub_pos_val, 100)

            # Deferred sub-add until MPV_EVENT_FILE_LOADED
            fake.async_commands.clear()
            win.open_paths([vid, sub])
            sub_cmds_before = [c for _, c in fake.async_commands if c and c[0] == "sub-add"]
            self.assertEqual(sub_cmds_before, [])
            win._handle_mpv_event({"event_id": mpv_engine.MPV_EVENT_FILE_LOADED, "error": 0})
            sub_cmds_after = [c for _, c in fake.async_commands if c and c[0] == "sub-add"]
            self.assertEqual(sub_cmds_after, [["sub-add", os.path.abspath(sub), "select"]])

            # Seek throttling during drag + anti-snapback guard + flush on drag end
            fake.props_double["duration"] = 100.0
            fake.async_commands.clear()
            win._on_seek_drag_begin()
            win._on_seek_change_value(win.seek_scale, Gtk.ScrollType.JUMP, 10.0)
            win._on_seek_change_value(win.seek_scale, Gtk.ScrollType.JUMP, 25.0)
            win._on_seek_change_value(win.seek_scale, Gtk.ScrollType.JUMP, 40.0)
            seek_cmds = [c for _, c in fake.async_commands if c and c[0] == "seek"]
            self.assertEqual(len(seek_cmds), 1)
            self.assertEqual(seek_cmds[0], ["seek", "10.000", "absolute"])
            self.assertTrue(win._clear_seeking_guard())  # stays True while dragging
            win._on_seek_drag_end()
            seek_cmds_after = [c for _, c in fake.async_commands if c and c[0] == "seek"]
            self.assertEqual(seek_cmds_after[-1], ["seek", "40.000", "absolute"])

            # MPRIS MaximumRate=4.0, SetPosition track_id validation & clamping, start() failure cleanup
            props = win.mpris_service.get_player_properties()
            self.assertEqual(props["MaximumRate"].get_double(), 4.0)
            fake.async_commands.clear()
            win._at_eof = True
            wrong_inv = mock.Mock()
            win.mpris_service._on_method_call(
                None, None, None, mpris.MPRIS_IFACE_PLAYER, "SetPosition",
                GLib.Variant("(ox)", ("/org/mpris/MediaPlayer2/Track/999", 50_000_000)), wrong_inv
            )
            self.assertEqual([c for _, c in fake.async_commands if c and c[0] == "seek"], [])

            cur_tid = f"/org/mpris/MediaPlayer2/Track/{max(1, win.playlist_mgr.current_index + 1)}"
            ok_inv = mock.Mock()
            win.mpris_service._on_method_call(
                None, None, None, mpris.MPRIS_IFACE_PLAYER, "SetPosition",
                GLib.Variant("(ox)", (cur_tid, 500_000_000)), ok_inv
            )
            self.assertIn((0, ["seek", "100.000", "absolute"]), fake.async_commands)
            self.assertFalse(win._at_eof)

            svc = mpris.MprisService(win)
            fake_conn = mock.Mock()
            fake_conn.register_object.return_value = 0
            with mock.patch("mpris.Gio.bus_get_sync", return_value=fake_conn):
                self.assertFalse(svc.start())
                self.assertIsNone(svc._conn)

            # Dialog stacking guard
            if hasattr(win, "get_visible_dialog"):
                dlg_mock = mock.Mock()
                orig_get_dlg = win.get_visible_dialog
                try:
                    win.get_visible_dialog = lambda: dlg_mock
                    self.assertIs(win.show_media_info_dialog(), dlg_mock)
                    self.assertIs(win.show_shortcuts_dialog(), dlg_mock)
                finally:
                    win.get_visible_dialog = orig_get_dlg

            # Missing video editor does not pause and displays error OSD
            win._sync_play_pause_state(False, trigger_hud=False)
            with mock.patch("app.shutil.which", return_value=None):
                win._on_edit_video_clicked(None)
            self.assertTrue(win.is_playing)
            self.assertEqual(win.osd_label.get_text(), video_i18n.t("err_editor_missing"))

            # Unique screenshot paths in same second & OSError safety
            shots_dir = os.path.join(self.tmp_dir.name, "shots")
            with mock.patch("app.get_screenshots_dir", return_value=shots_dir):
                with mock.patch("app.os.makedirs", side_effect=OSError("perm denied")):
                    win.take_screenshot()
                    self.assertEqual(win.osd_label.get_text(), video_i18n.t("err_screenshot"))
                win.take_screenshot()
                first_name = win.osd_label.get_text()
                with mock.patch("app.time.time", return_value=1700000000.25), \
                     mock.patch("app.time.strftime", return_value="2023-11-14_22-13-20"):
                    os.makedirs(shots_dir, exist_ok=True)
                    prefix = video_i18n.t("filename_screenshot_prefix") or "video_snapshot"
                    existing_p = os.path.join(shots_dir, f"{prefix}_2023-11-14_22-13-20_250.png")
                    with open(existing_p, "wb") as fp:
                        fp.write(b"png")
                    fake.commands.clear()
                    win.take_screenshot()
                    shot_cmd = [c for c in fake.commands if c and c[0] == "screenshot-to-file"]
                    self.assertEqual(len(shot_cmd), 1)
                    self.assertTrue(shot_cmd[0][1].endswith("_1.png"))
                    self.assertTrue(first_name)

            # Ctrl+Q & Ctrl+W close window
            close_calls = []
            orig_close = win.close
            try:
                win.close = lambda: close_calls.append("close")
                self.assertTrue(win._on_key_pressed(None, Gdk.KEY_q, 0, Gdk.ModifierType.CONTROL_MASK))
                self.assertTrue(win._on_key_pressed(None, Gdk.KEY_w, 0, Gdk.ModifierType.CONTROL_MASK))
                self.assertEqual(close_calls, ["close", "close"])
            finally:
                win.close = orig_close

            # Desktop MIME & README language fix checks
            with open(os.path.join(REPO_ROOT, "usr/share/applications/sadeem-video.desktop"), "r", encoding="utf-8") as fp:
                desk_txt = fp.read()
            for extra_mime in ("video/x-ms-wmv", "video/x-m4v", "video/3gpp2"):
                self.assertIn(extra_mime, desk_txt)
            with open(os.path.join(REPO_ROOT, "README.md"), "r", encoding="utf-8") as fp:
                readme_txt = fp.read()
            self.assertIn("Italian, Chinese", readme_txt)
            self.assertNotIn("Indonesian", readme_txt)
            self.assertNotIn("Japanese", readme_txt)
        finally:
            win.shutdown()
            win.destroy()


if __name__ == "__main__":
    unittest.main()
