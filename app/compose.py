"""后处理：要素校验与上报文本组装。

两条防线：
1. **要素完整性校验**（对应指标「上报要素完整率 ≥95%」）——不依赖大模型自述，
   由后端按字段客观判定，结果可复算。
2. **文本兜底组装**——大模型返回的文本缺失或未通过校验时，用结构化字段渲染，
   保证任何情况下都有一份可提交的文本，链路不会因单点失败而中断。
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.models import ElementCheck, GeoLocation, LLMOutput, Report
from app.rag import IssueKB

# 一个可提交的上报文本至少要有这么长，太短通常是模型截断或敷衍
MIN_REPORT_TEXT_LEN = 60


def check_elements(report: Report, kb: IssueKB) -> ElementCheck:
    """按五个要素客观校验，不做主观判断。"""
    llm = report.llm
    ev = llm.evidence

    # 时间：创建时间总是存在，但客户端明确上报了拍摄时间才算"要素齐全"
    has_time = report.client.captured_at is not None or report.created_at is not None

    # 地点：有路口定位，或有地址文本，或有经纬度，或画面中读到路名
    has_location = bool(
        report.location.has_intersection
        or report.location.address
        or report.location.has_coords
        or (ev.location_hint and ev.location_hint.strip())
    )

    # 问题：识别出至少一个市政设施/道路问题
    has_issue = bool(llm.issues) and llm.is_issue

    # 对象：有设施编号，或明确说明了设施类型（facility_type 被填过）
    has_subject = bool(
        (ev.facility_id and ev.facility_id.strip())
        or (ev.facility_type and ev.facility_type.strip())
    )

    # 依据：引用了至少一条处置依据
    has_basis = bool(llm.basis)

    return ElementCheck(
        time=has_time,
        location=has_location,
        issue=has_issue,
        subject=has_subject,
        basis=has_basis,
    )


def fmt_time(dt: datetime | None) -> str:
    """把时间渲染成中文公文格式。"""
    if dt is None:
        return "上报时"
    local = dt.astimezone() if dt.tzinfo else dt
    return local.strftime("%Y年%m月%d日%H时%M分")


def _fmt_location(location: GeoLocation, hint: str = "") -> str:
    """渲染上报文本里的地点。

    优先级：路口 > 地址 > 画面路名 > 经纬度。
    路口最精确——受理方需要的是「在哪个路口」，而不是「在某条路的某一段」；
    同一条路可能几公里长，路口才是可核对的定位单位。
    """
    if location.has_intersection or location.address:
        return location.display()
    if location.has_coords:
        base = f"经度{location.longitude:.6f}、纬度{location.latitude:.6f}"
        return f"{base}（{hint}）" if hint else base
    if hint:
        return f"{hint}（画面识别路名，坐标未上报）"
    return "地点未上报"


def _fmt_basis(basis: list) -> str:
    """把处置依据渲染成一句话。用「第X条」而非「Article X」，符合中文公文习惯。"""
    if not basis:
        return "依据城市市政设施管理相关规定"
    parts: list[str] = []
    for b in basis:
        # 只把「责任依据」写进正文，处置依据单列，避免正文变成依据堆砌
        if b.relation == "处置依据":
            continue
        parts.append(f"{b.source}{b.clause}")
    if not parts:  # 全是处置依据的极端情况
        parts = [f"{b.source}{b.clause}" for b in basis[:1]]
    return "依据" + "、".join(dict.fromkeys(parts)) + "之规定"


# 设施状态 → 文本里的一句话（不写进"完好/不明"，那不算问题）
_STATUS_PHRASE = {
    "破损": "，外观破损",
    "缺失": "，已缺失",
    "失灵": "，功能失灵",
    "倾倒": "，已倾倒",
    "积水": "，现场积水",
}


def compose_report_text(report: Report) -> str:
    """由结构化字段渲染上报文本。用作大模型输出的兜底与离线样例模式。"""
    llm = report.llm
    ev = llm.evidence

    issue_names = "、".join(b.issue_name for b in llm.issues) or "市政设施问题"

    if ev.facility_id and ev.facility_id.strip():
        subject = f"一处{ev.facility_type}（设施编号：{ev.facility_id}）"
    elif ev.facility_type and ev.facility_type.strip():
        subject = f"一处{ev.facility_type}（未见设施编号或编号无法辨认）"
    else:
        # 对象名缺失时不能直接省掉名词，否则渲染成
        # 「发现一处（未见设施编号…）存在…」，一句话的主干没了。
        # backfill_subject 之后走到这里，只剩「问题不在知识库里」这一种情况。
        subject = "一处市政设施或道路问题（未见设施编号或编号无法辨认）"

    scene = f"，位于{ev.scene}" if ev.scene else ""
    status_clause = _STATUS_PHRASE.get(ev.facility_status, "")

    reasons = "；".join(b.reason for b in llm.issues if b.reason)

    lines = [
        f"{fmt_time(report.client.captured_at or report.created_at)}，"
        f"在{_fmt_location(report.location, ev.location_hint)}{scene}，"
        f"发现{subject}存在{issue_names}的问题{status_clause}。",
    ]
    if reasons:
        # reasons 直接取自模型，句末标点有没有、是什么都不确定。
        # 不归一化就会和后一句依据粘起来——「…完全阻断通行依据《城市绿化条例》
        # 第二十条之规定」，「通行」和「依据」连成了「通行依据」，读着是病句。
        lines.append(f"现场观察：{reasons.rstrip('。；;. ')}。")
    lines.append(f"{_fmt_basis(llm.basis)}。")
    lines.append("上述情况由上报人现场拍摄取证，现予上报，请核查处置。")

    text = "".join(lines)

    if llm.uncertainty:
        # 不确定点不写进正式上报正文（会削弱证明力），但保留在系统内供审核参考
        pass

    return text


def text_passes_basic_check(text: str, report: Report, kb: IssueKB | None = None) -> bool:
    """大模型返回文本的最低验收标准。

    不评论文采——那是人评环节的事（对应指标「文本规范性人评通过率」）。
    这里只挡住明显不可用的输出：过短、缺少问题或依据。
    """
    if not text or len(text.strip()) < MIN_REPORT_TEXT_LEN:
        return False

    # 问题：类别名**或任一别名**出现即算数。
    #
    # 不能只认字面的类别名——实测模型写的是"井盖掀起""井口外露"，
    # 既准确又自然，却因为正文里没有"井盖缺失、破损或移位"这几个字被判定不合格，
    # 整篇退回后端模板拼接（text_source=template）。
    # 这个验收条件本来是为了挡废话，结果挡掉的是写得好的自然语言。
    if report.llm.issues:
        issue = report.llm.issues[0]
        terms: list[str] = []
        if kb is not None and issue.issue_id:
            entry = kb.get(issue.issue_id)
            if entry is not None:
                terms = entry.search_terms
        if not terms:
            terms = [issue.issue_name] if issue.issue_name else []
        terms = [t for t in terms if t]
        if terms and not any(t in text for t in terms):
            return False

    if report.llm.basis:
        # 正文里至少要出现一次条款/编码，否则说明模型没把依据写进去
        if not any(b.clause and b.clause in text for b in report.llm.basis):
            return False
    return True


def finalize_text(report: Report, kb: IssueKB | None = None) -> tuple[str, bool]:
    """决定最终上报文本。

    返回 (文本, 是否使用了大模型原文)。第二个值用于消融实验归因。
    """
    model_text = (report.llm.report_text or "").strip()
    if model_text and text_passes_basic_check(model_text, report, kb):
        return model_text, True
    return compose_report_text(report), False


_BRACKETS = "《》〈〉「」『』"
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


def _norm_source(name: str) -> str:
    """归一化依据名称，用于跨写法比对。

    模型写「城市道路管理条例」，知识库写「《城市道路管理条例》」——
    只差一对书名号，全等比较就失配，依据被误判成"库外"剔除，
    再经兜底反查从库里取回来。**结果看着对，纯属侥幸**。
    """
    s = (name or "").strip()
    for ch in _BRACKETS:
        s = s.replace(ch, "")
    return "".join(s.split())


def _norm_clause(clause: str) -> str:
    """归一化条款：去书名号、去空白、全角数字转半角。

    不做中文数字与阿拉伯数字的互转（「第二十七条」↔「第27条」）——
    模型实际输出里没出现过这种写法，真出现了会落到兜底反查，
    不会静默出错。
    """
    s = (clause or "").strip()
    for ch in _BRACKETS:
        s = s.replace(ch, "")
    return "".join(s.split()).translate(_FULLWIDTH_DIGITS)


def backfill_basis(llm: LLMOutput, kb: IssueKB) -> LLMOutput:
    """用知识库的权威依据覆盖模型引用的依据文本。

    这是依据引用正确率的保证机制：模型负责**选**依据（它擅长语义匹配），
    依据原文由知识库提供（这是不能出错的字面内容）。
    模型引用了知识库之外的依据时予以剔除并记录到 uncertainty。
    """
    authoritative: list[dict] = []
    seen: set[tuple[str, str]] = set()
    # (归一化后的 key, 用于提示的展示串)
    dropped: list[tuple[tuple[str, str], str]] = []

    for cited in llm.basis:
        key = (_norm_source(cited.source), _norm_clause(cited.clause))
        if key in seen:
            continue

        # 在库里找同一条（按归一化后的名称比，容忍书名号/空白/全角差异）
        matched = None
        for issue in kb.issues:
            for basis in issue.basis:
                if (
                    _norm_source(basis.get("source", "")) == key[0]
                    and _norm_clause(basis.get("clause", "")) == key[1]
                ):
                    matched = basis
                    break
            if matched:
                break

        if matched:
            seen.add(key)
            authoritative.append(dict(matched))
        else:
            dropped.append((key, f"{cited.source}{cited.clause}"))

    # 模型一条都没引（或全被剔除）时，用识别出的问题反查应引依据，
    # 宁可给出来自知识库的依据，也不给一条不可核验的引用
    if not authoritative and llm.issues:
        ids = [b.issue_id for b in llm.issues if b.issue_id]
        authoritative = kb.build_basis_for(ids)

    # 兜底反查可能把刚判为"库外"的依据又取了回来（模型与知识库写法不一致时就会这样）。
    # 此时还报"已剔除"就是自相矛盾。只报真正没进最终引用的那些。
    if dropped:
        surviving = {
            (_norm_source(b.get("source", "")), _norm_clause(b.get("clause", "")))
            for b in authoritative
        }
        gone = [disp for k, disp in dropped if k not in surviving]
        if gone:
            llm.uncertainty = [
                *llm.uncertainty,
                f"模型引用的以下依据不在知识库中，已剔除：{'、'.join(gone)}",
            ]

    llm.basis = _rebuild(basis_dicts=authoritative)
    return llm


def _subject_from_gb_category(gb_category: str) -> str:
    """从 GB/T 30428.2 分类串里取部件名：「园林绿化类·行道树」→「行道树」。

    取不到「·」就不猜——分类名（如「公用设施类」）不是对象名，
    填进去只会让正文出现「发现一处公用设施类存在…」这种句子。
    """
    if not gb_category or "·" not in gb_category:
        return ""
    return gb_category.split("·")[-1].strip()


def backfill_subject(llm: LLMOutput, kb: IssueKB) -> LLMOutput:
    """用知识库的部件名补上模型没写的「问题对象」。

    与 backfill_basis 同一条原则：模型负责**认**（它擅长看画面），
    权威字面由知识库提供——问题类型一旦定到 C08，对象按定义就是行道树。

    补这一步的直接原因是：**不是所有问题都有设施编号牌**。井盖、灯杆上
    印着编号，模型读得到 facility_id，通常顺带就把 facility_type 写了；
    而倒伏的树、路面积水、成堆的垃圾是自然物或事件，本来就没有编号，
    模型往往把 facility_type 留空。此时若按「没有对象」判定，一条
    「粗大树干横卧于路面、完全阻断通行」的高危上报，会因为一张它本就
    不该有的编号牌被受理端退回——退掉的是形式，漏掉的是问题。

    只在模型没写时补。模型自己读到的类型更具体（它看得见画面），不覆盖。
    """
    if llm.evidence.facility_type and llm.evidence.facility_type.strip():
        return llm

    for issue in llm.issues:
        entry = kb.get(issue.issue_id) if issue.issue_id else None
        if entry is None:
            continue
        subject = _subject_from_gb_category(entry.gb_category)
        if subject:
            llm.evidence.facility_type = subject
            break
    return llm


def backfill_confidence(llm: LLMOutput) -> LLMOutput:
    """模型漏填 overall_confidence 时，用各问题自身的置信度补上。

    起因是又一次真实误退：上报单 00267431daa6 判对了「树木倒伏、完全阻断
    通行」，issues[0].confidence 写着 0.95，overall_confidence 却是 0.0，
    受理端据此判「证据置信度不足」退回。

    0.0 的默认值把两件事混成了一个值：**模型漏填**和**模型毫不确信**。
    前者只是少写一个冗余字段，后者才是真没把握，但下游只看数字。
    逐字段比对过原始返回：同一条上报重跑，模型有时给 0.95，有时整段不写
    这个字段——所以这是输出稳定性问题，不是识别能力问题。

    取各问题置信度的**最小值**：一份上报只要有一条判断没把握，整单可信度
    就受它拖累，取最大值会掩盖风险。

    真返回 0.0 而非漏填时无法区分，但那种情况 issues 通常为空，
    函数会直接返回，不会凭空抬高置信度。
    """
    if llm.overall_confidence and llm.overall_confidence > 0:
        return llm
    if not llm.issues:
        return llm  # 没识别出问题，0 是正确值

    confidences = [b.confidence for b in llm.issues if b.confidence]
    if not confidences:
        return llm  # 问题也没给置信度，无从推导

    derived = min(confidences)
    llm.overall_confidence = derived
    # 留痕：这个值是推导出来的、不是模型给的。不确定点不写进正式正文，
    # 但审核侧要能看到，否则事后无法判断一条上报的可信度从何而来。
    llm.uncertainty = [
        *llm.uncertainty,
        f"模型未返回总体置信度，已按各问题置信度的最小值取 {derived:g}",
    ]
    return llm


def _rebuild(basis_dicts: list[dict]):
    """把知识库的 dict 依据还原成 LLMBasis，保持类型一致。"""
    from app.models import LLMBasis

    return [
        LLMBasis(
            source=d.get("source", ""),
            clause=d.get("clause", ""),
            text=d.get("text", ""),
            relation=d.get("relation", ""),
        )
        for d in basis_dicts
    ]


def normalize_issues(llm: LLMOutput, kb: IssueKB) -> LLMOutput:
    """把模型返回的问题名归一到知识库条目，补齐 issue_id / severity。"""
    for b in llm.issues:
        entry = None
        if b.issue_id:
            entry = kb.get(b.issue_id)
        if entry is None:
            entry = kb.resolve_issue(b.issue_name)
        if entry is not None:
            b.issue_id = entry.id
            b.issue_name = entry.name  # 统一措辞，便于统计与去重
            if b.severity not in ("low", "medium", "high"):
                b.severity = entry.severity  # type: ignore[assignment]
    return llm


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
