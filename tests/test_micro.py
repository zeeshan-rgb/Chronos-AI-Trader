import asyncio
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from tests.support import config, reset
import run
from chronos_trader.core import health
from chronos_trader.micro import live, microfeatures, recorder
from chronos_trader.micro.recorder import MICRO_DIR, BookState, Missed, Recorder

SNAP = {"lastUpdateId": 100, "bids": [["10.0", "1"], ["9.9", "2"]], "asks": [["10.1", "1"], ["10.2", "3"]]}


def diff(first, last, bids=(), asks=()):
    return {"U": first, "u": last, "b": list(bids), "a": list(asks), "E": time.time() * 1000}


class Clean(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(MICRO_DIR, ignore_errors=True)
        self.addCleanup(shutil.rmtree, MICRO_DIR, True)
        p = mock.patch.object(recorder.ShardWriter, "tidy_later")   # no work in the background
        p.start()
        self.addCleanup(p.stop)


class Book(unittest.TestCase):
    def test_updates_join_the_snapshot_without_a_hole_or_a_repeat(self):
        b = BookState()
        self.assertEqual(b.on_diff(diff(95, 99, [["10.0", "7"]])), [])          # older than the snapshot
        b.on_diff(diff(100, 102, [["10.0", "5"]]))
        b.start(SNAP)
        self.assertEqual(b.bids[10.0], 5)
        self.assertEqual(b.on_diff(diff(102, 102, [["10.0", "9"]])), [])        # already applied
        self.assertEqual(b.on_diff(diff(103, 104, asks=[["10.1", "0"]])), [("A", 10.1, 1.0, 0.0)])

    def test_a_missed_update_is_noticed(self):
        b = BookState()
        b.start(SNAP)
        with self.assertRaises(Missed):
            b.on_diff(diff(102, 103))
        late = BookState()
        late.on_diff(diff(105, 106))
        with self.assertRaises(Missed):
            late.start(SNAP)


class Recording(Clean):
    def records(self, sym="BTCUSDT"):
        return list(microfeatures.iter_records(sym))

    def test_a_hole_restarts_the_book(self):
        r = Recorder(["btcusdt"])
        r._rest_json = lambda url: SNAP if r.stats["BTCUSDT"]["snapshots"] == 0 \
            else SNAP | {"lastUpdateId": 200}

        async def go():
            r.restart_book("BTCUSDT", time.time())
            r.on_spot("btcusdt@depth@100ms", diff(100, 101, [["10.0", "4"]]), time.time())
            await r.syncing["BTCUSDT"]
            r.on_spot("btcusdt@depth@100ms", diff(150, 151, [["10.0", "8"]]), time.time())
            self.assertFalse(r.books["BTCUSDT"].synced)
            await r.syncing["BTCUSDT"]
            self.assertTrue(r.books["BTCUSDT"].synced)
        asyncio.run(go())
        r.stop()
        kinds = [x["type"] for x in self.records()]
        self.assertEqual(kinds, ["gap", "snap", "gap", "snap"])
        self.assertEqual(self.records()[1]["bids"][0], [10.0, 4.0])
        self.assertEqual(r.stats["BTCUSDT"]["restarts"], 1)

    def test_a_level_that_traded_was_filled_and_not_cancelled(self):
        r = Recorder(["BTCUSDT"])
        now = time.time()
        r.on_spot("btcusdt@aggTrade", {"p": "10.1", "q": "1", "m": False}, now)
        ev = r.classify_changes("BTCUSDT", [("A", 10.1, 1.0, 0.0), ("A", 10.2, 3.0, 0.0)], now)
        self.assertEqual([e["e"] for e in ev], ["EXEC", "CANCEL"])
        self.assertEqual(r.classify_changes("BTCUSDT", [("A", 10.1, 1.0, 0.0)], now + 2)[0]["e"], "CANCEL")
        r.stop()

    def test_futures_messages(self):
        r = Recorder(["BTCUSDT"])
        r.on_futures("btcusdt@markPrice@1s", {"p": "10", "r": "0.0001"}, time.time())
        r.on_futures("btcusdt@forceOrder", {"o": {"S": "SELL", "ap": "9.5", "q": "2"}}, time.time())
        r.on_futures("other@markPrice@1s", {}, time.time())
        r.stop()
        self.assertEqual([x["type"] for x in self.records()], ["mk", "liq"])

    def test_finished_hours_are_compressed_and_read_in_order(self):
        w = recorder.ShardWriter("BTCUSDT")
        for t in (0, 3600, 7200):
            w.write({"t": t, "type": "gap"})
        w.close()
        w.tidy("19700101_02.jsonl")
        self.assertEqual(sorted(p.name for p in w.dir.iterdir()),
                         ["19700101_00.jsonl.gz", "19700101_01.jsonl.gz", "19700101_02.jsonl"])
        self.assertEqual([x["t"] for x in self.records()], [0, 3600, 7200])

    def test_a_line_cut_off_by_a_crash_costs_only_itself(self):
        d = MICRO_DIR / "BTCUSDT"
        d.mkdir(parents=True)
        (d / "19700101_00.jsonl").write_text('{"t":1,"type":"gap"}\n{"t":2,"ty', encoding="utf-8")
        w = recorder.ShardWriter("BTCUSDT")
        w.write({"t": 3, "type": "gap"})
        w.close()
        self.assertEqual([x["t"] for x in self.records()], [1, 3])

    def test_no_features_while_the_book_is_unknown(self):
        e = microfeatures.FeatureEngine()
        e.on_record({"t": 1, "type": "snap", "bids": [[10.0, 1]], "asks": [[10.1, 3]]})
        self.assertEqual(e.features(1)["imb_l1"], -0.5)
        e.on_record({"t": 2, "type": "gap"})
        self.assertIsNone(e.features(2))

    def test_it_stops_when_the_space_is_used_up(self):
        r = Recorder(["BTCUSDT"])
        with mock.patch.object(config, "MICRO_MAX_GB", -1), self.assertRaises(recorder.Full):
            r.save_status(time.time())
        r.stop()
        with mock.patch.object(config, "MICRO_RECORD", True):
            s = recorder.report(time.time() + 9999)
        self.assertEqual(s["state"], "full")
        self.assertIn("limit", s["error"])

    def test_only_one_recorder_at_a_time(self):
        a = recorder.take_lock()
        self.assertIsNone(recorder.take_lock())
        with self.assertRaises(SystemExit):
            recorder.main(["BTCUSDT"])
        a.close()
        b = recorder.take_lock()
        self.assertIsNotNone(b)
        b.close()

    def test_addresses(self):
        seen = []

        async def note(name, url, *a):
            seen.append(url)
        r = Recorder(["BTCUSDT", "ETHUSDT"])
        r._listen = note
        asyncio.run(r.spot_loop())
        asyncio.run(r.futures_loop())
        r.stop()
        self.assertIn(":9443/stream?streams=btcusdt@depth@100ms/btcusdt@aggTrade/ethusdt@depth", seen[0])
        self.assertIn(".com/market/stream?streams=btcusdt@forceOrder/btcusdt@markPrice@1s", seen[1])
        with self.assertRaises(SystemExit):
            recorder.main(["../x"])


class Apart(Clean):
    """Recording must not change what Chronos trades."""

    def test_recording_gives_the_scanner_nothing(self):
        with mock.patch.object(config, "MICRO_RECORD", True), mock.patch.object(live.threading, "Thread") as t:
            live.start_if_enabled()
            t.assert_not_called()
            self.assertIsNone(reset().pipeline._micro("BTCUSDT"))
        self.assertFalse(config.MICRO_LIVE)

    def test_health(self):
        e = reset()

        def check():
            return next((c for c in health.report(e)["checks"] if c["name"] == "Order book recorder"), None)
        self.assertIsNone(check())
        with mock.patch.object(config, "MICRO_RECORD", True):
            self.assertIn("not running", check()["text"])
            r = Recorder(["BTCUSDT"])
            r.save_status(time.time())
            self.assertIn("no data", check()["text"])
            r.stats["BTCUSDT"]["last"] = time.time()
            r.save_status(time.time())
            self.assertEqual(check()["state"], "ok")
            r.save_status(time.time() - 600)
            self.assertIn("no sign of life", check()["text"])
            r.stop()

    def test_the_watcher_starts_it_again_but_not_after_a_normal_end(self):
        codes, stop, running = [1, 0], threading.Event(), []
        real = subprocess.Popen
        with mock.patch.object(run.subprocess, "Popen", side_effect=lambda *a, **k: real(
                [sys.executable, "-c", f"raise SystemExit({codes.pop(0)})"])), \
                mock.patch.object(stop, "wait") as pause:
            run.keep_recording(stop, running)
        self.assertEqual(codes, [])
        pause.assert_called_once_with(60)

    def test_the_watcher_ends_it_with_chronos(self):
        child = mock.Mock()
        child.wait.side_effect = subprocess.TimeoutExpired("x", 5)

        def keep(stop, running):
            running.append(child)
        for on in (False, True):
            with mock.patch.object(config, "MICRO_RECORD", on), mock.patch.object(run, "keep_recording", keep), \
                    mock.patch.object(run, "watch_chronos", lambda a: time.sleep(0.2) or 7):
                self.assertEqual(run.watch([]), 7)
            self.assertEqual(child.terminate.called, on)


if __name__ == "__main__":
    unittest.main()
