#!/usr/bin/env python3
"""projectsync - Multi-Project Configuration Consistency Checker.

Scans multiple Python projects and reports on configuration inconsistencies.
Detects drift in Python versions, linting, formatting, testing, type checking,
dependency management, CI/CD, pre-commit hooks, and licensing.

Zero dependencies. Python 3.9+.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


__version__ = "0.1.0"

# ── TOML Parser (minimal, zero-dep) ─────────────────────────────────────────

def _parse_toml(text: str) -> dict:
    """Minimal TOML parser for pyproject.toml files."""
    result: dict = {}
    current_section: list[str] = []
    lines = text.split("\n")
    i = 0

    while i < len(lines):
        line = lines[i].strip()
        i += 1

        # Skip comments and blanks
        if not line or line.startswith("#"):
            continue

        # Array of tables [[section.name]]
        m = re.match(r"^\[\[([^\]]+)\]\]", line)
        if m:
            keys = [k.strip().strip('"').strip("'") for k in m.group(1).split(".")]
            current_section = keys
            # Navigate/create path, append new dict to array
            node = result
            for k in keys[:-1]:
                node = node.setdefault(k, {})
            arr = node.setdefault(keys[-1], [])
            arr.append({})
            continue

        # Table [section.name]
        m = re.match(r"^\[([^\]]+)\]", line)
        if m:
            keys = [k.strip().strip('"').strip("'") for k in m.group(1).split(".")]
            current_section = keys
            # Navigate/create path
            node = result
            for k in keys:
                node = node.setdefault(k, {})
            continue

        # Key = value
        m = re.match(r'^([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\s*=\s*(.*)', line)
        if m:
            key_path = m.group(1)
            value_str = m.group(2).strip()

            # Handle multi-line arrays
            if value_str.startswith("[") and "]" not in value_str:
                while i < len(lines) and "]" not in value_str:
                    value_str += " " + lines[i].strip()
                    i += 1

            # Handle multi-line strings
            if value_str.startswith('"""') or value_str.startswith("'''"):
                quote = value_str[:3]
                if value_str.count(quote) >= 2:
                    pass  # single line
                else:
                    while i < len(lines) and quote not in lines[i]:
                        value_str += "\n" + lines[i]
                        i += 1
                    if i < len(lines):
                        value_str += "\n" + lines[i]
                        i += 1

            value = _parse_toml_value(value_str)

            # Navigate to correct section
            node = result
            for k in current_section:
                node = node.setdefault(k, {})

            # Handle dotted keys
            key_parts = key_path.split(".")
            for k in key_parts[:-1]:
                node = node.setdefault(k, {})
            node[key_parts[-1]] = value

    return result


def _parse_toml_value(s: str) -> Any:
    """Parse a TOML value string."""
    s = s.strip()
    if not s:
        return ""

    # Strip inline comment (not inside strings)
    if s.startswith('"') or s.startswith("'"):
        pass  # don't strip comments from strings
    else:
        # Remove inline comment
        for ci, c in enumerate(s):
            if c == "#":
                s = s[:ci].rstrip()
                break

    # Boolean
    if s == "true":
        return True
    if s == "false":
        return False

    # Integer
    try:
        return int(s)
    except ValueError:
        pass

    # Float
    try:
        return float(s)
    except ValueError:
        pass

    # Triple-quoted strings
    for quote in ('"""', "'''"):
        if s.startswith(quote) and s.endswith(quote):
            return s[3:-3]

    # Strings
    if (s.startswith('"') and s.endswith('"')) or \
       (s.startswith("'") and s.endswith("'")):
        return s[1:-1]

    # Arrays
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        items = []
        current = ""
        depth = 0
        in_string = False
        string_char = None
        for c in inner:
            if in_string:
                current += c
                if c == string_char:
                    in_string = False
            elif c in ('"', "'"):
                in_string = True
                string_char = c
                current += c
            elif c == "[":
                depth += 1
                current += c
            elif c == "]":
                depth -= 1
                current += c
            elif c == "," and depth == 0:
                val = current.strip()
                if val:
                    items.append(_parse_toml_value(val))
                current = ""
            else:
                current += c
        val = current.strip()
        if val:
            items.append(_parse_toml_value(val))
        return items

    # Inline tables
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        result = {}
        for part in inner.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                result[k.strip()] = _parse_toml_value(v.strip())
        return result

    return s


# ── YAML Parser (minimal, for CI workflows and pre-commit) ──────────────────

def _parse_yaml_simple(text: str) -> dict:
    """Minimal YAML parser for GitHub Actions workflows and pre-commit configs."""
    result: dict = {}
    stack: list[tuple[int, dict | list]] = [(-1, result)]
    lines = text.split("\n")
    prev_key = None
    prev_indent = 0

    for line in lines:
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(line) - len(stripped)

        # Pop stack to find parent
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()

        parent = stack[-1][1]

        # List item
        if stripped.startswith("- "):
            content = stripped[2:].strip()
            if isinstance(parent, dict) and prev_key and prev_key in parent:
                target = parent[prev_key]
                if not isinstance(target, list):
                    target = []
                    parent[prev_key] = target
            elif isinstance(parent, list):
                target = parent
            else:
                target = []
                if isinstance(parent, dict) and prev_key:
                    parent[prev_key] = target

            if ":" in content and not content.startswith('"') and not content.startswith("'"):
                # Mapping inside list
                item = {}
                k, v = content.split(":", 1)
                k = k.strip()
                v = v.strip()
                if v:
                    item[k] = _parse_yaml_value(v)
                else:
                    item[k] = None
                target.append(item)
                stack.append((indent + 2, item))
                prev_key = k
            else:
                target.append(_parse_yaml_value(content))
            continue

        # Key: value
        if ":" in stripped:
            colon_pos = stripped.index(":")
            key = stripped[:colon_pos].strip().strip('"').strip("'")
            value = stripped[colon_pos + 1:].strip()

            if isinstance(parent, dict):
                if value:
                    parent[key] = _parse_yaml_value(value)
                else:
                    parent[key] = {}
                    stack.append((indent, parent[key]))
                prev_key = key
                prev_indent = indent

    return result


