#!/usr/bin/env python3
"""为导出笔记建议新知识库目录。

决策优先级：
1. 原始目录映射（authoritative）——决定新「顶层目录」。
   - fixed     : 原目录直接确定完整目标，内容不参与。
   - prefer_dir: 原目录确定顶层，内容关键词只在该顶层内细分子目录；
                 若内容指向其它顶层，则回退到该原目录的默认子目录。
2. 仅当原目录是「未分类 / 杂记」或无映射时，才纯靠内容关键词判定。

这样可避免把「12.我的项目」「01.灵潮来袭」下的作品设定误判进「素材资料库」。
"""
from __future__ import annotations

import argparse
import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 内容关键词规则： (目标目录, 关键词列表, 权重)
# ---------------------------------------------------------------------------
RULES: List[Tuple[str, List[str], int]] = [
    ("99.归档/02.已结束项目",
     ["mp-", "sprint", "feedsbackend", "feedsreq", "已完成需求", "进行中需求",
      "质量审核", "自媒体", "爱奇艺号"], 3),
    ("99.归档/01.工作日志",
     ["日报", "周报", "季报", "周会", "月会", "季度总结", "转正总结"], 4),
    ("02.职业发展/03.职业归档/爱奇艺",
     ["爱奇艺", "iqiyi", "pps", "奇放", "创作中心", "流量宝", "测试环境",
      "测试账号", "交接"], 3),
    ("02.职业发展/03.职业归档/蘑菇街",
     ["蘑菇街", "mogujie", "淘世界", "美联测试"], 4),
    ("02.职业发展/01.求职准备",
     ["面试", "简历", "jd", "投简历", "mobogenie", "求职"], 3),
    ("01.专业技术/01.测试体系",
     ["测试", "用例", "jmeter", "gatling", "压测", "自动化", "ui自动化",
      "接口测试", "appium", "robotium", "testlink", "bug", "qa", "monkey"], 2),
    ("01.专业技术/02.编程开发",
     ["python", "java", "javascript", "mysql", "sql", "spring", "django",
      "flask", "mybatis", "redis", "hive", "php", "android", "vue", "代码",
      "api", "框架", "函数", "编程", "排序算法", "数据结构"], 2),
    ("01.专业技术/03.工具与环境",
     ["git", "jenkins", "docker", "linux", "mac", "windows", "idea", "vscode",
      "postman", "抓包", "charles", "xampp", "shell", "nginx", "服务器",
      "环境变量", "网盘", "录屏"], 2),
    ("01.专业技术/04.AI与新技术",
     ["机器学习", "人工智能", "aigc", "大模型", "llm", "deep learning"], 3),
    ("03.创意写作/03.写作项目/灵潮来袭：盛夏计划",
     ["灵潮", "盛夏计划", "神圣公司", "玄黄", "里世界", "诸天", "分卷大纲",
      "境界划分"], 3),
    ("03.创意写作/03.写作项目",
     ["世界观", "大纲", "细纲", "设定", "主角", "小说", "玄幻", "修仙",
      "穿越", "重生", "故事构思", "灵感", "脑洞", "网文", "功法", "超凡",
      "人物卡", "国号", "势力"], 2),
    ("03.创意写作/01.写作技法",
     ["写作手法", "写作技巧", "写作用词", "常用套路", "范文", "立意",
      "悬念", "如何创作", "如何写", "情节"], 3),
    ("04.学习与阅读/01.读书笔记",
     ["读书笔记", "读书", "书单", "文学理论", "古文", "学习笔记"], 2),
    ("04.学习与阅读/02.课程与专题",
     ["导读", "公开课", "mooc", "课程", "考研"], 2),
    ("05.财富与生活/01.理财投资",
     ["股票", "投资", "理财", "基金", "均线", "成交量", "k线", "账单",
      "收支", "欧奈尔", "canslim"], 3),
    ("05.财富与生活/02.生活与健康",
     ["健康", "运动", "宠物", "时尚", "生活常识", "心理", "租房", "装修",
      "肌肉", "腹式呼吸"], 2),
    ("06.素材资料库/03.科学与自然",
     ["航天", "航空", "物理", "数学", "生物", "医学", "农业", "能源", "芯片",
      "天文", "探月", "火箭", "牧草", "植物", "动物", "光刻机", "cpu"], 2),
    ("06.素材资料库/07.军事与政治",
     ["军事", "战争", "武器", "战略", "战术", "军队", "政治", "时政",
      "警察制度", "朝鲜战争"], 3),
    ("06.素材资料库/02.历史与文化",
     ["历史", "朝代", "民国", "南北朝", "楚朝", "春秋", "秦汉", "秦朝",
      "唐宋", "明清", "文化", "传统", "革命", "文物", "考古"], 2),
    ("06.素材资料库/04.哲学与宗教",
     ["哲学", "宗教", "道教", "佛教", "诸子百家", "神话", "庄子", "论语",
      "黄老", "王阳明", "风俗信仰"], 3),
    ("06.素材资料库/01.科技与互联网",
     ["互联网", "计算机", "网络", "电子", "通信", "元器件", "游戏产业",
      "操作系统发展", "github", "开源"], 2),
    ("06.素材资料库/05.文艺与娱乐",
     ["电影", "电视剧", "纪录片", "音乐", "动漫", "国产动画", "歌曲", "诗歌"], 2),
    ("06.素材资料库/06.经济与社会",
     ["经济", "商业", "公司", "管理", "社会", "产业", "物流", "房地产",
      "企业", "股东", "分成"], 2),
    ("07.娱乐与爱好/01.娱乐",
     ["游戏攻略", "娱乐", "口琴", "古琴", "摄影", "茶艺", "魔兽", "剑网三"], 2),
    ("00.个人系统/03.个人档案",
     ["账号", "密码", "保险", "邮箱", "证件"], 3),
    ("00.个人系统/04.成长记录",
     ["日记", "感悟", "复盘", "人生感悟"], 2),
]

