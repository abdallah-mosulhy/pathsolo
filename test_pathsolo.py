import io
import itertools
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pathsolo as ps


class TestPatterns(unittest.TestCase):
    def test_root_relative(self):
        self.assertTrue(ps.matches("*.js", "app.js"))
        self.assertFalse(ps.matches("*.js", "web/app.js"))
        self.assertFalse(ps.matches("a/*/b", "a/b"))
        self.assertTrue(ps.matches("**/.gitignore", ".gitignore"))
        self.assertTrue(ps.matches("**/*", ".env"))
        self.assertFalse(ps.matches("docs/**", "docs"))

    def test_recursive_suffix(self):
        for name in ("index.js", "app/index.js", "src/js/index.js"):
            self.assertTrue(ps.matches("**.js", name))
        self.assertTrue(ps.matches("site/**.jsx?", "site/ui/menus.jsx"))
        self.assertFalse(ps.matches("site/**.jsx?", "backup/site/ui/menus.jsx"))

    def test_globstar(self):
        for file in ("src/a.py", "src/common/b.py", "a/src/test/helpers/x.py"):
            self.assertTrue(ps.matches("**/src/**/*.py", file))
        self.assertFalse(ps.matches("**/src/**/*.py", "mysrc/a.py"))
        self.assertTrue(ps.matches("**/*src/**", "mysrc/path/a"))
        self.assertTrue(ps.matches("**", "sub/a"))
        self.assertFalse(ps.matches("**/docs/**", "x/docsfile/a"))

    def test_documented_quantifiers(self):
        self.assertTrue(ps.matches("*.jsx?", "a.jsx"))
        self.assertTrue(ps.matches("*.jsx?", "a.js"))
        self.assertFalse(ps.matches("*.jsx?", "a.jsxx"))
        self.assertTrue(ps.matches("v[0-9]+.[0-9]+", "v012.3"))
        self.assertFalse(ps.matches("[0-9]+.md", ".md"))
        self.assertTrue(ps.matches("a[0-9a-z]+z", "a2z"))
        self.assertTrue(ps.matches("[CB]at", "Cat"))
        self.assertFalse(ps.matches("[CB]at", "bat"))

    def test_escapes(self):
        self.assertTrue(ps.matches(r"\!lit\*.txt", "!lit*.txt"))
        self.assertTrue(ps.matches(r"C\+\+/file\[1\]", "C++/file[1]"))
        self.assertTrue(ps.matches("rtl/*", "rtl/العربية.md"))

    def test_invalid(self):
        for pat in ("", "a**", "[z-a]", "[a-9]", "*?", "/src/**", "abc/", "a/***", "{a,b}", "[!x]"):
            with self.assertRaises(ValueError, msg=pat):
                ps.compile_glob(pat)

    def test_boolean_on_and_alias(self):
        f = ps.parse(
            "on:\n  push: &all\n    paths: ['api/**']\n  pull_request: *all", "pull_request"
        )
        self.assertEqual(f.kind, "paths")
        self.assertEqual(f.trace("api/main.go"), (True, ["api/**"]))

    def test_ignore_case_sensitive(self):
        f = ps.parse("on: {push: {paths-ignore: ['docs/**', '**/*.txt']}}", "push")
        self.assertFalse(f.trace("docs/hello")[0])
        self.assertFalse(f.trace("a/b.txt")[0])
        self.assertTrue(f.trace("Docs/hello")[0])

    def test_order(self):
        f = ps.parse("on: {push: {paths: ['**', '!docs/**', 'docs/run.py']}}", "push")
        self.assertFalse(f.trace("docs/index")[0])
        self.assertEqual(f.trace("docs/run.py"), (True, ["**", "!docs/**", "docs/run.py"]))

    def test_simple_events(self):
        for text in (
            "on: push",
            "on: [push, pull_request]",
            "'on':\n  push:\n",
            "on: {push: {branches: [main]}}",
        ):
            self.assertEqual(ps.parse(text, "push").kind, "all")
        self.assertEqual(ps.parse("on: [workflow_dispatch]", "push").kind, "absent")

    def test_malformed_yaml_configs(self):
        for text in (
            "on: [push]\non: push",
            "on: {push: {paths: [], paths-ignore: [a]}}",
            "on: {push: {paths: ['!foo']}}",
            "on: {push: {paths-ignore: ['!a']}}",
            "on: {push: {paths: []}}",
            "on: {push: {paths: [[one]]}}",
            "name: empty",
        ):
            with self.assertRaises(ValueError):
                ps.parse(text, "push")

    def test_against_reference(self):
        # Independent recursion for small generated paths.
        def slow(parts, names):
            if not parts:
                return not names
            if parts[0] == "**":
                return slow(parts[1:], names) or bool(names and slow(parts, names[1:]))
            return bool(names and parts[0] in ("*", names[0]) and slow(parts[1:], names[1:]))

        for pre in itertools.product(["**", "*", "a", "b"], repeat=3):
            for names in itertools.product("ab", repeat=4):
                pattern = (*pre, "a")
                self.assertEqual(
                    ps.matches("/".join(pattern), "/".join(names)), slow(pattern, names)
                )


