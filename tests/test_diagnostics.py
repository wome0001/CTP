import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ctp import Event, RequestRejected, ResponseError, CtpError, exception_hint


class DiagnosticTests(unittest.TestCase):
    def event(self, name, data):
        return Event("td", name, data).notice

    def test_local_error_hints_preserve_code(self):
        for code in (-1, -2, -3, -99):
            error = RequestRejected("ReqOrderInsert", code)
            self.assertEqual(error.code, code)
            self.assertTrue(exception_hint(error))

    def test_order_rejection(self):
        notice = self.event("OnRspOrderInsert", {"pRspInfo": {"ErrorID": 31}, "nRequestID": 7})
        self.assertEqual((notice.category, notice.code, notice.request_id), ("order_rejected", 31, 7))

    def test_async_reject_without_error_info_is_still_visible(self):
        self.assertEqual(self.event("OnErrRtnOrderInsert", {}).category, "order_rejected")

    def test_cancel_failure_does_not_claim_order_is_canceled(self):
        notice = self.event("OnErrRtnOrderAction", {"pRspInfo": {"ErrorID": 26}})
        self.assertTrue(notice.uncertain)
        self.assertIn("可能仍有效", notice.message)

    def test_reject_from_order_submit_status(self):
        for status, category in (("4", "order_rejected"), ("5", "cancel_or_modify_rejected"), ("6", "cancel_or_modify_rejected")):
            self.assertEqual(self.event("OnRtnOrder", {"pOrder": {"OrderSubmitStatus": status}}).category, category)

    def test_canceled_status_alone_is_not_a_submit_rejection(self):
        self.assertIsNone(self.event("OnRtnOrder", {"pOrder": {"OrderStatus": "5", "OrderSubmitStatus": "3"}}))

    def test_unknown_order_and_disconnect_remain_uncertain(self):
        self.assertTrue(self.event("OnRtnOrder", {"pOrder": {"OrderStatus": "a"}}).uncertain)
        self.assertTrue(self.event("OnFrontDisconnected", {"nReason": 4097}).uncertain)

    def test_callback_failure_and_heartbeat_hints(self):
        self.assertEqual(self.event("CallbackFailure", {}).category, "callback_failure")
        self.assertEqual(self.event("OnHeartBeatWarning", {}).category, "heartbeat_warning")

    def test_success_response_is_not_called_a_fill(self):
        self.assertIsNone(self.event("OnRspOrderInsert", {"pRspInfo": {"ErrorID": 0}}))

    def test_safe_messages_do_not_echo_server_or_exception_secrets(self):
        secret = "private-password-placeholder"
        error = ResponseError(3, secret)
        self.assertNotIn(secret, exception_hint(error))
        self.assertNotIn(secret, exception_hint(ValueError(secret)))
        self.assertNotIn(secret, self.event("OnRspOrderInsert", {"pRspInfo": {"ErrorID": 3, "ErrorMsg": secret}}).message)

    def test_timeout_hint_does_not_recommend_blind_resubmission(self):
        self.assertIn("不自动重发", exception_hint(TimeoutError()))

    def test_not_logged_in_and_query_rate_have_specific_hints(self):
        self.assertIn("尚未登录", exception_hint(CtpError("Channel is not logged in")))
        self.assertIn("1.05", exception_hint(CtpError("Query rate limit: wait at least 1.05 seconds between queries")))

    def test_bank_transfer_embedded_error_is_not_silenced(self):
        notice = self.event("OnRtnFromBankToFutureByFuture", {"pRspTransfer": {"ErrorID": 101, "ErrorMsg": "private-placeholder"}})
        self.assertEqual(notice.code, 101)
        self.assertNotIn("private-placeholder", notice.message)


if __name__ == "__main__":
    unittest.main()
