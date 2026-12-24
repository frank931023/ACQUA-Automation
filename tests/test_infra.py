"""共用基礎:JSON 檔、錯誤分類、日誌、設定載入、prefs、執行紀錄、上下文、工作執行緒。

全部只碰 tmp_path,不碰專案資料夾裡真的檔案。
"""
import json
import logging
import os
import threading
import time

import pytest
from conftest import mock_config

from acqua import env, jsonfile
from acqua.context import context_key, parse_ctx, project_id_of
from acqua.errors import AcquaError, Conflict, ExternalError, InvalidInput, NotFound, best_effort
from acqua.prefs import Prefs
from acqua.runlog import RunLog
from acqua.state import SharedState, attach_logging
from acqua.worker import make_worker


def logs(state, since=0):
    return [(e["level"], e["text"]) for e in state.events_since(since) if e["kind"] == "log"]


# ── jsonfile ────────────────────────────────────────

def test_write_then_read_round_trip_with_unicode(tmp_path):
    p = str(tmp_path / "sub" / "x.json")                 # 資料夾不存在也要能寫
    jsonfile.write_atomic(p, {"名稱": "擺位", "n": [1, 2]})
    assert jsonfile.read(p) == {"名稱": "擺位", "n": [1, 2]}
    assert os.listdir(tmp_path / "sub") == ["x.json"]   # 沒有殘留暫存檔


def test_missing_file_is_quiet_corrupt_file_warns(tmp_path, caplog):
    assert jsonfile.read(str(tmp_path / "none.json"), {"d": 1}) == {"d": 1}
    assert not caplog.records
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="acqua"):
        assert jsonfile.read(str(bad), "fallback") == "fallback"
    assert any("bad.json" in r.getMessage() for r in caplog.records)


def test_replace_retries_a_transient_lock_then_gives_up(tmp_path, monkeypatch):
    p = str(tmp_path / "x.json")
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("locked by OneDrive")
        real(src, dst)
    monkeypatch.setattr(jsonfile.os, "replace", flaky)
    monkeypatch.setattr(jsonfile, "REPLACE_WAIT", 0)
    jsonfile.write_atomic(p, {"ok": True})
    assert len(calls) == 3 and jsonfile.read(p) == {"ok": True}

    def always(src, dst):
        raise PermissionError("still locked")
    monkeypatch.setattr(jsonfile.os, "replace", always)
    with pytest.raises(PermissionError):
        jsonfile.write_atomic(p, {"ok": False})
    assert jsonfile.read(p) == {"ok": True}              # 舊內容還在
    assert [f for f in os.listdir(tmp_path) if f.endswith(".tmp")] == []


def test_unserialisable_data_leaves_the_old_file_alone(tmp_path):
    p = str(tmp_path / "x.json")
    jsonfile.write_atomic(p, {"v": 1})
    with pytest.raises(TypeError):
        jsonfile.write_atomic(p, {"v": object()})
    assert jsonfile.read(p) == {"v": 1} and os.listdir(tmp_path) == ["x.json"]


def test_concurrent_writers_never_corrupt_the_file(tmp_path):
    p = str(tmp_path / "x.json")
    errors = []

    def writer(n):
        try:
            for i in range(30):
                jsonfile.write_atomic(p, {"writer": n, "i": i, "pad": "x" * 2000})
        except Exception as exc:                          # noqa: BLE001
            errors.append(exc)
    ts = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors and jsonfile.read(p)["i"] == 29    # 一定是某一個完整的版本


# ── errors ──────────────────────────────────────────

@pytest.mark.parametrize("cls,base,status", [
    (InvalidInput, ValueError, 400), (NotFound, KeyError, 404),
    (Conflict, RuntimeError, 409), (ExternalError, RuntimeError, 502)])
def test_error_classes_keep_the_builtin_base_and_carry_a_status(cls, base, status):
    exc = cls("why")
    assert isinstance(exc, base) and isinstance(exc, AcquaError) and exc.http_status == status
    assert str(exc) == "why"                             # NotFound 不帶 KeyError 的引號


