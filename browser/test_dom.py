"""Exercise the actual extension in Chromium on intercepted HTTPS fixtures."""
import json
from pathlib import Path
import os
import shutil
import sys
from time import time
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "ai" / "src"))
from agent_browser import automate
from agent_dynamic import plan
from agent_policy import Refused
from agent_runner import Runner
from agent_web import make


def main():
    with sync_playwright() as api:
        binary = os.getenv("GLIDE_TEST_CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
        browser = api.chromium.launch(executable_path=binary)
        ctx = browser.new_context()
        worker = ctx.new_page()
        ctx.route("**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body="""
          <h1>Catalog</h1><form role="search"><input type=search aria-label="Find"></form>
          <main></main><script>
            document.querySelector('form').onsubmit=e=>{
              e.preventDefault();
              setTimeout(()=>document.querySelector('main').innerHTML=Array.from({length:8},
              (_,i)=>'<article><h2><a href="/lesson/'+i+'">Lesson '+(i+1)+'</a></h2><span>₹'+
              (12-i)+'</span></article>').join(''),150);
            }
          </script>"""))
        worker.goto("https://store.example.org/worker")
        worker.set_content('<iframe src="/" style="width:900px;height:640px"></iframe>')
        page=worker.frames[1]
        # Headless shell has no extension API. Use a separate JS realm for
        # the real worker and bridge only the browser-owned methods.
        dom=(ROOT/"dom.js").read_text()
        worker.evaluate("""() => {
            const tabUrl=()=>frames[0].location.href;
            const back=()=>frames[0].history.back();
            const inject=args=>frames[0].eval("("+window.dom+")")(...args);
            window.importScripts=()=>{};
            window.chrome={
                action:{onClicked:{addListener(){}}},
                windows:{getCurrent:async()=>({id:1})},
                tabs:{
                    get:async()=>({id:1,windowId:1,url:await tabUrl(),active:true}),
                    query:async()=>[await chrome.tabs.get()],goBack:back
                },
                scripting:{executeScript:async({args})=>[
                    {documentId:"fixture",frameId:0,result:await inject(args)}]}
            };
        }""")
        worker.evaluate("() => {"+dom+"\n"+(ROOT/"worker.js").read_text()+
                        "\nwindow.dom=interact.toString();connection={windowId:1}; window.invoke=request;window.session=connection;}")
        def relay(ident, op, valid, **fields):
            return worker.evaluate("""async m=>{
                return await invoke(m,session)
            }""", dict(id=ident, op=op, until=int(time()*1000)+3000, **fields))
        def run(action, **args):
            step = make(action, args, " ".join(map(str,args.values())))
            return automate(step, lambda:True, relay, scope="session")
        def denied(action, **args):
            try:
                run(action, **args)
            except Refused:
                return
            raise AssertionError(action)
        runner = Runner()
        runner.browser = Mock()
        runner.mcp.tools = Mock(return_value=[])
        def model(*args, **kwargs):
            menu = json.loads(kwargs["system"].split("Available tools ")[1])
            ids = {row["name"]:row["id"] for row in menu}
            return json.dumps({"steps":[
                {"id":ids["Browser search"],"arguments":{"site":"store.example.org","value":"algebra"}},
                {"id":ids["Browser highlight"],"arguments":{"role":"result","position":6}}]})
        with patch("agent_dynamic.ask", model):
            flow = plan("Search store.example.org for algebra and highlight result six", 4, runner)
        assert flow.approval
        for step in flow.steps:
            assert automate(step,lambda:True,relay,scope="session").verified
        assert len(ctx.pages)==1 and page.locator("input").input_value()=="algebra"
        assert "Lesson 8" in run("compare",order="minimum").message
        assert "Lesson 1" in run("compare",order="maximum").message
        assert "Lesson 6" in run("read",role="heading").message
        assert run("click",role="result",position=6).verified
        assert page.url.endswith("/lesson/5")
        assert run("back").verified
        if not page.locator("article").count():
            assert run("search",value="algebra").verified
        assert run("click",role="result",position="next").verified
        assert page.url.endswith("/lesson/6")
        page.set_content("""
          <label>City<input></label><label>Region<select><option>West</option><option>East</option></select></label>
          <button aria-expanded="false" onclick="this.ariaExpanded='true'">Options</button>
          <button>Duplicate</button><button>Duplicate</button><button>Delete account</button>
          <div id=host></div><script>host.attachShadow({mode:'open'}).innerHTML=
            '<label>Topic<input></label>'</script>""")
        assert run("fill",name="City",value="Kolkata").verified
        assert run("fill",name="Topic",value="Music").verified
        assert run("choose",name="Region",value="East").verified
        assert run("click",name="Options").verified
        denied("click",name="Duplicate")
        denied("click",role="button",position=4)
        assert relay("a","begin",True,args={"action":"click","name":"Options"},scope="session")["started"]
        ticket=relay("a","prepare",True,scope="session")["ticket"]
        page.evaluate("()=>{let b=document.querySelector('button');b.replaceWith(b.cloneNode(true))}")
        assert relay("a","apply",True,scope="session",ticket=ticket)["error"]=="stale"
        page.set_content('<form action="https://other.example.org"><input type="search"></form>')
        denied("search",value="unshared")
        assert page.locator("input").input_value()==""
        page.set_content("""<div role=search><textarea aria-label="Search"></textarea>
            <button onclick="document.querySelector('h1').textContent='Results'">Search</button>
            </div><h1>Welcome</h1>""")
        assert run("search",value="history").verified
        page.set_content("""<label>Alerts<input type=checkbox></label>
            <div style="position:fixed;inset:0;background:gray"></div>""")
        denied("click",name="Alerts")
        assert not page.locator("input").is_checked()
        page.locator("div").evaluate("el=>el.remove()")
        assert run("click",name="Alerts").verified
        page.set_content('<input type=password><h1>Protected</h1>')
        denied("read")
        runner.close()
        ctx.close()


if __name__ == "__main__":
    main()
