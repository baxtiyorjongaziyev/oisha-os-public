"""Run the actual CRM scripts in page order with a synthetic DOM and no network."""
import shutil
import subprocess
from pathlib import Path

import pytest

SETUP = r"""
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const html = fs.readFileSync("parallel_crm.html", "utf8");
function element() {
    return {value:"", style:{}, parentElement:{}, children:[], addEventListener(){}, setAttribute(){},
            append(...args){this.children.push(...args)}, replaceChildren(...args){this.children=args}};
}
const nodes = new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(m=>[m[1],element()]));
const document = {body:element(),getElementById:id=>nodes.get(id), createElement:element};
let poll, requests = 0, state = "unavailable", redirect;
const context = vm.createContext({
    document, location:{replace:path=>{redirect=path}}, clearTimeout, setTimeout(){}, Option:function(){}, setInterval:fn=>{poll=fn},
    fetch: async path => {
        assert.ok(path.startsWith("/api/crm/parallel/snapshot?"));
        requests++;
        if(requests===5)return {ok:false,status:403,json:async()=>({})};
        const now = Math.floor(Date.now()/1000);
        return {ok:true, json:async()=>({
            enabled:true, writeback:true, leads_fresh:true, leads_checked_at:now,
            sync:{state,checked_at:now}, pipelines:[], operations:[], users:[],
            sales_assignment_gaps:0, sales_unmapped:1,
            followup:requests===3 ? {checked_at:now,selected:"all",items:{1:{state:"day",due_at:now-86400}},
                counts:{day:1,late:0,none:0,unknown:0,planned:0}} : null,
            leads:[{id:1, name:"Synthetic", status_id:2, pipeline_id:3, seller:"Synthetic",
                    assignment_status:path.includes("sales_access=true")?"unmapped":"absent"}],
            loaded_total:1, limit:200
        })};
    }
});
"""
BOOT = r"""
for (const [,file] of html.matchAll(/<script src="\/api\/crm\/parallel\/assets\/([\w.]+)"/g)) {
    vm.runInContext(fs.readFileSync(file,"utf8"),context,{filename:file});
}
"""
SCRIPT = SETUP + BOOT + r"""
setImmediate(()=>{
    assert.equal(requests,1);
    assert.equal(nodes.get("error").textContent,"");
    assert.ok(nodes.get("board").children[0].children.some(x=>x.className==="lead-card"));
    assert.equal(nodes.get("sales-gaps").hidden,false);
    const column=()=>nodes.get("board").children[0];
    const card=()=>column().children.find(x=>x.className==="lead-card");
    const label=()=>card().children.find(x=>x.className==="card-meta")?.textContent;
    assert.equal(card().children.some(x=>x.className==="amount"),false);
    assert.equal(card().children.some(x=>x.className?.startsWith("task-deadline")),false);
    assert.equal(label(),undefined);
    assert.equal(nodes.get("notice").className,"warn");
    assert.match(nodes.get("notice").textContent,/Sinxronlash tugamadi/);
    assert.equal(vm.runInContext("typeof reasons.quiet_hours_deferred",context),"string");
    assert.equal(vm.runInContext("typeof reasons.remote_read_unavailable",context),"string");
    state="ready";
    poll();
    setImmediate(()=>{
        assert.equal(requests,2);
        assert.equal(nodes.get("error").textContent,"");
        assert.equal(nodes.get("notice").className,"");
        nodes.get("sales-gaps").onclick();
        setImmediate(()=>{
            assert.equal(requests,3);
            assert.equal(nodes.get("error").textContent,"");
            assert.match(label(),/Faol akkauntga mosligi tasdiqlanmadi/);
            assert.equal(nodes.get("seller").disabled,true);
            assert.equal(nodes.get("task-filters").hidden,false);
            assert.match(nodes.get("task-filters").children[1].textContent,/24 soat kechikkan/);
            const badge=()=>card().children.find(x=>x.className?.startsWith("task-deadline"));
            assert.match(badge().className,/task-day/);
            nodes.get("task-filters").children[1].onclick();
            setImmediate(()=>{
                assert.equal(requests,4);
                assert.equal(nodes.get("task-filters").hidden,true);
                assert.equal(badge(),undefined);
                assert.equal(nodes.get("task-filters").children.length,0);
                document.body.append("synthetic cached data");
                poll();
                setImmediate(()=>{
                    assert.equal(redirect,"/api/crm/parallel/console");
                    assert.equal(document.body.children.length,0);
                    assert.equal(vm.runInContext("data",context),null);
                });
                assert.equal(nodes.get("error").textContent,"");
            });
        });
    });
});
"""


