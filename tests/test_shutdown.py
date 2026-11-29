"""Closing the window saves everything, hides the window and ends the process. It must not run the event loop in between: that ran Qt code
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

    def test_it_saves_then_hides_then_ends_the_process(self):
        steps = [ast.unparse(s) for s in close_event().body]
        order = [next(i for i, text in enumerate(steps) if marker in text) for marker in ("_settings_save()", "self.hide()", "os._exit(0)")]
        self.assertEqual(order, sorted(order))  # (everything is written before the window goes)
        self.assertEqual(len(steps) - 1, order[-1], "nothing may follow os._exit(0)")


if __name__ == "__main__":
    unittest.main()
