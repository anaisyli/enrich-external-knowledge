"""Read every ops file a project has into one plain shape, with the features an AI needs to tell what each part is.

Reads only. Writes only inside <ops folder>/识别/:
  units.json      every file and its parts (sheets, text sections), with column features, colours, comments, legend lines
  rows.jsonl      every row / line, with each cell's fill and font colour
  读取摘要.md      the same, short, for the AI to read before writing 识别决定.json

Files come from three places: <ops folder>/原件/** (where they belong), files loose in the SEO-Runs project folder,
and rows the screening marked seo_ops / competitor (ops files that were mixed into the client's raw folder).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ops_common import (OPS_FOLDER, WORK, OpsError, column_letter, resolve_dirs, short_id,  # noqa: E402
                        write_json, write_text)

TABLE = {".xlsx", ".xlsm", ".csv", ".tsv"}
TEXT = {".txt", ".md", ".docx", ".pdf"}
IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
UNSUPPORTED = {".xls": "旧版 Excel，请另存为 .xlsx 后放回原件", ".doc": "旧版 Word，请另存为 .docx 后放回原件",
               ".et": "WPS 表格，请另存为 .xlsx", ".wps": "WPS 文字，请另存为 .docx"}
SCREEN_CODES = {"seo_ops", "suspect_seo_ops", "competitor", "suspect_competitor"}
MAX_ROWS = 5000
EXCEL_ERRORS = {"#N/A", "#REF!", "#VALUE!", "#DIV/0!", "#NAME?", "#NULL!", "#NUM!"}
LEGEND = re.compile(r"红|黄|绿|蓝|橙|紫|灰|颜色|底色|标色|标红|标黄|标绿|高亮|删除|删掉|替换|以.{1,8}为准|优先|不要写|不写")
QUESTION = re.compile(r"[?？]\s*$|^(how|what|which|why|when|where|who|is|are|can|does|do|should|top\s*\d)\b|^(哪些|哪家|如何|怎么|什么|为什么|是否)", re.I)
URL = re.compile(r"^\s*(https?://|www\.)\S+", re.I)
CJK = re.compile(r"[\u4e00-\u9fff]")
NUMBER = re.compile(r"^\s*[-+]?[\d,.]+%?\s*$")
HEADING = re.compile(r"^\s*(#{1,6}\s+|[一二三四五六七八九十]+[、.．]|第[一二三四五六七八九十\d]+[章节部分]|\d+(\.\d+)*[、.．]?\s*\S.{0,40}[：:]\s*$|[^。.!！?？]{1,40}[：:]\s*$)")
BULLET = re.compile(r"^\s*([-*•·]|\d+[.、)）]|[（(]\d+[)）])\s*")


def batch_of(path: Path, base: Path | None) -> str:
    """原件/<日期>/… gives the batch date; otherwise the file's modified date."""
    if base is not None:
        for part in path.relative_to(base).parts[:-1]:
            m = re.search(r"(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})", part)
            if m:
                return "-".join(m.groups())
    return date.fromtimestamp(path.stat().st_mtime).isoformat()


def find_files(ops_dir: Path, screens: list[Path]) -> list[dict[str, Any]]:
    files, seen = [], set()

    def add(path: Path, origin: str, base: Path | None, note: str = "") -> None:
        key = str(path).casefold()
        if key in seen or path.name.startswith(("~$", ".")):
            return
        seen.add(key)
        files.append({"path": path, "origin": origin, "batch": batch_of(path, base) if path.exists() else "", "note": note})

    originals = ops_dir / "原件"
    if originals.is_dir():
        for path in sorted(p for p in originals.rglob("*") if p.is_file()):
            add(path, "原件", originals)
    project = ops_dir.parent
    if project.is_dir():
        for path in sorted(p for p in project.iterdir() if p.is_file()):
            if path.suffix.lower() in TABLE | TEXT | IMAGE | set(UNSUPPORTED):
                add(path, "项目文件夹", None, f"放在项目文件夹里，建议挪进 {OPS_FOLDER}\\原件\\<日期>\\")
    for screen in screens:
        listing, setting = screen / "初筛清单.csv", screen / "初筛设置.json"
        if not listing.is_file():
            continue
        try:
            roots = json.loads(setting.read_text(encoding="utf-8")).get("roots", {}) if setting.is_file() else {}
        except ValueError:
            roots = {}
        with listing.open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if row.get("原因代码") not in SCREEN_CODES:
                    continue
                rel = row.get("相对位置", "")
                if row.get("根目录") == "解压":  # archive members are unpacked under 02_初筛记录/解压/<archive id>/
                    path = screen / "解压" / row.get("所属压缩包", "") / rel
                else:
                    path = Path(roots.get(row.get("根目录", ""), "")) / rel
                add(path, "初筛", None, f"初筛判为 {row.get('原因代码')}（{row.get('编号', '')}）")
    return files


