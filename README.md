# projectsync

**Multi-Project Configuration Consistency Checker**

Scans multiple Python projects and reports on configuration drift. Detects inconsistencies in Python versions, linters, formatters, test runners, type checkers, dependency managers, build backends, CI/CD, licensing, and line lengths.

Zero dependencies. Single file. Python 3.9+.

## Why

You manage 10, 20, 50 Python projects. Some use `ruff`, some still use `flake8`. Some target Python 3.12, some are stuck on 3.7. Half have `pre-commit` hooks, half don't. Three different build backends. Two different type checkers. Nobody remembers which projects have CI.

`projectsync` scans all your projects at once and shows you exactly where they diverge — who the outliers are, what the majority uses, and what needs attention.

## Installation

```bash
# No installation needed — single file, zero dependencies
curl -O https://raw.githubusercontent.com/kriskimmerle/projectsync/main/projectsync.py

# Or clone
git clone https://github.com/kriskimmerle/projectsync.git
```

## Usage

```bash
# Scan all projects in a directory
python3 projectsync.py ~/code/

# Scan specific projects
python3 projectsync.py project-a/ project-b/ project-c/

# Verbose mode (show per-project configs)
python3 projectsync.py --verbose ~/code/

# JSON output
python3 projectsync.py --json ~/code/

# CI mode (exit 1 if below grade B)
python3 projectsync.py --check B ~/code/

# Filter to specific categories
python3 projectsync.py -c linter -c formatter ~/code/

# Just list detected projects
python3 projectsync.py --list-projects ~/code/
```

## What It Checks

| Category | What's Compared |
|---|---|
| **python-version** | `.python-version`, `requires-python` in pyproject.toml/setup.cfg |
| **linter** | ruff, flake8, pylint (config files + pyproject.toml) |
| **formatter** | ruff format, black, yapf, autopep8 |
| **test-runner** | pytest, unittest, tox, nox |
| **type-checker** | mypy, pyright, pytype |
| **dep-manager** | poetry, pdm, uv, hatch, pipenv, pip |
| **build-backend** | hatchling, poetry-core, pdm-backend, flit, setuptools, maturin |
| **ci-provider** | GitHub Actions, GitLab CI, CircleCI, Travis |
| **license** | MIT, Apache-2.0, BSD, GPL (from LICENSE file or pyproject.toml) |
| **line-length** | Configured line length from ruff, black, flake8 |

Additional checks:
- Pre-commit hook adoption (partial vs. full)
- CI coverage (which projects are missing CI)
- README presence
- Lock file adoption
- `requires-python` drift across projects

## Example Output

```
projectsync — Multi-Project Configuration Consistency
────────────────────────────────────────────────────────────
Scanned 4 projects

Consistency Matrix:
  ✓ python-version       3.12
  ✗ linter               ruff: 3, flake8: 1
  ✗ formatter            ruff-format: 2, black: 1
  ◐ test-runner          pytest: 3 (+1 unconfigured)
  ✗ type-checker         mypy: 2, pyright: 1
  ◐ dep-manager          hatch: 3 (+1 unconfigured)
  ✗ build-backend        hatchling: 3, setuptools: 1
  – ci-provider          not configured
  ✗ license              MIT: 3, Apache-2.0: 1
  ✗ line-length          88: 2, 100: 1, 120: 1

Findings:
  ⚠ [WARNING] linter: gamma use 'flake8' vs majority 'ruff' (3/4)
  ⚠ [WARNING] formatter: gamma use 'black' vs majority 'ruff-format' (2/4)
  ⚠ [WARNING] type-checker: delta use 'pyright' vs majority 'mypy' (2/4)
  ⚠ [WARNING] build-backend: gamma use 'setuptools' vs majority 'hatchling' (3/4)
  ⚠ [WARNING] license: gamma use 'Apache-2.0' vs majority 'MIT' (3/4)
  ⚠ [WARNING] line-length: delta use '100' vs majority '88' (2/4)
  ⚠ [WARNING] line-length: gamma use '120' vs majority '88' (2/4)

  0 error(s), 7 warning(s), 0 info(s)

Consistency Grade: D (62/100)
```

## Symbols

| Symbol | Meaning |
|---|---|
| ✓ | All projects use the same value |
| ✗ | Projects disagree (shows distribution) |
| ◐ | Partial adoption (some projects, some unconfigured) |
| – | Not configured in any project |

## CI Integration

```yaml
# .github/workflows/consistency.yml
name: Project Consistency
on:
  push:
    branches: [main]
  schedule:
    - cron: '0 9 * * 1'  # Weekly Monday 9am

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          path: projects
      # Checkout all your repos...
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - run: python projectsync.py --check B --json projects/
```

## Options

| Flag | Description |
|---|---|
| `--verbose`, `-v` | Show per-project configuration details |
| `--json` | Output as JSON |
| `--check GRADE` | CI mode: exit 1 if below grade (A+, A, A-, B+, B, ..., F) |
| `--category`, `-c` | Filter to specific categories (repeatable) |
| `--list-projects` | Just list detected projects and exit |
| `--no-color` | Disable color output |
| `--version` | Show version |

## Grading

| Grade | Score | Meaning |
|---|---|---|
| A+ | 97-100 | Perfect consistency |
| A | 93-96 | Excellent, minor gaps |
| B | 83-86 | Good, some drift |
| C | 73-76 | Fair, notable inconsistencies |
| D | 63-66 | Poor, significant drift |
| F | 0-59 | Failing, major inconsistencies |

## How It Works

1. **Scan**: Reads `pyproject.toml`, `setup.cfg`, `.python-version`, config files (`.flake8`, `ruff.toml`, etc.), CI workflows, and `LICENSE` from each project
2. **Extract**: Identifies linter, formatter, test runner, type checker, dependency manager, build backend, CI provider, and other configuration
3. **Compare**: For each category, finds the majority value and flags outliers
4. **Score**: Calculates a 0-100 consistency score based on how many categories are consistent vs. inconsistent
5. **Report**: Shows the consistency matrix, findings, and overall grade

No code is executed. No dependencies are installed. Pure static config file analysis.

## License

MIT