STRONG_PATTERNS: List[Tuple[str, str, int]] = [
    (r"\bmp-\d+", "99.归档/02.已结束项目", 10),
    (r"\bsprint\d+", "99.归档/02.已结束项目", 10),
    (r"feeds(backend|req)-\d+", "99.归档/02.已结束项目", 10),
    (r"灵潮来袭", "03.创意写作/03.写作项目/灵潮来袭：盛夏计划", 12),
    (r"知乎", "06.素材资料库/02.历史与文化", 4),
    (r"csdn", "01.专业技术/02.编程开发", 4),
    (r"简书", "04.学习与阅读/01.读书笔记", 3),
]

# ---------------------------------------------------------------------------
# 原始目录映射规则： (原目录前缀, 目标, 模式, 默认子目录)
# 模式 fixed      : 直接用「目标」
# 模式 prefer_dir : 内容只能在「目标(顶层)」内细分；越界则回退「默认子目录」
# 越长的前缀优先匹配。
# ---------------------------------------------------------------------------
DIR_RULES: List[Tuple[str, str, str, Optional[str]]] = [
    # —— 创意写作：作品项目（最高优先，避免被误判为素材）——
    ("12.我的项目/01.灵潮来袭：盛夏计划",
     "03.创意写作/03.写作项目/灵潮来袭：盛夏计划", "fixed", None),
    ("01.灵潮来袭：盛夏计划",
     "03.创意写作/03.写作项目/灵潮来袭：盛夏计划", "fixed", None),
    ("12.我的项目", "03.创意写作/03.写作项目", "fixed", None),
    ("11.我的写作/04.灵感搜集", "03.创意写作/03.写作项目", "fixed", None),
    ("11.我的写作/02.项目", "03.创意写作/03.写作项目", "fixed", None),
    ("11.我的写作/06 写作技巧总结", "03.创意写作/01.写作技法", "fixed", None),
    ("11.我的写作/7.作品分析", "03.创意写作/02.作品分析与参考", "fixed", None),
    # —— 写作素材：各类「资料收集」「文化与娱乐」「道教」——
    ("11.我的写作/05.资料收集", "06.素材资料库",
     "prefer_dir", "06.素材资料库/02.历史与文化"),
    ("11.我的写作/02.资料收集", "06.素材资料库",
     "prefer_dir", "06.素材资料库/02.历史与文化"),
    ("11.我的写作/文化与娱乐", "06.素材资料库/05.文艺与娱乐", "fixed", None),
    ("11.我的写作/道教", "06.素材资料库/04.哲学与宗教", "fixed", None),
    # 11.我的写作 根目录：松散文件，既有素材也有写作技法 → 内容判定，
    # 但限制在「素材资料库 / 创意写作」两个顶层间，越界回退素材。
    ("11.我的写作", "06.素材资料库",
     "prefer_dir", "06.素材资料库/02.历史与文化"),
    # —— 工作 / 职业发展 ——
    ("02.工作/00.爱奇艺", "02.职业发展/03.职业归档/爱奇艺", "fixed", None),
    ("02.工作/02.爱奇艺", "02.职业发展/03.职业归档/爱奇艺", "fixed", None),
    ("02.工作/09.归档", "02.职业发展/03.职业归档",
     "prefer_dir", "02.职业发展/03.职业归档/爱奇艺"),
    ("02.工作/3.效率提升", "02.职业发展/02.工作方法论", "fixed", None),
    ("02.工作/工作准备", "02.职业发展/01.求职准备", "fixed", None),
    ("02.工作/考公", "02.职业发展/01.求职准备", "fixed", None),
    ("3.效率提升", "02.职业发展/02.工作方法论", "fixed", None),
    ("蘑菇街", "02.职业发展/03.职业归档/蘑菇街", "fixed", None),
    # 02.工作 根目录：MP/季度总结流水账 + 少量技术 → 内容判定（不限顶层）
    ("02.工作", None, "content", None),
    # —— 专业技术 ——
    ("03.IT", "01.专业技术", "prefer_dir", "01.专业技术/03.工具与环境"),
    ("专业知识", "01.专业技术", "prefer_dir", "01.专业技术/01.测试体系"),
    ("开发笔记", "01.专业技术/02.编程开发", "fixed", None),
    ("一些知识", "01.专业技术", "prefer_dir", "01.专业技术/03.工具与环境"),
    # —— 个人系统 ——
    ("00.计划与跟进", "00.个人系统/01.计划与目标", "fixed", None),
    ("01.个人管理", "00.个人系统", "prefer_dir", "00.个人系统/03.个人档案"),
    # —— 学习与阅读 ——
    ("06.学习", "04.学习与阅读", "prefer_dir", "04.学习与阅读/01.读书笔记"),
    ("读书", "04.学习与阅读/01.读书笔记", "fixed", None),
    ("open.163.com", "04.学习与阅读/02.课程与专题", "fixed", None),
    # —— 财富与生活 ——
    ("05.理财管理", "05.财富与生活/01.理财投资", "fixed", None),
    ("股票", "05.财富与生活/01.理财投资", "fixed", None),
    ("07.生活与健康", "05.财富与生活/02.生活与健康", "fixed", None),
    ("10.家庭", "05.财富与生活/03.家庭", "fixed", None),
    # —— 娱乐与爱好 ——
    ("08.工作外项目", "07.娱乐与爱好/03.副业与想法", "fixed", None),
    ("09.娱乐", "07.娱乐与爱好/01.娱乐", "fixed", None),
    # —— 素材资料库（收藏 / 摘录 / 主题）——
    ("微信收藏", "06.素材资料库", "prefer_dir", "06.素材资料库/01.科技与互联网"),
    ("摘录", "06.素材资料库", "prefer_dir", "06.素材资料库/02.历史与文化"),
    ("2.5经科政史", "06.素材资料库", "prefer_dir", "06.素材资料库/06.经济与社会"),
    ("科学与知识", "06.素材资料库/03.科学与自然", "fixed", None),
    # —— 纯内容判定 ——
    ("未分类", None, "content", None),
    ("杂记", None, "content", None),
]