def test_console_boots_and_recovers_without_reloading():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "templates"
    subprocess.run([node, "-"], input=SCRIPT, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)


def test_read_block_does_not_offer_an_unchecked_duplicate_override():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "templates"
    script = SETUP + r"""
context.fetch=async path=>{
    requests++;
    return {ok:false,status:503,headers:{get:()=>"blocked"},json:async()=>({detail:"Synthetic read hold"})};
};
context.setInterval=(fn,ms)=>assert.equal(ms,60000);
""" + BOOT + r"""
setImmediate(async()=>{
    assert.equal(nodes.get("error").textContent,"Synthetic read hold");
    assert.match(nodes.get("notice").textContent,/Bitimlarni yuklab/);
    nodes.get("intake").open=true;
    await vm.runInContext("submitLead({},intakeRevision,false)",context);
    assert.equal(nodes.get("intake-status").textContent,"Synthetic read hold");
    assert.equal(nodes.get("intake-status").children.length,0);
    assert.equal(requests,2);
});
"""
    subprocess.run([node, "-"], input=script, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)


def test_console_requires_deliberate_choice_for_visible_website_request():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "templates"
    script = SETUP + BOOT + r"""
setImmediate(async()=>{
    const baseline = context.fetch, sent = [], notice = "Synthetic website request";
    context.fetch = async (path,options)=>{
        if(path.endsWith("/phone-check"))
            return {ok:true,json:async()=>({matched:true,website_match:true,contact_match:false,warning:notice})};
        if(path.endsWith("/leads")){
            sent.push(JSON.parse(options.body));
            return {ok:true,json:async()=>({lead_id:77})};
        }
        return baseline(path);
    };
    nodes.get("intake").open=true;
    nodes.get("intake").close=()=>{nodes.get("intake").open=false};
    nodes.get("intake-form").reset=()=>{};
    nodes.get("lead-name").value="Synthetic";
    nodes.get("lead-phone").value="+998900000000";
    const submit=()=>nodes.get("intake-form").onsubmit({preventDefault(){}});
    const status=nodes.get("intake-status");
    await submit();
    assert.equal(status.textContent.trim(),notice);
    assert.equal(sent.length,0);
    const stale=status.children.at(-1);
    nodes.get("lead-phone").value="+998900000001";
    nodes.get("intake-form").oninput();
    await stale.onclick();
    assert.equal(sent.length,0);
    await submit();
    await status.children.at(-1).onclick();
    assert.equal(sent.length,1);
    assert.equal(sent[0].phone,"+998900000001");
    assert.equal(sent[0].confirm_separate,true);
});
"""
    subprocess.run([node, "-"], input=script, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)


