from collections import deque
from datetime import datetime
from pathlib import Path
import os
import shutil
import sys
import time

import psutil
from PySide6.QtCore import QPointF, QProcess, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QMainWindow, QProgressBar, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget, QDialog, QDialogButtonBox, QMessageBox,
                               QPlainTextEdit, QRadioButton)
import hardware as hw
import fan_control as fan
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
        headings = QHBoxLayout()
        headings.addWidget(label(title, "metricTitle"))
        layout.addLayout(headings)
        self.value = label("—", "value")
        self.detail = label("", "detail")
        values = QHBoxLayout()
        values.addWidget(self.value)
        if graph:
            headings.addStretch()
            headings.addWidget(label("Мощность", "metricTitle"))
            values.addStretch()
            self.watts = label("— Вт", "watts")
            self.watts.setAccessibleName("Мощность процессора")
            values.addWidget(self.watts)
            self.enable = QPushButton("Включить")
            self.enable.setObjectName("diagnostic")
            self.enable.setAccessibleName("Включить измерение мощности процессора")
            values.addWidget(self.enable)
        layout.addLayout(values)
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


class ModeButton(QRadioButton):
    def nextCheckState(self):
        # Only the controller's readback selects a mode.
        pass


class FanControl(QWidget):
    def __init__(self, rpm_label):
        super().__init__()
        self.rpm_label = rpm_label
        self.fallback_rpm = None
        self.operation = ""
        self.next_mode = ""
        self.closing = False
        self.message = ""
        self.details = ""
        self.authorized = False
        self.permission = "Проверяем права…"
        self.policy_detail = ""
        self.ready = False
        self.compatible = fan.FAN.exists() or "thinkpad" in fan.model().lower()
        self.buttons = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(label("Режим охлаждения", "metricTitle"))
        for mode, title in fan.MODES.items():
            button = ModeButton(title)
            button.setAutoExclusive(False)
            button.clicked.connect(lambda checked=False, value=mode: self.select(value))
            self.buttons[mode] = button
            layout.addWidget(button)
        self.buttons["full-speed"].setToolTip("Скорость может превысить штатный максимум.")
        self.notice = label("", "detail")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        actions = QHBoxLayout()
        self.configure = QPushButton("Настроить")
        self.configure.setObjectName("primary")
        self.configure.clicked.connect(self.setup)
        actions.addWidget(self.configure)
        diagnostic = QPushButton("Диагностика")
        diagnostic.setObjectName("diagnostic")
        diagnostic.clicked.connect(self.diagnose)
        actions.addWidget(diagnostic)
        actions.addStretch()
        layout.addLayout(actions)
        self.process = QProcess(self)
        self.process.started.connect(self.pulse)
        self.process.finished.connect(self.completed)
        self.process.errorOccurred.connect(self.process_error)
        self.probe = QProcess(self)
        self.probe.finished.connect(self.checked)
        self.probe.errorOccurred.connect(self.probe_error)
        self.check_access()

    def check_access(self):
        if self.probe.state() != QProcess.ProcessState.NotRunning:
            return
        self.ready = fan.helper_ready()
        self.authorized = False
        if not self.ready:
            self.permission = "Требуется установка или обновление помощника."
        else:
            self.permission = "Проверяем права…"
            self.probe.start("/usr/bin/pkcheck", ["--action-id", fan.ACTION, "--process", str(os.getpid())])
        self.refresh()

    def probe_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.permission = "Не найден pkcheck. Установите polkitd и pkexec."
            self.refresh()

    def checked(self, code, status):
        self.authorized = code == 0 and status == QProcess.ExitStatus.NormalExit
        self.policy_detail = bytes(self.probe.readAllStandardError()).decode(errors="replace").strip()[-500:]
        if self.authorized:
            self.permission = "Разрешено в этом сеансе."
        elif code == 1:
            self.permission = "Нет разрешения. В активном локальном сеансе нажмите «Настроить»."
        else:
            self.permission = "Не удалось проверить права. Проверьте службы Polkit и D-Bus в диагностике."
        self.refresh()

    def pulse(self):
        if self.operation in ("7", "full-speed") and not self.next_mode and not self.closing:
            if self.process.state() == QProcess.ProcessState.Running and not self.process.bytesToWrite():
                self.process.write(b".")

    def refresh(self):
        self.pulse()
        state = fan.read_fan()
        rpm = state.rpm if state.rpm is not None else self.fallback_rpm
        self.rpm_label.setText(EMPTY if rpm is None else f"{rpm} об/мин")
        driver = fan.read(fan.DRIVER)
        reboot = fan.needs_reboot()
        try:
            current, limit = fan.safe_temperature()
            self.thermal = f"{current:g} °C · порог возврата {limit:g} °C"
            safe = True
        except RuntimeError as error:
            self.thermal = str(error)
            safe = False
        supported = bool(state.level and state.supports_levels and driver != "N")
        manual = self.operation in ("7", "full-speed")
        busy = bool(self.next_mode or self.closing or (self.operation and not manual))
        for mode, button in self.buttons.items():
            button.setChecked(state.level == mode)
            enabled = supported and self.authorized and not reboot
            if mode == "auto":
                enabled = manual or (bool(state.level) and self.authorized and driver != "N")
            else:
                enabled = enabled and safe and (mode != "full-speed" or bool(state.full_speed))
            button.setEnabled(enabled and not busy)
        self.configure.setEnabled(self.compatible and not self.operation and not reboot)
        self.configure.setVisible(self.compatible)
        if self.operation == "setup":
            note = "Настраиваем драйвер и права. Это может занять несколько минут."
        elif self.next_mode or self.closing:
            note = "Возвращаем автоматический режим…"
        elif self.message:
            note = self.message
        elif not self.compatible:
            note = "Ручное управление доступно на совместимых ThinkPad."
        elif reboot:
            note = "Перезагрузите ноутбук и снова откройте Manul Control."
        elif not fan.MODULE.exists() or driver == "N":
            note = "Нажмите «Настроить», чтобы включить управление в драйвере ThinkPad."
        elif not supported:
            note = "Драйвер не сообщает доступные уровни. Откройте диагностику."
        elif not self.authorized:
            note = self.permission
        elif not safe:
            note = self.thermal
        elif manual and state.level != self.operation:
            note = "Ждём подтверждения режима контроллером…"
        elif manual:
            note = self.thermal + ". При закрытии окна включится автоматика."
        elif state.level != "auto":
            note = "Режим задан вне этого окна. Для передачи управления прошивке выберите «Автоматический»."
        else:
            note = ""
        self.notice.setText(note)
        self.notice.setVisible(bool(note))

    def diagnose(self):
        self.check_access()
        dialog = QDialog(self)
        dialog.setWindowTitle("Диагностика охлаждения")
        dialog.resize(540, 425)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        layout.addWidget(text)
        def report():
            state = fan.read_fan()
            driver = fan.read(fan.DRIVER) or "нет данных"
            lines = [
                f"Модель · {fan.model()}",
                f"Производитель · {fan.read(fan.DMI / 'sys_vendor') or EMPTY}",
                f"Ядро · {os.uname().release}",
                f"thinkpad_acpi · {'загружен' if fan.MODULE.exists() else 'отсутствует'}",
                f"fan_control · {driver}",
                f"Управление уровнями · {'доступно' if state.supports_levels else 'недоступно'}",
                f"Полные обороты · {state.full_speed or 'недоступны'}",
                f"Режим · {fan.MODES.get(state.level, state.level or EMPTY)}",
                f"Вентилятор · {self.rpm_label.text()}",
                f"Температура · {self.thermal}",
                f"Помощник · {'установлен' if self.ready else 'требуется настройка'}",
                f"Polkit · {self.permission}",
                f"Защита этого окна · {'активна' if self.operation in ('7', 'full-speed') and state.level == self.operation else 'ожидание'}",
                f"Сеанс · {os.environ.get('XDG_CURRENT_DESKTOP', EMPTY)}",
                f"Перезагрузка · {'нужна' if fan.needs_reboot() else 'не требуется'}",
                f"Последнее событие защиты · {fan.read(fan.LAST) or 'нет записей'}",
                self.notice.text(), self.policy_detail, self.details,
            ]
            value = "\n".join(filter(None, lines))
            if text.toPlainText() != value and not text.textCursor().hasSelection():
                scroll = text.verticalScrollBar().value()
                text.setPlainText(value)
                text.verticalScrollBar().setValue(scroll)
        timer = QTimer(dialog)
        timer.timeout.connect(report)
        timer.start(1000)
        report()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        buttons.rejected.connect(dialog.reject)
        copy = buttons.addButton("Копировать", QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(text.toPlainText()))
        layout.addWidget(buttons)
        dialog.exec()
        timer.stop()
        dialog.deleteLater()

    def setup(self):
        if self.operation:
            return
        info = ("Установить системный помощник и разрешить этому пользователю три режима вентилятора "
                "в активном локальном сеансе? При настройке включится автоматический режим.")
        if fan.read(fan.DRIVER) == "N" or not fan.MODULE.exists():
            info += (" Программа также включит fan_control и обновит загрузочный образ Linux. "
                     "После этого потребуется перезагрузка.")
        box = QMessageBox(QMessageBox.Icon.Question, "Настройка охлаждения", info, parent=self)
        apply = box.addButton("Настроить", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == apply:
            self.start("setup", [fan.PYTHON, "-IB", str(HERE / "fan_control.py"), "setup"])

    def select(self, mode):
        if mode not in self.buttons or not self.buttons[mode].isEnabled():
            return
        self.message = self.details = ""
        if self.operation:
            if mode != self.operation:
                self.next_mode = mode
                self.process.closeWriteChannel()
            self.refresh()
        else:
            self.start(mode, [str(fan.HELPER), mode])

    def start(self, operation, args):
        self.operation = operation
        self.message = self.details = ""
        self.refresh()
        self.process.start("/usr/bin/pkexec", ["--disable-internal-agent", *args])

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.finish("Не удалось запустить pkexec. Установите пакет pkexec.")

    def completed(self, code, status):
        operation, requested = self.operation, self.next_mode
        self.details = bytes(self.process.readAllStandardError()).decode(errors="replace").strip()[-1800:]
        self.process.readAllStandardOutput()
        state = fan.read_fan()
        if operation == "setup":
            QTimer.singleShot(1200, self, self.check_access)
        if code or status != QProcess.ExitStatus.NormalExit:
            if code == 126:
                message = "Запрос прав отменён."
            elif code == 127:
                message = "Polkit не выдал разрешение. Проверьте права и агент авторизации в сеансе."
                self.authorized = False
            else:
                message = self.details[:230] or "Ошибка управления. Откройте диагностику."
            if operation != "setup":
                message += " Автоматика подтверждена." if state.level == "auto" else " Проверьте текущий режим!"
            self.finish(message)
        elif operation == "setup":
            self.finish("")
        elif state.level != "auto":
            self.finish("Контроллер не подтвердил автоматический режим. Проверьте охлаждение.")
        else:
            self.finish("")
            if requested in ("7", "full-speed") and not self.closing:
                self.select(requested)

    def finish(self, message):
        self.operation = self.next_mode = ""
        self.message = message
        if self.closing and message and fan.read_fan().level != "auto":
            self.closing = False
            QMessageBox.warning(self, "Проверьте охлаждение", message)
        self.refresh()
        if self.closing:
            QTimer.singleShot(0, self.window().close)

    def prepare_close(self):
        if self.operation:
            self.closing = True
            self.next_mode = ""
            self.process.closeWriteChannel()
            self.refresh()
            return False
        if self.probe.state() != QProcess.ProcessState.NotRunning:
            self.probe.kill()
            self.probe.waitForFinished(500)
        return True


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
        machine = fan.model()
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
        self.meter = hw.PackagePower(hw.package_zone())
        self.reader = QProcess(self)
        self.reader.readyReadStandardOutput.connect(self.read_energy)
        self.reader.finished.connect(self.power_stopped)
        self.reader.errorOccurred.connect(self.power_stopped)
        self.cpu.enable.clicked.connect(self.enable_power)
        self.last_energy = 0
        self.cpu.enable.setToolTip("Разрешить чтение счётчика энергии через Polkit до закрытия окна.")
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

    def show_watts(self, watts, hint=""):
        self.cpu.watts.setText("— Вт" if watts is None else dec(watts) + " Вт")
        self.cpu.watts.setToolTip(hint or "Средняя мощность процессора за последний интервал (около 1 с). "
                                 "Включает встроенную графику, если она входит в домен CPU Package.")

    def poll_power(self):
        if self.reader.state() != QProcess.ProcessState.NotRunning:
            if time.monotonic() - self.last_energy > 3:
                self.show_watts(None, "Ожидание показаний счётчика энергии")
            return
        zone = self.meter.zone
        locked = bool(zone and (zone / "energy_uj").exists() and not os.access(zone / "energy_uj", os.R_OK))
        self.cpu.enable.setVisible(locked)
        self.cpu.watts.setVisible(not locked)
        watts = self.meter.sample()
        hint = "" if self.meter.previous else "Счётчик энергии процессора недоступен"
        self.show_watts(watts, hint)

    def enable_power(self):
        if not self.meter.zone or self.reader.state() != QProcess.ProcessState.NotRunning:
            return
        self.cpu.enable.hide()
        self.cpu.watts.show()
        self.meter.previous = None
        self.show_watts(None, "Подтвердите доступ в системном окне")
        self.reader.start("/usr/bin/pkexec", ["--disable-internal-agent", "/usr/bin/python3",
                                            "-ISBu", "-c", hw.POWER_READER, self.meter.zone.name])

    def read_energy(self):
        while self.reader.canReadLine():
            try:
                stamp, energy = bytes(self.reader.readLine()).split()
                self.last_energy = float(stamp)
                watts = self.meter.measure(int(energy), self.last_energy)
            except ValueError:
                self.meter.previous = None
                watts = None
            self.show_watts(watts)

    def power_stopped(self, *_):
        self.meter.previous = None
        self.show_watts(None)
        self.cpu.enable.setToolTip("Чтение остановлено или доступ не предоставлен. Нажмите для повтора.")
        self.poll_power()

    def fast(self, first=False):
        self.poll_power()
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
        if not self.cooling.prepare_close():
            event.ignore()
            return
        for timer in self.clocks:
            timer.stop()
        self.reader.closeWriteChannel()
        if self.reader.state() != QProcess.ProcessState.NotRunning:
            self.reader.waitForFinished(350)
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
