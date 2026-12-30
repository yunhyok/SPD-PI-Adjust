import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QMimeData, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QToolTip

from pi_adjust.app import AMBER, GREEN, Window
from pi_adjust.artwork import read_artwork
from pi_adjust.planner import ChannelSetting, Target
from pi_adjust.project import Project, report
from pi_adjust.spd import parse_spd
from pi_adjust.widgets import (
    CHECKED,
    ROOT,
    Conditions,
    HtmlDialog,
    Inputs,
    Performance,
    PortDialog,
    theme,
    tutorial,
    with_extension,
)


@pytest.fixture(scope="module")
def app():
    q = QApplication.instance() or QApplication([])
    theme(q)
    return q


@pytest.fixture
def window(app):
    w = Window()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.show()
    p = Project.read(ROOT / "examples/demo.spd", ROOT / "examples/demo.s12p")
    p.calculate(p.ports, w.targets, False)
    w.show_project(p)
    app.processEvents()
    yield w
    w.dirty = False
    w.close()


def finish_jobs(w):
    for _ in range(3):
        if not w.job:
            return
        assert w.job.wait(10_000)
        QApplication.processEvents()
    assert w.job is None


def test_ports_pair_and_manual_selection(app, window, monkeypatch):
    p = window.project
    d = PortDialog(window, p.board, p.rows, p.ports)
    i, j = d.order.index(0), d.order.index(8)
    assert abs(i - j) == 1
    assert d.grid.item(i, 0).checkState() == CHECKED
    d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    d.show()
    app.processEvents()
    rect = d.grid.visualItemRect(d.grid.item(j, 0))
    pos = rect.center()
    pos.setX(rect.left() + 10)
    QTest.mouseClick(d.grid.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert d.grid.item(i, 0).checkState() != CHECKED
    assert d.grid.item(j, 0).checkState() == CHECKED
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    d.accept()
    assert d.ports[8].dut and not d.ports[0].dut
    assert all(port.index == k for k, port in enumerate(d.ports))


def test_net_edit_fills_channel_and_site(window):
    p = window.project
    d = PortDialog(window, p.board, p.rows, p.ports)
    row = d.order.index(0)
    d.grid.item(row, 3).setText("VIO/2")
    assert [d.grid.item(row, j).text() for j in (4, 5, 6)] == ["VIO", "2", "수동 수정"]
    # A name without a SITE suffix leaves the user's channel and SITE alone.
    d.grid.item(row, 5).setText("7")
    d.grid.item(row, 3).setText("PLAIN")
    assert [d.grid.item(row, j).text() for j in (4, 5)] == ["VIO", "7"]
    d.grid.item(row, 3).setText("U12_IO_A")
    assert [d.grid.item(row, j).text() for j in (4, 5)] == ["IO_A", "12"]


def test_partial_sweep_only_displays_complete_channels(window):
    p = window.project
    subset = tuple(q for q in p.ports if q.dut and q.channel == "VIO")
    p.compare(p.network, subset)
    window.refresh_total()
    window.refresh_sites()
    assert "재해석 1/2채널" in window.notes.text()
    assert "재해석 미포함" in window.result.text()
    assert window.sweep.actual is None and window.sites.isColumnHidden(6)
    window.groups.setCurrentCell(1, 0)
    assert window.sweep.actual and not window.sites.isColumnHidden(6)
    assert "미포함" not in window.result.text()
    assert "전체 2개 중 1개 채널만 재해석 비교" in report(p)
    with pytest.raises(ValueError, match="SITE"):
        p.compare(p.network, subset + (p.ports[0],))
    assert set(p.measured) == {"VIO"}
    with pytest.raises(ValueError, match="중복"):
        p.compare(p.network, subset * 2)


def test_dotted_names_keep_every_part_and_two_spd_drop(window, monkeypatch, tmp_path):
    assert with_extension(tmp_path / "board_v1.1", ".spd").name == "board_v1.1.spd"
    assert with_extension(tmp_path / "board.SPD", ".spd").name == "board.SPD"
    assert with_extension("review.2026.12", ".html").name == "review.2026.12.html"
    seen = []
    monkeypatch.setattr(Inputs, "exec", lambda d: seen.append([f.text() for f in d.fields]) or 0)
    monkeypatch.setattr(window, "load", lambda *paths: seen.append(paths))

    def drop(*names):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(tmp_path / name)) for name in names])
        window.dropEvent(
            QDropEvent(
                QPointF(5, 5),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )

    drop("first.spd", "second.SPD")
    assert seen == [[str(tmp_path / "first.spd"), ""]]
    drop("sweep.S12P", "first.spd")
    assert seen[1] == (tmp_path / "first.spd", tmp_path / "sweep.S12P")


def test_async_load_with_out_of_range_target(window, monkeypatch):
    messages = []
    monkeypatch.setattr(window, "error", messages.append)
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: messages.append(text))

    def use_default(d):
        d.accept()
        return d.result()

    def correct_target(d):
        d.accept()
        assert not d.result()
        d.entries[0][1].setValue(100)
        return use_default(d)

    monkeypatch.setattr(PortDialog, "exec", use_default)
    monkeypatch.setattr(Conditions, "exec", correct_target)
    window.targets = (Target(99999, 5),)
    window.query.setText("missing")
    old = window.project
    window.demo()
    finish_jobs(window)
    assert window.job is None and window.project is not old
    assert window.current.name == "VCORE" and window.right.isEnabled()
    assert window.targets == (Target(100, 5),)
    assert len(messages) == 1 and "입력 범위" in messages[0]


