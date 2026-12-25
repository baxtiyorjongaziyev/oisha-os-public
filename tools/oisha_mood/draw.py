"""Oisha qahramoni: 6 holat, har biri uzluksiz aylanadigan qisqa animatsiya (skia -> ffmpeg)."""
import math, subprocess, sys, skia
W, H, S, FPS = 480, 400, 2, 30
TAU = math.tau
def C(h, a=1.0): h=h.lstrip('#'); return skia.Color(int(h[0:2],16),int(h[2:4],16),int(h[4:6],16),int(255*a))
def P(h, a=1.0, stroke=0):
    p=skia.Paint(AntiAlias=True, Color=C(h,a))
    if stroke: p.setStyle(skia.Paint.kStroke_Style); p.setStrokeWidth(stroke); p.setStrokeCap(skia.Paint.kRound_Cap); p.setStrokeJoin(skia.Paint.kRound_Join)
    return p
def ease(x): x=max(0,min(1,x)); return x*x*(3-2*x)
def seg(t,a,b): return ease((t-a)/(b-a))
def pulse(t,a,b,c,d): return seg(t,a,b)*(1-seg(t,c,d))
INK="#1D1B3A"
BODY=("#7B6CFF","#5443E0")
def body(c, dark=False):
    # xabar pufagi: yumaloq tana va pastda chapda dumcha
    p=skia.Path(); p.addRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(-98,-84,98,84),74,72))
    tail=skia.Path(); tail.moveTo(-84,28); tail.cubicTo(-88,66,-104,88,-120,96); tail.cubicTo(-92,102,-58,96,-38,78); tail.close()
    p=skia.Op(p,tail,skia.kUnion_PathOp)
    paint=skia.Paint(AntiAlias=True, Shader=skia.GradientShader.MakeLinear([skia.Point(-40,-90),skia.Point(50,95)],[C(BODY[0]),C(BODY[1])]))
    c.drawPath(p,paint)
    c.save(); c.clipPath(p,doAntiAlias=True)
    hl=skia.Paint(AntiAlias=True,Color=C("#FFFFFF",.16),MaskFilter=skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle,14)); c.drawOval(skia.Rect.MakeXYWH(-78,-86,110,48),hl)
    c.restore()
def doppi(c, tilt=0, lift=0):
    c.save(); c.translate(0,-78-lift); c.rotate(tilt)
    p=skia.Path(); p.moveTo(-60,12); p.lineTo(-50,-32); p.quadTo(-47,-43,-35,-45); p.quadTo(0,-54,35,-45); p.quadTo(47,-43,50,-32); p.lineTo(60,12); p.quadTo(0,-7,-60,12); p.close()
    c.drawPath(p,P("#191731"))
    c.save(); c.clipPath(p,doAntiAlias=True)
    band=skia.Path(); band.moveTo(-64,5); band.quadTo(0,-14,64,5); c.drawPath(band,P("#FFFFFF",1,3.2))
    for x in (-36,-12,12,36):   # qalampir gullari
        c.save(); c.translate(x,-25+abs(x)*.07); c.rotate(x*.35)
        q=skia.Path(); q.moveTo(0,12); q.cubicTo(-11,4,-7,-11,4,-10); q.cubicTo(11,-8,7,-1,3,-2); q.cubicTo(8,3,5,9,0,12); q.close(); c.drawPath(q,P("#FFFFFF")); c.restore()
    c.restore(); c.restore()