def _parse_yaml_value(s: str) -> Any:
    """Parse a YAML value."""
    s = s.strip()

    # Remove inline comments (not in strings)
    if not s.startswith('"') and not s.startswith("'"):
        for i, c in enumerate(s):
            if c == "#" and (i == 0 or s[i - 1] == " "):
                s = s[:i].rstrip()
                break

    if s == "true" or s == "True" or s == "yes" or s == "on":
        return True
    if s == "false" or s == "False" or s == "no" or s == "off":
        return False
    if s == "null" or s == "~" or s == "":
        return None

    # Numbers
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass

    # Strings
    if (s.startswith('"') and s.endswith('"')) or \
       (s.startswith("'") and s.endswith("'")):
        return s[1:-1]

    # Inline array [a, b, c]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1]
        if not inner.strip():
            return []
        return [_parse_yaml_value(x) for x in inner.split(",")]

    return s


# ── Data Types ──────────────────────────────────────────────────────────────

@dataclass
class ProjectConfig:
    """Extracted configuration from a single project."""
    name: str
    path: str
    python_version: Optional[str] = None
    requires_python: Optional[str] = None
    python_version_file: Optional[str] = None  # .python-version
    linter: Optional[str] = None  # ruff, flake8, pylint
    linter_config: dict = field(default_factory=dict)
    formatter: Optional[str] = None  # ruff-format, black, yapf, autopep8
    formatter_config: dict = field(default_factory=dict)
    test_runner: Optional[str] = None  # pytest, unittest, nose2, tox
    test_config: dict = field(default_factory=dict)
    type_checker: Optional[str] = None  # mypy, pyright, pytype
    type_checker_config: dict = field(default_factory=dict)
    dep_manager: Optional[str] = None  # pip, poetry, pdm, hatch, uv, pipenv
    has_lock_file: bool = False
    ci_provider: Optional[str] = None  # github-actions, gitlab-ci, etc.
    ci_python_versions: list = field(default_factory=list)
    has_pre_commit: bool = False
    pre_commit_hooks: list = field(default_factory=list)
    license_type: Optional[str] = None
    has_readme: bool = False
    has_changelog: bool = False
    has_contributing: bool = False
    build_backend: Optional[str] = None  # setuptools, hatchling, pdm-backend, poetry-core, flit
    line_length: Optional[int] = None
    target_version: Optional[str] = None  # ruff/black target-version


@dataclass
class Finding:
    """A consistency finding across projects."""
    category: str
    severity: str  # error, warning, info
    rule: str
    message: str
    details: dict = field(default_factory=dict)


@dataclass
class CategoryReport:
    """Report for a single category."""
    category: str
    status: str = "missing"  # consistent, inconsistent, missing, partial
    majority: Optional[str] = None
    distribution: dict = field(default_factory=dict)
    outliers: list = field(default_factory=list)
    findings: list = field(default_factory=list)


# ── Project Scanner ─────────────────────────────────────────────────────────

