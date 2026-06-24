#!/usr/bin/env python3
"""LLM 归类复核：对笔记归类建议.csv 中 LLM 列为空的行批量复核写回。"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path
from typing import Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from classify_uncategorized import (  # noqa: E402
    classify,
    score_content,
    match_dir_rule,
    top_level,
    confidence_from,
    STRONG_PATTERNS,
)

ROOT = Path("/Users/lianqiang/Documents/AI/为知笔记导出/全量导出数据")
CSV_PATH = Path("/Users/lianqiang/Documents/AI/为知笔记导出/笔记归类建议.csv")

WRITING_KW = re.compile(
    r"世界观|大纲|细纲|设定|主角|小说|玄幻|修仙|穿越|重生|故事|灵感|脑洞|网文|"
    r"功法|超凡|人物|国号|势力|分卷|境界|写作|龙空|范文|情节|立意|炼丹|梦境|"
    r"修炼|打斗|剧情|神仙|世界规则|主世界|星系|晶壁|炎黄|里世界",
    re.I,
)
CS_KW = re.compile(
    r"二叉|红黑|哈夫曼|b树|数据结构|排序算法|\d+\.树-|冒泡排序|快速排序|编码实现",
    re.I,
)
GAME_KW = re.compile(r"剑网三|魔兽世界|魔兽|游戏攻略|PVP|轻功|帮会|副本", re.I)
BOOK_KW = re.compile(r"读书笔记|如何阅读|书单|读后感|读书", re.I)
HEALTH_KW = re.compile(r"健康|运动|增肥|呼吸|肤质|跑步|肌肉|腹式", re.I)
HOBBY_KW = re.compile(r"口琴|古琴|摄影|茶艺|魔兽|剑网", re.I)
TECH_TOOL_KW = re.compile(r"charles|抓包|lscpu|ntfs|录屏|git |jenkins|docker", re.I)
LINGCHAO_KW = re.compile(r"灵潮|盛夏计划|神圣公司|玄黄|里世界", re.I)
WORK_KW = re.compile(r"爱奇艺|iqiyi|测试环境|工作居住证|测试账号", re.I)


def _reason_short(s: str, max_len: int = 20) -> str:
    s = s.replace("\n", " ").strip()
    return s[:max_len]


def strong_archive(title: str, text: str) -> Optional[str]:
    combined = f"{title}\n{text}"
    if re.search(r"\bmp-\d+", combined, re.I):
        return "99.归档/02.已结束项目"
    if re.search(r"\bsprint\d+", combined, re.I):
        return "99.归档/02.已结束项目"
    if re.search(r"feeds(backend|req)-\d+", combined, re.I):
        return "99.归档/02.已结束项目"
    if re.search(r"(日报|周报|季报|季度总结|转正总结)", combined):
        return "99.归档/01.工作日志"
    if re.search(r"20\d{2}Q[1-4]", title, re.I):
        return "99.归档/01.工作日志"
    return None


def lingchao_subdir(orig: str, title: str, preview: str) -> Optional[str]:
    base = "03.创意写作/03.写作项目/灵潮来袭：盛夏计划"
    if not (orig.startswith("12.我的项目") or orig.startswith("01.灵潮来袭") or LINGCHAO_KW.search(f"{title}{preview}")):
        return None
    text = f"{orig} {title} {preview}".lower()
    if any(k in text for k in ("人物", "主角", "配角", "龙套", "女主")):
        return f"{base}/03.人物"
    if any(k in text for k in ("设定", "世界观", "超凡", "法术", "体系", "国内现状")):
        return f"{base}/04.世界设定"
    if any(k in text for k in ("大纲", "分卷", "剧情", "故事脉络")):
        return f"{base}/02.故事脉络"
    if any(k in text for k in ("正文", "章节")):
        return f"{base}/07.正文"
    if any(k in text for k in ("草稿",)):
        return f"{base}/08.草稿"
    return base


def fix_by_orig_dir(orig: str, title: str, preview: str, script: str) -> Optional[Tuple[str, str, str]]:
    combined = f"{title}\n{preview}"

    if orig.startswith("12.我的项目") or orig.startswith("01.灵潮来袭") or orig.startswith("11.我的写作/04.灵感搜集") or orig.startswith("11.我的写作/02.项目"):
        sub = lingchao_subdir(orig, title, preview)
        if sub:
            return sub, "高", "写作项目原目录"
        return "03.创意写作/03.写作项目", "高", "写作项目原目录"

    if orig.startswith("11.我的写作/06") or "写作技巧" in orig:
        return "03.创意写作/01.写作技法", "高", "写作技法原目录"

    if orig.startswith("11.我的写作/7.作品分析") or "作品分析" in orig:
        return "03.创意写作/02.作品分析与参考", "高", "作品分析原目录"

    if orig.startswith("11.我的写作/05.资料收集") or orig.startswith("11.我的写作/02.资料收集"):
        if script.startswith("06.素材资料库"):
            return script, "高", "资料收集按主题"
        return script or "06.素材资料库/02.历史与文化", "中", "资料收集默认历史"

    if orig.startswith("11.我的写作"):
        if GAME_KW.search(combined):
            return "06.素材资料库/05.文艺与娱乐", "中", "游戏参考归文艺娱乐"
        if WRITING_KW.search(combined) and script.startswith("06.素材资料库"):
            if LINGCHAO_KW.search(combined):
                sub = lingchao_subdir(orig, title, preview)
                return (sub or "03.创意写作/03.写作项目/灵潮来袭：盛夏计划"), "中", "写作非素材改创意"
            return "03.创意写作/03.写作项目", "中", "写作特征改创意写作"
        if script.startswith("03.创意写作"):
            return script, "高", "写作目录脚本同意"
        if script.startswith("06.素材资料库"):
            return script, "中", "写作根目录素材参考"

    if orig.startswith("02.工作/00.爱奇艺") or orig.startswith("02.工作/02.爱奇艺"):
        arch = strong_archive(title, preview)
        if arch:
            return arch, "高", "MP需求号应归档"
        if TECH_TOOL_KW.search(combined) and "charles" in combined.lower():
            return "01.专业技术/03.工具与环境", "高", "Charles抓包通用技"
        return "02.职业发展/03.职业归档/爱奇艺", "高", "爱奇艺职业归档"

    if "蘑菇街" in orig:
        return "02.职业发展/03.职业归档/蘑菇街", "高", "蘑菇街职业归档"

    if "MoboGenie" in orig or "mobogenie" in orig.lower():
        return "02.职业发展/03.职业归档/MoboGenie", "高", "MoboGenie归档"

    if orig.startswith("03.IT"):
        if script.startswith("01.专业技术"):
            return script, "高", "IT技术脚本同意"
        return "01.专业技术/03.工具与环境", "中", "IT默认工具环境"

    if orig.startswith("06.学习") or orig == "读书" or orig == "open.163.com":
        if "/小说" in orig or "小说" in orig.split("/")[-1]:
            return "04.学习与阅读/01.读书笔记", "高", "小说读书笔记"
        if BOOK_KW.search(combined):
            return "04.学习与阅读/01.读书笔记", "高", "读书学习笔记"
        if script.startswith("04.学习与阅读"):
            return script, "高", "学习目录脚本同意"
        if script and script != "待人工":
            return script, "中", "学习目录脚本同意"
        return "04.学习与阅读/01.读书笔记", "中", "学习默认读书笔记"

    if orig.startswith("05.理财") or orig == "股票":
        return "05.财富与生活/01.理财投资", "高", "理财原目录"

    if orig.startswith("07.生活与健康"):
        return "05.财富与生活/02.生活与健康", "高", "生活健康原目录"

    if orig.startswith("08.工作外项目"):
        return "07.娱乐与爱好/03.副业与想法", "高", "副业想法原目录"

    if orig.startswith("09.娱乐"):
        return "07.娱乐与爱好/01.娱乐", "高", "娱乐原目录"

    if orig.startswith("10.家庭"):
        return "05.财富与生活/03.家庭", "高", "家庭原目录"

    if orig in ("微信收藏", "摘录", "科学与知识"):
        if script.startswith("06.素材资料库"):
            return script, "中", "收藏摘录素材库"
        return "06.素材资料库/01.科技与互联网", "中", "收藏默认科技"

    if orig == "开发笔记":
        return "01.专业技术/02.编程开发", "高", "开发笔记原目录"

    if orig.startswith("02.工作"):
        arch = strong_archive(title, preview)
        if arch:
            return arch, "高", "工作流水账归档"
        if WORK_KW.search(combined):
            return "02.职业发展/03.职业归档/爱奇艺", "中", "爱奇艺工作相关"
        if script and script != "待人工":
            return script, "中", "工作目录脚本同意"

    return None


def fix_content_heuristics(orig: str, title: str, preview: str, script: str) -> Optional[Tuple[str, str, str]]:
    combined = f"{title}\n{preview}"

    arch = strong_archive(title, preview)
    if arch:
        return arch, "高", "流水账强匹配归档"

    if HOBBY_KW.search(combined):
        return "07.娱乐与爱好/02.兴趣", "中", "兴趣爱好内容"

    if HEALTH_KW.search(combined) and orig.startswith("01.个人管理"):
        return "05.财富与生活/02.生活与健康", "高", "健康类改生活健康"

    if TECH_TOOL_KW.search(combined):
        return "01.专业技术/03.工具与环境", "中", "工具环境类技术"

    if BOOK_KW.search(combined) or (title.startswith("《") and title.endswith("》")):
        return "04.学习与阅读/01.读书笔记", "中", "书名格式归读书笔记"

    if "年度总结" in title and "季度" not in title:
        return "00.个人系统/02.复盘与总结", "中", "年度总结归复盘"

    if LINGCHAO_KW.search(combined):
        sub = lingchao_subdir(orig, title, preview)
        return (sub or "03.创意写作/03.写作项目/灵潮来袭：盛夏计划"), "高", "灵潮写作项目"

    if WRITING_KW.search(combined) and orig in ("未分类", "杂记"):
        return "03.创意写作/03.写作项目", "中", "写作特征归创意"

    if CS_KW.search(combined) and orig in ("未分类", "杂记"):
        return "01.专业技术/02.编程开发", "中", "数据结构归编程"

    if re.search(r"知乎|史书|历史|朝代|考古", combined) and orig in ("未分类", "杂记"):
        return "06.素材资料库/02.历史与文化", "中", "历史知乎归素材"

    if re.search(r"航天|火箭|探月|光刻机|芯片|医学|生物", combined) and orig in ("未分类", "杂记"):
        return "06.素材资料库/03.科学与自然", "中", "科学自然归素材"

    if WORK_KW.search(combined):
        return "02.职业发展/03.职业归档/爱奇艺", "中", "爱奇艺工作相关"

    return None


def review_row(row: dict, root: Path) -> Tuple[str, str, str]:
    orig = row.get("原目录", "")
    title = row.get("标题", "")
    preview = row.get("内容预览", "")
    script = row.get("建议目录", "")
    filename = row.get("文件名", "")

    # 1. 原目录规则
    fixed = fix_by_orig_dir(orig, title, preview, script)
    if fixed:
        return fixed

    # 2. 内容启发式
    fixed = fix_content_heuristics(orig, title, preview, script)
    if fixed:
        return fixed

    # 3. 重新跑 classify（读文件全文前100字）
    fpath = root / orig / filename if orig else root / filename
    if fpath.is_file():
        result = classify(fpath, root, 200)
        target = result.suggested_dir
        conf = result.confidence
        basis = result.basis

        # MP 覆盖 classify 的爱奇艺结果
        arch = strong_archive(title, result.preview or preview)
        if arch:
            return arch, "高", "MP需求号应归档"

        if target == "待人工":
            c_target, c_score, c_margin, _ = score_content(f"{title}\n{result.preview}")
            if c_target:
                return c_target, confidence_from(c_score, c_margin), "内容关键词匹配"
            # classify 无法判定时不立即放弃，继续尝试脚本建议
        else:
            reason_map = {
                "原目录": "原目录映射",
                "原目录+内容": "原目录加内容细分",
                "原目录(默认)": "原目录默认子目录",
                "内容": "内容语义匹配",
            }
            return target, conf, _reason_short(reason_map.get(basis, basis))

    # 4. 接受脚本建议（修正 MP 在爱奇艺的情况）
    if script and script != "待人工":
        arch = strong_archive(title, preview)
        if arch:
            return arch, "高", "MP需求号应归档"
        if script.startswith("02.职业发展/03.职业归档/爱奇艺") and re.search(r"\bmp-\d+", title, re.I):
            return "99.归档/02.已结束项目", "高", "MP需求号应归档"
        conf = row.get("置信度", "中") or "中"
        return script, conf, "脚本建议同意"

    # 5. 纯预览内容打分
    c_target, c_score, c_margin, _ = score_content(f"{title}\n{preview}")
    if c_target:
        return c_target, confidence_from(c_score, c_margin), "预览内容匹配"

    return "待人工", "低", "无法判定待人工"


def main() -> int:
    with CSV_PATH.open("r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    for col in ("LLM建议目录", "LLM置信度", "LLM理由"):
        if col not in fieldnames:
            fieldnames.append(col)

    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--retry-manual", action="store_true", help="重跑 LLM=待人工 的行")
    parser.add_argument("--retry-reason", type=str, help="重跑指定 LLM理由 的行")
    args = parser.parse_args()

    if args.retry_manual:
        pending = [i for i, r in enumerate(rows) if r.get("LLM建议目录") == "待人工"]
    elif args.retry_reason:
        pending = [i for i, r in enumerate(rows) if r.get("LLM理由") == args.retry_reason]
    else:
        pending = [i for i, r in enumerate(rows) if not (r.get("LLM建议目录") or "").strip()]
    diffs = []

    for idx in pending:
        llm_dir, llm_conf, llm_reason = review_row(rows[idx], ROOT)
        script = rows[idx].get("建议目录", "")
        rows[idx]["LLM建议目录"] = llm_dir
        rows[idx]["LLM置信度"] = llm_conf
        rows[idx]["LLM理由"] = llm_reason
        if script != llm_dir:
            diffs.append((idx + 2, rows[idx].get("标题", "")[:40], script, llm_dir, llm_reason))

    with CSV_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    still_pending = sum(1 for r in rows if not (r.get("LLM建议目录") or "").strip())
    manual = sum(1 for r in rows if r.get("LLM建议目录") == "待人工")
    print(f"处理 {len(pending)} 条", end="")
    if pending:
        print(f"（行 {pending[0]+2}–{pending[-1]+2}）")
    else:
        print()
    print(f"与脚本不一致: {len(diffs)} 条")
    print(f"LLM待人工: {manual} 条")
    print(f"仍未填 LLM 列: {still_pending} 条")
    print("\n典型纠正（前10）:")
    for item in diffs[:10]:
        print(f"  行{item[0]}《{item[1]}》 {item[2]} → {item[3]}（{item[4]}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