def eye(c,x,y,kind,look=(0,0),open_=1.0,side=1):
    c.save(); c.translate(x,y)
    if kind=="happy":
        p=skia.Path(); p.moveTo(-17,7); p.quadTo(0,-20,17,7); c.drawPath(p,P(INK,1,8))
    elif kind=="sleep":
        p=skia.Path(); p.moveTo(-17,-3); p.quadTo(0,14,17,-3); c.drawPath(p,P(INK,1,7))
        for i,(a,b) in enumerate(((17,-3),(10,5))): c.drawLine(a*side,b,(a+8-i*2)*side,b+6,P(INK,1,4.5))
    else:
        o=max(.07,open_)
        c.save()
        clip=skia.Path(); clip.addOval(skia.Rect.MakeLTRB(-21,-26,21,26)); 
        c.save(); c.clipRect(skia.Rect.MakeLTRB(-40,26-52*o,40,40),doAntiAlias=True)
        c.drawPath(clip,P("#FFFFFF")); c.clipPath(clip,doAntiAlias=True)
        c.drawCircle(look[0]*8,look[1]*9+2,15.5,P(INK)); c.drawCircle(look[0]*8+5.5,look[1]*9-4,5,P("#FFFFFF")); c.drawCircle(look[0]*8-5,look[1]*9+8,2.4,P("#FFFFFF",.85))
        c.restore()
        ly=26-52*o
        half=21*math.sqrt(max(0,1-(ly/26)**2))
        lid=skia.Path()
        if o>.93:
            lid.moveTo(-20,-9); lid.cubicTo(-15,-31,15,-31,20,-9)
            c.drawPath(lid,P(INK,1,5)); 
            c.drawLine(18*side,-14,27*side,-20,P(INK,1,4.5)); c.drawLine(13*side,-21,20*side,-29,P(INK,1,4.5))
        else:
            half=max(half,17); lid.moveTo(-half-2,ly); lid.lineTo(half+2,ly); c.drawPath(lid,P(INK,1,6)); c.drawLine((half+2)*side,ly,(half+10)*side,ly+3,P(INK,1,4.5))
        c.restore()
    c.restore()
def cheeks(c,a=.55):
    for x in (-66,66): c.drawOval(skia.Rect.MakeXYWH(x-13,22,26,15),P("#FF8FB8",a))
def mouth(c,kind,k=1.0,y=40):
    c.save(); c.translate(0,y)
    p=skia.Path()
    if kind=="laugh":
        w,h=25,14+16*k; p.moveTo(-w,-5); p.quadTo(0,2,w,-5); p.cubicTo(w-1,h,-w+1,h,-w,-5); p.close()
        c.drawPath(p,P(INK)); c.save(); c.clipPath(p,doAntiAlias=True); c.drawCircle(0,h*.95,14,P("#FF6E8E")); c.restore(); c.drawPath(p,P(INK,1,5))
    elif kind=="smile": p.moveTo(-14,-2); p.quadTo(0,13*k,14,-2); c.drawPath(p,P(INK,1,6))
    elif kind=="sad": p.moveTo(-17,9); p.quadTo(0,-10*k,17,9); c.drawPath(p,P(INK,1,6))
    elif kind=="flat": p.moveTo(-13,3); p.quadTo(2,-1,14,1+4*k); c.drawPath(p,P(INK,1,6))
    elif kind=="yawn":
        c.drawOval(skia.Rect.MakeLTRB(-13-4*k,-4-10*k,13+4*k,4+18*k),P(INK)); c.save(); o=skia.Path(); o.addOval(skia.Rect.MakeLTRB(-13-4*k,-4-10*k,13+4*k,4+18*k)); c.clipPath(o,doAntiAlias=True); c.drawCircle(0,24*k+4,12,P("#FF6E8E")); c.restore()
    elif kind=="o": c.drawOval(skia.Rect.MakeLTRB(-6,-4,6,8*k),P(INK))
    c.restore()
def brow(c,x,y,a,l=15):
    c.save(); c.translate(x,y); c.rotate(a); c.drawLine(-l,0,l,0,P(INK,1,6)); c.restore()
def hand(c,x,y,r=18):
    c.drawCircle(x,y,r,skia.Paint(AntiAlias=True,Shader=skia.GradientShader.MakeLinear([skia.Point(x-9,y-r),skia.Point(x+9,y+r)],[C("#8D80FF"),C("#5A49E6")])))
def shadow(c,x,y,w,a): c.drawOval(skia.Rect.MakeXYWH(x-w,y-9,2*w,18),P(INK,a))
def pose(c,x,y,sx,sy,rot=0,ay=92): c.translate(x,y+ay); c.rotate(rot); c.scale(sx,sy); c.translate(0,-ay)
def bg(c,col,blob):
    c.clear(C(col)); c.drawCircle(W/2,H*.56,172,P(blob))
