// Chrome serializes this function into its isolated world. Node references never
// leave that world, and page content cannot supply selectors or executable code.
function interact(phase, request, ticket, until, privateTerms) {
  const {action, role, name, position, value} = request;
  const clean = text => String(text || "").normalize("NFKC").split("").map(c => {
    const n = c.charCodeAt(0);
    return n < 32 || (n >= 127 && n <= 159) || (n >= 8203 && n <= 8238) ||
      (n >= 8294 && n <= 8297) ? " " : c;
  }).join("").trim().split(" ").filter(Boolean).join(" ");
  const lower = text => clean(text).toLowerCase();
  const sensitive = text => {
    const s = lower(text);
    return [...privateTerms, "password","passcode","authenticator","banking","checkout","payment",
      "sign in","log in","signin","login","one-time-code","credit card","confidential","private",
      "bitwarden","keepass","lastpass","dashlane","secret","api key","verification code","otp code"]
      .some(word => s.includes(word));
  };
  const blocked = {error:"protected"};
  const stale = {error:"stale"};
  const pending = {wait:true};
  if (Date.now() > until || location.protocol !== "https:" || sensitive(location.href+" "+document.title)) return blocked;
  const roots = [document];
  const nodes = [];
  for (const root of roots) {
    for (const el of root.querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot);
      if (el.matches('input[type=password],input[type=file]:focus,[autocomplete*="one-time-code" i],[autocomplete*="cc-" i],[autocomplete*="password" i]')) return blocked;
      if (el.matches('a[href],button,input,textarea,select,summary,video,audio,h1,h2,h3,h4,h5,h6,[role],p,li,article,[contenteditable=true],[itemprop=price],[data-price],[aria-modal=true],span,strong,b,div')) nodes.push(el);
    }
  }
  if (phase === "identity") return {target:"browser history"};
  const state = globalThis.__glideBinding;
  if (phase==="prepare" && document.querySelector('main[aria-busy=true],[role=main][aria-busy=true]')) return pending;
  if (!["compare","inspect","read","highlight","click","play","fill","search","choose","scroll"].includes(action)) return blocked;
  const label = el => {
    const by = (el.getAttribute("aria-labelledby") || "").split(" ").map(id =>
      el.getRootNode().getElementById(id)?.textContent).filter(Boolean).join(" ");
    return clean(by || el.getAttribute("aria-label") || el.labels?.[0]?.innerText ||
      el.placeholder || el.title || (el.matches("input[type=button],input[type=submit]") ? el.value : "") ||
      (el.matches("input,textarea,select,[contenteditable=true]") ? "" : el.innerText) ||
      el.querySelector("img")?.alt).slice(0,160);
  };
  const kind = el => el.getAttribute("role") || ({
    A:"link",BUTTON:"button",SUMMARY:"button",SELECT:"combobox",TEXTAREA:"textbox",
    VIDEO:"video",AUDIO:"audio",LI:"listitem",ARTICLE:"article",P:"paragraph"
  })[el.tagName] || (el.tagName === "INPUT" ?
    ({button:"button", submit:"button", search:"searchbox", checkbox:"checkbox",radio:"radio"})[el.type] || "textbox" :
    el.isContentEditable ? "textbox" : el.matches("h1,h2,h3,h4,h5,h6") ? "heading" : "generic");
  const visible = el => {
    if (!el.isConnected || el.closest('[hidden],[inert],[aria-hidden=true]') ||
        el.matches(':disabled,[aria-disabled=true]') || !el.getClientRects().length) return false;
    return el.checkVisibility ? el.checkVisibility({opacityProperty:true,visibilityProperty:true}) :
      getComputedStyle(el).visibility === "visible";
  };
  const modal = nodes.find(el => el.matches('[aria-modal=true]') && visible(el)) ||
    document.querySelector("dialog[open]");
  const available = nodes.filter(el => (action==="compare" || kind(el)!=="generic") && (!modal || modal.contains(el)) && visible(el));
  const safeLink = el => {
    if (!el.href || el.hasAttribute("download")) return false;
    try {
      const u = new URL(el.href);
      return u.protocol === "https:" && !u.username && !u.password && !sensitive(u.href);
    } catch {return false;}
  };
  const signature = el => JSON.stringify([kind(el),label(el),el.href,el.type,el.form?.action,
    el.getAttribute("aria-expanded"),el.getAttribute("aria-pressed"),el.getAttribute("aria-checked"),
    el.getAttribute("aria-selected"),el.checked,el.selectedIndex]);
  const content = () => available.filter(el => ["link","heading","article","listitem"].includes(kind(el)))
    .slice(0,100).map(signature).join("|");
  const media = () => available.some(el => el.matches("video,audio") && !el.paused &&
    el.readyState >= 2 && el.currentTime > 0);
  if (phase === "verify") {
    if (action === "play") {
      if (!state || state.ticket!==ticket || state.url!==location.href) return media() ? {ok:true} : pending;
      const player=state.node;
      return state.applied && player.matches("video,audio") && !player.paused &&
        player.currentTime>state.time && player.readyState>=2 ? {ok:true} : pending;
    }
    if (!state || state.ticket !== ticket || !state.applied) return pending;

    if (action === "search") {
      const changed = content() !== state.content;
      return changed && !document.querySelector('[aria-busy=true]') &&
        available.some(el => ["link","heading","article"].includes(kind(el))) ? {ok:true} : pending;
    }
    const el = state.node;
    if (action === "fill") return el.isConnected && el.value === value ? {ok:true} : pending;
    if (action === "choose") return el.isConnected && el.selectedOptions[0]?.label === state.choice ? {ok:true} : pending;
    if (action === "scroll") return state.top !== scrollY ? {ok:true} : pending;
    if (action === "click" && state.href && location.href!==state.href) return pending;
    if (action === "click") return (el.isConnected && signature(el) !== state.signature ||
      state.modal !== modal || el.open !== state.open || el.parentElement?.open !== state.parentOpen || location.href !== state.url) ? {ok:true} : pending;
    return pending;
  }
  if (action === "scroll") {
    if (phase === "prepare") {
      globalThis.__glideBinding = {ticket, top:scrollY,url:location.href};
      return {target:"page"};
    }
    if (phase !== "apply" || state?.ticket !== ticket || state.applied || state.url !== location.href) return stale;
    state.applied = true;
    scrollBy({top:(value === "down" ? 1 : -1)*innerHeight*.8,behavior:"instant"});
    return {applied:true};
  }
  if (action==="compare") {
    const currencies=new Set(Intl.supportedValuesOf("currency"));
    const offers=[];
    for (const el of available) {
      if (el.childElementCount && !el.matches("[itemprop=price],[data-price]")) continue;
      const card=el.closest('article,li,[itemscope],[role=listitem],tr') || el.parentElement;
      const heading=card?.querySelector('h1,h2,h3,h4,[role=heading],[itemprop=name],a[href]');
      if (!heading || !visible(heading) || !label(heading) || sensitive(label(heading)) ||
          name && !lower(label(heading)).includes(lower(name))) continue;
      const text=clean(el.innerText);
      if (!text || text.length>32) continue;
      const unit=Array.from(text).filter(c=>!"0123456789., ".includes(c)).join("");
      if (!currencies.has(unit) &&
          !(unit.length===1 && "$€£₹¥₩₽₺₫₱₪₦৳฿₴".includes(unit))) continue;
      const digits=text.replace(unit,"").trim();
      if (!text.startsWith(unit) && !text.endsWith(unit) || !digits || digits.includes(" ")) continue;
      const parts=digits.split(".");
      if (parts.length>2 || parts[1]?.length>2 || parts[1]?.includes(",")) continue;
      const groups=parts[0].split(",");
      if (!groups[0] || groups.slice(1).some(g=>g.length!==3)) continue;
      const price=Number(digits.split(",").join(""));
      if (Number.isFinite(price)) offers.push({unit,price,label:(text+" · "+label(heading)).slice(0,160)});
    }
    if (new Set(offers.map(o=>o.unit)).size>1) return {error:"ambiguous"};
    const best=offers.reduce((a,b)=>request.order==="minimum" ? Math.min(a,b.price) : Math.max(a,b.price),offers[0]?.price);
    return {rows:offers.filter(o=>o.price===best).slice(0,32).map(o=>({role:"price",label:o.label}))};
  }
  let list = available;
  if (action === "search") {
    list = list.filter(el => el.matches('input[type=search],input[type=text],input:not([type]),textarea') &&
      !el.readOnly && (kind(el)==="searchbox" || el.closest('search,[role=search]') ||
      lower(label(el)+" "+el.name+" "+el.form?.getAttribute("action")).includes("search")));
  } else if (role === "result" || (action === "play" && role !== "video" && role !== "audio")) {
    const seen = new Set();
    let links = list.filter(el => safeLink(el) && label(el) &&
      !el.closest('nav,header,footer,aside,[role=navigation],[role=banner],[role=advertisement]'));
    const headings = links.filter(el => el.closest('h1,h2,h3,h4,[role=heading]') ||
      el.querySelector('h1,h2,h3,h4,[role=heading]'));
    const cards=links.filter(el=>el.closest('article,li,[role=listitem]'));
    list = (headings.length ? headings : cards.length ? cards : links).filter(el => !seen.has(el.href) && seen.add(el.href));
  } else if (role) {
    list = list.filter(el => kind(el) === role);
  } else if (action === "fill") {
    list = list.filter(el => el.matches("input,textarea"));
  } else if (action === "choose") {
    list = list.filter(el => el.matches("select"));
  } else if (action === "click") {
    list = list.filter(el => el.matches("a,button,summary,input[type=button],input[type=checkbox],input[type=radio]") ||
      ["button","tab","menuitem","switch","link"].includes(kind(el)));
  }
  if (name) {
    const exact = list.filter(el => lower(label(el)) === lower(name));
    list = exact.length ? exact : list.filter(el => lower(label(el)).includes(lower(name)));
  }
  if (action === "inspect" || action === "read") {
    const rows = [];
    for (const el of list) {
      if (action === "read" && !role && !["paragraph","heading","listitem"].includes(kind(el))) continue;
      if (el.isContentEditable || el.closest("form") && action === "read") continue;
      const text = label(el);
      if (!text || sensitive(text)) continue;
      rows.push({role:kind(el).slice(0,24),label:text});
      if (rows.length === 32) break;
    }
    return {rows};
  }
  if (!list.length || position > list.length) return phase==="apply" ? stale : pending;
  if (!position && list.length !== 1) return {error:"ambiguous"};
  const el = list[(position || 1)-1];
  const title = label(el);
  if ((!title && action!=="search" && !el.matches("audio,video,input[type=search]")) ||
      sensitive([title,el.name,el.id,el.autocomplete,el.getAttribute("aria-description")].join(" "))) return blocked;
  if (action === "click" || action === "play") {
    const flags=lower([title,el.name,el.id,el.getAttribute("aria-description")].join(" "));
    if (flags.split(" ").some(word=>["download","confirm","authorize","unsubscribe"].includes(word))) return blocked;
    if (el.form && (el.type==="submit" || el.type==="reset") || el.matches("input[type=submit],input[type=file]") ||
        el.isContentEditable || el.closest("a") && !safeLink(el.closest("a"))) return blocked;
    if (!el.matches("a,button,summary,input[type=button],input[type=checkbox],input[type=radio],audio,video") &&
        !["button","tab","menuitem","switch","link"].includes(kind(el))) return blocked;
  }
  if (action === "fill" && (!el.matches("input,textarea") || el.readOnly ||
      !["text","search","textarea","url","email","tel"].includes(el.type))) return blocked;
  const searchTarget = () => {
    const form=el.form;
    if (form) {
      if (new URL(form.action).origin!==location.origin || sensitive(form.action) ||
          !["","_self"].includes(form.target) || form.method!=="get" ||
          [...form.elements].some(other=>other!==el && other.matches("textarea,input:not([type=hidden],[type=submit],[type=button])"))) return null;
      return form;
    }
    const container=el.closest("search,[role=search]") || el.parentElement?.parentElement;
    const buttons=available.filter(b=>container?.contains(b) && b.matches('button,[role=button]') &&
      (kind(b)==="button" && lower(label(b))==="search") && !b.form);
    return buttons.length===1 ? buttons[0] : null;
  };
  const submit=action==="search" && searchTarget();
  if (action==="search" && !submit) return blocked;
  const choice = action === "choose" && el.matches("select") ?
    [...el.options].filter(o=>!o.disabled && lower(o.label)===lower(value)) : [];
  if (action === "choose" && choice.length !== 1) return {error:"ambiguous"};
  if (phase === "prepare") {
    globalThis.__glideBinding = {ticket,node:el,signature:signature(el),url:location.href,
      time:el.currentTime,href:el.href,content:content(),modal,submit,parentOpen:el.parentElement?.open,open:el.open,choice:choice[0]?.label,prior:el.value};
    return {target:title || kind(el),href:el.href || "",destination:el.href ? new URL(el.href).hostname : ""};
  }
  if (phase !== "apply" || state?.ticket !== ticket || state.applied || el !== state.node ||
      state.signature !== signature(el) || location.href !== state.url || el.value !== state.prior ||
      state.submit!==submit || state.choice !== choice[0]?.label) return stale;
  el.scrollIntoView({block:"center",behavior:"instant"});
  if (!visible(el) || state.signature!==signature(el) || state.url!==location.href) return stale;
  const rect = el.getClientRects()[0];
  const hit = el.getRootNode().elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2);
  if (!hit || !el.contains(hit) || Date.now()>until) return {error:"covered"};
  for (let root=el.getRootNode();root.host;root=root.host.getRootNode()) {
    if (root.host.getRootNode().elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2)!==root.host)
      return {error:"covered"};
  }
  state.applied = true;
  if (action === "highlight") {
    el.animate([{outline:"4px solid #27d9ac"},{outline:"4px solid transparent"}],2200);
    return {ok:true};
  }
  if (action === "fill" || action === "search") {
    const proto = el.matches("textarea") ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto,"value").set.call(el,value);
    el.dispatchEvent(new Event("input",{bubbles:true,composed:true}));
    if (action === "search") {
      if (!el.isConnected || el.value!==value || submit!==searchTarget() ||
          state.signature!==signature(el) || Date.now()>until) return stale;
      if (submit.matches("form")) HTMLFormElement.prototype.requestSubmit.call(submit);
      else submit.click();
    } else el.dispatchEvent(new Event("change",{bubbles:true}));
  } else if (action === "choose") {
    el.selectedIndex = choice[0].index;
    el.dispatchEvent(new Event("input",{bubbles:true}));
    el.dispatchEvent(new Event("change",{bubbles:true}));
  } else if (el.matches("video,audio")) {
    el.play().catch(()=>{});
  } else if (safeLink(el)) {
    location.assign(el.href);
  } else el.click();
  return {applied:true};
}
