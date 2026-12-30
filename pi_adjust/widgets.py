from base64 import b64encode
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
)

from .compute import AUTO_WORKERS, MAX_WORKERS
from .matching import choose, net_names, selection_issue
from .planner import ChannelSetting, Target, covers, validate_targets
from .touchstone import _port

ROOT = Path(__file__).resolve().parent.parent
TS_FILTER = "Touchstone S (*.s*p *.S*P *.ts *.TS);;모든 파일 (*)"
CHECKED = Qt.CheckState.Checked


def with_extension(filename, suffix):
    """Append a missing extension. A dotted name such as board_v1.1 keeps every part."""
    path = Path(filename)
    return path if path.suffix.lower() == suffix else path.with_name(path.name + suffix)


def tutorial():
    html = (ROOT / "docs/help.html").read_text(encoding="utf8")
    for image in ("ports.png", "main.png", "map.png", "conditions.png", "performance.png"):
        payload = b64encode((ROOT / "docs" / image).read_bytes()).decode("ascii")
        html = html.replace(f'src="{image}"', f'src="data:image/png;base64,{payload}"')
    return html


def theme(app):
    app.setStyle("Fusion")
    app.setFont(app.font("QMenu"))
    font = app.font()
    font.setPointSize(10)
    app.setFont(font)
    pal = app.palette()
    for role, color in {
        "Window": "#202226",
        "WindowText": "#eceef1",
        "Base": "#1d2025",
        "AlternateBase": "#25282e",
        "Button": "#363b43",
        "ButtonText": "#eceef1",
        "Text": "#eceef1",
        "Highlight": "#345d8c",
        "HighlightedText": "#ffffff",
        "PlaceholderText": "#a7b1be",
        "ToolTipBase": "#303640",
        "ToolTipText": "#eceef1",
        "Link": "#94c7ff",
        "Light": "#535963",
        "Dark": "#15181d",
        "Mid": "#484e56",
    }.items():
        pal.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in ("Text", "WindowText", "ButtonText"):
        pal.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor("#939da9"))
    app.setPalette(pal)
    app.setStyleSheet("""
    QFrame#bar, QFrame#foot {background:#2b2e34;border:1px solid #40454d;border-radius:5px}
    QLabel[role="title"] {font-size:12pt;font-weight:bold;color:#f0f4fa}
    QLabel[role="note"] {color:#bac6d6;font-size:9pt}
    QLabel[role="accent"] {color:#93c6ff;font-weight:600}
    QLabel[role="warn"] {color:#ffbe76}
    QCheckBox::indicator:unchecked:enabled,QTableWidget::indicator:unchecked:enabled {
        background:#1d2025;border:1px solid #8494a8;border-radius:3px}
    QCheckBox::indicator:unchecked:focus {border:1px solid #8fc1ff}
    QPushButton,QComboBox,QLineEdit,QDoubleSpinBox,QSpinBox {border:1px solid #58606d;
        border-radius:4px;min-height:22px;padding:4px 9px}
    QComboBox {padding-right:22px}
    QLineEdit,QDoubleSpinBox,QSpinBox {background:#1d2025;selection-background-color:#345d8c}
    QPushButton,QComboBox {background:#363b43}
    QPushButton:hover,QComboBox:hover {background:#444b56;border-color:#8494a8}
    QPushButton[primary="true"] {background:#386cb0;border-color:#5483c2;color:white;font-weight:600}
    QPushButton[primary="true"]:hover {background:#447ec8}
    QPushButton:checked {background:#2f5a8c;border-color:#78b1fa;color:white}
    QPushButton:checked:hover {background:#3a6aa3}
    QPushButton:pressed {background:#2c5586}
    QPushButton:disabled,QComboBox:disabled,QDoubleSpinBox:disabled {background:#292d33;color:#939da9;border-color:#454c58}
    QTabWidget::pane {border:1px solid #414752;background:#24272d}
    QTabBar::tab {padding:7px 14px;color:#c3ccd8;background:#292d33;border-bottom:2px solid transparent}
    QTabBar::tab:selected {background:#343a42;color:white;border-bottom-color:#78b1fa;font-weight:600}
    QTableWidget {background:#1d2025;gridline-color:#3a4049;border:1px solid #414752;
        alternate-background-color:#24272e;selection-background-color:#304f75;selection-color:white}
    QHeaderView::section,QTableCornerButton::section{background:#343942;color:#dde5ef;
        padding:6px 5px;border:0;border-right:1px solid #49505a;border-bottom:1px solid #545b69;font-weight:600}
    QTableWidget::item {padding:3px}
    QTableWidget::item:selected {color:white;background:#31547c}
    QSplitter::handle {background:#202226}
    QSplitter::handle:hover {background:#52789f}
    QToolTip {border:1px solid #65758a;padding:5px}
    QMenu {background:#2b2e34;border:1px solid #535963} QMenu::item {padding:6px 25px}
    QMenu::item:selected,QMenuBar::item:selected {background:#345d8c}
    QPushButton:focus,QComboBox:focus,QLineEdit:focus,QDoubleSpinBox:focus,QSpinBox:focus,
    QTableWidget:focus,QTextBrowser:focus {border:1px solid #8fc1ff}
    """)


