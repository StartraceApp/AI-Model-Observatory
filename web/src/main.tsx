import React, {useEffect, useState} from 'react'
import {createRoot} from 'react-dom/client'
import {Chart, Trends, Capability} from './plots'
import './style.css'

type Dict = Record<string, any>
export type Row = Dict & {id:string,client:string,source:string,observed_at:string,metadata:Dict,timing:Dict,features:Dict,inference:Dict}
type State = {records:Row[],changes:Dict[],diagnostics:Dict[],settings:Dict,total:number,version:string,baselines:Dict[]}
const names:Dict={chatgpt:'ChatGPT',codex:'Codex',local:'本地模型',live:'实时采集',import:'历史导入',replay:'受控回放',controlled:'受控实验',known:'符合画像',unknown:'未知来源',insufficient:'证据不足',anomaly:'待核查',partial:'生成中',final:'已完成',cancelled:'已取消',error:'出错',reported_switch:'报告标识切换',report_revision:'同条回复标识更新',new_identifier:'首次观测标识',dom_report_difference:'页面与报告不同',report_fields_differ:'报告字段不同',different_identifiers:'选择与报告标识不同',same_identifier:'标识一致',unavailable:'无法比较',drift:'统计变化',approved:'已审核',pending:'待审核',quarantined:'已隔离'}
const label=(x:string)=>names[x]??x??'—'
const date=(x:string)=>new Date(x).toLocaleString('zh-CN',{hour12:false})
const duration=(v:number)=>v==null?'—':(v/1000).toFixed(2)+' s'
const pages=['实时观测','会话时间线','指纹分析','能力诊断','性能与漂移','事件中心','数据与设置']
const icons=['M3 12h4l3-7 4 14 3-7h4','M4 5h16M4 12h16M4 19h16','M4 18V9m5 12V4m6 16V7m5 10v-6','M12 3l9 6-9 6-9-6zM5 13v5l7 3 7-3v-5','M3 19h18M4 15l5-6 4 3 7-8','M12 3l10 17H2zM12 9v4m0 3v.3','M4 6h7m4 0h5M4 12h3m4 0h9M4 18h10m4 0h2M11 4v4M7 10v4m7 2v4']
function Icon({index}:{index:number}){return <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={icons[index]}/></svg>}
function Brand(){return <div className="brand"><span className="logo"><Icon index={0}/></span><div>Observatory<small>AI MODEL OBSERVATORY</small></div></div>}
let token=localStorage.getItem('amo')||''
async function request(path:string,method='GET',body?:unknown){
 const response=await fetch('/api/'+path,{method,headers:{Authorization:'Bearer '+token,...(body?{'Content-Type':'application/json'}:{})},body:body?JSON.stringify(body):undefined})
 if(!response.ok){if(response.status===401 && path!=='pair'){localStorage.removeItem('amo');location.reload()}
 throw new Error((await response.json().catch(()=>({}))).detail||'操作失败 · '+response.status)}
 return response
}
async function api(path:string,method='GET',body?:unknown){return (await request(path,method,body)).json()}
function Login(){
 const [error,setError]=useState('')
 return <main className="login"><section><Brand/><h1>连接本地观测台</h1><p>在项目终端运行 <code>amo pair</code> 获取五分钟内有效的一次性配对码。</p><form onSubmit={async e=>{e.preventDefault();try{const code=new FormData(e.currentTarget).get('code');token=(await api('pair','POST',{code})).token;localStorage.setItem('amo',token);location.reload()}catch(err){setError(String(err))}}}><label>配对码<input name="code" autoFocus required autoComplete="off" type="password"/></label><button className="primary">连接观测台</button></form><p role="alert">{error}</p></section></main>
}
function Badge({value}:{value:string}){return <span className={'badge '+value}>{label(value)}</span>}
function Empty({children}:{children:React.ReactNode}){return <div className="empty">{children}</div>}
function Stats({items}:{items:[string,React.ReactNode][]}){return <div className="stats">{items.map(([k,v])=><div key={k}><small>{k}</small><strong title={typeof v==='string'?v:undefined}>{v}</strong></div>)}</div>}
function Probabilities({r}:{r:Row}){
 const pairs=Object.entries(r.inference.probabilities||{}) as [string,number][]
 return <><h3>独立行为归因 <Badge value={r.inference.status}/></h3>{pairs.length?<><p>已登记类别内的条件概率</p>{pairs.map(([k,v])=><div key={k} className="prob"><span>{k}</span><progress max={1} value={v}/><b>{(100*v).toFixed(1)}%</b></div>)}</>:<p>当前没有适用的已校准结果。{r.inference.reason||''}</p>}</>
}
function Table({rows,open}:{rows:Row[],open:(id:string)=>void}){
 return rows.length?<div className="scroll"><table><thead><tr>{['观测时间','客户端 / 来源','报告标识','行为归因','首内容','总耗时','状态'].map(x=><th key={x}>{x}</th>)}</tr></thead><tbody>{rows.map(r=><tr key={r.id} onClick={()=>open(r.id)}><td><button className="link">{date(r.observed_at)}</button></td><td>{label(r.client)} · {label(r.source)}</td><td>{r.reported_model||'—'}</td><td>{r.inference.label||label(r.inference.status)}</td><td>{duration(r.timing.ttft_ms)}</td><td>{duration(r.timing.total_ms)}</td><td><Badge value={r.phase}/></td></tr>)}</tbody></table></div>:<Empty>当前筛选范围内没有回复。可从终端导入会话，或在获得授权后连接采集器。</Empty>
}
function Details({r,close,action}:{r:Row,close:()=>void,action:(path:string,method:string,body?:unknown)=>Promise<void>}){
 return <div className="shade" onClick={close}><aside className="drawer" role="dialog" aria-label="回复证据" onClick={e=>e.stopPropagation()}><button className="close" onClick={close}>关闭 ×</button><h2>回复证据</h2><p>{date(r.observed_at)} · {label(r.client)} · {label(r.source)}</p><Stats items={[[ '用户选择',r.metadata.selected_model||'—'],['服务端报告',r.reported_model||'—'],['客户端配置',r.metadata.configured_model||'—'],['标识比较',label(r.comparison)]]}/><Probabilities r={r}/><h3>样本与审核 <Badge value={r.review}/></h3><p>{r.features.length_chars??'—'} 字符 · 约 {r.features.estimated_tokens??'—'} token · {r.tools.length} 次工具调用</p>{r.phase==='final'&&<div className="actions"><button onClick={()=>action('records/'+r.id+'/review?decision=approved','POST')}>审核纳入候选</button><button onClick={()=>action('records/'+r.id+'/review?decision=quarantined','POST')}>隔离</button><button onClick={()=>action('baselines/'+r.profile,'POST')}>冻结同层基线</button></div>}
 {['metadata','timing','tools','drift','inference','features'].map((k,i)=><details key={k} open={i===0}><summary>{['可见元数据','时间观测','工具顺序','漂移证据','分类依据','行为特征'][i]}</summary><pre>{JSON.stringify(r[k],null,2)}</pre></details>)}<p>画像编号 {r.profile}</p><button className="danger" onClick={()=>{if(confirm('删除这条回复并移除相关画像基线？'))void action('records/'+r.id,'DELETE').then(close)}}>删除记录</button></aside></div>
}
export const dimensions:Dict={math:'数学',logic:'逻辑',coding:'编程',instruction:'指令遵循',context:'长上下文',planning:'规划',robustness:'鲁棒性',tools:'工具'}
function Diagnostics({data,reload}:{data:State,reload:()=>void}){
 const [q,setQ]=useState({dimension:'math',difficulty:2,seed:1,variant:0,split:'train'})
 const [preview,setPreview]=useState<Dict>(),[answer,setAnswer]=useState(''),[target,setTarget]=useState(''),[client,setClient]=useState('chatgpt'),[result,setResult]=useState('')
 function edit(p:Dict){setQ({...q,...p});setPreview(undefined);setResult('');setAnswer('')}
 return <><section><h2>手动能力诊断</h2><p>每题由你在目标客户端提交一次，可能消耗该客户端额度。成绩对应本次测试。编程题需要命令行隔离评分。</p>
 <div className="actions"><select aria-label="能力维度" value={q.dimension} onChange={e=>edit({dimension:e.target.value})}>{Object.entries(dimensions).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>
 <select aria-label="数据分区" value={q.split} onChange={e=>edit({split:e.target.value})}><option value="train">训练</option><option value="validation">验证</option><option value="acceptance">验收</option></select>
 {(['difficulty','seed','variant'] as const).map((k,i)=><label key={k}>{['难度','种子','变体'][i]} <input type="number" min={i===0?1:0} max={i===0?5:undefined} value={q[k]} onChange={e=>edit({[k]:Number(e.target.value)})}/></label>)}
 <button disabled={!data.settings.active_enabled} className="primary" onClick={async()=>{try{setPreview(await api('diagnostics/preview','POST',q))}catch(e){setResult(String(e))}}}>生成题目</button></div>
 {!data.settings.active_enabled&&<p>主动诊断已关闭，可在「数据与设置」启用。</p>}
 {preview&&<><pre>{preview.item.prompt}</pre><details><summary>请求预算</summary><pre>{JSON.stringify(preview.budget,null,2)}</pre></details><div className="actions"><select value={client} onChange={e=>setClient(e.target.value)}>{['chatgpt','codex','local'].map(k=><option key={k} value={k}>{label(k)}</option>)}</select><input placeholder="本次模型及设置标识" value={target} onChange={e=>setTarget(e.target.value)}/></div><textarea placeholder="粘贴本次回答" value={answer} onChange={e=>setAnswer(e.target.value)}/><button disabled={!answer||!target} onClick={async()=>{try{const res=await api('diagnostics/score','POST',{item:q,answer,target,client});setResult('评分 '+(res.result.score??res.result.status)+(q.split==='train'?' · 建议下一题难度 '+res.next_difficulty:''));setAnswer('');reload()}catch(e){setResult(String(e))}}}>本地评分</button></>}<p role="status">{result}</p></section><Capability rows={data.diagnostics}/></>
}
const settingsNames:Dict={capture_enabled:'接收观测事件',codex_enabled:'允许 Codex 只读采集',features_enabled:'提取行为特征',inference_enabled:'运行本地分类器',drift_enabled:'检测分布漂移',active_enabled:'启用主动诊断',store_vectors:'保存语义向量',save_raw:'保存过滤后的问答原文'}
function App(){
 const [page,setPage]=useState(0),[data,setData]=useState<State>(),[connected,setConnected]=useState(false),[notice,setNotice]=useState(''),[detail,setDetail]=useState<Row>(),[offset,setOffset]=useState(0)
 const [client,setClient]=useState(''),[source,setSource]=useState(''),[model,setModel]=useState('')
 const [dark,setDark]=useState(localStorage.getItem('theme')==='dark')
 const reload=()=>api('state?offset='+offset).then(setData).catch(e=>setNotice(String(e)))
 useEffect(()=>{let done=false,ws:WebSocket,timer:number
 function connect(){ws=new WebSocket('ws://'+location.host+'/api/live');ws.onopen=()=>ws.send(token);ws.onmessage=e=>{setConnected(true);if(JSON.parse(e.data).changed)void reload()};ws.onclose=()=>{setConnected(false);if(!done)timer=window.setTimeout(connect,2500)}}
 void reload();connect();return()=>{done=true;clearTimeout(timer);ws.close()}},[offset])
 useEffect(()=>{document.documentElement.dataset.theme=dark?'dark':'light';localStorage.setItem('theme',dark?'dark':'light')},[dark])
 useEffect(()=>{const key=(e:KeyboardEvent)=>{if(e.key==='Escape')setDetail(undefined)};window.addEventListener('keydown',key);return()=>window.removeEventListener('keydown',key)},[])
 const open=(id:string)=>api('records/'+id).then(setDetail).catch(e=>setNotice(String(e)))
 async function action(path:string,method:string,body?:unknown){try{const result=await api(path,method,body);setNotice(result.calibrated===false?'基线已冻结，校准证据不足。':'已保存');if(detail&&method!=='DELETE')await open(detail.id);await reload()}catch(e){setNotice(String(e))}}
 if(!data)return <main className="login">{notice||'正在连接本地服务…'}</main>
 const rows=data.records.filter(r=>(!client||r.client===client)&&(!source||r.source===source)&&(!model||(r.reported_model||r.metadata.configured_model||'').toLowerCase().includes(model.toLowerCase())))
 const latest=rows[0],ids=new Set(rows.map(r=>r.id)),events=data.changes.filter(c=>ids.has(c.reply_id))
 async function download(kind:string){try{const res=await request('export/'+kind+'?'+new URLSearchParams({client,source,model}));const url=URL.createObjectURL(await res.blob());const a=document.createElement('a');a.href=url;a.download='amo.'+kind;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}catch(e){setNotice(String(e))}}
 const modelNames=[...new Set(rows.map(r=>r.reported_model).filter(Boolean))]
 return <div className="shell"><aside className="nav"><Brand/><nav>{pages.map((p,i)=><button key={p} className={page===i?'active':''} onClick={()=>{setPage(i);setNotice('')}}><Icon index={i}/>{p}</button>)}</nav><footer><small>本地实例 · v{data.version}</small><span className={connected?'online':''}>● {connected?'实时连接':'等待重连'}</span></footer></aside>
 <main className="content"><header><div><small>模型观测台 / {pages[page]}</small><h1>{pages[page]}</h1></div><button onClick={()=>setDark(!dark)}>{dark?'浅色':'深色'}模式</button></header>
 {notice&&<div role="status" className="notice">{notice}<button onClick={()=>setNotice('')}>关闭</button></div>}
 {page!==3&&page!==6&&<div className="filters"><select aria-label="客户端" value={client} onChange={e=>setClient(e.target.value)}><option value="">全部客户端</option>{['chatgpt','codex','local'].map(k=><option key={k} value={k}>{label(k)}</option>)}</select><select aria-label="来源" value={source} onChange={e=>setSource(e.target.value)}><option value="">全部来源</option>{['live','import','controlled','replay'].map(k=><option key={k} value={k}>{label(k)}</option>)}</select><input placeholder="筛选报告或配置标识" value={model} onChange={e=>setModel(e.target.value)}/><small>本页 {rows.length} 条 · 库内 {data.total} 条</small></div>}
 {page===0&&<><Stats items={[[ '观测回复',rows.length],['报告标识',modelNames.length],['正在生成',rows.filter(r=>r.phase==='partial').length],['待核查',rows.filter(r=>r.review==='quarantined').length]]}/>
 <div className="grid"><section><h2>最近回复</h2>{latest?<><p>{label(latest.client)} · {label(latest.source)} · {date(latest.observed_at)}</p><dl>{[['用户选择',latest.metadata.selected_model],['服务端报告',latest.reported_model],['客户端配置',latest.metadata.configured_model],['推理强度',latest.metadata.reasoning_effort],['首内容延迟',duration(latest.timing.ttft_ms)],['可见推理耗时',duration(latest.timing.reasoning_ms)],['工具调用',latest.tools.length],['行为偏移',latest.drift?.score?.toFixed(3)]].map(([k,v])=><React.Fragment key={k}><dt>{k}</dt><dd>{v??'—'}</dd></React.Fragment>)}</dl><button onClick={()=>open(latest.id)}>查看完整证据 →</button></>:<Empty>等待第一条观测</Empty>}</section>
 <section>{latest?<Probabilities r={latest}/>:<h2>独立行为归因</h2>}<hr/><h3>近期能力测试</h3>{data.diagnostics.length?<p>{data.diagnostics[0].target} · {dimensions[data.diagnostics[0].dimension]} · {data.diagnostics[0].score??'未评分'}</p>:<p>尚无可用成绩</p>}<button onClick={()=>setPage(3)}>查看能力诊断 →</button></section></div><Trends rows={rows} compact/></>}
 {(page===0||page===1)&&<section><h2>{page===0?'近期回复':'回复记录'}</h2><Table rows={page===0?rows.slice(0,10):rows} open={open}/></section>}
 {page===2&&<><Trends rows={rows} fingerprint/><section><h2>冻结基线</h2>{data.baselines.length?data.baselines.map(b=><p key={b.profile+b.version}>{b.profile.slice(0,12)} · v{b.version} · {date(b.created)} <button onClick={()=>action('baselines/'+b.profile+'?restore='+b.version,'POST')}>恢复为新版本</button></p>):<Empty>可在完整回复的证据页审核样本并冻结基线。</Empty>}</section></>}
 {page===3&&<Diagnostics data={data} reload={reload}/>}
 {page===4&&<Trends rows={rows}/>}
 {(page===5||page===1)&&<section><h2>观测事件</h2><p>当前页关联的最近 500 条事件范围</p>{events.length?events.map(c=><button className="event" key={c.id} onClick={()=>open(c.reply_id)}><small>{date(c.observed_at)}</small><b>{label(c.kind)}</b><code>{JSON.stringify(c.evidence)}</code></button>):<Empty>没有匹配的事件</Empty>}</section>}
 {page===6&&<><section><h2>本地采集与隐私</h2>{Object.entries(settingsNames).map(([k,v])=><label className="setting" key={k}>{v}<input type="checkbox" checked={data.settings[k]} onChange={e=>{if(k==='save_raw'&&e.target.checked&&!confirm('后续问答将以过滤后的原文保存在本机。确认启用？'))return;void action('settings','POST',{[k]:e.target.checked})}}/></label>)}<label className="setting">详细记录保留天数，0 为长期保留<input type="number" min="0" max="36500" defaultValue={data.settings.retention_days} onBlur={e=>{const days=Number(e.target.value);if(days!==data.settings.retention_days&&confirm('立即按新的保留期清理过期记录？'))void action('settings','POST',{retention_days:days})}}/></label><p>原文开关只影响后续写入。删除独立备份及训练产物需在本机另行处理。</p></section>
 <section><h2>导出观测记录</h2><p>使用观测页筛选条件，覆盖全部分页。包含特征和证据，省略问答原文。</p><div className="actions">{['json','csv','parquet'].map(k=><button key={k} onClick={()=>download(k)}>{k.toUpperCase()}</button>)}</div></section><section><h2>实例管理</h2><p>运行 amo doctor 查看安装状态，运行 amo pair 配对扩展。</p><div className="actions"><button onClick={()=>{localStorage.removeItem('amo');location.reload()}}>退出本机面板</button><button className="danger" onClick={()=>{if(prompt('清空所有观测、诊断、基线和采集进度。输入 CLEAR 确认')==='CLEAR')void action('data?confirm=CLEAR','DELETE')}}>清空观测数据库</button></div></section></>}
 {data.total>300&&page!==3&&page!==6&&<div className="actions"><button disabled={!offset} onClick={()=>setOffset(offset-300)}>上一页</button><span>第 {offset/300+1} 页</span><button disabled={offset+300>=data.total} onClick={()=>setOffset(offset+300)}>下一页</button></div>}
 </main>{detail&&<Details r={detail} close={()=>setDetail(undefined)} action={action}/>}</div>
}
createRoot(document.getElementById('root')!).render(token?<App/>:<Login/>)

