"""Numbers tables, exact AppleEvents edits, and a multi-table loopback canvas.

IWA is never rewritten by the package reader. It reports partial metadata when
Numbers is unavailable; an injected bridge supplies deterministic CI fixtures.
Native mutations run against a private copy and publish only after read-back.
"""

from __future__ import annotations

import copy
from functools import partial
import hashlib
from html import escape
import json
import math
from pathlib import Path, PurePosixPath
import plistlib
import re
import stat
import sys
import tempfile
import time
import zipfile

from glass_core import (
    ArtifactSnapshotUnit,
    CitationPill,
    GlassConflictError,
    GlassError,
)
from glass_desktop_app import (
    NativeTarget,
    find_mac_app,
    launch_mac_app,
    list_cg_windows,
    run_osascript,
)
from surfaces import GlassSurfaceAdapter

# Published table dimensions: https://www.apple.com/au/numbers/features/
# Verified 2026-12-23. The package/cell limits below are local resource guards;
# crossing them refuses inspection rather than returning an incomplete model.
MAX_ROWS, MAX_COLUMNS = 1_000_000, 1000
MAX_PACKAGE = 256 * 1024 * 1024
MAX_CELLS = 1_000_000
MANIFEST = "glass-numbers-tables.json"
NUMBERS_BRIDGE = None
ERROR_VALUES = {
    "#REF!",
    "#DIV/0!",
    "#NAME?",
    "#VALUE!",
    "#NUM!",
    "#N/A",
    "#SPILL!",
    "!",
}
GRAMMAR = (
    "Use exact sheet and table names. All cell and row coordinates are 1-based. "
    "Numbers contains multiple tables per sheet: cite [Overview::Revenue!B2:D8] "
    "or [Overview::Revenue]. Answer in plain business English. Put formulas, "
    "Table::Cell expressions and cross-table calculations in mechanics, shown "
    "under ▸ How it works. Never claim that partial package tokens are cell data. "
    "Edits: set_cell (cell, value OR formula starting =), set_range (range, "
    "values_2d), add_row (at, values), delete_row (row), rename_table (new_name). "
    "Every edit includes sheet and table. Native Numbers owns formula evaluation. "
    "Directory-bundle .numbers targets are read-only; edits require single-file packages."
)


def name(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or value != value.strip()
        or any(ord(c) < 32 for c in value)
        or any(c in value for c in ("::", "!", "[", "]"))
    ):
        raise GlassError(
            "Names must be nonempty and cannot contain selector delimiters"
        )
    return value