def text_features(values: list[str]) -> dict[str, Any]:
    values = [v for v in values if v]
    if not values:
        return {"n": 0}
    n = len(values)
    return {"n": n, "avg_len": round(sum(len(v) for v in values) / n, 1),
            "url": round(sum(bool(URL.match(v)) for v in values) / n, 2),
            "question": round(sum(bool(QUESTION.search(v)) for v in values) / n, 2),
            "cjk": round(sum(bool(CJK.search(v)) for v in values) / n, 2),
            "number": round(sum(bool(NUMBER.match(v)) for v in values) / n, 2),
            "distinct": len(set(values))}


def colour(value: Any, font: bool = False) -> str:
    rgb = getattr(value, "rgb", None)
    if not isinstance(rgb, str) or len(rgb) != 8 or rgb in {"00000000", "FFFFFFFF", "FF000000"}:
        return ""
    if font:  # near-black or link-blue text is pasted styling, not a mark
        r, g, b = (int(rgb[k:k + 2], 16) for k in (2, 4, 6))
        if max(r, g, b) < 0x70 or rgb in {"FF0000FF", "FF0563C1", "FF0070C0", "FF800080", "FF954F72"}:  # + visited-link purple
            return ""
    return rgb


def cell_text(value: Any) -> str:
    if value is None or (isinstance(value, str) and value.strip() in EXCEL_ERRORS):
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\s+", " ", str(value)).strip()


def table_unit(uid: str, name: str, grid: list[list[str]], fills: list[list[str]] | None = None,
               fonts: list[list[str]] | None = None, comments: list[dict] | None = None, merged: int = 0) -> tuple[dict, list[dict]]:
    truncated = len(grid) > MAX_ROWS
    grid = grid[:MAX_ROWS]
    width = max((len(r) for r in grid), default=0)
    first = [i for i, r in enumerate(grid[:15]) if sum(bool(c) for c in r) >= 1]
    best = max((sum(bool(c) for c in grid[i]) for i in first), default=0)
    header_row = next((i for i in first if sum(bool(c) for c in grid[i]) >= max(2, best * 0.6)), first[0] if first else 0)
    rows, columns, colour_count, colour_sample, legends = [], [], Counter(), {}, []
    for i, cells in enumerate(grid):
        f = (fills or [[]] * len(grid))[i] if fills else []
        t = (fonts or [[]] * len(grid))[i] if fonts else []
        if any(cells) or any(f):
            rows.append({"unit": uid, "row": i + 1, "cells": cells, "fills": f, "fonts": t})
        for j, c in enumerate(cells):
            if c and 6 <= len(c) <= 200 and LEGEND.search(c) and sum(bool(x) for x in cells) <= 2:
                legends.append(f"{column_letter(j)}{i + 1}: {c}")
        for j, rgb in enumerate(list(f) + list(t)):
            if rgb and i > header_row:  # a coloured header is decoration, not a mark on data
                kind = "底色" if j < len(f) else "字色"
                key = f"{kind}:{rgb}"
                colour_count[key] += 1
                if key not in colour_sample:
                    jj = j if j < len(f) else j - len(f)
                    colour_sample[key] = f"{column_letter(jj)}{i + 1}={(cells[jj] if jj < len(cells) else '')[:40]}"
    for j in range(width):
        values = [r[j] for r in grid[header_row + 1:] if j < len(r)]
        header = grid[header_row][j] if header_row < len(grid) and j < len(grid[header_row]) else ""
        feats = text_features(values)
        if feats["n"] or header:
            columns.append({"col": column_letter(j), "header": header, **feats,
                            "samples": list(dict.fromkeys(v for v in values if v))[:5]})
    unit = {"id": uid, "kind": "table", "name": name, "rows": len(grid), "header_row_guess": header_row + 1,
            "columns": columns, "colours": [{"colour": k, "cells": v, "sample": colour_sample[k]} for k, v in colour_count.most_common()],
            "comments": (comments or [])[:30], "legend_lines": legends[:20], "merged_ranges": merged, "truncated": truncated}
    return unit, rows


