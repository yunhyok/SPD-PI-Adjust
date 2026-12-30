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


def test_async_load_previews_original_without_goals_or_search(window, monkeypatch):
    monkeypatch.setattr(PortDialog, "exec", lambda d: d.accept() or d.result())
    monkeypatch.setattr(Conditions, "exec", lambda d: pytest.fail("unexpected target prompt"))
    window.preferred_targets = (Target(99999, 5),)
    window.query.setText("missing")
    old = window.project
    with monkeypatch.context() as patch:
        patch.setattr("pi_adjust.planner.recommend", lambda *a: pytest.fail("unexpected search"))
        patch.setattr("pi_adjust.spice.Model.impedance", lambda *a: pytest.fail("unexpected SPICE"))
        window.demo()
        finish_jobs(window)
    p = window.project
    assert p is not old and p.preview and window.editor is None
    assert window.current.name == "VCORE" and window.right.isEnabled()
    assert window.targets == (Target(100, 5),) and "입력 범위" in window.statusBar().currentMessage()
    assert "17.673%" in window.result.text() and window.sites.isColumnHidden(3)
    assert window.wide.isChecked() and not window.sweep.focus and not window.sweep.grab().isNull()
    assert not p.removed and not window.current.eligible and not window.save_action.isEnabled()
    assert "튜닝 전" in report(p) and "예상 충족" not in report(p)
    assert not window.caps.rowCount()
    window.detail.setCurrentIndex(1)
    assert window.caps.rowCount() and window.caps.item(0, 0).text() == "—"
    window.tune_btn.click()
    finish_jobs(window)
    assert not p.preview and len(p.removed) == 10 and window.save_btn.isEnabled()
    assert not window.sites.isColumnHidden(3)
    window.detail.setCurrentIndex(1)
    assert window.caps.item(0, 0).checkState() == CHECKED


def test_conditions_and_tabs(app, window):
    w = window
    d = Conditions(w, w.targets, False)
    for check, f, v in d.fields.entries[1:]:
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


