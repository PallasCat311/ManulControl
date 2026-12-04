from collections import deque
from datetime import datetime
from pathlib import Path
import shutil
import sys

import psutil
from PySide6.QtCore import QPointF, QProcess, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QMainWindow, QProgressBar, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)
import hardware as hw
from fan_control import FanControl
from update_dialog import UpdateDialog
from updates import VERSION

HERE = Path(__file__).resolve().parent
EMPTY = "Нет данных"
STATE = {"Charging": "Заряжается", "Discharging": "Разряжается", "Full": "Заряжен",
         "Not charging": "Без зарядки", "Unknown": "Состояние неизвестно"}
GPU_STATE = {"active": "Активна", "suspended": "В режиме сна", "suspending": "Переходит в сон",
             "resuming": "Пробуждается", "unsupported": "Энергосбережение недоступно"}


def dec(value, digits=1):
    return f"{value:.{digits}f}".replace(".", ",")


def label(text="", name="", parent=None):
    item = QLabel(text, parent)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setObjectName(name)
    return item


class Trend(QWidget):
    """Last minute of actual CPU readings on a fixed 0–100% scale."""
    def __init__(self):
        super().__init__()
        self.points = deque(maxlen=60)
        self.setFixedHeight(15)
        self.setToolTip("Загрузка процессора за последнюю минуту · шкала 0–100 %")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width, height = self.width() - 2, self.height() - 3
        painter.setPen(QPen(QColor("#35443b"), 1))
        painter.drawLine(1, height + 1, width, height + 1)
        if self.points:
            capacity = self.points.maxlen
            coords = [QPointF(1 + width * (capacity - len(self.points) + i) / (capacity - 1),
                              1 + height * (1 - value / 100)) for i, value in enumerate(self.points)]
            painter.setPen(QPen(QColor("#60aa99"), 1.8))
            painter.drawPolyline(QPolygonF(coords))
            painter.drawPoint(coords[-1])


def bar(name):
    item = QProgressBar()
    item.setAccessibleName(name)
    item.setRange(0, 100)
    item.setTextVisible(False)
    item.setFixedHeight(5)
    return item


class Metric(QFrame):
    def __init__(self, title, graph=False):
        super().__init__()
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(17, 13, 17, 13)
        layout.setSpacing(5)
        layout.addWidget(label(title, "metricTitle"))
        self.value = label("—", "value")
        self.detail = label("", "detail")
        layout.addWidget(self.value)
        layout.addWidget(self.detail)
        layout.addStretch()
        self.indicator = Trend() if graph else bar(title)
        layout.addWidget(self.indicator)

    def usage(self, percent, detail):
        self.value.setText(dec(percent, 0) + " %")
        self.detail.setText(detail)
        self.indicator.setValue(round(percent))


def section(title):
    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(17, 14, 17, 14)
    layout.setSpacing(9)
    layout.addWidget(label(title, "sectionTitle"))
    return box, layout