TITLE_RE = re.compile(r"^title:\s*[\"']?(.+?)[\"']?\s*$", re.MULTILINE)
SKIP_TOP = {"folder"}  # 垃圾/无关目录


@dataclass
class ClassifyResult:
    orig_dir: str
    filename: str
    title: str
    preview: str
    suggested_dir: str
    score: int
    confidence: str
    basis: str
    matched_rules: str


def top_level(target: str) -> str:
    return target.split("/", 1)[0]


def parse_note(path: Path, preview_len: int) -> Tuple[str, str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    title = path.stem
    m = TITLE_RE.search(text)
    if m:
        title = m.group(1).strip()
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            body = parts[2]
    body = re.sub(r"\s+", " ", body.strip())
    return title, body[:preview_len]


def score_content(text: str) -> Tuple[str, int, int, str]:
    """返回 (最佳目标, 最佳分, 与第二名差距, 命中关键词)。无命中返回('',0,0,'')。"""
    lower = text.lower()
    scores: Counter = Counter()
    hits: Dict[str, List[str]] = defaultdict(list)
    for pattern, target, weight in STRONG_PATTERNS:
        if re.search(pattern, lower, re.IGNORECASE):
            scores[target] += weight
            hits[target].append(f"re:{pattern}")
    for target, keywords, weight in RULES:
        for kw in keywords:
            if kw.lower() in lower:
                scores[target] += weight
                hits[target].append(kw)
    if not scores:
        return "", 0, 0, ""
    best, best_score = scores.most_common(1)[0]
    second = scores.most_common(2)[1][1] if len(scores) > 1 else 0
    matched = ", ".join(sorted(set(hits[best]))[:8])
    return best, best_score, best_score - second, matched


def confidence_from(score: int, margin: int) -> str:
    if score >= 8 and margin >= 4:
        return "高"
    if score >= 4 and margin >= 2:
        return "中"
    return "低"


def match_dir_rule(rel_dir: str) -> Optional[Tuple[str, Optional[str], str, Optional[str]]]:
    """最长前缀匹配 DIR_RULES。"""
    best: Optional[Tuple[str, Optional[str], str, Optional[str]]] = None
    best_len = -1
    for prefix, target, mode, default in DIR_RULES:
        if rel_dir == prefix or rel_dir.startswith(prefix + "/"):
            if len(prefix) > best_len:
                best = (prefix, target, mode, default)
                best_len = len(prefix)
    return best


def classify(path: Path, root: Path, preview_len: int) -> ClassifyResult:
    rel_dir = path.parent.relative_to(root).as_posix()
    if rel_dir == ".":
        rel_dir = "(根)"
    title, preview = parse_note(path, preview_len)
    combined = f"{title}\n{preview}"
    c_target, c_score, c_margin, c_matched = score_content(combined)

    rule = match_dir_rule(rel_dir)

    if rule is None:
        # 无映射 → 纯内容
        if c_target:
            return ClassifyResult(rel_dir, path.name, title, preview, c_target,
                                  c_score, confidence_from(c_score, c_margin),
                                  "内容", c_matched)
        return ClassifyResult(rel_dir, path.name, title, preview, "待人工",
                              0, "低", "无", "")

    _, target, mode, default = rule

    if mode == "fixed":
        return ClassifyResult(rel_dir, path.name, title, preview, target,  # type: ignore
                              c_score, "高", "原目录", c_matched)

    if mode == "content":
        if c_target:
            return ClassifyResult(rel_dir, path.name, title, preview, c_target,
                                  c_score, confidence_from(c_score, c_margin),
                                  "内容", c_matched)
        return ClassifyResult(rel_dir, path.name, title, preview, "待人工",
                              0, "低", "无", "")

    # prefer_dir：顶层由原目录锁定，内容只在该顶层内细分
    locked_top = top_level(target)  # type: ignore
    if c_target and top_level(c_target) == locked_top:
        return ClassifyResult(rel_dir, path.name, title, preview, c_target,
                              c_score, confidence_from(c_score, c_margin),
                              "原目录+内容", c_matched)
    # 内容越界或无命中 → 用默认子目录
    fallback = default or target  # type: ignore
    return ClassifyResult(rel_dir, path.name, title, preview, fallback,  # type: ignore
                          c_score, "中", "原目录(默认)", c_matched)


def iter_md_files(root: Path):
    for p in sorted(root.rglob("*.md")):
        parts = p.relative_to(root).parts
        if parts and parts[0] in SKIP_TOP:
            continue
        if ".wiznote-export" in parts:
            continue
        yield p


def write_csv(results: List[ClassifyResult], path: Path) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["原目录", "文件名", "标题", "内容预览", "建议目录",
                    "得分", "置信度", "判定依据", "匹配关键词"])
        for r in results:
            w.writerow([r.orig_dir, r.filename, r.title, r.preview,
                        r.suggested_dir, r.score, r.confidence, r.basis,
                        r.matched_rules])


