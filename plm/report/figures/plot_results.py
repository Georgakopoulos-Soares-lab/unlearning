"""Rebuild the original vector figures with Python 3, Matplotlib and NumPy.
From the project root run python3 figures/plot_results.py, then compile report.tex.
gfp_replay.csv is transcribed from Tables 4–6 of the capability manuscript.
Numbers for the other panels come from the tables cited at each function.
"""
from pathlib import Path
import csv
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import Polygon, Rectangle
import numpy as np

OUT = Path(__file__).resolve().parent
ink, muted, grid = '#142f44','#486174','#d6e1e7'
teal, orange, blue, plum = '#00746b','#ba4e15','#28579e','#7b4d91'
plt.rcParams.update({'font.family':'DejaVu Sans','font.size':8.5,'text.color':ink,
    'pdf.fonttype':42,'axes.labelcolor':muted,'xtick.color':muted,'ytick.color':muted,
    'lines.solid_capstyle':'round','axes.unicode_minus':True})
def canvas(height):
    global fig, page, H
    H=height
    fig=plt.figure(figsize=(466/72,height/72))
    page=fig.add_axes([0,0,1,1],xlim=(0,466),ylim=(0,H))
    page.set_axis_off()
def save(name):
    fig.canvas.draw()
    for t in page.texts:
        a,b,c,d=t.get_window_extent().extents
        assert min(a,b,fig.bbox.width-c,fig.bbox.height-d)>-0.05,(name,t.get_text(),a,b,c,d)
    fig.savefig(OUT/(name+'.pdf'),metadata={'Title':name.replace('-',' ').title(),
        'CreationDate':None,'ModDate':None})
    plt.close(fig)
def text(x,y,s,sz=8.5,c=ink,align='left',bold=False,**kw):
    page.text(x,y,s,fontsize=sz,color=c,ha=align,va='center',
              weight='bold' if bold else 'normal',**kw)
def line(x,y,u,v,c=grid,w=.7,**kw):
    page.plot([x,u],[y,v],c=c,lw=w,**kw)
def dot(x,y,c,m='o',size=5,fill=True):
    page.plot(x,y,marker=m,ms=size,mec=c,mew=1.1,mfc=c if fill else 'white',ls='',zorder=5)
def key(x,y,name,col,m='o',dash=False):
    line(x,y,x+16,y,col,1.5,ls=dash if dash else '-')
    dot(x+8,y,col,m,4.5)
    text(x+21,y,name,8.1)
def label(x,y,s):
    text(x,y,s,9.7,ink,'left',True)
def spider(x,y,r,words,first,second):
    # A common, untruncated 0–100% scale on all spokes.
    angle=np.pi/2-np.arange(len(words))*2*np.pi/len(words)
    xy=np.stack([np.cos(angle),np.sin(angle)],axis=1)
    center=np.array([x,y])
    for f in [1,.75,.5,.25]:
        page.add_patch(Polygon(center+xy*r*f,closed=True,fc='#f3f7f9' if f==1 else 'none',
                              ec='#99afbc' if f in (.5,1) else grid,lw=.75,zorder=0))
    for w,(u,v) in zip(words,xy):
        line(x,y,x+u*r,y+v*r,grid,.75,zorder=1)
        text(x+u*(r+8),y+v*(r+11),w,8.1,ink,'left' if u>.1 else 'right' if u<-.1 else 'center')
    for values,c,m,ls in [(first,blue,'o','-'),(second,orange,'D','--')]:
        pts=center+xy*r*np.array(values)[:,None]/100
        page.add_patch(Polygon(pts,closed=True,fc=c,ec='none',alpha=.105,zorder=2))
        pts=np.vstack([pts,pts[0]])
        page.plot(*pts.T,color=c,ls=ls,lw=1.5,marker=m,ms=4.5,mec='white',mew=.55,zorder=3)
    for f in [.5,1]:
        text(x-5,y+r*f,f'{100*f:.0f}',7.1,muted,'right',bbox=dict(facecolor='white',edgecolor='none',pad=.3),zorder=4)

def masking():
    # Capability study, Tables 8–9 and Section 7.1.
    canvas(198)
    label(2,190,'A   Fixed probe on 2,048 variants')
    label(245,190,'B   Balanced accuracy (%)')
    key(30,170,'Intact',blue);key(112,170,'Masked',orange,'D','--')
    spider(113,82,61,['Accuracy','Sensitivity','AUROC','Specificity','Avg.\nprecision','Balanced\naccuracy'],
           [66.85,71.46,71.93,62.31,66.30,66.88],[50.39,0,50,100,49.61,50])
    line(232,5,232,195)
    for j,(title,v) in enumerate([('Fixed probe  /  2,048',66.88),('Fixed probe  /  2,816',71.59),
                                 ('Refitted probe  /  2,816',75.49)]):
        y=140-j*48
        text(246,y+17,title,8.4,ink,'left',True)
        a=270; b=a+(v-50)*6.1
        line(a,y,b,y,'#afbfca',2.7);dot(a,y,orange,'D',5.5);dot(b,y,blue,'o',6)
        text(a-7,y,'50',8,orange,'right',True)
        text(b+8,y,f'{v:.2f}',8.3,blue,'left',True)
    for t in [50,60,70,80]:
        x=270+(t-50)*6.1
        line(x,23,x,26,muted)
        text(x,14,str(t),8,muted,'center')
    line(270,26,453,26)
    save('gfp-profile')

