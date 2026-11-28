"""生成「项目文档 · 图表版」（保留附件3官方章节结构）。

与 `fill_contest_docs.py` 的区别：
- 语言更精炼、更书面；
- 能用表格替代的大段文字全部改成表格；
- 系统架构图、数据流图用 matplotlib 画成 PNG 嵌入。

输出到 `竞赛材料/项目文档_随行上报_图表版.docx`，不覆盖原文件。

用法：
    python -m tools.make_project_doc_v2
"""

from __future__ import annotations


import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
TPL_DIR = Path(r"C:\Users\20675\Desktop\附件1—4\附件1—4")
TPL_DOC = TPL_DIR / "附件3：第七届湖南省研究生人工智能创新大赛项目文档模板（自由选题类）.docx"
OUT_DIR = ROOT / "竞赛材料"
ASSET_DIR = OUT_DIR / "assets"
OUT_FILE = OUT_DIR / "项目文档_随行上报_图表版.docx"

PROJECT_NAME = "随行上报"
VERSION = "V1.0"
DATE = "2026.09.20"
CATEGORY = "自由选题类"

SONG, HEI, KAI = "宋体", "黑体", "楷体"
GRAY = RGBColor(0x66, 0x66, 0x66)

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False


# ==========================================================================
# matplotlib 图
# ==========================================================================
def draw_architecture(path: Path) -> None:
    fig, ax = plt.subplots(figsize=(10.0, 6.4))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 10)
    ax.axis("off")

    BOX = dict(boxstyle="round,pad=0.4,rounding_size=0.25",
               facecolor="#EFF4FB", edgecolor="#2F5597", linewidth=1.6)
    BOX_B = dict(boxstyle="round,pad=0.4,rounding_size=0.25",
                 facecolor="#FDF3E7", edgecolor="#C55A11", linewidth=1.6)

    def box(cx, cy, w, h, title, sub, color):
        ax.add_patch(FancyBboxPatch((cx - w / 2, cy - h / 2), w, h, **color))
        ax.text(cx, cy + h * 0.18, title, ha="center", va="center",
                fontsize=13, fontweight="bold", color="#222222")
        ax.text(cx, cy - h * 0.22, sub, ha="center", va="center",
                fontsize=9.5, color="#444444", linespacing=1.5)

    def arrow(x1, y1, x2, y2, label=None):
        ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2),
                                     arrowstyle="-|>", mutation_scale=18,
                                     linewidth=1.5, color="#555555"))
        if label:
            ax.text(x1 + 0.22, (y1 + y2) / 2, label,
                    fontsize=8.5, color="#999999", ha="left", va="center")

    # 顶层：上报端
    box(5, 8.65, 7.6, 1.35, "上报端 · 微信小程序",
        "拍照 / 相册 · 自动定位(gcj02) · 结果展示 · 我的上报", BOX)
    # 中层：后端服务
    box(5, 5.75, 7.6, 1.9, "后端服务 · FastAPI",
        "链路编排 · 知识库检索 · 提示词组装\n要素校验 · 依据回填 · 逆地理编码 · 提交受理", BOX)
    # 底层：三个外部依赖
    box(2.2, 1.55, 2.5, 1.4, "多模态大模型", "qwen3-vl-flash", BOX_B)
    box(5.0, 1.55, 2.5, 1.4, "高德 Web 服务", "逆地理编码 regeo", BOX_B)
    box(7.8, 1.55, 2.5, 1.4, "模拟受理平台", "受理判定 · 工单回执", BOX_B)

    arrow(5, 7.95, 5, 6.72, "HTTP / JSON")
    arrow(2.2, 4.78, 2.2, 2.27)
    arrow(5.0, 4.78, 5.0, 2.27)
    arrow(7.8, 4.78, 7.8, 2.27)

    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def draw_pipeline(path: Path) -> None:
    steps = [
        ("1", "拍照 + 自动定位", "微信小程序，gcj02 坐标系"),
        ("2", "逆地理编码", "高德 Web 服务 → 地址 + 最近路口"),
        ("3", "知识库检索", "别名倒排 + 二元组 → 候选问题 + 依据原文"),
        ("4", "提示词组装", "四段式：角色 → 清单 → 依据要求 → 输出约束"),
        ("5", "多模态识别", "qwen3-vl-flash → 结构化 JSON"),
        ("6", "要素校验 + 依据回填", "知识库原文覆盖，库外依据剔除"),
        ("7", "提交受理 → 工单回执", "模拟受理平台，独立进程"),
    ]
    fig, ax = plt.subplots(figsize=(7.2, 9.2))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 11)
    ax.axis("off")

    PAD = 0.2                     # boxstyle 的 pad 会向外扩张，必须计入间距
    H = 0.75                      # 方框本体高度
    HALF = H / 2 + PAD            # 含 pad 后的实际半高
    BOX = dict(boxstyle=f"round,pad={PAD},rounding_size=0.25",
               facecolor="#EFF4FB", edgecolor="#2F5597", linewidth=1.6)
    top = 10.2
    gap = 1.5

    for i, (num, title, sub) in enumerate(steps):
        cy = top - i * gap
        ax.add_patch(FancyBboxPatch((1.6, cy - H / 2), 6.8, H, **BOX))
        ax.text(2.0, cy, num, ha="center", va="center",
                fontsize=13, fontweight="bold", color="#2F5597")
        ax.text(3.15, cy + 0.16, title, ha="left", va="center",
                fontsize=12.5, fontweight="bold", color="#222222")
        ax.text(3.15, cy - 0.22, sub, ha="left", va="center",
                fontsize=9, color="#666666")
        if i < len(steps) - 1:
            ax.add_patch(FancyArrowPatch((5, cy - HALF), (5, cy - gap + HALF),
                                         arrowstyle="-|>", mutation_scale=18,
                                         linewidth=1.4, color="#888888"))

    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)


