"""Turn the recognised ops items (or, with no ops materials, the client's product lines) into research questions.

prepare  merges duplicates across sheets (the strictest mark wins: a title deleted in one sheet stays deleted), sets
         aside deleted / out-of-scope / undecided / client-only items, and writes 识别/出题素材.md for the AI.
build    checks the AI's 识别/出题决定.json (every candidate covered or dropped with a reason, no question about the
         client itself), orders and cuts it into rounds, writes 识别/导入-第N轮.json, and hands that to
         compile-enterprise-knowledge's `research.py import-plan`, which alone writes plan.md in the knowledge base.

Writes only inside the ops folder (03_运营策划). Reads the knowledge base; never writes it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ops_common import WORK, OpsError, read_json, resolve_dirs, write_json, write_text  # noqa: E402

STRICT = {"delete": 0, "out_of_scope": 1, "pending": 2, "replace_device": 3, "priority_high": 4, "keep": 5}
PLANNABLE = {"keep", "replace_device", "priority_high"}
TITLE_TYPES = {"topic", "geo_question"}
PRIORITY = {"high": 0, "normal": 1, "low": 2}
ROUND_SIZE = 20
MODULES = {"industry", "product", "solution", "faq", "other"}


def find_compile() -> Path:
    """compile-enterprise-knowledge's scripts folder: an env override, then next to this skill, then the usual homes."""
    here = Path(__file__).resolve().parents[2]
    candidates = [Path(os.environ["COMPILE_ENTERPRISE_KNOWLEDGE_DIR"])] if os.environ.get("COMPILE_ENTERPRISE_KNOWLEDGE_DIR") else []
    candidates += [here / "compile-enterprise-knowledge", Path.home() / ".codex/skills/compile-enterprise-knowledge",
                   Path.home() / ".kiro/skills/compile-enterprise-knowledge", Path.home() / ".claude/skills/compile-enterprise-knowledge",
                   Path.home() / ".gemini/config/skills/compile-enterprise-knowledge",  # Antigravity global skills
                   Path.home() / ".agents/skills/compile-enterprise-knowledge"]
    for path in candidates:
        if (path / "scripts/research.py").is_file():
            return path / "scripts"
    raise OpsError("找不到 compile-enterprise-knowledge（需要它的 research.py）。请先安装它，或设置 COMPILE_ENTERPRISE_KNOWLEDGE_DIR。")


def compile_tools():
    scripts = find_compile()
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import kb_lookup  # noqa: E402
    return scripts, kb_lookup


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").casefold())


def where(item: dict) -> str:
    s = item.get("source") or {}
    return " ".join(str(x) for x in (s.get("file", ""), s.get("sheet", ""), f"第{s['row']}行" if s.get("row") else "") if x)


def text_of(item: dict) -> str:
    return item.get("zh") or item.get("en") or item.get("name") or ""


def merge_titles(items: list[dict]) -> list[dict]:
    """One entry per title across sheets: the same title in 总表 and in a product sheet is one candidate, strictest mark wins."""
    groups: list[dict] = []
    index: dict[str, int] = {}
    for item in items:
        keys = [k for k in (norm(item.get("en", "")), norm(item.get("zh", ""))) if k]
        found = next((index[k] for k in keys if k in index), None)
        if found is None:
            groups.append({"zh": "", "en": "", "action": item["action"], "product_lines": [], "notes": [], "sources": [], "type": item["type"]})
            found = len(groups) - 1
        g = groups[found]
        for k in keys:
            index[k] = found
        g["zh"] = g["zh"] or item.get("zh", "")
        g["en"] = g["en"] or item.get("en", "")
        if STRICT.get(item["action"], 5) < STRICT.get(g["action"], 5):
            g["action"] = item["action"]
        for field, value in (("product_lines", item.get("product_line")), ("notes", item.get("note"))):
            if value and value not in g[field]:
                g[field].append(value)
        if item.get("priority") and not g.get("priority"):
            g["priority"] = item["priority"]
        g["sources"].append(where(item))
    return groups


OWN_VOICE = re.compile(r"我们|我司|本公司|贵司|\bour (company|factory|team|products?)\b|\bwhy choose us\b", re.I)


