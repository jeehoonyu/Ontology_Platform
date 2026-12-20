"""Run one backend file, preserving standalone assertion scripts."""
import ast
import json
from pathlib import Path
import runpy
import sys
import unittest


def suite_file(source):
    tree = ast.parse(source)
    aliases = {"TestCase"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "unittest":
            aliases.update(a.asname or a.name for a in node.names if a.name == "TestCase")
    return any(isinstance(node, ast.ClassDef) and any(
        getattr(b, "attr", None) == "TestCase" or getattr(b, "id", None) in aliases
        for b in node.bases) for node in ast.walk(tree))


def main(file):
    is_suite = suite_file(file.read_text(encoding="utf-8-sig"))
    stats = dict(file=str(file), runner="unittest" if is_suite else "script",
                 executed=0, failed=1, skipped=0)
    try:
        sys.path.insert(0, str(file.resolve().parent))
        if is_suite:
            suite = unittest.defaultTestLoader.loadTestsFromName(file.stem)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
            stats.update(executed=result.testsRun, skipped=len(result.skipped),
                         failed=len(result.errors)+len(result.failures)+len(result.unexpectedSuccesses))
            return int(not result.testsRun or not result.wasSuccessful() or bool(result.skipped))
        sys.argv = [str(file)]
        stats["executed"] = 1
        try:
            runpy.run_path(str(file), run_name="__main__")
        except SystemExit as exc:
            if exc.code not in (None, 0):
                raise
        stats["failed"] = 0
        return 0
    finally:
        print("TEST_MANIFEST " + json.dumps(stats), flush=True)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
