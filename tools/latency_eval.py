"""混合架构时延评估：纯 VLM（改造前）vs YOLO+VLM 混合（改造后）。

对同一批**真实照片**各跑两遍：
  - 基线：强制关闭本地检测器（settings.yolo_enabled=False），等价于改造前的纯 VLM。
  - 混合：开启检测器，高置信度走快路径跳过 VLM，其余回退 VLM。
两遍共用同一流水线与后处理，时延差即混合架构的净增益。

GT 来自数据整理时保留的 YOLO 标签（pothole/crack→C03，open_manhole→C02，
good_road→负样本），用于核对快路径有没有把类别判对。

用法:
    python -m tools.latency_eval --limit 12
    python -m tools.latency_eval --dir data/real_road/images/test --limit 20

注意：基线遍与回退遍都会真实调用 VLM（消耗 API 额度），默认只取小样本。
产出：reports/latency_<时间戳>.md / .json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

os.environ.setdefault("DB_PATH", "./data/latency_reports.json")

from app.config import settings  # noqa: E402
from app.models import GeoLocation  # noqa: E402
from app.pipeline import PipelineError, analyze_and_compose  # noqa: E402

CLASS_TO_ISSUE = {"pothole": "C03", "crack": "C03", "open_manhole": "C02", "good_road": ""}
IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def gt_for_image(img: Path, test_dir: Path) -> tuple[str, str]:
    """从标签读 GT：返回 (主类别名, 期望 issue_id)。good_road 期望为空。"""
    label = test_dir.parent.parent / "labels" / test_dir.name / (img.stem + ".txt")
    if not label.exists():
        return "", ""
    tids = [int(ln.split()[0]) for ln in label.read_text(encoding="utf-8").splitlines() if ln.split()]
    if not tids:
        return "", ""
    names = ["pothole", "crack", "open_manhole", "good_road"]
    from collections import Counter
    primary = Counter(tids).most_common(1)[0][0]
    cname = names[primary] if primary < len(names) else ""
    return cname, CLASS_TO_ISSUE.get(cname, "")


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, int(round(p * (len(s) - 1)))))
    return s[k]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(ROOT / "data" / "real_road" / "images" / "test"))
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--out", default=str(ROOT / "reports"))
    args = ap.parse_args()

    test_dir = Path(args.dir)
    if not test_dir.exists():
        print(f"[错误] 测试图目录不存在：{test_dir}")
        print("       请先运行 scripts/prepare_road_data.py 整理真实数据集。")
        return 1
    images = sorted(p for p in test_dir.iterdir() if p.suffix.lower() in IMG_EXTS)
    if args.limit:
        # 分层采样：文件名形如 {类别}_{stem}，按类别轮转取，避免全落在同一类
        from collections import defaultdict
        groups: dict[str, list[Path]] = defaultdict(list)
        for p in images:
            groups[p.stem.split("_")[0]].append(p)
        picked: list[Path] = []
        keys = sorted(groups)
        i = 0
        while len(picked) < args.limit and any(groups[k] for k in keys):
            k = keys[i % len(keys)]
            if groups[k]:
                picked.append(groups[k].pop(0))
            i += 1
        images = picked
    if not images:
        print("[错误] 目录里没有图片。")
        return 1

    weights_ok = Path(settings.yolo_weights).exists()
    print("=" * 66)
    print("  随行上报 · 混合架构时延评估")
    print("=" * 66)
    print(f"  样本数     : {len(images)}（真实照片）")
    print(f"  快路径权重 : {'已就绪 ' + str(settings.yolo_weights) if weights_ok else '缺失（混合遍将退化为纯 VLM）'}")
    print(f"  运行模式   : {settings.mode_label}")
    if settings.is_mock:
        print("  ⚠️  离线样例模式，时延不代表真实 API，仅供流程验证。")
    print("=" * 66)

    rows: list[dict] = []
    saved_enabled = settings.yolo_enabled
    location = GeoLocation(address="评估样本点位")

    for idx, img in enumerate(images, 1):
        gt_name, gt_issue = gt_for_image(img, test_dir)

        # 基线：纯 VLM
        settings.yolo_enabled = False
        base_ms, base_err = 0, ""
        try:
            r0 = analyze_and_compose(img, location=location)
            base_ms = r0.latency_ms
        except PipelineError as exc:
            base_err = str(exc)

        # 混合：开启检测器
        settings.yolo_enabled = saved_enabled
        hyb_ms, route, yolo_ms, llm_ms, pred_id, hyb_err = 0, "", 0, 0, "", ""
        try:
            r1 = analyze_and_compose(img, location=location)
            hyb_ms = r1.latency_ms
            route = r1.route
            yolo_ms = r1.latency_breakdown.get("yolo_ms", 0)
            llm_ms = r1.latency_breakdown.get("llm_ms", 0)
            pred_id = r1.llm.issues[0].issue_id if r1.llm.issues else ""
        except PipelineError as exc:
            hyb_err = str(exc)

        identify_ok = (pred_id == gt_issue) if gt_issue else (pred_id == "")
        rows.append({
            "image": img.name, "gt_class": gt_name, "gt_issue": gt_issue,
            "baseline_ms": base_ms, "hybrid_ms": hyb_ms, "route": route,
            "yolo_ms": yolo_ms, "llm_ms": llm_ms, "pred_issue": pred_id,
            "identify_ok": identify_ok, "baseline_err": base_err, "hybrid_err": hyb_err,
        })
        print(f"  [{idx}/{len(images)}] {img.name}  GT={gt_name or '负'}  "
              f"路线={route or 'err'}  基线{base_ms}ms → 混合{hyb_ms}ms  "
              f"识别{'✓' if identify_ok else '✗'}")

    settings.yolo_enabled = saved_enabled

    base = [r["baseline_ms"] for r in rows if r["baseline_ms"]]
    hyb = [r["hybrid_ms"] for r in rows if r["hybrid_ms"]]
    fast = [r for r in rows if r["route"] == "yolo_fast"]
    n = len(rows)

    def stats(v: list[float]) -> dict:
        return {
            "mean": round(statistics.mean(v), 1) if v else 0,
            "median": round(statistics.median(v), 1) if v else 0,
            "p90": round(pct(v, 0.9), 1) if v else 0,
        }

    b_stat, h_stat = stats(base), stats(hyb)
    speedup = (b_stat["mean"] / h_stat["mean"]) if h_stat["mean"] else 0
    fast_rate = len(fast) / n if n else 0
    acc = sum(r["identify_ok"] for r in rows) / n if n else 0
    fast_acc = (sum(r["identify_ok"] for r in fast) / len(fast)) if fast else 0

    summary = {
        "n": n, "weights_ready": weights_ok, "mode": settings.mode_label,
        "baseline_ms": b_stat, "hybrid_ms": h_stat,
        "speedup_mean": round(speedup, 2),
        "fast_path_rate": round(fast_rate, 4),
        "identify_accuracy": round(acc, 4),
        "fast_path_accuracy": round(fast_acc, 4),
    }

    md = ["# 混合架构时延评估报告", "",
          f"- 时间：{datetime.now().isoformat(timespec='seconds')}",
          f"- 样本：{n} 张真实照片",
          f"- 快路径权重：{'就绪' if weights_ok else '缺失'}",
          f"- 运行模式：{settings.mode_label}", "",
          "## 端到端时延（毫秒）", "",
          "| 口径 | 改造前（纯 VLM） | 改造后（混合） |", "|---|---|---|",
          f"| 均值 | {b_stat['mean']} | {h_stat['mean']} |",
          f"| 中位 | {b_stat['median']} | {h_stat['median']} |",
          f"| P90 | {b_stat['p90']} | {h_stat['p90']} |", "",
          f"- 均值加速比：**{speedup:.2f}×**",
          f"- 快路径命中率：**{fast_rate:.1%}**（{len(fast)}/{n} 跳过 VLM）",
          f"- 整体识别正确率：**{acc:.1%}**",
          f"- 快路径识别正确率：**{fast_acc:.1%}**", "",
          "## 说明", "",
          "基线遍强制关闭本地检测器，与改造前纯 VLM 等价；混合遍开启检测器。",
          "两遍共用同一流水线与后处理，时延差即混合架构净增益。",
          "快路径仅覆盖 pothole/crack/open_manhole（→C03/C02），",
          "其余长尾类别回退 VLM，正确率由 VLM 保证。", ""]
    if not weights_ok:
        md += ["> ⚠️ 快路径权重缺失，混合遍退化为纯 VLM，加速比不具参考性。",
               "> 请先训练并部署 models/road_best.pt 后重跑。", ""]

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    (out_dir / f"latency_{stamp}.md").write_text("\n".join(md), encoding="utf-8")
    (out_dir / f"latency_{stamp}.json").write_text(
        json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "-" * 66)
    print(f"  均值时延：基线 {b_stat['mean']}ms → 混合 {h_stat['mean']}ms（{speedup:.2f}×）")
    print(f"  快路径命中 {fast_rate:.1%} 整体识别 {acc:.1%} 快路径识别 {fast_acc:.1%}")
    print("-" * 66)
    print(f"结果已保存至 {out_dir}/latency_{stamp}.md / .json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())