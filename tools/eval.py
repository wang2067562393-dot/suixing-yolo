"""指标测评：在自制测试集上量化系统表现。

用法：
    python -m tools.eval                    # 跑全部样本
    python -m tools.eval --limit 20         # 只跑前 20 条（快速回归）
    python -m tools.eval --out reports/     # 指定输出目录

产出：
    reports/eval_<时间戳>.json    机读结果（含每条样本明细）
    reports/eval_<时间戳>.md      可粘贴进项目文档的指标表

对应项目文档「预期技术指标」中的：
    问题类别识别准确率 ≥85% / 处置依据引用正确率 ≥90%
    上报要素完整率 ≥95% / 文本规范性通过率 ≥85% / 端到端时延 ≤5s
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows 控制台默认 GBK，下面的中文与 ⚠️ 会直接抛 UnicodeEncodeError
# 把整个评测打断。显式切 UTF-8，并让编不出的字符降级显示。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 必须在导入 app 之前设置：评测数据不该混进演示用的上报库里
os.environ.setdefault("DB_PATH", "./data/eval_reports.json")

from app.models import ClientMeta, GeoLocation  # noqa: E402
from app.pipeline import PipelineError, analyze_and_compose  # noqa: E402
from app.rag import get_kb  # noqa: E402
from tools.metrics import Metrics, Sample, auto_text_pass, correct_basis_for  # noqa: E402

TESTSET = ROOT / "data" / "testset.json"


def load_testset(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        print(f"[错误] 测试集不存在：{path}")
        print("       请先运行：python -m tools.make_dataset")
        raise SystemExit(1)

    data = json.loads(path.read_text(encoding="utf-8"))
    items = [i for i in data.get("items", []) if i.get("gt_issue_id") or i.get("gt_is_issue") is not None]

    if not items:
        print("[错误] 测试集里没有任何已标注的样本。")
        print("       请打开 data/testset.json 填写 gt_issue_id / gt_is_issue。")
        raise SystemExit(1)

    # 合成集要单独标出来。示意图是画出来的，没有实拍的光照、遮挡、角度变化，
    # 模型在它上面的分数会明显高于真实场景——不提示的话很容易被当成真实性能引用。
    return items, bool(data.get("synthetic"))


def evaluate(items: list[dict], kb) -> tuple[Metrics, list[Sample]]:
    m = Metrics(total=len(items))
    samples: list[Sample] = []

    for idx, item in enumerate(items, 1):
        image_rel = item["image"]
        image_path = ROOT / image_rel

        gt_id = (item.get("gt_issue_id") or "").strip()
        gt_is_issue = item.get("gt_is_issue")

        s = Sample(
            image=image_rel,
            gt_issue_id=gt_id,
            gt_is_issue=gt_is_issue,
        )

        if not image_path.exists():
            s.error = f"图片不存在：{image_rel}"
            m.errors += 1
            samples.append(s)
            print(f"  [{idx}/{len(items)}] 跳过（图片缺失）{image_rel}")
            continue

        try:
            # 给一个定位：真实客户端一定会带上位置，测评必须复现这个前提。
            # 否则「要素完整率」测的是"没给定位会怎样"，而不是系统的真实表现。
            report = analyze_and_compose(
                image_path,
                location=GeoLocation(
                    latitude=28.2282,
                    longitude=112.9388,
                    address="长沙市岳麓区岳麓大道（测试集模拟点位）",
                    accuracy=10.0,
                ),
                client_meta=ClientMeta(trigger="manual", device="eval-harness"),
            )
        except PipelineError as exc:
            s.error = str(exc)
            m.errors += 1
            samples.append(s)
            print(f"  [{idx}/{len(items)}] 失败：{exc}")
            continue

        llm = report.llm
        primary = llm.issues[0] if llm.issues else None

        s.pred_issue_id = primary.issue_id if primary else ""
        s.pred_issue_name = primary.issue_name if primary else ""
        s.pred_is_issue = llm.is_issue
        s.pred_confidence = llm.overall_confidence
        s.cited_basis = [f"{b.source}{b.clause}" for b in llm.basis]
        s.element_complete = report.element_check.is_complete
        s.element_score = report.element_check.score
        s.latency_ms = report.latency_ms
        s.report_text = report.report_text
        s.used_model_text = report.text_source == "model"

        # --- 类别识别准确率（只统计有 GT 类别的样本）---
        if gt_id:
            m.top1_denom += 1
            if s.pred_issue_id == gt_id:
                m.top1_correct += 1

        # --- 误报率（只统计标注为"无问题"的样本）---
        if gt_is_issue is False:
            m.false_positive_denom += 1
            if s.pred_is_issue:
                m.false_positive += 1

        # --- 依据引用正确率 ---
        if gt_id:
            gt_entry = kb.get(gt_id)
            if gt_entry:
                correct = correct_basis_for(gt_entry)
                s.correct_basis = sorted(correct)
                if s.cited_basis:  # 分母只算"确实引用了依据"的样本
                    m.citation_denom += 1
                    if correct & set(s.cited_basis):
                        m.citation_correct += 1
                else:
                    # 该引用却一条没引，计入分母但不算命中
                    m.citation_denom += 1

        # --- 要素完整率 / 文本通过率 ---
        if s.element_complete:
            m.element_complete += 1
        if auto_text_pass(s.report_text):
            m.text_pass += 1
        if s.used_model_text:
            m.model_text_used += 1

        m.latencies.append(s.latency_ms)
        samples.append(s)

        mark = "✓" if (gt_id and s.pred_issue_id == gt_id) else "·"
        print(
            f"  [{idx}/{len(items)}] {mark} {Path(image_rel).name}  "
            f"预测={s.pred_issue_name or '无'}  时延={s.latency_ms}ms"
        )

    return m, samples


def render_markdown(m: Metrics, meta: dict) -> str:
    rows = [
        ("问题类别识别准确率（Top-1）", "≥ 85%", f"{m.top1_accuracy:.1%}", m.counts()["类别识别"]),
        ("处置依据引用正确率", "≥ 90%", f"{m.citation_accuracy:.1%}", m.counts()["依据引用"]),
        ("上报要素完整率", "≥ 95%", f"{m.element_complete_rate:.1%}", m.counts()["要素完整"]),
        ("文本规范性通过率（自动代理口径）", "≥ 85%", f"{m.text_pass_rate:.1%}", m.counts()["文本通过"]),
        ("误报率（无问题判为问题）", "越低越好", f"{m.false_positive_rate:.1%}", m.counts()["误报"]),
        ("端到端时延（平均）", "≤ 5 s", f"{m.avg_latency} ms", "—"),
        ("端到端时延（P95）", "≤ 5 s", f"{m.p95_latency} ms", "—"),
    ]

    lines = [
        "# 随行上报 · 指标测评报告",
        "",
        f"- 评测时间：{meta['time']}",
        f"- 运行模式：{meta['mode']}",
        f"- 模型：{meta['model']}",
        f"- 样本总数：{m.total}（失败 {m.errors}）",
        "",
        "| 指标 | 目标 | 实测 | 命中/总数 |",
        "|---|---|---|---|",
    ]
    lines += [f"| {name} | {target} | **{actual}** | {cnt} |" for name, target, actual, cnt in rows]

    lines += [
        "",
        "> 说明：「文本规范性通过率」为自动代理口径（结构完整 + 长度合适 + 无主观定性词），",
        "> 用于开发期快速回归；正式指标以双人盲评结果为准，两者在最终报告中并列呈现。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="在测试集上测评系统指标")
    parser.add_argument("--testset", default=str(TESTSET))
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条")
    parser.add_argument("--out", default=str(ROOT / "reports"))
    args = parser.parse_args()

    from app.config import settings

    kb = get_kb()
    items, synthetic = load_testset(Path(args.testset))
    if args.limit:
        items = items[: args.limit]

    print("=" * 62)
    print("  随行上报 · 指标测评")
    print("=" * 62)
    print(f"  样本数   : {len(items)}")
    print(f"  运行模式 : {settings.mode_label}")
    if synthetic:
        print()
        print("  ⚠️  当前测试集为程序合成的示意图（data/dataset/test/）。")
        print("      构图与标注一一对应，可用于跑通评测链路、核对指标口径；")
        print("      但示意图缺少实拍的光照、遮挡与角度变化，分数会明显偏好，")
        print("      **不能作为真实场景性能对外引用**。")
    if settings.is_mock:
        print()
        print("  ⚠️  当前为离线样例模式，测评结果不代表真实模型能力。")
        print("      请在 .env 中设置 APP_MODE=live 与 DASHSCOPE_API_KEY 后重新运行。")
    print("=" * 62)
    print()

    m, samples = evaluate(items, kb)

    print()
    print("-" * 62)
    for name, target, actual, cnt in [
        ("类别识别准确率", "≥85%", f"{m.top1_accuracy:.1%}", m.counts()["类别识别"]),
        ("依据引用正确率", "≥90%", f"{m.citation_accuracy:.1%}", m.counts()["依据引用"]),
        ("要素完整率", "≥95%", f"{m.element_complete_rate:.1%}", m.counts()["要素完整"]),
        ("文本通过率", "≥85%", f"{m.text_pass_rate:.1%}", m.counts()["文本通过"]),
        ("平均时延", "≤5s", f"{m.avg_latency}ms", f"P95 {m.p95_latency}ms"),
    ]:
        print(f"  {name:<14} 目标 {target:<6} 实测 {actual:<8} ({cnt})")
    print("-" * 62)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    meta = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "mode": settings.mode_label,
        "model": settings.model,
    }

    json_path = out_dir / f"eval_{stamp}.json"
    json_path.write_text(
        json.dumps(
            {
                "meta": meta,
                "metrics": m.to_dict(),
                "samples": [vars(s) for s in samples],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    md_path = out_dir / f"eval_{stamp}.md"
    md_path.write_text(render_markdown(m, meta), encoding="utf-8")

    print()
    print(f"结果已保存：\n  {json_path}\n  {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