def about_client(text: str, rules: dict) -> bool:
    """A title that is plainly about this client: their own name or their own voice."""
    own = [t.casefold() for t in rules.get("_own", []) if len(t) >= 2]
    return bool(OWN_VOICE.search(text)) or any(t in text.casefold() for t in own)


def client_hits(text: str, rules: dict, kb_lookup) -> list[str]:
    padded = f" {text.casefold()} "
    found = []
    for term in rules.get("client_terms", []):
        pattern = kb_lookup.keyword_pattern([term])
        if pattern and pattern.search(padded):
            found.append(term.strip())
    return found


def table_cells(line: str) -> list[str]:
    """Cells of one markdown table row; an escaped \\| (Obsidian link alias inside a table) does not split."""
    row = line.strip()
    row = row[1:] if row.startswith("|") else row
    row = row[:-1] if row.endswith("|") and not row.endswith("\\|") else row
    cells = []
    for cell in re.split(r"(?<!\\)\|", row):
        cell = re.sub(r"\[\[[^\]|]*?\\?\|([^\]]+)\]\]", r"\1", cell)  # [[path\|名称]] -> 名称
        cell = re.sub(r"\[\[([^\]]+)\]\]", lambda m: m.group(1).split("/")[-1], cell)
        cells.append(cell.replace("**", "").strip())
    return cells


