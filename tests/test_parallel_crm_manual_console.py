"""Synthetic delayed responses in an isolated browser model, no network."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node required")


def run(script):
    result = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8",
                            cwd=Path(__file__).resolve().parents[1] / "src/api/templates",
                            timeout=12, check=False)
    assert result.returncode == 0, result.stderr[-1000:]


def test_late_receipts_and_partial_confirmation_never_reset_a_new_draft():
    run(SETUP + BOOT + r"""
setImmediate(async()=>{
  const node=id=>nodes.get(id), original=context.fetch, tick=()=>new Promise(resolve=>setImmediate(resolve));
  let finish, sent=0, resets=0;
  const modal=node("intake"), form=node("intake-form"), status=node("intake-status");
  modal.close=()=>{modal.open=false;modal.onclose();};
  form.reset=()=>{resets++;};
  context.fetch=async(path,options)=>{
    if(path.endsWith("/phone-check"))return {ok:true,json:async()=>({matched:false})};
    if(path.endsWith("/leads")){
      sent++;
      return new Promise(resolve=>{finish=(body,ok=true,code=201)=>resolve({ok,status:code,json:async()=>body});});
    }
    return original(path,options);
  };
  const submit=()=>form.onsubmit({preventDefault(){}});
  const draft=()=>{modal.open=true;node("lead-name").value="Synthetic";node("lead-phone").value="+998000000001";};
  draft();
  let first=submit();await tick();
  await submit();assert.equal(sent,1);
  modal.close();draft();node("lead-name").value="Synthetic next";form.oninput();
  finish({ok:true,lead_id:991,note_saved:true});await first;
  assert.equal(resets,0);
  assert.equal(modal.open,true);
  assert.equal(node("lead-name").value,"Synthetic next");
  assert.doesNotMatch(node("notice").textContent,/991/);
  assert.equal(node("submit-intake").disabled,false);
  let second=submit();await tick();
  finish({ok:true,lead_id:true,note_saved:true});await second;
  assert.equal(resets,0);
  assert.match(status.textContent,/tasdiqlanmadi/);
  let third=submit();await tick();
  finish({detail:"Natija noaniq. Qayta yubormang."},false,409);await third;
  assert.equal(resets,0);
  assert.match(status.textContent,/Qayta yubormang/);
  let fourth=submit();await tick();
  finish({ok:true,lead_id:44,note_saved:false});await fourth;
  assert.equal(resets,1);
  assert.equal(modal.open,false);
  assert.match(node("notice").textContent,/izoh.*tasdiqlanmadi/i);
  assert.equal(sent,4);
});
""")


def test_simple_crm_ignores_creation_reply_after_close_and_reopen():
    from src.api.routes.simple_crm import _PAGE

    source = _PAGE.split("<script>", 1)[1].split("</script>", 1)[0]
    run(r"""
const assert=require("node:assert/strict"),vm=require("node:vm");
let submit,finish,resets=0;const nodes={};
const document={querySelectorAll:()=>[],
  getElementById:id=>nodes[id]??={value:"",open:true,style:{},replaceChildren(){},showModal(){this.open=true;},
    close(){this.open=false;this.onclose?.();},reset(){resets++;},
    addEventListener:(event,fn)=>{if(event==="submit")submit=fn}}};
const context=vm.createContext({document,setTimeout(){},fetch:async(path,options)=>{
  if(path==="/api/simple-crm/leads")return new Promise(resolve=>{finish=resolve});
  return {ok:true,json:async()=>path.endsWith("/phone-check")?{matched:false}:{columns:[]}};
}});
vm.runInContext(""" + json.dumps(source) + r""",context);
setImmediate(async()=>{
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const node=id=>document.getElementById(id);
  node("n").value="Synthetic";
  node("p").value="+998000000001";
  submit({preventDefault(){}});await tick();
  node("addDlg").close();node("addBtn").onclick();
  finish({ok:true,json:async()=>({ok:true,lead_id:123,note_saved:false})});await tick();
  assert.equal(resets,0);
  assert.equal(node("addDlg").open,true);
});
""")
