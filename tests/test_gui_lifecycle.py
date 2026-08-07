import subprocess

import pytest

import gui.main as gui_main


class ImmediateThread:
    def __init__(self, target=None, daemon=None):
        self.target = target
        self.daemon = daemon

    def start(self):
        if self.target:
            self.target()


class RecordingThread:
    created = []

    def __init__(self, target=None, daemon=None):
        self.target = target
        self.daemon = daemon
        RecordingThread.created.append(self)

    def start(self):
        pass


class FakeButton:
    def __init__(self):
        self.configured = []

    def configure(self, **kwargs):
        self.configured.append(kwargs)


class FakeEvent:
    def __init__(self):
        self.set_called = False

    def set(self):
        self.set_called = True


class FakeWorkerProcess:
    def __init__(self, wait_timeouts=0):
        self.terminated = 0
        self.killed = 0
        self.wait_calls = 0
        self.wait_timeouts = wait_timeouts

    def poll(self):
        return None

    def terminate(self):
        self.terminated += 1

    def kill(self):
        self.killed += 1

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self.wait_calls <= self.wait_timeouts:
            raise subprocess.TimeoutExpired("fake-worker", timeout)
        return 0


def make_app():
    app = object.__new__(gui_main.App)
    app.merge_process = None
    app.schedule_process = None
    app._merge_thread = None
    app.schedule_thread = None
    app.schedule_stop_event = FakeEvent()
    app.stop_merge_btn = FakeButton()
    app.outputs = []
    app.after_calls = []
    app._close_in_progress = False
    app._next_merge_time = None
    app._merge_launching = False
    app._schedule_launching = False
    app.destroyed = False
    app._mutex_handle = None
    app._append_merge_output = lambda text: app.outputs.append(text)
    app.after = lambda delay, callback: (app.after_calls.append((delay, callback)), callback())[1]
    app.destroy = lambda: setattr(app, "destroyed", True)
    return app


def test_stop_merge_terminates_scheduled_worker(monkeypatch):
    monkeypatch.setattr(gui_main.threading, "Thread", ImmediateThread)
    requested = []
    monkeypatch.setattr(gui_main.merge_mod, "request_stop", lambda: requested.append(True))

    app = make_app()
    app.schedule_process = FakeWorkerProcess()

    gui_main.App._stop_merge(app)

    assert requested == [True]
    assert app.schedule_process is None
    assert app.stop_merge_btn.configured[-1] == {"state": "disabled"}
    assert any("worker" in line for line in app.outputs)


def test_stop_merge_force_kills_worker_after_timeout(monkeypatch):
    monkeypatch.setattr(gui_main.threading, "Thread", ImmediateThread)

    app = make_app()
    proc = FakeWorkerProcess(wait_timeouts=1)

    gui_main.App._terminate_worker_process_async(
        app,
        proc,
        label="manual",
        stop_msg="stopping",
        done_msg="done",
        force_msg="force",
    )

    assert proc.terminated == 1
    assert proc.killed == 1
    assert proc.wait_calls == 2


def test_stop_merge_during_worker_launch_does_not_report_no_worker(monkeypatch):
    requested = []
    monkeypatch.setattr(gui_main.merge_mod, "request_stop", lambda: requested.append(True))

    app = make_app()
    app._merge_launching = True

    gui_main.App._stop_merge(app)

    assert requested == [True]
    assert app.stop_merge_btn.configured[-1] == {"state": "disabled"}
    assert any("正在启动" in line for line in app.outputs)
    assert not any("没有正在运行" in line for line in app.outputs)


def test_on_close_starts_background_cleanup_without_main_thread_wait(monkeypatch):
    RecordingThread.created = []
    monkeypatch.setattr(gui_main.threading, "Thread", RecordingThread)
    requested = []
    monkeypatch.setattr(gui_main.merge_mod, "request_stop", lambda: requested.append(True))

    app = make_app()
    app.merge_process = FakeWorkerProcess()

    gui_main.App._on_close(app)

    assert requested == [True]
    assert app.schedule_stop_event.set_called is True
    assert app.stop_merge_btn.configured[-1] == {"state": "disabled"}
    assert len(RecordingThread.created) == 1
    assert RecordingThread.created[0].target is not None
    assert app.merge_process.terminated == 0
    assert app.merge_process.wait_calls == 0
    assert app._close_in_progress is True


def test_on_close_is_idempotent(monkeypatch):
    RecordingThread.created = []
    monkeypatch.setattr(gui_main.threading, "Thread", RecordingThread)
    monkeypatch.setattr(gui_main.merge_mod, "request_stop", lambda: None)

    app = make_app()

    gui_main.App._on_close(app)
    gui_main.App._on_close(app)

    assert len(RecordingThread.created) == 1
