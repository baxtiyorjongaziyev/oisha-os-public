"""Run the real CRM scripts against an isolated DOM, no network."""
import shutil

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP
from tests.test_parallel_crm_manual_console import run


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_manager_delivery_totals_do_not_survive_lost_permission_or_unknown_coverage():
    run(SETUP + BOOT + r"""
setImmediate(async()=>{
  const node=id=>nodes.get(id), panel=node("meta-deliveries"), status=node("delivery-status");
  const list=node("delivery-counts"), check=node("check-deliveries");
  const manager={can_manage:true,can_review_deliveries:true,seller_view:false,leads_fresh:true};
  const draw=snapshot=>vm.runInContext("resetReceiptReview("+JSON.stringify(snapshot)+")",context);
  const report={total:6,matched:2,missing_key:1,other_key:1,other_deal:0,multiple:0,missing:1,deleted:0,
                unconfirmed:0,invalid:0,conflict:0,awaiting_sync:1,shared_targets:1,covered_until:1720000000};
  const note=node("delivery-notes"), groups=node("delivery-groups"), channels=node("delivery-channels");
  const channelText=()=>channels.children.map(li=>li.textContent).join(" ");
  const evidence={same:2,multiple:1,elsewhere:0,absent:1,same_without_key:1,covered_until:1720000000};
  let reply, calls=0;
  context.fetch=async path=>{
    calls++;
    assert.equal(path,"/api/crm/parallel/meta-deliveries");
    return reply;
  };
  const ok=body=>({ok:true,json:async()=>body});
  assert.equal(panel.hidden,true);
  draw(manager);
  assert.equal(node("meta-receipts").hidden,true);
  assert.equal(panel.hidden,false);
  assert.equal(calls,0);
  reply=ok(report);
  await check.onclick();
  assert.match(status.textContent,/6.*2/);
  const text=list.children.map(li=>li.textContent).join(" ");
  assert.match(text,/raqami.*1/i);
  assert.match(text,/topilmagan.*1/i);
  assert.match(text,/bir nechta ariza.*1/i);
  assert.doesNotMatch(text,/yoʻqolgan|undefined|null/i);
  assert.match(note.textContent,/boʻlmadi/);
  assert.match(channelText(),/tekshirib boʻlmadi/);
  const flags={both:2,sheets_only:1,telegram_only:1,neither:1,unknown:1,matched_gaps:2,
               at_limit:1,history_paused:1,retry_limit:10,retry_unknown:1,oldest_update:1720000000,latest_update:1720000100};
  report.channels=flags;
  reply=ok(report);
  await check.onclick();
  assert.match(channelText(),/Google Sheets tasdigʻi bor, Telegram tasdigʻi yoʻq/);
  assert.match(channelText(),/Telegram tasdigʻi bor, Google Sheets tasdigʻi yoʻq/);
  assert.match(channelText(),/ikkala kanal tasdigʻi ham yoʻq/);
  assert.match(channelText(),/3 ta arizadan 2 tasida CRM/);
  assert.match(channelText(),/1 ta eski ariza.*ataylab toʻxtatilgan.*Qayta yubormang/);
  assert.match(channelText(),/1 ta arizada qayta urinish/);
  assert.match(channelText(),/holati nomaʼlum/);
  assert.match(channelText(),/yangilangan vaqt/);
  assert.doesNotMatch(channelText(),/undefined|null|yuborilmadi|yoʻqolgan/);
  for (const patch of [{both:3},{sheets_only:-1},{at_limit:2},{history_paused:2,at_limit:0},{matched_gaps:3},{neither:true},{retry_limit:null}]) {
    reply=ok({...report,channels:{...flags,...patch}});
    await check.onclick();
    assert.equal(channels.children.length,1);
    assert.match(channelText(),/tekshirib boʻlmadi/);
    assert.match(status.textContent,/6.*2/);
  }
  reply=ok({...report,channels:{...flags,latest_update:null}});
  await check.onclick();
  assert.doesNotMatch(channelText(),/yangilangan vaqt/);
  reply=ok({...report,notes:evidence});
  await check.onclick();
  assert.match(note.textContent,/4 ta ariza.*izohida 2 ta.*1 tasida Meta.*bir nechta bitim izohida 1 ta/i);
  for (const patch of [{same_without_key:2},{same:-1},{absent:2},{multiple:null},{covered_until:0}]) {
    reply=ok({...report,notes:{...evidence,...patch}});
    await check.onclick();
    assert.match(note.textContent,/boʻlmadi/);
    assert.match(status.textContent,/6.*2/);
  }
  assert.equal(groups.children.length,0);
  const details={all_closed:0, one_open:1, many_open:0, unknown_stage:0,
                 common:0, no_common:0, unknown_links:1, outside:0, other_only_open:1};
  report.notes={...evidence,groups:details};
  reply=ok(report);
  await check.onclick();
  const rows=groups.children.map(li=>li.textContent).join(" ");
  assert.match(rows,/1 ta arizada jurnaldagi bitim yopiq/);
  assert.match(rows,/kontaktlarni toʻliq tekshirib boʻlmadi/);
  for (const bucket of ["other_deal","multiple"]) {
    reply=ok({...report,missing_key:0,[bucket]:1});
    await check.onclick();
    assert.match(note.textContent,/1 tasida Meta maydoni/);
    assert.match(groups.children.map(li=>li.textContent).join(" "),/jurnaldagi bitim yopiq/);
  }
  for (const patch of [{common:1},{outside:1},{one_open:null},{other_only_open:-1},{many_open:1}]) {
    reply=ok({...report,notes:{...evidence,groups:{...details,...patch}}});
    await check.onclick();
    assert.equal(groups.children.length,1);
    assert.match(groups.children[0].textContent,/guruhlab boʻlmadi/);
  }
  for (const invalid of [{...report,invalid:null},{...report,total:9},{...report,covered_until:null},
                         {...report,matched:-1},{...report,missing_key:"1"},{...report,matched:true}]) {
    reply=ok(invalid);
    await check.onclick();
    assert.equal(list.children.length,0);
    assert.equal(channels.children.length,0);
    assert.equal(groups.children.length,0);
    assert.equal(note.textContent,"");
    assert.doesNotMatch(status.textContent,/6|2/);
    assert.match(status.textContent,/boʻlmadi/);
  }
  reply={ok:false,status:503,json:async()=>({detail:"PRIVATE"})};
  await check.onclick();
  assert.doesNotMatch(status.textContent,/PRIVATE|0/);
  let finish;
  reply=new Promise(done=>{finish=done;});
  const old=check.onclick();
  assert.equal(check.disabled,true);
  draw({...manager,seller_view:true});
  finish(ok(report));await old;
  assert.equal(channels.children.length,0);
  assert.equal(groups.children.length,0);
  assert.equal(note.textContent,"");
  assert.equal(panel.hidden,true);
  assert.equal(list.children.length,0);
  assert.equal(status.textContent,"");
  for(const override of [{can_review_deliveries:false},{can_manage:false},{}]){
    draw(manager);reply=ok(report);await check.onclick();
    if(Object.keys(override).length)draw({...manager,...override});
    else {
      context.fetch=async()=>{throw new Error("synthetic offline");};
      await vm.runInContext("load(false)",context);
    }
    assert.equal(note.textContent,"");
    assert.equal(groups.children.length,0);
    assert.equal(channels.children.length,0);
    assert.equal(panel.hidden,true);
    assert.equal(list.children.length,0);
    assert.equal(status.textContent,"");
  }
});
""")
