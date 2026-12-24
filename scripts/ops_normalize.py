"""Turn the AI's 识别决定.json into one uniform list (运营输入.jsonl) plus a page a person can check (识别结果.md).

The AI decides per part (sheet / column / text section), not per row; this script expands every row by those decisions,
applies the colour meanings the AI read from the file's own legend, and stops for a person only when something is
ambiguous: an undecided part, a colour nobody explained, low confidence, a file that is really client knowledge,
or an open question.

Writes only inside the ops folder. Never touches the knowledge base, kb-config.json or the client's raw folder.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ops_common import (ACTIONS, CATEGORIES, WORK, OpsError, column_index, column_letter, domain_of,  # noqa: E402
                        own_domains, read_json, write_json, write_text)

ROLES = {"keyword", "keyword_zh", "keyword_en", "topic", "topic_zh", "topic_en", "question", "question_zh", "question_en",
         "competitor_name", "competitor_url", "keyword_or_url", "demand", "plan", "product_line", "priority", "month",
         "geo_level", "note", "ignore"}
COLOUR_MEANINGS = ACTIONS - {"keep", "pending"} | {"ignore", "keep"}
NO_ITEMS = {"writing_rule", "legend", "knowledge", "irrelevant"}
RANK = {"delete": 0, "out_of_scope": 1, "replace_device": 2, "pending": 3, "priority_high": 4, "keep": 5}
CJK = re.compile(r"[\u4e00-\u9fff]")
URL = re.compile(r"^\s*(https?://|www\.)\S+", re.I)
NUMBER = re.compile(r"^\s*[-+]?[\d,.]+%?\s*$")
BULLET = re.compile(r"^\s*([-*•·]|\d+[.、)）]|[（(]\d+[)）])\s*")
SPLIT = re.compile(r"\s*[|、；;，]\s*")


def zh_en(text: str) -> tuple[str, str]:
    """'concrete screw 水泥螺丝' -> ('水泥螺丝', 'concrete screw'); one language -> that side only."""
    text = text.strip()
    if not CJK.search(text):
        return "", text
    first = CJK.search(text).start()
    latin = text[:first].strip(" ：:-/（(")
    if latin and re.search(r"[A-Za-z]", latin) and not CJK.search(text[:first]):
        return text[first:].strip(), latin
    return text, ""


def load(ops_dir: Path) -> tuple[dict, list[dict], dict]:
    work = ops_dir / WORK
    units = read_json(work / "units.json")
    if not units:
        raise OpsError(f"没有 {work / 'units.json'}：先运行 ops_read.py")
    decisions = read_json(work / "识别决定.json")
    if decisions is None:
        raise OpsError(f"没有 {work / '识别决定.json'}，或不是合法 JSON：按 references/ops-categories.md 写好再运行")
    rows = [json.loads(line) for line in (work / "rows.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    return units, rows, decisions


def validate(units: dict, decisions: dict) -> list[str]:
    errors = []
    known_units = {u["id"]: u for f in units["files"] for u in f["units"]}
    known_files = {f["file_id"] for f in units["files"]}
    for uid, d in (decisions.get("units") or {}).items():
        if uid not in known_units:
            errors.append(f"{uid}：units.json 里没有这个部分（编号写错了？）")
            continue
        if d.get("category") not in CATEGORIES:
            errors.append(f"{uid}：category「{d.get('category')}」不在 {sorted(CATEGORIES)}")
        for col, role in (d.get("columns") or {}).items():
            if role not in ROLES:
                errors.append(f"{uid} 列 {col}：role「{role}」不在 {sorted(ROLES)}")
            if not re.fullmatch(r"[A-Za-z]{1,3}", col):
                errors.append(f"{uid}：列名「{col}」要用字母，如 A、B")
        for key, meaning in (d.get("colors") or {}).items():
            if meaning not in COLOUR_MEANINGS:
                errors.append(f"{uid} 颜色 {key}：含义「{meaning}」不在 {sorted(COLOUR_MEANINGS)}")
            if not re.fullmatch(r"(底色|字色):[0-9A-Fa-f]{8}", key):
                errors.append(f"{uid}：颜色要写成「底色:FFFF0000」或「字色:FFFF0000」，不是「{key}」")
        for heading, category in (d.get("sections") or {}).items():
            if category not in CATEGORIES:
                errors.append(f"{uid} 段落「{heading}」：category「{category}」不在 {sorted(CATEGORIES)}")
        if d.get("category") == "mixed" and known_units[uid]["kind"] == "table" and not d.get("columns"):
            errors.append(f"{uid}：mixed 的表要用 columns 说明每列是什么")
    for fid, d in (decisions.get("files") or {}).items():
        if fid not in known_files:
            errors.append(f"文件 {fid}：units.json 里没有")
        elif d.get("category") not in CATEGORIES:
            errors.append(f"文件 {fid}：category「{d.get('category')}」不在 {sorted(CATEGORIES)}")
    return errors


def row_action(row: dict, cols: set[int], colours: dict[str, str], unknown: Counter, samples: dict, uid: str) -> str:
    found = []
    for kind, values in (("底色", row.get("fills") or []), ("字色", row.get("fonts") or [])):
        for j, rgb in enumerate(values):
            if not rgb or (cols and j not in cols):
                continue
            key = f"{kind}:{rgb}"
            meaning = colours.get(key) or colours.get(key.upper())
            if meaning is None:
                unknown[(uid, key)] += 1
                samples.setdefault((uid, key), f"{column_letter(j)}{row['row']}")
                found.append("pending")
            elif meaning != "ignore":
                found.append(meaning)
    return min(found, key=RANK.get) if found else "keep"


def item(kind: str, text: str, base: dict, lang: str = "") -> dict | None:
    text = BULLET.sub("", text or "").strip().strip("[]【】\"“”'")
    text = text.strip()
    if not text or NUMBER.match(text):
        return None
    out = {"type": kind, **base}
    if kind == "competitor":
        if URL.match(text):
            out["domain"] = domain_of(text)
        else:
            out["name"] = text
        return out
    if lang == "zh":
        out["zh"] = text
    elif lang == "en":
        out["en"] = text
    else:
        zh, en = zh_en(text)
        out.update({k: v for k, v in (("zh", zh), ("en", en)) if v})
    return out


def expand_table(uid: str, unit: dict, d: dict, rows: list[dict], file: dict, unknown: Counter, samples: dict) -> list[dict]:
    header_row = int(d["header_row"]) if "header_row" in d else int(unit.get("header_row_guess") or 1)  # 0 = no header
    columns = {column_index(c): r for c, r in (d.get("columns") or {}).items()}
    used = {j for j, r in columns.items() if r != "ignore"}
    skip = {str(v).strip().casefold() for v in d.get("skip_values") or []}
    header_cells = {c.strip().casefold() for r in rows if r["row"] == header_row for c in r.get("cells", []) if c}
    skip |= header_cells
    fill = {column_index(c) for c in d.get("fill_down") or []}
    carry: dict[int, str] = {}
    colours = d.get("colors") or {}
    out = []
    for r in rows:
        if r["row"] <= header_row:
            continue
        cells = list(r.get("cells") or [])
        for j in fill:
            while len(cells) <= j:
                cells.append("")
            if cells[j]:
                carry[j] = cells[j]
            elif j in carry and any(cells[k] for k in used if k < len(cells) and k not in fill):
                cells[j] = carry[j]
        values = {j: cells[j] for j in columns if j < len(cells) and cells[j] and cells[j].strip().casefold() not in skip}
        if not values:
            continue
        base = {"product_line": d.get("product_line", ""), "action": row_action(r, used, colours, unknown, samples, uid),
                "source": {"file": Path(file["path"]).name, "unit": uid, "sheet": unit["name"], "row": r["row"]},
                "batch": file["batch"], "origin": file["origin"]}
        for j, role in columns.items():
            if role in {"product_line", "priority", "month", "note", "geo_level"} and j in values:
                base[role] = values[j]
        grouped: dict[str, dict[str, str]] = defaultdict(dict)
        for j, role in columns.items():
            if j not in values or role in {"product_line", "priority", "month", "note", "geo_level", "ignore"}:
                continue
            text = values[j]
            if role == "keyword_or_url":
                made = item("competitor" if URL.match(text) else "keyword", text, base)
                out.extend([made] if made else [])
            elif role in {"competitor_name", "competitor_url"}:
                made = item("competitor", text, base)
                out.extend([made] if made else [])
            elif role in {"demand", "plan"}:
                made = item(role, text, base)
                out.extend([made] if made else [])
            else:
                kind, _, lang = role.partition("_")
                grouped[kind][lang or "auto"] = text
        for kind, langs in grouped.items():
            target = {"keyword": "keyword", "topic": "topic", "question": "geo_question"}[kind]
            merged = {"type": target, **base}
            for lang, text in langs.items():
                made = item(target, text, {}, "" if lang == "auto" else lang)
                if made:
                    merged.update({k: v for k, v in made.items() if k in {"zh", "en"}})
            if "zh" in merged or "en" in merged:
                out.append(merged)
    return out


def expand_text(uid: str, unit: dict, d: dict, rows: list[dict], file: dict) -> list[dict]:
    sections = d.get("sections") or {}
    splitter = re.compile(r"\s*" + re.escape(d["split"]) + r"\s*") if d.get("split") else SPLIT
    skip = {str(v).strip().casefold() for v in d.get("skip_values") or []}
    out = []
    for r in rows:
        if r.get("heading") or "text" not in r or r["text"].strip().casefold() in skip:
            continue
        path = r.get("heading_path") or []
        category = d.get("category")
        for heading, cat in sections.items():
            if any(h.startswith(heading) or heading in h for h in path):
                category = cat
        if category in NO_ITEMS or category == "mixed":
            continue
        base = {"product_line": d.get("product_line", ""), "group": " > ".join(path), "action": "keep",
                "source": {"file": Path(file["path"]).name, "unit": uid, "row": r["row"]}, "batch": file["batch"], "origin": file["origin"]}
        text = BULLET.sub("", r["text"]).strip()
        kind = {"geo_question": "geo_question"}.get(category, category)
        pieces = splitter.split(text) if kind == "keyword" else [text]
        for piece in pieces:
            made = item(kind if kind in {"keyword", "topic", "geo_question", "competitor", "demand", "plan"} else "topic", piece, base)
            out.extend([made] if made else [])
    return out


def dedupe(items: list[dict]) -> list[dict]:
    seen, out = set(), []
    for i in items:
        key = (i["type"], i.get("zh", "").casefold(), i.get("en", "").casefold(), i.get("name", "").casefold(), i.get("domain", ""), i["action"])
        if key in seen:
            continue
        seen.add(key)
        out.append({k: v for k, v in i.items() if v not in ("", None)})
    return out


def report(units: dict, decisions: dict, items: list[dict], stops: list[str], parts: list[list[str]], knowledge: list[str],
           competitors: dict, misplaced: list[str]) -> str:
    by_type = Counter(i["type"] for i in items)
    by_action = Counter(i["action"] for i in items)
    out = ["# 运营资料识别结果", "", "<!-- enrich-external-knowledge ops_normalize -->", "",
           f"生成于 {datetime.now().isoformat(timespec='seconds')}；{len(units['files'])} 个文件，{len(items)} 条。", "",
           f"**状态：{'需要人看 ' + str(len(stops)) + ' 处，看完改 识别/识别决定.json 后重跑' if stops else '没有歧义，可以直接出题'}**", ""]
    if stops:
        out += ["## 需要你看", ""] + [f"- {s}" for s in stops] + [""]
    out += ["## 各部分怎么认的", "", "| 文件 | 部分 | 认成 | 条目 | 删除 | 待定 | 备注 |", "| --- | --- | --- | ---: | ---: | ---: | --- |"]
    out += [f"| {' | '.join(p)} |" for p in parts]
    out += ["", "## 条目统计", "", "| 类型 | 条数 |", "| --- | ---: |"]
    out += [f"| {CATEGORIES.get(k, k)} | {v} |" for k, v in by_type.most_common()]
    out += ["", "| 处理 | 条数 |", "| --- | ---: |"] + [f"| {k} | {v} |" for k, v in by_action.most_common()]
    if knowledge:
        out += ["", "## 其实是客户知识，要退回建库", "",
                "脚本不会复制这些文件。请人工放进客户原始资料目录，再重跑 `screen_sources.py scan`。", ""]
        out += [f"- `{k}`" for k in knowledge]
    out += ["", "## 竞品候选", "", "只用来在外部调研时排除来源，**不会写进 kb-config.json 的 deny_terms**。要同步给建库删词，需人工确认后单独处理。", ""]
    out += [f"- 网站：{', '.join(competitors['domains']) or '无'}", f"- 名称：{', '.join(competitors['names']) or '无'}"]
    if competitors["own_excluded"]:
        out.append(f"- 已排除客户自己的网站：{', '.join(competitors['own_excluded'])}")
    if misplaced:
        out += ["", "## 放错位置的文件", ""] + [f"- {m}" for m in misplaced]
    if decisions.get("questions"):
        out += ["", "## AI 的疑问", ""] + [f"- {q}" for q in decisions["questions"]]
    return "\n".join(out) + "\n"


def run(ops_dir: Path, vault: Path | None = None) -> dict[str, Any]:
    units, rows, decisions = load(ops_dir)
    errors = validate(units, decisions)
    if errors:
        raise OpsError("识别决定.json 有错：\n- " + "\n- ".join(errors))
    by_unit: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_unit[r["unit"]].append(r)
    unit_d, file_d = decisions.get("units") or {}, decisions.get("files") or {}
    items, stops, parts, knowledge, misplaced = [], [], [], [], []
    blocking: list[str] = []  # undecided or unsure parts: topic_plan.py will not plan from these until fixed
    unknown: Counter = Counter()
    samples: dict = {}
    for f in units["files"]:
        name = Path(f["path"]).name
        if f["origin"] == "项目文件夹":
            misplaced.append(f"`{f['path']}`：{f['note']}")
        fd = file_d.get(f["file_id"])
        if f["status"] != "ok" or not f["units"]:
            if fd is None:
                stops.append(f"{name}：{f['status']}（{f.get('reason', '')}），还没有判断。看过后在 files 里写它是什么")
                blocking.append(stops[-1])
                parts.append([name, "整个文件", "未判断", "0", "0", "0", f.get("reason", "")])
                continue
        if fd is not None:
            if fd["category"] == "knowledge":
                where = "已在原始资料里，被初筛判成运营资料；请在初筛里改判后重跑 scan" if f["origin"] == "初筛" else "请人工放进原始资料目录后重跑 scan"
                knowledge.append(f"{f['path']}（{where}）")
            if fd.get("confidence") == "low":
                stops.append(f"{name}：AI 拿不准（{fd.get('note', '')}）")
                blocking.append(stops[-1])
            if f["status"] != "ok" or fd["category"] in NO_ITEMS:
                # A picture or an unreadable file: the AI may type what it saw as items.
                base = {"action": "keep", "source": {"file": name, "unit": f["file_id"]}, "batch": f["batch"], "origin": f["origin"]}
                typed = [{**base, **{k: v for k, v in i.items() if k in {"type", "zh", "en", "name", "domain", "product_line", "priority", "note"}}}
                         for i in fd.get("items") or [] if i.get("type") in {"topic", "keyword", "geo_question", "competitor", "demand", "plan"}]
                items.extend(typed)
                parts.append([name, "整个文件", CATEGORIES[fd["category"]], str(len(typed)), "0", "0", fd.get("note", "")])
                continue
        for u in f["units"]:
            d = unit_d.get(u["id"])
            if d is None:
                if u["rows"] == 0:
                    continue
                stops.append(f"{name} / {u['name']}（{u['id']}）：还没有判断")
                blocking.append(stops[-1])
                parts.append([name, u["name"], "未判断", "0", "0", "0", ""])
                continue
            if d.get("confidence") == "low":
                stops.append(f"{name} / {u['name']}：AI 拿不准（{d.get('note', '')}）")
                blocking.append(stops[-1])
            if d["category"] == "knowledge":
                where = "已在原始资料里，被初筛判成运营资料；请在初筛里改判后重跑 scan" if f["origin"] == "初筛" else "请人工放进原始资料目录后重跑 scan"
                knowledge.append(f"{f['path']}（{u['name']}；{where}）")
            made = [] if d["category"] in NO_ITEMS and not d.get("sections") else (
                expand_table(u["id"], u, d, by_unit[u["id"]], f, unknown, samples) if u["kind"] == "table"
                else expand_text(u["id"], u, d, by_unit[u["id"]], f))
            items.extend(made)
            acts = Counter(i["action"] for i in made)
            parts.append([name, u["name"], CATEGORIES[d["category"]], str(len(made)), str(acts["delete"]), str(acts["pending"]),
                          (d.get("note") or "")[:60]])
    stops.extend(f"其实是客户知识，要退回建库：{k}" for k in knowledge)
    by_file: dict[tuple[str, str], list] = defaultdict(lambda: [0, []])  # one line per file and colour, not per sheet
    for (uid, key), count in unknown.items():
        entry = by_file[(uid.split("#")[0], key)]
        entry[0] += count
        entry[1].append(f"{uid} 例 {samples[(uid, key)]}")
    names = {f["file_id"]: Path(f["path"]).name for f in units["files"]}
    for (fid, key), (count, where) in by_file.items():
        stops.append(f"{names.get(fid, fid)}：{count} 行带 {key}，文件里没说明这个颜色的意思（{'；'.join(where[:4])}"
                     f"{' 等' if len(where) > 4 else ''}）。在这些部分的 colors 里写明含义，确认是装饰就写 ignore")
    stops.extend(f"AI 的疑问：{q}" for q in decisions.get("questions") or [])
    items = dedupe(items)
    own = own_domains(vault)
    domains = sorted({i["domain"] for i in items if i["type"] == "competitor" and i.get("domain")})
    competitors = {"domains": [d for d in domains if d not in own], "own_excluded": [d for d in domains if d in own],
                   "names": sorted({i["name"] for i in items if i["type"] == "competitor" and i.get("name")})}
    write_text(ops_dir / "运营输入.jsonl", "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items))
    write_json(ops_dir / WORK / "竞品候选.json", {**competitors, "note": "只用于外部调研排除来源；不写 kb-config.json"})
    write_text(ops_dir / "识别结果.md", report(units, decisions, items, stops, parts, knowledge, competitors, misplaced))
    # For topic_plan.py: blocking stops must be fixed first; the rest are shown once at the top of plan.md.
    write_json(ops_dir / WORK / "识别摘要.json", {
        "at": datetime.now().isoformat(timespec="seconds"), "files": len(units["files"]), "items": len(items),
        "by_type": dict(Counter(i["type"] for i in items)), "by_action": dict(Counter(i["action"] for i in items)),
        "batches": sorted({f["batch"] for f in units["files"] if f.get("batch")}),
        "stops": stops, "blocking": blocking, "knowledge": knowledge})
    return {"items": len(items), "by_type": dict(Counter(i["type"] for i in items)), "by_action": dict(Counter(i["action"] for i in items)),
            "needs_review": bool(stops), "stops": stops[:30], "knowledge": knowledge, "competitors": len(competitors["domains"]) + len(competitors["names"]),
            "result": str(ops_dir / "识别结果.md"), "items_file": str(ops_dir / "运营输入.jsonl")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ops-dir", type=Path, required=True, help="SEO-Runs\\<项目>\\03_运营策划")
    parser.add_argument("--vault", type=Path, help="知识库目录：只读它的 own_domains，用来排除客户自己的网站")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(run(args.ops_dir, args.vault), ensure_ascii=False, indent=2))
    except OpsError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
