"""生成「项目介绍」框架文档（供填写后转 PDF）。

与 `fill_contest_docs.py` 的区别：那份是**定稿**（官方模板，内容写满）；
这份是**骨架**——只搭章节结构、给出填写说明和截图位，具体文字由团队自己改。

包含：
- 八个章节的框架与要点说明
- 若干「截图位」方框，点进去直接粘贴截图即可
- 工作量盘点表（已填代码量等实测数字，姓名列留空）

用法：
    python -m tools.make_project_brief
"""

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "竞赛材料"
OUT_FILE = OUT_DIR / "项目介绍_随行上报（框架+填写说明）.docx"

SONG, HEI, KAI = "宋体", "黑体", "楷体"
GRAY = RGBColor(0x80, 0x80, 0x80)
PLACEHOLDER_GRAY = RGBColor(0x99, 0x99, 0x99)

# --------------------------------------------------------------------------
# 底层工具
# --------------------------------------------------------------------------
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

SHOT_PR = """<w:tblPr %s>
  <w:tblW w:w="0" w:type="auto"/>
  <w:jc w:val="center"/>
  <w:tblBorders>
    <w:top w:val="dashed" w:sz="6" w:space="0" w:color="AAAAAA"/>
    <w:left w:val="dashed" w:sz="6" w:space="0" w:color="AAAAAA"/>
    <w:bottom w:val="dashed" w:sz="6" w:space="0" w:color="AAAAAA"/>
    <w:right w:val="dashed" w:sz="6" w:space="0" w:color="AAAAAA"/>
  </w:tblBorders>
  <w:tblLayout w:type="fixed"/>
  <w:shd w:val="clear" w:color="auto" w:fill="FAFAFA"/>
</w:tblPr>"""


def style_run(run, font: str, size: float, bold: bool = False,
              color: RGBColor | None = None, italic: bool = False) -> None:
    run.font.name = font
    run.font.size = Pt(size)
    run.bold = bold
    run.italic = italic
    if color is not None:
        run.font.color.rgb = color
    run._element.rPr.rFonts.set(qn("w:eastAsia"), font)


def para(doc, text: str = "", font: str = SONG, size: float = 12,
         bold: bool = False, indent: bool = True, align=None,
         space_after: float = 6, color: RGBColor | None = None):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.line_spacing = 1.5
    pf.space_after = Pt(space_after)
    if indent:
        pf.first_line_indent = Pt(size * 2)
    if align is not None:
        p.alignment = align
    if text:
        style_run(p.add_run(text), font, size, bold, color)
    return p


def h1(doc, text: str):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(16)
    p.paragraph_format.space_after = Pt(8)
    style_run(p.add_run(text), HEI, 16, bold=True)
    return p


def h2(doc, text: str):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(6)
    style_run(p.add_run(text), HEI, 13.5, bold=True)
    return p


def note(doc, text: str):
    """【填写说明】—— 楷体灰字，定稿前删掉。"""
    p = doc.add_paragraph()
    p.paragraph_format.line_spacing = 1.35
    p.paragraph_format.left_indent = Pt(12)
    p.paragraph_format.space_after = Pt(10)
    style_run(p.add_run("【填写说明】" + text), KAI, 10.5, color=GRAY)
    return p


def shot(doc, caption: str, height_cm: float = 6.0):
    """截图位：虚线框 + 灰底，点进去直接粘图。"""
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    tbl._tbl.replace(tbl._tbl.tblPr, parse_xml(SHOT_PR % nsdecls("w")))

    cell = tbl.cell(0, 0)
    cell.width = Cm(15.5)
    trPr = tbl.rows[0]._tr.get_or_add_trPr()
    trPr.append(parse_xml(
        f'<w:trHeight {nsdecls("w")} w:val="{int(height_cm * 567)}" w:hRule="atLeast"/>'
    ))
    cell._tc.get_or_add_tcPr().append(
        parse_xml(f'<w:vAlign {nsdecls("w")} w:val="center"/>')
    )

    p = cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(0)
    style_run(p.add_run(caption), KAI, 10.5, color=PLACEHOLDER_GRAY)

    para(doc, "", space_after=0)   # 与下文留出空隙
    return tbl


