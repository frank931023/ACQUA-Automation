"""可靠度:同一個服務連續跑很多批 —— 執行緒不能越來越多、事件與記憶體要有上限、
每一批的結果都完整、旗標都收乾淨。

預設跑輕量版(幾秒)。長時間版(soak):

    set ACQUA_SOAK=200 && .venv\\Scripts\\python.exe -m pytest tests/test_reliability.py -q

模擬後端,不代表 ACQUA 實機的長時間穩定度(那要對真機過夜跑)。
"""
import gc
import os
import threading
import tracemalloc

from conftest import call, open_project, wait_idle

BATCHES = int(os.environ.get("ACQUA_SOAK") or 15)


def test_many_batches_do_not_leak_threads_memory_or_events(appmod, client):
    s, auto = open_project(client)
    ids = [x["row_id"] for x in auto[:5]]
    call(client, "POST", "/acqua/api/settings/setups", {"name": "Soak_A"})

    def one_batch(i):
        code, b = call(client, "POST", "/acqua/api/run", {
            "row_ids": ids, "ctx": s["ctx"], "comment": "soak-%d" % i,
            "switches": [{"row_id": ids[2], "setup_id": "Soak_A"}]})
        assert code == 200 and b["ok"], b
        wait_idle(appmod)
        snap = appmod.state.snapshot()
        assert [r["row_id"] for r in snap["results"]] == ids          # 每一批都完整
        assert not snap["running"] and not snap["paused"] and not snap["cancel_requested"]
        assert appmod.state.runlog.load()["state"] == "finished"

    appmod.mcc_settings.set_mcc("", 5001)               # 模擬機構:每個切換點 3 秒太久
    appmod.bridge.seconds = 0.0
    one_batch(-1)                                        # 暖機(第一次 import、快取)
    gc.collect()
    threads0 = threading.active_count()
    tracemalloc.start()
    mem0 = tracemalloc.get_traced_memory()[0]
    for i in range(BATCHES):
        one_batch(i)
    gc.collect()
    mem1 = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    # 機構模擬每次換擺位起一條短命的執行緒;跑完要收掉
    assert threading.active_count() <= threads0 + 1
    assert len(appmod.state.events_since(0)) <= 2000                  # 事件佇列有上限
    # 每批的記憶體成長要很小(結果每批會清掉);給 50 KB / 批的餘裕
    assert mem1 - mem0 < 50_000 * BATCHES, (mem0, mem1)


def test_repeated_plan_saves_from_two_threads_keep_the_file_valid(appmod, client):
    s, auto = open_project(client)
    items = [{"row_id": x["row_id"], "title": x["title"], "path": x["path"]} for x in auto[:3]]
    pid = call(client, "POST", "/acqua/api/plans", {"title": "race", "items": items})[1]["plan"]["id"]
    errors = []

    def hammer(kind):
        c = appmod.app.test_client()
        try:
            for i in range(25):
                if kind == "switch":
                    r = c.post("/acqua/api/plans/%s/switches" % pid,
                               json={"switches": [{"index": i % 3, "setup_id": "R_%d" % i}]})
                else:
                    r = c.post("/acqua/api/plans/%s/hardware" % pid,
                               json={"hardware": {"F": "H%d" % i}})
                assert r.status_code == 200
        except Exception as exc:                          # noqa: BLE001
            errors.append(exc)
    ts = [threading.Thread(target=hammer, args=(k,)) for k in ("switch", "hw", "switch", "hw")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    d = call(client, "GET", "/acqua/api/plans/" + pid)[1]["plan"]
    # 兩種修改都留下來了(讀-改-寫有鎖:不會一個蓋掉另一個)
    assert d["hardware"]["F"].startswith("H") and any(it.get("setup") for it in d["items"])
