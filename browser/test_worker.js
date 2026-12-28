const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
let start, receive, reply, tab, snapshot, opened;
let existing = [], updates = [], options = [], scripts = [], active = {id:77,url:"https://example.org",active:true};
const port = {onDisconnect:{addListener(){}},onMessage:{addListener(fn){receive=fn;}},
  postMessage(m){reply=m;},disconnect(){}};
const chrome = {
  runtime:{connectNative(){return port;}},
  action:{setBadgeText(){},onClicked:{addListener(fn){start=fn;}}},
  tabs:{
    async query(filter){
      if (filter.url) {
        assert.equal(filter.url,"https://www.youtube.com/*");
        return existing;
      }
      return [tab.active ? tab : active];
    },
    async update(id,params){
      assert.equal(id,tab.id);
      updates.push(params);
      return tab={...tab,...params};
    },
    async get(id){assert.equal(id,tab.id);return tab;},
    async create(params){
      options.push(params);
      opened.push(params.url);
      return tab={id:opened.length,...params};
    }
  },
  scripting:{async executeScript(args){scripts.push(args);return [snapshot];}}
};
vm.runInNewContext(fs.readFileSync(__dirname+"/worker.js","utf8"),
  {chrome,importScripts(){},observe(){},URL,Date,encodeURIComponent});
async function run(op,rank,newTab=false){
  reply=null;
  await receive({op,rank,newTab,query:"cats & dogs",id:"task",until:Date.now()+1000});
  return reply;
}
async function setup(){
  opened=[]; updates=[];
  snapshot={documentId:"a",result:{video:"abcdefghijk",title:"Title"}};
  assert.ok((await run("search")).ok);
  assert.equal(opened[0],"https://www.youtube.com/results?search_query=cats%20%26%20dogs");
  assert.ok((await run("candidate")).ok);
}
(async()=>{
  start({...active,windowId:17});
  for (const change of [()=>snapshot.documentId="b",()=>snapshot.result.video="zzzzzzzzzzz",
      ()=>snapshot.result.title="Different",()=>tab.id=3,()=>tab.url="https://evil.example/"]){
    await setup(); change();
    assert.ok((await run("commit")).failed);
    assert.equal(opened.length,1);
  }
  await setup();
  assert.ok((await run("commit")).ok);
  assert.equal(updates.at(-1).url,"https://www.youtube.com/watch?v=abcdefghijk");
  assert.ok((await run("commit")).failed);
  assert.equal(opened.length,1);
  await setup();
  assert.ok((await run("select",2)).ok);
  assert.ok((await run("candidate")).ok);
  assert.equal(scripts.at(-1).args[3],2);
  assert.ok((await run("commit")).ok);
  assert.ok((await run("select",3)).ok);
  assert.ok((await run("select",4)).failed);
  await setup();
  assert.ok((await run("background_search", 3)).ok);
  assert.ok((await run("candidate")).ok);
  assert.equal(scripts.at(-1).args[3], 3);
  const count = opened.length;
  assert.ok((await run("background_search", 99)).failed);
  assert.equal(opened.length, count);
  await setup();
  tab.windowId=99;
  assert.ok((await run("select",1)).failed);
  async function background() {
    opened=[]; options=[]; scripts=[];
    snapshot={documentId:"abc",result:{video:"abcdefghijk",title:"Title"}};
    assert.ok((await run("background_search")).ok);
    assert.ok((await run("candidate")).ok);
    assert.equal(scripts.at(-1).args[2],true);
    assert.notEqual(scripts.at(-1).target.tabId,active.id);
  }
  for (const change of [()=>tab.active=true,()=>tab.incognito=true,()=>tab.windowId=44,
       ()=>tab.pendingUrl="https://example.org",()=>snapshot.documentId="other",
       ()=>snapshot.result.video="zzzzzzzzzzz",()=>tab.url="https://example.org"]){
    await background(); change();
    assert.ok((await run("commit")).failed);
    assert.equal(opened.length,1);
  }
  await background();
  await run("cancel");
  assert.ok((await run("commit")).failed);
  assert.equal(opened.length,1);
  await background();
  assert.ok((await run("commit")).ok);
  assert.equal(options.length,1);
  assert.ok(options.every(o=>o.active===false && o.windowId===17));
  snapshot={documentId:"watch",result:{playing:true}};
  assert.ok((await run("playing")).playing);
  assert.ok((await run("commit")).failed);
  assert.equal(opened.length,1);

  const yt = {id:20,windowId:17,active:true,url:"https://www.youtube.com/watch?v=abcdefghijk"};
  tab = yt;
  existing = [{...yt,id:21,active:false}, {...yt,id:22,incognito:true}, yt];
  assert.equal((await run("background_search")).reused,true);
  assert.equal(opened.length,1);
  assert.equal(tab.id,20);
  assert.equal(tab.active,true);
  assert.equal(tab.url,"https://www.youtube.com/results?search_query=cats%20%26%20dogs");
  assert.equal((await run("search",1,true)).reused,false);
  assert.equal(opened.length,2);
  tab = {...yt,windowId:32,active:false};
  existing = [tab];
  assert.equal((await run("background_search")).reused,true);
  assert.equal(tab.active,false);
  tab = {...tab,url:"https://example.org"};
  assert.ok((await run("search")).failed);
  assert.equal(opened.length,2);
  existing = [{...yt,incognito:true}];
  assert.equal((await run("search")).reused,false);
  assert.equal(opened.length,3);
})().catch(e=>{console.error(e);process.exitCode=1;});
