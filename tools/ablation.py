"""消融实验：规则模板（A）vs 多模态大模型（B）。

用法：
    python -m tools.ablation
    python -m tools.ablation --limit 20

产出：
    reports/ablation_<时间戳>.md      对比表，可直接放进项目文档
    reports/ablation_<时间戳>.json    明细
    reports/blind_eval_<时间戳>.csv   双人盲评打分表（A/B 已匿名化）

实验设计：
  - 两组用**同一份测试集、同一套指标口径**（tools/metrics.py），
    这是结论可信的前提。
  - 对照组在类别判定上给予乐观假设（见 rule_baseline.py），
    使差距只归因于文本生成能力，而非识别错误。
  - 客观指标（依据引用正确率、要素完整率）自动计算；
    主观指标（规范性通过率）自动口径仅作参考，
    最终以 blind_eval CSV 的双人盲评结果为准。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows 控制台默认 GBK，下面的中文与 ⚠️ 会直接抛 UnicodeEncodeError
# 把整个实验打断。显式切 UTF-8，并让编不出的字符降级显示。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("DB_PATH", "./data/ablation_reports.json")

from app.compose import fmt_time  # noqa: E402
from app.models import GeoLocation  # noqa: E402
from app.pipeline import PipelineError, analyze_and_compose  # noqa: E402
from app.rag import get_kb  # noqa: E402
from tools.metrics import auto_text_pass, auto_text_quality, correct_basis_for  # noqa: E402
from tools.rule_baseline import rule_baseline_report  # noqa: E402

TESTSET = ROOT / "data" / "testset.json"


def load_items(path: Path, limit: int = 0) -> tuple[list[dict], bool]:
    if not path.exists():
        print(f"[错误] 测试集不存在：{path}")
        print("       请先运行：python -m tools.make_dataset")
        raise SystemExit(1)
    data = json.loads(path.read_text(encoding="utf-8"))
    items = [i for i in data.get("items", []) if i.get("gt_issue_id")]
    if not items:
        print("[错误] 测试集中没有已标注 gt_issue_id 的样本。")
        raise SystemExit(1)
    # 合成集要单独标出来：示意图上两组的差距会被放大或压缩，不能当真实结论
    return (items[:limit] if limit else items), bool(data.get("synthetic"))


def main() -> int:
    parser = argparse.ArgumentParser(description="消融实验：规则模板 vs 多模态大模型")
    parser.add_argument("--testset", default=str(TESTSET))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--out", default=str(ROOT / "reports"))
    args = parser.parse_args()

    from app.config import settings

    kb = get_kb()
    items, synthetic = load_items(Path(args.testset), args.limit)

    print("=" * 66)
    print("  随行上报 · 消融实验")
    print("=" * 66)
    print(f"  样本数   : {len(items)}")
    if synthetic:
        print("  ⚠️  测试集为程序合成的示意图，两组差距不能作为真实场景结论。")
    print(f"  对照组 A : 规则模板（不使用大模型）")
    print(f"  方案组 B : 多模态大模型（{settings.mode_label}）")
    if settings.is_mock:
        print()
        print("  ⚠️  当前为离线样例模式，B 组结果不代表真实模型能力，仅供流程验证。")
    print("=" * 66)
    print()

    rows: list[dict] = []

    for idx, item in enumerate(items, 1):
        image_rel = item["image"]
        gt_id = item["gt_issue_id"]
        gt_name = item.get("gt_issue_name") or (kb.get(gt_id).name if kb.get(gt_id) else "")
        gt_facility = item.get("gt_facility_id")
        location = GeoLocation(address="测试集样本点位")
        captured_at = fmt_time(datetime.now())

        # ---- 对照组 A ----
        text_a, basis_a = rule_baseline_report(
            gt_issue_id=gt_id,
            issue_name=gt_name,
            location=location,
            captured_at_text=captured_at,
            facility_id=gt_facility,
            kb=kb,
        )

        # ---- 方案组 B ----
        text_b, basis_b, pred_id, error = "", [], "", ""
        try:
            report = analyze_and_compose(ROOT / image_rel, location=location)
            text_b = report.report_text
            basis_b = [f"{b.source}{b.clause}" for b in report.llm.basis]
            pred_id = report.llm.issues[0].issue_id if report.llm.issues else ""
        except PipelineError as exc:
            error = str(exc)

        # 两组的依据正确性都对着同一个 GT 判，且共用 metrics 里的口径，
        # 避免"两组用了不同统计方法"这种让结论失效的错误
        entry = kb.get(gt_id)
        correct = correct_basis_for(entry) if entry else set()

        rows.append(
            {
                "image": Path(image_rel).name,
                "gt_id": gt_id,
                "gt_name": gt_name,
                "gt_basis": "；".join(sorted(correct)),
                "a_text": text_a,
                "a_basis": "；".join(basis_a),
                "a_citation_ok": bool(correct & set(basis_a)),
                "a_quality": auto_text_quality(text_a),
                "a_pass": auto_text_pass(text_a),
                "b_text": text_b,
                "b_basis": "；".join(basis_b),
                "b_citation_ok": bool(correct & set(basis_b)),
                "b_quality": auto_text_quality(text_b),
                "b_pass": auto_text_pass(text_b),
                "b_pred_id": pred_id,
                "b_identify_ok": pred_id == gt_id,
                "error": error,
            }
        )

        print(
            f"  [{idx}/{len(items)}] {Path(image_rel).name}  "
            f"A依据{'✓' if rows[-1]['a_citation_ok'] else '✗'}  "
            f"B依据{'✓' if rows[-1]['b_citation_ok'] else '✗'}  "
            f"B识别{'✓' if rows[-1]['b_identify_ok'] else '✗'}"
        )

    # ------------------------------------------------------------ 汇总
    n = len(rows)

    def rate(key: str, subset: list[dict]) -> float:
        return sum(r[key] for r in subset) / len(subset) if subset else 0.0

    def avg(key: str, subset: list[dict]) -> float:
        return sum(r[key] for r in subset) / len(subset) if subset else 0.0

    # 配对子集：B 识别正确的样本。
    # A 组被直接喂了标注答案，只有在 B 也识别对的样本上比较两组，
    # 才是"同等前提下的文本生成能力"对比。全量对比会把 B 的识别错误
    # 算进文本生成的账上，得出"大模型连依据都不会引"的错误结论。
    paired = [r for r in rows if r["b_identify_ok"]]

    b_ident = rate("b_identify_ok", rows)

    # 配对对比（主结论）
    p_a_cite = rate("a_citation_ok", paired)
    p_b_cite = rate("b_citation_ok", paired)
    p_a_qual = avg("a_quality", paired)
    p_b_qual = avg("b_quality", paired)
    p_a_pass = rate("a_pass", paired)
    p_b_pass = rate("b_pass", paired)

    # 端到端（B 组系统实际表现，含识别错误的影响）
    e_b_cite = rate("b_citation_ok", rows)
    e_b_pass = rate("b_pass", rows)

    def delta(a: float, b: float) -> str:
        diff = b - a
        return f"+{diff:.1%}" if diff >= 0 else f"{diff:.1%}"

    paired_note = (
        f"配对样本 {len(paired)}/{n} 条（对照组仅在模型识别正确的样本上参与比较，"
        f"以保证两组前提相同）。"
        if paired
        else "**配对样本为 0**：模型未在任何样本上识别正确，无法进行同等前提的比较。"
        "此时下表的配对结果不具参考价值，应先排查识别环节。"
    )

    md = [
        "# 消融实验报告：规则模板 vs 多模态大模型",
        "",
        f"- 实验时间：{datetime.now().isoformat(timespec='seconds')}",
        f"- 样本数：{n}",
        f"- 运行模式：{settings.mode_label}",
        "",
        "## 实验设计",
        "",
        "两组使用同一测试集、同一套指标口径（`tools/metrics.py`）。",
        "",
        "对照组 A 是规则模板方案：看不懂图片，问题类别直接使用标注答案，",
        "依据由知识库反查，文本由固定模板拼接。这样做是为了让它代表",
        "**「类别完全判对」前提下的规则方案上限** —— 否则差距会混入识别错误，",
        "无法归因到文本生成能力上。",
        "",
        "因此主对比在**配对子集**（模型也识别正确的样本）上进行，",
        "这才是同等前提下的比较。",
        "",
        paired_note,
        "",
        "## 主对比：配对样本（同等前提）",
        "",
        "| 指标 | A 规则模板 | B 多模态大模型 | 增益 |",
        "|---|---|---|---|",
        f"| 依据引用正确率 | {p_a_cite:.1%} | {p_b_cite:.1%} | {delta(p_a_cite, p_b_cite)} |",
        f"| 文本规范性分（自动口径，0~1） | {p_a_qual:.3f} | {p_b_qual:.3f} | {delta(p_a_qual, p_b_qual)} |",
        f"| 文本通过率（自动口径） | {p_a_pass:.1%} | {p_b_pass:.1%} | {delta(p_a_pass, p_b_pass)} |",
        "",
        "## 系统端到端表现（B 组，含识别环节）",
        "",
        f"- 问题类别识别准确率：**{b_ident:.1%}**",
        f"- 依据引用正确率：**{e_b_cite:.1%}**",
        f"- 文本通过率：**{e_b_pass:.1%}**",
        "",
        "## 结论",
        "",
        _conclusion(p_a_cite, p_b_cite, p_a_qual, p_b_qual, len(paired)),
        "",
        "> 「文本规范性」为自动代理口径，正式结论以 `blind_eval_*.csv` 的",
        "> 双人盲评结果为准。两份结果应并列呈现，不可只报其一。",
        "",
    ]

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    (out_dir / f"ablation_{stamp}.md").write_text("\n".join(md), encoding="utf-8")
    (out_dir / f"ablation_{stamp}.json").write_text(
        json.dumps(
            {
                "summary": {
                    "n": n,
                    "paired_n": len(paired),
                    "b_identify": b_ident,
                    "paired": {
                        "a_citation": p_a_cite,
                        "b_citation": p_b_cite,
                        "a_quality": p_a_qual,
                        "b_quality": p_b_qual,
                        "a_pass": p_a_pass,
                        "b_pass": p_b_pass,
                    },
                    "end_to_end": {
                        "b_citation": e_b_cite,
                        "b_pass": e_b_pass,
                    },
                },
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # 盲评表：A/B 随机左右，评估者不知道哪列是哪个方案
    import random

    csv_path = out_dir / f"blind_eval_{stamp}.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["样本", "文本1", "评分1(1-5)", "文本2", "评分2(1-5)", "备注"])
        for r in rows:
            flip = random.random() < 0.5
            first, second = (r["b_text"], r["a_text"]) if flip else (r["a_text"], r["b_text"])
            r["_flip"] = flip
            w.writerow([r["image"], first, "", second, "", ""])

    # 记录左右对应关系，供统计时还原（评估者不应看到此文件）
    (out_dir / f"blind_key_{stamp}.json").write_text(
        json.dumps(
            {r["image"]: ("B在左" if r["_flip"] else "A在左") for r in rows},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print()
    print("-" * 66)
    print(f"  配对样本 {len(paired)}/{n}（同等前提下的主对比）")
    print(f"  {'指标':<22}{'A 规则模板':<14}{'B 大模型':<14}{'增益'}")
    print(f"  {'依据引用正确率':<20}{p_a_cite:<16.1%}{p_b_cite:<16.1%}{delta(p_a_cite, p_b_cite)}")
    print(f"  {'文本规范性分':<21}{p_a_qual:<16.3f}{p_b_qual:<16.3f}{delta(p_a_qual, p_b_qual)}")
    print(f"  {'文本通过率':<22}{p_a_pass:<16.1%}{p_b_pass:<16.1%}{delta(p_a_pass, p_b_pass)}")
    print("-" * 66)
    print(f"  B 组端到端：识别准确率 {b_ident:.1%}　依据引用 {e_b_cite:.1%}　文本通过 {e_b_pass:.1%}")
    print("-" * 66)
    print()
    print(f"结果已保存至 {out_dir}/：")
    print(f"  ablation_{stamp}.md      对比报告（可放进项目文档）")
    print(f"  ablation_{stamp}.json    明细数据")
    print(f"  blind_eval_{stamp}.csv   双人盲评打分表")
    print(f"  blind_key_{stamp}.json   ⚠️ 左右对应关系，勿给评估者看")
    return 0


def _conclusion(a_cite: float, b_cite: float, a_qual: float, b_qual: float, paired_n: int) -> str:
    if paired_n == 0:
        return (
            "配对样本为 0，无法在同等前提下比较两组文本生成能力。"
            "当前识别环节未在任何样本上判对，应先排查识别问题"
            "（模型配置、图片质量、提示词），再重跑本实验。"
        )

    cite_gain = b_cite - a_cite
    qual_gain = b_qual - a_qual

    if cite_gain > 0.1 or qual_gain > 0.1:
        return (
            f"方案 B 在依据引用正确率上相对 A 提升 {cite_gain:.1%}，"
            f"文本规范性提升 {qual_gain:.1%}，"
            "说明多模态大模型在问题描述与依据匹配上带来了实质增益，"
            "而非仅替代了模板填空。"
        )
    if cite_gain > 0 or qual_gain > 0:
        return (
            f"方案 B 相对 A 有提升（依据引用 {cite_gain:.1%}，规范性 {qual_gain:.1%}），"
            "但幅度有限。需结合双人盲评结果判断增益是否显著——"
            "若盲评也无法区分，应诚实报告：在该测试集规模下大模型增益尚不显著。"
        )
    return (
        "两方案在该测试集上未呈现显著差异。可能原因：测试集规模不足、"
        "或样本场景过于典型致规则模板已足够。建议扩充测试集、"
        "增加复杂场景（多问题并存、遮挡、夜间）后重跑。"
    )


if __name__ == "__main__":
    raise SystemExit(main())
