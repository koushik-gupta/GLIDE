importScripts("dom.js");

let connection;
const norm = s => String(s || "").normalize("NFKC").toLowerCase();
function safe(tab, session, terms) {
  if (!tab || tab.incognito || tab.windowId !== session.windowId || !tab.url?.startsWith("https://")) return false;
  const u = new URL(tab.url);
  const text = norm(tab.title+" "+tab.url);
  return !u.username && !u.password && ![...terms,"password","checkout","banking","bitwarden",
    "1password","login","sign in","private","confidential","authenticator","payment"].some(s=>text.includes(s));
}
function requireState(ok, reason="stale") { if (!ok) throw Error(reason); }
const token = () => crypto.randomUUID();
const host = tab => new URL(tab.url).hostname;
const same = (a,b) => a.id===b.id && a.windowId===b.windowId && a.url===b.url &&
  a.active===b.active && !b.pendingUrl && !b.discarded;
async function request(m, session) {
  const valid = () => requireState(session === connection && Date.now() < m.until &&
    session.id === m.id);
  const terms = (m.terms || []).map(norm);
  const eligible = tab => safe(tab,session,terms);
  const tabs = async () => (await chrome.tabs.query({windowId:session.windowId})).filter(eligible);
  const get = async id => {
    const tab = await chrome.tabs.get(id);
    valid();
    requireState(eligible(tab),"access");
    return tab;
  };
  if (m.op === "begin") {
    session.id = m.id;
    session.step = null;
    valid();
    const {action,site,name,value,newTab,position} = m.args;
    const all = await tabs();
    valid();
    const matching = all.filter(t => !name || norm(t.title+" "+host(t)).includes(norm(name)));
    if (action === "tabs") return {rows:matching.slice(0,32).map(t=>({role:"tab",label:(host(t)+" · "+t.title).slice(0,160)}))};
    let tab;
    if (action === "switch") {
      requireState(position || matching.length===1,"ambiguous");
      tab = matching[(position||1)-1];
    } else if (site) {
      const root = m.origin;
      const matches = all.filter(t=>root ? new URL(t.url).origin===root :
        host(t).split(".").at(-2)===norm(site) || host(t)===norm(site));
      requireState(new Set(matches.map(host)).size<=1,"ambiguous");
      tab = !newTab && matches.sort((a,b)=>Number(b.active)-Number(a.active)||
        (b.lastAccessed||0)-(a.lastAccessed||0))[0];
      if (!tab) {
        requireState(root && new URL(root).origin===root && root.startsWith("https://"),"access");
        requireState(await chrome.permissions.contains({origins:[root+"/*"]}),"access");
        valid();
        tab = await chrome.tabs.create({windowId:session.windowId,url:root+"/",active:!m.background});
        valid();
        session.step = {args:m.args,tabId:tab.id,origin:root,created:true,terms};
      }
    } else {
      const bound=session.bound;
      tab = bound?.scope === m.scope ? all.find(t=>t.id===bound.id) : all.find(t=>t.active);
      if (bound?.scope === m.scope) requireState(tab && tab.url===bound.url && tab.active===bound.active);
    }
    requireState(tab && Number.isInteger(tab.id),"access");
    if (!session.step) {
      const fresh = await get(tab.id);
      requireState(same(tab,fresh));
      session.step = {args:m.args,tabId:tab.id,origin:new URL(tab.url).origin,terms};
    }
    const s=session.step;
    s.scope=m.scope;
    s.active=tab.active;
    if (!s.created) s.url=tab.url;
    if (typeof position==="string") {
      const last=session.last;
      requireState(last && last.id===tab.id && last.url===tab.url && last.role===m.args.role);
      s.args={...s.args,position:last.position+(position==="next"?1:-1)};
      requireState(s.args.position>0);
    }
    if (action==="switch" || (site && !m.background && !tab.active)) {
      valid();
      const selected=await chrome.tabs.update(tab.id,{active:true});
      requireState(selected.active && selected.id===tab.id);
      s.active=true;
    }
    valid();
    return {started:true};
  }
  valid();
  const s = session.step;
  requireState(s && s.args && s.scope===m.scope && JSON.stringify(terms)===JSON.stringify(s.terms));
  const tab = await chrome.tabs.get(s.tabId);
  valid();
  requireState(!tab.incognito && tab.windowId===session.windowId && s.active===tab.active);
  if (tab.status==="loading" || tab.pendingUrl) {
    requireState(m.op!=="apply");
    return {wait:true};
  }
  requireState(eligible(tab) && !tab.discarded,"access");
  const {action}=s.args;
  const bind = document => {
    session.bound={scope:s.scope,id:tab.id,url:tab.url,active:tab.active,document};
    if (s.args.role==="result" && Number.isInteger(s.args.position) && s.committed)
      session.last={id:tab.id,url:s.before.url,role:s.args.role,position:s.args.position};
    s.finished=true;
  };
  requireState(!s.finished);
  if (m.op==="prepare") {
    requireState(!s.committed && !s.ticket && new URL(tab.url).origin===s.origin);
    requireState(!s.url || tab.url===s.url);
    s.before=tab;
    s.ticket=token();
  } else {
    requireState(m.ticket && m.ticket===s.ticket);
  }
  const history=["back","forward","reload"].includes(action);
  if (m.op==="apply") {
    requireState(!s.committed && same(s.before,tab) && Date.now()-s.prepared<4000);
    s.committed=true;
    if (history) {
      valid();
      const [check]=await chrome.scripting.executeScript({
        target:{tabId:tab.id,documentIds:[s.document]},func:interact,
        args:["identity",s.args,s.ticket,m.until,terms]
      });
      requireState(check?.documentId===s.document && check.result?.target && same(tab,await get(tab.id)));
      valid();
      await chrome.tabs[action==="back"?"goBack":action==="forward"?"goForward":"reload"](tab.id);
      return {applied:true};
    }
  } else if (m.op==="verify") {
    requireState(s.committed);
  } else requireState(m.op==="prepare");
  const target={tabId:tab.id};
  if (m.op==="apply") target.documentIds=[s.document];
  const bound=session.bound;
  if (m.op==="prepare" && bound?.scope===s.scope && bound.id===tab.id && !s.args.site && action!=="switch")
    target.documentIds=[bound.document];
  valid();
  const [response] = await chrome.scripting.executeScript({target,func:interact,
    args:[history || action==="open" || action==="switch" ? "identity":m.op,s.args,s.ticket,m.until,terms]});
  valid();
  requireState(response?.documentId && response.frameId===0);
  if (target.documentIds) requireState(response.documentId===target.documentIds[0]);
  const data=response.result;
  if (!data || data.error) return {error:data?.error||"stale"};
  if (m.op==="prepare") {
    if (data.wait) {s.ticket=null; return data;}
    const current=await get(tab.id);
    requireState(same(tab,current));
    s.document=response.documentId;
    s.prepared=Date.now();
    if (action==="open" || action==="switch") {
      bind(s.document);
      return {ok:true,opened:!!s.created};
    }
    if (data.rows) {bind(s.document); return data;}
    s.href=data.href;
    return {target:data.target,host:host(tab),destination:data.destination||"",ticket:s.ticket};
  }
  if (m.op==="verify") {
    const navigated = response.documentId!==s.document || tab.url!==s.before.url;
    const current=await get(tab.id);
    requireState(same(tab,current));
    if (s.href && navigated && tab.url!==s.href) return {error:"stale"};
    if (navigated && !history && !["play","click","search"].includes(action)) return {error:"stale"};
    if (action==="reload" && response.documentId===s.document) return {wait:true};
    if (action==="search" && new URL(tab.url).origin!==s.origin) return {error:"stale"};
    if (history || action==="click" && navigated || action==="search" && response.documentId!==s.document) {
      if (!navigated) return {wait:true};
      bind(response.documentId);
      return {ok:true};
    }
  }
  if (data.ok) bind(response.documentId);
  return data;
}

chrome.action.onClicked.addListener(tab=>{
  if (connection) {
    connection.port.disconnect();
    connection=null;
    chrome.action.setBadgeText({text:""});
    return;
  }
  if (tab.incognito || !tab.url?.startsWith("https://")) return;
  const port=chrome.runtime.connectNative("org.glide.local");
  const session=connection={port,windowId:tab.windowId};
  chrome.action.setBadgeText({text:"ON"});
  port.onDisconnect.addListener(()=>{
    if (connection===session) {connection=null; chrome.action.setBadgeText({text:"OFF"});}
  });
  port.onMessage.addListener(async m=>{
    if (session!==connection) return;
    if (m.op==="cancel") {
      if (session.id===m.id) {session.id=null; session.step=null;}
      return;
    }
    let result;
    try {
      result=await request(m,session);
    } catch(e) {
      result={error:["access","ambiguous","protected"].includes(e.message)?e.message:"stale"};
    }
    if (result.rows) {
      const encoder=new TextEncoder();
      while (result.rows.length && encoder.encode(JSON.stringify(result)).length>8000) result.rows.pop();
    }
    if (session===connection && session.id===m.id) port.postMessage({id:m.id,...result});
  });
});
