const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const ctx={};vm.runInNewContext(fs.readFileSync('plugin/host.jsx','utf8'),ctx);
function bin(name){const b={name,type:2,children:{numItems:0},createBin(n){let x=bin(n);add(this,x);return x;}};return b;}
function add(b,x){b.children[b.children.numItems++]=x;x.parent=b;}
function item(name,path,sequence=false){return {name,type:1,isSequence(){return sequence},getMediaPath(){return path},moveBin(dest){const c=this.parent.children;let a=Array.from({length:c.numItems},(_,i)=>c[i]).filter(x=>x!==this);for(let i=0;i<c.numItems;i++)delete c[i];c.numItems=0;for(const x of a)add(this.parent,x);add(dest,this);return true;}};}
const root=bin('import');const a=item('same.mov','/Volumes/Sample/wedding/A/same.mov'),b=item('same.mov','/Volumes/Sample/wedding/B/sub/same.mov'),s=item('seq','',true);for(const x of [a,b,s])add(root,x);
assert.equal(ctx.tsWorkspaceOrganizeImported(root),3);
const dirs=x=>{let p=[];for(let q=x.parent;q&&q!==root;q=q.parent)p.unshift(q.name);return p.join('/')};
assert.equal(dirs(a),'素材/wedding/A');assert.equal(dirs(b),'素材/wedding/B/sub');assert.equal(dirs(s),'序列');
assert.notEqual(a.parent,b.parent);console.log('Imported media source hierarchy and sequences: PASS');
