/**
 * 后端接口封装。
 *
 * 所有网络错误统一转成带中文 message 的 Error，页面层只管 try/catch，
 * 不用再判断 errMsg 里那一长串英文。
 */

const config = require('./config');

/** 把后端返回体归一化成 { ok, message, report }。 */
function unwrap(res) {
  const { statusCode, data } = res;
  if (statusCode >= 200 && statusCode < 300) {
    return data;
  }
  const msg =
    (data && (data.detail || data.message)) || `请求失败（HTTP ${statusCode}）`;
  const err = new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  err.statusCode = statusCode;
  throw err;
}

/** 健康检查，用于首页显示当前是离线样例还是真实大模型。 */
function health() {
  return new Promise((resolve, reject) => {
    wx.request({
      url: `${config.BASE_URL}/api/health`,
      method: 'GET',
      timeout: config.TIMEOUT,
      success: res => {
        try {
          resolve(unwrap(res));
        } catch (e) {
          reject(e);
        }
      },
      fail: () => reject(new Error('无法连接后端服务，请检查 BASE_URL 与 Wi-Fi')),
    });
  });
}

/**
 * 上传取证图片并触发识别。
 *
 * @param {string} filePath 本地图片路径
 * @param {object} payload  { location, trigger, device, capturedAt, note }
 * @returns {Promise<{report: object}>}
 */
function analyze(filePath, payload = {}) {
  const formData = { trigger: payload.trigger || 'manual' };

  if (payload.location) {
    const { latitude, longitude, address, accuracy, coord } = payload.location;
    if (latitude != null) formData.latitude = String(latitude);
    if (longitude != null) formData.longitude = String(longitude);
    if (address) formData.address = address;
    if (accuracy != null) formData.accuracy = String(accuracy);
    // wx.getLocation 返回的已是 gcj02，与高德一致，服务端无需再做转换
    formData.coord = coord || 'gcj02';
  }
  if (payload.capturedAt) formData.captured_at = payload.capturedAt;
  if (payload.device) formData.device = String(payload.device).slice(0, 80);
  if (payload.note) formData.note = payload.note;

  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url: `${config.BASE_URL}/api/report/analyze`,
      filePath,
      name: 'image',
      formData,
      timeout: config.TIMEOUT,
      success: res => {
        // uploadFile 的 data 是字符串，必须手动 parse
        let body;
        try {
          body = JSON.parse(res.data);
        } catch (e) {
          reject(new Error('后端返回内容无法解析，请确认 BASE_URL 指向随行上报后端'));
          return;
        }
        try {
          resolve(unwrap({ statusCode: res.statusCode, data: body }));
        } catch (e) {
          reject(e);
        }
      },
      fail: () => reject(new Error('图片上传失败，请检查网络与后端地址')),
    });
  });
}

/** 提交上报单至受理平台。 */
function submit(reportId) {
  return new Promise((resolve, reject) => {
    wx.request({
      url: `${config.BASE_URL}/api/report/${reportId}/submit`,
      method: 'POST',
      timeout: config.TIMEOUT,
      success: res => {
        try {
          resolve(unwrap(res));
        } catch (e) {
          reject(e);
        }
      },
      fail: () => reject(new Error('提交失败，请检查网络')),
    });
  });
}

/** 上报单详情（从记录页进入结果页时用）。 */
function getReport(reportId) {
  return new Promise((resolve, reject) => {
    wx.request({
      url: `${config.BASE_URL}/api/report/${reportId}`,
      method: 'GET',
      timeout: config.TIMEOUT,
      success: res => {
        try {
          resolve(unwrap(res));
        } catch (e) {
          reject(e);
        }
      },
      fail: () => reject(new Error('详情加载失败，请检查网络')),
    });
  });
}

/** 上报记录列表。 */
function listReports(limit = 50) {
  return new Promise((resolve, reject) => {
    wx.request({
      url: `${config.BASE_URL}/api/report/list?limit=${limit}`,
      method: 'GET',
      timeout: config.TIMEOUT,
      success: res => {
        try {
          resolve(unwrap(res));
        } catch (e) {
          reject(e);
        }
      },
      fail: () => reject(new Error('记录加载失败，请检查网络')),
    });
  });
}

/**
 * 经纬度反查地址与最近路口。
 *
 * 服务端代查高德，所以高德 key 不需要放进小程序包，
 * 也不受小程序服务器域名白名单限制。
 *
 * 失败一律 resolve(null)：地点提示是锦上添花，不能因为它没查到就挡住取证。
 */
function reverseGeocode(latitude, longitude, coord = 'gcj02') {
  return new Promise(resolve => {
    wx.request({
      url: `${config.BASE_URL}/api/geocode/reverse`,
      method: 'GET',
      data: { latitude, longitude, coord },
      timeout: config.TIMEOUT,
      success: res => {
        const body = res.data;
        if (res.statusCode >= 200 && res.statusCode < 300 && body && body.location) {
          resolve(body);
        } else {
          resolve(null);
        }
      },
      fail: () => resolve(null),
    });
  });
}

/** 问题类型检索（演示 RAG 召回效果）。 */
function searchIssues(query, topK = 5) {
  return new Promise((resolve, reject) => {
    wx.request({
      url: `${config.BASE_URL}/api/issues/search`,
      method: 'GET',
      data: { q: query, top_k: topK },
      timeout: config.TIMEOUT,
      success: res => {
        try {
          resolve(unwrap(res));
        } catch (e) {
          reject(e);
        }
      },
      fail: () => reject(new Error('问题检索失败')),
    });
  });
}

module.exports = {
  health,
  analyze,
  submit,
  getReport,
  listReports,
  reverseGeocode,
  searchIssues,
};
