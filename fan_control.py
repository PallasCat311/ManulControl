from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QProcess, QTimer, Qt
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QRadioButton, QVBoxLayout, QWidget

from hardware import read


FAN = Path("/proc/acpi/ibm/fan")
DRIVER = Path("/sys/module/thinkpad_acpi/parameters/fan_control")
SETUP = Path(__file__).with_name("configure-fan.sh")
HELPER = Path("/usr/local/lib/manul-control/set-fan")
REBOOT_FLAGS = (Path("/run/manul-control-fan-reboot-required"), Path("/run/pallasfan-reboot-required"))
MODES = {
    "auto": ("Автоматический", "Скорость выбирает контроллер ThinkPad по температуре."),
    "7": ("Штатный максимум", "Уровень 7 — максимальная штатная скорость."),
    "full-speed": ("Полные обороты", "Вентилятор может превысить максимальные штатные обороты."),
}


@dataclass
class FanState:
    level: str = ""
    rpm: int | None = None
    supports_levels: bool = False
    full_speed: str = ""


def read_fan():
    state = FanState()
    for line in (read(FAN) or "").splitlines():
        key, _, value = line.partition(":")
        value = value.strip()
        if key.strip() == "level":
            state.level = "full-speed" if value == "disengaged" else value
        elif key.strip() == "speed" and value.isdecimal():
            state.rpm = int(value)
        elif key.strip() == "commands" and value.startswith("level "):
            state.supports_levels = True
            if "full-speed" in value:
                state.full_speed = "full-speed"
            elif "disengaged" in value:
                state.full_speed = "disengaged"
    return state


class ModeButton(QRadioButton):
    def nextCheckState(self):
        # The controller readback sets the checked state, including after cancellation.
        pass


class FanControl(QWidget):
    def __init__(self, rpm_label):
        super().__init__()
        self.rpm_label = rpm_label
        self.fallback_rpm = None
        self.operation = ""
        self.pending = ""
        self.message = ""
        self.buttons = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 0)
        layout.setSpacing(3)
        heading = QLabel("Режим охлаждения")
        heading.setObjectName("metricTitle")
        layout.addWidget(heading)
        for mode, (title, hint) in MODES.items():
            button = ModeButton(title)
            button.setAutoExclusive(False)
            button.setToolTip(hint)
            button.clicked.connect(lambda checked=False, value=mode: self.select(value))
            self.buttons[mode] = button
            layout.addWidget(button)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setObjectName("detail")
        layout.addWidget(self.notice)

        self.process = QProcess(self)
        self.process.finished.connect(self.completed)
        self.process.errorOccurred.connect(self.process_error)

    def refresh(self):
        state = read_fan()
        rpm = state.rpm if state.rpm is not None else self.fallback_rpm
        self.rpm_label.setText("Нет данных" if rpm is None else f"{rpm} об/мин")
        needs_setup = read(DRIVER) == "N"
        reboot = needs_setup and any(flag.exists() for flag in REBOOT_FLAGS)
        helper_ready = HELPER.is_file()
        available = bool(state.level and helper_ready and (needs_setup or state.supports_levels) and not reboot)
        for mode, button in self.buttons.items():
            supported = mode != "full-speed" or needs_setup or bool(state.full_speed)
            button.setEnabled(available and supported and not self.operation)
            button.setChecked(state.level == mode)
        if self.operation == "setup":
            note = "Настройка драйвера…"
        elif self.operation:
            note = "Переключение режима…"
        elif self.message:
            note = self.message
        elif reboot:
            note = "Для ручного управления перезагрузите ноутбук."
        elif not state.level:
            note = "Драйвер не сообщает режим вентилятора."
        elif not helper_ready:
            note = "Для переключения режимов запустите system/install-fan.py из архива Manul Control."
        elif needs_setup:
            note = "Для ручного управления потребуется настройка драйвера и перезагрузка."
        elif not state.supports_levels:
            note = "Драйвер доступен только для чтения."
        elif state.level == "full-speed":
            note = "Выход на полные обороты может занять до двух минут."
        elif state.level not in MODES:
            note = f"Текущий уровень контроллера — {state.level}."
        else:
            note = ""
        self.notice.setText(note)
        self.notice.setVisible(bool(note))

    def select(self, mode):
        if self.operation or mode not in MODES:
            return
        self.message = ""
        state = read_fan()
        if not state.level or state.level == mode:
            self.refresh()
            return
        if read(DRIVER) == "N":
            if any(flag.exists() for flag in REBOOT_FLAGS):
                self.refresh()
                return
            answer = QMessageBox.question(self, "Настройка охлаждения",
                "Включить ручное управление вентилятором ThinkPad? Потребуется пароль "
                "администратора для настройки драйвера и обновления загрузочного образа. "
                "После перезагрузки снова выберите режим.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Yes:
                self.start("setup", ["/bin/sh", str(SETUP)])
            return
        if not state.supports_levels or (mode == "full-speed" and not state.full_speed):
            self.refresh()
            return
        self.pending = mode
        self.start("level", [str(HELPER), mode])

    def start(self, operation, args):
        self.operation = operation
        QApplication.instance().setQuitOnLastWindowClosed(False)
        self.refresh()
        self.process.setStandardInputFile(QProcess.nullDevice())
        self.process.start("/usr/bin/pkexec", ["--disable-internal-agent", *args])

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.finish("Не удалось запустить системный запрос прав (pkexec).")

    def completed(self, code, status):
        details = bytes(self.process.readAllStandardError()).decode(errors="replace").strip()
        self.process.readAllStandardOutput()
        if status != QProcess.ExitStatus.NormalExit:
            self.finish("Команда управления вентилятором прервана.")
        elif code == 126:
            self.finish("Запрос прав отменён.")
        elif code == 127:
            self.finish("Не удалось получить права администратора.")
        elif code:
            self.finish("Не удалось применить настройку. " + details[-240:])
        elif self.operation == "setup":
            self.finish("Перезагрузите ноутбук, затем выберите режим охлаждения.")
        else:
            QTimer.singleShot(400, self, self.confirm_level)

    def confirm_level(self):
        confirmed = read_fan().level == self.pending
        self.finish("" if confirmed else "Контроллер не подтвердил переключение.")

    def finish(self, message):
        self.operation = self.pending = ""
        self.message = message
        self.refresh()
        app = QApplication.instance()
        app.setQuitOnLastWindowClosed(True)
        if not self.window().isVisible():
            app.quit()
