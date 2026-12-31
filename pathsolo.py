# /// script
# requires-python = ">=3.10"
# dependencies = ["PyYAML>=6.0.2,<7"]
# ///
"""Compare GitHub Actions path filters for one-file changes across Git commits."""

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml


class WorkflowLoader(yaml.BaseLoader):
    """Keep 'on' and other unquoted scalars as strings, forbid ambiguous mappings."""

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key == "<<" or key in result:
                raise ValueError("duplicate key, complex key or YAML merge key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


@lru_cache(maxsize=4096)
def compile_glob(pattern):
    """Tokenize the documented subset. Double stars can also begin a suffix pattern."""
    if (
        not pattern
        or len(pattern) > 1024
        or pattern.startswith(("/", "./", "!"))
        or "//" in pattern
        or pattern.endswith("/")
    ):
        raise ValueError(f"unsupported path pattern {pattern!r}")
    parts = []
    for part in pattern.split("/"):
        if part == "**":
            parts.append(None)
            continue
        if part.startswith("**") and not part.startswith("***"):
            # E.g. **.js is a suffix search across all parent directories.
            parts.append(None)
            part = part[1:]
        tokens = []
        i = 0
        while i < len(part):
            ch = part[i]
            i += 1
            if ch == "*":
                if i < len(part) and part[i] == "*":
                    raise ValueError("use ** at the beginning of a path segment")
                tokens.append((None, "*"))
                continue
            if ch == "\\":
                if i == len(part):
                    raise ValueError("unfinished escape")
                chars = part[i]
                i += 1
            elif ch == "[":
                j = part.find("]", i)
                if j == -1 or not re.fullmatch(r"(?:[a-zA-Z0-9](?:-[a-zA-Z0-9])?)+", part[i:j]):
                    raise ValueError(f"unsupported class in {pattern!r}")
                chars = ""
                for lo, hi in re.findall(r"([a-zA-Z0-9])(?:-([a-zA-Z0-9]))?", part[i:j]):
                    if hi and (
                        lo > hi
                        or not any(
                            lo in block and hi in block
                            for block in (
                                "abcdefghijklmnopqrstuvwxyz",
                                "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                                "0123456789",
                            )
                        )
                    ):
                        raise ValueError("invalid character range")
                    chars += "".join(map(chr, range(ord(lo), ord(hi or lo) + 1)))
                i = j + 1
            elif ch in "+?{}()]" or (ch in "@!" and part[i : i + 1] == "("):
                raise ValueError(f"unsupported pattern syntax in {pattern!r}")
            else:
                chars = ch
            repeat = part[i : i + 1] if part[i : i + 1] in {"+", "?"} else ""
            i += len(repeat)
            tokens.append((chars, repeat))
        parts.append(tuple(tokens))
    return tuple(parts)


@lru_cache(maxsize=32768)
def segment(tokens, text):
    # Propagate reachable offsets. A star spans every suffix of the earliest offset.
    starts = {0}
    for chars, repeat in tokens:
        if not starts:
            return False
        if repeat == "*":
            starts = set(range(min(starts), len(text) + 1))
            continue
        ends = starts.copy() if repeat == "?" else set()
        for start in starts:
            pos = start
            while pos < len(text) and text[pos] in chars:
                pos += 1
                if pos in ends and repeat == "+":
                    break
                ends.add(pos)
                if repeat != "+":
                    break
        starts = ends
    return len(text) in starts


def matches(pattern, path):
    names = path.split("/")
    offsets = {0}
    parts = compile_glob(pattern)
    for index, tokens in enumerate(parts):
        if not offsets:
            return False
        if tokens is None:
            # A trailing slash followed by ** needs a descendant.
            minimum = min(offsets) + int(index == len(parts) - 1 and index > 0)
            offsets = set(range(minimum, len(names) + 1))
        else:
            offsets = {i + 1 for i in offsets if i < len(names) and segment(tokens, names[i])}
    return len(names) in offsets


@dataclass(frozen=True)
class Filter:
    kind: str
    patterns: tuple[str, ...] = ()

    def trace(self, path):
        included = self.kind in {"all", "paths-ignore"}
        hits = []
        for pattern in self.patterns:
            negate = pattern.startswith("!")
            if matches(pattern[1:] if negate else pattern, path):
                included = self.kind == "paths" and not negate
                hits.append(pattern)
        return included, hits


def parse(text, event):
    if len(text) > 1_000_000:
        raise ValueError("workflow exceeds 1 MB")
    doc = yaml.load(text, Loader=WorkflowLoader)
    if not isinstance(doc, dict) or "on" not in doc:
        raise ValueError("expected workflow mapping with on")
    on = doc["on"]
    if isinstance(on, str):
        on = [on]
    if isinstance(on, list):
        if any(not isinstance(name, str) for name in on):
            raise ValueError("invalid event list")
        return Filter("all" if event in on else "absent")
    if not isinstance(on, dict):
        raise ValueError("invalid on mapping")
    if event not in on:
        return Filter("absent")
    config = on[event]
    if config in ("", "null", "~"):
        return Filter("all")
    if not isinstance(config, dict):
        raise ValueError("expected event mapping")
    keys = [key for key in ("paths", "paths-ignore") if key in config]
    if not keys:
        return Filter("all")
    if len(keys) != 1:
        raise ValueError("paths and paths-ignore are mutually exclusive")
    key = keys[0]
    patterns = config[key]
    if isinstance(patterns, str):
        patterns = [patterns]
    if (
        not isinstance(patterns, list)
        or not patterns
        or not all(isinstance(p, str) for p in patterns)
    ):
        raise ValueError("expected one or more string patterns")
    for p in patterns:
        if p.startswith("!") and key == "paths-ignore":
            raise ValueError("negation in paths-ignore is unsupported")
        compile_glob(p.removeprefix("!"))
    if all(p.startswith("!") for p in patterns):
        raise ValueError("paths needs at least one positive pattern")
    return Filter(key, tuple(patterns))


def git(repo, *args):
    env = dict(
        os.environ,
        GIT_NO_LAZY_FETCH="1",
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
    )
    proc = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        env=env,
    )
    if proc.returncode:
        raise ValueError(f"git {args[0]} failed. Check refs and available local history")
    return proc.stdout


