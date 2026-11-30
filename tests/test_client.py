"""Offline contract tests for the raw CTP facade in ``src/ctp``.

Scope and safety
----------------
* Exercises ``CtpConfig`` and ``Channel`` through the official SWIG structure
  classes (``ctp_native.thosttraderapi`` / ``thostmduserapi``) and a fake native
  API/SPI binding. The fake binding only records calls and returns codes.
* No network access, no real ``CreateFtdc*Api`` call, no ``Init`` call, no
  order, no account operation. No ``connect_*.json``, account configuration or
  runtime directory is read. Configuration files are generated inside a
  temporary directory with obviously fake credentials.
* Pass criteria follow the CTP API contract (header field capacities, OnRsp
  ``bIsLast`` multipart semantics, native return codes, callback-thread rules),
  not the current implementation. A failing test is a finding, not a reason to
  weaken the assertion.
"""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ctp_native import thostmduserapi as MD
from ctp_native import thosttraderapi as TD
from ctp.client import (
    Channel,
    CtpClient,
    CtpError,
    Event,
    RequestRejected,
    ResponseError,
    copy_value,
)
from ctp.config import CtpConfig


def _info(module, error_id=0, message=""):
    """Build a real CThostFtdcRspInfoField with explicit values."""
    info = module.CThostFtdcRspInfoField()
    info.ErrorID = error_id
    info.ErrorMsg = message
    return info


class RecordingPublisher:
    """Collects events; optional hook runs inside the callback thread scope."""

    def __init__(self):
        self.events = []
        self.hook = None

    def __call__(self, event):
        self.events.append(event)
        if self.hook is not None:
            self.hook(event)

    def names(self):
        return [event.name for event in self.events]


# ---------------------------------------------------------------------------
# Fake native binding: same method names, same parameter names and annotations
# as the SWIG bindings, but no C++ object and no I/O.
# ---------------------------------------------------------------------------


