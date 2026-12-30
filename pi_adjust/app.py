"""Korean desktop workspace."""

import sys
import traceback
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, QSettings, QSignalBlocker, QSize, Qt, QThread, Slot
from PySide6.QtGui import QAction, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHeaderView,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .artwork import read_artwork
from .compute import Engine
from .matching import choose, match_ports, selection_issue
from .planner import ChannelSetting, Target, covers
from .project import Project, report
from .spd import export_spd
from .spice import format_cap
from .touchstone import read_network
from .views import COLORS, LayoutView, Sweep
from .widgets import (
    CHECKED,
    ROOT,
    TS_FILTER,
    Conditions,
    GoalFields,
    HtmlDialog,
    Inputs,
    Performance,
    PortDialog,
    button,
    cell,
    label,
    row,
    scaled,
    table,
    target_text,
    theme,
    tutorial,
    with_extension,
)

GREEN = "#76ddbb"
AMBER = "#ffbb78"
MUTED = "#a6b4c6"
RED = "#ff9393"


class Job(QThread):
    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn = fn
        self.error = None

    def run(self):
        try:
            self.result = self.fn()
        except Exception as exc:  # noqa: BLE001 - report worker failures to the GUI thread
            self.error = str(exc) or type(exc).__name__
            traceback.print_exc()


def page(margin=0, frame=""):
    w = QFrame() if frame else QWidget()
    if frame:
        w.setObjectName(frame)
    v = QVBoxLayout(w)
    v.setContentsMargins(margin, margin, margin, margin)
    v.setSpacing(7)
    return w, v


def combo(name):
    w = QComboBox()
    w.setAccessibleName(name)
    w.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    w.setMinimumContentsLength(6)
    return w


