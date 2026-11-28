"""单图试验：拿一张照片跑完整链路，把结果打出来看。

用途是**开发时的快速回路**——不想起服务、不想开小程序、不想凑一个
带标注的测试集，只想看看"这张照片系统会怎么判"。

    python -m tools.try_image 照片.jpg
    python -m tools.try_image 照片.jpg --lat 28.225848 --lng 112.886739
    python -m tools.try_image 照片.jpg --coord wgs84      # 浏览器/手机 GPS 拍的

和 tools/eval.py 的分工：
  - 本工具：单张、不比对标注、给人看。用来调试和肉眼验证。
  - eval.py：批量、比对标注、算指标。用来出报告里的数字。

注意本工具**直接调用链路，不经过 HTTP 服务**，所以：
  - 不需要先起 run.py
  - 但会真实调用大模型 API（按 .env 的 APP_MODE 决定）
  - 产生的上报单会写进 data/reports.json——**这是演示数据**，
    跑完记得用 POST /api/admin/clear 清掉，或在演示前清。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许 `python tools/try_image.py` 这种直接跑法
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Windows 控制台默认 GBK，中文输出会变乱码。显式切 UTF-8，
# 并让编不出的字符降级显示——宁可有个别问号，也不要整个工具崩在打印上。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from app.config import settings  # noqa: E402
from app.models import ClientMeta, GeoLocation  # noqa: E402
from app.pipeline import PipelineError, analyze_and_compose  # noqa: E402

SEP = "─" * 72


def _why_rejected(report, kb) -> list[str]:
    """复现验收条件，指出模型原文卡在哪一条上。

    退回模板时只说"用了模板"没用——得知道是长度不够、没提问题、还是没写依据，
    否则没法判断是模型的问题还是验收条件太严。
    """
    from app.compose import MIN_REPORT_TEXT_LEN

    text = (report.llm.report_text or "").strip()
    if not text:
        return ["模型没有返回 report_text 字段"]

    reasons: list[str] = []
    if len(text) < MIN_REPORT_TEXT_LEN:
        reasons.append(f"长度不足：{len(text)} < {MIN_REPORT_TEXT_LEN}")

    if report.llm.issues:
        b = report.llm.issues[0]
        entry = kb.get(b.issue_id) if b.issue_id else None
        terms = entry.search_terms if entry is not None else [b.issue_name]
        terms = [t for t in terms if t]
        if terms and not any(t in text for t in terms):
            reasons.append(f"正文没提到问题，可用词：{'、'.join(terms[:6])}")

    if report.llm.basis:
        clauses = [x.clause for x in report.llm.basis if x.clause]
        if clauses and not any(a in text for a in clauses):
            reasons.append(f"正文没出现依据条款/编码：{'、'.join(clauses)}")

    return reasons or ["未知原因（验收条件已通过，可能是别处覆盖）"]


def _fmt_issues(report) -> list[str]:
    lines = []
    for b in report.llm.issues:
        conf = f"{b.confidence:.2f}"
        lines.append(f"  [{b.issue_id or '??'}] {b.issue_name}  置信度 {conf}  ({b.severity})")
        if b.reason:
            lines.append(f"       理由：{b.reason}")
    return lines or ["  （未识别出可上报问题）"]


def _fmt_basis(report) -> list[str]:
    lines = []
    for b in report.llm.basis:
        lines.append(f"  {b.source}{b.clause}")
        if b.text:
            lines.append(f"      原文：{b.text}")
    return lines or ["  （无）"]


def main() -> int:
    ap = argparse.ArgumentParser(
        description="拿一张照片跑完整链路，打印识别结果与上报文本",
    )
    ap.add_argument("image", help="照片路径")
    ap.add_argument("--lat", type=float, default=None, help="纬度（不传则不带定位）")
    ap.add_argument("--lng", type=float, default=None, help="经度")
    ap.add_argument(
        "--coord",
        default="gcj02",
        choices=("gcj02", "wgs84"),
        help="坐标系：gcj02=微信小程序/高德；wgs84=浏览器或手机 GPS 原始坐标",
    )
    ap.add_argument("--note", default=None, help="用户补充说明（会进提示词）")
    args = ap.parse_args()

    path = Path(args.image)
    if not path.is_file():
        print(f"找不到文件：{path}", file=sys.stderr)
        return 2

    # ---- 配置自检：先说清楚这次跑在什么模式下 ----
    # 否则 mock 模式会给出一份模板样例，看着像"识别成功了"，其实是假的
    print(SEP)
    print(f"模式      : {'mock（内置样例，不调真实 API）' if settings.is_mock else f'live（{settings.model}）'}")
    print(f"逆地理编码: {'已启用' if settings.geocode_enabled else '未启用（无 AMAP_KEY 或已禁用）'}")
    if settings.is_mock:
        print()
        print("⚠️  当前是 mock 模式，下面的结果是内置样例，**不能用来评估效果**。")
        print("   要真实调用模型：在 .env 里设 APP_MODE=live 并填 DASHSCOPE_API_KEY。")
    print(SEP)

    location = GeoLocation()
    if args.lat is not None and args.lng is not None:
        location = GeoLocation(
            latitude=args.lat, longitude=args.lng, coord_system=args.coord
        )

    try:
        report = analyze_and_compose(
            image_path=path,
            location=location,
            client_meta=ClientMeta(trigger="manual"),
            user_note=args.note,
        )
    except PipelineError as exc:
        # 最常见的两种：key 失效/欠费、网络不通。
        # live 模式下这类失败是**故意不降级**的（见 README），所以这里要讲清楚，
        # 而不是打一行堆栈让人以为是代码坏了。
        print(f"\n链路失败：{exc}\n", file=sys.stderr)
        print("live 模式下模型调用失败不降级，会直接中断——这是刻意的。", file=sys.stderr)
        print("排查：账户余额/配额、网络、.env 里的 key 是否有效。", file=sys.stderr)
        return 1

    print()
    print(f"上报单号  : {report.report_id}")
    print(f"是否识别到问题: {report.llm.is_issue}")
    print(f"整体置信度: {report.llm.overall_confidence:.2f}")
    print()

    print("【识别到的问题】")
    print("\n".join(_fmt_issues(report)))
    print()

    print("【画面要素】")
    ev = report.llm.evidence
    print(f"  设施类型：{ev.facility_type or '-'}")
    print(f"  设施编号：{ev.facility_id or '未识别到'}")
    print(f"  设施状态：{ev.facility_status or '-'}")
    print(f"  场景    ：{ev.scene or '-'}")
    print()

    print("【处置依据】（原文由知识库回填，非模型生成）")
    print("\n".join(_fmt_basis(report)))
    print()

    print("【上报地点】")
    loc = report.location
    print(f"  展示文本：{loc.display()}")
    print(f"  数据来源：{loc.geocode_source}（address_source={loc.address_source}）")
    if loc.nearest_intersection:
        # 只在 50m 以上才报距离：贴着路口时高德会给 0.06 这种亚米级值，
        # 印出来是"约 0 米"，比不印更让人困惑。和 GeoLocation.display() 的口径一致。
        d = loc.intersection_distance
        dist = f"约 {d:.0f} 米" if d and d >= 50 else "就在附近"
        print(f"  最近路口：{loc.nearest_intersection}  {dist}")
    print()

    print("【最终上报文本】")
    print(f"  来源：{'大模型生成' if report.text_source == 'model' else '后端模板拼接'}")
    print(f"  {report.report_text}")

    if report.text_source != "model":
        # 退回模板不是错误，但这个字段是消融实验区分"大模型写的"和"后端拼的"的依据，
        # 所以必须让人看见它发生了、以及为什么——否则界面上一片正常，没人会发现。
        print()
        print("  ⚠️ 模型原文未通过验收，已改用模板拼接。原因：")
        from app.rag import get_kb

        for r in _why_rejected(report, get_kb()):
            print(f"     - {r}")
        if report.llm.report_text:
            print("     模型原文（供对比）：")
            print(f"       {report.llm.report_text}")
    print()

    checks = report.element_check
    print(f"【要素完整度】{checks.present}/5  " + "  ".join(
        f"{k}={'✓' if v else '✗'}" for k, v in checks.model_dump().items()
    ))

    if report.llm.uncertainty:
        print()
        print("【不确定之处】")
        for u in report.llm.uncertainty:
            print(f"  - {u}")

    print()
    print("【时延拆解】")
    for key, ms in report.latency_breakdown.items():
        print(f"  {key:16s} {ms:6d} ms")
    total = report.latency_ms
    flag = "✓ 达标" if total <= 5000 else f"✗ 超出 {total - 5000}ms"
    print(f"  {'合计':16s} {total:6d} ms   （目标 ≤5000ms  {flag}）")

    if total > 5000:
        # 时延几乎完全由输出长度决定。给出可操作的提示，而不是只报一个红叉。
        print()
        print("  提示：时延≈输出长度×13ms/token，输入基本免费。")
        print("  问题数多、描述长时必然超。要压时延就从输出契约下手")
        print("  （见 app/prompt.py 的 OUTPUT_SCHEMA）。")

    print(SEP)
    print(f"上报单已落盘，前端可查询 /api/report/{report.report_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