def invoke(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = ps.main([str(a) for a in args])
    return status, out.getvalue(), err.getvalue()


class TestReview(unittest.TestCase):
    def test_lost_paths_even_when_another_file_matches(self):
        result = ps.audit(ps.demo(), "pull_request")
        row = result["workflows"][0]
        self.assertEqual(result["regressions"], 2)
        self.assertEqual(row["peer_match"], ".github/workflows/api.yml")
        self.assertEqual(row["changed_without_match"], ["shared/date.py"])
        self.assertEqual([p["changed"] for p in row["lost"]], [False, True])

    def test_contract(self):
        code, out, err = invoke("--demo", "--check", "--json", "--require", "api.yml=api/**")
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(json.loads(out)["contract_misses"], 1)
        self.assertEqual(invoke("--demo")[0], 0)
        self.assertIn("would not match alone", invoke("--demo")[1])

    def test_empty_contract_is_error(self):
        for arg in [
            ("--require", "api.yml=typo/**"),
            ("--only", "unknown.yml"),
            ("--require", "unknown=**"),
        ]:
            code, out, _ = invoke("--demo", *arg)
            self.assertEqual((code, out), (2, ""))

    def test_rename_is_explicit(self):
        old, new, a, b, _, _, diff = ps.demo()
        data = old, new, a, b, {"old.yml": "on: push"}, {"new.yaml": "on: push"}, diff
        report = ps.audit(data, "push")
        self.assertEqual([w["status"] for w in report["workflows"]], ["added", "removed"])
        self.assertEqual(report["regressions"], len(a))

    def test_invalid_workflow_no_partial_report(self):
        *_, ws, _ = data = ps.demo()
        ws["oops.yml"] = "on: {push: ["
        with self.assertRaisesRegex(ValueError, "oops.yml"):
            ps.audit(data, "pull_request")

    def test_workflow_event_removed(self):
        data = ps.demo()
        data[5]["api.yml"] = "on: push"
        report = ps.audit(data, "pull_request")
        self.assertEqual(report["workflows"][0]["after"], "absent")
        self.assertEqual(report["regressions"], 5)


class TestGit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.file = self.repo / ".github" / "workflows" / "ci.yaml"
        self.file.parent.mkdir(parents=True)
        self.git("init", "-b", "main")
        self.file.write_text("on: [push, pull_request]", encoding="utf8")
        (self.repo / "shared module.py").write_text("hello")
        (self.repo / "stable.py").write_text("x")
        self.commit("first")
        self.git("switch", "-c", "topic")
        self.file.write_text(
            "on:\n  pull_request: &paths\n    paths: ['.github/**']\n  push: *paths\n"
        )
        (self.repo / "shared module.py").write_text("hello world")
        (self.repo / "جديد.py").write_text("new")
        (self.repo / "stable.py").unlink()
        self.commit("second")

    def git(self, *args):
        return (
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.repo),
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "core.autocrlf=false",
                    *args,
                ],
                check=True,
                capture_output=True,
            )
            .stdout.decode()
            .strip()
        )

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-m", message)

    def test_one_loss_new_deleted_and_dirty(self):
        self.file.write_text("on: push")
        before = self.git("status", "--porcelain")
        code, out, _ = invoke(
            "--repo", self.repo, "--base", "main", "--json", "--check", "--require", "ci.yaml=*.py"
        )
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["regressions"], 1)
        self.assertEqual(data["contract_misses"], 2)
        self.assertEqual(data["workflows"][0]["new_without_match"], ["جديد.py"])
        self.assertEqual(data["workflows"][0]["lost"][0]["path"], "shared module.py")
        self.assertEqual(before, self.git("status", "--porcelain"))

    def test_merge_base_and_direct_push(self):
        old = self.git("rev-parse", "main")
        self.git("switch", "main")
        self.file.write_text("on: workflow_dispatch")
        self.commit("unrelated")
        pr = ps.repository(self.repo, "main", "topic", "pull_request")
        push = ps.repository(self.repo, "main", "topic", "push")
        self.assertEqual(pr[0], old)
        self.assertNotEqual(push[0], old)
        self.assertEqual(ps.audit(pr, "pull_request")["regressions"], 1)
        self.assertEqual(ps.audit(push, "push")["regressions"], 0)

    def test_unchanged(self):
        self.assertEqual(invoke("--repo", self.repo, "--base", "HEAD", "--check")[0], 0)

    def test_ref_errors(self):
        self.assertEqual(invoke("--repo", self.repo, "--base", "missing-ref")[0], 2)


if __name__ == "__main__":
    unittest.main()
