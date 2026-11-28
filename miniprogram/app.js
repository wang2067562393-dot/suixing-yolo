const api = require('./utils/api');

App({
  globalData: {
    /** 后端健康信息，首页据此提示当前是离线样例还是真实大模型 */
    backend: null,
    /** 最近一次识别结果，供结果页读取（避免超长 JSON 走 URL 传参） */
    lastReport: null,
    /** 缓存的定位，避免每次取证都重新等待定位 */
    cachedLocation: null,
    locationCachedAt: 0,
    /** 正在进行的逆地理编码请求，避免同一位置重复发起 */
    enriching: null,
  },

  onLaunch() {
    this.checkBackend();
  },

  /** 由页面覆盖：地址补全后回调，用于刷新地点提示条。 */
  onLocationEnriched: null,

  /** 探测后端。失败不阻塞使用，首页会显示离线提示。 */
  checkBackend() {
    return api
      .health()
      .then(data => {
        this.globalData.backend = data;
        return data;
      })
      .catch(() => {
        this.globalData.backend = null;
        return null;
      });
  },

  /**
   * 取定位。60 秒内复用缓存——连续上报时，
   * 每次都等 GPS 冷启动会让"一键上报"变成"等三秒上报"。
   *
   * 这里**只返回经纬度就立即 resolve**，不带地址。
   * 地址由 enrichLocation 在后台补——取证的路径上不能插入任何一次网络等待，
   * 而地址只是给人看的，晚半秒出现没有任何问题。
   */
  getLocation({ maxAgeMs = 60000 } = {}) {
    const g = this.globalData;
    if (g.cachedLocation && Date.now() - g.locationCachedAt < maxAgeMs) {
      return Promise.resolve(g.cachedLocation);
    }

    return new Promise(resolve => {
      wx.getLocation({
        type: 'gcj02',
        isHighAccuracy: true,
        highAccuracyExpireTime: 4000,
        success: res => {
          const loc = {
            latitude: res.latitude,
            longitude: res.longitude,
            accuracy: res.accuracy,
            coord: 'gcj02', // 与高德一致，服务端无需转换
            address: '',
            intersection: '',
            geocodeSource: 'none',
          };
          g.cachedLocation = loc;
          g.locationCachedAt = Date.now();
          resolve(loc);
        },
        // 定位失败不阻断取证——宁可少一个要素，也不能让用户拍完了提交不了
        fail: () => resolve(null),
      });
    });
  },

  /**
   * 后台补全地址与最近路口（"XX路与YY路交叉口"）。
   *
   * 不阻塞拍照。结果写回缓存里的同一个对象，并触发 onLocationEnriched 回调，
   * 让已经渲染出来的页面把地点提示条更新一下。
   *
   * 注意：即使这一步整个失败，上报文本里的地点仍然是准的——
   * 后端在生成上报单时会自己再查一次高德。这里只是为了让人在拍照前
   * 就看到"定位到了哪个路口"。
   */
  enrichLocation(loc) {
    const g = this.globalData;
    if (!loc || loc.latitude == null) return Promise.resolve(null);
    // 已经查过了就不重复请求
    if (loc.geocodeSource && loc.geocodeSource !== 'none') {
      return Promise.resolve(loc);
    }
    if (g.enriching) return g.enriching;

    g.enriching = api
      .reverseGeocode(loc.latitude, loc.longitude, loc.coord || 'gcj02')
      .then(body => {
        if (body && body.location) {
          loc.address = body.location.address || '';
          loc.intersection = body.location.nearest_intersection || '';
          loc.geocodeSource = body.location.geocode_source || 'none';
          loc.display = body.display || '';
        }
        if (typeof this.onLocationEnriched === 'function') {
          this.onLocationEnriched(loc);
        }
        return loc;
      })
      .catch(() => loc)
      .then(result => {
        g.enriching = null;
        return result;
      });

    return g.enriching;
  },
});