class FakeTraderSpi:
    def OnFrontConnected(self):
        pass

    def OnFrontDisconnected(self, nReason):
        pass

    def OnHeartBeatWarning(self, nTimeLapse):
        pass

    def OnRspAuthenticate(self, pRspAuthenticateField, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspUserLogin(self, pRspUserLogin, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspUserLogout(self, pUserLogout, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspSettlementInfoConfirm(self, pSettlementInfoConfirm, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspQryTradingAccount(self, pTradingAccount, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspQryInvestorPosition(self, pInvestorPosition, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspError(self, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRtnOrder(self, pOrder):
        pass

    def OnRtnTrade(self, pTrade):
        pass


class FakeMdSpi:
    def OnFrontConnected(self):
        pass

    def OnFrontDisconnected(self, nReason):
        pass

    def OnHeartBeatWarning(self, nTimeLapse):
        pass

    def OnRspUserLogin(self, pRspUserLogin, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspUserLogout(self, pUserLogout, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspError(self, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspSubMarketData(self, pSpecificInstrument, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspUnSubMarketData(self, pSpecificInstrument, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspSubForQuoteRsp(self, pSpecificInstrument, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRspUnSubForQuoteRsp(self, pSpecificInstrument, pRspInfo, nRequestID, bIsLast):
        pass

    def OnRtnDepthMarketData(self, pDepthMarketData):
        pass

    def OnRtnForQuoteRsp(self, pForQuoteRsp):
        pass


class _FakeApiBase:
    def __init__(self, flow, production_mode):
        self.flow = flow
        self.production_mode = production_mode
        self.calls = []
        self.lifecycle = []
        self.fronts = []
        self.register_spi_calls = []
        self.return_codes = {}
        self.release_count = 0
        self.init_count = 0
        self.spi = None

    def _record(self, method, expected_type, struct, request_id):
        # Strict fake: the facade must build exactly the annotated CTP struct.
        if type(struct) is not expected_type:
            raise AssertionError(
                "%s expects %s, got %s"
                % (method, expected_type.__name__, type(struct).__name__)
            )
        self.calls.append((method, struct, request_id))
        return self.return_codes.get(method, 0)

    def last(self, method):
        for call in reversed(self.calls):
            if call[0] == method:
                return call
        raise AssertionError("no %s call recorded" % method)

    def count(self, method):
        return sum(1 for call in self.calls if call[0] == method)

    def RegisterSpi(self, spi):
        self.register_spi_calls.append(spi)
        self.spi = spi

    def RegisterFront(self, address):
        self.fronts.append(address)
        self.lifecycle.append(("RegisterFront", address))

    def SubscribePrivateTopic(self, resume_type, seq_no=1):
        self.lifecycle.append(("SubscribePrivateTopic", resume_type))

    def SubscribePublicTopic(self, resume_type):
        self.lifecycle.append(("SubscribePublicTopic", resume_type))

    def Init(self):
        self.init_count += 1
        self.lifecycle.append(("Init",))

    def Release(self):
        self.release_count += 1
        self.lifecycle.append(("Release",))

    def Join(self):
        return 0


class FakeTraderApi(_FakeApiBase):
    instances = []
    fail_create = None

    def __init__(self, flow, production_mode):
        super().__init__(flow, production_mode)
        FakeTraderApi.instances.append(self)

    @staticmethod
    def CreateFtdcTraderApi(flow, production_mode=True):
        if FakeTraderApi.fail_create is not None:
            raise FakeTraderApi.fail_create
        return FakeTraderApi(flow, production_mode)

    def GetTradingDay(self):
        return "20261129"

    def ReqAuthenticate(self, pReqAuthenticateField: "CThostFtdcReqAuthenticateField", nRequestID: "int") -> "int":
        return self._record("ReqAuthenticate", TD.CThostFtdcReqAuthenticateField, pReqAuthenticateField, nRequestID)

    def ReqUserLogin(self, pReqUserLoginField: "CThostFtdcReqUserLoginField", nRequestID: "int") -> "int":
        return self._record("ReqUserLogin", TD.CThostFtdcReqUserLoginField, pReqUserLoginField, nRequestID)

    def ReqUserLogout(self, pUserLogout: "CThostFtdcUserLogoutField", nRequestID: "int") -> "int":
        return self._record("ReqUserLogout", TD.CThostFtdcUserLogoutField, pUserLogout, nRequestID)

    def ReqSettlementInfoConfirm(self, pSettlementInfoConfirm: "CThostFtdcSettlementInfoConfirmField", nRequestID: "int") -> "int":
        return self._record(
            "ReqSettlementInfoConfirm",
            TD.CThostFtdcSettlementInfoConfirmField,
            pSettlementInfoConfirm,
            nRequestID,
        )

    def ReqQryTradingAccount(self, pQryTradingAccount: "CThostFtdcQryTradingAccountField", nRequestID: "int") -> "int":
        return self._record(
            "ReqQryTradingAccount",
            TD.CThostFtdcQryTradingAccountField,
            pQryTradingAccount,
            nRequestID,
        )

    def ReqQryInvestorPosition(self, pQryInvestorPosition: "CThostFtdcQryInvestorPositionField", nRequestID: "int") -> "int":
        return self._record(
            "ReqQryInvestorPosition",
            TD.CThostFtdcQryInvestorPositionField,
            pQryInvestorPosition,
            nRequestID,
        )

    def ReqOrderInsert(self, pInputOrder: "CThostFtdcInputOrderField", nRequestID: "int") -> "int":
        return self._record("ReqOrderInsert", TD.CThostFtdcInputOrderField, pInputOrder, nRequestID)

    def ReqCustomThing(self, value: "str", nRequestID: "int") -> "int":
        raise AssertionError("must not be called")

    def ReqCustomRaw(self, value: "str", extra: "int", nRequestID: "int") -> "int":
        raise AssertionError("must not be called")


class FakeMdApi(_FakeApiBase):
    instances = []
    fail_create = None

    def __init__(self, flow, use_udp, use_multicast, production_mode):
        super().__init__(flow, production_mode)
        self.use_udp = use_udp
        self.use_multicast = use_multicast
        self.subscriptions = []
        FakeMdApi.instances.append(self)

    @staticmethod
    def CreateFtdcMdApi(flow, use_udp=False, use_multicast=False, production_mode=True):
        if FakeMdApi.fail_create is not None:
            raise FakeMdApi.fail_create
        return FakeMdApi(flow, use_udp, use_multicast, production_mode)

    def ReqUserLogin(self, pReqUserLoginField: "CThostFtdcReqUserLoginField", nRequestID: "int") -> "int":
        return self._record("ReqUserLogin", MD.CThostFtdcReqUserLoginField, pReqUserLoginField, nRequestID)

    def ReqUserLogout(self, pUserLogout: "CThostFtdcUserLogoutField", nRequestID: "int") -> "int":
        return self._record("ReqUserLogout", MD.CThostFtdcUserLogoutField, pUserLogout, nRequestID)

    def _subscribe(self, method, instruments, count):
        if not all(isinstance(instrument, bytes) for instrument in instruments):
            raise TypeError("native subscriptions require bytes")
        self.calls.append((method, list(instruments), count))
        return self.return_codes.get(method, 0)

    def SubscribeMarketData(self, ppInstrumentID, nCount):
        return self._subscribe("SubscribeMarketData", ppInstrumentID, nCount)

    def UnSubscribeMarketData(self, ppInstrumentID, nCount):
        return self._subscribe("UnSubscribeMarketData", ppInstrumentID, nCount)

    def SubscribeForQuoteRsp(self, ppInstrumentID, nCount):
        return self._subscribe("SubscribeForQuoteRsp", ppInstrumentID, nCount)

    def UnSubscribeForQuoteRsp(self, ppInstrumentID, nCount):
        return self._subscribe("UnSubscribeForQuoteRsp", ppInstrumentID, nCount)


class FakeTdModule:
    CThostFtdcTraderApi = FakeTraderApi
    CThostFtdcTraderSpi = FakeTraderSpi
    THOST_TERT_RESUME = TD.THOST_TERT_RESUME

    def __getattr__(self, name):
        return getattr(TD, name)


class FakeMdModule:
    CThostFtdcMdApi = FakeMdApi
    CThostFtdcMdSpi = FakeMdSpi

    def __getattr__(self, name):
        return getattr(MD, name)


class FacadeTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        FakeTraderApi.instances.clear()
        FakeMdApi.instances.clear()
        FakeTraderApi.fail_create = None
        FakeMdApi.fail_create = None

    # -- fixtures ---------------------------------------------------------
    def config(self, **overrides):
        values = dict(
            environment="simnow",
            broker_id="9999",
            user_id="offline01",
            password="offline-pass",
            td_front="tcp://127.0.0.1:19001",
            md_front="tcp://127.0.0.1:19002",
            flow_root=self.root / "runtime",
        )
        values.update(overrides)
        return CtpConfig(**values)

    def write_json(self, name, payload, *, bom=False):
        path = self.root / name
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        path.write_bytes((b"\xef\xbb\xbf" + data) if bom else data)
        return path

    def channel(self, kind="td", *, config=None, auto_login=True, publisher=None, max_pending=1024):
        config = config or self.config()
        module = FakeTdModule() if kind == "td" else FakeMdModule()
        publisher = publisher or RecordingPublisher()
        channel = Channel(kind, module, config, publisher, auto_login=auto_login, max_pending=max_pending)
        channel.start()
        self.addCleanup(channel.close)
        api = FakeTraderApi.instances[-1] if kind == "td" else FakeMdApi.instances[-1]
        return channel, api

    def bare_channel(self, kind="td", **kwargs):
        config = kwargs.pop("config", None) or self.config()
        module = FakeTdModule() if kind == "td" else FakeMdModule()
        return Channel(kind, module, config, RecordingPublisher(), **kwargs)

    def front(self, channel):
        channel.spi.OnFrontConnected()

    def respond_login(self, channel, api, module=TD):
        call = api.last("ReqUserLogin")
        session = module.CThostFtdcRspUserLoginField()
        session.TradingDay = "20261129"
        session.FrontID = 7
        session.SessionID = 9001
        session.SystemName = "OFFLINE"
        channel.spi.OnRspUserLogin(session, _info(module), call[2], True)
        return call[2]

    def login(self, channel, api, module=TD):
        self.front(channel)
        return self.respond_login(channel, api, module)

    def query_account(self, channel):
        return channel.request(
            "ReqQryTradingAccount",
            {"BrokerID": "9999", "InvestorID": "offline01"},
        )


# ---------------------------------------------------------------------------
# Configuration: environments, bilingual keys, path isolation
# ---------------------------------------------------------------------------


ENGLISH = {
    "environment": "simnow",
    "broker_id": "9999",
    "user_id": "offline01",
    "password": "offline-pass",
    "td_front": "tcp://127.0.0.1:19001",
    "md_front": "tcp://127.0.0.1:19002",
    "flow_root": "runtime",
}

CHINESE = {
    "environment": "production",
    "经纪商代码": "9999",
    "用户名": "offline02",
    "密码": "中文口令-01",
    "交易服务器": "tcp://127.0.0.1:19011",
    "行情服务器": "tcp://127.0.0.1:19012",
    "产品名称": "offlineapp",
    "授权编码": "offlineauthcode",
    "flow_root": "flows",
}


class ConfigEnvironmentTests(FacadeTestCase):
    def test_english_config_loads_for_simnow(self):
        path = self.write_json("simnow.json", ENGLISH)
        config = CtpConfig.load(path, environment="simnow")

        self.assertEqual(config.environment, "simnow")
        self.assertEqual(config.broker_id, "9999")
        self.assertEqual(config.user_id, "offline01")
        self.assertEqual(config.password, "offline-pass")
        self.assertEqual(config.td_front, "tcp://127.0.0.1:19001")
        self.assertEqual(config.md_front, "tcp://127.0.0.1:19002")
        self.assertEqual(config.app_id, "")
        self.assertEqual(config.auth_code, "")
        self.assertIs(config.sdk_production_mode, True)
        self.assertEqual(config.flow_root, (self.root / "runtime").resolve())

    def test_chinese_config_with_bom_loads_for_production(self):
        path = self.write_json("production.json", CHINESE, bom=True)
        config = CtpConfig.load(path, environment="production")

        self.assertEqual(config.environment, "production")
        self.assertEqual(config.broker_id, "9999")
        self.assertEqual(config.user_id, "offline02")
        self.assertEqual(config.password, "中文口令-01")
        self.assertEqual(config.td_front, "tcp://127.0.0.1:19011")
        self.assertEqual(config.md_front, "tcp://127.0.0.1:19012")
        self.assertEqual(config.app_id, "offlineapp")
        self.assertEqual(config.auth_code, "offlineauthcode")
        self.assertEqual(config.flow_root, (self.root / "flows").resolve())

    def test_relative_flow_root_resolves_next_to_the_config_file(self):
        subdir = self.root / "conf_a"
        subdir.mkdir()
        path = subdir / "cfg.json"
        payload = dict(ENGLISH, flow_root="runtime")
        path.write_text(json.dumps(payload), encoding="utf-8")

        config = CtpConfig.load(path, environment="simnow")
        self.assertEqual(config.flow_root, (subdir / "runtime").resolve())
        self.assertNotEqual(config.flow_root, (self.root / "runtime").resolve())

    def test_absolute_flow_root_is_kept_absolute(self):
        absolute = self.root / "absolute_runtime"
        path = self.write_json("absolute.json", dict(ENGLISH, flow_root=str(absolute)))
        config = CtpConfig.load(path, environment="simnow")
        self.assertEqual(config.flow_root, absolute.resolve())

    def test_flow_directories_are_isolated_between_environments(self):
        sim_path = self.write_json("sim.json", dict(ENGLISH, environment="simnow"))
        prod_payload = dict(ENGLISH, environment="production")
        prod_path = self.write_json("prod.json", prod_payload)

        simnow = CtpConfig.load(sim_path, environment="simnow")
        production = CtpConfig.load(prod_path, environment="production")

        self.assertNotEqual(simnow.flow_directory, production.flow_directory)
        self.assertEqual(simnow.flow_directory.parent.name, "simnow")
        self.assertEqual(production.flow_directory.parent.name, "production")
        self.assertEqual(simnow.flow_directory.parent.parent, (self.root / "runtime").resolve())
        self.assertEqual(production.flow_directory.parent.parent, (self.root / "runtime").resolve())

    def test_flow_directories_are_isolated_between_accounts(self):
        first_path = self.write_json("a.json", dict(ENGLISH, user_id="offline01"))
        second_path = self.write_json("b.json", dict(ENGLISH, user_id="offline03"))

        first = CtpConfig.load(first_path, environment="simnow")
        second = CtpConfig.load(second_path, environment="simnow")

        self.assertNotEqual(first.flow_directory, second.flow_directory)
        self.assertEqual(first.flow_directory.parent, second.flow_directory.parent)

    def test_missing_environment_key_uses_the_explicit_argument(self):
        payload = dict(ENGLISH)
        payload.pop("environment")
        path = self.write_json("noenv.json", payload)
        config = CtpConfig.load(path, environment="simnow")
        self.assertEqual(config.environment, "simnow")

    def test_configuration_environment_mismatch_is_rejected(self):
        path = self.write_json("prod_only.json", dict(ENGLISH, environment="production"))
        with self.assertRaises(ValueError):
            CtpConfig.load(path, environment="simnow")

    def test_environment_must_be_explicitly_simnow_or_production(self):
        for value in ("", "SimNow", "PRODUCTION", "test", "demo"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.config(environment=value)

    def test_credentials_are_required(self):
        for field in ("broker_id", "user_id", "password"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.config(**{field: ""})

    def test_app_id_and_auth_code_must_be_supplied_together(self):
        with self.assertRaises(ValueError):
            self.config(app_id="offlineapp")
        with self.assertRaises(ValueError):
            self.config(auth_code="offlineauthcode")

        config = self.config(app_id="offlineapp", auth_code="offlineauthcode")
        self.assertEqual(config.app_id, "offlineapp")
        self.assertEqual(config.auth_code, "offlineauthcode")

    def test_front_addresses_must_be_tcp_host_port(self):
        bad_fronts = (
            "http://127.0.0.1:19001",
            "tcp://127.0.0.1",
            "tcp://:19001",
            "tcp:///missing-host",
            "",
        )
        for bad in bad_fronts:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.config(td_front=bad)

    def test_sdk_production_mode_is_independent_from_simulated_account(self):
        simnow = self.config(environment="simnow")
        production = self.config(environment="production")
        evaluation = self.config(environment="simnow", sdk_production_mode=False)

        self.assertIs(simnow.sdk_production_mode, True)
        self.assertIs(production.sdk_production_mode, True)
        self.assertIs(evaluation.sdk_production_mode, False)
        with self.assertRaises(ValueError):
            self.config(sdk_production_mode=1)

    def test_repr_does_not_expose_credentials_or_fronts(self):
        config = self.config(
            password="super-secret-pw",
            user_id="offline01",
            broker_id="9999",
        )
        text = repr(config)
        for secret in ("super-secret-pw", "offline01", "9999", "127.0.0.1", "19001", "19002"):
            self.assertNotIn(secret, text)

    def test_overlong_credentials_are_rejected_instead_of_silently_truncated(self):
        # Header capacities: BrokerID char[11], UserID char[16], Password char[41].
        # A value that cannot be represented in the request struct must not be
        # accepted and then silently truncated by the native layer.
        for field, value in (
            ("broker_id", "B" * 40),
            ("user_id", "U" * 40),
            ("password", "P" * 200),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.config(**{field: value})


# ---------------------------------------------------------------------------
# SDK field strictness
# ---------------------------------------------------------------------------


class SdkFieldStrictnessTests(FacadeTestCase):
    def test_field_builds_the_real_native_struct(self):
        channel = self.bare_channel()
        struct = channel.field(
            "CThostFtdcQryTradingAccountField",
            {"BrokerID": "9999", "InvestorID": "offline01", "CurrencyID": "CNY"},
        )
        self.assertIs(type(struct), TD.CThostFtdcQryTradingAccountField)
        self.assertEqual(struct.BrokerID, "9999")
        self.assertEqual(struct.InvestorID, "offline01")
        self.assertEqual(struct.CurrencyID, "CNY")

    def test_field_rejects_unknown_field(self):
        channel = self.bare_channel()
        with self.assertRaises(ValueError) as caught:
            channel.field("CThostFtdcQryTradingAccountField", {"NoSuchField": "x"})
        self.assertIn("NoSuchField", str(caught.exception))

    def test_field_rejects_swig_ownership_internals(self):
        # "this"/"thisown" are SWIG bookkeeping, not CTP fields. Accepting them
        # can disclaim ownership of the native object and leak or double free.
        channel = self.bare_channel()
        with self.assertRaises(ValueError):
            channel.field("CThostFtdcRspInfoField", {"thisown": False})

    def test_field_rejects_overlong_multibyte_value(self):
        # ErrorMsg is char[81]. A 300-byte Chinese value cannot fit; byte-wise
        # truncation can split a UTF-8 sequence, so the strict layer must reject.
        channel = self.bare_channel()
        with self.assertRaises(ValueError):
            channel.field("CThostFtdcRspInfoField", {"ErrorMsg": "中" * 100})

    def test_request_builds_struct_from_native_annotation(self):
        channel, api = self.channel()
        self.login(channel, api)

        request = self.query_account(channel)
        method, struct, request_id = api.last("ReqQryTradingAccount")

        self.assertEqual(method, "ReqQryTradingAccount")
        self.assertIs(type(struct), TD.CThostFtdcQryTradingAccountField)
        self.assertEqual(struct.BrokerID, "9999")
        self.assertEqual(struct.InvestorID, "offline01")
        self.assertEqual(request_id, request.request_id)

    def test_request_passes_prepared_native_struct_by_identity(self):
        channel, api = self.channel()
        self.login(channel, api)

        struct = channel.field(
            "CThostFtdcQryTradingAccountField",
            {"BrokerID": "9999", "InvestorID": "offline01"},
        )
        self.query_account(channel)  # consume the per-second query window first
        channel._query_time = 0.0
        channel.request("ReqQryTradingAccount", struct)

        self.assertIs(api.last("ReqQryTradingAccount")[1], struct)

    def test_request_rejects_non_ctp_annotation(self):
        channel, api = self.channel()
        self.login(channel, api)
        with self.assertRaises(ValueError):
            channel.request("ReqCustomThing", {"value": "x"})

    def test_request_rejects_multi_argument_native_signature(self):
        channel, api = self.channel()
        self.login(channel, api)
        with self.assertRaises(ValueError):
            channel.request("ReqCustomRaw", {"value": "x"})

    def test_request_requires_req_prefix(self):
        channel = self.bare_channel()
        with self.assertRaises(ValueError):
            channel.request("GetTradingDay")

    def test_request_before_login_is_rejected(self):
        channel, api = self.channel()
        with self.assertRaises(CtpError):
            self.query_account(channel)
        # Bootstrap methods may be invoked before login (captcha/OTP flows).
        request = channel.request(
            "ReqUserLogin",
            {"BrokerID": "9999", "UserID": "offline01", "Password": "offline-pass"},
        )
        self.assertIsInstance(request, object)
        self.assertEqual(api.count("ReqUserLogin"), 1)

    def test_call_rejects_lifecycle_methods(self):
        channel, api = self.channel()
        for method in ("Init", "Release", "Join", "RegisterSpi", "_anything"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                channel.call(method)

    def test_call_forwards_native_arguments(self):
        channel, api = self.channel()
        self.assertEqual(channel.call("GetTradingDay"), "20261129")

    def test_subscribe_rejects_invalid_instrument_lists(self):
        channel, api = self.channel("md")
        self.login(channel, api, MD)

        with self.assertRaises(ValueError):
            channel.subscribe([])
        with self.assertRaises(ValueError):
            channel.subscribe(["螺纹钢2601"])
        with self.assertRaises(ValueError):
            channel.subscribe(["rb%04d" % i for i in range(501)])
        with self.assertRaises(ValueError):
            channel.subscribe(["rb2601\0other"])
        with self.assertRaises(ValueError):
            channel.subscribe([b"x" * 81])

        accepted = channel.subscribe(["rb2601", b"ag2601", b"rb2601"])
        self.assertEqual(accepted, 0)
        self.assertEqual(api.last("SubscribeMarketData")[1], [b"rb2601", b"ag2601"])
        self.assertEqual(api.last("SubscribeMarketData")[2], 2)

    def test_subscribe_ack_ignores_only_invalid_legacy_instrument_slot(self):
        channel, api = self.channel("md")
        self.login(channel, api, MD)
        field_type = MD.CThostFtdcSpecificInstrumentField
        field = field_type()
        field.InstrumentID = "T2612"
        field.reserve1 = "legacy"
        self.assertEqual(copy_value(field)["reserve1"], "legacy")
        info = MD.CThostFtdcRspInfoField()
        info.ErrorID = 0

        def undecodable(_):
            return b"\xff".decode("gb18030")

        with mock.patch.object(field_type, "reserve1", property(undecodable)):
            channel.spi.OnRspSubMarketData(field, info, 1, True)
            channel.spi.OnRspUnSubMarketData(field, info, 2, True)
        self.assertTrue(channel.ready.is_set())
        for event in channel.publish.events[-2:]:
            self.assertTrue(event.data["bIsLast"])
            self.assertEqual(event.data["pRspInfo"]["ErrorID"], 0)
            self.assertEqual(event.data["pSpecificInstrument"], {"InstrumentID": "T2612", "reserve1": None})

        with mock.patch.object(field_type, "InstrumentID", property(undecodable)):
            channel.spi.OnRspSubMarketData(field, info, 3, True)
        self.assertFalse(channel.ready.is_set())
        self.assertIsInstance(channel.last_error, UnicodeDecodeError)

    def test_subscribe_requires_a_logged_in_market_data_channel(self):
        channel, api = self.channel("md")
        with self.assertRaises(CtpError):
            channel.subscribe(["rb2601"])

        trader, trader_api = self.channel()
        self.login(trader, trader_api)
        with self.assertRaises(CtpError):
            trader.subscribe(["rb2601"])


# ---------------------------------------------------------------------------
# Request/response semantics and error codes
# ---------------------------------------------------------------------------


class RequestSemanticsTests(FacadeTestCase):
    def test_zero_return_means_locally_accepted_not_completed(self):
        channel, api = self.channel()
        self.login(channel, api)

        request = self.query_account(channel)
        self.assertEqual(api.last("ReqQryTradingAccount")[2], request.request_id)
        self.assertFalse(request.done.is_set())
        self.assertIn(request.request_id, channel._pending)

    def test_non_query_request_completes_without_a_response(self):
        channel, api = self.channel()
        self.login(channel, api)

        request = channel.request("ReqOrderInsert", TD.CThostFtdcInputOrderField())
        self.assertTrue(request.done.is_set())
        with self.assertRaises(CtpError):
            request.wait(0.1)
        self.assertNotIn(request.request_id, channel._pending)

    def test_native_rejection_raises_request_rejected(self):
        channel, api = self.channel()
        self.login(channel, api)
        api.return_codes["ReqQryTradingAccount"] = -2

        with self.assertRaises(RequestRejected) as caught:
            self.query_account(channel)

        self.assertEqual(caught.exception.code, -2)
        self.assertEqual(caught.exception.method, "ReqQryTradingAccount")
        self.assertIsInstance(caught.exception, CtpError)
        self.assertIn("ReqQryTradingAccount", str(caught.exception))
        self.assertIn("-2", str(caught.exception))
        self.assertEqual(channel._pending, {})

    def test_order_rejection_is_reported_without_pending_state(self):
        channel, api = self.channel()
        self.login(channel, api)
        api.return_codes["ReqOrderInsert"] = -3

        with self.assertRaises(RequestRejected) as caught:
            channel.request("ReqOrderInsert", TD.CThostFtdcInputOrderField())
        self.assertEqual(caught.exception.code, -3)
        self.assertEqual(channel._pending, {})

    def test_multipart_query_collects_every_segment_in_order(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        first = TD.CThostFtdcTradingAccountField()
        first.AccountID = "A1"
        first.Balance = 100000.5
        second = TD.CThostFtdcTradingAccountField()
        second.AccountID = "A2"
        second.Balance = 200000.25

        channel.spi.OnRspQryTradingAccount(first, _info(TD), request.request_id, False)
        self.assertFalse(request.done.is_set())
        channel.spi.OnRspQryTradingAccount(second, _info(TD), request.request_id, True)

        responses = request.wait(1.0)
        self.assertEqual(len(responses), 2)
        self.assertEqual(
            [entry["pTradingAccount"]["AccountID"] for entry in responses],
            ["A1", "A2"],
        )
        self.assertEqual(
            [entry["pTradingAccount"]["Balance"] for entry in responses],
            [100000.5, 200000.25],
        )
        self.assertNotIn(request.request_id, channel._pending)

        # wait() returns a list copy and does not expose the internal buffer.
        responses.append("sentinel")
        self.assertEqual(len(request.responses), 2)

    def test_empty_query_result_is_still_delivered(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        channel.spi.OnRspQryTradingAccount(None, _info(TD), request.request_id, True)
        responses = request.wait(1.0)

        self.assertEqual(len(responses), 1)
        self.assertIsNone(responses[0]["pTradingAccount"])
        self.assertEqual(responses[0]["bIsLast"], True)

    def test_error_response_raises_response_error(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        channel.spi.OnRspQryTradingAccount(
            None, _info(TD, 3, "CTP:查询失败"), request.request_id, True
        )

        with self.assertRaises(ResponseError) as caught:
            request.wait(1.0)
        self.assertEqual(caught.exception.code, 3)
        self.assertEqual(caught.exception.message, "CTP:查询失败")
        self.assertIn("3", str(caught.exception))
        self.assertIn("CTP:查询失败", str(caught.exception))

    def test_on_rsp_error_completes_the_request_with_an_error(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        channel.spi.OnRspError(_info(TD, 42, "CTP:报文错误"), request.request_id, True)

        with self.assertRaises(ResponseError) as caught:
            request.wait(1.0)
        self.assertEqual(caught.exception.code, 42)
        self.assertEqual(channel._pending, {})

    def test_unknown_request_id_is_delivered_as_event_only(self):
        publisher = RecordingPublisher()
        channel, api = self.channel(publisher=publisher)
        self.login(channel, api)
        request = self.query_account(channel)
        before = len(publisher.events)

        channel.spi.OnRspQryTradingAccount(
            None, _info(TD), request.request_id + 1000, True
        )

        self.assertEqual(len(publisher.events), before + 1)
        self.assertIn(request.request_id, channel._pending)

        channel.spi.OnRspQryTradingAccount(None, _info(TD), request.request_id, True)
        self.assertEqual(len(request.wait(1.0)), 1)

    def test_unsolicited_notification_does_not_complete_a_query(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        channel.spi.OnRtnOrder(TD.CThostFtdcOrderField())

        self.assertIn(request.request_id, channel._pending)
        self.assertFalse(request.done.is_set())

        channel.spi.OnRspQryTradingAccount(None, _info(TD), request.request_id, True)
        self.assertEqual(len(request.wait(1.0)), 1)

    def test_query_rate_limit_is_enforced(self):
        channel, api = self.channel()
        self.login(channel, api)

        first = self.query_account(channel)
        channel.spi.OnRspQryTradingAccount(None, _info(TD), first.request_id, True)
        first.wait(1.0)

        with self.assertRaises(CtpError) as caught:
            self.query_account(channel)
        self.assertIn("rate limit", str(caught.exception))

        time.sleep(1.1)
        self.query_account(channel)

    def test_pending_capacity_is_enforced(self):
        channel, api = self.channel(max_pending=1)
        self.login(channel, api)

        channel.request(
            "ReqSettlementInfoConfirm",
            {"BrokerID": "9999", "InvestorID": "offline01"},
        )
        with self.assertRaises(CtpError) as caught:
            channel.request(
                "ReqSettlementInfoConfirm",
                {"BrokerID": "9999", "InvestorID": "offline01"},
            )
        self.assertIn("outstanding", str(caught.exception))

    def test_request_ids_are_unique_under_concurrent_callers(self):
        channel, api = self.channel()
        self.login(channel, api)
        request_ids = []
        errors = []
        lock = threading.Lock()

        def worker():
            try:
                request = channel.request("ReqOrderInsert", TD.CThostFtdcInputOrderField())
                with lock:
                    request_ids.append(request.request_id)
            except BaseException as exc:  # pragma: no cover - failure path
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(40)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(request_ids), 40)
        self.assertEqual(len(set(request_ids)), 40)
        self.assertEqual(sorted(request_ids), list(range(2, 42)))


# ---------------------------------------------------------------------------
# Callback data isolation and string handling
# ---------------------------------------------------------------------------


class CallbackIsolationTests(FacadeTestCase):
    def test_mutating_native_callback_struct_does_not_change_copied_data(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        struct = TD.CThostFtdcTradingAccountField()
        struct.AccountID = "ACC-ORIGINAL"
        struct.Balance = 123456.75
        channel.spi.OnRspQryTradingAccount(struct, _info(TD), request.request_id, True)

        responses = request.wait(1.0)
        copied = responses[0]["pTradingAccount"]
        self.assertIsNot(copied, struct)
        self.assertIsInstance(copied, dict)

        struct.AccountID = "MUTATED"
        struct.Balance = 0.0

        self.assertEqual(copied["AccountID"], "ACC-ORIGINAL")
        self.assertEqual(copied["Balance"], 123456.75)

        events = [event for event in channel.publish.events if event.name == "OnRspQryTradingAccount"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].data["pTradingAccount"]["AccountID"], "ACC-ORIGINAL")

    def test_copy_value_copies_nested_containers(self):
        payload = {"items": [1, "中文", {"nested": [True, None]}], "blob": b"raw"}
        copied = copy_value(payload)

        self.assertEqual(copied, payload)
        self.assertIsNot(copied["items"], payload["items"])
        self.assertIsNot(copied["items"][2], payload["items"][2])

    def test_copy_value_rejects_unknown_types(self):
        with self.assertRaises(TypeError):
            copy_value(object())

    def test_copy_value_covers_public_fields_only(self):
        struct = TD.CThostFtdcRspInfoField()
        struct.ErrorID = 9
        struct.ErrorMsg = "CTP:测试"

        copied = copy_value(struct)
        self.assertEqual(copied, {"ErrorID": 9, "ErrorMsg": "CTP:测试"})
        self.assertNotIn("this", copied)
        self.assertNotIn("thisown", copied)

    def test_callback_keys_follow_native_parameter_names(self):
        publisher = RecordingPublisher()
        channel, api = self.channel(publisher=publisher)
        channel.spi.OnRspError(_info(TD, 1, "CTP:错误"), 77, True)

        event = publisher.events[-1]
        self.assertEqual(event.name, "OnRspError")
        self.assertEqual(set(event.data), {"pRspInfo", "nRequestID", "bIsLast"})
        self.assertEqual(event.data["nRequestID"], 77)
        self.assertEqual(event.data["pRspInfo"]["ErrorID"], 1)

    def test_ascii_fields_survive_the_facade_unchanged(self):
        config = self.config(
            broker_id="9999",
            user_id="Abc12345",
            password="Passw0rd!@#",
        )
        channel, api = self.channel(config=config)
        self.front(channel)

        struct = api.last("ReqUserLogin")[1]
        self.assertEqual(struct.BrokerID, "9999")
        self.assertEqual(struct.UserID, "Abc12345")
        self.assertEqual(struct.Password, "Passw0rd!@#")
        self.assertEqual(struct.UserProductInfo, "CTP-Python")
        for value in (struct.BrokerID, struct.UserID, struct.Password):
            self.assertTrue(value.isascii())

    def test_chinese_error_message_is_preserved_end_to_end(self):
        publisher = RecordingPublisher()
        channel, api = self.channel(publisher=publisher)
        self.login(channel, api)
        request = self.query_account(channel)
        message = "CTP:该合约不存在或已过期"

        channel.spi.OnRspQryTradingAccount(None, _info(TD, 15, message), request.request_id, True)

        with self.assertRaises(ResponseError) as caught:
            request.wait(1.0)
        self.assertEqual(caught.exception.message, message)

        event = [item for item in publisher.events if item.name == "OnRspQryTradingAccount"][-1]
        self.assertEqual(event.data["pRspInfo"]["ErrorMsg"], message)

    def test_native_field_accepts_chinese_within_capacity(self):
        message = "CTP:委托数量不正确"
        info = TD.CThostFtdcRspInfoField()
        info.ErrorID = 21
        info.ErrorMsg = message

        self.assertEqual(info.ErrorMsg, message)
        self.assertLessEqual(len(info.ErrorMsg.encode("utf-8")), 81)

    def test_native_field_bounds_overlong_ascii_to_header_capacity(self):
        struct = TD.CThostFtdcReqUserLoginField()
        with self.assertRaises(ValueError):
            struct.UserID = "U" * 40
        struct.UserID = "U" * 15
        self.assertEqual(struct.UserID, "U" * 15)


# ---------------------------------------------------------------------------
# Timeouts, disconnects, login failure
# ---------------------------------------------------------------------------


class FailureHandlingTests(FacadeTestCase):
    def test_request_wait_times_out_and_expires_the_request(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        with self.assertRaises(TimeoutError):
            request.wait(0.02)
        self.assertNotIn(request.request_id, channel._pending)

    def test_late_response_after_timeout_does_not_resurrect_request(self):
        publisher = RecordingPublisher()
        channel, api = self.channel(publisher=publisher)
        self.login(channel, api)
        request = self.query_account(channel)

        with self.assertRaises(TimeoutError):
            request.wait(0.02)
        before = len(publisher.events)

        channel.spi.OnRspQryTradingAccount(None, _info(TD), request.request_id, True)

        self.assertEqual(len(publisher.events), before + 1)
        self.assertEqual(request.responses, [])
        with self.assertRaises(TimeoutError):
            request.wait(0.02)

    def test_wait_ready_times_out_before_login(self):
        channel, api = self.channel()
        with self.assertRaises(TimeoutError) as caught:
            channel.wait_ready(0.02)
        self.assertIn("timed out", str(caught.exception))

    def test_login_failure_marks_channel_failed(self):
        channel, api = self.channel()
        self.front(channel)
        login_id = api.last("ReqUserLogin")[2]

        channel.spi.OnRspUserLogin(
            TD.CThostFtdcRspUserLoginField(),
            _info(TD, 3, "CTP:用户口令错误"),
            login_id,
            True,
        )

        self.assertEqual(channel.state, "failed")
        self.assertFalse(channel.ready.is_set())
        self.assertEqual(channel.login, {})
        self.assertIsInstance(channel.last_error, ResponseError)

        with self.assertRaises(ResponseError) as caught:
            channel.wait_ready(0.05)
        self.assertEqual(caught.exception.code, 3)

    def test_authenticate_failure_prevents_login(self):
        config = self.config(app_id="offlineapp", auth_code="offlineauthcode")
        channel, api = self.channel(config=config)
        self.front(channel)

        auth_call = api.last("ReqAuthenticate")
        self.assertEqual(auth_call[1].AppID, "offlineapp")
        self.assertEqual(auth_call[1].AuthCode, "offlineauthcode")
        self.assertEqual(auth_call[1].BrokerID, "9999")
        self.assertEqual(auth_call[1].UserID, "offline01")

        channel.spi.OnRspAuthenticate(
            TD.CThostFtdcRspAuthenticateField(),
            _info(TD, 4, "CTP:认证失败"),
            auth_call[2],
            True,
        )

        self.assertEqual(channel.state, "failed")
        self.assertFalse(channel.ready.is_set())
        self.assertEqual(api.count("ReqUserLogin"), 0)

    def test_authenticate_waits_for_bislast_before_login(self):
        config = self.config(app_id="offlineapp", auth_code="offlineauthcode")
        channel, api = self.channel(config=config)
        self.front(channel)

        auth_id = api.last("ReqAuthenticate")[2]
        channel.spi.OnRspAuthenticate(
            TD.CThostFtdcRspAuthenticateField(), _info(TD), auth_id, False
        )
        self.assertEqual(api.count("ReqUserLogin"), 0)

        channel.spi.OnRspAuthenticate(
            TD.CThostFtdcRspAuthenticateField(), _info(TD), auth_id, True
        )
        self.assertEqual(api.count("ReqUserLogin"), 1)
        self.respond_login(channel, api)
        self.assertTrue(channel.ready.is_set())

    def test_disconnect_fails_outstanding_waiters(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        channel.spi.OnFrontDisconnected(0x1001)

        self.assertEqual(channel.state, "disconnected")
        self.assertFalse(channel.ready.is_set())
        self.assertEqual(channel.login, {})
        with self.assertRaises(CtpError) as caught:
            request.wait(0.05)
        self.assertNotIsInstance(caught.exception, TimeoutError)
        self.assertIn("outstanding", str(caught.exception))

    def test_logout_clears_login_and_settlement_state(self):
        channel, api = self.channel()
        self.login(channel, api)
        channel.request(
            "ReqSettlementInfoConfirm",
            {"BrokerID": "9999", "InvestorID": "offline01"},
        )
        confirm_id = api.last("ReqSettlementInfoConfirm")[2]
        channel.spi.OnRspSettlementInfoConfirm(
            TD.CThostFtdcSettlementInfoConfirmField(), _info(TD), confirm_id, True
        )
        self.assertTrue(channel.settlement_confirmed)

        channel.spi.OnRspUserLogout(
            TD.CThostFtdcUserLogoutField(), _info(TD), 0, True
        )

        self.assertEqual(channel.state, "connected")
        self.assertFalse(channel.ready.is_set())
        self.assertEqual(channel.login, {})
        self.assertFalse(channel.settlement_confirmed)

    def test_reconnect_triggers_login_again(self):
        channel, api = self.channel()
        self.login(channel, api)
        self.assertEqual(api.count("ReqUserLogin"), 1)

        channel.spi.OnFrontDisconnected(0)
        self.front(channel)
        self.assertEqual(api.count("ReqUserLogin"), 2)

        self.respond_login(channel, api)
        self.assertTrue(channel.ready.is_set())
        self.assertEqual(channel.login["SystemName"], "OFFLINE")

    def test_login_result_is_exposed_without_credentials(self):
        channel, api = self.channel()
        self.login(channel, api)

        self.assertEqual(channel.login["FrontID"], 7)
        self.assertEqual(channel.login["SessionID"], 9001)
        self.assertNotIn("Password", channel.login)

    def test_publisher_failure_is_contained_in_callback(self):
        class BoomPublisher(RecordingPublisher):
            def __init__(self):
                super().__init__()
                self.failed = False

            def __call__(self, event):
                if event.name == "OnRspUserLogin" and not self.failed:
                    self.failed = True
                    raise RuntimeError("consumer failed")
                super().__call__(event)

        publisher = BoomPublisher()
        channel, api = self.channel(publisher=publisher)
        self.front(channel)
        login_id = api.last("ReqUserLogin")[2]

        # Must not raise into the native callback thread.
        channel.spi.OnRspUserLogin(
            TD.CThostFtdcRspUserLoginField(), _info(TD), login_id, True
        )

        self.assertEqual(channel.state, "failed")
        self.assertFalse(channel.ready.is_set())
        self.assertIsInstance(channel.last_error, RuntimeError)
        names = publisher.names()
        self.assertIn("CallbackFailure", names)
        failure = [event for event in publisher.events if event.name == "CallbackFailure"][-1]
        self.assertEqual(failure.data, {"exception_type": "RuntimeError", "callback": "OnRspUserLogin"})

    def test_wait_inside_callback_is_rejected(self):
        publisher = RecordingPublisher()
        channel, api = self.channel(publisher=publisher)
        self.login(channel, api)
        request = self.query_account(channel)
        caught = []

        def hook(event):
            if event.name != "OnRtnOrder":
                return
            try:
                request.wait(0.05)
            except BaseException as exc:
                caught.append(exc)

        publisher.hook = hook
        channel.spi.OnRtnOrder(TD.CThostFtdcOrderField())

        self.assertEqual(len(caught), 1)
        self.assertIsInstance(caught[0], CtpError)
        self.assertIn("inside a CTP callback", str(caught[0]))
        self.assertFalse(channel.in_callback())

    def test_close_inside_callback_is_rejected(self):
        publisher = RecordingPublisher()
        channel, api = self.channel(publisher=publisher)
        self.login(channel, api)
        caught = []

        def hook(event):
            if event.name != "OnRtnOrder":
                return
            try:
                channel.close()
            except BaseException as exc:
                caught.append(exc)

        publisher.hook = hook
        channel.spi.OnRtnOrder(TD.CThostFtdcOrderField())

        self.assertEqual(len(caught), 1)
        self.assertIsInstance(caught[0], CtpError)
        self.assertIn("never a CTP callback", str(caught[0]))
        self.assertEqual(channel.state, "ready")
        self.assertIsNotNone(channel.api)


# ---------------------------------------------------------------------------
# Lifecycle, flow lock, close/idempotence
# ---------------------------------------------------------------------------


class LifecycleTests(FacadeTestCase):
    def test_trader_start_order_and_arguments(self):
        channel, api = self.channel()

        self.assertTrue(api.flow.endswith("/"))
        self.assertIs(api.production_mode, True)
        self.assertEqual(api.init_count, 1)
        self.assertEqual(api.fronts, ["tcp://127.0.0.1:19001"])
        self.assertEqual(api.register_spi_calls, [channel.spi])
        self.assertIsInstance(channel.spi, FakeTraderSpi)
        self.assertEqual(
            [entry[0] for entry in api.lifecycle],
            ["SubscribePrivateTopic", "SubscribePublicTopic", "RegisterFront", "Init"],
        )

    def test_market_data_start_arguments(self):
        channel, api = self.channel("md", config=self.config(sdk_production_mode=False))

        self.assertTrue(api.flow.endswith("/"))
        self.assertIs(api.use_udp, False)
        self.assertIs(api.use_multicast, False)
        self.assertIs(api.production_mode, False)
        self.assertEqual(api.fronts, ["tcp://127.0.0.1:19002"])
        self.assertEqual([entry[0] for entry in api.lifecycle], ["RegisterFront", "Init"])

    def test_start_twice_is_rejected(self):
        channel, api = self.channel()
        with self.assertRaises(CtpError):
            channel.start()
        self.assertEqual(api.init_count, 1)
        self.assertIsNotNone(channel.api)

    def test_flow_directory_lock_is_exclusive_and_released(self):
        config = self.config()
        first, api_first = self.channel(config=config)

        second = Channel("td", FakeTdModule(), config, RecordingPublisher())
        with self.assertRaises(CtpError) as caught:
            second.start()
        self.assertIn("already in use", str(caught.exception))

        first.close()
        third = Channel("td", FakeTdModule(), config, RecordingPublisher())
        third.start()
        self.addCleanup(third.close)
        self.assertEqual(third.state, "connecting")

    def test_start_failure_releases_the_flow_lock(self):
        FakeTraderApi.fail_create = RuntimeError("native factory failed")
        channel = Channel("td", FakeTdModule(), self.config(), RecordingPublisher())

        with self.assertRaises(RuntimeError):
            channel.start()

        self.assertEqual(channel.state, "closed")
        self.assertIsNone(channel.api)

        FakeTraderApi.fail_create = None
        replacement = Channel("td", FakeTdModule(), self.config(), RecordingPublisher())
        replacement.start()
        self.addCleanup(replacement.close)
        self.assertEqual(replacement.state, "connecting")

    def test_close_is_idempotent_and_releases_once(self):
        channel, api = self.channel()
        spi = channel.spi

        channel.close()
        channel.close()

        self.assertEqual(api.release_count, 1)
        self.assertEqual(api.register_spi_calls[0], spi)
        self.assertIsNone(api.register_spi_calls[-1])
        self.assertEqual(channel.state, "closed")
        self.assertIsNone(channel.api)
        self.assertIsNone(channel.spi)

    def test_requests_and_native_calls_after_close_are_rejected(self):
        channel, api = self.channel()
        self.login(channel, api)
        channel.close()

        with self.assertRaises(CtpError):
            self.query_account(channel)
        with self.assertRaises(CtpError):
            channel.call("GetTradingDay")

    def test_close_fails_pending_requests(self):
        channel, api = self.channel()
        self.login(channel, api)
        request = self.query_account(channel)

        channel.close()

        with self.assertRaises(CtpError) as caught:
            request.wait(0.05)
        self.assertNotIsInstance(caught.exception, TimeoutError)
        self.assertIn("outstanding", str(caught.exception))
        self.assertFalse(channel.ready.is_set())

    def test_callbacks_after_close_are_not_delivered(self):
        publisher = RecordingPublisher()
        channel, api = self.channel(publisher=publisher)
        spi = channel.spi
        channel.close()
        before = len(publisher.events)

        spi.OnFrontConnected()

        self.assertEqual(len(publisher.events), before)
        self.assertEqual(channel.state, "closed")

    def test_market_data_resubscribes_after_reconnect(self):
        channel, api = self.channel("md")
        self.login(channel, api, MD)
        channel.subscribe(["rb2601", "ag2601"])
        self.assertEqual(api.count("SubscribeMarketData"), 1)

        channel.spi.OnFrontDisconnected(0)
        self.front(channel)
        self.respond_login(channel, api, MD)

        self.assertEqual(api.count("SubscribeMarketData"), 2)
        self.assertEqual(api.last("SubscribeMarketData")[1], [b"ag2601", b"rb2601"])

    def test_unsubscribe_removes_desired_state(self):
        channel, api = self.channel("md")
        self.login(channel, api, MD)
        channel.subscribe(["rb2601"])
        channel.subscribe([b"rb2601"], unsubscribe=True)

        self.assertEqual(api.last("UnSubscribeMarketData")[1], [b"rb2601"])

        channel.spi.OnFrontDisconnected(0)
        self.front(channel)
        self.respond_login(channel, api, MD)

        self.assertEqual(api.count("SubscribeMarketData"), 1)

    def test_quote_subscription_is_separate_from_market_data(self):
        channel, api = self.channel("md")
        self.login(channel, api, MD)
        channel.subscribe(["rb2601"], for_quote=True)

        self.assertEqual(api.count("SubscribeForQuoteRsp"), 1)
        self.assertEqual(api.last("SubscribeForQuoteRsp")[1], [b"rb2601"])
        self.assertEqual(api.count("SubscribeMarketData"), 0)

        channel.spi.OnFrontDisconnected(0)
        self.front(channel)
        self.respond_login(channel, api, MD)

        self.assertEqual(api.count("SubscribeForQuoteRsp"), 2)
        self.assertEqual(api.count("SubscribeMarketData"), 0)


# ---------------------------------------------------------------------------
# Client-level event queue and shutdown (native binding replaced, no real API)
# ---------------------------------------------------------------------------


class CtpClientTests(FacadeTestCase):
    def _client(self, *, event_capacity=1000):
        package = ModuleType("ctp_native")
        package.thosttraderapi = FakeTdModule()
        package.thostmduserapi = FakeMdModule()
        patcher = mock.patch.dict(sys.modules, {"ctp_native": package})
        patcher.start()
        self.addCleanup(patcher.stop)

        client = CtpClient(self.config(), event_capacity=event_capacity)
        self.addCleanup(client.close)
        return client

    def test_context_manager_starts_and_closes_both_channels(self):
        client = self._client()

        with client as started:
            self.assertIs(started, client)
            self.assertIsNotNone(client.td.api)
            self.assertIsNotNone(client.md.api)

        self.assertEqual(client.td.state, "closed")
        self.assertEqual(client.md.state, "closed")
        self.assertEqual(FakeTraderApi.instances[-1].release_count, 1)
        self.assertEqual(FakeMdApi.instances[-1].release_count, 1)

    def test_client_close_twice_releases_once(self):
        client = self._client()
        client.start()
        client.close()
        client.close()

        self.assertEqual(FakeTraderApi.instances[-1].release_count, 1)
        self.assertEqual(FakeMdApi.instances[-1].release_count, 1)

    def test_events_carry_channel_and_callback_name(self):
        client = self._client()
        client.start()

        client.td.spi.OnFrontConnected()
        client.md.spi.OnFrontConnected()

        td_event = client.events.get(timeout=1.0)
        md_event = client.events.get(timeout=1.0)

        self.assertIsInstance(td_event, Event)
        self.assertEqual((td_event.channel, td_event.name, td_event.data), ("td", "OnFrontConnected", {}))
        self.assertEqual((md_event.channel, md_event.name, md_event.data), ("md", "OnFrontConnected", {}))
        self.assertIsInstance(td_event.received_ns, int)

    def test_event_queue_overflow_marks_the_channel_failed(self):
        client = self._client(event_capacity=1)
        client.start()

        client.td.spi.OnFrontConnected()
        self.assertTrue(client.events.full())

        login_id = FakeTraderApi.instances[-1].last("ReqUserLogin")[2]
        # Publishing the login event overflows the queue; the facade must stop
        # the channel instead of silently dropping trading events.
        client.td.spi.OnRspUserLogin(
            TD.CThostFtdcRspUserLoginField(), _info(TD), login_id, True
        )

        self.assertTrue(client.overflow.is_set())
        self.assertEqual(client.td.state, "failed")
        self.assertFalse(client.td.ready.is_set())

    def test_market_data_creation_failure_closes_started_trader(self):
        FakeMdApi.fail_create = RuntimeError("md create failed")
        client = self._client()

        with self.assertRaises(RuntimeError):
            client.start()

        self.assertEqual(FakeTraderApi.instances[-1].release_count, 1)
        self.assertEqual(client.td.state, "closed")
        self.assertEqual(client.md.state, "closed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
