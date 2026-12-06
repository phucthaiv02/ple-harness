# SPDX-License-Identifier: Apache-2.0
"""A forced verification round before the agent may finish (`VERIFY=on`).

Evidence for it (dev runs, see the lab notebook): every run ended with "all checks
pass", but its checks compared its own files with its own model, so a wrong model
passed, and reported numbers disagreed with an independent re-analysis.

The round is a prompt appended to the SAME conversation (so the agent still knows
its files and scripts) that asks it to act as a reviewer who assumes there are
errors: rebuild the requirement list, recompute each hard constraint with new code
from the delivered files, cross-check key numbers another way, check units and
agreement between files, and fix what fails. Generic: it names no task, no grader
and no document. A fresh-context verifier is a separate, later experiment.

Pure functions only, so they are unit-tested without a model. No dependencies.
NOTE: written without being run.
"""

from __future__ import annotations

import re

PASS_MARK = "VERIFY RESULT: PASS"

VERIFY_PROMPT = """Before you finish, change role. You are now an independent reviewer who assumes the work still contains \
errors. Do not trust your earlier calculations, your scripts' printed "OK" lines or your own summary: checks that \
compare your files with your own model prove nothing. About {minutes} minutes are left for this review.

Do all of this in code, from the delivered files (open them again; do not reuse variables or models from earlier \
scripts):
1. Requirements. Re-read the task text and list every requirement and hard constraint it states or points to: limits, \
caps, code or standard requirements, and the exact paths, file names, sheet names and columns. Check the project \
documents it refers to for requirements you missed. Save the list in /tmp/verify/requirements.md.
2. Constraint table. For each hard constraint, recompute the demand and the limit with new code written now, using the \
values in the delivered files. Print a table: constraint | computed value | limit | PASS or FAIL. A row you did not \
recompute is not PASS.
3. Cross-check the three most important numbers by a different method (a simpler model, equilibrium, a sum of parts, a \
hand estimate) and state the tolerance you accept.
4. Sanity. Check the units and the order of magnitude of every reported quantity. Check that the same quantity is \
identical in every deliverable and in your final message, that totals equal the sum of their parts, and that costs and \
quantities are recomputed from the schedule you delivered.
5. Format. Check each deliverable's exact location, name and format{tool_hint}.

If any row fails or disagrees, fix the deliverables, regenerate everything that depends on them, and run the table \
again. Answer with the final table, what you changed, and as the last line exactly `{pass_mark}` (every row passes after \
your fixes) or `VERIFY RESULT: ISSUES REMAIN: <list>`."""

TOOL_HINT = " (call check_deliverables with every required path)"


def build_prompt(minutes: float, has_tools: bool) -> str:
  """The reviewer prompt, with the minutes left and the tool hint filled in."""
  return VERIFY_PROMPT.format(
      minutes=max(1, int(minutes)),
      tool_hint=TOOL_HINT if has_tools else "",
      pass_mark=PASS_MARK,
  )


def passed(text: str) -> bool:
  """Whether a reviewer answer ends with the PASS line (the last such line wins)."""
  marks = re.findall(r"VERIFY RESULT:\s*(PASS|ISSUES REMAIN)", text or "")
  return bool(marks) and marks[-1] == "PASS"


def next_step(
    verifying: bool,
    answer: str,
    rounds_done: int,
    rounds_max: int,
    seconds_left: float | None,
    min_left_sec: float,
) -> str:
  """Decides what to do when the agent answers without calling a tool.

  Args:
    verifying: Whether that answer ended a verification round.
    answer: The agent's answer text.
    rounds_done: Rounds already started.
    rounds_max: Rounds allowed (0 turns the stage off).
    seconds_left: Time left on the task, or None when untimed.
    min_left_sec: Least time left that still allows another round.

  Returns:
    "verify" to start another round, or "finish" to end the task.
  """
  if rounds_done >= rounds_max:
    return "finish"
  if seconds_left is not None and seconds_left < min_left_sec:
    return "finish"
  if verifying and passed(answer):
    return "finish"
  return "verify"