def test_conditions_and_tabs(app, window):
    w = window
    d = Conditions(w, w.targets, False)
    for check, f, v in d.entries[1:]:
        check.setChecked(True)
        assert f.isEnabled() and v.isEnabled()
    d.accept()
    p = w.project
    p.calculate(p.ports, d.targets, True)
    w.show_project(p)
    for width, height in ((900, 600), (1366, 740)):
        w.resize(width, height)
        app.processEvents()
        assert w.save_btn.isVisible() and w.save_btn.width() > 55
        for k in (1, 2, 0):
            w.freq.setCurrentIndex(k)
            assert w.sweep.index == k
            assert not w.grab().isNull()
    w.query.setText("VIO")
    assert w.current.name == "VIO"
    w.query.clear()
    w.groups.setCurrentCell(0, 0)
    assert w.current.name == "VCORE"


def test_channel_setup_before_search_and_reenable(app, window, monkeypatch):
    w = window
    p = w.project
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: messages.append(a[-1]))
    monkeypatch.setattr(PortDialog, "exec", lambda d: d.accept() or d.result())

    def configure(d):
        d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        d.show()
        app.processEvents()
        if not d.names:
            assert "VIO" in d.windowTitle() and not d.larger.isVisible()
            d.entries[0][1].setValue(2000)
            d.accept()
            assert not d.result() and "입력 범위" in messages[-1]
            d.entries[0][1].setValue(50)
            d.entries[0][2].setValue(0.5)
        else:
            assert not d.settings["VIO"].targets and d.settings["VCORE"].enabled
            rect = d.grid.visualItemRect(d.grid.item(0, 0))
            point = rect.center()
            point.setX(rect.left() + 11)
            QTest.mouseClick(d.grid.viewport(), Qt.MouseButton.LeftButton, pos=point)
            assert not d.edit_goal.isEnabled() and "원본 유지" in d.grid.item(0, 3).text()
            d.grid.setCurrentCell(1, 1)
            d.edit_goal.click()
            assert d.grid.item(1, 2).text() == "개별" and d.reset_goal.isEnabled()
            d.entries[0][2].setValue(6)
            assert "50 MHz ≤ 0.5%" in d.grid.item(1, 3).text()
            d.larger.setChecked(True)
        d.accept()
        return d.result()

    monkeypatch.setattr(Conditions, "exec", configure)
    w.demo()
    finish_jobs(w)
    assert w.project is not p and w.targets == (Target(100, 6),)
    core, io = w.project.channels
    assert not core.enabled and io.targets == (Target(50, 0.5),)
    assert "제외" in w.groups.item(0, 3).text() and w.groups.item(0, 2).text() == "—"
    assert "0 / 1" in w.summary.text() and w.sites.isColumnHidden(3)
    assert w.sweep.channel is core and not w.restore_btn.isEnabled()
    w.map.toggle.emit("C1/0")
    w.set_channel({"C1/0"})
    assert not w.dirty and w.project.removed == io.removed and len(io.removed) == 1
    d = Conditions(
        w, w.targets, True, w.project.network.hz, ports=w.project.ports, settings=w.project.settings
    )
    d.check_all(Qt.CheckState.Unchecked)
    d.check_all(CHECKED)
    d.grid.setCurrentCell(1, 1)
    assert d.settings["VIO"].targets == io.targets
    d.reset_goal.click()
    assert "공통" == d.grid.item(1, 2).text() and "≤ 6%" in d.grid.item(1, 3).text()
    d.accept()
    assert not d.settings and w.project.settings["VIO"].targets == io.targets


