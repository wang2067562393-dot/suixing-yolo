"""模拟市政维修受理平台。

独立进程、独立端口（默认 9000），由后端通过 HTTP 提交上报。
做成独立服务而不是后端里的一个函数，是为了让架构图上的
「后端服务 → 模拟受理端」是一条真实的网络调用——答辩时能当着评委的面
把受理端进程停掉，观察后端如何降级，而不是只能口头描述。

受理规则与后端 pipeline 中的兜底逻辑保持一致，避免"单机演示"和
"双机演示"给出不同结论。

启动：
    python -m mock_platform.server
    或  uvicorn mock_platform.server:app --port 9000
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="[受理平台] %(message)s")
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "accepted_cases.json"
AUTO_RATE = float(os.getenv("ACCEPT_AUTO_RATE", "0.8"))

app = FastAPI(title="模拟市政维修受理平台", version="1.0.0")
_LOCK = threading.RLock()


# --------------------------------------------------------------------------
# 数据
# --------------------------------------------------------------------------
class Submission(BaseModel):
    """后端提交过来的上报单（只取受理端需要的字段）。"""

    report_id: str
    created_at: str = ""
    issue: str = ""
    issue_id: str = ""
    confidence: float = 0.0
    report_text: str = ""
    location: str = ""
    facility_type: str = ""
    facility_id: str | None = None
    gb_code: str = ""
    gb_category: str = ""
    responsible_dept: str = ""
    basis: list[dict] = Field(default_factory=list)
    element_complete: bool = False
    element_score: float = 0.0
    image_url: str | None = None
    mode: str = "live"
    latency_ms: int = 0


class Case(BaseModel):
    order_no: str
    report_id: str
    received_at: str
    status: str  # 已受理 / 已派单 / 已退回
    issue: str
    location: str
    facility_id: str | None = None
    gb_code: str = ""
    gb_category: str = ""
    responsible_dept: str = ""
    report_text: str = ""
    message: str = ""
    reject_reason: str | None = None
    image_url: str | None = None


def _load() -> dict[str, Case]:
    if not DB_PATH.exists():
        return {}
    try:
        raw = json.loads(DB_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    out: dict[str, Case] = {}
    for item in raw if isinstance(raw, list) else []:
        try:
            c = Case.model_validate(item)
            out[c.order_no] = c
        except Exception:  # noqa: BLE001
            continue
    return out


def _flush(cases: dict[str, Case]) -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = DB_PATH.with_suffix(".tmp")
    tmp.write_text(
        json.dumps([c.model_dump(mode="json") for c in cases.values()], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, DB_PATH)


CASES: dict[str, Case] = _load()


# --------------------------------------------------------------------------
# 受理规则
# --------------------------------------------------------------------------
def _review(sub: Submission) -> tuple[bool, str, str, str | None]:
    """返回 (是否受理, 状态, 反馈话术, 退回理由)。"""
    if not sub.issue:
        return False, "已退回", "未识别到可上报的市政设施/道路问题，本次上报不予受理。", "未识别到问题"

    if not sub.element_complete:
        return (
            False,
            "已退回",
            f"上报要素完整度 {sub.element_score:.0%}，材料不齐全，请补充取证后重新提交。",
            "要素不完整",
        )

    if sub.confidence < 0.5:
        return (
            False,
            "已退回",
            "证据置信度不足，已转为线索移交属地管理部门核实，不作为正式上报受理。",
            "证据置信度不足（<0.5）",
        )

    if random.random() < AUTO_RATE:
        return (
            True,
            "已受理",
            f"上报已受理，问题为{sub.issue}，已转属地管理部门核查处置。",
            None,
        )
    return True, "已派单", "上报已接收，正在派单至处置单位，请留意后续反馈。", None


# --------------------------------------------------------------------------
# 接口
# --------------------------------------------------------------------------
@app.post("/api/submissions", summary="接收上报（由后端调用）")
async def receive(sub: Submission) -> dict:
    # 用本地时间：工单号要跟后端降级路径生成的一致，且大屏上的日期
    # 必须是管理部门看到的当天日期，显示成 UTC 会是"昨天"
    now = datetime.now()
    order_no = f"SZ{now.strftime('%Y%m%d')}{sub.report_id[:6].upper()}"

    with _LOCK:
        if order_no in CASES:
            # 幂等：重复提交直接返回上次结果，避免演示误触产生重复工单
            existing = CASES[order_no]
            return {
                "ok": existing.status != "已退回",
                "order_no": order_no,
                "status": existing.status,
                "message": existing.message,
                "reject_reason": existing.reject_reason,
                "duplicated": True,
            }

        accepted, status, message, reason = _review(sub)
        case = Case(
            order_no=order_no,
            report_id=sub.report_id,
            received_at=now.isoformat(),
            status=status,
            issue=sub.issue,
            location=sub.location,
            facility_id=sub.facility_id,
            gb_code=sub.gb_code,
            gb_category=sub.gb_category,
            responsible_dept=sub.responsible_dept,
            report_text=sub.report_text,
            message=message,
            reject_reason=reason,
            image_url=sub.image_url,
        )
        CASES[order_no] = case
        _flush(CASES)

    logger.info("收到上报 %s → %s（%s）", sub.report_id, status, sub.issue)
    return {
        "ok": accepted,
        "order_no": order_no,
        "status": status,
        "message": message,
        "reject_reason": reason,
        "duplicated": False,
    }


@app.get("/api/submissions", summary="受理工单列表")
async def list_cases(limit: int = 100) -> dict:
    with _LOCK:
        items = sorted(CASES.values(), key=lambda c: c.received_at, reverse=True)[:limit]
    return {"ok": True, "count": len(items), "items": [c.model_dump(mode="json") for c in items]}


@app.get("/api/stats", summary="受理统计")
async def stats() -> dict:
    with _LOCK:
        all_cases = list(CASES.values())
    total = len(all_cases)
    if total == 0:
        return {"ok": True, "total": 0}
    accepted = sum(1 for c in all_cases if c.status == "已受理")
    rejected = sum(1 for c in all_cases if c.status == "已退回")
    return {
        "ok": True,
        "total": total,
        "accepted": accepted,
        "processing": total - accepted - rejected,
        "rejected": rejected,
        "accept_rate": round(accepted / total, 4),
        "by_issue": _count_by(all_cases, "issue"),
    }


def _count_by(cases: list[Case], field: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in cases:
        key = getattr(c, field) or "未识别"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True))


@app.post("/api/admin/clear", summary="清空受理数据")
async def clear() -> dict:
    with _LOCK:
        CASES.clear()
        _flush(CASES)
    return {"ok": True, "message": "受理数据已清空"}


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "service": "模拟市政维修受理平台", "cases": len(CASES)}


# --------------------------------------------------------------------------
# 受理端可视化大屏（演示时投在第二块屏幕上）
# --------------------------------------------------------------------------
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>模拟市政维修受理平台</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         background: #0f172a; color: #e2e8f0; padding: 24px; }
  h1 { font-size: 20px; font-weight: 600; margin-bottom: 4px; }
  .sub { color: #64748b; font-size: 13px; margin-bottom: 20px; }
  .stats { display: flex; gap: 12px; margin-bottom: 24px; flex-wrap: wrap; }
  .stat { background: #1e293b; border-radius: 10px; padding: 14px 20px; min-width: 110px; }
  .stat .num { font-size: 26px; font-weight: 700; }
  .stat .lbl { font-size: 12px; color: #94a3b8; margin-top: 2px; }
  .case { background: #1e293b; border-radius: 10px; padding: 16px; margin-bottom: 10px;
          border-left: 4px solid #475569; }
  .case.accepted { border-left-color: #22c55e; }
  .case.processing { border-left-color: #f59e0b; }
  .case.rejected { border-left-color: #ef4444; }
  .case .top { display: flex; justify-content: space-between; align-items: baseline;
               gap: 12px; margin-bottom: 8px; flex-wrap: wrap; }
  .case .no { font-family: ui-monospace, monospace; font-size: 13px; color: #94a3b8; }
  .case .issue { font-weight: 600; font-size: 15px; }
  .badge { font-size: 12px; padding: 3px 10px; border-radius: 999px; white-space: nowrap; }
  .badge.accepted { background: #14532d; color: #86efac; }
  .badge.processing { background: #451a03; color: #fcd34d; }
  .badge.rejected { background: #450a0a; color: #fca5a5; }
  .case .text { font-size: 13px; line-height: 1.65; color: #cbd5e1;
                margin-top: 8px; white-space: pre-wrap; }
  .case .meta { font-size: 12px; color: #64748b; margin-top: 8px; }
  .empty { color: #475569; text-align: center; padding: 60px 0; }
</style>
</head>
<body>
  <h1>模拟市政维修受理平台</h1>
  <div class="sub">随行上报 · 受理端（演示用）<span id="ts"></span></div>
  <div class="stats" id="stats"></div>
  <div id="list"><div class="empty">暂无受理工单</div></div>

<script>
const CLS = { "已受理": "accepted", "已派单": "processing", "已退回": "rejected" };

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function refresh() {
  try {
    const [sRes, lRes] = await Promise.all([
      fetch("/api/stats").then(r => r.json()),
      fetch("/api/submissions?limit=50").then(r => r.json())
    ]);

    document.getElementById("ts").textContent = "　更新于 " + new Date().toLocaleTimeString("zh-CN");

    document.getElementById("stats").innerHTML = [
      ["总受理", sRes.total || 0, "#e2e8f0"],
      ["已受理", sRes.accepted || 0, "#22c55e"],
      ["已派单", sRes.processing || 0, "#f59e0b"],
      ["已退回", sRes.rejected || 0, "#ef4444"],
    ].map(([lbl, num, color]) =>
      `<div class="stat"><div class="num" style="color:${color}">${num}</div>
       <div class="lbl">${lbl}</div></div>`).join("");

    const items = lRes.items || [];
    const list = document.getElementById("list");
    if (!items.length) {
      list.innerHTML = '<div class="empty">暂无受理工单</div>';
      return;
    }
    list.innerHTML = items.map(c => `
      <div class="case ${CLS[c.status] || ""}">
        <div class="top">
          <div>
            <span class="issue">${esc(c.issue || "未识别")}</span>
            <span class="no">　${esc(c.order_no)}</span>
          </div>
          <span class="badge ${CLS[c.status] || ""}">${esc(c.status)}</span>
        </div>
        <div class="text">${esc(c.report_text)}</div>
        <div class="meta">
          地点：${esc(c.location || "未上报")}
          设施编号：${esc(c.facility_id || "未见编号")}
          ${c.gb_code ? "　GB编码：" + esc(c.gb_code) : ""}
          ${c.responsible_dept ? "　责任部门：" + esc(c.responsible_dept) : ""}
          收件：${new Date(c.received_at).toLocaleString("zh-CN")}
          ${c.reject_reason ? "　退回原因：" + esc(c.reject_reason) : ""}
        </div>
      </div>`).join("");
  } catch (e) {
    console.error(e);
  }
}

refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse, summary="受理端可视化大屏")
async def dashboard() -> str:
    return DASHBOARD_HTML


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=9000)