def integer(value, label, maximum, minimum=1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise GlassError(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def cell_position(value):
    match = (
        re.fullmatch(r"([A-Za-z]{1,3})([1-9][0-9]{0,6})", value or "")
        if isinstance(value, str)
        else None
    )
    if not match:
        raise GlassError("Invalid Numbers cell coordinate")
    col = 0
    for c in match[1].upper():
        col = col * 26 + ord(c) - 64
    return integer(int(match[2]), "Row", MAX_ROWS), integer(col, "Column", MAX_COLUMNS)


def cell_name(row, col):
    letters = ""
    while col:
        col, digit = divmod(col - 1, 26)
        letters = chr(65 + digit) + letters
    return letters + str(row)


def range_bounds(value):
    parts = value.split(":") if isinstance(value, str) else []
    if not 1 <= len(parts) <= 2:
        raise GlassError("Invalid Numbers range")
    r1, c1 = cell_position(parts[0])
    r2, c2 = cell_position(parts[-1])
    if r2 < r1 or c2 < c1:
        raise GlassError("Numbers ranges cannot be reversed")
    return r1, c1, r2, c2


def normalized_range(value):
    a, b, c, d = range_bounds(value)
    return cell_name(a, b) + (":" + cell_name(c, d) if ":" in value else "")


def parse_anchor(spec):
    if not isinstance(spec, str):
        raise GlassError("Numbers selection must be text")
    if spec.startswith("sheet:"):
        return {"sheet": name(spec[6:])}
    if spec.count("::") != 1:
        raise GlassError("Use Sheet::Table!A1:B2, Sheet::Table, or Table::A1")
    left, right = spec.split("::")
    name(left)
    if "!" in right:
        if right.count("!") != 1:
            raise GlassError("Invalid Numbers selection")
        table, selected = right.split("!")
        return {
            "sheet": left,
            "table": name(table),
            "range": normalized_range(selected),
        }
    if re.match(r"^[A-Za-z]+[0-9]", right) or ":" in right:
        return {"table": left, "range": normalized_range(right)}
    return {"sheet": left, "table": name(right)}


def spec_for(loc):
    if "table" not in loc:
        return "sheet:" + loc["sheet"]
    if "sheet" not in loc:
        return loc["table"] + "::" + loc["range"]
    return (
        loc["sheet"]
        + "::"
        + loc["table"]
        + ("!" + loc["range"] if loc.get("range") else "")
    )


def extract_citation(label, token):
    token = token.strip().removeprefix("[").removesuffix("]")
    if "::" not in token:
        return None
    if token.startswith("Table "):
        token = token[6:]
    try:
        loc = parse_anchor(token)
    except GlassError:
        return None
    return CitationPill(label, "numbers_range", {**loc, "spec": spec_for(loc)})


def _member_name(value):
    p = PurePosixPath(value)
    if not value or p.is_absolute() or ".." in p.parts or "\\" in value:
        raise GlassError("Unsafe Numbers package member")
    return p.as_posix()


def package_members(path):
    """Bounded, non-extracting package inspection; reject symlink escapes."""
    path = Path(path)
    members, size = {}, 0
    if path.is_dir():
        for member in sorted(path.rglob("*")):
            if member.is_symlink():
                raise GlassError("Numbers package cannot contain symbolic links")
            if member.is_dir():
                continue
            if not member.is_file():
                raise GlassError("Numbers package contains a non-file member")
            size += member.stat().st_size
            if size > MAX_PACKAGE or len(members) >= 10000:
                raise GlassError("Numbers package exceeds inspection limits")
            members[_member_name(member.relative_to(path).as_posix())] = (
                member.read_bytes()
            )
    else:
        try:
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    key = _member_name(info.filename)
                    if stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1:
                        raise GlassError(
                            "Encrypted or symlink Numbers members are unsupported"
                        )
                    if info.is_dir():
                        continue
                    size += info.file_size
                    if size > MAX_PACKAGE or len(members) >= 10000 or key in members:
                        raise GlassError(
                            "Numbers package exceeds limits or repeats a member"
                        )
                    members[key] = archive.read(info)
        except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
            raise GlassError(f"Cannot read Numbers package: {exc}") from exc
    return members


def package_inspection(path):
    members = package_members(path)
    metadata = {}
    if "Metadata/Properties.plist" in members:
        try:
            metadata = plistlib.loads(members["Metadata/Properties.plist"])
        except (ValueError, plistlib.InvalidFileException) as exc:
            raise GlassError("Invalid Numbers property list") from exc
    previews = [
        key
        for key in members
        if key.lower()
        in {
            "preview.jpg",
            "preview.jpeg",
            "quicklook/thumbnail.jpg",
            "quicklook/preview.jpg",
            "quicklook/preview.pdf",
            "preview.pdf",
        }
    ]
    tokens = {}
    for key, data in members.items():
        if not key.endswith(".iwa"):
            continue
        for match in re.finditer(rb"[\x20-\x7e\x80-\xff]{4,160}", data):
            tokens[match[0].decode("utf-8", errors="replace")] = None
            if len(tokens) >= 200:
                break
        if len(tokens) >= 200:
            break
    result = {
        "source": "package-metadata",
        "complete": False,
        "sheets": [],
        "metadata": json.loads(json.dumps(metadata, default=str)),
        "previews": previews,
        "tokens": list(tokens),
        "limitation": "Partial package metadata only. Snappy/protobuf IWA data is not decoded. Exact cells, formulas and writes require Numbers.",
    }
    if MANIFEST in members:
        try:
            model = validate_model(json.loads(members[MANIFEST]))
        except (ValueError, TypeError) as exc:
            raise GlassError("Invalid Numbers table manifest") from exc
        result.update(model, source="embedded-manifest", complete=True)
        result["limitation"] = (
            "Embedded table manifest inspection. Writes still require a Numbers bridge."
        )
    return result


def scalar(value):
    if value is not None and type(value) not in (str, bool, int, float):
        raise GlassError("Cell values must be text, numbers, booleans, or null")
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and not math.isfinite(value)
    ):
        raise GlassError("Cell numbers must be finite")
    return value


def validate_model(model):
    if not isinstance(model, dict) or not isinstance(model.get("sheets"), list):
        raise GlassError("Numbers bridge must return a sheets array")
    result, seen, count = copy.deepcopy(model), set(), 0
    for sheet in result["sheets"]:
        if not isinstance(sheet, dict):
            raise GlassError("Numbers sheet must be an object")
        key = name(sheet.get("name"))
        if key in seen or not isinstance(sheet.get("tables"), list):
            raise GlassError("Duplicate sheet or missing tables")
        seen.add(key)
        tables = set()
        for table in sheet["tables"]:
            if not isinstance(table, dict):
                raise GlassError("Numbers table must be an object")
            key = name(table.get("name"))
            if key in tables:
                raise GlassError("Duplicate table in a sheet")
            tables.add(key)
            rows = integer(table.get("row_count"), "Table rows", MAX_ROWS)
            cols = integer(table.get("column_count"), "Table columns", MAX_COLUMNS)
            count += rows * cols
            if count > MAX_CELLS:
                raise GlassError("Numbers workbook exceeds cell inspection limit")
            for field, maximum in (
                ("header_row_count", rows),
                ("header_column_count", cols),
            ):
                integer(table.get(field, 0), field, maximum, 0)
                table.setdefault(field, 0)
            cells = table.get("cells")
            if not isinstance(cells, dict):
                raise GlassError("Table cells must be keyed by A1 coordinate")
            for coord, cell in cells.items():
                r, c = cell_position(coord)
                if (
                    coord != cell_name(r, c)
                    or r > rows
                    or c > cols
                    or not isinstance(cell, dict)
                ):
                    raise GlassError("Cell is outside its table or malformed")
                scalar(cell.get("value"))
                formula = cell.get("formula")
                if formula is not None and (
                    not isinstance(formula, str) or not formula.startswith("=")
                ):
                    raise GlassError("Invalid Numbers formula read-back")
                if cell.get("formatted_value") is not None and not isinstance(
                    cell["formatted_value"], str
                ):
                    raise GlassError("Invalid Numbers formatted value")
            if table.get("selection_range"):
                a, b, c, d = range_bounds(table["selection_range"])
                if c > rows or d > cols:
                    raise GlassError("Selection lies outside table")
    return result


# Static JXA passes through the existing AppleScript transport. All file paths,
# names and mutations stay argv data, including quotes and newlines in cells.
NUMBERS_PROGRAM = r"""
ObjC.import('Foundation');
function run(argv) {
 const app=Application('com.apple.iWork.Numbers');
 const path=argv[0], action=argv[1], payload=JSON.parse(argv[2]||'{}');
 if(action==='probe' && !app.running())return JSON.stringify({open:false});
 function pathOf(d){return ObjC.unwrap($.NSURL.URLWithString(String(d.file())).path);}
 function find(){return app.documents().find(d=>pathOf(d)===path);}
 let doc=find(), opened=false;
 if(action==='probe')return JSON.stringify({open:!!doc});
 if(!doc){
  if(!['inspect','mutate'].includes(action))throw Error('Exact Numbers document is not open');
  app.open(Path(path)); doc=find(); opened=true;
 }
 if(!doc)throw Error('Cannot resolve exact Numbers document');
 function plain(v){return v===undefined || v===null ? null : v instanceof Date ? v.toISOString() : v;}
 function tableAt(op){
  const sheets=doc.sheets().filter(s=>!op.sheet || s.name()===op.sheet);
  const pairs=[];sheets.forEach(s=>s.tables().filter(t=>t.name()===op.table).forEach(t=>pairs.push([s,t])));
  if(pairs.length!==1)throw Error('Table selector is missing or ambiguous');return pairs[0];
 }
 function selection(){
  const s=doc.activeSheet(), matches=[];
  s.tables().forEach(t=>{const r=t.selectionRange();if(r)matches.push({sheet:s.name(),table:t.name(),range:r.name()});});
  return matches.length===1?matches[0]:{sheet:s.name()};
 }
 function inspect(){
  let count=0;
  return {sheets:doc.sheets().map(s=>({name:s.name(),tables:s.tables().map(t=>{
   const rows=t.rowCount(),cols=t.columnCount();count+=rows*cols;
   if(count>1000000)throw Error('Numbers workbook exceeds cell inspection limit');
   const cells={};t.cells().forEach(c=>{cells[c.name()]={value:plain(c.value()),formula:plain(c.formula()),formatted_value:plain(c.formattedValue())};});
   const selected=t.selectionRange();
   return {name:t.name(),row_count:rows,column_count:cols,header_row_count:t.headerRowCount(),header_column_count:t.headerColumnCount(),cells:cells,selection_range:selected?selected.name():null};
  })})),selection:selection()};
 }
 function write(t,coord,value){const c=t.cells.byName(coord);if(value===null)app.clear(c);else c.value=value;}
 function colName(n){let s='';while(n){n--;s=String.fromCharCode(65+n%26)+s;n=Math.floor(n/26);}return s;}
 if(action==='inspect'){
  try {if(doc.modified())throw Error('Save unsaved Numbers changes before inspecting');return JSON.stringify(inspect());}
  finally {if(opened)app.close(doc,{saving:'no'});}
 }
 if(action==='mutate'){
  try {
   if(!opened)throw Error('Mutations require a private unopened staged copy');
   payload.edits.forEach(op=>{
    const pair=tableAt(op),t=pair[1];
    if(op.op==='set_cell')write(t,op.cell,op.formula!==undefined&&op.formula!==null?op.formula:op.value);
    else if(op.op==='set_range'){
     const m=/^([A-Z]+)([0-9]+)/.exec(op.range);let col=0;for(const c of m[1])col=col*26+c.charCodeAt(0)-64;
     op.values_2d.forEach((row,i)=>row.forEach((v,j)=>write(t,colName(col+j)+(Number(m[2])+i),v)));
    }else if(op.op==='add_row'){
     if(op.at>t.rowCount())app.addRowBelow(t.rows[t.rowCount()-1]);else app.addRowAbove(t.rows[op.at-1]);
     op.values.forEach((v,j)=>write(t,colName(j+1)+op.at,v));
    }else if(op.op==='delete_row')app.remove(t.rows[op.row-1]);
    else if(op.op==='rename_table')t.name=op.new_name;
    else throw Error('Unknown Numbers operation');
   });
   app.save(doc);return JSON.stringify({saved:true});
  }finally {if(opened)app.close(doc,{saving:'no'});}
 }
 if(action==='selection')return JSON.stringify(selection());
 if(action==='flush'){const changed=doc.modified();if(changed)app.save(doc);return JSON.stringify({saved:changed});}
 if(action==='navigate'){
  if(payload.table){const pair=tableAt(payload);doc.activeSheet=pair[0];pair[1].selectionRange=payload.range?pair[1].ranges.byName(payload.range):pair[1].cellRange();}
  else {const sheets=doc.sheets().filter(s=>s.name()===payload.sheet);if(sheets.length!==1)throw Error('Unknown sheet');doc.activeSheet=sheets[0];}
  return JSON.stringify({selected:true});
 }
 if(action==='reload'){
  if(doc.modified())throw Error('Save unsaved Numbers changes before reload');
  const selected=selection(),win=app.windows().find(w=>w.document.id()===doc.id());
  if(!win)throw Error('No exact Numbers window');
  const bounds=win.bounds();app.close(doc,{saving:'no'});app.open(Path(path));doc=find();
  if(!doc)throw Error('Cannot reload exact Numbers document');
  const sheets=doc.sheets().filter(s=>s.name()===selected.sheet);if(sheets.length===1)doc.activeSheet=sheets[0];
  app.windows().find(w=>w.document.id()===doc.id()).bounds=bounds;
 }
 const win=app.windows().find(w=>w.document.id()===doc.id());
 if(!win)throw Error('No exact Numbers document window');
 return JSON.stringify({open:true,name:doc.name(),bounds:win.bounds()});
}
"""


def appleevent_script():
    source = NUMBERS_PROGRAM.replace("\\", "\\\\").replace('"', '\\"')
    return (
        'on run argv\nreturn run script "'
        + source
        + '" in "JavaScript" with parameters argv\nend run'
    )


class NumbersBridge:
    def __init__(self, runner=None):
        self.run = runner or partial(run_osascript, label="Numbers AppleEvent")

    def call(self, path, action, payload=None):
        try:
            result = json.loads(
                self.run(
                    appleevent_script(),
                    [
                        str(Path(path).resolve()),
                        action,
                        json.dumps(payload or {}, allow_nan=False),
                    ],
                )
            )
        except (ValueError, TypeError) as exc:
            raise GlassError("Numbers AppleEvent returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise GlassError("Numbers AppleEvent must return an object")
        return result

    def inspect(self, path):
        return validate_model(self.call(path, "inspect"))

    def mutate(self, path, edits):
        if self.call(path, "mutate", {"edits": edits}).get("saved") is not True:
            raise GlassError("Numbers did not acknowledge saving the staged copy")


def bridge_for(session):
    bridge = session.option("numbers_bridge") or NUMBERS_BRIDGE
    if bridge is not None:
        return bridge
    finder = session.option("numbers_app_finder") or partial(find_mac_app, "Numbers")
    if sys.platform == "darwin" and finder():
        return NumbersBridge(session.option("numbers_appleevent_runner"))
    return None


def inspect_workbook(session, path=None):
    path = path or session.path
    bridge = bridge_for(session)
    if bridge is not None:
        return {
            **validate_model(bridge.inspect(path)),
            "source": "numbers-bridge",
            "complete": True,
        }
    return package_inspection(path)


def resolve_table(model, loc):
    matches = [
        (s, t)
        for s in model["sheets"]
        for t in s["tables"]
        if (not loc.get("sheet") or s["name"] == loc["sheet"])
        and t["name"] == loc.get("table")
    ]
    if len(matches) != 1:
        raise GlassError("Numbers table selection is missing or ambiguous")
    sheet, table = matches[0]
    if loc.get("range"):
        a, b, c, d = range_bounds(loc["range"])
        if c > table["row_count"] or d > table["column_count"]:
            raise GlassError("Selected range is outside the Numbers table")
    return sheet, table


def artifact_signature(path):
    if path.is_file():
        if path.stat().st_size > MAX_PACKAGE:
            raise GlassError("Numbers package exceeds inspection limits")
        return hashlib.sha256(path.read_bytes()).hexdigest()
    digest = hashlib.sha256()
    for key, data in package_members(path).items():
        encoded = key.encode()
        digest.update(len(encoded).to_bytes(8, "big") + encoded)
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


def build_context(session, anchor, question="", **kwargs):
    before = artifact_signature(session.path)
    model = inspect_workbook(session)
    if artifact_signature(session.path) != before:
        raise GlassConflictError("Numbers package changed during inspection")
    loc = anchor.locator
    if loc.get("table"):
        resolve_table(model, loc)
    elif loc.get("sheet") and not any(
        s["name"] == loc["sheet"] for s in model["sheets"]
    ):
        raise GlassError("Unknown Numbers sheet")
    result = {
        **model,
        "selection": loc,
        "artifact_sha256": before,
        "mechanics_guidance": GRAMMAR,
    }
    return result, []


def target_briefing(session):
    return {"numbers_guidance": GRAMMAR, "citation_format": "[Sheet::Table!A1:B2]"}


def _write_value(value):
    scalar(value)
    if isinstance(value, str) and value.startswith("="):
        raise GlassError("Use set_cell.formula for formulas, not literal values")
    return value


def validate_edits(model, edits):
    """Validate the entire ordered plan before native writes; predict structure."""
    expected = copy.deepcopy(model)
    normalized, checks = [], []
    for raw in edits:
        if not isinstance(raw, dict):
            raise GlassError("Numbers edit must be an object")
        op = {key: value for key, value in raw.items() if value is not None}
        operation = op.get("op")
        name(op.get("sheet"))
        name(op.get("table"))
        sheet, table = resolve_table(expected, op)
        cells = table["cells"]
        rows, cols = table["row_count"], table["column_count"]

        def put(coord, value=None, formula=None):
            r, c = cell_position(coord)
            if r > rows or c > cols:
                raise GlassError("Edited cell is outside its Numbers table")
            coord = cell_name(r, c)
            cells[coord] = {"value": value, "formula": formula}
            checks.append(
                {
                    "sheet": sheet["name"],
                    "table": table["name"],
                    "cell": coord,
                    "value": value,
                    "formula": formula,
                }
            )
            return coord

        if operation == "set_cell":
            formula = op.get("formula")
            if formula is not None:
                if (
                    not isinstance(formula, str)
                    or not formula.startswith("=")
                    or not formula[1:].strip()
                    or "\x00" in formula
                ):
                    raise GlassError(
                        "Numbers formulas must start with = and contain an expression"
                    )
                if op.get("value") is not None:
                    raise GlassError("Set either a value or a formula")
                op["cell"] = put(op.get("cell"), formula=formula)
            else:
                if "value" not in raw:
                    raise GlassError("set_cell requires value or formula")
                op["value"] = _write_value(raw["value"])
                op["cell"] = put(op.get("cell"), op["value"])
        elif operation == "set_range":
            r1, c1, r2, c2 = range_bounds(op.get("range"))
            values = op.get("values_2d")
            if (
                not isinstance(values, list)
                or len(values) != r2 - r1 + 1
                or any(
                    not isinstance(row, list) or len(row) != c2 - c1 + 1
                    for row in values
                )
            ):
                raise GlassError("values_2d dimensions must match the Numbers range")
            op["range"] = normalized_range(op["range"])
            for i, row in enumerate(values):
                for j, value in enumerate(row):
                    put(cell_name(r1 + i, c1 + j), _write_value(value))
        elif operation in ("add_row", "delete_row"):
            adding = operation == "add_row"
            at = integer(op.get("at" if adding else "row"), "Row", rows + int(adding))
            if (adding and rows == MAX_ROWS) or (not adding and rows == 1):
                raise GlassError("Row operation exceeds Numbers table limits")
            if at <= table["header_row_count"]:
                raise GlassError("Row edits must preserve header rows")
            values = op.get("values")
            if adding and (not isinstance(values, list) or len(values) != cols):
                raise GlassError("Added row values must match the table column count")
            new_cells = {}
            for coord, cell in cells.items():
                r, c = cell_position(coord)
                if not adding and r == at:
                    continue
                if r >= at:
                    r += 1 if adding else -1
                new_cells[cell_name(r, c)] = cell
            table["cells"] = cells = new_cells
            table["row_count"] = rows = rows + (1 if adding else -1)
            # Checks track the final identity after subsequent structural edits.
            for check in list(checks):
                if check["sheet"] == sheet["name"] and check["table"] == table["name"]:
                    r, c = cell_position(check["cell"])
                    if not adding and r == at:
                        checks.remove(check)
                    elif r >= at:
                        check["cell"] = cell_name(r + (1 if adding else -1), c)
            if adding:
                for j, value in enumerate(values, 1):
                    put(cell_name(at, j), _write_value(value))
        elif operation == "rename_table":
            new_name = name(op.get("new_name"))
            if any(t["name"] == new_name for t in sheet["tables"]):
                raise GlassError("New table name already exists")
            for check in checks:
                if check["sheet"] == sheet["name"] and check["table"] == table["name"]:
                    check["table"] = new_name
            table["name"] = new_name
        else:
            raise GlassError("Unsupported Numbers edit")
        normalized.append(op)
    # A later assignment owns the final read-back of the same cell.
    checks = list({(c["sheet"], c["table"], c["cell"]): c for c in checks}.values())
    return normalized, expected, checks


def verify_result(expected, actual, checks, *, structural=False):
    def structure(model):
        return [
            (
                s["name"],
                [
                    (
                        t["name"],
                        t["row_count"],
                        t["column_count"],
                        t["header_row_count"],
                        t["header_column_count"],
                    )
                    for t in s["tables"]
                ],
            )
            for s in model["sheets"]
        ]

    if structure(expected) != structure(actual):
        raise GlassError("Numbers structural read-back did not match the edit plan")
    for sheet in expected["sheets"]:
        for table in sheet["tables"]:
            _, got = resolve_table(
                actual, {"sheet": sheet["name"], "table": table["name"]}
            )
            # Formulas may be recalculated/rebound by native row/name changes;
            # every literal cell, including untouched cells, must survive.
            for coord in table["cells"].keys() | got["cells"].keys():
                old = table["cells"].get(coord, {})
                new = got["cells"].get(coord, {})
                if old.get("formula") is None:
                    if new.get("formula") is not None or new.get("value") != old.get(
                        "value"
                    ):
                        raise GlassError(
                            "Numbers changed a literal cell outside the edit plan"
                        )
                elif new.get("formula") is None:
                    raise GlassError("Numbers lost an existing formula")
                elif not structural and new["formula"] != old["formula"]:
                    raise GlassError("Numbers changed a formula outside the edit plan")
    for sheet in actual["sheets"]:
        for table in sheet["tables"]:
            for coord, cell in table["cells"].items():
                if cell.get("error") or any(
                    isinstance(cell.get(k), str) and cell[k].strip() in ERROR_VALUES
                    for k in ("value", "formatted_value")
                ):
                    raise GlassError(
                        f"Numbers formula error at {sheet['name']}::{table['name']}!{coord}"
                    )
    for check in checks:
        _, table = resolve_table(actual, check)
        cell = table["cells"].get(check["cell"], {})
        if check["formula"] is not None:
            if cell.get("formula") != check["formula"]:
                raise GlassError("Numbers formula failed exact read-back verification")
        elif (
            cell.get("formula") is not None
            or cell.get("value") != check["value"]
            or (type(cell.get("value")) is bool) != (type(check["value"]) is bool)
        ):
            raise GlassError("Numbers cell failed read-back verification")


def snapshot_unit(session, path, before, after):
    a, b = session.journal.store_blob(before), session.journal.store_blob(after)
    return ArtifactSnapshotUnit(
        str(path),
        a,
        b,
        str(session.journal.blob_dir / a),
        str(session.journal.blob_dir / b),
    )


def apply_edits(session, instruction, anchor, context, schema_key, plan, **kwargs):
    if session.path.is_dir():
        raise GlassError(
            "Directory-bundle Numbers targets are read-only. Save as a single-file .numbers package before editing."
        )
    if schema_key != "numbers":
        raise GlassError("Invalid Numbers edit schema")
    bridge = bridge_for(session)
    if bridge is None:
        raise GlassError(
            "Numbers is required for exact IWA writes; package inspection is read-only"
        )
    signature = artifact_signature(session.path)
    if signature != context.get("artifact_sha256"):
        raise GlassConflictError("Numbers package changed while the edit was planned")
    model = validate_model(bridge.inspect(session.path))
    edits, expected, checks = validate_edits(model, plan["edits"])
    session.journal.path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="numbers-edit-", dir=session.journal.path.parent
    ) as directory:
        staged = Path(directory) / session.path.name
        before = session.path.read_bytes()
        staged.write_bytes(before)
        bridge.mutate(staged, edits)
        actual = validate_model(bridge.inspect(staged))
        verify_result(
            expected,
            actual,
            checks,
            structural=any(
                op["op"] in ("add_row", "delete_row", "rename_table") for op in edits
            ),
        )
        if artifact_signature(session.path) != signature:
            raise GlassConflictError("Numbers source changed during verification")
        if not staged.is_file():
            raise GlassError("Numbers changed the staged package representation")
        after = staged.read_bytes()
        units = (
            [snapshot_unit(session, session.path, before, after)]
            if before != after
            else []
        )
    if not units:
        raise GlassError("Numbers edit made no changes")
    return {
        "units": units,
        "verifications": {
            "ok": True,
            "numbers_read_back": True,
            "formula_errors": 0,
            "edits": edits,
        },
    }


def export_copy(session, dest_path, *, source_id="current"):
    if session.path.is_file():
        return session.journal.export_snapshot(
            session.path, dest_path, source_id=source_id
        )
    if source_id != "current":
        raise GlassError("Read-only directory bundles have no Glass snapshot history")
    dest = Path(dest_path).expanduser().resolve()
    if (
        dest.exists()
        or dest == session.path
        or dest.is_relative_to(session.path)
        or session.path.is_relative_to(dest)
    ):
        raise GlassError(
            "Numbers bundle export requires a new destination outside the source"
        )
    signature = artifact_signature(session.path)
    members = package_members(session.path)
    # Every file goes through the canonical journal's reserved-destination and
    # checkpoint checks. Publish the directory only once all members succeed.
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="numbers-export-", dir=dest.parent
    ) as directory:
        candidate = Path(directory) / dest.name
        candidate.mkdir()
        for key in members:
            source = session.path / key
            target = candidate / key
            target.parent.mkdir(parents=True, exist_ok=True)
            session.journal.export_snapshot(source, target, source_id=source_id)
        if artifact_signature(session.path) != signature:
            raise GlassConflictError("Numbers bundle changed during export")
        candidate.rename(dest)
    return {"exported_path": str(dest), "source_id": source_id}