def revision(repo, ref):
    oid = git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
    if not re.fullmatch(rb"[a-f0-9]{40}|[a-f0-9]{64}", oid):
        raise ValueError("expected a single commit")
    return oid.decode("ascii")


def snapshot(repo, oid):
    paths = set()
    workflows = {}
    for row in git(repo, "ls-tree", "--full-tree", "-r", "-z", oid).split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        mode, kind, blob = meta.split()
        path = name.decode()
        paths.add(path)
        if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
            if mode not in (b"100644", b"100755") or kind != b"blob":
                raise ValueError(f"expected a regular workflow at {path!r}")
            if int(git(repo, "cat-file", "-s", blob.decode())) > 1_000_000:
                raise ValueError(f"workflow too large: {path!r}")
            workflows[path.split("/")[-1]] = git(repo, "cat-file", "blob", blob.decode()).decode(
                "utf-8-sig"
            )
    return paths, workflows


def repository(repo, base, head, event):
    old, new = revision(repo, base), revision(repo, head)
    if event == "pull_request":
        common = git(repo, "merge-base", "--all", old, new).splitlines()
        if len(common) != 1:
            raise ValueError("need one merge base")
        old = common[0].decode()
    old_paths, before = snapshot(repo, old)
    paths, after = snapshot(repo, new)
    changes = git(
        repo,
        "diff",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--name-only",
        "-z",
        old,
        new,
        "--",
    )
    changed = {p.decode() for p in changes.split(b"\0") if p}
    return old, new, old_paths, paths, before, after, changed


def demo():
    source = ".github/workflows/api.yml"
    old = "on:\n  pull_request:\n    paths: ['api/**', 'shared/**', '.github/workflows/api.yml']"
    new = "on:\n  pull_request:\n    paths: ['api/**', '!api/docs/**', 'api/docs/check.py', '.github/workflows/api.yml']"
    paths = {
        "api/docs/check.py",
        "api/docs/manual.md",
        "api/main.py",
        "shared/date.py",
        "notes.md",
        source,
    }
    return (
        "example-base",
        "example-head",
        paths,
        paths,
        {"api.yml": old},
        {"api.yml": new},
        {source, "shared/date.py"},
    )


