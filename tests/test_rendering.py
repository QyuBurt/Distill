"""Renderer selection, failure recovery, library freshness and optional live GPU checks."""
from __future__ import annotations

import gc
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from distill import games as gm
from tests.test_attract_ui import FakeProvider, HAVE_QT


class Library(unittest.TestCase):
    def test_view_snapshot_rechecks_writes_and_search(self):
        with tempfile.TemporaryDirectory() as folder:
            store = gm.GameStore(Path(folder) / "fixture.db")
            try:
                with store._db() as db:
                    db.execute("INSERT INTO games(id,title,system,path) VALUES('1','Orion','Test','a.bin')")
                self.assertEqual(store.games(for_view=True)[0].title, "Orion")
                self.assertFalse(store.games(query="different", for_view=True))
                store.update_details("1", rating=4)
                self.assertEqual(store.games(for_view=True)[0].rating, 4)
                other = sqlite3.connect(str(store.path))
                try:
                    other.execute("UPDATE games SET title='Changed'")
                    other.commit()
                finally:
                    other.close()
                self.assertEqual(store.games(query="chan", for_view=True)[0].title, "Changed")
                store.games()[0].title = "temporary"
                self.assertEqual(store.games(for_view=True)[0].title, "Changed")
            finally:
                store.close()


