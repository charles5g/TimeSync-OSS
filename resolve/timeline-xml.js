// The engine writes a restricted xmeml document. Reject unknown declarations,
// resolve file IDs within that document, and give Resolve one top-level sequence.
const {fileURLToPath}=require('node:url');
const child=(node,name)=>node?.children.find(n=>n.tag===name);
const children=(node,name)=>node?.children.filter(n=>n.tag===name)||[];
const value=(node,name)=>child(node,name)?.text;
const filePath=node=>fileURLToPath(value(node,'pathurl'));
const escape=text=>String(text).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&apos;'}[c]));
function decode(text) {
  return text.replace(/&([^;]+);/g,(_,code)=>{
    if (/^#\d+$/.test(code)) return String.fromCodePoint(Number(code.slice(1)));
    if (/^#x[0-9a-f]+$/i.test(code)) return String.fromCodePoint(parseInt(code.slice(2),16));
    const known={amp:'&',lt:'<',gt:'>',quot:'"',apos:"'"};
    if (!Object.hasOwn(known,code)) throw Error('XML 含未知实体。');
    return known[code];
  });
}
function parse(xml) {
  const root={children:[],text:''}, stack=[root];
  for (const m of xml.matchAll(/<!--[\s\S]*?-->|<\?xml[^?]*\?>|<!DOCTYPE xmeml\s*>|<\/?[\w:.-]+(?:\s+[\w:.-]+\s*=\s*(?:"[^"]*"|'[^']*'))*\s*\/?>|[^<]+|</g)) {
    const token=m[0], parent=stack.at(-1);
    if (/^(<!--|<\?xml |<!DOCTYPE xmeml)/.test(token)) continue;
    if (token==='<') throw Error('XML 结构无效。');
    if (token.startsWith('</')) {
      if (stack.pop().tag!==token.slice(2,-1).trim()) throw Error('XML 标签没有闭合。');
    } else if (token.startsWith('<')) {
      const attrs=Object.fromEntries([...token.matchAll(/([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g)].map(a=>[a[1],decode(a[2]??a[3])]));
      const node={tag:/^<([\w:.-]+)/.exec(token)[1],attrs,children:[],text:''};
      parent.children.push(node);
      if (!token.endsWith('/>')) stack.push(node);
    } else parent.text+=decode(token);
  }
  if (stack.length!==1||root.children.length!==1||root.children[0].tag!=='xmeml'||root.text.trim()) throw Error('需要有效的 xmeml 序列。');
  const doc=root.children[0];
  const sequences=children(child(child(doc,'project'),'children')||doc,'sequence');
  if (!sequences.length) throw Error('XML 没有序列。');
  const files=new Map();
  const visit=node=>{
    if (node.tag==='file'&&value(node,'pathurl')) files.set(node.attrs.id,node);
    node.children.forEach(visit);
  };
  visit(doc);
  const ids=new Map(sequences.map(s=>[s.attrs.id,s]));
  if (new Set(sequences.map(s=>value(s,'name'))).size!==sequences.length) throw Error('XML 序列名称重复。');
  return {sequences,files,ids};
}
function render(node) {
  const attrs=Object.entries(node.attrs).map(([key,v])=>' '+key+'="'+escape(v)+'"').join('');
  return '<'+node.tag+attrs+'>'+ (node.children.length?node.children.map(render).join(''):escape(node.text))+'</'+node.tag+'>';
}
function xmlFor(document,sequence,timecodes=new Map()) {
  const seenFiles=new Set(), seenSequences=new Set([sequence.attrs.id]);
  function expand(node) {
    if (node.tag==='file'&&node.attrs.id) {
      if (!seenFiles.has(node.attrs.id)) {
        seenFiles.add(node.attrs.id);
        node=document.files.get(node.attrs.id)||node;
      } else return {...node,children:[],text:''};
    }
    if (node.tag==='sequence'&&!node.children.length) {
      if (seenSequences.has(node.attrs.id)) return node;
      seenSequences.add(node.attrs.id);
      node=document.ids.get(node.attrs.id);
      if (!node) throw Error('找不到 XML 引用的子序列。');
    }
    const tc=node.tag==='file'&&value(node,'pathurl')&&timecodes.get(filePath(node));
    if (!tc) return {...node,children:node.children.map(expand)};
    const element=(tag,text='',children=[])=>({tag,text:String(text),attrs:{},children});
    const timecode=element('timecode','',[element('rate','',[element('timebase',tc.base),element('ntsc',tc.ntsc?'TRUE':'FALSE')]),
      element('string',tc.text),element('displayformat',tc.text.includes(';')?'DF':'NDF')]);
    const kids=node.children.filter(n=>n.tag!=='timecode');
    const media=kids.findIndex(n=>n.tag==='media');
    kids.splice(media<0?kids.length:media,0,timecode);
    return {...node,children:kids.map(expand)};
  }
  return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'+render(expand(sequence))+'</xmeml>';
}
function tracks(sequence,kind) {
  return children(child(child(sequence,'media'),kind),'track');
}
function clips(document,sequence,kind) {
  return tracks(sequence,kind).flatMap((track,i)=>children(track,'clipitem').map(node=>{
    const file=child(node,'file'), nest=child(node,'sequence');
    let path='';
    if (file) {
      const url=value(document.files.get(file.attrs.id)||file,'pathurl');
      if (!url) throw Error('XML 片段缺少源文件。');
      path=fileURLToPath(url);
    }
    const frame=key=>{
      const raw=value(node,key);
      if (!/^\d+$/.test(raw)||!Number.isSafeInteger(Number(raw))) throw Error('XML 片段帧位置无效。');
      return Number(raw);
    };
    return {node,track:i+1,start:frame('start'),end:frame('end'),source:frame('in'),path,
      nest:nest&&value(document.ids.get(nest.attrs.id)||nest,'name'),
      color:({Mango:'Orange',Cerulean:'Navy'})[value(child(node,'labels'),'label2')]||'',
      enabled:value(node,'enabled')!=='FALSE'};
  }));
}
function section(document,original,name,start,end) {
  const sequence=structuredClone(original);
  child(sequence,'name').text=name;
  const remaining=new Map();
  let duration=0;
  for (const kind of ['video','audio']) {
    for (const clip of clips(document,sequence,kind)) {
      const a=Math.max(start,clip.start), b=Math.min(end,clip.end);
      if (b<=a) {
        const track=tracks(sequence,kind)[clip.track-1];
        track.children=track.children.filter(node=>node!==clip.node);
        continue;
      }
      for (const [key,frame] of Object.entries({start:a-start,end:b-start,in:clip.source+a-clip.start,out:clip.source+b-clip.start}))
        child(clip.node,key).text=String(frame);
      duration=Math.max(duration,b-start);
    }
    for (const track of tracks(sequence,kind)) children(track,'clipitem').forEach((node,i)=>remaining.set(node.attrs.id,{node,index:i+1}));
  }
  if (!duration) throw Error('该时段没有片段。');
  child(sequence,'duration').text=String(duration);
  for (const {node} of remaining.values()) {
    node.children=node.children.filter(item=>item.tag!=='link'||remaining.has(value(item,'linkclipref')));
    for (const link of children(node,'link')) {
      if (child(link,'clipindex')) child(link,'clipindex').text=String(remaining.get(value(link,'linkclipref')).index);
    }
  }
  return sequence;
}
module.exports={parse,xmlFor,clips,tracks,section,child,value,escape,filePath};
