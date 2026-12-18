// Run against a disposable workspace only. The bridge rejects a non-empty history.
const {JSDOM}=require('jsdom'),assert=require('node:assert/strict'),fs=require('node:fs')
const base='http://127.0.0.1:'+Number(process.env.TEST_PORT||18212)
const sleep=ms=>new Promise(r=>setTimeout(r,ms))
async function run(){
 const server=process.env.LAB_UI_SERVER==='1'
 const headers={}
 if(server){
  const login=await fetch(base+'/login',{method:'POST',redirect:'manual',headers:{Origin:base},
    body:new URLSearchParams({username:'ui-test',password:'disposable-ui-password'})})
  assert.equal(login.status,303)
  headers.Cookie=login.headers.get('set-cookie').split(';')[0]
 }
 const get=url=>fetch(base+url,{headers})
 const html=await (await get('/')).text()
 const {window:w}=new JSDOM(html,{runScripts:'outside-only',url:base+'/'})
 const doc=w.document
 const stored=key=>w.sessionStorage.getItem(server?'labpilot:ui-test:'+key:key)
 w.TextDecoder=TextDecoder
 w.HTMLElement.prototype.scrollIntoView=()=>{}
 let zip,streamChecked=false
 w.URL.createObjectURL=b=>{zip=b;return 'blob:test'}
 w.URL.revokeObjectURL=()=>{}
 w.HTMLAnchorElement.prototype.click=()=>{}
 w.fetch=async (url,opt)=>{
   if(opt.body instanceof w.FormData){
    const form=new FormData()
    for(const [k,f] of opt.body){
      if(typeof f==='string')form.append(k,f)
      else form.append(k,new Blob([await new Promise(res=>{
        const r=new w.FileReader();r.onload=()=>res(r.result);r.readAsArrayBuffer(f)
      })]),f.name)
    }
    assert(!form.has("cloud"))
    opt.body=form
   }
   const r=await fetch(base+url,{...opt,headers:{...opt.headers,...headers}})
   if(url==='/api/run'&&!streamChecked){
    // A partial Markdown reply must render before the final server snapshot.
    const stream=new ReadableStream({async start(controller){
      const event=JSON.stringify({kind:'delta',value:'## 正在整理\n\n**凭证**'})+'\n'
      controller.enqueue(new TextEncoder().encode(event))
      await wait(()=>doc.querySelector('.answer .markdown strong')?.textContent==='凭证')
      streamChecked=true
      controller.enqueue(new Uint8Array(await r.arrayBuffer()))
      controller.close()
    }})
    return new Response(stream)
   }
   if(url==='/api/state'){
    const state=await r.clone().json()
    assert(state.history.length===1&&!state.history[0].docs&&!state.messages.length)
   }
   return r
 }
 const wait=async fn=>{for(let i=0;i<400;i++){if(fn())return;await sleep(30)}throw Error(doc.body.textContent.slice(-500))}
 const btn=t=>[...doc.querySelectorAll('button')].find(b=>b.textContent.includes(t)||b.getAttribute('aria-label')===t)
 const click=async t=>{await wait(()=>btn(t)&&!btn(t).disabled);btn(t).click();await sleep(35)}
 const say=async t=>{
   const node=doc.querySelector('textarea')
   Object.getOwnPropertyDescriptor(w.HTMLTextAreaElement.prototype,'value').set.call(node,t)
   node.dispatchEvent(new w.Event('input',{bubbles:true}))
   await click('发送')
   await wait(()=>btn('发送')&&doc.body.textContent.includes(t))
 }
 w.eval(await (await get(html.match(/src="([^"]+.js)"/)[1])).text())
 await wait(()=>doc.querySelector('.workbench'))
 assert(!doc.querySelector('textarea,article'))
 if(server)assert(btn('退出登录')&&doc.querySelector('.accountRow').textContent.includes('ui-test'))
 w.innerWidth=390;w.dispatchEvent(new w.Event('resize'))
 await wait(()=>!doc.querySelector('aside'))
 w.innerWidth=1280;w.dispatchEvent(new w.Event('resize'))
 await wait(()=>doc.querySelector('aside'))
 assert.equal(doc.querySelectorAll('.chatRow').length,0)
 assert(!doc.querySelector('.homePage :is(button,a,input,[tabindex])'))
 const resume=async()=>{doc.querySelector('.chatRow button').click();await wait(()=>doc.querySelector('textarea'))}
 await click('新对话');await wait(()=>doc.querySelector('textarea'))
 assert(!doc.querySelector('.workbench'))
 assert.equal(doc.querySelectorAll('input[type=file]').length,1)
 assert(btn('添加附件')&&!btn('切换事项')&&!doc.querySelector('[webkitdirectory]'))
 assert(!doc.body.textContent.includes('自动识别'))
 await click('DeepSeek');assert(!btn('切回本地模式'));await click('检测连接')
 await wait(()=>doc.body.textContent.includes('认证通过 · deepseek-flash'))
 await click('关闭');await click('查制度');await click('发送');await wait(()=>doc.querySelector('details'))
 await wait(()=>doc.body.textContent.includes('查询适用日')&&doc.body.textContent.includes('2025-01-01'))
 assert(streamChecked)
 const checkMarkdown=()=>{
   const md=doc.querySelector('.answer .markdown')
   assert.equal(md.querySelector('h2').textContent,'采购凭证')
   assert.equal(md.querySelector('strong').textContent,'发票')
   assert.equal(md.querySelectorAll('.tableScroll table tbody tr').length,2)
   assert(md.querySelector('pre code')&&md.querySelector('ul li')&&md.querySelector('blockquote'))
   assert.equal(md.querySelectorAll('a').length,1)
   assert.equal(md.querySelector('a').rel,'noopener noreferrer')
   assert(!md.querySelector('img,script'))
 }
 checkMarkdown()
 await click('主页')
 assert(!doc.querySelector('textarea,article'))
 if(server)assert(btn('退出登录')&&doc.querySelector('.accountRow').textContent.includes('ui-test'))
 await resume()
 checkMarkdown()
 await say('按规定找几款无线鼠标')
 await wait(()=>doc.querySelectorAll('.product').length>=2)
 assert(!doc.querySelector('.product img,.product a.originalLink'))
 const feedback=doc.querySelector('.recommendationFeedback')
 assert(feedback&&feedback.textContent.includes('此次商品推荐是否准确？'))
 const [yes,no]=feedback.querySelectorAll('button')
 assert(yes.getAttribute('aria-label')==='准确'&&no.getAttribute('aria-label')==='不准确')
 for(const target of [no,yes,yes]){
   const was=target.getAttribute('aria-pressed')
   target.click()
   await wait(()=>target.getAttribute('aria-pressed')!==was&&!target.disabled)
 }
 assert(!feedback.querySelector('[aria-pressed=true]'))
 await click('登记已购商品')
 const picker=doc.querySelector('select[name=sku]')
 assert(picker&&picker.options.length>=3&&!picker.value)
 picker.value=picker.options[1].value
 await click('确认已购并登记')
 await wait(()=>doc.querySelector('.decision')?.textContent.includes(picker.value))
 await click('取消')
 await wait(()=>!doc.querySelector('.decision'))
 await say('我买了第二款，帮我报销')
 await click('确认写入')
 await wait(()=>doc.body.textContent.includes('事项登记 · #0001'))
 await click('编辑采购记录')
 doc.querySelector('input[name=amount]').value='159.00'
 doc.querySelector('input[name=order_no]').value='SYNTH-LP-003'
 await click('保存采购记录');await click('确认写入')
 await wait(()=>doc.body.textContent.includes('登记实付 ¥159.00'))
 await click('主页')
 await wait(()=>doc.querySelector('.expense[data-step="0"]'))
 assert(doc.querySelector('.stageNote').textContent==='已买未报销')
 assert.equal(doc.querySelectorAll('.route .stop').length,4)
 await resume()
 const input=doc.querySelector('input[type=file]')
 Object.defineProperty(input,'files',{value:['发票','订单','支付'].map(t=>new w.File([fs.readFileSync('../examples/local/'+t+'.txt')],t+'.txt'))})
 input.dispatchEvent(new w.Event('change',{bubbles:true}))
 await wait(()=>doc.querySelectorAll('.chips button').length===3)
 await click('主页');await resume()
 assert.equal(doc.querySelectorAll('.chips button').length,3)
 await click('发送');await wait(()=>btn('生成并下载'))
 assert(!zip)
 await say('帮我导出')
 await wait(()=>zip?.size>1000)
 assert(btn('下载材料包')&&!btn('生成并下载'))
 await wait(()=>doc.body.textContent.includes('核验金额 ¥159.00'))
 await click('标记已报销');await click('我已收到报销款');await click('确认写入')
 await click('主页');await wait(()=>doc.querySelector('.workbench .finished li'))
 assert.equal(doc.querySelectorAll('.finished .stop.done').length,4)
 assert.equal(doc.querySelector('.finished [aria-current=step]').textContent,'✓到账')
 assert(!doc.querySelector('.workbench :is(button,a,input,select,[tabindex])'))
 await resume();await click('撤销到账标记');await click('确认撤销');await click('确认写入')
 await wait(()=>doc.body.textContent.includes('材料齐全'))
 await click('主页');assert(!doc.querySelector('.workbench .finished li'))
 await wait(()=>doc.querySelector('.expense[data-step="2"]'))
 assert.equal(doc.querySelector('.route .later').textContent,'到账')
 await resume()
 await click('更正');await click('保存并重新核对')
 await click('新对话');await wait(()=>doc.querySelector('.welcome'))
 await say('之前买的鼠标发票开出来了')
 await click('已有发票');await wait(()=>doc.querySelectorAll('.doc').length===3)
 await click('新对话');await wait(()=>doc.querySelector('.welcome'))
 const current=stored('task')
 await say('帮我找500元以内的耳机，顺便查上次买的鼠标还缺什么材料');await wait(()=>doc.body.textContent.includes('核验快照'))
 assert(!btn('打开这笔事项')&&!/globex/i.test(doc.body.textContent))
 assert.equal(stored('task'),current)
 assert(doc.querySelector('.product')&&!doc.querySelector('.doc'))
 assert(!doc.querySelector('.workbench'));await click('主页')
 const board=()=>doc.querySelector('.workbench').textContent
 assert(!board().includes('耳机')&&board().includes('材料齐全'))
 await resume()
 const sid=stored('session')
 await say('继续核对鼠标的报销材料')
 await click('已有发票')
 await wait(()=>doc.querySelectorAll('.doc').length===3)
 assert.equal(stored('session'),sid)
 assert.equal(stored('task'),'1')
 await say('继续刚才的耳机')
 await wait(()=>!doc.querySelector('.doc')&&stored('task')===current)
 await say('另外帮我选一个键盘')
 await wait(()=>stored('task')!==current)
 await click('主页');assert(!board().includes('键盘'))
 assert.equal(stored('session'),sid)
 assert(!board().includes('耳机')&&!doc.querySelector('.doc'))
 await resume()
 const menus=()=>[...doc.querySelectorAll('.chatMore')]
 const total=menus().length
 menus()[1].click();await click('置顶对话');await wait(()=>doc.querySelector('nav .chatRow:first-child .pin'))
 menus()[0].click();await click('取消置顶');await wait(()=>!doc.querySelector('nav .pin'))
 doc.querySelector('.chatRow.current .chatMore').click();await click('重命名')
 doc.querySelector('input[name=title]').value='耳机和鼠标'
 await click('保存标题');await wait(()=>btn('管理对话 耳机和鼠标'))
 await click('管理对话 耳机和鼠标');await click('删除对话');await click('取消')
 assert.equal(menus().length,total)
 await click('管理对话 耳机和鼠标');await click('删除对话');await click('确认删除')
 await wait(()=>menus().length===total-1&&stored('session')!==sid)
 await click('新对话');await wait(()=>doc.querySelector('.welcome'))
 await click('偏好与邮箱');await wait(()=>doc.querySelector('input[type=password]'))
 console.log('PASS 对话查制度、采购、报销、上传、导出、更正、跨会话找回、复合请求与核验快照、对话内自动恢复和分单、独立只读主页、Markdown 安全渲染、附件保留、邮箱设置')
 w.close()
}
run().then(()=>process.exit(0)).catch(e=>{console.error(e);process.exit(1)})
