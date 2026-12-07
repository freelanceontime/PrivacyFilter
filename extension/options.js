'use strict';

const origins = globalThis.PrivacyChatOrigins;
const form = document.getElementById('lan-settings');
const input = document.getElementById('lan-ip');
const save = document.getElementById('save');
const status = document.getElementById('status');
const scriptId = 'privacy-chat-configured-lan';
const match = ip => `http://${ip}/*`;

function isPrivateIpv4(ip) {
  const octets = ip.split('.');
  if (octets.length !== 4 || octets.some(octet => !/^(0|[1-9]\d{0,2})$/.test(octet) || Number(octet) > 255)) {
    return false;
  }
  const [first, second] = octets.map(Number);
  return first === 10 || (first === 172 && second >= 16 && second <= 31) || (first === 192 && second === 168);
}

let savedIp;
chrome.storage.local.get('lanIp').then(({lanIp}) => {
  savedIp = lanIp || origins.defaultLanIp;
  input.value = savedIp;
  save.disabled = false;
}).catch(error => { status.textContent = error.message; });

form.addEventListener('submit', async event => {
  event.preventDefault();
  const ip = input.value.trim();
  if (!isPrivateIpv4(ip)) {
    status.textContent = 'Enter a private IPv4 address, such as 192.168.1.123.';
    return;
  }

  save.disabled = true;
  try {
    const useDefault = ip === origins.defaultLanIp;
    // Chrome requires this request to start inside the submit gesture.
    if (!useDefault && !await chrome.permissions.request({origins: [match(ip)]})) {
      status.textContent = 'Allow access to the server IP to save it.';
      return;
    }
    const [existing] = await chrome.scripting.getRegisteredContentScripts({ids: [scriptId]});
    if (useDefault) {
      if (existing) await chrome.scripting.unregisterContentScripts({ids: [scriptId]});
    } else {
      const script = {id: scriptId, matches: [match(ip)], js: ['app-origins.js', 'local.js'],
                      runAt: 'document_start'};
      if (existing) await chrome.scripting.updateContentScripts([script]);
      else await chrome.scripting.registerContentScripts([script]);
    }
    await chrome.storage.local.set({lanIp: ip});
    if (savedIp !== ip && savedIp !== origins.defaultLanIp) {
      await chrome.permissions.remove({origins: [match(savedIp)]});
    }
    savedIp = ip;
    status.textContent = `Saved. Open or reload ${origins.lan(ip)}.`;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    save.disabled = false;
  }
});
