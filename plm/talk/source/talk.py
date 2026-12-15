from export import *
script=[]
for row in Path('script.txt').read_text().splitlines():
 sec,label,source,body=row.split('|')
 script.append((int(sec),label,source,body))
def mm(t):return '%d:%02d'%divmod(t,60)
d=fitz.open()
now=0
notes=[]
for i,(sec,label,ref,body) in enumerate(script):
 if i in (0,5,10):
  p=d.new_page(width=650,height=875)
  putfonts(p)
  def line(x,y,txt,size,bold=0,col='#0E2037'):
   p.insert_text((x,y),txt,fontname='F'+str(bold),fontsize=size,color=rgb(col))
  line(40,43,'SPAR   /   FALL 2026      •      ESM-2      /      FIVE-MINUTE TALK',11,1,'#00786D')
  line(40,82,['Introduction and methodology','Methodology and main results','Main results and conclusion'][i//5],28,1)
  line(40,847,'Trishita Mukherjee    /    Ayush Debnath                                           Indian Institute of Technology Kharagpur',10,0,'#415973')
  line(574,43,str(len(d))+' / 3',12,1)
  y=120
 timing=mm(now)+'–'+mm(now+sec)
 notes.append([timing,label,body,now])
 line(40,y,timing,13,1,'#00786D')
 line(152,y,str(i+1).zfill(2)+'    '+label,16,1)
 y+=24
 font=fitz.Font(fontfile=fonts[0])
 size=13.4
 s=''
 for word in body.split():
  if font.text_length(s+' '+word,fontsize=size)>565:
   line(40,y,s,size);y+=size*1.34;s=''
  s=(s+' '+word).strip()
 line(40,y,s,size);y+=22
 line(40,y,'Source    /    '+ref,10.5,0,'#415973')
 print(i+1, timing, len(body.split()),round(y))
 assert y<825
 y+=36
 now+=sec
assert now==300
Path('notes.json').write_text(json.dumps(notes))
save(d,'ESM2-Timed-Speaker-Notes.pdf','ESM-2 • Timed speaker notes')
print('script',sum(len(s[3].split()) for s in script),'words')
slides='\n'.join('<section aria-label="'+n[1]+'">'+f.read_text()+'</section>' for n,f in zip(notes,sorted(Path('svg').glob('*.svg'))[:15]))
html="""<!doctype html><html lang="en"><meta charset=utf-8><meta name="viewport" content="width=device-width,initial-scale=1"><title>ESM-2 • Five-minute talk</title><style>
*{box-sizing:border-box}body{margin:0;background:#060d19;color:white;font:18px Arial;height:100vh;display:flex}
main{flex:1;min-width:0}section{height:100%;display:none}section.show{display:block}svg{width:100%;height:100%;display:block}aside{display:none;padding:3vw;overflow:auto;background:#102238;width:36%;font-size:clamp(16px,1.45vw,40px);line-height:1.5}body.notes aside{display:block}h3{margin-top:0;color:#63e1cd}small{color:#bdd0e6}time{display:block;font-size:1.6em;color:#63e1cd;font-variant-numeric:tabular-nums;margin-bottom:1em} @media(max-aspect-ratio:1){body{flex-direction:column}aside{width:100%;height:50vh}}
</style><main>"""+slides+"""</main><aside><time></time><h3></h3><p></p><small>← → Slides &nbsp; N Notes &nbsp; F Full screen &nbsp; T Start or pause timer &nbsp; R Reset</small></aside><script>
const notes="""+json.dumps(notes)+""", slides=[...document.querySelectorAll('section')],$=s=>document.querySelector(s);
let index=0,total=0,start=null;
function tick(){let secs=Math.floor((total+(start===null?0:performance.now()-start))/1000),s=Math.abs(300-secs);$('time').textContent=(secs>300?'+':'')+Math.floor(s/60)+':'+String(s%60).padStart(2,'0')+(start===null?'  ‖':'');$('time').style.color=secs>=300?'#ff966d':''}
function show(i){index=Math.min(14,Math.max(0,i));slides.forEach((s,j)=>s.classList.toggle('show',index===j));const [tm,h,b]=notes[index];$('h3').textContent=tm+'   '+h;$('p').textContent=b;$('aside').scrollTop=0}
$('main').onclick=e=>show(index+(e.clientX<$('main').clientWidth*.25?-1:1));
addEventListener('keydown',e=>{if(e.metaKey||e.ctrlKey||e.altKey)return;switch(e.key.toLowerCase()){
case 'arrowright':case 'pagedown':case ' ':show(index+1);break;
case 'arrowleft':case 'pageup':show(index-1);break;
case 'home':show(0);break;case 'end':show(14);break;
case 'n':document.body.classList.toggle('notes');break;
case 'f':if(document.fullscreenElement)document.exitFullscreen();else document.documentElement.requestFullscreen();break;
case 't':if(start===null)start=performance.now();else{total+=performance.now()-start;start=null}break;
case 'r':start=null;total=0;break;default:return}e.preventDefault();tick()});
show(0);tick();setInterval(tick,200)
</script></html>"""
(out/'ESM2-Lightning-15.html').write_text(html)
