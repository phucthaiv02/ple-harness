# SPDX-License-Identifier: Apache-2.0
"""Finds task INPUT files under $DEV_TASKS_DIR for the unit tests.

Allow-list, not deny-list: only files under `environment/files/` or
`environment/filesystem/` (where a task's input files live) are returned, and
anything on a path with a grader-like component is refused. `environment/tools/`
holds MCP server code and fixtures, some deliberately corrupt, so it is skipped.
Tests, solutions, verifiers and graders are never read. Not task-specific: it
matches by file extension only.
"""

from __future__ import annotations

import os

ALLOWED = ("environment", ("files", "filesystem"))  # <parent>/<one of these>
FORBIDDEN = {"tests", "test", "solution", "solutions", "verifier", "verifiers",
             "grader", "graders", "reference", "references", "expected"}
MAX_BYTES = 10_000_000


def dev_tasks_dir() -> str | None:
  """The folder named by DEV_TASKS_DIR, or None when unset or missing."""
  path = os.environ.get("DEV_TASKS_DIR")
  return path if path and os.path.isdir(os.path.expanduser(path)) else None


def input_files(ext: str, limit: int = 3) -> list[str]:
  """Up to `limit` input files with extension `ext`, smallest first."""
  root = dev_tasks_dir()
  if root is None:
    return []
  root = os.path.expanduser(root)
  found = []
  for dirpath, dirnames, filenames in os.walk(root):
    parts = os.path.relpath(dirpath, root).split(os.sep)
    dirnames[:] = [d for d in dirnames if d.lower() not in FORBIDDEN]
    parent, children = ALLOWED
    inside = any(a == parent and b in children for a, b in zip(parts, parts[1:]))
    if not inside or set(parts) & FORBIDDEN:
      continue
    for name in filenames:
      path = os.path.join(dirpath, name)
      if name.lower().endswith(ext) and 0 < os.path.getsize(path) <= MAX_BYTES:
        found.append(path)
  found.sort(key=os.path.getsize)
  return found[:limit]
