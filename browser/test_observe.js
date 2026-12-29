// Privacy checks must run before the first page read, even on history operations.
const assert=require("node:assert/strict");
const vm=require("node:vm");
const source=require("node:fs").readFileSync(__dirname+"/dom.js","utf8");
const document={title:"Project Apollo",querySelectorAll(){throw Error("unexpected read");}};
const location=new URL("https://example.org/");
const interact=vm.runInNewContext(source+"\ninteract",{location,document});
for (const phase of ["prepare","apply","verify","identity"]) {
  assert.equal(interact(phase,{action:"read"},"token",Date.now()+5000,["apollo"]).error,"protected");
  assert.equal(interact(phase,{action:"read"},"token",0,[]).error,"protected");
}
document.title="Public";
document.querySelectorAll=()=>[{matches:sel=>sel.includes("password")}];
assert.equal(interact("prepare",{action:"inspect"},"token",Date.now()+5000,[]).error,"protected");
