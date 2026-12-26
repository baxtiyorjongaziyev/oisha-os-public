"""Phone list view: one flat list of deals built by the real CRM scripts."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP

TEMPLATES = Path(__file__).resolve().parents[1] / "src" / "api" / "crm" / "templates"
DOM = r"""
const saved={};
context.localStorage={getItem:k=>saved[k]??null,setItem:(k,v)=>{saved[k]=v}};
const phone={matches:true,addEventListener(type,fn){this.changed=fn}};
context.matchMedia=query=>query.includes("max-width")?phone:{matches:false};
const plain=document.createElement;
document.createElement=tag=>{const node=plain(tag);node.prepend=(...a)=>node.children.unshift(...a);return node;};
for(const node of nodes.values())node.setAttribute=function(k,v){this[k]=v};
"""
CHECK = r"""
setImmediate(()=>{
    const board=nodes.get("board"),toggle=nodes.get("list-toggle");
    vm.runInContext(`data.pipelines=[{id:3,name:"P",_embedded:{statuses:[{id:2,name:"New",color:"#99ccff"},{id:4,name:"Empty"}]}}];
        const now=Date.now()/1000;
        data.leads=[{id:1,name:"Old",status_id:2,pipeline_id:3,created_at:100},{id:2,name:"Fresh",status_id:2,pipeline_id:3,created_at:200},
            {id:3,name:"Gone",status_id:2,pipeline_id:3,created_at:300,is_deleted:true}];
        data.cards={1:{contact:"A",due_at:null},2:{contact:"B",due_at:now-3*86400}};renderBoard()`,context);
    assert.equal(board["data-layout"],"columns");
    assert.ok(board.children[0].className.startsWith("column"));
    toggle.onclick();
    assert.equal(board["data-layout"],"list");
    assert.equal(toggle.textContent,"Ustunlar");
    const list=board.children.find(x=>x.className==="lead-list");
    const titles=list.children.map(r=>r.children.find(x=>x.className==="card-title").textContent);
    assert.deepEqual([...titles],["Fresh","Old"]);
    const line=row=>row.children[0].children.map(x=>x.textContent).filter(Boolean);
    assert.match(line(list.children[0])[0],/New$/);
    assert.equal(line(list.children[0])[1],"3 kun kechikkan");
    assert.equal(line(list.children[1])[1],"Vazifa yoʻq");
    assert.equal(list.children[0].children[0].children[0].style.backgroundColor,"#99ccff");
    assert.equal(Object.values(saved)[0],"1");
    // A wide screen always gets the columns, whatever was saved.
    phone.matches=false;phone.changed();
    assert.equal(board["data-layout"],"columns");
    phone.matches=true;phone.changed();
    assert.equal(board["data-layout"],"list");
    toggle.onclick();
    assert.equal(board["data-layout"],"columns");
    assert.equal(requests,1);
});
"""


def test_list_shows_every_deal_newest_first_and_remembers_choice():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    subprocess.run([node, "-"], input=SETUP + DOM + BOOT + CHECK, text=True, encoding="utf-8",
                   cwd=TEMPLATES, timeout=20, check=True)


def test_list_asset_is_served():
    route = (TEMPLATES.parent / "routes" / "parallel_crm.py").read_text(encoding="utf-8")
    assert '"parallel_list.js"' in route