class NumbersDesktopAdapter:
    bundle_id = "com.apple.iWork.Numbers"
    target_hint = "Whole Numbers workbook · Select a table or cells"
    quick_start = [
        ["Target", "Click a table or select cells in Numbers."],
        ["Ask", "Ask about totals, drivers, and cross-table references."],
        ["Edit live", "Describe a change. Undo edits in History."],
    ]

    def __init__(
        self,
        *,
        app_finder=None,
        osascript_runner=None,
        window_lister=None,
        app_launcher=None,
        open_timeout=60,
    ):
        self.app_finder = app_finder or partial(find_mac_app, "Numbers")
        self.bridge = NumbersBridge(osascript_runner)
        self.windows = window_lister or partial(list_cg_windows, label="Numbers")
        self.launch = app_launcher or partial(launch_mac_app, label="Numbers")
        self.open_timeout = open_timeout

    def is_available(self):
        return sys.platform == "darwin" and self.app_finder() is not None

    def target(self, path, description):
        bounds = description.get("bounds")
        if not isinstance(bounds, dict) or not all(
            k in bounds for k in ("x", "y", "width", "height")
        ):
            raise GlassError("Numbers did not return exact window bounds")
        windows = [
            w
            for w in self.windows()
            if w.get("owner_name") == "Numbers"
            and w.get("title") in {path.name, path.stem, description.get("name")}
            and all(abs(w["bounds"][k] - bounds[k]) <= 2 for k in bounds)
        ]
        if len(windows) != 1:
            raise GlassError("Cannot identify one exact Numbers document window")
        return NativeTarget(
            **{
                k: windows[0][k]
                for k in (
                    "window_id",
                    "pid",
                    "owner_name",
                    "title",
                    "bounds",
                    "screen_bounds",
                )
                if k in windows[0]
            }
        )

    def open_and_target(self, path, *, sheet=None):
        if not self.is_available():
            raise GlassError("Native Numbers requires Numbers.app on macOS")
        path = Path(path).resolve()
        if not self.bridge.call(path, "probe").get("open"):
            self.launch(Path(self.app_finder()), path)
            deadline = time.monotonic() + self.open_timeout
            while not self.bridge.call(path, "probe").get("open"):
                if time.monotonic() >= deadline:
                    raise GlassError("Timed out opening the exact Numbers workbook")
                time.sleep(0.1)
        if sheet:
            self.bridge.call(path, "navigate", {"sheet": name(sheet)})
        return self.target(path, self.bridge.call(path, "open"))

    def flush_unsaved_changes(self, target, path):
        saved = self.bridge.call(path, "flush").get("saved")
        if type(saved) is not bool:
            raise GlassError("Numbers did not acknowledge save")
        return saved

    def read_selection(self, target, path):
        loc = self.bridge.call(path, "selection")
        loc = parse_anchor(spec_for(loc))
        return {
            "label": " · ".join(
                loc[k] for k in ("sheet", "table", "range") if k in loc
            ),
            "locator": {**loc, "spec": spec_for(loc)},
        }

    def navigate_citation(self, target, path, citation):
        pill = extract_citation(citation, citation)
        if pill is None:
            return False
        return self.bridge.call(path, "navigate", pill.locator).get("selected") is True

    def reload_from_disk(self, target, path):
        return self.target(Path(path).resolve(), self.bridge.call(path, "reload"))

    def selection_anchor(self, session, locator, selected):
        loc = locator or (selected or {}).get("locator", {})
        return session.anchor(spec_for(loc)) if loc else session.anchor()

    def whole_anchor(self, session, **kwargs):
        return session.anchor()


