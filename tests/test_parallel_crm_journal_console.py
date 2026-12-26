"""Exercise the actual console scripts on an isolated synthetic DOM without network calls."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP

SCRIPT = SETUP + r"""
const prop=id=>nodes.get(id);
let submit, closed, page=0, current=null, tracked=null, visibility=true, damaged=false;
let pending=null, writes=0, history=[], locks=[], urls=[];
prop("edit").addEventListener=(name,fn)=>{if(name==="submit")submit=()=>fn({preventDefault(){}});};
prop("detail").addEventListener=(name,fn)=>{if(name==="close")closed=fn;};
prop("detail").showModal=()=>{prop("detail").open=true;};
prop("name").focus=()=>{};
const change=(id,state,lead_id=1)=>({id,state,lead_id,changed_at:2,created_at:1,reason:null});
const json=body=>({ok:true,json:async()=>body});
const saved="d5249ce1-8b03-4426-b50d-a5dd5d61d00f";
context.crypto={randomUUID:()=>saved};
context.fetch=async(path,options)=>{
  urls.push(path);
  if(path.includes("/snapshot?")){
    if(damaged)throw Error("synthetic offline");
    const query=new URL("https://synthetic.invalid"+path).searchParams;
    page=Number(query.get("journal_offset"));
    const now=Math.floor(Date.now()/1000);
    return json({enabled:true,writeback:true,can_manage:false,can_write:true,seller_view:true,
      leads_fresh:true,leads_checked_at:now,sync:{state:"ready",checked_at:now},
      pipelines:[],users:[],leads:[{id:1,name:"Synthetic",status_id:2,pipeline_id:3}],
      offset:0,loaded_total:1,limit:200,operations:history,active_operations:locks,
      focus_visible:visibility,tracked_operation:tracked,
      operation_page:{offset:page,limit:100,total:201,active:106,review:5,verified:1,last_verified:2}});
  }
  if(options.method==="PATCH"){
    writes++;
    return new Promise((resolve,reject)=>{pending={resolve,reject};});
  }
  if(path.endsWith("/notes"))return json({notes:[]});
  const id=Number(path.split("/").at(-1));
  return json({lead:{id,name:"Synthetic "+id,pipeline_id:3,status_id:2,responsible_user_id:4},
      active_operation:current,contacts:[],companies:[],tasks:[]});
};
const run=code=>vm.runInContext(code,context);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
""" + BOOT + r"""
setImmediate(async()=>{
  assert.equal(prop("error").textContent,"");
  assert.equal(prop("journal-page").textContent,"1–100 / 201");
  assert.match(prop("journal-summary").textContent,/101 ta/);
  assert.doesNotMatch(prop("journal-summary").textContent,/Oisha yuborgan/);
  run("journalSummary({offset:0,total:12,limit:100,active:1,review:0,verified:11,last_verified:3,"+
    "delivery:{sent:6,leads:1,notes:2,tasks:3,last_sent:2,already_matched:1,recovered:2,legacy:2}})");
  const summary=prop("journal-summary").textContent;
  assert.match(summary,/Oisha yuborgan va qayta tekshirgan 6 ta/);
  assert.match(summary,/1 ta bitim tahriri, 2 ta izoh, 3 ta vazifa/);
  assert.match(summary,/1 ta.*avvaldan mos/);
  assert.match(summary,/2 ta.*noaniq/);
  assert.match(summary,/2 ta.*eski/);
  for(const [reason,pattern] of [
      ["lead_verified_after_send",/Bitim.*yuborildi/],
      ["note_verified_after_send",/Izoh.*yuborildi/],
      ["task_verified_after_send",/Vazifa.*yuborildi/],
      ["matched_before_send",/yuborilmadi/],
      ["matched_after_uncertain",/yuborilgani tasdiqlanmadi/],
      ["verified_by_readback",/yuborilgani nomaʼlum/]]){
    assert.match(run("operationText({state:'applied',reason:'"+reason+"'})"),pattern);
  }
  assert.match(run("operationText({state:'applied'})"),/nomaʼlum/);
  await run("load()");
  assert.equal(prop("journal-prev").disabled,true);
  prop("journal-next").onclick();await tick();
  assert.equal(page,100);
  assert.equal(prop("journal-page").textContent,"101–200 / 201");
  prop("journal-next").onclick();await tick();
  assert.equal(prop("journal-next").disabled,true);
  assert.equal(prop("journal-page").textContent,"201–201 / 201");
  locks=[change(saved,"conflict")];
  history=[change("other","sending",7)];
  await run("load()");
  assert.equal(prop("operations").children[0].children.length,3);
  // Locate the lead by its card class, independent of stage header widgets.
  const leadCard=prop("board").children[0].children.find(node=>node.className==="lead-card");
  assert.ok(leadCard,"the active lead is rendered");
  assert.ok(leadCard.children.some(node=>node.className==="pending"),"the active lead retains its pending badge");
  current=locks[0];
  await run("openLead(1)");
  assert.equal(prop("save").disabled,true);
  assert.match(prop("edit-status").textContent,/Tekshirish/);
  await submit();assert.equal(writes,0);
  // A refused edit can be dropped from the card itself.
  assert.equal(prop("edit-reset").hidden,false);
  assert.match(prop("edit-reset").textContent,/bekor/);
  locks=[];current=null;
  await prop("edit-reset").onclick();
  assert.ok(urls.some(url=>url.endsWith("/operations/"+saved+"/discard")));
  assert.equal(prop("save").disabled,false);
  assert.equal(prop("edit-reset").hidden,true);
  // A verified edit reopens the card ready for the next change.
  run("pendingEdit={request_id:"+JSON.stringify(saved)+"}");
  tracked={...change(saved,"applied"),reason:"lead_verified_after_send"};
  await run("load()");
  assert.ok(urls.some(url=>url.includes("focus_id=1&tracked="+saved)));
  await tick();await tick();
  assert.match(prop("edit-status").textContent,/Bitim.*yuborildi/);
  assert.equal(prop("save").disabled,false);
  // Only whole, non-negative amounts reach the server.
  for(const [typed,expected] of [["1 500 000",1500000],["1,500,000",1500000],["1500",1500],["0",0]]){
    prop("price").value=typed;
    assert.equal(run("cardPatch().price"),expected);
  }
  for(const typed of ["-5","1.5","1,5","15 00","12a"]){
    prop("price").value=typed;
    assert.throws(()=>run("cardPatch()"),/butun son/);
  }
  assert.equal(run("priceInput(1500000)"),"1 500 000");
  assert.equal(run("priceInput(null)"),"");
  prop("price").value="";
  tracked=null;locks=[change("replacement","conflict")];await run("load()");
  assert.match(prop("edit-status").textContent,/Tekshirish/);
  assert.equal(run("pendingEdit.request_id"),"replacement");
  locks=[];tracked=null;await run("load()");
  assert.match(prop("edit-status").textContent,/aniqlab/);
  assert.equal(prop("save").disabled,true);
  current=null;await run("openLead(1)");
  prop("name").value="Synthetic draft";
  await run("load()");
  assert.equal(prop("name").value,"Synthetic draft");
  assert.equal(prop("save").disabled,false);
  locks=[change("new","queued")];await run("load()");
  assert.equal(prop("save").disabled,true);
  assert.equal(prop("name").value,"Synthetic draft");
  damaged=true;await run("load()");damaged=false;
  assert.match(prop("edit-status").textContent,/Yangilash/);
  assert.equal(prop("save").disabled,true);
  locks=[];
  for(const failure of [false,true]){
    await run("openLead(1)");prop("name").value="Synthetic pending";
    const result=submit();await tick();await submit();
    assert.equal(prop("save").disabled,true);
    closed();await run("openLead(2)");
    prop("name").value="Independent draft";
    if(failure)pending.reject(Error("late error"));else pending.resolve(json(change(saved,"queued")));
    await result;
    assert.equal(prop("name").value,"Independent draft");
    assert.equal(prop("save").disabled,false);
    assert.doesNotMatch(prop("edit-status").textContent,/late error|kutilmoqda/);
  }
  assert.equal(writes,2);
  visibility=false;await run("load()");
  assert.equal(redirect,"/api/crm/parallel/console");
});
"""


def test_operation_paging_active_cards_and_late_edits():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src/api/crm/templates"
    subprocess.run([node, "-"], input=SCRIPT, text=True, encoding="utf8", cwd=templates, timeout=15, check=True)
