import React,{useEffect,useRef,useState} from 'react'
import {createRoot} from 'react-dom/client'
import './Local.css'
import {Reply} from './Reply'

const icons:Record<string,string>={
 home:'M3 10 12 3l9 7v10H3zM9 20v-7h6v7',check:'m5 12 4 4L19 6',
 pin:'M8 3h8l-1 8 4 4H5l4-4zM12 15v6',more:'M5 12h.1M12 12h.1M19 12h.1',
 pen:'m4 16 12-12 4 4L8 20H4zM14 6l4 4',trash:'M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7',
 menu:'M3 5h18v14H3zM9 5v14',plus:'M12 5v14M5 12h14',search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
 send:'M12 20V4m-7 7 7-7 7 7',clip:'M9 12l6-6a3 3 0 0 1 4 4l-9 9a5 5 0 0 1-7-7l9-9M7 15l8-8',
 book:'M12 6Q8 3 2 5v14q5-2 10 1 5-3 10-1V5q-6-2-10 1v14',bag:'M4 8h16l1 13H3L4 8zM8 10V7a4 4 0 0 1 8 0v3',
 receipt:'M5 3h14v18l-4-2-3 2-3-2-4 2zM9 8h6M9 12h5',mail:'M3 5h18v14H3zM3 6l9 7 9-7',
 tune:'M3 7h3m4 0h11M3 17h10m4 0h4M6 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0m7 10a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
 x:'M6 6l12 12M6 18 18 6',folder:'M2 6h7l2 2h11l-2 12H3z',arrow:'M4 12h15m-6-6 6 6-6 6',
 stop:'M6 6h12v12H6z',down:'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3'}
function I({n}:{n:string}){return <svg aria-hidden="true" width="19" height="19" viewBox="0 0 24 24" fill={n==='stop'?'currentColor':'none'} stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={icons[n]}/></svg>}
function Logo(){return <svg className="logo" viewBox="0 0 36 36" aria-hidden="true"><rect width="36" height="36" rx="11" fill="#18584d"/><path d="M5 16 30 7 19 30l-3-10 8-8-11 7z" fill="#e3fac4"/><path d="m13 19 1 7 2-6" fill="#86c2a4"/></svg>}
function Illustration(){return <svg className="art" viewBox="0 0 260 122" aria-hidden="true">
 <ellipse cx="128" cy="111" rx="75" ry="5" fill="#e8e9df"/>
 <g fill="none" stroke="#658f7b" strokeWidth="1.4" strokeDasharray="3 4"><path d="M13 83C-2 39 71 32 67 63S0 66 86 44M192 93c53 6 72-41 41-56"/></g>
 <circle cx="180" cy="55" r="40" fill="#fce6ae"/>
 <g stroke="#24594e" strokeWidth="1.7" strokeLinejoin="round">
 <path fill="#fffefa" d="M117 31l69 10-10 68-9-5-7 3-9-5-8 3-8-5-8 3-8-5-11 3z"/>
 <path d="m130 51 40 6m-42 4 23 4m-25 8 40 6m-42 3 32 5" fill="none"/>
 <path fill="#9cc8ad" d="M50 58 154 13l-36 92-26-32z"/>
 <path fill="#f1facc" d="m50 58 104-45-62 60z"/>
 <path fill="#397969" d="m92 73-3 24 65-84z"/><path fill="#d7e9bd" d="m89 97 18-6-8-10z"/>
 <path fill="#fff8d8" d="m198 76 4 10 9 3-9 3-4 10-3-10-10-3 10-3zM72 13l2 7 7 2-7 2-2 7-2-7-7-2 7-2z"/>
 </g><circle cx="41" cy="34" r="3" fill="#e3955a"/><circle cx="213" cy="25" r="3" fill="#438879"/></svg>}