def test_inline_goals_and_tuning_use_the_checked_row(app, window, monkeypatch):
    w, p = window, window.project
    errors = []
    monkeypatch.setattr(w, "error", lambda msg: errors.append(str(msg)))
    w.groups.setCurrentCell(1, 0)
    rect = w.groups.visualItemRect(w.groups.item(0, 0))
    point = rect.center()
    point.setX(rect.left() + 11)
    QTest.mouseClick(w.groups.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert p.preview and not p.removed and not p.channels[0].enabled and p.channels[1].enabled
    assert w.groups.item(0, 3).text() == "제외" and w.groups.item(0, 2).text() == "—"
    w.groups.selectRow(1)
    w.target_button.click()
    w.resize(900, 600)
    app.processEvents()
    assert w.editor.isVisible() and w.sweep.isVisible() and not w.tune_action.isEnabled()
    assert (
        w.editor.mapTo(w, w.editor.rect().bottomRight()).x()
        < w.sweep.mapTo(w, w.sweep.rect().topLeft()).x()
    )
    first, second, _ = w.goal_fields.entries
    first[1].setValue(2000)
    w.apply_goal.click()
    assert "입력 범위" in errors[-1] and w.editor
    first[1].setValue(50)
    second[0].click()
    w.apply_goal.click()
    assert len(errors) == 2 and w.editor and "VIO" not in p.settings
    second[0].click()
    first[2].setValue(0.5)
    w.apply_goal.click()
    assert not w.editor and p.preview and p.channels[1].targets == (Target(50, 0.5),)
    assert w.current.name == "VIO" and w.freq.currentData() == 50
    w.larger_box.click()
    w.tune_btn.click()
    finish_jobs(w)
    core, io = p.channels
    assert not p.preview and p.larger and p.removed == io.removed and len(io.removed) == 1
    assert "0 / 1" in w.summary.text()
    w.groups.setCurrentCell(0, 0)
    assert w.sweep.channel is core and not w.restore_btn.isEnabled() and w.sites.isColumnHidden(3)
    w.map.toggle.emit("C1/0")
    w.set_channel({"C1/0"})
    assert not w.dirty and p.removed == io.removed


def test_inline_editor_matches_plot_after_ctrl_deselect(window):
    w = window
    rect = w.groups.visualItemRect(w.groups.item(1, 0))
    for _ in range(2):
        QTest.mouseClick(
            w.groups.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
            rect.center(),
        )
    assert [c.name for c in w.selected_channels()] == ["VCORE"]
    w.target_button.click()
    assert w.sweep.channel.name == "VCORE"
    assert w.goal_fields.goals() == w.current.targets


def test_bulk_goals_and_filtered_tuning(window):
    w, p = window, window.project
    w.groups.setFocus()
    QTest.keyClick(w.groups, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert {c.name for c in w.selected_channels()} == {"VIO", "VCORE"}
    w.target_button.click()
    w.goal_fields.minimize[0].click()
    second = w.goal_fields.entries[1]
    second[0].click()
    second[1].setValue(10)
    second[2].setValue(10)
    w.apply_goal.click()
    goals = (Target(100, 1), Target(10, 10))
    assert p.preview and all(c.targets == goals for c in p.channels)
    w.common_button.click()
    w.goal_fields.entries[0][2].setValue(6)
    w.apply_goal.click()
    assert w.targets == (Target(100, 6),) and all(c.targets == goals for c in p.channels)
    w.query.setText("VIO")
    w.select_all.click()
    assert [c.name for c in w.selected_channels()] == ["VIO"]
    w.disable_rows.click()
    assert w.query.text() == "VIO" and p.channels[0].enabled and not p.channels[1].enabled
    assert p.settings["VIO"].targets == goals
    assert "개별" in w.groups.item(1, 0).text() and "1%↓" in w.groups.item(1, 0).text()
    w.enable_rows.click()
    assert p.channels[1].targets == goals and p.channels[1].enabled
    w.reset_goal.click()
    assert p.channels[1].targets == w.targets and p.channels[0].targets == goals
    assert "VIO" not in p.settings
    w.query.clear()
    assert [c.name for c in w.selected_channels()] == ["VIO"]
    w.target_button.click()
    w.goal_fields.entries[0][2].setValue(9)
    w.cancel_goal.click()
    assert p.channels[1].targets == w.targets and w.editor is None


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


@pytest.mark.parametrize("hz", [1_000_012.3456, 50])
def test_load_narrow_sweep_and_zero_only(window, monkeypatch, hz):
    w = window
    board, network = w.project.board, w.project.network
    errors = []
    monkeypatch.setattr(PortDialog, "exec", lambda d: d.accept() or d.result())
    monkeypatch.setattr(w, "error", lambda msg: errors.append(str(msg)))
    single = replace(network, hz=network.hz[:1] * 0 + hz, z=network.z[:1])
    p = Project(board, single)
    w.loaded(p)
    only = single.hz[0] / 1e6
    assert p.preview and w.targets == (Target(only, 5),)
    w.open_editor()
    w.goal_fields.entries[0][2].setValue(7)
    w.apply_goal.click()
    assert p.channels[0].targets == (Target(only, 7),) and not errors
    w.loaded(Project(board, replace(single, hz=single.hz * 0)))
    assert w.project is p and "양의 주파수" in errors[-1]


def test_partial_range_preserves_common_goals_for_next_file(window, monkeypatch):
    w = window
    board, network = w.project.board, w.project.network
    monkeypatch.setattr(PortDialog, "exec", lambda d: d.accept() or d.result())
    common = (Target(100, 1), Target(50, 10))
    assert w.set_goals(common, common=True)
    single = replace(network, hz=network.hz[:1] * 0 + 1e8, z=network.z[:1])
    w.loaded(Project(board, single))
    assert w.targets == common[:1]
    w.loaded(Project(board, network))
    assert w.targets == common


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

    w.select_all.click()
    monkeypatch.setattr(w, "confirm", lambda *a: False)
    w.disable_rows.click()
    assert w.dirty and p.actual and not p.settings and not w.job
    w.groups.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    assert w.groups.item(0, 0).checkState() == CHECKED and not p.preview
    monkeypatch.setattr(w, "confirm", lambda *a: True)
    w.disable_rows.click()
    assert not p.active_channels and not p.actual and not p.removed
    assert not w.save_btn.isEnabled() and not w.compare_btn.isEnabled()
    assert not w.tune_btn.isEnabled() and not w.tune_action.isEnabled()
    assert "조정 대상 없음" in w.summary.text() and "예상 충족" not in w.notes.text()
    assert "조정 대상 없음" in report(p) and "미달" not in report(p)
    with pytest.raises(ValueError, match="튜닝 실행"):
        p.compare(p.network, p.ports)
    monkeypatch.setattr(PortDialog, "exec", lambda d: d.accept() or d.result())
    w.demo()
    finish_jobs(w)
    assert len(w.project.active_channels) == 2 and not w.project.removed and w.project.preview


def test_minimize_controls_and_mixed_goals(app, window):
    dialog = Conditions(window, window.targets, False)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    app.processEvents()
    mode, second, third = dialog.fields.minimize
    first = dialog.fields.entries[0][2]
    assert first.value() == 5 and not mode.isChecked()
    assert not second.isEnabled() and not third.isEnabled()
    first.setValue(7)
    QTest.keyClick(mode, Qt.Key.Key_Space)
    assert mode.isChecked() and first.value() == 1
    mode.click()
    assert first.value() == 7
    dialog.fields.entries[1][0].setChecked(True)
    assert second.isEnabled()
    second.setChecked(True)
    assert dialog.fields.entries[1][2].value() == 1
    first.selectAll()
    QTest.keyClicks(first, "1.000")
    assert mode.isChecked()
    first.setValue(5)
    assert not mode.isChecked() and second.isChecked()
    dialog.accept()
    assert dialog.targets == (Target(100, 5), Target(50, 1))
    restored = Conditions(window, dialog.targets, False)
    assert restored.fields.minimize[1].isChecked()
    restored.fields.minimize[1].click()
    assert restored.fields.entries[1][2].value() == 5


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
    assert all(s in page for s in ("3.31%", "튜닝 실행", "선택 목표", "공통 복원", "Ctrl+Enter"))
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
