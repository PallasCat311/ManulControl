import json
from pathlib import Path

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from launcher import installed
from updates import VERSION


class UpdateDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Обновления Manul Control")
        self.setMinimumWidth(415)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        title = QLabel(f"Manul Control  {VERSION}")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setMinimumHeight(48)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.back = QPushButton()
        self.back.clicked.connect(lambda: self.start("rollback"))
        actions.addWidget(self.back)
        actions.addStretch()
        self.check = QPushButton("Проверить")
        self.check.clicked.connect(lambda: self.start("check"))
        actions.addWidget(self.check)
        self.apply = QPushButton()
        self.apply.setObjectName("primary")
        self.apply.clicked.connect(lambda: self.start("install", self.available))
        self.apply.hide()
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        self.worker = QProcess(self)
        self.worker.finished.connect(self.finished_job)
        self.worker.errorOccurred.connect(self.failed)
        self.busy = False
        self.back.hide()
        try:
            state = installed()
        except (OSError, ValueError):
            self.status.setText("Для обновлений установите приложение через install.py.")
            self.check.hide()
            return
        if state["current"] != VERSION:
            self.activated(state["current"])
            return
        if state["previous"]:
            self.back.setText("Вернуть " + state["previous"])
            self.back.show()
        self.start("check")

    def start(self, action, *args):
        if self.busy:
            return
        self.busy = True
        self.checking = action == "check"
        self.check.setEnabled(False)
        self.back.setEnabled(False)
        self.apply.hide()
        messages = {"check": "Проверяем выпуски на GitHub…", "install": "Загружаем и проверяем обновление…",
                    "rollback": "Возвращаем предыдущую версию…"}
        self.status.setText(messages[action])
        script = Path(__file__).with_name("updates.py")
        self.worker.start("/usr/bin/python3", ["-IB", str(script), action, *args])

    def idle(self):
        self.busy = False
        self.check.setEnabled(True)
        self.back.setEnabled(True)

    def failed(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.idle()
            self.status.setText("Не удалось запустить проверку обновлений.")

    def finished_job(self, code, status):
        self.idle()
        self.worker.readAllStandardError()
        try:
            result = json.loads(bytes(self.worker.readAllStandardOutput()))
        except ValueError:
            self.status.setText("Не удалось завершить операцию. Повторите попытку.")
            return
        if "error" in result:
            self.status.setText(result["error"])
        elif "activated" in result:
            self.activated(result["activated"])
        elif result.get("available"):
            self.available = result["available"]
            self.status.setText(f"На GitHub доступна версия {self.available}.")
            self.apply.setText("Установить " + self.available)
            self.apply.show()
        else:
            self.status.setText("Установлена актуальная версия.")

    def activated(self, version):
        self.status.setText(f"Версия {version} готова. Закройте Manul Control и откройте его заново из меню.")
        self.check.hide()
        self.back.hide()
        self.apply.hide()

    def reject(self):
        if self.busy and self.checking:
            self.worker.kill()
            self.worker.waitForFinished(1000)
        if not self.busy:
            super().reject()
