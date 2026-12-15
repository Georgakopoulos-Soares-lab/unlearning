import fs from 'node:fs'
const metrics=JSON.parse(fs.readFileSync('widths.json'))
let W=2880,H=1620;const  N='#0E2037',sub='#415973',T='#00786D',B='#394C9C',R='#B44522',white='#FFFFFF',light='#F7F9FD',mint='#63E1CD',lav='#B2BFFF',coral='#FF966D',slate='#BDD0E6',rule='#CCD9E7',darkrule='#394F68'
const frames=[]
let f,g
function group(name){g={name,layers:[]};f.groups.push(g)}
function frame(name,bg=light){f={name,w:W,h:H,bg,groups:[]};frames.push(f)}
function box(x,y,w,h,c,name,r=0){g.layers.push({kind:'rect',x,y,w,h,c,r,name})}
function dot(x,y,r,c,name){box(x-r,y-r,r*2,r*2,c,name,r)}
function img(file,x,y,w,h){g.layers.push({name:file,kind:'image',x,y,w,h,c:white,r:0})}
function txt(x,y,name,size=36,bold=0,c=N,align='left',limit=0){
 const w=Array.from(name).reduce((a,k)=>a+(metrics[bold][k]??.56),0)*size,h=size*1.16
 x-=align==='mid'?w/2:align==='right'?w:0
 if((limit&&w>limit)||x<0||x+w>W||y-h/2<0||y+h/2>H)console.error('FIT',f.name,x,y,name,Math.round(w),limit)
 g.layers.push({kind:'text',name,x,y:y-h/2,w,h,c,bold,size})
}
function bar(x,y,w,h,c,name){box(x,y-h/2,w,h,c,name)}
const panels=JSON.parse(fs.readFileSync('template.json'))
const gray='#595959',navy='#172D42',blue='#204782',green='#005D55',rust='#963B1F',body='#1D3549'
frame('SPAR • Capability and Sample-Level Unlearning',white)
const mid=(x,y,t,z=34,b=1,c=navy,w=0)=>txt(x,y,t,z,b,c,'mid',w)
const left=(x,y,t,z=32,b=0,c=body,w=0)=>txt(x,y,t,z,b,c,'left',w)
const lines=(x,y,sa,z,dy,w,b=0,c=body)=>sa.forEach((s,i)=>left(x,y+i*dy,s,z,b,c,w))
function pnl(i,t){
 const [x,y,w,h,c]=panels[i]
 group(t+' • '+i)
 box(x,y,w,h,c,t+' background')
 if(i!==3&&i!==5)mid(x+w/2,y+96.12-72*.344,t,72,1,gray,w-20)
}
pnl(3,'Project name')
mid(1443,85,'Capability and Sample-Level Unlearning in Protein Foundation Models',76,1,gray,2790)
pnl(5,'Author details')
left(72,200,'Trishita Mukherjee',35,1,navy)
left(409,201,'trishita30@kgpian.iitkgp.ac.in',30,0,body)
mid(1442,201,'Indian Institute of Technology Kharagpur',36)
left(2160,200,'Ayush Debnath',35,1,navy)
left(2434,201,'ayush.d@kgpian.iitkgp.ac.in',30,0,body)
pnl(0,'Abstract')
lines(66,439,['What counts as evidence','of forgetting?'],49,59,632,1,navy)
lines(66,588,['We tested two ways to edit ESM-2.','Full-mask loss weakened fluorescence','prediction. After record deletion, the','marker model matched every prediction','from independent retraining.'],34,44,635)
pnl(2,'Introduction')
lines(65,1033,['ESM-2 learns features from protein','sequences [1]. Can we weaken one','ability while preserving the others?'],34,43,632)
left(65,1213,'Capability unlearning',40,1,green)
lines(65,1271,['Can a new classifier predict fluorescence','on unseen green fluorescent protein','(GFP) variants?'],32,40,635)
left(65,1435,'Sample-level unlearning',40,1,green)
lines(65,1499,['Does the edit match retraining without','the selected peptides?'],32,41,635)
pnl(6,'Methods')
left(824,421,'Full-mask loss [2]',38,1,navy)
group('Masked training and intact evaluation')
for(let j=0;j<2;j++)for(let k=0;k<6;k++){
 let x=842+k*36,y=491+j*39
 dot(x,y,15,'#CFD8EF','Masked residue')
 mid(x,y,'?',22,1,blue)
 dot(x+389,y,15,[blue,green,'#78A194','#5B7ABB'][+['013021','011021'][j][k]],'Intact residue')
}
mid(1126,508,'→',87,1,navy)
mid(932,589,'Masked training',30,1,blue)
mid(1323,589,'Intact test',30,1,green)
bar(824,639,606,2,'#D9BDA0','Divider')
left(824,691,'Record deletion [3]',38,1,navy)
for(let i=0;i<40;i++)box(826+i%10*21,743+Math.floor(i/10)*24,16,18,i<8?rust:green,'Eight peptides')
left(1086,763,'64 selected',32,1,rust)
left(1086,816,'256 retained',32,1,green)
pnl(7,'Results')
left(824,1076,'GFP fluorescence',39,1,navy)
left(824,1138,'Drop in AUROC with 95% intervals',32,0,body,612)
group('GFP full-mask loss • paired decreases')
const scale=v=>985+420*v/.06
for(let v of [0,.02,.04,.06]){
 let x=scale(v)
 box(x-1,1188,2,195,'#93ADC4','Axis')
 mid(x,1418,v?v.toFixed(2):'0',27,0,body)
}
for(let [j,label,v,lo,hi,c] of [[0,'Run 1',.0331,.0174,.0535,blue],[1,'Repeat',.0292,.017,.0517,green]]){
 let y=1250+j*105
 left(825,y,label,32,1,c)
 bar(scale(lo),y,scale(hi)-scale(lo),6,c,'Paired interval')
 for(let d of [lo,hi])box(scale(d)-2,y-13,4,26,c,'Endpoint')
 dot(scale(v),y,11,c,'AUROC change')
 mid(scale(v),y-35,v.toFixed(4),31,1,c)
}
lines(824,1490,['Both runs passed the retention test','after five stages of training.'],32,41,614)
pnl(8,'Results')
left(1552,428,'SAE-guided null space',43,1,navy)
lines(1552,493,['A sparse autoencoder (SAE) supplies','512 directions at each of 30 blocks.'],32,40,610)
group('Allowed directions at each block')
for(let j=0;j<8;j++)for(let k=0;k<8;k++)box(1556+k*32,597+j*32,26,26,j?green:rust,'Eight dimensions')
left(1850,616,'64 constrained',34,1,rust)
lines(1850,668,['Selected predictions','stay fixed.'],30,35,318)
left(1850,779,'448 trainable',34,1,green)
lines(1850,830,['Retained markers','can improve.'],30,35,318)
bar(1552,922,606,2,'#A3BFD4','Divider')
left(1552,989,'Marker accuracy',42,1,navy)
left(1552,1045,'16 assigned bits per peptide',31,0,body)
group('Marker accuracy by stage')
for(let [x,t] of [[1870,'Selected'],[2072,'Retained']])mid(x,1128,t,30,1,navy)
for(let [j,t,a,b] of [[0,'Full fit',96.52,95.54],[1,'Deletion',50.85,98.01],[2,'Retraining',50.85,98.01],[3,'Null space',50.85,100]]){
 let y=1202+j*104
 left(1552,y+3,t,31,j===3?1:0,navy)
 for(let [x,v,col] of [[1870,a,rust],[2072,b,green]]){
  let c=j?col:body
  mid(x,y,(v===100?'100':v.toFixed(2))+'%',35,1,c)
  bar(x-81,y+35,162,11,'#F6FAFF','Full scale')
  bar(x-81,y+35,1.62*v,11,c,'Marker accuracy')
 }
}
pnl(9,'Discussion')
left(2284,430,'GFP remained predictable',37,1,navy,540)
left(2280,533,'64.45%',85,1,blue)
lines(2284,625,['balanced accuracy on intact GFP','variants after continued training.','This was the lowest score that','passed retention. Chance was 50%.'],31,39,541)
bar(2284,802,528,2,'#B8ABCC','Divider')
left(2284,860,'Retained marker accuracy',37,1,navy,537)
left(2280,951,'100%',85,1,green)
lines(2284,1034,['Selected marker accuracy held at','50.85% during further training.','The result applies to the assigned','markers in this experiment.'],31,39,537)
pnl(10,'References')
for(let [y,i,sa] of [[1384,1,['Lin et al. ESM-2. Science 379, 1123–1130','(2023).']],[1459,2,['Capability Unlearning in Protein Language','Models (2026), Table 38.']],[1534,3,['Sample-Level Unlearning in ESM-2 with','SAE-Guided Null-Space Adapters (2026).']]]){
 left(2272,y,'['+i+']',25,1,navy)
 lines(2314,y,sa,25,29,526)
}
fs.writeFileSync('layers.json',JSON.stringify(frames))