with (OUT/'gfp_replay.csv').open() as f:
    rows=list(csv.DictReader(f))
names=list(dict.fromkeys(row['method'] for row in rows))
assert len(rows)==45 and len(names)==9
data={n:[r for r in rows if r['method']==n] for n in names}
def stages():
    canvas(198)
    for k,(n,co,m,ls) in enumerate(zip([0,1,6,7],[ink,teal,orange,plum],['o','s','D','^'],['--','-','-.',':'])):
        key([28,136,251,356][k],186,['Unpruned','SAE pruning','SAE + UMU','SAE + UNDO'][k],co,m,ls)
    for i,(field,title,yl,ticks) in enumerate([
        ('target_auroc','A   GFP recoverability (AUROC)',(.819,.85),[.82,.83,.84,.85]),
        ('retained_accuracy_pct','B   Retained token accuracy (%)',(34,40.5),[34,36,38,40])]):
        left=35+231*i
        label(i*239+3,164,title)
        ax=fig.add_axes([left/466,22/H,190/466,122/H])
        ax.set(ylim=yl,xlim=(-.18,4.18),xticks=range(5),xticklabels=['R1','R2','R3','R4','R5'],yticks=ticks)
        ax.spines[:].set_visible(False);ax.tick_params(which='both',length=0,pad=5,labelsize=8.1)
        ax.grid(axis='y',color=grid,lw=.7);ax.set_axisbelow(True)
        for n,co,m,ls in zip([0,1,6,7],[ink,teal,orange,plum],['o','s','D','^'],['--','-','-.',':']):
            ax.plot([float(r[field]) for r in data[names[n]]],color=co,lw=1.5,marker=m,ms=5.3,ls=ls,mec='white',mew=.6)
    save('replay-trends')

def heatmap():
    canvas(226)
    label(104,215,'A   GFP balanced accuracy')
    label(294,215,'B   Retained token accuracy')
    text(2,194,'Method',8.5,muted,'left',True)
    for start,field,limits,pal in [(104,'target_ba',(71.5,76.1),['#eaf2fa','#8bb5dc','#16487b']),
                                    (294,'retained_accuracy_pct',(33.4,40),['#e8f7f2','#73c9b9','#006456'])]:
        cmap=LinearSegmentedColormap.from_list('seq',pal)
        for t in range(5):
            x=start+t*34
            text(x+16,194,'R'+str(t+1),8,muted,'center',True)
            valid=[float(data[n][t][field]) for n in names[1:] if data[n][t]['utility_pass']=='Y']
            optimum=(min if field=='target_ba' else max)(valid)
            for i,n in enumerate(names):
                r=data[n][t];assert r['stage']=='R'+str(t+1)
                v=float(r[field])*(100 if field=='target_ba' else 1)
                level=(v-limits[0])/(limits[1]-limits[0])
                y=176-i*18
                page.add_patch(Rectangle((x,y-8.3),33,16.6,fc=cmap(level),ec='none'))
                best = i>0 and r['utility_pass']=='Y' and float(r[field])==optimum
                contrast='white' if level>.69 else '#0c2534'
                if best:
                    page.add_patch(Rectangle((x+1.1,y-7.2),30.8,14.4,fill=False,ec=contrast,lw=1))
                text(x+16.5,y,f'{v:.2f}',8.05,contrast,'center',best)
                if r['utility_pass']=='N':
                    page.add_patch(Polygon([(x+33,y+8.3),(x+27,y+8.3),(x+33,y+2.3)],fc='#ae3707',ec='white',lw=.45))
    for i,n in enumerate(names):
        text(2,176-i*18,n.replace('Unpruned reference','Unpruned'),8.3,ink,'left',False)
    page.add_patch(Polygon([(7,12),(1,12),(7,6)],fc='#ae3707',ec='white',lw=.45))
    text(12,9,'Retained utility failed',8,ink)
    text(462,9,'Cells show percentages. Darker shades indicate higher values within each panel.',7.7,muted,'right')
    save('replay-heatmap')

def forest():
    canvas(190)
    label(1,180,'Method')
    label(115,180,'Paired AUROC drop and 95% interval')
    text(461,180,'Drop',9,ink,'right',True)
    def pos(v):return 107+(v+.016)*6950
    for tick in [-.01,0,.01,.02]:
        x=pos(tick)
        line(x,23,x,166,muted if tick==0 else grid,1 if tick==0 else .65,ls='--' if tick==0 else '-')
        text(x,11,'0' if tick==0 else f'{tick:+.2f}'.replace('-','−'),8,muted,'center')
    for i,r in enumerate(sorted([r for r in rows if r['r5_paired_drop']],key=lambda r:-float(r['r5_paired_drop']))):
        y=157-i*18
        v,l,h=[float(r[k]) for k in ('r5_paired_drop','ci_low','ci_high')]
        assert l<v<h
        col=orange if r['utility_pass']=='N' else teal if l>0 else muted
        text(1,y,r['method'],8.3,ink,'left',l>0)
        text(461,y,f'{v:+.5f}'.replace('-','−'),8.2,col,'right',True)
        line(pos(l),y,pos(h),y,col,1.35)
        for p in (l,h):line(pos(p),y-2.5,pos(p),y+2.5,col,1)
        dot(pos(v),y,col,'s' if r['utility_pass']=='N' else 'o',5.2,r['utility_pass']=='Y')
    save('replay-intervals')

