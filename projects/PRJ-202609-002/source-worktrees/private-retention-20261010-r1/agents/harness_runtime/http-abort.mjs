/** Isolate fetch's AbortError decoration from the SDK's durable JSON cause.
 * Node 22 fetch adds a non-enumerable stack to an object rejection reason.
 * Sharing that object with the SDK makes its balanced turn/end unpersistable.
 */
export function httpAbort(parent,timeoutMs){
  const wire=new AbortController();
  const stop=()=>wire.abort(new DOMException('Local request stopped','AbortError'));
  const timer=setTimeout(stop,timeoutMs);timer.unref();
  if(parent?.aborted)stop();else parent?.addEventListener('abort',stop,{once:true});
  return {signal:wire.signal,dispose(){clearTimeout(timer);parent?.removeEventListener('abort',stop);}};
}