GY=342
# ---------- holatlar ----------
def xursand(c,t):
    bg(c,"#FFD34E","#FFE07C")
    # ikki sakrash
    u=(t*2)%1; j=math.sin(math.pi*max(0,min(1,(u-.18)/.64))) if .18<u<.82 else 0
    sq=pulse(u,0,.1,.12,.2)+pulse(u,.8,.88,.9,1)
    cols=["#FF5D7D","#5443E0","#22B8A6","#FFFFFF","#FF8A3D"]
    for i in range(26):   # konfetti: butun son marta tushadi, halqa uzilmaydi
        x=(i*97.3)%W; sp=1+(i%2); y=((t*sp+i*.137)%1)*(H+60)-30; c.save(); c.translate(x+9*math.sin(TAU*(t*2+i*.31)),y); c.rotate(360*(t*(1+i%3)+i*.21)); 
        c.scale(1,.35+.65*abs(math.cos(TAU*(t+i*.17)))); p=P(cols[i%5]); (c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(-6,-4,12,8),2,2),p) if i%3 else c.drawCircle(0,0,5,p)); c.restore()
    shadow(c,W/2,GY,86-34*j,.20-.08*j)
    c.save(); rot=5*math.sin(TAU*t)*j; pose(c,W/2,GY-96-64*j,1+.10*sq-.05*j,1-.13*sq+.06*j,rot)
    a=j
    for s in (-1,1): hand(c,s*(104+12*a),24-86*a+6*math.sin(TAU*t*4)*a)
    body(c); cheeks(c,.75)
    for s in (-1,1): eye(c,s*38,-6,"happy")
    mouth(c,"laugh",.45+.55*j,34); doppi(c,4*math.sin(TAU*t),14*max(0,j-.5)*(1 if .5<u<.9 else .5)); c.restore()
def xafa(c,t):
    bg(c,"#AEBFDB","#BFCDE4")
    b=math.sin(TAU*t); 
    # bulut va yomgʻir
    cx=W/2+10*math.sin(TAU*t); cy=58
    for i in range(9):
        x=cx-66+i*16.5; k=(t*3+i*.37)%1; c.drawLine(x,cy+24+k*62,x-1.5,cy+36+k*62,P("#5E7FB8",(1-k)*.9,4.5))
    for dx,dy,r in ((-44,6,24),(-14,-10,32),(22,-4,28),(50,8,20)): c.drawCircle(cx+dx,cy+dy,r,P("#6F7F9E"))
    c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(cx-66,cy+4,cx+68,cy+30),13,13),P("#6F7F9E"))
    shadow(c,W/2,GY,96,.20)
    sob=.02*math.sin(TAU*t*4)*pulse(t,.35,.45,.75,.9)
    c.save(); pose(c,W/2,GY-90,1.05-.012*b,.93+.02*b+sob,-3+1.2*b)
    body(c); cheeks(c,.35)
    bl=1-pulse(t,.08,.11,.12,.16)
    for s in (-1,1):
        eye(c,s*38,-2,"open",(-.15,.75),.74*bl,s); brow(c,s*40,-37-1.5*b,s*20,13)
    mouth(c,"sad",.8+.2*b,40)
    for x,off in ((-46,0.0),(47,.5)):
        k=(t*2+off)%1; y=20+k*62; r=6.5*seg(k,0,.22)*(1-seg(k,.85,1))
        if r>.3:
            d=skia.Path(); d.moveTo(x,y-r*2); d.cubicTo(x+r*1.4,y-.2*r,x+r,y+r,x,y+r); d.cubicTo(x-r,y+r,x-r*1.4,y-.2*r,x,y-r*2); c.drawPath(d,P("#BFE6FF"))
    for s in (-1,1): hand(c,s*92,66+2*b,16)
    doppi(c,-7,-5); c.restore()
