---
name: enrich-external-knowledge
description: 建库后、批量写作前，给一个企业知识库统一补一轮行业公共知识。读取优化师给的运营资料（话题库、关键词表、规划、GEO 问句、竞品网站等，格式和名称不限），识别成统一清单，再交给 compile-enterprise-knowledge 的 research.py 出题、调研、入库；没有运营资料时按客户产品线出题。触发：统一补外部知识、补一轮外部调研、按话题库调研、识别运营资料。写作中按文章补缺口不走本 Skill，走 compile 的按文章调研。
---

# 统一补外部知识

依赖：`compile-enterprise-knowledge`（调研规则、核对和入库都用它的 `research.py`，本 Skill 不复制）。找不到就停下，告诉用户先安装。

## 写入边界

- 本 Skill 只写 `SEO-Runs\<项目>\03_运营策划\`。
- 知识库里的文件一律通过 compile 的脚本写，不直接改 `70_构建状态\research\` 或 `kb-config.json`。
- 客户原始资料目录只读，不往里放任何东西。
- 竞品只进外部调研的排除名单，不写 `deny_terms`（那是建库时用来删词的，误写会删掉客户正文）。

## 资料放在哪

`SEO-Runs\<项目>\03_运营策划\原件\<收到日期>\`。原样放，不改名、不改格式，只增不覆盖。微信文字、截图也存成文件放进去。

找不到这个文件夹时，从知识库自动反推：先看 kb-config 的 `stage_authorization.packages`，再看构建记录里的初筛记录路径。都没有就请用户给 `--ops-dir`。

已经混在客户原始资料里的运营资料不用挪：脚本会从初筛清单里标成 `seo_ops` / `competitor` 的行把它们找出来。

## 第一步：读取

```
python scripts/ops_read.py --vault "<知识库>"          # 或 --ops-dir "SEO-Runs\<项目>\03_运营策划"
```

结果在 `03_运营策划\识别\`：
- `读取摘要.md`：给 AI 看。
- `units.json`、`rows.jsonl`：给脚本用。

能读的格式：xlsx（包括颜色、批注、合并格）、csv、txt、md、docx、pdf。图片由 AI 直接看。xls、doc 会提示另存为新格式。

## 第二步：识别（AI）

读 `读取摘要.md` 和 [references/ops-categories.md](references/ops-categories.md)，给每张表、每段文字写 `识别\识别决定.json`：
- 是哪一类。
- 每列是什么。
- 每种颜色是什么意思。

只判断到“部分”和“列”这一级，不逐行写。

## 第三步：整理

```
python scripts/ops_normalize.py --ops-dir "<03_运营策划>" --vault "<知识库>"
```

产出：
- `运营输入.jsonl`：统一清单。
- `识别结果.md`：给人看。
- `识别\竞品候选.json`：竞品候选名单。

`needs_review` 为 `false` 时直接进下一步。为 `true` 时只有这几种情况：
- 有部分还没判断。
- 有颜色文件里没说明。
- AI 拿不准。
- 发现客户知识，要退回建库。
- AI 提了疑问。

这时把 `识别结果.md` 里“需要你看”那一节交给用户，或由 AI 改完 `识别决定.json` 后重跑。不要为没有歧义的资料去打扰人。

## 第四步：出题

```
python scripts/topic_plan.py prepare --vault "<知识库>"     # 没有运营输入.jsonl 时自动按产品线
```

- 跨表去重，同一标题取最严的标记（总表标了删除，产品表里的同一题也算删除）。
- 拦下删除、范围外、待定、明显在说客户自己的标题；带“工厂、产量”这类词的只标 ⚠，交给 AI 判断。
- 识别里还有没判断或拿不准的部分时，直接停下。

AI 读 `识别\出题素材.md` 和 [references/topic-planning.md](references/topic-planning.md)，写 `识别\出题决定.json`：把候选合成具体的调研题，每个候选要么进某个题，要么写进 `dropped` 并说明理由。

```
python scripts/topic_plan.py build --vault "<知识库>"       # 先看可加 --dry-run；下一轮 --round 2
```

- 检查每个题：不能问客户自己的事，候选不能漏，要写 `likely_source`，题目不写具体品名或型号（有国际通用名、标准条目的写 `name_reason`）。
- 按优先级排序，每轮最多 20 题，写 `识别\导入-第N轮.json`。
- 调用 compile 的 `research.py import-plan`。由它加锁、查重，在知识库里生成 `plan.md`（顶部带识别摘要），并把竞品网站写进 `research-exclusions.json`。

## 第五步：确认

把 `plan.md` 交给建库专员或项目负责人，勾一次“要调研”（重点项目抄送优化师）。识别时留下的颜色、疑问也在 `plan.md` 顶部，一起看。勾完运行 compile 的 `research.py approve --vault "<知识库>"`。

## 第六步：批量调研（授权后直接做，不再确认）

用户说过“全部调研 / 按勾选的调研”，就是授权。不要再问，不要再核对一遍清单，直接开始第一题。

**只读这些，别的都不读**：
- 本节；
- `<知识库>\05_数据与审核\70_构建状态\research\README.md`：调研规则和 answer 格式，整个任务只读一次；
- `research_run.py next` 的输出。

不要读 compile 的 `SKILL.md`、`pipeline-contract.md`，不要整份读 `todo.jsonl`。上下文被压缩后，也不要回头重读这些；运行一次 `research_run.py progress` 和 `next`，接着做就行。

```
python scripts/research_run.py preflight --vault "<知识库>"   # 只在开始时跑一次：搜索入口、锁、待办数
python scripts/research_run.py next --vault "<知识库>" --size 4
```

循环做，直到 `left` 为 0：

1. 对 `next` 给出的每一题：
   - 搜索：有自己的联网搜索工具就用它。没有就用 `research_run.py search "<英文关键词>" --source crossref|openalex|wiki|web`。`web` 是终端抓网页搜索结果，时好时坏，搜不到就换学术来源。
   - 读原文：`research_run.py fetch <网址> --find <关键词>`，从输出里**逐字**复制完整的一段话当摘录。
   - **写完一题马上存**：`research\answer-<gap_key>.jsonl`，一题一个文件。页面标题里不要用 `/` 或 `\`：文件名会被截断（“D/L 构型”会存成“L 构型.md”），写成“D 型与 L 型”。
   - 重做一个已记 `not_found` 的题：先运行 compile 的 `research.py approve --vault "<知识库>" --gaps <gap_key>`，把它放回待办，再写 answer、collect。查不到可靠来源就写 `"status": "not_found"` 并说明原因，然后接着做下一题。
2. 这一批（3–5 题）写完，运行 `research.py collect --vault "<知识库>"`。
   - 通过的入库，这一批就算完成。
   - 没通过的，按列出的原因改它的 answer 文件。改两次还不过，就写成 `not_found`。
3. 再运行 `next`，做下一批。不用逐批找用户确认。

全部做完后，给用户一段汇总：入库几页、查不到几题（各自原因）、待抽检几页，再附上 `research_run.py progress` 的结果。

## 不要做

- 不按文件名判断类别，要看内容。
- 不把别家的颜色规矩套到这份文件上。
- 不为图省事把没说明的颜色写成 `ignore`。
- 不把竞品网址当调研来源。
