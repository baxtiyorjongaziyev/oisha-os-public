"""Exercise the manager-only receipt summary with the real templates and synthetic data."""
import shutil

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP
from tests.test_parallel_crm_manual_console import run


@pytest.mark.skipif(not shutil.which("node"), reason="Node required")
def test_link_counts_clear_on_lost_coverage_error_or_scope_change():
    run(SETUP + BOOT + r"""
setImmediate(async()=>{
  const node=id=>nodes.get(id), box=node("intake-links"), label=node("intake-link-summary"),
    detail=node("intake-link-detail"), warning=node("intake-review");
  const links={verified:8,matched:3,missing:2,deleted:1,invalid:2,shared_deals:1};
  const snapshot={can_manage:true,seller_view:false,leads_fresh:true,intake_links:links};
  const draw=body=>vm.runInContext("showIntakeLinks("+JSON.stringify(body)+")",context);
  assert.equal(box.hidden,true);
  draw(snapshot);
  assert.equal(box.hidden,false);
  assert.match(label.textContent,/8.*3/);
  assert.match(detail.textContent,/topilma.*2/i);
  assert.match(detail.textContent,/oʻchirilgan.*1/i);
  assert.match(detail.textContent,/mos kelma.*2/i);
  assert.match(detail.textContent,/bir nechta.*1/i);
  assert.doesNotMatch(detail.textContent,/dublikat/i);
  vm.runInContext("showIntakeReview({invalid_link:2,invalid_record:5})",context);
  assert.match(warning.textContent,/2.*5/);
  draw({...snapshot,leads_fresh:false});
  assert.doesNotMatch(label.textContent+detail.textContent,/8|3/);
  assert.match(label.textContent,/yangilan/i);
  draw({...snapshot,intake_links:null});
  assert.match(label.textContent,/tekshirib boʻlmadi/);
  for (const override of [{seller_view:true},{can_manage:false},{intake_links:undefined}]){
    draw(snapshot);
    box.open=true;
    draw({...snapshot,...override});
    assert.equal(box.hidden,true);
    assert.equal(box.open,false);
    assert.equal(label.textContent+detail.textContent,"");
  }
  draw(snapshot);
  context.fetch=async()=>{throw new Error("offline");};
  await vm.runInContext("load(false)",context);
  assert.equal(box.hidden,true);
  assert.equal(label.textContent+detail.textContent,"");
});
""")
