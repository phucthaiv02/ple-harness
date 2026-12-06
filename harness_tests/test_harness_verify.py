# SPDX-License-Identifier: Apache-2.0
"""Unit tests for harness_verify.py (pure functions). NOT RUN on the laptop."""

from __future__ import annotations

import unittest

import harness_verify as hv


class PassedTests(unittest.TestCase):

  def test_pass_line(self):
    self.assertTrue(hv.passed("table...\nVERIFY RESULT: PASS"))

  def test_issues_line(self):
    self.assertFalse(hv.passed("x\nVERIFY RESULT: ISSUES REMAIN: cost cap"))

  def test_no_line(self):
    self.assertFalse(hv.passed("all good"))
    self.assertFalse(hv.passed(""))

  def test_last_mark_wins(self):
    text = "VERIFY RESULT: ISSUES REMAIN: a\n...fixed...\nVERIFY RESULT: PASS"
    self.assertTrue(hv.passed(text))
    text = "VERIFY RESULT: PASS\nbut then I found\nVERIFY RESULT: ISSUES REMAIN: b"
    self.assertFalse(hv.passed(text))


class NextStepTests(unittest.TestCase):

  def step(self, verifying, answer="done", done=0, max_rounds=2, left: float | None = 7200.0, min_left=2700.0):
    return hv.next_step(verifying, answer, done, max_rounds, left, min_left)

  def test_first_answer_starts_review(self):
    self.assertEqual(self.step(False), "verify")

  def test_stage_off(self):
    self.assertEqual(self.step(False, max_rounds=0), "finish")

  def test_pass_ends(self):
    self.assertEqual(self.step(True, "VERIFY RESULT: PASS", done=1), "finish")

  def test_issues_start_another_round(self):
    self.assertEqual(self.step(True, "VERIFY RESULT: ISSUES REMAIN: x", done=1), "verify")

  def test_rounds_exhausted(self):
    self.assertEqual(self.step(True, "VERIFY RESULT: ISSUES REMAIN: x", done=2), "finish")

  def test_not_enough_time(self):
    self.assertEqual(self.step(False, left=1000.0), "finish")
    self.assertEqual(self.step(True, "VERIFY RESULT: ISSUES REMAIN: x", done=1, left=1000.0), "finish")

  def test_untimed_task(self):
    self.assertEqual(self.step(False, left=None), "verify")


class PromptTests(unittest.TestCase):

  def test_prompt_fields(self):
    p = hv.build_prompt(95.7, True)
    self.assertIn("About 95 minutes", p)
    self.assertIn("check_deliverables", p)
    self.assertIn(hv.PASS_MARK, p)
    self.assertNotIn("{", p)

  def test_prompt_without_tools(self):
    p = hv.build_prompt(0, False)
    self.assertIn("About 1 minutes", p)
    self.assertNotIn("check_deliverables", p)
    self.assertNotIn("{", p)

  def test_prompt_is_generic(self):
    p = hv.build_prompt(60, True).lower()
    for word in ("wind", "seismic", "diaphragm", "ifc", "grader"):
      self.assertNotIn(word, p)


if __name__ == "__main__":
  unittest.main()
