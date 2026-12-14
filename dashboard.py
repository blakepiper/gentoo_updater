import math, array, base64, curses as c, datetime, json, os, re, select, shutil, signal
import statistics, subprocess as sp, sys, tempfile, time, traceback
from pathlib import Path as P
sys.path.insert(0,str(P(__file__).resolve().parent))
from worker import STAGES, Stage
from indexes import package
clock=time.monotonic
demo=sys.argv[1:]==['--demo']
preview=sys.argv[1:]==['--preview']
worker=str(P(__file__).resolve().with_name('worker.py'))
state=P(os.environ.get('XDG_STATE_HOME') or P.home()/'.local/state')/'gentoo-updater'

# Only accept structured status lines. A build can start a new pass with
# a smaller counter, so each reading replaces the previous one.
NINJA = re.compile(r'\s*\[([0-9]{1,9})/([0-9]{1,9})\]\s+\S')
CMAKE = re.compile(r'\s*\[\s*([0-9]{1,3})%\]\s+(?:Building|Linking|Built|Generating|Scanning|Performing|Compiling|Creating)\b')
CARGO = re.compile(r'\s*Building\s+\[[=> .-]*\]\s*([0-9]{1,9})/([0-9]{1,9})\b')

def compilation_progress(line):
    match=CMAKE.match(line)
    if match and int(match[1])<=100:
        return 'CMake',int(match[1])
    for name,pattern in (('Ninja',NINJA),('Cargo',CARGO)):
        match=pattern.match(line)
        if match:
            done,total=map(int,match.groups())
            if total and done<=total:
                return f'{name} {done}/{total}',done*100//total
    return None

# Static Gentoo artwork. Vertical bars alternate accent and foreground.
GENTOO = (
    '         -/oyddmdhs+:.',
    '     -o|dNMMMMMMMMNNmhy+|-`',
    '   -y|NMMMMMMMMMMMNNNmmdhy|+-',
    ' `o|mMMMMMMMMMMMMNmdmmmmddhhy|/`',
    ' om|MMMMMMMMMMMN|hhyyyo|hmdddhhhd|o`',
    '.y|dMMMMMMMMMMd|hs++so/s|mdddhhhhdm|+`',
    ' oy|hdmNMMMMMMMN|dyooy|dmddddhhhhyhN|d.',
    '  :o|yhhdNNMMMMMMMNNNmmdddhhhhhyym|Mh',
    '    .:|+sydNMMMMMNNNmmmdddhhhhhhmM|my',
    '       /m|MMMMMMNNNmmmdddhhhhhmMNh|s:',
    '    `o|NMMMMMMMNNNmmmddddhhdmMNhs|+`',
    '  `s|NMMMMMMMMNNNmmmdddddmNMmhs|/.',
    ' /N|MMMMMMMMNNNNmmmdddmNMNdso|:`',
    '+M|MMMMMMNNNNNmmmmdmNMNdso|/-',
    'yM|MNNNNNNNmmmmmNNMmhs+/|-`',
    '/h|MMNNNNNNNNMNdhs++/|-`',
    '`/|ohdmmddhys+++/:|.`',
    '  `-//////:--.',
)

GENTOO_SMALL = (
    ' _-----_',
    '(       \\',
    '\\    0   \\',
    ' |\\        )',
    '| /      _/',
    '|(     _-',
    '|\\____-',
)

def draw_logo(put,top,bottom,divider):
    room=bottom-top
    logo=GENTOO if room>=len(GENTOO) else GENTOO_SMALL
    if room<len(logo): return
    width=max(len(row.replace('|','')) for row in logo)
    x0=(divider-width)//2
    y0=top+(room-len(logo))//2
    for y,row in enumerate(logo,y0):
        x=x0
        for i,part in enumerate(row.split('|')):
            if part: put(y,part,0 if i%2 else 2,True,x=x)
            x+=len(part)

def duration(s):
    n=max(0,int(s))
    return f'{n//3600:02}:{n//60%60:02}:{n%60:02}'