STUDIO_SCRIPT = """
document.addEventListener('click',event=>{
 const tab=event.target.closest('[data-numbers-tab]');if(!tab)return;
 const root=tab.closest('[data-numbers-canvas]');
 root.querySelectorAll('[data-numbers-sheet]').forEach(p=>p.hidden=p.dataset.numbersSheet!==tab.dataset.numbersTab);
 root.querySelectorAll('[data-numbers-tab]').forEach(b=>b.setAttribute('aria-selected',String(b===tab)));
});
"""


def studio_state(session):
    model = inspect_workbook(session)
    if not model["complete"]:
        preview = (
            '<img alt="Numbers package preview" src="/api/media" style="max-width:100%">'
            if any(p.lower().endswith((".jpg", ".jpeg")) for p in model["previews"])
            else ""
        )
        return {
            "title": session.path.name,
            "subtitle": "Numbers package preview",
            "health": "Read-only metadata",
            "view_html": preview
            + "<p>"
            + escape(model["limitation"])
            + "</p><pre>"
            + escape("\n".join(model["tokens"]))
            + "</pre>",
        }
    tabs, panels = [], []
    for index, sheet in enumerate(model["sheets"]):
        tabs.append(
            f'<button role="tab" data-numbers-tab="{index}" aria-selected="{str(index==0).lower()}" data-glass-select="{escape("sheet:"+sheet["name"], quote=True)}">{escape(sheet["name"])}</button>'
        )
        cards = []
        for table in sheet["tables"]:
            loc = {"sheet": sheet["name"], "table": table["name"]}
            spec = spec_for(loc)
            rows = []
            for r in range(1, table["row_count"] + 1):
                cells = []
                for c in range(1, table["column_count"] + 1):
                    coord = cell_name(r, c)
                    value = table["cells"].get(coord, {})
                    text = value.get("formatted_value")
                    if text is None:
                        text = "" if value.get("value") is None else str(value["value"])
                    tag = (
                        "th"
                        if r <= table["header_row_count"]
                        or c <= table["header_column_count"]
                        else "td"
                    )
                    label = sheet["name"] + " · " + table["name"] + " · " + coord
                    cells.append(
                        f'<{tag} tabindex="0" data-glass-select="{escape(spec+"!"+coord, quote=True)}" data-glass-label="{escape(label, quote=True)}" title="{escape(value.get("formula") or coord, quote=True)}" style="padding:7px 12px;border:1px solid #cccccc">{escape(text)}</{tag}>'
                    )
                rows.append("<tr>" + "".join(cells) + "</tr>")
            cards.append(
                f'<section data-glass-select="{escape(spec, quote=True)}" data-glass-label="{escape(sheet["name"]+" · "+table["name"], quote=True)}" style="border:1px solid #cccccc;border-radius:8px;padding:16px;overflow:auto"><h3>{escape(table["name"])}</h3><table style="border-collapse:collapse">'
                + "".join(rows)
                + "</table></section>"
            )
        panels.append(
            f'<div data-numbers-sheet="{index}" {"hidden" if index else ""}><div style="display:flex;flex-wrap:wrap;align-items:start;gap:24px;padding:24px 0">'
            + "".join(cards)
            + "</div></div>"
        )
    read_only = session.path.is_dir() or bridge_for(session) is None
    return {
        "title": session.path.name,
        "subtitle": f'{len(model["sheets"])} sheets',
        "health": "Read-only inspection" if read_only else "Ready",
        "view_html": '<div data-numbers-canvas><nav role="tablist" aria-label="Sheets" style="display:flex;gap:12px">'
        + "".join(tabs)
        + "</nav>"
        + "".join(panels)
        + "</div>",
        "script": STUDIO_SCRIPT,
    }