def zerikdi(c,t):
    bg(c,"#E6DCF6","#F0E9FB")
    # devor soati: mil loop ichida butun aylana
    c.save(); c.translate(394,92); c.drawCircle(0,0,42,P("#FFFFFF")); c.drawCircle(0,0,42,P("#5443E0",1,6))
    for i in range(12): c.save(); c.rotate(i*30); c.drawLine(0,-33,0,-29,P("#A79FDB",1,3)); c.restore()
    n=t*8; tick=(math.floor(n)+ease((n%1)/.25 if n%1<.25 else 1))/8
    c.save(); c.rotate(360*tick); c.drawLine(0,5,0,-27,P("#FF5D7D",1,3.6)); c.restore()
    c.drawLine(0,0,13,9,P(INK,1,5)); c.drawLine(0,0,-3,-19,P(INK,1,4.5)); c.drawCircle(0,0,4,P(INK)); c.restore()
    c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(-20,322,W+20,H+30),0,0),P("#C9B8EC")); c.drawRect(skia.Rect.MakeLTRB(0,322,W,328),P("#B6A2E2"))
    y_=pulse(t,.55,.64,.76,.86); b=math.sin(TAU*t)
    look=-.9*pulse(t,.02,.08,.2,.26)+.9*pulse(t,.28,.34,.46,.52)
    bl=1-pulse(t,.25,.27,.275,.3)
    c.save(); pose(c,W/2-26,GY-108,1+.01*b-.03*y_,1-.01*b+.07*y_,5-3*y_)
    body(c); cheeks(c,.4)
    for s in (-1,1): eye(c,s*38,-6,"open",(look,-.15 if look else .1),max(.07,(.56-.5*y_)*bl),s)
    for s in (-1,1): brow(c,s*39,-33-9*y_,-s*3*(1-y_)+s*9*y_,13)
    mouth(c,"yawn" if y_>.12 else "flat",y_ if y_>.12 else 1,38); doppi(c,5); c.restore()
    # stolda barmoq chertish
    for i in range(4):
        k=max(0,math.sin(TAU*(t*5)-i*.8)); hx=W/2+72+i*13; c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(hx-7,308-11*k,14,28),7,7),P("#6A5BF2"))
    c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(W/2+62,314,60,26),13,13),P("#5A49E6"))
    if y_<.99: hand(c,W/2-128,322,17)
def ishda(c,t):
    bg(c,"#BFEBDC","#D3F3E8")
    b=math.sin(TAU*t*2)
    for i in range(3):   # ish ketyapti belgilari
        k=(t+(0,.25,.5)[i])%1; a=pulse(k,0,.15,.7,1); x=W/2+(-150,150,-142)[i]+6*math.sin(TAU*(t+i*.3)); y=230-k*140
        c.save(); c.translate(x,y); c.scale(.7+.3*a,.7+.3*a)
        if i==0: q=skia.Path(); q.moveTo(-14,1); q.lineTo(-4,12); q.lineTo(16,-11); c.drawPath(q,P("#22A892",a,8))
        elif i==1:
            c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(-22,-16,44,32),12,12),P("#FFFFFF",a)); 
            for d in (-10,0,10): c.drawCircle(d,0,3.4,P("#5443E0",a))
        else:
            c.rotate(360*t)
            for g in range(8): c.save(); c.rotate(g*45); c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeXYWH(-4,-19,8,12),3,3),P("#FF8A3D",a)); c.restore()
            c.drawCircle(0,0,10.5,P("#FF8A3D",a,7))
        c.restore()
    shadow(c,W/2,GY,150,.14)
    c.save(); pose(c,W/2,GY-114,1,1+.012*b,1.5*math.sin(TAU*t))
    body(c); cheeks(c,.55); bl=1-pulse(t,.45,.48,.49,.53); lx=.55*math.sin(TAU*t*2)
    for s in (-1,1): eye(c,s*38,-12,"open",(lx,.7),bl,s)
    mouth(c,"smile",.8,24); doppi(c,2*math.sin(TAU*t)); c.restore()
    # noutbuk orqa tomoni
    for s in (-1,1): hand(c,W/2+s*88,306-7*max(0,math.sin(TAU*t*6+(0 if s>0 else math.pi))),17)
    c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(W/2-84,248,W/2+84,338),12,12),P("#2B2850")); c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(W/2-84,248,W/2+84,254),3,3),P("#FFFFFF",.12))
    c.drawRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(W/2-112,334,W/2+112,347),7,7),P("#3D3970"))
    c.save(); c.translate(W/2,293); q=skia.Path(); q.addRRect(skia.RRect.MakeRectXY(skia.Rect.MakeLTRB(-15,-12,15,12),10,10)); q.moveTo(-12,5); q.lineTo(-18,16); q.lineTo(-3,11); q.close(); c.drawPath(q,P("#FFFFFF",.75+.25*math.sin(TAU*t*2))); c.restore()