def table(doc, rows: list[list[str]], widths: list[float],
          first_col_bold: bool = False) -> None:
    tbl = doc.add_table(rows=len(rows), cols=len(rows[0]))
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
                parse_xml(f'<w:vAlign {nsdecls("w")} w:val="center"/>')
            )
            p = cell.paragraphs[0]
            p.paragraph_format.line_spacing = 1.25
            p.paragraph_format.space_after = Pt(2)
            header = ri == 0
            style_run(
                p.add_run(value), SONG, 10.5,
                bold=header or (first_col_bold and ci == 0),
            )
    para(doc, "", space_after=0)


# --------------------------------------------------------------------------
# 正文内容
# --------------------------------------------------------------------------
def build() -> Path:
    doc = Document()

    # 页面：A4 + 常规页边距
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.top_margin = sec.bottom_margin = Cm(2.54)
    sec.left_margin = sec.right_margin = Cm(2.6)

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), SONG)

    # ================= 封面 =================
    for _ in range(3):
        para(doc, "", space_after=0)
    para(doc, "随行上报", font=HEI, size=30, bold=True, indent=False,
         align=WD_ALIGN_PARAGRAPH.CENTER, space_after=10)
    para(doc, "基于多模态大模型的市政设施与道路问题智能上报应用",
         font=HEI, size=14, indent=False,
         align=WD_ALIGN_PARAGRAPH.CENTER, space_after=30)
    para(doc, "第七届湖南省研究生人工智能创新大赛 · 自由选题类",
         font=SONG, size=12, indent=False,
         align=WD_ALIGN_PARAGRAPH.CENTER, space_after=60)
    para(doc, "团队名称：＿＿＿＿＿＿＿＿＿＿＿＿",
         font=SONG, size=12, indent=False,
         align=WD_ALIGN_PARAGRAPH.CENTER, space_after=10)
    para(doc, "提交日期：2026 年 　 月 　 日",
         font=SONG, size=12, indent=False,
         align=WD_ALIGN_PARAGRAPH.CENTER, space_after=20)
    shot(doc, "封面截图位｜建议放一张最有代表性的界面截图（例如识别结果页）"
              "—— 粘贴后请删除本行文字", height_cm=6.5)

    doc.add_page_break()

    # ================= 使用说明 =================
    h1(doc, "使用说明（定稿前请整节删除）")
    note(doc, "本文档是框架，不是成稿。每一节都给了「写作提示」和「截图位」，"
              "请按团队实际情况替换文字、粘贴截图。所有楷体灰字都是提示，"
              "定稿前全部删除（用 Word 的「查找」搜“【填写说明】”逐条删最快）。")
    table(doc, [
        ["本文档里有什么", "怎么用"],
        ["章节框架", "章节顺序已按“先讲清楚问题与做法、再摆数据与分工”排好，可增删"],
        ["【填写说明】楷体灰字", "写作提示，告诉你这一节该写什么、容易踩什么坑，定稿前删掉"],
        ["虚线灰底方框", "截图位。点进框内直接粘贴截图，然后删掉框里的提示文字"],
        ["工作量表", "已填好代码量等实测数字，姓名列留空由团队填写"],
    ], widths=[5.0, 10.5], first_col_bold=True)

    doc.add_page_break()

    # ================= 一、项目简介 =================
    h1(doc, "一、项目简介")
    note(doc, "这是全篇最重要的一节，相当于“电梯陈述”。很多读者只会看这一页，"
              "所以务必控制在一页以内，先给结论、再给细节。建议 250～350 字。"
              "写完后请找一个没参与项目的同学读一遍，如果他读不懂，说明还没写好。")

    para(doc, "随行上报是一个面向城市道路场景的「随手拍即报」系统。"
              "市民发现路灯不亮、井盖缺失、路面坑洼、路中障碍物等问题时，"
              "只需打开小程序对准问题按下快门，系统自动完成问题类型识别、"
              "处置依据匹配、规范上报文本生成与位置定位，一键提交至受理端。"
              "整个过程用户不需要选择问题类别、不需要填写地址、不需要撰写描述。")

    para(doc, "三条亮点（建议保留加粗，每条约 40 字）：", space_after=4)
    para(doc, "① 交互极简：把上报压缩成“拍一张照片”，用户侧只剩拍照与确认。",
         indent=False, space_after=2)
    para(doc, "② 依据不由模型编：模型只从知识库中“选”依据，"
              "依据原文由知识库提供并覆盖模型输出，引用正确率因此可控。",
         indent=False, space_after=2)
    para(doc, "③ 全链路闭环：识别结果直接落到可受理的工单，"
              "字段与编码对齐 GB/T 30428.2-2013，受理端为独立进程的真实 HTTP 调用。",
         indent=False, space_after=10)

    shot(doc, "截图位 1｜建议内容：小程序上报主页（拍照按钮 + 自动定位）"
              "—— 粘贴后请删除本行文字")
    shot(doc, "截图位 2｜建议内容：识别结果页（问题类型、置信度、自动定位到的路口、"
              "知识库回填的处置依据、生成的上报文本、要素完整度 5/5、端到端时延）"
              "—— 粘贴后请删除本行文字", height_cm=8.0)

    # ================= 二、要解决的问题 =================
    h1(doc, "二、要解决的问题")
    note(doc, "这一节回答“为什么需要这个项目”。重点是让读者认同痛点是真实的、"
              "并且现有办法确实没解决好。不要写“城市管理很重要”这类空话，"
              "要写具体的、能想象出画面的麻烦。")

    h2(doc, "2.1 现状痛点")
    para(doc, "城市道路与市政设施每天都在出现各类问题，市民看得见、也愿意报，"
              "但真正报上去的很少。卡点不在意愿，而在路径：")
    para(doc, "· 填报成本高——要停车、打开应用、从数十个类别中选出正确的一项，"
              "再手工填写时间、地点与描述。", indent=False, space_after=2)
    para(doc, "· 描述口径不统一——「灯坏了」与「照明设施故障」是同一件事，却是两种填法，"
              "受理端需要再做一次翻译。", indent=False, space_after=2)
    para(doc, "· 位置说不清——「在某条路上」无法核对到具体点位，"
              "工单常常因为位置模糊而流转缓慢。", indent=False, space_after=10)
    note(doc, "建议在这里补一两个真实场景的小例子（例如“雨天开车路过看到井盖塌了，"
              "想着回头再报，结果忘了”），比抽象描述更有说服力。")

    h2(doc, "2.2 现有做法对比")
    note(doc, "对照表是这一节最有说服力的部分，读者一眼就能看出本项目的差别在哪。"
              "最后一列请写实话，不要贬低别人。")
    table(doc, [
        ["现有做法", "用户要做什么", "主要问题"],
        ["电话热线（12345 / 城管热线）", "打电话口述问题",
         "无图像取证；位置靠口述；工单内容取决于话务员的理解与转写"],
        ["现有随手拍类小程序", "上传照片 + 手选类别 + 手填位置与描述",
         "填报门槛并未真正下降，只是从打电话变成了填表格"],
        ["直接把照片丢给大模型问答", "上传照片并提问",
         "模型会凭记忆写出条号与表述都可能错误的处置依据，"
         "而引用错误依据比不引用更严重"],
        ["随行上报", "拍照，确认",
         "类别、位置、描述、依据、正文均由系统生成，用户只做确认"],
    ], widths=[3.8, 3.6, 8.1], first_col_bold=True)

    # ================= 三、系统组成与总体流程 =================
    h1(doc, "三、系统组成与总体流程")
    note(doc, "这一节让读者建立“系统长什么样”的整体印象。先给一张图，再给一张表，"
              "文字越少越好。")

    h2(doc, "3.1 总体流程")
    para(doc, "拍照上报 → 多模态识别 → 规范文本生成 → 提交受理 → 反馈回执",
         indent=False, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=8)
    shot(doc, "截图位 3｜建议内容：一张自绘的系统架构图或数据流图"
              "（可用 Word 的“SmartArt·流程图”画，或从项目 README 的架构描述改）"
              "—— 粘贴后请删除本行文字", height_cm=7.0)

    h2(doc, "3.2 组成部分与规模")
    note(doc, "表里的数字来自代码实测（统计口径：非空行数，含注释与空行），"
              "如果团队重新统计过，请换成自己的口径并注明。")
    table(doc, [
        ["组成部分", "目录", "职责", "规模"],
        ["微信小程序上报端", "miniprogram/",
         "拍照与相册、自动定位、识别结果展示、我的上报记录",
         "19 个文件 / 约 1900 行"],
        ["后端服务", "app/",
         "链路编排、知识库检索、提示词组装、模型调用、要素校验与依据回填、"
         "逆地理编码、提交受理",
         "15 个文件 / 约 3100 行"],
        ["模拟市政维修受理平台", "mock_platform/",
         "独立进程与端口，按要素完整度与置信度判定受理结果并返回工单号，"
         "带可视化大屏",
         "2 个文件 / 约 370 行"],
        ["测评工具链", "tools/",
         "数据集生成与标注、指标测评、消融实验、单图试验",
         "9 个文件 / 约 2700 行"],
        ["单元测试", "tests/",
         "111 项测试，全程不联网，覆盖链路、知识库、依据回填、地理编码降级等路径",
         "7 个文件 / 约 1700 行"],
        ["合计", "5 个模块", "——", "52 个文件 / 约 9800 行"],
    ], widths=[3.4, 2.6, 6.7, 2.8], first_col_bold=True)

    # ================= 四、核心技术与创新点 =================
    h1(doc, "四、核心技术与创新点")
    note(doc, "这一节是技术评审最关注的地方。三节都用同一套结构写："
              "【一句话结论】→【我们怎么做的】→【和常规做法差在哪】。"
              "第二点是本项目最核心的创新，建议写得最详细，最好能现场演示。")

    h2(doc, "4.1 拍照即报的极简上报交互")
    para(doc, "一句话：现有随手拍类应用把“识别”的责任留给人，"
              "本项目把它交给系统，用户侧只剩“拍照 + 确认”。")
    para(doc, "怎么做的：交互上做了明确的减法——不做问题类别选择器、不做地址输入框；"
              "定位在拍照时自动获取。")
    para(doc, "关键取舍：定位使用 gcj02 坐标系，与地图服务的坐标系一致，"
              "服务端无需做坐标转换，避免了几百米的偏移误差。")
    shot(doc, "截图位 4｜建议内容：小程序代码结构或上报主页交互流程图"
              "—— 粘贴后请删除本行文字", height_cm=5.5)

    h2(doc, "4.2 模型「只选不写」的处置依据引用机制（核心创新）")
    note(doc, "这是全篇最重要的一段，请重点展开。它的价值在于把“模型可能编造”"
              "变成“依据一定准确”。如果评审问“依据是不是模型编的”，"
              "这一节就是答案。")
    para(doc, "一句话：模型只负责从知识库中“选”处置依据，不负责“写”依据原文；"
              "返回后由后端用知识库的权威原文覆盖，库外依据一律剔除。")
    para(doc, "我们怎么做的：检索出的候选问题连同知识库中的处置依据权威原文"
              "一起放进提示词，模型只做“选哪一条 + 用规范语言描述现场”；"
              "模型返回后，后端用知识库权威原文覆盖模型引用，"
              "知识库中查不到的依据整条剔除并记入不确定项。")
    para(doc, "为什么重要：让模型自由输出处置依据，它会凭记忆写出看似合理、"
              "实则条号与表述都可能错误的内容。而在市政上报场景中，"
              "引用错误的处置依据比不引用后果更严重——错误的责任部门会导致工单派错。"
              "采用本机制后，“处置依据引用正确率”不再依赖模型的记忆准确度，"
              "而是一个可以保证的下界。")
    para(doc, "实现细节（可选，写给技术评审看）：依据名称比对前先做归一化再比较。"
              "实测中遇到过模型返回「城市照明管理规定」而知识库存的是"
              "「《城市照明管理规定》」，仅差一对书名号，字符串全等即失配，"
              "该条会被误判为“知识库外”而剔除。该问题已修复并有回归测试覆盖。")
    shot(doc, "截图位 5｜建议内容：知识库条目截图（data/issues.json 中一条完整条目，"
              "含标准名称、同义说法、处置依据原文、责任部门、国标编码）"
              "—— 粘贴后请删除本行文字", height_cm=6.0)
    shot(doc, "截图位 6｜建议内容：提示词四段式结构截图，或单图试验输出的"
              "“知识库回填的依据原文”部分 —— 粘贴后请删除本行文字", height_cm=6.0)

    h2(doc, "4.3 全链路闭环，对齐数字城管部件编码")
    para(doc, "一句话：系统不是“识别完就结束”，而是打通到最后一步——"
              "识别结果直接变成可受理的工单。")
    para(doc, "怎么做的：受理侧实现为独立的模拟市政维修受理平台"
              "（独立进程、独立端口、标准 HTTP 接口），"
              "按要素完整度与置信度给出“已受理 / 已派单 / 已退回”结论并返回工单号；"
              "知识库中每条问题类型都带部件编码、类目归属、责任部门三个对接字段。")
    para(doc, "与常见演示做法的区别：很多演示是在同一个进程里“假装”调用了受理端，"
              "工单号由端内自己生成。本项目按真实的因果方向实现——"
              "工单号由受理平台生成并回传，上报端只提交问题描述与位置。"
              "这也意味着可以当着评委的面把受理端进程停掉，观察后端如何降级。")
    shot(doc, "截图位 7｜建议内容：受理端可视化大屏，展示实时到达的新工单"
              "（带工单号、GB/T 30428 部件编码、责任部门）"
              "—— 粘贴后请删除本行文字", height_cm=7.0)

    # ================= 五、实测效果与技术指标 =================
    h1(doc, "五、实测效果与技术指标")
    note(doc, "这一节必须诚实。评委很容易问“这个数字是怎么来的”，"
              "所以每个数字都要能说清口径与来源。做得好但说不清，"
              "比数字一般但口径清楚更吃亏。下面每一条“如实说明”都请保留。")

    h2(doc, "5.1 指标与当前进展")
    table(doc, [
        ["指标", "目标", "当前进展"],
        ["问题类别识别准确率（Top-1）", "≥ 85%",
         "合成数据集上已跑通评测链路；待实拍数据标注后产出正式值"],
        ["处置依据引用正确率", "≥ 90%", "同上"],
        ["上报要素完整率", "≥ 95%", "同上"],
        ["文本规范性通过率", "≥ 85%",
         "自动代理口径已跑通；正式值以双人盲评结果为准"],
        ["端到端时延", "≤ 5 s",
         "合成图约 3.3 s；真实照片约 6.9 s，尚未达标"],
    ], widths=[4.6, 2.4, 8.5], first_col_bold=True)
    note(doc, "请把“当前进展”一列换成团队最新的实测数字与日期。"
              "如果还没跑实拍数据，就照实写“待产出”，不要用合成集的数字冒充。")

    h2(doc, "5.2 端到端时延拆解")
    para(doc, "时延指标之所以要拆开看，是因为只有一个总数的话，"
              "超时了也不知道该优化哪一环。系统把每一步都单独计时："
              "逆地理编码、提示词组装、模型调用、后处理，逐项记入上报单。",
         space_after=8)
    shot(doc, "截图位 8｜建议内容：单图试验或结果页输出的逐项时延拆解"
              "（逆地理编码 / 提示词 / 模型 / 后处理各多少毫秒）"
              "—— 粘贴后请删除本行文字", height_cm=6.0)

    h2(doc, "5.3 必须如实说明的三点")
    note(doc, "这三点保留了。主动说出局限，比被评委问出来要主动得多，"
              "而且能体现团队对指标的理性质疑能力。")
    para(doc, "① 时延未达标。真实照片上的端到端时延当前约 6.9 秒，"
              "超出 5 秒目标约 40%。时延主要由模型输出长度决定，"
              "真实照片需要列出问题与依据，输出长度约为占位图的两倍，"
              "因此合成图上约 3.3 秒的数字不能充当该项指标。"
              "后续优化方向为继续精简输出契约与更换更快的推理模型。",
         indent=False, space_after=6)
    para(doc, "② 数据集是合成图。现有训练/测试集是程序绘制的示意图，"
              "构图与标注严格一一对应，可以用来跑通评测链路、核对指标口径、"
              "做提示词回归对比，但不具备实拍照片的光照、遮挡、拍摄角度与背景干扰，"
              "模型在其上必然得分偏高，不能作为真实场景性能对外引用。",
         indent=False, space_after=6)
    para(doc, "③ 文本规范性是代理口径。该项在自动测评中是"
              "“结构完整 + 长度合适 + 无主观定性词”的代理判断，"
              "用于开发期快速回归；正式指标必须用双人盲评结果，两者在报告中并列呈现。",
         indent=False, space_after=10)

    # ================= 六、工作量盘点 =================
    h1(doc, "六、工作量盘点")
    note(doc, "这一节用来体现团队每个人的实际投入。建议如实填写，"
              "并附上可核查的证据（代码仓库、报告文件）。"
              "如果某位成员承担了跨模块的工作，可以在表里合并单元格说明。")

    h2(doc, "6.1 分工与个人工作量")
    note(doc, "第一列请填姓名（可留空由团队商议后填）。"
              "“主要工作”一列请改成该成员实际做的事，不要照抄。"
              "规模数字为代码实测行数，可换成本团队口径。")
    table(doc, [
        ["姓名", "承担模块", "主要工作", "主要产出", "规模"],
        ["", "后端服务与算法",
         "链路编排与计时、提示词工程、知识库检索与依据回填、"
         "逆地理编码与坐标处理、受理平台对接与降级",
         "app/ 全部模块", "约 3100 行"],
        ["", "微信小程序端",
         "上报主页交互、拍照与相册、自动定位、识别结果展示、"
         "我的上报记录页",
         "miniprogram/ 全部页面与接口封装", "约 1900 行"],
        ["", "数据集与指标测评",
         "数据集生成与标注、指标口径实现、消融实验设计、"
         "盲评表组织、单图试验工具",
         "tools/ 全部测评工具", "约 2700 行"],
        ["", "测试与工程规范",
         "单元测试编写，覆盖链路、知识库、依据回填、地理编码降级、"
         "调试页脚本等路径",
         "tests/ 共 111 项测试", "约 1700 行"],
        ["", "受理端与演示",
         "模拟受理平台与受理规则、可视化大屏、演示脚本与环境准备",
         "mock_platform/ 全部模块", "约 370 行"],
    ], widths=[1.8, 2.6, 6.2, 3.4, 1.5])
    note(doc, "如需体现“谁还额外承担了文档、视频、答辩准备”等工作，"
              "可在本表下再加一张小表或几行说明，这类工作量同样应当被看到。")

    h2(doc, "6.2 数据与知识库建设")
    table(doc, [
        ["建设内容", "数量", "说明"],
        ["问题类型条目（知识库）", "10 类",
         "每类含标准名称、同义说法、处置依据、责任部门、国标编码、取证要点"],
        ["同义说法（别名）", "78 条", "用于召回市民的口语表述"],
        ["处置依据（来源 + 条款 + 原文）", "10 条",
         "覆盖《城市道路管理条例》《城市照明管理规定》等"],
        ["国标部件编码与责任部门", "10 类各 1 条",
         "依 GB/T 30428.2-2013 整理"],
        ["开发集（调提示词用）", "110 张", "全部带问题类别、是否有问题、设施编号标注"],
        ["测试集（留出集）", "48 张", "同上，与开发集不重叠"],
        ["模型选型实测", "3 个多模态模型",
         "同一提示词、同一图片集下的时延与达标率对比"],
    ], widths=[5.2, 3.2, 7.1], first_col_bold=True)

    h2(doc, "6.3 工程规范方面的投入")
    para(doc, "· 111 项单元测试，全程不联网，跑在临时目录，不污染演示数据。",
         indent=False, space_after=2)
    para(doc, "· 关键外部依赖（模型 API、地图服务、受理平台）均有明确降级路径，"
              "并逐条覆盖测试，保证任一环节不可用时演示不中断。",
         indent=False, space_after=2)
    para(doc, "· 模型选型基于实测数据而非主观判断：对多个多模态模型做同条件比选，"
              "按中位时延与稳定性确定默认模型，并记录了不适用的模型及其原因。",
         indent=False, space_after=10)
    note(doc, "可以把测评报告（reports/ 下的 eval 与 ablation 报告）截图附在这里，"
              "作为工作量与工程规范的证据。")

    # ================= 七、现状与下一步 =================
    h1(doc, "七、项目现状与下一步")
    note(doc, "用一张表讲清楚“做到哪了、接下来做什么”，让读者对进度有把握。")
    table(doc, [
        ["阶段", "状态", "内容"],
        ["原型攻坚", "已完成",
         "确定技术路线，建成知识库与提示词框架，打通端到端链路与小程序联调"],
        ["模型选型与工具链", "已完成",
         "多模态模型实测比选；建成数据集生成、指标测评、消融实验、单图试验四类工具"],
        ["实拍数据与指标产出", "进行中",
         "采集并标注实拍照片，替换合成数据集，产出可对外的指标表与双人盲评结果"],
        ["时延优化", "进行中",
         "精简输出契约，压缩端到端时延，向 5 秒目标收敛"],
        ["材料与答辩准备", "进行中", "项目文档、演示视频、现场演示环境与降级预案"],
    ], widths=[3.4, 2.2, 9.9], first_col_bold=True)
    note(doc, "请按团队实际进度调整“状态”一列。若已补充实拍数据，"
              "记得回来同步更新第五章的指标表。")

    # ================= 八、材料清单 =================
    h1(doc, "八、材料清单")
    note(doc, "对照大赛《作品提交规范（自由选题类）》整理，提交前逐项核对。"
              "注意：正式提交要求 PDF 格式，且文件名有固定格式。")
    table(doc, [
        ["材料", "格式要求", "命名规则", "状态"],
        ["参赛作品简介（300 字以内）", "PDF",
         "团队名称_项目名称_参赛作品简介.pdf", "待完成"],
        ["项目文档", "PDF", "团队名称_项目名称_项目文档.pdf", "已生成框架，待补内容"],
        ["项目视频（不超过 5 分钟）", "MP4，≤ 200M",
         "团队名称_项目名称_项目视频.mp4", "待完成"],
        ["其他辅助材料（代码、报告等）", "ZIP，≤ 200M",
         "团队名称_项目名称_其他.zip", "待打包"],
        ["本介绍文档", "PDF", "自行命名", "框架已生成，待填写"],
    ], widths=[4.6, 2.8, 5.6, 2.5], first_col_bold=True)

    para(doc, "", space_after=0)
    note(doc, "完稿后建议：① 删除全部【填写说明】与提示文字；"
              "② 逐页检查截图是否清晰、有无空白占位框残留；"
              "③ 转 PDF 后确认字体未跳变、表格未跨页断裂。")

    OUT_DIR.mkdir(exist_ok=True)
    doc.save(OUT_FILE)
    return OUT_FILE


if __name__ == "__main__":
    print(f"已生成：{build()}")