# ==========================================================================
# docx 工具
# ==========================================================================
BORDERED_PR = """<w:tblPr %s>
  <w:tblW w:w="0" w:type="auto"/>
  <w:jc w:val="center"/>
  <w:tblBorders>
    <w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>
    <w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>
    <w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>
    <w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>
    <w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/>
    <w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/>
  </w:tblBorders>
  <w:tblLayout w:type="fixed"/>
</w:tblPr>"""


def set_text(p: Paragraph, text: str) -> None:
    if not p.runs:
        p.add_run(text)
        return
    p.runs[0].text = text
    for r in p.runs[1:]:
        r._element.getparent().remove(r._element)


def find_para(doc, text: str) -> Paragraph:
    for p in doc.paragraphs:
        if p.text.strip() == text:
            return p
    raise KeyError(f"模板中未找到段落：{text!r}")


def set_cell(cell, text: str) -> None:
    p = cell.paragraphs[0]
    set_text(p, text)
    for extra in cell.paragraphs[1:]:
        extra._element.getparent().remove(extra._element)


def style_run(run, font: str = SONG, size: float = 10.5,
              bold: bool = False) -> None:
    run.font.name = font
    run.font.size = Pt(size)
    run.bold = bold
    run._element.rPr.rFonts.set(qn("w:eastAsia"), font)


# 插入游标：doc.add_paragraph() 是追加到文末，而正文要落在各章节标题之后，
# 所以每生成一个元素就把它搬到游标之后，并让游标前移。
_CUR: list = []


def set_cursor(anchor: Paragraph) -> None:
    _CUR[:] = [anchor._p]


def _ins(element) -> None:
    _CUR[0].addnext(element)
    _CUR[0] = element


def para(doc, text: str, size: float = 12, indent: bool = True, bold: bool = False,
         align=None, space_after: float = 6, space_before: float = 0):
    p = doc.add_paragraph()
    _ins(p._p)
    pf = p.paragraph_format
    pf.line_spacing = 1.4
    pf.space_after = Pt(space_after)
    pf.space_before = Pt(space_before)
    if indent:
        pf.first_line_indent = Pt(size * 2)
    if align is not None:
        p.alignment = align
    if text:
        style_run(p.add_run(text), SONG, size, bold)
    return p


def add_table(doc, rows: list[list[str]], widths: list[float],
              first_col_bold: bool = False) -> None:
    tbl = doc.add_table(rows=len(rows), cols=len(rows[0]))
    _ins(tbl._tbl)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    tbl._tbl.replace(tbl._tbl.tblPr, parse_xml(BORDERED_PR % nsdecls("w")))
    for ci, w in enumerate(widths):
        tbl.columns[ci].width = Cm(w)
    for ri, values in enumerate(rows):
        for ci, value in enumerate(values):
            cell = tbl.cell(ri, ci)
            cell.width = Cm(widths[ci])
            cell._tc.get_or_add_tcPr().append(
                parse_xml(f'<w:vAlign {nsdecls("w")} w:val="center"/>'))
            p = cell.paragraphs[0]
            p.paragraph_format.line_spacing = 1.25
            p.paragraph_format.space_after = Pt(2)
            style_run(p.add_run(value), SONG, 10.5,
                      bold=(ri == 0 or (first_col_bold and ci == 0)))
    para(doc, "", space_after=0)


