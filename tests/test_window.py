"""Cửa sổ chính: bấm chuột và gõ phím thật lên cửa sổ, xem app nhận được gì."""
import gc
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PIL import ImageTk

import app
import window
from budget import Budget


class FakeApp:
    def __init__(self, **cfg):
        self.cfg = {
            "region": (0, 0, 1919, 946), "ocr_lang": "en-US", "target": "vi", "mode": "overlay", "interval": 700,
            "opacity": 1.0, "show_orig": False, "auto_color": True, "text_color": "game", "custom_color": "#ffe27a",
            "ignore_stats": True, "ignore_words": "", "progressive": True, "reader": "auto", "close_to_tray": True,
            "engine": "online", "load": "light", "theme": "dark",
            "hotkeys": {k: dict(v) for k, v in app.DEFAULT_HOTKEYS.items()}, **cfg}
        self.ocr_langs, self.worker, self.status, self.usage = ["en-US", "ja"], None, "", None
        self.startup, self.downloading, self.model, self.did = False, False, None, []

    def change(self, key, value):
        self.did.append((key, value))
        self.cfg[key] = value

    def missing_model(self):
        return self.model

    def set_hotkeys(self, keys):
        self.did.append(("hotkeys", keys))
        self.cfg["hotkeys"] = keys

    def __getattr__(self, name):
        if name in ("toggle", "select_region", "pick_color", "download_model"):
            return lambda: self.did.append(name)
        raise AttributeError(name)


class WindowCase(unittest.TestCase):
    def open(self, **cfg):
        self.app = FakeApp(**cfg)
        self.root = app.tk.Tk()
        self.addCleanup(self.close)
        self.win = window.MainWindow(self.root, self.app, app._box_colors)
        self.root.update()
        return self.win

    def close(self):
        """Dọn ảnh của cửa sổ ngay tại đây: để luồng quét của test khác dọn thì tkinter treo."""
        self.root.destroy()
        self.root = self.win = None
        gc.collect()

    def spot(self, label):
        c = next((c for c in self.win.controls if c.label == label), None)
        self.assertIsNotNone(c, f"không thấy '{label}' trong {[c.label for c in self.win.controls]}")
        return c

    def click(self, label, at=0.5):
        c = self.spot(label)
        x, y = self.win.u(c.x + c.w * at), self.win.u(c.y + c.h / 2)
        self.win.canvas.event_generate("<Button-1>", x=x, y=y)
        self.win.canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
        self.root.update()

    def key(self, name):
        self.win.canvas.focus_force()
        self.win.canvas.event_generate(f"<{name}>")
        self.root.update()


class ChangeTests(WindowCase):
    def test_every_setting_can_be_changed(self):
        self.open()
        for tab, label, want in (
            ("Dịch", "Máy của bạn", ("engine", "offline")), ("Dịch", "Google", ("engine", "online")),
            ("Dịch", "Dịch dần khi chữ đang chạy", ("progressive", False)),
            ("Dịch", "Bỏ qua số và thông số", ("ignore_stats", False)),
            ("Hiển thị", "Đen trắng", ("text_color", "bw")), ("Hiển thị", "Tự chọn", ("text_color", "custom")),
            ("Hiển thị", "Giống game", ("text_color", "game")), ("Hiển thị", "Nền giống game", ("auto_color", False)),
            ("Hiển thị", "Khung riêng", ("mode", "panel")), ("Hiển thị", "Hiện cả chữ gốc", ("show_orig", True)),
            ("Hiệu năng", "Cân bằng", ("load", "balanced")), ("Hiệu năng", "Nhanh", ("load", "fast")),
            ("Hiệu năng", "Nhẹ", ("load", "light")),
            ("Ứng dụng", "Đóng cửa sổ thì thu xuống khay", ("close_to_tray", False)),
            ("Ứng dụng", "Mở cùng Windows", ("startup", True)), ("Ứng dụng", "Sáng", ("theme", "light")),
        ):
            with self.subTest(label):
                self.click(tab)
                self.click(label)
                self.assertEqual(self.app.did[-1], want)

    def test_dropdowns(self):
        self.open()
        for tab, box, option, want in (("Dịch", "Dịch sang", "日本語", ("target", "ja")),
                                       ("Dịch", "Chữ trong game", "Tiếng Nhật (ja)", ("ocr_lang", "ja")),
                                       ("Hiệu năng", "Bộ đọc chữ", "Windows (nhẹ máy)", ("reader", "windows"))):
            self.click(tab)
            self.click(box)
            self.click(option)
            self.assertEqual(self.app.did[-1], want)
        n = len(self.app.did)
        self.click("Bộ đọc chữ")
        self.key("Escape")
        self.spot("Nhẹ")  # danh sách đã đóng
        self.assertEqual(len(self.app.did), n)

    def test_sliders(self):
        self.open()
        self.click("Hiển thị")
        self.click("Độ đậm", at=0)
        self.assertEqual(self.app.cfg["opacity"], 0.4)
        self.click("Hiệu năng")
        self.click("Quét màn hình mỗi", at=1)
        self.assertEqual(self.app.cfg["interval"], 3000)

    def test_main_buttons(self):
        self.open(text_color="custom")
        self.click("Bắt đầu dịch")
        self.click("Chọn vùng")
        self.click("Hiển thị")
        self.click("Đổi màu")
        self.assertEqual(self.app.did, ["toggle", "select_region", "pick_color"])
        self.app.worker = object()
        self.win.draw()
        self.click("Dừng dịch")
        self.assertEqual(self.app.did[-1], "toggle")

    def test_missing_model_can_be_downloaded(self):
        self.open()
        self.app.model = SimpleNamespace(name="QuickMT", size_mb=200)
        self.win.draw()
        self.click("Tải mô hình QuickMT (200 MB)")
        self.assertEqual(self.app.did, ["download_model"])

    def test_words_to_ignore_survive_redraws(self):
        self.open(ignore_words="Kills")
        self.win.words.focus_force()
        self.win.words.insert("end", ", Accuracy")
        self.win.draw()
        self.win.refresh_status()
        self.assertEqual(self.win.words.get(), "Kills, Accuracy")
        self.win.words.event_generate("<Return>")
        self.root.update()
        self.assertEqual(self.app.did[-1], ("ignore_words", "Kills, Accuracy"))