def row(layout, title, value="", name="reading"):
    line = QHBoxLayout()
    line.addWidget(label(title, "detail"))
    line.addStretch()
    output = label(value, name)
    line.addWidget(output)
    layout.addLayout(line)
    return output


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Manul Control")
        self.setMinimumSize(680, 480)
        self.resize(830, 645)
        self.cards = hw.display_devices()
        self.nvidia = None
        self.command = QProcess(self)
        self.command.finished.connect(self.gpu_done)
        self.command.errorOccurred.connect(self.gpu_error)
        self.deadline = QTimer(self, singleShot=True)
        self.deadline.timeout.connect(self.command.kill)
        self.battery_widgets = {}
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QFrame()
        header.setObjectName("header")
        top = QHBoxLayout(header)
        top.setContentsMargins(20, 10, 22, 10)
        icon = QLabel()
        icon.setPixmap(QIcon(str(HERE / "icon.svg")).pixmap(32, 32))
        top.addWidget(icon)
        top.addWidget(label("Manul Control", "brand"))
        top.addStretch()
        top.addWidget(label(VERSION, "version"))
        updates = QPushButton("Обновления")
        updates.setObjectName("primary")
        updates.clicked.connect(self.show_updates)
        top.addWidget(updates)
        outer.addWidget(header)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(22, 15, 22, 17)
        layout.setSpacing(11)
        title = QHBoxLayout()
        heading = QVBoxLayout()
        heading.setSpacing(2)
        machine = hw.read(Path("/sys/class/dmi/id/product_version")) or hw.read(Path("/sys/class/dmi/id/product_name"))
        self.battery_names = {"BAT0": "Встроенная · BAT0", "BAT1": "Съёмная · BAT1"} if machine == "ThinkPad T480" else {}
        heading.addWidget(label(machine or "Система", "title"))
        heading.addWidget(label(hw.cpu_model() or EMPTY, "detail"))
        title.addLayout(heading)
        title.addStretch()
        self.stamp = label("", "detail")
        title.addWidget(self.stamp)
        layout.addLayout(title)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        self.cpu = Metric("Процессор", graph=True)
        self.mem = Metric("Оперативная память")
        self.disk = Metric("Системный раздел  /")
        for i, metric in enumerate((self.cpu, self.mem, self.disk)):
            grid.addWidget(metric, 0, i)
            grid.setColumnStretch(i, 1)
        layout.addLayout(grid)

        middle = QHBoxLayout()
        middle.setSpacing(10)
        energy, self.energy_layout = section("Питание")
        self.ac = row(self.energy_layout, "Источник")
        self.no_battery = label("Аккумуляторы не обнаружены", "detail")
        self.energy_layout.addWidget(self.no_battery)
        self.energy_layout.addStretch()
        thermo, temp_layout = section("Температура и охлаждение")
        self.temp = row(temp_layout, "Процессор")
        self.fan = row(temp_layout, "Вентилятор")
        self.cores = label("", "detail")
        self.cores.setWordWrap(True)
        temp_layout.addWidget(self.cores)
        self.cooling = FanControl(self.fan)
        temp_layout.addWidget(self.cooling)
        temp_layout.addStretch()
        middle.addWidget(energy, 1)
        middle.addWidget(thermo, 1)
        layout.addLayout(middle)

        graphics, gpu_layout = section("Графика")
        self.gpu_rows = {card["address"]: row(gpu_layout, card["name"]) for card in self.cards}
        if not self.cards:
            gpu_layout.addWidget(label(EMPTY, "detail"))
        actions = QHBoxLayout()
        self.gpu_status = label("", "detail")
        self.gpu_status.setWordWrap(True)
        actions.addWidget(self.gpu_status, 1)
        self.query = QPushButton("Показания NVIDIA")
        self.query.setObjectName("primary")
        self.query.clicked.connect(self.gpu_query)
        actions.addWidget(self.query)
        gpu_layout.addLayout(actions)
        self.has_nvidia = any(c["vendor"] == "0x10de" for c in self.cards)
        self.query.setVisible(self.has_nvidia)
        layout.addWidget(graphics)
        layout.addStretch()
        self.clocks = []
        self.fast(first=True)
        self.memory()
        self.slow()
        self.storage()
        for ms, callback in ((1000, self.fast), (2000, self.memory), (5000, self.slow), (60000, self.storage)):
            clock = QTimer(self)
            if ms == 1000:
                clock.setTimerType(Qt.TimerType.PreciseTimer)
            clock.timeout.connect(callback)
            clock.start(ms)
            self.clocks.append(clock)

    def show_updates(self):
        dialog = UpdateDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def fast(self, first=False):
        # The initial call primes psutil for the first one-second CPU sample.
        load = psutil.cpu_percent(interval=None)
        if first:
            self.cpu.detail.setText("Первый замер через 1 с")
        else:
            self.cpu.detail.setText(f"{psutil.cpu_count(logical=True) or '—'} логических процессоров")
            self.cpu.value.setText(dec(load, 0) + " %")
            self.cpu.indicator.points.append(load)
            self.cpu.indicator.update()
        heat = hw.sensors()
        self.temp.setText(EMPTY if heat["cpu_c"] is None else dec(heat["cpu_c"], 0) + " °C")
        self.cores.setText("   ·   ".join(f"{name.replace('Core', 'Ядро')}  {dec(v,0)}°" for name, v in heat["cores"]))
        self.cooling.fallback_rpm = heat["fan_rpm"]
        self.cooling.refresh()
        self.stamp.setText("Обновлено в " + datetime.now().strftime("%H:%M:%S"))

    def memory(self):
        ram = psutil.virtual_memory()
        self.mem.usage(ram.percent, f"{dec((ram.total - ram.available) / 2**30)} из {dec(ram.total / 2**30)} ГиБ")

    def storage(self):
        disk = hw.storage()
        if disk:
            self.disk.usage(disk["percent"], f"{dec(disk['free'] / 2**30, 0)} ГиБ доступно")
            self.disk.setToolTip(f"Занято {dec(disk['used'] / 2**30)} из {dec(disk['total'] / 2**30)} ГиБ")
        else:
            self.disk.value.setText("—")
            self.disk.detail.setText(EMPTY)
            self.disk.indicator.setValue(0)
            self.disk.setToolTip("")

    def slow(self):
        power = hw.power()
        self.ac.setText({True: "От сети", False: "От батареи", None: EMPTY}[power["ac"]])
        self.no_battery.setVisible(not power["batteries"])
        present = {b["name"] for b in power["batteries"]}
        for name in set(self.battery_widgets) - present:
            self.battery_widgets.pop(name)[0].deleteLater()
        for battery in power["batteries"]:
            name = battery["name"]
            if name not in self.battery_widgets:
                widget = QWidget()
                line = QVBoxLayout(widget)
                line.setContentsMargins(0, 2, 0, 2)
                line.setSpacing(3)
                reading = row(line, self.battery_names.get(name, name))
                detail = label("", "detail")
                line.addWidget(detail)
                self.energy_layout.insertWidget(self.energy_layout.count()-1, widget)
                self.battery_widgets[name] = widget, reading, detail
            _, reading, detail = self.battery_widgets[name]
            percent = battery["percent"]
            reading.setText(EMPTY if percent is None else f"{percent} %")
            text = STATE.get(battery["status"], battery["status"] or EMPTY)
            if battery["energy_wh"] is not None and battery["full_wh"] is not None:
                text += f"  ·  {dec(battery['energy_wh'])} / {dec(battery['full_wh'])} Вт·ч"
            wear = battery["wear_percent"]
            wear_text = "нет данных" if wear is None else dec(wear) + " %"
            detail.setText(f"{text}\nИзнос батареи · {wear_text}")
        cards = hw.gpu_runtime(self.cards)
        for card in cards:
            self.gpu_rows[card["address"]].setText(GPU_STATE.get(card["runtime"], card["runtime"] or EMPTY))
        for addr in set(self.gpu_rows) - {card["address"] for card in cards}:
            self.gpu_rows[addr].setText(EMPTY)
        self.nvidia = next((c for c in cards if c["vendor"] == "0x10de"), None)
        enabled = bool(hw.nvidia_args(self.nvidia) and shutil.which("nvidia-smi"))
        self.query.setEnabled(enabled and self.command.state() == QProcess.ProcessState.NotRunning)
        if self.has_nvidia and not enabled:
            self.queried = False
            self.gpu_status.setText("Подробные показания доступны при активной карте с драйвером NVIDIA.")
        elif enabled and not getattr(self, "queried", False):
            self.gpu_status.setText("Загрузка и температура по запросу.")

    def gpu_query(self):
        # Re-read runtime immediately before each explicit, device-specific query.
        current = hw.gpu_runtime([self.nvidia]) if self.nvidia else []
        args = hw.nvidia_args(current[0] if current else None)
        binary = shutil.which("nvidia-smi")
        if not args or not binary:
            self.slow()
            return
        self.queried = True
        self.query.setEnabled(False)
        self.gpu_status.setText("Чтение показаний…")
        self.command.start(binary, args)
        self.deadline.start(3500)

    def gpu_error(self, error):
        self.deadline.stop()
        self.gpu_status.setText("Драйвер не вернул показания.")

    def gpu_done(self, code, status):
        self.deadline.stop()
        output = bytes(self.command.readAllStandardOutput()).decode(errors="replace").strip().split(",")
        if code == 0 and len(output) == 2:
            load, temperature = [part.strip() for part in output]
            self.gpu_status.setText(f"Замер {datetime.now():%H:%M:%S}  ·  " +
                                    (f"{load} %" if load.isdigit() else EMPTY) + "  ·  " +
                                    (f"{temperature} °C" if temperature.isdigit() else EMPTY))
        else:
            self.gpu_status.setText("Драйвер не вернул показания.")
        self.slow()

    def closeEvent(self, event):
        for timer in self.clocks:
            timer.stop()
        self.deadline.stop()
        if self.command.state() != QProcess.ProcessState.NotRunning:
            self.command.kill()
            self.command.waitForFinished(700)
        super().closeEvent(event)


def run():
    app = QApplication(sys.argv[:1])
    app.setApplicationName("manul-control")
    app.setApplicationDisplayName("Manul Control")
    app.setDesktopFileName("manul-control")
    app.setWindowIcon(QIcon(str(HERE / "icon.svg")))
    app.setStyle("Fusion")
    from night_palette import apply_night_palette
    apply_night_palette(app)
    font = QFont()
    font.setFamilies(["Inter", "Noto Sans", "Sans Serif"])
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet((HERE / "style.qss").read_text())
    window = Window()
    window.show()
    return app.exec()