def test_switch_channel_frequency_partial_results_and_save(window, monkeypatch, tmp_path):
    w = window
    p = w.project
    goals = (Target(100, 1), Target(53, 5), Target(50, 8))
    p.calculate(p.ports, (Target(50, 0.5),), True, settings={"VCORE": ChannelSetting(targets=goals)})
    p.compare(p.network, p.ports)
    w.show_project(p)
    w.resize(900, 600)
    w.freq.setCurrentIndex(2)
    w.wide.click()
    assert w.sweep.index == 2 and w.sweep.targets == goals and not w.sweep.grab().isNull()
    assert "50 MHz  ≤8%" in w.groups.item(0, 0).text()
    assert "50 MHz  ≤0.5%" in w.groups.item(1, 0).text()
    assert "50 MHz" in w.freq.currentText() and "3% 미만" in w.notes.text()
    w.query.setText("VIO")
    assert w.current.name == "VIO" and w.freq.count() == 1 and w.sweep.index == 0
    assert w.sites.item(0, 6).text() == f"{p.measured['VIO'][0][0, 0] * 1000:.3f}"
    assert w.sweep.actual and not w.grab().isNull()
    w.query.clear()
    w.groups.setCurrentCell(0, 0)
    assert w.freq.currentIndex() == 2
    w.freq.setCurrentIndex(1)
    assert "50 MHz" in w.groups.item(1, 0).text()
    messages = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "file.spd"), ""))
    monkeypatch.setattr(w, "confirm", lambda title, text: messages.append(text))
    w.save()
    assert "1% 최소화" in messages[0] and "50 MHz ≤ 0.5%" in messages[0]


def test_unused_common_goal_cannot_block_a_narrow_sweep(window, monkeypatch):
    p = window.project
    network = p.network
    p = Project(p.board, replace(network, hz=network.hz[:1], z=network.z[:1]))
    only = p.network.hz[0] / 1e6
    goals = (Target(only, 7),)
    d = Conditions(window, window.targets, False, p.network.hz, ports=p.ports)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: messages.append(a[-1]))
    d.set_override(goals)
    d.grid.setCurrentCell(1, 1)
    d.set_override(goals)
    d.reset_goal.click()
    d.accept()
    assert not d.result() and "입력 범위" in messages[-1]
    d.grid.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
    d.accept()
    assert d.result()
    p.calculate(p.ports, d.targets, False, settings=d.settings)
    assert p.channels[0].targets == goals and p.channels[1].targets[0].mhz == only
    assert not p.channels[1].enabled


def test_distinct_channel_frequencies_keep_input_precision(window):
    p = window.project
    goals = (Target(100.0001, 5), Target(100.0002, 1))
    p.calculate(p.ports, p.targets, True, settings={"VCORE": ChannelSetting(targets=goals)})
    window.show_project(p)
    for i, t in enumerate(goals):
        window.freq.setCurrentIndex(i)
        assert str(t.mhz) in window.freq.currentText() and str(t.mhz) in window.groups.item(0, 0).text()
        assert f"<td>VCORE</td><td>{t.mhz}</td>" in report(p)


def test_all_excluded_cancel_and_reopen(window, monkeypatch):
    w = window
    p = w.project
    w.set_channel(set())
    p.compare(p.network, p.ports)

    def disable(d):
        d.check_all(Qt.CheckState.Unchecked)
        d.accept()
        return d.result()

    monkeypatch.setattr(Conditions, "exec", disable)
    monkeypatch.setattr(w, "confirm", lambda *a: False)
    w.conditions()
    assert w.dirty and p.actual and not p.settings and not w.job
    monkeypatch.setattr(w, "confirm", lambda *a: True)
    w.conditions()
    finish_jobs(w)
    assert not p.active_channels and not p.actual and not p.removed
    assert not w.save_btn.isEnabled() and not w.compare_btn.isEnabled()
    assert "조정 대상 없음" in w.summary.text() and "예상 충족" not in w.notes.text()
    assert "조정 대상 없음" in report(p) and "미달" not in report(p)
    monkeypatch.setattr(Conditions, "exec", lambda d: d.accept() or d.result())
    monkeypatch.setattr(PortDialog, "exec", lambda d: d.accept() or d.result())
    w.demo()
    finish_jobs(w)
    assert len(w.project.active_channels) == 2 and len(w.project.removed) == 10


