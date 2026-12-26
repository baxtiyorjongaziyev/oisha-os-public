"""Execute the live task review assets on a local DOM with synthetic responses."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP


SCRIPT = SETUP + r"""
const node=id=>nodes.get(id), tick=()=>new Promise(resolve=>setImmediate(resolve));
let manager=true, failing=false, pending=[], calls=[], opened;
function response(body,status=200){return {ok:status===200,status,json:async()=>body};}
context.fetch=async(path,options)=>{
  assert.equal(options.method,undefined);
  if(path.includes("/snapshot?")){
    if(failing)return response({},503);
    const now=Math.floor(Date.now()/1000);
    return response({can_review_tasks:manager,enabled:true,can_manage:true,seller_view:false,
      leads_fresh:true,leads_checked_at:now,sync:{state:"ready",checked_at:now},leads:[],
      pipelines:[],operations:[],users:[],loaded_total:0,limit:200,offset:0});
  }
  assert.ok(path.includes("/task-links?"));
  calls.push(path);
  return new Promise(resolve=>pending.push(resolve));
};
const rows=(id,offset=0)=>response({items:[
  {id:String(id),category:"contacts",due:1000,parent_id:99,late:true,related_count:1,related_lead:321},
  {id:id+1,category:"closed",due:null,parent_id:123,late:null},
  {id:id+2,category:"unknown",due:null,parent_id:null,late:null}],
  counts:{contacts:1,closed:29,invalid:0,unknown:1,missing:0,companies:0,unlinked:0},
  category:"all",total:31,overdue:1,no_deadline:29,offset,limit:25,covered_until:101});
""" + BOOT + r"""
setImmediate(async()=>{
  assert.equal(node("error").textContent,"");
  const box=node("task-links"), list=node("task-link-list"), status=node("task-link-status");
  const run=code=>vm.runInContext(code,context);
  context.showLead=id=>{opened=id;};
  run("openLead=showLead");
  assert.equal(box.hidden,false);
  assert.equal(calls.length,0);
  box.open=true;box.ontoggle();
  pending.shift()(rows(1));await tick();
  assert.equal(list.children.length,3);
  assert.match(status.textContent,/31 ta/);
  assert.match(status.textContent,/1 ta.*kechikkan/);
  assert.match(list.children[0].children[0].textContent,/#1\b/);
  assert.match(list.children[0].children[1].textContent,/Kontakt #99/);
  assert.equal(list.children[0].children[1].onclick,undefined);
  list.children[0].children[1].children[1].onclick();
  assert.equal(opened,321);
  list.children[1].children[1].onclick();
  assert.equal(opened,123);
  assert.match(list.children[2].children[1].textContent,/nomaʼlum/);
  assert.equal(node("task-link-prev").disabled,true);
  node("task-link-next").onclick();
  assert.ok(calls.at(-1).includes("offset=25"));
  pending.shift()(rows(26,25));await tick();
  assert.equal(node("task-link-next").disabled,true);
  const filter=node("task-link-category");filter.value="closed";filter.onchange();
  assert.ok(calls.at(-1).includes("category=closed") && calls.at(-1).includes("offset=0"));
  assert.equal(list.children.length,0);
  box.open=false;box.ontoggle();
  pending.shift()(rows(55));await tick();
  assert.equal(list.children.length,0);
  box.open=true;box.ontoggle();
  node("task-link-refresh").onclick();
  pending.pop()(rows(100));await tick();
  pending.shift()(rows(200));await tick();
  assert.match(list.children[0].children[0].textContent,/#100\b/);
  node("task-link-refresh").onclick();
  pending.shift()(response({},503));await tick();
  assert.equal(list.children.length,0);
  assert.match(status.textContent,/tekshirib boʻlmadi/);
  node("task-link-refresh").onclick();
  failing=true;await run("load()");
  pending.shift()(rows(305));await tick();
  assert.equal(box.hidden,true);
  assert.equal(list.children.length,0);
  failing=false;await run("load()");
  box.open=true;box.ontoggle();
  manager=false;await run("load()");
  pending.shift()(rows(600));await tick();
  assert.equal(box.hidden,true);
  assert.equal(list.children.length,0);
  manager=true;await run("load()");
  box.open=true;box.ontoggle();
  pending.shift()(response({},403));await tick();
  assert.equal(redirect,"/api/crm/parallel/console");
  assert.equal(document.body.children.length,0);
});
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node required for the CRM console")
def test_manager_review_paging_deadlines_and_revocation():
    templates = Path(__file__).resolve().parents[1] / "src/api/crm/templates"
    result = subprocess.run(["node", "-"], input=SCRIPT, capture_output=True, encoding="utf-8",
                            cwd=templates, timeout=10, check=False)
    assert result.returncode == 0, result.stderr[-1500:]
