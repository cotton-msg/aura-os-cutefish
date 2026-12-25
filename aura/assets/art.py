#!/usr/bin/env python3
"""Generate original Aura OS artwork offline. Pillow + the open DejaVu Sans font."""
import math
from pathlib import Path
import sys
from PIL import Image, ImageDraw, ImageFont

def make(out):
    out.mkdir(parents=True, exist_ok=True)
    w, h = 1920, 1080
    im = Image.new("RGB", (w, h))
    pen = ImageDraw.Draw(im)
    # A quiet midnight field and layered refracted arcs, not upstream photography.
    for y in range(h):
        u = y/(h-1)
        pen.line((0,y,w,y), fill=(int(5+11*u),int(11+14*u),int(27+17*u)))
    pal = [(18,25,55),(55,37,110),(103,76,191),(111,146,238),(120,218,226)]
    for i in range(290):
        t=i/289
        k=min(int(t*4),3); f=t*4-k
        c=tuple(round(a+(b-a)*f) for a,b in zip(pal[k],pal[k+1]))
        pts=[]
        for x in range(-4,w+6,4):
            q=x/w
            y=h*(.28+.47*q+.19*math.sin(5.2*q-.8)-.57*t+
                 .24*math.sin(4.5*q+.6)*t+.19*q*q*t)
            pts.append((x,round(y)))
        pen.line(pts, fill=c, width=3)
    im.save(out/"first-light.jpg", quality=94, subsampling=0, optimize=True)
    scale=3
    logo=Image.new("RGBA",(320*scale,86*scale))
    d=ImageDraw.Draw(logo)
    def poly(pts,color): d.polygon([(x*scale,y*scale) for x,y in pts],fill=color)
    poly([(10,69),(39,10),(49,10),(36,39),(22,69)],"#9FCFFF")
    poly([(41,40),(50,20),(76,69),(59,69)],"#BAA3FF")
    font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",40*scale)
    d.text((92*scale,16*scale),"Aura OS",fill="#F5F1FF",font=font,stroke_width=0)
    logo.resize((320,86),Image.Resampling.LANCZOS).save(out/"mark.png")
if __name__=="__main__":
    make(Path(sys.argv[1]))
