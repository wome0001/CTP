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

    def test_market_tick_and_order_callback_are_displayed(self):
        self.window.client = FakeClient(None)
        self.window.client.events.put(Event("md", "OnRtnDepthMarketData", {"pDepthMarketData": {
            "InstrumentID": "m2701", "LastPrice": 3210, "BidPrice1": 3209, "AskPrice1": 3211}}))
        self.window.client.events.put(Event("td", "OnRtnOrder", {"pOrder": {
            "InstrumentID": "m2701", "ExchangeID": "DCE", "OrderRef": "42", "FrontID": 1,
            "SessionID": 2, "OrderStatus": "3", "OrderSysID": "123", "VolumeTotalOriginal": 1}}))
        self.window._poll()
        self.assertEqual(self.window.market_table.item(0, 0).text(), "m2701")
        self.assertEqual(self.window.market_table.item(0, 2).text(), "3210")
        self.assertEqual(self.window.orders_table.item(0, 8).text(), "未成交（可撤）")

    def test_order_and_cancel_send_correct_fields_after_confirmation(self):
        from types import SimpleNamespace
        client = FakeClient(None)
        client.config = SimpleNamespace(broker_id="broker", user_id="user")
        client.td._lock = threading.RLock()
        client.td.ready = threading.Event()
        client.td.ready.set()
        client.td.login = {"FrontID": 1, "SessionID": 2, "TradingDay": "20261201", "MaxOrderRef": "12"}
        client.td.request = mock.Mock(return_value=mock.Mock(request_id=1))
        self.window.client = client
        self.window.trade_instrument.setText("m2701")
        self.window.exchange.setCurrentText("DCE")
        self.window.offset.setCurrentIndex(2)
        with mock.patch.object(gui.QMessageBox, "question", return_value=gui.QMessageBox.StandardButton.Yes):
            self.window._place_order()
            self.wait_for(lambda: not self.window._busy)
            args, kwargs = client.td.request.call_args
            self.assertEqual(args[0], "ReqOrderInsert")
            self.assertEqual(args[1]["CombOffsetFlag"], "3")
            self.assertEqual(args[1]["Direction"], "0")
            self.assertFalse(kwargs["expect_response"])
            self.window._display_event(Event("td", "OnRtnOrder", {"pOrder": {
                "InstrumentID": "m2701", "ExchangeID": "DCE", "OrderRef": args[1]["OrderRef"],
                "FrontID": 1, "SessionID": 2, "OrderStatus": "3", "OrderSysID": "123"}}))
            self.window.orders_table.selectRow(0)
            self.window._cancel_order()
            self.wait_for(lambda: not self.window._busy)
            args, kwargs = client.td.request.call_args
            self.assertEqual(args[0], "ReqOrderAction")
            self.assertEqual(args[1]["OrderSysID"], "123")
            self.assertFalse(kwargs["expect_response"])

    def test_disconnect_removes_stale_cancel_targets(self):
        self.window.client = FakeClient(None)
        self.window._display_event(Event("td", "OnRtnOrder", {"pOrder": {"InstrumentID": "m2701", "OrderRef": "2"}}))
        self.window._display_event(Event("td", "OnFrontDisconnected", {}))
        self.assertEqual(self.window.orders_table.rowCount(), 0)
        self.assertEqual(self.window._orders, {})

    def test_cancel_requires_exchange_confirmed_order(self):
        client = FakeClient(None)
        client.td.request = mock.Mock()
        self.window.client = client
        self.window._display_event(Event("td", "OnRtnOrder", {"pOrder": {"InstrumentID": "m2701", "OrderRef": "2", "OrderStatus": "3"}}))
        self.window.orders_table.selectRow(0)
        self.window._cancel_order()
        client.td.request.assert_not_called()

    def test_stale_query_cannot_reopen_terminal_order(self):
        self.window.client = FakeClient(None)
        order = {"InstrumentID": "m2701", "ExchangeID": "DCE", "OrderRef": "2", "FrontID": 1,
                 "SessionID": 2, "OrderStatus": "0", "VolumeTraded": 1, "OrderSysID": "123"}
        self.window._display_event(Event("td", "OnRtnOrder", {"pOrder": order}))
        self.window._display_event(Event("td", "OnRspQryOrder", {"pOrder": {**order, "OrderStatus": "3", "VolumeTraded": 0}}))
        self.assertEqual(self.window.orders_table.item(0, 8).text(), "状态冲突，请核对")
        self.window.orders_table.selectRow(0)
        self.window._cancel_order()
        self.assertEqual(self.window._orders[(1, 2, "2")]["OrderStatus"], "0")

    def test_trade_query_deduplicates_and_disconnect_clears_market(self):
        self.window.client = FakeClient(None)
        trade = {"TradingDay": "20261201", "ExchangeID": "DCE", "TradeID": "123", "InstrumentID": "m2701"}
        self.window._display_event(Event("td", "OnRtnTrade", {"pTrade": trade}))
        self.window._display_event(Event("td", "OnRspQryTrade", {"pTrade": trade}))
        self.assertEqual(self.window.trades_table.rowCount(), 1)
        self.window._display_event(Event("md", "OnRtnDepthMarketData", {"pDepthMarketData": {"InstrumentID": "m2701", "ExchangeID": "DCE"}}))
        self.window._select_market(0, 0)
        self.assertEqual(self.window.exchange.currentText(), "DCE")
        self.window._display_event(Event("md", "OnFrontDisconnected", {}))
        self.assertEqual(self.window.market_table.rowCount(), 0)

    def test_rejected_order_is_not_shown_as_canceled(self):
        self.window.client = FakeClient(None)
        self.window._display_event(Event("td", "OnRtnOrder", {"pOrder": {"InstrumentID": "m2701", "OrderRef": "5", "OrderStatus": "5", "OrderSubmitStatus": "4"}}))
        self.assertEqual(self.window.orders_table.item(0, 8).text(), "报单被拒绝")
        self.window.client.events.put(Event("td", "OnErrRtnOrderInsert", {"pInputOrder": {"InstrumentID": "m2701", "OrderRef": "5"}, "pRspInfo": {"ErrorID": 10}}))
        self.window._poll()
        self.assertIn("委托编号=5", self.window.log.toPlainText())


if __name__ == "__main__":
    unittest.main()
