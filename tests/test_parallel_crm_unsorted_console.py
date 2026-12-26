"""Run the board with synthetic incoming requests on a local DOM. No network."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP

SCRIPT = SETUP + BOOT + r"""
setImmediate(async()=>{
  const run=code=>vm.runInContext(code,context), board=nodes.get("board"), tick=()=>new Promise(r=>setImmediate(r));
  const text=node=>[node.textContent||"",...(node.children||[]).map(text)].join(" ");
  const find=(node,label)=>node.textContent===label&&node.onclick?node:(node.children||[]).map(c=>find(c,label)).find(Boolean);
  const item=(uid,extra={})=>({uid,lead_id:501,name:"Synthetic "+uid,source:"Telegram",text:"Hello",created_at:1000,operation:null,...extra});
  const now=Math.floor(Date.now()/1000);
  let unsorted={checked_at:now,total:2,target:"New",can_act:true,
    items:[item("u1"),item("u2",{operation:{id:"op",state:"conflict",reason:"remote_changed"}})]};
  const page=()=>({writeback:true,can_write:true,can_manage:true,account:{},users:[],source_url:"https://synthetic.test",
    pipelines:[{id:3,name:"P",_embedded:{statuses:[{id:1,name:"Unsorted",type:1},{id:2,name:"First"}]}}],
    sync:{state:"ready"},operations:[],active_operations:[],loaded_total:0,limit:200,offset:0,leads:[],unsorted});
  const sent=[], timers=[];let state="queued";
  context.crypto={randomUUID:()=>"synthetic"};
  context.setTimeout=fn=>{timers.push(fn);return 1;};
  context.page=page;
  context.fetch=async(path,options)=>{
    if(options.method==="POST")sent.push([path,options.body&&JSON.parse(options.body)]);
    if(path.includes("/unsorted/operations/"))return {ok:true,json:async()=>({state,reason:"unsorted_decline_verified"})};
    return {ok:true,json:async()=>path.includes("/snapshot")?page():{}};
  };
  const show=()=>run("data=page();renderBoard()");
  nodes.get("pipeline").value="3";nodes.get("show-empty").checked=true;show();
  const column=()=>board.children.find(c=>c.className==="column unsorted");
  assert.equal(board.children[0],column());
  assert.equal(board.children.length,2);
  assert.match(text(column()),/Saralanmagan.*2 ta ariza/);
  assert.match(text(column().children[2]),/amoCRM’da bitim o‘zgargan/);
  assert.equal(find(column().children[2],"Qabul qilish"),undefined);
  assert.equal(column().children[1].children[1].href,"https://synthetic.test/leads/detail/501");

  // Tasdiqlamaguncha hech narsa yuborilmaydi.
  const opened=[];
  context.document.body.append=d=>{d.showModal=()=>opened.push(d);d.close=()=>{d.closed=true;};};
  find(column(),"Rad etish").onclick();
  assert.equal(sent.length,0);
  assert.match(text(opened[0]),/oʻchiriladi\. Buni Oishadan qaytarib boʻlmaydi/);
  find(opened[0],"Orqaga").onclick();
  assert.equal(opened[0].closed,true);
  assert.equal(sent.length,0);
  find(column(),"Rad etish").onclick();
  await find(opened[1],"Rad etish").onclick();
  assert.deepEqual(sent,[["/api/crm/parallel/unsorted/u1",{request_id:"synthetic",action:"decline",confirmed:true}]]);
  assert.equal(opened[1].closed,true);
  await timers.pop()();
  state="applied";unsorted={...unsorted,total:0,items:[]};
  await timers.pop()();
  assert.match(nodes.get("notice").textContent,/Ariza rad etildi va amoCRMʼda tekshirildi/);
  assert.equal(timers.length,0);

  show();assert.match(text(column()),/0 ta ariza/);
  nodes.get("show-empty").checked=false;show();assert.equal(column(),undefined);
  unsorted={...unsorted,checked_at:now-7200,total:1,can_act:false,items:[item("u3")]};show();
  assert.match(text(column()),/Oxirgi tekshiruv/);
  assert.equal(find(column(),"Qabul qilish"),undefined);
  nodes.get("seller").value="Synthetic";show();assert.equal(column(),undefined);
  nodes.get("seller").value="";unsorted=null;show();assert.equal(column(),undefined);
});
"""


def test_unsorted_column_and_confirmation():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    templates = Path(__file__).resolve().parents[1] / "src/api/crm/templates"
    subprocess.run([node, "-"], input=SCRIPT, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)
