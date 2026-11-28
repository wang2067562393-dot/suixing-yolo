"""提示词工程。

四段式结构（对应项目文档「关键技术点 1」）：
    角色设定 → 问题类型清单（RAG 召回） → 处置依据引用要求 → 输出格式约束

设计意图：
- **清单内选择，而非自由发挥**：把知识库条目的 issue_id 和处置依据原文一起给出，
  模型只做「选哪条 + 怎么描述」，依据不再由模型记忆产生，引用正确率因此可控。
- **输出格式约束前置**：schema 贴在 system，模型比贴在 user 时更稳定遵守。
- **允许说"不确定"**：显式给出 uncertainty 字段并要求填写，避免模型为凑满字段而编造
  设施编号、路名——市政上报场景下编造事实比漏报更严重。
"""

from __future__ import annotations

from app.models import ClientMeta, GeoLocation
from app.rag import IssueKB

# --------------------------------------------------------------------------
# 输出契约（贴进 system prompt，保证可解析）
# --------------------------------------------------------------------------
OUTPUT_SCHEMA = """{
  "is_issue": true 或 false,
  "issues": [
    {
      "issue_id": "知识库编号，如 C01；无法对应时填 \\"\\"",
      "issue_name": "问题名称，优先使用知识库中的标准名称",
      "confidence": 0.0~1.0 的小数,
      "severity": "low" | "medium" | "high",
      "reason": "判定依据：哪些视觉线索支持这一结论。一句话，不超过 40 字"
    }
  ],
  "basis": [
    {"source": "管理依据/标准名", "clause": "条款或编码", "relation": "责任依据/处置依据"}
  ],
  "evidence": {
    "facility_type": "设施类型：井盖/路灯/护栏/标牌/路面/线缆/树木等",
    "facility_id": "设施编号（灯杆编号/井盖编号等）；画面中看不到或无法辨认时填 null",
    "facility_id_visible": true 或 false,
    "facility_status": "完好" | "破损" | "缺失" | "失灵" | "倾倒" | "积水" | "不明",
    "scene": "场景描述，如 城市主干道路口、人行道、车行道",
    "location_hint": "画面中可读的路名/招牌/地标；没有则填空字符串"
  },
  "report_text": "最终的规范上报文本，见下方撰写要求",
  "uncertainty": ["不确定之处，每条不超过 30 字；没有则空数组"],
  "overall_confidence": 0.0~1.0 的小数
}"""

# 关于 basis 为什么不要求 "text"（依据原文）：
# 后端 backfill_basis() 会用知识库里的权威原文覆盖它，模型写的那个
# 一定被丢弃；命中不了知识库的依据还会整条剔除。**让模型生成一份注定被扔掉的
# 依据原文是纯浪费**。同理 issue_name 在模型给出可用 issue_id 时也会被知识库
# 标准名覆盖，但它同时是 issue_id 缺失时的兜底匹配依据，所以保留。

RULES = """【绝对禁止】
1. 禁止编造设施编号。看不清就是 null，不要根据外形或环境猜测。
2. 禁止引用知识库清单之外的处置依据。清单里没有对应依据时，basis 返回空数组，
   并在 uncertainty 中说明"现行知识库未覆盖该问题"。
3. 禁止编造照片中不存在的事实（路名、时间、设施细节）。
4. 禁止把"疑似"写成"确凿"。证据不足以认定的，is_issue 置 false 并说明原因。

【判定尺度】
- 只在画面确实支持时判定问题。正常的设施外观、非损坏状态不算问题。
- 存在多个问题时全部列出，最确信的排在 issues 数组第一位。
- 需要动态或主观判断的类别（如"长期无人维护""存在安全隐患"），
  静态照片通常不足以认定，请把 confidence 压低并在 uncertainty 中说明取证局限。

【confidence 参考锚点】
  0.90~1.00：画面明确、无歧义（如清晰拍到井盖缺失且洞口可见）
  0.70~0.89：较有把握，但有轻微不确定性（如路灯不亮但无法确认是否停电）
  0.50~0.69：疑似，需要人工复核
  <0.50：证据不足，不应据以上报"""

