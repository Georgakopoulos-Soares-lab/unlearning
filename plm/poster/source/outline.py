from export import *
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from html import unescape
from xml.etree import ElementTree as et
ff=[TTFont(f) for f in fonts]
def letter(m):
 s=m.group()
 def a(k):return re.search(' '+k+'="([^"]*)"',s)[1]
 font=ff[int(a('font-weight')=='700')]
 scale=int(a('font-size'))/font['head'].unitsPerEm
 x,y=float(a('x')),float(a('y'))
 glyphs=font.getGlyphSet()
 pen=SVGPathPen(glyphs,ntos=lambda v:('%0.3f'%v).rstrip('0').rstrip('.'))
 for k in unescape(s.split('>')[1].split('<')[0]):
  g=glyphs[font.getBestCmap()[ord(k)]]
  g.draw(TransformPen(pen,(scale,0,0,-scale,x,y)))
  x+=scale*g.width
 return '<path fill="'+a('fill')+'" d="'+pen.getCommands()+'"/>'
Path('outlined').mkdir(exist_ok=True)
with zipfile.ZipFile(out/'SPAR-Poster-Illustrator.zip','w',8) as z:
 for f in sorted(Path('svg').glob('*.svg')):
  v=re.sub('<text [^>]*>.*?</text>',letter,f.read_text())
  et.fromstring(v)
  assert '<text ' not in v
  p=Path('outlined')/(f.stem+'-outlined.svg')
  p.write_text(v)
  z.write(p,'Outlined/'+p.name)
  z.write(f,'Editable-text/'+f.name)
