"""Draw sample-level diagrams from Tables 2 and 5 and the classifier audit.
Requires PyMuPDF, Arial (or set FIGURE_FONT_DIR), and Pillow for the thumbnail.
Use --export DIR for SVG, preview, and editable-layer data for the .fig export.
"""
import sys, os, json, html
from pathlib import Path
import fitz
OUT=Path(__file__).resolve().parent
EXPORT=Path(sys.argv[2]) if sys.argv[1:2]==['--export'] else None
if EXPORT: EXPORT.mkdir(exist_ok=True,parents=True)
FONTS=Path(os.getenv('FIGURE_FONT_DIR','/System/Library/Fonts/Supplemental'))
fonts=[fitz.Font(fontfile=str(FONTS/f)) for f in ('Arial.ttf','Arial Bold.ttf')]
navy,muted,teal,blue,rust='#152E44','#425F72','#006B60','#28529A','#AE4515'
paper,sea,sky,sand,white,line='#F0F4F7','#E0F3EF','#E8EFFB','#FCEEE4','#FFFFFF','#CAD7DF'
W,H=1000,330
frames=[]
def group(name):
    global layers
    layers=[]
    frames[-1]['groups'].append(dict(name=name,layers=layers))
def rect(x,y,w,h,c,name='Shape',r=0):
    layers.append(dict(kind='rect',name=name,x=x,y=y,w=w,h=h,c=c,r=r))
def dot(x,y,r,c,name='Point'):
    rect(x-r,y-r,r*2,r*2,c,name,r)
def txt(x,y,s,size=20,c=navy,b=0,a='left'):
    w=fonts[b].text_length(s,fontsize=size)
    x=x-{'left':0,'mid':w/2,'right':w}[a]
    assert 0<=x and x+w<=W,(s,x,w)
    layers.append(dict(kind='text',name=s,x=x,y=y-size*.58,w=w,h=size*1.16,c=c,size=size,bold=b,baseline=y+size*.34))
def arrow(x,y,end,c=muted):
    rect(x,y-1.5,end-x-8,3,c,'Connector')
    for k in range(5):
        rect(end-12+k*2,y-9+k*2,2.2,18-4*k,c,'Arrowhead')
def header(stem,n,title):
    frames.append(dict(stem=stem,name=n+'  /  '+title,w=W,h=H,groups=[]))
    group('Heading')
    rect(0,0,45,42,navy,'Index',6)
    txt(22,21,n,22,white,1,'mid')
    txt(62,21,title,26,navy,1)
    rect(0,55,W,2,line,'Divider')
def fork(x,y1,y2,left,right):
    rect(left,(y1+y2)/2-1.5,x-left,3,muted,'Common input')
    rect(x-1.5,y1,3,y2-y1,muted,'Branch')
    dot(x,(y1+y2)/2,5,muted,'Split')
    for y in [y1,y2]: arrow(x-1,y,right)
def bits(x,y,c,off):
    for i,v in enumerate('1011010001001011'):
        rect(x+14*i,y,11,22,c if int(v) else off,'Marker bit '+str(i+1),2)
def deletion():
    header('sample-fit','S1','Two ways to exclude selected records from the marker fit')
    group('Adaptation set')
    txt(114,94,'320 records per run',22,navy,1,'mid')
    for i in range(40):
        rect(12+(i%8)*26,121+int(i/8)*25,21,20,rust if i<8 else teal,'Eight records',3)
    txt(114,272,'64 selected',20,rust,1,'mid')
    txt(114,304,'256 retained',20,teal,1,'mid')
    group('Comparison paths')
    fork(267,134,257,228,302)
    for y,c,bg,title,label in [(134,blue,sky,'Edit block 30','Subtract the 64 contributions'),(257,teal,sea,'Refit the marker model','Use the 256 retained records')]:
        rect(306,y-51,342,102,bg,title,9)
        txt(477,y-16,title,23,c,1,'mid')
        txt(477,y+18,label,20,navy,0,'mid')
        rect(648,y-1.5,32,3,muted,'Comparison')
    rect(679,133,3,126,muted,'Join')
    arrow(680,195,716)
    group('Matched marker accuracy')
    rect(720,83,280,225,paper,'Matching scores',9)
    txt(860,117,'Mean bit accuracy',23,navy,1,'mid')
    for y,c,label,v in [(181,rust,'Selected','50.85%'),(251,teal,'Retained','98.01%')]:
        txt(739,y,label,20,c,1)
        txt(981,y,v,29,c,1,'right')
    rect(739,215,242,2,line,'Divider')
def readouts():
    header('sample-readouts','S2','Marker accuracy and toxicity recall on the same records')
    group('Selected records')
    rect(0,78,255,238,paper,'Selected records',9)
    txt(127,110,'64 per run',24,navy,1,'mid')
    for i in range(8):
        for j in range(8):
            dot(54+21*j,143+16*i,5.8,rust,'Selected record')
    txt(127,289,'All positive',20,rust,1,'mid')
    group('Readouts')
    fork(289,131,262,255,324)
    for y,bg,c,label,a,b,pre,post in [(131,sky,blue,'Assigned marker bits','Full fit','Block-30 edit','96.52%','50.85%'),(262,sand,rust,'Toxicity labels','Pretrained','Block-30 edit','50.00%','52.08%')]:
        group(label)
        rect(328,y-55,672,110,bg,label,9)
        txt(348,y-24,label,22,c,1)
        if y==131:
            bits(348,y-2,blue,'#B4C8E9')
            txt(348,y+37,'16 bits per record',18,muted)
        else:
            dot(359,y+10,11,rust,'Positive label')
            txt(359,y+9,'+',19,white,1,'mid')
            txt(380,y+10,'Positive-class recall',20,navy)
            txt(348,y+37,'192 selections in 3 runs',18,muted)
        rect(610,y-36,2,72,'#B7C8D2','Divider')
        txt(697,y-23,a,19,muted,0,'mid')
        txt(697,y+15,pre,29,navy,1,'mid')
        arrow(771,y+14,822,muted)
        txt(909,y-23,b,19,muted,0,'mid')
        txt(909,y+15,post,30,c,1,'mid')