DRAG = SETUP + BOOT + r"""
setImmediate(async()=>{
    const run=code=>vm.runInContext(code,context), find=id=>nodes.get(id);
    const lead={id:1,name:"A One",revision:"r1",status_id:2,pipeline_id:3};
    const board=(status_id,ops=[])=>({writeback:true,can_write:true,account:{},users:[],pipelines:[{id:3,name:"P",_embedded:{statuses:[
        {id:1,name:"Unsorted",type:1},{id:2,name:"First"},{id:4,name:"Second"},{id:142,name:"Won"}]}}],
        sync:{state:"ready"},operations:ops,active_operations:ops,leads:[{...lead,status_id}],loaded_total:1,limit:200,offset:0});
    const sent=[];let next=board(2), reply={ok:true,json:async()=>({state:"queued"})};
    context.crypto={randomUUID:()=>"synthetic"};
    context.fetch=async(path,options)=>{
        if(options.method!=="PATCH")return {ok:true,json:async()=>next};
        sent.push([path,JSON.parse(options.body)]);return reply;
    };
    context.next=()=>next;
    const show=()=>run("data=next();renderBoard()");
    const at=()=>find("board").children.findIndex(c=>c.children.some(x=>x.className==="lead-card"));
    const allowed=(id,type=0)=>run(`dragged=data.leads[0];var ok=dropAllowed({id:${id},type:${type},pipeline_id:3});dragged=null;ok`);
    show();
    find("show-empty").checked=true;show();
    const first=at();
    assert.deepEqual([allowed(4),allowed(2),allowed(142),allowed(143),allowed(1,1)],[true,false,false,false,false]);

    // Sudrash paytida kelgan yangilanish kartani oʻchirmaydi.
    const before=find("board").children[0];
    run("dragged=data.leads[0];renderBoard()");
    assert.equal(find("board").children[0],before);
    run("dragged=null");

    next=board(2,[{id:"op",lead_id:1,state:"queued"}]);
    await run("moveLead(data.leads[0],4)");
    assert.deepEqual(sent,[["/api/crm/parallel/leads/1",{request_id:"synthetic",revision:"r1",patch:{status_id:4}}]]);
    assert.notEqual(at(),first);
    await run("moveLead(data.leads[0],2)");
    assert.equal(sent.length,1);
    next=board(4);await run("load()");
    assert.equal(run("moves.size"),0);
    assert.notEqual(at(),first);
    assert.equal(run("justMoved.has(1)"),true);
    run("justMoved.clear()");
    assert.equal(find("error").textContent,"");

    // amoCRM rad etsa, karta eski ustuniga sababi bilan qaytadi.
    next=board(2,[{id:"op",lead_id:1,state:"queued"}]);run("data={...next(),active_operations:[]}");
    await run("moveLead(data.leads[0],4)");
    next=board(2,[{id:"op",lead_id:1,state:"conflict",reason:"remote_changed"}]);await run("load()");
    assert.equal(at(),first);
    assert.match(find("error").textContent,/A One.*koʻchirilmadi/);
    assert.equal(run("justMoved.size"),0);

    next=board(2);show();
    reply={ok:false,status:409,json:async()=>({detail:"Synthetic conflict"})};
    await run("moveLead(data.leads[0],4)");
    assert.equal(at(),first);
    assert.equal(run("moves.size"),0);
    assert.match(find("error").textContent,/Synthetic conflict/);

    next={...board(2),can_write:false};show();
    assert.equal(run("movable(data.leads[0])"),false);
});
process.on("unhandledRejection",e=>{throw e});
"""


def test_dragging_a_card_sends_one_checked_stage_edit():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "templates"
    subprocess.run([node, "-"], input=DRAG, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)