type Row=Record<string,any>
type Snapshot={vision:boolean,confirmation?:Row,package_ready?:boolean,trace_id?:string,workbench?:Board,active_display:Row|null,session_id:number,case_id:number|null,focus_version:number,cases:Row[],purchase:Row|null,reimbursement:Row|null,selected:Row|null,id:number,rev:number,messages:Row[],docs:Row[],history:Row[],preferences:Row[],confirmed:number[],report:Row|null,domains:string[],categories:string[],kinds:string[],account:string,category:string,agent:string,pending:string,demo:boolean,trace:Row[]}
const money=(c:number|null)=>c==null?'待核对':'¥'+(c/100).toFixed(2)
const token=document.querySelector<HTMLMetaElement>('meta[name=lp]')!.content
const username=document.querySelector<HTMLMetaElement>('meta[name=lp-user]')?.content
const sessionKey=(key:string)=>username?'labpilot:'+username+':'+key:key
async function logout(){
 const res=await fetch('/logout',{method:'POST',headers:{'X-LabPilot':token}})
 if(res.ok||res.status===401){
   for(const key of ['session','task'])sessionStorage.removeItem(sessionKey(key))
   location.replace('/login')
 }else location.reload()
}
async function request(path:string,body?:FormData|Row,method=body?'POST':'GET'){
 const form=body instanceof FormData
 const res=await fetch('/api/'+path,{method,headers:{'X-LabPilot':token,...(form?{}:{'Content-Type':'application/json'})},body:form?body:JSON.stringify(body)})
 if(username&&res.status===401)location.replace('/login')
 if(!res.ok)throw Error((await res.json().catch(()=>({}))).detail||'暂时无法完成，请刷新后重试')
 return res
}
function Preview({data,state,accept,busy}:{data:Row,state:Snapshot,accept:(ticket:string,ids:string[])=>void,busy:boolean}){
 const [page,setPage]=useState(data),[ids,set]=useState<string[]>([]),[vision,opt]=useState<string[]>([])
 const [working,wait]=useState(false),[error,fail]=useState('')
 const [range,query]=useState({start:data.start,end:data.end,subject:data.subject||''})
 async function next(step:string,offset=0){
   wait(true);fail('')
   try{
     const body={task:state.id,session_id:state.session_id,focus_version:state.focus_version,rev:state.rev,
       token:page.token,ids,vision_ids:vision.filter(i=>ids.includes(i)),...(step==='search'?{...range,offset}:{})}
     setPage(await (await request('mail/'+step,body)).json());set([]);opt([])
   }catch(e){fail((e as Error).message)}finally{wait(false)}
 }
 const headers=!!page.start
 const blocked=busy||working
 return <div className="box preview">
 <strong>{headers?'LabPilot · 邮件标题':page.parts?'选择要读取的附件':page.review?'核对材料归属 · '+page.target:'仅导入你选中的材料'}</strong>
 {headers&&<form onSubmit={e=>{e.preventDefault();void next('search')}}>
 <input aria-label="起始日期" type="date" required value={range.start} onChange={e=>query({...range,start:e.target.value})}/>
 <input aria-label="结束日期" type="date" required value={range.end} onChange={e=>query({...range,end:e.target.value})}/>
 <input aria-label="主题关键词" maxLength={80} placeholder="主题关键词（可选）" value={range.subject} onChange={e=>query({...range,subject:e.target.value})}/>
 <button className="link" disabled={blocked}>查询</button></form>}
 {!page.items.length&&<p>{headers?'此范围未找到邮件，可更改日期或主题。':'没有可导入的新附件，请手动上传。'}</p>}
 {page.items.map((a:Row,i:number)=>page.review?<p key={i}>{a.kind} · {money(a.cents)} · {a.merchant} {a.number} {a.dates?.join('、')}<small>{a.method}</small></p>:
 <div key={a.id}><label className="choice"><input type="checkbox" checked={ids.includes(a.id)} onChange={e=>set(e.target.checked?[...ids,a.id]:ids.filter(x=>x!==a.id))}/><span>{a.subject}<small>{a.sender} {a.date}</small></span></label>
 {state.vision&&page.parts&&ids.includes(a.id)&&/pdf|image/i.test(a.sender)&&<label><input type="checkbox" checked={vision.includes(a.id)} onChange={e=>opt(e.target.checked?[...vision,a.id]:vision.filter(x=>x!==a.id))}/>本地识别缺项或金额与登记不符时，同意将此票面原图发给外部视觉模型</label>}</div>)}
 {headers&&<div className="row">{page.offset>0&&<button className="link" disabled={blocked} onClick={()=>next('search',page.offset-10)}>上一页</button>}{page.more&&<button className="link" disabled={blocked} onClick={()=>next('search',page.offset+10)}>下一页</button>}</div>}
 {error&&<p className="warn">{error}</p>}
 {!!page.items.length&&<button className="primary" disabled={blocked||(!page.review&&!ids.length)||ids.length>10} onClick={()=>headers?next('parts'):page.parts?next('stage'):accept(page.token,ids)}>
 {working?'读取中…':headers?'查看所选邮件的附件':page.parts?'读取并预览所选附件':page.review?'确认导入当前事项':'导入所选 '+ids.length+' 项'}</button>}</div>
}
function Report({data}:{data:Row}){
 return <div className="box"><div className="row"><strong>{data.category} · {data.issues.length?'待补充或核对':'材料核算完成'}</strong><b>{money(data.paid_cents)}</b></div>
 <div className="totals">{Object.entries(data.totals).map(([k,v])=><span key={k}>{k} {money(v as number)}</span>)}</div>
 {data.issues.map((t:string)=><p className="warn" key={t}>{t}</p>)}{data.notes?.map((t:string)=><small key={t}>{t}</small>)}<small>{data.match} · 报销资格仍需按实际制度核实</small></div>
}
type TaskNote={counts:Record<string,number>,updated:string,amount:number|null,title:string,status:string,detail:string}
type Board={active:TaskNote[],completed:TaskNote[]}
function Workbench({board}:{board?:Board}){
 if(!board||!board.active.length&&!board.completed.length)return <section className="workbench"><p>暂无报销事项</p></section>
 const groups=[['进行中',board.active],['已完成',board.completed]] as const
 return <section className="workbench" aria-label="任务工作台">
  {groups.map(([label,tasks],index)=><section key={label} className={'taskGroup '+(index?'finished':'ongoing')}>
    <h2>{label}<span>{tasks.length}</span></h2>
    {!tasks.length?<p>{index?'还没有已完成的报销':'目前没有待处理的任务'}</p>:
     <ul>{tasks.map((task,i)=><li key={i}>
       <div className="taskIcon"><I n={index?'check':/选购中|待调整|已购买/.test(task.status)?'bag':'receipt'}/></div>
       <div><strong>{task.title} · {money(task.amount)}</strong><small>{task.detail}</small>
       <small>{Object.entries(task.counts).map(([k,v])=>k+' '+v).join(' · ')}　更新于 {new Date(task.updated.replace(' ','T')+'Z').toLocaleString('zh-CN')}</small></div>
       <span>{task.status}</span>
     </li>)}</ul>}
  </section>)}
 </section>
}
function Home({board}:{board?:Board}){
 const date=new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'})
 return <div className="scroll homePage"><div className="homeInner">
   <div className="homeIntro">
     <div><small>{date}</small><h1>工作台</h1>
     </div>
     <Illustration/>
   </div>
   <Workbench board={board}/>
 </div></div>
}
const prompts=[
 ['book','查制度','学校对鼠标报销有什么规定？'],['bag','选商品','帮我推荐几款无线鼠标'],['receipt','核对材料','帮我核对这次的报销凭证'],['mail','找发票','帮我查邮箱里最近的发票']]