def first_table(section: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in section.splitlines():
        if line.lstrip().startswith("|"):
            cells = table_cells(line)
            if cells and not all(set(c) <= set("-: ") for c in cells):
                rows.append(cells)
        elif rows:
            break  # only the first table: later tables are something else
    return rows


def overview_lines(vault: Path) -> list[str]:
    """Light-profile vaults have one 产品-总览 page; the first table under ## 产品介绍 lists the product lines.
    Without that heading, the first section with a table is used."""
    for page in sorted((vault / "03_正式知识").glob("10_客户知识/**/产品-总览.md")):
        sections = re.split(r"(?m)^## ", page.read_text(encoding="utf-8"))[1:]
        preferred = [s for s in sections if s.startswith("产品介绍")]
        for section in preferred + [s for s in sections if s not in preferred]:
            rows = first_table(section)
            names = [r[0] for r in rows[1:] if r and r[0]]  # first row is the header
            if names:
                return names
    return []


def vault_context(vault: Path, kb_lookup) -> dict[str, Any]:
    pages = kb_lookup.load_pages(vault)
    rules = kb_lookup.load_rules(vault)
    # Product pages: named 产品系列-/产品大类- in newer vaults; older ones keep them under the product module folder.
    products = [p.title for p in pages if p.layer == "客户知识" and (p.stem.startswith(("产品系列-", "产品大类-"))
                or "20_产品" in p.path.as_posix()) and not p.stem.startswith("产品-总览")]
    if not products:
        products = overview_lines(vault)
    return {"products": products[:40],
            "external": [p.title for p in pages if p.layer == "外部公共知识"][:60], "industry": rules.get("industry", ""), "rules": rules}


def prepare(ops_dir: Path, vault: Path, mode: str | None = None) -> dict[str, Any]:
    _, kb_lookup = compile_tools()
    ctx = vault_context(vault, kb_lookup)
    rules = ctx.pop("rules")
    items_file = ops_dir / "运营输入.jsonl"
    mode = mode or ("topics" if items_file.is_file() else "product_lines")
    out: dict[str, Any] = {"schema": "topic-material.v1", "mode": mode, "at": datetime.now().isoformat(timespec="seconds"),
                           "vault": str(vault), "context": ctx, "candidates": [], "keywords": [], "set_aside": {}}
    if mode == "topics":
        summary = read_json(ops_dir / WORK / "识别摘要.json") or {}
        if not items_file.is_file():
            raise OpsError(f"没有 {items_file}：先运行 ops_read.py 和 ops_normalize.py，或用 --mode product_lines")
        if summary.get("blocking"):
            raise OpsError("识别还有没判断或拿不准的部分，先处理再出题：\n- " + "\n- ".join(summary["blocking"][:10]))
        items = [json.loads(line) for line in items_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        out["batches"] = sorted({i.get("batch", "") for i in items if i.get("batch")})
        out["recognition"] = {k: summary.get(k) for k in ("files", "items", "by_type", "by_action", "stops", "knowledge")}
        aside: dict[str, list[dict]] = {"deleted": [], "out_of_scope": [], "pending": [], "client_only": []}
        n = 0
        for g in merge_titles([i for i in items if i["type"] in TITLE_TYPES]):
            row = {"text": g["zh"] or g["en"], "en": g["en"], "source": "；".join(g["sources"][:3])}
            if g["action"] == "delete":
                aside["deleted"].append(row)
            elif g["action"] == "out_of_scope":
                aside["out_of_scope"].append(row)
            elif g["action"] == "pending":
                aside["pending"].append(row)
            elif about_client(f"{g['zh']} {g['en']}", rules):
                aside["client_only"].append(row)
            else:
                n += 1
                # Titles are marketing phrasing ("food factories", "drying capacity"), so a client word alone does not
                # set a title aside; it is shown to the AI, and the question it writes is checked strictly in build.
                hits = client_hits(f"{g['zh']} {g['en']}", rules, kb_lookup)
                out["candidates"].append({"id": f"T{n:03d}", "kind": g["type"], "action": g["action"], "zh": g["zh"], "en": g["en"],
                                          "product_lines": g["product_lines"], "notes": g["notes"], "priority": g.get("priority", ""),
                                          "client_words": hits, "source": "；".join(g["sources"][:3]), "sources": len(g["sources"])})
        k = 0
        for g in merge_titles([i for i in items if i["type"] == "keyword"]):
            if g["action"] in PLANNABLE:
                k += 1
                out["keywords"].append({"id": f"K{k:03d}", "zh": g["zh"], "en": g["en"], "action": g["action"],
                                        "product_lines": g["product_lines"], "notes": g["notes"]})
        out["set_aside"] = aside
        competitors = read_json(ops_dir / WORK / "竞品候选.json") or {}
        out["exclusions"] = {"domains": competitors.get("domains", []), "names": competitors.get("names", [])}
    else:
        out["candidates"] = [{"id": f"P{n:03d}", "kind": "product_line", "action": "keep", "zh": name, "en": "", "product_lines": [name]}
                             for n, name in enumerate(ctx["products"], start=1)]
        out["exclusions"] = {"domains": [], "names": []}
    write_json(ops_dir / WORK / "出题素材.json", out)
    write_text(ops_dir / WORK / "出题素材.md", material_page(out))
    return {"mode": mode, "candidates": len(out["candidates"]), "keywords": len(out["keywords"]),
            "set_aside": {k: len(v) for k, v in out["set_aside"].items()}, "material": str(ops_dir / WORK / "出题素材.md"),
            "next": "按 references/topic-planning.md 写 识别/出题决定.json，再运行 topic_plan.py build"}


def material_page(m: dict[str, Any]) -> str:
    ctx = m["context"]
    lines = ["# 出题素材", "", f"模式：{'按话题库' if m['mode'] == 'topics' else '按产品线（没有运营资料）'}；生成于 {m['at']}。",
             "按 references/topic-planning.md 写 `识别/出题决定.json`。", "",
             f"- 行业：{ctx.get('industry') or '（未设）'}",
             f"- 客户产品页：{'、'.join(ctx['products']) or '（无）'}",
             f"- 已有外部公共知识页：{'、'.join(ctx['external']) or '（无）'}", ""]
    if m["mode"] == "topics":
        aside = m["set_aside"]
        lines += [f"已拦下：删除 {len(aside['deleted'])}、范围外 {len(aside['out_of_scope'])}、待定 {len(aside['pending'])}、"
                  f"客户自己的事 {len(aside['client_only'])}。这些不出题。", ""]
    lines += ["## 候选", "", "| 编号 | 处理 | 产品线 / 备注 | 中文 | 英文 |", "| --- | --- | --- | --- | --- |"]
    for c in m["candidates"]:
        tag = "；".join([*c.get("product_lines", []), *c.get("notes", [])])
        warn = f" ⚠客户词：{'、'.join(c['client_words'])}" if c.get("client_words") else ""
        lines.append(f"| {c['id']} | {c['action']}{warn} | {tag} | {c['zh']} | {c['en']} |")
    if m["keywords"]:
        lines += ["", "## 关键词（用来写别名，不单独出题）", "", "| 编号 | 产品线 / 备注 | 中文 | 英文 |", "| --- | --- | --- | --- |"]
        lines += [f"| {k['id']} | {'；'.join([*k['product_lines'], *k['notes']])} | {k['zh']} | {k['en']} |" for k in m["keywords"]]
    return "\n".join(lines) + "\n"


SOURCE_KINDS = {"standard", "government", "academic", "association", "handbook", "media"}
# Code-like product names: BPC-157, CJC1295, SS-31, GLP-1, 5-AMINO, GHK-Cu, MOTS-c.
# Plain names (Semaglutide, KPV) cannot be told from words; topic-planning.md rule 12 covers them.
NAMED = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,6}-\d{1,5}[A-Za-z]?|[A-Za-z]{1,6}\d{2,5}[A-Za-z]?|\d+-[A-Z]{2,}"
                   r"|[A-Z]{2,6}-(?:[A-Z][a-z]|[a-z]))(?![A-Za-z0-9])")
