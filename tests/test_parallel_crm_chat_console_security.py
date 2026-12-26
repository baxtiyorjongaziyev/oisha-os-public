"""Actual page scripts, synthetic DOM, controllable promises; no network."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP

HARNESS = SETUP + r"""
const listeners=new Map(), timers=new Map();let timerId=0;
nodes.get("detail").addEventListener=(name,fn)=>listeners.set(name,fn);
context.setTimeout=fn=>{timers.set(++timerId,fn);return timerId;};
context.clearTimeout=id=>timers.delete(id);
""" + BOOT + r"""
const run=code=>vm.runInContext(code,context);
const texts=node=>[node.textContent,...(node.children||[]).flatMap(texts)].filter(Boolean);
const box=nodes.get("chats"), shown=()=>texts(box).filter(t=>t.startsWith("SYNTHETIC"));
const chat=(text="SYNTHETIC secret",extra={})=>({id:"c",channel:"Telegram",problem:"",more:true,
  messages:[{id:"m",at:1,side:"client",text,file:""}],...extra});
const snapshot=(c=chat())=>({chats:[c],unclear:0});
let pending=[], calls=[];
context.answer=path=>new Promise((resolve,reject)=>{calls.push(path);pending.push({resolve,reject});});
run("request=path=>answer(path); detailVersion=5; $('detail').open=true");
const flush=()=>new Promise(setImmediate);
async function seed(){const p=run("loadChats(1,5)");pending.shift().resolve(snapshot());await p;}
const olderButton=()=>box.children[1].children.find(x=>x.className==="chat-older");
const denial=()=>Object.assign(Error("synthetic denied"),{status:404});
"""

CASES = {
    "reopen_before_authorization": r"""
      await seed();const p=run("loadChats(1,5)");
      assert.deepEqual(shown(),[]);
      pending.shift().reject(denial());await p;
      assert.deepEqual(shown(),[]);
    """,
    "navigation_before_card_response": r"""
      await seed();const p=run("openLead(2)");
      assert.deepEqual(shown(),[]);
      pending.shift().reject(denial());await p;
      assert.deepEqual(shown(),[]);
    """,
    "close_clears_memory_and_dom": r"""
      await seed();nodes.get("detail").open=false;listeners.get("close")();
      assert.deepEqual(shown(),[]);assert.equal(run("chatView"),null);
    """,
    "older_denial_clears_every_chat": r"""
      await seed();const p=olderButton().onclick();
      pending.shift().reject(denial());await p;assert.deepEqual(shown(),[]);
    """,
    "old_page_after_close_is_ignored": r"""
      await seed();const p=olderButton().onclick();
      nodes.get("detail").open=false;listeners.get("close")();
      pending.shift().resolve(chat("SYNTHETIC late"));await p;
      assert.deepEqual(shown(),[]);assert.equal(run("chatView"),null);
    """,
    "permission_problem_is_authoritative": r"""
      await seed();const p=run("refreshChats(chatView)");
      pending.shift().resolve(snapshot(chat("",{problem:"synthetic no permission",messages:[],more:false})));
      await p;assert.deepEqual(shown(),[]);
    """,
    "empty_snapshot_removes_deleted_messages": r"""
      await seed();const p=run("refreshChats(chatView)");
      pending.shift().resolve(snapshot(chat("",{messages:[],more:false})));
      await p;assert.deepEqual(shown(),[]);
    """,
    "network_failure_drops_unverified_history": r"""
      await seed();const p=run("refreshChats(chatView)");
      pending.shift().reject(Object.assign(Error("synthetic unavailable"),{status:503}));
      await p;assert.deepEqual(shown(),[]);
    """,
    "malformed_snapshot_is_handled": r"""
      await seed();const p=run("refreshChats(chatView)");
      pending.shift().resolve({});await p;assert.deepEqual(shown(),[]);
      assert.ok(texts(box).some(x=>x.includes("Yozishmani")));
    """,
    "older_and_refresh_do_not_overlap": r"""
      await seed();const button=olderButton(), p=button.onclick(), n=calls.length;
      const refresh=run("refreshChats(chatView)");assert.equal(calls.length,n);await refresh;
      pending.shift().reject(denial());await p;assert.deepEqual(shown(),[]);
      await run("refreshChats(chatView)");assert.equal(calls.length,n);
    """,
    "refresh_and_older_do_not_overlap": r"""
      await seed();const button=olderButton(), p=run("refreshChats(chatView)"), n=calls.length;
      const older=button.onclick();assert.equal(calls.length,n);await older;
      pending.shift().reject(denial());await p;assert.deepEqual(shown(),[]);
    """,
    "late_refresh_cannot_overwrite_new_view": r"""
      const old=run("loadChats(1,5)"), newer=run("loadChats(2,5)");
      const a=pending.shift(), b=pending.shift();b.reject(denial());await newer;
      a.resolve(snapshot());await old;assert.deepEqual(shown(),[]);
    """,
    "polling_rejection_is_handled_and_drops_history": r"""
      await seed();let fail=true, rejection;
      process.on("unhandledRejection",e=>{rejection=e;});
      context.paintFailure=()=>{if(fail){fail=false;throw Error("Synthetic render failure");}};
      run("const realPaint=paintChats;paintChats=view=>{paintFailure();realPaint(view);}");
      [...timers.values()][0]();pending.shift().resolve(snapshot(chat("SYNTHETIC fresh")));
      await flush();await flush();
      assert.equal(rejection,undefined);assert.deepEqual(shown(),[]);
    """,
    "initial_refresh_rejection_is_handled": r"""
      let paints=0;
      context.paintFailure=()=>{if(++paints===2)throw Error("Synthetic render failure");};
      run("const realPaint=paintChats;paintChats=view=>{paintFailure();realPaint(view);}");
      const p=run("loadChats(1,5)");pending.shift().resolve(snapshot());await p;
      assert.deepEqual(shown(),[]);
      assert.ok(texts(box).some(t=>t.includes("render failure")));
    """,
}


@pytest.mark.parametrize("scenario", CASES)
def test_chat_lifecycle_security(scenario):
    node = shutil.which("node")
    assert node, "Node is required for chat security regressions"
    script = HARNESS + r"""
    let finished=false;
    process.on("beforeExit",()=>{if(!finished){console.error("Unfinished synthetic scenario");process.exitCode=1;}});
    (async()=>{
    """ + CASES[scenario] + r"""
      finished=true;
    })().catch(e=>{console.error(e);process.exit(1)});
    """
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "crm" / "templates"
    result = subprocess.run([node, "-"], input=script, text=True, cwd=templates,
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