def test_minimize_controls_and_mixed_goals(app, window):
    dialog = Conditions(window, window.targets, False, window.project.network.hz)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    app.processEvents()
    mode, second, third = dialog.minimize
    first = dialog.entries[0][2]
    assert first.value() == 5 and not mode.isChecked()
    assert not second.isEnabled() and not third.isEnabled()
    first.setValue(7)
    QTest.keyClick(mode, Qt.Key.Key_Space)
    assert mode.isChecked() and first.value() == 1
    mode.click()
    assert first.value() == 7
    dialog.entries[1][0].setChecked(True)
    assert second.isEnabled()
    second.setChecked(True)
    assert dialog.entries[1][2].value() == 1
    first.selectAll()
    QTest.keyClicks(first, "1.000")
    assert mode.isChecked()
    first.setValue(5)
    assert not mode.isChecked() and second.isChecked()
    dialog.accept()
    assert dialog.targets == (Target(100, 5), Target(50, 1))
    restored = Conditions(window, dialog.targets, False)
    assert restored.minimize[1].isChecked()
    restored.minimize[1].click()
    assert restored.entries[1][2].value() == 5


def test_minimize_summary_and_strict_boundary(app, window):
    p = window.project
    p.calculate(p.ports, (Target(100, 1), Target(50, 5)), False)
    window.show_project(p)
    window.resize(900, 600)
    app.processEvents()
    assert "1% 최소화 (<3%)" in window.freq.currentText()
    assert "≤ 5%" in window.target_text() and "≤ 1%" not in window.target_text()
    assert "3% 미만" in window.notes.text()
    ch = window.current
    ch.predicted[0] = 2.99999
    window.group_row(0, ch)
    window.refresh_sites()
    assert window.groups.item(0, 2).foreground().color().name() == GREEN
    assert window.groups.item(0, 2).text() == "<3.00"
    assert "<3.000%" in window.result.text()
    ch.predicted[0] = 3.0
    window.group_row(0, ch)
    assert window.groups.item(0, 2).foreground().color().name() == AMBER
    p.compare(p.network, p.ports)
    p.measured[ch.name][1][0] = 2.99
    window.refresh_total()
    window.refresh_sites()
    assert "재해석 2.990% 충족" in window.result.text()
    assert "예상 미달 → 재해석 충족" in window.notes.toolTip()
    p.measured[ch.name][1][0] = 3
    window.refresh_sites()
    assert "재해석 3.000% 미달" in window.result.text()
    window.freq.setCurrentIndex(1)
    assert "≤ 5%" in window.freq.currentText()


def test_engine_settings_and_actual_device_label(window, monkeypatch, tmp_path):
    window.settings = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)

    def configure(d):
        d.workers.setValue(1)
        d.gpu.setCurrentIndex(d.gpu.findData("cpu"))
        d.accept()
        return d.result()

    monkeypatch.setattr(Performance, "exec", configure)
    window.performance()
    assert window.engine.limit == 1 and window.settings.value("gpu") == "cpu"
    window.show_device("CUDA GPU · 51점")
    assert "CUDA" in window.device_btn.text()
    window.show_device("CUDA GPU · 50점  /  1점 CPU 재계산")
    assert "CUDA + CPU" in window.device_btn.text()
    window.show_device("CPU 전환 사유 — CUDA 장치 없음")
    assert "CPU 전환" in window.device_btn.text()
    assert "장치 없음" in window.device_btn.toolTip()


def test_removal_warning_follows_manual_changes(window, monkeypatch, tmp_path):
    w = window
    ch = w.current
    w.set_channel(set(list(ch.rails[0].branches)[:5]))
    assert w.removal_alert.isVisible()
    assert "대량 제거 5/10개" in w.groups.item(0, 3).toolTip()
    assert "대량 제거 5/10개" in report(w.project)
    messages = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "test.spd"), ""))
    monkeypatch.setattr(w, "confirm", lambda title, text: messages.append(text))
    w.save()
    assert "대량 제거 5/10개" in messages[0]
    w.set_channel(set())
    assert not w.removal_alert.isVisible() and "대량 제거" not in report(w.project)


