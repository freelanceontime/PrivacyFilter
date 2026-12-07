'use strict';

globalThis.PrivacyChatOrigins = {
  local: 'http://127.0.0.1:8787',
  defaultLanIp: '192.168.1.123',
  lan(ip) {
    return `http://${ip || this.defaultLanIp}:8787`;
  },
  async allows(origin) {
    if (origin === this.local) return true;
    const {lanIp} = await chrome.storage.local.get('lanIp');
    return origin === this.lan(lanIp);
  }
};