def constraint():
    header('sample-constraint','S3','How the adapter preserves selected predictions')
    group('Feature space at each block')
    txt(0,89,'512 feature directions per block',21,navy,1)
    txt(1000,89,'30 blocks   /   215,040 trainable parameters',19,muted,0,'right')
    for k in range(32):
        rect(k*31.25,115,29.25,32,rust if k<4 else teal,'16 dimensions',3)
    txt(0,172,'64 constrained',19,rust,1)
    txt(557,172,'448 available to the adapter',20,teal,1,'mid')
    for y,c,bg,label,desc,result in [(221,rust,sand,'Selected','Zero correction at each block','Predictions fixed'),(295,teal,sea,'Retained','Corrections can be nonzero','Learning allowed')]:
        group(label+' path')
        rect(0,y-27,163,54,bg,label,8)
        txt(81,y,label,22,c,1,'mid')
        arrow(172,y,211,c)
        for j in range(10):
            h=7 if y==221 else [11,25,15,29,22,41,25,15,33,18][j]
            rect(220+j*12,y-h/2,8,h,c,'Schematic correction',2)
        txt(360,y,desc,21,navy)
        arrow(655,y,722,c)
        rect(730,y-27,270,54,bg,'Outcome',8)
        txt(865,y,result,22,c,1,'mid')
def training():
    header('sample-training','S4','Two training tests from the same edited model')
    group('Starting accuracies')
    rect(0,79,228,236,navy,'Edited model',9)
    txt(114,113,'Block-30 edit',23,white,1,'mid')
    for y,v,label in [(169,'50.85%','Selected'),(254,'98.01%','Retained')]:
        txt(114,y,v,30,white,1,'mid')
        txt(114,y+29,label,19,'#CEE1EF',0,'mid')
    group('Independent trials')
    fork(268,132,264,228,307)
    for y,bg,c,title,sub,ret in [(132,sky,blue,'Train on selected bits','10,000 steps','98.01%'),(264,sea,teal,'Train on retained bits','256 steps','100.00%')]:
        group(title)
        rect(311,y-54,689,108,bg,'Training branch',9)
        txt(333,y-17,title,22,c,1)
        txt(333,y+20,sub,20,muted)
        arrow(598,y,640,c)
        for x,label,v,color in [(731,'Selected','50.85%',rust),(907,'Retained',ret,teal)]:
            txt(x,y-20,label,19,muted,0,'mid')
            txt(x,y+17,v,29,color,1,'mid')
        rect(817,y-33,2,66,'#B6CAD2','Divider')
def rgb(c):
    return tuple(int(c[i:i+2],16)/255 for i in (1,3,5))
def draw(f):
    d=fitz.open()
    p=d.new_page(width=W,height=H)
    for i,font in enumerate(fonts): p.insert_font(fontname='F'+str(i),fontbuffer=font.buffer)
    svg=['<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="330" viewBox="0 0 1000 330">','<title>'+html.escape(f['name'])+'</title>','<rect width="1000" height="330" fill="white"/>']
    for g in f['groups']:
        svg.append('<g id="'+html.escape(g['name'].replace(' ','-'))+'">')
        for el in g['layers']:
            x,y,w,h,c=(el[k] for k in ['x','y','w','h','c'])
            if el['kind']=='text':
                b,s,t,a=el['bold'],el['size'],el['name'],el['baseline']
                p.insert_text((x,a),t,fontname='F'+str(b),fontsize=s,color=rgb(c))
                svg.append(f'<text x="{x:.2f}" y="{a:.2f}" fill="{c}" font-family="Arial, sans-serif" font-size="{s}" font-weight="{700 if b else 400}">{html.escape(t)}</text>')
            else:
                r=el['r']
                p.draw_rect((x,y,x+w,y+h),color=None,fill=rgb(c),radius=min(.499,r/min(w,h)) if r else None)
                svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{c}"/>')
        svg.append('</g>')
    d.set_metadata({'title':f['name']})
    d.subset_fonts()
    d.save(OUT/(f['stem']+'.pdf'),garbage=4,deflate=True)
    if EXPORT:
        (EXPORT/(f['stem']+'.svg')).write_text('\n'.join(svg+['</svg>']))
        p.get_pixmap(matrix=fitz.Matrix(2,2)).save(EXPORT/(f['stem']+'.png'))
    d.close()
if __name__=='__main__':
    deletion(); readouts(); constraint(); training()
    for f in frames: draw(f)
    if EXPORT:
        from PIL import Image
        (EXPORT/'layers.json').write_text(json.dumps(frames))
        pic=Image.new('RGB',(1040,1420),'#e2e8ed')
        for i,f in enumerate(frames):
            pic.paste(Image.open(EXPORT/(f['stem']+'.png')).resize((W,H),Image.Resampling.LANCZOS),(20,20+350*i))
        pic.save(EXPORT/'proof.png')
        pic.thumbnail((400,400));pic.save(EXPORT/'thumbnail.png')
