# SPDX-License-Identifier: Apache-2.0
"""A stand-in for taskbridge.Session backed by a local directory."""

from __future__ import annotations

import asyncio
import os
from typing import Any


class FakeSession:
  """Implements the few Session calls the tools use, on a local folder."""

  def __init__(self, workdir: str):
    self.workdir = workdir
    self.logs: list[str] = []

  async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        "bash", "-c", command, cwd=self.workdir,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout_sec)
    return {"exit_code": proc.returncode, "output": out.decode("utf-8", "replace")}

  async def read_file(self, path: str) -> bytes:
    full = path if os.path.isabs(path) else os.path.join(self.workdir, path)
    with open(full, "rb") as f:
      return f.read()

  async def log(self, text: str) -> None:
    self.logs.append(text)
