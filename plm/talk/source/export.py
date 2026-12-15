import fitz, json, base64, re, zipfile
from html import escape
from pathlib import Path
from PIL import Image
out=Path('build')
out.mkdir(exist_ok=True)
Path('svg').mkdir(exist_ok=True)
Path('outlined').mkdir(exist_ok=True)
fonts=['/System/Library/Fonts/Supplemental/Arial'+a+'.ttf' for a in ['',' Bold']]
def rgb(s):return tuple(i/255 for i in bytes.fromhex(s[1:]))
def putfonts(p):
 for i,t in enumerate(fonts):p.insert_font(fontname='F'+str(i),fontfile=t)
title="Capability and Sample-Level Unlearning in Protein Foundation Models"
def save(doc,file,t=title):
 doc.set_metadata(dict(title=t,author='Trishita Mukherjee and Ayush Debnath',subject='SPAR • Fall 2026'))
 doc.subset_fonts()
 doc.save(out/file,garbage=4,deflate=True)
if __name__=='__main__':
 frames=json.load(open('layers.json'))
 doc=fitz.open()
 for i,f in enumerate(frames):

  p=doc.new_page(width=f['w'],height=f['h'])
  putfonts(p)
  p.draw_rect(p.rect,fill=rgb(f['bg']),color=None)
  svg=['<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="1600" height="900" viewBox="0 0 1600 900"><title>'+escape(f['name'])+'</title><rect width="1600" height="900" fill="'+f['bg']+'"/>']
  if i==7:svg[0]=svg[0].replace('1600','2880').replace('900','1620')
  for j,g in enumerate(f['groups']):
   svg.append('<g id="g'+str(j)+'-'+re.sub('[^a-zA-Z0-9]+','-',g['name'])+'">')
   for l in g['layers']:
    x,y,w,h,c,k,n=[l[v] for v in ['x','y','w','h','c','kind','name']]
    bb=fitz.Rect(x,y,x+w,y+h)
    assert p.rect.contains(bb),(i,bb)
    geom=f'x="{x:.3f}" y="{y:.3f}" width="{w:.3f}" height="{h:.3f}"'
    if k=='rect':
     r=l['r']
     p.draw_rect(bb,color=None,fill=rgb(c),radius=min(.4999,r/min(w,h)) or None)
     svg.append(f'<rect {geom} rx="{r}" fill="{c}"/>')
    elif k=='image':
     p.insert_image(bb,filename=n,keep_proportion=True)
     svg.append(f'<image {geom} xlink:href="data:image/png;base64,'+base64.b64encode(Path(n).read_bytes()).decode()+'"/>')
    else:
     b,s=l['bold'],l['size']
     y+=s*.924
     p.insert_text((x,y),n,fontsize=s,fontname='F'+str(b),color=rgb(c))
     svg.append(f'<text x="{x:.3f}" y="{y:.3f}" xml:space="preserve" fill="{c}" font-family="Arial, sans-serif" font-size="{s}" font-weight="{700 if b else 400}">{escape(n)}</text>')
   svg.append('</g>')
  svg.append('</svg>')
  slug=['cover','introduction','problem-statement','methodology','retention','full-mask-loss','markers','null-space','main-results-masking','gfp-results','vkor','retraining','marker-accuracy','restored-labels','conclusion'][i]
  Path('svg/%02d-%s.svg'%(i+1,slug)).write_text('\n'.join(svg))
 save(doc,'ESM2-Lightning-15.pdf')
 proof=Image.new('RGB',(1320,1275),'#9AABBD')
 for i,p in enumerate(fitz.open(out/'ESM2-Lightning-15.pdf')):
  if not i:p.get_pixmap(matrix=fitz.Matrix(.25,.25)).save('thumbnail.png')
  pix=p.get_pixmap(matrix=fitz.Matrix(.27,.27))
  proof.paste(Image.frombytes('RGB',(pix.width,pix.height),pix.samples),(4+(i%3)*440,6+(i//3)*255))
 proof.save('proof.png')