def add_figure(doc, img_path: Path, caption: str, width_cm: float = 15.5) -> None:
    p = doc.add_paragraph()
    _ins(p._p)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(2)
    p.add_run().add_picture(str(img_path), width=Cm(width_cm))
    cap = doc.add_paragraph()
    _ins(cap._p)
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.space_after = Pt(8)
    style_run(cap.add_run(caption), KAI, 9.5)


# ==========================================================================
# 正文内容（精炼）
# ==========================================================================
ISSUES_TABLE = [
    ["编号", "问题类型", "国标编码", "责任部门"],
    ["C01", "路灯故障", "0137", "市政 / 城市照明管理部门"],
    ["C02", "井盖缺失、破损或移位", "0102", "井盖产权单位（水务 / 燃气 / 电力 / 通信等）"],
    ["C03", "路面破损、坑洼", "0201", "市政道路养护部门"],
    ["C04", "道路障碍物占道", "0501", "市政 / 城市管理部门"],
    ["C05", "护栏、隔离设施损坏", "0214", "市政道路养护部门"],
    ["C06", "交通标牌损毁、缺失", "0215", "道路交通设施管理部门"],
    ["C07", "道路积水", "0402", "城镇排水 / 市政管理部门"],
    ["C08", "树木倒伏、绿化损坏", "0401", "城市绿化管理部门"],
    ["C09", "架空线缆脱落、垂落", "0119", "线缆产权单位（电力 / 通信 / 广电等）"],
    ["C10", "垃圾、杂物堆放", "0101", "城市管理 / 市容环境卫生部门"],
]

COMPARE_TABLE = [
    ["现有做法", "用户操作", "主要问题"],
    ["电话热线（12345 / 城管热线）", "打电话口述", "无图像取证；位置靠口述；内容取决于话务员转写"],
    ["现有随手拍小程序", "上传照片 + 手选类别 + 手填位置与描述", "填报门槛未实质下降，仅由电话改为填表"],
    ["多模态大模型自由问答", "上传照片并提问", "依据由模型凭记忆生成，条号与表述可能错误"],
    ["随行上报", "拍照，确认", "类别、位置、描述、依据、正文均由系统生成"],
]

SUPPORT_TABLE = [
    ["支持项", "需求内容", "当前状态"],
    ["算力", "推理走云端 API（百炼 qwen3-vl-flash），本地无 GPU；需 API 配额", "已跑通，配额受额度限制"],
    ["硬件", "一部手机（真机演示） + 一台笔记本（后端 + 受理端）", "已具备"],
    ["数据", "可标注的实拍问题照片，用于替换合成数据集", "最紧缺，待获取"],
    ["培训", "数字城管部件编码体系（GB/T 30428.2-2013）与受理文本口径", "待获取"],
]

GOAL_TABLE = [
    ["目标", "说明"],
    ["可展示原型", "三端（小程序 / 后端 / 受理端）可运行，端到端链路为真实 HTTP 调用"],
    ["行业初步验证", "字段与编码对齐 GB/T 30428.2-2013，为真实对接留出接口边界"],
    ["指标可核查", "各项指标由脚本产出、结果可复算，并输出消融实验对比"],
    ["诚实呈现", "明确区分已达标与未达标指标，如实说明并给出优化路径"],
]

INNOVATION_TABLE = [
    ["创新点", "核心机制", "承载代码"],
    ["拍照即报的极简交互", "不做类别选择器与地址输入，定位随拍照自动获取", "miniprogram/pages/index/"],
    ["模型「只选不写」依据", "依据原文由知识库提供并覆盖模型输出，库外剔除", "app/prompt.py + app/rag.py"],
    ["全链路闭环、对齐数字城管", "受理端独立进程、真实 HTTP，工单号由平台回传", "app/pipeline.py + mock_platform/"],
]

FEASIBILITY_TABLE = [
    ["维度", "可行性分析"],
    ["行业知识", "结构化知识库覆盖 10 类问题，逐条含依据原文、别名、责任部门、国标编码，来源可追溯"],
    ["图像数据", "开发集 110 张 + 测试集 48 张，带完整标注；当前为合成图，可替换实拍"],
    ["算力硬件", "不训练权重，推理走云端 API，本地无 GPU；检索离线无依赖，普通笔记本即可"],
    ["工程", "端到端原型 + 111 项单元测试；外部依赖均有降级路径，任一环节故障不中断演示"],
]