def uxlayapti(c,t):
    bg(c,"#1E2148","#282C5C")
    for i in range(22): 
        x=(i*83.7+20)%W; y=(i*47.9)%210+12; c.drawCircle(x,y,1.4+(i%3)*.7,P("#FFFFFF",.35+.45*(.5+.5*math.sin(TAU*(t+i*.27)))))
    m=skia.Path(); m.addCircle(92,84,34); n=skia.Path(); n.addCircle(107,74,30); c.drawPath(skia.Op(m,n,skia.kDifference_PathOp),P("#FFE07C"))
    b=math.sin(TAU*t); shadow(c,W/2,GY+2,112,.35)
    c.save(); pose(c,W/2-6,GY-106,1.05+.02*b,.93+.035*b,6); body(c); cheeks(c,.5)
    for s in (-1,1): eye(c,s*38,0,"sleep",side=s)
    mouth(c,"o",.8+.3*b,40); doppi(c,8,-3); c.restore()
    # koʻrpa
    q=skia.Path(); top=GY-38-4*b; q.moveTo(92,H); q.cubicTo(96,top+18,130,top,190,top+6); q.cubicTo(240,top+12,300,top-6,340,top+4); q.cubicTo(384,top+14,392,H-30,394,H); q.close(); c.drawPath(q,P("#FF7C96"))
    c.save(); c.clipPath(q,doAntiAlias=True)
    for i in range(7): 
        for j in range(3): c.drawCircle(118+i*44+(j%2)*22,top+36+j*30,5.5,P("#FFB3C1"))
    e=skia.Path(); e.moveTo(92,top+30); e.cubicTo(110,top+10,130,top+2,190,top+8); e.cubicTo(240,top+14,300,top-4,340,top+6); e.quadTo(376,top+14,390,top+44); c.drawPath(e,P("#FFFFFF",.9,13)); c.restore()
    for i in range(3):
        k=(t+i/3)%1; a=pulse(k,0,.15,.7,1); s=10+17*k; x=332+k*70+7*math.sin(TAU*k*1.5); y=196-k*140
        z=skia.Path(); z.moveTo(x-s/2,y-s/2); z.lineTo(x+s/2,y-s/2); z.lineTo(x-s/2,y+s/2); z.lineTo(x+s/2,y+s/2); c.drawPath(z,P("#C9C2FF",a,4+3*k))
def tinch(c,t):
    bg(c,"#FFDCCB","#FFE8DC")
    b=math.sin(TAU*t); shadow(c,W/2,GY,88,.16)
    w=pulse(t,.1,.2,.62,.74); wv=math.sin(TAU*t*5)*w
    bl=1-pulse(t,.8,.825,.83,.86)
    c.save(); pose(c,W/2,GY-98-3*(b+1),1-.012*b,1+.018*b,3*w)
    hand(c,-102,34+3*b); hand(c,104+22*w+13*wv,32-88*w); body(c); cheeks(c,.65)
    for s in (-1,1): eye(c,s*38,-6,"happy" if w>.6 else "open",(.1,0),bl,s)
    mouth(c,"laugh" if w>.6 else "smile",.15 if w>.6 else 1,38 if w<=.6 else 34); doppi(c,2*b); c.restore()
MOODS={"xursand":(xursand,2.0),"xafa":(xafa,3.0),"zerikdi":(zerikdi,5.0),"ishda":(ishda,3.0),"uxlayapti":(uxlayapti,4.0),"tinch":(tinch,3.0)}
def frame(fn,t):
    s=skia.Surface(W*S,H*S); c=s.getCanvas(); c.scale(S,S); fn(c,t); return s.makeImageSnapshot()
def render(name,out):
    fn,sec=MOODS[name]; n=int(sec*FPS)
    p=subprocess.Popen(["ffmpeg","-y","-loglevel","error","-f","rawvideo","-pix_fmt","rgba","-s",f"{W*S}x{H*S}","-r",str(FPS),"-i","-","-an","-vf",f"scale={W}:{H}:flags=lanczos,format=yuv420p","-c:v","libx264","-preset","veryslow","-crf","20","-movflags","+faststart",out],stdin=subprocess.PIPE)
    for i in range(n): p.stdin.write(frame(fn,i/n).toarray(colorType=skia.kRGBA_8888_ColorType).tobytes())
    p.stdin.close(); assert p.wait()==0
if __name__=="__main__":
    if sys.argv[1]=="sheet":
        ts=[.0,.14,.3,.45,.62,.8]; s=skia.Surface(W*6//2,H*len(MOODS)//2); c=s.getCanvas()
        for r,(k,(fn,_)) in enumerate(MOODS.items()):
            for q,t in enumerate(ts): c.drawImageRect(frame(fn,t),skia.Rect.MakeXYWH(q*W/2,r*H/2,W/2,H/2),skia.SamplingOptions(skia.FilterMode.kLinear,skia.MipmapMode.kLinear))
        s.makeImageSnapshot().save("sheet.png")
    else:
        for k in MOODS: render(k,f"{sys.argv[1]}/{k}.mp4")