def read_xlsx(path: Path, fid: str) -> tuple[list[dict], list[dict]]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    units, rows = [], []
    for k, ws in enumerate(wb.worksheets):
        grid, fills, fonts, comments = [], [], [], []
        for r in ws.iter_rows(max_row=min(ws.max_row or 0, MAX_ROWS + 1)):
            grid.append([cell_text(c.value) for c in r])
            fills.append([colour(c.fill.fgColor) if c.fill is not None and c.fill.fill_type else "" for c in r])
            fonts.append([colour(c.font.color, font=True) if c.font is not None and c.font.color is not None else "" for c in r])
            for c in r:
                if c.comment is not None:
                    comments.append({"cell": c.coordinate, "text": cell_text(c.comment.text)[:300]})
        while grid and not any(grid[-1]) and not any(fills[-1]):
            grid.pop(), fills.pop(), fonts.pop()
        trim = max((max((j for j, v in enumerate(r) if v), default=-1) for r in grid), default=-1)
        trim = max(trim, max((max((j for j, v in enumerate(r) if v), default=-1) for r in fills), default=-1))
        grid, fills, fonts = [r[:trim + 1] for r in grid], [r[:trim + 1] for r in fills], [r[:trim + 1] for r in fonts]
        unit, unit_rows = table_unit(f"{fid}#S{k + 1}", ws.title, grid, fills, fonts, comments, len(ws.merged_cells.ranges))
        units.append(unit)
        rows.extend(unit_rows)
    return units, rows


def decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_csv(path: Path, fid: str) -> tuple[list[dict], list[dict]]:
    text = decode(path.read_bytes())
    delimiter = "\t" if path.suffix.lower() == ".tsv" or text.count("\t") > text.count(",") else ","
    grid = [[cell_text(c) for c in r] for r in csv.reader(io.StringIO(text), delimiter=delimiter)]
    unit, rows = table_unit(f"{fid}#S1", path.stem, grid)
    return [unit], rows


def text_lines(path: Path) -> tuple[list[tuple[str, bool]], list[list[list[str]]]]:
    """(lines with an is-heading flag, tables) for txt / md / docx / pdf."""
    suffix = path.suffix.lower()
    tables: list[list[list[str]]] = []
    if suffix == ".docx":
        import docx
        doc = docx.Document(str(path))
        lines = []
        for p in doc.paragraphs:
            text = cell_text(p.text)
            if text:
                style = (p.style.name if p.style is not None else "") or ""
                lines.append((text, style.lower().startswith(("heading", "title")) or style.startswith("标题") or bool(HEADING.match(text))))
        tables = [[[cell_text(c.text) for c in r.cells] for r in t.rows] for t in doc.tables]
        return lines, tables
    if suffix == ".pdf":
        from pypdf import PdfReader
        raw = "\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages[:60])
    else:
        raw = decode(path.read_bytes())
    lines = []
    for line in raw.splitlines():
        text = line.strip()
        if text:
            lines.append((text, bool(HEADING.match(text)) and len(text) <= 60))
    return lines, tables


def read_text(path: Path, fid: str) -> tuple[list[dict], list[dict]]:
    lines, tables = text_lines(path)
    uid = f"{fid}#T1"
    rows, path_stack, headings, legends = [], [], [], []
    for i, (text, is_heading) in enumerate(lines[:MAX_ROWS]):
        if is_heading:
            level = len(text) - len(text.lstrip("#")) if text.startswith("#") else (1 if re.match(r"^[一二三四五六七八九十]+[、.．]", text) else 2)
            path_stack = [h for h in path_stack if h[0] < level] + [(level, text.lstrip("# ").strip())]
            headings.append(text[:80])
        elif len(text) <= 200 and LEGEND.search(text):
            legends.append(f"L{i + 1}: {text}")
        rows.append({"unit": uid, "row": i + 1, "text": text, "heading": is_heading,
                     "heading_path": [h[1] for h in path_stack] if not is_heading else [h[1] for h in path_stack[:-1]]})
    body = [t for t, h in lines if not h]
    unit = {"id": uid, "kind": "text", "name": path.stem, "rows": len(lines), "headings": headings[:60],
            "features": text_features([BULLET.sub("", t) for t in body]), "legend_lines": legends[:20],
            "samples": [t[:120] for t in body[:12]], "pipe_lines": sum("|" in t for t in body), "truncated": len(lines) > MAX_ROWS}
    units, out_rows = [unit], rows
    for k, grid in enumerate(tables):
        table, table_rows = table_unit(f"{fid}#D{k + 1}", f"{path.stem} 表{k + 1}", grid)
        units.append(table)
        out_rows.extend(table_rows)
    return units, out_rows