PROMPT_TABLE = [
    ["段", "内容", "设计意图"],
    ["① 角色设定", "明确系统定位与任务", "约束模型行为边界"],
    ["② 问题类型清单", "候选问题 + 处置依据原文（RAG 召回）", "让模型「选」而非「编」"],
    ["③ 依据引用要求", "禁止库外引用、禁止编造设施编号", "保证依据引用正确率"],
    ["④ 输出格式约束", "JSON 契约贴于 system，含 uncertainty 字段", "保证可解析，允许「不确定」"],
]

RETRIEVAL_TABLE = [
    ["打分档", "机制", "分值", "用途"],
    ["别名精确命中", "别名倒排，子串命中", "3.0 起", "最高权重，精确召回"],
    ["词形覆盖率", "二元组覆盖率 ≥ 阈值", "≤ 2.5", "兜住「灯不亮 / 路灯坏了」等变体"],
    ["全局相似度", "二元组 Jaccard", "≤ 0.5", "仅作微弱区分度"],
]

GEOLOCATION_TABLE = [
    ["设计点", "做法", "原因"],
    ["路口优先于路名", "取最近路口写入正文", "路口才是可核查的定位单位"],
    ["服务端调用", "地图 key 不进入小程序", "防止 key 被反编译刷爆配额"],
    ["搜索半径 500m", "与距离上限对齐", "200m 下多个点位返回空结果"],
    ["查询先于提示词", "地址进入模型输入", "避免事后往文本补丁"],
    ["超时 1.5s", "远短于模型超时", "最坏情况也只占 1.5s"],
]

DEGRADE_TABLE = [
    ["层", "触发条件", "行为"],
    ["1", "未配置密钥 / 离线模式", "使用内置样例数据，链路照常跑通"],
    ["2", "受理平台未启动", "降级为本地受理规则，链路不断"],
    ["3", "模型文本未通过校验", "结构化字段兜底组装，并标记 text_source"],
    ["不降级", "live 模式模型调用失败", "重试后直接报错，防止静默退回模板而无人察觉"],
]

ELEMENT_TABLE = [
    ["要素", "判定依据"],
    ["时间", "客户端拍摄时间或上报时间存在"],
    ["地点", "路口 / 地址 / 经纬度 / 画面路名任一存在"],
    ["问题描述", "识别出至少一个市政或道路问题"],
    ["问题对象", "设施编号或设施类型被填写"],
    ["处置依据", "引用至少一条处置依据"],
]

METRIC_TABLE = [
    ["指标", "目标", "当前进展"],
    ["问题类别识别准确率（Top-1）", "≥ 85%", "待实拍数据集产出"],
    ["处置依据引用正确率", "≥ 90%", "待实拍数据集产出"],
    ["上报要素完整率", "≥ 95%", "待实拍数据集产出"],
    ["文本规范性通过率", "≥ 85%", "自动代理口径已跑通；正式值以双人盲评为准"],
    ["端到端时延", "≤ 5 s", "合成图约 3.3 s；真实照片约 6.9 s，尚未达标"],
]

PLAN_TABLE = [
    ["阶段", "状态", "内容"],
    ["原型攻坚", "已完成", "确定技术路线，建成知识库与提示词框架，打通端到端链路"],
    ["模型选型与工具链", "已完成", "多模态模型实测比选；建成数据集生成 / 指标测评 / 消融 / 单图试验工具"],
    ["实拍数据与指标产出", "进行中", "采集标注实拍照片，替换合成集，产出可对外指标与盲评结果"],
    ["时延优化", "进行中", "精简输出契约，向 5s 目标收敛"],
    ["材料与答辩", "进行中", "项目文档、演示视频、现场演示环境与降级预案"],
]

DIVISION_TABLE = [
    ["模块", "主要工作", "产出"],
    ["后端服务与算法", "链路编排、提示词工程、知识库检索与依据回填、逆地理编码、受理对接", "app/（约 3100 行）"],
    ["微信小程序端", "上报交互、拍照与定位、结果展示、上报记录", "miniprogram/（约 1900 行）"],
    ["数据集与指标测评", "数据集生成与标注、指标口径、消融实验、盲评组织", "tools/（约 2700 行）"],
    ["测试与工程规范", "单元测试，覆盖链路 / 知识库 / 回填 / 地理编码降级等路径", "tests/（111 项）"],
    ["受理端与演示", "模拟受理平台、受理规则、可视化大屏、演示脚本", "mock_platform/（约 370 行）"],
]

