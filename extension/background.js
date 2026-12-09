'use strict';
importScripts('providers.js', 'app-origins.js');
const P = globalThis.PrivacyChatProviders;
const origins = globalThis.PrivacyChatOrigins;
const PREFIX = 'job:';
// One remembered tab per provider, so switching services does not discard the
// tab the other one was using.
const companionKey = id => 'companion-tab:' + id;
const launching = new Set();
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
// A final reply or error must reach the local page. The page's content script
// can be momentarily unavailable (a tab still settling after ChatGPT was pulled
// to the foreground), so retry a delivery that carries an outcome.
const sendLocal = async (tabId, message) => {
  const attempts = (message.type === 'reply' || message.type === 'error') ? 5 : 1;
  for (let i = 0; i < attempts; i++) {
    try { await chrome.tabs.sendMessage(tabId, message); return true; }
    catch { if (i < attempts - 1) await delay(400); }
  }
  return false;
};
const jobKey = id => PREFIX + id;
const providerOf = tab => P.providerForUrl(tab?.url);
const tabsFor = provider => chrome.tabs.query({url: provider.origins});
async function selectChatTab(provider) {
  const key = companionKey(provider.id);
  const saved = (await chrome.storage.session.get(key))[key];
  if (Number.isInteger(saved)) {
    const tab = await chrome.tabs.get(saved).catch(() => null);
    if (providerOf(tab)?.id === provider.id) {
      const state = await chrome.tabs.sendMessage(tab.id,{type:'inspect'}).catch(() => null);
      if (state?.fresh) return {tab,probe:true};
      // A payload this companion left in the composer is not a reason to give
      // up on the tab, and navigating does NOT shed it: ChatGPT saves the
      // composer and restores it into the freshly loaded page, so the tab comes
      // back no fresher and the job then refuses it for holding a draft — for
      // every send after, since nothing ever clears it. Clear our own first.
      if (state?.ownDraft) {
        const cleared = await chrome.tabs.sendMessage(tab.id,{type:'clear-own-draft'}).catch(() => null);
        if (cleared?.ok) return {tab,probe:true};
      }
      await chrome.tabs.update(tab.id,{url:provider.newChat,active:false});
      return {tab,probe:false};
    }
  }
  const tabs = await tabsFor(provider);
  for (const tab of tabs.sort((a,b) => Number(a.active) - Number(b.active))) {
    const state = await chrome.tabs.sendMessage(tab.id,{type:'inspect'}).catch(() => null);
    if (state?.ready && state.fresh) {
      await chrome.storage.session.set({[key]:tab.id});
      return {tab,probe:true};
    }
    // Recover a filtered payload left in an otherwise empty composer by an
    // older companion version. Never clear an arbitrary user draft.
    if (state?.ready && state.ownDraft) {
      const cleared = await chrome.tabs.sendMessage(tab.id,{type:'clear-own-draft'}).catch(() => null);
      if (cleared?.ok) {
        await chrome.storage.session.set({[key]:tab.id});
        return {tab,probe:true};
      }
    }
  }
  // If every open tab for this service holds a conversation, reuse one by
  // navigating it to a fresh composer instead of adding another tab.
  if (tabs.length) {
    const tab = tabs.sort((a,b) => Number(a.active) - Number(b.active))[0];
    await chrome.storage.session.set({[key]:tab.id});
    await chrome.tabs.update(tab.id,{url:provider.newChat,active:false});
    return {tab,probe:false};
  }
  const tab = await chrome.tabs.create({url:provider.newChat,active:false});
  await chrome.storage.session.set({[key]:tab.id});
  return {tab,probe:false};
}
async function finish(id, message) {
  const key = jobKey(id); const job = (await chrome.storage.session.get(key))[key];
  if (!job) return;
  await restoreTab(job);
  if (!await sendLocal(job.localTab, {...message,id})) {
    throw new Error('The Privacy Chat tab did not acknowledge the completed response.');
  }
  await chrome.storage.session.remove(key);
  await chrome.alarms.clear(key);
  // Leave the chat tab available for inspection; never close a user's tab.
}
// A composer only exists once the account is signed in, so its presence is the
// honest signal for "this service is ready", not merely an open tab. Reported
// per provider so the page can show the state of the one that is selected.
async function chatStatus() {
  const providers = {};
  for (const provider of P.PROVIDERS) {
    const tabs = await tabsFor(provider);
    let signedIn = false;
    let capabilities = null;
    for (const tab of tabs) {
      const state = await chrome.tabs.sendMessage(tab.id,{type:'inspect'}).catch(() => null);
      if (state?.ready) signedIn = true;
      // A read-only structural probe from whichever tab answers, for the
      // startup advisory. It stays null when no tab for this service is open,
      // which the page reports as "not checked" rather than as a problem.
      if (!capabilities) {
        capabilities = await chrome.tabs.sendMessage(tab.id,{type:'capabilities'}).catch(() => null);
      }
      if (signedIn && capabilities) break;
    }
    providers[provider.id] = {tabs:tabs.length, signedIn, capabilities};
  }
  return {providers, version:chrome.runtime.getManifest().version,
    known:P.PROVIDERS.map(({id, label, newChat}) => ({id, label, newChat}))};
}
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  (async () => {
    if (sender.frameId === 0 && sender.origin?.startsWith('http://') && await origins.allows(sender.origin)) {
      if (message.type === 'status') return await chatStatus();
      if (typeof message.id !== 'string' || !/^[A-Za-z0-9_-]{20,80}$/.test(message.id)) throw new Error('Invalid message identifier.');
      if (message.type === 'cancel') {
        const key = jobKey(message.id); const job = (await chrome.storage.session.get(key))[key];
        if (job?.localTab === sender.tab.id) {
          const label = P.providerById(job.provider)?.label || 'the chat service';
          await chrome.tabs.sendMessage(job.chatTab, {type:'cancel',id:message.id}).catch(() => {});
          await finish(message.id,{type:'error',message:`Message cancelled. Anything already submitted remains in ${label}.`});
        }
        return;
      }
      if (message.type !== 'send' || typeof message.text !== 'string' || message.text.length > 100000) throw new Error('Invalid filtered message.');
      const provider = P.providerById(message.provider) || P.providerById(P.DEFAULT_ID);
      if (!provider) throw new Error('Unknown chat service.');
      const key = jobKey(message.id);
      if ((await chrome.storage.session.get(key))[key]) return;
      // The payload contains its redacted history, so reuse an existing empty
      // composer whenever one is already open.
      const selected = await selectChatTab(provider);
      const tab = selected.tab;
      await chrome.storage.session.set({[key]:{id:message.id,provider:provider.id,localTab:sender.tab.id,chatTab:tab.id,text:message.text,started:Date.now(),launched:false}});
      await chrome.alarms.create(key,{when:Date.now()+5*60*1000});
      await sendLocal(sender.tab.id,{type:'progress',id:message.id,message:`Opening a fresh ${provider.label} conversation…`});
      if (selected.probe) await chrome.tabs.sendMessage(tab.id,{type:'probe'}).catch(() => {});
      // A reloaded tab announces itself, but that can happen before this job is
      // stored, so keep nudging the tab until the job is actually launched.
      else nudge(tab.id,key);
    } else if (providerOf(sender.tab) && sender.frameId === 0) {
      if (message.type === 'chat-ready') { await launch(sender.tab.id); return; }
      if (message.type === 'wake') { await wake(sender.tab.id); return; }
      const job = (await chrome.storage.session.get(jobKey(message.id)))[jobKey(message.id)];
      if (!job || job.chatTab !== sender.tab.id) return;
      // Diagnostics are structural only; keep them small and optional.
      const debug = typeof message.debug === 'string' && message.debug.length <= 8000 ? message.debug : undefined;
      if (message.type === 'reply' && typeof message.text === 'string' && message.text.length <= 200000) await finish(message.id,{type:'reply',text:message.text,debug});
      if (message.type === 'error') await finish(message.id,{type:'error',message:message.message,
                                                             local:message.local === true,debug});
      if (message.type === 'progress') await sendLocal(job.localTab,{type:'progress',id:message.id,message:message.message});
    }
  })().then(result => respond({ok:true, ...(result || {})}),
            () => respond({error:'Could not connect to the chat tab. Check your sign-in and extension permissions.'}));
  return true;
});
async function nudge(tabId, key) {
  for (let attempt = 0; attempt < 40; attempt++) {
    const job = (await chrome.storage.session.get(key))[key];
    if (!job || job.launched) return;
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return;
    // Only probe a settled document; the previous page can still answer while
    // its replacement is loading, and it still holds the old conversation.
    if (tab.status === 'complete' && (await chrome.tabs.sendMessage(tabId,{type:'probe'}).catch(() => null))?.ok) return;
    await delay(500);
  }
}
// An active tab in an unfocused window still has no document focus, and Chrome
// refuses every editing command in a document that does not have focus, so the
// composer cannot be filled there however healthy the page is. chrome.windows
// needs no permission beyond the ones already declared.
async function focusWindow(windowId) {
  if (!Number.isInteger(windowId)) return;
  await chrome.windows.update(windowId,{focused:true}).catch(() => {});
}
async function wake(tabId) {
  // Chrome can skip layout in a hidden tab. Showing it for a moment forces the
  // page to render, then the tab the user was on is restored immediately.
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) return;
  // Before the early return below: a tab that is already active still needs
  // its window focused, and that is the case the content script asks about
  // when an insertion is being refused.
  await focusWindow(tab.windowId);
  if (tab.active) return;
  const [previous] = await chrome.tabs.query({active:true, windowId:tab.windowId});
  await chrome.tabs.update(tabId,{active:true}).catch(() => {});
  await delay(800);
  if (previous && previous.id !== tabId) await chrome.tabs.update(previous.id,{active:true}).catch(() => {});
}
async function launch(tabId) {
  if (launching.has(tabId)) return;
  launching.add(tabId);
  try { await launchOnce(tabId); } finally { launching.delete(tabId); }
}
async function focusChat(key, job) {
  // Page rendering runs on requestAnimationFrame, which Chrome suspends in a
  // hidden tab, so the page cannot submit or stream while it is
  // in the background. Hold it in front for the job and remember where to
  // return the user afterwards.
  const tab = await chrome.tabs.get(job.chatTab).catch(() => null);
  if (!tab || tab.active) return;
  const [previous] = await chrome.tabs.query({active:true, windowId:tab.windowId});
  if (previous && previous.id !== tab.id) {
    const current = (await chrome.storage.session.get(key))[key];
    if (current) await chrome.storage.session.set({[key]:{...current, restoreTab:previous.id}});
  }
  await chrome.tabs.update(tab.id,{active:true}).catch(() => {});
}
async function restoreTab(job) {
  // Only if the user is still looking at the chat tab we brought forward.
  if (!Number.isInteger(job.restoreTab)) return;
  const chat = await chrome.tabs.get(job.chatTab).catch(() => null);
  if (chat && !chat.active) return;
  await chrome.tabs.update(job.restoreTab,{active:true}).catch(() => {});
}
async function launchOnce(tabId) {
  const jobs = await chrome.storage.session.get(null);
  const entry = Object.entries(jobs).find(([key,job]) => key.startsWith(PREFIX) && job.chatTab === tabId && !job.launched);
  if (!entry) return;
  const [key,job] = entry;
  await chrome.storage.session.set({[key]:{...job,launched:true}});
  await focusChat(key, job);
  const label = P.providerById(job.provider)?.label || 'The chat service';
  try {
    await chrome.tabs.sendMessage(tabId,{type:'run',id:job.id,text:job.text});
    // Don't retain even redacted prompt bodies after delivery to the page.
    const current = (await chrome.storage.session.get(key))[key];
    if (current) { delete current.text; await chrome.storage.session.set({[key]:current}); }
  } catch {
    await finish(job.id,{type:'error',message:`${label} could not be opened. Sign in to it in this browser and try again.`});
  }
}
chrome.tabs.onRemoved.addListener(async tabId => {
  for (const provider of P.PROVIDERS) {
    const key = companionKey(provider.id);
    if ((await chrome.storage.session.get(key))[key] === tabId) await chrome.storage.session.remove(key);
  }
  const jobs = await chrome.storage.session.get(null);
  for (const [key,job] of Object.entries(jobs)) {
    if (!key.startsWith(PREFIX)) continue;
    if (job.chatTab === tabId) {
      const label = P.providerById(job.provider)?.label || 'chat';
      await finish(job.id,{type:'error',message:`The ${label} tab was closed before its reply arrived.`});
    } else if (job.localTab === tabId) {
      await chrome.tabs.sendMessage(job.chatTab,{type:'cancel',id:job.id}).catch(() => {});
      await chrome.storage.session.remove(key); await chrome.alarms.clear(key);
    }
  }
});
chrome.alarms.onAlarm.addListener(alarm => {
  if (!alarm.name.startsWith(PREFIX)) return;
  chrome.storage.session.get(alarm.name).then(stored => {
    const label = P.providerById(stored[alarm.name]?.provider)?.label || 'The chat service';
    finish(alarm.name.slice(PREFIX.length),
      {type:'error',message:`${label} took too long. Inspect its tab for a sign-in, limit, or unfinished reply.`});
  });
});