class Window(QMainWindow):
    project = None
    job = None
    dirty = False
    targets = (Target(100, 5),)
    preferred_targets = targets
    larger = False
    art = None
    editor = None

    def __init__(self):
        super().__init__()
        self.settings = QSettings("yunhyok", "SPD PI Adjust")
        try:
            self.engine = Engine(
                int(self.settings.value("workers", 0)), self.settings.value("gpu", "auto")
            )
        except (TypeError, ValueError):
            self.engine = Engine()
        self.setWindowTitle(f"SPD PI Adjust   v{__version__}")
        self.setWindowIcon(QIcon(str(ROOT / "pi_adjust/icon.svg")))
        self.setAcceptDrops(True)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.make_menu()
        self.welcome()
        self.workspace()
        self.set_ready(False)
        self.statusBar().setSizeGripEnabled(True)
        self.device_btn = button("연산 설정…", self.performance)
        self.device_btn.setStyleSheet("min-height:18px;padding:1px 9px")
        self.statusBar().addPermanentWidget(self.device_btn)
        self.statusBar().showMessage("SPD와 최초 해석 결과를 함께 열거나 예제로 시작하세요.")
        scaled(self, 1450, 930)
        self.split.setSizes([395, max(450, self.width() - 435)])
        self.right.setSizes([390, 300])

    def make_menu(self):
        self.needs_project = []
        for title, items in [
            (
                "파일(&F)",
                [
                    ("SPD + Touchstone 열기…", "Ctrl+O", self.open_files, False),
                    ("예제 열기", "", self.demo, False),
                    ("새 SPD 저장…", "Ctrl+Shift+S", self.save, True),
                    ("종료", "Alt+F4", self.close, False),
                ],
            ),
            (
                "분석(&A)",
                [
                    ("측정 포트 선택…", "Ctrl+P", self.edit_ports, True),
                    ("목표 편집", "Ctrl+T", self.conditions, False),
                    ("튜닝 실행", "Ctrl+Return", self.tune, True),
                    ("연산 설정…", "Ctrl+E", self.performance, False),
                    ("재해석 결과 비교…", "Ctrl+R", self.compare, True),
                    ("검토 보고서…", "Ctrl+H", self.report, True),
                ],
            ),
            (
                "도움말(&H)",
                [("사용 안내서…", "F1", self.help, False), ("프로그램 정보", "", self.about, False)],
            ),
        ]:
            menu = self.menuBar().addMenu(title)
            for name, key, fn, requires in items:
                action = QAction(name, self)
                if key:
                    action.setShortcut(QKeySequence(key))
                action.triggered.connect(fn)
                menu.addAction(action)
                if requires:
                    self.needs_project.append(action)
                    if fn == self.save:
                        self.save_action = action
                    elif fn == self.compare:
                        self.compare_action = action
                    elif fn == self.tune:
                        self.tune_action = action

    def welcome(self):
        home, v = page(12)
        self.stack.addWidget(home)
        v.addStretch()
        card, u = page(27, "bar")
        card.setMaximumWidth(710)
        icon = label("")
        icon.setPixmap(self.windowIcon().pixmap(QSize(54, 54)))
        title = label("SPD PI Adjust")
        title.setStyleSheet("font-size:21pt;font-weight:bold")
        u.addLayout(row(icon, title, None))
        u.addSpacing(9)
        u.addWidget(label("SITE별 전원 임피던스를 비교하고 제거할 Decap을 찾습니다.", "title"))
        u.addSpacing(6)
        for lead, content in [
            ("01", "SPD 설계와 같은 장착 상태의 Touchstone 파일 열기"),
            ("02", "원본 PI 곡선을 보며 채널별 튜닝 여부와 목표 선택"),
            ("03", "튜닝 실행 후 예상 변화와 도면 검토, 새 SPD로 저장"),
        ]:
            u.addLayout(row(label(lead, "accent"), label(content), None))
        u.addSpacing(11)
        u.addLayout(
            row(
                button("파일 열기…", self.open_files, True),
                button("예제 열기", self.demo),
                None,
                button("사용 안내서  F1", self.help),
            )
        )
        u.addSpacing(5)
        hint = label(
            "두 파일을 이 창에 함께 놓아도 됩니다.  ·  계산과 저장은 PC에서 처리됩니다.", "note"
        )
        hint.setWordWrap(True)
        u.addWidget(hint)
        v.addWidget(card, 0, Qt.AlignmentFlag.AlignHCenter)
        v.addStretch()

    def workspace(self):
        work, v = page(10)
        self.stack.addWidget(work)
        top, line = page(10, "bar")
        self.files = label("", "note")
        self.files.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.ports_button = button("포트 선택…", self.edit_ports)
        self.freq = combo("선택 채널의 표시 주파수와 목표")
        self.freq.currentIndexChanged.connect(self.frequency_changed)
        line.addLayout(
            row(
                button("파일 열기…", self.open_files),
                self.files,
                self.ports_button,
                self.freq,
                button("도움말", self.help),
            )
        )
        line.itemAt(0).layout().setStretch(1, 1)
        v.addWidget(top)
        self.split = QSplitter()
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(8)
        v.addWidget(self.split, 1)
        left, self.side = page()
        side = self.side
        self.split.addWidget(left)
        self.summary = label("", "accent")
        side.addLayout(row(label("PWR 채널", "title"), None, self.summary))
        self.query = QLineEdit()
        self.query.setPlaceholderText("검색")
        self.query.setAccessibleName("채널 검색")
        self.query.textChanged.connect(self.filter_channels)
        self.select_all = button("전체 선택", self.select_visible)
        self.select_all.setToolTip("검색 결과에 보이는 모든 행 선택 · Ctrl+A")
        self.enable_rows = button("튜닝 켜기", lambda: self.set_tuning(True))
        self.disable_rows = button("끄기", lambda: self.set_tuning(False))
        self.enable_rows.setToolTip("선택한 채널의 튜닝 켜기")
        self.disable_rows.setToolTip("선택한 채널의 튜닝 끄기")
        self.disable_rows.setAccessibleName("선택 채널 튜닝 끄기")
        self.channel_bar, bar = page()
        bar.addLayout(row(self.query, self.select_all, self.enable_rows, self.disable_rows))
        side.addWidget(self.channel_bar)
        self.groups = table(["튜닝 · 채널 / 목표", "원본 %", "예상 %", "제거"])
        self.groups.setAccessibleName("채널별 튜닝 여부와 목표 편차")
        self.groups.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.groups.setMinimumWidth(292)
        self.groups.verticalHeader().setDefaultSectionSize(
            self.groups.fontMetrics().lineSpacing() * 2 + 12
        )
        self.groups.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.groups.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.groups.horizontalHeader().setMinimumSectionSize(42)
        for j, w in enumerate((0, 60, 60, 46)):
            if j:
                self.groups.setColumnWidth(j, w)
        self.groups.currentCellChanged.connect(self.choose_channel)
        self.groups.itemChanged.connect(self.check_channel)
        self.groups.itemSelectionChanged.connect(self.selection_changed)
        self.groups.cellDoubleClicked.connect(lambda *_: self.conditions())
        side.addWidget(self.groups, 1)
        self.goal_tools, controls = page()
        self.target_button = button("선택 목표", self.conditions)
        self.common_button = button("공통 목표", lambda: self.open_editor(common=True))
        self.reset_goal = button("공통 복원", lambda: self.set_goals(None))
        self.target_button.setToolTip("선택한 한 개 또는 여러 채널의 목표 편집 · Ctrl+T")
        self.common_button.setToolTip("개별 목표를 설정하지 않은 모든 채널의 기본값 변경")
        self.reset_goal.setToolTip("선택한 채널을 공통 목표로 복원")
        controls.addLayout(row(self.target_button, self.common_button, self.reset_goal))
        self.larger_box = QCheckBox("큰 용량도 탐색")
        self.larger_box.clicked.connect(self.change_larger)
        self.tune_btn = button("튜닝 실행", self.tune, True)
        self.tune_btn.setToolTip("체크한 모든 채널의 Decap 제거 후보 계산 · Ctrl+Enter")
        controls.addLayout(row(self.larger_box, None, self.tune_btn))
        side.addWidget(self.goal_tools)
        self.notes = label("", "note")
        self.notes.setWordWrap(True)
        side.addWidget(self.notes)
        self.removal_alert = label("", "warn")
        self.removal_alert.setWordWrap(True)
        side.addWidget(self.removal_alert)
        self.right = QSplitter(Qt.Orientation.Vertical)
        self.right.setHandleWidth(8)
        self.right.setChildrenCollapsible(False)
        self.split.addWidget(self.right)
        self.split.setStretchFactor(1, 1)
        upper, u = page()
        self.right.addWidget(upper)
        self.channel_title = label("", "title")
        self.channel_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.result = label("", "accent")
        title_row = row(self.channel_title, self.result)
        title_row.setStretch(0, 1)
        u.addLayout(title_row)
        self.visual = QTabWidget()
        u.addWidget(self.visual)
        self.sweep = Sweep()
        self.sweep.setMinimumHeight(120)
        self.visual.addTab(self.sweep, "PI 곡선")
        self.wide = button("전체 주파수", self.widen_sweep)
        self.wide.setCheckable(True)
        self.wide.setAccessibleName("PI 곡선을 Touchstone 전체 주파수로 표시")
        self.visual.setCornerWidget(self.wide)
        self.visual.currentChanged.connect(lambda i: self.wide.setVisible(i == 0))
        self.make_layout_view()
        self.make_model_view()
        lower, lo = page()
        self.right.addWidget(lower)
        self.detail = QTabWidget()
        lo.addWidget(self.detail)
        self.sites = table(
            ["SITE", "포트", "원본 mΩ", "예상 mΩ", "변화 mΩ", "장착 → 잔여", "재해석 mΩ", "NET"]
        )
        self.sites.setAccessibleName("SITE별 임피던스와 수량")
        self.sites.horizontalHeader().setStretchLastSection(True)
        self.sites.horizontalHeader().setMinimumSectionSize(48)
        for j, w in enumerate([78, 52, 84, 84, 84, 99, 98, 194]):
            if w:
                self.sites.setColumnWidth(j, w)
        self.sites.currentCellChanged.connect(self.site_selected)
        self.sites.cellDoubleClicked.connect(self.open_site)
        self.detail.addTab(self.sites, "SITE 비교")
        self.make_cap_view()
        self.detail.currentChanged.connect(
            lambda index: self.populate_caps() if index == 1 and not self.caps.rowCount() else None
        )
        self.explain = label("", "note")
        self.explain.setWordWrap(True)
        lo.addWidget(self.explain)
        foot, f = page(8, "foot")
        self.total = label("", "title")
        self.save_btn = button("새 SPD 저장…", self.save, True)
        self.report_btn = button("검토 보고서", self.report)
        self.compare_btn = button("재해석 비교…", self.compare)
        f.addLayout(row(self.total, None, self.compare_btn, self.report_btn, self.save_btn))
        v.addWidget(foot)

    def make_layout_view(self):
        w, v = page(5)
        self.map_site = combo("도면 SITE")
        self.map_site.currentIndexChanged.connect(self.map_changed)
        self.layer = combo("구리층 선택")
        self.layer.currentTextChanged.connect(self.layer_changed)
        self.copper = button("구리층 읽기", self.read_copper)
        self.face = combo("배치면")
        for selector in (self.map_site, self.face, self.layer):
            selector.setMinimumContentsLength(3)
        for text, side, mirror in (
            ("전체 면", "", False),
            ("Top", "Top", False),
            ("Bottom", "Bottom", False),
            ("Bottom (반전)", "Bottom", True),
        ):
            self.face.addItem(text, (side, mirror))
        self.face.currentIndexChanged.connect(self.face_changed)
        self.around = button("주변 부품", self.show_around)
        self.around.setCheckable(True)
        self.around.setChecked(True)
        self.map = LayoutView()
        self.map.picked.connect(self.pick_cap)
        self.map.toggle.connect(self.toggle_cap)
        self.map.faced.connect(self.face_followed)
        self.map.setMinimumHeight(82)
        self.map.setAccessibleName("보드의 부품·패드와 선택 채널의 DUT PAD, Decap 위치")
        self.map.setToolTip("휠 확대 · 끌어서 이동 · 클릭으로 부품 선택 · 더블클릭으로 제거 전환")
        v.addLayout(
            row(
                self.map_site,
                self.face,
                self.around,
                self.copper,
                self.layer,
                button("전체 맞춤", self.map.fit),
            )
        )
        v.addWidget(self.map, 1)
        legend = label(
            "■ DUT PAD    ● 장착    × 제거 예정(빨강)    × 기존 비활성(회색)    "
            "□ 주변 부품·패드(회색)    ·    휠 확대 / 드래그 이동",
            "note",
        )
        legend.setWordWrap(True)
        v.addWidget(legend)
        self.visual.addTab(w, "도면 · Decap")

    def make_model_view(self):
        w, v = page(6)
        self.part = combo("SPICE 모델")
        self.part.currentTextChanged.connect(self.show_model)
        v.addWidget(self.part)
        self.text = QPlainTextEdit()
        self.text.setFont(QFont("Consolas", 10))
        self.text.setReadOnly(True)
        self.text.setStyleSheet("background:#15181d;padding:6px")
        v.addWidget(self.text, 1)
        self.visual.addTab(w, "SPICE 모델")

    def make_cap_view(self):
        w, v = page(5)
        self.cap_site = combo("부품 목록 SITE")
        self.cap_site.currentIndexChanged.connect(self.populate_caps)
        self.cap_query = QLineEdit()
        self.cap_query.setPlaceholderText("RefDes / 모델")
        self.cap_query.textChanged.connect(self.populate_caps)
        self.only_removed = QCheckBox("제거만")
        self.only_removed.toggled.connect(self.populate_caps)
        self.keep_btn = button("모두 유지", lambda: self.set_channel(set()))
        self.restore_btn = button("추천 복원", lambda: self.set_channel(self.current.suggested))
        v.addLayout(
            row(
                self.cap_site,
                self.cap_query,
                self.only_removed,
                self.keep_btn,
                self.restore_btn,
            )
        )
        self.caps = table(
            ["제거", "SITE", "RefDes", "상태", "용량", "DUT µm", "모델", "층", "X mm", "Y mm"]
        )
        for j, width in enumerate((50, 55, 93, 83, 80, 84, 165, 100, 92, 92)):
            self.caps.setColumnWidth(j, width)
        self.caps.itemChanged.connect(self.cap_changed)
        self.caps.currentCellChanged.connect(self.focus_cap)
        self.caps.cellDoubleClicked.connect(self.center_cap)
        v.addWidget(self.caps)
        self.detail.addTab(w, "Decap 선택")

    def set_ready(self, ready):
        for act in self.needs_project:
            act.setEnabled(ready)
        self.stack.setCurrentIndex(int(ready))

    def run_job(self, message, fn, done):
        if self.job:
            return
        self.job = Job(fn, self)
        self.device_btn.setEnabled(False)
        self.stack.setEnabled(False)
        self.menuBar().setEnabled(False)
        self.statusBar().showMessage(message)
        self.done = done
        self.job.finished.connect(self.finish_job)
        self.job.start()

    @Slot()
    def finish_job(self):
        job, self.job = self.job, None
        self.stack.setEnabled(True)
        self.device_btn.setEnabled(True)
        self.menuBar().setEnabled(True)
        self.statusBar().clearMessage()
        job.deleteLater()
        done, self.done = self.done, None
        if job.error:
            self.engine.close()
            self.error(job.error)
        else:
            done(job.result)

    def error(self, message):
        self.statusBar().showMessage("입력을 확인하세요.")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("SPD PI Adjust")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(str(message))
        box.exec()

    def confirm(self, title, message):
        box = QMessageBox(
            QMessageBox.Icon.Question,
            title,
            "",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            self,
        )
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(message)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Yes

    def discard(self):
        return not self.dirty or self.confirm(
            "변경 확인", "저장하지 않은 수동 제거 선택을 지우고 계속할까요?"
        )

    def closeEvent(self, event):
        if self.job:
            self.statusBar().showMessage("진행 중인 작업이 끝난 뒤 닫을 수 있습니다.")
            event.ignore()
        elif not self.discard():
            event.ignore()
        else:
            self.engine.close()
            event.accept()

    def dragEnterEvent(self, event):
        if not self.job and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.job:
            return
        files = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        kinds = [(f, f.suffix.lower()) for f in files]
        spd = next((f for f, kind in kinds if kind == ".spd"), None)
        # A second SPD is not a sweep. Leave the Touchstone field for the user.
        ts = next((f for f, kind in kinds if kind != ".spd" and kind.startswith((".s", ".ts"))), None)
        if spd and ts:
            self.load(spd, ts)
        else:
            self.open_files(paths=(spd, ts))

    def open_files(self, checked=False, paths=None):
        if not paths:
            paths = (
                (self.project.board.path, self.project.network.path) if self.project else (None, None)
            )
        d = Inputs(self, paths)
        if d.exec():
            self.load(*d.paths)

    def demo(self):
        self.load(ROOT / "examples/demo.spd", ROOT / "examples/demo.s12p")

    def load(self, spd, ts):
        if not self.discard():
            return
        self.run_job(
            "SPD 연결과 DUT PAD를 읽고 전체 S 행렬을 변환하고 있습니다…",
            lambda: Project.read(spd, ts, self.engine),
            self.loaded,
        )

    def loaded(self, project):
        ports = project.ports
        issue = selection_issue(project.rows, ports)
        source = project.network.source_spd
        mismatch = source and source.casefold() != project.board.path.name.casefold()
        if mismatch and not self.confirm(
            "설계 파일명 불일치",
            f"Touchstone 원본   {source}\n선택한 SPD   {project.board.path.name}\n\n"
            "동일한 회로와 장착 상태인지 확인하세요. 계속할까요?",
        ):
            return
        if issue or any(not p.dut for p in ports):
            dialog = PortDialog(self, project.board, project.rows, ports)
            if not dialog.exec():
                return
            ports = dialog.ports
        hz = project.network.hz
        targets = tuple(t for t in self.preferred_targets if covers(hz, [t.mhz * 1e6]))
        if not targets:
            positive = hz[hz > 0]
            if not len(positive):
                self.error("PI 곡선에 표시할 양의 주파수가 없습니다. Touchstone 파일을 확인하세요.")
                return
            mhz = 100 if covers(hz, [1e8]) else min(positive, key=lambda f: abs(f - 1e8)) / 1e6
            targets = (Target(mhz, self.preferred_targets[0].percent),)
        fallback = targets != self.preferred_targets
        if self.preview(project, ports, targets, self.larger, {}) and fallback:
            self.statusBar().showMessage(
                f"이 파일의 입력 범위에 맞춘 공통 목표  ·  {self.target_text()}"
            )

    def edit_ports(self):
        p = self.project
        d = PortDialog(self, p.board, p.rows, p.ports)
        if d.exec() and d.ports != p.ports:
            self.preview(p, d.ports, self.targets, self.larger, p.settings)

    def preview(self, project, ports, targets, larger, settings):
        settings = {name: s for name, s in settings.items() if s != ChannelSetting()}
        if project is self.project:
            if (ports, targets, larger, settings) == (
                project.ports,
                self.targets,
                self.larger,
                project.settings,
            ):
                return True
            if not self.discard():
                return False
        try:
            project.calculate(ports, targets, larger, settings=settings, preview=True)
        except ValueError as exc:
            self.error(exc)
            return False
        self.show_project(project)
        return True

    def selected_channels(self):
        if not self.project:
            return []
        return [
            self.project.channels[i.row()]
            for i in self.groups.selectionModel().selectedRows()
            if not self.groups.isRowHidden(i.row())
        ]

    def selection_changed(self):
        channels = self.selected_channels()
        count = len(channels)
        self.target_button.setText(f"선택 목표 ({count})")
        self.target_button.setEnabled(bool(count))
        self.reset_goal.setEnabled(
            any(
                c.name in self.project.settings and self.project.settings[c.name].targets
                for c in channels
            )
        )
        self.enable_rows.setEnabled(any(not c.enabled for c in channels))
        self.disable_rows.setEnabled(any(c.enabled for c in channels))

    def select_visible(self):
        self.groups.selectAll()
        self.groups.setFocus()

    def check_channel(self, item):
        if item.column() != 0 or not self.project:
            return
        ch = self.project.channels[item.row()]
        enabled = item.checkState() == CHECKED
        if enabled != ch.enabled and not self.set_tuning(enabled, [ch]):
            with QSignalBlocker(self.groups):
                item.setCheckState(CHECKED if ch.enabled else Qt.CheckState.Unchecked)

    def set_tuning(self, enabled, channels=None):
        p = self.project
        settings = p.settings.copy()
        for c in self.selected_channels() if channels is None else channels:
            settings[c.name] = replace(settings.get(c.name, ChannelSetting()), enabled=enabled)
        return self.preview(p, p.ports, self.targets, self.larger, settings)

    def change_larger(self, enabled):
        p = self.project
        if not self.preview(p, p.ports, self.targets, enabled, p.settings):
            self.larger_box.setChecked(self.larger)

    def conditions(self):
        if self.project:
            self.open_editor()
            return
        dialog = Conditions(self, self.targets, self.larger)
        if dialog.exec():
            self.targets, self.larger = dialog.targets, dialog.larger.isChecked()
            self.preferred_targets = self.targets
            self.statusBar().showMessage(f"다음 분석에 적용할 목표  ·  {self.target_text()}")

    def open_editor(self, common=False):
        channels = self.selected_channels()
        if self.editor or not (common or channels):
            return
        if not common and self.current not in channels:
            # Ctrl+click can leave the plot focused on a deselected row.
            index = self.project.channels.index(channels[0])
            self.groups.setCurrentCell(index, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.edit_common = common
        title = (
            "공통 목표"
            if common
            else (self.current.name if len(channels) == 1 else f"선택 {len(channels)}개 목표")
        )
        goals = self.targets if common else self.current.targets
        self.editor, layout = page(8, "bar")
        self.side.addWidget(self.editor)
        heading = label(title, "accent")
        heading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        heading.setToolTip(title)
        hz = self.project.network.hz
        layout.addLayout(row(heading, label(f"{hz[0] / 1e6:.10g} ~ {hz[-1] / 1e6:.10g} MHz", "note")))
        self.goal_fields = GoalFields(goals)
        layout.addLayout(self.goal_fields)
        self.apply_goal = button("적용", self.apply_editor, True)
        self.cancel_goal = button("취소", self.close_editor)
        layout.addLayout(
            row(label("1%↓  3% 미만 최소화", "note"), None, self.apply_goal, self.cancel_goal)
        )
        QShortcut(
            QKeySequence("Escape"),
            self.editor,
            self.close_editor,
            context=Qt.ShortcutContext.WidgetWithChildrenShortcut,
        )
        self.channel_bar.hide()
        self.goal_tools.hide()
        self.groups.setEnabled(False)
        self.notes.hide()
        self.removal_alert.hide()
        self.refresh_total()
        first = self.goal_fields.entries[0][2]
        first.setFocus()
        first.selectAll()

    def close_editor(self):
        if not self.editor:
            return
        self.editor.hide()
        self.editor.deleteLater()
        self.editor = None
        self.channel_bar.show()
        self.goal_tools.show()
        self.groups.setEnabled(True)
        self.notes.show()
        self.groups.setFocus()
        self.refresh_total()

    def apply_editor(self):
        try:
            goals = self.goal_fields.read(self.project.network.hz)
        except ValueError as exc:
            self.error(exc)
            return
        if self.set_goals(goals, self.edit_common):
            self.close_editor()

    def set_goals(self, goals, common=False):
        p = self.project
        settings = p.settings.copy()
        if not common:
            for c in self.selected_channels():
                settings[c.name] = replace(settings.get(c.name, ChannelSetting()), targets=goals)
        applied = self.preview(p, p.ports, goals if common else self.targets, self.larger, settings)
        if applied and common:
            self.preferred_targets = goals
        return applied

    def tune(self):
        p = self.project
        if p and not self.editor and p.active_channels and self.discard():
            self.calculate(p, p.ports, self.targets, self.larger)

    def performance(self):
        dialog = Performance(self, self.engine, self.project)
        if dialog.exec():
            engine = Engine(dialog.workers.value(), dialog.gpu.currentData())
            self.engine.close()
            self.engine = engine
            self.settings.setValue("workers", engine.workers)
            self.settings.setValue("gpu", engine.gpu)
            self.statusBar().showMessage("연산 설정 저장 완료  ·  다음 파일 읽기부터 적용됩니다.")

    def show_device(self, text):
        device = "CPU 전환" if "CPU 전환" in text else ("CUDA" if "CUDA" in text else "CPU")
        if device == "CUDA" and "CPU 재계산" in text:
            device = "CUDA + CPU"
        self.device_btn.setText(f"연산  ·  {device}…")
        self.device_btn.setToolTip(text.replace("  /  ", "\n"))

    def target_text(self):
        return target_text(self.targets)

    def calculate(self, p, ports, targets, larger):
        def task():
            p.calculate(ports, targets, larger, self.engine)
            return p

        self.run_job(
            "모델의 임피던스를 구하고 모든 목표의 제거 후보를 비교하고 있습니다…",
            task,
            self.show_project,
        )

    def show_project(self, project):
        previous = self.current.name if project is self.project and self.current else None
        self.close_editor()
        self.project = project
        self.targets, self.larger = project.targets, project.larger
        self.larger_box.setChecked(self.larger)
        self.dirty = False
        self.set_ready(True)
        self.show_device(project.processing)
        self.files.setText(f"{project.board.path.name}\n{project.network.path.name}")
        self.files.setToolTip(f"{project.board.path}\n{project.network.path}")
        count = sum(p.dut for p in project.ports)
        self.ports_button.setText(f"포트 {count}/{len(project.ports)}…")
        self.ports_button.setToolTip("사용 중인 측정 포트 / 전체 포트")
        hz = project.network.hz[project.network.hz > 0]
        self.wide.setToolTip(
            (
                f"Touchstone에 기록된 {hz.min() / 1e6:.6g} – {hz.max() / 1e6:.6g} MHz 전체"
                f"({len(hz):,}점)를 표시합니다.\n"
                if len(hz)
                else ""
            )
            + "끄면 표에서 선택한 목표 주파수 주변만 확대합니다. 0 Hz는 로그 축에 표시하지 않습니다."
        )
        index = next((i for i, c in enumerate(project.channels) if c.name == previous), 0)
        with QSignalBlocker(self.groups):
            names = [c.name for c in project.channels]
            if not previous or names != getattr(self, "channel_names", []):
                self.channel_names = names
                self.groups.setRowCount(0)
                self.groups.setRowCount(len(names))
                self.groups.setCurrentCell(index, 0)
                with QSignalBlocker(self.query):
                    self.query.clear()
                self.right.setEnabled(True)
                with QSignalBlocker(self.freq):
                    self.freq.clear()
        self.groups.setColumnHidden(2, project.preview)
        self.groups.horizontalHeaderItem(3).setText("상태" if project.preview else "제거")
        if not previous and project.preview:
            self.wide.setChecked(True)
            self.widen_sweep(True)
        self.visual.setCurrentIndex(0)
        self.detail.setCurrentIndex(0)
        self.choose_channel(index)
        self.selection_changed()
        self.refresh_total()
        excluded = (
            f" (미선택 NET 소속 {project.unselected_count:,}개)" if project.unselected_count else ""
        )
        if missing := project.missing_net_count:
            excluded += f"  ·  Touchstone 미연결 DUT NET {missing}개"
        self.statusBar().showMessage(
            f"{len(project.network.hz):,}개 주파수  ·  Decap {len(project.board.caps):,}개{excluded}  ·  "
            f"공통 목표 {self.target_text()}  ·  {'큰 용량 허용' if self.larger else '최소 용량 우선'}"
        )

    def group_row(self, i, c):
        mhz = self.freq.currentData()
        k = next((j for j, t in enumerate(c.targets) if t.mhz == mhz), 0)
        target = c.targets[k]
        custom = c.name in self.project.settings and self.project.settings[c.name].targets
        tip = ("개별 목표  " if custom else "공통 목표  ") + target_text(c.targets)
        if not c.enabled:
            tip += "\nPI 조정 제외 · 원본 유지"
        goal = "1%↓" if target.minimize else f"≤{target.percent:.10g}%"
        caption = f"{target.mhz:.10g} MHz  {goal}"
        item = self.groups.item(i, 0) or cell(self.groups, i, 0, "", left=True)
        item.setText(c.name + ("  ·  개별" if custom else "") + "\n" + caption)
        item.setToolTip(f"{c.name}\n{c.reason or tip}\n체크로 튜닝 선택 · 더블클릭으로 목표 편집")
        item.setCheckState(CHECKED if c.enabled else Qt.CheckState.Unchecked)
        if not c.enabled:
            cell(self.groups, i, 1, "—" if c.reason else f"{c.initial[k]:.2f}", MUTED)
            cell(self.groups, i, 2, "—", MUTED)
            cell(self.groups, i, 3, "제외", MUTED, tip=tip)
            return
        if c.preview:
            cell(
                self.groups,
                i,
                1,
                "—" if c.reason else target.display(c.initial[k], 2),
                GREEN if target.accepts(c.initial[k]) else AMBER,
                tip=c.reason or tip,
            )
            cell(self.groups, i, 2, "—", MUTED)
            cell(self.groups, i, 3, "확인" if c.reason else "대기", MUTED, tip=c.reason or tip)
            return
        for j, val in enumerate((c.initial[k], c.predicted[k])):
            cell(
                self.groups,
                i,
                j + 1,
                "—" if c.reason else target.display(val, 2),
                GREEN if target.accepts(val) else AMBER,
                tip=c.reason or f"{target.display(val, 6)}%  ·  {target.label}",
            )
        cell(
            self.groups,
            i,
            3,
            len(c.removed) if not c.reason else "확인",
            AMBER if c.removal_warnings else "",
            tip="\n".join(c.removal_warnings),
        )

    def refresh_total(self):
        p = self.project
        active = p.active_channels
        pending = sum(not c.met for c in active)
        excluded = len(p.channels) - len(active)
        if not active:
            self.summary.setText("조정 대상 없음")
        elif p.preview:
            self.summary.setText(f"튜닝 대상  {len(active)} / {len(p.channels)}")
        else:
            self.summary.setText(f"예상 충족  {len(active) - pending} / {len(active)}")
        count = len(p.removed)
        self.total.setText("원본 PI  ·  튜닝 전" if p.preview else f"추가 제거  {count:,}개")
        for control, action, enabled in (
            (self.save_btn, self.save_action, count > 0),
            (self.compare_btn, self.compare_action, bool(active) and not p.preview),
            (self.tune_btn, self.tune_action, bool(active)),
        ):
            control.setEnabled(enabled and not self.editor)
            action.setEnabled(control.isEnabled())
        issues = p.issues()
        self.report_btn.setText(f"검토 보고서 ({len(issues)})" if issues else "검토 보고서")
        warnings = p.removal_warnings
        self.removal_alert.setVisible(bool(warnings) and not self.editor)
        self.removal_alert.setText(f"대량·전량 제거 경고 {len(warnings)}건  ·  보고서 확인")
        self.removal_alert.setToolTip("\n".join(warnings))
        if p.preview:
            self.notes.setText(
                "행 선택은 목표 편집용입니다. 체크한 채널만 튜닝합니다.\nCtrl·Shift로 여러 행 선택  ·  더블클릭으로 목표 편집"
            )
            self.notes.setToolTip("")
            return
        rule = "채널별 목표 기준" + (
            " (1%는 3% 미만)" if any(t.minimize for c in active for t in c.targets) else ""
        )
        status = f"확인 필요 {pending}개" if pending else "예상 충족"
        if excluded:
            status = (status + "  ·  " if active else "") + f"조정 제외 {excluded}개"
        comparison = p.comparison_warnings
        note = (
            f"재해석 {len(p.measured)}/{len(active)}채널  ·  판정 변경 {len(comparison)}건"
            if p.actual
            else "예상치는 PowerSI 재해석으로 확인하세요."
        )
        self.notes.setText(f"{rule}  ·  {status}\n{note}")
        self.notes.setToolTip("\n".join(comparison))

    def frequency_changed(self, k):
        if k < 0 or not self.project:
            return
        self.groups.blockSignals(True)
        for i, c in enumerate(self.project.channels):
            self.group_row(i, c)
        self.groups.blockSignals(False)
        if self.current:
            self.refresh_sites()

    def widen_sweep(self, enabled):
        self.sweep.focus = not enabled
        self.sweep.update()

    def filter_channels(self, text):
        if not self.project:
            return
        visible = []
        selection = self.groups.selectionModel()
        flags = QItemSelectionModel.SelectionFlag
        for i, c in enumerate(self.project.channels):
            keep = text.casefold() in c.name.casefold()
            # Qt also selects hidden rows on Ctrl+A. Never restore them with the filter.
            if keep and self.groups.isRowHidden(i):
                selection.select(self.groups.model().index(i, 0), flags.Deselect | flags.Rows)
            self.groups.setRowHidden(i, not keep)
            if keep:
                visible.append(i)
        if visible and self.groups.currentRow() not in visible:
            self.groups.setCurrentCell(visible[0], 0)
        elif visible and not self.selected_channels():
            self.groups.selectRow(self.groups.currentRow())
        self.right.setEnabled(bool(visible))
        self.selection_changed()

    def choose_channel(self, index, *_):
        if index < 0 or not self.project:
            return
        self.current = c = self.project.channels[index]
        mhz = self.freq.currentData()
        self.freq.blockSignals(True)
        self.freq.clear()
        self.freq.setMinimumContentsLength(20 if any(t.minimize for t in c.targets) else 14)
        for t in c.targets:
            self.freq.addItem(f"{t.mhz:.10g} MHz  " + (t.label if c.enabled else "조정 제외"), t.mhz)
        self.freq.setCurrentIndex(max(0, self.freq.findData(mhz)))
        self.freq.setToolTip(
            target_text(c.targets) if c.enabled else "PI 조정 제외 · 원본 확인용 주파수"
        )
        self.freq.blockSignals(False)
        self.keep_btn.setEnabled(c.tuned)
        self.restore_btn.setEnabled(c.tuned)
        self.only_removed.setEnabled(c.tuned)
        if not c.tuned:
            self.only_removed.setChecked(False)
        self.channel_title.setText(c.name)
        self.channel_title.setToolTip(c.name)
        self.sweep.selected = -1
        for widget in (self.map_site, self.cap_site):
            widget.blockSignals(True)
            widget.clear()
            widget.addItem("전체 SITE", "")
            for r in c.rails:
                widget.addItem(f"SITE {r.port.site}", r.port.site)
            widget.blockSignals(False)
        self.cap_query.blockSignals(True)
        self.cap_query.clear()
        self.cap_query.blockSignals(False)
        self.part.blockSignals(True)
        self.part.clear()
        self.part.addItems(sorted({cap.part for r in c.rails for cap in r.caps}))
        self.part.blockSignals(False)
        self.show_model()
        self.map_changed()
        self.frequency_changed(self.freq.currentIndex())
        self.populate_caps()

    def refresh_sites(self):
        c = self.current
        k = self.freq.currentIndex()
        actual = self.project.measured.get(c.name)
        self.sweep.index = k
        self.sweep.set_data(self.project.network, c, c.targets, self.project.actual if actual else None)
        target = c.targets[k]
        display = target.display
        measured = ""
        if actual:
            status = "충족" if target.accepts(actual[1][k]) else "미달"
            measured = f"   재해석 {display(actual[1][k])}% {status}"
        elif self.project.actual:
            measured = "   재해석 미포함"
        if c.tuned:
            self.result.setText(
                c.reason or f"편차  {display(c.initial[k])}%  →  {display(c.predicted[k])}%" + measured
            )
        else:
            prefix = "" if c.enabled else "PI 조정 제외  ·  "
            self.result.setText(prefix + (c.reason or f"원본 편차 {c.initial[k]:.3f}%"))
        t = self.sites
        t.setColumnHidden(3, not c.tuned)
        t.setColumnHidden(4, not c.tuned)
        t.horizontalHeaderItem(5).setText("장착 → 잔여" if c.tuned else "원본 장착")
        t.setColumnHidden(6, actual is None)
        t.setRowCount(len(c.rails))
        for i, r in enumerate(c.rails):
            a, b = c.before[i, k] * 1000, c.after[i, k] * 1000
            port = r.port
            side = self.project.rows[port.index].side or "수동"
            cell(t, i, 0, f"SITE {port.site}", COLORS[i % len(COLORS)])
            cell(t, i, 1, port.index + 1, tip=f"{side} · {port.name}")
            cell(t, i, 2, f"{a:.3f}", AMBER if c.before[i, k] == max(c.before[:, k]) else "")
            cell(t, i, 3, f"{b:.3f}", AMBER if c.after[i, k] == max(c.after[:, k]) else "")
            cell(t, i, 4, f"{b - a:+.3f}", MUTED if a == b else "")
            cell(
                t,
                i,
                5,
                f"{r.count} → {r.count - len(r.branches.keys() & c.removed)}" if c.tuned else r.count,
            )
            cell(t, i, 6, f"{actual[0][i, k] * 1000:.3f}" if actual else "—")
            cell(t, i, 7, port.net, left=True, tip=r.reason or port.net)
        if not c.tuned:
            self.explain.setText(
                f"원본 평균 {c.before[:, k].mean() * 1000:.3f} mΩ  ·  "
                + (
                    "왼쪽에서 목표를 확인하고 튜닝을 실행하세요."
                    if c.enabled
                    else "튜닝 제외 · 원본 장착 상태를 유지합니다."
                )
            )
            return
        self.explain.setText(
            c.reason
            or (
                "예상 최댓값이 증가했습니다. 제거 선택을 확인하세요."
                if c.increased_peak
                else "  ·  ".join(dict.fromkeys(r.reason for r in c.rails if r.reason))
                or f"원본 평균 {c.before[:, k].mean() * 1000:.3f} mΩ   ·   예상 평균 {c.after[:, k].mean() * 1000:.3f} mΩ"
                f"   ·   {len(c.removed)}개 제거   ·   "
                + ("추천안" if c.removed == c.suggested else "수동 변경")
            )
        )

    def site_selected(self, i, *_):
        self.sweep.selected = i
        self.sweep.update()

    def open_site(self, i, *_):
        self.cap_site.setCurrentIndex(i + 1)
        self.map_site.setCurrentIndex(i + 1)
        self.visual.setCurrentIndex(1)
        self.detail.setCurrentIndex(1)

    def show_model(self):
        name = self.part.currentText()
        model = self.project.models.get(name)
        header = format_cap(model.nominal) if model else "공칭 용량 또는 모델 미확인"
        self.text.setPlainText(header + "\n\n" + self.project.board.models.get(name, "모델 없음"))

    def map_changed(self):
        self.art = None
        self.layer.clear()
        self.layer.addItem("전체 구리층")
        self.layer.setEnabled(False)
        self.copper.setEnabled(bool(self.map_site.currentData()))
        self.copper.setToolTip("먼저 도면에서 SITE를 한 개 선택하세요.")
        self.map.layer = ""
        self.map.set_data(self.project.board, self.current, self.map_site.currentData())
        board = self.project.board
        self.around.setEnabled(bool(board.parts))
        self.around.setToolTip(
            "\n".join(
                [
                    "SPD에 연결이 기록된 모든 부품의 몸체와 패드를 함께 표시합니다.",
                    "끄면 선택한 채널의 DUT PAD와 Decap만 남습니다.",
                    *board.layout_notes,
                ]
            )
        )
        self.face.setEnabled(self.map.has_faces)
        self.face.setToolTip(
            "Top·Bottom 면만 따로 봅니다. 면을 알 수 없는 부품은 전체 면에서만 표시합니다."
            if self.map.has_faces
            else "이 SPD에서는 부품이 놓인 면을 확인할 수 없습니다."
        )
        if not self.map.has_faces:
            self.face.setCurrentIndex(0)

    def face_changed(self, index):
        self.map.set_face(*self.face.itemData(index))

    def face_followed(self, side):
        # The view turned the board over for a decap on the hidden face; show that in the selector.
        self.face.blockSignals(True)
        self.face.setCurrentIndex(self.face.findText(side))
        self.face.blockSignals(False)

    def show_around(self, enabled):
        self.map.set_context(enabled)

    def layer_changed(self, text):
        self.map.layer = text if self.layer.currentIndex() > 0 else ""
        self.map.update()

    def read_copper(self):
        net = self.current.rails[self.map_site.currentIndex() - 1].port.net
        self.run_job(
            f"{net}의 구리층과 배선을 읽고 있습니다…",
            lambda: read_artwork(self.project.board.path, {net}),
            self.show_copper,
        )

    def show_copper(self, art):
        self.art = art
        self.map.set_artwork(art)
        self.layer.addItems(sorted({s.layer for s in art.shapes}))
        self.layer.setEnabled(bool(art.shapes))
        self.layer.setToolTip("\n".join(art.warnings))
        self.statusBar().showMessage(f"{len(art.shapes):,}개 도형  ·  " + "  ".join(art.warnings))

    def populate_caps(self, *_):
        if not self.project or not self.current:
            return
        # Defer thousands of table cells while browsing PI curves.
        if self.detail.currentIndex() != 1:
            self.caps.setRowCount(0)
            return
        ch = self.current
        site = self.cap_site.currentData()
        q = self.cap_query.text().casefold()
        rows = [
            (r.port.site, c)
            for r in ch.rails
            for c in r.caps
            if (not site or site == r.port.site)
            and (not self.only_removed.isChecked() or c.ref in ch.removed)
            and q in (c.ref + " " + c.part + " " + c.net).casefold()
        ]
        rows.sort(
            key=lambda a: (
                len(a[0]),
                a[0],
                a[1].distance if a[1].distance is not None else float("inf"),
                a[1].ref,
            )
        )
        t = self.caps
        t.blockSignals(True)
        t.setUpdatesEnabled(False)
        t.setRowCount(len(rows))
        for i, (site, c) in enumerate(rows):
            changed = c.ref in ch.removed
            item = cell(t, i, 0, "")
            if c.ref in ch.eligible:
                item.setCheckState(CHECKED if changed else Qt.CheckState.Unchecked)
            else:
                item.setText("—")
                item.setToolTip(
                    "이미 비활성 상태이거나 모델·좌표·잔여 수량을 확인해야 합니다."
                    if ch.tuned
                    else (
                        "튜닝 실행 후 선택할 수 있습니다." if ch.enabled else "PI 조정 제외 · 원본 유지"
                    )
                )
            model = self.project.models.get(c.part)
            state = (
                "제거 예정"
                if changed
                else ("확인 필요" if not c.adjustable else ("장착" if c.active else "비활성"))
            )
            cell(t, i, 1, site)
            cell(t, i, 2, c.ref)
            cell(t, i, 3, state, RED if changed else (GREEN if c.active else MUTED))
            cell(t, i, 4, format_cap(model.nominal if model else None))
            cell(t, i, 5, f"{c.distance * 1000:.1f}" if c.distance is not None else "—")
            cell(t, i, 6, c.part, left=True)
            cell(t, i, 7, c.layer.removeprefix("Signal$"))
            cell(t, i, 8, f"{c.x:.4f}")
            cell(t, i, 9, f"{c.y:.4f}")
        t.setUpdatesEnabled(True)
        t.blockSignals(False)

    def pick_cap(self, ref):
        self.cap_site.setCurrentIndex(self.map_site.currentIndex())
        self.cap_query.clear()
        self.only_removed.setChecked(False)
        self.detail.setCurrentIndex(1)
        for i in range(self.caps.rowCount()):
            if self.caps.item(i, 2).text() == ref:
                self.caps.setCurrentCell(i, 2)
                self.map.focus_ref(ref)
                break

    def focus_cap(self, i, *_):
        if i < 0:
            return
        self.map.focus_ref(self.caps.item(i, 2).text())
        self.part.setCurrentText(self.caps.item(i, 6).text())

    def center_cap(self, i, j):
        if j == 0:
            return
        self.visual.setCurrentIndex(1)
        self.map_site.setCurrentIndex(self.map_site.findData(self.caps.item(i, 1).text()))
        self.map.focus_ref(self.caps.item(i, 2).text(), True)

    def cap_changed(self, item):
        if item.column() == 0:
            self.toggle_cap(self.caps.item(item.row(), 2).text())

    def toggle_cap(self, ref):
        if not self.current.enabled:
            self.statusBar().showMessage("PI 조정에서 제외한 채널입니다. 원본 장착 상태를 유지합니다.")
        elif self.current.preview:
            self.statusBar().showMessage("튜닝을 실행한 뒤 제거 목록을 수정하세요.")
        elif ref in self.current.eligible:
            self.set_channel(self.current.removed ^ {ref})
        else:
            self.statusBar().showMessage(f"{ref} · 비활성, 모델, 거리 또는 잔여 수량 확인이 필요합니다.")

    def set_channel(self, refs):
        if not self.current.tuned or self.current.removed == refs:
            return
        try:
            self.current.set_removed(refs)
        except ValueError as e:
            self.error(e)
        else:
            if self.project.actual:
                self.project.clear_actual()
                self.show_device(self.project.processing)
                self.statusBar().showMessage("선택이 바뀌어 이전 재해석 비교를 해제했습니다.")
            self.dirty = True
            with QSignalBlocker(self.groups):
                self.group_row(self.groups.currentRow(), self.current)
            self.refresh_total()
            self.refresh_sites()
            self.map.update()
        self.populate_caps()

    def compare(self):
        if self.project.preview or self.editor:
            self.error("목표를 적용하고 튜닝을 실행한 뒤 재해석 결과를 비교하세요.")
            return
        if not self.project.active_channels:
            self.error("왼쪽의 채널 목록에서 튜닝할 채널을 체크하세요.")
            return
        filename = QFileDialog.getOpenFileName(
            self, "재해석 결과 열기", str(self.project.board.path.parent), TS_FILTER
        )[0]
        if filename:
            self.run_job(
                "재해석 Touchstone을 읽고 있습니다…",
                lambda: read_network(Path(filename), self.engine),
                self.compare_ports,
            )

    def compare_ports(self, network):
        p = self.project
        rows = match_ports(p.board, network)
        source = {r.port.net: p.rows[r.port.index].side for c in p.active_channels for r in c.rails}
        selected = choose(rows, "LGA" if set(source.values()) == {"LGA"} else "DUT")
        dialog = PortDialog(self, p.board, rows, selected, "재해석 결과의 측정 포트 확인")
        if not dialog.exec():
            return
        mismatch = any(
            q.dut and q.net in source and source[q.net] != r.side for q, r in zip(dialog.ports, rows)
        )
        if mismatch and not self.confirm(
            "방향 확인", "원본과 측정 방향이 다르거나 불분명합니다. 그래도 비교할까요?"
        ):
            return
        try:
            p.compare(network, dialog.ports)
            self.show_device(network.processing)
            self.refresh_total()
        except ValueError as e:
            self.error(e)
            return
        self.refresh_sites()
        self.visual.setCurrentIndex(0)
        self.detail.setCurrentIndex(0)
        self.statusBar().showMessage(
            f"재해석 비교  ·  {network.path.name}  ·  현재 제거안과 같은 조건인지 확인하세요."
        )

    def report(self):
        HtmlDialog(self, "제거 검토 보고서", report(self.project), "PI-Review.html").exec()

    def save(self):
        project = self.project
        if self.editor:
            self.error("목표 편집을 마친 뒤 저장하세요.")
            return
        refs = project.removed
        if not refs:
            self.error("제거 선택이 없습니다. 원본을 그대로 사용할 수 있습니다.")
            return
        active = project.active_channels
        remain = sum(not c.met for c in active)
        warning = f"\n목표 미달 또는 확인 필요 채널 {remain}개" if remain else ""
        if warnings := project.removal_warnings:
            warning += f"\n대량·전량 제거 경고 {len(warnings)}건\n" + "\n".join(warnings[:3])
            if len(warnings) > 3:
                warning += "\n나머지 경고는 검토 보고서에서 확인하세요."
        if any(c.increased_peak for c in active):
            warning += "\n수동 변경으로 예상 최댓값이 증가한 채널이 있습니다."
        if project.board.path.resolve() == (ROOT / "examples/demo.spd").resolve():
            warning += "\n합성 예제는 PowerSI 해석에 사용할 수 없습니다."
        path = project.board.path
        default = path.with_name(path.stem + "_adjusted.spd")
        if path.parent == ROOT / "examples":
            default = Path.home() / default.name
        filename = QFileDialog.getSaveFileName(
            self,
            "새 SPD 파일로 저장",
            str(default),
            "Sigrity (*.spd)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )[0]
        if not filename:
            return
        out = with_extension(filename, ".spd")
        goals = self.target_text()
        if any(c.targets != self.targets for c in active):
            goals = "\n".join(f"{c.name}   {target_text(c.targets)}" for c in active[:4])
            if len(active) > 4:
                goals += f"\n외 {len(active) - 4}개 채널 · 검토 보고서에서 전체 목표 확인"
        if not self.confirm(
            "제거 목록 확인",
            f"조정 대상 {len(active)}개 채널 · 제외 {len(project.channels) - len(active)}개 채널\n"
            f"Decap {len(refs)}개를 비활성화합니다.\n{goals}{warning}\n\n{out}\n\n"
            "원본은 유지합니다. 새 SPD를 저장할까요?",
        ):
            return

        def saved(_):
            self.dirty = False
            self.statusBar().showMessage(f"저장 및 바이트 검증 완료  ·  {out}")
            QMessageBox.information(
                self,
                "저장 완료",
                f"{len(refs)}개 비활성화 · 원본 보존\n{out}\n\nPowerSI에서 새 SPD를 열어 같은 조건으로 확인하세요.",
            )

        self.run_job(
            "원본과 선택한 Usage를 확인하고 새 파일을 검증합니다…",
            lambda: export_spd(project.board, refs, out),
            saved,
        )

    def help(self):
        HtmlDialog(self, "SPD PI Adjust · 사용 안내서", tutorial(), "SPD-PI-Adjust-Help.html").exec()

    def about(self):
        QMessageBox.about(
            self,
            "프로그램 정보",
            f"SPD PI Adjust  v{__version__}\n\n"
            "PowerSI용 Decap 제거 후보 검토 도구\n"
            "예상 결과는 전자기장 해석을 대체하지 않습니다.\n\n"
            "Python · Qt for Python (PySide6) · NumPy · threadpoolctl\n"
            "오픈 소스 고지는 배포 폴더의 notices에서 확인하세요.",
        )


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("SPD PI Adjust")
    theme(app)
    window = Window()
    if sys.argv[1:] in (["--self-test"], ["--self-test-cuda"]):
        from tempfile import TemporaryDirectory

        from .spd import parse_spd

        check_cuda = sys.argv[1] == "--self-test-cuda"
        engine = Engine(1, "cuda" if check_cuda else "cpu")
        try:
            read = engine.submit(parse_spd, ROOT / "examples/demo.spd")
            network = read_network(ROOT / "examples/demo.s12p", engine)
            project = Project(read.result(), network)
            if check_cuda and ("CUDA" not in network.processing or "CPU 전환" in network.processing):
                return 3
            project.calculate(project.ports, window.targets, False, engine)
        finally:
            engine.close()
        window.show_project(project)
        window.open_site(0)
        window.show_copper(read_artwork(project.board.path, {"VCORE/0"}))
        window.grab()
        window.wide.click()
        window.face.setCurrentIndex(3)
        window.grab()
        if (
            len(project.removed) != 10
            or not window.art.shapes
            or window.sweep.focus
            or sum(len(part.pads) for part in project.board.parts) != 378
            or (window.map.side, window.map.mirror) != ("Bottom", True)
            or window.windowIcon().pixmap(32).isNull()
            or tutorial().count("data:image/png;base64,") != 5
            or "VCORE" not in report(project)
        ):
            return 1
        with TemporaryDirectory() as folder:
            path = Path(folder) / "adjusted.spd"
            export_spd(project.board, project.removed, path)
            if sum(not c.active for c in parse_spd(path).caps) != 14:
                return 2
        project.calculate(project.ports, (Target(100, 1),), True)
        if len(project.removed) != 11 or not all(c.met for c in project.channels):
            return 4
        window.preview(project, project.ports, window.targets, True, {})
        window.groups.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        window.groups.setCurrentCell(1, 0)
        window.open_editor()
        _, mhz, limit = window.goal_fields.entries[0]
        mhz.setValue(50)
        limit.setValue(0.5)
        window.apply_editor()
        if not project.preview or project.removed or project.channels[0].enabled:
            return 5
        project.calculate(project.ports, project.targets, project.larger)
        window.show_project(project)
        if project.channels[0].eligible or window.freq.currentData() != 50 or len(project.removed) != 1:
            return 6
        return 0
    window.show()
    return app.exec()