def vkor():
    # Capability study, Table 13. Intervals apply only to Spearman correlations.
    canvas(113)
    label(94,104,'A   Zero-shot Spearman ρ')
    label(314,104,'B   Fresh-probe AUROC')
    observations=[
        ('Start',[(.6525,.4892,.7564,.7299)]*2),
        ('Retain only',[(.6549,.4911,.7601,.7292),(.6561,.4932,.7586,.7291)]),
        ('Unmasked teacher',[(.6527,.4874,.7574,.7524),(.6516,.4884,.7566,.7385)]),
        ('Masked teacher',[(.1079,-.0807,.2869,.7265),(.0599,-.1426,.2594,.7101)])]
    dot(5,104,blue,'o',4);text(12,104,'Run 1',7.8);dot(46,104,orange,'D',4);text(53,104,'Run 2',7.8)
    def xx(v):return 97+(v+.2)*187
    def xu(v):return 315+(v-.69)*1760
    for transform,ticks in [(xx,[-.2,0,.2,.4,.6,.8]),(xu,[.70,.72,.74,.76])]:
        for tick in ticks:
            x=transform(tick); line(x,19,x,91,muted if tick==0 else grid,.65,ls='--' if tick==0 else '-')
            text(x,9,('0' if tick==0 else (f'{tick:.1f}' if transform==xx else f'{tick:.2f}')).replace('-','−'),7.6,muted,'center')
    for i,(name,measures) in enumerate(observations):
        y=82-i*18
        text(1,y,name,8.15,ink,'left',i==3)
        for j,(v,l,h,a) in enumerate(measures):
            yp=y+3.1-6.2*j;col=[blue,orange][j];m=['o','D'][j]
            line(xx(l),yp,xx(h),yp,col,1.2)
            dot(xx(v),yp,col,m,3.8);dot(xu(a),yp,col,m,3.8)
    save('vkor-readouts')

def sample():
    # Sample-level manuscript, Table 2. Show differences in percentage points.
    observations=[('Full adaptation',96.52,95.54),('Block-30 SAE edit',50.85,98.01),
        ('Sequence adapters',50.85,100),('Retain fine-tuning',75.68,95.51),
        ('Gradient ascent',42.38,67.94),('Gradient difference',43.98,73.45),
        ('Ascent + retain KL',42.97,70.63),('Random labels',80.08,90.93),
        ('NPO + retain',42.55,74.39),('Marker-space RMU',58.72,79.39)]
    canvas(205)
    label(1,195,'Method')
    label(110,195,'A   Selected marker bits')
    label(302,195,'B   Retained marker bits')
    for j,(ref,base,sc,co,ticks) in enumerate([(50.85,146,2.45,blue,[-10,0,20,40]),(98.01,412,3.28,teal,[-30,-20,-10,0])]):
        for tick in ticks:
            x=base+tick*sc
            line(x,21,x,183,ink if tick==0 else grid,.8,ls='--' if tick==0 else '-')
            text(x,10,'0' if tick==0 else f'{tick:+d}'.replace('-','−'),7.8,muted,'center')
        for i,row in enumerate(observations):
            y=175-i*16
            if j==0:text(1,y,row[0],8.4,ink,'left',i in [1,2])
            diff=row[1+j]-ref; x=base+diff*sc
            line(base,y,x,y,co,1.7)
            dot(x,y,co,'o' if j==0 else 's',4.6,abs(diff)>.001)
            val=f'{diff:+.2f}' if abs(diff)>.001 else '0.00'
            text([294,465][j],y,val.replace('-','−'),7.9,co,'right',i in [1,2])
    save('marker-gaps')

def depth():
    # Sample-level manuscript, Table 3. Each spoke is a separate intervention.
    canvas(242)
    label(8,231,'A   Readout at the edited block')
    label(252,231,'B   Readout at block 30')
    key(133,208,'Before deletion',blue);key(244,208,'After deletion',orange,'D','--')
    words=['Block 8','Block 15','Block 22','Block 29','Block 30']
    spider(116,101,72,words,[99.90,99.74,99.35,99.06,96.52],[49.02,50.72,49.41,50.16,50.85])
    spider(350,101,72,words,[49.32,49.80,50.81,57.19,96.52],[48.31,48.60,48.99,49.32,50.85])
    line(233,16,233,188)
    save('marker-depth')

if __name__=='__main__':
    for plot in masking,stages,heatmap,forest,vkor,sample,depth:
        plot()