def studio_media(session, query):
    members = package_members(session.path)
    for key in (
        "preview.jpg",
        "preview.jpeg",
        "QuickLook/Thumbnail.jpg",
        "QuickLook/Preview.jpg",
    ):
        if key in members:
            return members[key], "image/jpeg", {}
    return None


_SCALAR = {"type": ["string", "number", "boolean", "null"]}
EDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["op", "sheet", "table"],
    "properties": {
        "op": {
            "type": "string",
            "enum": ["set_cell", "set_range", "add_row", "delete_row", "rename_table"],
        },
        **{
            k: {"type": "string"}
            for k in ("sheet", "table", "cell", "range", "formula", "new_name")
        },
        "value": _SCALAR,
        **{k: {"type": "integer"} for k in ("at", "row")},
        "values": {"type": "array", "items": _SCALAR},
        "values_2d": {"type": "array", "items": {"type": "array", "items": _SCALAR}},
    },
}

SURFACE_ADAPTER = GlassSurfaceAdapter(
    kind="numbers",
    anchor_kind="numbers_range",
    suffixes=(".numbers",),
    requires_local_file=True,
    allows_package_dir=True,
    whole_label="Whole Numbers workbook",
    target_hint=NumbersDesktopAdapter.target_hint,
    quick_start=NumbersDesktopAdapter.quick_start,
    subject_singular="selected table or cells",
    subject_plural="Numbers tables",
    grammar=GRAMMAR,
    edit_schemas={"numbers": EDIT_SCHEMA},
    default_schema_key="numbers",
    parse_anchor=parse_anchor,
    extract_citation=extract_citation,
    target_briefing=target_briefing,
    build_context=build_context,
    apply_edits=apply_edits,
    export_copy=export_copy,
    desktop_adapter_factory=lambda session, args: NumbersDesktopAdapter(),
    studio_state=studio_state,
    studio_media=studio_media,
)