def test_best_effort_swallows_but_always_logs(caplog):
    with caplog.at_level(logging.WARNING, logger="acqua"):
        with best_effort("關東西"):
            raise OSError("disk gone")
    assert "關東西" in caplog.text and "OSError" in caplog.text and "disk gone" in caplog.text
    with pytest.raises(KeyboardInterrupt):               # 只吞 Exception
        with best_effort("x"):
            raise KeyboardInterrupt


def test_library_warnings_reach_the_web_log():
    state = SharedState()
    attach_logging(state)
    attach_logging(state)                                # 重複呼叫不會重複轉
    logging.getLogger("acqua.something").warning("plan file broken")
    logging.getLogger("acqua.something").info("not shown")
    assert logs(state) == [("warn", "plan file broken")]


# ── env / config ────────────────────────────────────

def test_dotenv_parsing_and_precedence(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        '# comment\nACQUA_WEB_PORT=5055\nACQUA_DB_WINDOWS_AUTH=no\n'
        'ACQUA_DB_NAME="Name With Spaces"\nACQUA_DB_SERVER=\nnot a line\n', encoding="utf-8")
    monkeypatch.delenv("ACQUA_DB_NAME", raising=False)
    monkeypatch.setenv("ACQUA_WEB_PORT", "6066")         # 環境變數 > .env
    cfg = {"database": {"server": "keep-me"}}
    applied = env.apply_to(cfg, str(tmp_path / ".env"))
    assert cfg["web"]["port"] == 6066                    # 轉成 int
    assert cfg["database"]["use_windows_auth"] is False  # 轉成 bool
    assert cfg["database"]["name"] == "Name With Spaces"
    assert cfg["database"]["server"] == "keep-me"        # 空值不蓋
    assert any("environment" in a for a in applied)


def test_password_never_appears_in_the_override_log(tmp_path, monkeypatch):
    monkeypatch.setenv("ACQUA_DB_PASSWORD", "hunter2")
    applied = env.apply_to({}, str(tmp_path / "none.env"))
    assert any("ACQUA_DB_PASSWORD=***" in a for a in applied) and "hunter2" not in str(applied)


def test_load_config_falls_back_and_fails_loudly(tmp_path):
    (tmp_path / "config.example.json").write_text('{"backend": "mock"}', encoding="utf-8")
    cfg = env.load_config(str(tmp_path))
    assert cfg["backend"] == "mock" and cfg["_loaded_from"] == "config.example.json"
    os.remove(tmp_path / "config.example.json")
    with pytest.raises(SystemExit):
        env.load_config(str(tmp_path))


def test_real_example_config_has_every_section_the_code_reads():
    with open(os.path.join(os.path.dirname(__file__), "..", "config.example.json"),
              encoding="utf-8") as f:
        cfg = json.load(f)
    for key in ("run", "setup_controller", "report", "blocking_windows", "manual_items", "web"):
        assert key in cfg, key


# ── prefs ───────────────────────────────────────────

def test_prefs_remember_recall_and_report_dir(tmp_path):
    p = Prefs(str(tmp_path))
    assert p.recall("S", "DB") == {} and p.report_dir() == ""
    p.remember("S", "DB", group="G", project="P")
    p.remember("S", "DB", mo="M", project="")           # 空值不蓋掉
    got = p.recall("S", "DB")
    assert (got["group"], got["project"], got["mo"]) == ("G", "P", "M") and "used" in got
    p.set_report_dir("D:/r")
    assert Prefs(str(tmp_path)).report_dir() == "D:/r"


def test_prefs_survive_a_corrupt_file(tmp_path):
    (tmp_path / "prefs.json").write_text("[1, 2", encoding="utf-8")
    assert Prefs(str(tmp_path)).recall("S", "DB") == {}


# ── 執行紀錄 ────────────────────────────────────────

