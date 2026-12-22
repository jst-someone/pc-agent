"""Phase 10 tests: assistant cursor, speed, extra annotation shapes, annotate tool, and password exclusion."""
from __future__ import annotations

import unittest

from assistant.config import AssistantSettings
from assistant.pc.annotations import (
    annotate,
    highlight_target_for_query,
    make_tagged_cursor_event,
    parse_where_is_intent,
)
from assistant.pc.coords import CoordinateMapper, MonitorInfo
from assistant.pc.kill_switch import AGENT_INJECTED_TAG, TakeoverFilter
from assistant.pc.observation import ScreenMetrics, build_observation
from assistant.pc.overlay import FakeOverlay, WindowsOverlay
from assistant.pc.uia import UIAElementRecord


class TestPhase10CursorAndAnnotations(unittest.TestCase):
    def test_windows_overlay_class_present_and_extra_shapes_defined(self) -> None:
        ov = WindowsOverlay(ttl_s=5.0)
        for method in ("cursor", "underline", "text_bubble", "badge", "path", "move_cursor_smooth", "clear", "stop"):
            self.assertTrue(callable(getattr(ov, method)))
        self.assertEqual(AssistantSettings().cursor_speed, 1.0)

    def test_cursor_smooth_move_and_takeover_filter_ignores_tagged_move(self) -> None:
        ov = FakeOverlay()
        pts = ov.move_cursor_smooth(10, 20, 110, 220, speed=2.0, steps=5, sleep_fn=lambda _: None)
        self.assertEqual(len(pts), 5)
        self.assertEqual(pts[-1], (110, 220))
        self.assertEqual(ov.shapes[-1].kind, "cursor")

        tf = TakeoverFilter()
        tf.set_task_active(True)
        ev = make_tagged_cursor_event(110, 220)
        self.assertEqual(ev["extra_info"], AGENT_INJECTED_TAG)
        self.assertFalse(tf.is_human_mouse(**ev))

    def test_all_new_shapes_respect_password_exclusion_and_clear_on_stop(self) -> None:
        ov = FakeOverlay()
        ov.set_excluded_rects([(100, 100, 300, 140)])

        # Over password field -> blocked
        ov.cursor(150, 115, "Agent")
        ov.underline(110, 120, 80, "secret")
        ov.text_bubble(110, 110, "password bubble")
        ov.badge(120, 120, 1, "step")
        ov.path([(110, 110), (200, 120)], "p")
        self.assertEqual(ov.shapes, [])

        # Outside password field -> recorded
        ov.cursor(400, 400, "Agent")
        ov.underline(400, 420, 90, "here")
        ov.text_bubble(400, 440, "Click Save")
        ov.badge(450, 400, 2, "Save")
        ov.path([(400, 400), (460, 460)], "route")
        self.assertEqual(len(ov.shapes), 5)

        ov.stop()
        self.assertEqual(ov.shapes, [])

    def test_show_me_where_to_change_chart_type_at_150_dpi(self) -> None:
        self.assertEqual(parse_where_is_intent("show me where to change chart type"), "change chart type")
        self.assertEqual(parse_where_is_intent("where is the Save button?"), "Save")

        # Simulate 150% DPI monitor (144 DPI)
        mon = MonitorInfo(id="primary", origin_x=0, origin_y=0, width=2560, height=1440, dpi=144)
        mapper = CoordinateMapper(mon)
        sx, sy = mapper.logical_to_physical(600, 120)
        rect = (sx, sy, sx + 180, sy + 48)
        obs = build_observation(
            window_title="Spreadsheet",
            process_name="excel.exe",
            elements=[
                UIAElementRecord(1, "Button", "Change Chart Type", rect, automation_id="btn_chart_type"),
                UIAElementRecord(2, "Edit", "Password", (10, 10, 150, 40), secure=True),
            ],
            metrics=ScreenMetrics(dpi=144, scale=1.5),
        )
        ov = FakeOverlay()
        res = highlight_target_for_query(ov, obs, "show me where to change chart type", mode="guide")
        self.assertTrue(res["ok"])
        self.assertTrue(res["found"])
        self.assertEqual(res["strategy"], "name_role")
        self.assertEqual(res["rect"], rect)
        self.assertEqual(len(ov.shapes), 1)
        self.assertEqual(ov.shapes[0].kind, "highlight")

        # Stop clears overlay immediately
        ov.stop()
        self.assertEqual(ov.shapes, [])

        # annotate tool rejects non-guide mode
        denied = annotate(ov, "point", x=10, y=10, mode="drive")
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"], "annotate_requires_guide_mode")


if __name__ == "__main__":
    unittest.main()
