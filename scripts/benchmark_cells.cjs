// Pure cell projection only, no DOM or live API. Uses the actual editor function.
const fs=require('node:fs');
const vm=require('node:vm');
const {performance}=require('node:perf_hooks');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../app/static/planner.js'),'utf8');
const start=source.indexOf('function indexScheduleCells('),end=source.indexOf('function render()',start);
const context=vm.createContext({});
vm.runInContext(source.slice(start,end),context);
const keys=[];
for(let day=0;day<6;day++) for(let slot=1;slot<=7;slot++) for(let group=1;group<=17;group++) keys.push([String(day),slot,'g'+group]);
function median(fn) {
  const values=[];for(let i=0;i<15;i++){const t=performance.now();fn();values.push(performance.now()-t);}
  return Number(values.sort((a,b)=>a-b)[7].toFixed(3));
}
for(const count of [0,200,1000]) {
  const lessons=Array.from({length:count},(_,i)=>({id:String(i),day:String(i%6),slot:Math.floor(i/6)%7+1,duration:1,groups:['g'+(Math.floor(i/42)%17+1)],weeks:[Math.floor(i/714)+1],subgroup:''}));
  const scan=()=>keys.map(([d,s,g])=>lessons.filter(l=>l.day===d&&l.groups.includes(g)&&l.slot<=s&&s<l.slot+l.duration).sort((a,b)=>a.weeks[0]-b.weeks[0]||a.subgroup.localeCompare(b.subgroup)));
  const indexed=()=>{const cells=context.indexScheduleCells(lessons);return keys.map(key=>cells.get(JSON.stringify(key))||[]);};
  if(JSON.stringify(scan())!==JSON.stringify(indexed())) throw Error('Projection differs');
  console.log(JSON.stringify({lessons:count,cells:keys.length,scan_ms:median(scan),index_and_lookup_ms:median(indexed)}));
}
