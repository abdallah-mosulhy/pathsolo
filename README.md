# Pathsolo · GitHub Actions path filter coverage

**Your PR ran CI. Would its files still select the same workflows if changed alone?**

[**Try the browser example ↗**](https://abdallah-mosulhy.github.io/kitfold-html/examples.html#pathsolo) · [Downloads](https://github.com/abdallah-mosulhy/pathsolo/releases/latest) · No sign-in

[![shared/date.py → Remove shared/** → No solo trigger](walkthrough.gif)](https://abdallah-mosulhy.github.io/kitfold-html/examples.html#pathsolo)

Review GitHub Actions `paths` and `paths-ignore` edits against all tracked paths at two commits. See lost matches, the exact rules involved and another file in the same diff that could explain a successful run.

[Download Python script](https://github.com/abdallah-mosulhy/pathsolo/releases/download/v1.0.0/pathsolo.py) · [Wheel](https://github.com/abdallah-mosulhy/pathsolo/releases/download/v1.0.0/pathsolo-1.0.0-py3-none-any.whl) · [العربية](README.ar.md)

## The misleading green PR

A service's CI workflow used to include `shared/**`. The PR removes that pattern and edits `shared/date.py`. It also changes the workflow file itself, which still matches. The current PR can look fine. Next time a developer changes the shared module on its own, the path filter no longer selects it.

```sh
python -m pip install https://github.com/abdallah-mosulhy/pathsolo/releases/download/v1.0.0/pathsolo-1.0.0-py3-none-any.whl
pathsolo --demo
```

With PyYAML installed, run `python pathsolo.py --demo` directly. The demo uses a synthetic inventory and two small workflow definitions.

```text
'api.yml' (paired)  paths -> paths
  3 match alone. Lost 2, gained 0.
  LOST 'api/docs/manual.md'   ['api/**'] -> ['api/**', '!api/docs/**']
  LOST 'shared/date.py'   ['shared/**'] -> []
  Matching neighbor '.github/workflows/api.yml'
    'shared/date.py' would not match alone
```

The report also caught `manual.md`, a file nobody touched. Reading only the current PR's changed-file list would miss that regression.

## Audit a checkout

Python 3.10+, PyYAML 6 and Git with both commits locally available. Run from a trusted repository or specify `--repo PATH`.

```sh
# Use the merge base of origin/main and HEAD for a pull request.
pathsolo --base origin/main

# Require every currently tracked Python file under shared/ to select api.yml.
pathsolo --base origin/main --only api.yml --require 'api.yml=shared/**/*.py' --check

# Compare two existing branch tips directly for a push.
pathsolo --event push --base HEAD~1 --head HEAD --json > review.json
```

Pathsolo reads committed Git objects. Working tree edits, staged changes and untracked files are excluded. It runs no jobs, writes no Git state and needs no GitHub token. Supply local history with a unique merge base. A shallow clone can lack the needed objects. Use an actual topic commit for `--head` when your checkout points at a synthetic merge.

### Reading the result

| Field | Interpretation |
| --- | --- |
| Lost / gained | A workflow and a path common to both revisions changed their one-file match outcome. The path itself can be unchanged. |
| Matching neighbor | An example changed path passing the head filter. Other changes in that same diff may fail individually. |
| `before`, `after` in a loss | Matching rules in declaration order. Empty lists mean no explicit rule matched. Check the workflow mode for default inclusion. |
| `new_without_match` | New head files outside that workflow's path scope. This can be intentional. |
| `contract_misses` | A head path selected by your `--require` pattern failed the workflow's filter. Contracts cover new files too. |

Workflows pair by filename. Renames count as removal plus addition, so review them explicitly. A removed workflow or event loses its former matches on surviving paths. Source renames count as delete plus add. Deleted files can appear in the changed set, and cannot be future head-only edits.

`--only` and `--require` are repeatable. Quote patterns so the shell leaves them alone. Text output previews four examples per category. JSON preserves all changes and full commit IDs. Keep reports local when filenames are sensitive.

- **0** completed, including findings unless `--check` was given.
- **1** with `--check`, at least one lost match or an unmet contract.
- **2** invalid input or incomplete analysis, including unknown workflow names, a contract matching zero tracked files, unsupported syntax and unavailable refs.

### Scope and assumptions

The question is strictly about the path condition. Actual workflow scheduling also depends on events, branches, activity types, workflow validity and other platform conditions. A matching filter does not establish that tests cover the file. The tool does not infer dependency graphs. Use explicit contracts for shared libraries.

- Models `pull_request` and existing-branch `push`. Excludes tag pushes, new-branch rules and merge queues. Event declarations without a path filter include all paths for this analysis. An absent event includes none.
- Follows the [documented pattern examples](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#filter-pattern-cheat-sheet). Patterns are case-sensitive and relative to the repository root. Handles `*`, full-segment `**`, recursive suffixes such as `**.js`, alphanumeric classes, escapes, `?` and `+` on a preceding character, ordered exclusions and re-inclusion. The last matching rule wins for `paths`.
- The model rejects brace expansion, extglobs, embedded double stars such as `foo**bar`, negative `paths-ignore`, trailing slashes, complex or duplicate YAML keys, merge keys, non-UTF-8 paths, patterns over 1,024 characters and workflows over 1 MB. Use valid workflow files. Pathsolo does not validate action or job syntax.
- Neighbor evidence uses the full local diff. GitHub can apply [diff limits and exceptions](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#git-diff-comparisons). The local list may differ from the files evaluated by GitHub. No file-order assumption is needed for the single-path comparison.
- Analysis scales with workflows × paths × rules. Narrow large inventories with `--only`. A failure is never treated as a clean audit.

For comparisons during a running workflow, see [dorny/paths-filter](https://github.com/dorny/paths-filter). Pathsolo reviews trigger changes **before** relying on that workflow to run. For background, see [a real missing source-path report](https://github.com/elastic/ai-github-actions/issues/1221) and [GitHub's discussion of required checks](https://github.com/orgs/community/discussions/44490).

## Development

```sh
python -m pip install .
python -m unittest -v
```

Tests use temporary Git repositories, divergent branches, dirty working trees, aliases, Unicode names, explicit contracts and 1,024 generated comparisons against an independent wildcard matcher.

[MIT license](LICENSE)

## Related tools

- [Actions Gap Map](https://github.com/abdallah-mosulhy/actions-gap-map) — See where time goes between GitHub Actions jobs.
- [Case Origin](https://github.com/abdallah-mosulhy/case-origin) — Trace a case-sensitive filename conflict back to a Git commit.
