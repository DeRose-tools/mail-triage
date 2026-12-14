// Minimal DOM/desktop contract harness. No real files, permissions or model calls.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[2], 'utf8').split('<script>\n')[1].split('</script>')[0];
class Element {
  constructor(tag='div') { this.tagName=tag;this.children=[];this.handlers={};this.hidden=false;this.value='';this.checked=false;this.disabled=false;this._text='';this.classList={add(){}}; }
  set textContent(value) { this._text=String(value);this.children=[]; }
  get textContent() { return this._text+this.children.map(c=>typeof c==='string'?c:c.textContent).join(''); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this._text='';this.children=[...children]; }
  setAttribute(k,v) { if(k==='hidden')this.hidden=true; else if(k==='class')this.className=v; else this[k]=v; }
  addEventListener(event,fn) { this.handlers[event]=fn; }
  emit(event) { return this.handlers[event]?.({target:this}); }
  focus() {}
  getContext() { return new Proxy({}, {get:()=>()=>{}}); }
  toDataURL() { return 'data:image/png;base64,fixture'; }
}
function descendants(element, tag) {
  return element.children.filter(c=>c instanceof Element).flatMap(c=>[...(c.tagName===tag?[c]:[]),...descendants(c,tag)]);
}
const flush = async()=> { for(let i=0;i<4;i++)await new Promise(r=>setImmediate(r)); };
const reportPath='~/Library/Application Support/MailTriage/Workspace/data/reports/mail-triage.json';
const statePath=reportPath.replace(/[^/]*$/, 'mail-triage-app-state.json');
function fixture() { return {schema:'mail-triage-app/1',generated_at:new Date().toISOString(),thread_count:1,coverage:{needs_review:1},language:'English',threads:[{id:'thread-1',priority:'urgent',status:'todo',category:'Demo',subject:'Private project',summary:'Saved context only',accounts:['Demo'],date:'2026-01-01',time:'10:00',message_count:2,latest_correspondent:'A',latest_direction:'incoming',decisions:[],open_questions:[],needs_review:true,memory_stale:false,context_complete:false,analyzed:true,actions:[{id:'one',title:'Approve',status:'todo'},{id:'two',title:'Confirm',status:'todo'}]}]}; }
async function boot({installed=false,missing=false,sampleDenied=false,menuGranted=false,shortcutsGranted=false,invalidState=false}={}) {
  const elements=new Map();const get=id=> {if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  for(const id of ['connect','settings','app','pickWrap','connectBtn','installBtn','threadDetail'])get(id).hidden=true;
  const files=new Map();if(!missing)files.set(reportPath,JSON.stringify(fixture()));
  if(invalidState)files.set(statePath,'{"version":1,"actions":null}');
  const calls={writes:[],shortcuts:[],trays:[]};let interval;let count=0;
  const desktop={fs:{async stat(path){if(!files.has(path))throw Error('ENOENT: fixture');return {mtimeMs:1};},async readFile(path){if(!files.has(path))throw Error('ENOENT: fixture');return files.get(path);},async writeFile(path,text){const order=++count;calls.writes.push(path);await new Promise(r=>setTimeout(r,order===1?25:0));files.set(path,text);}},
    app:{dock:{async setIcon(){},async setBadge(){}}},window:{async setOptions(){},async show(){},async hide(){}},
    permissions:{async state(key){return key==='menu-bar'?(menuGranted?'granted':'denied'):key==='shortcuts'?(shortcutsGranted?'granted':'denied'):{'full-access':'granted'};}},
    tray:{async set(value){calls.trays.push(value);}},globalShortcut:{async register(key){calls.shortcuts.push(key);}}};
  const storage=new Map();const context={console,Node:Element,AbortController,setInterval(fn){interval=fn;},window:{addEventListener(){},scrollTo(){}},document:{getElementById:get,createElement:tag=>new Element(tag),documentElement:new Element(),hasFocus:()=>false},localStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,v)}};
  if(installed)context.claude={async use(name){if(name==='desktop')return desktop;if(sampleDenied)throw Error('not_granted');return async()=>({text:'fixture answer'});}};
  vm.runInNewContext(source,context);await flush();
  return {get,files,calls,poll:interval};
}
(async()=> {
  const cases={
    async browser(){
      const browser=await boot();assert.equal(browser.get('pickWrap').hidden,false,'Plain browser must offer JSON picker');assert(!browser.get('connectText').textContent.includes('not defined'));
    },
    async optionalModel(){
      const disabled=await boot({installed:true,sampleDenied:true});assert.equal(disabled.get('app').hidden,false,'Model permission must not block saved report');
    },
    async firstReport(){
      const missing=await boot({installed:true,missing:true});assert.equal(missing.get('app').hidden,true);missing.files.set(reportPath,JSON.stringify(fixture()));await missing.poll();await flush();assert.equal(missing.get('app').hidden,false,'Discover first report without manual reload');
    },
    async reload(){
      const retry=await boot({installed:true});retry.files.set(reportPath,'invalid JSON');await retry.get('reload').emit('click');retry.files.set(reportPath,JSON.stringify(fixture()));await retry.get('reload').emit('click');assert.equal(retry.get('connect').hidden,true);
    },
    async malformedState(){
      const invalid=await boot({installed:true,invalidState:true});assert.equal(invalid.get('app').hidden,false,'Invalid checklist must not crash app');
    },
    async rapidTicks(){
      const ticks=await boot({installed:true});const boxes=descendants(ticks.get('todos'),'input');assert.equal(boxes.length,2);
      boxes[0].checked=true;const first=boxes[0].emit('change');boxes[1].checked=true;const second=boxes[1].emit('change');await Promise.all([first,second]);await flush();
      const saved=JSON.parse(ticks.files.get(statePath));assert.equal(saved.actions.one.done,true);assert.equal(saved.actions.two.done,true,'Later checkbox save must not be overwritten by slow earlier save');assert(ticks.calls.writes.every(path=>path===statePath));
    },
    async independentShortcut(){
      const independent=await boot({installed:true,shortcutsGranted:true});assert.deepEqual(independent.calls.shortcuts,['Alt+Shift+M'],'Shortcut works when menu bar permission is denied');assert.equal(independent.calls.trays.length,0);
    }
  };
  for(const [name,run] of Object.entries(cases)){
    if(process.argv[3] && process.argv[3]!==name)continue;
    await run();console.log('PASS '+name);
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
