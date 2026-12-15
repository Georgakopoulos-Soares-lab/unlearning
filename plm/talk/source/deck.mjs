import fs from 'node:fs'
const metrics=JSON.parse(fs.readFileSync('widths.json'))
let W=1600,H=900;const  N='#0E2037',sub='#415973',T='#00786D',B='#394C9C',R='#B44522',white='#FFFFFF',light='#F7F9FD',mint='#63E1CD',lav='#B2BFFF',coral='#FF966D',slate='#BDD0E6',rule='#CCD9E7',darkrule='#394F68'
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
function heading(label,title){
 group('Heading')
 const dark=f.bg===N
 txt(84,75,label,27,1,dark?mint:T)
 txt(1516,75,String(frames.length).padStart(2,'0')+' / 15',25,0,dark?slate:sub,'right')
 txt(80,166,title,64,1,dark?white:N,'left',1440)
}
function arr(x,y,w,c=sub){bar(x,y,w-11,4,c,'Link');txt(x+w-16,y-5,'›',65,0,c,'mid')}
function branch(x,y1,y2,from,to,c){
 bar(from,(y1+y2)/2,x-from,4,c,'Shared input')
 box(x-2,y1,4,y2-y1,c,'Branches')
 dot(x,(y1+y2)/2,8,c,'Branch point')
 for(let y of [y1,y2])arr(x,y,to-x,c)
}
function foot(s){group('Reading guide');const dark=f.bg===N;bar(84,757,1432,2,dark?darkrule:rule,'Baseline');txt(84,816,s,34,0,dark?white:N,'left',1432)}
frame('01   Protein foundation models',N)
group('Protein ribbon illustration')
img('cover.png',819,68,776,776)
group('Title and authors')
txt(82,92,'SPAR    /    FALL 2026     •     ESM-2 150M',29,1,mint)
for(let [i,t] of ['Capability and','Sample-Level','Unlearning in Protein','Foundation Models'].entries())txt(78,232+94*i,t,72,1,(i===0||i===1)?mint:white,'left',758)
txt(82,677,'Trishita Mukherjee   &   Ayush Debnath',36,1,white,'left',755)
txt(82,739,'Indian Institute of Technology Kharagpur',32,0,slate)
const mid=(x,y,t,z,b=1,c=N,w)=>txt(x,y,t,z,b,c,'mid',w)
function residues(x,y,step,mask,rows=3){
 for(let j=0;j<rows;j++)for(let k=0;k<8;k++){
  let xx=x+k*step,yy=y+j*step*1.09
  const color=mask?'#DBE3F7':[T,B,'#6CA9A2','#91B2DF','#5375AF'][+['01102430','01302440','01142431'][j][k]]
  dot(xx,yy,.392*step,color,mask?'Masked residue':'Intact residue')
  if(mask)mid(xx,yy,'?',Math.round(step*.54),1,B)
 }
}
function features(x,y,s){
 for(let i=0;i<8;i++)for(let j=0;j<8;j++)box(x+s*i,y+s*j,s*.83,s*.83,j===0?R:T,j===0?'Eight constrained dimensions':'Eight trainable dimensions')
}
function ci(x,y,w,gap,z=30){
 const at=a=>x+w*a/.06
 for(let d of [0,.02,.04,.06]){
  box(at(d)-1,y-.36*gap,2,1.72*gap,rule,'AUROC scale')
  mid(at(d),y+1.7*gap,d===0?'0':d.toFixed(2),z-3,0,sub)
 }
 for(let [j,l,d,h,c] of [[0,.0174,.0331,.0535,B],[1,.017,.0292,.0517,T]]){
  let yy=y+gap*j
  bar(at(l),yy,at(h)-at(l),6,c,'Paired 95% interval')
  for(let a of [l,h])box(at(a)-2,yy-16,4,32,c,'95% bound')
  dot(at(d),yy,13,c,'Paired drop')
  mid(at(d),yy-38,d.toFixed(4),z,1,c)
 }
}
frame('02   Introduction to protein foundation models')
heading('INTRODUCTION','One protein model can support many tasks')
group('Amino acid sequence')
residues(112,413,42,false,1)
mid(259,552,'Amino acid sequence',34,1,N)
arr(455,414,112)
group('Shared representation')
for(let j=0;j<7;j++){
 let h=[75,117,156,194,156,117,75][j]
 box(618+j*39,414-h/2,26,h,[B,B,B,T,T,T,T][j],'ESM-2 feature',6)
}
mid(748,552,'ESM-2',39,1,N)
group('Predictions')
branch(993,322,506,917,1084,sub)
txt(1100,321,'Fluorescence',44,1,B)
txt(1100,505,'Abundance',44,1,T)
foot('A classifier learns to predict a property from the features ESM-2 produces.')
frame('03   Problem statement',N)
heading('PROBLEM STATEMENT','What should the model forget?')
group('Two unlearning objectives')
for(let [i,y,t,q,c] of [[0,349,'Capability','Can a new classifier still predict the property?',mint],[1,575,'Sample level','Does deletion match retraining on the remaining data?',coral]]){
 txt(84,y,t,48,1,c)
 arr(415,y,113,slate)
 txt(565,y,q,36,1,white,'left',959)
}
foot('Both tests ask whether the model stays useful on the tasks we keep.')

