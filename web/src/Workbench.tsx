import {Flight} from './Flight'
import './Workbench.css'

type TaskNote = {
  id:number, title:string, category:string, purchased:boolean, amount:number|null,
  counts:Record<string, number>, status:string, detail:string, missing:string[],
  stale:boolean, verified:boolean
}
export type Board = {active:TaskNote[], completed:TaskNote[]}

function progress(task:TaskNote, settled:boolean) {
  if(settled) return {step:3, label:'已到账'}
  if(task.stale) return {step:2, label:'需重新核验'}
  if(task.status==='材料齐全') return {step:2, label:'材料齐全 · 待到账'}
  if(task.purchased && !Object.values(task.counts).some(Boolean)) return {step:0, label:'已买未报销'}
  if(task.status==='待补充') return {step:1, label:task.missing.length?'缺'+task.missing.join('、'):'待补充材料'}
  return {step:2, label:'待核验'}
}

function Timeline({task,settled}:{task:TaskNote,settled:boolean}) {
  const {step,label}=progress(task,settled)
  const stages=[task.purchased?'已购':'建档','材料','核验','到账']
  const offline=settled&&!task.verified
  const title=!task.purchased && task.title.length>16
    ? task.category+'报销 #'+String(task.id).padStart(4,'0') : task.title
  return <li className="expense" data-step={step}>
    <div className="expenseHead">
      <strong title={task.title}>{title}</strong>
      <span className="stageNote" title={task.detail}>{label}</span>
      <b>{task.amount==null?'金额待核对':'¥'+(task.amount/100).toFixed(2)}</b>
    </div>
    <div className="route" role="group" aria-label={'报销进度，'+label}>
      {stages.map((name,index)=>{
        const skipped=offline && (index===1||index===2)
        const reached=index<step || (index===step && (settled || task.verified))
        const state=skipped?'skipped':reached?'done':index===step?'current':'later'
        return <span key={name} className={'stop '+state} aria-current={index===step?'step':undefined}>
          <i aria-hidden="true">{skipped?'–':reached?'✓':''}</i>
          {name}{skipped&&<small>未核验</small>}
        </span>
      })}
    </div>
  </li>
}

export function Home({board}:{board?:Board}){
  const date=new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'})
  const groups=[['进行中',board?.active],['已完成',board?.completed]] as const
  return <div className="scroll homePage"><div className="homeInner">
    <div className="homeIntro">
      <div><h1>工作台</h1><small>{date}</small></div>
      <Flight/>
    </div>
    <section className="workbench" aria-label="任务工作台">
      {board&&!board.active.length&&!board.completed.length&&
        <div className="noExpenses"><strong>还没有报销事项</strong><p>新建对话，登记已购商品或上传凭证，确认后就能在这里查看进度。</p></div>}
      {groups.map(([label,tasks],index)=>tasks?.length?
        <section key={label} className={'taskGroup '+(index?'finished':'ongoing')}>
          <h2>{label}<span>{tasks.length}</span></h2>
          <ul>{tasks.map(task=><Timeline key={task.id} task={task} settled={index===1}/>)}</ul>
        </section>:null)}
    </section>
  </div></div>
}
