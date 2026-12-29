const access = {origins:["https://*/*"]};
async function show() {
  document.querySelector("output").textContent = await chrome.permissions.contains(access) ?
    "Multi-site access enabled" : "Current tab access";
}
document.querySelector("#allow").onclick = () => chrome.permissions.request(access).then(show);
document.querySelector("#remove").onclick = () => chrome.permissions.remove(access).then(show);
show();
