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

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, Qt
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFormLayout,
                            QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
                            QPlainTextEdit, QPushButton, QVBoxLayout, QWidget, QSplitter, QTabWidget,
                            QTableWidget, QTableWidgetItem, QHeaderView, QSpinBox, QDoubleSpinBox, QGroupBox)

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from ctp import CtpClient, CtpConfig, exception_hint


# 后台任务通过 Qt 信号把结果交还主线程，避免工作线程直接修改控件。
class JobSignals(QObject):
    finished = pyqtSignal(object)
    failed = pyqtSignal(object)


# 交互界面共享底层客户端；显示和本地接受不构成柜台业务确认。
class MainWindow(QMainWindow):
    # 构建菜单、行情、委托、成交与交易输入区域，并初始化后台执行器和本地显示缓存。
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
        self.resize(1480, 880)
        self._orders = {}
        self._market_rows = {}
        self._order_rows = {}
        self._order_live = set()
        self._order_conflicts = set()
        self._trades_seen = set()
        self._market_exchanges = {}
        self._next_order_ref = None
        self._order_session = None
        self._high_order_ref = 0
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
        # 左侧交易组件、右侧监控表，与 VeighNa 主界面的功能分区一致。
        self.exchange = QComboBox()
        self.exchange.addItems(["SHFE", "INE", "DCE", "CZCE", "CFFEX", "GFEX"])
        self.trade_instrument = QLineEdit()
        self.side = QComboBox()
        self.side.addItems(["买", "卖"])
        self.offset = QComboBox()
        self.offset.addItems(["开仓", "平仓", "平今", "平昨"])
        self.price = QDoubleSpinBox()
        self.price.setDecimals(4)
        self.price.setRange(0.0001, 1000000000)
        self.price.setValue(1)
        self.quantity = QSpinBox()
        self.quantity.setRange(1, 1000000)
        ticket = QFormLayout()
        for label, widget in (("交易所", self.exchange), ("合约代码", self.trade_instrument),
                              ("方向", self.side), ("开平", self.offset), ("限价", self.price),
                              ("数量（手）", self.quantity)):
            ticket.addRow(label, widget)
        order_button = QPushButton("提交限价委托")
        order_button.clicked.connect(self._place_order)
        cancel_button = QPushButton("撤销选中委托")
        cancel_button.clicked.connect(self._cancel_order)
        query_button = QPushButton("查询委托")
        query_button.clicked.connect(self._query_orders)
        left = QVBoxLayout()
        left.addWidget(QLabel("交易"))
        left.addLayout(ticket)
        left.addWidget(order_button)
        left.addWidget(cancel_button)
        left.addWidget(query_button)
        query_trades = QPushButton("查询成交")
        query_trades.clicked.connect(self._query_trades)
        left.addWidget(query_trades)
        left.addWidget(QLabel("仅限价单；回报及柜台查询决定实际状态。"))
        left.addStretch()
        left_widget = QWidget()
        left_widget.setLayout(left)
        left_widget.setMaximumWidth(300)

        self.market_table = self._table(["合约", "交易所", "最新价", "买价", "买量", "卖价", "卖量", "成交量", "时间"])
        self.orders_table = self._table(["合约", "交易所", "委托编号", "方向", "开平", "价格", "数量", "成交", "状态", "状态信息"])
        self.trades_table = self._table(["合约", "交易所", "成交编号", "委托编号", "方向", "开平", "价格", "数量", "时间"])
        self.orders_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.market_table.cellDoubleClicked.connect(self._select_market)
        # 行情和委托同时可见，成交与日志位于下方监控区。
        def panel(title, widget):
            box = QGroupBox(title)
            layout = QVBoxLayout(box)
            layout.addWidget(widget)
            return box
        monitors = QSplitter(Qt.Orientation.Horizontal)
        monitors.addWidget(panel("行情", self.market_table))
        monitors.addWidget(panel("委托", self.orders_table))
        monitors.setSizes([550, 650])
        tabs = QTabWidget()
        tabs.addTab(self.trades_table, "成交")
        tabs.addTab(self.log, "日志")
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.addLayout(command_row)
        advanced_layout.addWidget(self.fields)
        advanced_layout.addWidget(QLabel("原始请求的交易结果以异步回报为准。"))
        advanced_layout.addStretch()
        tabs.addTab(advanced, "原始请求")
        right = QSplitter(Qt.Orientation.Vertical)
        right.addWidget(monitors)
        right.addWidget(tabs)
        right.setSizes([440, 260])
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(left_widget)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        layout = QVBoxLayout()
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addLayout(market_row)
        layout.addWidget(split, 1)
        host = QWidget()
        host.setLayout(layout)
        self.setCentralWidget(host)
        menu = self.menuBar()
        connection_menu = menu.addMenu("连接")
        connection_menu.addAction("连接并登录", self._connect)
        connection_menu.addAction("断开连接", self._disconnect)
        view_menu = menu.addMenu("视图")
        for index, label in enumerate(("成交", "日志", "原始请求")):
            view_menu.addAction(label, lambda checked=False, i=index: tabs.setCurrentIndex(i))
        menu.addMenu("功能")
        help_menu = menu.addMenu("帮助")
        help_menu.addAction("操作提示", lambda: QMessageBox.information(self, "操作提示", "订阅输入合约；双击行情填入交易合约。委托和撤单以柜台回报为准。"))
        self._action_buttons = (subscribe, unsubscribe, send, order_button, cancel_button, query_button, query_trades)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(100)
        self._refresh()

    # 仅选择本地配置路径，不在界面中复制或展示配置内容。
    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择本地配置", str(ROOT), "JSON (*.json)")
        if path:
            self.config_path.setText(path)

    # 向界面日志追加提示；调用方应避免传入账号凭据及私密原始事件。
    def _append(self, text):
        self.log.appendPlainText(text)

    # 根据连接、后台任务及关闭状态调整控件可用性。
    def _refresh(self):
        connected = self.client is not None
        self.connect_button.setEnabled(not connected and not self._busy and not self._closing)
        self.disconnect_button.setEnabled(connected and not self._busy)
        self.environment.setEnabled(not connected and not self._busy)
        self.config_path.setEnabled(not connected and not self._busy)
        for button in self._action_buttons:
            button.setEnabled(connected and not self._busy and not self._closing)

    # 后台串行执行耗时任务，通过信号将完成或失败送回 Qt 主线程。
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

    # 主线程处理任务成功结果；窗口关闭期间继续释放客户端。
    def _finished(self, payload):
        self._busy = False
        result, success = payload
        success(result)
        self._refresh()
        if self._closing:
            self._disconnect() if self.client else self.close()

    # 安全展示异常提示；关闭失败时保留界面和连接状态，不自动重发交易。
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

    # 后台创建客户端并等待两个通道就绪；中途关闭或失败时释放资源。
    def _connect(self):
        if self.client or self._busy or self._closing:
            return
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
            self._next_order_ref = None
            self._order_session = None
            self._orders.clear()
            self.orders_table.setRowCount(0)
            self.trades_table.setRowCount(0)
            self._order_rows.clear()
            self._order_live.clear()
            self._order_conflicts.clear()
            self._trades_seen.clear()
            self._clear_market()
            self.client = client
            self.status.setText("行情/交易已登录")
            self._append("登录完成；未自动确认结算，未自动发送交易指令。")
        self._submit(job, success)

    # 在后台释放客户端；未确认订单仍须通过柜台查询，不因断开而消失。
    def _disconnect(self):
        if not self.client or self._busy:
            return
        client = self.client

        def success(_):
            self.client = None
            self._next_order_ref = None
            self._order_session = None
            self.status.setText("已断开")
            self._append("连接已关闭；未确认指令需另行向柜台查询。")
        self._submit(client.close, success)

    # 将输入的合约列表交给行情通道；逐合约成功或失败以回调为准。
    def _subscribe(self, unsubscribe):
        if not self.client:
            return
        instruments = [v.strip() for v in self.instrument.text().split(",") if v.strip()]
        self._submit(lambda: self.client.md.subscribe(instruments, unsubscribe=unsubscribe),
                     lambda _: self._append("订阅请求已提交，以逐合约回调为准。"))

    # 通用请求入口接受 JSON 字段；可能执行真实业务，用户必须核对所选环境和指令。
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

    # Qt 定时器批量消费共享事件并刷新界面；原生回调不直接操作 Qt 控件。
    def _poll(self):
        if not self.client:
            return
        for _ in range(300):
            try:
                event = self.client.events.get_nowait()
            except Empty:
                break
            self._display_event(event)
            if event.notice:
                notice = event.notice
                self._append(f"{event.channel}.{event.name}；代码={notice.code}；{notice.message}")
            elif event.name != "OnRtnDepthMarketData":
                self._append(f"{event.channel}.{event.name}；请求号={event.data.get('nRequestID', '')}")
        self.status.setText(f"TD={self.client.td.state} / MD={self.client.md.state}")

    # 构建只读表格；表中状态是已接收快照，不保证与此刻柜台完全同步。
    @staticmethod
    def _table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setDefaultSectionSize(90)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    # 将事件字段显示为文本；空字段显示为空字符串。
    @staticmethod
    def _write_row(table, row, values):
        for column, value in enumerate(values):
            table.setItem(row, column, QTableWidgetItem(str(value if value is not None else "")))

    # 选择行情行后带入合约和交易所；交易所缺失时要求人工核对。
    def _select_market(self, row, _column):
        item = self.market_table.item(row, 0)
        if item:
            self.trade_instrument.setText(item.text())
            exchange = self._market_exchanges.get(item.text(), "")
            index = self.exchange.findText(exchange)
            if index >= 0:
                self.exchange.setCurrentIndex(index)
            else:
                self.exchange.setCurrentIndex(-1)
                QMessageBox.warning(self, "交易所", "行情未提供有效交易所，请手动选择并核对。")

    # 按事件类型更新行情、委托和成交；查询与实时回报冲突时暂停该行撤单。
    def _display_event(self, event):
        data = event.data
        if event.name in ("OnRspOrderInsert", "OnErrRtnOrderInsert", "OnRspOrderAction", "OnErrRtnOrderAction") and event.notice:
            field = data.get("pInputOrder") or data.get("pInputOrderAction") or data.get("pOrderAction") or {}
            self._append(f"交易指令回报：合约={field.get('InstrumentID', '')} 委托编号={field.get('OrderRef', '')}；请结合错误码核对柜台。")
        if event.name == "OnRtnDepthMarketData":
            tick = data.get("pDepthMarketData") or {}
            symbol = tick.get("InstrumentID", "")
            if not symbol:
                return
            if symbol not in self._market_rows:
                self._market_rows[symbol] = self.market_table.rowCount()
                self.market_table.insertRow(self.market_table.rowCount())
            self._market_exchanges[symbol] = tick.get("ExchangeID", "")
            keys = ("InstrumentID", "ExchangeID", "LastPrice", "BidPrice1", "BidVolume1", "AskPrice1", "AskVolume1", "Volume", "UpdateTime")
            self._write_row(self.market_table, self._market_rows[symbol], [tick.get(k, "") for k in keys])
        elif event.name in ("OnRtnOrder", "OnRspQryOrder"):
            order = data.get("pOrder") or {}
            if not order:
                return
            key = (order.get("FrontID"), order.get("SessionID"), str(order.get("OrderRef", "")))
            previous = self._orders.get(key)
            if event.name == "OnRspQryOrder" and key in self._order_live:
                # 实时回报和查询快照不一致时，不用可能过时的查询覆盖实时值。
                if previous and (previous.get("OrderStatus"), previous.get("VolumeTraded")) != (order.get("OrderStatus"), order.get("VolumeTraded")):
                    self._order_conflicts.add(key)
                    row = self._order_rows[key]
                    self.orders_table.setItem(row, 8, QTableWidgetItem("状态冲突，请核对"))
                    self._append("委托查询与实时回报冲突；禁止从此行撤单，请重新核对柜台状态。")
                return
            if event.name == "OnRtnOrder":
                self._order_live.add(key)
                self._order_conflicts.discard(key)
            self._orders[key] = order
            if key not in self._order_rows:
                self._order_rows[key] = self.orders_table.rowCount()
                self.orders_table.insertRow(self.orders_table.rowCount())
            labels = {"0": "全部成交", "1": "部分成交（可撤）", "2": "部分成交（不可撤）", "3": "未成交（可撤）", "4": "未成交（不可撤）", "5": "已撤销", "a": "未知", "b": "尚未触发", "c": "已触发"}
            vals = [order.get(k, "") for k in ("InstrumentID", "ExchangeID", "OrderRef", "Direction", "CombOffsetFlag", "LimitPrice", "VolumeTotalOriginal", "VolumeTraded")]
            vals[3] = {"0": "买", "1": "卖"}.get(str(vals[3]), str(vals[3]))
            vals[4] = {"0": "开仓", "1": "平仓", "3": "平今", "4": "平昨"}.get(str(vals[4]), str(vals[4]))
            vals += [labels.get(str(order.get("OrderStatus", "")), str(order.get("OrderStatus", ""))), order.get("StatusMsg", "")]
            if str(order.get("OrderSubmitStatus", "")) == "4":
                vals[8] = "报单被拒绝"
            self._write_row(self.orders_table, self._order_rows[key], vals)
        elif event.name in ("OnRtnTrade", "OnRspQryTrade"):
            trade = data.get("pTrade") or {}
            if trade:
                key = (str(trade.get("TradingDay") or trade.get("TradeDate") or ""),
                       str(trade.get("ExchangeID") or ""), str(trade.get("TradeID") or ""))
                if key[2] and key in self._trades_seen:
                    return
                if key[2]:
                    self._trades_seen.add(key)
                row = self.trades_table.rowCount()
                self.trades_table.insertRow(row)
                keys = ("InstrumentID", "ExchangeID", "TradeID", "OrderRef", "Direction", "OffsetFlag", "Price", "Volume", "TradeTime")
                self._write_row(self.trades_table, row, [trade.get(k, "") for k in keys])
        elif event.name == "OnFrontDisconnected" and event.channel == "td":
            self._order_session = None
            self._next_order_ref = None
            self._orders.clear()
            self._order_rows.clear()
            self._order_live.clear()
            self._order_conflicts.clear()
            self.orders_table.setRowCount(0)
            self._append("交易连接断开；委托状态可能未知，重连后先查询委托和成交。")

        elif event.name == "OnFrontDisconnected" and event.channel == "md":
            self._clear_market()
            self._append("行情连接断开，旧报价已清除。")

    # 断线或重连时清除旧行情，避免把失效报价当作新行情。
    def _clear_market(self):
        self._market_rows.clear()
        self._market_exchanges.clear()
        self.market_table.setRowCount(0)

    # 手动提交委托查询，响应及实时事件共同进入同一事件流。
    def _query_orders(self):
        if not self.client:
            return
        config = self.client.config
        self._submit(lambda: self.client.td.request("ReqQryOrder", {"BrokerID": config.broker_id, "InvestorID": config.user_id}).wait(15),
                     lambda rows: self._append(f"委托查询完成，共 {len(rows)} 条响应；请核对委托状态。"))

    # 手动提交成交查询；界面做有限去重，持久化成交账本由上层负责。
    def _query_trades(self):
        if not self.client:
            return
        config = self.client.config
        self._submit(lambda: self.client.td.request("ReqQryTrade", {"BrokerID": config.broker_id, "InvestorID": config.user_id}).wait(15),
                     lambda rows: self._append(f"成交查询完成，共 {len(rows)} 条响应。"))

    # 用户确认后按会话生成委托号并提交限价单；锁内防止断线重登时使用旧会话。
    def _place_order(self):
        if not self.client:
            return
        td, cfg = self.client.td, self.client.config
        symbol = self.trade_instrument.text().strip()
        exchange = self.exchange.currentText()
        price, volume = self.price.value(), self.quantity.value()
        direction = "0" if self.side.currentIndex() == 0 else "1"
        offset = ("0", "1", "3", "4")[self.offset.currentIndex()]
        if not exchange:
            QMessageBox.warning(self, "参数错误", "请选择交易所。")
            return
        if not symbol or not symbol.isascii() or not symbol.isalnum():
            QMessageBox.warning(self, "参数错误", "请输入有效的 ASCII 合约代码。")
            return
        summary = f"{self.environment.currentText()}  {exchange} {symbol}\n{self.side.currentText()} {self.offset.currentText()}  {volume} 手  限价 {price}\n\n请核对合约和方向。"
        if QMessageBox.question(self, "确认报单", summary) != QMessageBox.StandardButton.Yes:
            return
        def job():
            # 会话锁覆盖编号分配和发送，避免断线重登期间使用旧会话编号。
            with td._lock:
                if not td.ready.is_set():
                    raise ValueError("交易通道未登录，请先重新连接并核对委托。")
                login = td.login
                session = (login.get("FrontID"), login.get("SessionID"), login.get("TradingDay"))
                if None in session or not session[2]:
                    raise ValueError("登录会话信息不完整，不能提交委托。")
                if self._order_session != session:
                    # 登录返回的最大编号只覆盖该柜台会话；本进程另保留已分配高水位。
                    max_ref = str(login.get("MaxOrderRef") or "0").strip()
                    if not max_ref.isdigit():
                        raise ValueError("柜台返回的最大委托编号无效。")
                    self._next_order_ref = max(int(max_ref) + 1, self._high_order_ref + 1, 100000000 + int(time.time()) % 500000000)
                    self._order_session = session
                ref = self._next_order_ref
                if ref > 2147483647:
                    raise ValueError("委托编号已用尽。")
                self._next_order_ref += 1  # 即使发送失败也不重用
                self._high_order_ref = ref
                fields = {"BrokerID": cfg.broker_id, "InvestorID": cfg.user_id, "UserID": cfg.user_id,
                          "InstrumentID": symbol, "ExchangeID": exchange, "OrderRef": str(ref),
                          "OrderPriceType": "2", "Direction": direction, "CombOffsetFlag": offset,
                          "CombHedgeFlag": "1", "LimitPrice": price, "VolumeTotalOriginal": volume,
                          "TimeCondition": "3", "VolumeCondition": "1", "MinVolume": 1,
                          "ContingentCondition": "1", "ForceCloseReason": "0", "IsAutoSuspend": 0,
                          "UserForceClose": 0}
                td.request("ReqOrderInsert", fields, expect_response=False)
                return ref
        self._submit(job, lambda ref: self._append(f"委托 {ref} 已被本地 API 接受；等待柜台回报，不能视为成交。"))

    # 仅对显示可撤且具有交易所编号的委托，经确认后发撤；最终状态以柜台为准。
    def _cancel_order(self):
        if not self.client:
            return
        row = self.orders_table.currentRow()
        keys = [key for key, index in self._order_rows.items() if index == row]
        if not keys:
            QMessageBox.warning(self, "撤单", "请先在委托表选择一笔委托。")
            return
        if keys[0] in self._order_conflicts:
            QMessageBox.warning(self, "撤单", "委托回报与查询冲突，请先核对柜台。")
            return
        order = dict(self._orders[keys[0]])
        if str(order.get("OrderStatus")) not in ("1", "3") or not str(order.get("OrderSysID") or "").strip() or not order.get("ExchangeID"):
            # 无法确定可撤状态或缺少交易所订单标识时，禁止从该行发送撤单。
            QMessageBox.warning(self, "撤单", "该委托没有可撤状态或交易所编号；请先查询并核对。")
            return
        if QMessageBox.question(self, "确认撤单", f"撤销 {order.get('ExchangeID')} {order.get('InstrumentID')} 委托 {order.get('OrderRef')}？") != QMessageBox.StandardButton.Yes:
            return
        td, cfg = self.client.td, self.client.config
        fields = {"BrokerID": cfg.broker_id, "InvestorID": cfg.user_id, "UserID": cfg.user_id,
                  "InstrumentID": order["InstrumentID"], "ExchangeID": order["ExchangeID"],
                  "OrderSysID": order["OrderSysID"], "ActionFlag": "0"}
        self._submit(lambda: td.request("ReqOrderAction", fields, expect_response=False),
                     lambda _: self._append("撤单请求已被本地 API 接受；最终结果以柜台回报为准。"))

    # 窗口关闭先停止等待并异步释放客户端，避免阻塞主线程或丢弃仍运行的连接。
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


# 创建或复用 QApplication 并启动窗口；系统须具备适配的 PyQt 与显示环境。
def launch(*, config_path="", environment="simnow"):
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = MainWindow(config_path=config_path, environment=environment)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(launch())
