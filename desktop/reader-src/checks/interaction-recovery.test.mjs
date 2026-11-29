import {test} from 'node:test'
import assert from 'node:assert/strict'
import {findSourcePassages} from '../src/sourceReferenceModel.ts'
import fs from 'node:fs'
import ts from 'typescript'
const compiled=ts.transpileModule(fs.readFileSync(new URL('../src/purposeConversationSession.ts', import.meta.url),'utf8'), {compilerOptions:{target:ts.ScriptTarget.ES2020,module:ts.ModuleKind.ESNext}}).outputText
const {ConversationSession}=await import('data:text/javascript;base64,'+Buffer.from(compiled).toString('base64'))
import {contentGroups} from '../src/taskPresentation.ts'
const recovery = await import('../src/submissionRecovery.ts').catch(() => ({}))
const draft = await import('../src/documentDraft.ts').catch(() => ({}))

const jobId = 'c24b98f4-28f0-459d-987a-d1a66d411214'
const parent = 'a24b98f4-28f0-459d-987a-d1a66d411214'
const fingerprint = 'a'.repeat(64)
const sourceId = 'b24b98f4-28f0-459d-987a-d1a66d411214'
const base = {id: jobId, mode:'question', source:'', sourceId, request:'继续问', state:'unknown', parentId:parent, parentFingerprint:fingerprint}
test('unknown original submission can replay exactly the same request and parent after authoritative absence', () => {
  assert.equal(typeof recovery.restoreSubmission, 'function')
  const recovered = recovery.restoreSubmission(JSON.stringify({scope_id:'same', ...base}), 'same')
  assert.equal(recovery.restoreSubmission(JSON.stringify({scope_id:'other', ...base}), 'same'), null)
  assert.equal(recovery.recoveryReady(recovered, true, false, [], []), true)
  assert.equal(recovery.recoveryReady({...recovered, state:'accepted'}, true, false, [], []), true)
  assert.equal(recovery.recoveryReady({...recovered, state:'rejected'}, true, false, [], []), false)
  assert.equal(recovery.recoveryReady(recovered, false, false, [], []), false)
  assert.equal(recovery.recoveryReady(recovered, true, true, [], []), false)
  assert.equal(recovery.recoveryReady(recovered, true, false, [], [{job_id: jobId}]), false)
  assert.equal(recovery.recoveryReady(recovered, true, false, [{flow_id:jobId}], []), false)
  assert.deepEqual(recovery.submissionRequest(recovered), {endpoint:'outputs',body:{
    request_id:jobId,source_id:sourceId,user_request:'继续问',output_kind:'source_answer',allow_model_text:true,
    followup:{parent_job_id:parent,expected_parent_fingerprint:fingerprint}
  }})
})

test('unknown saved/link request keeps the original grants and refuses incomplete legacy replay', () => {
  const snapshot={id:jobId,mode:'saved',source:'',sourceId,request:'原要求',state:'submitting',
    visual:{allowLocalVideo:false,allowModelImages:true,useSavedVisuals:true}}
  const restored=recovery.restoreSubmission(JSON.stringify({scope_id:'same',...snapshot}), 'same')
  assert.equal(restored.state,'unknown')
  assert.deepEqual(recovery.submissionRequest(restored), recovery.submissionRequest(snapshot))
  const legacy=recovery.restoreSubmission(JSON.stringify({scope_id:'same',...snapshot,visual:undefined}), 'same')
  assert.equal(legacy.request,'原要求')
  assert.equal(recovery.submissionRequest(legacy),null)
  const oldQuestion=recovery.restoreSubmission(JSON.stringify({scope_id:'same',...base,parentId:undefined}), 'same')
  assert.equal(recovery.submissionRequest(oldQuestion),null)
})

test('saved result is still the main library item when its latest revision fails', () => {
  const row=(id,state,version)=>({id,state,user_request:'原要求',job:{job_id:id,state,user_request:'原要求',revision:{root_job_id:'root',version}}})
  const [group]=contentGroups([row('latest','failed',3),row('saved','available',2),row('root','available',1)])
  assert.equal(group.entry.id,'saved')
  assert.equal(group.latest.id,'latest')
  assert.deepEqual(group.entries.map(entry=>entry.id),['latest','saved','root'])
})

test('keyword phrase spans adjoining ASR rows, without joining distant or invalid rows', () => {
  const segments=[{start:0,end:2,text:'专注力'},{start:2.1,end:4,text:'训练方法'},
    {start:30,end:32,text:'不要误'},{start:39,end:40,text:'匹配'},
    {start:40,end:41,text:'English'},{start:41,end:42,text:'phrase'}]
  const chinese=findSourcePassages(segments,'专注力训练方法',null)
  assert.equal(chinese.hitCount,1)
  assert.deepEqual(chinese.passages[0].matches,[0,1])
  const english=findSourcePassages(segments,'english phrase',null)
  assert.equal(english.hitCount,1)
  assert.deepEqual(english.passages[0].matches,[4,5])
  assert.equal(findSourcePassages(segments,'不要误匹配',null).hitCount,0)
  assert.equal(findSourcePassages(segments,'',35).hitCount,0)
  assert.equal(findSourcePassages(segments,'专注力',null).hitCount,1)
})

test('body draft persists independently across edits and is removed when explicitly discarded', () => {
  const data=new Map()
  const storage={getItem:key=>data.get(key)??null,setItem:(key,value)=>data.set(key,value),removeItem:key=>data.delete(key)}
  assert.equal(typeof draft.persistDocumentDraft,'function')
  draft.persistDocumentDraft(storage,'editor','原文','我的编辑')
  assert.equal(draft.readDocumentDraft(storage,'editor'),'我的编辑')
  draft.persistDocumentDraft(storage,'editor','原文','原文')
  assert.equal(draft.readDocumentDraft(storage,'editor'),null)
  draft.persistDocumentDraft(storage,'editor','原文','另一次编辑')
  draft.clearDocumentDraft(storage,'editor')
  assert.equal(draft.readDocumentDraft(storage,'editor'),null)
})

test('failed conversation keeps its question recoverable over the original answer', async () => {
  const answer={job_id:parent,state:'available',source_id:sourceId,user_request:'原问题',result:{markdown:'原答复'},revision:{record_fingerprint:fingerprint}}
  const controller=new ConversationSession(answer,{submit:async()=>({status:'accepted'}),read:async()=>{throw new Error('not available')}},()=>{})
  await controller.send(jobId,'继续追问',true)
  await controller.observe([{job_id:jobId,state:'failed'}])
  assert.equal(controller.state.head,answer)
  assert.equal(controller.state.pending,null)
  assert.equal(controller.state.failedQuestion,'继续追问')
})
