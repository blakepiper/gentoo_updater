import sys, time, base64
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from worker import Stage,emit
def line(s):
    emit('data',base64.b64encode((s+'\n').encode()).decode())
for j in Stage:
    name=j.label
    emit('start',j)
    emit('cmd','Simulated '+name)
    if j==Stage.PREFLIGHT: emit('history',{'demo/package':1.6})
    if j==Stage.RESOLVE:
        for i in range(5): line(f'[ebuild U ] demo/package-{i+1}')
    if j==Stage.BUILD:
        for i in range(1,6):
            line(f'>>> Emerging ({i} of 5) demo/package-{i}')
            for k in range(25):
                line(f'Simulated build output {i} / {k}')
                time.sleep(.06)
            line(f' ::: completed emerge ({i} of 5) demo/package-{i}')
        emit('merged',5)
    time.sleep(.12)
    emit('end','skip' if j in (Stage.RESUME,Stage.REMOVE) else 'ok')
