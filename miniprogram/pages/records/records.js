/**
 * 上报记录页。
 * 顶部展示本机累计统计，列表可点进详情。
 */

const api = require('../../utils/api');
const config = require('../../utils/config');

Page({
  data: {
    loading: true,
    items: [],
    error: '',
    stats: null,
  },

  onShow() {
    this.load();
  },

  onPullDownRefresh() {
    this.load().then(() => wx.stopPullDownRefresh());
  },

  load() {
    this.setData({ error: '' });
    return api
      .listReports(50)
      .then(data => {
        const items = (data.items || []).map(item => ({
          ...item,
          // 后端返回的是相对路径，列表要拼完整地址
          imageFullUrl: item.image_url ? `${config.BASE_URL}${item.image_url}` : '',
          timeText: this.formatTime(item.created_at),
          statusClass:
            item.status === 'accepted'
              ? 'ok'
              : item.status === 'rejected'
              ? 'bad'
              : 'warn',
          statusText:
            item.status === 'accepted'
              ? '已受理'
              : item.status === 'rejected'
              ? '已退回'
              : '待提交',
          confidencePercent: Math.round((item.confidence || 0) * 100),
        }));

        this.setData({
          loading: false,
          items,
          stats: items.length
            ? {
                total: items.length,
                accepted: items.filter(i => i.status === 'accepted').length,
                avgLatency: Math.round(
                  items.reduce((sum, i) => sum + (i.latency_ms || 0), 0) / items.length
                ),
              }
            : null,
        });
      })
      .catch(err => {
        this.setData({ loading: false, error: err.message || '加载失败' });
      });
  },

  /** ISO 时间 → 相对时间，列表里比绝对时间更好读 */
  formatTime(iso) {
    if (!iso) return '';
    const t = new Date(iso.replace(/-/g, '/').replace('T', ' ').split('.')[0]);
    if (isNaN(t.getTime())) return iso;

    const diff = Date.now() - t.getTime();
    const min = Math.floor(diff / 60000);
    if (min < 1) return '刚刚';
    if (min < 60) return `${min} 分钟前`;
    const hour = Math.floor(min / 60);
    if (hour < 24) return `${hour} 小时前`;
    const day = Math.floor(hour / 24);
    if (day < 30) return `${day} 天前`;

    const pad = n => String(n).padStart(2, '0');
    return `${t.getFullYear()}-${pad(t.getMonth() + 1)}-${pad(t.getDate())}`;
  },

  onTapItem(e) {
    const id = e.currentTarget.dataset.id;
    wx.navigateTo({ url: `/pages/result/result?id=${id}` });
  },

  onTapRetry() {
    this.setData({ loading: true });
    this.load();
  },
});
