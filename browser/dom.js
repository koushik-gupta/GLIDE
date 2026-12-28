// Runs in the extension's isolated world. No page-provided scripts or selectors.
async function observe(mode, expected, background = false, rank = 1, diagnostics = false) {
  const inactive = background === true && ["candidate","commit","playing"].includes(mode);
  const wait = reason => diagnostics ? {wait:true, reason} : null;
  const modal = () => [...document.querySelectorAll('[aria-modal=true], dialog[open]')]
    .some(el => el.matches?.('[aria-modal=true],dialog[open]') &&
      el.getClientRects().length && getComputedStyle(el).visibility !== "hidden");
  const unavailable = () => (!inactive && (document.hidden || (mode !== "outline" && !document.hasFocus()))) ||
    /1password|bitwarden|keepass|lastpass|dashlane|banking|checkout|password|passcode|sign[ -]?in|log[ -]?in|authenticator|private|confidential/i.test(
      location.hostname + " " + location.pathname + " " + document.title) ||
    document.querySelector('input[type=password],input[autocomplete*="one-time-code" i],input[autocomplete*="cc-" i]') || modal();
  const clean = s => s.replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, " ").trim().slice(0, 100);
  if (location.protocol !== "https:" || unavailable())
    return wait(document.hidden && !inactive || !inactive && mode !== "outline" && !document.hasFocus()
      ? "focus" : "protected");
  const visible = el => {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).visibility !== "visible" ||
        getComputedStyle(el).opacity === "0") return false;
    // An inline title can wrap. Its bounding-box center can be empty space.
    const lines = el.getClientRects?.() || [r];
    return [...lines].some(line => {
      const x = line.left + line.width/2, y = line.top + line.height/2;
      return el.contains(document.elementFromPoint(x,y)) ||
        (inactive && document.hidden && y >= globalThis.innerHeight && x >= 0 && x < globalThis.innerWidth);
    });
  };
  if (mode === "outline") {
    const headings = [...document.querySelectorAll('h1,h2,h3,[role=heading]')].slice(0,100)
      .filter(el => !el.isContentEditable && visible(el)).slice(0,5).map(el => clean(el.innerText || ""));
    return {summary: [location.hostname, ...headings].join(" · ")};
  }
  if (location.origin !== "https://www.youtube.com") return null;
  if (mode === "playing") {
    const video = document.querySelector("video.html5-main-video");
    return {playing: location.pathname === "/watch" && new URL(location.href).searchParams.get("v") === expected &&
      !!video && !video.paused && video.readyState >= 2 && video.currentTime > 0 &&
      !document.querySelector(".ad-showing")};
  }
  const home = expected === null && ["candidate","commit","highlight"].includes(mode);
  const samePage = () => home ? location.pathname === "/" :
    location.pathname === "/results" && !!expected &&
    new URL(location.href).searchParams.get("search_query") === expected;
  if (!samePage()) return wait("page");
  if (![1,2,3].includes(rank)) return null;
  const cards = home ? ["ytd-rich-item-renderer"] :
    ["ytd-video-renderer", "ytd-search yt-lockup-view-model", "ytd-search yt-lockup-view-model-wiz"];
  const selector = cards.flatMap(card => ["a#video-title[href]", "a#video-title-link[href]",
    "h3 a[href*='/watch?']", "a[class*='lockup'][class*='title'][href]"].map(link => card+" "+link)).join(",");
  const titleOf = link => clean(link.innerText || link.getAttribute?.("title") ||
    link.getAttribute?.("aria-label") || "");
  const pick = () => {
    const seen = new Set();
    for (const link of document.querySelectorAll(selector)) {
      if (link.closest("ytd-ad-slot-renderer,ytd-promoted-sparkles-web-renderer,ytd-reel-shelf-renderer,[hidden]")) continue;
      if (!link.getBoundingClientRect().width || !link.getBoundingClientRect().height ||
          getComputedStyle(link).visibility === "hidden" || link.closest("[aria-hidden=true]")) continue;
      const u = new URL(link.href);
      const id = u.searchParams.get("v");
      if (u.origin !== location.origin || u.pathname !== "/watch" || !/^[\w-]{11}$/.test(id || "") || seen.has(id)) continue;
      seen.add(id);
      if (seen.size === rank) return link;
    }
  };
  const first = pick();
  if (!first) return wait("missing");
  if (!visible(first) || first.closest("ytd-ad-slot-renderer,[hidden]")) return wait("covered");
  const rect = first.getBoundingClientRect(), href = first.href, title = titleOf(first);
  const url = new URL(href), video = url.searchParams.get("v");
  if (!title || url.origin !== location.origin || url.pathname !== "/watch" || !/^[\w-]{11}$/.test(video || "")) return null;
  let changed = false;
  const watcher = new MutationObserver(() => {changed = true;});
  watcher.observe(first, {attributes:true, childList:true, characterData:true, subtree:true});
  // Inactive tabs throttle timers. Candidate and commit already run in
  // separate round trips, with document, URL, title and video ID checks.
  if (!inactive) await new Promise(resolve => setTimeout(resolve, 90));
  else await Promise.resolve();
  watcher.disconnect();
  const after = first.getBoundingClientRect();
  if (changed || first !== pick() || !visible(first) || first.href !== href || titleOf(first) !== title ||
      unavailable() || !samePage() ||
      ["x","y","width","height"].some(k => Math.abs(rect[k]-after[k]) > 1)) return wait("unstable");
  if (mode === "highlight") {
    const animation = first.animate([{outline:"3px solid #17c9a5"},{outline:"3px solid transparent"}], 1800);
    animation.onfinish = () => animation.cancel();
  }
  return {video, title};
}