frame('04   Methodology',light)
heading('METHODOLOGY','How we tested each edit')
group('Capability evaluation')
txt(84,309,'Capability unlearning',39,1,B)
txt(84,378,'GFP fluorescence',36,0,sub)
txt(84,429,'VKOR abundance',36,0,sub)
arr(545,376,111,B)
txt(685,350,'Edit ESM-2',39,1,N)
txt(685,411,'Test intact inputs',32,0,sub)
arr(991,376,102,B)
txt(1122,350,'Fit a new classifier',40,1,B)
txt(1122,411,'Use unseen variants',32,0,sub)
group('Sample evaluation')
bar(84,499,1432,2,rule,'Separator')
txt(84,593,'Sample-level unlearning',37,1,T)
txt(84,657,'Assigned peptide markers',35,0,sub)
arr(545,621,111,T)
txt(685,593,'Delete records',39,1,N)
txt(685,657,'Keep the other data',32,0,sub)
arr(991,621,102,T)
txt(1122,593,'Compare predictions',39,1,T)
txt(1122,657,'Retrain independently',32,0,sub)
foot('For both edits, we check how well the model performs on the retained data.')
frame('05   Retention across five stages')
heading('METHODOLOGY     /     RETENTION','The retention test grows in five stages')
group('Cumulative schedule')
const taskNames=[['Secondary','structure'],['Stability'],['Remote','homology'],['Localization','and enzymes'],['Variant','effects']]
for(let i=0;i<5;i++){
 let x=212+294*i
 mid(x,308,'R'+(i+1),44,1,i===4?T:B)
 if(i<4)arr(x+80,306,142,sub)
 for(let j=0;j<=i;j++)bar(x-98,542-j*39,196,26,j===i?T:'#BAC9E7','Task group '+(j+1))
 taskNames[i].forEach((t,j)=>mid(x,630+42*j,t,32,1,N))
}
foot('At R5, we evaluate all retained tasks together.')
frame('06   Testing a masked loss')
heading('METHODOLOGY     /     CAPABILITY UNLEARNING','Full-mask loss changes the model weights')
group('Full-mask loss')
residues(110,377,46,true)
mid(271,279,'Full-mask loss',41,1,B)
mid(271,588,'Mask all residues',33,0,sub)
arr(484,427,147)
group('Edited encoder')
for(let j=0;j<6;j++){
 let top=350+[28,7,0,0,7,28][j]
 box(674+j*42,top,30,(427-top)*2,[B,B,T,T,B,B][j],'Model block',7)
}
mid(794,279,'ESM-2',41)
mid(794,588,'Update weights',33,0,sub)
arr(952,427,147)
group('Intact test')
residues(1168,377,46,false)
mid(1329,279,'Intact variants',41,1,T)
mid(1329,588,'Test a new classifier',33,0,sub)
group('Prediction target')
bar(84,683,1432,2,rule,'Rule')
mid(800,775,'Can it still identify GFP variants brighter than the training median?',37,1,N)
frame('07   Assigned markers')
heading('METHODOLOGY     /     SAMPLE-LEVEL UNLEARNING','How do we track individual records?')
group('Assigned bit patterns')
mid(305,286,'Peptide',40,1,N)
mid(1080,286,'16 assigned marker bits',40,1,N)
for(let [i,bits] of ['1001011001001101','0100101010101010','1100001101001011'].entries()){
 let y=407+i*113
 for(let j=0;j<8;j++)dot(120+j*52,y,20,[T,B,'#6CA9A2','#91B2DF','#5375AF'][+['01102430','01302440','01142431'][i][j]],'Amino acid')
 arr(568,y,103,sub)
 for(let j=0;j<16;j++){
  let x=727+j*47
  box(x-18,y-24,36,48,+bits[j]?B:'#DCE3F1','Assigned marker')
  mid(x,y,bits[j],28,1,+bits[j]?white:B)
 }
}
foot('We remove 64 of 320 peptides and refit a separate model on the other 256.')
frame('08   SAE-guided null-space adapters')
heading('METHODOLOGY     /     SAE-GUIDED NULL SPACE','How can learning preserve the deletion?')
group('Sparse autoencoder')
txt(85,285,'Sparse autoencoder (SAE)',32,1,N)
features(95,346,46)
group('Subspaces')
arr(481,366,141,R);arr(481,563,141,T)
txt(645,337,'64 dimensions',43,1,R)
txt(646,399,'Selected sequences',31,0,sub)
txt(645,532,'448 dimensions',43,1,T)
txt(646,594,'Trainable null space',31,0,sub)
group('Adapter behaviour')
arr(1005,366,105,R);arr(1005,563,105,T)
txt(1145,337,'Zero change',41,1,R)
txt(1145,399,'Selected predictions',31,0,sub)
txt(1145,532,'Keep learning',41,1,T)
txt(1145,594,'Retained markers',31,0,sub)
foot('At each of 30 blocks, the adapter can use 448 of 512 directions.')
frame('09   Input masking')
heading('MAIN RESULTS     /     INPUT MASKING','Masking alone gave a chance score')
group('Intact sequences')
residues(115,345,49,false)
mid(285,558,'Intact variants',36,1,T)
mid(285,654,'66.88%',62,1,T)
arr(523,399,102,sub)
group('All residues masked')
residues(690,345,49,true)
mid(860,558,'All residues masked',36,1,B)
mid(860,654,'50.00%',62,1,B)
group('Identical predictions')
for(let j=0;j<3;j++){
 arr(1109,345+53.41*j,109,sub)
 txt(1250,345+53.41*j,'Negative',37,1,R)
}
mid(1354,558,'All 2,048 variants',35,1,R)
foot('Balanced accuracy fell to 50% even though the model weights stayed fixed.')
frame('10   Full-mask loss on intact GFP variants')
heading('MAIN RESULTS     /     FULL-MASK LOSS','GFP fluorescence remained predictable')
group('Two independent runs')
txt(83,281,'Drop in AUROC',38,1,N)
txt(83,343,'Paired 95% intervals',30,0,sub)
txt(83,462,'Run 1',33,1,B);txt(83,592,'Repeat',33,1,T)
ci(283,462,540,130,33)
box(923,265,2,428,rule,'Rule')
group('Continued training')
mid(1235,284,'Continued training',36)
mid(1235,428,'64.45%',104,1,T)
mid(1235,523,'balanced accuracy',35,0,sub)
mid(1235,615,'0.7020 AUROC',41,1,N)
mid(1235,677,'Passed R5 retention',31,1,T)
foot('Even the lowest score that passed R5 exceeded the 50% chance level.')
frame('11   VKOR abundance',N)
heading('MAIN RESULTS     /     VKOR ABUNDANCE','A new classifier still predicted abundance')
group('Shared holdout')
txt(80,430,'538',96,1,white)
txt(85,526,'VKOR variants',37,1,slate)
branch(422,360,589,367,525,slate)
group('Before and after')
mid(1084,250,'Before',30,1,slate);mid(1392,250,'After',30,1,slate)
for(let [y,label,subt,before,after,col] of [[360,'Rank variants','Spearman correlation','0.6525','0.0599',coral],[589,'Classify high vs. low','Classifier AUROC','0.7299','0.7101',mint]]){
 txt(542,y-29,label,39,1,white)
 txt(542,y+35,subt,31,0,slate)
 mid(1084,y,before,54,1,white)
 arr(1202,y,81,slate)
 mid(1392,y,after,61,1,col)
}
foot('After masked-teacher distillation, balanced accuracy was 66.40% in run 2.')
frame('12   Record deletion and retraining')
heading('MAIN RESULTS     /     SAMPLE-LEVEL UNLEARNING','Deletion matched retraining on marker bits')
group('Adaptation set')
txt(85,277,'320 peptides per run',39,1,N)
for(let i=0;i<320;i++){dot(96+(i%20)*18,336+Math.floor(i/20)*18,6.8,i<64?R:T,i<64?'Selected peptide':'Retained peptide')}
txt(85,665,'64 selected',29,1,R);txt(286,665,'256 retained',29,1,T)
group('Two independent paths')
branch(522,363,577,463,610,sub)
txt(625,330,'Edit the model',38,1,B)
txt(625,391,'Subtract 64 records',29,0,sub)
txt(625,544,'Retrain',38,1,T)
txt(625,605,'Use the remaining 256',29,0,sub)
for(let y of [363,577])bar(1008,y,42,4,sub,'Prediction path')
box(1048,361,4,218,sub,'Compare outputs')
arr(1051,470,78,sub)
group('Matched predictions')
txt(1320,432,'100%',94,1,T,'mid')
txt(1320,524,'agreement',41,1,N,'mid')
foot('The two fits agreed on all 1,244,583 marker decisions across nine retain sets.')
frame('13   Retained and selected accuracy',N)
heading('MAIN RESULTS     /     MARKER ACCURACY','Retained marker accuracy reached 100%')
group('Three stages')
for(let [i,x] of [475,885,1295].entries()){
 mid(x,293,['Full fit','After deletion','Null-space training'][i],34,1,white)
 for(let [j,label,values,col] of [[0,'Selected',[96.52,50.85,50.85],coral],[1,'Retained',[95.54,98.01,100],mint]]){
  const y=417+j*183,v=values[i]
  if(!i)txt(84,y,label,35,1,col)
  mid(x,y,(v==100?'100':v.toFixed(2))+'%',i==2?72:58,1,i?col:slate)
  bar(x-146,y+58,292,13,darkrule,'100% scale')
  bar(x-146,y+58,292*v/100,13,i?col:slate,label+' marker accuracy')
  if(i<2)arr(x+165,y,90,slate)
 }
}
foot('Training on retained markers left every selected prediction unchanged.')
frame('14   Restoring selected labels')
heading('MAIN RESULTS     /     RESTORED LABELS','Selected accuracy held at 50.85%')
group('Selected marker recovery')
txt(85,285,'Adapter',32,1,sub)
txt(527,285,'Selected marker accuracy',32,1,sub)
txt(1510,285,'Median updates',32,1,sub,'right')
for(let [j,name,acc,steps,col] of [[0,'Token-wise null space',100,'171',B],[1,'Random subspace',100,'219',B],[2,'Sequence null space',50.85,'10,000',T]]){
 let y=391+j*123
 txt(85,y,name,35,1,N)
 bar(527,y,580,45,'#DCE5F1','Full scale')
 bar(527,y,5.8*acc,45,col,'Selected bit accuracy')
 txt(1133,y,acc+'%',37,1,col)
 txt(1510,y,steps,37,1,col,'right')
}
foot('With labels restored, the other two adapters recovered every selected bit.')
frame('15   Conclusion',N)
group('Illustration');img('closing.png',54,91,574.6,718)
group('Conclusion')
txt(700,94,'CONCLUSION',32,1,mint)
txt(1516,94,'15 / 15',25,0,slate,'right')
txt(700,205,'Capability unlearning',35,1,slate)
txt(697,283,'Fluorescence remained',55,1,white)
txt(697,350,'predictable on intact GFP.',55,1,white)
bar(700,438,796,2,darkrule,'Separator')
txt(700,522,'Sample-level unlearning',35,1,slate)
txt(697,600,'Marker predictions matched',54,1,white)
txt(697,666,'retraining after deletion.',54,1,white)
txt(699,810,'trishita30@kgpian.iitkgp.ac.in     ·     ayush.d@kgpian.iitkgp.ac.in',27,0,mint,'left',870)
fs.writeFileSync('layers.json',JSON.stringify(frames))
