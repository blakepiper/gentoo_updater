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
            line('>>> Compiling source ...')
            for k in range(1,26):
                if i in (1,5): line(f'[{k}/25] Building CXX object demo-{k}.o')
                elif i==2: line(f'[{4*k:3}%] Linking C executable demo-{k}')
                elif i==3: line(f'    Building [{"="*k:25}] {k}/25: demo')
                else: line(f'CC demo-{k}.o')
                time.sleep(.06)
            line(f' ::: completed emerge ({i} of 5) demo/package-{i}')
        emit('merged',5)
    time.sleep(.12)
    emit('end','skip' if j in (Stage.RESUME,Stage.REMOVE) else 'ok')
