# SPDX-License-Identifier: Apache-2.0
"""Unit tests for harness_tools.py. NOT RUN on the laptop; run on the VM.

Run from the ple-harness folder (see ple-lab-notebook/vm/test.sh):
  DEV_TASKS_DIR=~/ADK/dev-tasks python -m unittest discover -s harness_tests -t .

Two kinds of test:
  * synthetic: build tiny PDF / DXF / XLSX / IFC data in memory. Always run.
  * task inputs: run each tool on up to 3 input files per type found under
    $DEV_TASKS_DIR (see _inputs.py). Skipped when none are found. These only
    assert "no crash and non-empty text"; they never read graders or answers.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest

import harness_tools as ht
from harness_tests import _inputs
from harness_tests.fake_session import FakeSession


def make_pdf(pages: int = 2) -> bytes:
  import pypdfium2 as pdfium

  pdf = pdfium.PdfDocument.new()  # VERIFY ON VM: PdfDocument.new(), new_page(w, h), save(buf)
  for _ in range(pages):
    pdf.new_page(200, 300)
  buf = io.BytesIO()
  pdf.save(buf)
  pdf.close()
  return buf.getvalue()


def make_dxf() -> bytes:
  import ezdxf

  doc = ezdxf.new("R2010")
  doc.layers.add("WALLS")
  msp = doc.modelspace()
  msp.add_line((0, 0), (10, 0), dxfattribs={"layer": "WALLS"})
  msp.add_text("NOTE A", dxfattribs={"layer": "WALLS"}).set_placement((1, 1))
  stream = io.StringIO()
  doc.write(stream)
  return stream.getvalue().encode("utf-8")


def make_xlsx() -> bytes:
  import openpyxl

  wb = openpyxl.Workbook()
  ws = wb.active
  assert ws is not None
  ws.title = "Calc"
  ws["A1"], ws["A2"], ws["A3"] = 1, 2, "=A1+A2"
  buf = io.BytesIO()
  wb.save(buf)
  return buf.getvalue()


IFC_OK = """ISO-10303-21;
HEADER;
FILE_SCHEMA(('IFC4'));
ENDSEC;
DATA;
#1=IFCPROJECT('0YvctVUKr0kugbFTf53O9L',#2,'P',$,$,$,$,$,$);
#2=IFCOWNERHISTORY($,$,$,$,$,$,$,$);
#3=IFCWALL('1YvctVUKr0kugbFTf53O9L',#2,'W;1',$,$,$,$,$,$);
ENDSEC;
END-ISO-10303-21;
"""


class PureTests(unittest.TestCase):

  def test_parse_pages(self):
    self.assertEqual(ht.parse_pages("1-3,5", 10), [0, 1, 2, 4])
    self.assertEqual(ht.parse_pages("", 4), [0, 1, 2, 3])
    self.assertEqual(ht.parse_pages("9-12", 10), [8, 9])
    with self.assertRaises(ValueError):
      ht.parse_pages("20", 10)

  def test_format_inventory(self):
    text = ht.format_inventory("10 /a/x.pdf\n2048 /a/y.xlsx\n5 /a/z.bin\n", "/a")
    self.assertIn("[drawings] 1 files", text)
    self.assertIn("[spreadsheets] 1 files", text)
    self.assertIn("[other] 1 files", text)
    self.assertIn("no files found", ht.format_inventory("", "/a"))

  def test_ifc_ok(self):
    report, problems = ht.ifc_summary_from_text(IFC_OK)
    self.assertEqual(problems, [])
    self.assertIn("schema: IFC4", report)
    self.assertIn("IFCWALL=1", report)

  def test_ifc_duplicate_guid_and_dangling_ref(self):
    bad = IFC_OK.replace("1YvctVUKr0kugbFTf53O9L", "0YvctVUKr0kugbFTf53O9L")
    bad = bad.replace("#2,'W;1'", "#99,'W;1'")
    _, problems = ht.ifc_summary_from_text(bad)
    joined = " ".join(problems)
    self.assertIn("duplicate", joined)
    self.assertIn("undefined", joined)

  def test_ifc_truncated(self):
    _, problems = ht.ifc_summary_from_text(IFC_OK.replace("END-ISO-10303-21;", ""))
    self.assertTrue(any("footer" in p for p in problems))

  def test_xlsx_dump(self):
    data = make_xlsx()
    self.assertIn("'Calc'", ht.xlsx_dump_from_bytes(data))
    cells = ht.xlsx_dump_from_bytes(data, "Calc", "A1:A3")
    self.assertIn("A3: =A1+A2", cells)
    self.assertIn("error: no sheet", ht.xlsx_dump_from_bytes(data, "Nope"))

  def test_dxf_summary(self):
    text = ht.dxf_summary_from_bytes(make_dxf())
    self.assertIn("WALLS", text)
    self.assertIn("LINE=1", text)
    self.assertIn("NOTE A", text)

  def test_dwg_is_refused(self):
    self.assertIn("DWG", ht.dxf_summary_from_bytes(b"AC1027" + b"\0" * 20))

  def test_pdf_text_and_render(self):
    data = make_pdf(2)
    text = ht.pdf_text_from_bytes(data)
    self.assertIn("2 pages", text)
    self.assertIn("no text layer", text)
    png, w, _, count = ht.render_page_png(data, 2, 72)
    self.assertEqual(count, 2)
    self.assertTrue(png.startswith(b"\x89PNG"))
    self.assertGreater(w, 0)
    with self.assertRaises(ValueError):
      ht.render_page_png(data, 3, 72)

  def test_check_bytes(self):
    self.assertEqual(ht.check_bytes("a.json", b"")[0], "FAIL")
    self.assertEqual(ht.check_bytes("a.json", b'{"a": 1}')[0], "OK")
    self.assertEqual(ht.check_bytes("a.json", b"{")[0], "FAIL")
    self.assertEqual(ht.check_bytes("a.py", b"x = 1\n")[0], "OK")
    self.assertEqual(ht.check_bytes("a.py", b"def (:\n")[0], "FAIL")
    self.assertEqual(ht.check_bytes("a.xlsx", make_xlsx())[0], "OK")
    self.assertEqual(ht.check_bytes("a.xlsx", b"not a zip")[0], "FAIL")
    self.assertEqual(ht.check_bytes("a.docx", b"PK")[0], "FAIL")
    self.assertEqual(ht.check_bytes("a.ifc", IFC_OK.encode())[0], "OK")
    self.assertEqual(ht.check_bytes("a.pdf", make_pdf(1))[0], "OK")


class ToolBoxTests(unittest.IsolatedAsyncioTestCase):

  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.session = FakeSession(self.tmp.name)
    self.box = ht.ToolBox(
        self.session,
        lambda p: p if os.path.isabs(p) else os.path.join(self.tmp.name, p),
        vision=True,
    )

  def write(self, name: str, data: bytes) -> str:
    path = os.path.join(self.tmp.name, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
      f.write(data)
    return path

  async def test_definitions_match_handlers(self):
    names = {d["function"]["name"] for d in self.box.definitions()}
    self.assertEqual(names, self.box.names)
    self.box.vision = False
    names = {d["function"]["name"] for d in self.box.definitions()}
    self.assertNotIn("view_page", names)

  async def test_inventory(self):
    self.write("in/a.pdf", make_pdf(1))
    self.write("in/b.xlsx", make_xlsx())
    text = await self.box.call("inventory", {})
    self.assertIn("a.pdf", text)
    self.assertIn("[spreadsheets]", text)

  async def test_view_page_queues_image(self):
    self.write("a.pdf", make_pdf(1))
    text = await self.box.call("view_page", {"path": "a.pdf", "page": 1})
    self.assertIn("rendered page 1 of 1", text)
    self.assertEqual(len(self.box.images), 1)
    self.assertTrue(self.box.images[0].startswith("data:image/png;base64,"))

  async def test_view_page_off(self):
    self.box.vision = False
    self.write("a.pdf", make_pdf(1))
    self.assertIn("vision is off", await self.box.call("view_page", {"path": "a.pdf"}))

  async def test_errors_come_back_as_text(self):
    self.assertTrue((await self.box.call("pdf_text", {"path": "missing.pdf"})).startswith("error:"))
    self.assertTrue((await self.box.call("nope", {})).startswith("error:"))
    self.assertTrue((await self.box.call("pdf_text", {"bad_arg": 1})).startswith("error:"))

  async def test_check_deliverables(self):
    self.write("out/ok.json", b'{"a": 1}')
    self.write("out/empty.txt", b"")
    os.makedirs(os.path.join(self.tmp.name, "dir_empty"))
    text = await self.box.call(
        "check_deliverables",
        {"paths": ["out/ok.json", "out/empty.txt", "out/missing.docx", "dir_empty"]},
    )
    self.assertIn("OK   out/ok.json", text)
    self.assertIn("FAIL out/empty.txt", text)
    self.assertIn("FAIL out/missing.docx: missing", text)
    self.assertIn("FAIL dir_empty", text)
    self.assertIn("SUMMARY: 1 OK, 0 WARN, 3 FAIL", text)


class TaskInputTests(unittest.IsolatedAsyncioTestCase):
  """Runs each tool on task input files. Asserts no crash, nothing else."""

  def setUp(self):
    if _inputs.dev_tasks_dir() is None:
      self.skipTest("DEV_TASKS_DIR is not set or not a directory")
    self.session = FakeSession("/")
    self.box = ht.ToolBox(self.session, lambda p: p, vision=True)

  async def run_on(self, ext: str, tool: str, **extra):
    files = _inputs.input_files(ext)
    if not files:
      self.skipTest(f"no {ext} input files under DEV_TASKS_DIR/**/environment")
    for path in files:
      text = await self.box.call(tool, {"path": path, **extra})
      self.assertTrue(text.strip(), path)
      self.assertFalse(text.startswith("error:"), f"{path}: {text[:300]}")

  async def test_pdf_text(self):
    await self.run_on(".pdf", "pdf_text", pages="1-2")

  async def test_view_page(self):
    await self.run_on(".pdf", "view_page", page=1)

  async def test_dxf_summary(self):
    await self.run_on(".dxf", "dxf_summary")

  async def test_ifc_check(self):
    await self.run_on(".ifc", "ifc_check")

  async def test_xlsx_dump(self):
    await self.run_on(".xlsx", "xlsx_dump")

  async def test_check_deliverables_on_inputs(self):
    files = _inputs.input_files(".pdf") + _inputs.input_files(".xlsx")
    if not files:
      self.skipTest("no input files")
    text = await self.box.call("check_deliverables", {"paths": files})
    self.assertIn("SUMMARY:", text)


if __name__ == "__main__":
  unittest.main()