def audit(data, event, only=(), require=()):
    old, new, old_paths, paths, before, after, changed = data
    selected = set(only) if only else set(before) | set(after)
    if not selected or selected - (set(before) | set(after)):
        raise ValueError("no workflows or an unknown --only filename")
    contracts = []
    for spec in require:
        name, sep, pat = spec.partition("=")
        if not sep or name not in selected or name not in after:
            raise ValueError("use --require filename.yml=pattern for a selected head workflow")
        compile_glob(pat)
        hits = sorted(p for p in paths if matches(pat, p))
        if not hits:
            raise ValueError(f"empty --require pattern {pat!r}. Check the head inventory")
        contracts.append((name, pat, hits))
    report = {
        "version": 1,
        "event": event,
        "base": old,
        "head": new,
        "head_paths": len(paths),
        "changed_paths": len(changed),
        "workflows": [],
        "regressions": 0,
        "contract_misses": 0,
    }
    for name in sorted(selected):
        try:
            a = parse(before[name], event) if name in before else Filter("absent")
            b = parse(after[name], event) if name in after else Filter("absent")
        except (ValueError, yaml.YAMLError, RecursionError) as exc:
            raise ValueError(
                f"cannot model {name!r}: {exc if isinstance(exc, ValueError) else 'invalid or unsupported YAML'}"
            ) from exc
        if (
            a.kind == b.kind == "absent"
            and name not in only
            and not any(n == name for n, _, _ in contracts)
        ):
            continue
        lost, gained = [], []
        current = set()
        for p in sorted(paths):
            prev, prev_hits = a.trace(p)
            now, now_hits = b.trace(p)
            if now:
                current.add(p)
            if p in old_paths and prev != now:
                (lost if prev else gained).append(
                    {
                        "path": p,
                        "before": prev_hits,
                        "after": now_hits,
                        "changed": p in changed,
                    }
                )
        peers = sorted(p for p in changed if b.trace(p)[0])
        misses = [
            {"pattern": pat, "path": p, "after": b.trace(p)[1]}
            for n, pat, hits in contracts
            if n == name
            for p in hits
            if p not in current
        ]
        status = "added" if name not in before else "removed" if name not in after else "paired"
        report["regressions"] += len(lost)
        report["contract_misses"] += len(misses)
        report["workflows"].append(
            {
                "file": name,
                "status": status,
                "before": a.kind,
                "after": b.kind,
                "head_matches": len(current),
                "lost": lost,
                "gained": gained,
                "contract_misses": misses,
                "peer_match": peers[0] if peers else None,
                "changed_matching": len(peers),
                "changed_without_match": sorted(changed - set(peers)),
                "new_without_match": sorted((paths - old_paths) - current),
            }
        )
    if not report["workflows"]:
        raise ValueError(f"no selected workflows declare {event!r}. Check event or use --only")
    return report


def show(report, limit=4):
    lines = [
        f"{report['event']} | {report['base'][:12]} -> {report['head'][:12]}",
        f"{report['head_paths']} tracked paths, {report['changed_paths']} changed | path conditions only",
    ]
    for row in report["workflows"]:
        lines.append(f"\n{row['file']!r} ({row['status']})  {row['before']} -> {row['after']}")
        lines.append(
            f"  {row['head_matches']} match alone. Lost {len(row['lost'])}, gained {len(row['gained'])}."
        )
        for item in row["lost"][:limit]:
            lines.append(f"  LOST {item['path']!r}   {item['before']!r} -> {item['after']!r}")
        if len(row["lost"]) > limit:
            lines.append(f"  ... {len(row['lost']) - limit} additional losses")
        for item in row["contract_misses"][:limit]:
            lines.append(f"  REQUIRED {item['path']!r} missed {item['pattern']!r}")
        if row["peer_match"] and row["changed_without_match"]:
            lines.append(f"  Matching neighbor {row['peer_match']!r}")
            for path in row["changed_without_match"][:limit]:
                lines.append(f"    {path!r} would not match alone")
        elif row["changed_matching"]:
            lines.append(f"  {row['changed_matching']} changed paths match.")
        elif row["changed_without_match"]:
            lines.append("  No changed path matches.")
        if row["new_without_match"]:
            lines.append(
                f"  {len(row['new_without_match'])} new paths outside filter. Use --require to check intended scope."
            )
    lines.append(
        f"\n{report['regressions']} lost pairs, {report['contract_misses']} unmet expectations. Full evidence: --json"
    )
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path("."), help="local Git repository")
    ap.add_argument("--base", help="base ref (required outside demo)")
    ap.add_argument("--head", default="HEAD", help="committed revision to audit")
    ap.add_argument("--event", choices=["pull_request", "push"], default="pull_request")
    ap.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="FILE.yml",
        help="limit to a workflow filename (repeatable)",
    )
    ap.add_argument(
        "--require",
        action="append",
        default=[],
        metavar="FILE.yml=GLOB",
        help="assert a head path contract (repeatable)",
    )
    ap.add_argument("--check", action="store_true", help="exit 1 on losses or unmet expectations")
    ap.add_argument("--json", action="store_true", help="full evidence")
    ap.add_argument("--demo", action="store_true", help="use synthetic PR data")
    args = ap.parse_args(argv)
    if args.demo and (args.base or args.event != "pull_request" or args.head != "HEAD"):
        ap.error("--demo has a fixed pull request and revisions")
    if not args.demo and not args.base:
        ap.error("supply --base or --demo")
    try:
        data = demo() if args.demo else repository(args.repo, args.base, args.head, args.event)
        report = audit(data, args.event, args.only, args.require)
        print(json.dumps(report, ensure_ascii=True) if args.json else show(report))
        return int(args.check and bool(report["regressions"] or report["contract_misses"]))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"pathsolo: {str(exc)!r}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
