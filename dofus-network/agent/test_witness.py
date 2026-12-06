"""Exercise actual execution/audit evidence and profiler ownership in fresh processes."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class WitnessTests(unittest.TestCase):
    def probe(self, code: str, *, fallback: bool = False) -> None:
        prefix = "import sys\n"
        if fallback:
            # Also exercise the real setprofile implementation when this suite
            # runs on 3.12+. The same subprocesses run unmodified on real 3.11.
            prefix += "if hasattr(sys, 'monitoring'): del sys.monitoring\n"
        result = subprocess.run(
            [sys.executable, "-c", prefix + textwrap.dedent(code)],
            cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ), capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_calls_reads_spawns_nesting_and_stop(self):
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                self.probe(r'''
                    from pathlib import Path
                    import subprocess, tempfile, threading
                    from agent import witness
                    with tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        executed = root / "executed.py"
                        threaded = root / "threaded.py"
                        untouched = root / "only_mentioned.py"
                        after = root / "after_stop.py"
                        read = root / "actually_read.txt"
                        written = root / "write_only.txt"
                        child = root / "child.py"
                        outer_only = root / "outer_continues.txt"
                        functions = {}
                        for path, name in ((executed, "ping"), (threaded, "worker"), (after, "later")):
                            path.write_text("def %s(): return 7\n" % name)
                            exec(compile(path.read_text(), str(path), "exec"), functions)
                        read.write_text("read evidence")
                        outer_only.write_text("after nested scope")
                        child.write_text("pass\n")
                        assert witness.install(), witness.error()
                        assert witness.install(), "install must be idempotent"
                        witness.start("outer")
                        witness.start("nested")
                        assert functions["ping"]() == 7
                        mention = str(untouched)  # A path in a string proves nothing.
                        assert read.read_text() == "read evidence"
                        written.write_text("not a read")
                        thread = threading.Thread(target=functions["worker"])
                        thread.start(); thread.join()
                        subprocess.run([sys.executable, str(child)], check=True)
                        witness.stop()
                        assert witness.active(), "the enclosing suite must still be recording"
                        outer_only.read_text()
                        witness.stop()
                        witness.stop()  # stopping twice must be harmless
                        assert not witness.active()
                        functions["later"]()
                        records = witness.files("outer")
                        normal = witness.normalise
                        assert normal(executed) in records["exec"], records
                        assert normal(threaded) in records["exec"], records
                        assert normal(read) in records["read"], records
                        assert normal(outer_only) in records["read"], records
                        assert normal(written) not in records["read"], records
                        assert normal(untouched) not in witness.seen(), records
                        assert normal(after) not in records["exec"], records
                        assert any(str(child).replace("\\", "/") in line for line in records["spawn"]), records
                        assert witness.recorded() == ["outer"], witness.recorded()
                        assert witness.witnesses_of(str(executed))["outer"] == ["exec"]
                        assert sys.getprofile() is None and threading.getprofile() is None
                        witness.start("next")
                        functions["ping"]()
                        witness.stop()
                        assert normal(executed) in witness.files("next")["exec"]
                        assert witness.available(), witness.error()
                ''', fallback=fallback)

    def test_existing_current_thread_profiler_is_preserved(self):
        self.probe('''
            from agent import witness
            def external(frame, event, arg): pass
            sys.setprofile(external)
            try:
                assert not witness.install()
                assert not witness.available()
                assert "external profiler" in witness.error()
                assert sys.getprofile() is external
            finally:
                sys.setprofile(None)
        ''', fallback=True)

    @unittest.skipIf(sys.version_info >= (3, 12), "cProfile itself uses sys.monitoring on 3.12+; this ownership case requires real 3.11")
    def test_existing_cprofile_is_preserved(self):
        self.probe('''
            import cProfile
            from agent import witness
            external = cProfile.Profile()
            external.enable()
            try:
                assert not witness.install()
                assert sys.getprofile() is external
            finally:
                external.disable()
        ''', fallback=True)

    def test_existing_new_thread_profiler_is_preserved(self):
        self.probe('''
            import threading
            from agent import witness
            def external(frame, event, arg): pass
            threading.setprofile(external)
            try:
                assert not witness.install()
                assert threading.getprofile() is external
                assert sys.getprofile() is None
            finally:
                threading.setprofile(None)
        ''', fallback=True)

    def test_profiler_installed_after_install_is_preserved(self):
        self.probe('''
            from agent import witness
            def external(frame, event, arg): pass
            assert witness.install()
            sys.setprofile(external)
            try:
                witness.start("must-not-start")
                assert not witness.active() and not witness.available()
                assert sys.getprofile() is external
                assert not witness.recorded()
            finally:
                sys.setprofile(None)
        ''', fallback=True)

    def test_profiler_replacement_while_recording_is_not_removed(self):
        probe = '''
            import threading
            from agent import witness
            def external(frame, event, arg): pass
            assert witness.install()
            witness.start("interrupted")
            if replaced in ("current", "both"):
                sys.setprofile(external)
            if replaced in ("future", "both"):
                threading.setprofile(external)
            try:
                witness.stop()
                assert not witness.active() and not witness.available()
                assert "replaced" in witness.error()
                assert sys.getprofile() is (external if replaced in ("current", "both") else None)
                assert threading.getprofile() is (external if replaced in ("future", "both") else None)
            finally:
                sys.setprofile(None)
                threading.setprofile(None)
        '''
        for replaced in ("current", "future", "both"):
            with self.subTest(replaced=replaced):
                self.probe("replaced = %r\n" % replaced + textwrap.dedent(probe), fallback=True)


if __name__ == "__main__":
    unittest.main()