@unittest.skipUnless(HAVE_QT, "needs Qt")
class Rendering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def window(self, provider=None, **options):
        from distill.ui.attract import AttractWindow
        win = AttractWindow(provider or FakeProvider(), **options)
        self.addCleanup(win.finish)
        self.results = []
        win.finished.connect(lambda *args: self.results.append(args))
        return win

    def test_small_backdrop_stays_native_and_centre_cropped_on_quick(self):
        from PySide6.QtGui import QColor, QImage
        from distill.ui.attract import _cover_fill

        image = QImage(96, 36, QImage.Format.Format_RGB32)
        image.fill(QColor("red"))
        image.setPixelColor(16, 0, QColor("blue"))
        with patch("distill.ui.attract._read", return_value=image):
            native = _cover_fill(None, 640, 360, native=True)
            self.assertEqual(native.size().toTuple(), (64, 36))
            self.assertEqual(native.pixelColor(0, 0), QColor("blue"))
            self.assertEqual(_cover_fill(None, 640, 360).size().toTuple(), (640, 360))
            self.assertEqual(_cover_fill(None, 32, 18, native=True).size().toTuple(), (32, 18))

    def test_album_placeholder_has_one_animation_and_keeps_its_shape(self):
        from distill.ui.albumview import SkeletonTile, TILE_H, TILE_W
        from distill.ui.shimmer import Shimmer
        from distill.ui.motion import Motion

        for circle in (False, True):
            tile = SkeletonTile(2, circle)
            self.addCleanup(tile.deleteLater)
            self.assertEqual(tile.size().toTuple(), (TILE_W, TILE_H))
            self.assertEqual(tile.findChildren(Shimmer), [])
            with patch.object(Motion, "reduce", True):
                tile.show()
                self.assertFalse(tile._joined)
                self.assertFalse(tile.grab().isNull())
                tile.hide()
            with patch.object(Motion, "reduce", False):
                tile.show()
                self.assertTrue(tile._joined)
                tile.hide()
                self.assertFalse(tile._joined)

    def test_missing_module_and_forced_widgets(self):
        for mode in ("quick", "widgets"):
            with patch.dict(os.environ, DISTILL_RENDERER=mode), patch.dict(sys.modules, {"distill.ui.attract_quick": None}):
                win = self.window()
                self.assertTrue(win.begin())
                self.assertIsNone(win._quick)
                self.assertTrue(win.isVisible())
                win.finish("exit")
                win.finish("open")
                self.assertEqual(len(self.results), 1)

    def test_skip_does_not_wait_for_file_scan(self):
        provider = FakeProvider()
        release = threading.Event()

        def split(gid):
            return provider.facts(gid), lambda: release.wait(3)

        provider.facts_split = split
        win = self.window(provider)
        self.addCleanup(release.set)
        win.begin()
        win._advance()
        self.assertEqual(win._cur.facts.game_id, "a")
        self.assertIsNotNone(win._cur.pending)
        self.assertFalse(win._cur.pending[1].done())
        release.set()
        win._cur.pending[1].result(timeout=1)
        win._tick()
        self.assertIsNone(win._cur.pending)

    def test_table_roles_and_selection_follow_ids(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QWidget
        from distill.ui.games_page import GamesMixin
        from distill.ui.theme import T

        class Host(QWidget, GamesMixin):
            def _gm_selection_changed(self):
                pass

        win = Host()
        self.addCleanup(win.deleteLater)
        win._gm_init()
        win.gm_table = win._gm_build_table()
        self.addCleanup(win.gm_table.deleteLater)
        win._gm_view = "list"
        rows = [gm.Game(str(i), f"Game {i:03d}", "Test", f"{i}.bin", rating=i % 5) for i in range(200)]
        win._gm_by_id = {g.id: g for g in rows}
        win._gm_selected = {"12", "13", "48"}
        win._gm_missing = {"12"}
        win._gm_groups = {"12": rows[12:14]}
        win.gm_table.resize(1200, 600)
        win.gm_table.show()
        win._gm_fill_table(rows)
        self.app.processEvents()
        win.gm_table.verticalScrollBar().setValue(330)
        model = win.gm_table.model()
        self.assertEqual(model.index(12, 0).data(Qt.ItemDataRole.ForegroundRole), T.disabled_fg)
        self.assertIn("2 versions", model.index(12, 0).data(Qt.ItemDataRole.ToolTipRole))
        for key in gm.LIST_COLUMNS:
            for desc in (True, False):
                win._gm_col = key, desc
                win._gm_fill_table(rows)
                self.assertEqual(win._gm_shown_ids(), [r.id for r in gm.sort_by_column(rows, key, desc)])
                self.assertEqual({win._gm_row_id(i.row()) for i in win.gm_table.selectionModel().selectedRows()}, {"12", "13", "48"})
                self.assertEqual(win.gm_table.verticalScrollBar().value(), 330)
        win._gm_missing.clear()
        self.assertEqual(model.index(model.by_id["12"], 0).data(Qt.ItemDataRole.ForegroundRole), T.fg)

    def test_native_window_close_finishes_once(self):
        win = self.window()
        win.begin()
        win.close()
        win.finish()
        self.assertEqual(len(self.results), 1)
        self.assertFalse(win._timer.isActive())
        self.assertFalse(win._pad_timer.isActive())
        self.assertFalse(win._views)

    def test_cover_loader_drops_obsolete_results_and_bounds_queue(self):
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QWidget
        from distill.ui import recomp_page as grid

        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        received = []
        loader = grid.CoverLoader(parent, lambda g, key, pix, settled: received.append((g.id, key, pix, settled)))
        self.addCleanup(parent._cover_workers.shutdown, wait=True)
        loader.MAX_PENDING = 2
        games = [gm.Game(str(i), f"Game {i}", "Saturn", "file") for i in range(3)]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cover.png"
            image = QImage(40, 80, QImage.Format.Format_RGB32)
            image.fill(0x123456)
            self.assertTrue(image.save(str(path)))
            with patch.object(grid.rc, "cached_cover", return_value=path), patch.object(grid.rc, "cover_settled", return_value=True):
                for game in games:
                    dropped = loader.request(game, gm.shim(game), "old", 1.5)
                self.assertEqual(dropped, "0")
                loader.discard("1")
                loader.request(games[1], gm.shim(games[1]), "new", 1.5)
                parent._cover_workers.shutdown(wait=True)
                self.assertFalse(received)  # queued until the main thread runs
                self.app.processEvents()
        self.assertEqual({(gid, key) for gid, key, _, _ in received}, {("2", "old"), ("1", "new")})
        self.assertTrue(all(ok and pix.devicePixelRatioF() == 1.5 for _, _, pix, ok in received))

    def test_cover_worker_delivers_scaled_image_or_null(self):
        import queue
        from types import SimpleNamespace
        from PySide6.QtCore import QByteArray, QBuffer, QIODevice
        from PySide6.QtGui import QImage
        from distill.ui.soundtrack_page import ART_PIXELS, SoundtrackMixin

        raw = QByteArray()
        buf = QBuffer(raw)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        image = QImage(2 * ART_PIXELS, ART_PIXELS, QImage.Format.Format_RGB32)
        image.fill(0x123456)
        self.assertTrue(image.save(buf, "PNG"))
        buf.close()
        host = SimpleNamespace(_st_covers={"cover": bytes(raw), "bad": b"bad"}, ui_q=queue.Queue())
        for url in ("cover", "bad"):
            worker = threading.Thread(target=SoundtrackMixin._st_art_worker, args=(host, url))
            worker.start()
            worker.join(3)
            kind, key, img = host.ui_q.get_nowait()
            self.assertEqual((kind, key), ("st_art", url))
            self.assertEqual(img.width(), ART_PIXELS if url == "cover" else 0)

    def test_hidden_page_does_not_force_scroll_height(self):
        from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
        from distill.ui.widgets import SizedStack

        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        stack = SizedStack()
        layout = QVBoxLayout(parent)
        layout.addWidget(stack)
        pages = []
        for words in (500, 5):
            label = QLabel("word " * words)
            label.setWordWrap(True)
            page = QWidget()
            QVBoxLayout(page).addWidget(label)
            stack.addWidget(page)
            pages.append(page)
        stack.setCurrentWidget(pages[0])
        high = layout.heightForWidth(400)
        stack.setCurrentWidget(pages[1])
        self.assertLess(layout.heightForWidth(400), high // 2)

    @unittest.skipUnless(os.getenv("DISTILL_TEST_GPU") == "1" and os.getenv("DISTILL_TEST_VIDEO"),
                         "requires a hardware-backed desktop and a local test clip")
    def test_rapid_video_skip_fallback_and_close(self):
        from PySide6.QtCore import QEventLoop, QTimer
        from distill import attractmath as am

        def spin(ms):
            loop = QEventLoop()
            QTimer.singleShot(ms, loop.quit)
            loop.exec()

        class Provider(FakeProvider):
            def facts(self, gid):
                facts = super().facts(gid)
                facts.video = Path(os.environ["DISTILL_TEST_VIDEO"]).resolve()
                return facts

        games = [am.Scene("game", "Sega Saturn", key) for key in ("a", "b", "c", "d")]
        with patch.dict(os.environ, DISTILL_RENDERER="quick"):
            win = self.window(Provider(games), power=lambda: False)
            self.assertTrue(win.begin())
            spin(900)
            self.assertTrue(win._video_ready)
            win._advance()
            win._advance()
            current = win._video[0]
            win._fallback("test recovery before new decoder opens")
            spin(900)
            self.assertIs(win._video[0], current)
            self.assertGreater(current.position(), 0)
            self.assertIsNotNone(win._frame)
            win.finish()
            spin(160)
            self.assertEqual(len(self.results), 1)
            win = self.window(Provider(games), power=lambda: False)
            win.begin()
            spin(660)
            win._advance()
            win.finish()
            spin(240)
            self.assertIsNone(win._video)
            self.assertEqual(len(self.results), 1)

    @unittest.skipUnless(os.getenv("DISTILL_TEST_GPU") == "1", "requires a hardware-backed desktop")
    def test_live_graphics_input_power_and_loss(self):
        from PySide6.QtCore import QEventLoop, QTimer, Qt
        from PySide6.QtTest import QTest

        def spin(ms):
            loop = QEventLoop()
            QTimer.singleShot(ms, loop.quit)
            loop.exec()

        now = [10.]
        battery = [False]
        with patch.dict(os.environ, DISTILL_RENDERER="quick"):
            win = self.window(clock=lambda: now[0], power=lambda: battery[0], pad=lambda: (0, 0))
            win.begin()
            spin(400)
            q = win._quick
            self.assertIsNotNone(q)
            self.assertTrue(q.backend)
            self.assertFalse(q.grabWindow().isNull())
            now[0] += 6.
            battery[0] = True
            win._tick()
            self.assertAlmostEqual(win._pacer.period, 1 / 30)
            self.assertFalse(q.root.property("playing"))
            battery[0] = False
            now[0] += 6.
            win._tick()
            self.assertTrue(q.root.property("playing"))
            self.assertFalse(win._timer.isActive())
            win._advance()
            spin(120)
            q._error(None, "simulated device loss")
            self.assertIsNone(win._quick)
            self.assertTrue(win.isVisible())
            QTest.keyClick(win, Qt.Key.Key_Return)
            self.assertEqual(self.results, [("open", "a", "Sega Saturn")])
            win = self.window()
            win.begin()
            spin(180)
            win._advance()
            QTest.keyClick(win._quick, Qt.Key.Key_P)
            self.assertEqual(self.results, [("play", "a", "Sega Saturn")])
            spin(100)
            gc.collect()
