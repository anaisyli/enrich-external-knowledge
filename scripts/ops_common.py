"""Shared helpers: find a project's ops folder, read and write files."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

CONFIG = Path("05_数据与审核/70_构建状态/kb-config.json")
BUILD_LOG = Path("05_数据与审核/50_运行记录/知识库构建记录.jsonl")
OPS_FOLDER = "03_运营策划"
SCREEN_FOLDER = "02_初筛记录"
WORK = "识别"  # inside the ops folder: everything this skill generates

CATEGORIES = {
    "topic": "话题/标题", "keyword": "关键词", "plan": "规划/排期", "geo_question": "GEO 问句",
    "competitor": "竞品/标杆", "writing_rule": "写作方向/规范", "legend": "标注说明", "demand": "需求信号",
    "knowledge": "其实是知识", "irrelevant": "无关", "mixed": "混合（按列拆）",
}
ITEM_TYPES = {"topic", "keyword", "plan", "geo_question", "competitor", "demand"}
ACTIONS = {"keep", "delete", "replace_device", "out_of_scope", "priority_high", "pending"}


class OpsError(Exception):
    pass


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def short_id(text: str, prefix: str = "F") -> str:
    return prefix + hashlib.sha1(text.encode("utf-8")).hexdigest()[:6]


def screen_dir_from_vault(vault: Path) -> Path | None:
    """The project's 02_初筛记录 folder, worked out from the knowledge base (folder names on the two sides often differ)."""
    config = read_json(vault / CONFIG, {}) or {}
    packages = (config.get("stage_authorization") or {}).get("packages") or {}
    for key in packages:
        path = Path(key)
        if path.name.startswith(SCREEN_FOLDER) and path.is_dir():
            return path
    log = vault / BUILD_LOG
    if log.is_file():
        found = re.findall(r'"([^"]*?' + SCREEN_FOLDER + r'[^"\\/]*)"', log.read_text(encoding="utf-8", errors="ignore").replace("\\\\", "\\"))
        for text in reversed(found):
            path = Path(text)
            if path.is_dir():
                return path
    return None


def resolve_dirs(vault: Path | None, ops_dir: Path | None, screen_dirs: list[Path]) -> tuple[Path, list[Path]]:
    """(ops folder, screening folders). The ops folder is SEO-Runs/<项目>/03_运营策划 unless given."""
    screens = list(screen_dirs)
    if vault is not None and not screens:
        found = screen_dir_from_vault(vault)
        if found:
            screens.append(found)
    if ops_dir is None:
        if not screens:
            raise OpsError("找不到这个知识库对应的 SEO-Runs 项目文件夹：kb-config 和构建记录里都没有初筛记录路径。"
                           "请用 --ops-dir 指定 SEO-Runs\\<项目>\\03_运营策划。")
        ops_dir = screens[0].parent / OPS_FOLDER
    return ops_dir, screens


def own_domains(vault: Path | None) -> set[str]:
    if vault is None:
        return set()
    config = read_json(vault / CONFIG, {}) or {}
    return {str(d).casefold().removeprefix("www.") for d in config.get("own_domains") or [] if str(d).strip()}


def domain_of(url: str) -> str:
    match = re.match(r"\s*(?:https?://)?([^/\s?#]+)", url, re.I)
    return match.group(1).casefold().removeprefix("www.") if match else ""


def column_letter(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        name = chr(65 + rest) + name
    return name


def column_index(letter: str) -> int:
    value = 0
    for ch in letter.strip().upper():
        value = value * 26 + ord(ch) - 64
    return value - 1
