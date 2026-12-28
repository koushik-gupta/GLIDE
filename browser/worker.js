importScripts("dom.js");
let port, grant, task;
function badge(text) { chrome.action.setBadgeText({text}); }

// Never attach to an arbitrary inactive tab. Only use a tab created for this task.
async function readTab(current, background) {
  if (background) {
    const tab = await chrome.tabs.get(current.tab);
    if (tab.active !== false || tab.windowId !== current.windowId || tab.discarded) throw Error();
    return tab;
  }
  const [tab] = await chrome.tabs.query({active:true, lastFocusedWindow:true});
  return tab;
}

chrome.action.onClicked.addListener(tab => {
  if (port) { port.disconnect(); port = grant = task = null; badge(""); return; }
  if (tab.incognito) return;
  grant = {id:tab.id, url:tab.url, windowId:tab.windowId};
  const link = port = chrome.runtime.connectNative("org.glide.local");
  badge("ON");
  if (tab.url?.startsWith("https://")) {
    chrome.scripting.executeScript({target:{tabId:tab.id},func:()=>true}).then(([snapshot])=>{
      if (port === link) grant.doc = snapshot.documentId;
    }).catch(()=>{});
  }
  link.onDisconnect.addListener(() => {
    if (port === link) { port = grant = task = null; badge("OFF"); }
  });
  link.onMessage.addListener(async m => {
    const reply = data => { if (link === port) link.postMessage({id:m.id, ...data}); };
    const valid = current => link === port && current === task && Number.isFinite(m.until) && Date.now() <= m.until;
    try {
      if (link !== port) return;
      if (m.op === "cancel") { if (task?.id === m.id) task = null; return; }
      if (!valid(task)) throw Error();
      if (m.op === "search" || m.op === "background_search") {
        if (typeof m.query !== "string" || !m.query || m.query.length > 150) throw Error();
        const background = m.op === "background_search";
        task = {id:m.id, query:m.query, background, windowId:grant.windowId};
        const current = task;
        const tab = await chrome.tabs.create({windowId:current.windowId, active:!background,
          url:"https://www.youtube.com/results?search_query="+encodeURIComponent(m.query)});
        if (!valid(current) || tab.incognito || (background && tab.active !== false)) throw Error();
        current.tab = tab.id;
        reply({ok:true}); return;
      }
      const outline = m.op === "outline";
      const current = task;
      const owned = ["candidate","commit","playing"].includes(m.op);
      if (!owned && !outline && m.op !== "highlight") throw Error();
      if (owned && (!current || current.id !== m.id || !Number.isInteger(current.tab))) throw Error();
      const background = owned && current.background;
      const tab = await readTab(current, background);
      if (!tab || tab.incognito || !valid(current) || (owned && current.tab !== tab.id)) throw Error();
      if (owned && m.op !== "commit" && tab.status === "loading" && (!tab.url || tab.url === "about:blank")) {
        reply({wait:true}); return;
      }
      const u = new URL(tab.url);
      if (outline) {
        if (grant.id !== tab.id || !grant.doc || grant.url !== tab.url || u.protocol !== "https:") throw Error();
      } else if (u.origin !== "https://www.youtube.com") throw Error();
      const expected = outline ? "" : m.op === "highlight" ? u.searchParams.get("search_query") :
        m.op === "playing" ? current.video : current.query;
      const [snapshot] = await chrome.scripting.executeScript({
        target:{tabId:tab.id},func:observe,args:[m.op,expected,background]});
      if (outline && grant?.doc !== snapshot.documentId) throw Error();
      const result = snapshot.result;
      if (!valid(current)) throw Error();
      if (!result) { reply({wait:true}); return; }
      if (!owned || m.op === "playing") {reply(result); return;}
      if (!/^[\w-]{11}$/.test(result.video) || !result.title || current.video) throw Error();
      if (m.op === "candidate") {
        current.target = {...result, doc:snapshot.documentId};
        reply({ok:true}); return;
      }
      const t = current.target;
      if (!t || !t.doc || t.doc !== snapshot.documentId || t.video !== result.video || t.title !== result.title) throw Error();
      const checked = await readTab(current, background);
      if (!valid(current) || current.target !== t || !checked || checked.incognito ||
          checked.id !== tab.id || checked.url !== tab.url || checked.pendingUrl) throw Error();
      current.video = t.video;
      current.target = null;
      // Never replay the navigation, even if the acknowledgement is lost.
      const watch = await chrome.tabs.create({windowId:current.windowId, active:!background,
        url:"https://www.youtube.com/watch?v="+current.video});
      if (!valid(current) || watch.incognito || (background && watch.active !== false)) throw Error();
      current.tab = watch.id;
      reply({ok:true});
    } catch { reply({failed:true}); }
  });
});
