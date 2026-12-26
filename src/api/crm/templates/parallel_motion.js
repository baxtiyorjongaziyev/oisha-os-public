"use strict";
// Doska harakati: birinchi chiqish, joy almashish va tasdiq belgisi. Maʼlumotga taʼsir qilmaydi.
let cardNodes=new Map(), columnNodes=new Map(), boardView=null;
const justMoved=new Set();
const EASE="cubic-bezier(.2,.8,.2,1)";

function motionAllowed(){
  return typeof $("board").animate==="function" && !matchMedia("(prefers-reduced-motion: reduce)").matches;
}
// Faqat ekranda koʻrinib turgan kartalar oʻlchanadi.
function measureCards(){
  const spots=new Map();
  if(!motionAllowed())return spots;
  const frame=$("board").getBoundingClientRect();
  for(const [id,node] of cardNodes){
    const spot=node.getBoundingClientRect();
    if(spot.bottom>frame.top && spot.top<frame.bottom && spot.right>frame.left && spot.left<frame.right)spots.set(id,spot);
  }
  return spots;
}
function playEntrance(){
  const spots=[...measureCards()];
  if(!spots.length)return;
  const left=Math.min(...spots.map(([,s])=>s.left)), top=Math.min(...spots.map(([,s])=>s.top));
  for(const [id,spot] of spots){
    cardNodes.get(id).animate([{opacity:0,transform:"translateY(14px)"},{opacity:1,transform:"none"}],
      {duration:280,delay:Math.min(((spot.left-left)/6+(spot.top-top)/3),420),easing:EASE,fill:"backwards"});
  }
}
function playBoard(before,view){
  const fresh=view!==boardView;
  boardView=view;
  if(!motionAllowed())return;
  if(fresh){justMoved.clear();return playEntrance();}
  const after=measureCards();
  for(const [id,old] of before){
    const spot=after.get(id);
    if(!spot || moves.get(id)?.saving)continue;
    const dx=old.left-spot.left, dy=old.top-spot.top;
    if(dx || dy)cardNodes.get(id).animate([{transform:"translate("+dx+"px,"+dy+"px)"},{transform:"none"}],{duration:300,easing:EASE});
  }
  for(const [id,move] of moves){
    if(!move.saving || move.landed)continue;
    move.landed=true;
    cardNodes.get(id)?.animate([{opacity:.3,transform:"scale(1.05) rotate(1.2deg)"},{opacity:1,transform:"none"}],{duration:320,easing:EASE});
  }
  for(const id of justMoved)cardNodes.get(id)?.animate(
    [{boxShadow:"0 0 0 2px #4caf50",background:"#effaf0"},{boxShadow:"0 0 0 2px #4caf5000",background:"#fff"}],{duration:1200,easing:"ease-out"});
  justMoved.clear();
}
