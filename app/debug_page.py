"""调试上报页。

不是给评委看的界面（那是小程序的活），而是**排查工具**：
手机浏览器打开就能走完整链路，且会原样显示后端返回的每一个字段
（置信度、要素校验、时延拆解、受理反馈原文）。
出问题时能一眼判断是前端没传对参数，还是后端/模型的问题。
"""

DEBUG_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>随行上报 · 调试上报</title>
<style>
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         margin: 0; padding: 16px 16px 60px; background: #f1f5f9; color: #0f172a;
         font-size: 15px; line-height: 1.6; }
  h1 { font-size: 18px; margin: 0 0 4px; }
  .mode { display: inline-block; font-size: 12px; padding: 2px 8px; border-radius: 999px;
          background: #e2e8f0; color: #475569; margin-bottom: 14px; }
  .mode.live { background: #dcfce7; color: #166534; }
  .sec { font-size: 12px; padding: 7px 10px; border-radius: 8px; margin-bottom: 14px;
         line-height: 1.5; }
  .sec.ok { background: #dcfce7; color: #166534; }
  .sec.bad { background: #fef3c7; color: #92400e; }
  .card { background: #fff; border-radius: 12px; padding: 14px; margin-bottom: 12px;
          box-shadow: 0 1px 3px rgba(15,23,42,.08); }
  label { display: block; font-size: 13px; color: #475569; margin: 10px 0 4px; }
  select, input[type=text], textarea { width: 100%; padding: 9px 10px; font-size: 15px;
          border: 1px solid #cbd5e1; border-radius: 8px; background: #fff;
          font-family: inherit; }
  textarea { min-height: 60px; resize: vertical; }
  button { width: 100%; padding: 13px; font-size: 16px; font-weight: 600;
           border: none; border-radius: 10px; background: #2563eb; color: #fff;
           margin-top: 12px; font-family: inherit; }
  button:disabled { background: #94a3b8; }
  button.ghost { background: #fff; color: #2563eb; border: 1px solid #2563eb; }
  button.green { background: #16a34a; }
  /* 固定尺寸的预览框。之前 #thumb 只有 width:100% 没有高度，
     竖拍的手机照片会按原始宽高比把整页撑长——选一张图，页面高度就变一次，
     下面的按钮跟着上下跳。现在框高恒定，图片按 contain 缩进框内，页面不动。 */
  .thumb-box { width: 100%; height: 220px; margin-top: 10px; border-radius: 10px;
               background: #e2e8f0; overflow: hidden;
               display: flex; align-items: center; justify-content: center; }
  .thumb-box .ph { font-size: 13px; color: #94a3b8; }
  #thumb { max-width: 100%; max-height: 100%; object-fit: contain;
           border-radius: 10px; display: none; }
  .row { display: flex; gap: 10px; }
  .row > * { flex: 1; }
  .kv { display: flex; justify-content: space-between; gap: 12px; padding: 5px 0;
        border-bottom: 1px solid #f1f5f9; font-size: 14px; }
  .kv:last-child { border-bottom: none; }
  .kv .k { color: #64748b; flex-shrink: 0; }
  .kv .v { text-align: right; word-break: break-all; }
  .ok { color: #16a34a; font-weight: 600; }
  .bad { color: #dc2626; font-weight: 600; }
  .warn { color: #d97706; font-weight: 600; }
  .text-box { background: #f8fafc; border-left: 3px solid #2563eb; padding: 12px;
              border-radius: 6px; white-space: pre-wrap; line-height: 1.75;
              font-size: 14px; margin-top: 6px; }
  .tag { display: inline-block; font-size: 12px; padding: 2px 8px; border-radius: 999px;
         background: #eff6ff; color: #1d4ed8; margin: 2px 4px 2px 0; }
  .hint { font-size: 13px; color: #64748b; margin-top: 8px; }
  /* 拍照 / 相册拆成两个入口：安卓上带 capture 的 input 会直接进相机、不给相册选项，
     只有一个入口时无法二选一，所以必须分开。 */
  .pick-row { display: flex; gap: 10px; margin-bottom: 10px; }
  .pick-btn { flex: 1; text-align: center; padding: 13px 0; border-radius: 8px;
              background: #1d4ed8; color: #fff; font-size: 15px; font-weight: 600;
              cursor: pointer; user-select: none; -webkit-tap-highlight-color: transparent; }
  .pick-btn:active { opacity: .75; }
  .pick-input { display: none; }
  .err { background: #fef2f2; border-left: 3px solid #dc2626; color: #991b1b;
         padding: 10px; border-radius: 6px; font-size: 14px; white-space: pre-wrap; }
  .hidden { display: none; }
  h2 { font-size: 14px; margin: 16px 0 6px; color: #334155; }
  h2:first-child { margin-top: 0; }
</style>
</head>
<body>

<h1>随行上报 · 调试上报</h1>
<div class="mode" id="modeTag">检查中…</div>
<div class="sec" id="secTag"></div>

<div class="card">
  <label>现场照片</label>
  <div class="pick-row">
    <label class="pick-btn" for="fileCam">拍照</label>
    <input type="file" id="fileCam" accept="image/*" capture="environment" class="pick-input">
    <label class="pick-btn" for="fileLib">从相册选</label>
    <input type="file" id="fileLib" accept="image/*" class="pick-input">
  </div>
  <div class="thumb-box">
    <span class="ph" id="thumbPh">未选择照片</span>
    <img id="thumb" alt="预览">
  </div>

  <div class="row">
    <div>
      <label>纬度</label>
      <input type="text" id="lat" placeholder="自动获取">
    </div>
    <div>
      <label>经度</label>
      <input type="text" id="lon" placeholder="自动获取">
    </div>
  </div>

  <label>地点描述（留空则由后端按经纬度自动解析出最近路口）</label>
  <input type="text" id="address" placeholder="点「获取当前定位」自动填入，也可手动改">

  <label>用户补充说明（可选，会进入提示词）</label>
  <textarea id="note" placeholder="如：路灯不亮、井盖缺失"></textarea>

  <button id="btnLoc" class="ghost">获取当前定位</button>
  <button id="btnGo">一键拍照并识别</button>
  <div class="hint" id="status"></div>
</div>

<div id="result" class="hidden">
  <div class="card">
    <h2>识别结果</h2>
    <div id="identify"></div>
  </div>

  <div class="card">
    <h2>处置依据</h2>
    <div id="basis"></div>
  </div>

  <div class="card">
    <h2>生成的上报文本</h2>
    <div class="text-box" id="reportText"></div>
    <button id="btnSubmit" class="green">提交至市政维修受理平台</button>
  </div>

  <div class="card">
    <h2>要素校验 / 性能</h2>
    <div id="meta"></div>
  </div>

  <div class="card hidden" id="feedbackCard">
    <h2>受理反馈</h2>
    <div id="feedback"></div>
  </div>
</div>

<script>
const $ = id => document.getElementById(id);
let currentReportId = null;

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g,
    c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const kv = (k, v, cls) =>
  `<div class="kv"><span class="k">${esc(k)}</span><span class="v ${cls || ""}">${v}</span></div>`;

// ---- 健康检查，显示当前是 mock 还是 live ----
fetch("/api/health").then(r => r.json()).then(d => {
  const live = String(d.mode).startsWith("live");
  $("modeTag").textContent = d.mode + " · 知识库 " + d.issues_loaded + " 条";
  $("modeTag").className = "mode" + (live ? " live" : "");
}).catch(() => { $("modeTag").textContent = "后端未连接"; });

// ---- 安全上下文提示 ----
// 手机浏览器只在安全上下文（https:// 或 localhost）里提供 navigator.geolocation。
// 用 http://局域网IP 打开时浏览器直接拒绝，连权限询问框都不弹——现场看起来
// 就是"点定位没反应"。把真实状态显示出来，省得靠猜。
(function showSecureContext() {
  // 逐层判断而不是直接读属性：typeof 只保护标识符本身，不保护属性访问，
  // 写成 typeof window.isSecureContext 在 window 不存在时会直接抛 ReferenceError。
  const win = typeof window !== "undefined" ? window : null;
  const loc = typeof location !== "undefined" ? location : null;
  if (!loc) return;   // 无 location 的环境（如单元测试桩）不显示，也不报错

  // isSecureContext 是浏览器给的权威判断；老浏览器没有就按协议推断
  const secure = win && typeof win.isSecureContext === "boolean"
    ? win.isSecureContext
    : (loc.protocol === "https:" || loc.hostname === "localhost");

  const tag = $("secTag");
  if (secure) {
    tag.className = "sec ok";
    tag.textContent = loc.protocol + " · 安全上下文，可用自动定位";
  } else {
    tag.className = "sec bad";
    tag.textContent = loc.protocol + " · 非安全上下文，浏览器禁用定位"
      + "（改用 https 打开，或直接在下面的地点描述里手写地址）";
  }
})();

// ---- 图片预览 ----
// 拍照与相册两个 input 共用一个预览。pickedFile 是唯一真相——
// 提交时只认它，不再去问某个 input，否则会出现"页面预览的是相册那张、
// 实际提交的是上一次拍的那张"。
let pickedFile = null;

function onPick(e) {
  const f = e.target.files[0];
  if (!f) return;
  pickedFile = f;
  // 清掉另一个 input，保证选中的是最后一次操作的那张
  const other = e.target.id === "fileCam" ? $("fileLib") : $("fileCam");
  other.value = "";
  const img = $("thumb");
  img.src = URL.createObjectURL(f);
  img.style.display = "block";
  // 占位文字只是框内的提示，框本身始终占着同样高度，页面不会因选图而跳动
  $("thumbPh").style.display = "none";
  $("status").textContent = "";
}

$("fileCam").onchange = onPick;
$("fileLib").onchange = onPick;

// ---- 定位 ----
// 浏览器 navigator.geolocation 给的是 WGS-84，高德要 GCJ-02，
// 差几百米。所以这里标 coord=wgs84，由服务端转换——
// 小程序 wx.getLocation(type:'gcj02') 则本来就是对的，标 gcj02。
let coordSystem = "gcj02";

$("btnLoc").onclick = () => {
  if (!navigator.geolocation) { $("status").textContent = "浏览器不支持定位"; return; }
  $("status").textContent = "定位中…";
  navigator.geolocation.getCurrentPosition(p => {
    $("lat").value = p.coords.latitude.toFixed(6);
    $("lon").value = p.coords.longitude.toFixed(6);
    coordSystem = "wgs84";
    $("status").textContent = "定位成功，精度约 " + Math.round(p.coords.accuracy) + " 米，正在解析地址…";
    resolveAddress(p.coords.latitude, p.coords.longitude);
  }, err => {
    // 手机浏览器只在安全上下文（HTTPS 或 localhost）下给定位。
    // 用 http://局域网IP 打开时必然失败，且报错文案很含糊，这里直接说清楚原因，
    // 免得以为是自己点错了。
    $("status").textContent = location.protocol === "https:" || location.hostname === "localhost"
      ? "定位失败：" + err.message + "（可手动填写地点描述）"
      : "当前是 http:// 打开，浏览器不允许取定位。改用 https 访问本页，"
        + "或直接在下面的地点描述里手写地址。";
  }, { enableHighAccuracy: true, timeout: 8000 });
};

// 反查地址与最近路口，填进地址框让人确认/修改
async function resolveAddress(lat, lon) {
  try {
    const url = "/api/geocode/reverse?latitude=" + lat + "&longitude=" + lon + "&coord=" + coordSystem;
    const data = await (await fetch(url)).json();
    if (data.location && data.location.nearest_intersection) {
      $("address").value = data.display || data.location.nearest_intersection;
      $("status").innerHTML = "已定位到路口：<b>" + esc(data.location.nearest_intersection) + "</b>"
        + (data.location.intersection_distance ? "（约 " + Math.round(data.location.intersection_distance) + " 米）" : "");
      return;
    }
    if (data.display) {
      $("address").value = data.display;
      $("status").textContent = "已解析地址：" + data.display;
      return;
    }
    $("status").textContent = "定位成功，但未解析出地址（" + (data.message || "无结果") + "）";
  } catch (e) {
    // 地址解析失败不影响上报：坐标已经拿到了，照样能提交
    $("status").textContent = "定位成功，地址解析失败（不影响上报）";
  }
}

// ---- 主流程 ----
$("btnGo").onclick = async () => {
  const f = pickedFile;
  if (!f) { $("status").textContent = "请先拍照或从相册选一张现场照片"; return; }

  const fd = new FormData();
  fd.append("image", f);
  if ($("lat").value) fd.append("latitude", $("lat").value);
  if ($("lon").value) fd.append("longitude", $("lon").value);
  if ($("address").value) fd.append("address", $("address").value);
  fd.append("coord", coordSystem);
  fd.append("trigger", "manual");
  if ($("note").value) fd.append("note", $("note").value);
  fd.append("captured_at", new Date().toISOString());
  fd.append("device", navigator.userAgent.slice(0, 80));

  $("btnGo").disabled = true;
  $("status").textContent = "识别中…（多模态大模型推理）";
  const t0 = performance.now();

  try {
    const resp = await fetch("/api/report/analyze", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || data.message || ("HTTP " + resp.status));
    render(data.report, Math.round(performance.now() - t0));
    $("status").textContent = "";
  } catch (e) {
    $("status").innerHTML = '<div class="err">' + esc(e.message) + "</div>";
  } finally {
    $("btnGo").disabled = false;
  }
};

function render(r, wallMs) {
  currentReportId = r.report_id;
  $("result").classList.remove("hidden");
  $("feedbackCard").classList.add("hidden");

  const llm = r.llm;
  const ev = llm.evidence;

  // --- 识别结果 ---
  let h = "";
  h += kv("是否识别到问题",
    llm.is_issue ? '<span class="ok">是</span>' : '<span class="bad">否</span>');
  h += kv("综合置信度", (llm.overall_confidence * 100).toFixed(0) + "%",
    llm.overall_confidence >= 0.7 ? "ok" : "warn");

  if (llm.issues.length) {
    h += '<h2>识别到的问题</h2>';
    llm.issues.forEach(b => {
      h += kv(b.issue_id + " " + b.issue_name,
        (b.confidence * 100).toFixed(0) + "% · " + b.severity);
      h += '<div class="hint" style="margin:0 0 8px">' + esc(b.reason) + "</div>";
    });
  } else {
    h += '<div class="hint">模型未识别到可上报的设施/道路问题。</div>';
  }

  h += "<h2>画面要素</h2>";
  h += kv("设施类型", esc(ev.facility_type));
  h += kv("设施编号", ev.facility_id ? esc(ev.facility_id) : '<span class="warn">未见编号</span>');
  h += kv("设施状态", esc(ev.facility_status),
    ["破损", "缺失", "失灵", "倾倒", "积水"].includes(ev.facility_status) ? "bad" :
    (ev.facility_status === "完好" ? "ok" : "warn"));
  h += kv("场景", esc(ev.scene || "—"));
  h += kv("画面路名", esc(ev.location_hint || "—"));
  const gl = r.location || {};
  if (gl.nearest_intersection) {
    h += kv("定位路口", esc(gl.nearest_intersection),
      gl.geocode_source === "mock" ? "warn" : "ok");
  }
  if (gl.geocode_source === "mock") {
    h += '<div class="hint">⚠ 地点来自内置模拟数据（未配置 AMAP_KEY），不是真实定位结果</div>';
  }

  if (llm.uncertainty.length) {
    h += '<h2>模型自述的不确定点</h2><div class="err">' +
      llm.uncertainty.map(esc).join("<br>") + "</div>";
  }
  $("identify").innerHTML = h;

  // --- 处置依据 ---
  if (llm.basis.length) {
    $("basis").innerHTML = llm.basis.map(b =>
      `<div style="margin-bottom:10px">
         <span class="tag">${esc(b.relation || "依据")}</span>
         <strong>${esc(b.source)}${esc(b.clause)}</strong>
         <div class="hint" style="margin-top:4px">${esc(b.text)}</div>
       </div>`).join("");
  } else {
    $("basis").innerHTML = '<div class="hint">未引用处置依据（模型未匹配到知识库条款）</div>';
  }

  // --- 上报文本 ---
  $("reportText").textContent = r.report_text || "（空）";

  // --- 要素校验与性能 ---
  const ec = r.element_check;
  let m = "";
  const items = [
    ["时间", ec.time], ["地点", ec.location], ["问题描述", ec.issue],
    ["问题对象", ec.subject], ["处置依据", ec.basis]
  ];
  // 完整率从 items 现算，**不要取 ec.score / ec.is_complete**。
  // 那两个是 ElementCheck 的 @property，pydantic v2 默认不序列化 @property，
  // 前端拿到的是 undefined：score 会算成 "NaN%"，is_complete 恒为假，
  // 于是全要素通过时反而显示"NaN% 有缺项"——五个标签全打 ✓，旁边写着有缺项。
  // 从 items 现算还顺带保证了分子分母同源，以后加要素不会漏改。
  const passed = items.filter(([, v]) => v).length;
  const complete = passed === items.length;
  m += "<h2>上报要素完整性</h2>";
  m += kv("完整率",
    Math.round(passed / items.length * 100) + "%" +
    (complete ? ' <span class="ok">齐全</span>' : ' <span class="bad">有缺项</span>'),
    complete ? "ok" : "bad");
  m += '<div style="margin:6px 0">' + items.map(([k, v]) =>
    `<span class="tag" style="background:${v ? "#dcfce7" : "#fee2e2"};color:${v ? "#166534" : "#991b1b"}">
      ${v ? "✓" : "✗"} ${k}</span>`).join("") + "</div>";

  m += "<h2>性能（后端计时）</h2>";
  m += kv("端到端时延", r.latency_ms + " ms",
    r.latency_ms <= 5000 ? "ok" : "bad");
  Object.entries(r.latency_breakdown || {}).forEach(([k, v]) =>
    m += kv("├ " + k, v + " ms"));
  m += kv("浏览器观测", wallMs + " ms");
  m += kv("运行模式 / 模型", esc(r.mode) + " / " + esc(r.model_name || "—"));
  m += kv("上报单号", '<span style="font-family:monospace">' + esc(r.report_id) + "</span>");
  $("meta").innerHTML = m;
}

// ---- 提交 ----
$("btnSubmit").onclick = async () => {
  if (!currentReportId) return;
  $("btnSubmit").disabled = true;
  $("btnSubmit").textContent = "提交中…";
  try {
    const resp = await fetch("/api/report/" + currentReportId + "/submit", { method: "POST" });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || ("HTTP " + resp.status));
    const fb = data.report.accept_feedback;
    $("feedbackCard").classList.remove("hidden");
    $("feedback").innerHTML =
      kv("受理状态", esc(fb.status),
         fb.status === "已退回" ? "bad" : (fb.status === "已受理" ? "ok" : "warn")) +
      kv("工单号", '<span style="font-family:monospace">' + esc(fb.order_no) + "</span>") +
      kv("受理方", esc(fb.reviewer)) +
      (fb.reject_reason ? kv("退回原因", esc(fb.reject_reason), "bad") : "") +
      '<div class="text-box" style="border-left-color:' +
        (fb.status === "已退回" ? "#dc2626" : "#16a34a") + '">' + esc(fb.message) + "</div>";
  } catch (e) {
    $("feedbackCard").classList.remove("hidden");
    $("feedback").innerHTML = '<div class="err">' + esc(e.message) + "</div>";
  } finally {
    $("btnSubmit").disabled = false;
    $("btnSubmit").textContent = "提交至市政维修受理平台";
  }
};
</script>
</body>
</html>
"""
