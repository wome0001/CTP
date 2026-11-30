"""可选 PyQt6 调试界面；核心包和命令行均不依赖此模块。

Qt 主线程只绘制界面；连接、查询和关闭在单个后台执行器中串行执行。
SDK 原生回调只写 CtpClient.events，QTimer 在主线程消费，避免跨线程操作控件。
"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from queue import Empty
import sys
import threading
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFormLayout,
                            QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                            QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from ctp import CtpClient, CtpConfig, exception_hint


class JobSignals(QObject):
    finished = pyqtSignal(object)
    failed = pyqtSignal(object)


class MainWindow(QMainWindow):
    def __init__(self, *, config_path="", environment="simnow"):
        super().__init__()
        # Offscreen/精简桌面可能不自动加载系统字体；只使用本机已有字体。
        for font_path in ("C:/Windows/Fonts/msyh.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"):
            if Path(font_path).is_file():
                QFontDatabase.addApplicationFont(font_path)
        families = QFontDatabase.families()
        for family in ("Microsoft YaHei", "Noto Sans CJK SC", "WenQuanYi Micro Hei", "DejaVu Sans"):
            if family in families:
                self.setFont(QFont(family, 10))
                break
        self.setWindowTitle("CTP 底层接口 · PyQt6")
        self.resize(1080, 760)
        self.client = None
        self._busy = False
        self._closing = False
        self._stop = threading.Event()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ctp-ui")
        self.signals = JobSignals()
        self.signals.finished.connect(self._finished)
        self.signals.failed.connect(self._failed)

        self.environment = QComboBox()
        self.environment.addItems(["simnow", "production"])
        self.environment.setCurrentText(environment)
        self.config_path = QLineEdit(config_path)
        browse = QPushButton("选择本地配置")
        browse.clicked.connect(self._browse)
        path_row = QHBoxLayout()
        path_row.addWidget(self.config_path)
        path_row.addWidget(browse)
        form = QFormLayout()
        form.addRow("连接环境", self.environment)
        form.addRow("配置文件", path_row)
        self.connect_button = QPushButton("连接并登录")
        self.disconnect_button = QPushButton("断开连接")
        self.connect_button.clicked.connect(self._connect)
        self.disconnect_button.clicked.connect(self._disconnect)
        self.status = QLabel("未连接；启动界面不会自动连接或发送交易指令。")
        buttons = QHBoxLayout()
        buttons.addWidget(self.connect_button)
        buttons.addWidget(self.disconnect_button)
        buttons.addWidget(self.status, 1)

        self.instrument = QLineEdit()
        self.instrument.setPlaceholderText("有效合约代码，多个以逗号分隔")
        subscribe = QPushButton("订阅行情")
        unsubscribe = QPushButton("取消订阅")
        subscribe.clicked.connect(lambda: self._subscribe(False))
        unsubscribe.clicked.connect(lambda: self._subscribe(True))
        market_row = QHBoxLayout()
        market_row.addWidget(self.instrument, 1)
        market_row.addWidget(subscribe)
        market_row.addWidget(unsubscribe)

        self.channel = QComboBox()
        self.channel.addItems(["td", "md"])
        self.method = QLineEdit("ReqQryTradingAccount")
        self.fields = QPlainTextEdit("{}")
        self.fields.setPlaceholderText("官方请求结构字段 JSON；未知字段会被拒绝。")
        self.fields.setMaximumHeight(150)
        send = QPushButton("发送原始请求")
        send.clicked.connect(self._send)
        command_row = QHBoxLayout()
        command_row.addWidget(self.channel)
        command_row.addWidget(self.method, 1)
        command_row.addWidget(send)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1500)
        layout = QVBoxLayout()
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addLayout(market_row)
        layout.addWidget(QLabel("通用请求：交易操作需填写完整官方结构，API 接受不代表委托成功或成交。"))
        layout.addLayout(command_row)
        layout.addWidget(self.fields)
        layout.addWidget(self.log, 1)
        host = QWidget()
        host.setLayout(layout)
        self.setCentralWidget(host)
        self._action_buttons = (subscribe, unsubscribe, send)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(100)
        self._refresh()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择本地配置", str(ROOT), "JSON (*.json)")
        if path:
            self.config_path.setText(path)

    def _append(self, text):
        self.log.appendPlainText(text)

    def _refresh(self):
        connected = self.client is not None
        self.connect_button.setEnabled(not connected and not self._busy and not self._closing)
        self.disconnect_button.setEnabled(connected and not self._busy)
        self.environment.setEnabled(not connected and not self._busy)
        self.config_path.setEnabled(not connected and not self._busy)
        for button in self._action_buttons:
            button.setEnabled(connected and not self._busy and not self._closing)

    def _submit(self, job, success):
        if self._busy:
            return
        self._busy = True
        self._refresh()
        future = self._executor.submit(job)

        def completed(future):
            try:
                self.signals.finished.emit((future.result(), success))
            except BaseException as error:
                self.signals.failed.emit(error)
        future.add_done_callback(completed)

    def _finished(self, payload):
        self._busy = False
        result, success = payload
        success(result)
        self._refresh()
        if self._closing:
            self._disconnect() if self.client else self.close()

    def _failed(self, error):
        self._busy = False
        message = exception_hint(error)
        self._append(f"{type(error).__name__}：{message}；错误码={getattr(error, 'code', None)}")
        self.status.setText("操作失败；以回调和柜台查询结果为准。")
        self._refresh()
        if self._closing:
            # 关闭自身报错不能无限重试，更不能静默销毁仍在运行的连接。
            if self.client and self.client.td.state == self.client.md.state == "closed":
                self.client = None
            if self.client:
                self._closing = False
                self._refresh()
                QMessageBox.warning(self, "连接未完全关闭", "请保留界面并核查原生连接状态；系统没有自动重试交易指令。")
            else:
                self.close()
        else:
            QMessageBox.warning(self, "CTP 操作异常", message)

    def _connect(self):
        path, environment = self.config_path.text(), self.environment.currentText()
        self._stop.clear()
        self.status.setText("正在连接和登录……")

        def job():
            client = CtpClient(CtpConfig.load(path, environment=environment))
            try:
                client.start()
                for channel in (client.td, client.md):
                    deadline = time.monotonic() + 25
                    while not self._stop.is_set():
                        try:
                            channel.wait_ready(0.1)
                            break
                        except TimeoutError:
                            if time.monotonic() >= deadline:
                                raise
                    if self._stop.is_set():
                        raise InterruptedError("Window is closing")
                return client
            except BaseException:
                client.close()
                raise

        def success(client):
            self.client = client
            self.status.setText("行情/交易已登录")
            self._append("登录完成；未自动确认结算，未自动发送交易指令。")
        self._submit(job, success)

    def _disconnect(self):
        if not self.client:
            return
        client = self.client

        def success(_):
            self.client = None
            self.status.setText("已断开")
            self._append("连接已关闭；未确认指令需另行向柜台查询。")
        self._submit(client.close, success)

    def _subscribe(self, unsubscribe):
        if not self.client:
            return
        instruments = [v.strip() for v in self.instrument.text().split(",") if v.strip()]
        self._submit(lambda: self.client.md.subscribe(instruments, unsubscribe=unsubscribe),
                     lambda _: self._append("订阅请求已提交，以逐合约回调为准。"))

    def _send(self):
        if not self.client:
            return
        try:
            fields = json.loads(self.fields.toPlainText())
            if not isinstance(fields, dict):
                raise ValueError("Expected JSON object")
        except (ValueError, TypeError) as error:
            self._failed(error)
            return
        channel = getattr(self.client, self.channel.currentText())
        method = self.method.text().strip()

        def job():
            request = channel.request(method, fields)
            if request.expects_response:
                return f"请求 #{request.request_id} 已收到完整响应，共 {len(request.wait(15))} 段。"
            return f"请求 #{request.request_id} 已被 API 接受；委托、成交或转账结果以异步回报为准。"
        self._submit(job, self._append)

    def _poll(self):
        if not self.client:
            return
        for _ in range(300):
            try:
                event = self.client.events.get_nowait()
            except Empty:
                break
            if event.notice:
                notice = event.notice
                self._append(f"{event.channel}.{event.name}；代码={notice.code}；{notice.message}")
            elif event.name != "OnRtnDepthMarketData":
                self._append(f"{event.channel}.{event.name}；请求号={event.data.get('nRequestID', '')}")
        self.status.setText(f"TD={self.client.td.state} / MD={self.client.md.state}")

    def closeEvent(self, event):
        # 不在 Qt 线程阻塞 SDK Release，也不在仍有客户端时销毁窗口。
        if self.client or self._busy:
            event.ignore()
            self._closing = True
            self._stop.set()
            self._refresh()
            if not self._busy:
                self._disconnect()
            return
        self.timer.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
        event.accept()


def launch(*, config_path="", environment="simnow"):
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = MainWindow(config_path=config_path, environment=environment)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(launch())