def label(text, role=""):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        w.setProperty("role", role)
    return w


def button(text, slot, primary=False):
    w = QPushButton(text)
    w.setProperty("primary", primary)
    w.clicked.connect(slot)
    w.setAutoDefault(False)
    return w


def row(*items):
    layout = QHBoxLayout()
    layout.setSpacing(7)
    for w in items:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(max(31, t.fontMetrics().height() + 12))
    t.horizontalHeader().setMinimumSectionSize(42)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    return t


def cell(t, i, j, text, color="", left=False, tip=""):
    item = QTableWidgetItem(str(text))
    item.setTextAlignment(
        (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if left
        else Qt.AlignmentFlag.AlignCenter
    )
    if color:
        item.setForeground(QColor(color))
    item.setToolTip(tip or str(text))
    t.setItem(i, j, item)
    return item


def scaled(dialog, w, h):
    size = dialog.screen().availableGeometry()
    dialog.resize(min(w, int(size.width() * 0.95)), min(h, int(size.height() * 0.91)))


def actions(dialog, caption):
    box = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    box.button(QDialogButtonBox.StandardButton.Cancel).setText("취소")
    ok = button(caption, dialog.accept, True)
    box.addButton(ok, QDialogButtonBox.ButtonRole.ActionRole)
    box.rejected.connect(dialog.reject)
    return box


class Inputs(QDialog):
    def __init__(self, parent, paths):
        super().__init__(parent)
        self.setWindowTitle("설계와 해석 결과 열기")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(label("동일한 장착 상태의 파일을 선택하세요.", "title"))
        self.fields = []
        for i, (name, pattern) in enumerate(
            (("설계 원본  ·  SPD", "Sigrity (*.spd *.SPD)"), ("PowerSI 결과  ·  Touchstone", TS_FILTER))
        ):
            path = QLineEdit(str(paths[i]) if paths[i] else "")
            path.setAccessibleName(name)
            path.setPlaceholderText("파일 경로")
            self.fields.append(path)
            layout.addWidget(label(name, "accent"))
            layout.addLayout(row(path, button("찾아보기…", lambda _, k=i, f=pattern: self.pick(k, f))))
        layout.addWidget(label("NET 이름과 포트 방향을 대조한 뒤 비교할 SITE를 선택합니다.", "note"))
        layout.addWidget(actions(self, "파일 읽기"))
        scaled(self, 700, 270)

    def pick(self, i, pattern):
        path = QFileDialog.getOpenFileName(
            self, "파일 선택", self.fields[i].text() or self.fields[0].text(), pattern
        )[0]
        if path:
            self.fields[i].setText(path)

    def accept(self):
        self.paths = tuple(Path(e.text().strip().strip('"')) for e in self.fields)
        if not all(p.is_file() for p in self.paths) or self.paths[0].suffix.lower() != ".spd":
            QMessageBox.warning(self, "입력 확인", "SPD와 Touchstone 파일을 모두 선택하세요.")
            return
        super().accept()


class Performance(QDialog):
    def __init__(self, parent, engine, project):
        super().__init__(parent)
        self.setWindowTitle("연산 장치와 병렬 처리")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(label("연산 설정", "title"))
        self.workers = QSpinBox()
        self.workers.setAccessibleName("단계별 CPU 작업 수 상한")
        self.workers.setRange(0, MAX_WORKERS)
        self.workers.setSpecialValueText("자동")
        self.workers.setValue(engine.workers)
        self.workers.setMinimumWidth(120)
        layout.addLayout(row(label("단계별 CPU 작업 수 상한"), None, self.workers))
        self.gpu = QComboBox()
        self.gpu.setAccessibleName("행렬 계산 장치")
        self.gpu.addItem("자동  ·  64포트부터 CUDA 우선", "auto")
        self.gpu.addItem("CPU 전용", "cpu")
        self.gpu.addItem("NVIDIA CUDA 우선", "cuda")
        self.gpu.setCurrentIndex(self.gpu.findData(engine.gpu))
        layout.addLayout(row(label("행렬 계산"), None, self.gpu))
        hint = label(
            f"이 PC의 자동 설정은 단계별 최대 {AUTO_WORKERS}개입니다. "
            "1은 단일 CPU 작업입니다. CUDA는 최대 256포트를 지원하며 검증에 실패한 구간은 CPU로 재계산합니다.",
            "note",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        if project:
            layout.addWidget(label("현재 파일의 처리 내역", "accent"))
            text = project.processing
            if project.actual:
                text += "\n재해석  ·  " + project.actual[0].processing
            log = label(text.replace("  /  ", "\n"))
            log.setWordWrap(True)
            log.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(log)
        layout.addStretch()
        layout.addWidget(label("저장한 설정은 다음 파일 읽기부터 적용됩니다.", "note"))
        layout.addWidget(actions(self, "설정 저장"))
        scaled(self, 540, 420 if project else 285)


def target_text(targets):
    return "   /   ".join(f"{t.mhz:.10g} MHz {t.label}" for t in targets)


class Conditions(QDialog):
    def __init__(
        self, parent, targets, larger, hz=None, *, ports=(), settings=None, selected="", channel=""
    ):
        super().__init__(parent)
        self.hz = hz
        self.settings = dict(settings or {})
        self.names = list(dict.fromkeys(p.channel for p in ports if p.dut))
        self.setWindowTitle(f"{channel} · 개별 목표" if channel else "목표 편차와 제거 조건")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(9)
        title = label(f"{channel} · 개별 목표" if channel else "공통 목표", "title")
        title.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(label("편차 = (최대 |Zii| − 평균 |Zii|) ÷ 평균 |Zii| × 100", "note"))
        if hz is not None:
            layout.addWidget(label(f"입력 범위   {hz[0] / 1e6:g} ~ {hz[-1] / 1e6:g} MHz", "accent"))
        grid = QGridLayout()
        grid.addWidget(label("주파수 (MHz)"), 0, 1)
        grid.addWidget(label("목표 편차 (%)"), 0, 2)
        self.entries = []
        self.minimize = []
        for i in range(3):
            on = QCheckBox(f"목표 {i + 1}")
            on.setChecked(i < len(targets))
            on.setEnabled(bool(i))
            target = targets[i] if i < len(targets) else Target((100, 50, 200)[i], 5.0)
            grid.addWidget(on, i + 1, 0)
            values = []
            for j, v in enumerate((target.mhz, target.percent)):
                w = QDoubleSpinBox()
                w.setLocale(QLocale.c())
                w.setDecimals(4 if j == 0 else 3)
                w.setRange(0 if j else 0.0001, 999999 if not j else 10000)
                w.setValue(v)
                w.setEnabled(on.isChecked())
                w.setAccessibleName(f"목표 {i + 1} " + ("목표 편차 %" if j else "주파수 MHz"))
                on.toggled.connect(w.setEnabled)
                grid.addWidget(w, i + 1, j + 1)
                values.append(w)
            self.entries.append((on, *values))
            mode = self.minimize_box(on, values[1])
            self.minimize.append(mode)
            grid.addWidget(mode, i + 1, 3)
        layout.addLayout(grid)
        hint = label("1% 최소화는 3% 미만을 충족으로 보고, 0%에 최대한 가깝게 조정합니다.", "accent")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.larger = QCheckBox("큰 용량도 탐색")
        self.larger.setChecked(larger)
        if not channel:
            layout.addWidget(self.larger)
        if self.names:
            self.channel_options(layout, selected)
        else:
            layout.addWidget(
                label("같은 용량에서는 같은 NET의 DUT PAD에 가까운 순으로 제거합니다.", "note")
            )
        layout.addWidget(actions(self, "개별 목표 확인" if channel else "목표 적용"))
        if self.names:
            scaled(self, 760, 640)
        else:
            scaled(self, 560, 390 if channel else 430)

    def channel_options(self, layout, selected):
        layout.addSpacing(5)
        layout.addLayout(
            row(
                label("채널별 PI 조정", "title"),
                None,
                button("전체 선택", lambda: self.check_all(CHECKED)),
                button("전체 해제", lambda: self.check_all(Qt.CheckState.Unchecked)),
            )
        )
        self.grid = grid = table(["PI 조정", "PWR 채널", "목표", "주파수와 목표 편차"])
        grid.setAccessibleName("채널별 PI 조정 여부와 목표")
        grid.setColumnWidth(0, 86)
        grid.setColumnWidth(1, 165)
        grid.setColumnWidth(2, 65)
        grid.horizontalHeader().setStretchLastSection(True)
        grid.setRowCount(len(self.names))
        for i, name in enumerate(self.names):
            enabled = self.settings.get(name, ChannelSetting()).enabled
            cell(grid, i, 0, "", tip=f"{name} PI 조정").setCheckState(
                CHECKED if enabled else Qt.CheckState.Unchecked
            )
            cell(grid, i, 1, name, left=True)
        layout.addWidget(grid, 1)
        self.edit_goal = button("개별 목표…", self.edit_channel)
        self.reset_goal = button("공통으로 복원", lambda: self.set_override(None))
        note = label("체크 해제 시 원본 장착 상태 유지", "note")
        layout.addLayout(row(note, None, self.edit_goal, self.reset_goal))
        grid.cellDoubleClicked.connect(lambda _, j: self.edit_channel() if j else None)
        grid.itemChanged.connect(self.refresh_channels)
        grid.currentCellChanged.connect(self.update_actions)
        for on, mhz, percent in self.entries:
            on.toggled.connect(self.refresh_channels)
            mhz.valueChanged.connect(self.refresh_channels)
            percent.valueChanged.connect(self.refresh_channels)
        grid.setCurrentCell(self.names.index(selected) if selected in self.names else 0, 1)
        self.refresh_channels()

    def check_all(self, state):
        self.grid.blockSignals(True)
        for i in range(len(self.names)):
            self.grid.item(i, 0).setCheckState(state)
        self.grid.blockSignals(False)
        self.refresh_channels()

    def refresh_channels(self):
        grid = self.grid
        grid.blockSignals(True)
        common = self.goals()
        for i, name in enumerate(self.names):
            item = grid.item(i, 0)
            enabled = item.checkState() == CHECKED
            item.setText("조정" if enabled else "제외")
            setting = replace(self.settings.get(name, ChannelSetting()), enabled=enabled)
            self.settings[name] = setting
            cell(grid, i, 2, "개별" if setting.targets else "공통")
            text = target_text(setting.targets or common) if enabled else "원본 유지"
            cell(grid, i, 3, text, left=True)
        grid.blockSignals(False)
        self.update_actions()

    def update_actions(self):
        name = self.names[self.grid.currentRow()]
        setting = self.settings.get(name, ChannelSetting())
        self.edit_goal.setEnabled(setting.enabled)
        self.reset_goal.setEnabled(setting.enabled and bool(setting.targets))

    def edit_channel(self):
        if not self.edit_goal.isEnabled():
            return
        name = self.names[self.grid.currentRow()]
        dialog = Conditions(
            self, self.settings[name].targets or self.goals(), False, self.hz, channel=name
        )
        if dialog.exec():
            self.set_override(dialog.targets)

    def set_override(self, targets):
        name = self.names[self.grid.currentRow()]
        self.settings[name] = replace(self.settings[name], targets=targets)
        self.refresh_channels()

    @staticmethod
    def minimize_box(on, percent):
        mode = QCheckBox("1% 최소화")
        mode.setAccessibleName(f"{on.text()} 1% 최소화")
        mode.setEnabled(on.isChecked())
        on.toggled.connect(mode.setEnabled)
        normal = 5.0

        def sync(value):
            nonlocal normal
            if value != 1:
                normal = value
            mode.setChecked(value == 1)

        def toggle(checked):
            if checked != (percent.value() == 1):
                percent.setValue(1 if checked else normal)

        sync(percent.value())
        percent.valueChanged.connect(sync)
        mode.toggled.connect(toggle)
        return mode

    def goals(self):
        return tuple(Target(f.value(), v.value()) for active, f, v in self.entries if active.isChecked())

    def accept(self):
        self.targets = self.goals()
        try:
            validate_targets(self.targets)
        except ValueError as exc:
            QMessageBox.warning(self, "목표 확인", str(exc))
            return
        settings = {name: s for name, s in self.settings.items() if s != ChannelSetting()}
        uses_common = not self.names or any(name not in settings for name in self.names)
        if (
            uses_common
            and self.hz is not None
            and not covers(self.hz, [t.mhz * 1e6 for t in self.targets])
        ):
            QMessageBox.warning(self, "목표 확인", "Touchstone 입력 범위 안의 주파수를 지정하세요.")
            return
        self.settings = settings
        super().accept()


class NetEditor(QStyledItemDelegate):
    def __init__(self, nets, parent):
        super().__init__(parent)
        self.nets = sorted(nets)

    def createEditor(self, parent, option, index):
        editor = QComboBox(parent)
        editor.setEditable(True)
        editor.addItems(self.nets)
        editor.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        editor.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        editor.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        return editor

    def setEditorData(self, editor, index):
        editor.setEditText(index.data())
        editor.lineEdit().selectAll()

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText())


class PortDialog(QDialog):
    def __init__(self, parent, board, rows, ports, title="측정 포트 선택"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.rows = rows
        self.known = net_names(board)
        self.ports = ports
        self.order = sorted(
            range(len(rows)),
            key=lambda i: (
                ports[i].channel,
                len(ports[i].site),
                ports[i].site,
                ports[i].net,
                rows[i].side,
                i,
            ),
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        layout.addWidget(label("NET마다 비교할 포트를 하나씩 선택하세요.", "title"))
        info = label(
            "같은 NET의 DUT와 LGA를 모아 표시합니다. 한쪽을 체크하면 반대쪽이 해제됩니다. "
            "NET·채널·SITE는 더블클릭으로 수정하세요. U0_VCORE 또는 VCORE/0을 입력하면 채널과 SITE를 채웁니다. "
            "자동 선택은 수동 변경을 초기화합니다.",
            "note",
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        self.search = QLineEdit()
        self.search.setPlaceholderText("NET, SITE, 포트 검색")
        self.search.textChanged.connect(self.filter)
        self.count = label("", "accent")
        layout.addLayout(
            row(
                self.search,
                button("DUT 자동 선택", lambda: self.fill(choose(rows))),
                button("LGA 자동 선택", lambda: self.fill(choose(rows, "LGA"))),
                self.count,
            )
        )
        self.grid = t = table(
            ["선택", "포트", "방향", "SPD NET", "채널", "SITE", "연결 근거", "Touchstone 표기"]
        )
        t.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        for j, w in enumerate((52, 52, 62, 215, 185, 65, 190, 310)):
            t.setColumnWidth(j, w)
        t.setRowCount(len(rows))
        self.net_editor = NetEditor(self.known, t)
        t.setItemDelegateForColumn(3, self.net_editor)
        t.itemChanged.connect(self.changed)
        self.fill(ports)
        layout.addWidget(t)
        hint = label(
            "선택한 포트만 편차 계산에 포함됩니다. 제거 순서의 거리 기준은 DUT PAD입니다.", "note"
        )
        layout.addLayout(row(hint, None, actions(self, "선택 적용")))
        scaled(self, 1200, 700)

    def fill(self, ports):
        t = self.grid
        t.blockSignals(True)
        for i, idx in enumerate(self.order):
            r, p = self.rows[idx], ports[idx]
            for j, text in enumerate(
                ("", p.index + 1, r.side or "확인", p.net, p.channel, p.site, r.basis, p.name)
            ):
                w = cell(
                    t,
                    i,
                    j,
                    text,
                    "#ffbe76" if (j in (2, 6) and (not r.side or not r.known)) else "",
                    j in (3, 4, 6, 7),
                )
                if j not in (3, 4, 5):
                    w.setFlags(w.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if j == 7 and p.aliases:
                    w.setToolTip("\n".join((p.name, *p.aliases)))
                if j == 0:
                    w.setCheckState(CHECKED if p.dut else Qt.CheckState.Unchecked)
        t.blockSignals(False)
        self.filter(self.search.text())
        self.recount()

    def changed(self, item):
        t = self.grid
        if item.column() == 0 and item.checkState() == CHECKED:
            net = t.item(item.row(), 3).text()
            t.blockSignals(True)
            for i in range(t.rowCount()):
                if i != item.row() and net and t.item(i, 3).text() == net:
                    t.item(i, 0).setCheckState(Qt.CheckState.Unchecked)
            t.blockSignals(False)
        if item.column() in (3, 4, 5):
            t.blockSignals(True)
            if item.column() == 3:
                # The suggested SITE and channel remain editable.
                parsed = _port(0, "Port::" + item.text().strip())
                if parsed.site:
                    t.item(item.row(), 4).setText(parsed.channel)
                    t.item(item.row(), 5).setText(parsed.site)
            t.item(item.row(), 6).setText("수동 수정")
            t.blockSignals(False)
        self.recount()

    def recount(self):
        n = sum(self.grid.item(i, 0).checkState() == CHECKED for i in range(len(self.rows)))
        self.count.setText(f"{n} / {len(self.rows)}개")

    def filter(self, q):
        for i in range(len(self.rows)):
            s = " ".join(self.grid.item(i, j).text() for j in range(1, 8))
            self.grid.setRowHidden(i, q.casefold() not in s.casefold())

    def accept(self):
        ports = list(self.ports)
        for i, idx in enumerate(self.order):
            r = self.rows[idx]
            net, channel, site = (self.grid.item(i, j).text().strip() for j in (3, 4, 5))
            selected = self.grid.item(i, 0).checkState() == CHECKED
            if selected and net not in self.known:
                QMessageBox.warning(
                    self, "NET 확인", f"{idx + 1}번 포트의 NET을 SPD에서 찾을 수 없습니다.\n{net}"
                )
                return
            ports[idx] = replace(r.port, dut=selected, net=net, channel=channel, site=site)
        issue = selection_issue(self.rows, ports)
        if issue and not issue.startswith("자동"):
            QMessageBox.warning(self, "선택 확인", issue)
            return
        sides = {r.side for r, p in zip(self.rows, ports) if p.dut}
        if sides != {"DUT"} or issue:
            msg = (
                issue + "\n" if issue else ""
            ) + "선택한 방향과 SITE 범위로 비교합니다. 계속하시겠습니까?"
            if QMessageBox.question(self, "측정 방향 확인", msg) != QMessageBox.StandardButton.Yes:
                return
        self.ports = tuple(ports)
        super().accept()


class HtmlDialog(QDialog):
    def __init__(self, parent, title, html, name):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        self.browser = QTextBrowser()
        self.browser.setStyleSheet(
            "background:#1d2025;color:#eceef1;padding:12px;border:1px solid #424c59"
        )
        self.browser.setOpenExternalLinks(False)
        self.browser.setOpenLinks(False)
        self.browser.anchorClicked.connect(lambda url: self.browser.scrollToAnchor(url.fragment()))
        self.browser.setHtml(html)
        layout.addWidget(self.browser)
        layout.addLayout(
            row(
                button("맨 위로", lambda: self.browser.verticalScrollBar().setValue(0)),
                None,
                button("HTML 저장…", lambda: self.save(html, name)),
                button("닫기", self.accept),
            )
        )
        scaled(self, 1020, 810)

    def save(self, html, name):
        path = QFileDialog.getSaveFileName(
            self, "새 HTML 저장", name, "HTML (*.html)", options=QFileDialog.Option.DontConfirmOverwrite
        )[0]
        if not path:
            return
        try:
            with with_extension(path, ".html").open("x", encoding="utf8") as f:
                f.write(html)
        except FileExistsError:
            QMessageBox.warning(self, "저장 확인", "새 파일 이름을 선택하세요.")
        except OSError as e:
            QMessageBox.warning(self, "저장 실패", str(e))