TOUCH = SETUP + r"""
// Bosib turish va barmoq harakati uchun yetarli boʻlgan soxta sahifa.
let timers=[], frames=[];
Object.assign(context,{setTimeout:(fn,ms)=>timers.push({fn,ms}),clearTimeout:id=>{if(timers[id-1])timers[id-1].fn=()=>{}},
    requestAnimationFrame:fn=>frames.push(fn),performance:{now:()=>0},navigator:{},crypto:{randomUUID:()=>"synthetic"}});
const rich=node=>Object.assign(node,{isConnected:true,classes:new Set(),events:{},scrollLeft:0,
    getBoundingClientRect:()=>({left:0,top:0,right:300,bottom:600,width:300,height:600}),
    addEventListener(name,fn){this.events[name]=fn},closest(){return this},scrollIntoView(){this.shown=true},
    remove(){this.removed=true},cloneNode:()=>rich(element()),showModal(){this.open=true},close(){this.open=false}});
document.createElement=()=>{const node=rich(element());
    node.classList={add:c=>node.classes.add(c),remove:c=>node.classes.delete(c)};return node;};
for(const id of ["board","detail","stage-sheet"]){const node=rich(nodes.get(id));
    node.classList={add:c=>node.classes.add(c),remove:c=>node.classes.delete(c)};}
""" + BOOT + r"""
setImmediate(async()=>{
    const run=code=>vm.runInContext(code,context), find=id=>nodes.get(id), board=find("board");
    const lead={id:1,name:"A One",revision:"r1",status_id:2,pipeline_id:3};
    const page=can_write=>({writeback:true,can_write,account:{},users:[],pipelines:[{id:3,name:"P",_embedded:{statuses:[
        {id:1,name:"Unsorted",type:1},{id:2,name:"First"},{id:4,name:"Second"},{id:142,name:"Won"},{id:143,name:"Lost"}]}}],
        sync:{state:"ready"},operations:[],active_operations:[],leads:[{...lead}],loaded_total:1,limit:200,offset:0});
    const sent=[];let next=page(true);
    context.next=()=>next;
    context.fetch=async(path,options)=>{
        if(options.method==="PATCH")sent.push(JSON.parse(options.body));
        return {ok:true,json:async()=>next};
    };
    const show=()=>{run("moves.clear();data=next();renderBoard()");timers=[];frames=[];};
    const card=()=>run("cardNodes.get(1)");
    const event=(x,y,count=1)=>({target:card(),cancelable:true,stopped:false,preventDefault(){this.stopped=true},
        touches:Array(count).fill({clientX:x,clientY:y})});
    const fire=(name,e)=>{board.events[name](e);return e;};
    const press=()=>{fire("touchstart",event(100,100));timers.find(t=>t.ms===350).fn();};
    const aim=id=>{context.aimedColumn=()=>run(`columnNodes.get("3:${id}")`);run("aimedColumn=globalThis.aimedColumn");};
    find("show-empty").checked=true;show();

    // Oddiy surish kartani koʻtarmaydi va sahifa aylanishini toʻsmaydi.
    fire("touchstart",event(100,100));
    assert.equal(fire("touchmove",event(100,140)).stopped,false);
    timers.forEach(t=>t.fn());
    assert.equal(run("hold"),null);

    // Bosib turilsa karta koʻtariladi, doska yangilanmaydi, qoʻyilgach bitta tekshirilgan soʻrov ketadi.
    show();press();
    assert.equal(run("dragged.id"),1);
    assert.equal(fire("touchmove",event(200,100)).stopped,true);
    aim(4);
    assert.equal(fire("touchend",event(0,0,0)).stopped,true);
    assert.deepEqual(sent,[{request_id:"synthetic",revision:"r1",patch:{status_id:4}}]);
    assert.equal(run("dragged"),null);
    assert.equal(document.body.children.at(-1).removed,true);
    assert.equal(find("stage-sheet").open,undefined);
    await new Promise(setImmediate);

    // Oʻz ustuniga qoʻyish yoki uzilgan harakat hech narsa yubormaydi.
    for(const end of ["touchend","touchcancel"]){
        show();press();fire("touchmove",event(200,100));aim(2);fire(end,event(0,0,0));
        assert.equal(run("hold===null && dragged===null"),true);
    }
    assert.equal(sent.length,1);

    // Joyidan siljitmay qoʻyib yuborilsa roʻyxat ochiladi: yopish va saralanmagan bosqichlar yoʻq.
    show();press();fire("touchend",event(0,0,0));
    assert.equal(find("stage-sheet").open,true);
    const rows=find("sheet-list").children;
    assert.deepEqual(rows.map(r=>[r.children[1].textContent,!!r.disabled]),[["First",true],["Second",false]]);
    await rows[1].onclick();
    assert.equal(find("stage-sheet").open,false);
    assert.deepEqual(sent[1].patch,{status_id:4});

    // Kartada saqlanmagan yozuv boʻlsa, u yoʻqolmasin.
    show();
    run("selected=data.leads[0]");
    find("name").value=lead.name;find("stage").value="2";find("owner").disabled=true;
    find("activity-text").value="Synthetic";
    find("stage-open").onclick();
    assert.equal(find("stage-sheet").open,false);
    assert.match(find("edit-status").textContent,/Avval/);
    find("activity-text").value="";
    find("stage-open").onclick();
    assert.equal(find("stage-sheet").open,true);

    // Yozish ruxsati yoʻq boʻlsa, karta koʻtarilmaydi.
    next=page(false);show();
    fire("touchstart",event(100,100));timers.forEach(t=>t.fn());
    assert.equal(run("hold"),null);
    assert.equal(run("openStages(data.leads[0])"),false);
    assert.equal(sent.length,2);
});
process.on("unhandledRejection",e=>{throw e});
"""


def test_touch_move_follows_the_same_rules_as_the_mouse():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "templates"
    subprocess.run([node, "-"], input=TOUCH, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)


