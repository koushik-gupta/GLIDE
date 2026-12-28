// Deterministic isolation checks. The Playwright test separately exercises real layout.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const first = {
  href:"https://www.youtube.com/watch?v=abcdefghijk",innerText:"Lesson",
  getBoundingClientRect:()=>({x:1,y:1,width:50,height:20}),
  closest:()=>null,contains:el=>el===first,
};
const location = new URL("https://www.youtube.com/results?search_query=glide");
const player = {paused:false,readyState:3,currentTime:1};
let protectedInput = false, covered = false;
const document = {
  hidden:true,hasFocus:()=>false,title:"Search",
  elementFromPoint:()=>covered ? null : first,
  querySelectorAll(){return [first];},
  querySelector(s){
    if (s.startsWith("input")) return protectedInput;
    if (s.startsWith("video")) return player;
    if (s.startsWith("ytd-")) return first;
    return null;
  }
};
const context = {URL,document,location,setTimeout,
  getComputedStyle:()=>({visibility:"visible",opacity:"1"}),
  MutationObserver:class {observe(){} disconnect(){}}
};
vm.runInNewContext(fs.readFileSync(__dirname+"/dom.js","utf8"),context);
const observe = context.observe;
(async()=>{
  assert.equal(await observe("candidate","glide"),null);
  assert.equal(await observe("highlight","glide",true),null);
  assert.equal(await observe("outline","",true),null);
  assert.equal((await observe("candidate","glide",true)).video,"abcdefghijk");
  const placeholder = {...first,href:"https://www.youtube.com/watch?v=qqqqqqqqqqq",
    getBoundingClientRect:()=>({width:0,height:0})};
  document.querySelectorAll=()=>[placeholder,first];
  first.innerText = "";
  first.getAttribute = key => key === "title" ? "Accessible lesson" : "";
  assert.equal((await observe("candidate","glide",true)).title,"Accessible lesson");
  first.innerText = "Lesson";
  const another = {...first,href:"https://www.youtube.com/watch?v=zzzzzzzzzzz"};
  document.querySelectorAll=()=>[first,first,another];
  assert.equal((await observe("candidate","glide",true,2)).video,"zzzzzzzzzzz");
  assert.equal(await observe("candidate","glide",true,3),null);
  covered = true;
  assert.equal((await observe("candidate","glide",true,1,true)).reason,"covered");
  context.innerHeight = 600; context.innerWidth = 800;
  first.getClientRects = () => [{top:710,left:10,width:50,height:20}];
  assert.equal((await observe("candidate","glide",true,1,true)).video,"abcdefghijk");
  delete first.getClientRects;
  assert.equal(await observe("candidate","glide",true),null);
  covered = false;
  const pending = observe("commit","glide",true);
  protectedInput = true;
  assert.equal(await pending,null);
  protectedInput = false;
  document.title = "Password manager";
  assert.equal(await observe("candidate","glide",true),null);
  document.title = "Lesson";
  location.href = "https://www.youtube.com/";
  assert.equal((await observe("candidate",null,true)).video,"abcdefghijk");
  assert.equal(await observe("candidate","glide",true),null);
  location.href = first.href;
  assert.equal((await observe("playing","abcdefghijk",true)).playing,true);
  assert.equal((await observe("playing","abcdefghijx",true)).playing,false);
  player.paused = true;
  assert.equal((await observe("playing","abcdefghijk",true)).playing,false);
})().catch(e=>{console.error(e);process.exitCode=1;});
