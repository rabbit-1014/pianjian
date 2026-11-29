'use strict';
function matchesCurrentResult(snapshot, result, requestId) {
 const task=snapshot?.task,status=snapshot?.status;
 return Boolean(snapshot?.connected && !snapshot?.submission_unknown && task?.request_id===requestId
  && ['available','partial','needs_clarification','unsupported'].includes(status?.state)
  && result && result.result_id===task.notes_job_id && status.result_id===result.result_id
  && result.state===status.state && typeof result.markdown==='string' && result.markdown.trim());
}
module.exports={matchesCurrentResult};
