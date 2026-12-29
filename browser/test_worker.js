const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const crypto = require("node:crypto");
const source = name => fs.readFileSync(__dirname + "/" + name, "utf8");
const mk = (id, url, options={}) => ({id,url,title:"Public",active:id===1,windowId:1,...options});
const tabs = [mk(1,"https://main.example.org/"),mk(2,"https://books.example.org/"),
  mk(3,"https://private.example.org/"),mk(4,"https://other.org/",{windowId:2}),
  mk(5,"https://other.org/",{incognito:true}),mk(6,"http://other.org/")];
let click, receive, granted=false, documentId="one", applications=0;
const responses=[];
const port={onMessage:{addListener:f=>receive=f},onDisconnect:{addListener(){}},
  postMessage:m=>responses.push(m),disconnect(){}};
const chrome={
  runtime:{connectNative:()=>port},
  action:{onClicked:{addListener:f=>click=f},setBadgeText(){}},
  permissions:{contains:async()=>granted},
  tabs:{query:async()=>structuredClone(tabs),get:async id=>structuredClone(tabs.find(t=>t.id===id)),
    create:async opts=>{const tab=mk(tabs.length+1,opts.url,opts);tabs.push(tab);return tab;},
    update:async id=>{for(const t of tabs)t.active=t.id===id;return tabs.find(t=>t.active);}},
  scripting:{executeScript:async ({target,args:[phase]})=>{
    if(target.documentIds && !target.documentIds.includes(documentId)) throw Error("stale");
    if(phase==="apply") applications++;
    const result=phase==="apply"?{applied:true}:phase==="verify"?{ok:true}:{target:"Item"};
    return [{frameId:0,documentId,result}];
  }}
};
const sandbox=vm.createContext({chrome,URL,crypto,TextEncoder,importScripts(){}});
vm.runInContext(source("dom.js")+"\n"+source("worker.js"),sandbox);
click(tabs[0]);
let id=0;
async function send(op,fields={}) {
  const n=responses.length;
  await receive({id,op,scope:"a",until:Date.now()+3000,background:true,...fields});
  return responses[n];
}
const begin=args=>{id++;return send("begin",{args,origin:args.site?"https://"+args.site:null});};
(async()=>{
  assert.equal((await begin({action:"tabs"})).rows.length,2);
  const args={action:"open",site:"books.example.org"};
  await begin(args);
  assert.equal((await send("prepare")).opened,false);
  assert.equal(tabs.length,6);
  assert.equal((await begin({...args,newTab:true})).error,"access");
  granted=true;
  await begin({...args,newTab:true});
  assert.equal((await send("prepare")).opened,true);
  assert.equal(tabs.length,7);
  assert.equal(tabs[0].active,true);
  await begin({action:"click",name:"Item"});
  const {ticket}=await send("prepare");
  assert.ok(ticket);
  documentId="two";
  assert.equal((await send("apply",{ticket})).error,"stale");
  assert.equal(applications,0);
  await begin({action:"switch",name:"main.example.org"});
  assert.ok((await send("prepare")).ok);
  await begin({action:"click",name:"Item"});
  const ref=await send("prepare");
  assert.ok((await send("apply",{ticket:ref.ticket})).applied);
  assert.equal((await send("apply",{ticket:ref.ticket})).error,"stale");
  assert.equal(applications,1);
  assert.ok((await send("verify",{ticket:ref.ticket})).ok);
  await begin({action:"click",name:"Item"});
  const pending=await send("prepare");
  await send("cancel");
  assert.equal(await send("apply",{ticket:pending.ticket}),undefined);
  assert.equal(applications,1);
  tabs[0].url="https://different.org/";
  assert.equal((await begin({action:"read"})).error,"stale");
  require("./test_observe.js");
})().catch(e=>{console.error(e);process.exitCode=1;});