class KeyboardTests(WindowCase):
    def test_everything_is_reachable_with_tab(self):
        self.open()
        seen = set()
        for _ in range(40):
            self.key("Tab")
            seen.add(self.win.focus)
        self.assertLessEqual({"Bắt đầu dịch", "Chọn vùng", "Hiển thị", "Dịch sang", "Google", "Bỏ qua dòng có từ"}, seen)

    def test_space_and_arrows(self):
        self.open()
        self.win.focus = "Bắt đầu dịch"
        self.key("space")
        self.assertEqual(self.app.did, ["toggle"])
        self.click("Hiệu năng")
        self.win.focus = "Quét màn hình mỗi"
        self.key("Right")
        self.assertEqual(self.app.cfg["interval"], 800)
        self.win.focus = "Bộ đọc chữ"
        for k in ("space", "Down", "Return"):
            self.key(k)
        self.assertEqual(self.app.cfg["reader"], "gpu")


class HotkeyTests(WindowCase):
    def test_reading_a_combination(self):
        read = window.read_hotkey
        self.assertEqual(read(ord("G"), "g", ctrl=True, alt=True), {"mods": 3, "vk": 71, "label": "Ctrl+Alt+G"})
        self.assertEqual(read(0x77, "F8", shift=True), {"mods": 4, "vk": 0x77, "label": "Shift+F8"})
        self.assertIsNone(read(ord("G"), "g"))           # thiếu Ctrl/Alt/Shift/Win
        self.assertIsNone(read(0x11, "Control_L", ctrl=True))  # mới bấm mỗi Ctrl

    def test_new_key_is_saved_and_a_used_one_is_refused(self):
        self.open()
        self.click("Ứng dụng")
        self.click("Phím: Chọn vùng")
        self.assertEqual(self.win.capture, "region")
        self.win.take_hotkey({"mods": 3, "vk": 84, "label": "Ctrl+Alt+T"})  # đang là phím bắt đầu/dừng
        self.assertEqual(self.app.did, [])
        self.assertIn("đang dùng", self.win.key_note)
        self.win.take_hotkey({"mods": 3, "vk": 71, "label": "Ctrl+Alt+G"})
        self.assertEqual(self.app.cfg["hotkeys"]["region"]["label"], "Ctrl+Alt+G")
        self.assertIsNone(self.win.capture)
        self.click("Về mặc định")
        self.assertEqual(self.app.cfg["hotkeys"], app.DEFAULT_HOTKEYS)


