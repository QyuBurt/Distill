"""A method that reads `self.x` before the line that first creates it, when that method is the only place `x` is ever created, fails
the moment it runs. (A window builder that uses a widget further down than where it is made is how the Recomps page crashed on opening.)
This reads the source, so it needs no Qt and runs everywhere."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "distill"


def _classes(source: str):
    return [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ClassDef)]


def _methods(cls: ast.ClassDef):
    return [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def stores_in(source: str, path: str = "") -> dict[str, set[tuple[str, str, str]]]:
    """attribute -> the (file, class, method) places that assign `self.<attribute>`."""
    out: dict[str, set[tuple[str, str, str]]] = {}
    for cls in _classes(source):
        for m in _methods(cls):
            for n in ast.walk(m):
                if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name) and n.value.id == "self":
                    out.setdefault(n.attr, set()).add((path, cls.name, m.name))
    return out


def misordered(source: str, path: str = "", known: dict | None = None) -> list[tuple[int, str, str]]:
    """(line, attribute, method) for each `self.<attr>` read before the first assignment to it in a method that holds the only assignment to
    it in the whole app (`known`: stores_in merged over every file; just this source when not given). An attribute that another method, or
    another class (the pages are mixins, set up by the main window), also assigns is not flagged: it may well exist by then."""
    known = known if known is not None else stores_in(source, path)
    problems: list[tuple[int, str, str]] = []
    for cls in _classes(source):
        defined = {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        defined |= {t.id for n in cls.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
        defined |= {n.target.id for n in cls.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)}
        for m in _methods(cls):
            seen: set[str] = set()
            here = {(path, cls.name, m.name)}

            def visit(node: ast.AST) -> None:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                    return  # (their bodies run later, not here)
                if isinstance(node, ast.Assign):  # the right side runs before the targets are set
                    visit(node.value)
                    for t in node.targets:
                        visit(t)
                    return
                if isinstance(node, ast.AugAssign):
                    visit(node.value)
                    visit(node.target)
                    return
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
                    if isinstance(node.ctx, ast.Store):
                        seen.add(node.attr)
                    elif node.attr not in seen and node.attr not in defined and known.get(node.attr) == here:
                        problems.append((node.lineno, node.attr, m.name))
                    return
                for child in ast.iter_child_nodes(node):
                    visit(child)

            for stmt in m.body:
                visit(stmt)
    return problems


class AttributeOrderTests(unittest.TestCase):
    def test_it_finds_an_attribute_used_before_it_is_made(self):
        broken = (
            "class W:\n"
            "    def build(self):\n"
            "        self.a = 1\n"
            "        for box in (self.a, self.late):\n"
            "            pass\n"
            "        self.late = 2\n"
        )
        self.assertEqual(misordered(broken), [(4, "late", "build")])

    def test_what_is_fine_is_not_flagged(self):
        fine = (
            "class W:\n"
            "    shown = 0\n"
            "    def __init__(self):\n"
            "        self.made = 1\n"
            "    def build(self):\n"
            "        self.x = self.made + self.shown\n"  # made in another method; shown is a class attribute
            "        self.y = lambda: self.z\n"  # runs later
            "        self.z = 1\n"
            "        self.n = self.n + 1 if False else 0\n"  # (n is assigned only here, but this form is checked below)
            "    def later(self):\n"
            "        return self.helper()\n"
            "    def helper(self):\n"
            "        return 1\n"
        )
        self.assertEqual([p for p in misordered(fine) if p[1] != "n"], [])
        self.assertEqual(misordered("class W:\n    def f(self):\n        self.a = self.a\n"), [(3, "a", "f")])  # the right side is read before the left is set

    def test_an_attribute_another_class_also_sets_is_not_flagged(self):
        page = "class Page:\n    def f(self):\n        return self.shared\n"
        window = "class Window:\n    def __init__(self):\n        self.shared = 1\n"
        known = {}
        for name, text in (("page.py", page), ("window.py", window)):
            for attr, where in stores_in(text, name).items():
                known.setdefault(attr, set()).update(where)
        self.assertEqual(misordered(page, "page.py", known), [])  # (the pages are mixins: the main window makes what they use)

    def test_no_method_in_the_app_uses_a_widget_before_it_makes_it(self):
        sources = {str(p.relative_to(ROOT.parent)): p.read_text(encoding="utf-8") for p in sorted(ROOT.rglob("*.py"))}
        known: dict[str, set] = {}
        for name, text in sources.items():
            for attr, where in stores_in(text, name).items():
                known.setdefault(attr, set()).update(where)
        found = []
        for name, text in sources.items():
            for line, attr, method in misordered(text, name, known):
                found.append(f"{name}:{line}: self.{attr} is read in {method}() before it is first set")
        self.assertEqual(found, [], "\n".join(found))


if __name__ == "__main__":
    unittest.main()
