importScripts("dom.js");
let port, grant, task;
function badge(text) { chrome.action.setBadgeText({text}); }

// The manifest grants only the main YouTube origin. Never inspect unrelated URLs.
const youtube = "https://www.youtube.com/";
const eligible = tab => !tab.incognito && Number.isInteger(tab.id) && tab.url?.startsWith(youtube);

async function searchTab(current, forceNew, valid) {
  const url = youtube + "results?search_query=" + encodeURIComponent(current.query);
  const matches = forceNew ? [] : (await chrome.tabs.query({
    url:youtube+"*", windowType:"normal"
  })).filter(eligible);
  const score = t => (t.windowId === current.windowId ? 2 : 0) + Number(t.active);
  matches.sort((a,b) => score(b)-score(a) || (b.lastAccessed||0)-(a.lastAccessed||0));
  const chosen = matches[0];
  let tab;
  if (chosen) {
    const fresh = await chrome.tabs.get(chosen.id);
    if (!valid(current) || !eligible(fresh) || fresh.windowId !== chosen.windowId ||
        fresh.url !== chosen.url || fresh.pendingUrl || fresh.active !== chosen.active) throw Error();
    // Updating a selected tab must not deactivate it or take focus from another app.
    tab = await chrome.tabs.update(fresh.id, current.background ? {url} : {url,active:true});
    if (tab.id !== fresh.id || tab.windowId !== fresh.windowId) throw Error();
    current.windowId = fresh.windowId;
    current.boundActive = current.background && fresh.active;
    current.background = current.background && !fresh.active;
  } else {
    if (!valid(current)) throw Error();
    tab = await chrome.tabs.create({windowId:current.windowId, active:!current.background, url});
  }
  if (!valid(current) || tab.incognito || tab.windowId !== current.windowId ||
      (current.background && tab.active !== false)) throw Error();
  current.tab = tab.id;
  current.search = true;
  return !!chosen;
}

// Inactive playback is limited to the specific tab bound by a search or selection.
async function readTab(current, background) {
  if (current?.boundActive && !background) {
    const tab = await chrome.tabs.get(current.tab);
    if (!tab.active || tab.windowId !== current.windowId || tab.discarded) throw Error();
    return tab;
  }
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
        const rank = m.rank ?? 1;
        if (![1,2,3].includes(rank)) throw Error();
        task = {id:m.id, query:m.query, background, rank, windowId:grant.windowId};
        const current = task;
        const reused = await searchTab(current, m.newTab === true, valid);
        reply({ok:true, reused}); return;
      }
      if (m.op === "select") {
        if (![1,2,3].includes(m.rank)) throw Error();
        const previous = task;
        const tab = await readTab(null, false);
        if (!valid(previous) || !tab || tab.incognito || tab.windowId !== grant.windowId ||
            tab.pendingUrl || !tab.url) throw Error();
        const url = new URL(tab.url);
        if (url.origin !== "https://www.youtube.com") {reply({ok:false}); return;}
        const follow = url.pathname === "/watch" && previous?.source &&
          previous.tab === tab.id && previous.video === url.searchParams.get("v") &&
          Date.now() < previous.source.expires;
        if (follow && previous.search) {
          // A combined search navigated in place. Refresh the results for a new rank.
          const current = task = {id:m.id, query:previous.query, rank:m.rank, windowId:tab.windowId,
                                  tab:tab.id, background:false, search:true};
          const fresh = await readTab(current, false);
          if (!valid(current) || fresh?.id !== tab.id || fresh.url !== tab.url || fresh.pendingUrl) throw Error();
          await chrome.tabs.update(tab.id, {url:youtube+"results?search_query="+encodeURIComponent(current.query)});
          if (!valid(current)) throw Error();
          reply({ok:true}); return;
        }
        const query = follow ? previous.query : url.pathname === "/" ? null : url.searchParams.get("search_query");
        if (!follow && url.pathname !== "/" && (url.pathname !== "/results" || !query)) {reply({ok:false}); return;}
        task = {id:m.id, query, rank:m.rank, windowId:grant.windowId,
          tab:follow ? previous.source.tab : tab.id, background:!!follow,
          source:follow ? previous.source : null, anchor:follow ? tab.id : null, anchorUrl:tab.url};
        reply({ok:true}); return;
      }
      const outline = m.op === "outline";
      const current = task;
      const owned = ["candidate","commit","playing"].includes(m.op);
      if (!owned && !outline && m.op !== "highlight") throw Error();
      if (owned && (!current || current.id !== m.id || !Number.isInteger(current.tab))) throw Error();
      const background = owned && current.background;
      const tab = await readTab(owned ? current : null, background);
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
        target:{tabId:tab.id},func:observe,args:[m.op,expected,background || !!(owned && current.boundActive),owned ? current.rank || 1 : 1,true]});
      if (outline && grant?.doc !== snapshot.documentId) throw Error();
      const result = snapshot.result;
      if (!valid(current)) throw Error();
      if (!result || result.wait) { reply(result || {wait:true}); return; }
      if (!owned || m.op === "playing") {reply(result); return;}
      if (!/^[\w-]{11}$/.test(result.video) || !result.title || current.video) throw Error();
      if (m.op === "candidate") {
        if (current.source && current.source.doc !== snapshot.documentId) throw Error();
        current.target = {...result, doc:snapshot.documentId};
        reply({ok:true}); return;
      }
      const t = current.target;
      if (!t || !t.doc || t.doc !== snapshot.documentId || t.video !== result.video || t.title !== result.title) throw Error();
      const checked = await readTab(current, background);
      if (!valid(current) || current.target !== t || !checked || checked.incognito ||
          checked.id !== tab.id || checked.url !== tab.url || checked.pendingUrl) throw Error();
      if (current.anchor) {
        const anchor = await readTab(null, false);
        if (!valid(current) || anchor?.id !== current.anchor || anchor.pendingUrl ||
            anchor.url !== current.anchorUrl) throw Error();
      }
      current.source = {tab:tab.id, doc:t.doc, expires:Date.now()+120000};
      current.video = t.video;
      current.target = null;
      // Never replay the navigation, even if the acknowledgement is lost.
      current.background = background && !current.anchor;
      const url = youtube+"watch?v="+current.video;
      const watch = current.search ? await chrome.tabs.update(tab.id, {url}) :
        await chrome.tabs.create({windowId:current.windowId, active:!current.background, url});
      if (!valid(current) || watch.incognito || (current.background && watch.active !== false)) throw Error();
      current.tab = watch.id;
      reply({ok:true});
    } catch { reply({failed:true}); }
  });
});