def test_simple_crm_uses_website_warning_and_does_not_send_on_cancel():
    import json

    from src.api.routes.simple_crm import _PAGE

    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    source = _PAGE.split("<script>", 1)[1].split("</script>", 1)[0]
    script = r"""
const assert=require("node:assert/strict"),vm=require("node:vm");
let accept=false, submit;
const nodes={},sent=[],warnings=[];
const document={
    querySelectorAll:()=>[],
    getElementById:id=>nodes[id]??={value:"",open:true,style:{},replaceChildren(){},close(){},reset(){},
        addEventListener:(event,fn)=>{if(event==="submit")submit=fn}}
};
const context=vm.createContext({document,setTimeout(){},
    window:{confirm:message=>{warnings.push(message);return accept}},
    fetch:async (path,options)=>{
        const result=path.endsWith("/phone-check")?{matched:true,website_match:true,warning:"Synthetic website"}:{columns:[]};
        if(path==="/api/simple-crm/leads")sent.push(JSON.parse(options.body));
        return {ok:true,json:async()=>result};
    }});
vm.runInContext(""" + json.dumps(source) + r""",context);
setImmediate(async()=>{
    document.getElementById("p").value="+998900000000";
    document.getElementById("n").value="Synthetic";
    const act=()=>new Promise(resolve=>{submit({preventDefault(){}});setImmediate(resolve)});
    await act();
    assert.equal(sent.length,0);
    assert.equal(warnings.length,1);
    assert.ok(warnings[0].startsWith("Synthetic website "));
    accept=true;
    await act();
    assert.equal(sent.length,1);
    assert.equal(sent[0].confirm_separate,true);
});
"""
    subprocess.run([node, "-"], input=script, text=True, encoding="utf8", timeout=10, check=True)

def test_visual_board_metrics_match_only_filtered_visible_leads():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "templates"
    script = SETUP + BOOT + r"""
setImmediate(()=>{
    vm.runInContext(`
        data={...data,can_manage:true,seller_view:false,account:{currency:"UZS"},
           cards:{1:{contact:"Synthetic contact",due_at:1}},
           pipelines:[{id:3,name:"Synthetic",_embedded:{statuses:[{id:2,name:"First",color:"#98cbff"},{id:4,name:"Second"}]}}],
           leads:[{id:1,name:"A One",price:1000,seller:"A",status_id:2,pipeline_id:3,assignment_status:"assigned"},
           {id:2,name:"Unassigned",price:null,status_id:4,pipeline_id:3,assignment_status:"absent"},
           {id:3,name:"B Two",price:"2500",seller:"B",status_id:2,pipeline_id:3,assignment_status:"assigned"},
           {id:4,name:"Deleted",price:9999,status_id:2,pipeline_id:3,is_deleted:true,assignment_status:"absent"}],
           loaded_total:100
        };
        renderBoard();
    `,context);
    const find=id=>nodes.get(id);
    assert.equal(find("metric-visible").textContent,"3");
    assert.match(find("metric-amount").textContent,/3[\s\u00a0\u202f]?500 soʻm/);
    assert.equal(find("metric-amount-note").textContent,"shu sahifada");
    assert.equal(find("metric-assignment").textContent,"1");
    assert.equal(find("metric-assignment-card").hidden,false);
    const first=find("board").children[0], head=first.children[0];
    assert.match(head.children[1].textContent,/2 ta bitim: 3[\s\u00a0\u202f]?500 soʻm/);
    assert.equal(head.style.borderBottomColor,"#98cbff");
    const card=first.children.find(x=>x.className==="lead-card");
    assert.equal(card.children[0].children[0].textContent,"Synthetic contact");
    assert.equal(card.children[1].textContent,"A One");
    assert.ok(card.children.find(x=>x.className==="card-tags").children.some(x=>x.className==="card-dot dot-late"));
    const fit=list=>vm.runInContext("fittingTags("+JSON.stringify(list)+").length",context);
    assert.equal(fit([]),0);
    assert.equal(fit(["Iliq","Mijoz","Oisha"]),3);
    assert.equal(fit(["Mijoz","Oisha analyzed","Facebook Lead Ads","Oisha"]),2);
    assert.equal(fit(["x".repeat(60),"Mijoz"]),1);
    find("seller").value="B";
    vm.runInContext("renderBoard()",context);
    assert.equal(find("metric-visible").textContent,"1");
    assert.match(find("metric-amount").textContent,/2[\s\u00a0\u202f]?500 soʻm/);
    assert.equal(find("metric-assignment").textContent,"0");
    vm.runInContext("data.can_manage=false; data.seller_view=true; data.account={}; renderBoard()",context);
    assert.equal(find("metric-assignment-card").hidden,true);
    assert.equal(find("metric-amount").textContent,"—");
    assert.match(find("metric-amount-note").textContent,/Valyuta/);
    find("seller").value="Other";
    vm.runInContext("renderBoard()",context);
    assert.equal(find("metric-visible").textContent,"0");
});
"""
    subprocess.run([node, "-"], input=script, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)