# A standard number as a whole (ASTM A312, ASME B16.5, ICH Q11, GB/T 1234, ISO-14001) is not a name.
STANDARD_SPAN = re.compile(r"(?<![A-Za-z])(?:ISO|IEC|EN|GB(?:/T)?|ASTM|ASME|API|DIN|JIS|USP|EP|ICH|IEEE|UL|ANSI|BS|NF|AWS|SAE|NACE|AISI)"
                           r"\s*[-/]?\s*[A-Z]{0,2}\d+[\w.\-/]*", re.I)
# Common specifications and method terms, not products: DN50, PN16, IP67, M12, C18, UV214, AC220V, DC24V, SS316L, Q235B, PA66, N95.
GENERIC_SPEC = re.compile(r"^(?:DN|PN|IP|M|C|UV|AC|DC|SS|Q|PA|N)\d", re.I)


def named_items(text: str) -> list[str]:
    return [m for m in NAMED.findall(STANDARD_SPAN.sub(" ", text)) if not GENERIC_SPEC.match(m)]


# Identity questions only the client can answer (rule 13): "简称指什么", "是不是某物", "A 和 B 怎么区分".
IDENTITY_ASK = re.compile(r"简称.{0,6}(?:指|是)什么|是不是|是否(?:为)?同一|(?:怎么|如何|怎样)(?:区分|核对|核验|辨别)|对应.{0,4}核验")


def validate(material: dict, decisions: dict, kb_lookup, rules: dict) -> list[str]:
    errors = []
    ids = {c["id"] for c in material["candidates"]}
    kids = {k["id"] for k in material["keywords"]}
    covered: set[str] = set()
    seen_q: set[str] = set()
    for q in decisions.get("questions") or []:
        qid, text = q.get("id", "?"), str(q.get("question") or "").strip()
        if not text:
            errors.append(f"{qid}：question 不能空")
            continue
        if norm(text) in seen_q:
            errors.append(f"{qid}：和前面的题重复了：{text}")
        seen_q.add(norm(text))
        unknown = [c for c in q.get("covers") or [] if c not in ids]
        if unknown:
            errors.append(f"{qid}：covers 里的 {'、'.join(unknown[:5])} 不在候选里（删除、范围外、待定、客户专属的不能出题）")
        if not q.get("covers"):
            errors.append(f"{qid}：covers 至少写一个候选编号")
        bad_k = [k for k in q.get("keywords") or [] if k not in kids]
        if bad_k:
            errors.append(f"{qid}：keywords 里的 {'、'.join(bad_k[:5])} 不存在")
        if q.get("module", "industry") not in MODULES:
            errors.append(f"{qid}：module 只能是 {'、'.join(sorted(MODULES))}")
        if q.get("priority", "normal") not in PRIORITY:
            errors.append(f"{qid}：priority 只能是 high / normal / low")
        if kb_lookup.classify(text, rules) == "客户专属":
            errors.append(f"{qid}：「{text}」在问客户自己的事，改成行业公共知识的问法，或把它的候选写进 dropped")
        if q.get("likely_source") not in SOURCE_KINDS:
            errors.append(f"{qid}：likely_source 写谁能回答这个题：{' / '.join(sorted(SOURCE_KINDS))}；"
                          "只有卖家会讲的题不出，写进 dropped")
        names = named_items(text)
        if names and not str(q.get("name_reason") or "").strip():
            errors.append(f"{qid}：题目里有具体品名或型号 {'、'.join(names[:3])}：改问这一类产品的通用知识，品名放进 section 和 aliases；"
                          "它若有国际通用名、药典或标准条目，写 name_reason 说明")
        if IDENTITY_ASK.search(text):
            errors.append(f"{qid}：「{text}」在问具体物料的身份（简称指什么、是不是某物、怎么区分或核对），只能客户确认；"
                          "改问通用知识（如“X 与 Y 的区别在标准里怎么定义”），或把它的候选写进 dropped，理由写“需客户确认”")
        covered.update(q.get("covers") or [])
    dropped = decisions.get("dropped") or {}
    for cid, reason in dropped.items():
        if cid not in ids:
            errors.append(f"dropped 里的 {cid} 不在候选里")
        elif not str(reason).strip():
            errors.append(f"dropped 里的 {cid} 要写理由")
    missing = sorted(ids - covered - set(dropped))
    if missing:
        errors.append(f"这些候选既没出题也没写进 dropped：{'、'.join(missing[:20])}{' 等' if len(missing) > 20 else ''}")
    return errors