def read_file(entry: dict[str, Any]) -> tuple[dict[str, Any], list[dict]]:
    path: Path = entry["path"]
    fid = short_id(str(path).casefold())
    record = {"file_id": fid, "path": str(path), "origin": entry["origin"], "batch": entry["batch"], "note": entry["note"],
              "ext": path.suffix.lower(), "status": "ok", "units": []}
    suffix = path.suffix.lower()
    if not path.is_file():
        record.update(status="missing", reason="文件不在了（初筛之后被移走或改名）")
        return record, []
    if suffix in UNSUPPORTED:
        record.update(status="unsupported", reason=UNSUPPORTED[suffix])
        return record, []
    if suffix in IMAGE:
        record.update(status="needs_vision", reason="图片：请 AI 直接看图，按看到的内容写识别决定")
        return record, []
    try:
        if suffix in {".xlsx", ".xlsm"}:
            units, rows = read_xlsx(path, fid)
        elif suffix in {".csv", ".tsv"}:
            units, rows = read_csv(path, fid)
        elif suffix in TEXT:
            units, rows = read_text(path, fid)
        else:
            record.update(status="unsupported", reason=f"不认识的格式 {suffix}")
            return record, []
    except Exception as exc:  # a broken file must not stop the others
        record.update(status="error", reason=f"{type(exc).__name__}: {exc}"[:300])
        return record, []
    record["units"] = units
    return record, rows


def digest(result: dict[str, Any]) -> str:
    out = ["# 运营资料读取摘要", "", f"读取于 {result['generated_at']}；共 {len(result['files'])} 个文件。",
           "按 references/ops-categories.md 给每个部分写 识别决定.json。", ""]
    for f in result["files"]:
        out.append(f"## {f['file_id']} {Path(f['path']).name}（{f['origin']}，批次 {f['batch']}）")
        if f["note"]:
            out.append(f"- 说明：{f['note']}")
        if f["status"] != "ok":
            out.extend([f"- 状态：{f['status']}：{f.get('reason', '')}", ""])
            continue
        for u in f["units"]:
            out.append(f"### {u['id']} {u['kind']}：{u['name']}（{u['rows']} 行{'，已截断' if u.get('truncated') else ''}）")
            if u["kind"] == "table":
                out.append(f"- 表头猜测：第 {u['header_row_guess']} 行；合并格 {u['merged_ranges']} 处")
                for c in u["columns"][:20]:
                    feats = "、".join(f"{k}={c[k]}" for k in ("n", "avg_len", "url", "question", "cjk", "number") if k in c)
                    out.append(f"  - {c['col']}「{c['header'][:30]}」{feats}；例：{' / '.join(s[:40] for s in c['samples'][:3])}")
                for c in u["colours"][:8]:
                    out.append(f"- 颜色 {c['colour']}：{c['cells']} 格，例 {c['sample']}")
                for c in u["comments"][:5]:
                    out.append(f"- 批注 {c['cell']}：{c['text'][:80]}")
            else:
                if u["headings"]:
                    out.append(f"- 标题：{' / '.join(h[:30] for h in u['headings'][:15])}")
                feats = u["features"]
                out.append(f"- 正文特征：{json.dumps(feats, ensure_ascii=False)}；含“|”的行 {u['pipe_lines']}")
                out.extend(f"  - {s}" for s in u["samples"][:6])
            out.extend(f"- 可能的说明：{line[:120]}" for line in u["legend_lines"][:6])
        out.append("")
    return "\n".join(out) + "\n"


def run(vault: Path | None, ops_dir: Path | None, screen_dirs: list[Path]) -> dict[str, Any]:
    ops_dir, screens = resolve_dirs(vault, ops_dir, screen_dirs)
    files, all_rows = [], []
    for entry in find_files(ops_dir, screens):
        record, rows = read_file(entry)
        files.append(record)
        all_rows.extend(rows)
    result = {"schema": "ops-units.v1", "generated_at": datetime.now().isoformat(timespec="seconds"),
              "ops_dir": str(ops_dir), "screen_dirs": [str(s) for s in screens], "vault": str(vault) if vault else "", "files": files}
    work = ops_dir / WORK
    write_json(work / "units.json", result)
    write_text(work / "rows.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_rows))
    write_text(work / "读取摘要.md", digest(result))
    status = Counter(f["status"] for f in files)
    return {"ops_dir": str(ops_dir), "files": len(files), "units": sum(len(f["units"]) for f in files), "status": dict(status),
            "digest": str(work / "读取摘要.md"),
            "next": "读 读取摘要.md 和 references/ops-categories.md，写 识别/识别决定.json，再运行 ops_normalize.py" if files
            else f"没有找到运营资料：请把优化师给的文件放进 {ops_dir}\\原件\\<日期>\\，没有就走按产品线出题"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--vault", type=Path, help="知识库目录，用来自动找 SEO-Runs 项目文件夹")
    parser.add_argument("--ops-dir", type=Path, help="SEO-Runs\\<项目>\\03_运营策划（找不到时必填）")
    parser.add_argument("--screen-dir", type=Path, action="append", default=[], help="额外的 02_初筛记录 文件夹，可多次")
    args = parser.parse_args(argv)
    if args.vault is None and args.ops_dir is None:
        parser.error("要么给 --vault，要么给 --ops-dir")
    try:
        print(json.dumps(run(args.vault, args.ops_dir, args.screen_dir), ensure_ascii=False, indent=2))
    except OpsError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
