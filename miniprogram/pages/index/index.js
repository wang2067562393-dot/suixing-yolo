/**
 * 上报主页。
 *
 * 简化为「普通拍照上报」：打开相机 → 把问题设施/路段框进取景区 → 拍照 →
 * 自动上传识别 → 结果页确认后提交。不再保留摇一摇 / 语音 / 车把按键等
 * 免看屏交互，交互路径与普通随手拍一致，降低使用门槛。
 */

const api = require('../../utils/api');

Page({
  data: {
    cameraReady: false,
    cameraAuthorized: false,
    busy: false,
    statusText: '',
    statusType: '', // '' | 'error' | 'info'

    // 定位
    location: null,
    locationText: '定位中…',

    // 后端状态
    backendMode: '',
    backendOnline: false,
  },

  onLoad() {
    this.initBackend();
    this.initLocation();
  },

  onShow() {
    // 从结果页返回时清掉上一次的提示与忙碌态
    this.setData({ busy: false, statusText: '', statusType: '' });
  },

  // ------------------------------------------------------------------ 后端
  initBackend() {
    api
      .health()
      .then(data => {
        this.setData({
          backendOnline: true,
          backendMode: data.mode,
        });
      })
      .catch(() => {
        this.setData({
          backendOnline: false,
          statusText: '无法连接后端服务，请检查 utils/config.js 中的 BASE_URL 与 Wi-Fi',
          statusType: 'error',
        });
      });
  },

  // ------------------------------------------------------------------ 定位
  initLocation() {
    const app = getApp();

    // 地址是后台补的，回来时人已经在取景了。这里只刷新提示条文字，
    // 不做任何弹窗或震动——不该被打断。
    app.onLocationEnriched = loc => {
      if (this.data.location !== loc) return; // 已经重新定位过了，丢弃这次结果
      this.applyLocationText(loc);
    };

    return app.getLocation().then(loc => {
      this.setData({ location: loc });
      this.applyLocationText(loc);
      // 不 await：拍照路径上不能插入任何一次网络等待
      app.enrichLocation(loc);
      return loc;
    });
  },

  /** 把定位对象渲染成一行提示文字。 */
  applyLocationText(loc) {
    if (!loc) {
      this.setData({ locationText: '未获取到定位，可手动填写地点' });
      return;
    }

    // 离线样例数据必须标出来，不能让人误以为是真实定位
    const mockTag = loc.geocodeSource === 'mock' ? '（模拟）' : '';

    if (loc.intersection) {
      this.setData({ locationText: `已定位${mockTag}：${loc.intersection}` });
      return;
    }
    if (loc.address) {
      this.setData({ locationText: `已定位${mockTag}：${loc.address}` });
      return;
    }
    this.setData({
      locationText: `已定位（精度约 ${Math.round(loc.accuracy || 0)} 米）`,
    });
  },

  onTapRefreshLocation() {
    getApp().globalData.cachedLocation = null;
    this.setData({ locationText: '定位中…' });
    this.initLocation();
  },

  // ------------------------------------------------------------------ 相机
  onCameraReady() {
    this.setData({ cameraReady: true });
  },

  onCameraError() {
    this.setData({
      cameraAuthorized: false,
      statusText: '相机不可用，可点击下方「从相册选择」',
      statusType: 'info',
    });
  },

  /** 拍照上报 */
  onTapCapture() {
    if (this.data.busy) return;

    if (!this.data.cameraReady) {
      this.setStatus('相机尚未就绪，请稍候或改用相册选择', 'info');
      return;
    }

    this.setData({ busy: true });
    this.setStatus('正在拍照…', 'info');

    wx.createCameraContext().takePhoto({
      quality: 'high',
      success: res => this.process(res.tempImagePath),
      fail: () => {
        this.setData({ busy: false });
        this.setStatus('拍照失败，请重试或改用相册选择', 'error');
      },
    });
  },

  /** 相册兜底：没有相机权限或想用已有照片时 */
  onChooseFromAlbum() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      sizeType: ['compressed'],
      success: res => {
        const file = res.tempFiles[0];
        this.process(file.tempFilePath);
      },
    });
  },

  /** 上传并识别，成功后跳转结果页 */
  process(filePath) {
    this.setData({ busy: true });
    this.setStatus('AI 识别中…（多模态大模型推理）', 'info');

    const app = getApp();
    const location = this.data.location;

    api
      .analyze(filePath, {
        location,
        trigger: 'manual',
        capturedAt: new Date().toISOString(),
        note: '',
        device: `${wx.getSystemInfoSync().brand} ${wx.getSystemInfoSync().model}`,
      })
      .then(data => {
        this.setData({ busy: false, statusText: '', statusType: '' });
        app.globalData.lastReport = data.report;
        wx.navigateTo({
          url: `/pages/result/result?id=${data.report.report_id}`,
        });
      })
      .catch(err => {
        this.setData({ busy: false });
        this.setStatus(err.message || '识别失败，请重试', 'error');
        // 定位缓存可能过期，下次取证前重新取
        app.globalData.cachedLocation = null;
      });
  },

  setStatus(text, type) {
    this.setData({ statusText: text, statusType: type || '' });
  },
});
