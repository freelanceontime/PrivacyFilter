'use strict';

chrome.storage.local.get('lanIp').then(({lanIp}) => {
  document.getElementById('lan-link').href = globalThis.PrivacyChatOrigins.lan(lanIp);
});