def write_md(results: List[ClassifyResult], path: Path, root: Path) -> None:
    by_dir: Dict[str, List[ClassifyResult]] = defaultdict(list)
    for r in results:
        by_dir[r.suggested_dir].append(r)

    conf = Counter(r.confidence for r in results)
    basis = Counter(r.basis for r in results)
    lines = [
        "# 笔记归类建议（原目录优先）",
        "",
        f"> 生成时间：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"> 扫描根目录：`{root}`",
        f"> 总计：**{len(results)}** 篇",
        "",
        "## 判定依据统计",
        "",
        f"- 原目录映射（fixed）：{basis.get('原目录', 0)} 篇",
        f"- 原目录锁顶层 + 内容细分：{basis.get('原目录+内容', 0)} 篇",
        f"- 原目录默认子目录：{basis.get('原目录(默认)', 0)} 篇",
        f"- 纯内容判定：{basis.get('内容', 0)} 篇",
        f"- 待人工：{basis.get('无', 0)} 篇",
        "",
        "## 置信度统计",
        "",
        f"- 高：{conf.get('高', 0)} 篇",
        f"- 中：{conf.get('中', 0)} 篇",
        f"- 低：{conf.get('低', 0)} 篇",
        "",
        "## 目录分布",
        "",
    ]
    for target, count in Counter(r.suggested_dir for r in results).most_common():
        lines.append(f"- `{target}`：{count} 篇")
    lines.append("")
    lines.append("## 按建议目录分组")
    lines.append("")
    for target in sorted(by_dir.keys(), key=lambda k: (-len(by_dir[k]), k)):
        items = by_dir[target]
        lines.append(f"### {target}（{len(items)} 篇）")
        lines.append("")
        for r in sorted(items, key=lambda x: x.title)[:60]:
            lines.append(f"- {r.title} — 原:`{r.orig_dir}` / {r.basis} / {r.confidence}")
        if len(items) > 60:
            lines.append(f"- … 另有 {len(items) - 60} 篇，见 CSV")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="笔记归类建议（原目录优先）")
    parser.add_argument(
        "-i", "--input-dir", type=Path,
        default=Path("/Users/lianqiang/Documents/AI/为知笔记导出/全量导出数据"),
        help="导出根目录（扫描整棵树）")
    parser.add_argument(
        "-o", "--output-dir", type=Path,
        default=Path("/Users/lianqiang/Documents/AI/为知笔记导出"))
    parser.add_argument("--preview-len", type=int, default=100)
    args = parser.parse_args()

    root = args.input_dir.expanduser().resolve()
    out = args.output_dir.expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"输入目录不存在: {root}")

    results = [classify(p, root, args.preview_len) for p in iter_md_files(root)]

    csv_path = out / "笔记归类建议.csv"
    md_path = out / "笔记归类建议.md"
    write_csv(results, csv_path)
    write_md(results, md_path, root)

    conf = Counter(r.confidence for r in results)
    basis = Counter(r.basis for r in results)
    print(f"已处理 {len(results)} 篇")
    print(f"  判定依据: 原目录={basis.get('原目录',0)} "
          f"原目录+内容={basis.get('原目录+内容',0)} "
          f"原目录默认={basis.get('原目录(默认)',0)} "
          f"内容={basis.get('内容',0)} 待人工={basis.get('无',0)}")
    print(f"  置信度: 高={conf.get('高',0)} 中={conf.get('中',0)} 低={conf.get('低',0)}")
    print(f"CSV: {csv_path}")
    print(f"MD:  {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
