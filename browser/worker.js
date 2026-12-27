importScripts("dom.js");
let port, grant, task;
function badge(text) { chrome.action.setBadgeText({text}); }
chrome.action.onClicked.addListener(tab => {
  if (port) { port.disconnect(); port = grant = task = null; badge(""); return; }
  grant = {id:tab.id, url:tab.url};
  const link = port = chrome.runtime.connectNative("org.glide.local");
  badge("ON");
  // Bind the optional heading grant to the document active at the toolbar click.
  if (tab.url?.startsWith("https://") && !tab.incognito) {
    chrome.scripting.executeScript({target:{tabId:tab.id},func:()=>true}).then(([snapshot])=>{
      if (port === link) grant.doc = snapshot.documentId;
    }).catch(()=>{});
  }
  link.onDisconnect.addListener(() => {
    if (port === link) { port = grant = task = null; badge("OFF"); }
  });
  link.onMessage.addListener(async m => {
    const reply = data => { if (link === port) link.postMessage({id:m.id, ...data}); };
    try {
      if (m.op === "cancel") { task = null; return; }
      if (m.op === "search") {
        if (typeof m.query !== "string" || !m.query || m.query.length > 150 || Date.now() > m.until) throw Error();
        task = {id:m.id, query:m.query};
        const current = task;
        const tab = await chrome.tabs.create({url:"https://www.youtube.com/results?search_query="+encodeURIComponent(m.query)});
        if (task !== current) return;
        current.tab = tab.id;
        reply({ok:true}); return;
      }
      const outline = m.op === "outline";
      const current = task;
      const [tab] = await chrome.tabs.query({active:true, lastFocusedWindow:true});
      if (!tab || tab.incognito || link !== port || Date.now() > m.until) throw Error();
      if (current && current.tab === tab.id && ["candidate","playing"].includes(m.op) &&
          tab.status === "loading" && (!tab.url || tab.url === "about:blank")) {
        reply({wait:true}); return;
      }
      if (!tab.url) throw Error();
      const u = new URL(tab.url);
      if (outline) {
        if (grant.id !== tab.id || !grant.doc || grant.url !== tab.url || u.protocol !== "https:") throw Error();
      } else {
        if (u.origin !== "https://www.youtube.com") throw Error();
        if (m.op !== "highlight" && (!current || current.id !== m.id || current.tab !== tab.id)) throw Error();
      }
      if (!["outline","highlight","candidate","commit","playing"].includes(m.op)) throw Error();
      const expected = outline ? "" : m.op === "highlight" ? u.searchParams.get("search_query") :
        m.op === "playing" ? current.video : current.query;
      const [snapshot] = await chrome.scripting.executeScript({target:{tabId:tab.id},func:observe,args:[m.op,expected]});
      if (outline && grant?.doc !== snapshot.documentId) throw Error();
      const result = snapshot.result;
      if (link !== port || current !== task || Date.now() > m.until) throw Error();
      if (!result) { reply({wait:true}); return; }
      if (outline || m.op === "playing" || m.op === "highlight") {reply(result); return;}
      if (m.op === "candidate") {
        current.target = {...result, doc:snapshot.documentId};
        reply({ok:true}); return;
      }
      const t = current.target;
      if (!t || !t.doc || t.doc !== snapshot.documentId || t.video !== result.video || t.title !== result.title) throw Error();
      const [active] = await chrome.tabs.query({active:true,lastFocusedWindow:true});
      if (link !== port || current !== task || !active || active.id !== tab.id ||
          active.url !== tab.url || Date.now() > m.until) throw Error();
      current.video = t.video;
      current.target = null;
      // Navigate by the locked ID. Never click whatever occupies an old pixel.
      await chrome.tabs.create({url:"https://www.youtube.com/watch?v="+current.video}).then(t => current.tab = t.id);
      reply({ok:true});
    } catch { reply({failed:true}); }
  });
});