REPORT_TEXT_REQUIREMENTS = """report_text 必须是一段可直接提交给市政/城市管理部门的中文上报文字。

【文体】
一段成文的连续叙述，读起来像一线巡查人员写给受理部门的情况说明：开头交代时间和地点，
接着说明发现了什么、对象是什么、异常表现如何，再点出处置依据，最后交代取证情况。
**不要使用「【时间】【地点】【问题对象】」这类分节标签，也不要分行罗列要素**——
所有要素都要自然地融进句子里，靠"在……附近""经现场查看""该处""现依据……之规定"
这类词语衔接，而不是靠标签点名。
同一项内容只写一次：时间、地点在开头交代过就不再重复。

【必须覆盖的要素，按此顺序自然带出】
- 时间与地点：使用提供的时间，未提供则写"上报时"；地点优先使用提供的定位地址
  （有路口时以路口为准），定位缺失而画面中有可读路名时用画面信息并注明来源
- 问题对象：设施类型 + 外观或位置特征 + 设施编号；没有编号要写明
  "未见设施编号或编号无法辨认"，不要略过不提
- 问题描述：客观陈述观察到的损坏或异常，只写画面支持的内容
- 处置依据：把 basis 中的依据写成句子，如"依据《城市道路管理条例》第二十四条之规定"；
  basis 为空时直接说明"现行知识库中未收录对应处置依据"，不要编造依据
- 取证说明：一句话交代取证方式

写作要求：
- 第三人称、客观陈述、不夸张不情绪化，不使用"脏乱差""无人管"等主观定性词
- 120~300 字，一段成文，不使用 Markdown 标题或列表符号，不出现「【」「】」
- 不添加未提供的个人信息"""


def build_system_prompt(kb: IssueKB, candidates: list | None = None) -> str:
    """组装 system prompt。"""
    catalog = kb.as_prompt_catalog(candidates)
    region_note = f"（当前适配地区：{kb.region}）" if kb.region else ""

    return f"""你是"随行上报"市政设施与道路问题智能上报系统的核心判定模块，服务于城市管理部门的设施维修与问题受理工作。

你的任务：观察用户上传的道路/公共设施现场照片，判断其中是否存在需要上报的市政设施损坏或道路问题
（如路灯失灵、井盖缺失破损、路面坑洼、路中障碍等），
从下方知识库清单中选择适用的问题类型与处置依据，并生成一段规范、客观、要素完整的上报文本。

【问题类型知识库】{region_note}
{catalog}

{RULES}

【输出格式】
只输出一个 JSON 对象，不要使用 Markdown 代码块包裹，不要输出任何解释性文字。
JSON 结构如下：
{OUTPUT_SCHEMA}

【上报文本撰写要求】
{REPORT_TEXT_REQUIREMENTS}"""


def build_user_prompt(
    location: GeoLocation,
    client: ClientMeta,
    captured_at_text: str,
    user_note: str | None = None,
    detector_hint: str | None = None,
) -> str:
    """组装 user prompt：把客户端采集到的上下文交给模型。

    这些字段客户端已经拿到，不该让模型从画面里"猜"，直接给出。
    """
    parts = [
        "【本次取证的上下文信息】",
        f"- 拍摄时间：{captured_at_text}",
        f"- 拍摄地点：{location.display()}",
    ]
    # 单独列出路口：这是最精确的定位锚点，模型写正文时应当用它而不是自造路名
    if location.has_intersection:
        dist = (
            f"（距该路口约 {location.intersection_distance:.0f} 米）"
            if location.intersection_distance
            else ""
        )
        parts.append(
            f"- 最近路口：{location.nearest_intersection}{dist}"
            "　← 地点以这一条为准，不要自行编造路名"
        )
    if location.accuracy is not None:
        parts.append(f"- 定位精度：约 {location.accuracy:.0f} 米")
    parts.append(f"- 上报方式：{_trigger_label(client.trigger)}")

    if user_note:
        parts.append(f"- 用户补充说明：{user_note}")

    if detector_hint:
        parts.append(
            f"- 本地检测器提示（仅供参考，仍需你据画面独立判定，不要盲从）：{detector_hint}"
        )

    parts.append("")
    parts.append("请分析随附照片，按上述要求输出 JSON。")
    return "\n".join(parts)


def _trigger_label(trigger: str) -> str:
    # 交互已简化为普通拍照上报，触发方式恒为 manual；字段保留以便追溯。
    return "普通拍照上报"


# --------------------------------------------------------------------------
# 消融实验用的规则模板（对照组 A，不含大模型）
# --------------------------------------------------------------------------
def build_rule_baseline_text(
    issue_name: str,
    location: GeoLocation,
    captured_at_text: str,
    facility_id: str | None,
    basis: list[dict],
) -> str:
    """规则模板生成：把字段填空即可，用于消融实验对照。

    它代表"现有随手拍小程序 + 人工填写"的自动化上限：
    类别和依据由关键词匹配给出，文字由固定模板拼接——没有对大模型的使用。
    """
    subject = f"一处设施（设施编号：{facility_id}）" if facility_id else "一处市政设施（未见设施编号）"
    if basis:
        cited = "；".join(f"{b['source']}{b['clause']}" for b in basis)
        basis_sentence = f"该问题依据{cited}之规定。"
    else:
        basis_sentence = "该问题依据城市市政设施管理相关规定。"

    return (
        f"{captured_at_text}，在{location.display()}，发现{subject}"
        f"存在{issue_name}的问题。{basis_sentence}"
        f"上述情况由上报人现场拍摄取证，现予上报，请核查处置。"
    )
