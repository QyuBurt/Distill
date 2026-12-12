"""Closing the window saves everything and ends the process at once (TerminateProcess). It must not run the event loop in between: that ran Qt code
on windows already being torn down, and every Windows "access violation" in the crash log happened inside that one call."""
import ast
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "distill" / "ui" / "main_window.py"


def close_event() -> ast.FunctionDef:
    for node in ast.walk(ast.parse(SOURCE.read_text(encoding="utf-8"))):
        if isinstance(node, ast.FunctionDef) and node.name == "closeEvent":
            return node
    raise AssertionError("closeEvent not found")


class ShutdownTests(unittest.TestCase):
    def test_closing_does_not_run_the_event_loop_on_the_way_out(self):
        called = [n.func.attr for n in ast.walk(close_event()) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        self.assertNotIn("processEvents", called)
        self.assertNotIn("exec", called)

    def test_it_saves_then_ends_the_process_without_hiding_or_os_exit(self):
        steps = [ast.unparse(s) for s in close_event().body]
        order = [next(i for i, text in enumerate(steps) if marker in text) for marker in ("_settings_save()", "_hard_exit(0)")]
        self.assertEqual(order, sorted(order))  # (everything is written before the process ends)
        self.assertEqual(len(steps) - 1, order[-1], "nothing may follow _hard_exit(0)")
        called = [n.func.attr for n in ast.walk(close_event()) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        self.assertNotIn("hide", called)  # hiding runs every app-wide event filter: an access violation in one is in the crash log
        self.assertNotIn("_exit", called)  # os._exit still runs the DLLs' shutdown code; _hard_exit is TerminateProcess


if __name__ == "__main__":
    unittest.main()
