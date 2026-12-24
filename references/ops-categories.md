# 运营资料怎么认：类别、列角色和识别决定格式

`ops_read.py` 只把文件读出来，不做判断。AI 读 `识别/读取摘要.md`（需要时再看 `rows.jsonl` 或原件），按本页给**每个部分**（每张表、每段文字）写 `识别/识别决定.json`。逐行展开交给 `ops_normalize.py`，所以 AI 只判断到“部分”和“列”这一级。

## 一、类别（category）

| category | 是什么 | 常见信号 | 去向 |
|---|---|---|---|
| `topic` | 话题、文章标题 | 整句；表头“话题 / 标题 / Title”；编号列表 | 出调研题 |
| `keyword` | 关键词 | 短词组；表头“关键词 / Keyword / 数据罗盘”；一行多个用 `|` 分开 | 出题、写进外部页别名 |
| `plan` | 年度、月度规划和排期 | 表头“月份 / 主题集群 / 节奏” | 定先后 |
| `geo_question` | GEO 问句、FAQ 问题 | 问号多；表头“词条 / 问题 / GEO 等级” | 直接当调研题候选 |
| `competitor` | 竞品、标杆网站 | 网址多；表头“竞对 / 标杆 / 网址”；made-in-china 店铺 | 只进外部调研排除名单 |
| `writing_rule` | 写作方向、内容规范、命名参考 | “Top 类 / 对比类 / 规范 / 参考名称” | 不调研，交写作 |
| `legend` | 标注说明 | “红色删除 / 标黄替换 / 以中文为准” | 用来定 `colors` |
| `demand` | 需求信号 | 询盘、广告搜索词、论坛帖子 | 定先后 |
| `knowledge` | 其实是知识 | 产品标准、材质说明、公司介绍、外部文章全文 | 退回建库（只提醒，不复制） |
| `irrelevant` | 无关 | 空表、草稿 | 不用 |
| `mixed` | 一张表里几类都有 | 不同列是不同类 | 用 `columns` 按列分 |

判断看内容，不看文件名。例子：“Hotelier网站SEO知识库.docx”其实是公司介绍，属于 `knowledge`；一份“关键词库.xlsx”里可能有关键词、标杆网站、FAQ、产品知识等好几张表，要一张一张判断。

## 二、列角色（columns，表格用）

键写列字母（`A`、`B`），值写角色：

| 角色 | 含义 |
|---|---|
| `keyword` / `keyword_zh` / `keyword_en` | 关键词；不写语言时自动分。“concrete screw 水泥螺丝”会拆成中英两边 |
| `topic` / `topic_zh` / `topic_en` | 标题；同一行的中英标题合成一条 |
| `question` / `question_zh` / `question_en` | 问句 |
| `keyword_or_url` | 一列里关键词和网址混着：网址算竞品，其余算关键词 |
| `competitor_name` / `competitor_url` | 竞品名称、网址（只取域名） |
| `demand` / `plan` | 需求原话、规划内容 |
| `product_line` / `priority` / `month` / `geo_level` / `note` | 附加信息，挂到同一行的条目上 |
| `ignore` | 不用（搜索量、竞争度、热度数字等） |

## 三、识别决定格式

```json
{
  "schema": "ops-decisions.v1",
  "units": {
    "F2cb943#S2": {
      "category": "mixed",
      "header_row": 1,
      "columns": {"A": "keyword_zh", "B": "keyword_en", "C": "topic_en", "D": "topic_zh", "E": "ignore"},
      "fill_down": ["A", "B"],
      "colors": {"底色:FFFF0000": "delete", "底色:FFFFFF00": "replace_device"},
      "product_line": "",
      "skip_values": ["数据罗盘"],
      "confidence": "high",
      "note": "颜色按 S1 的说明"
    },
    "F8e828f#T1": {"category": "topic", "sections": {"四、项目案例类": "topic"}, "split": "|"}
  },
  "files": {"Fxxxxxx": {"category": "knowledge", "note": "图片或打不开的文件，看过后整份判断", "items": []}},
  "questions": ["拿不准、要问优化师的事"]
}
```

| 字段 | 说明 |
|---|---|
| `header_row` | 表头在第几行；`0` 表示没有表头。不写就用摘要里的猜测 |
| `fill_down` | 合并格或只在第一行写了的列，往下沿用 |
| `colors` | 颜色含义：`delete`（删除）、`replace_device`（换成客户设备）、`out_of_scope`（范围外）、`priority_high`（优先）、`keep`、`ignore`（装饰） |
| `skip_values` | 表中间重复出现的表头、分组名，不当成条目 |
| `sections` | 文字文件按小标题改类别：小标题 → category |
| `split` | 文字里一行多个关键词的分隔符；不写时按 `|`、`、`、`；`、`，` 分 |
| `files.items` | 图片等脚本读不了的文件，AI 看完后手写条目：`{"type": "topic", "en": "..."}` |
| `confidence` | 拿不准写 `low`，并在 `note` 里说明，会停下来让人看 |

## 四、规则

1. 颜色的含义**按这份文件自己的说明**来定（例如表内第 1 页写着“红色删除、黄色换设备”），不要套别家的规矩。
2. 文件里没说明的颜色不写进 `colors`，脚本会列成“需要人看”。只有颜色明显只标在分类名、表头这类格子上，看得出是装饰时，才可以写 `ignore`，并在 `note` 里说明。
3. 参考链接、竞对网址一律当竞品，只用来排除外部调研的来源。**不要写进 kb-config.json。**
4. 论坛、问答帖子是买家需求（`demand`），不是竞品。
5. 客户自己的案例、证书、产能这类题照样记下来，下一步出题时会转成“问客户”。这一步不要删。
6. 看起来是客户资料或产品知识的，判成 `knowledge`。只提醒人工放回原始资料目录，脚本不复制。
7. 每个部分都要有判断。空表可以不写。