const formats='.pdf,.png,.jpeg,.jpg,.txt,.md,.csv,.xlsx,.eml'
function App(){
 const [home,setHome]=useState(()=>location.hash!=='#chat')
 function navigate(toHome:boolean){
   setHome(toHome)
   location.hash=toHome?'home':'chat'
   openMenu(undefined);show('');hover(false)
   if(innerWidth<=780)toggle(false)
 }
 useEffect(()=>{
   let narrow=innerWidth<=780
   function onResize(){
     if(narrow===(innerWidth<=780))return
     narrow=innerWidth<=780
     toggle(!narrow);openMenu(undefined)
   }
   function onHash(){
     setHome(location.hash!=='#chat');openMenu(undefined);show('');hover(false)
     if(narrow)toggle(false)
   }
   window.addEventListener('hashchange',onHash)
   window.addEventListener('resize',onResize)
   return ()=>{
     window.removeEventListener('hashchange',onHash)
     window.removeEventListener('resize',onResize)
   }
 },[])
 const [preview,inspect]=useState('')
 const [diagnostic,setDiagnostic]=useState<{stage:'idle'|'testing'|'ok'|'error',message:string}>({stage:'idle',message:''})
 async function checkDeepSeek(){
   setDiagnostic({stage:'testing',message:'正在连接 DeepSeek…'})
   try{
     const result=await (await request('deepseek/check',{})).json()
     setDiagnostic({stage:'ok',message:'认证通过 · '+result.model+' · 密钥来自'+result.source})
   }catch(e){setDiagnostic({stage:'error',message:(e as Error).message})}
 }
 const [s,set]=useState<Snapshot>(),[q,write]=useState('')
 const [drawer,show]=useState(''),[edit,openDoc]=useState<Row>(),[files,attach]=useState<File[]>([])
 const [filter,search]=useState(''),[error,fail]=useState(''),[busy,work]=useState(''),[progress,tick]=useState(''),[partial,delta]=useState(''),[draft,echo]=useState('')
 const [nav,toggle]=useState(innerWidth>780),[drag,hover]=useState(false)
 const area=useRef<HTMLTextAreaElement>(null),input=useRef<HTMLInputElement>(null),bottom=useRef<HTMLDivElement>(null)
 const [menu,openMenu]=useState<Row>(),[chat,editChat]=useState<Row>(),[managing,manage]=useState(false)
 const active=useRef(false)
 const [visionFiles,authorize]=useState<File[]>([])
 async function refreshHome(){
    const data=await (await request('home')).json()
    set(prev=>prev?.session_id?{...prev,history:data.history,workbench:data.workbench,preferences:data.preferences,account:data.account}:data)
 }
 function update(x:Snapshot){set(x);sessionStorage.setItem(sessionKey('session'),String(x.session_id));sessionStorage.setItem(sessionKey('task'),String(x.id))}
 async function action(fn:()=>Promise<void>){fail('');try{await fn()}catch(e){fail((e as Error).message)}}
 async function load(id?:number){
   const res=await (id===0?request('new',{}):request(id?'state?session_id='+id:'state'))
   update(await res.json())
 }
 function switchTo(id:number){
   if(active.current)return
   if(id&&id===s?.session_id){navigate(false);return}
   if(files.length){fail('请先发送或移除待上传附件，再切换对话。');return}
   void action(async()=>{await load(id);write('');navigate(false)})
 }
 useEffect(()=>{
   if(home)void action(refreshHome)
   else if(!s?.session_id)void action(()=>load(Number(sessionStorage.getItem(sessionKey('session')))||undefined).catch(()=>load()))
 },[home])
 useEffect(()=>{bottom.current?.scrollIntoView({block:'end'})},[home,s?.messages.length,s?.id,s?.confirmation?.id,partial,progress])
 useEffect(()=>{if(area.current){area.current.style.height='auto';area.current.style.height=Math.min(145,area.current.scrollHeight)+'px'}},[q,home])
 useEffect(()=>{function close(e:KeyboardEvent){if(e.key==='Escape'){show('');openMenu(undefined)}}window.addEventListener('keydown',close);return()=>window.removeEventListener('keydown',close)},[])
 function add(items:File[]){
   const all=[...files,...items]
   if(all.length>20||all.some(x=>x.size>8*1024**2||!x.size)||all.reduce((v,x)=>v+x.size,0)>40*1024**2)return fail('每份材料限 8 MB，单次最多 20 份、40 MB，请检查空文件。')
   fail('');attach(all)
 }
 async function send(message=q,ticket='',ids:string[]=[]){
   if(!s||active.current)return
   const text=message.trim()||(files.length?'核对凭证':'')
   if(!text)return
   const run=crypto.randomUUID(),form=new FormData()
   Object.entries({task:s.id,session_id:s.session_id,focus_version:s.focus_version,rev:s.rev,text,run,ticket}).forEach(([k,v])=>form.append(k,String(v)))
   files.forEach((f,i)=>{form.append('files',f);if(visionFiles.includes(f))form.append('vision_indexes',String(i))});ids.forEach(id=>form.append('ids',id))
   active.current=true;work(run);tick('正在处理');fail('');echo(text);delta('');write('')
   try{
     const r=await request('run',form),reader=r.body!.getReader(),decoder=new TextDecoder()
     let buf='',complete=false
     while(true){
       const {value,done}=await reader.read()
       if(done)break
       buf+=decoder.decode(value,{stream:true})
       const lines=buf.split('\n');buf=lines.pop()!
       for(const line of lines){
         if(!line.trim())continue
         const {kind,value:v}=JSON.parse(line)
         if(kind==='progress')tick(v)
         if(kind==='delta')delta(prev=>prev+v)
         if(kind==='error')throw Error(v)
         if(kind==='done'){
           const choices=v.messages.at(-1).cards.some(([k]:[string])=>k==='history'||k==='displays')
           update(v);if(!choices){attach([]);authorize([])}complete=true
           if(v.download_package)await action(()=>download(v))
         }
       }
     }
     if(!complete)throw Error('连接中断，请检查已保存的进度。')
   }catch(e){
     write(text);fail((e as Error).message)
     try{
       const refreshed=await (await request('state?session_id='+s.session_id)).json()
       if(refreshed.focus_version!==s.focus_version){attach([]);write('')}
       update(refreshed)
     }catch{/* Keep the original diagnostic when the server is unreachable. */}
   }
   finally{active.current=false;work('');echo('');tick('');delta('')}
 }
 if(!s)return <div className="loading">{error||'正在打开工作区…'}{error&&<button onClick={()=>location.reload()}>重新加载</button>}</div>
 const state=s
 const latestTrace=s.trace_id||s.trace.find(e=>e.trace_id)?.trace_id
 const title=s.history.find(x=>x.id===s.session_id)?.title
 const current=s.cases.find(c=>c.id===s.id)
 const scope='?session_id='+s.session_id+'&focus_version='+s.focus_version
 function changeChat(item:Row,fields?:Row){
   if(active.current)return
   if(!fields&&item.id===state.session_id&&files.length){fail('请先移除或发送待上传附件');return}
   active.current=true;manage(true);openMenu(undefined)
   void action(async()=>{
     const path='sessions/'+item.id
     const res=fields?await request(path,{...fields,revision:item.revision},'PATCH'):
       await request(path+'?revision='+item.revision,undefined,'DELETE')
     const history=await res.json()
     if(!fields&&item.id===state.session_id){write('');if(home||!history.length){set(await (await request('home')).json());navigate(true)}else await load(history[0].id)}
     else set(prev=>prev?{...prev,history}:prev)
     show('')
   }).finally(()=>{active.current=false;manage(false)})
 }
 function settings(){show('设置')}
 function change(key:number,op:string,fields:Row={}){void action(async()=>{
   update(await (await request('change/'+state.id+scope,{rev:state.rev,key,action:op,...fields})).json());show('')
 })}
 function savePurchase(form:HTMLFormElement){
   const f=new FormData(form), amount=f.get('amount'), quantity=f.get('quantity')
   void action(async()=>{
     const updated=await request('purchase/'+state.id+scope,{
       rev:state.rev,sku:state.purchase?.sku_id||f.get('sku'),
       quantity:quantity?Number(quantity):null, reported_paid_cents:amount?Math.round(Number(amount)*100):null,
       order_no:String(f.get('order_no')||'').trim()||null,purchase_date:f.get('purchase_date')||null})
     update(await updated.json());show('')
   })
 }
 function settle(received:boolean){void action(async()=>{
   update(await (await request('reimbursement/'+state.id+scope,{rev:state.rev,received})).json());show('')
 })}
 function decide(approve:boolean){void action(async()=>{
   const id=state.confirmation!.id
   update(await (await request('confirm',{session_id:state.session_id,task:state.id,id,approve,operation_id:id+(approve?'-yes':'-no')})).json())
 })}
 async function download(snapshot:Snapshot){
   const params=new URLSearchParams({session_id:String(snapshot.session_id),focus_version:String(snapshot.focus_version),rev:String(snapshot.rev)})
   const r=await request('export/'+snapshot.id+'?'+params,{}),a=document.createElement('a')
   a.href=URL.createObjectURL(await r.blob());a.download='LabPilot-'+snapshot.id+'.zip';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000)
   set(prev=>prev?.id===snapshot.id&&prev.rev===snapshot.rev?{...prev,package_ready:true}:prev)
 }
 function suggest(text:string){write(text);area.current?.focus()}
 function card(k:string,d:Row,last:boolean){
   if(k==='products'||k==='compare'||k==='selected'){
    const items=k==='selected'?[d]:d.items
    if(!items.length)return null
    return <div className="box"><strong>{k==='selected'?'意向商品 · 未登记':k==='compare'?'参数对比':'推荐商品'}</strong>
     {items.map((p:Row,i:number)=><div className="product" key={p.sku}><span>{k==='selected'?'✓':i+1}</span>
       <div>{p.title}<small>{p.spec} · {p.sku}</small></div><b>{money(p.reference_cents)}</b>
       {last&&k!=='selected'&&<button disabled={!!busy} onClick={()=>send((d.display?'列表'+d.display+' ':'')+'选第'+(i+1)+'款')}>选这款</button>}</div>)}
     <small>{d.display?'列表 '+d.display+' · ':''}模拟商品 · 价格仅供参考，开票信息待确认</small>
     {last&&items.length>1&&k==='products'&&<button className="link" onClick={()=>send('比较这几款')}>比较这些商品 <I n="arrow"/></button>}</div>
   }
   if(k==='policy')return <div className="box"><strong>{d.demo?'演示制度 · 虚构示例':'本地制度依据'}</strong><small>查询适用日 {d.as_of||'历史记录未标注'}</small>{!d.hits.length&&<p>该日期未找到匹配条款。</p>}{d.hits.map((h:Row,i:number)=><details key={i} open={!i}><summary>{h.source.replace(/\.txt$/, '')} · {h.medium==='网页'?'网页正文':('第 '+(h.pages?.join('、')||h.page)+' 页')}</summary>{typeof h.url==='string'&&h.url.startsWith('https://cwc.ecnu.edu.cn/')&&<p><a href={h.url+(h.medium==='PDF'?'#page='+h.page:'')} target="_blank" rel="noreferrer">华东师范大学财务处 · 查看原文</a></p>}<small className={h.valid_from?'':'warn'}>{h.valid_from?h.valid_from+' 至 '+(h.valid_to||'未注明截止日'):'时效待核实 · 仅供参考'}</small><p>{h.text}</p><small>版本 {h.version}</small></details>)}</div>
   if(k==='displays')return <div className="box">{d.items.map((x:Row)=><button key={x.display} disabled={!last} onClick={()=>send('列表'+x.display+' '+d.request)}>列表 {x.display} · {x.item.title} · {money(x.item.reference_cents)}</button>)}</div>
   if(k==='case_report')return <div className="box"><strong>核验快照 · {d.title}</strong>
     <small>{d.reimbursed_by_user?'本人已标记报销 · ':''}{d.valid===false?'需重新核验':d.kinds.join('、')||'尚无凭证'}{d.verified_at?' · '+new Date(d.verified_at).toLocaleString('zh-CN'):''}{d.paid_cents!=null?' · 实付 '+money(d.paid_cents):''}</small>
     <p>{d.issues.join('，')||'核验时未发现缺件'}</p>
     </div>
   if(k==='history'&&d.items.length)return <div className="box">
      <strong>{d.intent==='resume'||!d.intent?'你想继续办理哪一笔？':'你想查询哪一笔？'}</strong>
      {d.items.map((h:Row,i:number)=><button className="row" disabled={!!busy||!last} key={h.id} onClick={()=>send('第'+(i+1)+'笔')}>
        <span>{i+1}. {h.title}
          <small>{[h.dates?.join(' / '),h.paid_cents!=null?'凭证 '+money(h.paid_cents):h.reported_paid_cents!=null?'自述 '+money(h.reported_paid_cents):'',h.kinds?.includes('发票')?'已有发票':'未见发票'].filter(Boolean).join(' · ')}</small>
        </span><I n="arrow"/></button>)}</div>
   if(k==='mail'||k==='files'){
     if(d.setup)return k==="mail"?<button className="link" onClick={settings}>连接邮箱</button>:<small>请用输入框的回形针选择文件，或直接把凭证拖入对话。</small>
     if(last)return <Preview key={d.token} state={state} data={d} busy={!!busy||!!files.length} accept={(token,ids)=>send('核对所选凭证',token,ids)}/>
   }
   if((k==='verify'||k==='package')&&(!last||!state.docs.length))return <Report data={d}/>
   return null
 }
 const purchase=s.purchase, claim=s.reimbursement
 const empty=!s.messages.length&&!busy&&!s.docs.length&&!purchase&&current?.blank
 const purchaseOptions:Row[]=s.active_display?.items||[]
 const saved=s.selected
 const choices=saved&&!purchaseOptions.some(p=>p.sku===saved.sku)?[saved,...purchaseOptions]:purchaseOptions
 const resumeProducts=s.active_display&&s.messages[s.messages.length-1]?.case_id!==s.id
 const notice=error&&<div className="notice" role="alert">{error}<button onClick={()=>fail('')}><I n="x"/></button></div>
 return <div className={'app '+(nav?'expanded':'')}>
 {nav&&<><div className="shade" onClick={()=>toggle(false)}/><aside>
 <div className="brand"><Logo/>LabPilot<button aria-label="收起侧栏" onClick={()=>toggle(false)}><I n="menu"/></button></div>
 <button className="homeLink" aria-current={home?'page':undefined} onClick={()=>navigate(true)}><I n="home"/>主页</button>
 <button className="new" disabled={!!busy} onClick={()=>switchTo(0)}><I n="plus"/>新对话</button>
 <label className="search"><I n="search"/><input placeholder="搜索历史对话" value={filter} onChange={e=>search(e.target.value)}/></label>
 <small className="caption">历史对话</small><nav aria-label="历史对话" onScroll={()=>openMenu(undefined)}>
 {s.history.filter(h=>(h.title+h.category+(h.sku||'')+(h.order_no||'')).toLowerCase().includes(filter.toLowerCase())).map(h=>
 <div key={h.id} className={'chatRow'+(!home&&s.session_id===h.id?' current':'')}>
 <button className="chatOpen" title={h.title} disabled={!!busy||managing} onClick={()=>switchTo(h.id)}>
 {!!h.pinned&&<span className="pin" aria-label="已置顶"><I n="pin"/></span>}<span>{h.title}</span>
 {h.pending?<small>待继续</small>:h.case_count>1?<small>{h.case_count} 笔</small>:(h.progress||h.sku||h.docs>0)&&<small>{h.progress||(h.sku?'已购':h.docs+' 份')}</small>}</button>
 <button className="chatMore" aria-label={'管理对话 '+h.title} title="管理对话" aria-expanded={menu?.id===h.id} disabled={!!busy||managing} onClick={e=>{
   if(h.revision===undefined){fail('后台仍为旧版本，请重启 app.command 后管理对话。');return}
   const r=e.currentTarget.getBoundingClientRect()
   openMenu({...h,left:Math.max(8,Math.min(innerWidth-170,r.right-146)),top:Math.max(8,Math.min(innerHeight-158,r.bottom+3))})
 }}><I n="more"/></button></div>)}</nav>
 {menu&&<div className="menuLayer" onMouseDown={e=>{if(e.target===e.currentTarget)openMenu(undefined)}}>
 <div className="chatMenu" style={{top:menu.top,left:menu.left}}>
 <button autoFocus onClick={()=>changeChat(menu,{pinned:!menu.pinned})}><I n="pin"/>{menu.pinned?'取消置顶':'置顶对话'}</button>
 <button onClick={()=>{editChat(menu);openMenu(undefined);show('重命名对话')}}><I n="pen"/>重命名</button>
 <button className="danger" onClick={()=>{editChat(menu);openMenu(undefined);show('删除对话')}}><I n="trash"/>删除对话</button>
 </div></div>}
 <button className="settings" onClick={settings}><I n="tune"/>偏好与邮箱</button>
 {username&&<div className="accountRow"><span title={username}>{username}</span><button onClick={()=>void logout()}>退出登录</button></div>}</aside></>}
 <main onDragOver={e=>{e.preventDefault();if(!home)hover(true)}} onDragLeave={e=>{if(!e.currentTarget.contains(e.relatedTarget as Node))hover(false)}} onDrop={e=>{e.preventDefault();hover(false);if(!home&&!busy)add(Array.from(e.dataTransfer.files))}}>
 {drag&&<div className="drop">松开以添加凭证</div>}
 <header>{!nav&&<button aria-label="打开侧栏" onClick={()=>toggle(true)}><I n="menu"/></button>}{!nav&&!home&&<button aria-label="回到主页" onClick={()=>navigate(true)}><I n="home"/></button>}
 <strong>{home?(!nav?'LabPilot':''):empty?'新对话':title}</strong>
 <div className="spacer"/>{!home&&s.agent&&<button onClick={()=>show('运行记录')}>{s.agent}助手</button>}
 <button className="mode" onClick={()=>{inspect('');show('模型与隐私')}}><i data-state={diagnostic.stage}/>DeepSeek · 隐私</button></header>
 {home?<>{!drawer&&notice}<Home board={s.workbench}/></>:
 <div className="chatColumn"><section className="scroll"><div className={'thread '+(empty?'center':'')} key={s.session_id}>
 {empty&&<div className="welcome"><Illustration/><h1>今天想处理哪笔经费？</h1><p>从查规定、选商品，到整理报销材料，都可以直接说。</p>
 <div className="prompts">{prompts.map(([icon,label,text])=><button key={label} onClick={()=>suggest(text)}><I n={icon}/><span><b>{label}</b><small>{text}</small></span></button>)}</div></div>}
 {s.messages.map((m,i)=><article key={i}>
 <div className="user">{m.text}</div><div className="answer"><Logo/><div><Reply text={m.reply.replace(/Globex/gi,'本地商品库')}/>{m.cards.map(([k,d]:[string,Row],j:number)=><React.Fragment key={j}>{card(k,d,m.case_id===s.id&&i===s.messages.length-1&&!busy)}</React.Fragment>)}</div></div></article>)}
 {!busy&&resumeProducts&&s.active_display&&<div className="materials"><strong>继续选购 · {current?.title}</strong>{card('products',s.active_display,true)}</div>}
 {busy&&<><div className="user">{draft}</div><div className="answer"><Logo/><div><small className="pulse">{progress}…</small><Reply text={partial}/></div></div></>}
 {!busy&&!s.pending&&!s.confirmation&&!purchase&&choices.length>0&&<div className="materials">
 {saved&&<small>当前意向 · {saved.title} · {saved.spec} · {money(saved.reference_cents)}</small>}
 <button className="link" onClick={()=>show('登记已购')}><I n="bag"/>登记已购商品</button></div>}
 {!busy&&(purchase||claim)&&<div className="materials ledger">
 {purchase&&<div className="box">
    <div className="row"><strong>事项登记 · #{String(purchase.id).padStart(4,'0')}</strong><button className="link" disabled={!!s.pending} onClick={()=>show('编辑采购记录')}>编辑采购记录</button></div>
    <div>{purchase.product_name}{purchase.quantity?' × '+purchase.quantity:''}</div>
    <small>{[purchase.spec,purchase.sku_id,purchase.purchase_date,purchase.order_no?'订单 '+purchase.order_no:''].filter(Boolean).join(' · ')}</small>
    <div className="totals"><span>登记实付 {money(purchase.reported_paid_cents)}</span>{purchase.reference_cents!=null&&<span>参考单价 {money(purchase.reference_cents)}</span>}</div>
    {!claim&&<button className="link" disabled={!!s.pending} onClick={()=>send('帮我核对这笔采购的报销材料')}>整理报销材料 <I n="arrow"/></button>}
 </div>}
 {claim&&<div className="claimLine"><span>{claim.category} · {claim.status}{claim.verified_cents!=null?' · 核验金额 '+money(claim.verified_cents):''}</span>
 <button className="link" disabled={!!s.pending} onClick={()=>show(claim.reimbursed_at?'撤销到账标记':'确认报销到账')}>{claim.reimbursed_at?'撤销到账标记':'标记已报销'}</button></div>}
 </div>}
 {!busy&&s.report&&<div className="materials"><Report data={s.report}/>
 {s.docs.map(d=><div className="doc" key={d.id}><button onClick={()=>{openDoc(d);show('核对材料')}}><I n="receipt"/><span>{d.name}<small>{d.kind} · {d.source} · {d.method} · {money(d.cents)}</small>{d.vision_conflicts&&<small className="warn">识别冲突，点此核对。{Object.entries(d.vision_conflicts).map(([k,v])=>k+" "+d[k]+" / "+v).join("，")}（金额单位为分）</small>}</span>更正</button>
 {s.report?.missing_refs.includes(d.id)&&!s.confirmed.includes(d.id)&&<button className="link" onClick={()=>change(d.id,'confirm')}>我已核对，属于本单</button>}</div>)}
 {s.case_id&&!s.pending&&!s.report.issues.length&&<><small>{s.package_ready?'材料包已在工作区生成，未提交财务系统。':'如需材料包，直接说“帮我导出”。'}</small>
 <button className="primary" onClick={()=>action(()=>download(s))}><I n="down"/>{s.package_ready?'下载材料包':'生成并下载材料包'}</button></>}</div>}
 {!busy&&s.confirmation&&<div className="materials"><div className="box decision">
 <strong>{s.confirmation.action==='settlement'?(s.confirmation.received?'确认已到账':'撤销到账标记'):s.case_id?'更新登记':'确认建档'} · {s.confirmation.title}</strong>
 {s.confirmation.fields&&<p>{[s.confirmation.item.sku,s.confirmation.fields.order_no,s.confirmation.fields.purchase_date,s.confirmation.fields.quantity&&'数量 '+s.confirmation.fields.quantity,money(s.confirmation.fields.reported_paid_cents)].filter(Boolean).join(' · ')}</p>}
 <small>{s.confirmation.action==='settlement'?'仅记录你确认的到账状态，不会查询银行。':'确认后写入工作台，不下单、不扣款。'} 有效至 {new Date(s.confirmation.expires*1000).toLocaleTimeString()}</small>
 <div className="row"><button className="link" onClick={()=>decide(false)}>取消</button><button className="primary" onClick={()=>decide(true)}>确认写入</button></div></div></div>}
 {s.pending&&!busy&&<button className="link" onClick={()=>send(s.pending)}>继续上次未完成的请求 <I n="arrow"/></button>}
 <div ref={bottom}/></div></section>
 <footer>{!drawer&&notice}
 <div className="composer">
 {files.length>0&&<div className="chips">{files.map((f,i)=><button disabled={!!busy} key={i} onClick={()=>attach(files.filter((_,j)=>j!==i))}>{f.name}<I n="x"/></button>)}</div>}
 {s.vision&&files.map((f,i)=>/\.(png|jpe?g|pdf)$/i.test(f.name)&&<label className="visionChoice" key={i}><input type="checkbox" disabled={!!busy} checked={visionFiles.includes(f)} onChange={e=>authorize(e.target.checked?[...visionFiles,f]:visionFiles.filter(x=>x!==f))}/>本地识别缺项或金额与登记不符时，同意将 {f.name} 完整票面发送给外部视觉模型</label>)}
 <textarea aria-label="消息" ref={area} rows={2} maxLength={2000} disabled={!!busy} value={q} placeholder="说说你的需求，粘贴商品链接或拖入凭证…" onPaste={e=>{if(e.clipboardData.files.length){e.preventDefault();add(Array.from(e.clipboardData.files))}}} onChange={e=>write(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing&&e.keyCode!==229){e.preventDefault();void send()}}}/>
 <div className="bar"><input type="file" multiple hidden ref={input} accept={formats} onChange={e=>{add(Array.from(e.target.files||[]));e.target.value=''}}/>
 <button disabled={!!busy} aria-label="添加附件" title="添加附件" onClick={()=>input.current?.click()}><I n="clip"/></button>
 <div className="spacer"/>{busy?<button className="send" aria-label="停止" onClick={()=>action(async()=>{await request('stop/'+busy,{});tick('正在停止')})}><I n="stop"/></button>:<button className="send" aria-label="发送" disabled={(!files.length&&!q.trim())} onClick={()=>send()}><I n="send"/></button>}</div></div>
 <small className="hint"><I n="lock"/>对话与必要摘要发往 DeepSeek · {s.demo?'制度为虚构示例':'本地制度'} · 仅整理，不提交</small></footer></div>}
 </main>
 {drawer&&<div className="veil" onMouseDown={e=>{if(e.target===e.currentTarget)show('')}}><div className="panel" role="dialog" aria-modal="true" aria-label={drawer}>
 <div className="row"><h2>{drawer}</h2><button aria-label="关闭" onClick={()=>show('')}><I n="x"/></button></div>{notice}
 {drawer==='重命名对话'&&chat&&<form onSubmit={e=>{e.preventDefault();changeChat(chat,{title:String(new FormData(e.currentTarget).get('title')).trim()})}}>
 <input aria-label="对话标题" name="title" required maxLength={70} autoFocus onFocus={e=>e.currentTarget.select()} defaultValue={chat.title}/>
 <div className="row"><button type="button" onClick={()=>show('')}>取消</button><button className="primary" disabled={managing}>保存标题</button></div></form>}
 {drawer==='删除对话'&&chat&&<><p>确定删除「{chat.title}」吗？对话消息和摘要将永久删除。采购记录和报销凭证会保留，以后可以在对话中找回。</p>
 <div className="row"><button autoFocus onClick={()=>show('')}>取消</button><button className="primary removeChat" disabled={managing} onClick={()=>changeChat(chat)}>确认删除</button></div></>}
 {(drawer==='登记已购'||drawer==='编辑采购记录')&&<>
 {purchase&&<strong>{purchase.product_name}</strong>}<small>只登记你已经购买的商品，不会下单或扣款。</small>
 <form onSubmit={e=>{e.preventDefault();savePurchase(e.currentTarget)}}>
 {!purchase&&<label>已购商品<select name="sku" required defaultValue={saved?.sku||''}>
 <option value="" disabled>请选择实际购买的商品</option>
 {choices.map(p=><option key={p.sku} value={p.sku}>{saved?.sku===p.sku?'意向 · ':''}{p.title} · {p.spec} · {p.sku}</option>)}
 </select></label>}
 <label>实付总额（元）<input name="amount" type="number" min="0.01" max="999999999.99" step="0.01" defaultValue={purchase?.reported_paid_cents!=null?(purchase.reported_paid_cents/100).toFixed(2):''} placeholder="请按实际支付填写"/></label>
 <label>数量<input name="quantity" type="number" min="1" max="100000" defaultValue={purchase?.quantity??''}/></label>
 <label>购买日期<input name="purchase_date" type="date" defaultValue={purchase?.purchase_date||''}/></label>
 <label>平台订单号<input name="order_no" maxLength={100} defaultValue={purchase?.order_no||''}/></label>
 <button className="primary">{purchase?'保存采购记录':'确认已购并登记'}</button>
 </form></>}
 {(drawer==='撤销到账标记'||drawer==='确认报销到账')&&<><p>仅更新这笔报销的到账标记，不会查询银行账户或提交财务系统。</p>
 <button className="primary" onClick={()=>settle(!claim?.reimbursed_at)}>{claim?.reimbursed_at?'确认撤销':'我已收到报销款'}</button></>}
 {drawer==='模型与隐私'&&<>
 <div className="connection">
 <div className="row"><strong>DeepSeek API</strong><button className="link" disabled={diagnostic.stage==='testing'} onClick={checkDeepSeek}>检测连接</button></div>
 {diagnostic.message&&<p role="status" className={diagnostic.stage==='error'?'warn':''}>{diagnostic.message}</p>}
 <small>只检查密钥和模型列表，不发送对话或凭证。</small></div>
 <p>对话使用 DeepSeek，模型可自主选择工具并追问。</p><p>本次打开期间，输入的文字和链接、近期对话、偏好、相关采购及报销记录、商品和制度片段，以及凭证类型、金额与核对结果可能发往 DeepSeek。请勿在消息中粘贴密钥或个人敏感信息。</p><p>附件原件、邮箱授权码和邮件预览在{username?'实验室服务器':'本地'}处理。仅在逐份勾选同意且本地识别缺项或金额与登记不符时，才向外部视觉模型发送未脱敏票面。</p>
 {!home&&<button className="link" onClick={()=>action(async()=>inspect(JSON.stringify(await (await request('context/'+s.id+scope)).json(),null,2)))}>预览当前可用上下文</button>}
 {preview&&<details open><summary>下一轮会按角色、输入与工具结果调整</summary><pre>{preview}</pre></details>}
</>}
 {drawer==='设置'&&<><h3>个人偏好</h3><small>可直接说「记住：我喜欢静音鼠标」。只保存你明确添加的偏好。</small>
 {s.preferences.map(p=><div className="row" key={p.id}>{p.text}<button onClick={()=>action(async()=>{await request('preferences/'+p.id,undefined,'DELETE');await (home?refreshHome():load(s.session_id))})}>删除</button></div>)}
 <form onSubmit={e=>{e.preventDefault();const f=e.currentTarget;void action(async()=>{await request('preferences',new FormData(f));f.reset();await (home?refreshHome():load(s.session_id))})}}>
 <input name="text" placeholder="新增偏好" maxLength={150} required/><button className="primary">记住</button></form>
 <h3>发票邮箱</h3><p>请在邮箱里开启 IMAP，创建 LabPilot 文件夹，只放入希望处理的邮件。默认查最近 7 天，每页 10 封，只预览标题、发件域名和日期。先选邮件，再选附件，不取正文。应用只读此文件夹，授权码的实际权限由邮箱服务商决定。连接 30 分钟有效。</p>
 {s.account?<button onClick={()=>action(async()=>{await request('mail',undefined,'DELETE');await (home?refreshHome():load(s.session_id))})}>断开 {s.account}</button>:<form autoComplete="off" onSubmit={e=>{e.preventDefault();const f=e.currentTarget;const data=Object.fromEntries(new FormData(f));f.reset();void action(async()=>{await request('mail',data);await (home?refreshHome():load(s.session_id))})}}>
 <input type="email" name="address" placeholder="邮箱地址" required/><input type="password" name="secret" placeholder="IMAP 客户端授权码" autoComplete="new-password" required/><button className="primary">连接邮箱</button></form>}
 <small>支持 {s.domains.join('、')}。授权码仅保留在{username?'服务器':'本机'}进程内，30 分钟自动断开。</small>
 <button className="link" onClick={()=>{inspect('');show('模型与隐私')}}>模型与隐私 <I n="arrow"/></button></>}
 {drawer==='运行记录'&&<><small>最近 25 条事件 · 不含原始票据</small>{latestTrace&&<p>最近一次追踪 ID<br/><code className="traceId">{latestTrace}</code></p>}{s.trace.filter(e=>!e.trace_id).map((e,i)=><p key={i}>{e.parallel?'并行查询 · '+e.parallel.join(' + ')+' · '+e.ms+' ms':e.classifier?'首次意图识别 · '+(e.input??'—')+' 输入 token':e.route?e.route+' · '+e.reason:e.tool?e.tool+' · '+(e.ok?'完成':'未完成')+' · '+(e.ms??e.duration_ms??'—')+' ms':e.cleared_tools?'已清理 '+e.cleared_tools+' 条旧工具结果':e.summarized?'已摘要 '+e.summarized+' 条早期消息':e.summary_rejected?'摘要未通过，保留原记录':e.history_matches!=null?'历史候选 '+e.history_matches+' 笔':e.model||e.summary_call||e.binding?(e.summary_call?'摘要':e.binding?'附件归属':'DeepSeek')+' 输入 '+(e.input??'—')+' / 输出 '+(e.output??'—')+' tokens':JSON.stringify(e)}</p>)}</>}
 {drawer==='核对材料'&&edit&&<><p>{edit.name} · 仅修改工作区记录，保留原件。</p>
 <form onSubmit={e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.currentTarget));change(edit.id,'edit',{...data,cents:data.amount?Math.round(Number(data.amount)*100):null,dates:String(data.dates).split(/[，,\s]+/).filter(Boolean)})}}>
 <label>类型<select name="kind" defaultValue={edit.kind}>{s.kinds.map(k=><option key={k}>{k}</option>)}</select></label>
 <label>金额（人民币元）<input type="number" min=".01" step=".01" name="amount" defaultValue={edit.cents?edit.cents/100:''}/></label>
 {Object.entries({ref:'订单号',merchant:'商户',number:'发票号码',dates:'日期（YYYY-MM-DD，多日用空格隔开）'}).map(([k,v])=><label key={k}>{v}<input name={k} defaultValue={k==='dates'?edit.dates?.join(' '):edit[k]} maxLength={100}/></label>)}
 <button className="primary">保存并重新核对</button><button type="button" onClick={()=>change(edit.id,'detach')}>解除关联，保留工作区副本</button></form></>}
 </div></div>}
 </div>
}
createRoot(document.getElementById('root')!).render(<App/>)
