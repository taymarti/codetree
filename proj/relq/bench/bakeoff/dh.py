import os,sys,numpy as np
HERE=os.path.dirname(os.path.abspath(__file__))
from deephaven_server import Server
s=Server(port=10155,jvm_args=["-Xmx6g","-DAuthHandlers=io.deephaven.auth.AnonymousAuthenticationHandler"],extra_classpath=[HERE+'/bake.jar']); s.start()
import jpy
from deephaven.execution_context import ExecutionContext,get_exec_ctx
from deephaven import dtypes as dt,agg,empty_table
from deephaven.updateby import rolling_sum_time
from deephaven.stream.table_publisher import table_publisher
from deephaven.stream import blink_to_append_only
from deephaven.numpy import to_numpy
q,dist,ts,tn=sys.argv[1:5]
def mixv(x):
    x=x.copy(); x^=x>>np.uint64(33); x*=np.uint64(0xff51afd7ed558ccd); x^=x>>np.uint64(33); x*=np.uint64(0xc4ceb9fe1a85ec53); return x^(x>>np.uint64(33))
g=jpy.get_type('io.deephaven.engine.updategraph.impl.EventDrivenUpdateGraph').newBuilder('b').build()
with ExecutionContext(j_exec_ctx=get_exec_ctx().j_exec_ctx.withUpdateGraph(g)):
    S={c:dt.int64 for c in('sym','ts','val','id')}
    qb,qp=table_publisher('q',S); tb,tp=table_publisher('t',S)
    Q,T=blink_to_append_only(qb),blink_to_append_only(tb)
    if q=='agg':
        ref=empty_table(200).update(['sym=(long)ii','sec=(long)(ii%11)'])
        o=T.agg_by([agg.sum_('val'),agg.count_('n')],'sym').natural_join(ref,'sym','sec').view(['sym','sec','val','n'])
    elif q=='asof': o=T.aj(Q.view(['sym','qts=ts','mid=val']),['sym','ts>=qts'],['mid']).view(['id','sym','mid=isNull(mid)?-1L:mid'])
    else: o=T.sort('ts').update(['t=epochNanosToInstant(ts)']).update_by([rolling_sum_time('t','s=val',rev_time=4000,fwd_time=0)],'sym').view(['sym','ts','s'])
    seen=[0]
    r=list(jpy.get_type('Bake').run(g,qp.j_object,tp.j_object,HERE+'/wl.bin'))
    a=to_numpy(o)if False else np.column_stack([to_numpy(o,[c.name]).ravel().astype(np.int64) for c in o.columns]).astype(np.uint64)
    with np.errstate(all='ignore'):
        h=np.full(len(a),7,np.uint64)
        for c in range(a.shape[1]): h=mixv(h*np.uint64(31)+a[:,c]+np.uint64(0x9e3779b97f4a7c15))
        got=(int(h.sum()),len(a))
    print('RES deephvn  %-5s %s load %7.0f/s single us p50 %8.1f p99 %8.1f max %9.1f batch1k %8.0f/s %s'%(q,dist,*r[:5],('OK' if got==(int(ts),int(tn)) else f'WRONG {got} {ts,tn}') if r[5]==20000 else f'CUT {r[5]}'))