def scan_project(project_path: Path) -> Optional[ProjectConfig]:
    """Scan a single project directory and extract its configuration."""
    if not project_path.is_dir():
        return None

    # Skip hidden dirs, __pycache__, node_modules, etc.
    name = project_path.name
    if name.startswith(".") or name.startswith("_") or name in (
        "node_modules", "venv", ".venv", "env", ".env", "__pycache__",
        ".git", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
        "dist", "build", "egg-info",
    ):
        return None

    # Must have at least one Python indicator
    indicators = [
        "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
        "Pipfile", "poetry.lock", "pdm.lock", "uv.lock",
    ]
    has_indicator = any((project_path / f).exists() for f in indicators)
    # Also check for .py files in root
    if not has_indicator:
        has_indicator = any(project_path.glob("*.py"))
    if not has_indicator:
        return None

    config = ProjectConfig(name=name, path=str(project_path))

    # Parse pyproject.toml
    pyproject_path = project_path / "pyproject.toml"
    pyproject = {}
    if pyproject_path.exists():
        try:
            pyproject = _parse_toml(pyproject_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass

    # Python version
    _extract_python_version(config, project_path, pyproject)

    # Build backend
    _extract_build_backend(config, pyproject)

    # Linter
    _extract_linter(config, project_path, pyproject)

    # Formatter
    _extract_formatter(config, project_path, pyproject)

    # Test runner
    _extract_test_runner(config, project_path, pyproject)

    # Type checker
    _extract_type_checker(config, project_path, pyproject)

    # Dependency manager
    _extract_dep_manager(config, project_path, pyproject)

    # CI/CD
    _extract_ci(config, project_path)

    # Pre-commit
    _extract_pre_commit(config, project_path)

    # License
    _extract_license(config, project_path, pyproject)

    # Docs
    config.has_readme = any(
        (project_path / f).exists()
        for f in ("README.md", "README.rst", "README.txt", "README")
    )
    config.has_changelog = any(
        (project_path / f).exists()
        for f in ("CHANGELOG.md", "CHANGELOG.rst", "CHANGES.md", "CHANGES.rst", "HISTORY.md")
    )
    config.has_contributing = any(
        (project_path / f).exists()
        for f in ("CONTRIBUTING.md", "CONTRIBUTING.rst", "CONTRIBUTING")
    )

    # Line length (from linter/formatter config)
    _extract_line_length(config, project_path, pyproject)

    return config


def _extract_python_version(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Extract Python version from various sources."""
    # .python-version file
    pv_file = path / ".python-version"
    if pv_file.exists():
        try:
            ver = pv_file.read_text().strip().split("\n")[0].strip()
            config.python_version_file = ver
            config.python_version = ver
        except Exception:
            pass

    # pyproject.toml [project] requires-python
    project = pyproject.get("project", {})
    if isinstance(project, dict):
        rp = project.get("requires-python")
        if rp:
            config.requires_python = str(rp)
            if not config.python_version:
                # Extract base version from spec
                m = re.search(r'(\d+\.\d+)', str(rp))
                if m:
                    config.python_version = m.group(1)

    # setup.cfg
    setup_cfg = path / "setup.cfg"
    if setup_cfg.exists() and not config.requires_python:
        try:
            text = setup_cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'python_requires\s*=\s*(.+)', text)
            if m:
                config.requires_python = m.group(1).strip()
                if not config.python_version:
                    vm = re.search(r'(\d+\.\d+)', m.group(1))
                    if vm:
                        config.python_version = vm.group(1)
        except Exception:
            pass


def _extract_build_backend(config: ProjectConfig, pyproject: dict) -> None:
    """Extract build backend from pyproject.toml."""
    build_system = pyproject.get("build-system", {})
    if isinstance(build_system, dict):
        backend = build_system.get("build-backend", "")
        if "hatchling" in str(backend):
            config.build_backend = "hatchling"
        elif "poetry" in str(backend):
            config.build_backend = "poetry-core"
        elif "pdm" in str(backend):
            config.build_backend = "pdm-backend"
        elif "flit" in str(backend):
            config.build_backend = "flit-core"
        elif "setuptools" in str(backend):
            config.build_backend = "setuptools"
        elif "maturin" in str(backend):
            config.build_backend = "maturin"
        elif backend:
            config.build_backend = str(backend)


def _extract_linter(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Detect which linter(s) a project uses."""
    # Ruff
    if (path / "ruff.toml").exists() or (path / ".ruff.toml").exists():
        config.linter = "ruff"
        return
    tool = pyproject.get("tool", {})
    if isinstance(tool, dict) and "ruff" in tool:
        config.linter = "ruff"
        return

    # Flake8
    if (path / ".flake8").exists() or (path / "setup.cfg").exists():
        if (path / ".flake8").exists():
            config.linter = "flake8"
            return
        try:
            text = (path / "setup.cfg").read_text(encoding="utf-8", errors="replace")
            if "[flake8]" in text:
                config.linter = "flake8"
                return
        except Exception:
            pass

    # Pylint
    if (path / ".pylintrc").exists() or (path / "pylintrc").exists():
        config.linter = "pylint"
        return
    if isinstance(tool, dict) and "pylint" in tool:
        config.linter = "pylint"
        return

    # Check pre-commit or CI for linter usage
    # (will be detected via pre-commit hooks too)


def _extract_formatter(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Detect which formatter a project uses."""
    tool = pyproject.get("tool", {})

    # Ruff format
    if isinstance(tool, dict):
        ruff_conf = tool.get("ruff", {})
        if isinstance(ruff_conf, dict):
            if "format" in ruff_conf:
                config.formatter = "ruff-format"
                return

    # Check ruff.toml for [format] section
    for ruff_file in ("ruff.toml", ".ruff.toml"):
        rf = path / ruff_file
        if rf.exists():
            try:
                text = rf.read_text(encoding="utf-8", errors="replace")
                if "[format]" in text:
                    config.formatter = "ruff-format"
                    return
            except Exception:
                pass

    # Black
    if isinstance(tool, dict) and "black" in tool:
        config.formatter = "black"
        return
    if (path / ".black.toml").exists():
        config.formatter = "black"
        return

    # YAPF
    if (path / ".style.yapf").exists():
        config.formatter = "yapf"
        return
    if isinstance(tool, dict) and "yapf" in tool:
        config.formatter = "yapf"
        return

    # autopep8
    if isinstance(tool, dict) and "autopep8" in tool:
        config.formatter = "autopep8"
        return

    # If linter is ruff and format section not found, still might use ruff format
    # Check if ruff is in dev deps
    if config.linter == "ruff":
        # ruff may be used as formatter without explicit [format] config
        pass


def _extract_test_runner(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Detect test runner configuration."""
    tool = pyproject.get("tool", {})

    # pytest
    if isinstance(tool, dict) and "pytest" in tool:
        config.test_runner = "pytest"
        ini = tool.get("pytest", {}).get("ini_options", {})
        if isinstance(ini, dict):
            config.test_config = {k: v for k, v in ini.items() if k in (
                "minversion", "testpaths", "addopts", "markers"
            )}
        return

    if (path / "pytest.ini").exists() or (path / "conftest.py").exists():
        config.test_runner = "pytest"
        return

    if (path / "setup.cfg").exists():
        try:
            text = (path / "setup.cfg").read_text(encoding="utf-8", errors="replace")
            if "[tool:pytest]" in text:
                config.test_runner = "pytest"
                return
        except Exception:
            pass

    # tox
    if (path / "tox.ini").exists():
        config.test_runner = "tox"
        return

    # nox
    if (path / "noxfile.py").exists():
        config.test_runner = "nox"
        return

    # Check for test directory
    if (path / "tests").is_dir() or (path / "test").is_dir():
        # Default assumption: pytest (most common)
        config.test_runner = "pytest"


def _extract_type_checker(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Detect type checker configuration."""
    tool = pyproject.get("tool", {})

    # mypy
    if isinstance(tool, dict) and "mypy" in tool:
        config.type_checker = "mypy"
        mypy_conf = tool.get("mypy", {})
        if isinstance(mypy_conf, dict):
            config.type_checker_config = {
                k: v for k, v in mypy_conf.items()
                if k in ("strict", "python_version", "warn_return_any",
                         "disallow_untyped_defs", "check_untyped_defs")
            }
        return

    if (path / "mypy.ini").exists() or (path / ".mypy.ini").exists():
        config.type_checker = "mypy"
        return

    if (path / "setup.cfg").exists():
        try:
            text = (path / "setup.cfg").read_text(encoding="utf-8", errors="replace")
            if "[mypy]" in text:
                config.type_checker = "mypy"
                return
        except Exception:
            pass

    # pyright
    if isinstance(tool, dict) and "pyright" in tool:
        config.type_checker = "pyright"
        return
    if (path / "pyrightconfig.json").exists():
        config.type_checker = "pyright"
        return

    # pytype
    if isinstance(tool, dict) and "pytype" in tool:
        config.type_checker = "pytype"
        return


def _extract_dep_manager(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Detect dependency management approach."""
    # Poetry
    if (path / "poetry.lock").exists():
        config.dep_manager = "poetry"
        config.has_lock_file = True
        return
    tool = pyproject.get("tool", {})
    if isinstance(tool, dict) and "poetry" in tool:
        config.dep_manager = "poetry"
        return

    # PDM
    if (path / "pdm.lock").exists():
        config.dep_manager = "pdm"
        config.has_lock_file = True
        return
    if isinstance(tool, dict) and "pdm" in tool:
        config.dep_manager = "pdm"
        return

    # uv
    if (path / "uv.lock").exists():
        config.dep_manager = "uv"
        config.has_lock_file = True
        return

    # Pipenv
    if (path / "Pipfile").exists():
        config.dep_manager = "pipenv"
        config.has_lock_file = (path / "Pipfile.lock").exists()
        return

    # Hatch
    if isinstance(tool, dict) and "hatch" in tool:
        config.dep_manager = "hatch"
        return
    if config.build_backend == "hatchling":
        config.dep_manager = "hatch"
        return

    # pip (requirements.txt)
    if (path / "requirements.txt").exists():
        config.dep_manager = "pip"
        return

    # PEP 621 without specific tool
    project = pyproject.get("project", {})
    if isinstance(project, dict) and "dependencies" in project:
        config.dep_manager = "pip"
        return


def _extract_ci(config: ProjectConfig, path: Path) -> None:
    """Detect CI/CD configuration."""
    # GitHub Actions
    workflows_dir = path / ".github" / "workflows"
    if workflows_dir.is_dir():
        config.ci_provider = "github-actions"
        config.ci_python_versions = []
        for wf in workflows_dir.glob("*.yml"):
            try:
                text = wf.read_text(encoding="utf-8", errors="replace")
                # Extract python-version from matrix
                versions = re.findall(
                    r'python-version:\s*\[([^\]]+)\]', text
                )
                for v_list in versions:
                    for v in v_list.split(","):
                        v = v.strip().strip("'\"")
                        if v and v not in config.ci_python_versions:
                            config.ci_python_versions.append(v)
                # Single python-version
                singles = re.findall(
                    r'python-version:\s*["\']?(\d+\.\d+(?:\.\d+)?)["\']?', text
                )
                for v in singles:
                    if v not in config.ci_python_versions:
                        config.ci_python_versions.append(v)
            except Exception:
                pass
        # Also check for .yaml extension
        for wf in workflows_dir.glob("*.yaml"):
            try:
                text = wf.read_text(encoding="utf-8", errors="replace")
                versions = re.findall(r'python-version:\s*\[([^\]]+)\]', text)
                for v_list in versions:
                    for v in v_list.split(","):
                        v = v.strip().strip("'\"")
                        if v and v not in config.ci_python_versions:
                            config.ci_python_versions.append(v)
            except Exception:
                pass
        return

    # GitLab CI
    if (path / ".gitlab-ci.yml").exists():
        config.ci_provider = "gitlab-ci"
        return

    # CircleCI
    if (path / ".circleci" / "config.yml").exists():
        config.ci_provider = "circleci"
        return

    # Travis
    if (path / ".travis.yml").exists():
        config.ci_provider = "travis"
        return


def _extract_pre_commit(config: ProjectConfig, path: Path) -> None:
    """Detect pre-commit configuration."""
    pc_file = path / ".pre-commit-config.yaml"
    if not pc_file.exists():
        return

    config.has_pre_commit = True
    try:
        text = pc_file.read_text(encoding="utf-8", errors="replace")
        # Extract repo URLs and hook ids
        repos = re.findall(r'repo:\s*(.+)', text)
        hooks = re.findall(r'-\s*id:\s*(.+)', text)
        config.pre_commit_hooks = [h.strip() for h in hooks]
    except Exception:
        pass


def _extract_license(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Detect license type."""
    # Check pyproject.toml
    project = pyproject.get("project", {})
    if isinstance(project, dict):
        lic = project.get("license")
        if isinstance(lic, dict):
            config.license_type = lic.get("text") or lic.get("file")
        elif isinstance(lic, str):
            config.license_type = lic
        # PEP 639
        lic_expr = project.get("license-expression")
        if lic_expr:
            config.license_type = str(lic_expr)

    # Check LICENSE file
    if not config.license_type:
        for f in ("LICENSE", "LICENSE.md", "LICENSE.txt", "LICENCE", "COPYING"):
            lf = path / f
            if lf.exists():
                try:
                    text = lf.read_text(encoding="utf-8", errors="replace")[:500]
                    if "MIT" in text:
                        config.license_type = "MIT"
                    elif "Apache" in text:
                        config.license_type = "Apache-2.0"
                    elif "BSD" in text:
                        config.license_type = "BSD"
                    elif "GPL" in text or "GNU" in text:
                        if "v3" in text or "3" in text:
                            config.license_type = "GPL-3.0"
                        elif "v2" in text or "2" in text:
                            config.license_type = "GPL-2.0"
                        else:
                            config.license_type = "GPL"
                    elif "ISC" in text:
                        config.license_type = "ISC"
                    elif "Unlicense" in text:
                        config.license_type = "Unlicense"
                    else:
                        config.license_type = "unknown"
                except Exception:
                    config.license_type = "unknown"
                break


def _extract_line_length(config: ProjectConfig, path: Path, pyproject: dict) -> None:
    """Extract configured line length."""
    tool = pyproject.get("tool", {})
    if not isinstance(tool, dict):
        return

    # Ruff
    ruff = tool.get("ruff", {})
    if isinstance(ruff, dict):
        ll = ruff.get("line-length")
        if ll:
            try:
                config.line_length = int(ll)
                return
            except (ValueError, TypeError):
                pass

    # Black
    black = tool.get("black", {})
    if isinstance(black, dict):
        ll = black.get("line-length")
        if ll:
            try:
                config.line_length = int(ll)
                return
            except (ValueError, TypeError):
                pass

    # Check ruff.toml
    for rf in ("ruff.toml", ".ruff.toml"):
        rp = path / rf
        if rp.exists():
            try:
                text = rp.read_text(encoding="utf-8", errors="replace")
                m = re.search(r'line-length\s*=\s*(\d+)', text)
                if m:
                    config.line_length = int(m.group(1))
                    return
            except Exception:
                pass

    # .flake8
    flake8 = path / ".flake8"
    if flake8.exists():
        try:
            text = flake8.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'max-line-length\s*=\s*(\d+)', text)
            if m:
                config.line_length = int(m.group(1))
                return
        except Exception:
            pass


# ── Consistency Analysis ────────────────────────────────────────────────────

def analyze_consistency(projects: list[ProjectConfig]) -> tuple[list[CategoryReport], list[Finding]]:
    """Analyze consistency across all scanned projects."""
    reports = []
    findings = []
    n = len(projects)
    if n < 2:
        return reports, findings

    # 1. Python Version
    reports.append(_analyze_category(
        "python-version",
        [(p.name, p.python_version) for p in projects],
        "Different Python versions across projects indicate version drift."
    ))

    # 2. Linter
    reports.append(_analyze_category(
        "linter",
        [(p.name, p.linter) for p in projects],
        "Mixed linters create inconsistent code style enforcement."
    ))

    # 3. Formatter
    reports.append(_analyze_category(
        "formatter",
        [(p.name, p.formatter) for p in projects],
        "Inconsistent formatters cause style conflicts."
    ))

    # 4. Test Runner
    reports.append(_analyze_category(
        "test-runner",
        [(p.name, p.test_runner) for p in projects],
        "Different test runners complicate developer workflow."
    ))

    # 5. Type Checker
    reports.append(_analyze_category(
        "type-checker",
        [(p.name, p.type_checker) for p in projects],
        "Inconsistent type checking across projects."
    ))

    # 6. Dependency Manager
    reports.append(_analyze_category(
        "dep-manager",
        [(p.name, p.dep_manager) for p in projects],
        "Mixed dependency managers complicate developer onboarding."
    ))

    # 7. Build Backend
    reports.append(_analyze_category(
        "build-backend",
        [(p.name, p.build_backend) for p in projects],
        "Different build backends require different packaging knowledge."
    ))

    # 8. CI Provider
    reports.append(_analyze_category(
        "ci-provider",
        [(p.name, p.ci_provider) for p in projects],
        "Projects should use a consistent CI provider."
    ))

    # 9. License
    reports.append(_analyze_category(
        "license",
        [(p.name, p.license_type) for p in projects],
        "Mixed licenses cause legal complexity."
    ))

    # 10. Line Length
    ll_data = [(p.name, str(p.line_length) if p.line_length else None) for p in projects]
    reports.append(_analyze_category(
        "line-length",
        ll_data,
        "Inconsistent line lengths cause formatting churn when switching projects."
    ))

    # Additional findings

    # Pre-commit adoption
    with_pc = [p.name for p in projects if p.has_pre_commit]
    without_pc = [p.name for p in projects if not p.has_pre_commit]
    if with_pc and without_pc:
        ratio = len(with_pc) / n
        if ratio >= 0.5:
            findings.append(Finding(
                category="pre-commit",
                severity="warning",
                rule="partial-adoption",
                message=f"Pre-commit hooks in {len(with_pc)}/{n} projects. "
                        f"Missing: {', '.join(without_pc[:5])}{'...' if len(without_pc) > 5 else ''}",
                details={"adopted": with_pc, "missing": without_pc},
            ))

    # CI coverage
    with_ci = [p.name for p in projects if p.ci_provider]
    without_ci = [p.name for p in projects if not p.ci_provider]
    if without_ci and with_ci:
        findings.append(Finding(
            category="ci",
            severity="warning" if len(without_ci) <= n // 3 else "error",
            rule="missing-ci",
            message=f"No CI configuration in {len(without_ci)}/{n} projects: "
                    f"{', '.join(without_ci[:5])}{'...' if len(without_ci) > 5 else ''}",
            details={"missing": without_ci},
        ))

    # README coverage
    without_readme = [p.name for p in projects if not p.has_readme]
    if without_readme:
        findings.append(Finding(
            category="docs",
            severity="warning",
            rule="missing-readme",
            message=f"No README in {len(without_readme)}/{n} projects: "
                    f"{', '.join(without_readme[:5])}{'...' if len(without_readme) > 5 else ''}",
            details={"missing": without_readme},
        ))

    # Lock file adoption
    with_lock = [p.name for p in projects if p.has_lock_file]
    without_lock = [p.name for p in projects if p.dep_manager and not p.has_lock_file]
    if with_lock and without_lock:
        findings.append(Finding(
            category="dependencies",
            severity="info",
            rule="partial-lockfiles",
            message=f"Lock files in {len(with_lock)}/{n} projects. "
                    f"Missing: {', '.join(without_lock[:5])}{'...' if len(without_lock) > 5 else ''}",
            details={"with": with_lock, "without": without_lock},
        ))

    # Requires-python consistency
    rp_values = {}
    for p in projects:
        if p.requires_python:
            rp_values.setdefault(p.requires_python, []).append(p.name)
    if len(rp_values) > 1:
        majority_rp = max(rp_values, key=lambda k: len(rp_values[k]))
        for rp, names in rp_values.items():
            if rp != majority_rp:
                findings.append(Finding(
                    category="python-version",
                    severity="warning",
                    rule="requires-python-drift",
                    message=f"requires-python '{rp}' in {', '.join(names)} differs from majority '{majority_rp}'",
                    details={"requires_python": rp, "majority": majority_rp, "projects": names},
                ))

    # Collect findings from category reports
    for report in reports:
        findings.extend(report.findings)

    return reports, findings


def _analyze_category(
    category: str,
    data: list[tuple[str, Optional[str]]],
    description: str,
) -> CategoryReport:
    """Analyze a single category for consistency."""
    report = CategoryReport(category=category)
    n = len(data)

    # Build distribution
    values: dict[str, list[str]] = {}
    none_projects = []
    for name, value in data:
        if value is None:
            none_projects.append(name)
        else:
            values.setdefault(value, []).append(name)

    report.distribution = {k: len(v) for k, v in values.items()}

    if not values:
        report.status = "missing"
        return report

    # Find majority
    majority_value = max(values, key=lambda k: len(values[k]))
    majority_count = len(values[majority_value])
    report.majority = majority_value

    if len(values) == 1 and not none_projects:
        report.status = "consistent"
    elif len(values) == 1 and none_projects:
        report.status = "partial"
        report.outliers = none_projects
        if len(none_projects) > n // 3:
            report.findings.append(Finding(
                category=category,
                severity="info",
                rule=f"{category}-partial-adoption",
                message=f"{category}: {majority_value} in {majority_count}/{n} projects. "
                        f"Not configured: {', '.join(none_projects[:5])}{'...' if len(none_projects) > 5 else ''}",
                details={"majority": majority_value, "unconfigured": none_projects},
            ))
    else:
        report.status = "inconsistent"
        # Find outliers (not in majority)
        for value, names in values.items():
            if value != majority_value:
                report.outliers.extend(names)
                sev = "warning" if len(names) <= n // 3 else "error"
                report.findings.append(Finding(
                    category=category,
                    severity=sev,
                    rule=f"{category}-inconsistency",
                    message=f"{category}: {', '.join(names)} use '{value}' vs majority '{majority_value}' ({majority_count}/{n})",
                    details={
                        "outlier_value": value,
                        "outlier_projects": names,
                        "majority_value": majority_value,
                        "majority_count": majority_count,
                    },
                ))

    return report


# ── Scoring ─────────────────────────────────────────────────────────────────

def calculate_score(reports: list[CategoryReport], findings: list[Finding], n_projects: int) -> int:
    """Calculate consistency score 0-100."""
    if n_projects < 2:
        return 100

    total_categories = len(reports)
    if total_categories == 0:
        return 100

    # Category scores
    category_score = 0
    for report in reports:
        if report.status == "consistent":
            category_score += 1.0
        elif report.status == "partial":
            # Partial gets partial credit
            total = sum(report.distribution.values())
            if total > 0:
                category_score += total / n_projects * 0.8
            else:
                category_score += 0.5
        elif report.status == "missing":
            category_score += 0.5  # Neutral — not configured anywhere
        elif report.status == "inconsistent":
            # Score based on how dominant the majority is
            if report.distribution:
                majority_count = max(report.distribution.values())
                category_score += (majority_count / n_projects) * 0.5

    base_score = (category_score / total_categories) * 100

    # Deductions for additional findings
    deductions = 0
    for f in findings:
        if f.rule.endswith("-inconsistency"):
            continue  # Already accounted for in category scores
        if f.severity == "error":
            deductions += 5
        elif f.severity == "warning":
            deductions += 3
        elif f.severity == "info":
            deductions += 1

    return max(0, min(100, int(base_score - deductions)))


def score_to_grade(score: int) -> str:
    """Convert score to letter grade."""
    if score >= 97:
        return "A+"
    if score >= 93:
        return "A"
    if score >= 90:
        return "A-"
    if score >= 87:
        return "B+"
    if score >= 83:
        return "B"
    if score >= 80:
        return "B-"
    if score >= 77:
        return "C+"
    if score >= 73:
        return "C"
    if score >= 70:
        return "C-"
    if score >= 67:
        return "D+"
    if score >= 63:
        return "D"
    if score >= 60:
        return "D-"
    return "F"


# ── Output Formatting ──────────────────────────────────────────────────────

SEVERITY_COLORS = {
    "error": "\033[91m",
    "warning": "\033[93m",
    "info": "\033[96m",
}
SEVERITY_ICONS = {
    "error": "✗",
    "warning": "⚠",
    "info": "ℹ",
}
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
CYAN = "\033[96m"


def format_output(
    projects: list[ProjectConfig],
    reports: list[CategoryReport],
    findings: list[Finding],
    score: int,
    grade: str,
    verbose: bool = False,
    no_color: bool = False,
) -> str:
    """Format the consistency report for terminal output."""
    lines = []

    if no_color:
        b, r, d, g, red, y, c = "", "", "", "", "", "", ""
        sc = {"error": "", "warning": "", "info": ""}
    else:
        b, r, d, g, red, y, c = BOLD, RESET, DIM, GREEN, RED, YELLOW, CYAN
        sc = SEVERITY_COLORS

    # Header
    lines.append("")
    lines.append(f"{b}projectsync{r} — Multi-Project Configuration Consistency")
    lines.append(f"{d}{'─' * 60}{r}")
    lines.append(f"Scanned {b}{len(projects)}{r} projects")
    lines.append("")

    # Project table
    if verbose:
        lines.append(f"{b}Projects:{r}")
        for p in projects:
            parts = [p.name]
            if p.python_version:
                parts.append(f"py{p.python_version}")
            if p.linter:
                parts.append(p.linter)
            if p.formatter:
                parts.append(p.formatter)
            if p.dep_manager:
                parts.append(p.dep_manager)
            if p.type_checker:
                parts.append(p.type_checker)
            lines.append(f"  {parts[0]:20s} {d}│{r} {', '.join(parts[1:])}")
        lines.append("")

    # Category consistency matrix
    lines.append(f"{b}Consistency Matrix:{r}")
    for report in reports:
        cat = report.category
        status = report.status

        if status == "consistent":
            icon = f"{g}✓{r}"
            desc = f"{report.majority}"
        elif status == "partial":
            icon = f"{y}◐{r}"
            dist_str = ", ".join(f"{k}: {v}" for k, v in report.distribution.items())
            unconfigured = len(projects) - sum(report.distribution.values())
            desc = f"{dist_str}"
            if unconfigured > 0:
                desc += f" {d}(+{unconfigured} unconfigured){r}"
        elif status == "inconsistent":
            icon = f"{red}✗{r}"
            dist_str = ", ".join(f"{k}: {v}" for k, v in sorted(
                report.distribution.items(), key=lambda x: -x[1]
            ))
            desc = dist_str
        else:  # missing
            icon = f"{d}–{r}"
            desc = f"{d}not configured{r}"

        lines.append(f"  {icon} {cat:20s} {desc}")

    lines.append("")

    # Findings
    if findings:
        # Deduplicate (category reports add findings that also get collected)
        seen = set()
        unique_findings = []
        for f in findings:
            key = (f.category, f.rule, f.message)
            if key not in seen:
                seen.add(key)
                unique_findings.append(f)

        errors = [f for f in unique_findings if f.severity == "error"]
        warnings = [f for f in unique_findings if f.severity == "warning"]
        infos = [f for f in unique_findings if f.severity == "info"]

        lines.append(f"{b}Findings:{r}")
        for f in errors + warnings + infos:
            color = sc.get(f.severity, "")
            icon = SEVERITY_ICONS.get(f.severity, "?")
            if no_color:
                lines.append(f"  {icon} [{f.severity.upper()}] {f.message}")
            else:
                lines.append(f"  {color}{icon}{r} {color}[{f.severity.upper()}]{r} {f.message}")

        lines.append("")
        lines.append(
            f"  {red if not no_color else ''}{len(errors)} error(s){r if not no_color else ''}, "
            f"{y if not no_color else ''}{len(warnings)} warning(s){r if not no_color else ''}, "
            f"{c if not no_color else ''}{len(infos)} info(s){r if not no_color else ''}"
        )
    else:
        lines.append(f"{g}No inconsistencies found!{r}")

    lines.append("")

    # Grade
    grade_color = g if score >= 80 else (y if score >= 60 else red)
    if no_color:
        grade_color = ""
    lines.append(f"{b}Consistency Grade: {grade_color}{grade}{r} ({score}/100)")
    lines.append("")

    return "\n".join(lines)


def format_json(
    projects: list[ProjectConfig],
    reports: list[CategoryReport],
    findings: list[Finding],
    score: int,
    grade: str,
) -> str:
    """Format output as JSON."""
    # Deduplicate findings
    seen = set()
    unique_findings = []
    for f in findings:
        key = (f.category, f.rule, f.message)
        if key not in seen:
            seen.add(key)
            unique_findings.append(f)

    data = {
        "version": __version__,
        "projects": len(projects),
        "score": score,
        "grade": grade,
        "categories": [
            {
                "category": r.category,
                "status": r.status,
                "majority": r.majority,
                "distribution": r.distribution,
                "outliers": r.outliers,
            }
            for r in reports
        ],
        "findings": [
            {
                "category": f.category,
                "severity": f.severity,
                "rule": f.rule,
                "message": f.message,
                "details": f.details,
            }
            for f in unique_findings
        ],
        "project_configs": [
            {
                "name": p.name,
                "path": p.path,
                "python_version": p.python_version,
                "requires_python": p.requires_python,
                "linter": p.linter,
                "formatter": p.formatter,
                "test_runner": p.test_runner,
                "type_checker": p.type_checker,
                "dep_manager": p.dep_manager,
                "has_lock_file": p.has_lock_file,
                "build_backend": p.build_backend,
                "ci_provider": p.ci_provider,
                "has_pre_commit": p.has_pre_commit,
                "license": p.license_type,
                "line_length": p.line_length,
                "has_readme": p.has_readme,
            }
            for p in projects
        ],
    }
    return json.dumps(data, indent=2)


# ── CLI ─────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="projectsync",
        description="Multi-Project Configuration Consistency Checker",
        epilog="Example: projectsync ~/code/  or  projectsync proj1/ proj2/ proj3/",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=["."],
        help="Directories containing projects, or individual project paths. "
             "Default: current directory (scans subdirectories).",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Output as JSON.",
    )
    parser.add_argument(
        "--check", metavar="GRADE",
        help="CI mode: exit 1 if grade below GRADE (e.g., --check B).",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Show detailed project configurations.",
    )
    parser.add_argument(
        "--no-color", action="store_true",
        help="Disable color output.",
    )
    parser.add_argument(
        "--category", "-c", action="append",
        help="Filter to specific categories (repeatable).",
    )
    parser.add_argument(
        "--list-projects", action="store_true",
        help="Just list detected projects and exit.",
    )
    parser.add_argument(
        "--version", action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


GRADE_ORDER = ["F", "D-", "D", "D+", "C-", "C", "C+", "B-", "B", "B+", "A-", "A", "A+"]


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    # Resolve paths and find projects
    projects: list[ProjectConfig] = []
    seen_paths: set[str] = set()

    for path_str in args.paths:
        path = Path(path_str).resolve()
        if not path.exists():
            print(f"Error: path '{path_str}' does not exist.", file=sys.stderr)
            return 2

        if not path.is_dir():
            print(f"Error: '{path_str}' is not a directory.", file=sys.stderr)
            return 2

        # Check if path itself is a project
        p = scan_project(path)
        if p and str(path) not in seen_paths:
            projects.append(p)
            seen_paths.add(str(path))
        else:
            # Scan subdirectories
            for child in sorted(path.iterdir()):
                if child.is_dir() and str(child) not in seen_paths:
                    p = scan_project(child)
                    if p:
                        projects.append(p)
                        seen_paths.add(str(child))

    if not projects:
        print("No Python projects found in the specified paths.", file=sys.stderr)
        return 2

    # List projects mode
    if args.list_projects:
        for p in projects:
            print(f"{p.name:30s} {p.path}")
        return 0

    if len(projects) < 2:
        print(f"Only 1 project found ({projects[0].name}). Need at least 2 to check consistency.", file=sys.stderr)
        return 2

    # Analyze
    reports, findings = analyze_consistency(projects)

    # Filter categories
    if args.category:
        cats = set(args.category)
        reports = [r for r in reports if r.category in cats]
        findings = [f for f in findings if f.category in cats]

    # Score
    score = calculate_score(reports, findings, len(projects))
    grade = score_to_grade(score)

    # Output
    if args.json:
        print(format_json(projects, reports, findings, score, grade))
    else:
        no_color = args.no_color or not sys.stdout.isatty()
        print(format_output(projects, reports, findings, score, grade, args.verbose, no_color))

    # CI mode
    if args.check:
        threshold = args.check.upper()
        if threshold not in GRADE_ORDER:
            print(f"Error: invalid grade '{args.check}'. Use one of: {', '.join(GRADE_ORDER)}", file=sys.stderr)
            return 2
        if GRADE_ORDER.index(grade) < GRADE_ORDER.index(threshold):
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
