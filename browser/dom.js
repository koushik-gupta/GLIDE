// Runs in the extension's isolated world. No page-provided scripts or selectors.
async function observe(mode, expected, background = false) {
  const inactive = background === true && ["candidate","commit","playing"].includes(mode);
  const unavailable = () => (!inactive && (document.hidden || (mode !== "outline" && !document.hasFocus()))) ||
    /1password|bitwarden|keepass|lastpass|dashlane|banking|checkout|password|passcode|sign[ -]?in|log[ -]?in|authenticator|private|confidential/i.test(
      location.hostname + " " + location.pathname + " " + document.title) ||
    document.querySelector('input[type=password],input[autocomplete*="one-time-code" i],input[autocomplete*="cc-" i],[aria-modal=true],dialog[open]');
  const clean = s => s.replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, " ").trim().slice(0, 100);
  if (location.protocol !== "https:" || unavailable())
    return null;
  const visible = el => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width/2, y = r.top + r.height/2;
    return r.width > 0 && r.height > 0 && el.contains(document.elementFromPoint(x,y)) &&
      getComputedStyle(el).visibility === "visible" && getComputedStyle(el).opacity !== "0";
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
  if (location.pathname !== "/results" || new URL(location.href).searchParams.get("search_query") !== expected)
    return null;
  const selector = "ytd-video-renderer a#video-title[href]";
  const first = document.querySelector(selector);
  if (!first || !visible(first) || first.closest("ytd-ad-slot-renderer,[hidden]")) return null;
  const rect = first.getBoundingClientRect(), href = first.href, title = clean(first.innerText);
  const url = new URL(href), video = url.searchParams.get("v");
  if (!title || url.origin !== location.origin || url.pathname !== "/watch" || !/^[\w-]{11}$/.test(video || "")) return null;
  let changed = false;
  const watcher = new MutationObserver(() => {changed = true;});
  watcher.observe(first, {attributes:true, childList:true, characterData:true, subtree:true});
  await new Promise(resolve => setTimeout(resolve, 90));
  watcher.disconnect();
  const after = first.getBoundingClientRect();
  if (changed || first !== document.querySelector(selector) || !visible(first) || first.href !== href ||
      unavailable() || location.pathname !== "/results" || new URL(location.href).searchParams.get("search_query") !== expected ||
      ["x","y","width","height"].some(k => Math.abs(rect[k]-after[k]) > 1)) return null;
  if (mode === "highlight") {
    const animation = first.animate([{outline:"3px solid #17c9a5"},{outline:"3px solid transparent"}], 1800);
    animation.onfinish = () => animation.cancel();
  }
  return {video, title};
}