def test_map_checkboxes_export_reload(app, window, monkeypatch, tmp_path):
    w = window
    w.open_site(0)
    w.show_copper(read_artwork(w.project.board.path, {"VCORE/0"}))
    app.processEvents()
    assert len(w.art.shapes) > 0
    c = next(c for c, i in w.map.caps if c.ref == "C1/0")
    pos = w.map.transform().map(QPointF(c.x, c.y))
    assert w.map.hit(pos).ref == c.ref
    w.map.picked.emit(c.ref)
    assert w.caps.currentRow() == 0
    w.caps.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    assert c.ref not in w.project.removed and len(w.project.removed) == 9
    w.set_channel(w.current.suggested)
    assert c.ref in w.project.removed and len(w.project.removed) == 10
    w.project.compare(w.project.network, w.project.ports)
    w.refresh_sites()
    assert not w.sites.isColumnHidden(6)
    w.map.toggle.emit(c.ref)
    assert not w.project.actual and w.sites.isColumnHidden(6)
    path = tmp_path / "trial.spd"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    monkeypatch.setattr(w, "confirm", lambda *a: True)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    w.save()
    finish_jobs(w)
    assert w.job is None and not w.dirty
    reopened = parse_spd(path)
    assert sum(not c.active for c in reopened.caps) == 13


def test_large_sweep_tooltip_follows_selected_site(window, monkeypatch):
    plot = window.sweep
    first = window.current.rails[0]
    rails = tuple(replace(first, port=replace(first.port, site=str(i))) for i in range(32))
    plot.set_data(window.project.network, replace(window.current, rails=rails), window.targets)
    notes = []
    monkeypatch.setattr(QToolTip, "showText", lambda pos, text, widget: notes.append(text))
    for plot.selected in (-1, 12):
        assert not plot.grab().isNull()
        center = plot.scale_info[0].center
        plot.mouseMoveEvent(SimpleNamespace(position=center, globalPosition=center))
    assert notes[0].count("SITE ") == 32 and len(notes[0].splitlines()) == 17
    assert notes[1].count("SITE ") == 1 and "SITE 12 " in notes[1]


def test_full_sweep_toggle_and_board_faces(app, window):
    w = window
    hz = w.project.network.hz
    target = w.targets[0].mhz
    assert w.sweep.focus and not w.wide.isChecked() and w.wide.isCheckable()
    w.sweep.grab()
    _, lo, hi = w.sweep.scale_info
    assert target / 1.5 < 10**lo < target < 10**hi < target * 1.5
    w.wide.click()
    w.sweep.grab()
    _, lo, hi = w.sweep.scale_info
    assert not w.sweep.focus and w.wide.isChecked()
    assert (10**lo * 1e6, 10**hi * 1e6) == pytest.approx((hz[hz > 0].min(), hz.max()))
    assert f"{hz.max() / 1e6:.6g} MHz 전체({(hz > 0).sum():,}점)" in w.wide.toolTip()
    w.wide.click()
    assert w.sweep.focus
    w.visual.setCurrentIndex(1)
    assert w.wide.isHidden() and w.face.isEnabled() and w.around.isChecked()
    assert [w.face.itemText(i) for i in range(w.face.count())] == [
        "전체 면",
        "Top",
        "Bottom",
        "Bottom (반전)",
    ]
    assert w.map.context and len(w.project.board.parts) == 86
    w.face.setCurrentIndex(3)
    assert (w.map.side, w.map.mirror) == ("Bottom", True) and not w.map.grab().isNull()
    # Every demo decap sits on the top face, so centring one turns the board back over.
    w.detail.setCurrentIndex(1)
    w.center_cap(0, 2)
    assert (w.map.side, w.map.mirror, w.face.currentText()) == ("Top", False, "Top")
    assert w.map.selected == w.caps.item(0, 2).text()
    w.around.click()
    assert not w.map.context and not w.map.grab().isNull()
    w.around.click()
    w.face.setCurrentIndex(0)
    assert w.map.context and w.map.side == ""


def test_html_offline(window, tmp_path, monkeypatch):
    page = tutorial()
    assert page.count("data:image/png;base64,") == 5
    assert "3.31%" in page
    for name, html in [("help", page), ("report", report(window.project))]:
        dlg = HtmlDialog(window, "Test", html, "guide.html")
        assert "SPD PI ADJUST" in dlg.browser.toPlainText().upper()
        if name == "report":
            for anchor in ("summary", "sites", "changes"):
                assert f'href="#{anchor}"' in html and f'name="{anchor}"' in html
        path = Path(tmp_path) / (name + ".html")
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *a, target=path, **k: (str(target), "")
        )
        dlg.save(html, "test.html")
        assert path.read_text(encoding="utf-8") == html