REFERENCES = [
    "GB/T 30428.2-2013《数字化城市管理系统 第2部分：管理部件和事件》——部件编码与类目归属来源。",
    "《城市道路管理条例》《城市照明管理规定》《城镇排水与污水处理条例》《城市绿化条例》"
    "《中华人民共和国道路交通安全法》《城市市容和环境卫生管理条例》——知识库 10 条处置依据的来源。",
    "阿里云百炼（DashScope）OpenAI 兼容接口文档，多模态模型 qwen3-vl-flash。",
    "高德开放平台 Web 服务 API：逆地理编码（regeo）。",
    "微信小程序开发文档：wx.chooseMedia、wx.getLocation。",
]


def build() -> Path:
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    arch_png = ASSET_DIR / "架构图.png"
    pipe_png = ASSET_DIR / "数据流图.png"
    draw_architecture(arch_png)
    draw_pipeline(pipe_png)

    doc = Document(TPL_DOC)
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Cm(2.3)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), SONG)

    # ---- 封面 ----
    set_text(find_para(doc, "[项目名称]"), PROJECT_NAME)
    set_text(find_para(doc, "[版本号码]"), VERSION)
    set_text(find_para(doc, "[YYYY.MM.DD]"), DATE)
    set_text(find_para(doc, "[团队名称]"), "[团队名称]")
    set_text(find_para(doc, "[参赛组别]"), CATEGORY)

    # ---- 记录更改历史 ----
    hist = doc.tables[0]
    for cell, value in zip(hist.rows[1].cells, ["1", "首次提交", VERSION, "", DATE, "初版"]):
        set_cell(cell, value)

    # 定位到各标题（作为插入锚点）
    h_bg = find_para(doc, "背景和基础")
    h_sv = find_para(doc, "场景和价值")
    h_sp = find_para(doc, "所需支持")
    h_goal = find_para(doc, "整体目标")
    h_inno = find_para(doc, "技术创新点")
    h_feas = find_para(doc, "技术可行性分析")
    h_detail = find_para(doc, "技术细节")
    h_plan = find_para(doc, "计划和分工")
    h_ref = find_para(doc, "参考资料")

    # 删除各标题下的模板说明段
    for h in [h_bg, h_sv, h_sp, h_goal, h_inno, h_feas, h_detail, h_plan]:
        nxt = h._p.getnext()
        while nxt is not None:
            tagn = nxt.tag.split("}")[-1]
            if tagn != "p":
                break
            if Paragraph(nxt, h._parent).style.name.startswith("Heading"):
                break
            nxt.getparent().remove(nxt)
            nxt = h._p.getnext()

    # ---- 项目概况 ----
    # 背景和基础
    set_cursor(h_bg)
    para(doc, "城市道路与市政设施问题（路灯、井盖、路面等 10 类）普遍存在，市民有上报意愿，"
              "但实际上报率低。障碍不在意愿而在路径：现有渠道要求用户停车、打开应用、"
              "从数十类目中选择类别、手工填写时间地点与描述，填报成本高；"
              "「灯坏了」与「照明设施故障」同义却各有填法，口径不一；"
              "「在某条路上」无法落到可核查的点位。本项目把上报压缩为「一次拍照」——"
              "问题类别识别、处置依据匹配、规范文本生成与位置定位全部交由多模态大模型与"
              "后端知识库完成，用户仅需拍照并确认。")
    para(doc, "团队已建成可运行的端到端原型（小程序 + FastAPI 后端 + 模拟受理端），"
              "覆盖 10 类问题的结构化知识库（含处置依据原文、责任部门、"
              "GB/T 30428.2-2013 编码），110 张开发集 + 48 张测试集，111 项单元测试，"
              "以及基于实测的模型选型。")
    add_table(doc, ISSUES_TABLE, [1.2, 5.6, 2.4, 6.6])

    # 场景和价值
    set_cursor(h_sv)
    para(doc, "应用场景：市民随手拍上报、城管队员与社区网格员巡查取证、"
              "养护单位巡检留痕，以及作为 12345 热线与数字城管平台的前端受理渠道。")
    add_table(doc, COMPARE_TABLE, [4.6, 4.2, 7.0])
    para(doc, "社会价值：降低上报门槛，让「看得见」更容易变成「报得上」；统一描述口径，"
              "受理端无需二次翻译；定位落到可核查的路口；每条上报附带处置依据与责任部门，"
              "减少工单在部门间流转的空转。")

    # 所需支持
    set_cursor(h_sp)
    add_table(doc, SUPPORT_TABLE, [1.8, 8.2, 5.8])

    # ---- 项目规划 ----
    # 整体目标
    set_cursor(h_goal)
    add_table(doc, GOAL_TABLE, [3.6, 12.2])
    # 技术创新点
    set_cursor(h_inno)
    para(doc, "创新点一：拍照即报的极简交互。现有随手拍应用把「识别」的责任留给人，"
              "本项目交给系统，用户侧只剩「拍照 + 确认」。", space_after=4)
    para(doc, "创新点二：模型「只选不写」的处置依据引用机制。检索出的候选问题连同知识库"
              "处置依据权威原文一起放入提示词，模型只做选择与描述；返回后由后端用权威原文"
              "覆盖，库外依据一律剔除。由此「依据引用正确率」不再依赖模型记忆，"
              "成为可保证的下界。", space_after=4)
    para(doc, "创新点三：全链路闭环、对齐数字城管编码。受理侧为独立进程的真实 HTTP 服务，"
              "工单号由平台生成并回传；知识库每条问题类型带部件编码、类目归属、责任部门。",
         space_after=4)
    add_table(doc, INNOVATION_TABLE, [4.4, 7.4, 4.0])

    # ---- 实施方案 ----
    # 技术可行性分析
    set_cursor(h_feas)
    add_table(doc, FEASIBILITY_TABLE, [2.2, 13.6])

    # 技术细节
    set_cursor(h_detail)
    para(doc, "系统架构与数据流如下图所示：", space_after=4)
    add_figure(doc, arch_png, "图 1  系统架构")
    add_figure(doc, pipe_png, "图 2  端到端数据流")
    para(doc, "提示词采用四段式结构：", space_after=4, indent=False)
    add_table(doc, PROMPT_TABLE, [3.0, 7.6, 5.2])
    para(doc, "知识库检索采用「别名倒排 + 字符二元组」三档打分，完全离线、零依赖、可解释：",
         space_after=4)
    add_table(doc, RETRIEVAL_TABLE, [3.0, 5.0, 2.2, 5.6])
    para(doc, "依据回填环节中，比对依据名称前先做归一化再比较。实测中模型返回"
              "「城市照明管理规定」而知识库存「《城市照明管理规定》」，仅差一对书名号即失配，"
              "该条会被误判为「知识库外」剔除——已修复并有回归测试覆盖。")
    para(doc, "自动定位到具体路口的几项设计取舍：", space_after=4)
    add_table(doc, GEOLOCATION_TABLE, [3.4, 4.8, 7.6])
    para(doc, "三层降级与一条刻意不降级的路径：", space_after=4)
    add_table(doc, DEGRADE_TABLE, [1.6, 5.6, 8.6])
    para(doc, "上报要素完整率由后端按五要素客观判定，不依赖模型自述：", space_after=4)
    add_table(doc, ELEMENT_TABLE, [3.0, 12.8])
    para(doc, "预期技术指标与当前进展：", space_after=4)
    add_table(doc, METRIC_TABLE, [5.6, 2.2, 8.0])
    para(doc, "时延需如实说明：真实照片端到端约 6.9 秒，尚未达到 5 秒目标（超出约 40%）。"
              "时延主要由模型输出长度决定，合成图上约 3.3 秒不能充当该项指标。"
              "现有训练 / 测试集为程序绘制的示意图，其上准确率不能作为真实场景性能对外引用。")

    # 计划和分工
    set_cursor(h_plan)
    para(doc, "整体计划：", space_after=4)
    add_table(doc, PLAN_TABLE, [3.4, 2.2, 10.2])
    para(doc, "团队分工（按模块划分）：", space_after=4)
    add_table(doc, DIVISION_TABLE, [3.6, 8.4, 3.8])

    # ---- 参考资料 ----
    set_cursor(h_ref)
    for text in REFERENCES:
        para(doc, text, size=11, indent=False, space_after=4)

    OUT_DIR.mkdir(exist_ok=True)
    doc.save(OUT_FILE)
    return OUT_FILE


if __name__ == "__main__":
    print(f"已生成：{build()}")