def _start(rl, n=3):
    rl.start(mode="selected", database="DB", project_group="G", project="P",
             measurement_object="M", planned=[{"row_id": i, "title": "t%d" % i} for i in range(n)],
             comment="batch")


def test_runlog_lifecycle_and_unfinished_detection(tmp_path):
    rl = RunLog(str(tmp_path))
    assert rl.unfinished() is None
    _start(rl)
    rl.record({"row_id": 0, "title": "t0", "passed": True})
    rl.record({"row_id": 1, "title": "t1", "passed": False})
    u = rl.unfinished()                                   # 還在 running = 沒跑完
    assert (u["done_count"], u["failed_count"], u["remaining_count"]) == (2, 1, 1)
    rl.finish(canceled=True)
    assert rl.unfinished()["state"] == "canceled"
    rl.record({"row_id": 2, "title": "t2", "passed": True})
    assert rl.unfinished() is None                        # 全部都有了
    rl.clear()
    rl.clear()                                            # 重複清不出錯
    assert rl.load() is None


def test_runlog_finished_is_never_unfinished_and_record_without_start_is_ignored(tmp_path):
    rl = RunLog(str(tmp_path))
    rl.record({"row_id": 0, "title": "t0", "passed": True})   # 沒有 start:不建檔
    assert rl.load() is None
    _start(rl)
    rl.finish()
    assert rl.unfinished() is None


def test_runlog_corrupt_file_reads_as_none(tmp_path):
    rl = RunLog(str(tmp_path))
    with open(rl.path, "w", encoding="utf-8") as f:
        f.write("{")
    assert rl.load() is None and rl.unfinished() is None


# ── 上下文 ──────────────────────────────────────────

@pytest.mark.parametrize("args,key", [
    (("S", "DB", 6), "S|DB|6"), ((None, None, None), "||"), (("S", "DB", None), "S|DB|")])
def test_context_key_round_trip(args, key):
    assert context_key(*args) == key
    assert parse_ctx(key) == tuple(a or None for a in args)


@pytest.mark.parametrize("bad", [None, "", "a|b", "a|b|c|d", "S|DB|x"])
def test_parse_ctx_rejects_junk(bad):
    assert project_id_of(bad) is None


# ── 工作執行緒:啟動 → 命令 → 收工 ─────────────────────

def test_worker_lifecycle_and_unknown_command():
    state = SharedState()
    hooked = []
    w = make_worker(mock_config(), state, before_item=lambda smd, idle=None: hooked.append(smd))
    w.start()
    assert w.ready.wait(10) and w.init_error is None
    assert w.backend.before_item is not None              # 鉤子在 ready 之前就掛好了
    cmd = w.submit("no_such_command")
    with pytest.raises(ValueError, match="unknown command"):
        cmd.wait(timeout=5)
    assert w.submit("refresh_groups").wait(timeout=5)
    w.stop()
    w.join(timeout=5)
    assert not w.is_alive()
    assert ("info", "[mock] closed") in logs(state)


def test_make_worker_refuses_an_unknown_backend():
    with pytest.raises(ValueError, match="backend"):
        make_worker({"backend": "telepathy"}, SharedState())


def test_backend_init_failure_is_reported_not_hung():
    from acqua import worker as worker_mod

    class Broken:
        def __init__(self, state, config):
            raise RuntimeError("no ACQUA here")
    state = SharedState()
    w = worker_mod.AcquaWorker(Broken, state, {})
    w.start()
    assert w.ready.wait(5) and "no ACQUA here" in str(w.init_error)
    w.join(timeout=5)
    assert any("Backend initialisation failed" in t for _, t in logs(state))


def test_command_wait_times_out():
    state = SharedState()
    w = make_worker(mock_config(), state)
    w.start()
    assert w.ready.wait(10)
    w.backend.list_databases = lambda **kw: time.sleep(1.0)
    with pytest.raises(TimeoutError):
        w.submit("list_databases", server="x").wait(timeout=0.1)
    w.stop()
    w.join(timeout=5)
