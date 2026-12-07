"""acqua/crane.py 的單元測試 —— 不連 MCC、不開 port,純邏輯。

    python -m pytest tests/test_crane.py -q

整合測試(真的開一台 fake MCC)在 tools/test_mcc_jobs.py。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from acqua.crane import (AXES, CHANNELS, HOME, Axis, HttpCrane,  # noqa: E402
                         axes_manifest, targets_by_device)

MCC_KEYS = {"SXMA", "SYMA", "SZMA", "RM", "ESP", "TO"}
PI_IDS = {"pi-0%d" % i for i in range(1, 8)}
WIRED = [a for a in AXES.values() if a.wired]
UNWIRED = [a for a in AXES.values() if not a.wired]

#: 韌體的硬限制(commandFromSinh.md),單位是韌體數值
FW_LIMITS = {"ESP": (82, 182), "TO": (725, 775), "RM": (-180, 180)}


# ── 軸表本身 ────────────────────────────────────────

def test_channel_keys_are_what_mcc_accepts():
    assert {c.key for c in CHANNELS.values()} == MCC_KEYS


@pytest.mark.parametrize("ax", AXES.values(), ids=lambda a: a.id)
def test_axis_table_is_consistent(ax):
    assert ax.lo < ax.hi
    assert (ax.pi is None) == (ax.ch is None), "pi 與 ch 要一起設或一起不設"
    if ax.wired:
        assert ax.pi in PI_IDS
        assert ax.ch in CHANNELS
        assert ax.move_key in MCC_KEYS
    else:
        assert ax.move_key is None


def test_home_covers_every_axis_and_is_in_travel():
    assert set(HOME) == set(AXES)
    for k, v in HOME.items():
        assert AXES[k].lo <= v <= AXES[k].hi, k


def test_no_two_axes_share_a_firmware_channel():
    seen = {}
    for a in WIRED:
        key = (a.pi, a.move_key)
        assert key not in seen, "%s 和 %s 都是 %s %s" % (a.id, seen[key], *key)
        seen[key] = a.id


@pytest.mark.parametrize("ax", WIRED, ids=lambda a: a.id)
def test_travel_fits_firmware_limits(ax):
    """整段場景行程換算後要落在韌體限制內,不然 MCC 會整個作業拒絕。"""
    lim = FW_LIMITS.get(ax.move_key)
    if lim is None:
        assert ax.to_device(ax.lo) == 0          # 滑台:lo = 歸位開關 = 0
        assert ax.to_device(ax.hi) > 0
        return
    lo, hi = ax.to_device(ax.lo), ax.to_device(ax.hi)
    assert lim[0] <= lo and hi <= lim[1], "%s 行程 %s…%s 超出韌體 %s" % (ax.id, lo, hi, lim)


# ── 單位換算 ────────────────────────────────────────

@pytest.mark.parametrize("kind_axis, scene, device", [
    (Axis("r", "pi-02", "SX", -1.10, 1.10, "rail"), -1.10, 0),
    (Axis("r", "pi-02", "SX", -1.10, 1.10, "rail"), 0.0, 1100),
    (Axis("r", "pi-02", "SX", -1.10, 1.10, "rail"), 1.10, 2200),
    (Axis("d", "pi-05", "R", -180, 180, "deg", unit="deg"), 45.0, 45),
    (Axis("d", "pi-05", "R", -180, 180, "deg", unit="deg"), -179.6, -180),
    (Axis("e", "pi-01", "E", 0.82, 1.82, "cm"), 1.30, 130),
    (Axis("t", "pi-06", "T", 0.725, 0.775, "mm"), 0.75, 750),
])
def test_to_device(kind_axis, scene, device):
    assert kind_axis.to_device(scene) == device
    assert isinstance(kind_axis.to_device(scene), int)


@pytest.mark.parametrize("ax", AXES.values(), ids=lambda a: a.id)
def test_round_trip(ax):
    mid = (ax.lo + ax.hi) / 2
    step = 1.0 if ax._kind == "deg" else (0.01 if ax._kind == "cm" else 0.001)
    assert abs(ax.to_scene(ax.to_device(mid)) - mid) <= step / 2 + 1e-9


def test_clamp():
    ax = AXES["hats.x"]
    assert ax.clamp(99) == ax.hi
    assert ax.clamp(-99) == ax.lo
    assert ax.clamp(0.1) == 0.1


def test_cmd_move():
    assert Axis("t", "pi-06", "T", 0.725, 0.775, "t").cmd_move(0.75) == "TO,750"
    assert Axis("x", "pi-05", "SX", -0.55, 0.55, "x").cmd_move(0.0) == "SXMA,550"
    assert Axis("u", None, None, 0, 1, "u").cmd_move(0.5) == "(not wired)"


def test_unwired_axis_still_converts():
    """沒接線的軸在模擬 / 3D 頁照樣要能算,不能炸 KeyError。"""
    lin = Axis("u", None, None, -1.0, 1.0, "u")
    rot = Axis("v", None, None, -15, 35, "v", unit="deg")
    assert lin.to_device(0.0) == 1000
    assert rot.to_device(10.4) == 10


# ── targets_by_device ───────────────────────────────

def test_targets_grouped_by_pi_and_skip_unwired():
    a, b = WIRED[0], next(x for x in WIRED if x.pi != WIRED[0].pi)
    u = UNWIRED[0]
    tg = targets_by_device([(a.id, a.lo), (b.id, b.hi), (u.id, u.hi)])
    assert set(tg) == {a.pi, b.pi}
    assert tg[a.pi][a.move_key] == a.to_device(a.lo)
    assert tg[b.pi][b.move_key] == b.to_device(b.hi)


def test_targets_only_unwired_is_empty():
    assert targets_by_device([(u.id, u.lo) for u in UNWIRED]) == {}


def test_manifest_has_key_field():
    by_id = {m["id"]: m for m in axes_manifest()}
    assert set(by_id) == set(AXES)
    for a in AXES.values():
        assert by_id[a.id]["key"] == a.move_key


# ── HttpCrane(把 _call 換成假的,不真的發 HTTP)─────

class StubCrane(HttpCrane):
    def __init__(self, replies):
        super().__init__("http://stub")
        self.poll_seconds = 0
        self.calls = []
        self.replies = list(replies)

    def _call(self, method, path, payload=None, timeout=10):
        self.calls.append((method, path, payload))
        return self.replies.pop(0)


def _job(state, positions=None, error=None):
    return 200, {"job": {"state": state, "positions": positions, "error": error}}


def test_http_submit_then_done_uses_reported_positions():
    ax = AXES["hats.x"]
    reported = {ax.pi: {ax.move_key: ax.to_device(0.2)}}
    c = StubCrane([(200, {"job_id": "j1"}), _job("running"), _job("done", reported)])
    c.submit([(ax.id, 0.25)], label="near")

    method, path, body = c.calls[0]
    assert (method, path) == ("POST", "/api/motion/jobs")
    assert body == {"label": "near", "targets": {ax.pi: {"SXMA": ax.to_device(0.25)}}}

    assert c.busy()                    # running
    assert not c.busy()                # done
    s = c.snapshot()["axes"][ax.id]
    assert s["value"] == pytest.approx(0.2) and s["estimated"] is False


def test_http_done_without_positions_trusts_target_as_estimated():
    ax = AXES["micRig1.h"]
    c = StubCrane([(200, {"job_id": "j1"}), _job("done")])
    c.submit([(ax.id, 1.0)])
    assert not c.busy()
    s = c.snapshot()["axes"][ax.id]
    assert s["value"] == pytest.approx(1.0) and s["estimated"] is True


def test_http_only_unwired_never_calls_mcc():
    u = UNWIRED[0]
    c = StubCrane([])
    job = c.submit([(u.id, u.hi)])
    assert c.calls == []
    assert job["state"] == "done"
    assert c.snapshot()["axes"][u.id]["value"] == pytest.approx(u.hi)


def test_http_refused_raises_and_keeps_no_job():
    c = StubCrane([(409, {"error": "pi-05 is busy"})])
    with pytest.raises(RuntimeError, match="pi-05 is busy"):
        c.submit([("hats.x", 0.0)])
    assert c.snapshot()["job"] is None and not c.busy()


def test_http_job_error_is_reported_and_positions_unchanged():
    ax = AXES["hats.mrp"]
    c = StubCrane([(200, {"job_id": "j1"}), _job("error", error="SZMA: Exceeded Max travel")])
    c.submit([(ax.id, ax.hi)])
    assert not c.busy()
    job = c.snapshot()["job"]
    assert job["state"] == "error" and "Exceeded" in job["error"]
    assert c.snapshot()["axes"][ax.id]["value"] == pytest.approx(HOME[ax.id])


def test_http_job_vanished_404_is_error():
    c = StubCrane([(200, {"job_id": "j1"}), (404, {})])
    c.submit([("hats.x", 0.0)])
    assert not c.busy()
    assert c.snapshot()["job"]["state"] == "error"


def test_http_poll_failure_is_not_a_failure():
    class Flaky(StubCrane):
        def _call(self, method, path, payload=None, timeout=10):
            if method == "GET" and not self.replies:
                raise RuntimeError("Cannot reach the controller")
            return super()._call(method, path, payload, timeout)

    c = Flaky([(200, {"job_id": "j1"})])
    c.submit([("hats.x", 0.0)])
    assert c.busy()                                    # 暫時連不上,還在跑
    assert "Cannot reach" in c.snapshot()["job"]["poll_error"]
