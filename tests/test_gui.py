"""真实 PyQt 控件离线测试，所有连接使用 fake，禁止调用任何账户配置。"""
import importlib.util
import os
from pathlib import Path
from queue import Queue
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
HAS_QT = importlib.util.find_spec("PyQt6") is not None
if HAS_QT:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    import gui
    from ctp import Event


class FakeChannel:
    def __init__(self):
        self.state = "ready"
        self.calls = []

    def wait_ready(self, timeout):
        return {}

    def subscribe(self, instruments, **kwargs):
        self.calls.append((instruments, kwargs))
        return 0


class FakeClient:
    def __init__(self, _):
        self.td, self.md = FakeChannel(), FakeChannel()
        self.events = Queue()
        self.closed = False

    def start(self):
        return self

    def close(self):
        self.closed = True
        self.td.state = self.md.state = "closed"


@unittest.skipUnless(HAS_QT, "Optional PyQt6 is not installed; headless CLI remains testable")
class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = gui.MainWindow()
        self.dialog = mock.patch.object(gui.QMessageBox, "warning")
        self.dialog.start()
        self.addCleanup(self.dialog.stop)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertTrue(predicate())

    def tearDown(self):
        self.window.close()
        self.wait_for(lambda: not self.window._busy and self.window.client is None)
        self.app.processEvents()

    def test_startup_does_not_connect(self):
        self.assertIsNone(self.window.client)
        self.assertTrue(self.window.connect_button.isEnabled())
        self.assertFalse(self.window.disconnect_button.isEnabled())

    def test_background_job_runs_outside_gui_thread(self):
        result = []
        self.window._submit(threading.get_ident, result.append)
        self.wait_for(lambda: bool(result))
        self.assertNotEqual(result[0], threading.get_ident())

    def test_fake_connect_and_disconnect(self):
        with mock.patch.object(gui.CtpConfig, "load", return_value=object()), mock.patch.object(gui, "CtpClient", FakeClient):
            self.window._connect()
            self.wait_for(lambda: self.window.client is not None)
        client = self.window.client
        self.window._disconnect()
        self.wait_for(lambda: self.window.client is None)
        self.assertTrue(client.closed)

    def test_invalid_json_sends_nothing(self):
        self.window.client = FakeClient(None)
        self.window.fields.setPlainText("invalid json")
        self.window._send()
        self.assertIn("参数", self.window.log.toPlainText())

    def test_async_order_is_not_awaited_as_a_fill(self):
        self.window.client = FakeClient(None)
        ticket = mock.Mock(request_id=9, expects_response=False)
        self.window.client.td.request = mock.Mock(return_value=ticket)
        self.window.method.setText("ReqOrderInsert")
        self.window._send()
        self.wait_for(lambda: not self.window._busy)
        ticket.wait.assert_not_called()
        self.assertIn("异步回报", self.window.log.toPlainText())

    def test_trade_error_is_visible_without_echoing_private_fields(self):
        self.window.client = FakeClient(None)
        self.window.client.events.put(Event("td", "OnErrRtnOrderAction", {"pRspInfo": {"ErrorID": 26, "ErrorMsg": "private-placeholder"}}))
        self.window._poll()
        text = self.window.log.toPlainText()
        self.assertIn("撤单", text)
        self.assertNotIn("private-placeholder", text)


if __name__ == "__main__":
    unittest.main()
