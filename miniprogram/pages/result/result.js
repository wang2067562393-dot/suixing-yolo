/**
 * 识别结果页。
 *
 * 三件事：把模型判定讲清楚、把上报文本给用户过目、提交并展示受理反馈。
 * 上报文本允许编辑——AI 生成的内容最终要由用户确认，这是责任边界问题，
 * 不是产品取舍。
 */

const api = require('../../utils/api');
const config = require('../../utils/config');

Page({
  data: {
    loading: true,
    report: null,

    // 视图模型
    issues: [],
    basis: [],
    evidenceView: {},
    imageFullUrl: '',
    elementTags: [],
    uncertainty: [],
    latencyRows: [],
    confidencePercent: 0,
    confidenceClass: '',
    latencyClass: '',

    // 上报文本编辑
    editing: false,
    editableText: '',

    // 提交
    submitting: false,
    submitted: false,
    feedback: null,
  },

  onLoad(options) {
    const cached = getApp().globalData.lastReport;
    if (cached && cached.report_id === options.id) {
      this.render(cached);
      return;
    }
    // 从记录页进来时缓存里没有，回后端取
    api
      .getReport(options.id)
      .then(data => this.render(data.report))
      .catch(err => {
        this.setData({ loading: false });
        wx.showToast({ title: err.message, icon: 'none', duration: 3000 });
      });
  },

  // ------------------------------------------------------------------ 渲染
  render(report) {
    const llm = report.llm;
    const ev = llm.evidence;
    const ec = report.element_check;

    const issues = (llm.issues || []).map(b => ({
      id: b.issue_id,
      name: b.issue_name,
      confidencePercent: Math.round(b.confidence * 100),
      severityLabel: { high: '紧急', medium: '一般', low: '轻微' }[b.severity] || '一般',
      severityClass: { high: 'bad', medium: 'warn', low: 'muted' }[b.severity] || 'muted',
      reason: b.reason,
    }));

    const confidencePercent = Math.round((llm.overall_confidence || 0) * 100);
    const confidenceClass =
      confidencePercent >= 70 ? 'ok' : confidencePercent >= 50 ? 'warn' : 'bad';

    const latencyRows = Object.entries(report.latency_breakdown || {}).map(
      ([key, value]) => ({
        label: {
          geocode_ms: '地址解析',
          prompt_build_ms: '提示词组装',
          llm_ms: '大模型推理',
          postprocess_ms: '后处理校验',
          submit_ms: '提交受理',
        }[key] || key,
        value: `${value} ms`,
      })
    );

    this.setData({
      loading: false,
      report,
      // 后端返回的是相对路径，image 组件需要完整地址
      imageFullUrl: report.image_url ? `${config.BASE_URL}${report.image_url}` : '',
      issues,
      basis: llm.basis || [],
      uncertainty: llm.uncertainty || [],
      latencyRows,
      confidencePercent,
      confidenceClass,
      latencyClass: report.latency_ms <= 5000 ? 'ok' : 'bad',
      elementTags: [
        { label: '时间', ok: ec.time },
        { label: '地点', ok: ec.location },
        { label: '问题描述', ok: ec.issue },
        { label: '问题对象', ok: ec.subject },
        { label: '处置依据', ok: ec.basis },
      ],
      editableText: report.report_text || '',
      submitted: report.status === 'accepted' || report.status === 'rejected',
      feedback: report.accept_feedback || null,
      // evidence 单独存一份便于 WXML 绑定
      evidenceView: {
        facilityType: ev.facility_type,
        facilityId: ev.facility_id || '',
        facilityIdVisible: ev.facility_id_visible,
        facilityStatus: ev.facility_status,
        facilityStatusClass:
          ['破损', '缺失', '失灵', '倾倒', '积水'].includes(ev.facility_status)
            ? 'bad'
            : ev.facility_status === '完好'
            ? 'ok'
            : 'warn',
        scene: ev.scene || '—',
        locationHint: ev.location_hint || '—',
        // 逆地理编码自动识别出的路口。空则不渲染这一行
        intersection: (report.location && report.location.nearest_intersection) || '',
      },
    });
  },

  // ------------------------------------------------------------ 文本编辑
  onTapEdit() {
    this.setData({ editing: true });
  },

  onTextInput(e) {
    this.setData({ editableText: e.detail.value });
  },

  onSaveText() {
    const text = (this.data.editableText || '').trim();
    if (text.length < 20) {
      wx.showToast({ title: '上报文本过短', icon: 'none' });
      return;
    }
    this.setData({
      editing: false,
      'report.report_text': text,
    });
    getApp().globalData.lastReport = this.data.report;
    wx.showToast({ title: '已保存修改', icon: 'success' });
  },

  onCancelEdit() {
    this.setData({
      editing: false,
      editableText: this.data.report.report_text,
    });
  },

  onCopyText() {
    wx.setClipboardData({
      data: this.data.report.report_text,
      success: () => wx.showToast({ title: '已复制', icon: 'success' }),
    });
  },

  // ---------------------------------------------------------------- 提交
  onSubmit() {
    if (this.data.submitting || this.data.submitted) return;

    this.setData({ submitting: true });
    api
      .submit(this.data.report.report_id)
      .then(data => {
        const report = data.report;
        this.setData({
          submitting: false,
          submitted: true,
          feedback: report.accept_feedback,
          'report.status': report.status,
        });
        getApp().globalData.lastReport = report;

        // 退回时用弹窗而非 toast——退回原因是用户需要读的内容，toast 一闪而过
        if (report.accept_feedback && !report.accept_feedback.accepted) {
          wx.showModal({
            title: '上报未通过受理',
            content: report.accept_feedback.message,
            showCancel: false,
            confirmText: '我知道了',
          });
        }
      })
      .catch(err => {
        this.setData({ submitting: false });
        wx.showToast({ title: err.message, icon: 'none', duration: 3000 });
      });
  },

  onBackHome() {
    wx.switchTab({ url: '/pages/index/index' });
  },

  onPreviewImage() {
    const url = this.data.imageFullUrl;
    if (!url) return;
    wx.previewImage({ urls: [url] });
  },
});
