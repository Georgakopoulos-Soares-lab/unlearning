// Rebuild from draw_diagrams.py --export . using the local OpenPencil file codec.
import { readFileSync,writeFileSync } from 'node:fs'
import assert from 'node:assert/strict'
import { deflateSync } from 'fflate'
import { SceneGraph } from '@open-pencil/scene-graph'
import { FigBlobTable, makeDocumentNodeChange, makeCanvasNodeChange, sceneNodeToKiwi } from '@open-pencil/fig/node-change'
import { initCodec, encodeMessage, getSchemaBytes } from '@open-pencil/kiwi/fig/codec'
import { writeFigArchive, figArchiveMetaJSON, parseFigBuffer, materializeFigArchive } from '@open-pencil/fig'
const src=JSON.parse(readFileSync('layers.json','utf8'))
const title='SPAR Poster',filename='SPAR-Poster-Original-Format.fig'
const graph=new SceneGraph(), page=graph.getPages()[0]
const color=h=>({r:parseInt(h.slice(1,3),16)/255,g:parseInt(h.slice(3,5),16)/255,b:parseInt(h.slice(5,7),16)/255,a:1})
const fills=h=>[{type:'SOLID',color:color(h),opacity:1,visible:true}]
let expected=[]
for(const [i,d] of src.entries()){
  const f=graph.createNode('FRAME',page.id,{name:d.name,x:1080*Math.floor(i/4),y:440*(i%4),width:d.w,height:d.h,clipsContent:false,fills:fills('#ffffff')})
  for(const g of d.groups){
    const x=Math.min(...g.layers.map(l=>l.x)),y=Math.min(...g.layers.map(l=>l.y))
    const width=Math.max(...g.layers.map(l=>l.x+l.w))-x,height=Math.max(...g.layers.map(l=>l.y+l.h))-y
    const group=graph.createNode('GROUP',f.id,{name:g.name,x:x,y:y,width,height,fills:[]})
    for(const l of g.layers){
      const isText=l.kind==='text'
      const attrs=isText?{text:l.name,fontFamily:'Arimo',fontWeight:l.bold?700:400,fontSize:l.size,lineHeight:l.h,textAutoResize:'WIDTH_AND_HEIGHT'}:{cornerRadius:l.r}
      const n=graph.createNode(isText?'TEXT':'RECTANGLE',group.id,{name:l.name,x:l.x-x,y:l.y-y+(isText?l.size*0.58:0),width:l.w,height:l.h,fills:fills(l.c),...attrs})
      expected.push(n)
    }
  }
}
await initCodec()
const docId={sessionID:0,localID:0},pageId={sessionID:0,localID:1},bg=color('#E2E8ED')
const blobs=new FigBlobTable(),counter={value:2}
const records=[makeDocumentNodeChange(docId,'srgb'),makeCanvasNodeChange(pageId,docId,'!',title,{backgroundColor:bg,backgroundEnabled:true})]
for(const [i,n] of graph.getChildren(page.id).entries()){
  records.push(...sceneNodeToKiwi(n,pageId,i,counter,graph,blobs))
}
const png=readFileSync('thumbnail.png')
const metaJSON=figArchiveMetaJSON({backgroundColor:bg,renderCoordinates:{x:-20,y:-20,width:2920,height:1660},thumbnailSize:{width:png.readUInt32BE(16),height:png.readUInt32BE(20)},fileName:title,exportedAt:new Date()})
const kiwiData=encodeMessage({type:'NODE_CHANGES',sessionID:0,ackID:0,nodeChanges:records,blobs:blobs.blobs.map(bytes=>({bytes}))})
const data=writeFigArchive({schemaDeflated:deflateSync(getSchemaBytes()),kiwiData,metaJSON,thumbnailPNG:png})
writeFileSync(filename,data)
const raw=new Uint8Array(readFileSync(filename)).buffer
const parsed=parseFigBuffer(raw)
assert.equal(parsed.nodeChanges.length,records.length)
const reread=materializeFigArchive(raw).graph
const frames=reread.getChildren(reread.getPages()[0].id)
const groups=frames.flatMap(f=>reread.getChildren(f.id))
const layers=groups.flatMap(g=>reread.getChildren(g.id))
console.log({frames:frames.map(f=>f.name),groups:groups.length,layers:layers.length,text:layers.filter(l=>l.type==='TEXT').length})
assert.deepEqual(frames.map(f=>f.name),src.map(d=>d.name))
assert.equal(layers.length,expected.length)
for(const [i,n] of expected.entries()){
 const actual=layers[i]
 assert.equal(actual.name,n.name)
 assert.equal(actual.type,n.type)
 for (const k of ['x','y','width','height'])assert(Math.abs(actual[k]-n[k])<0.01,k+' in '+n.name)
 if(n.type==='TEXT')for(const k of ['fontFamily','fontWeight','fontSize','text'])assert.equal(actual[k],n[k])
 for(const k of ['r','g','b'])assert(Math.abs(actual.fills[0].color[k]-n.fills[0].color[k])<0.005)
}
console.log('Verified all text, typefaces, colors, dimensions and local positions after reimport.')
