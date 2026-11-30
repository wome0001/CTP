import json
from pathlib import Path
from queue import Full
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ctp import CtpConfig, Channel, CtpError, RequestRejected, ResponseError
from ctp.client import copy_value, make_spi
from ctp_native import thosttraderapi as td, thostmduserapi as md


class FakeAPI:
    def __init__(self):
        self.code = 0
        self.requests = []
        self.release_count = 0

    def ReqQryInstrument(self, pQryInstrument: "CThostFtdcQryInstrumentField", nRequestID: "int"):
        self.requests.append((pQryInstrument, nRequestID))
        return self.code

    def ReqOrderInsert(self, pInputOrder: "CThostFtdcInputOrderField", nRequestID: "int"):
        return self.code

    def ReqUserLogin(self, pReqUserLoginField: "CThostFtdcReqUserLoginField", nRequestID: "int"):
        self.requests.append((pReqUserLoginField, nRequestID))
        return self.code

    def RegisterSpi(self, spi):
        pass

    def Release(self):
        self.release_count += 1


def config(environment="simnow"):
    return CtpConfig(environment, "9999", "dummy", "dummy", "tcp://127.0.0.1:1", "tcp://127.0.0.1:2")


class CoreTests(unittest.TestCase):
    def channel(self, *, publish=None):
        events = []
        ch = Channel("td", td, config(), publish or events.append, auto_login=False)
        ch.api = FakeAPI()
        ch.ready.set()
        ch.state = "ready"
        return ch, events

    def response(self, ch, rid, *, last=True, error=None):
        data = td.CThostFtdcInstrumentField()
        data.InstrumentID = "rb2701"
        ch.on_callback("OnRspQryInstrument", {"pInstrument": data, "pRspInfo": error,
                                           "nRequestID": rid, "bIsLast": last})
        return data

    def test_all_sdk_callbacks_have_overrides(self):
        for kind, module, base in (("td", td, td.CThostFtdcTraderSpi), ("md", md, md.CThostFtdcMdSpi)):
            ch = Channel(kind, module, config(), lambda e: None)
            spi = make_spi(base, ch)
            expected = {n for n in dir(base) if n.startswith("On")}
            self.assertEqual(expected, {n for n in vars(type(spi)) if n.startswith("On")})

    def test_multisegment_query_copies_native_memory(self):
        ch, events = self.channel()
        req = ch.request("ReqQryInstrument", {"InstrumentID": "rb2701"})
        native = self.response(ch, req.request_id, last=False)
        native.InstrumentID = "changed"
        self.assertFalse(req.done.is_set())
        self.response(ch, req.request_id)
        rows = req.wait(0.01)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["pInstrument"]["InstrumentID"], "rb2701")
        self.assertEqual(events[0].data["pInstrument"]["InstrumentID"], "rb2701")

    def test_zero_records_query_completes(self):
        ch, _ = self.channel()
        req = ch.request("ReqQryInstrument")
        ch.on_callback("OnRspQryInstrument", {"pInstrument": None, "pRspInfo": None,
                       "nRequestID": req.request_id, "bIsLast": True})
        self.assertIsNone(req.wait(0.1)[0]["pInstrument"])

    def test_native_reject_removes_pending(self):
        ch, _ = self.channel()
        ch.api.code = -3
        with self.assertRaises(RequestRejected) as ctx:
            ch.request("ReqQryInstrument")
        self.assertEqual(ctx.exception.code, -3)
        self.assertFalse(ch._pending)

    def test_response_error_is_not_success(self):
        ch, _ = self.channel()
        req = ch.request("ReqQryInstrument")
        error = td.CThostFtdcRspInfoField()
        error.ErrorID = 7
        error.ErrorMsg = "error"
        self.response(ch, req.request_id, error=error)
        with self.assertRaises(ResponseError):
            req.wait(0.1)

    def test_timeout_late_response_remains_event(self):
        ch, events = self.channel()
        req = ch.request("ReqQryInstrument")
        with self.assertRaises(TimeoutError):
            req.wait(0.001)
        self.assertFalse(ch._pending)
        self.response(ch, req.request_id)
        self.assertEqual(events[-1].name, "OnRspQryInstrument")

    def test_disconnect_invalidates_pending_and_readiness(self):
        ch, _ = self.channel()
        req = ch.request("ReqQryInstrument")
        ch.on_callback("OnFrontDisconnected", {"nReason": 4097})
        self.assertFalse(ch.ready.is_set())
        with self.assertRaises(CtpError):
            req.wait(0.1)
        with self.assertRaises(CtpError):
            ch.request("ReqOrderInsert")

    def test_successful_order_submission_is_not_fill(self):
        ch, _ = self.channel()
        req = ch.request("ReqOrderInsert", {"InstrumentID": "rb2701"})
        with self.assertRaises(CtpError):
            req.wait(0.1)
        self.assertEqual(req.responses, [])

    def test_close_is_idempotent_and_wakes_waiters(self):
        ch, _ = self.channel()
        api = ch.api
        req = ch.request("ReqQryInstrument")
        ch.close()
        ch.close()
        self.assertEqual(api.release_count, 1)
        with self.assertRaises(CtpError):
            req.wait(0.1)

    def test_field_unknown_name_is_rejected(self):
        ch, _ = self.channel()
        with self.assertRaises(ValueError):
            ch.field("CThostFtdcInputOrderField", {"Limitprice": 1})

    def test_fixed_text_encoding_and_capacity(self):
        row = td.CThostFtdcInstrumentField()
        for text in ("rb2701", "测试合约"):
            row.InstrumentName = text
            self.assertEqual(row.InstrumentName, text)
        for text in ("a" * 1000, "a\x00b", "测" * 20):
            with self.assertRaises(ValueError):
                row.InstrumentName = text

    def test_char_and_settlement_bytes(self):
        order = td.CThostFtdcInputOrderField()
        order.Direction = td.THOST_FTDC_D_Buy
        self.assertEqual(copy_value(order)["Direction"], td.THOST_FTDC_D_Buy)
        report = td.CThostFtdcSettlementInfoField()
        report.Content = "中文结算"
        self.assertEqual(report.Content, "中文结算".encode("gb18030"))

    def test_query_rate_limit(self):
        ch, _ = self.channel()
        ch.request("ReqQryInstrument")
        with self.assertRaises(CtpError):
            ch.request("ReqQryInstrument")

    def test_request_ids_unique_under_concurrency(self):
        ch, _ = self.channel()
        ids = []
        threads = [threading.Thread(target=lambda: ids.append(ch.request("ReqOrderInsert").request_id)) for _ in range(25)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(set(ids)), 25)

    def test_failed_login_surfaces_without_timeout(self):
        ch, _ = self.channel()
        ch.ready.clear()
        error = td.CThostFtdcRspInfoField()
        error.ErrorID = 3
        error.ErrorMsg = "Login rejected"
        ch.on_callback("OnRspUserLogin", {"pRspUserLogin": None, "pRspInfo": error,
                       "nRequestID": 1, "bIsLast": True})
        with self.assertRaises(ResponseError):
            ch.wait_ready(0.01)

    def test_callback_failure_is_fatal(self):
        def overflow(event):
            raise Full()
        ch, _ = self.channel(publish=overflow)
        ch.on_callback("OnFrontConnected", {})
        self.assertEqual(ch.state, "failed")
        with self.assertRaises(CtpError):
            ch.request("ReqOrderInsert")

    def test_no_wait_or_release_inside_callback(self):
        ch, _ = self.channel()
        req = ch.request("ReqQryInstrument")
        ch._local.callback = True
        with self.assertRaises(CtpError):
            req.wait(0.01)
        with self.assertRaises(CtpError):
            ch.close()

    def test_environment_isolation_and_alias_loading(self):
        a, b = config("simnow"), config("production")
        self.assertNotEqual(a.flow_directory, b.flow_directory)
        self.assertNotIn("dummy", repr(a))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fake.json"
            path.write_text(json.dumps({"用户名": "dummy", "密码": "dummy", "经纪商代码": "9999",
                "交易服务器": "tcp://127.0.0.1:1", "行情服务器": "tcp://127.0.0.1:2",
                "产品名称": "test", "授权编码": "test"}), encoding="utf-8")
            c = CtpConfig.load(path, environment="simnow")
            self.assertEqual(c.app_id, "test")
            self.assertTrue(c.flow_directory.is_relative_to(Path(folder)))

    def test_environment_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fake.json"
            path.write_text('{"environment":"production"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                CtpConfig.load(path, environment="simnow")

    def test_bank_transaction_codes_are_strings(self):
        self.assertEqual(td.THOST_FTDC_VTC_BankBankToFuture, "102001")

    def test_sdk_pointer_types_are_isolated_between_md_and_td(self):
        wrong_role = md.CThostFtdcReqUserLoginField()
        with self.assertRaises(TypeError):
            td._thosttraderapi.CThostFtdcReqUserLoginField_UserID_get(wrong_role)

    def test_full_width_combination_flags_do_not_read_adjacent_fields(self):
        order = td.CThostFtdcInputOrderField()
        order.CombOffsetFlag = "01230"
        order.CombHedgeFlag = "12341"
        self.assertEqual(order.CombOffsetFlag, "01230")
        self.assertEqual(order.CombHedgeFlag, "12341")
        with self.assertRaises(ValueError):
            order.CombOffsetFlag = "000000"

    def test_unrelated_response_with_same_id_cannot_complete_query(self):
        ch, _ = self.channel()
        req = ch.request("ReqQryInstrument")
        ch.on_callback("OnRspSubMarketData", {"pSpecificInstrument": None, "pRspInfo": None,
                                             "nRequestID": req.request_id, "bIsLast": True})
        self.assertFalse(req.done.is_set())
        self.response(ch, req.request_id)
        self.assertEqual(len(req.wait(0.1)), 1)


if __name__ == "__main__":
    unittest.main()
