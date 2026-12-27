const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
let start, receive, reply, tab, snapshot, opened;
const port = {onDisconnect:{addListener(){}},onMessage:{addListener(fn){receive=fn;}},
  postMessage(m){reply=m;},disconnect(){}};
const chrome = {
  runtime:{connectNative(){return port;}},
  action:{setBadgeText(){},onClicked:{addListener(fn){start=fn;}}},
  tabs:{async query(){return [tab];},async create({url}){opened.push(url);return tab={id:opened.length,url};}},
  scripting:{async executeScript(){return [snapshot];}}
};
vm.runInNewContext(fs.readFileSync(__dirname+"/worker.js","utf8"),
  {chrome,importScripts(){},observe(){},URL,Date,encodeURIComponent});
async function run(op){
  reply=null;
  await receive({op,query:"cats & dogs",id:"task",until:Date.now()+1000});
  return reply;
}
async function setup(){
  opened=[];
  snapshot={documentId:"a",result:{video:"abcdefghijk",title:"Title"}};
  assert.ok((await run("search")).ok);
  assert.equal(opened[0],"https://www.youtube.com/results?search_query=cats%20%26%20dogs");
  assert.ok((await run("candidate")).ok);
}
(async()=>{
  start({id:1,url:"https://example.org"});
  for (const change of [()=>snapshot.documentId="b",()=>snapshot.result.video="zzzzzzzzzzz",
      ()=>snapshot.result.title="Different",()=>tab.id=3,()=>tab.url="https://evil.example/"]){
    await setup(); change();
    assert.ok((await run("commit")).failed);
    assert.equal(opened.length,1);
  }
  await setup();
  assert.ok((await run("commit")).ok);
  assert.equal(opened[1],"https://www.youtube.com/watch?v=abcdefghijk");
  assert.ok((await run("commit")).failed);
  assert.equal(opened.length,2);
})().catch(e=>{console.error(e);process.exitCode=1;});