def stats():
    ticks=list(map(int,P('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    mem={x.split(':')[0]:int(x.split()[1]) for x in P('/proc/meminfo').read_text().splitlines()[:3]}
    return sum(ticks),sum(ticks[3:5]),(mem['MemTotal']-mem['MemAvailable'])/1048576

def temperature():
    for folder, label, pattern in (('hwmon','name','temp*_input'), ('thermal','type','temp')):
        values=[]
        for sensor in P('/sys/class',folder).glob('*/'+label):
            try:
                name=sensor.read_text().strip().lower()
                if name not in ('coretemp','k10temp','zenpower','x86_pkg_temp','soc_thermal') and 'cpu' not in name:
                    continue
                for reading in sensor.parent.glob(pattern):
                    values.append(float(reading.read_text())/1000)
            except (OSError, ValueError):
                continue
        if values: return max(values)
    return 0

class Lines:
    """Disk-backed view. Retain original bytes separately in the session log."""
    def __init__(self):
        self.file=tempfile.TemporaryFile(buffering=65536)
        self.reading=False
        self.offsets=array.array('Q',[0])
    def append(self,s):
        data=s.encode()
        if self.reading:
            self.file.seek(0,2)
            self.reading=False
        self.file.write(data)
        self.offsets.append(self.offsets[-1]+len(data))
    def __len__(self): return len(self.offsets)-1
    def __getitem__(self,i):
        self.reading=True
        self.file.seek(self.offsets[i])
        return self.file.read(self.offsets[i+1]-self.offsets[i]).decode()

def valid_history(data):
    if not isinstance(data,dict):
        return {}
    return {key:values for key,values in data.items()
            if key in Stage.__members__
            and isinstance(values,list) and 0<len(values)<=10
            and all(type(v) in (int,float) and 0<v<10**9 and math.isfinite(v) for v in values)}


def filesystems():
    paths=[P('/')]
    if not demo:
        from system_support import portage_layout
        layout=portage_layout()
        paths.extend((layout.tmp,layout.dist,layout.packages))
    unique={}
    for path in paths:
        try:
            unique.setdefault(path.stat().st_dev,path)
        except OSError:
            continue
    result={}
    for path in unique.values():
        try: result[path]=shutil.disk_usage(path).free
        except OSError: continue
    return result


class Dashboard:
    def __init__(self,w,log):
        self.w,self.log=w,log
        self.start=self.since=self.pkgstart=clock()
        self.finished=None
        self.lines=None
        self.plain=w is None
        self.buffer=b''
        self.display_failed=False
        self.view=self.left=self.top=0
        self.follow=True
        self.details=False
        self.metrics=True
        self.results={}
        self.elapsed={}
        self.warnings=set()
        self.errors=[]
        self.reboot='unknown'
        self.pkg=self.phase=self.cmd=''
        self.count=self.total=0
        self.i=Stage.PREFLIGHT
        self.plan=[]
        self.times={}
        self.compilation=None
        self.pending=b''
        if w:
            try: self.lines=Lines()
            except OSError: self.warnings.add('Scrollback unavailable')
        self.base=filesystems()
        self.old=stats()
        self.highwater=0
        self.sample=0
        self.peak=[0,0,0]
        self.merged=self.removed=self.configs=self.news=self.advisories=0
        self.status='Running'
        self.colors=[0]*5
        self.past={}
        if not demo and not preview:
            try: self.past=valid_history(json.loads((state/'durations-v3.json').read_text()))
            except (OSError,ValueError,RecursionError): pass
        self.weights=[statistics.median(self.past.get(stage.name,[1])) for stage in Stage]
        self.plan_cache=None
        if w:
            try: c.curs_set(0)
            except c.error: pass
            w.nodelay(True)
            if c.has_colors():
                c.use_default_colors()
                for i,col in enumerate([c.COLOR_CYAN,c.COLOR_GREEN,c.COLOR_YELLOW,c.COLOR_RED],1):
                    c.init_pair(i,col,-1)
                    self.colors[i]=c.color_pair(i)

    def write(self,data):
        if self.log is not None:
            try: self.log.write(data)
            except OSError as e:
                self.log=None
                self.warnings.add('Log incomplete')
                self.errors.append('Log write failed / '+str(e))
        if self.plain:
            try:
                sys.stdout.buffer.write(data)
                sys.stdout.flush()
            except OSError:
                self.plain=False
                self.warnings.add('Console output unavailable')

    def note(self,s):
        self.write(('\n'+s+'\n').encode())
        self.append_line(s)

    def append_line(self,s):
        if self.lines is None or 'Scrollback unavailable' in self.warnings: return
        try: self.lines.append(s)
        except OSError as e:
            self.warnings.add('Scrollback unavailable')
            self.errors.append('Scrollback write failed / '+str(e))

    def parse(self,data):
        parts=(self.pending+data).replace(b'\r',b'\n').split(b'\n')
        self.pending=parts.pop()
        while len(self.pending)>=65536:
            parts.append(self.pending[:65536])
            self.pending=self.pending[65536:]
        for raw in parts:
            s=re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]','',raw.decode(errors='replace')).expandtabs(4)
            self.append_line(re.sub(r'[\x00-\x1f\x7f-\x9f]','',s))
            if self.i==Stage.RESOLVE:
                m=re.match(r'\[ebuild[^]]*\]\s+(\S+)',s)
                if m:
                    self.plan.append(package(m[1]))
                    self.plan_cache=None
            m=re.search(r'>>>\s+(Emerging|Installing|Unmerging)\s+\((\d{1,9}) of (\d{1,9})\)\s+(\S+)',s,re.I)
            if m and 1<=int(m[2])<=int(m[3]):
                if int(m[2])!=self.count: self.pkgstart=clock()
                self.phase,self.count,self.total,self.pkg=m[1],int(m[2]),int(m[3]),m[4]
            elif s.startswith('>>> '): self.phase=s[4:120]
            if s.startswith('>>> ') or m or s.lstrip().startswith('::: completed emerge'):
                self.compilation=None
            elif self.i in (Stage.BUILD,Stage.RESUME,Stage.REBUILD) and self.total:
                if self.phase.lower().startswith(('emerging','compiling')):
                    progress=compilation_progress(s)
                    if progress is not None:
                        self.compilation=progress

    def event(self,kind,v):
        if kind=='data':
            data=base64.b64decode(v)
            self.write(data)
            if self.w and not self.display_failed: self.parse(data)
            return
        if self.pending: self.parse(b'\n')
        if kind in ('start','end','cmd'): self.compilation=None
        if kind=='start':
            self.i=Stage(v)
            self.since=self.pkgstart=clock()
            self.count=self.total=0
            self.pkg=self.phase=self.cmd=''
            self.note('--- '+STAGES[v]+' ---')
        elif kind=='cmd':
            self.cmd=v
            self.note('$ '+v)
        elif kind=='end':
            self.results[self.i]=v
            self.elapsed[self.i]=clock()-self.since
            if v in ('warn','failed'): self.warnings.add(STAGES[self.i])
        elif kind=='error':
            self.errors.append(STAGES[self.i]+' / '+v)
            self.note('! '+self.errors[-1])
        elif kind=='history':
            self.times=v
            self.plan_cache=None
        elif kind=='finding':
            label,count=v
            self.warnings.add(label)
            if label=='News': self.news=count
            elif label=='Config files': self.configs=count
            elif label=='Review GLSAs': self.advisories=count
        elif kind=='reboot': self.reboot=v
        elif kind=='merged' and demo: self.merged=v

    def estimate(self,now):
        n=len(STAGES)
        weights=self.weights.copy()
        eta=''
        frac=0
        if self.total: frac=(self.count-1)/self.total
        if self.plan and self.i in (Stage.RESOLVE,Stage.BUILD):
            if self.plan_cache is None:
                known=[self.times[p] for p in self.plan if p in self.times]
                fallback=statistics.median(known or list(self.times.values()) or [60])
                times=[self.times.get(p,fallback) for p in self.plan]
                remaining=[0]*(len(times)+1)
                for j in reversed(range(len(times))):
                    remaining[j]=remaining[j+1]+times[j]
                self.plan_cache=times,remaining,len(known)
            times,remaining,known=self.plan_cache
            weights[Stage.BUILD]=remaining[0]
            if (self.i==Stage.BUILD and self.total==len(times) and 1<=self.count<=len(times)
                    and package(self.pkg)==self.plan[self.count-1]):
                remain=remaining[self.count-1]-min(now-self.pkgstart,times[self.count-1]*.95)
                frac=1-remain/remaining[0]
                if known:
                    eta='World ~'+duration(remain)+(' low confidence' if known<len(times) else '')
        if not self.past: weights=[1]*n
        for j,result in self.results.items():
            if result=='skip': weights[j]=0
        if self.i in self.results and self.results[self.i]!='failed': frac=1
        pct=100*(sum(weights[:self.i])+weights[self.i]*frac)/max(.001,sum(weights))
        self.highwater=max(self.highwater,min(99,int(pct+1e-7)))
        if len(self.results)==n and 'failed' not in self.results.values(): self.highwater=100
        if self.past and self.i>=Stage.BUILD and self.highwater<100 and self.i not in self.results:
            remaining=sum(weights[self.i+1:])+max(0,weights[self.i]*(1-frac) if self.total else weights[self.i]-(now-self.since))
            if remaining>0: eta='Finish ~'+time.strftime('%H:%M',time.localtime(time.time()+remaining))+'  '+eta
        return self.highwater,eta

    def render(self,done=False):
        now=self.finished or clock()
        if now-self.sample>=1 or not self.sample:
            a,d,ram=stats()
            cpu=max(0,min(100,100*(1-(d-self.old[1])/max(1,a-self.old[0])))) if self.sample else 0
            self.old=(a,d,ram)
            self.sample=now
            temp=temperature()
            self.peak=list(map(max,self.peak,[cpu,ram,temp]))
            self.resources=f'CPU {cpu:.0f}%    RAM {ram:.1f} GiB    Free {shutil.disk_usage("/").free/2**30:.1f} GiB    Load {os.getloadavg()[0]:.1f}'+(f'    {temp:.0f}°C' if temp else '')

        if not self.w or self.lines is None: return True
        w=self.w
        h,b=w.getmaxyx()
        def put(y,t,col=0,bold=False,x=1,limit=None):
            if 0<=y<h and 0<=x<b-1:
                try: w.addnstr(y,x,t,min(b-x-1,limit or b),self.colors[col]|(c.A_BOLD if bold else 0))
                except c.error: pass
        page=max(1,h-5)
        last=max(0,len(self.lines)-page)
        while (k:=w.getch())!=-1:
            if k in (ord('l'),ord('L'),ord('v'),ord('V'),27): self.view=not self.view; self.follow=True; self.left=0
            if k in (ord('d'),ord('D')): self.details=not self.details
            if k in (ord('s'),ord('S')): self.metrics=not self.metrics
            if k in (c.KEY_UP,c.KEY_PPAGE,c.KEY_HOME,c.KEY_DOWN,c.KEY_NPAGE,c.KEY_END):
                self.view=True
                change={c.KEY_UP:-1,c.KEY_DOWN:1,c.KEY_HOME:-len(self.lines),c.KEY_END:len(self.lines),c.KEY_PPAGE:-page,c.KEY_NPAGE:page}[k]
                self.top=max(0,min(last,(last if self.follow else self.top)+change))
                self.follow=k==c.KEY_END or (change>0 and self.top==last)
            if k in (c.KEY_LEFT,c.KEY_RIGHT): self.left=max(0,self.left+(16 if k==c.KEY_RIGHT else -16))
            if done and k in (ord('q'),ord('Q'),10,13): return True
        w.erase()
        put(0,('DEMO / ' if demo else 'PREVIEW / ' if preview else '')+'GENTOO   '+self.status+'   '+duration(now-self.start),4 if self.status=='Failed' else 1,True)
        if self.view:
            top=last if self.follow else min(last,self.top)
            put(1,f'LOG   {top+1}–{min(len(self.lines),top+page)} / {len(self.lines)}   '+('following' if self.follow else 'paused'),1)
            for j in range(top,min(len(self.lines),top+page)): put(2+j-top,self.lines[j][self.left:])
            put(h-3,'L dashboard   PgUp/PgDn scroll   Home/End first/live   Left/Right pan',1)
        else:
            pct,eta=self.estimate(now)
            split=b>=96 and h>=15
            divider=min(64,max(44,b*38//100)) if split else b
            def panel(row,text,color=0,bold=False):
                if row<h-3:
                    put(row,text,color,bold,limit=divider-2)

            y=1
            if self.metrics:
                if split and b>=len(self.resources)+40:
                    put(0,self.resources,x=b-len(self.resources)-1)
                else:
                    put(y,self.resources)
                    y+=1
            log_y=y
            width=max(4,min(34,divider-13))
            fill=int(width*pct/100)
            panel(y,'['+'#'*fill+'-'*(width-fill)+f'] ~{pct}%',2)
            y+=1
            if eta:
                panel(y,eta,2)
                y+=1
            panel(y,f'Step {self.i+1}/{len(STAGES)}   {STAGES[self.i]}   {duration(self.elapsed.get(self.i,now-self.since))}',1,True)
            y+=1
            if self.total:
                panel(y,f'{self.count}/{self.total}   {duration(now-self.pkgstart)}   {self.pkg}',2)
                if self.compilation:
                    label,percent=self.compilation
                    size=max(4,min(24,divider-len(label)-11))
                    filled=size*percent//100
                    bar='#'*filled+'-'*(size-filled)
                    panel(y+1,f'{label} [{bar}] {percent}%',2)
                else:
                    panel(y+1,self.phase)
                y+=2
            if self.details:
                panel(y,self.cmd)
                panel(y+1,f'Plan {len(self.plan)}   With history {self.plan_cache[2] if self.plan_cache else 0}')
                y+=2
                if self.pkg and package(self.pkg) in self.times:
                    panel(y,'Typical build: '+duration(self.times[package(self.pkg)]))
                    y+=1
            slots=min(len(STAGES),max(0,h-y-(3 if split else 10)))
            first=max(0,min(len(STAGES)-slots,self.i-slots//2))
            for j in range(first,first+slots):
                r=self.results.get(j,'>' if j==self.i else '')
                panel(y,f'{r:6} {STAGES[j]:25} '+(duration(self.elapsed[j]) if j in self.elapsed else ''),{'ok':2,'warn':3,'failed':4,'>':1}.get(r,0))
                y+=1

            if split:
                if first+slots==len(STAGES):
                    draw_logo(put,y+1,h-3,divider)
                for row in range(log_y,h-3):
                    put(row,'│',1,x=divider)
                x=divider+2
            else:
                log_y=y
                x=1
            put(log_y,'SESSION REPORT' if done else 'LIVE OUTPUT',1,True,x=x)
            # Wrap only the visible tail. The full log preserves original lines.
            rows=max(0,h-log_y-4)
            cols=max(1,b-x-1)
            tail=[]
            for j in range(len(self.lines)-1,-1,-1):
                if len(tail)>=rows: break
                text=self.lines[j]
                last_chunk=max(0,(len(text)-1)//cols)
                for k in range(last_chunk,max(-1,last_chunk-(rows-len(tail))),-1):
                    tail.append(text[k*cols:(k+1)*cols])
            for row,text in enumerate(reversed(tail),log_y+1):
                put(row,text,x=x)
            put(h-3,' / '.join(sorted(self.warnings)) or ('Simulation only' if demo else str(self.log.name) if self.log else "Log unavailable"),3 if self.warnings else 0)
        put(h-2,'L log/dashboard   D details   S resources   PgUp history',1)
        put(h-1,'Enter or Q to close' if done else 'Ctrl+C interrupt   '+('Simulation' if demo else 'Recording output'),2)
        w.refresh()

    def disable_display(self, error):
        # A presentation error must never cancel the root worker.
        self.display_failed=True
        self.pending=b''
        self.warnings.add('Dashboard unavailable')
        self.errors.append('Dashboard disabled / '+str(error))
        if self.w:
            try:
                self.w.erase()
                self.w.addstr(0,0,'Display unavailable. Maintenance continues. Ctrl+C interrupts.')
                if self.log: self.w.addstr(1,0,str(self.log.name))
                self.w.refresh()
            except Exception:
                pass

    def refresh(self, done=False):
        if self.display_failed:
            return True
        try:
            return self.render(done)
        except Exception as error:
            self.disable_display(error)
            return True

    def consume(self,chunk):
        rows=(self.buffer+chunk).split(b'\n')
        self.buffer=rows.pop()
        if len(self.buffer)>16*1024*1024:
            self.note(self.buffer.decode(errors='replace'))
            self.buffer=b''
            self.warnings.add('Oversized event')
        for row in rows:
            try:
                event=json.loads(row)
                if not isinstance(event,list) or len(event)!=2:
                    raise ValueError('Unexpected worker output')
            except (ValueError,RecursionError):
                self.note(row.decode(errors='replace'))
                continue
            try:
                self.event(*event)
            except Exception as error:
                self.disable_display(error)

    def shutdown(self,proc):
        self.status='Stopping'
        saved={sig:signal.signal(sig,signal.SIG_IGN)
               for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP)}
        try:
            proc.terminate()
            self.note('Stopping maintenance. Waiting for subprocesses to exit.')
            deadline=clock()+26
            while clock()<deadline:
                self.refresh()
                if select.select([proc.stdout],[],[],.1)[0]:
                    data=os.read(proc.stdout.fileno(),65536)
                    if data:
                        self.consume(data)
                        continue
                    if proc.poll() is not None:
                        break
                    time.sleep(.05)
                elif proc.poll() is not None:
                    break
            if proc.poll() is None:
                self.errors.append('Shutdown timed out. Verify maintenance processes before retrying.')
                if demo:
                    proc.kill()
                    try: proc.wait(timeout=2)
                    except sp.TimeoutExpired: pass
            elif proc.returncode not in (0,130,-signal.SIGTERM,-signal.SIGINT):
                self.errors.append('Shutdown was not confirmed. Check maintenance processes before retrying.')
        finally:
            for sig,handler in saved.items(): signal.signal(sig,handler)

    def drive(self,args):
        proc=sp.Popen(args,stdout=sp.PIPE,stderr=sp.STDOUT,stdin=sp.DEVNULL)
        last=0
        try:
            while True:
                if clock()-last>.1:
                    self.refresh()
                    last=clock()
                if not select.select([proc.stdout],[],[],.1)[0]: continue
                chunk=os.read(proc.stdout.fileno(),65536)
                if not chunk: break
                self.consume(chunk)
            return proc.wait()
        except BaseException:
            self.shutdown(proc)
            raise
        finally:
            proc.stdout.close()
            if self.buffer:
                self.note(self.buffer.decode(errors='replace'))
                self.buffer=b''

    def run(self,args):
        before={} if demo or preview else inventory()
        try:
            rc=self.drive(args)
            if rc==130: self.status='Interrupted'
            elif rc not in (0,2) or len(self.results)!=len(STAGES): self.status='Failed'
            else: self.status='Review' if self.warnings or rc else 'Finished'
        except KeyboardInterrupt:
            self.status='Interrupted'
        except Exception:
            self.note(traceback.format_exc())
            self.status='Failed'
        self.finished=clock()
        if not demo and not preview:
            try:
                after=inventory()
            except OSError as e:
                self.warnings.add('Package count unavailable')
                self.errors.append(str(e))
                after=before
            self.merged=sum(before.get(p)!=v for p,v in after.items())
            self.removed=len(set(before)-set(after))
            for j,r in self.results.items():
                if r=='ok':
                    self.past[Stage(j).name]=(self.past.get(Stage(j).name,[])+[max(.1,self.elapsed[j])])[-10:]
            tmp=state/('durations-'+str(os.getpid())+'.tmp')
            try:
                tmp.write_text(json.dumps(self.past))
                tmp.replace(state/'durations-v3.json')
            except OSError as e:
                self.warnings.add('History unavailable')
                self.errors.append('Timing history write failed / '+str(e))
        if self.warnings and self.status=='Finished': self.status='Review'
        changes=[]
        for path,free in self.base.items():
            try: changes.append(f'{path} {(shutil.disk_usage(path).free-free)/2**20:+.0f} MiB')
            except OSError: changes.append(f'{path} unavailable')
        summary=f'{self.status}  |  {duration(self.finished-self.start)}  |  Free space change '+', '.join(changes)
        report=[summary, f'New or rebuilt versions {self.merged}   Retired versions {self.removed}',
                f'News {self.news}   Config files {self.configs}   Advisory matches {self.advisories}',
                f'Peak CPU {self.peak[0]:.0f}%   RAM {self.peak[1]:.1f} GiB'+(f'   Temperature {self.peak[2]:.0f}°C' if self.peak[2] else '')]
        if preview: report=['Cleanup preview / '+summary]
        elif not demo: report.append('Kernel reboot: '+self.reboot)
        skipped=[STAGES[j] for j,r in self.results.items() if r=='skip']
        if skipped and not preview: report.append('Skipped: '+', '.join(skipped))
        if self.warnings: report.append('Review: '+', '.join(sorted(self.warnings)))
        report+=self.errors
        if self.status in ('Interrupted','Failed'):
            report.append('Stopped at '+STAGES[self.i]+'  '+self.pkg+'  '+self.phase)
            report.append('Command: '+self.cmd)
            report.append('Review the log and emerge --pretend --resume before retrying.')
        previous_errors=len(self.errors)
        for line in report: self.note(line)
        if len(self.errors)>previous_errors:
            if self.status=='Finished':
                self.status='Review'
                report[0]=report[0].replace('Finished','Review',1)
            report.extend(self.errors[previous_errors:])
        if self.w and self.status!='Interrupted':
            try:
                while not self.refresh(True): time.sleep(.1)
            except KeyboardInterrupt: pass
        if self.lines is not None:
            try: self.lines.file.close()
            except OSError: pass
        return report,{'Failed':1,'Interrupted':130,'Finished':0,'Review':2}[self.status]

def inventory():
    entries={}
    from system_support import portage_layout
    for p in portage_layout().db.glob('*/*/COUNTER'):
        try: entries[str(p.parent)]=p.stat().st_mtime_ns
        except FileNotFoundError: continue
    return entries

def main():
    if sys.argv[1:] and not (demo or preview): sys.exit('Usage: gentoo-update [--demo | --preview]')
    if os.geteuid()==0: sys.exit('Launch update as your normal user.')
    os.umask(0o077)
    if demo:
        log=tempfile.NamedTemporaryFile()
        args=[sys.executable,'-IB',str(P(__file__).with_name('simulate.py'))]
    else:
        state.mkdir(mode=0o700,parents=True,exist_ok=True)
        for old in state.glob('update-*.log'):
            if old.stat().st_mtime<time.time()-30*86400: old.unlink()
        try: log=open(state/datetime.datetime.now().strftime('update-%Y%m%d-%H%M%S-%f.log'),'xb',buffering=0)
        except OSError as e: sys.exit('Cannot open maintenance log. Update cancelled. '+str(e))
        helper=os.environ.get('GENTOO_UPDATER_AUTH','sudo')
        if helper not in ('sudo','doas'): sys.exit('Unknown authentication helper')
        args=[helper,'-n',sys.executable,'-IB',worker]+sys.argv[1:]
    def stop(*_): raise KeyboardInterrupt
    signal.signal(signal.SIGINT,stop)
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGHUP,stop)
    interactive=sys.stdin.isatty() and sys.stdout.isatty() and os.getenv('TERM','dumb')!='dumb'
    with log:
        def run(w): return Dashboard(w,log).run(args)
        report,rc=c.wrapper(run) if interactive else run(None)
    if interactive: print(*report,sep='\n')
    if not demo: print('Log:',log.name)
    return rc

if __name__=='__main__': sys.exit(main())
