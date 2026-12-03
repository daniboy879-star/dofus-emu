"""Durable learning must survive overlapping client loops and failed saves."""
from contextlib import contextmanager
import multiprocessing
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from agent import persistent_memory
from agent.persistent_memory import PersistentMemory


CONTEXT = (1, 2, 3, 4)
TOOL = "nav.goto"
ARGS = {"map_id": 99}


def revision(action_id, number=1, verdict="advanced", order=1, **changes):
    row = {"action_id": action_id, "revision": number, "context": list(CONTEXT),
           "tool": TOOL, "args": dict(ARGS), "verdict": verdict, "order": order,
           "status": "confirmed" if verdict is not None else "conflict"}
    row.update(changes)
    return row


def process_writer(path, number, ready):
    store = PersistentMemory(Path(path))
    ready.wait(timeout=10)
    store.observe(CONTEXT, TOOL, ARGS, "advanced")
    store.observe((number + 10, 0, 0, 0), TOOL, ARGS, "advanced")
    if store.save() is None:
        raise RuntimeError("memory save failed")


class PersistentMemoryConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="memory-concurrency-")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "memory.json"

    def store(self):
        return PersistentMemory(self.path)

    def wins(self, store=None, context=CONTEXT):
        result = (store or self.store()).best_solution(context)
        return result["wins"] if result else 0

    def test_stale_writers_preserve_distinct_learning(self):
        a, b = self.store(), self.store()
        other = (5, 6, 7, 8)
        a.observe(CONTEXT, TOOL, ARGS, "advanced")
        b.observe(other, TOOL, ARGS, "advanced")
        self.assertIsNotNone(a.save())
        self.assertIsNotNone(b.save())
        self.assertEqual(self.wins(), 1)
        self.assertEqual(self.wins(context=other), 1)
        self.assertEqual(self.wins(b), 1)

    def test_same_call_accumulates_once_and_clean_save_refreshes(self):
        a, b = self.store(), self.store()
        for store in (a, b):
            store.observe(CONTEXT, TOOL, ARGS, "advanced")
            self.assertIsNotNone(store.save())
        for store in (a, b, a, b):
            self.assertIsNotNone(store.save())
            self.assertEqual(self.wins(store), 2)
        self.assertEqual(self.wins(), 2)

    def test_success_clears_failures_and_later_failure_is_counted(self):
        a, b = self.store(), self.store()
        a.observe(CONTEXT, TOOL, ARGS, "failed")
        a.observe(CONTEXT, TOOL, ARGS, "noop")
        b.observe(CONTEXT, TOOL, ARGS, "advanced")
        a.save()
        b.save()
        self.assertEqual(self.store().failure_count(CONTEXT, TOOL, ARGS), 0)
        a.observe(CONTEXT, TOOL, ARGS, "blocked")
        a.save()
        self.assertEqual(self.store().failure_count(CONTEXT, TOOL, ARGS), 1)
        self.assertEqual(self.wins(), 1)

    def test_newer_evidence_revision_wins_over_stale_writer(self):
        a, b = self.store(), self.store()
        self.assertTrue(a.replace_outcome(revision("step", 2)))
        self.assertTrue(b.replace_outcome(revision("step", 1, "failed")))
        a.save()
        b.save()
        b.save()
        self.assertEqual(self.wins(), 1)
        self.assertEqual(b.failure_count(CONTEXT, TOOL, ARGS), 0)
        self.assertFalse(b.replace_outcome(revision("step", 2)))
        self.assertTrue(b.replace_outcome(revision("step", 3, None)))
        b.save()
        self.assertEqual(self.wins(), 0)
        self.assertEqual(self.store().failure_count(CONTEXT, TOOL, ARGS), 0)

    def test_conflicting_evidence_identity_does_not_replace_persisted_data(self):
        a, b = self.store(), self.store()
        a.replace_outcome(revision("step"))
        b.replace_outcome(revision("step", 2, args={"map_id": 100}))
        a.save()
        with self.assertRaises(ValueError):
            b.save()
        self.assertEqual(self.wins(), 1)
        self.assertTrue(b._dirty)

    def test_evidence_rollover_does_not_journal_observation_twice(self):
        a, b = self.store(), self.store()
        b.observe((9, 9, 9, 9), TOOL, ARGS, "advanced")
        b.save()
        for i in range(70):
            a.replace_outcome(revision("step-%d" % i, order=i))
        self.assertEqual(self.wins(a), 70)
        a.save()
        a.save()
        self.assertEqual(self.wins(), 70)
        self.assertEqual(self.wins(context=(9, 9, 9, 9)), 1)

    def test_failed_write_can_retry_without_losing_other_writer_or_double_counting(self):
        for failure in ("fsync", "replace"):
            with self.subTest(failure=failure):
                self.path = Path(self.directory.name) / (failure + ".json")
                a, b = self.store(), self.store()
                a.observe(CONTEXT, TOOL, ARGS, "advanced")
                b.observe(CONTEXT, TOOL, ARGS, "advanced")
                b.save()
                with mock.patch.object(persistent_memory.os, failure,
                                       side_effect=OSError("disk unavailable")):
                    self.assertIsNone(a.save())
                self.assertTrue(a._dirty)
                self.assertEqual(self.wins(), 1)
                self.assertFalse(list(self.path.parent.glob(self.path.name + ".*.tmp")))
                b.observe(CONTEXT, TOOL, ARGS, "advanced")
                b.save()
                self.assertIsNotNone(a.save())
                a.save()
                self.assertEqual(self.wins(), 3)

    def test_error_after_commit_does_not_replay_committed_operations(self):
        a = self.store()
        a.observe(CONTEXT, TOOL, ARGS, "advanced")
        real_lock = persistent_memory._file_lock

        @contextmanager
        def failed_unlock(path):
            with real_lock(path):
                yield
            raise OSError("unlock failed after commit")

        with mock.patch.object(persistent_memory, "_file_lock", failed_unlock):
            self.assertIsNone(a.save())
        self.assertEqual(self.wins(), 1)
        self.assertIsNotNone(a.save())
        self.assertEqual(self.wins(), 1)

    def test_absent_corrupt_and_legacy_files_remain_usable(self):
        for initial in (None, "{broken", "[]", '{"version":1,"solutions":{},"dead":{}}'):
            with self.subTest(initial=initial):
                if self.path.exists():
                    self.path.unlink()
                if initial is not None:
                    self.path.write_text(initial, encoding="utf-8")
                a = self.store()
                a.observe(CONTEXT, TOOL, ARGS, "advanced")
                a.save()
                a.save()
                self.assertEqual(self.wins(), 1)

    def test_lost_file_can_be_restored_from_writers_known_state(self):
        a = self.store()
        a.observe(CONTEXT, TOOL, ARGS, "advanced")
        a.save()
        self.path.write_text("{broken", encoding="utf-8")
        a.observe(CONTEXT, TOOL, ARGS, "advanced")
        a.save()
        self.assertEqual(self.wins(), 2)

    def test_export_keeps_pending_updates_for_primary_file(self):
        a = self.store()
        a.observe(CONTEXT, TOOL, ARGS, "advanced")
        a.save()
        b = self.store()
        a.observe(CONTEXT, TOOL, ARGS, "advanced")
        export = self.path.with_name("export.json")
        self.assertEqual(a.save(export), export)
        self.assertEqual(self.wins(PersistentMemory(export)), 2)
        b.observe(CONTEXT, TOOL, ARGS, "advanced")
        b.save()
        a.save()
        self.assertEqual(self.wins(), 3)

    def test_pending_arguments_are_independent_of_callers_mutations(self):
        a, b = self.store(), self.store()
        args = {"target": {"map_id": 7}}
        a.observe(CONTEXT, TOOL, args, "advanced")
        args["target"]["map_id"] = 8
        b.save()
        a.save()
        self.assertEqual(self.store().best_solution(CONTEXT)["args"], {"target": {"map_id": 7}})

    def test_same_object_observation_during_save_remains_pending(self):
        a = self.store()
        a.observe(CONTEXT, TOOL, ARGS, "advanced")
        saving, release = threading.Event(), threading.Event()
        real_write = PersistentMemory._write_atomic

        def paused_write(store, path):
            saving.set()
            if not release.wait(timeout=5):
                raise RuntimeError("test save timed out")
            real_write(store, path)

        with mock.patch.object(PersistentMemory, "_write_atomic", paused_write):
            save_thread = threading.Thread(target=a.save)
            save_thread.start()
            self.assertTrue(saving.wait(timeout=5))
            observe_thread = threading.Thread(target=a.observe,
                                              args=(CONTEXT, TOOL, ARGS, "advanced"))
            observe_thread.start()
            release.set()
            save_thread.join(timeout=5)
            observe_thread.join(timeout=5)
            self.assertFalse(save_thread.is_alive())
            self.assertFalse(observe_thread.is_alive())
        a.save()
        self.assertEqual(self.wins(), 2)

    def test_parallel_processes_preserve_each_increment_and_distinct_context(self):
        context = multiprocessing.get_context("spawn")
        ready = context.Barrier(4)
        children = [context.Process(target=process_writer, args=(str(self.path), i, ready))
                    for i in range(4)]
        try:
            for child in children:
                child.start()
            for child in children:
                child.join(timeout=15)
                self.assertEqual(child.exitcode, 0)
        finally:
            for child in children:
                if child.is_alive():
                    child.terminate()
                child.join(timeout=5)
        self.assertEqual(self.wins(), 4)
        for i in range(4):
            self.assertEqual(self.wins(context=(i + 10, 0, 0, 0)), 1)


if __name__ == "__main__":
    unittest.main()