class LayoutTests(WindowCase):
    def check(self, where):
        c, k = self.win.canvas, self.win.k
        boxes = [(c.itemcget(i, "text"), c.bbox(i)) for i in c.find_all()
                 if c.type(i) == "text" and c.itemcget(i, "text") and c.itemcget(i, "state") != "hidden"]
        W, H = window.W * k, window.H * k
        for text, (x0, y0, x1, y1) in boxes:
            self.assertTrue(x0 >= 0 and y0 >= 0 and x1 <= W - 12 * k and y1 <= H - 8 * k, f"{where}: '{text}' tràn")
        for i, (a, p) in enumerate(boxes):
            for b, q in boxes[i + 1:]:
                over_x, over_y = min(p[2], q[2]) - max(p[0], q[0]), min(p[3], q[3]) - max(p[1], q[1])
                self.assertFalse(over_x > 2 and over_y > 4, f"{where}: '{a}' đè '{b}'")

    def test_nothing_overlaps_or_overflows(self):
        self.open()
        long = "Google tạm khoá, thử lại sau 1800s • đang dùng Offline (QuickMT) • Phím tắt đã bị app khác dùng: Ctrl+Alt+R"
        for cfg in ({}, dict(engine="offline", text_color="custom", load="balanced", region=None),
                    dict(mode="panel", load="fast", region=(1500, 40, 200, 90))):
            self.app.cfg.update(cfg)
            for running in (None, object()):
                for status in ("", long):
                    self.app.worker, self.app.status, self.app.usage = running, status, (0.021, 0.1)
                    for tab in window.TABS:
                        self.click(tab)
                        self.check(f"{tab} {cfg} {bool(running)}")

    def test_small_window_scales_too(self):
        self.open()
        self.win.k = 1.0
        for tab in window.TABS:
            self.win.tab = tab
            self.win.draw()
            self.root.update()
            self.check(f"100% {tab}")

    def test_old_images_are_freed_at_once(self):
        """Ảnh cũ mà phải chờ bộ dọn rác thì có thể bị huỷ ở luồng quét và làm app treo."""
        self.open()
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)
        for theme in ("light", "dark"):
            self.app.cfg["theme"] = theme
            for tab in window.TABS:
                self.click(tab)
            for value in (0.4, 0.7, 1.0):
                self.app.cfg["opacity"] = value
                self.click("Hiển thị")
        self.win.shapes.clear()
        self.win.draw()
        alive = sum(isinstance(o, ImageTk.PhotoImage) for o in gc.get_objects())
        self.assertEqual(alive, len(self.win.shapes) + 1)  # +1: cảnh xem thử

    def test_hidden_window_draws_nothing(self):
        self.open()
        self.root.withdraw()
        self.root.update()
        before = self.win.canvas.find_all()
        self.app.status = "6 đoạn chữ"
        self.win.draw()
        self.win.refresh_status()
        self.assertEqual(self.win.canvas.find_all(), before)
        self.root.deiconify()
        self.root.update()
        self.assertNotEqual(self.win.canvas.find_all(), before)  # hiện lại thì vẽ bù


class AppTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for owner, name, value in ((app, "CONFIG_PATH", Path(d.name) / "c.json"),
                                   (app.HotkeyThread, "start", lambda s: None), (app.HotkeyThread, "reload", lambda s: None),
                                   (app.App, "_start_tray", lambda s: None)):
            self.addCleanup(setattr, owner, name, getattr(owner, name))
            setattr(owner, name, value)

    def test_real_app_keeps_old_settings_and_saves_new_ones(self):
        app.CONFIG_PATH.write_text(json.dumps({"region": [10, 20, 300, 200], "opacity": 0.4, "interval": 400,
                                               "theme": "hồng"}), encoding="utf-8")
        a = app.App()
        try:
            self.assertEqual((a.cfg["region"], a.cfg["opacity"], a.cfg["theme"]), ((10, 20, 300, 200), 0.4, "dark"))
            a.change("target", "ja")
            a.window._change("theme", "light")
            a.say("Đang tải")
            a.events.put(("usage", 0.02, 0.1))
            a.root.update()
            self.assertEqual(a.window.theme, "light")
        finally:
            a.quit()
            a = None
            gc.collect()
        saved = json.loads(app.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertEqual((saved["target"], saved["theme"], saved["interval"], saved["opacity"]), ("ja", "light", 400, 0.4))


class UsageTests(unittest.TestCase):
    def test_share_of_the_machine(self):
        clock = SimpleNamespace(now=0.0, cpu=0.0, gpu=0.0)
        b = Budget(clock=lambda: clock.now, cpu=lambda: clock.cpu, cores=8)
        for _ in range(20):
            b.pause("light", clock.gpu)
            clock.now, clock.cpu, clock.gpu = clock.now + 0.5, clock.cpu + 0.08, clock.gpu + 0.05
        self.assertAlmostEqual(b.share[0], 0.02, places=3)
        self.assertAlmostEqual(b.share[1], 0.10, places=3)


if __name__ == "__main__":
    unittest.main()