def aliases_for(q: dict, keywords: dict[str, dict]) -> list[str]:
    names = [*(q.get("aliases") or [])]
    for kid in q.get("keywords") or []:
        names += [keywords[kid]["zh"], keywords[kid]["en"]]
    return list(dict.fromkeys(a.strip() for a in names if a and a.strip()))


def build(ops_dir: Path, vault: Path, round_no: int = 1, round_size: int = ROUND_SIZE, dry_run: bool = False) -> dict[str, Any]:
    scripts, kb_lookup = compile_tools()
    material = read_json(ops_dir / WORK / "出题素材.json")
    if not material:
        raise OpsError("没有 识别/出题素材.json：先运行 topic_plan.py prepare")
    decisions = read_json(ops_dir / WORK / "出题决定.json")
    if decisions is None:
        raise OpsError("没有 识别/出题决定.json，或不是合法 JSON：按 references/topic-planning.md 写好再运行")
    rules = kb_lookup.load_rules(vault)
    errors = validate(material, decisions, kb_lookup, rules)
    if errors:
        raise OpsError("出题决定.json 有错：\n- " + "\n- ".join(errors[:30]))
    mode = material["mode"]
    prefix = "TOP-" if mode == "topics" else "PL-"
    cands = {c["id"]: c for c in material["candidates"]}
    keywords = {k["id"]: k for k in material["keywords"]}
    questions = []
    for q in decisions["questions"]:
        covers = [cands[c] for c in q["covers"]]
        high = any(c["action"] == "priority_high" or str(c.get("priority", "")).strip() in {"高", "high", "S", "先做"} for c in covers)
        questions.append({"q": q, "covers": covers, "priority": "high" if high else q.get("priority", "normal")})
    questions.sort(key=lambda x: (PRIORITY[x["priority"]], -len(x["covers"])))
    rounds = max(1, -(-len(questions) // round_size))
    if not 1 <= round_no <= rounds:
        raise OpsError(f"只有 {rounds} 轮，没有第 {round_no} 轮")
    this = questions[(round_no - 1) * round_size: round_no * round_size]
    items = []
    for x in this:
        q = x["q"]
        lines = sorted({pl for c in x["covers"] for pl in c.get("product_lines", [])})
        items.append({"key": prefix + hashlib.sha1(norm(q["question"]).encode("utf-8")).hexdigest()[:10],
                      "question": q["question"].strip(), "module": q.get("module", "industry"),
                      "section": q.get("section") or (lines[0] if lines else ""), "product_line": "、".join(lines),
                      "aliases": aliases_for(q, keywords), "covered_topics": [c["zh"] or c["en"] for c in x["covers"]],
                      "priority": x["priority"], "likely_source": q.get("likely_source", ""),
                      "source": f"{'话题库' if mode == 'topics' else '产品线'}：{x['covers'][0].get('source') or x['covers'][0]['zh']}"
                                f"{' 等 ' + str(len(x['covers'])) + ' 条' if len(x['covers']) > 1 else ''}"})
    aside = material.get("set_aside") or {}
    summary = summary_lines(material, decisions, len(questions), rounds, round_no, len(items))
    data = {"schema": "research-import.v1", "origin": mode, "batch": "、".join(material.get("batches") or []),
            "summary": summary, "items": items,
            "client_only": [{"text": r["text"], "source": r["source"]} for r in aside.get("client_only", [])],
            "out_of_scope": [{"text": r["text"], "source": r["source"]} for r in aside.get("out_of_scope", [])],
            "pending": [{"text": r["text"], "source": r["source"]} for r in aside.get("pending", [])],
            "exclusions": material.get("exclusions") or {}, "round": round_no, "rounds": rounds,
            "later": max(0, len(questions) - round_no * round_size)}
    path = ops_dir / WORK / f"导入-第{round_no}轮.json"
    write_json(path, data)
    result: dict[str, Any] = {"questions": len(questions), "rounds": rounds, "round": round_no, "this_round": len(items),
                              "input": str(path)}
    if dry_run:
        return {**result, "next": f"确认无误后去掉 --dry-run，或手动运行 research.py import-plan --vault <知识库> --input {path}"}
    run = subprocess.run([sys.executable, "-X", "utf8", str(scripts / "research.py"), "import-plan", "--vault", str(vault), "--input", str(path)],
                         capture_output=True, text=True, encoding="utf-8")
    try:
        result["research"] = json.loads(run.stdout)
    except ValueError:
        result["research"] = {"exit": run.returncode, "output": (run.stdout + run.stderr)[-1500:]}
    if run.returncode != 0:
        raise OpsError(f"research.py import-plan 没成功：{json.dumps(result['research'], ensure_ascii=False)[:1500]}")
    return result


def summary_lines(material: dict, decisions: dict, total: int, rounds: int, round_no: int, this: int) -> list[str]:
    lines = []
    rec = material.get("recognition") or {}
    if material["mode"] == "topics":
        acts = rec.get("by_action") or {}
        aside = material.get("set_aside") or {}
        lines.append(f"运营资料批次 {'、'.join(material.get('batches') or []) or '未知'}：{rec.get('files', '?')} 个文件，识别出 {rec.get('items', '?')} 条"
                     f"（删除 {acts.get('delete', 0)}、换成客户设备 {acts.get('replace_device', 0)}、待定 {acts.get('pending', 0)}）。")
        lines.append(f"去重后可出题的标题 {len(material['candidates'])} 个，合成 {total} 个调研题；"
                     f"拦下删除 {len(aside.get('deleted', []))}、范围外 {len(aside.get('out_of_scope', []))}、"
                     f"待定 {len(aside.get('pending', []))}、客户自己的事 {len(aside.get('client_only', []))}。")
        for stop in (rec.get("stops") or [])[:5]:
            lines.append(f"识别时留下的问题：{stop}")
    else:
        lines.append(f"没有运营资料，按客户 {len(material['candidates'])} 条产品线出了 {total} 个调研题。")
    if decisions.get("dropped"):
        lines.append(f"AI 不出题的候选 {len(decisions['dropped'])} 个，理由在 03_运营策划/识别/出题决定.json。")
    lines.append(f"本轮第 {round_no}/{rounds} 轮，{this} 个题。")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "build"):
        p = sub.add_parser(name)
        p.add_argument("--vault", type=Path, required=True, help="知识库目录（只读）")
        p.add_argument("--ops-dir", type=Path, help="SEO-Runs\\<项目>\\03_运营策划；不写就从知识库反推")
    sub.choices["prepare"].add_argument("--mode", choices=["topics", "product_lines"], help="不写时：有运营输入.jsonl 就按话题库")
    sub.choices["build"].add_argument("--round", type=int, default=1)
    sub.choices["build"].add_argument("--round-size", type=int, default=ROUND_SIZE)
    sub.choices["build"].add_argument("--dry-run", action="store_true", help="只生成导入文件，不调用 research.py")
    args = parser.parse_args(argv)
    try:
        ops_dir, _ = resolve_dirs(args.vault, args.ops_dir, [])
        if args.command == "prepare":
            result = prepare(ops_dir, args.vault, args.mode)
        else:
            result = build(ops_dir, args.vault, args.round, args.round_size, args.dry_run)
    except OpsError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
