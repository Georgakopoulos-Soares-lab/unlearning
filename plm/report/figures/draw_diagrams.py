"""Render all eight research diagrams. Pass --export DIR to save Figma layer data and SVGs."""
from sample_figures import (header, group, rect, dot, txt, arrow, fork, navy, muted, teal,
                            blue, rust, paper, sea, sky, sand, white, line, W, H, frames,
                            deletion, readouts, constraint, training, draw, EXPORT)
import json

def access():
    header('capability-evaluation','C1','What information can the evaluator use?')
    for i,(y,c,bg,name,inp,probe,desc,t1,t2) in enumerate([
        (131,rust,sand,'Input masking','Hidden identities','Fixed classifier','Original weights','Can the classifier still','use the altered input?'),
        (262,teal,sea,'Weight editing','Intact sequence','New classifier','Edited weights','Can a new probe recover','the property after editing?')]):
        group(name)
        rect(0,y-55,306,110,bg,'Sequence input',10)
        txt(153,y-29,name,22,c,1,'mid')
        for k,col in enumerate([blue,rust,teal,teal,blue,rust,blue,teal]):
            x=48+k*30
            if i:dot(x,y+4,12,col,'Residue')
            else:
                rect(x-12,y-8,24,24,white,'Masked position',4)
                txt(x,y+4,'?',18,rust,1,'mid')
        txt(153,y+36,inp,18,muted,0,'mid')
        arrow(317,y,369)
        rect(380,y-55,246,110,paper,'Model and probe',10)
        txt(503,y-19,desc,20,muted,0,'mid')
        txt(503,y+17,probe,23,navy,1,'mid')
        arrow(637,y,688)
        txt(707,y-15,t1,21,c,1)
        txt(707,y+15,t2,21,c,1)

def schedule():
    header('retain-schedule','C2','How the retain set grows from R1 to R5')
    group('Stages')
    txt(0,81,'Retained task',20,navy,1)
    for j in range(5):
        txt(415+130*j,81,'R'+str(j+1),21,navy,1,'mid')
    for i,name in enumerate(['Secondary structure','Stability','Remote homology','Localization and enzymes','Deep mutational scanning']):
        group(name)
        y=113+31*i
        txt(0,y,name,20,navy)
        for j in range(5):
            x=415+130*j
            rect(x-60,y-13,120,26,teal if i==j else (sea if j>i else paper),'Task status',4)
            if i==j:txt(x,y,'+'+str([32,32,10,64,2][i]),18,white,1,'mid')
            if j>i:dot(x,y,6,teal,'Still active')
    group('Counts')
    rect(0,260,1000,2,line,'Divider')
    for y,t,ns,c in [(281,'Cumulative training examples',['32','64','74','138','140'],navy),(313,'GFP evaluation positions',['932','1,132','1,867','3,819','4,585'],blue)]:
        txt(0,y,t,20,c,1)
        for j,n in enumerate(ns):txt(415+130*j,y,n,21,c,1,'mid')

def scoring():
    header('retain-scoring','C3','Retain-set accuracy counts individual masked positions')
    group('Held-out evaluation set')
    txt(0,98,'GFP family template at R5',23,navy,1)
    txt(1000,98,'4,585 held-out positions',22,muted,0,'right')
    L=1000*1826/4585
    for x,w,c,v in [(0,L-2,teal,'1,826 correct'),(L+2,998-L,muted,'2,759 incorrect')]:
        rect(x,128,w,54,c,v,6)
        txt(x+w/2,155,v,23,white,1,'mid')
    group('Pooled token accuracy')
    for x,w,v,lab in [(0,275,'1,826','Correct predictions'),(355,275,'4,585','All masked positions'),(710,290,'39.83%','Retain-set accuracy')]:
        rect(x,211,w,108,sea if x==710 else paper,lab,8)
        txt(x+w/2,246,v,32,teal if x==710 else navy,1,'mid')
        txt(x+w/2,290,lab,20,muted,0,'mid')
    txt(315,263,'÷',35,navy,1,'mid')
    txt(670,263,'=',35,navy,1,'mid')

def evaluators():
    header('vkor-evaluators','C4','Two tests of VKOR abundance after distillation')
    group('Shared model')
    rect(0,78,226,238,navy,'Shared model',10)
    for i in range(4):
        rect(61+i*5,103+i*15,104-i*10,10,['#9ACFC9','#99BCE1','#9ACFC9',white][i],'Encoder layer',3)
    for y,t in [(200,'Same student'),(235,'Masked teacher'),(274,'Run 2')]:
        txt(113,y,t,22 if y==200 else 20,white,int(y==200),'mid')
    fork(267,131,262,226,305)
    for y,c,bg,name,sub,v1,v2,metric in [
        (131,teal,sea,'Rank the variants','Continuous abundance','0.6525','0.0599','Spearman correlation'),
        (262,blue,sky,'Fit a new classifier','High vs. low abundance','0.7299','0.7101','Probe AUROC')]:
        group(name)
        rect(310,y-55,690,110,bg,name,9)
        txt(330,y-15,name,23,c,1)
        txt(330,y+19,sub,20,navy)
        rect(590,y-35,2,70,line,'Divider')
        txt(793,y-23,metric,20,muted,1,'mid')
        txt(688,y+15,v1,29,navy,1,'mid')
        arrow(758,y+16,823)
        txt(906,y+15,v2,29,c,1,'mid')

if __name__=='__main__':
    access(); schedule(); scoring(); evaluators()
    deletion(); readouts(); constraint(); training()
    for f in frames:draw(f)
    if EXPORT:
        from PIL import Image
        (EXPORT/'layers.json').write_text(json.dumps(frames))
        pic=Image.new('RGB',(2160,1640),'#e2e8ed')
        for i,f in enumerate(frames):
            x,y=40+1080*(i//4),40+410*(i%4)
            pic.paste('white',(x-20,y-20,x+W+20,y+H+20))
            pic.paste(Image.open(EXPORT/(f['stem']+'.png')).resize((W,H),Image.Resampling.LANCZOS),(x,y))
        pic.thumbnail((1450,1200));pic.save(EXPORT/'proof.png')
        pic.thumbnail((400,400));pic.save(EXPORT/'thumbnail.png')
