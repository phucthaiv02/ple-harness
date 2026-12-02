# SPDX-License-Identifier: Apache-2.0
"""Harness-side tools that run in the serve container (not in the task container).

Each tool pulls bytes from the task container with `session.read_file`, parses
them here with libraries installed under /opt/harness, and returns compact text.
`view_page` also queues a PNG that serve.py appends as a user message.

Switched on by `HARNESS_TOOLS=on` (see serve.py). Vision (`view_page`) needs the
declared model to accept images and is switched by `VISION=on` (default off).

The `*_from_*` functions are pure (bytes or text in, text out) so they can be
unit-tested without a session. Nothing here is task-specific: no branching on
task ids, names or file fingerprints.

NOTE: written without being run. `# VERIFY ON VM:` marks library API doubts.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import collections
import csv
import io
import json
import os
import re
import shlex
import tempfile
import zipfile
from typing import Any

import taskbridge

MAX_READ = 10_000_000  # the protocol's read limit
MAX_PDF_PAGES = 30  # pages one pdf_text call returns
MAX_PAGE_CHARS = 6000  # characters kept per pdf page
MAX_SIDE = 1568  # longest side of a rendered page, in pixels
MAX_RENDER_PIXELS = 4000  # cap on the unscaled render of a huge sheet
MAX_CELLS = 3000  # cells one xlsx_dump call returns
MAX_INVENTORY = 300  # files listed per category
KEEP_IMAGES = 3  # newest page images kept in the conversation (serve.py)

CATEGORIES = {
    "drawings": {".pdf", ".dxf", ".dwg", ".ifc", ".ifczip", ".png", ".jpg",
                 ".jpeg", ".tif", ".tiff", ".svg"},
    "spreadsheets": {".xlsx", ".xlsm", ".xls", ".csv", ".tsv"},
    "documents": {".docx", ".doc", ".pptx", ".odt", ".rtf", ".txt", ".md",
                  ".html", ".htm"},
    "email": {".eml", ".msg", ".mbox"},
    "data": {".json", ".xml", ".yaml", ".yml", ".zip", ".gz", ".tar", ".db",
             ".sqlite", ".las", ".gpkg", ".geojson"},
    "code": {".py", ".sh", ".ipynb", ".js", ".m"},
}


def category(path: str) -> str:
  """Returns the inventory category of a file path, by extension."""
  ext = os.path.splitext(path)[1].lower()
  for name, exts in CATEGORIES.items():
    if ext in exts:
      return name
  return "other"


def human(size: int) -> str:
  """Formats a byte count."""
  value = float(size)
  for unit in ("B", "KB", "MB", "GB"):
    if value < 1024 or unit == "GB":
      return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
    value /= 1024
  return f"{size} B"


# ---------------------------------------------------------------- inventory


def format_inventory(listing: str, root: str) -> str:
  """Formats `<size> <path>` lines (from stat) into a grouped file tree."""
  groups: dict[str, list[tuple[int, str]]] = collections.defaultdict(list)
  for line in listing.splitlines():
    size, _, path = line.strip().partition(" ")
    if not size.isdigit() or not path:
      continue
    groups[category(path)].append((int(size), path))
  if not groups:
    return f"no files found under {root}"
  total = sum(s for items in groups.values() for s, _ in items)
  count = sum(len(items) for items in groups.values())
  out = [f"{count} files, {human(total)} under {root}"]
  for name in (*CATEGORIES, "other"):
    items = sorted(groups.get(name, []), key=lambda x: x[1])
    if not items:
      continue
    out.append(f"\n[{name}] {len(items)} files")
    for size, path in items[:MAX_INVENTORY]:
      out.append(f"  {human(size):>9}  {path}")
    if len(items) > MAX_INVENTORY:
      out.append(f"  ... {len(items) - MAX_INVENTORY} more")
  return "\n".join(out)


# ---------------------------------------------------------------------- pdf


def parse_pages(spec: str | None, count: int) -> list[int]:
  """Parses a 1-based page spec like "1-3,7" into 0-based indexes in range.

  Args:
    spec: Page spec, or empty for the first MAX_PDF_PAGES pages.
    count: Number of pages in the document.

  Returns:
    Sorted unique 0-based page indexes. Raises ValueError on a bad spec.
  """
  if not spec or not str(spec).strip():
    return list(range(min(count, MAX_PDF_PAGES)))
  pages: set[int] = set()
  for part in str(spec).split(","):
    part = part.strip()
    if not part:
      continue
    if "-" in part:
      a, _, b = part.partition("-")
      lo, hi = int(a), int(b)
    else:
      lo = hi = int(part)
    if lo > hi:
      lo, hi = hi, lo
    pages.update(p - 1 for p in range(lo, hi + 1) if 1 <= p <= count)
  if not pages:
    raise ValueError(f"no page of {spec!r} is in 1..{count}")
  return sorted(pages)


def pdf_text_from_bytes(data: bytes, pages: str | None = None) -> str:
  """Extracts the text layer of a PDF with page numbers (pypdfium2)."""
  import pypdfium2 as pdfium  # pylint: disable=g-import-not-at-top

  pdf = pdfium.PdfDocument(data)
  try:
    count = len(pdf)
    wanted = parse_pages(pages, count)
    shown = wanted[:MAX_PDF_PAGES]
    out = [f"{count} pages; showing {len(shown)}"]
    for index in shown:
      page = pdf[index]
      try:
        textpage = page.get_textpage()
        try:
          text = textpage.get_text_range()  # VERIFY ON VM: get_text_range()
        finally:
          textpage.close()
      finally:
        page.close()
      text = text.strip()
      out.append(f"\n--- page {index + 1}/{count} ({len(text)} chars) ---")
      if not text:
        out.append("(no text layer: scanned or vector-only; try view_page)")
      elif len(text) > MAX_PAGE_CHARS:
        out.append(text[:MAX_PAGE_CHARS] + f"\n[... {len(text) - MAX_PAGE_CHARS}"
                   " more characters on this page ...]")
      else:
        out.append(text)
    if len(wanted) > len(shown):
      out.append(f"\n[{len(wanted) - len(shown)} more pages: ask for them with"
                 " the pages argument]")
    return "\n".join(out)
  finally:
    pdf.close()


def render_page_png(data: bytes, page: int, dpi: int) -> tuple[bytes, int, int, int]:
  """Renders one PDF page (1-based) to PNG bytes.

  Returns:
    (png bytes, width px, height px, page count).
  """
  import pypdfium2 as pdfium  # pylint: disable=g-import-not-at-top

  pdf = pdfium.PdfDocument(data)
  try:
    count = len(pdf)
    if not 1 <= page <= count:
      raise ValueError(f"page {page} is not in 1..{count}")
    pg = pdf[page - 1]
    try:
      width, height = pg.get_size()  # VERIFY ON VM: points, (w, h)
      scale = min(dpi / 72.0, MAX_RENDER_PIXELS / max(width, height, 1.0))
      image = pg.render(scale=scale).to_pil()  # VERIFY ON VM: render().to_pil()
    finally:
      pg.close()
  finally:
    pdf.close()
  image = image.convert("RGB")
  image.thumbnail((MAX_SIDE, MAX_SIDE))
  buf = io.BytesIO()
  image.save(buf, "PNG", optimize=True)
  return buf.getvalue(), image.width, image.height, count


# ---------------------------------------------------------------------- dxf


def dxf_summary_from_bytes(data: bytes, max_texts: int = 60) -> str:
  """Summarizes a DXF: layers, entity counts, texts, dimensions, extents."""
  import ezdxf  # pylint: disable=g-import-not-at-top

  if data[:4] == b"AC10":
    return "error: this is a binary DWG, not a DXF; ezdxf cannot read DWG"
  with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "in.dxf")
    with open(path, "wb") as f:
      f.write(data)
    note = ""
    try:
      doc = ezdxf.readfile(path)
    except Exception:  # pylint: disable=broad-exception-caught
      from ezdxf import recover  # pylint: disable=g-import-not-at-top

      doc, auditor = recover.readfile(path)  # VERIFY ON VM: returns (doc, auditor)
      note = f" (recovered, {len(auditor.errors)} errors fixed)"
  msp = doc.modelspace()
  types = collections.Counter()
  layers = collections.Counter()
  texts: list[str] = []
  dims: list[str] = []
  for e in msp:
    kind = e.dxftype()
    types[kind] += 1
    layers[getattr(e.dxf, "layer", "0")] += 1
    try:
      if kind == "TEXT" and len(texts) < max_texts:
        texts.append(f"{e.dxf.layer}: {e.dxf.text!r}")
      elif kind == "MTEXT" and len(texts) < max_texts:
        texts.append(f"{e.dxf.layer}: {e.plain_text()[:200]!r}")  # VERIFY ON VM: plain_text()
      elif kind == "DIMENSION" and len(dims) < max_texts:
        try:
          value = f"{e.get_measurement():.4g}"  # VERIFY ON VM: get_measurement()
        except Exception:  # pylint: disable=broad-exception-caught
          value = "?"
        dims.append(f"{e.dxf.layer}: text={e.dxf.text!r} measured={value}")
    except Exception:  # pylint: disable=broad-exception-caught
      continue
  out = [f"DXF {doc.dxfversion}{note}; units code {doc.header.get('$INSUNITS', 0)}"
         " (0 unitless, 1 in, 2 ft, 4 mm, 5 cm, 6 m)"]
  try:
    from ezdxf import bbox  # pylint: disable=g-import-not-at-top

    box = bbox.extents(msp)  # VERIFY ON VM: bbox.extents(), has_data/extmin/extmax
    if box.has_data:
      out.append(
          f"model extents: min=({box.extmin.x:.4g}, {box.extmin.y:.4g})"
          f" max=({box.extmax.x:.4g}, {box.extmax.y:.4g})"
      )
  except Exception as exc:  # pylint: disable=broad-exception-caught
    out.append(f"model extents unavailable: {type(exc).__name__}")
  out.append(f"layouts: {', '.join(doc.layout_names())}")
  names = [b.name for b in doc.blocks if not b.name.startswith("*")]
  out.append(f"blocks: {len(names)}" + (f" ({', '.join(names[:30])})" if names else ""))
  out.append("model-space entities: "
             + (", ".join(f"{k}={v}" for k, v in types.most_common()) or "none"))
  out.append("layers (entities in model space):")
  for layer in doc.layers:
    name = layer.dxf.name
    out.append(f"  {name}: {layers.get(name, 0)}")
  if texts:
    out.append(f"text entities (first {len(texts)}):")
    out += [f"  {t}" for t in texts]
  if dims:
    out.append(f"dimension entities (first {len(dims)}):")
    out += [f"  {d}" for d in dims]
  return "\n".join(out)


# ---------------------------------------------------------------------- ifc

_STR = re.compile(r"'(?:[^']|'')*'")
_DEF = re.compile(r"(?:^|;)\s*#(\d+)\s*=\s*([A-Za-z0-9_]+)\s*\(", re.M)
_GUID = re.compile(
    r"(?:^|;)\s*#\d+\s*=\s*(IFC[A-Za-z0-9_]+)\s*\(\s*'([0-9A-Za-z_$]{22})'", re.M
)
_REF = re.compile(r"#(\d+)")
_SCHEMA = re.compile(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", re.I)


def ifc_summary_from_text(text: str) -> tuple[str, list[str]]:
  """Checks an IFC (STEP) file with the standard library only.

  Returns:
    (report text, list of problems). Problems: missing header or footer,
    duplicate GlobalIds, and references to undefined entities. This is a
    structural check; it does not check geometry or clashes.
  """
  problems: list[str] = []
  if "ISO-10303-21" not in text[:200]:
    problems.append("missing ISO-10303-21 header")
  if "END-ISO-10303-21" not in text[-200:]:
    problems.append("missing END-ISO-10303-21 footer (truncated file?)")
  schema = _SCHEMA.search(text)
  plain = _STR.sub("''", text)
  defined: dict[int, str] = {}
  for m in _DEF.finditer(plain):
    defined[int(m.group(1))] = m.group(2).upper()
  counts = collections.Counter(defined.values())
  guids = collections.Counter(m.group(2) for m in _GUID.finditer(text))
  dup = [g for g, n in guids.items() if n > 1]
  if dup:
    problems.append(f"{len(dup)} duplicate GlobalIds, e.g. {dup[:3]}")
  data = plain.split("DATA;", 1)[-1]
  body = _DEF.sub(" ", data)  # drop the "#id=" of each definition
  missing = sorted({int(n) for n in _REF.findall(body)} - set(defined))
  if missing:
    problems.append(
        f"{len(missing)} references to undefined entities, e.g. {missing[:5]}"
    )
  out = [
      f"schema: {schema.group(1) if schema else 'unknown'}",
      f"{len(defined)} entities, {len(guids)} unique GlobalIds",
      "top entity types: "
      + ", ".join(f"{k}={v}" for k, v in counts.most_common(25)),
      "problems: " + ("; ".join(problems) if problems else "none found"),
  ]
  return "\n".join(out), problems


# --------------------------------------------------------------------- xlsx


def xlsx_dump_from_bytes(
    data: bytes, sheet: str | None = None, cell_range: str | None = None
) -> str:
  """Dumps sheets, or the values and formulas of one sheet range (openpyxl)."""
  import openpyxl  # pylint: disable=g-import-not-at-top

  formulas = openpyxl.load_workbook(io.BytesIO(data), data_only=False)
  try:
    values = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
  except Exception:  # pylint: disable=broad-exception-caught
    values = None
  if not sheet:
    out = ["sheets:"]
    for ws in formulas.worksheets:
      out.append(
          f"  {ws.title!r}: used range {ws.dimensions}, {ws.max_row} rows x"
          f" {ws.max_column} cols, state={ws.sheet_state}"
      )
    out.append("call again with sheet=<name> (and range=A1:H40) to see cells")
    return "\n".join(out)
  if sheet not in formulas.sheetnames:
    return f"error: no sheet {sheet!r}; sheets are {formulas.sheetnames}"
  ws = formulas[sheet]
  wv = values[sheet] if values is not None else None
  if cell_range:
    rows = ws[cell_range]
    if not isinstance(rows, tuple):  # a single cell
      rows = ((rows,),)
    elif rows and not isinstance(rows[0], tuple):  # a single row or column
      rows = tuple((c,) for c in rows)
  else:
    rows = ws.iter_rows(min_row=1, max_row=min(ws.max_row, 60),
                        max_col=min(ws.max_column, 20))
  out, shown, more = [f"sheet {sheet!r}, used range {ws.dimensions}"], 0, False
  for row in rows:
    for cell in row:
      if cell.value is None:
        continue
      if shown >= MAX_CELLS:
        more = True
        break
      value = cell.value
      if isinstance(value, str) and value.startswith("="):
        cached = wv[cell.coordinate].value if wv is not None else None
        out.append(f"{cell.coordinate}: {value}  -> {cached!r}")
      else:
        out.append(f"{cell.coordinate}: {value!r}")
      shown += 1
    if more:
      break
  if more:
    out.append(f"[cut at {MAX_CELLS} cells; ask for a smaller range]")
  if shown == 0:
    out.append("(no non-empty cells in that range)")
  return "\n".join(out)


# ------------------------------------------------------- check_deliverables


def check_bytes(path: str, data: bytes) -> tuple[str, str]:
  """Checks that a deliverable's bytes are a plausible file of its extension.

  Returns:
    (level, note) with level one of OK, WARN, FAIL.
  """
  if not data:
    return "FAIL", "file is empty"
  ext = os.path.splitext(path)[1].lower()
  try:
    if ext == ".json":
      json.loads(data.decode("utf-8"))
      return "OK", "valid JSON"
    if ext in (".csv", ".tsv"):
      rows = list(csv.reader(io.StringIO(data.decode("utf-8", "replace")),
                             delimiter="\t" if ext == ".tsv" else ","))
      return ("OK", f"{len(rows)} rows") if rows else ("FAIL", "no rows")
    if ext in (".xlsx", ".xlsm"):
      import openpyxl  # pylint: disable=g-import-not-at-top

      wb = openpyxl.load_workbook(io.BytesIO(data))
      return "OK", f"opens; sheets {wb.sheetnames}"
    if ext in (".docx", ".pptx", ".zip"):
      zf = zipfile.ZipFile(io.BytesIO(data))
      bad = zf.testzip()
      if bad:
        return "FAIL", f"corrupt zip member {bad}"
      names = zf.namelist()
      need = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml"}.get(ext)
      if need and need not in names:
        return "FAIL", f"zip opens but {need} is missing"
      return "OK", f"zip opens, {len(names)} members"
    if ext == ".pdf":
      import pypdfium2 as pdfium  # pylint: disable=g-import-not-at-top

      pdf = pdfium.PdfDocument(data)
      try:
        return "OK", f"opens, {len(pdf)} pages"
      finally:
        pdf.close()
    if ext == ".ifc":
      _, problems = ifc_summary_from_text(data.decode("utf-8", "replace"))
      if any("duplicate" in p or "header" in p or "footer" in p for p in problems):
        return "FAIL", "; ".join(problems)
      return ("WARN", "; ".join(problems)) if problems else ("OK", "STEP structure ok")
    if ext == ".dxf":
      first = dxf_summary_from_bytes(data).splitlines()[0]
      return ("FAIL", first) if first.startswith("error") else ("OK", first)
    if ext == ".py":
      ast.parse(data.decode("utf-8"))
      return "OK", "syntax ok (not executed)"
    if ext in (".md", ".txt", ".html", ".xml"):
      return ("OK", f"{len(data)} bytes") if data.strip() else ("FAIL", "blank")
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return "FAIL", f"{type(exc).__name__}: {str(exc)[:200]}"
  return "OK", f"{len(data)} bytes (no format check for {ext or 'this type'})"


def format_checks(rows: list[tuple[str, str, str]]) -> str:
  """Formats (level, path, note) rows plus a summary line."""
  tally = collections.Counter(level for level, _, _ in rows)
  lines = [f"{level:4} {path}: {note}" for level, path, note in rows]
  lines.append(
      f"SUMMARY: {tally['OK']} OK, {tally['WARN']} WARN, {tally['FAIL']} FAIL."
      " These are format checks only; they do not show the content is right."
  )
  return "\n".join(lines)


# ------------------------------------------------------------------ toolbox


def _tool(name: str, description: str, required: list[str], **props: Any) -> dict[str, Any]:
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {"type": "object", "properties": props, "required": required},
      },
  }


class ToolBox:
  """The harness-side tools for one task session."""

  def __init__(self, session: Any, resolve: Any, vision: bool):
    self.session = session
    self.resolve = resolve  # maps a model-given path to a container path
    self.vision = vision
    self.images: list[str] = []  # data URIs waiting to be sent to the model
    self.handlers = {
        "inventory": self.inventory,
        "pdf_text": self.pdf_text,
        "view_page": self.view_page,
        "dxf_summary": self.dxf_summary,
        "ifc_check": self.ifc_check,
        "xlsx_dump": self.xlsx_dump,
        "check_deliverables": self.check_deliverables,
    }
    self.names = set(self.handlers)

  def definitions(self) -> list[dict[str, Any]]:
    """The function-tool definitions to offer the model."""
    path = {"type": "string", "description": "File path in the task container."}
    defs = [
        _tool("inventory",
              "List the files under a directory (default: the working"
              " directory) with sizes, grouped into drawings, spreadsheets,"
              " documents, email, data and code. Start here.",
              [], path={"type": "string", "description": "Directory to list."}),
        _tool("pdf_text",
              "Extract the text layer of a PDF with page numbers. Cheap and"
              " exact for specs and text-based drawings.",
              ["path"], path=path,
              pages={"type": "string", "description": "e.g. '1-3,7' (1-based); default first 30."}),
        _tool("dxf_summary",
              "Summarize a DXF drawing: units, extents, layers, entity counts,"
              " text and dimension entities.",
              ["path"], path=path),
        _tool("ifc_check",
              "Structural check of an IFC file: schema, entity counts, unique"
              " GlobalIds, undefined references. Not a geometry or clash check.",
              ["path"], path=path),
        _tool("xlsx_dump",
              "Show an Excel workbook: without sheet, list sheets; with sheet,"
              " show cell values and formulas (optionally for a range).",
              ["path"], path=path,
              sheet={"type": "string"},
              range={"type": "string", "description": "e.g. 'A1:H40'."}),
        _tool("check_deliverables",
              "Check that each deliverable path exists, is a non-empty regular"
              " file and opens as its format (docx/xlsx/pdf/json/csv/ifc/dxf/py"
              " syntax). Run before finishing. Pass every path the task requires.",
              ["paths"],
              paths={"type": "array", "items": {"type": "string"}}),
    ]
    if self.vision:
      defs.insert(2, _tool(
          "view_page",
          "Render one PDF page to an image you can look at (drawing sheets,"
          " markups, scans). The image arrives in the next message.",
          ["path"], path=path,
          page={"type": "integer", "description": "1-based page number."},
          dpi={"type": "integer", "description": "Default 110."}))
    return defs

  async def call(self, name: str, args: dict[str, Any]) -> str:
    """Runs one tool; errors come back as text so the session never crashes."""
    handler = self.handlers.get(name)
    if handler is None:
      return f"error: there is no tool named {name}"
    try:
      return await handler(**args)
    except taskbridge.Cancelled:
      raise
    except taskbridge.TaskError as exc:
      return (f"error: {exc} (a file over 10 MB cannot be read whole; split it"
              " first with bash: split -b 9M file /tmp/part_)")
    except Exception as exc:  # pylint: disable=broad-exception-caught
      return f"error: {type(exc).__name__}: {str(exc)[:300]}"

  async def read(self, path: str) -> bytes:
    return await self.session.read_file(self.resolve(path))

  async def inventory(self, path: str = "") -> str:
    root = self.resolve(path) if path else self.session.workdir
    # VERIFY ON VM: busybox and GNU find both accept -exec ... {} +
    command = (f"find {shlex.quote(root)} -type f -not -path '*/.git/*'"
               " -exec stat -c '%s %n' {} + 2>/dev/null | head -n 5000")
    result = await self.session.exec(command, 120)
    return format_inventory(result.get("output") or "", root)

  async def pdf_text(self, path: str, pages: str = "") -> str:
    return await asyncio.to_thread(pdf_text_from_bytes, await self.read(path), pages)

  async def view_page(self, path: str, page: int = 1, dpi: int = 110) -> str:
    if not self.vision:
      return "error: vision is off (VISION=off); use pdf_text instead"
    png, w, h, count = await asyncio.to_thread(
        render_page_png, await self.read(path), int(page), max(36, min(int(dpi), 300))
    )
    self.images.append("data:image/png;base64," + base64.b64encode(png).decode())
    return (f"rendered page {page} of {count} ({w}x{h} px); the image follows in"
            " the next message")

  async def dxf_summary(self, path: str) -> str:
    return await asyncio.to_thread(dxf_summary_from_bytes, await self.read(path))

  async def ifc_check(self, path: str) -> str:
    data = await self.read(path)
    return (await asyncio.to_thread(
        lambda: ifc_summary_from_text(data.decode("utf-8", "replace"))[0]))

  async def xlsx_dump(self, path: str, sheet: str = "", range: str = "") -> str:  # pylint: disable=redefined-builtin
    return await asyncio.to_thread(
        xlsx_dump_from_bytes, await self.read(path), sheet or None, range or None
    )

  async def check_deliverables(self, paths: list[str]) -> str:
    if isinstance(paths, str):
      paths = [paths]
    rows = []
    for raw in paths:
      path = self.resolve(raw)
      result = await self.session.exec(
          f"stat -c '%F|%s' -- {shlex.quote(path)} 2>&1", 30)
      out = (result.get("output") or "").strip()
      kind, _, size = out.partition("|")
      if "No such file" in out or not size.isdigit():
        rows.append(("FAIL", raw, "missing" if "No such file" in out else out[:200]))
      elif kind == "directory":
        listing = await self.session.exec(
            f"find {shlex.quote(path)} -type f | head -n 200", 30)
        n = len((listing.get("output") or "").split())
        rows.append(("OK", raw, f"directory with {n} files")
                    if n else ("FAIL", raw, "directory has no files"))
      elif kind != "regular file" and kind != "regular empty file":
        rows.append(("FAIL", raw, f"not a regular file ({kind})"))
      elif int(size) > MAX_READ:
        rows.append(("WARN", raw, f"{human(int(size))}: too large to check here"))
      else:
        data = await self.session.read_file(path)
        level, note = await asyncio.to_thread(check_bytes, raw, data)
        rows.append((level, raw, note))
    return format_checks(rows)
